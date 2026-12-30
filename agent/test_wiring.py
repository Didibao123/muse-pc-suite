"""End-to-end wiring tests: budget ledger, replay buffer, bound keys,
precise click — exercised through real HTTP against a temporary agent on
a dynamic port. Screenshot capture and the FlaUI bridge are stubbed
(no display / no Windows on the VM); everything else is the real path.
Run: python3 test_wiring.py"""
import base64, hashlib, io, json, os, sys, tempfile, threading
import urllib.request, urllib.error
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
tmp = tempfile.mkdtemp(prefix="agent-wiring-")
root = os.path.join(tmp, "root"); os.makedirs(root)
cfg = {
    "bind_host": "127.0.0.1", "port": 8101,  # unused; server binds port 0
    "allowedRoots": [root],
    "permissions": {"read": True, "write": True, "shell": True,
                    "gui": True, "unsafe": False},
    "confirm_required_for": ["shell"],
    "key_file": os.path.join(tmp, "key.txt"),
    "budget": {"ledger_file": os.path.join(tmp, "budget.jsonl")},
    "bound_keys": {"store_file": os.path.join(tmp, "bound-keys.json")},
}
cfg_path = os.path.join(tmp, "config.json")
with open(cfg_path, "w") as f:
    json.dump(cfg, f)
os.environ["MUSE_AGENT_CONFIG"] = cfg_path

import agent  # noqa: E402  (config env must be set before import)

# --- stubs: screen + FlaUI bridge ---
SCREEN = {"color": (0, 0, 0)}
def fake_screenshot(max_width=960, quality=55, region=None):
    from PIL import Image
    img = Image.new("RGB", (1920, 1080), SCREEN["color"])
    if region:
        img = img.crop(region)
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)))
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=quality)
    etag = hashlib.md5(repr((SCREEN["color"], region)).encode()).hexdigest()
    return buf.getvalue(), etag
agent.take_screenshot_jpeg = fake_screenshot

CLICKS = []
def fake_flaui(tool, args):
    CLICKS.append((tool, dict(args)))
    return {"ok": True, "tool": tool, "args": args}
agent.flaui_tool = fake_flaui
NATIVE = []
def fake_native(x, y, button="left", double=False):
    NATIVE.append((x, y, button, double))
    return True
agent._cursor.click = fake_native

srv = ThreadingHTTPServer(("127.0.0.1", 0), agent.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
KEY = agent.KEY
results = []
def check(name, cond, detail=""):
    results.append((name, cond))
    print(("PASS" if cond else "FAIL"), name, detail if not cond else "")

def req(method, path, key=KEY, body=None, headers=None):
    r = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"X-Key": key} if key else {}), **(headers or {})})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            raw, code, hdrs = resp.read(), resp.status, resp.headers
    except urllib.error.HTTPError as e:
        raw, code, hdrs = e.read(), e.code, e.headers
    try:
        return code, json.loads(raw), hdrs
    except Exception:
        return code, raw, hdrs

try:
    # ---------- defaults preserve previous behavior ----------
    s, h, _ = req("GET", "/health")
    check("defaults: budget unlimited, replay/bound/precise off",
          s == 200 and h["budget"]["daily_cap"] == 0
          and h["budget"]["total_cap"] == 0
          and h["replay"]["enabled"] is False
          and h["bound_keys_enabled"] is False
          and h["precise_click_enabled"] is False, str(h)[:200])

    # ---------- 1. budget ledger ----------
    s, r, _ = req("POST", "/budget/charge", body={"cost": 100})
    check("no cap: charge 100 ok (unlimited default)", s == 200 and r["ok"])
    open(cfg["budget"]["ledger_file"], "w").close()  # reset test ledger
    s, r, _ = req("POST", "/admin/budget",
                  body={"daily_cap": 1.0, "total_cap": 10,
                        "prices": {"m": 0.01}})
    check("admin/budget sets caps", s == 200 and r["budget"]["daily_cap"] == 1.0)
    s, r, _ = req("POST", "/budget/charge", body={"model": "m", "tokens": 50000})
    check("charge by model/tokens priced 0.5",
          s == 200 and abs(r["charged"] - 0.5) < 1e-9
          and abs(r["budget"]["spent_today"] - 0.5) < 1e-9, str(r))
    s, r, _ = req("POST", "/budget/charge", body={"cost": 0.6})
    check("over daily cap -> 402 daily_budget_exceeded, not recorded",
          s == 402 and r["error"] == "daily_budget_exceeded", str(r))
    s, r, _ = req("GET", "/admin/budget")
    check("rejected charge left ledger untouched",
          abs(r["budget"]["spent_today"] - 0.5) < 1e-9, str(r))
    s, r, _ = req("POST", "/budget/charge", body={"cost": 0.5})
    check("charge up to cap ok", s == 200)
    target = os.path.join(root, "costly.txt")
    s, r, _ = req("POST", "/files/write",
                  body={"path": target, "content": "x", "cost": 0.1})
    check("action cost over cap -> 402, action not executed",
          s == 402 and r["error"] == "daily_budget_exceeded"
          and not os.path.exists(target), str(r))
    s, r, _ = req("POST", "/files/write",
                  body={"path": target, "content": "x", "cost": -1})
    check("negative cost -> 400 bad_cost", s == 400 and r["error"] == "bad_cost")
    # confirmation queue: not billed while pending, billed on approve
    req("POST", "/admin/budget", body={"daily_cap": 2.0})
    s, r, _ = req("POST", "/exec", body={"cmd": "echo billed", "cost": 0.3})
    check("exec with cost queued for confirmation", s == 202, str(r))
    cid = r["confirmation_id"]
    s, r, _ = req("GET", "/admin/budget")
    check("pending confirmation not billed yet",
          abs(r["budget"]["spent_today"] - 1.0) < 1e-9, str(r))
    s, r, _ = req("POST", f"/confirmations/{cid}/approve", body={})
    check("approve executes", s == 200 and "billed" in r["result"]["stdout"])
    s, r, _ = req("GET", "/admin/budget")
    check("billed on approve (spent 1.3)",
          abs(r["budget"]["spent_today"] - 1.3) < 1e-9, str(r))
    # total cap independent of daily
    req("POST", "/admin/budget", body={"daily_cap": 0, "total_cap": 1.4})
    s, r, _ = req("POST", "/budget/charge", body={"cost": 0.2})
    check("over total cap -> 402 total_budget_exceeded",
          s == 402 and r["error"] == "total_budget_exceeded", str(r))
    s, r, _ = req("POST", "/budget/charge", body={"cost": 0.1})
    check("charge within total cap ok", s == 200)
    req("POST", "/admin/budget", body={"daily_cap": 0, "total_cap": 0})

    # ---------- 2. replay buffer ----------
    s, r, _ = req("GET", "/replay")
    check("replay default off -> 409 replay_disabled",
          s == 409 and r["error"] == "replay_disabled")
    s, raw, hdrs = req("GET", "/screenshot")
    check("screenshot works while replay off", s == 200 and raw[:2] == b"\xff\xd8")
    check("off = zero storage", agent._replay.size_bytes == 0
          and len(agent._replay.frames) == 0)
    s, r, _ = req("POST", "/admin/replay", body={"enabled": True})
    check("admin/replay enables", s == 200 and r["replay"]["enabled"] is True)
    s, raw, hdrs = req("GET", "/screenshot")
    etag = hdrs.get("ETag")
    s, r, _ = req("GET", "/replay")
    check("screenshot stored in buffer with metadata",
          s == 200 and len(r["frames"]) == 1 and r["size_bytes"] > 0
          and r["frames"][0]["bytes"] == r["size_bytes"], str(r)[:160])
    s, raw, _ = req("GET", "/replay/frame?index=-1")
    check("replay/frame returns stored JPEG",
          s == 200 and raw[:2] == b"\xff\xd8")
    s, raw, _ = req("GET", "/replay/frame?seconds_ago=0")
    check("replay/frame?seconds_ago returns frame", s == 200)
    s, raw, _ = req("GET", "/screenshot", headers={"If-None-Match": etag})
    check("unchanged screenshot -> 304", s == 304)
    s, r, _ = req("GET", "/replay")
    check("304 near-duplicate not stored (change-only)",
          len(r["frames"]) == 1, str(r)[:160])
    SCREEN["color"] = (200, 30, 30)
    req("GET", "/screenshot")
    s, r, _ = req("GET", "/replay")
    check("changed frame stored", len(r["frames"]) == 2)
    # memory cap enforced
    req("POST", "/admin/replay", body={"enabled": True, "max_bytes": 2048})
    req("GET", "/screenshot?width=320&quality=30")
    s, r, _ = req("GET", "/replay")
    check("memory cap enforced (size <= max_bytes)",
          r["size_bytes"] <= 2048, str(r)[:160])
    s, r, _ = req("POST", "/admin/replay", body={"enabled": False})
    check("disabling purges frames",
          r["replay"]["frames"] == 0 and r["replay"]["size_bytes"] == 0)
    req("GET", "/screenshot")
    s, r, _ = req("GET", "/replay")
    check("off again: screenshot stores nothing", s == 409
          and agent._replay.size_bytes == 0)
    SCREEN["color"] = (0, 0, 0)

    # ---------- 3. bound keys + tombstone ----------
    s, r, _ = req("POST", "/admin/keys", body={"name": "vm"})
    check("issue while disabled -> 409", s == 409
          and r["error"] == "bound_keys_disabled")
    req("POST", "/admin/bound-keys", body={"enabled": True})
    s, r, _ = req("POST", "/admin/keys",
                  body={"name": "vm", "origin": "127.0.0.1"})
    bound_key = r.get("key", "")
    check("issue bound key", s == 200 and len(bound_key) == 64, str(r)[:120])
    s, r, _ = req("GET", "/health", key=bound_key,
                  headers={"X-Key-Name": "vm"})
    check("bound key from bound origin works", s == 200)
    s, r, _ = req("GET", "/health", key=bound_key)  # no name header
    check("bound key without name rejected", s == 401)
    s, r, _ = req("POST", "/admin/keys",
                  body={"name": "elsewhere", "origin": "10.9.9.9"})
    foreign = r["key"]
    s, r, _ = req("GET", "/health", key=foreign,
                  headers={"X-Key-Name": "elsewhere"})
    check("bound key from wrong origin rejected (does not follow)", s == 401)
    s, r, _ = req("POST", "/admin/budget", key=bound_key,
                  headers={"X-Key-Name": "vm"}, body={"daily_cap": 999})
    check("bound key cannot reach /admin/*", s == 401)
    s, r, _ = req("GET", "/health")  # main key compat
    check("main single key still works", s == 200)
    s, r, _ = req("POST", "/admin/keys/revoke", body={"name": "vm"})
    check("revoke writes tombstone", s == 200 and r["revoked"] is True)
    s, r, _ = req("GET", "/health", key=bound_key,
                  headers={"X-Key-Name": "vm"})
    check("revoked bound key dead", s == 401)
    s, r, _ = req("POST", "/admin/keys",
                  body={"name": "vm", "origin": "127.0.0.1"})
    check("same name cannot be resurrected -> 409 key_tombstoned",
          s == 409 and r["error"] == "key_tombstoned", str(r))
    s, r, _ = req("POST", "/admin/keys",
                  body={"name": "vm2", "origin": "127.0.0.1", "key": bound_key})
    check("same value under new name cannot resurrect -> 409",
          s == 409 and r["error"] == "key_value_tombstoned", str(r))
    s, r, _ = req("GET", "/admin/keys")
    vm_rec = [k for k in r["keys"] if k["name"] == "vm"][0]
    check("key list shows tombstone, no hashes leaked",
          vm_rec["revoked"] is True and "key_sha256" not in json.dumps(r))
    s, r, _ = req("POST", "/admin/keys",
                  body={"name": "vm3", "origin": "127.0.0.1"})
    k3 = r["key"]
    s, _, _ = req("GET", "/health", key=k3, headers={"X-Key-Name": "vm3"})
    check("second bound key works while enabled", s == 200)
    req("POST", "/admin/bound-keys", body={"enabled": False})
    s, _, _ = req("GET", "/health", key=k3, headers={"X-Key-Name": "vm3"})
    check("disabling bound keys: only main key works", s == 401)
    s, _, _ = req("GET", "/health")
    check("main key unaffected by bound-key toggle", s == 200)

    # ---------- 4. precise click ----------
    CLICKS.clear(); NATIVE.clear()
    s, r, _ = req("POST", "/ui/click", body={"x": 960, "y": 540})
    check("precise default off: plain click unchanged",
          s == 200 and r["ok"] and len(NATIVE) == 1 and len(CLICKS) == 0)
    req("POST", "/admin/precise-click", body={"enabled": True})
    CLICKS.clear(); NATIVE.clear()
    s, r, _ = req("POST", "/ui/click", body={"x": 960, "y": 540})
    check("precise on, no verify data -> refused, no click",
          r["ok"] is False and r["error"] == "precise_verify_missing"
          and len(NATIVE) == 0 and len(CLICKS) == 0, str(r))
    box = (880, 480, 1040, 600)  # PreciseClick crop around (960,540)
    good_crop, _ = fake_screenshot(160, 80, region=box)
    s, r, _ = req("POST", "/ui/click",
                  body={"x": 960, "y": 540, "screen_w": 1920, "screen_h": 1080,
                        "expect_b64": base64.b64encode(good_crop).decode()})
    check("expect crop matches screen -> click proceeds",
          r["ok"] and len(NATIVE) == 1 and len(CLICKS) == 0 and r["precise"]["drift"] < 0.08,
          str(r)[:200])
    SCREEN["color"] = (255, 255, 255)  # screen changed under the caller
    CLICKS.clear(); NATIVE.clear()
    s, r, _ = req("POST", "/ui/click",
                  body={"x": 960, "y": 540, "screen_w": 1920, "screen_h": 1080,
                        "expect_b64": base64.b64encode(good_crop).decode()})
    check("expect crop mismatch -> refused, no click",
          r["ok"] is False and r["error"] == "precise_verify_mismatch"
          and len(NATIVE) == 0 and len(CLICKS) == 0, str(r)[:200])
    SCREEN["color"] = (0, 0, 0)
    s, r, _ = req("POST", "/ui/click",
                  body={"x": 960, "y": 540, "screen_w": 1920, "screen_h": 1080,
                        "precise_locate": {"zoomed_x": 270, "zoomed_y": 180}})
    check("zoom locate maps back and refines click coords",
          r["ok"] and NATIVE[-1][0] == 970 and NATIVE[-1][1] == 540 and len(CLICKS) == 0
          and r["precise"]["refined"] is True, str(r)[:200])
    n = len(NATIVE)
    s, r, _ = req("POST", "/ui/click",
                  body={"x": 960, "y": 540, "screen_w": 1920, "screen_h": 1080,
                        "precise_locate": {"zoomed_x": 0, "zoomed_y": 0}})
    check("zoom locate too far from target -> refused, no click",
          r["ok"] is False and r["error"] == "precise_locate_too_far"
          and len(NATIVE) == n, str(r)[:200])
    s, r, _ = req("POST", "/ui/click",
                  body={"x": 960, "y": 540, "precise": False})
    check("per-action precise:false escape hatch clicks",
          r["ok"] and len(NATIVE) == n + 1)
    req("POST", "/admin/precise-click", body={"enabled": False})
    s, r, _ = req("POST", "/ui/click", body={"x": 10, "y": 10})
    check("precise off again: plain click", r["ok"])
    # per-action opt-in while config off
    s, r, _ = req("POST", "/ui/click",
                  body={"x": 960, "y": 540, "precise": True,
                        "screen_w": 1920, "screen_h": 1080})
    check("per-action precise:true forces verify while config off",
          r["ok"] is False and r["error"] == "precise_verify_missing")
    CLICKS.clear(); NATIVE.clear()
    s, r, _ = req("POST", "/ui/click",
                  body={"ref": "w1e5", "x": 960, "y": 540,
                        "window": "Calc", "name": "Seven",
                        "button": "right", "double_click": True,
                        "timeoutMs": 1234})
    check("ref click forwards only FlaUI-supported params",
          s == 200 and r["ok"] and CLICKS == [("windows_click", {
              "ref": "w1e5", "button": "right", "doubleClick": True,
              "timeoutMs": 1234})] and len(NATIVE) == 0, str(CLICKS))
finally:
    srv.shutdown()

failed = [n for n, c in results if not c]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
