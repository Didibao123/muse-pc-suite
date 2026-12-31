"""Bugfix-round regression tests (2026-12-30 free bug hunt).

Each check pins a bug found by adversarial review: macro sub-step
authorization bypass, malformed/oversized input crashing handler
threads, NaN budget poisoning, bound-key self-approval, shell
double-execution on death, unbounded logs/queues, corrupt-state
recovery. Run: python3 test_bugfix.py"""
import json, math, os, socket, sys, tempfile, threading, time
import subprocess, urllib.parse, urllib.request, urllib.error
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
tmp = tempfile.mkdtemp(prefix="agent-bugfix-")
root = os.path.join(tmp, "root"); os.makedirs(root)
with open(os.path.join(root, "hello.txt"), "w") as f:
    f.write("hi")
cfg = {
    "bind_host": "127.0.0.1", "port": 8101,
    "allowedRoots": [root],
    "permissions": {"read": True, "write": True, "shell": True,
                    "gui": True, "unsafe": False},
    "confirm_required_for": ["shell"],
    "key_file": os.path.join(tmp, "key.txt"),
    "budget": {"ledger_file": os.path.join(tmp, "budget.jsonl")},
    "bound_keys": {"store_file": os.path.join(tmp, "bound-keys.json")},
}
cfg_path = os.path.join(tmp, "config.json")
with open(cfg_path, "w", encoding="utf-8") as f:
    json.dump(cfg, f)
os.environ["MUSE_AGENT_CONFIG"] = cfg_path

import agent  # noqa: E402
from core import safety, config as cfgmod, ops  # noqa: E402
from core.shell import ShellPool, run_shell  # noqa: E402

srv = ThreadingHTTPServer(("127.0.0.1", 0), agent.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
KEY = agent.KEY
results = []
def check(name, cond, detail=""):
    results.append((name, cond))
    print(("PASS" if cond else "FAIL"), name, detail if not cond else "")

def req(method, path, key=KEY, body=None, headers=None, raw=None):
    data = raw if raw is not None else (
        json.dumps(body).encode() if body is not None else None)
    # Quote non-ASCII/backslashes (Chinese Windows username in tmp).
    path = urllib.parse.quote(path, safe="/?&=:%")
    r = urllib.request.Request(BASE + path, method=method, data=data,
        headers={"Content-Type": "application/json",
                 **({"X-Key": key} if key else {}), **(headers or {})})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            payload, code = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        payload, code = e.read(), e.code
    except Exception as e:  # dropped connection = handler crash
        return 0, {"crash": repr(e)}
    try:
        return code, json.loads(payload)
    except Exception:
        return code, payload

try:
    # ---- 1. macro sub-steps must not bypass authorization ----
    marker = os.path.join(root, "macro-ran.txt")
    s, r = req("POST", "/macro", body={"steps": [
        {"type": "exec", "cmd": f"echo ran >> '{marker}'"}]})
    check("macro shell step queued, not executed",
          s == 202 and r.get("status") == "pending_confirmation"
          and not os.path.exists(marker), f"{s} {r}")
    if s == 202:
        s2, r2 = req("POST", f"/confirmations/{r['confirmation_id']}/approve",
                     body={})
        check("approved macro executes its steps",
              s2 == 200 and os.path.exists(marker), f"{s2} {r2}")

    marker2 = os.path.join(root, "macro-unsafe.txt")
    s, r = req("POST", "/macro", body={"steps": [
        {"type": "exec", "unsafe": True,
         "cmd": f"echo ran >> '{marker2}'"}]})
    check("macro unsafe step blocked when unsafe tier off",
          s == 403 and not os.path.exists(marker2), f"{s} {r}")

    s, r = req("POST", "/macro", body={"steps": [
        {"type": "write", "path": os.path.join(tmp, "outside.txt"),
         "content": "x"}]})
    check("macro write outside roots refused before queue",
          s == 403 and not os.path.exists(os.path.join(tmp, "outside.txt")),
          f"{s} {r}")

    s, r = req("POST", "/macro", body={"steps": "not-a-list"})
    check("macro steps non-list -> 400", s == 400, f"{s} {r}")
    s, r = req("POST", "/macro", body={"steps": ["exec"]})
    check("macro step non-dict -> 400", s == 400, f"{s} {r}")
    deep = {"type": "sleep", "seconds": 0}
    for _ in range(8):
        deep = {"type": "macro", "steps": [deep]}
    s, r = req("POST", "/macro", body={"steps": [deep]})
    check("macro nesting depth capped -> 400", s == 400, f"{s} {r}")
    s, r = req("POST", "/macro", body={"steps": [
        {"type": "sleep", "seconds": "abc"}]})
    check("macro sleep bad seconds -> error not crash",
          s in (200, 400) and r.get("ok") is False, f"{s} {r}")

    # ---- 2. batch / body boundary input ----
    s, r = req("POST", "/batch", body={"actions": "nope"})
    check("batch actions non-list -> 400", s == 400, f"{s} {r}")
    s, r = req("POST", "/batch", body={"actions": ["read"]})
    check("batch item non-dict -> per-item error, no crash",
          s == 200 and r["results"][0].get("ok") is False, f"{s} {r}")
    s, r = req("POST", "/batch", body={"actions": [
        {"type": "list", "path": root}] * 101})
    check("batch over action cap -> 400", s == 400, f"{s} {str(r)[:120]}")
    s, r = req("POST", "/exec", raw=b"{not json")
    check("malformed JSON -> 400 bad_json",
          s == 400 and r.get("error") == "bad_json", f"{s} {r}")
    s, r = req("POST", "/exec", raw=b"[1,2,3]")
    check("non-object JSON body -> 400", s == 400, f"{s} {r}")
    # oversized declared body refused from header alone
    resp = ""
    try:
        with socket.create_connection(srv.server_address, timeout=3) as sk:
            sk.settimeout(3)
            sk.sendall(f"POST /exec HTTP/1.1\r\nHost: x\r\nX-Key: {KEY}\r\n"
                       f"Content-Type: application/json\r\n"
                       f"Content-Length: {64 * 1024 * 1024}\r\n\r\n".encode())
            resp = sk.recv(4096).decode(errors="replace")
    except Exception:
        resp = ""
    check("oversized body -> 413", " 413" in resp.splitlines()[0], resp[:120])

    # ---- 3. file chunk / read / write / exec input validation ----
    p = os.path.join(root, "hello.txt")
    s, r = req("POST", "/files/download_chunk",
               body={"path": p, "offset": 0, "length": -1})
    check("download length -1 refused (no whole-file read)",
          r.get("ok") is False, f"{s} {r}")
    s, r = req("POST", "/files/download_chunk",
               body={"path": p, "offset": -5, "length": 2})
    check("download offset negative refused", r.get("ok") is False, f"{s} {r}")
    s, r = req("POST", "/files/upload_chunk",
               body={"path": p, "offset": -1, "data_b64": "aGk="})
    check("upload offset negative refused", r.get("ok") is False, f"{s} {r}")
    s, r = req("POST", "/files/upload_chunk",
               body={"path": p, "offset": 0, "data_b64": "!!!notb64!!!"})
    check("upload bad base64 refused", r.get("ok") is False, f"{s} {r}")
    s, r = req("GET", "/files/read?path=" + os.path.join(root, "missing.txt"))
    check("read missing file -> error dict, no crash",
          s != 0 and r.get("ok") is False, f"{s} {r}")
    s, r = req("GET", "/files/read?path=" + root)
    check("read directory -> error dict, no crash",
          s != 0 and r.get("ok") is False, f"{s} {r}")
    s, r = req("POST", "/files/write",
               body={"path": os.path.join(root, "w.txt"), "content": {"a": 1}})
    check("write non-string content refused", r.get("ok") is False, f"{s} {r}")
    s, r = req("POST", "/exec", body={"cmd": "echo x", "timeout": "abc"})
    check("exec bad timeout -> error, no crash/queue",
          s == 400 and r.get("ok") is False, f"{s} {r}")
    s, r = req("GET", "/screenshot?width=abc")
    check("screenshot bad width -> 400", s == 400, f"{s} {r}")

    # ---- 4. budget NaN / inf / bool poisoning ----
    for label, body in [("NaN cost", {"cost": float("nan")}),
                        ("inf cost", {"cost": float("inf")}),
                        ("bool cost", {"cost": True}),
                        ("negative tokens", {"model": "m", "tokens": -5}),
                        ("bool tokens", {"model": "m", "tokens": True})]:
        s, r = req("POST", "/budget/charge", body=body)
        check(f"budget charge {label} -> 400 bad_cost",
              s == 400 and r.get("error") == "bad_cost", f"{s} {r}")
    s, r = req("POST", "/admin/budget", body={"prices": {"m": -1}})
    check("admin budget negative price -> 400", s == 400, f"{s} {r}")
    s, r = req("POST", "/admin/budget", body={"prices": {"m": "x"}})
    check("admin budget non-numeric price -> 400 no crash", s == 400, f"{s} {r}")
    s, r = req("POST", "/admin/replay", body={"max_seconds": "x"})
    check("admin replay bad max_seconds -> 400 no crash", s == 400, f"{s} {r}")
    s, r = req("POST", "/admin/stop", body={"seconds": "x"})
    check("admin stop bad seconds -> 400 no crash", s == 400, f"{s} {r}")

    # ---- 5. bound key cannot self-approve / undo ----
    req("POST", "/admin/bound-keys", body={"enabled": True})
    s, r = req("POST", "/admin/keys",
               body={"name": "vm", "origin": "127.0.0.1"})
    bound = r["key"]
    bh = {"X-Key-Name": "vm"}
    s, r = req("POST", "/exec", key=bound, headers=bh,
               body={"cmd": "echo bound-ran"})
    check("bound key exec queued", s == 202, f"{s} {r}")
    cid = r.get("confirmation_id")
    s, r = req("POST", f"/confirmations/{cid}/approve",
               key=bound, headers=bh, body={})
    check("bound key cannot approve own confirmation", s == 401, f"{s} {r}")
    s, r = req("POST", "/undo", key=bound, headers=bh, body={})
    check("bound key cannot undo", s == 401, f"{s} {r}")
    s, r = req("POST", f"/confirmations/{cid}/approve", body={})
    check("main key still approves",
          s == 200 and "bound-ran" in r["result"]["stdout"], f"{s} {r}")
    s, r = req("POST", "/admin/keys",
               body={"name": "evil", "origin": "127.0.0.1", "key": KEY})
    check("bound key equal to main key refused", s == 400, f"{s} {r}")

    # ---- 6. confirmation queue cap + expiry pruning ----
    agent.MAX_PENDING_CONFIRMATIONS = 3
    cids = []
    for i in range(3):
        s, r = req("POST", "/exec", body={"cmd": f"echo q{i}"})
        cids.append(r.get("confirmation_id"))
    s, r = req("POST", "/exec", body={"cmd": "echo overflow"})
    check("confirmation queue full -> 429", s == 429, f"{s} {r}")
    for cid in cids:
        req("POST", f"/confirmations/{cid}/reject", body={})
    agent.MAX_PENDING_CONFIRMATIONS = 100

    # ---- 7. readable error detail ----
    s, r = req("GET", "/health", key="wrong")
    check("unauthorized carries human detail",
          s == 401 and isinstance(r.get("detail"), str) and r["detail"],
          f"{s} {r}")
    s, r = req("GET", "/files/read?path=/etc/passwd")
    check("path_outside carries human detail",
          r.get("error") == "path_outside_allowed_roots"
          and isinstance(r.get("detail"), str) and r["detail"], f"{s} {r}")

    # ---- 8. whitelist path logic ----
    old_roots = agent.CFG["allowedRoots"]
    try:
        # Filesystem root: '/' on POSIX, current drive root ('E:\\')
        # on Windows -- resolve returns the real (drive-qualified) path.
        fs_root = os.path.abspath(os.sep)
        child = os.path.join(fs_root, "tmp")
        agent.CFG["allowedRoots"] = [fs_root]
        check("filesystem root contains children",
              agent.resolve_in_roots(child) == os.path.realpath(child),
              str(agent.resolve_in_roots(child)))
        agent.CFG["allowedRoots"] = [root]
        outside = os.path.join(tmp, "outside")
        os.makedirs(outside, exist_ok=True)
        with open(os.path.join(outside, "secret.txt"), "w",
                  encoding="utf-8") as f:
            f.write("secret")
        link = os.path.join(root, "escape")
        try:
            os.symlink(outside, link, target_is_directory=True)
        except OSError:
            # Windows without Developer Mode/admin: creating a symlink
            # needs SeCreateSymbolicLinkPrivilege (WinError 1314). A
            # directory junction needs no privilege and realpath
            # resolves it the same way, so the escape assertion below
            # still exercises the real code path (not a skip).
            subprocess.run(["cmd", "/c", "mklink", "/J", link, outside],
                           check=True, capture_output=True)
        check("symlink/junction escape refused",
              agent.resolve_in_roots(
                  os.path.join(link, "secret.txt")) is None)
        check("non-string path refused", agent.resolve_in_roots(123) is None)
        check("dotdot traversal refused",
              agent.resolve_in_roots(os.path.join(root, "..", "secret")) is None)
    finally:
        agent.CFG["allowedRoots"] = old_roots
    check("windows case-insensitive root match",
          agent._path_in_root(r"e:\muse\file.txt", r"E:\Muse", windows=True))
    check("windows trailing-dot component does not escape",
          not agent._path_in_root(r"E:\Muse\..\secret.", r"E:\Muse",
                                  windows=True))
    check("windows ADS stream refused",
          not agent._path_in_root(r"E:\Muse\f.txt:evil", r"E:\Muse",
                                  windows=True))
    check("windows drive-root contains children",
          agent._path_in_root(r"E:\anything.txt", "E:\\", windows=True))
    check("windows sibling prefix not contained",
          not agent._path_in_root(r"E:\MuseEvil\f.txt", r"E:\Muse",
                                  windows=True))

    # ---- 9. core units: budget ledger ----
    led_path = os.path.join(tmp, "led.jsonl")
    with open(led_path, "w") as f:
        f.write(json.dumps({"day": "2020-01-01", "cost": float("nan")}) + "\n")
        f.write(json.dumps({"day": "2020-01-01", "cost": "lots"}) + "\n")
        f.write(json.dumps({"day": "2020-01-01", "cost": 2.0}) + "\n")
    led = safety.BudgetLedger(led_path, daily_cap=1.0, total_cap=5.0)
    check("ledger ignores NaN/string cost entries",
          led.spent_total() == 2.0, str(led.spent_total()))
    nan_led = safety.BudgetLedger(led_path, daily_cap=float("nan"))
    check("NaN cap fails closed",
          nan_led.check_cost(0.1).get("ok") is False,
          str(nan_led.check_cost(0.1)))
    # compaction bounds growth while preserving totals
    led2 = safety.BudgetLedger(os.path.join(tmp, "led2.jsonl"),
                               compact_bytes=2048)
    for _ in range(200):
        led2.record_cost(0.01, "m", 10)
    size = os.path.getsize(led2.path)
    check("ledger compacts under size bound, total preserved",
          size < 8192 and abs(led2.spent_total() - 2.0) < 1e-6,
          f"size={size} total={led2.spent_total()}")

    # ---- 10. bound key store corrupt recovery ----
    store_path = os.path.join(tmp, "store.json")
    with open(store_path, "w") as f:
        f.write("{corrupt")
    store = safety.BoundKeyStore(store_path)
    check("corrupt bound store: verify fails closed",
          store.verify("a", "whatever", "127.0.0.1") is False)
    issued = store.issue("a", "127.0.0.1")
    check("corrupt bound store: issue repairs",
          store.verify("a", issued, "127.0.0.1") is True)
    with open(store_path, "w") as f:
        json.dump({"a": "not-a-dict", "b": {"revoked": True,
                                            "key_sha256": 123}}, f)
    store = safety.BoundKeyStore(store_path)
    check("type-confused bound records fail closed, no crash",
          store.verify("a", "x", "127.0.0.1") is False
          and store.is_value_tombstoned("x") is False)

    # ---- 11. config validation / recovery ----
    errs = cfgmod.validate_config({"allowedRoots": [123]})
    check("validate roots non-string", bool(errs), str(errs))
    errs = cfgmod.validate_config({"port": True})
    check("validate port bool rejected", bool(errs), str(errs))
    errs = cfgmod.validate_config({"confirmation_ttl_seconds": "x"})
    check("validate ttl type", bool(errs), str(errs))
    errs = cfgmod.validate_config({"budget": {"daily_cap": float("nan")}})
    check("validate budget NaN cap", bool(errs), str(errs))
    for bad in ({"permissions": {"write": "false"}},
                {"dry_run": "false"},
                {"remote_approval": {"enabled": "false"}},
                {"bound_keys": {"enabled": "false"}},
                {"replay": {"enabled": 1}},
                {"allow_public_bind": "false"}):
        errs = cfgmod.validate_config(bad)
        check(f"validate strict bool {list(bad)[0]}", bool(errs), str(errs))
    bad_path = os.path.join(tmp, "badcfg.json")
    with open(bad_path, "w") as f:
        f.write("{broken")
    with open(bad_path + ".last-good", "w") as f:
        f.write("{also broken")
    loaded, errs = cfgmod.ConfigGuard(bad_path, {"port": 1}).load()
    check("config+last-good both corrupt -> defaults + errors",
          loaded == {"port": 1} and bool(errs), f"{loaded} {errs}")
    hs_path = os.path.join(tmp, "hot.json")
    with open(hs_path, "w") as f:
        f.write("{broken")
    hs = cfgmod.HotSettings(hs_path, {"a": 1})
    check("HotSettings corrupt file -> defaults", hs.values == {"a": 1})

    # ---- 12. privacy log scrub + size cap ----
    scrubbed = safety.PrivacyLog.scrub(
        {"expect_b64": "A" * 500, "guard": {"region_before_b64": "B" * 500},
         "args": "secret-arg"})
    check("privacy scrub covers expect_b64/guard/args",
          "AAAA" not in json.dumps(scrubbed)
          and "BBBB" not in json.dumps(scrubbed)
          and "secret-arg" not in json.dumps(scrubbed), str(scrubbed)[:200])
    plog_path = os.path.join(tmp, "audit.jsonl")
    plog = safety.PrivacyLog(plog_path, max_bytes=4096)
    for i in range(200):
        plog.record("read", {"path": f"/some/path/{i}", "pad": "x" * 100})
    check("privacy log size capped",
          os.path.getsize(plog_path) <= 8192,
          str(os.path.getsize(plog_path)))

    # ---- 13. replay buffer bounds ----
    now = [1000.0]
    buf = ops.ReplayBuffer(enabled=True, max_seconds=20, max_bytes=1000,
                           clock=lambda: now[0])
    check("oversize single frame refused, not stored",
          buf.push(b"x" * 2000) is False and buf.size_bytes == 0)
    buf.push(b"y" * 100)
    now[0] += 60
    check("stale frame evicted on read",
          buf.look_back(0) is None and buf.size_bytes == 0)

    # ---- 14. anti-replay ----
    ar = safety.AntiReplay("k")
    h = ar.sign("/exec")
    h_empty = dict(h, **{"X-Nonce": ""})
    # re-sign with empty nonce the way an attacker with the key could
    import hashlib, hmac as _hmac
    ts = h["X-Timestamp"]
    h_empty["X-Signature"] = _hmac.new(
        b"k", f"{ts}../exec".encode(), hashlib.sha256).hexdigest()
    check("empty nonce rejected", ar.verify("/exec", h_empty)["ok"] is False)
    ar2 = safety.AntiReplay("k")
    h2 = ar2.sign("/exec")
    outcomes = []
    def _verify():
        outcomes.append(ar2.verify("/exec", h2)["ok"])
    threads = [threading.Thread(target=_verify) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("concurrent same-nonce: exactly one passes",
          outcomes.count(True) == 1, str(outcomes))

    # ---- 15. shell: no double execution, output cap ----
    if os.name != "nt":
        count_file = os.path.join(tmp, "count.txt")
        run_shell(f"echo ran >> '{count_file}'; exit", tmp, 10)
        lines = open(count_file).read().strip().splitlines() \
            if os.path.exists(count_file) else []
        check("shell death does not re-execute command",
              len(lines) == 1, str(lines))
        r = run_shell("python3 -c \"print('x'*3000000)\"", tmp, 20)
        check("shell output capped",
              len(r.get("stdout", "")) <= 1_100_000,
              str(len(r.get("stdout", ""))))
        r = run_shell("echo ok", tmp, 10)
        check("shell still works after death+cap",
              r.get("ok") is True and "ok" in r.get("stdout", ""), str(r)[:120])
        # Supplemental field report: `dir ... 2>nul & dir ...` hung the
        # full 60s in PowerShell (& is not a separator there; the whole
        # wrapper line incl. completion marker failed to parse). Wrapped
        # commands must fail fast instead, and the pool stays usable.
        t0 = time.time()
        r = run_shell('echo "unclosed-quote', tmp, 30)
        check("parse-error command fails fast, no marker hang",
              r.get("ok") is False and time.time() - t0 < 10,
              f"{time.time() - t0:.1f}s {r}")
        t0 = time.time()
        r = run_shell("echo a & echo b; wait", tmp, 30)
        check("& compound command completes promptly",
              r.get("ok") is True and time.time() - t0 < 10
              and "a" in r["stdout"] and "b" in r["stdout"], str(r)[:120])
        r = run_shell("echo after-parse-error", tmp, 10)
        check("shell usable after parse error",
              r.get("ok") is True and "after-parse-error" in r["stdout"],
              str(r)[:120])
    if os.name == "nt":
        # Regression: wrapper line must be ASCII (PowerShell reads
        # stdin as GBK); a Chinese cwd used to mangle Set-Location
        # and run the command in the wrong directory.
        zh = os.path.join(tmp, "中文目录")
        os.makedirs(zh, exist_ok=True)
        r = run_shell("Write-Output '中文输出'; "
                      "Write-Output (Get-Location).Path", zh, 15)
        out = r.get("stdout", "")
        # CI tmp may be an 8.3 short path; Get-Location prints the
        # long form. Compare realpaths, not raw strings.
        check("windows shell: Chinese cwd + UTF-8 output, no mojibake",
              r.get("ok") is True and "中文输出" in out
              and os.path.realpath(zh).casefold() in out.casefold()
              and "\ufffd" not in out,
              out.encode("unicode_escape").decode()[:200])
    from core.shell import _build_script
    ps = _build_script("dir x 2>nul & dir y", r"E:\Muse", "MARK", True)
    check("powershell wrapper base64-wraps cmd, marker outside try",
          "dir x" not in ps and "ScriptBlock" in ps
          and ps.index("MARK") > ps.index("catch"), ps)

    # ---- 16. undo/metrics concurrency smoke ----
    undo = ops.UndoStack(lambda a: {"ok": True})
    for i in range(50):
        undo.record({"type": "write", "path": "p"}, {"type": "write"})
    undone = []
    def _undo():
        undone.append(undo.undo().get("ok"))
    threads = [threading.Thread(target=_undo) for _ in range(80)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("concurrent undo: exactly depth successes, no crash",
          undone.count(True) == 50, str(undone.count(True)))
    # ---- 17. concurrency: file writes, budget, duplicate approve ----
    target = os.path.join(root, "race.txt")
    payloads = [chr(65 + i) * 200_000 for i in range(8)]
    def _write(i):
        req("POST", "/files/write",
            body={"path": target, "content": payloads[i]})
    threads = [threading.Thread(target=_write, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    final = open(target).read()
    check("concurrent writes to same file: final content whole, not torn",
          final in payloads, f"len={len(final)}")

    req("POST", "/admin/budget", body={"daily_cap": 1.0, "total_cap": 0})
    # reset ledger spend from earlier sections by pointing at a fresh cap
    spent_before = req("GET", "/admin/budget")[1]["budget"]["spent_today"]
    req("POST", "/admin/budget",
        body={"daily_cap": spent_before + 1.0, "total_cap": 0})
    charges = []
    def _charge():
        charges.append(req("POST", "/budget/charge",
                           body={"cost": 0.1})[0])
    threads = [threading.Thread(target=_charge) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("concurrent budget charges: cap never overshot",
          charges.count(200) == 10 and charges.count(402) == 10,
          str(sorted(charges)))
    req("POST", "/admin/budget", body={"daily_cap": 0, "total_cap": 0})

    s, r = req("POST", "/exec", body={"cmd": "echo race-approve"})
    cid = r["confirmation_id"]
    approvals = []
    def _approve():
        approvals.append(req(
            "POST", f"/confirmations/{cid}/approve", body={})[0])
    threads = [threading.Thread(target=_approve) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("concurrent duplicate approve: exactly one executes",
          approvals.count(200) == 1 and approvals.count(404) == 7,
          str(sorted(approvals)))

    s, r = req("POST", "/confirmations/..%2Fadmin%2Fshutdown/approve",
               body={})
    check("confirmation_id injection -> 404, no route escape",
          s == 404, f"{s} {r}")

    # ---- 18. batch mixing unsafe; macro step budget ----
    s, r = req("POST", "/batch", body={"actions": [
        {"type": "list", "path": root},
        {"type": "exec", "unsafe": True, "cmd": "echo nope"}]})
    check("batch unsafe item blocked, sibling still runs",
          s == 200 and r["results"][0].get("ok") is True
          and r["results"][1].get("ok") is False
          and r["results"][1].get("status_code") == 403, f"{s} {r}")
    req("POST", "/admin/budget", body={"daily_cap": 0.01, "total_cap": 0})
    s, r = req("POST", "/macro", body={"steps": [
        {"type": "list", "path": root, "cost": 5.0}]})
    check("macro step over budget refused at authorize time",
          s == 402, f"{s} {r}")
    req("POST", "/admin/budget", body={"daily_cap": 0, "total_cap": 0})

    # ---- 19. own key file never readable via file API, even inside a root ----
    agent.CFG["allowedRoots"] = [tmp]  # root now contains key.txt
    try:
        s, r = req("GET", f"/files/read?path={cfg['key_file']}")
        check("key file inside root still refused",
              s == 403 and KEY not in json.dumps(r), f"{s} {r}")
        s, r = req("POST", "/files/write",
                   body={"path": cfg["key_file"], "content": "pwned"})
        check("key file inside root not writable via API",
              s == 403 and open(cfg["key_file"]).read().strip() == KEY,
              f"{s} {r}")
    finally:
        agent.CFG["allowedRoots"] = [root]
finally:
    srv.shutdown()

passed = sum(1 for _, ok in results if ok)
print(f"\n{passed}/{len(results)} passed")
sys.exit(0 if passed == len(results) else 1)
