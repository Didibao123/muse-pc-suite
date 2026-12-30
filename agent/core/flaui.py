"""FlaUI MCP bridge client. Moved verbatim from agent.py; behavior
unchanged. key_path is injected by agent.py from CFG (same default)."""
import json, os

BRIDGE_URL = "http://127.0.0.1:8100/"


def _default_key_path():
    return os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "flaui-bridge-key.txt")


def flaui_bridge_probe(key_path=None, url=BRIDGE_URL, timeout=5.0):
    """Self-check probe -> (ok, detail). A listening TCP port is NOT
    enough: the agent identity must be able to read the bridge key
    (an ACL that only grants other accounts silently breaks every
    ui_* call) and the bridge must accept that key. Each failure
    mode is reported distinctly so selfcheck never claims the
    bridge is healthy when gui calls would fail. The key value
    itself never appears in the detail."""
    import urllib.error
    import urllib.request
    key_path = key_path or _default_key_path()
    try:
        with open(key_path, encoding="utf-8") as f:
            bkey = f.read().strip()
    except FileNotFoundError:
        return False, f"unavailable:key_missing:{key_path}"
    except PermissionError:
        return False, (f"unavailable:key_unreadable:{key_path} "
                       "(agent identity has no read access; fix the "
                       "file ACL, do not grant Everyone)")
    except OSError as e:
        return False, f"unavailable:key_unreadable:{e.__class__.__name__}"
    if not bkey:
        return False, f"unavailable:key_empty:{key_path}"
    payload = json.dumps({"method": "tools/list", "params": {}}).encode()
    req = urllib.request.Request(
        url, data=payload,
        headers={"X-Bridge-Key": bkey,
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, (f"unavailable:auth_failed:http_{e.code} "
                           "(bridge rejected the key in "
                           f"{os.path.basename(key_path)})")
        return False, f"unavailable:bridge_error:http_{e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        return False, (f"unavailable:bridge_unreachable:{url} "
                       f"{reason.__class__.__name__}")
    except ValueError:
        return False, "unavailable:bridge_error:bad_response"
    if not isinstance(data, dict) or "result" not in data \
            or data.get("error"):
        return False, "unavailable:bridge_error:rpc_error"
    return True, f"{url} authenticated, tools/list ok"


def flaui_tool(tool, args, key_path=None):
    """Call a FlaUI MCP tool via local bridge; return distilled text result."""
    import urllib.request
    key_path = key_path or _default_key_path()
    try:
        with open(key_path, encoding="utf-8") as f:
            bkey = f.read().strip()
        payload = json.dumps({"method": "tools/call",
                              "params": {"name": tool, "arguments": args}}).encode()
        req = urllib.request.Request(BRIDGE_URL, data=payload,
            headers={"X-Bridge-Key": bkey, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.load(resp)
        content = data.get("result", {}).get("content", [])
        text = "\n".join(c.get("text", "") for c in content if c.get("type") == "text")
        if tool == "windows_snapshot":
            lines = [ln for ln in text.splitlines() if "[offscreen]" not in ln]
            text = "\n".join(lines[:200])
        is_error = bool(data.get("result", {}).get("isError"))
        return {"ok": not is_error, "tool": tool, "text": text[:20000]}
    except Exception as e:
        return {"ok": False, "tool": tool, "error": f"flaui_failed:{e}"}
