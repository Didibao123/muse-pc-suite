#!/usr/bin/env python3
"""Client for Muse PC Agent.

Pairing (first connection, no key needed yet):
  python client.py pairing http://100.x.x.x:8101 XXXX-XXXX

Configuration (environment variables):
  MUSE_AGENT_HOST      agent host (default 127.0.0.1; set to your
                       Tailscale/LAN IP for remote use)
  MUSE_AGENT_PORT      agent port (default 8101)
  MUSE_AGENT_KEY       agent key directly, or
  MUSE_AGENT_KEY_FILE  path to a file containing the key
                       (default: agent-key.txt next to this file)
  HTTPS_PROXY          optional; when set, connections go through an
                       HTTP CONNECT tunnel, otherwise direct.
"""
import base64, json, os, socket, sys, time, urllib.parse

HOST = os.environ.get("MUSE_AGENT_HOST", "127.0.0.1")
PORT = int(os.environ.get("MUSE_AGENT_PORT", "8101"))
_key = None

def get_key():
    global _key
    if _key: return _key
    _key = os.environ.get("MUSE_AGENT_KEY", "").strip()
    if _key: return _key
    key_file = os.environ.get(
        "MUSE_AGENT_KEY_FILE",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent-key.txt"))
    _key = open(key_file, encoding="utf-8").read().strip()
    return _key

_sock = None
_buf = b""
def _connect():
    global _sock, _buf
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not proxy:  # direct connection
        _sock = socket.create_connection((HOST, PORT), timeout=15)
        _buf = b""
        return
    u = urllib.parse.urlparse(proxy)
    s = socket.create_connection((u.hostname, u.port or 3128), timeout=15)
    auth = ""
    if u.username:
        token = base64.b64encode(f"{u.username}:{u.password or ''}".encode()).decode()
        auth = f"Proxy-Authorization: Basic {token}\r\n"
    s.sendall(f"CONNECT {HOST}:{PORT} HTTP/1.1\r\nHost: {HOST}:{PORT}\r\n{auth}\r\n".encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(4096)
        if not chunk: raise RuntimeError("proxy closed during CONNECT")
        buf += chunk
    if b" 200" not in buf.split(b"\r\n")[0]:
        raise RuntimeError(f"CONNECT failed: {buf[:200]!r}")
    _sock, _buf = s, buf.split(b"\r\n\r\n", 1)[1]

def call(method, path, body=None, timeout=60, headers=None):
    global _sock, _buf
    payload = json.dumps(body).encode() if body is not None else b""
    for attempt in (1, 2):
        try:
            if _sock is None: _connect()
            extra = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
            req = (f"{method} {path} HTTP/1.1\r\nHost: {HOST}:{PORT}\r\nX-Key: {get_key()}\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n{extra}\r\n").encode() + payload
            _sock.sendall(req)
            _sock.settimeout(timeout)
            data = _buf; _buf = b""
            while b"\r\n\r\n" not in data:
                chunk = _sock.recv(65536)
                if not chunk: raise RuntimeError("closed")
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            length = 0
            for line in head.decode(errors="replace").splitlines()[1:]:
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1].strip())
            while len(rest) < length:
                chunk = _sock.recv(65536)
                if not chunk: raise RuntimeError("closed_mid_body")
                rest += chunk
            _buf = rest[length:]
            status = int(head.split()[1]) if head.split() else 0
            return status, head.decode(errors="replace"), rest[:length]
        except Exception:
            try: _sock.close()
            except Exception: pass
            _sock, _buf = None, b""
            if attempt == 2: raise

if __name__ == "__main__":
    t = time.time()
    if sys.argv[1:2] == ["pairing"]:
        # python client.py pairing <address> <code> [--name Muse]
        import pair_client
        raise SystemExit(pair_client.main(sys.argv[2:]))
    elif sys.argv[1:] == ["health"]:
        st, _, b = call("GET", "/health"); print(st, b.decode()[:400])
    elif sys.argv[1:2] == ["exec"]:
        st, _, b = call("POST", "/exec", {"cmd": sys.argv[2]}); print(st, b.decode(errors="replace")[:2000])
    elif sys.argv[1:2] == ["screenshot"]:
        st, _, b = call("GET", "/screenshot", timeout=60)
        out = sys.argv[2] if len(sys.argv) > 2 else "/tmp/agent-shot.png"
        open(out, "wb").write(b); print(st, len(b), out)
    print("ms", round((time.time() - t) * 1000))
