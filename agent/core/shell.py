"""Resident shell pool + one-shot fallback.

Hardening (2026-12-30 bug hunt):
- The user command is base64-wrapped (PowerShell ScriptBlock::Create /
  bash eval of decoded text) instead of interpolated into the wrapper
  line. Interpolating meant a command with a parse error — e.g. the
  cmd-style `dir ... & dir ...` in PowerShell, where `&` is not a
  statement separator — failed parsing of the WHOLE line including the
  completion marker, so the resident shell sat waiting for more input
  and the pool blocked for the full timeout holding its lock. Wrapped,
  a parse error is a catchable exception and the marker always prints.
- A command that was already sent is NEVER re-executed: if the shell
  dies mid-command (e.g. the command runs `exit`), the old retry loop
  ran it a second time in a fresh shell and the fallback a third.
  Retry/fallback only happen when the command provably never started.
- Output is capped (drain-and-truncate) so a chatty command cannot OOM
  the agent; timeout kills the whole process tree, not just the shell.
"""
import base64, os, shutil, subprocess, threading, time, uuid

MAX_OUTPUT_CHARS = 1_000_000


def _build_script(cmd, cwd, marker, powershell):
    """Wrapper line for the resident shell. Pure function (unit-tested):
    the raw command never appears in it, only its base64."""
    b64 = base64.b64encode(cmd.encode("utf-8")).decode()
    if powershell:
        # The wrapper line itself must stay pure ASCII: PowerShell
        # reads redirected stdin with the console codepage (GBK on
        # zh-CN Windows), so a literal Chinese cwd (e.g. under
        # C:\\Users\\<Chinese name>) was mangled, Set-Location failed,
        # and the command silently ran in the previous directory
        # with replacement-char error soup in the output. Base64 the
        # cwd like the command, force UTF-8 output (the pool decodes
        # UTF-8), and Set-Location inside the try so a bad cwd fails
        # the command instead of running it in the wrong place.
        cwd_b64 = base64.b64encode(cwd.encode("utf-8")).decode()
        return (f"[Console]::OutputEncoding="
                f"[System.Text.Encoding]::UTF8; "
                f"$OutputEncoding=[System.Text.Encoding]::UTF8; "
                f"$global:LASTEXITCODE=0; "
                f"try {{ Set-Location -LiteralPath "
                f"([System.Text.Encoding]::UTF8.GetString("
                f"[Convert]::FromBase64String('{cwd_b64}'))); "
                f"$sb=[ScriptBlock]::Create("
                f"[System.Text.Encoding]::UTF8.GetString("
                f"[Convert]::FromBase64String('{b64}'))); & $sb }} "
                f"catch {{ Write-Output $_.Exception.Message; "
                f"$global:LASTEXITCODE=1 }}; "
                f"Write-Output \"{marker}:$global:LASTEXITCODE\"\n")
    cwd_esc = cwd.replace("'", "'\\''")
    return (f"cd '{cwd_esc}' && eval \"$(printf %s '{b64}' | base64 -d)\"; "
            f"echo {marker}:$?\n")


class ShellPool:
    """One resident shell process; marker protocol, restart on timeout/death."""
    def __init__(self):
        self.proc = None
        self.lock = threading.Lock()
        self._queue = None
        self._reader_proc = None

    def _ensure_reader(self):
        # One reader thread per shell process; spawning one per run lets
        # stale readers steal output lines and hangs the next command.
        if self._reader_proc is self.proc:
            return
        import queue as _queue
        self._queue = _queue.Queue()
        self._reader_proc = self.proc
        proc, q = self.proc, self._queue
        def _reader():
            try:
                for _ln in proc.stdout:
                    q.put(_ln)
            except Exception:
                pass
            q.put(None)
        threading.Thread(target=_reader, daemon=True).start()

    def _start(self):
        if shutil.which("powershell"):
            argv = ["powershell", "-NoProfile", "-NoLogo", "-WindowStyle", "Hidden", "-Command", "-"]
        else:
            argv = ["bash"]
        self.proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", bufsize=1,
            start_new_session=(os.name != "nt"),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def _kill_tree(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=10)
            else:
                os.killpg(os.getpgid(proc.pid), 9)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass

    def run(self, cmd, cwd, timeout=60):
        if not isinstance(cmd, str):
            return {"ok": False, "stdout": "", "stderr": "cmd_must_be_string",
                    "code": -1}
        try:
            timeout = max(0.1, min(3600.0, float(timeout)))
        except (TypeError, ValueError):
            timeout = 60.0
        with self.lock:
            sent = False
            try:
                if self.proc is None or self.proc.poll() is not None:
                    self._start()
                marker = "__MUSE_DONE_" + uuid.uuid4().hex + "__"
                script = _build_script(cmd, cwd, marker,
                                       bool(shutil.which("powershell")))
                self.proc.stdin.write(script)
                self.proc.stdin.flush()
                sent = True  # from here on, never re-execute this command
                self._ensure_reader()
                import queue as _queue
                q = self._queue
                lines, total, truncated = [], 0, False
                deadline = time.time() + timeout
                while time.time() < deadline:
                    try:
                        line = q.get(timeout=max(0.1, deadline - time.time()))
                    except _queue.Empty:
                        break
                    if not line:
                        self.proc = None
                        return {"ok": False, "stdout": "".join(lines),
                                "stderr": "shell_died", "code": -1}
                    if marker in line:
                        tail = line.split(marker + ":", 1)[1].strip()
                        try:
                            code = int(tail or 0)
                        except ValueError:
                            code = -1
                        out = "".join(lines)
                        if truncated:
                            out += "\n[output truncated at 1MB]"
                        return {"ok": code == 0, "stdout": out,
                                "stderr": "", "code": code}
                    if total < MAX_OUTPUT_CHARS:
                        lines.append(line[:MAX_OUTPUT_CHARS - total])
                        total += len(line)
                    else:
                        truncated = True  # keep draining to the marker
                self._kill_tree()
                return {"ok": False, "stdout": "".join(lines),
                        "stderr": "timeout", "code": -1}
            except Exception:
                self.proc = None
                if sent:
                    return {"ok": False, "stdout": "",
                            "stderr": "shell_died", "code": -1}
                raise  # never started: caller may fall back safely


_pool = ShellPool()


def run_shell(cmd, cwd, timeout=60):
    try:
        return _pool.run(cmd, cwd, timeout)
    except Exception:
        # Pool could not even start/send: one-shot fallback is safe here
        # because the command provably never ran.
        if shutil.which("powershell"):
            # Same UTF-8 output contract as the pool (see above).
            shell = ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command",
                     "[Console]::OutputEncoding="
                     "[System.Text.Encoding]::UTF8; "
                     "$OutputEncoding=[System.Text.Encoding]::UTF8; "
                     + cmd]
        else:
            shell = ["bash", "-c", cmd]
        try:
            r = subprocess.run(
                shell, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=timeout, cwd=cwd,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return {"ok": False, "stdout": "", "stderr": "timeout",
                    "code": -1}
        except Exception as e:
            return {"ok": False, "stdout": "",
                    "stderr": f"shell_start_failed:{e}", "code": -1}
        return {"ok": r.returncode == 0,
                "stdout": r.stdout[:MAX_OUTPUT_CHARS],
                "stderr": r.stderr[:MAX_OUTPUT_CHARS], "code": r.returncode}
