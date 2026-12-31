#!/usr/bin/env python3
"""Muse PC Suite launcher: one entry, single instance, clean shutdown.

Double-click MusePCSuite.exe -> first-run setup (key/config/Tailscale)
-> agent + control center (+ tray if available) -> closing launcher
terminates children. Windows default minimized/background for agent;
control center is the visible face. Zero password.
"""
import json, os, signal, subprocess, sys, time, urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import first_run


class SingleInstance:
    """Lock-file single instance (msvcrt on Windows, fcntl elsewhere)."""
    def __init__(self, lock_path):
        self.lock_path = lock_path
        self._fh = None

    def acquire(self):
        os.makedirs(os.path.dirname(self.lock_path) or ".", exist_ok=True)
        fh = open(self.lock_path, "a+")
        try:
            if sys.platform.startswith("win"):
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        fh.seek(0); fh.truncate()
        fh.write(str(os.getpid())); fh.flush()
        self._fh = fh
        return True

    def release(self):
        if self._fh:
            try:
                if sys.platform.startswith("win"):
                    import msvcrt
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            self._fh.close()
            self._fh = None


def child_commands(frozen=None, exe_dir=None, python=None):
    """Commands for agent / center / tray in frozen (exe) or dev mode."""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    exe_dir = exe_dir or (os.path.dirname(sys.executable) if frozen else BASE)
    python = python or sys.executable
    if frozen:
        # Each exe ships in its own subdir with its own _internal:
        # merging four PyInstaller onedir trees into one folder let
        # later copies clobber earlier ones' runtime files and the
        # agent exe never started on the CI runner. Fall back to
        # same-dir for pre-split installs.
        def _exe(sub, name):
            p = os.path.join(exe_dir, sub, name)
            return p if os.path.exists(p) else os.path.join(exe_dir, name)
        return {
            "agent": [_exe("agent", "MusePCAgent.exe")],
            "center": [_exe("center", "MusePCCenter.exe")],
            "watchdog": [_exe("watchdog", "MusePCWatchdog.exe")],
            "tray": None,  # control center provides the tray icon
        }
    center_app = os.path.join(BASE, "..", "muse-pc-center", "app.py")
    if not os.path.exists(center_app):  # staging layout: ../center/app.py
        center_app = os.path.join(BASE, "..", "center", "app.py")
    return {
        "agent": [python, os.path.join(BASE, "agent.py")],
        "center": [python, center_app],
        "watchdog": [python, os.path.join(BASE, "watchdog.py")],
        "tray": [python, os.path.join(BASE, "tray.py")],
    }


def build_env(info, base_env=None):
    env = dict(os.environ if base_env is None else base_env)
    env["MUSE_AGENT_CONFIG"] = info["config_file"]
    env["MUSE_AGENT_DIR"] = info["data_dir"]
    env["MUSE_AGENT_URL"] = info["address"]
    env["MUSE_AGENT_KEY_FILE"] = info["key_file"]
    env["MUSE_AGENT_LOG_FILE"] = os.path.join(info["data_dir"], "agent-actions.log")
    # Canonical name is the one center/config.py reads; the old
    # MUSE_CENTER_* spelling stays as an alias so older centers and
    # user scripts keep working.
    projects = os.path.join(info["data_dir"], "projects.json")
    env["MUSE_PC_PROJECTS_FILE"] = projects
    env["MUSE_CENTER_PROJECTS_FILE"] = projects
    return env


def spawn(cmd, log_path, env, minimized=False):
    log = open(log_path, "ab")
    kw = {"env": env, "stdout": log, "stderr": subprocess.STDOUT,
          "stdin": subprocess.DEVNULL}
    if sys.platform.startswith("win"):
        # CREATE_NO_WINDOW alone: adding STARTUPINFO SW_SHOWMINNOACTIVE
        # hung Popen on the GitHub Windows runner (CI smoke, agent.log
        # created, child never spawned).
        kw["creationflags"] = (subprocess.CREATE_NO_WINDOW
                               | subprocess.CREATE_NEW_PROCESS_GROUP
                               ) if minimized else 0
    kw["close_fds"] = True
    return subprocess.Popen(cmd, **kw)


def terminate_children(children, timeout=5):
    for p in children:
        if p.poll() is None:
            p.terminate()
    deadline = time.time() + timeout
    for p in children:
        try:
            p.wait(timeout=max(0, deadline - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()


def _smoke_log(info, msg):
    try:
        with open(os.path.join(info["data_dir"], "launcher.log"),
                  "a", encoding="utf-8") as f:
            f.write(f"smoke {msg}\n")
    except OSError:
        pass


def _direct_open(req, timeout):
    # Never route loopback/Tailscale health checks through a system
    # proxy: urllib honours env AND Windows registry proxy settings,
    # and a dead proxy makes urlopen hang past its timeout on the
    # GitHub Windows runner (CI smoke: spawned, then 240s silence).
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


def agent_health(info, timeout=3):
    try:
        key = open(info["key_file"], encoding="utf-8").read().strip()
        req = urllib.request.Request(info["address"] + "/health",
                                     headers={"X-Key": key})
        with _direct_open(req, timeout) as r:
            return r.status == 200
    except Exception:
        return False


def shutdown_agent(info):
    """Ask the agent to exit via its admin endpoint. Needed because a
    watchdog-restarted agent is not our child process any more, so
    terminate_children alone would orphan it."""
    try:
        key = open(info["key_file"], encoding="utf-8").read().strip()
        req = urllib.request.Request(info["address"] + "/admin/shutdown",
                                     data=b"{}", method="POST",
                                     headers={"X-Key": key,
                                              "Content-Type": "application/json"})
        _direct_open(req, 3)
        return True
    except Exception:
        return False


def wait_health(info, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if agent_health(info):
            return True
        time.sleep(0.5)
    return False


def monitor_exit_reason(named, watchdog_on):
    """None = keep running. With the watchdog on, a dead agent is the
    watchdog's job to restart, so the launcher stays up; it exits when
    the center closes (or, headless, only via Ctrl+C). A dead watchdog
    is respawned by the launcher loop, NOT an exit reason: exiting
    used to shut the agent down too, so one watchdog crash took the
    whole suite with it. Without the watchdog, agent death ends the
    launcher (old behavior)."""
    agent, center, watchdog = (named.get("agent"), named.get("center"),
                               named.get("watchdog"))
    if center is not None and center.poll() is not None:
        return "控制中心已关闭，启动器收尾。"
    if not watchdog_on and agent is not None and agent.poll() is not None:
        return "agent 已退出，启动器收尾。"
    return None


def _say(msg):
    try:
        print(msg, flush=True)
    except Exception:
        pass


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    smoke = "--smoke" in argv  # clean-env self-check: no wizard/center,
    # spawn agent+watchdog, verify health, kill agent, verify the
    # watchdog brings it back, then shut everything down. Exit 0/1.
    info = first_run.run_first_run()
    if smoke:
        try:
            with open(os.path.join(info["data_dir"], "launcher.log"),
                      "a", encoding="utf-8") as f:
                f.write(f"first_run done {info['address']}\n")
        except OSError:
            pass
    lock = SingleInstance(os.path.join(info["data_dir"], "launcher.lock"))
    if not lock.acquire():
        _say("Muse PC Suite 已在运行（单实例锁），本次启动退出。")
        return 2
    children, named = [], {}
    watchdog_on = "--no-watchdog" not in argv
    try:
        if (info["first_run"] and not smoke and "--no-wizard" not in argv
                and "--headless" not in argv):
            exe = sys.executable if getattr(sys, "frozen", False) else None
            if not first_run.show_wizard(info, exe_path=exe):
                return 0
        cmds = child_commands()
        env = build_env(info)
        env["MUSE_AGENT_CMD_JSON"] = json.dumps(cmds["agent"])
        env.setdefault("PYTHONUNBUFFERED", "1")
        if smoke:
            env.setdefault("MUSE_WATCHDOG_INTERVAL", "2")
            env.setdefault("MUSE_WATCHDOG_GRACE", "5")
        named["agent"] = spawn(cmds["agent"],
                               os.path.join(info["data_dir"], "agent.log"),
                               env, minimized=True)
        children.append(named["agent"])
        if watchdog_on and cmds.get("watchdog"):
            named["watchdog"] = spawn(
                cmds["watchdog"],
                os.path.join(info["data_dir"], "watchdog.log"),
                env, minimized=True)
            children.append(named["watchdog"])
        else:
            watchdog_on = False
        if not smoke and "--no-center" not in argv and cmds["center"]:
            named["center"] = spawn(cmds["center"],
                                    os.path.join(info["data_dir"], "center.log"), env)
            children.append(named["center"])
        if "--with-tray" in argv and cmds["tray"]:
            named["tray"] = spawn(cmds["tray"],
                                  os.path.join(info["data_dir"], "tray.log"),
                                  env, minimized=True)
            children.append(named["tray"])
        if smoke:
            try:
                with open(os.path.join(info["data_dir"], "launcher.log"),
                          "a", encoding="utf-8") as f:
                    f.write(f"spawned agent={named['agent'].pid} "
                            f"watchdog_on={watchdog_on}\n")
            except OSError:
                pass
        _say(first_run.info_text(info))
        if smoke:
            if not wait_health(info, timeout=90):
                _smoke_log(info, "health FAIL agent_poll="
                           f"{named['agent'].poll()}")
                _say("SMOKE FAIL: agent health 未通过")
                return 1
            _smoke_log(info, "health OK")
            _say("SMOKE agent health OK")
            if watchdog_on:
                named["agent"].terminate()
                named["agent"].wait(timeout=10)
                if not wait_health(info, timeout=60):
                    _smoke_log(info, "watchdog FAIL")
                    _say("SMOKE FAIL: 看门狗未把 agent 拉回来")
                    return 1
                _smoke_log(info, "watchdog OK")
                _say("SMOKE watchdog 自愈 OK")
            _say("SMOKE OK")
            return 0
        _say("Muse PC Suite 运行中，Ctrl+C 或关闭窗口退出并回收子进程。"
              + ("（看门狗已启用，agent 异常退出会自动重启）"
                 if watchdog_on else ""))
        watchdog_respawn_at = 0.0
        while True:
            reason = monitor_exit_reason(named, watchdog_on)
            if reason:
                _say(reason)
                break
            if (watchdog_on and named.get("watchdog") is not None
                    and named["watchdog"].poll() not in (None, 3)
                    and time.time() >= watchdog_respawn_at):
                # Watchdog died: respawn it. Exit code 3 = single-
                # instance lock held by a standalone watchdog that
                # already supervises; respawning would just exit
                # again, so leave that one in charge.
                _say("watchdog 已退出，启动器重新拉起。")
                named["watchdog"] = spawn(
                    cmds["watchdog"],
                    os.path.join(info["data_dir"], "watchdog.log"),
                    env, minimized=True)
                children.append(named["watchdog"])
                watchdog_respawn_at = time.time() + 30
            time.sleep(0.5)
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        # Stop the watchdog first so it cannot restart the agent while
        # we are shutting down, then ask the (possibly restarted)
        # agent to exit, then reap our own children.
        if named.get("watchdog") is not None:
            terminate_children([named["watchdog"]], timeout=3)
        # A watchdog-respawned agent may still be binding when we ask
        # it to shut down; retry briefly so smoke leaves no orphan.
        for _ in range(5):
            if shutdown_agent(info):
                break
            time.sleep(1)
        terminate_children(children)
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
