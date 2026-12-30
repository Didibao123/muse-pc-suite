"""VM verification for agent v0.3. Run: python3 test_agent.py"""
import hashlib, json, os, socket, subprocess, sys, tempfile, time, urllib.parse, urllib.request, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp(prefix="agent-test-")
root = os.path.join(tmp, "root"); os.makedirs(root)
with open(os.path.join(root, "hello.txt"), "w") as f: f.write("hi")
PIN = "1234"
cfg = {
    "bind_host": "127.0.0.1", "port": (lambda sk: (sk.bind(("127.0.0.1",0)), sk.getsockname()[1], sk.close())[1])(socket.socket()),
    "allowedRoots": [root],
    "permissions": {"read": True, "write": True, "shell": True, "gui": False, "unsafe": True},
    "confirm_required_for": ["shell", "unsafe"],
    "update_policy": "notify_only",
    "key_file": os.path.join(tmp, "key.txt"),
    "pin_sha256": hashlib.sha256(PIN.encode()).hexdigest(),
}
cfg_path = os.path.join(tmp, "config.json")
with open(cfg_path, "w", encoding="utf-8") as f: json.dump(cfg, f)

env = dict(os.environ, MUSE_AGENT_CONFIG=cfg_path)
proc = subprocess.Popen([sys.executable, os.path.join(HERE, "agent.py")], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
BASE = f"http://127.0.0.1:{cfg['port']}"
results = []
def check(name, cond, detail=""):
    results.append((name, cond, detail)); print(("PASS" if cond else "FAIL"), name, detail)

def req(method, path, key=None, body=None, pin=None):
    # Quote non-ASCII/backslashes: tmp paths under a Chinese Windows
    # username otherwise crash http.client's ASCII request line.
    path = urllib.parse.quote(path, safe="/?&=:%")
    r = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"X-Key": key} if key else {}),
                 **({"X-Pin": pin} if pin else {})})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

try:
    for _ in range(50):
        if os.path.exists(cfg["key_file"]): break
        time.sleep(0.1)
    key = open(cfg["key_file"]).read().strip()
    # wait for server
    for _ in range(50):
        try:
            s, h = req("GET", "/health", key); break
        except Exception:
            time.sleep(0.1)
    check("health ok + version 0.9", s == 200 and h["version"] == "0.9", str(h.get("permissions")))
    check("update_policy notify_only", h["update_policy"] == "notify_only")
    check("no key -> 401", req("GET", "/health")[0] == 401)
    check("key in URL not accepted", req("GET", f"/health?secret-key={key}")[0] == 401)
    s, r = req("GET", f"/files/read?path={root}/hello.txt", key)
    check("read inside roots", s == 200 and r["content"] == "hi")
    s, r = req("GET", "/files/read?path=/etc/passwd", key)
    check("read outside roots rejected", s == 403, str(r))
    s, r = req("POST", "/files/write", key, {"path": "/tmp/evil.txt", "content": "x"})
    check("write outside roots rejected", s == 403 and not os.path.exists("/tmp/evil.txt"))
    s, r = req("POST", "/gui/action", key, {"action": "click"})
    check("gui permission off -> 403", s == 403, str(r))
    # shell requires confirmation
    s, r = req("POST", "/exec", key, {"cmd": "echo confirmed-run"})
    check("shell queued for confirmation", s == 202 and r["status"] == "pending_confirmation")
    cid = r["confirmation_id"]
    s, r = req("POST", f"/confirmations/{cid}/approve", key, {})
    check("approve executes shell", s == 200 and "confirmed-run" in r["result"]["stdout"], str(r)[:120])
    # reject path
    s, r = req("POST", "/exec", key, {"cmd": "echo should-not-run"})
    cid = r["confirmation_id"]
    s, r = req("POST", f"/confirmations/{cid}/reject", key, {})
    check("reject discards", s == 200 and r["status"] == "rejected")
    check("rejected id gone", req("POST", f"/confirmations/{cid}/approve", key, {})[0] == 404)
    # unsafe: per-action confirmation, no PIN (zero-password)
    s, r = req("POST", "/exec", key, {"cmd": "echo unsafe-ok", "unsafe": True})
    check("unsafe no PIN queued not 403", s == 202 and r.get("status") == "pending_confirmation", str(r))
    cid = r["confirmation_id"]
    s, r = req("POST", f"/confirmations/{cid}/approve", key, {})
    check("unsafe approved+executed", s == 200 and "unsafe-ok" in r["result"]["stdout"])
    # unsafe switch off -> direct refusal, no queue
    req("POST", "/admin/permissions", key, {"permissions": {"unsafe": False}})
    s, r = req("POST", "/exec", key, {"cmd": "echo nope", "unsafe": True})
    check("unsafe switch off -> 403 permission_disabled", s == 403 and r.get("error") == "permission_disabled:unsafe", str(r))
    req("POST", "/admin/permissions", key, {"permissions": {"unsafe": True}})
    # cwd outside roots
    s, r = req("POST", "/exec", key, {"cmd": "pwd", "cwd": "/etc"})
    check("cwd outside roots rejected", s == 403, str(r))
    # batch still works (read+write no confirm; exec queued)
    s, r = req("POST", "/batch", key, {"actions": [
        {"type": "write", "path": f"{root}/a.txt", "content": "A"},
        {"type": "read", "path": f"{root}/a.txt"},
        {"type": "exec", "cmd": "echo batch"}]})
    check("batch write+read ok, exec queued",
          r["results"][0]["ok"] and r["results"][1]["content"] == "A"
          and r["results"][2].get("status") == "pending_confirmation", str(r)[:160])
    # key rotation revokes old
    s, r = req("POST", "/admin/rotate-key", key, {})
    new_key = r["new_key"]
    check("rotate returns new key", s == 200 and new_key != key)
    check("old key revoked", req("GET", "/health", key)[0] == 401)
    check("new key works", req("GET", "/health", new_key)[0] == 200)
finally:
    proc.terminate()
    try: print(proc.communicate(timeout=5)[0])
    except Exception: proc.kill()

failed = [n for n, c, _ in results if not c]
print(f"\n{len(results)-len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
