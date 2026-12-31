"""Audit-fix regressions (2026-12-30): strict bools at the HTTP edge,
governed undo, filtered file search. Real agent subprocess.
Run: python3 -m unittest test_audit_fixes -v"""
import json, os, socket, subprocess, sys, tempfile, time, unittest
import urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


class TAuditFixesE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="agent-audit-")
        cls.root = os.path.join(cls.tmp, "root"); os.makedirs(cls.root)
        cls.other = os.path.join(cls.tmp, "other"); os.makedirs(cls.other)
        port = socket.socket(); port.bind(("127.0.0.1", 0))
        cls.port = port.getsockname()[1]; port.close()
        cls.cfg = {"bind_host": "127.0.0.1", "port": cls.port,
                   "allowedRoots": [cls.root],
                   "permissions": {"read": True, "write": True,
                                   "shell": False, "gui": False,
                                   "unsafe": False},
                   "confirm_required_for": ["write"],
                   "remote_approval": {"enabled": True},
                   "bound_keys": {"enabled": True,
                                  "store_file": os.path.join(
                                      cls.tmp, "bound.json")},
                   "key_file": os.path.join(cls.tmp, "key.txt")}
        cls.cfg_path = os.path.join(cls.tmp, "config.json")
        cls._write_cfg()
        env = dict(os.environ, MUSE_AGENT_CONFIG=cls.cfg_path)
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "agent.py")], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(100):
            if os.path.exists(cls.cfg["key_file"]):
                break
            time.sleep(0.1)
        cls.key = open(cls.cfg["key_file"]).read().strip()
        for _ in range(100):
            try:
                cls.req("GET", "/health"); break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def _write_cfg(cls):
        json.dump(cls.cfg, open(cls.cfg_path, "w"))
        # force a distinct mtime so hot-reload always notices
        future = time.time() + 2
        os.utime(cls.cfg_path, (future, future))

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()

    @classmethod
    def req(cls, method, path, body=None, headers=None):
        h = {"Content-Type": "application/json", "X-Key": cls.key}
        h.update(headers or {})
        r = urllib.request.Request(f"http://127.0.0.1:{cls.port}" + path,
                                   method=method,
                                   data=json.dumps(body).encode()
                                   if body is not None else None,
                                   headers=h)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def _write_approved(self, path, content):
        s, r = self.req("POST", "/files/write",
                        {"path": path, "content": content})
        self.assertEqual(s, 202, r)
        s, r = self.req("POST",
                        f"/confirmations/{r['confirmation_id']}/approve", {})
        self.assertTrue(r["ok"], r)

    def test_01_permissions_string_false_rejected(self):
        s, r = self.req("POST", "/admin/permissions",
                        {"permissions": {"write": "false"}})
        self.assertEqual(s, 400, r)
        s, r = self.req("GET", "/health")
        self.assertTrue(r["permissions"]["write"])

    def test_02_approval_approve_string_false_never_approves(self):
        target = os.path.join(self.root, "approval.txt")
        s, r = self.req("POST", "/files/write",
                        {"path": target, "content": "x"})
        self.assertEqual(s, 202, r)
        cid = r["confirmation_id"]
        s, r = self.req("POST", "/admin/approval/code", {})
        code = r["code"]
        s, r = self.req("POST", "/approval/bind", {"code": code})
        session = r["session"]
        s, r = self.req("POST", "/approval/decide",
                        {"id": cid, "approve": "false"},
                        headers={"X-Approval-Session": session})
        self.assertEqual(s, 400, r)
        self.assertFalse(os.path.exists(target))
        # pending not consumed: a real bool reject still works
        s, r = self.req("POST", "/approval/decide",
                        {"id": cid, "approve": False},
                        headers={"X-Approval-Session": session})
        self.assertEqual(r.get("status"), "rejected", r)
        self.assertFalse(os.path.exists(target))

    def test_03_undo_governance_confirm_stop_whitelist(self):
        target = os.path.join(self.root, "note.txt")
        self._write_approved(target, "v1")
        self._write_approved(target, "v2")
        # write confirm policy applies to undo: queued, not executed
        s, r = self.req("POST", "/undo", {})
        self.assertEqual(s, 202, r)
        self.assertEqual(open(target).read(), "v2")
        s, r = self.req("POST",
                        f"/confirmations/{r['confirmation_id']}/approve", {})
        self.assertTrue(r["ok"], r)
        self.assertEqual(open(target).read(), "v1")
        # emergency stop refuses undo (stack kept)
        self.req("POST", "/admin/stop", {"seconds": 30})
        s, r = self.req("POST", "/undo", {})
        self.assertEqual(s, 423, r)
        self.assertEqual(r["error"], "emergency_stop_active")
        self.req("POST", "/admin/resume", {})
        # whitelist shrink: inverse path re-checked, refused
        self.cfg["allowedRoots"] = [self.other]
        self._write_cfg()
        s, r = self.req("POST", "/undo", {})
        self.assertEqual(s, 403, r)
        self.assertEqual(r["error"], "path_outside_allowed_roots")
        self.cfg["allowedRoots"] = [self.root]
        self._write_cfg()
        s, r = self.req("POST", "/undo", {})
        self.assertEqual(s, 202, r)  # governed again, queued for confirm
        s, r = self.req("POST",
                        f"/confirmations/{r['confirmation_id']}/reject", {})
        self.assertEqual(r.get("status"), "rejected", r)

    def test_04_search_never_returns_key_or_outside_root(self):
        # self-contained: a prior test's whitelist shrink must not
        # cascade into this one if it failed mid-restore
        self.cfg["allowedRoots"] = [self.root]
        self._write_cfg()
        open(os.path.join(self.root, "agent-key.txt"), "w").write("k")
        open(os.path.join(self.root, "findme.txt"), "w").write("x")
        s, rb = self.req("POST", "/admin/index/rebuild", {})
        self.assertGreaterEqual(rb.get("indexed", 0), 1, rb)
        s, r = self.req("GET", "/files/search?q=agent-key")
        self.assertEqual(r["results"], [], r)
        s, r = self.req("GET", "/files/search?q=findme")
        self.assertEqual(len(r["results"]), 1, r)
        # shrink whitelist: previously indexed path must disappear
        self.cfg["allowedRoots"] = [self.other]
        self._write_cfg()
        s, r = self.req("GET", "/files/search?q=findme")
        self.assertEqual(r["results"], [], r)
        self.cfg["allowedRoots"] = [self.root]
        self._write_cfg()


if __name__ == "__main__":
    unittest.main(verbosity=2)
