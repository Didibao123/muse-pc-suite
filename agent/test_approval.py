"""Remote approval tests. Run: python3 test_approval.py"""
import json, os, socket, subprocess, sys, tempfile, time
import unittest, urllib.request, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from core.approval import ApprovalStore


class TestStore(unittest.TestCase):
    def test_bind_once_and_expiry(self):
        now = [1000.0]
        store = ApprovalStore(clock=lambda: now[0])
        code, _ = store.create_code()
        token = store.bind(code)
        self.assertTrue(token)
        self.assertIsNone(store.bind(code))  # one-time
        self.assertTrue(store.valid_session(token))
        now[0] += 3601
        self.assertFalse(store.valid_session(token))

    def test_wrong_code_attempts_lock(self):
        store = ApprovalStore()
        code, _ = store.create_code()
        for _ in range(6):
            self.assertIsNone(store.bind("ZZZZ-ZZZZ"))
        self.assertIsNone(store.bind(code))  # locked out


class TestAgentApproval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="approval-agent-")
        cls.root = os.path.join(cls.tmp, "root"); os.makedirs(cls.root)
        sk = socket.socket(); sk.bind(("127.0.0.1", 0))
        cls.port = sk.getsockname()[1]; sk.close()
        cls.cfg_path = os.path.join(cls.tmp, "config.json")
        cfg = {"bind_host": "127.0.0.1", "port": cls.port,
               "allowedRoots": [cls.root],
               "permissions": {"read": True, "write": True,
                               "shell": False, "gui": False,
                               "unsafe": False},
               "confirm_required_for": ["write"],
               "key_file": os.path.join(cls.tmp, "key.txt")}
        json.dump(cfg, open(cls.cfg_path, "w"))
        cls.key_file = cfg["key_file"]
        env = dict(os.environ, MUSE_AGENT_CONFIG=cls.cfg_path)
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "agent.py")], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls.base = f"http://127.0.0.1:{cls.port}"
        for _ in range(50):
            try:
                cls.key = open(cls.key_file).read().strip()
                if cls._req("GET", "/health", key=cls.key).get("ok"):
                    break
            except Exception:
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate(); cls.proc.wait(timeout=5)

    @classmethod
    def _req(cls, method, path, body=None, key=None, session=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-Key"] = key
        if session:
            headers["X-Approval-Session"] = session
        r = urllib.request.Request(
            cls.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                raw = resp.read()
                try:
                    return json.loads(raw)
                except Exception:
                    return {"_html": raw.decode("utf-8", "replace")}
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return {"_status": e.code, **json.loads(raw)}
            except Exception:
                return {"_status": e.code}

    def test_flow(self):
        # default off: page and bind 404
        self.assertEqual(self._req("GET", "/approval")["_status"], 404)
        self.assertEqual(self._req("POST", "/approval/bind",
                                   {"code": "XXXX-XXXX"})["_status"], 404)
        # enable + code (admin main key)
        self.assertTrue(self._req("POST", "/admin/remote-approval",
                                  {"enabled": True},
                                  key=self.key)["ok"])
        page = self._req("GET", "/approval")
        self.assertIn("远程审批", page["_html"])
        code = self._req("POST", "/admin/approval/code", {},
                         key=self.key)["code"]
        # agent key alone cannot decide (no session) -> no self-approve
        self.assertEqual(self._req("POST", "/approval/decide",
                                   {"id": "x", "approve": True},
                                   key=self.key)["_status"], 401)
        bound = self._req("POST", "/approval/bind", {"code": code})
        self.assertTrue(bound["ok"])
        session = bound["session"]
        # queue a write confirmation, approve from phone session
        queued = self._req("POST", "/files/write",
                           {"path": os.path.join(self.root, "a.txt"),
                            "content": "hi"}, key=self.key)
        cid = queued["confirmation_id"]
        pending = self._req("POST", "/approval/pending", {},
                            session=session)
        self.assertEqual([p["id"] for p in pending["pending"]], [cid])
        decided = self._req("POST", "/approval/decide",
                            {"id": cid, "approve": True},
                            session=session)
        self.assertEqual(decided["status"], "approved")
        self.assertEqual(open(os.path.join(self.root, "a.txt")).read(),
                         "hi")
        # disable revokes sessions
        self._req("POST", "/admin/remote-approval",
                  {"enabled": False}, key=self.key)
        self.assertEqual(self._req("POST", "/approval/pending", {},
                                   session=session)["_status"], 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
