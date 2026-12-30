"""Pairing-code flow tests: unit (store) + end-to-end HTTP + pair_client.

Covers: full flow claim->local approve->credential once, no credential
before approval, code reuse, expiry, brute-force lock, rejection,
revoked credential dead, bound caps (read ok / write confirm-gated even
when global confirm list is empty / admin forbidden), code+secret never
in the pairing store file or agent log in plaintext.
Run: python3 test_pairing.py"""
import json, os, sys, tempfile, threading, time
import urllib.parse, urllib.request, urllib.error
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
tmp = tempfile.mkdtemp(prefix="agent-pairing-")
root = os.path.join(tmp, "root"); os.makedirs(root)
with open(os.path.join(root, "hello.txt"), "w") as f:
    f.write("hi")
cfg = {
    "bind_host": "127.0.0.1", "port": 8101,
    "allowedRoots": [root],
    # write tier ON but global confirm list EMPTY: pairing credential
    # must still be confirm-gated by its own caps.
    "permissions": {"read": True, "write": True, "shell": False,
                    "gui": False, "unsafe": False},
    "confirm_required_for": [],
    "key_file": os.path.join(tmp, "key.txt"),
    "bound_keys": {"enabled": False,
                   "store_file": os.path.join(tmp, "bound-keys.json")},
    "pairing": {"enabled": True,
                "store_file": os.path.join(tmp, "pairing.json"),
                "code_ttl_seconds": 600, "max_attempts": 5},
}
cfg_path = os.path.join(tmp, "config.json")
with open(cfg_path, "w", encoding="utf-8") as f:
    json.dump(cfg, f)
os.environ["MUSE_AGENT_CONFIG"] = cfg_path

import agent  # noqa: E402
import pair_client  # noqa: E402
from core.pairing import PairingStore, PairingError  # noqa: E402

srv = ThreadingHTTPServer(("127.0.0.1", 0), agent.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
KEY = agent.KEY
results = []

def check(name, cond, detail=""):
    results.append((name, cond))
    print(("PASS" if cond else "FAIL"), name, detail if not cond else "")

def req(method, path, key=None, body=None, headers=None):
    h = {"Content-Type": "application/json"}
    if key:
        h["X-Key"] = key
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    # Quote non-ASCII/backslashes (Chinese Windows username in tmp).
    path = urllib.parse.quote(path, safe="/?&=:%")
    r = urllib.request.Request(BASE + path, data=data, headers=h,
                               method=method)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")

# ---------- unit: store ----------
clock = [1000.0]
store = PairingStore(os.path.join(tmp, "unit-pairing.json"),
                     clock=lambda: clock[0])
code, exp = store.create_code()
check("code format XXXX-XXXX", len(code) == 9 and code[4] == "-")
raw_file = open(store.path, encoding="utf-8").read()
check("code not plaintext in store", code.replace("-", "") not in raw_file)
cid, secret = store.claim(code.lower(), "Muse", "100.64.0.2")
check("claim pending", store.poll(cid, secret) == "pending")
try:
    store.claim(code, "Muse", "100.64.0.2")
    check("code reuse rejected", False)
except PairingError as e:
    check("code reuse rejected", e.code == "pairing_no_active_code")
check("pending listed", len(store.pending_claims()) == 1)
store.decide(cid, approve=True)
check("approved poll", store.poll(cid, secret) == "approved")
check("mark delivered", store.mark_delivered(cid, "pairing-x"))
try:
    store.poll(cid, secret)
    check("second delivery rejected", False)
except PairingError as e:
    check("second delivery rejected", e.code == "pairing_already_delivered")
try:
    store.poll(cid, "wrong-secret")
    check("bad claim secret rejected", False)
except PairingError:
    check("bad claim secret rejected", True)

code2, _ = store.create_code()
clock[0] += 601
try:
    store.claim(code2, "Muse", "100.64.0.2")
    check("expired code rejected", False)
except PairingError as e:
    check("expired code rejected", e.code == "pairing_code_expired")

clock[0] = 5000.0
code3, _ = store.create_code()
for i in range(4):
    try:
        store.claim("AAAA-AAAA", "x", "1.2.3.4")
    except PairingError as e:
        last = e.code
check("wrong attempts counted", last == "pairing_code_invalid")
try:
    store.claim("BBBB-BBBB", "x", "1.2.3.4")
    check("5th wrong locks", False)
except PairingError as e:
    check("5th wrong locks", e.code == "pairing_code_locked")
try:
    store.claim(code3, "x", "1.2.3.4")
    check("locked code dead even if correct", False)
except PairingError as e:
    check("locked code dead even if correct",
          e.code == "pairing_code_locked")

# ---------- e2e: full flow ----------
st, r = req("POST", "/admin/pairing/code", key=KEY, body={})
check("admin mints code", st == 200 and r.get("code"), f"{st} {r}")
code = r["code"]
st, r = req("POST", "/admin/pairing/code", body={})
check("minting needs main key", st == 401)
st, claim = req("POST", "/pairing/claim",
                body={"code": code, "client_name": "Muse"})
check("claim ok pending", st == 200
      and claim.get("status") == "pending_local_approval")
check("no credential before approval", "credential" not in claim)
st, r = req("POST", "/pairing/status",
            body={"claim_id": claim["claim_id"],
                  "claim_secret": claim["claim_secret"]})
check("status pending pre-approval", r.get("status") == "pending")
st, r = req("GET", "/admin/pairing/pending", key=KEY)
check("pending visible locally", len(r.get("pending") or []) == 1)
# bound credential cannot exist yet: health with claim secret fails
st, r = req("GET", "/health", key=claim["claim_secret"])
check("claim secret is not a credential", st == 401)
st, r = req("POST", "/admin/pairing/approve", key=KEY,
            body={"claim_id": claim["claim_id"]})
check("local approve", st == 200 and r.get("status") == "approved")
st, r = req("POST", "/pairing/status",
            body={"claim_id": claim["claim_id"],
                  "claim_secret": claim["claim_secret"]})
cred = r.get("credential") or {}
check("credential delivered once", st == 200 and cred.get("key")
      and cred.get("name", "").startswith("pairing-"))
check("credential is not main key", cred.get("key") != KEY)
st, r = req("POST", "/pairing/status",
            body={"claim_id": claim["claim_id"],
                  "claim_secret": claim["claim_secret"]})
check("redelivery refused", st == 401
      and r.get("error") == "pairing_already_delivered")
pairing_file = open(cfg["pairing"]["store_file"], encoding="utf-8").read()
check("code/secret/credential not in pairing store",
      code.replace("-", "") not in pairing_file
      and claim["claim_secret"] not in pairing_file
      and cred["key"] not in pairing_file)

bh = {"X-Key-Name": cred["name"]}
st, r = req("GET", "/health", key=cred["key"], headers=bh)
check("bound credential health ok", st == 200 and r.get("ok"))
st, r = req("GET", "/files/list?path=" + root, key=cred["key"], headers=bh)
check("bound read ok", st == 200 and "hello.txt" in (r.get("entries") or []))
target = os.path.join(root, "probe.txt")
st, r = req("POST", "/files/write", key=cred["key"], headers=bh,
            body={"path": target, "content": "x"})
check("bound write confirm-gated despite empty global list",
      st == 202 and not os.path.exists(target), f"{st} {r}")
st, r = req("POST", "/admin/permissions", key=cred["key"], headers=bh,
            body={"permissions": {"shell": True}})
check("bound credential cannot admin", st == 401)
st, r = req("POST", "/confirmations/x/approve", key=cred["key"],
            headers=bh, body={})
check("bound credential cannot self-approve", st == 401)
st, r = req("GET", "/health", key=cred["key"])  # no name header
check("bound key without name rejected", st == 401)

# rejection path
st, r = req("POST", "/admin/pairing/code", key=KEY, body={})
st, claim2 = req("POST", "/pairing/claim",
                 body={"code": r["code"], "client_name": "Muse"})
req("POST", "/admin/pairing/reject", key=KEY,
    body={"claim_id": claim2["claim_id"]})
st, r = req("POST", "/pairing/status",
            body={"claim_id": claim2["claim_id"],
                  "claim_secret": claim2["claim_secret"]})
check("rejected claim gets nothing", r.get("status") == "rejected"
      and "credential" not in r)

# wrong code via HTTP + human detail
st, r = req("POST", "/admin/pairing/code", key=KEY, body={})
st, r = req("POST", "/pairing/claim", body={"code": "ZZZZ-ZZZZ"})
check("wrong code 401 with detail", st == 401 and bool(r.get("detail")))

# revoke -> dead, tombstone
st, r = req("POST", "/admin/keys/revoke", key=KEY,
            body={"name": cred["name"]})
check("revoke ok", st == 200)
st, r = req("GET", "/health", key=cred["key"], headers=bh)
check("revoked credential dead", st == 401)

# ---------- pair_client end-to-end ----------
st, r = req("POST", "/admin/pairing/code", key=KEY, body={})
code4 = r["code"]

def approve_soon():
    for _ in range(50):
        st_, pend = req("GET", "/admin/pairing/pending", key=KEY)
        items = pend.get("pending") or []
        if items:
            req("POST", "/admin/pairing/approve", key=KEY,
                body={"claim_id": items[0]["claim_id"]})
            return
        time.sleep(0.1)

threading.Thread(target=approve_soon, daemon=True).start()
cred2 = pair_client.pair(BASE, code4, "Muse", timeout=30,
                         poll_seconds=0.2)
check("pair_client got credential", bool(cred2.get("key")))
cred_path = os.path.join(tmp, "cred", "credential.json")
pair_client.save_credential(cred_path, BASE, cred2)
mode = oct(os.stat(cred_path).st_mode & 0o777)
if os.name == "nt":
    # Windows has no POSIX mode bits (chmod only toggles read-only);
    # the file inherits the user-profile ACL. Assert it round-trips
    # instead of pretending 0600 was applied.
    check("credential file saved (Windows ACL, no POSIX 0600)",
          pair_client.load_credential(cred_path)["key"] == cred2["key"])
else:
    check("credential file 0600", mode == "0o600", mode)
report = pair_client.selfcheck(BASE, cred2)
check("selfcheck ok", report["ok"], json.dumps(report))
check("selfcheck intercepted write",
      report["confirmation_interception"]["intercepted"]
      and report["confirmation_interception"]["file_created"] is False,
      json.dumps(report["confirmation_interception"]))
check("report has no credential value", cred2["key"] not in json.dumps(report))

# agent log must not contain code/secret/credential plaintext
log_path = os.path.join(HERE, "agent-actions.log")
if os.path.exists(log_path):
    log = open(log_path, encoding="utf-8", errors="replace").read()
    check("log free of pairing secrets",
          code.replace("-", "") not in log and cred["key"] not in log
          and cred2["key"] not in log)

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
