"""Agent task claim box (Beta) + device naming tests.

Unit: store state machine, claim code/secret, device validation,
token device snapshot. HTTP: full flow through a temporary agent
(create with bound credential -> loopback claim-code claim ->
result -> admin confirm; creator credential cannot confirm;
illegal transitions rejected; audit carries no task content).
Run: python3 test_agent_tasks.py"""
import json, os, sys, tempfile, threading, unittest
import urllib.request, urllib.error
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from core.agent_tasks import AgentTaskStore, TaskError
from core.device import validate_device_name
from core.safety import BoundKeyStore


class TestStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-tasks-")
        self.path = os.path.join(self.tmp, "agent-tasks.json")
        self.store = AgentTaskStore(self.path)
        self.creator = {"kind": "bound", "name": "muse-a"}

    def test_full_flow_and_persistence(self):
        task, code = self.store.create("标题", "详情", self.creator)
        self.assertEqual(task["status"], "pending_claim")
        self.assertNotIn("claim_code_sha256", task)
        task, secret = self.store.claim(task["id"], "worker-1",
                                        claim_code=code)
        self.assertEqual(task["status"], "claimed")
        task = self.store.result(task["id"], secret, "做完了")
        self.assertEqual(task["status"], "pending_user_confirm")
        task = self.store.decide(task["id"], True)
        self.assertEqual(task["status"], "confirmed")
        # persisted: a fresh store sees the terminal task
        again = AgentTaskStore(self.path).list()
        self.assertEqual(again[0]["status"], "confirmed")
        self.assertEqual(again[0]["summary"], "做完了")

    def test_illegal_transitions_and_bad_secrets(self):
        task, code = self.store.create("t", "d", self.creator)
        with self.assertRaises(TaskError) as cm:
            self.store.result(task["id"], "x", "s")
        self.assertEqual(cm.exception.code, "invalid_transition")
        with self.assertRaises(TaskError) as cm:
            self.store.decide(task["id"], True)
        self.assertEqual(cm.exception.code, "invalid_transition")
        with self.assertRaises(TaskError) as cm:
            self.store.claim(task["id"], "w", claim_code="wrong")
        self.assertEqual(cm.exception.code, "bad_claim_code")
        task, secret = self.store.claim(task["id"], "w", admin=True)
        with self.assertRaises(TaskError) as cm:
            self.store.claim(task["id"], "w2", admin=True)
        self.assertEqual(cm.exception.code, "invalid_transition")
        with self.assertRaises(TaskError) as cm:
            self.store.result(task["id"], "wrong", "s")
        self.assertEqual(cm.exception.code, "bad_claim_secret")
        self.store.result(task["id"], secret, "s")
        self.store.decide(task["id"], False)
        with self.assertRaises(TaskError):
            self.store.decide(task["id"], True)

    def test_validation(self):
        for args, code in [(("", "d"), "bad_title"),
                           (("t" * 201, "d"), "bad_title"),
                           (("t", 123), "bad_detail")]:
            with self.assertRaises(TaskError) as cm:
                self.store.create(args[0], args[1], self.creator)
            self.assertEqual(cm.exception.code, code)


class TestDeviceAndTokens(unittest.TestCase):
    def test_validate_device_name(self):
        self.assertEqual(validate_device_name(" 日照台式机 "),
                         "日照台式机")
        self.assertIsNone(validate_device_name(""))
        self.assertIsNone(validate_device_name("x" * 65))
        self.assertIsNone(validate_device_name("a\nb"))
        self.assertIsNone(validate_device_name(123))

    def test_token_device_snapshot_and_legacy(self):
        tmp = tempfile.mkdtemp(prefix="device-tokens-")
        path = os.path.join(tmp, "keys.json")
        store = BoundKeyStore(path)
        store.issue("new", "127.0.0.1",
                    device={"name": "日照台式机", "id": "abc12345"})
        store.issue("legacy", "127.0.0.1")  # no device recorded
        again = BoundKeyStore(path)
        self.assertEqual(again.data["new"]["device"],
                         {"name": "日照台式机", "id": "abc12345"})
        self.assertIsNone(again.data["legacy"]["device"])
        again.rotate("new")
        self.assertEqual(again.data["new"]["device"]["id"],
                         "abc12345")


# ---------- HTTP flow ----------
tmp = tempfile.mkdtemp(prefix="agent-tasks-http-")
root = os.path.join(tmp, "root"); os.makedirs(root)
cfg = {
    "bind_host": "127.0.0.1", "port": 8101,
    "allowedRoots": [root],
    "permissions": {"read": True, "write": True, "shell": False,
                    "gui": False, "unsafe": False},
    "confirm_required_for": [],
    "key_file": os.path.join(tmp, "key.txt"),
    "bound_keys": {"enabled": True,
                   "store_file": os.path.join(tmp, "bound.json")},
    "agent_tasks": {"store_file": os.path.join(tmp,
                                               "agent-tasks.json")},
}
cfg_path = os.path.join(tmp, "config.json")
with open(cfg_path, "w", encoding="utf-8") as f:
    json.dump(cfg, f)
os.environ["MUSE_AGENT_CONFIG"] = cfg_path
# Isolate audit chain from the live agent's file (see agent.AUDIT_PATH);
# run_all_tests may already have set an isolated path.
os.environ.setdefault("MUSE_AGENT_AUDIT_FILE",
                      os.path.join(tmp, "agent-audit.jsonl"))
import agent  # noqa: E402

srv = ThreadingHTTPServer(("127.0.0.1", 0), agent.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
KEY = agent.KEY
results = []

def check(name, cond, detail=""):
    results.append((name, cond))
    print(("PASS" if cond else "FAIL"), name,
          detail if not cond else "")

def req(method, path, key=KEY, body=None, headers=None):
    r = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"X-Key": key} if key else {}), **(headers or {})})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

MARK = "TASK-CONTENT-MARKER-7f3a"
try:
    s, h = req("GET", "/health")
    check("health has device + audit_chain",
          s == 200 and h["device"]["name"] and h["device"]["id"]
          and h["audit_chain"]["status"] in ("ok", "legacy"),
          str(h.get("device")) + str(h.get("audit_chain")))
    s, d = req("GET", "/device")
    check("GET /device {name,id}",
          s == 200 and d["name"] == h["device"]["name"]
          and d["id"] == h["device"]["id"], str(d))
    s, d = req("POST", "/admin/device", body={"name": "测试设备"})
    check("rename device", s == 200 and d["name"] == "测试设备",
          str(d))
    s, d = req("POST", "/admin/device", body={"name": "x" * 65})
    check("rename too long rejected", s == 400, str(d))
    saved = json.load(open(cfg_path, encoding="utf-8"))
    check("device name+id persisted in config",
          saved.get("device_name") == "测试设备"
          and saved.get("device_id") == h["device"]["id"],
          str({k: saved.get(k) for k in ("device_name",
                                         "device_id")}))

    # bound creator credential with write cap
    s, issued = req("POST", "/admin/keys",
                    body={"name": "creator-a",
                          "origin": "127.0.0.1",
                          "permissions": {"read": True,
                                          "write": True}})
    check("issue bound key with device",
          s == 200 and issued["device"]["name"] == "测试设备",
          str(issued))
    bound_key = issued["key"]
    bound_headers = {"X-Key-Name": "creator-a"}
    s, keys = req("GET", "/admin/keys")
    rec = [k for k in keys["keys"] if k["name"] == "creator-a"][0]
    check("token record carries device",
          rec["device"]["name"] == "测试设备", str(rec))

    # create as bound creator (write tier)
    s, created = req("POST", "/agent-tasks", key=bound_key,
                     headers=bound_headers,
                     body={"title": MARK, "detail": MARK + "-detail"})
    check("create pending_claim + claim_code once",
          s == 200 and created["task"]["status"] == "pending_claim"
          and created["claim_code"] and created["beta"] is True,
          str(created))
    tid = created["task"]["id"]
    s, listed = req("GET", "/agent-tasks")
    check("list shows task, no claim code",
          s == 200 and listed["counts"].get("pending_claim") == 1
          and "claim_code" not in json.dumps(listed["tasks"]),
          str(listed.get("counts")))

    # illegal: result before claim, confirm before result
    s, r = req("POST", f"/agent-tasks/{tid}/result", key=None,
               body={"claim_secret": "x", "summary": "s"})
    check("result before claim -> 409", s == 409, str(r))
    s, r = req("POST", f"/admin/agent-tasks/{tid}/confirm", body={})
    check("confirm before result -> 409", s == 409, str(r))

    # claim: no code no key -> 401; wrong code -> 401; code -> ok
    s, r = req("POST", f"/agent-tasks/{tid}/claim", key=None,
               body={"agent_name": "worker"})
    check("claim without credential -> 401", s == 401, str(r))
    s, r = req("POST", f"/agent-tasks/{tid}/claim", key=None,
               body={"agent_name": "worker", "claim_code": "wrong"})
    check("claim wrong code -> 401", s == 401, str(r))
    s, claimed = req("POST", f"/agent-tasks/{tid}/claim", key=None,
                     body={"agent_name": "worker",
                           "claim_code": created["claim_code"]})
    check("loopback claim-code claim -> claimed + secret once",
          s == 200 and claimed["task"]["status"] == "claimed"
          and claimed["claim_secret"], str(claimed))
    secret = claimed["claim_secret"]
    s, r = req("POST", f"/agent-tasks/{tid}/claim", body={
        "agent_name": "worker2"})
    check("second claim -> 409", s == 409, str(r))

    # result with wrong then right secret
    s, r = req("POST", f"/agent-tasks/{tid}/result", key=None,
               body={"claim_secret": "wrong", "summary": MARK})
    check("result wrong secret -> 401", s == 401, str(r))
    s, r = req("POST", f"/agent-tasks/{tid}/result", key=None,
               body={"claim_secret": secret,
                     "summary": MARK + "-summary"})
    check("result -> pending_user_confirm",
          s == 200
          and r["task"]["status"] == "pending_user_confirm", str(r))

    # no self-approval: creator credential cannot confirm
    s, r = req("POST", f"/admin/agent-tasks/{tid}/confirm",
               key=bound_key, headers=bound_headers, body={})
    check("creator credential confirm -> 401/403",
          s in (401, 403), str((s, r)))
    s, r = req("POST", f"/admin/agent-tasks/{tid}/confirm", body={})
    check("admin confirm -> confirmed",
          s == 200 and r["task"]["status"] == "confirmed", str(r))
    s, r = req("POST", f"/admin/agent-tasks/{tid}/reject", body={})
    check("reject after confirm -> 409", s == 409, str(r))

    # admin-created task: admin claim path + reject path
    s, created2 = req("POST", "/agent-tasks",
                      body={"title": "t2", "detail": "d2"})
    tid2 = created2["task"]["id"]
    s, claimed2 = req("POST", f"/agent-tasks/{tid2}/claim",
                      body={"agent_name": "worker"})
    check("admin-key claim", s == 200
          and claimed2["task"]["status"] == "claimed", str(claimed2))
    s, r = req("POST", f"/agent-tasks/{tid2}/result", key=None,
               body={"claim_secret": claimed2["claim_secret"],
                     "summary": "done2"})
    s, r = req("POST", f"/admin/agent-tasks/{tid2}/reject", body={})
    check("admin reject -> rejected",
          s == 200 and r["task"]["status"] == "rejected", str(r))

    # audit log must not contain task content
    audit_path = os.environ["MUSE_AGENT_AUDIT_FILE"]
    audit = open(audit_path, encoding="utf-8").read() \
        if os.path.exists(audit_path) else ""
    check("audit has no task content", MARK not in audit)
    check("audit has task event types",
          "agent_task_created" in audit
          and "agent_task_decided" in audit)
finally:
    srv.shutdown()

unit = unittest.TestLoader().loadTestsFromModule(sys.modules[__name__])
unit_result = unittest.TextTestRunner(verbosity=1).run(unit)
failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} http checks, "
      f"unit {'ok' if unit_result.wasSuccessful() else 'FAILED'}")
sys.exit(1 if failed or not unit_result.wasSuccessful() else 0)
