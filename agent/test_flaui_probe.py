"""FlaUI bridge selfcheck probe: TCP-up alone must never read as
healthy. Key missing/unreadable/empty, bridge unreachable, auth
rejected and bridge errors each report unavailable with a reason;
only an authenticated tools/list round-trip reports ok. The key
value must never leak into the detail."""
import json, os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core.flaui import flaui_bridge_probe

KEY = "test-bridge-key-not-a-real-secret"


class _Bridge(BaseHTTPRequestHandler):
    mode = "ok"  # ok | auth | error | rpc_error | garbage

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.mode == "auth" or self.headers.get("X-Bridge-Key") != KEY:
            return self._reply(401, {"error": "bad key"})
        if self.mode == "error":
            return self._reply(500, {"error": "flaui died"})
        if self.mode == "rpc_error":
            return self._reply(200, {"error": {"code": -1}})
        if self.mode == "garbage":
            body = b"not json"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self._reply(200, {"result": {"tools": [{"name": "windows_list_windows"}]}})

    def _reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FlaUIProbe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.key_path = os.path.join(self.tmp.name, "flaui-bridge-key.txt")
        with open(self.key_path, "w", encoding="utf-8") as f:
            f.write(KEY)
        _Bridge.mode = "ok"
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Bridge)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/"

    def tearDown(self):
        self.srv.shutdown()
        self.tmp.cleanup()

    def probe(self, **kw):
        ok, detail = flaui_bridge_probe(
            kw.pop("key_path", self.key_path),
            url=kw.pop("url", self.url), timeout=3, **kw)
        self.assertNotIn(KEY, detail)
        return ok, detail

    def test_authenticated_ok(self):
        ok, detail = self.probe()
        self.assertTrue(ok, detail)

    def test_key_missing(self):
        ok, detail = self.probe(key_path=self.key_path + ".nope")
        self.assertFalse(ok)
        self.assertIn("key_missing", detail)

    def test_key_unreadable(self):
        # ACL-denied read (the real-machine failure): open() raises
        # PermissionError even though the bridge port is listening.
        from unittest import mock
        with mock.patch("builtins.open",
                        side_effect=PermissionError(13, "denied")):
            ok, detail = self.probe()
        self.assertFalse(ok)
        self.assertIn("key_unreadable", detail)

    def test_key_empty(self):
        open(self.key_path, "w").close()
        ok, detail = self.probe()
        self.assertFalse(ok)
        self.assertIn("key_empty", detail)

    def test_bridge_unreachable(self):
        self.srv.shutdown()
        ok, detail = self.probe()
        self.assertFalse(ok)
        self.assertIn("bridge_unreachable", detail)

    def test_auth_failed(self):
        with open(self.key_path, "w", encoding="utf-8") as f:
            f.write("wrong-key")
        ok, detail = self.probe()
        self.assertFalse(ok)
        self.assertIn("auth_failed", detail)

    def test_bridge_error_http500(self):
        _Bridge.mode = "error"
        ok, detail = self.probe()
        self.assertFalse(ok)
        self.assertIn("bridge_error", detail)

    def test_bridge_rpc_error_and_garbage(self):
        for mode in ("rpc_error", "garbage"):
            _Bridge.mode = mode
            ok, detail = self.probe()
            self.assertFalse(ok, mode)
            self.assertIn("bridge_error", detail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
