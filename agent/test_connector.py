"""E2E: official-connector entrance (Streamable HTTP MCP, dual mode).

Proves: mode off -> /mcp 404; public needs second confirm; lan mode
handshake + session header + tools/list == stdio 18 tools, no approve/
admin; Bearer connector token works, main key and pairing credential
refused; write queues pending_confirmation, file not created; rate
limit + auth-failure lockout; audit log carries no token/content.
Run: python3 test_connector.py
"""
import hashlib, json, os, socket, subprocess, sys, tempfile, time
import unittest, urllib.request, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def free_port():
    sk = socket.socket(); sk.bind(("127.0.0.1", 0))
    port = sk.getsockname()[1]; sk.close(); return port


class ConnectorE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="connector-test-")
        cls.root = os.path.join(cls.tmp, "root"); os.makedirs(cls.root)
        with open(os.path.join(cls.root, "hello.txt"), "w") as f:
            f.write("hi-connector")
        cls.port = free_port()
        cls.cfg = {
            "bind_host": "127.0.0.1", "port": cls.port,
            "allowedRoots": [cls.root],
            "permissions": {"read": True, "write": True, "shell": False,
                            "gui": False, "unsafe": False},
            "confirm_required_for": ["write", "shell", "gui", "unsafe"],
            "key_file": os.path.join(cls.tmp, "key.txt"),
            "bound_keys": {"enabled": True,
                           "store_file": os.path.join(cls.tmp, "bound.json")},
            "connector": {"mode": "off", "rate_limit_per_minute": 8,
                          "auth_fail_limit": 3},
        }
        cfg_path = os.path.join(cls.tmp, "config.json")
        with open(cfg_path, "w") as f:
            json.dump(cls.cfg, f)
        cls.audit = os.path.join(cls.tmp, "agent-audit.jsonl")
        env = dict(os.environ, MUSE_AGENT_CONFIG=cfg_path,
                   MUSE_AGENT_AUDIT_FILE=cls.audit)
        cls.agent = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "agent.py")], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if os.path.exists(cls.cfg["key_file"]):
                break
            time.sleep(0.1)
        cls.key = open(cls.cfg["key_file"]).read().strip()
        for _ in range(50):
            try:
                cls.call("GET", "/health", key=cls.key); break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.agent.terminate()
        try:
            cls.agent.wait(timeout=5)
        except Exception:
            cls.agent.kill()

    @classmethod
    def call(cls, method, path, body=None, key=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        hdrs = {"Content-Type": "application/json"}
        if key:
            hdrs["X-Key"] = key
        hdrs.update(headers or {})
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.port}{path}", method=method,
            data=data, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"{}"), resp.headers
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw or b"{}"), e.headers
            except Exception:
                return e.code, {}, e.headers

    def raw_keepalive(self, requests):
        """Send (method, path, body, headers) sequentially on ONE
        socket and return status codes. This is the Serve connection
        -pool shape that exposed unread-body framing corruption."""
        codes = []
        with socket.create_connection(("127.0.0.1", self.port),
                                      timeout=5) as sk:
            stream = sk.makefile("rb")
            for method, path, body, headers in requests:
                payload = (json.dumps(body).encode()
                           if body is not None else b"")
                lines = [f"{method} {path} HTTP/1.1",
                         "Host: 127.0.0.1",
                         "Content-Type: application/json",
                         f"Content-Length: {len(payload)}"]
                lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
                sk.sendall(("\r\n".join(lines) + "\r\n\r\n").encode()
                           + payload)
                status_line = stream.readline().decode(errors="replace")
                codes.append(int(status_line.split()[1]))
                length = 0
                while True:
                    line = stream.readline()
                    if line in (b"\r\n", b"\n", b""):
                        break
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])
                if length:
                    stream.read(length)
        return codes

    def test_0_early_replies_consume_body_on_keepalive(self):
        rpc_body = {"jsonrpc": "2.0", "id": 1, "method": "ping",
                    "params": {}}
        # Connector still off: repeated 404s, never a framing 400.
        self.assertEqual(
            self.raw_keepalive(
                [("POST", "/mcp", rpc_body, {})] * 4),
            [404, 404, 404, 404])
        # Generic authed() failure: repeated 401s on one socket, then
        # a valid request on that same socket still parses.
        codes = self.raw_keepalive(
            [("POST", "/exec", {"cmd": "echo nope"},
              {"X-Key": "wrong"})] * 4
            + [("GET", "/health", None, {"X-Key": self.key})])
        self.assertEqual(codes, [401, 401, 401, 401, 200])

    def rpc(self, method, params=None, token=None, sid=None, mid=1):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if sid:
            headers["Mcp-Session-Id"] = sid
        return self.call("POST", "/mcp",
                         {"jsonrpc": "2.0", "id": mid, "method": method,
                          "params": params or {}}, headers=headers)

    def test_1_mode_off_404_and_public_needs_confirm(self):
        status, _b, _h = self.rpc("initialize")
        self.assertEqual(status, 404)
        status, body, _ = self.call(
            "POST", "/admin/connector/mode", {"mode": "public"},
            key=self.key)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "public_confirm_required")
        # still off after refused public switch
        status, _b, _h = self.rpc("initialize")
        self.assertEqual(status, 404)
        status, body, _ = self.call(
            "POST", "/admin/connector/mode", {"mode": "lan"}, key=self.key)
        self.assertEqual(status, 200)
        self.assertIn("tailscale serve", body["guidance"])

    def test_2_token_issue_hash_only_and_auth_isolation(self):
        status, body, _ = self.call(
            "POST", "/admin/connector/token", {}, key=self.key)
        self.assertEqual(status, 200)
        self.__class__.token = body["token"]
        self.__class__.token_name = body["name"]
        store = open(self.cfg["bound_keys"]["store_file"]).read()
        self.assertNotIn(self.token, store)  # hash only on disk
        self.assertIn(hashlib.sha256(self.token.encode()).hexdigest(),
                      store)
        # main key refused on connector entrance
        status, _b, _h = self.rpc("initialize", token=self.key)
        self.assertEqual(status, 401)
        # pairing-purpose credential refused too
        status, pair, _ = self.call(
            "POST", "/admin/keys",
            {"name": "pairing-x", "origin": "127.0.0.1"}, key=self.key)
        self.assertEqual(status, 200)
        status, _b, _h = self.rpc("initialize", token=pair["key"])
        self.assertEqual(status, 401)

    def test_3_handshake_tools_and_calls(self):
        # fresh limiter window: previous failures counted toward lockout;
        # success below must come before fail_limit is reached (3 fails
        # already: main key + pairing = 2). One good auth clears fails.
        status, body, headers = self.rpc(
            "initialize", {"protocolVersion": "2025-03-26"},
            token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["serverInfo"]["name"],
                         "muse-pc-agent")
        sid = headers.get("Mcp-Session-Id")
        self.assertTrue(sid)
        self.__class__.sid = sid
        status, body, _ = self.rpc("tools/list", token=self.token, sid=sid)
        self.assertEqual(status, 200)
        names = [t["name"] for t in body["result"]["tools"]]
        from core.mcp_tools import TOOLS
        self.assertEqual(names, [t[0] for t in TOOLS])
        self.assertEqual(len(names), 18)
        for forbidden in names:
            self.assertNotIn("approve", forbidden)
            self.assertNotIn("admin", forbidden)
        # read works
        status, body, _ = self.rpc(
            "tools/call",
            {"name": "pc_read_file",
             "arguments": {"path": os.path.join(self.root, "hello.txt")}},
            token=self.token, sid=sid)
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"]["structuredContent"]["content"], "hi-connector")
        # write queues, file NOT created (no self-approval path)
        target = os.path.join(self.root, "nope.txt")
        status, body, _ = self.rpc(
            "tools/call",
            {"name": "pc_write_file",
             "arguments": {"path": target, "content": "secret-content"}},
            token=self.token, sid=sid)
        self.assertEqual(
            body["result"]["structuredContent"]["status"],
            "pending_confirmation")
        self.assertFalse(os.path.exists(target))
        # bogus session refused
        status, _b, _h = self.rpc("ping", token=self.token, sid="bogus")
        self.assertEqual(status, 404)
        # GET /mcp -> 405, session not killed
        status, _b, _h = self.call("GET", "/mcp")
        self.assertEqual(status, 405)
        status, body, _ = self.rpc("ping", token=self.token, sid=sid)
        self.assertEqual(status, 200)

    def test_4_rate_limit_and_lockout(self):
        # Connector auth failure on a pooled keep-alive socket:
        # 401 (then possibly 429 once limited), never framing 400.
        rpc_body = {"jsonrpc": "2.0", "id": 1, "method": "ping",
                    "params": {}}
        pooled = self.raw_keepalive(
            [("POST", "/mcp", rpc_body, {})] * 6)
        self.assertEqual(pooled[0], 401)
        self.assertTrue(set(pooled) <= {401, 429}, pooled)
        # Audit P0-6: bad tokens get 429 from their own buckets but
        # must NOT lock out the legitimate token (tunnel sources all
        # collapse to 127.0.0.1).
        codes = []
        for _ in range(40):
            status, _b, _h = self.rpc("ping", token="bad-token-value")
            codes.append(status)
        self.assertIn(429, codes)
        status, _b, _h = self.rpc("ping", token=self.token, sid=self.sid)
        self.assertEqual(status, 200)

    def test_5_audit_has_no_token_or_content(self):
        audit = self.audit
        if os.path.exists(audit):
            text = open(audit, encoding="utf-8", errors="replace").read()
            self.assertNotIn(self.token, text)
            self.assertNotIn("secret-content", text)


class ConnectorLogic(unittest.TestCase):
    def test_message_has_no_token_and_modes(self):
        from core import connector
        msg = connector.connector_message("https://pc.example.ts.net/mcp",
                                          "public")
        self.assertIn("安全录入卡片", msg)
        self.assertIn("不要让我把令牌发到聊天里", msg)
        self.assertEqual(connector.normalize_mode("bogus"), "off")
        self.assertEqual(connector.normalize_mode("lan"), "lan")

    def test_limiter_lockout(self):
        # Per-presented-hash failure lock + per-token/global rate:
        # failures never lock a valid token bucket.
        from core import connector
        lim = connector.RateLimiter(per_minute=2, fail_limit=2,
                                    lock_seconds=60)
        lim.record_failure("badhash", now=1000)
        lim.record_failure("badhash", now=1001)
        self.assertTrue(lim.locked("badhash", now=1002))
        self.assertTrue(lim.auth_failure_limited("badhash", now=1002))
        self.assertTrue(lim.allow_token("good", now=1002))
        self.assertTrue(lim.allow_token("good", now=1002))
        self.assertFalse(lim.allow_token("good", now=1002))  # per-token
        self.assertTrue(lim.allow_token("other", now=1002))


if __name__ == "__main__":
    unittest.main(verbosity=2)
