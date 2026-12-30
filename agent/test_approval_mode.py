"""Approval mode tiers: per_action (default) / session / allow_all.
Run: python3 test_approval_mode.py"""
import json, os, socket, subprocess, sys, tempfile, time
import unittest, urllib.request, urllib.error
HERE = os.path.dirname(os.path.abspath(__file__))


class TestApprovalMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="approval-mode-")
        cls.root = os.path.join(cls.tmp, "root"); os.makedirs(cls.root)
        sk = socket.socket(); sk.bind(("127.0.0.1", 0))
        cls.port = sk.getsockname()[1]; sk.close()
        cls.cfg_path = os.path.join(cls.tmp, "config.json")
        cfg = {"bind_host": "127.0.0.1", "port": cls.port,
               "allowedRoots": [cls.root], "shell_mode": "direct",
               "permissions": {"read": True, "write": True,
                               "shell": True, "gui": False,
                               "unsafe": True},
               "confirm_required_for": ["write", "shell", "gui", "unsafe"],
               "key_file": os.path.join(cls.tmp, "key.txt")}
        json.dump(cfg, open(cls.cfg_path, "w"))
        env = dict(os.environ, MUSE_AGENT_CONFIG=cls.cfg_path)
        os.environ["no_proxy"] = "127.0.0.1,localhost"
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "agent.py")], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls.base = f"http://127.0.0.1:{cls.port}"
        for _ in range(50):
            try:
                cls.key = open(cfg["key_file"]).read().strip()
                if cls._req("GET", "/health")[1].get("ok"):
                    break
            except Exception:
                time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()

    @classmethod
    def _req(cls, method, path, body=None):
        req = urllib.request.Request(
            cls.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Key": cls.key,
                     "Content-Type": "application/json"})
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def _exec(self):
        return self._req("POST", "/exec",
                         {"cmd": "echo approval-mode-test",
                          "cwd": self.root})

    def test_tiers(self):
        # default per_action: queued
        st, h = self._req("GET", "/health")
        self.assertEqual(h["approval_mode"], "per_action")
        st, b = self._exec()
        self.assertEqual(st, 202, b)
        # bad mode rejected
        st, b = self._req("POST", "/admin/approval-mode",
                          {"mode": "yolo"})
        self.assertEqual(st, 400)
        # allow_all: direct execution
        st, b = self._req("POST", "/admin/approval-mode",
                          {"mode": "allow_all"})
        self.assertEqual((st, b["approval_mode"]), (200, "allow_all"))
        st, b = self._exec()
        self.assertEqual(st, 200, b)
        self.assertIn("approval-mode-test", json.dumps(b))
        # back to per_action: queued again
        self._req("POST", "/admin/approval-mode",
                  {"mode": "per_action"})
        st, b = self._exec()
        self.assertEqual(st, 202, b)
        cid = b["confirmation_id"]
        # session: approve once, next runs directly
        self._req("POST", "/admin/approval-mode", {"mode": "session"})
        st, b = self._req("POST", f"/confirmations/{cid}/approve", {})
        self.assertEqual(st, 200, b)
        st, b = self._exec()
        self.assertEqual(st, 200, b)
        # leaving session closes the window
        self._req("POST", "/admin/approval-mode",
                  {"mode": "per_action"})
        st, b = self._exec()
        self.assertEqual(st, 202, b)


if __name__ == "__main__":
    unittest.main(verbosity=2)
