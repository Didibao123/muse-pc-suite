"""E2E: agent.py (dynamic port) + mcp_server.py over stdio JSON-RPC.

Proves: initialize, tools/list, read-only call succeeds, a write that needs
confirmation is queued (pending_confirmation) and NOT executed, wrong key
is rejected, and no approve tool exists.
Run: python3 test_mcp.py
"""
import hashlib, json, os, socket, subprocess, sys, tempfile, time, unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

def free_port():
    sk = socket.socket(); sk.bind(("127.0.0.1", 0))
    port = sk.getsockname()[1]; sk.close(); return port

class McpE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="mcp-test-")
        cls.root = os.path.join(cls.tmp, "root"); os.makedirs(cls.root)
        with open(os.path.join(cls.root, "hello.txt"), "w") as f:
            f.write("hi-mcp")
        cls.port = free_port()
        cfg = {
            "bind_host": "127.0.0.1", "port": cls.port,
            "allowedRoots": [cls.root],
            "permissions": {"read": True, "write": True, "shell": True,
                            "gui": False, "unsafe": False},
            "confirm_required_for": ["write", "shell", "gui", "unsafe"],
            "update_policy": "notify_only",
            "key_file": os.path.join(cls.tmp, "key.txt"),
            "pin_sha256": hashlib.sha256(b"1234").hexdigest(),
        }
        cfg_path = os.path.join(cls.tmp, "config.json")
        with open(cfg_path, "w") as f:
            json.dump(cfg, f)
        env = dict(os.environ, MUSE_AGENT_CONFIG=cfg_path)
        cls.agent = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "agent.py")], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if os.path.exists(cfg["key_file"]):
                break
            time.sleep(0.1)
        cls.key = open(cfg["key_file"]).read().strip()
        for _ in range(50):  # wait until HTTP answers
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{cls.port}/health",
                    headers={"X-Key": cls.key})
                urllib.request.urlopen(req, timeout=2).read(); break
            except Exception:
                time.sleep(0.1)
        cls.mcp = cls._start_mcp(cls.key)

    @classmethod
    def _start_mcp(cls, key):
        env = dict(os.environ,
                   MUSE_AGENT_URL=f"http://127.0.0.1:{cls.port}",
                   MUSE_AGENT_KEY=key)
        return subprocess.Popen(
            [sys.executable, os.path.join(HERE, "mcp_server.py")], env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')

    @classmethod
    def tearDownClass(cls):
        for p in (cls.mcp, cls.agent):
            p.terminate()
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()

    def rpc(self, proc, method, params=None, mid=1):
        proc.stdin.write(json.dumps(
            {"jsonrpc": "2.0", "id": mid, "method": method,
             "params": params or {}}) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    def call_tool(self, name, args=None, proc=None):
        r = self.rpc(proc or self.mcp, "tools/call",
                     {"name": name, "arguments": args or {}})
        return r["result"]

    def test_1_initialize(self):
        r = self.rpc(self.mcp, "initialize",
                     {"protocolVersion": "2024-11-05", "capabilities": {},
                      "clientInfo": {"name": "test", "version": "0"}})
        self.assertEqual(r["result"]["serverInfo"]["name"], "muse-pc-agent")
        self.assertIn("tools", r["result"]["capabilities"])
        # notification gets no reply; next ping must be the next line
        self.mcp.stdin.write(json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.mcp.stdin.flush()
        self.assertEqual(self.rpc(self.mcp, "ping")["result"], {})

    def test_2_tools_list_no_approve_no_admin(self):
        r = self.rpc(self.mcp, "tools/list")
        names = [t["name"] for t in r["result"]["tools"]]
        for expected in ("pc_health", "pc_read_file", "pc_write_file",
                         "pc_exec", "pc_screenshot", "pc_ui_click",
                         "pc_selfcheck", "pc_metrics", "pc_confirmations"):
            self.assertIn(expected, names)
        for forbidden in names:
            self.assertNotIn("approve", forbidden)
            self.assertNotIn("admin", forbidden)
            self.assertNotIn("rotate", forbidden)

    def test_3_readonly_call_succeeds(self):
        res = self.call_tool("pc_read_file",
                             {"path": os.path.join(self.root, "hello.txt")})
        self.assertFalse(res["isError"])
        self.assertEqual(res["structuredContent"]["content"], "hi-mcp")

    def test_4_write_needs_confirmation_not_executed(self):
        target = os.path.join(self.root, "should-not-exist-yet.txt")
        res = self.call_tool("pc_write_file",
                             {"path": target, "content": "x"})
        self.assertEqual(res["structuredContent"]["status"],
                         "pending_confirmation")
        self.assertIn("confirmation_id", res["structuredContent"])
        self.assertFalse(os.path.exists(target),
                         "write must NOT execute before human approval")
        pending = self.call_tool("pc_confirmations")
        self.assertGreaterEqual(
            len(pending["structuredContent"]["pending"]), 1)

    def test_5_wrong_key_rejected(self):
        bad = self._start_mcp("wrong-key")
        try:
            self.rpc(bad, "initialize", {"protocolVersion": "2024-11-05"})
            res = self.call_tool("pc_health", proc=bad)
            self.assertTrue(res["isError"])
            self.assertEqual(res["structuredContent"]["http_status"], 401)
        finally:
            bad.terminate(); bad.wait(timeout=5)

    def test_6_outside_roots_rejected_via_mcp(self):
        res = self.call_tool("pc_read_file", {"path": "/etc/passwd"})
        self.assertTrue(res["isError"])
        self.assertEqual(res["structuredContent"]["http_status"], 403)

if __name__ == "__main__":
    unittest.main(verbosity=2)
