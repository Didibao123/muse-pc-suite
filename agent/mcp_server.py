#!/usr/bin/env python3
"""MCP server (stdio) for Muse PC Agent.

Why hand-written instead of the official `mcp` SDK: the agent itself is
stdlib-only so anyone can deploy it without pip installs; the SDK pulls in
pydantic and friends. The stdio subset we need (initialize / ping /
tools/list / tools/call) is small and stable, so a minimal JSON-RPC 2.0
implementation keeps the zero-dependency property. Trade-off: no
resources/prompts/sampling, tools only.

Security model: MCP is just another entrance. Every tool call is forwarded
to agent.py over HTTP with the X-Key header, so allowedRoots whitelist,
permission tiers, per-action confirmation, audit log, dry-run and undo all
apply unchanged. Actions that need confirmation come back as
status=pending_confirmation and are NOT executed. Approving a confirmation
is deliberately NOT exposed as an MCP tool: approval must happen in the
control center by the human, otherwise an MCP client could approve its own
requests. Admin endpoints (rotate-key, permissions, shutdown) are likewise
not exposed.

Config (environment):
  MUSE_AGENT_URL       default http://127.0.0.1:8101
  MUSE_AGENT_KEY       agent key (preferred: set via client config env)
  MUSE_AGENT_KEY_FILE  default: agent-key.txt next to this file
The key is never logged and never put in a URL.
"""
import base64, json, os, sys, urllib.request, urllib.error, urllib.parse
try:
    sys.stdin.reconfigure(encoding='utf-8', errors='replace')
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
AGENT_URL = os.environ.get("MUSE_AGENT_URL", "http://127.0.0.1:8101").rstrip("/")
PROTOCOL_VERSION = "2024-11-05"

def _key():
    k = os.environ.get("MUSE_AGENT_KEY", "").strip()
    if k:
        return k
    path = os.environ.get("MUSE_AGENT_KEY_FILE", os.path.join(BASE, "agent-key.txt"))
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""

def _call(method, path, body=None, timeout=120):
    """Forward to agent.py. Returns (status, parsed_json_or_bytes)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        AGENT_URL + path, method=method, data=data,
        headers={"Content-Type": "application/json", "X-Key": _key()})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if "application/json" in resp.headers.get("Content-Type", ""):
                return resp.status, json.loads(raw or b"{}")
            return resp.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}")
        except Exception:
            return e.code, {"ok": False, "error": raw.decode(errors="replace")[:500]}

# tool name -> (method, path_template, body_keys or None for query, description, inputSchema)
try:
    from core.mcp_tools import TOOLS
except Exception:  # packaged flat layout fallback
    from mcp_tools import TOOLS  # type: ignore
_TOOL_MAP = {t[0]: t for t in TOOLS}

def _tool_call(name, args):
    if name not in _TOOL_MAP:
        return {"content": [{"type": "text", "text": f"unknown tool: {name}"}], "isError": True}
    _, method, path, mode, _, _ = _TOOL_MAP[name]
    args = args or {}
    if mode == "query":
        qs = urllib.parse.urlencode({k: v for k, v in args.items() if v is not None})
        status, result = _call(method, path + ("?" + qs if qs else ""))
    elif mode == "image":
        qs = urllib.parse.urlencode({k: v for k, v in args.items() if v is not None})
        req = urllib.request.Request(
            AGENT_URL + path + ("?" + qs if qs else ""), method=method,
            headers={"X-Key": _key()})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read()
                fid = resp.headers.get("X-Screenshot-Id")
                if resp.status == 200 and "image" in resp.headers.get(
                        "Content-Type", ""):
                    content = [{"type": "image",
                                "data": base64.b64encode(raw).decode(),
                                "mimeType": "image/jpeg"}]
                    if fid:
                        content.append({"type": "text", "text": json.dumps(
                            {"screenshot_id": fid})})
                    return {"content": content, "isError": False}
                status, result = resp.status, json.loads(raw or b"{}")
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                result = json.loads(e.read() or b"{}")
            except Exception:
                result = {"ok": False, "error": "screenshot_failed"}
    elif mode == "body":
        status, result = _call(method, path, body=args)
    else:
        status, result = _call(method, path)
    if not isinstance(result, dict):
        result = {"ok": status == 200, "result": str(result)[:2000]}
    if name == "pc_confirmations" and isinstance(
            result.get("pending"), list):
        # Full confirmation ids never leak to MCP callers (audit P1);
        # summaries stay so the caller can see what is queued.
        result = {**result, "pending": [
            {**{k: v for k, v in item.items() if k != "id"},
             "id_prefix": str(item.get("id", ""))[:8]}
            for item in result["pending"] if isinstance(item, dict)]}
    payload = {"http_status": status, **result}
    if result.get("status") == "pending_confirmation":
        payload["note"] = ("Not executed. A human must approve this in the Muse PC "
                           "control center; approval is intentionally not available via MCP.")
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "structuredContent": payload,
            "isError": status >= 400}

def handle(msg):
    """One JSON-RPC message -> response dict or None (notification)."""
    method = msg.get("method", "")
    mid = msg.get("id")
    if mid is None:  # notification, e.g. notifications/initialized
        return None
    params = msg.get("params") or {}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "muse-pc-agent", "version": "0.9"},
            "instructions": ("Local PC control with safety governance: whitelist roots, "
                             "permission tiers, per-action human confirmation. "
                             "pending_confirmation means NOT executed yet."),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": n, "description": d, "inputSchema": s}
                             for n, _, _, _, d, s in TOOLS]}
    elif method == "tools/call":
        result = _tool_call(params.get("name", ""), params.get("arguments"))
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}

def main():
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        try:
            resp = handle(msg)
        except Exception as e:  # never crash the transport; never leak the key
            resp = {"jsonrpc": "2.0", "id": msg.get("id"),
                    "error": {"code": -32603, "message": f"internal error: {type(e).__name__}"}}
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()

if __name__ == "__main__":
    main()
