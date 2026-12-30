"""Operations: self-check, deploy/acceptance, watchdog, undo, metrics,
macro, bridge, replay/speculative queues, push-to-talk.
Moved verbatim from enhancements.py / enhancements2.py; behavior unchanged."""
import base64, hashlib, json, os, shutil, threading, time
from collections import deque

# ---------- 6. Self-check ----------
class SelfCheck:
    """probes: name -> callable()->(ok, detail). Each channel reported."""
    def __init__(self, probes):
        self.probes = probes

    def run(self):
        results = {}
        for name, probe in self.probes.items():
            try:
                ok, detail = probe()
            except Exception as e:
                ok, detail = False, f"probe_error:{e}"
            results[name] = {"ok": bool(ok), "detail": str(detail)}
        broken = [n for n, r in results.items() if not r["ok"]]
        return {"ok": not broken, "channels": results, "broken": broken}

def tcp_probe(host, port, timeout=2.0):
    import socket
    def _probe():
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True, f"{host}:{port} reachable"
        except OSError as e:
            return False, f"{host}:{port} {e.__class__.__name__}"
    return _probe

# ---------- 14. Replay buffer, simplified (default off) ----------
class ReplayBuffer:
    """Ring buffer of recent frames to recover transient popups.
    Memory-capped, in-memory only, disabled by default."""
    def __init__(self, enabled=False, max_seconds=20, max_bytes=96 * 1024 * 1024,
                 clock=time.time):
        self.enabled, self.max_seconds, self.max_bytes = enabled, max_seconds, max_bytes
        self.clock = clock
        self.frames = deque()  # (ts, bytes)
        self._bytes = 0
        self._lock = threading.Lock()

    def push(self, frame: bytes):
        if not self.enabled:
            return False
        if len(frame) > self.max_bytes:
            return False  # single oversize frame: refuse, store nothing
        with self._lock:
            self.frames.append((self.clock(), frame))
            self._bytes += len(frame)
            self._evict()
        return True

    def _evict(self):
        cutoff = self.clock() - self.max_seconds
        while self.frames and (self.frames[0][0] < cutoff or self._bytes > self.max_bytes):
            _, old = self.frames.popleft()
            self._bytes -= len(old)

    def look_back(self, seconds_ago):
        """Frame closest to `seconds_ago` in the past, or None."""
        if not self.enabled:
            return None
        with self._lock:
            self._evict()  # stale frames expire on read too, not only push
            if not self.frames:
                return None
            target = self.clock() - max(0.0, seconds_ago)
            return min(self.frames, key=lambda f: abs(f[0] - target))[1]

    @property
    def size_bytes(self):
        return self._bytes

    def clear(self):
        """Drop every frame (used when the buffer is switched off)."""
        with self._lock:
            self.frames.clear()
            self._bytes = 0

    def metadata(self):
        """Frame list without payloads: [{ts, bytes, age_seconds}]."""
        with self._lock:
            self._evict()
            now = self.clock()
            return [{"ts": ts, "bytes": len(frame),
                     "age_seconds": round(now - ts, 3)}
                    for ts, frame in self.frames]

    def frame_at(self, index):
        """Frame by index (negative counts from newest), or None."""
        if not self.enabled or isinstance(index, bool) \
                or not isinstance(index, int):
            return None
        with self._lock:
            self._evict()
            if not self.frames:
                return None
            try:
                return self.frames[index][1]
            except IndexError:
                return None

# ---------- 15. Speculative reversible steps ----------
class SpeculativeQueue:
    """Start reversible prep steps before the instruction is complete;
    '不对/算了' cancels everything not yet executed. Irreversible steps
    never run speculatively."""
    CANCEL_PHRASES = ("不对", "算了", "停", "不要了")

    def __init__(self, execute):
        self.execute = execute
        self.pending = []    # (step, reversible)
        self.executed = []

    def add(self, step, reversible):
        self.pending.append((step, reversible))
        return len(self.pending)

    def run_reversible_now(self):
        """Execute only reversible pending steps; keep the rest queued."""
        results, remaining = [], []
        for step, reversible in self.pending:
            if reversible:
                results.append(self.execute(step))
                self.executed.append(step)
            else:
                remaining.append((step, reversible))
        self.pending = remaining
        return results

    def confirm_all(self):
        results = [self.execute(step) for step, _ in self.pending]
        self.executed.extend(step for step, _ in self.pending)
        self.pending = []
        return results

    def on_user_speech(self, text):
        if any(p in text for p in self.CANCEL_PHRASES):
            cancelled = len(self.pending)
            self.pending = []
            return {"cancelled": cancelled, "executed_kept": len(self.executed)}
        return {"cancelled": 0}

# ---------- 19. Deploy + rollback ----------
class Deployer:
    """Deploy a source dir onto a target dir with timestamped backup of the
    old version, a VERSION stamp, and one-step rollback to the newest backup.

    Deploy copies the FULL tree recursively (core/ included -- the old
    top-level-only copy silently shipped a stale/missing core). Runtime
    state and secrets are never copied from source, never overwritten in
    target, and never written into backups (a backup must not become a
    second copy of the master key). Stale code files removed from the
    source are removed from the target; preserved/runtime files stay.
    Rollback stages the restore beside the target and swaps by rename,
    so a failed copy never leaves the target deleted (the old code
    rmtree'd the target before copying the backup back)."""
    PRESERVE = ("config.json", "agent-key.txt")
    # Backups must never carry secrets (audit P0-2: a backup dir
    # under a whitelist root exposed the old master key). These
    # names are excluded from backup, deploy-copy and rollback.
    SECRET_NAMES = {"agent-key.txt", ".agent-key-cache",
                    ".agent-pin-cache", "agent-bound-keys.json",
                    "agent-pairing.json", "agent-audit.jsonl",
                    "agent-index.db", "bridge-key.txt", "config.json",
                    "config.json.last-good", ".env",
                    "agent-tasks.json"}
    SECRET_SUFFIXES = (".key", ".pem")

    @classmethod
    def _secret_ignore(cls, dirpath, names):
        return [n for n in names
                if n in cls.SECRET_NAMES
                or n.lower().endswith(cls.SECRET_SUFFIXES)
                or n.startswith(".agent-") and n.endswith("-cache")]
    # live runtime state: keep in target, exclude from source copy & backup
    RUNTIME = ("config.json", "agent-key.txt", "agent-pairing.json",
               "agent-bound-keys.json", "agent-audit.jsonl",
               "agent-tasks.json",
               "agent-actions.log", "agent-index.db", ".agent-key-cache",
               ".agent-pin-cache", "launcher.lock", "watchdog-alert.log",
               "alert-webhook.txt", "ocr-tmp.png")
    SKIP_DIRS = ("__pycache__", ".git", ".venv-test", "workspace")
    SKIP_SUFFIXES = (".pyc", ".pyo", ".log")

    def __init__(self, target, clock=time.time):
        self.target, self.clock = target, clock

    def _stamp(self):
        return time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))

    def backups(self):
        parent = os.path.dirname(os.path.abspath(self.target))
        base = os.path.basename(os.path.abspath(self.target))
        if not os.path.isdir(parent):
            return []
        return sorted(os.path.join(parent, d) for d in os.listdir(parent)
                      if d.startswith(base + ".bak-")
                      and os.path.isdir(os.path.join(parent, d)))

    def _skip(self, rel):
        parts = rel.split(os.sep)
        if any(p in self.SKIP_DIRS for p in parts[:-1]):
            return True
        name = parts[-1]
        return (name in self.RUNTIME or name in self.PRESERVE
                or name in self.SECRET_NAMES
                or name.lower().endswith(self.SECRET_SUFFIXES)
                or name.endswith(self.SKIP_SUFFIXES)
                or ".bak-" in name or ".pre-rollback-" in name)

    def _tree_files(self, root):
        out = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in self.SKIP_DIRS]
            for name in filenames:
                rel = os.path.relpath(os.path.join(dirpath, name), root)
                if not self._skip(rel):
                    out.append(rel)
        return sorted(out)

    def deploy(self, source, version):
        if not os.path.isdir(source):
            return {"ok": False, "error": "source_not_found"}
        backup = None
        if os.path.isdir(self.target) and os.listdir(self.target):
            backup = f"{self.target}.bak-{self._stamp()}"
            os.makedirs(backup)
            for rel in self._tree_files(self.target):
                dst = os.path.join(backup, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(os.path.join(self.target, rel), dst)
            ver = os.path.join(self.target, "VERSION")
            if os.path.exists(ver):
                shutil.copy2(ver, os.path.join(backup, "VERSION"))
        os.makedirs(self.target, exist_ok=True)
        copied = []
        for rel in self._tree_files(source):
            dst = os.path.join(self.target, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(source, rel), dst)
            copied.append(rel)
        # remove stale code files that the new version no longer ships
        removed = []
        keep = set(copied) | {"VERSION"}
        for rel in self._tree_files(self.target):
            if rel not in keep:
                os.remove(os.path.join(self.target, rel))
                removed.append(rel)
        with open(os.path.join(self.target, "VERSION"), "w", encoding="utf-8") as f:
            json.dump({"version": version, "deployed_at": self.clock(),
                       "backup": backup}, f, ensure_ascii=False)
        return {"ok": True, "version": version, "backup": backup,
                "copied": copied, "removed": removed}

    def rollback(self):
        backs = self.backups()
        if not backs:
            return {"ok": False, "error": "no_backup"}
        newest = backs[-1]
        preserved = {}
        for name in self.RUNTIME:  # live config/key/state survive rollback
            p = os.path.join(self.target, name)
            if os.path.isfile(p):
                preserved[name] = open(p, "rb").read()
        # Stage beside the target first; only swap once the copy is whole.
        staging = f"{self.target}.rollback-tmp-{self._stamp()}"
        try:
            shutil.copytree(newest, staging,
                            ignore=self._secret_ignore)
            for name, data in preserved.items():
                with open(os.path.join(staging, name), "wb") as f:
                    f.write(data)
        except Exception as e:
            shutil.rmtree(staging, ignore_errors=True)
            return {"ok": False, "error": f"rollback_stage_failed:{e}",
                    "target_untouched": True}
        aside = None
        if os.path.isdir(self.target):
            aside = f"{self.target}.pre-rollback-{self._stamp()}"
            os.rename(self.target, aside)  # kept, never deleted here
        try:
            os.rename(staging, self.target)
        except Exception as e:
            if aside and not os.path.exists(self.target):
                os.rename(aside, self.target)  # put the live dir back
            return {"ok": False, "error": f"rollback_swap_failed:{e}"}
        return {"ok": True, "restored_from": newest,
                "previous_kept_at": aside}

    def current_version(self):
        p = os.path.join(self.target, "VERSION")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f).get("version")
        return None

# ---------- 20. On-machine acceptance checks ----------
class Acceptance:
    """checks: name -> callable()->(status, detail), status in
    pass/fail/pending_real_machine. Windows-only checks return pending
    off-Windows instead of pretending to pass."""
    def __init__(self, checks):
        self.checks = checks

    def run(self):
        results = {}
        for name, fn in self.checks.items():
            try:
                status, detail = fn()
            except Exception as e:
                status, detail = "fail", f"{e.__class__.__name__}:{e}"
            results[name] = {"status": status, "detail": str(detail)}
        summary = {s: sum(1 for r in results.values() if r["status"] == s)
                   for s in ("pass", "fail", "pending_real_machine")}
        return {"ok": summary["fail"] == 0, "summary": summary, "checks": results}

def windows_only(name):
    def _check():
        if os.name != "nt":
            return "pending_real_machine", f"{name}: 需在 Y9000P 实机验证"
        return "pending_real_machine", f"{name}: 实机探针待接入"
    return _check

def default_acceptance(agent_url=None, key=None):
    """Standard checklist; HTTP checks run anywhere, Windows checks pending."""
    def http(path):
        def _check():
            if not agent_url:
                return "pending_real_machine", "未提供代理地址"
            import urllib.request
            req = urllib.request.Request(agent_url + path,
                                         headers={"X-Key": key or ""})
            with urllib.request.urlopen(req, timeout=5) as r:
                return ("pass" if r.status == 200 else "fail"), f"{path} -> {r.status}"
        return _check
    return Acceptance({
        "agent_health": http("/health"),
        "selfcheck_endpoint": http("/selfcheck"),
        "metrics_endpoint": http("/metrics"),
        "pointer_hook": windows_only("低层鼠标钩子/不抢鼠标"),
        "stop_hotkey_hook": windows_only("双击Esc停止钩子"),
        "elevation_probe": windows_only("提权窗口检测"),
        "floatball_display": windows_only("状态小浮标真实显示"),
        "click_chain_flaui": windows_only("FlaUI点击链+核对guard"),
        "dpi_scaling": windows_only("DPI缩放坐标实测"),
    })

# ---------- 22. Watchdog self-heal ----------
class Watchdog:
    """health()->bool, start()->None, alert(msg) injectable (Server酱 on the
    real machine). Restarts after `fail_threshold` consecutive failures;
    alerts after `alert_after` restarts inside the window."""
    def __init__(self, health, start, alert=None, fail_threshold=2,
                 alert_after=3, clock=time.time):
        self.health, self.start = health, start
        self.alert = alert or (lambda msg: None)
        self.fail_threshold, self.alert_after, self.clock = fail_threshold, alert_after, clock
        self.consecutive_fails = 0
        self.restarts = []  # timestamps

    def tick(self):
        if self.health():
            self.consecutive_fails = 0
            return {"action": "none", "healthy": True}
        self.consecutive_fails += 1
        if self.consecutive_fails < self.fail_threshold:
            return {"action": "wait", "healthy": False,
                    "fails": self.consecutive_fails}
        # start() may return False when throttled by restart backoff:
        # keep the failure count so the next tick retries, instead of
        # counting a restart that never happened and starting the
        # fail count over (that turned a 20s throttle into ~90s
        # crash-loop recovery on Y9000P).
        if self.start() is False:
            return {"action": "suppressed", "healthy": False,
                    "fails": self.consecutive_fails}
        self.consecutive_fails = 0
        self.restarts.append(self.clock())
        self.restarts = [t for t in self.restarts
                         if self.clock() - t < 3600]
        recent = self.restarts
        alerted = False
        if len(recent) >= self.alert_after:
            self.alert(f"Muse PC Agent 1小时内已重启{len(recent)}次，请检查")
            alerted = True
        return {"action": "restart", "healthy": False, "alerted": alerted,
                "restarts_last_hour": len(recent)}

# ---------- 25. Undo stack ----------
class UndoStack:
    """Reversible actions record their inverse; irreversible ones are
    flagged red and refused entry (caller must confirm them separately)."""
    IRREVERSIBLE = {"send", "delete_permanent", "pay", "format", "shutdown"}

    def __init__(self, execute, max_depth=50):
        self.execute, self.max_depth = execute, max_depth
        self.stack = []
        self._lock = threading.Lock()

    def record(self, action, inverse):
        if action.get("type") in self.IRREVERSIBLE or inverse is None:
            return {"ok": False, "error": "irreversible_not_undoable",
                    "flag": "red", "type": action.get("type")}
        with self._lock:
            self.stack.append({"action": action, "inverse": inverse})
            del self.stack[:-self.max_depth]
            return {"ok": True, "depth": len(self.stack)}

    def peek(self):
        """Top item copy without claiming it (governance pre-checks)."""
        with self._lock:
            if not self.stack:
                return None
            item = self.stack[-1]
            return {"action": dict(item["action"]),
                    "inverse": dict(item["inverse"])}

    def pop_top(self):
        with self._lock:
            return self.stack.pop() if self.stack else None

    def undo(self):
        with self._lock:  # claim the item atomically; run inverse unlocked
            if not self.stack:
                return {"ok": False, "error": "nothing_to_undo"}
            item = self.stack.pop()
        return {"ok": True, "undone": item["action"].get("type"),
                "result": self.execute(item["inverse"])}

    @property
    def depth(self):
        return len(self.stack)

def inverse_for(action, previous_content=None):
    """Derive inverse for common reversible actions, else None."""
    t = action.get("type")
    if t == "write" and previous_content is not None:
        return {"type": "write", "path": action["path"], "content": previous_content}
    if t == "clipboard_set" and previous_content is not None:
        return {"type": "clipboard_set", "text": previous_content}
    return None

# ---------- 26. Performance metrics ----------
class Metrics:
    """Action latency / success rate / today's count. snapshot() is the
    dict the control center reads (via agent /metrics endpoint)."""
    def __init__(self, clock=time.time, max_samples=500):
        self.clock = clock
        self.samples = deque(maxlen=max_samples)  # (ts, type, ok, latency_ms)
        self._lock = threading.Lock()
        self._current = []   # [(label, start_ts)] 栈，宏子步嵌套时看栈顶
        self._recent = deque(maxlen=5)  # {label, ok, ts, latency_ms}

    def begin(self, label):
        with self._lock:
            self._current.append((str(label)[:80], self.clock()))

    def end(self, ok, latency_ms):
        with self._lock:
            label = self._current.pop()[0] if self._current else "执行中"
            self._recent.append({"label": label, "ok": bool(ok),
                                 "ts": self.clock(),
                                 "latency_ms": round(float(latency_ms), 1)})

    def record(self, action_type, ok, latency_ms):
        with self._lock:
            self.samples.append((self.clock(), action_type, bool(ok),
                                 float(latency_ms)))

    def snapshot(self):
        with self._lock:
            samples = list(self.samples)  # iterate a copy, not the live deque
        today = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        todays = [s for s in samples
                  if time.strftime("%Y-%m-%d", time.localtime(s[0])) == today]
        lat = sorted(s[3] for s in samples)
        def pct(p):
            if not lat:
                return None
            return round(lat[min(len(lat) - 1, int(len(lat) * p))], 1)
        total = len(samples)
        ok_count = sum(1 for s in samples if s[2])
        with self._lock:
            current = ({"label": self._current[-1][0],
                        "elapsed_s": round(self.clock() - self._current[-1][1], 1)}
                       if self._current else None)
            recent = list(reversed(self._recent))
        return {"today_count": len(todays), "total_sampled": total,
                "current": current, "recent": recent,
                "success_rate": round(ok_count / total, 4) if total else None,
                "latency_ms": {"p50": pct(0.5), "p95": pct(0.95),
                               "max": round(lat[-1], 1) if lat else None}}

def _basename(path):
    if not isinstance(path, str) or not path:
        return ""
    return path.replace("\\", "/").rstrip("/").split("/")[-1][:60]


def action_label(action):
    """动作 → 人话描述（浮标/详情用）。只含动作类型与目标名称，
    绝不含文件内容、命令文本、输入文本、剪贴板内容（审计原则不变）。"""
    if not isinstance(action, dict):
        return "执行中"
    t = action.get("type")
    name = _basename(action.get("path", ""))
    if t == "write":
        return f"写文件：{name}" if name else "写文件"
    if t == "read":
        return f"读文件：{name}" if name else "读文件"
    if t == "list":
        return f"列目录：{name}" if name else "列目录"
    if t in ("upload_chunk", "download_chunk"):
        return f"传文件：{name}" if name else "传文件"
    if t == "exec":
        return "执行命令中"
    if t == "launch":
        app = _basename(action.get("app", ""))
        return f"启动：{app}" if app else "启动程序"
    if t == "ui_click":
        target = action.get("name") or action.get("label") or ""
        window = action.get("window") or action.get("window_title") or ""
        target = str(target)[:40] if isinstance(target, str) else ""
        window = str(window)[:40] if isinstance(window, str) else ""
        if window and target:
            return f"点击：{window} {target}"
        return f"点击：{target}" if target else "点击界面"
    if t == "ui_tree":
        return "查看界面结构"
    if t == "ui_windows":
        return "查看窗口列表"
    if t == "ui_wait":
        return "等待界面元素"
    if t == "ui_minimize":
        return "最小化窗口"
    if t == "gui":
        return "操作界面"
    if t == "screenshot":
        return "截图"
    if t == "ocr":
        return "识别屏幕文字"
    if t == "clipboard_get":
        return "读取剪贴板"
    if t == "clipboard_set":
        return "写入剪贴板"
    if t == "macro":
        return "执行宏"
    if t == "wechatide":
        return "操作微信开发者工具"
    return "执行中"


# ---------- 29. Push-to-talk interface (default off) ----------
class PushToTalk:
    """State machine only: recorder/ASR injected, no real mic/ASR wired.
    Disabled by default; enabling is the user's explicit choice (⚠️)."""
    def __init__(self, recorder=None, asr=None, on_text=None, enabled=False):
        self.recorder = recorder or (lambda start: b"")
        self.asr = asr or (lambda audio: "")
        self.on_text = on_text or (lambda text: None)
        self.enabled = enabled
        self.state = "idle"  # idle | recording

    def press(self):
        if not self.enabled:
            return {"ok": False, "error": "push_to_talk_disabled"}
        if self.state != "idle":
            return {"ok": False, "error": "already_recording"}
        self.recorder(True)
        self.state = "recording"
        return {"ok": True, "state": self.state}

    def release(self):
        if self.state != "recording":
            return {"ok": False, "error": "not_recording"}
        audio = self.recorder(False)
        self.state = "idle"
        text = self.asr(audio)
        if text:
            self.on_text(text)
        return {"ok": True, "text": text}

    def cancel(self):
        if self.state == "recording":
            self.recorder(False)
            self.state = "idle"
        return {"ok": True, "state": self.state}

# ---------- 30. Macro record / replay ----------
class MacroRecorder:
    """Record action dicts (with inter-step delay), save/load JSON, replay
    through an injected executor preserving order and params."""
    def __init__(self, clock=time.time):
        self.clock = clock
        self.steps = []
        self._last_ts = None
        self.recording = False

    def start(self):
        self.steps, self.recording, self._last_ts = [], True, self.clock()

    def record(self, action):
        if not self.recording:
            return False
        now = self.clock()
        delay = round(now - self._last_ts, 3) if self._last_ts else 0
        self._last_ts = now
        self.steps.append({"delay": delay, "action": dict(action)})
        return True

    def stop(self):
        self.recording = False
        return list(self.steps)

    def save(self, path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.steps, f, ensure_ascii=False, indent=2)

    @staticmethod
    def load(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def replay(steps, execute, sleep=lambda s: None, speed=1.0):
        results = []
        for step in steps:
            if step.get("delay"):
                sleep(step["delay"] / speed)
            results.append(execute(dict(step["action"])))
        return results

# ---------- 31. Clipboard / file bridge ----------
class Bridge:
    """Text/file transfer payloads with size cap + sha256 checksum.
    Transport is injected; here payloads are produced/consumed locally so
    both ends can be simulated. Real transport = agent HTTP on the PC."""
    def __init__(self, max_bytes=10 * 1024 * 1024):
        self.max_bytes = max_bytes

    def pack_text(self, text):
        data = text.encode("utf-8")
        return self._pack("text", data)

    def pack_file(self, path):
        with open(path, "rb") as f:
            data = f.read()
        payload = self._pack("file", data)
        payload["name"] = os.path.basename(path)
        return payload

    def _pack(self, kind, data):
        if len(data) > self.max_bytes:
            return {"ok": False, "error": "too_large",
                    "size": len(data), "max": self.max_bytes}
        return {"ok": True, "kind": kind, "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "data_b64": base64.b64encode(data).decode()}

    def unpack(self, payload):
        if not payload.get("ok"):
            return payload
        data = base64.b64decode(payload["data_b64"])
        if len(data) > self.max_bytes:
            return {"ok": False, "error": "too_large"}
        if hashlib.sha256(data).hexdigest() != payload.get("sha256"):
            return {"ok": False, "error": "checksum_mismatch"}
        if payload["kind"] == "text":
            return {"ok": True, "kind": "text", "text": data.decode("utf-8")}
        return {"ok": True, "kind": "file", "name": payload.get("name"),
                "data": data}
