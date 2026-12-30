#!/usr/bin/env python3
"""Muse-side pairing client: address + pairing code -> bound credential.

Usage (the user's Muse runs this after the user reads out the code):
  python pair_client.py http://100.x.x.x:8101 XXXX-XXXX [--name Muse]
                        [--credential-file PATH] [--timeout 600]

Flow: claim with the code -> wait while the user approves on the PC
(control center) -> receive a revocable bound credential (not the main
key) -> save it 0600 -> self-check health / read-only / confirmation
interception and report. The credential value is never printed.

Transport: direct socket, or HTTP CONNECT tunnel when HTTPS_PROXY is
set (Muse VM reaching the tailnet through its proxy).
"""
import argparse
import base64
import json
import os
import socket
import sys
import time
import urllib.parse


def _connect(host, port, timeout=15):
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    no_proxy = [h.strip().lower() for h in
                (os.environ.get("NO_PROXY") or os.environ.get("no_proxy")
                 or "").split(",") if h.strip()]
    if host in ("127.0.0.1", "localhost", "::1") or host.lower() in no_proxy:
        proxy = None  # loopback / NO_PROXY always direct
    if not proxy:
        return socket.create_connection((host, port), timeout=timeout), b""
    u = urllib.parse.urlparse(proxy)
    s = socket.create_connection((u.hostname, u.port or 3128), timeout=timeout)
    auth = ""
    if u.username:
        token = base64.b64encode(
            f"{urllib.parse.unquote(u.username)}:"
            f"{urllib.parse.unquote(u.password or '')}".encode()).decode()
        auth = f"Proxy-Authorization: Basic {token}\r\n"
    s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n"
              f"{auth}\r\n".encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(4096)
        if not chunk:
            raise RuntimeError("proxy closed during CONNECT")
        buf += chunk
    if b" 200" not in buf.split(b"\r\n")[0]:
        raise RuntimeError(f"CONNECT failed: {buf[:200]!r}")
    return s, buf.split(b"\r\n\r\n", 1)[1]


def http_json(address, method, path, body=None, headers=None, timeout=30):
    u = urllib.parse.urlparse(address if "://" in address
                              else f"http://{address}")
    host, port = u.hostname, u.port or 8101
    payload = json.dumps(body).encode() if body is not None else b""
    s, buf = _connect(host, port)
    try:
        extra = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
        req = (f"{method} {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
               f"Content-Type: application/json\r\n"
               f"Content-Length: {len(payload)}\r\n{extra}"
               f"Connection: close\r\n\r\n").encode() + payload
        s.sendall(req)
        s.settimeout(timeout)
        data = buf
        while b"\r\n\r\n" not in data:
            chunk = s.recv(65536)
            if not chunk:
                raise RuntimeError("connection closed")
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        length = 0
        for line in head.decode(errors="replace").splitlines()[1:]:
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        while len(rest) < length:
            chunk = s.recv(65536)
            if not chunk:
                break
            rest += chunk
        status = int(head.split()[1]) if head.split() else 0
        try:
            parsed = json.loads(rest[:length] or b"{}")
        except Exception:
            parsed = {"ok": False, "error": "bad_response"}
        return status, parsed
    finally:
        try:
            s.close()
        except Exception:
            pass


def default_credential_file():
    env = os.environ.get("MUSE_PC_CREDENTIAL_FILE")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), ".muse-pc-suite",
                        "credential.json")


def save_credential(path, address, credential):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    record = {"address": address, "name": credential["name"],
              "key": credential["key"],
              "permissions": credential.get("permissions"),
              "confirm_required_for": credential.get("confirm_required_for"),
              "saved_at": int(time.time())}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def load_credential(path=None):
    with open(path or default_credential_file(), encoding="utf-8") as f:
        return json.load(f)


def auth_headers(credential):
    return {"X-Key": credential["key"], "X-Key-Name": credential["name"]}


def pair(address, code, client_name="Muse", timeout=600, poll_seconds=3,
         sleep=time.sleep, now=time.time, http=http_json):
    """Claim + wait for local approval. Returns credential dict.
    Raises RuntimeError with a human-readable message."""
    status, resp = http(address, "POST", "/pairing/claim",
                        {"code": code, "client_name": client_name})
    if status != 200 or not resp.get("ok"):
        raise RuntimeError(resp.get("detail") or resp.get("error")
                           or f"配对认领失败（HTTP {status}）")
    claim_id, secret = resp["claim_id"], resp["claim_secret"]
    deadline = now() + timeout
    while True:
        status, resp = http(address, "POST", "/pairing/status",
                            {"claim_id": claim_id, "claim_secret": secret})
        state = resp.get("status")
        if status == 200 and state == "approved" and resp.get("credential"):
            return resp["credential"]
        if state == "rejected":
            raise RuntimeError("用户在电脑上拒绝了这次配对，未发放凭证")
        if state == "expired":
            raise RuntimeError("配对等待超时已过期，请在电脑上重新生成配对码")
        if status not in (200,) or state != "pending":
            raise RuntimeError(resp.get("detail") or resp.get("error")
                               or f"配对状态查询失败（HTTP {status}）")
        if now() >= deadline:
            raise RuntimeError("等本机同意超时：请确认用户已在控制中心点同意，"
                               "或重新生成配对码再试")
        sleep(poll_seconds)


def selfcheck(address, credential, http=http_json):
    """health / read-only list / confirmation interception. Returns
    report dict; never includes the credential value."""
    headers = auth_headers(credential)
    report = {}
    status, health = http(address, "GET", "/health", headers=headers)
    report["health"] = {"status": status, "ok": bool(health.get("ok")),
                        "version": health.get("version"),
                        "permissions": health.get("permissions"),
                        "allowed_roots": health.get("allowedRoots")}
    roots = health.get("allowedRoots") or []
    if roots:
        q = urllib.parse.urlencode({"path": roots[0]})
        status, listing = http(address, "GET", f"/files/list?{q}",
                               headers=headers)
        report["read_only_list"] = {
            "status": status, "ok": bool(listing.get("ok")),
            "entries": len(listing.get("entries") or [])}
        # Confirmation interception: a write must NOT execute silently.
        # Default config: 403 (tier off). Tier on: 202 pending, file not
        # created (verified by read -> 404), user rejects in center.
        probe = os.path.join(roots[0], ".muse-pairing-probe.txt")
        status, resp = http(address, "POST", "/files/write",
                            {"path": probe, "content": "pairing probe"},
                            headers=headers)
        created = None
        if status == 202:
            q = urllib.parse.urlencode({"path": probe})
            rstatus, rresp = http(address, "GET", f"/files/read?{q}",
                                  headers=headers)
            # file API returns HTTP 200 with ok=False for missing files
            created = bool(rresp.get("ok"))
        report["confirmation_interception"] = {
            "status": status,
            "intercepted": status in (202, 403),
            "file_created": created,
            "confirmation_id": resp.get("confirmation_id"),
            "note": ("写动作已进待确认队列、文件未创建，请用户在控制中心拒绝"
                     if status == 202 else
                     "写权限档未开启、直接拒绝（默认只读）"
                     if status == 403 else "异常：写动作未被拦截")}
    report["ok"] = bool(report["health"]["ok"]
                        and report.get("read_only_list", {}).get("ok")
                        and report.get("confirmation_interception", {})
                        .get("intercepted"))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description="Muse PC Suite 配对")
    ap.add_argument("address", help="连接地址，如 http://100.x.x.x:8101")
    ap.add_argument("code", help="配对码，如 XXXX-XXXX")
    ap.add_argument("--name", default="Muse", help="客户端名称（本机确认时显示）")
    ap.add_argument("--credential-file", default=None)
    ap.add_argument("--timeout", type=int, default=600,
                    help="等本机同意的秒数上限")
    args = ap.parse_args(argv)
    print("正在提交配对请求……请让用户在电脑的控制中心点「同意」。")
    try:
        credential = pair(args.address, args.code, args.name,
                          timeout=args.timeout)
    except RuntimeError as e:
        print(f"配对失败：{e}", file=sys.stderr)
        return 1
    path = save_credential(args.credential_file or default_credential_file(),
                           args.address, credential)
    print(f"配对成功，凭证已保存到 {path}（权限 0600，内容不打印）。")
    report = selfcheck(args.address, credential)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("自检通过：健康、只读、确认拦截均正常。" if report["ok"]
          else "自检未全过，请按上面报告排查。")
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
