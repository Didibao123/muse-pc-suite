#!/usr/bin/env python3
"""Watchdog: keep Muse PC Agent alive; restart if health fails.

Started by launcher.py by default (exe and source mode alike) or
standalone via the Startup shortcut. Paths/commands come from the
environment the launcher sets (MUSE_AGENT_URL / MUSE_AGENT_KEY_FILE /
MUSE_AGENT_DIR / MUSE_AGENT_CMD_JSON); standalone runs fall back to
config.json + agent-key.txt beside this file.

Restart-loop root cause fixed 2026-12-31 (Y9000P: 126 restarts/hour
while the agent was healthy): the probe target was resolved ONCE at
watchdog startup. When the agent's bind_host/port/key later changed
(e.g. 127.0.0.1 -> Tailscale IP), the watchdog probed a dead address
forever and spawned a duplicate agent every cycle; each duplicate
died on bind, silently (no log redirect). Fixes:
  * re-resolve config/env on EVERY probe; try config URL, env URL and
    loopback as candidates -- healthy on any of them = healthy;
  * HTTP 401 counts as "agent alive, key mismatch": never restart
    for that (a restart cannot fix the watchdog's own stale key);
  * faster detection: 1.5s interval, 0.7s probe timeout, 2 failures
    (kill-to-recovery target <10s; crash-loop retry was ~90s);
  * restart backoff (0/5/10/20/40/60s) that does not lose the
    restart: a throttled attempt keeps the failure count so the
    next tick retries instead of starting the count over;
  * single-instance lock (launcher + Startup shortcut must not run
    two watchdogs) and real logging to watchdog.log, with spawned
    agents' stdout/stderr appended to agent-watchdog.log so bind
    failures are visible instead of vanishing into pythonw.

Alerts after repeated restarts by appending to watchdog-alert.log in
the data dir and POSTing to a webhook URL in alert-webhook.txt if
that file exists (no webhook configured = log only).

  python watchdog.py           # loop (launcher spawns this)
  python watchdog.py --check   # one health probe, exit 0/1
Interval: MUSE_WATCHDOG_INTERVAL seconds (default 1.5).
"""
import json, os, subprocess, sys, time, urllib.error, urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
try:
    from core.ops import Watchdog
except Exception:
    Watchdog = None


def _dedupe(items):
    out = []
    for it in items:
        if it and it not in out:
            out.append(it)
    return out


def resolve(env=None, base=None, frozen=None, exe_dir=None):
    """Where to probe, with which key, and how to (re)start the agent.

    Called fresh on every probe: config.json is the agent's own source
    of truth for bind_host/port/key_file, so it wins over a possibly
    stale launcher env URL; both (plus loopback) stay as probe
    candidates so a bind change in either direction cannot make a
    healthy agent look dead."""
    env = os.environ if env is None else env
    base = BASE if base is None else base
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    exe_dir = exe_dir or (os.path.dirname(sys.executable) if frozen else base)
    data_dir = env.get("MUSE_AGENT_DIR") or base
    cfg_path = env.get("MUSE_AGENT_CONFIG") or os.path.join(base, "config.json")
    cfg, config_url, port = {}, None, 8101
    try:
        with open(cfg_path, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        port = int(cfg.get("port") or 8101)
        if cfg.get("bind_host"):
            config_url = f"http://{cfg['bind_host']}:{port}"
    except Exception:
        pass
    env_url = (env.get("MUSE_AGENT_URL") or "").rstrip("/") or None
    urls = _dedupe([config_url, env_url, f"http://127.0.0.1:{port}"])
    key_files = _dedupe([env.get("MUSE_AGENT_KEY_FILE"),
                         cfg.get("key_file"),
                         os.path.join(base, "agent-key.txt"),
                         os.path.join(data_dir, "agent-key.txt")])
    cmd = None
    if env.get("MUSE_AGENT_CMD_JSON"):
        try:
            cmd = json.loads(env["MUSE_AGENT_CMD_JSON"])
        except Exception:
            cmd = None
    if not cmd:
        if frozen:
            cand = os.path.join(exe_dir, "..", "agent",
                                "MusePCAgent.exe")
            cmd = [os.path.normpath(cand) if os.path.exists(cand)
                   else os.path.join(exe_dir, "MusePCAgent.exe")]
        else:
            py = sys.executable.replace("python.exe", "pythonw.exe")
            cmd = [py, os.path.join(base, "agent.py")]
    try:
        interval = max(0.5, float(env.get("MUSE_WATCHDOG_INTERVAL", "1.5")))
    except ValueError:
        interval = 1.5
    return {"url": urls[0], "urls": urls, "key_file": key_files[0],
            "key_files": key_files, "data_dir": data_dir,
            "agent_cmd": cmd, "interval": interval}


def _read_keys(cfg):
    keys = []
    for path in cfg.get("key_files") or [cfg["key_file"]]:
        try:
            k = open(path, encoding="utf-8").read().strip()
        except Exception:
            continue
        if k and k not in keys:
            keys.append(k)
    return keys


def health_detail(cfg, timeout=None):
    """-> (state, detail); state: 'ok' | 'auth' | 'down'.

    'auth' = something answered 401 on a candidate URL: the agent is
    alive but none of our keys match. Restarting cannot fix that and
    only creates bind-failing duplicates, so callers treat it as up
    and log it instead."""
    if timeout is None:
        try:
            timeout = max(0.1, float(os.environ.get(
                "MUSE_WATCHDOG_HEALTH_TIMEOUT", "0.7")))
        except ValueError:
            timeout = 0.7
    keys = _read_keys(cfg) or [""]
    auth_url = None
    for url in cfg.get("urls") or [cfg["url"]]:
        for key in keys:
            req = urllib.request.Request(url + "/health",
                                         headers={"X-Key": key})
            try:
                # Direct only: system proxy must not eat loopback probes
                # (same CI-smoke hang as launcher.agent_health).
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}))
                with opener.open(req, timeout=timeout) as r:
                    if r.status == 200:
                        return "ok", url
            except urllib.error.HTTPError as e:
                if e.code == 401:
                    auth_url = url
                    continue  # try next key, then next URL
            except Exception:
                break  # connection-level failure: next URL
    if auth_url:
        return "auth", auth_url
    return "down", ",".join(cfg.get("urls") or [cfg["url"]])


def make_health(cfg=None, resolver=None, log=None):
    """Bool probe for core.ops.Watchdog; re-resolves config each call
    and logs state transitions (down/auth/recovered) once each."""
    state = {"last": None}

    def health():
        fresh = resolver() if resolver else cfg
        result, detail = health_detail(fresh)
        if log and result != state["last"]:
            if result == "ok" and state["last"] is not None:
                log(f"agent health recovered via {detail}")
            elif result == "down":
                log(f"agent health DOWN (probed {detail})")
            elif result == "auth":
                log(f"agent alive but key mismatch at {detail}; "
                    "not restarting (check agent-key.txt)")
        state["last"] = result
        health.last_detail = (result, detail)
        return result != "down"

    health.last_detail = (None, None)
    return health


def log_event(cfg, msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        os.makedirs(cfg["data_dir"], exist_ok=True)
        path = os.path.join(cfg["data_dir"], "watchdog.log")
        if os.path.exists(path) and os.path.getsize(path) > 1024 * 1024:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def make_start(cfg=None, env=None, resolver=None, log=None, popen=None):
    """Spawn the agent with exponential backoff between consecutive
    spawns that never reached healthy (0/5/10/20/40/60s cap). Returns
    False when throttled so the caller keeps its failure count and
    retries next tick instead of losing the restart. reset() is
    called by the health wrapper once the agent is healthy again."""
    state = {"last": 0.0, "streak": 0}
    try:
        base_delay = max(0.0, float(os.environ.get(
            "MUSE_WATCHDOG_RESTART_MIN_INTERVAL", "5")))
    except ValueError:
        base_delay = 5.0
    popen = popen or subprocess.Popen

    def start_agent():
        fresh = resolver() if resolver else cfg
        now = time.time()
        delay = 0.0 if state["streak"] == 0 else min(
            60.0, base_delay * (2 ** (state["streak"] - 1)))
        if now - state["last"] < delay:
            if log:
                log(f"restart throttled (backoff {delay:.0f}s, "
                    f"streak {state['streak']}); will retry next tick")
            return False
        state["last"] = now
        state["streak"] += 1
        kw = {"env": dict(os.environ if env is None else env),
              "stdin": subprocess.DEVNULL}
        # Spawned agent output must land somewhere readable: under
        # pythonw there is no console, so bind failures used to
        # vanish and the loop was undiagnosable.
        try:
            os.makedirs(fresh["data_dir"], exist_ok=True)
            log_fh = open(os.path.join(fresh["data_dir"],
                                       "agent-watchdog.log"), "ab")
            kw["stdout"] = log_fh
            kw["stderr"] = subprocess.STDOUT
        except Exception:
            log_fh = None
        cmd_dir = os.path.dirname(fresh["agent_cmd"][-1])
        if cmd_dir and os.path.isdir(cmd_dir):
            kw["cwd"] = cmd_dir
        if sys.platform.startswith("win"):
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            popen(fresh["agent_cmd"], **kw)
        finally:
            if log_fh:
                log_fh.close()
        if log:
            log(f"spawned agent (streak {state['streak']}): "
                f"{' '.join(map(str, fresh['agent_cmd']))}")
        return True

    def reset():
        state["streak"] = 0

    start_agent.reset = reset
    return start_agent


def make_alert(cfg=None, resolver=None):
    state = {"last": 0.0}

    def alert(msg):
        now = time.time()
        if now - state["last"] < 600:  # same alert at most every 10 min
            return
        state["last"] = now
        fresh = resolver() if resolver else cfg
        try:
            os.makedirs(fresh["data_dir"], exist_ok=True)
            with open(os.path.join(fresh["data_dir"], "watchdog-alert.log"),
                      "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
        except Exception:
            pass
        hook = os.path.join(fresh["data_dir"], "alert-webhook.txt")
        if os.path.exists(hook):
            try:
                url = open(hook, encoding="utf-8").read().strip()
                if url.startswith("https://"):
                    req = urllib.request.Request(
                        url, data=json.dumps(
                            {"title": "Muse PC Agent 看门狗告警",
                             "desp": msg}).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST")
                    urllib.request.urlopen(req, timeout=10)
            except Exception:
                pass
    return alert


class SingleInstance:
    """One watchdog per install: launcher-spawned and Startup-shortcut
    watchdogs must not both supervise (double spawns). Lock beside
    watchdog.py first (shared by both paths), data dir as fallback."""
    def __init__(self, cfg):
        self._fh = None
        self.paths = _dedupe([os.path.join(BASE, "watchdog.lock"),
                              os.path.join(cfg["data_dir"], "watchdog.lock")])

    def acquire(self):
        for path in self.paths:
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
                fh = open(path, "a+")
            except OSError:
                continue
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
                return False  # another watchdog holds it
            fh.seek(0); fh.truncate()
            fh.write(str(os.getpid())); fh.flush()
            self._fh = fh
            return True
        return True  # no lock file writable: supervise anyway


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = resolve()
    if "--check" in argv:
        result, detail = health_detail(cfg)
        print(f"watchdog health {result} {detail}")
        return 0 if result == "ok" else 1
    lock = SingleInstance(cfg)
    if not lock.acquire():
        log_event(cfg, "another watchdog already running; exiting")
        return 3
    log = lambda msg: log_event(resolve(), msg)  # noqa: E731
    start_agent = make_start(resolver=resolve, log=log)
    raw_health = make_health(resolver=resolve, log=log)

    def health():
        ok = raw_health()
        if ok:
            start_agent.reset()
        return ok

    alert = make_alert(resolver=resolve)
    log(f"watchdog started pid={os.getpid()} probe={cfg['urls']} "
        f"interval={cfg['interval']}s cmd={cfg['agent_cmd']}")
    # Startup grace: whoever spawned us may have just spawned the
    # agent; probing (and possibly double-starting) before it can
    # bind would be noise. Short: agent binds in ~1s.
    try:
        grace = max(0.0, float(os.environ.get("MUSE_WATCHDOG_GRACE", "8")))
    except ValueError:
        grace = 8.0
    time.sleep(grace)
    if Watchdog is None:  # core unavailable: minimal equivalent loop
        fails = 0
        while True:
            if health():
                fails = 0
            else:
                fails += 1
                if fails >= 2 and start_agent():
                    fails = 0
            time.sleep(resolve()["interval"])
    wd = Watchdog(health, start_agent, alert=alert,
                  fail_threshold=2, alert_after=3)
    while True:
        wd.tick()
        time.sleep(resolve()["interval"])


if __name__ == "__main__":
    raise SystemExit(main())
