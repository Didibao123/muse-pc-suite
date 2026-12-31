# Muse PC Agent v0.3: local resident agent (autostart tray app on Windows)
# Design borrowed from LocalMCP audit (2026-12-27), flaws avoided:
#  - allowedRoots whitelist: file paths & cwd must resolve inside it
#  - permission tiers read/write/shell/gui/unsafe, conservative defaults
#  - unsafe tier: per-action confirmation, no PIN (zero-password rule)
#  - key in X-Key header only (never URL), one-click rotate/revoke
#  - binds loopback/Tailscale interface only; public bind refused by default
#  - update policy notify_only by default (no auto update/restart)
# API: /health /exec /batch /files/list /files/read /files/write
#      /gui/action /confirmations /admin/rotate-key
# Wired-in logic (all default-off / unlimited = previous behavior):
#      budget ledger  POST /budget/charge, GET|POST /admin/budget,
#                     optional action "cost" field checked + charged
#      replay buffer  GET /replay, GET /replay/frame, POST /admin/replay
#      bound keys     POST /admin/keys, POST /admin/keys/revoke,
#                     GET /admin/keys, POST /admin/bound-keys
#      precise click  config precise_click / action "precise" on ui_click
#      pairing        POST /pairing/claim, POST /pairing/status (no key,
#                     rate-limited); POST /admin/pairing/code,
#                     GET /admin/pairing/pending,
#                     POST /admin/pairing/approve|reject (main key only)
#      agent tasks    Beta claim box: POST|GET /agent-tasks,
#                     POST /agent-tasks/{id}/claim|result,
#                     POST /admin/agent-tasks/{id}/confirm|reject
#                     (no DAG/worktree/remote orchestration)
#      device         GET /device, POST /admin/device (naming only)
#      audit chain    health/selfcheck report hash-chain status
import contextvars, hashlib, hmac, io, json, logging, math, os, secrets, threading, time, uuid
import sys as _sys
try:
    _sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    _sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass
from logging.handlers import RotatingFileHandler
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys
_sys.path.insert(0, BASE)
_sys.path.insert(0, os.path.join(BASE, "vendor"))
# Core logic lives in the core/ package (safety/config/ui_logic/ops/shell/
# screen/flaui). enhancements.py / enhancements2.py remain as compat shims.
try:
    from core import safety as _safety
    from core import config as _config_mod
    from core import ops as _ops
    from core import ui_logic as _ui_logic
    from core import pairing as _pairing
except Exception:
    _safety = _config_mod = _ops = _ui_logic = _pairing = None
from core.shell import ShellPool, run_shell
from core import sandbox as _sandbox
from core import approval as _approval
from core import security as _security
from core.index import FileIndex as _FileIndex
from core import update as _update
from core import connector as _connector
from core.mcp_tools import TOOLS as _MCP_TOOLS
from core import agent_tasks as _agent_tasks
from core import device as _device
from core.screen import take_screenshot_jpeg, ahash_similar
from core import flaui as _flaui
from core import screen as _screen
_stop_until = [0.0]
def _esc_watcher():
    """Double-Esc within 1s -> emergency stop for 60s."""
    try:
        import ctypes
        last = 0.0
        while True:
            if ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000:
                now = time.time()
                if _stop_hotkey and _stop_hotkey.on_key("esc"):
                    _stop_until[0] = _stop_hotkey.stop_until
                elif now - last < 1.0:
                    _stop_until[0] = now + 60
                last = now
                time.sleep(0.3)
            time.sleep(0.05)
    except Exception:
        pass
CONFIG_PATH = os.environ.get("MUSE_AGENT_CONFIG", os.path.join(BASE, "config.json"))
# Audit log location: env override lets tests (run_all_tests) isolate
# their audit chain from the live agent's -- concurrent appends from
# a test agent + the live agent to one hash-chained file break the
# chain (both extend the same prev_hash). Default unchanged.
AUDIT_PATH = os.environ.get("MUSE_AGENT_AUDIT_FILE") or os.path.join(
    BASE, "agent-audit.jsonl")

# Boundary limits (2026-12-30 bug hunt): oversized/malformed input must be
# refused cheaply, never crash a handler thread or grow memory unbounded.
MAX_BODY_BYTES = 32 * 1024 * 1024
MAX_BATCH_ACTIONS = 100
MAX_MACRO_STEPS = 100
MAX_MACRO_DEPTH = 3
MAX_PENDING_CONFIRMATIONS = 100
MAX_READ_BYTES = 16 * 1024 * 1024
MAX_CHUNK_BYTES = 16 * 1024 * 1024
MAX_EXEC_TIMEOUT = 600

ERROR_DETAILS = {
    "unauthorized": "密钥不对或没带密钥（X-Key 头），请检查代理密钥是否已轮换",
    "bad_json": "请求体不是合法 JSON 对象",
    "body_too_large": "请求体超过大小上限，请分块传输（upload_chunk）",
    "unknown_action_type": "不认识的动作类型",
    "permission_disabled": "该权限档未开启，可在控制中心打开对应开关",
    "path_outside_allowed_roots": "路径不在白名单根目录内，已拒绝",
    "cwd_outside_allowed_roots": "工作目录不在白名单根目录内，已拒绝",
    "emergency_stop_active": "紧急停止中，稍后再试或在控制中心恢复",
    "confirmation_not_found_or_expired": "这条待确认已过期或已被处理",
    "confirmation_queue_full": "待确认队列已满，请先在控制中心处理已有项",
    "bad_cost": "cost 必须是非负有限数（或 {model, tokens}）",
    "daily_budget_exceeded": "今日预算上限已达，动作未执行",
    "total_budget_exceeded": "总预算上限已达，动作未执行",
    "budget_config_invalid": "预算配置有误（如上限为 NaN），已按安全侧拒绝",
    "bad_region": "region 格式应为 x,y,w,h",
    "bad_query": "查询参数格式不对",
    "file_too_large": "文件太大，请用 download_chunk 分块读",
    "replay_disabled": "回放缓冲未开启",
    "bound_keys_disabled": "绑定密钥功能未开启",
    "key_too_short": "自带密钥至少 16 个字符",
    "name_required": "缺少 name",
    "internal_error": "代理内部错误，详情见 detail 字段",
    "bad_action": "动作格式不对（应为对象）",
    "bad_actions": "actions 应为数组",
    "batch_too_large": "一批动作太多，请拆分",
    "bad_macro_steps": "macro steps 应为数组且不超过上限",
    "bad_macro_step": "macro 每一步应为动作对象",
    "macro_too_deep": "macro 嵌套太深",
    "bad_sleep_seconds": "sleep seconds 必须是非负数",
    "bad_timeout": "timeout 必须是正数（秒）",
    "bad_offset": "offset 必须是非负整数",
    "bad_length": "length 必须是正整数",
    "bad_base64": "data_b64 不是合法 base64",
    "chunk_too_large": "单块数据太大，请减小分块",
    "not_found": "文件不存在",
    "not_a_directory": "路径不是目录",
    "path_is_directory": "路径是目录，不能当文件写",
    "cmd_must_be_string": "cmd 必须是字符串",
    "content_must_be_string": "content 必须是字符串",
    "app_not_found": "要启动的程序不存在",
    "key_equals_main_key": "绑定密钥不能与主密钥相同（撤销时会误杀主密钥）",
    "pairing_no_active_code": "没有有效的配对码：请在电脑的向导或控制中心重新生成一个",
    "pairing_code_expired": "配对码已过期（10 分钟有效）：请在电脑上重新生成",
    "pairing_code_invalid": "配对码不对，请核对后重试（多次错误会锁定）",
    "pairing_code_locked": "配对码错误次数太多已锁定：请在电脑上重新生成",
    "pairing_claim_not_found": "配对请求不存在或凭证不对，请重新配对",
    "pairing_already_delivered": "这条配对凭证已发放过，不能重复领取；如已丢失请重新配对",
    "pairing_rate_limited": "配对尝试太频繁，请稍后再试",
    "pairing_disabled": "配对功能未开启",
    "pairing_claim_not_pending": "这条配对请求已处理或已过期",
    "bad_title": "任务标题不能为空且不超过 200 字",
    "bad_detail": "任务详情必须是字符串且不超过 20000 字",
    "bad_agent_name": "agent_name 不能为空且不超过 64 字",
    "bad_summary": "结果摘要不能为空且不超过 20000 字",
    "task_not_found": "任务不存在",
    "invalid_transition": "任务当前状态不允许这个操作",
    "bad_claim_code": "认领码不对或已失效（多次错误会锁定认领码）",
    "bad_claim_secret": "claim_secret 不对",
    "task_queue_full": "待处理任务太多，先确认或拒绝已有任务",
    "task_store_corrupt": "任务箱文件损坏，已按安全侧拒绝操作",
    "creator_cannot_confirm": "创建任务的凭证不能确认自己的任务（防自批）",
    "bad_device_name": "设备名不能为空、不超过 64 字且不能含控制字符",
}

def _with_detail(payload):
    """Attach a human-readable detail to known error codes (additive)."""
    if isinstance(payload, dict) and payload.get("error") \
            and not payload.get("detail"):
        code = str(payload["error"]).split(":", 1)[0]
        if code in ERROR_DETAILS:
            return {**payload, "detail": ERROR_DETAILS[code]}
    return payload

def _cfg_float(value, default=0.0):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default

DEFAULTS = {
    "bind_host": "127.0.0.1",          # set to Tailscale IP on Windows; never public
    "allow_public_bind": False,
    "port": 8101,
    "allowedRoots": (["E:/Muse"] if os.path.isdir("E:/") else [os.path.join(BASE, "workspace")]) if os.name == "nt" else [os.path.join(BASE, "workspace")],
    "permissions": {"read": True, "write": False, "shell": False, "gui": False, "unsafe": False},
    "confirm_required_for": ["write", "shell", "gui", "unsafe"],
    "approval_mode": "per_action",  # per_action | session | allow_all
    "confirmation_ttl_seconds": 300,
    "update_policy": "notify_only",    # notify_only | disabled ; auto is NOT supported
    "key_file": os.path.join(BASE, "agent-key.txt"),
    "pin_sha256": "",                  # legacy, kept for config compat; PIN no longer gates anything
    # --- wired-in logic; defaults preserve previous behavior exactly ---
    "budget": {"daily_cap": 0.0, "total_cap": 0.0, "prices": {},
               "ledger_file": os.path.join(BASE, "agent-budget.jsonl")},
    "replay": {"enabled": False, "max_seconds": 20,
               "max_bytes": 96 * 1024 * 1024},
    "bound_keys": {"enabled": False,
                   "store_file": os.path.join(BASE, "agent-bound-keys.json")},
    "pairing": {"enabled": True,
                "store_file": os.path.join(BASE, "agent-pairing.json"),
                "code_ttl_seconds": 600, "max_attempts": 5},
    "remote_approval": {"enabled": False},  # phone approval page, off by default
    # official-connector entrance: user-chosen exposure, off by default.
    # lan = Tailscale Serve (Tailnet only), public = Funnel/own tunnel.
    "connector": {"mode": "off", "rate_limit_per_minute": 120,
                  "auth_fail_limit": 10, "port": None,
                  "expose_on_main_port": True},
    "precise_click": {"enabled": False, "zoom": 3, "crop_w": 160,
                      "crop_h": 120, "max_drift": 0.08, "max_move_px": 80},
    # multi-device naming (inventory only): name defaults to the
    # hostname, id is generated once and persisted in config
    "device_name": None,
    "device_id": None,
    # agent dispatch claim box (Beta): content-bearing state file
    "agent_tasks": {"store_file": os.path.join(BASE, "agent-tasks.json")},
}

_config_errors = []
def load_config():
    cfg = {k: dict(v) if isinstance(v, dict) else v
           for k, v in DEFAULTS.items()}
    if os.path.exists(CONFIG_PATH):
        if _config_mod:
            # 28. validate; bad config falls back to last-good, errors named
            loaded, errors = _config_mod.ConfigGuard(CONFIG_PATH, {}).load()
            _config_errors[:] = errors
            user = loaded
        else:
            try:
                with open(CONFIG_PATH, encoding="utf-8") as f:
                    user = json.load(f)
                if not isinstance(user, dict):
                    user = {}
            except Exception:
                user = {}
        for k, v in user.items():
            if k in ("permissions", "budget", "replay", "bound_keys",
                     "pairing", "precise_click",
                     "remote_approval", "connector",
                     "agent_tasks") and isinstance(v, dict):
                merged = dict(DEFAULTS[k]); merged.update(v); cfg[k] = merged
            else:
                cfg[k] = v
    # shell_mode: new installs sandbox, existing config w/o field stays
    # direct (no silent behavior change on upgrade)
    cfg["shell_mode"] = _sandbox.resolve_shell_mode(
        cfg, os.path.exists(CONFIG_PATH))
    if cfg.get("approval_mode") not in ("per_action", "session", "allow_all"):
        cfg["approval_mode"] = "per_action"  # unknown value: safest tier
    if cfg.get("update_policy") not in ("notify_only", "disabled"):
        cfg["update_policy"] = "notify_only"  # never silently enable auto-update
    return cfg

CFG = load_config()
_cfg_mtime = [os.path.getmtime(CONFIG_PATH) if os.path.exists(CONFIG_PATH) else None]
def reload_config_if_changed():
    """5. Settings hot-reload: config file edits take effect without restart."""
    try:
        m = os.path.getmtime(CONFIG_PATH)
    except OSError:
        return False
    if m != _cfg_mtime[0]:
        _cfg_mtime[0] = m
        CFG.update(load_config())
        return True
    return False
_privacy_log = _safety.PrivacyLog(AUDIT_PATH) if _safety else None
_approval_store = _approval.ApprovalStore()
_session_grants = _security.SessionGrants()
APPROVAL_MODES = ("per_action", "session", "allow_all")
SESSION_APPROVAL_SECONDS = 30 * 60
_session_approval_until = [0.0]  # human-approved session window (main key)
def approval_mode():
    m = CFG.get("approval_mode")
    return m if m in APPROVAL_MODES else "per_action"


def _audit(event, detail=None):
    """Security-event audit: event + safe metadata only. PrivacyLog
    scrubbing strips path/cmd/content/token-shaped values; callers
    must still never pass secrets (names/categories/counts only)."""
    if _privacy_log:
        try:
            _privacy_log.record(event, detail or {})
        except Exception:
            pass
_file_index = None
def file_index():
    global _file_index
    if _file_index is None:
        _file_index = _FileIndex(os.path.join(BASE, "agent-index.db"))
    return _file_index
def remote_approval_enabled():
    return CFG.get("remote_approval", {}).get("enabled") is True

def connector_mode():
    cfg = CFG.get("connector", {})
    return _connector.normalize_mode(cfg.get("mode") if isinstance(cfg, dict) else None)

_connector_sessions = _connector.Sessions()
_connector_limiter = [None]
def _get_connector_limiter():
    cfg = CFG.get("connector", {}) if isinstance(CFG.get("connector"), dict) else {}
    per_min = int(_cfg_float(cfg.get("rate_limit_per_minute"), 120) or 120)
    fail_lim = int(_cfg_float(cfg.get("auth_fail_limit"), 10) or 10)
    global_per = int(_cfg_float(
        cfg.get("global_rate_limit_per_minute"), 0) or 0) or None
    lim = _connector_limiter[0]
    if lim is None or lim.per_minute != per_min \
            or lim.fail_limit != fail_lim \
            or (global_per and lim.global_per_minute != global_per):
        _connector_limiter[0] = _connector.RateLimiter(
            per_min, fail_lim, global_per_minute=global_per)
    return _connector_limiter[0]


def connector_mcp_port():
    """Independent /mcp-only loopback port (audit P0-6): forward
    THIS port at /mcp, never the main agent port."""
    cfg = CFG.get("connector", {}) if isinstance(
        CFG.get("connector"), dict) else {}
    port = cfg.get("port")
    if isinstance(port, int) and not isinstance(port, bool) \
            and 1 <= port <= 65535:
        return port
    main_port = CFG.get("port") if isinstance(CFG.get("port"), int) else 8101
    return main_port + 1 if main_port < 65535 else main_port - 1
_click_guard = _safety.ClickGuard() if _safety else None
_metrics = _ops.Metrics() if _ops else None          # 26
_undo_stack = None  # created after execute() is defined  # 25
_stop_hotkey = _safety.StopHotkey() if _safety else None     # 9/18
_anti_replay = None  # created after KEY loads          # 27
class _Cursor:
    """Real cursor on Windows via ctypes; no-op elsewhere (lease logic
    still runs, real movement verified on the user's PC)."""
    def get(self):
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            pt = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            return (pt.x, pt.y)
        return (0, 0)
    def set(self, x, y):
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.SetCursorPos(int(x), int(y))
    def click(self, x, y, button="left", double=False):
        """Native coordinate click. FlaUI windows_click is ref-only, so
        coordinate-only actions must not be forwarded to it."""
        if os.name != "nt":
            return False
        import ctypes
        flags = {"left": (0x0002, 0x0004),
                 "right": (0x0008, 0x0010),
                 "middle": (0x0020, 0x0040)}.get(button)
        if flags is None or not ctypes.windll.user32.SetCursorPos(
                int(x), int(y)):
            return False
        for _ in range(2 if double else 1):
            ctypes.windll.user32.mouse_event(flags[0], 0, 0, 0, 0)
            ctypes.windll.user32.mouse_event(flags[1], 0, 0, 0, 0)
        return True
_cursor = _Cursor()
_pointer_lease = _safety.PointerLease(_cursor) if _safety else None  # 8/18
_log = logging.getLogger("muse-pc-agent")
try:
    _h = RotatingFileHandler(os.path.join(BASE, "agent-actions.log"), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    _log.addHandler(_h); _log.setLevel(logging.INFO)
except Exception:
    pass

# ---------- key management: header-only, rotatable ----------
_key_lock = threading.Lock()
def _load_or_create_key():
    path = CFG["key_file"]
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            k = f.read().strip()
        if k:
            return k
    k = secrets.token_hex(32)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(k)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return k

KEY = _load_or_create_key()
if _safety:
    _anti_replay = _safety.AntiReplay(KEY)  # 27

def rotate_key():
    """One-click revoke: old key stops working immediately."""
    global KEY
    with _key_lock:
        KEY = secrets.token_hex(32)
        tmp = CFG["key_file"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(KEY)
        os.replace(tmp, CFG["key_file"])  # crash never leaves an empty key
        try:
            os.chmod(CFG["key_file"], 0o600)
        except OSError:
            pass
        if _anti_replay is not None:
            _anti_replay.key = KEY  # signed requests follow the new key
        return KEY

def _persist_config(updates):
    """Merge `updates` into the config file (creating it if needed) and
    into live CFG. Returns None on success, error string on failure."""
    try:
        cfg = {}
        for candidate in (CONFIG_PATH, CONFIG_PATH + ".last-good"):
            if os.path.exists(candidate):
                try:
                    with open(candidate, encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        cfg = loaded
                        break
                except Exception:
                    continue  # corrupt config: admin write repairs it
        for k, v in updates.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception as e:
        return f"config_write_failed:{e}"
    for k, v in updates.items():
        if isinstance(v, dict) and isinstance(CFG.get(k), dict):
            CFG[k].update(v)
        else:
            CFG[k] = v
    _cfg_mtime[0] = os.path.getmtime(CONFIG_PATH)
    return None

# ---------- device naming (inventory only, no orchestration) ----------
_device_lock = threading.Lock()
_device_id_fallback = [None]

def _persist_device(updates):
    """Persist device fields; when no config file exists yet, freeze
    the current shell_mode into it too — creating a config without
    shell_mode would flip the next start's sandbox default."""
    if not os.path.exists(CONFIG_PATH) \
            and CFG.get("shell_mode") in ("sandbox", "direct"):
        updates = {**updates, "shell_mode": CFG["shell_mode"]}
    return _persist_config(updates)

def device_info():
    """{name, id}: name from config or hostname; id generated once
    and persisted (in-memory fallback if the config write fails,
    stable for this process)."""
    name = _device.validate_device_name(CFG.get("device_name")) \
        or _device.default_device_name()
    did = CFG.get("device_id")
    if not _device.valid_device_id(did):
        with _device_lock:
            did = CFG.get("device_id")
            if not _device.valid_device_id(did):
                did = _device_id_fallback[0] or _device.new_device_id()
                _device_id_fallback[0] = did
                if _persist_device({"device_id": did}) is None:
                    _device_id_fallback[0] = None
    return {"name": name, "id": did}

def audit_chain_status():
    return _privacy_log.status() if _privacy_log else None

# ---------- agent task claim box (Beta) ----------
_agent_tasks_lock = threading.Lock()
_agent_tasks_store = None

def _get_agent_tasks_store():
    global _agent_tasks_store
    cfg = CFG.get("agent_tasks", {})
    path = cfg.get("store_file") if isinstance(cfg, dict) else None
    if not isinstance(path, str) or not path:
        path = os.path.join(BASE, "agent-tasks.json")
    with _agent_tasks_lock:
        if _agent_tasks_store is None \
                or _agent_tasks_store.path != path:
            _agent_tasks_store = _agent_tasks.AgentTaskStore(path)
        return _agent_tasks_store

def _task_decide_allowed(task, confirmer):
    """No self-approval: the creating credential cannot confirm
    its own task. The main/admin credential is the human operator:
    a task the operator dispatched from the control center is
    confirmed by the operator — that is the designed flow, not an
    agent approving itself (confirm is admin-only, so a bound
    creator can never reach it with its own credential)."""
    creator = task.get("creator") or {}
    if creator.get("kind") == "main":
        return True
    return not (creator.get("kind") == confirmer.get("kind")
                and creator.get("name") == confirmer.get("name"))

# ---------- bound keys (origin-bound, tombstone revoke) ----------
_bound_lock = threading.Lock()
_bound_store = None
def bound_keys_enabled():
    return bool(_safety) and CFG.get("bound_keys", {}).get("enabled") is True

def _get_bound_store():
    """BoundKeyStore singleton, reloaded from disk so tombstones written
    by another process are honored immediately."""
    global _bound_store
    path = CFG["bound_keys"]["store_file"]
    if _bound_store is None or _bound_store.path != path:
        _bound_store = _safety.BoundKeyStore(path)
    else:
        _bound_store.data = _bound_store._load()
    return _bound_store

def key_ok(provided, name=None, origin=None):
    """Main single key always works (compat), unless its exact value was
    tombstoned as a bound key. When bound_keys.enabled, a named bound key
    also works, but only from the origin it was issued for."""
    if not provided or not isinstance(provided, str):
        return False
    if bound_keys_enabled():
        with _bound_lock:
            store = _get_bound_store()
            if store.is_value_tombstoned(provided):
                return False
            if name and store.verify(name, provided, origin):
                return True
    return hmac.compare_digest(provided, KEY)

def is_main_key(provided):
    return bool(provided) and hmac.compare_digest(provided, KEY) \
        and key_ok(provided)

# Per-request auth context: bound (pairing-issued) credentials carry
# permission caps + forced per-action confirmation. ContextVar keeps
# concurrent handler threads from leaking each other's caps.
_auth_ctx = contextvars.ContextVar("auth_ctx", default=None)

def auth_info(provided, name=None, origin=None):
    """{'kind':'main'} | {'kind':'bound',...caps} | None."""
    if not provided or not isinstance(provided, str):
        return None
    if bound_keys_enabled():
        with _bound_lock:
            store = _get_bound_store()
            if store.is_value_tombstoned(provided):
                return None
            if name:
                rec = store.verify_record(name, provided, origin)
                if rec is not None:
                    return {"kind": "bound", "name": name,
                            "permissions": rec.get("permissions"),
                            "confirm_required_for":
                                rec.get("confirm_required_for"),
                            "allowed_roots": rec.get("allowed_roots"),
                            "purpose": rec.get("purpose")}
    if hmac.compare_digest(provided, KEY):
        return {"kind": "main"}
    return None

def _source_ctx():
    ctx = _auth_ctx.get()
    if ctx and ctx.get("kind") == "bound":
        return {"kind": "bound", "name": ctx.get("name") or "bound"}
    if ctx and ctx.get("kind") == "main":
        return {"kind": "main", "name": "main"}
    return {"kind": "none", "name": "none"}


def _info_allowed():
    """Info tools (health/metrics/selfcheck/confirmations) obey the
    read tier for bound credentials; the main key is the admin
    credential itself and stays able to see status."""
    ctx = _auth_ctx.get()
    if not ctx or ctx.get("kind") == "main":
        return True
    return _perm_allowed("read")


def _perm_allowed(cat):
    """Global tier AND bound-credential cap (cap can only narrow)."""
    if CFG["permissions"].get(cat, False) is not True:
        return False
    ctx = _auth_ctx.get()
    if ctx and ctx.get("kind") == "bound" and isinstance(ctx.get("permissions"), dict):
        return ctx["permissions"].get(cat, False) is True
    return True

# ---------- pairing (code -> local approval -> bound credential) ----------
_pairing_lock = threading.Lock()
_pairing_store = None
_pairing_hits = {}  # origin -> [timestamps], claim/status rate limit

def pairing_enabled():
    return bool(_pairing) and CFG.get("pairing", {}).get("enabled", True) is True

def _get_pairing_store():
    global _pairing_store
    path = CFG.get("pairing", {}).get("store_file") or os.path.join(
        BASE, "agent-pairing.json")
    if _pairing_store is None or _pairing_store.path != path:
        _pairing_store = _pairing.PairingStore(path)
    return _pairing_store

def _pairing_rate_ok(origin, limit=20, window=60):
    now = time.time()
    with _pairing_lock:
        hits = [t for t in _pairing_hits.get(origin, []) if now - t < window]
        if len(hits) >= limit:
            _pairing_hits[origin] = hits
            return False
        hits.append(now)
        _pairing_hits[origin] = hits
        return True

def _ensure_bound_keys_enabled():
    if not bound_keys_enabled():
        return _persist_config({"bound_keys": {"enabled": True}})
    return None

PAIRING_PERMISSIONS = {"read": True, "write": True, "shell": True,
                       "gui": True, "unsafe": True}
PAIRING_CONFIRM_FOR = ["write", "shell", "gui", "unsafe"]
# Effective default stays read-only: global tiers default off, and every
# non-read action of a pairing credential is per-action confirmed even
# after the user opens a tier in the control center.

# ---------- budget ledger (external API spend caps) ----------
_budget_lock = threading.Lock()
def _budget_ledger():
    b = CFG.get("budget", {})
    # NaN cap passes through on purpose: BudgetLedger fails closed on it
    # instead of silently treating a typo'd cap as unlimited.
    def _cap(v):
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return float("nan")
    return _safety.BudgetLedger(
        b.get("ledger_file") or os.path.join(BASE, "agent-budget.jsonl"),
        daily_cap=_cap(b.get("daily_cap")),
        total_cap=_cap(b.get("total_cap")),
        prices=b.get("prices") if isinstance(b.get("prices"), dict) else {})

def _action_cost(action):
    """Normalize action['cost']: number, or {model, tokens} priced via
    budget.prices. Returns (cost, model, tokens) or (None, error, None)."""
    raw = action.get("cost")
    if raw is None:
        return 0.0, None, 0
    try:
        if isinstance(raw, dict):
            model = raw.get("model", "direct")
            tokens = raw.get("tokens", 0)
            if not isinstance(model, str) or isinstance(tokens, bool) \
                    or not isinstance(tokens, (int, float)) \
                    or not math.isfinite(tokens) or tokens < 0 \
                    or tokens > 10 ** 12:
                raise ValueError
            tokens = int(tokens)
            cost = _budget_ledger().estimate(model, tokens)
            if not math.isfinite(cost) or cost < 0:
                raise ValueError
            return cost, model, tokens
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError
        cost = float(raw)
        if not math.isfinite(cost) or cost < 0:
            raise ValueError
        return cost, "direct", 0
    except (TypeError, ValueError):
        return None, "bad_cost", None

def budget_check(action):
    """(status, payload) if the action's cost is invalid/over cap."""
    if not _safety or action.get("cost") is None:
        return None
    cost, model, _ = _action_cost(action)
    if cost is None:
        return 400, {"ok": False, "error": "bad_cost"}
    verdict = _budget_ledger().check_cost(cost)
    if not verdict["ok"]:
        return 402, {"ok": False, **verdict}
    return None

def budget_charge(action):
    """Atomically re-check + record an action's cost before it runs.
    Returns error dict if over cap (action must not run), else None."""
    if not _safety or action.get("cost") is None:
        return None
    cost, model, tokens = _action_cost(action)
    if cost is None:
        return {"ok": False, "error": "bad_cost"}
    with _budget_lock:
        ledger = _budget_ledger()
        verdict = ledger.check_cost(cost)
        if not verdict["ok"]:
            return {"ok": False, **verdict}
        ledger.record_cost(cost, model, tokens)
    return None

def budget_status():
    b = CFG.get("budget", {})
    ledger = _budget_ledger()
    return {"daily_cap": _cfg_float(b.get("daily_cap")),
            "total_cap": _cfg_float(b.get("total_cap")),
            "prices": b.get("prices") if isinstance(b.get("prices"), dict) else {},
            "spent_today": round(ledger.spent_today(), 6),
            "spent_total": round(ledger.spent_total(), 6)}

# ---------- replay buffer (recent screenshot frames, default off) ----------
_replay = _ops.ReplayBuffer(enabled=False) if _ops else None
_replay_lock = threading.Lock()
def _sync_replay():
    """Apply CFG['replay'] to the buffer; switching off purges frames so
    disabled means zero storage, not just no new frames."""
    if _replay is None:
        return None
    r = CFG.get("replay", {}) if isinstance(CFG.get("replay"), dict) else {}
    with _replay_lock:
        _replay.max_seconds = max(1.0, _cfg_float(r.get("max_seconds"), 20) or 20)
        _replay.max_bytes = max(1024, int(_cfg_float(
            r.get("max_bytes"), 96 * 1024 * 1024) or 96 * 1024 * 1024))
        _replay.enabled = r.get("enabled") is True
        if not _replay.enabled and _replay.frames:
            _replay.clear()
    return _replay

def replay_push(jpeg_bytes):
    buf = _sync_replay()
    if buf is None or not buf.enabled:
        return False
    with _replay_lock:
        return buf.push(jpeg_bytes)

# ---------- server-captured frames for click self-check ----------
_frames = {}
_frames_lock = threading.Lock()
MAX_STORED_FRAMES = 8


def _register_frame(jpeg, region=None):
    """Store a frame the SERVER captured; returns screenshot_id.
    Only full-screen frames are click-checkable (region crops have
    no screen-coordinate mapping). Caller-uploaded images are never
    registered, so they can never serve as the BEFORE frame."""
    if region is not None or not jpeg:
        return None
    try:
        from PIL import Image
        width, height = Image.open(io.BytesIO(jpeg)).size
    except Exception:
        return None
    screen = _screen.last_capture_size() if _screen else None
    screen_w, screen_h = screen if screen else (width, height)
    fid = uuid.uuid4().hex
    frame = {"jpeg": jpeg, "ts": time.time(), "width": width,
             "height": height, "screen_w": screen_w,
             "screen_h": screen_h,
             "window": _safety.foreground_window() if _safety else None}
    with _frames_lock:
        _frames[fid] = frame
        while len(_frames) > MAX_STORED_FRAMES:
            _frames.pop(next(iter(_frames)))
    return fid


def _get_frame(fid):
    if not fid or not isinstance(fid, str):
        return None
    with _frames_lock:
        return _frames.get(fid)


def _click_self_check(action):
    """Guard verification with server-captured frames only.
    Returns error dict or None (with info in action['_guard_info']
    stripped before forwarding)."""
    guard = action.get("guard") if isinstance(
        action.get("guard"), dict) else {}
    sid = guard.get("screenshot_id") or action.get("screenshot_id")
    if not sid:
        return {"ok": False, "error": "click_guard_untrusted_data",
                "detail": "点击核对只认代理自己截的图：先截图拿到 "
                          "screenshot_id 再带它点击，调用方自带图片"
                          "不作依据"}
    frame = _get_frame(sid)
    checker = _security.ClickSelfCheck(
        capture=lambda box: take_screenshot_jpeg(
            box[2] - box[0], 80, region=box)[0],
        foreground=(_safety.foreground_window if _safety else None))
    try:
        x, y = int(action["x"]), int(action["y"])
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "error": "bad_coordinates"}
    verdict = checker.check(x, y, frame)
    if not verdict["ok"]:
        return verdict
    action["_guard_info"] = verdict
    return None


# ---------- precise click (zoom-verify before ui_click) ----------
def _image_drift(a_bytes, b_bytes):
    """Mean per-pixel difference ratio of two images (0=same, 1=opposite).
    Falls back to byte drift when Pillow cannot decode."""
    try:
        from PIL import Image
        ia = Image.open(io.BytesIO(a_bytes)).convert("L").resize((64, 48))
        ib = Image.open(io.BytesIO(b_bytes)).convert("L").resize((64, 48))
        pa, pb = list(ia.getdata()), list(ib.getdata())
        return sum(abs(x - y) for x, y in zip(pa, pb)) / (len(pa) * 255)
    except Exception:
        return _safety.ClickGuard.drift_ratio(a_bytes, b_bytes) if _safety else 1.0

def precise_click_check(action):
    """Zoom-verify a coordinate ui_click. Returns (error_dict|None, info).
    Active when config precise_click.enabled or action['precise'] is True;
    action['precise']=False is the explicit escape hatch. When active the
    caller must supply verify data, else the click is refused:
      expect_b64: expected JPEG/PNG of the crop around (x, y); the agent
        re-captures that crop and rejects on drift > max_drift.
      precise_locate: {zoomed_x, zoomed_y} point found by the caller in
        the zoomed crop; mapped back via PreciseClick and rejected if it
        moves the click more than max_move_px. Click uses refined coords.
    screen_w/screen_h default to the captured full-screen size."""
    cfg = CFG.get("precise_click", {})
    active = action.get("precise", cfg.get("enabled", False)) is True
    if not active or "x" not in action or "y" not in action:
        return None, None
    if not _ui_logic:
        return {"ok": False, "error": "precise_click_unavailable"}, None
    try:
        x, y = int(action["x"]), int(action["y"])
        if isinstance(action["x"], bool) or isinstance(action["y"], bool):
            raise ValueError
    except (TypeError, ValueError):
        return {"ok": False, "error": "bad_coordinates"}, None
    pc = _ui_logic.PreciseClick(zoom=int(cfg.get("zoom") or 3),
                                crop_w=int(cfg.get("crop_w") or 160),
                                crop_h=int(cfg.get("crop_h") or 120),
                                enabled=True)
    screen_w, screen_h = action.get("screen_w"), action.get("screen_h")
    if not screen_w or not screen_h:
        try:
            from PIL import Image
            jpg, _ = take_screenshot_jpeg(100000, 80)
            screen_w, screen_h = Image.open(io.BytesIO(jpg)).size
        except Exception as e:
            return {"ok": False, "error": f"precise_verify_failed:{e}"}, None
    box = pc.crop_box(x, y, int(screen_w), int(screen_h))
    info = {"crop_box": list(box), "zoom": pc.zoom, "refined": False}
    verified = False
    if action.get("screenshot_id"):
        frame = _get_frame(action.get("screenshot_id"))
        if not frame:
            return {"ok": False,
                    "error": "precise_verify_no_server_frame",
                    "precise": info}, info
        try:
            expected = _security.ClickSelfCheck._crop_stored(
                frame, box, int(screen_w), int(screen_h))
            now_jpg, _ = take_screenshot_jpeg(box[2] - box[0], 80,
                                              region=box)
        except Exception as e:
            return {"ok": False,
                    "error": f"precise_verify_failed:{e}"}, info
        drift = _image_drift(expected, now_jpg)
        info["drift"] = round(drift, 4)
        info["verified_by"] = "server_self_capture"
        if drift > float(cfg.get("max_drift") or 0.08):
            return {"ok": False, "error": "precise_verify_mismatch",
                    "precise": info}, info
        verified = True
    if action.get("expect_b64"):
        import base64 as _b64
        try:
            expected = _b64.b64decode(action["expect_b64"])
            now_jpg, _ = take_screenshot_jpeg(box[2] - box[0], 80, region=box)
        except Exception as e:
            return {"ok": False, "error": f"precise_verify_failed:{e}"}, info
        drift = _image_drift(expected, now_jpg)
        info["drift"] = round(drift, 4)
        if drift > float(cfg.get("max_drift") or 0.08):
            return {"ok": False, "error": "precise_verify_mismatch",
                    "precise": info}, info
        verified = True
    loc = action.get("precise_locate")
    if loc:
        refined = pc.refine(x, y, int(screen_w), int(screen_h),
                            lambda b, z: (loc.get("zoomed_x"), loc.get("zoomed_y"))
                            if loc.get("zoomed_x") is not None else None)
        if not refined["refined"]:
            return {"ok": False, "error": "precise_locate_not_found",
                    "precise": info}, info
        if refined["moved_px"] > int(cfg.get("max_move_px") or 80):
            return {"ok": False, "error": "precise_locate_too_far",
                    "precise": {**info, **refined}}, info
        action["x"], action["y"] = refined["x"], refined["y"]
        info.update(refined)
        verified = True
    if not verified:
        return {"ok": False, "error": "precise_verify_missing",
                "precise": info}, info
    return None, info

def pin_ok(provided):
    expected = CFG.get("pin_sha256") or ""
    if not expected:
        return False  # no PIN set -> unsafe tier can never pass
    digest = hashlib.sha256((provided or "").encode()).hexdigest()
    return hmac.compare_digest(digest, expected)

# ---------- allowedRoots whitelist ----------
def _path_components(path, windows):
    """Split into normalized components, resolving '.'/'..' logically.
    Windows: trailing dots/spaces per component are stripped (the OS
    strips them too, so 'secret.' IS 'secret'), comparison is
    case-insensitive, and NTFS alternate-data-stream colons reject."""
    if windows:
        parts = path.replace("/", "\\").split("\\")
    else:
        parts = path.split("/")
    comps = []
    for i, part in enumerate(parts):
        if windows:
            if ":" in part and not (i == 0 and len(part) == 2
                                    and part[1] == ":"):
                return None  # ADS stream or stray drive colon
            if part.rstrip(" ") not in (".", ".."):
                part = part.rstrip(". ")
            else:
                part = part.rstrip(" ")
        if part in ("", "."):
            continue
        if part == "..":
            if comps and not (windows and len(comps) == 1
                              and comps[0].endswith(":")):
                comps.pop()
            continue
        comps.append(part.casefold() if windows else part)
    return comps

def _path_in_root(real, root_real, windows=False):
    """Component-wise containment (prefix-string checks break on drive
    roots like 'E:\\' / '/', sibling prefixes, and case differences)."""
    rc = _path_components(real, windows)
    rootc = _path_components(root_real, windows)
    if rc is None or rootc is None:
        return False
    return rc[:len(rootc)] == rootc

def _roots():
    roots = CFG.get("allowedRoots")
    if not isinstance(roots, list):
        return []
    return [r for r in roots if isinstance(r, str) and r]


def _effective_roots():
    """Global roots narrowed by a bound credential's directory
    subset (P1 per-token roots): subset entries only count where
    they intersect the global whitelist."""
    roots = _roots()
    ctx = _auth_ctx.get()
    if ctx and ctx.get("kind") == "bound" and \
            isinstance(ctx.get("allowed_roots"), list):
        windows = os.name == "nt"
        out = []
        for sub in ctx["allowed_roots"]:
            sub_real = os.path.realpath(sub)
            if any(_path_in_root(sub_real, os.path.realpath(r),
                                 windows=windows) for r in roots):
                out.append(sub)
        return out
    return roots


def _default_root():
    roots = _effective_roots()
    return roots[0] if roots else None


def _state_file_paths():
    """Exact agent state/secret files, wherever config put them."""
    paths = [CONFIG_PATH, CONFIG_PATH + ".last-good",
             CFG.get("key_file"), CFG.get("flaui_bridge_key_file"),
             os.path.join(BASE, "flaui-bridge-key.txt"),
             AUDIT_PATH,
             os.path.join(BASE, "agent-audit.jsonl"),
             os.path.join(BASE, "agent-tasks.json"),
             os.path.join(BASE, "agent-actions.log"),
             os.path.join(BASE, "agent-index.db"),
             os.path.join(BASE, ".agent-key-cache"),
             os.path.join(BASE, ".agent-pin-cache")]
    for section, key in (("bound_keys", "store_file"),
                         ("pairing", "store_file"),
                         ("agent_tasks", "store_file"),
                         ("budget", "ledger_file")):
        sec = CFG.get(section)
        if isinstance(sec, dict) and isinstance(sec.get(key), str):
            paths.append(sec[key])
    return [x for x in paths if isinstance(x, str) and x]


def _protected_paths():
    """Own key/state material: never readable/searchable via the
    file API, even if a whitelist root happens to contain it."""
    return _state_file_paths()


def _protected_dirs():
    """Directories whose WHOLE subtree the file API refuses
    (audit P0-2): install dir, its backup/rollback siblings, and a
    data dir that holds agent-named state. The designated
    <install>/workspace subtree is the one exception (default
    workspace); everything else under install is code/config/key.
    A data dir is only treated as a protected subtree when it
    actually holds agent-named state, so a config placed beside a
    workspace in tests/dev layouts does not nuke the workspace."""
    import glob as _glob
    dirs = [BASE]
    dirs += sorted(_glob.glob(BASE + ".bak-*"))
    dirs += sorted(_glob.glob(BASE + ".pre-rollback-*"))
    dirs += sorted(_glob.glob(BASE + ".rollback-tmp-*"))
    for f in _state_file_paths():
        if os.path.basename(f) in ("agent-key.txt",
                                   "agent-bound-keys.json",
                                   "agent-pairing.json",
                                   "bridge-key.txt"):
            dirs.append(os.path.dirname(os.path.abspath(f)))
    out = []
    for d in dirs:
        real = os.path.realpath(d)
        if real not in out:
            out.append(real)
    return out


def _workspace_exception():
    return os.path.realpath(os.path.join(BASE, "workspace"))


_SECRET_BASENAMES = {"agent-key.txt", ".agent-key-cache",
                     ".agent-pin-cache", "agent-bound-keys.json",
                     "agent-pairing.json", "agent-audit.jsonl",
                     "agent-index.db", "bridge-key.txt",
                     "config.json.last-good", "agent-tasks.json"}
_inode_cache = {"ts": 0.0, "inodes": set()}


def _protected_inodes():
    """(st_dev, st_ino) of protected files + every file under the
    install/backup subtrees, so a HARD LINK inside a whitelist
    root pointing at agent code/config/key is refused too
    (realpath cannot see hard links). Cached briefly."""
    now = time.time()
    if now - _inode_cache["ts"] < 2.0 and _inode_cache["inodes"]:
        return _inode_cache["inodes"]
    inodes = set()
    ws = _workspace_exception()
    for f in _state_file_paths():
        try:
            st = os.stat(f)
            inodes.add((st.st_dev, st.st_ino))
        except OSError:
            pass
    for d in _protected_dirs():
        for dirpath, dirnames, filenames in os.walk(d):
            if os.path.realpath(dirpath) == ws:
                dirnames[:] = []
                continue
            dirnames[:] = [x for x in dirnames
                           if os.path.realpath(
                               os.path.join(dirpath, x)) != ws]
            for name in filenames:
                try:
                    st = os.stat(os.path.join(dirpath, name))
                    inodes.add((st.st_dev, st.st_ino))
                except OSError:
                    pass
    _inode_cache.update(ts=now, inodes=inodes)
    return inodes


def _is_protected_path(real):
    windows = os.name == "nt"
    ws = _workspace_exception()
    if _path_in_root(real, ws, windows=windows):
        # Designated workspace: still refuse secret basenames and
        # hard links to protected files planted inside it.
        if os.path.basename(real) in _SECRET_BASENAMES:
            return True
    else:
        for d in _protected_dirs():
            if _path_in_root(real, d, windows=windows):
                return True
        for kf in _protected_paths():
            kreal = os.path.realpath(kf)
            if real == kreal or (windows and
                                 real.casefold() == kreal.casefold()):
                return True
        if os.path.basename(real) in _SECRET_BASENAMES:
            return True
    try:
        if os.path.isfile(real):
            st = os.stat(real)
            if (st.st_dev, st.st_ino) in _protected_inodes():
                return True
    except OSError:
        pass
    return False


def _overlaps_path(a, b):
    windows = os.name == "nt"
    return _path_in_root(os.path.realpath(a), os.path.realpath(b),
                         windows=windows) or _path_in_root(
                             os.path.realpath(b), os.path.realpath(a),
                             windows=windows)


def validate_new_root(root):
    """选根校验: a NEW whitelist root must not overlap the install
    dir, a protected data/backup dir, or the config/key directory.
    The designated <install>/workspace subtree is allowed.
    Returns error string or None. Existing legacy roots are not
    bricked at startup — see _root_warnings + subtree refusal."""
    if not root or not isinstance(root, str):
        return "root 必须是非空路径字符串"
    ws = _workspace_exception()
    real = os.path.realpath(root)
    if _path_in_root(real, ws, windows=os.name == "nt"):
        return None
    strict_dirs = list(_protected_dirs())
    for f in (CONFIG_PATH, CFG.get("key_file")):
        if isinstance(f, str) and f:
            strict_dirs.append(os.path.dirname(os.path.abspath(f)))
    for d in dict.fromkeys(strict_dirs):
        if _overlaps_path(real, d):
            return ("白名单根不能与代理安装/数据目录重叠"
                    "（会暴露配置/代码/密钥），请选独立目录")
    return None


def _validate_token_roots(allowed_roots):
    """Per-token subset validation: None = full whitelist; else
    every entry must sit inside a global root and outside protected
    subtrees. Returns (roots|None, error|None)."""
    if allowed_roots is None:
        return None, None
    if not isinstance(allowed_roots, list) or any(
            not isinstance(r, str) or not r for r in allowed_roots):
        return None, "bad_allowed_roots"
    windows = os.name == "nt"
    for r in allowed_roots:
        real = os.path.realpath(r)
        if _is_protected_path(real):
            return None, "allowed_root_protected"
        if not any(_path_in_root(real, os.path.realpath(g),
                                 windows=windows) for g in _roots()):
            return None, "allowed_root_outside_whitelist"
    return list(allowed_roots), None


def _root_warnings():
    """启动自检: existing roots overlapping protected subtrees are
    reported (health + startup log + audit), not silently trusted.
    File access into the protected subtree is refused regardless,
    so a legacy wide root (e.g. E:/Muse containing the install)
    keeps working for everything outside the protected subtree."""
    warnings = []
    ws = _workspace_exception()
    for root in _roots():
        real = os.path.realpath(root)
        if _path_in_root(real, ws, windows=os.name == "nt"):
            continue
        for d in _protected_dirs():
            if _overlaps_path(real, d):
                warnings.append({
                    "root": root,
                    "issue": "root_overlaps_protected_dir",
                    "detail": "白名单根与代理安装/数据目录重叠；"
                              "受保护子树已被文件接口整棵拒绝，"
                              "建议把根改到独立目录"})
                break
    return warnings


def resolve_in_roots(path):
    """Return absolute real path if inside an allowed root, else None.
    realpath resolves symlinks/junctions first, so a link inside a
    root pointing outside is refused. Protected subtrees, secret
    basenames and hard links to protected files are refused even
    inside a root; a bound credential's root subset narrows further."""
    if not path or not isinstance(path, str) or "\x00" in path:
        return None
    real = os.path.realpath(path)
    if _is_protected_path(real):
        return None
    windows = os.name == "nt"
    for root in _effective_roots():
        if _path_in_root(real, os.path.realpath(root), windows=windows):
            return real
    return None


# ---------- confirmation queue (per-action approval) ----------
_pending = {}
_pending_lock = threading.Lock()


def _confirmation_ttl():
    return _cfg_float(CFG.get("confirmation_ttl_seconds"), 300) or 300


def _prune_pending_locked():
    cutoff = time.time() - _confirmation_ttl()
    for cid in [c for c, v in _pending.items() if v["created"] < cutoff]:
        del _pending[cid]


def _classify(action, _depth=0):
    """Server-side (category, risk, reasons); macro = worst step.
    Caller labels can only raise the tier (core.security)."""
    cat, risk, reasons = _security.classify_action(
        action, shell_mode=CFG.get("shell_mode"),
        sandbox_strength=_sandbox.strength())
    if cat is None:
        return None, risk, reasons
    if isinstance(action, dict) and action.get("type") == "macro" \
            and _depth <= MAX_MACRO_DEPTH:
        steps = action.get("steps")
        if isinstance(steps, list):
            for step in steps:
                if isinstance(step, dict) and step.get("type") != "sleep":
                    scat, srisk, swhy = _classify(step, _depth + 1)
                    if scat and _security.TIER_RANK.get(scat, 0) > \
                            _security.TIER_RANK.get(cat, 0):
                        cat, risk = scat, srisk
                    for why in swhy:
                        if why not in reasons:
                            reasons.append(why)
    return cat, risk, reasons


def _build_summary(action, category, risk, reasons, source, created):
    resolved = {}
    t = action.get("type") if isinstance(action, dict) else None
    if t in ("read", "write", "list", "upload_chunk", "download_chunk"):
        raw = action.get("path") or _default_root() or ""
        if isinstance(raw, str) and raw:
            resolved["target"] = os.path.realpath(raw)
    if t == "exec":
        raw = action.get("cwd") or _default_root() or ""
        if isinstance(raw, str) and raw:
            resolved["cwd"] = os.path.realpath(raw)
    return _security.summarize_action(
        action, category, risk, reasons, source, created,
        _confirmation_ttl(), resolved=resolved,
        shell_mode=CFG.get("shell_mode"),
        sandbox_strength=_sandbox.strength())


def queue_confirmation(category, action, source=None, risk=None,
                       reasons=None):
    """Returns confirmation id, or None when the queue is full.
    The desanitized summary + source snapshot are built HERE,
    server-side, at queue time (audit P0-1: no blind approval)."""
    cid = uuid.uuid4().hex
    created = time.time()
    source = source or _source_ctx()
    if risk is None:
        _cat, risk, reasons = _classify(action)
    summary = _build_summary(action, category, risk, reasons or [],
                             source, created)
    ctx = _auth_ctx.get() or {}
    snapshot = {"kind": source.get("kind"), "name": source.get("name"),
                "permissions": ctx.get("permissions"),
                "confirm_required_for": ctx.get("confirm_required_for"),
                "allowed_roots": ctx.get("allowed_roots")}
    with _pending_lock:
        _prune_pending_locked()
        if len(_pending) >= MAX_PENDING_CONFIRMATIONS:
            return None
        _pending[cid] = {"id": cid, "category": category,
                         "action": action, "created": created,
                         "status": "pending", "summary": summary,
                         "source": snapshot, "risk": risk,
                         "reasons": list(reasons or [])}
    _audit("confirmation_queued",
           {"category": category, "risk": risk,
            "source_name": source.get("name"),
            "action_type": action.get("type")
            if isinstance(action, dict) else None})
    return cid


def pop_confirmation(cid):
    with _pending_lock:
        item = _pending.pop(cid, None)
    if item and time.time() - item["created"] > _confirmation_ttl():
        return None
    return item


def _pending_public(item, include_id=True):
    """Listing shape for humans: full summary + expiry countdown.
    include_id=False redacts the id to a prefix (bound/connector
    callers must not harvest full confirmation ids, audit P1)."""
    summary = dict(item.get("summary") or {})
    summary["expires_in_seconds"] = max(
        0, round(item["created"] + _confirmation_ttl() - time.time()))
    out = {"category": item["category"], "created": item["created"],
           "status": item["status"], "summary": summary}
    if include_id:
        out["id"] = item["id"]
    else:
        out["id_prefix"] = item["id"][:8]
    return out


def _list_pending(source_name=None, include_id=True):
    with _pending_lock:
        _prune_pending_locked()
        items = list(_pending.values())
    if source_name is not None:
        items = [v for v in items
                 if (v.get("source") or {}).get("name") == source_name]
    return [_pending_public(v, include_id=include_id) for v in items]


def _restore_source_ctx(item):
    """Re-apply the queueing credential's caps/root-subset for the
    approve-time re-check + execution, refreshed from the store so
    a meanwhile-revoked/disabled/narrowed token cannot ride an old
    queued action. Returns (previous_ctx, error_payload|None)."""
    prev = _auth_ctx.get()
    snap = item.get("source") or {}
    if snap.get("kind") != "bound":
        _auth_ctx.set({"kind": "main"})
        return prev, None
    name = snap.get("name")
    if bound_keys_enabled():
        with _bound_lock:
            rec = _get_bound_store().data.get(name) or {}
        if rec.get("revoked") or rec.get("enabled") is False:
            return prev, (403, {"ok": False,
                                "error": "source_credential_revoked",
                                "detail": "发起该动作的令牌已被撤销/禁用，"
                                          "待确认动作不再执行"})
        _auth_ctx.set({"kind": "bound", "name": name,
                       "permissions": rec.get("permissions"),
                       "confirm_required_for":
                           rec.get("confirm_required_for"),
                       "allowed_roots": rec.get("allowed_roots")})
    else:
        _auth_ctx.set({"kind": "bound", "name": name,
                       "permissions": snap.get("permissions"),
                       "confirm_required_for":
                           snap.get("confirm_required_for"),
                       "allowed_roots": snap.get("allowed_roots")})
    return prev, None


def _decide_confirmation(item, approve, session_minutes=None,
                         via="local"):
    """Shared human-decide path (local center + remote approval):
    audit, optional session grant for low-risk, permission/root
    re-check under the source credential, then execute.
    Returns (status_code, payload)."""
    source = item.get("source") or {}
    if not approve:
        _audit("confirmation_rejected",
               {"category": item["category"], "via": via,
                "source_name": source.get("name"),
                "action_type": (item.get("summary") or {}).get("type")})
        return 200, {"ok": True, "status": "rejected"}
    prev, err = _restore_source_ctx(item)
    try:
        if err:
            _audit("confirmation_approve_blocked",
                   {"category": item["category"], "via": via,
                    "source_name": source.get("name"),
                    "reason": "source_credential_revoked"})
            return err
        blocked = authorize(item["action"], {}, confirmed=True)
        if blocked:
            _audit("confirmation_approve_blocked",
                   {"category": item["category"], "via": via,
                    "source_name": source.get("name"),
                    "reason": str(blocked[1].get("error", ""))[:64]})
            return blocked
        result = execute(item["action"], _confirmed=True)
    finally:
        _auth_ctx.set(prev)
    if approval_mode() == "session" and source.get("kind") != "bound":
        _session_approval_until[0] = time.time() + SESSION_APPROVAL_SECONDS
        _audit("approval_session_opened",
               {"minutes": SESSION_APPROVAL_SECONDS // 60, "via": via})
    _audit("confirmation_approved",
           {"category": item["category"], "via": via,
            "source_name": source.get("name"),
            "action_type": (item.get("summary") or {}).get("type")})
    payload = {"ok": True, "status": "approved", "result": result}
    if session_minutes:
        # Only a low-risk, reason-free action may seed a session
        # grant; grant() itself refuses shell/unsafe categories.
        if item.get("risk") == "low" and not item.get("reasons"):
            grant = _session_grants.grant(
                source.get("name") or "main", [item["category"]],
                session_minutes)
        else:
            grant = None
        if grant:
            payload["session_grant"] = grant
            _audit("session_grant_created",
                   {"source_name": source.get("name"),
                    "category": item["category"],
                    "minutes": grant["minutes"], "via": via})
        else:
            payload["session_grant"] = None
            payload["session_grant_note"] = \
                "该动作非低风险或时长不合法，未建立免确认会话"
    return 200, payload


# ---------- action execution ----------
    # unreachable


def flaui_tool(tool, args):
    """FlaUI bridge call; key path from CFG (impl: core.flaui)."""
    return _flaui.flaui_tool(
        tool, args,
        CFG.get("flaui_bridge_key_file",
                os.path.join(BASE, "flaui-bridge-key.txt")))

def _flaui_bridge_probe():
    """Selfcheck probe: key readable by this identity + bridge
    accepts it (impl: core.flaui). TCP-only probing reported the
    bridge healthy while an ACL kept the key unreadable."""
    return _flaui.flaui_bridge_probe(
        CFG.get("flaui_bridge_key_file",
                os.path.join(BASE, "flaui-bridge-key.txt")))

def run_ocr(region=None):
    """OCR a screenshot region (impl: core.screen)."""
    return _screen.run_ocr(region, base_dir=BASE)

def execute(action, _confirmed=False, _depth=0):
    """18/25/26 wrapper: metrics timing + undo recording around real path.
    An action 'cost' is charged here (not at authorize time, so queued /
    rejected confirmations are never billed); over-cap blocks execution.
    _confirmed=True only from the human-approve path (macro steps inherit
    that one approval; they were category-checked when queued)."""
    if not isinstance(action, dict):
        return {"ok": False, "error": "bad_action"}
    if action.get("dry_run") is not True and CFG.get("dry_run") is not True:
        blocked = budget_charge(action)
        if blocked:
            return blocked
    t0 = time.time()
    prev = None
    if _ops and action.get("type") == "write":
        p = resolve_in_roots(action.get("path", ""))
        if p and os.path.isfile(p) and os.path.getsize(p) <= 1024 * 1024:
            try:
                prev = open(p, encoding="utf-8", errors="replace").read()
            except Exception:
                prev = None
    if _metrics and _ops:
        _metrics.begin(_ops.action_label(action))
    try:
        result = _execute_inner(action, _confirmed=_confirmed, _depth=_depth)
    finally:
        if _metrics:
            _metrics.end(bool(isinstance(locals().get("result"), dict)
                              and result.get("ok")),
                         (time.time() - t0) * 1000)
    if not isinstance(result, dict):
        result = {"ok": False, "error": "bad_result", "result": str(result)}
    if _metrics:
        _metrics.record(action.get("type"), bool(result.get("ok")),
                        (time.time() - t0) * 1000)
    if _ops and _undo_stack is not None and result.get("ok") and not result.get("dry_run"):
        inv = _ops.inverse_for(action, prev)
        if inv:
            _undo_stack.record(action, inv)
    return result

_file_io_lock = threading.Lock()

def _execute_inner(action, _confirmed=False, _depth=0):
    # Serialize file IO: concurrent writes to one path (or a read racing
    # a write) must not produce torn content. Chunk sizes are capped,
    # so the lock is never held long.
    if action.get("type") in ("read", "write", "list",
                              "upload_chunk", "download_chunk"):
        with _file_io_lock:
            return _execute_inner_impl(action, _confirmed, _depth)
    return _execute_inner_impl(action, _confirmed, _depth)

def _execute_inner_impl(action, _confirmed=False, _depth=0):
    """Execute one already-authorized action dict. Returns result dict.
    Input-shape errors return {ok: False, ...}, never raise into the
    HTTP handler (a crash drops the connection with no explanation)."""
    _log.info("action type=%s", action.get("type"))
    _cat, _risk, _why = _classify(action)
    _audit(action.get("type"),
           {"category": _cat, "risk": _risk,
            "source_name": _source_ctx().get("name")})
    if _safety and (action.get("dry_run") is True or CFG.get("dry_run") is True):
        return _safety.DryRunExecutor(lambda a: {"ok": True}, enabled=True).execute(action)
    if action.get("type") == "ui_click" and (
            action.get("guard") is not None
            or action.get("screenshot_id")):
        verdict = _click_self_check(action)
        if verdict:
            return verdict
    t = action.get("type")
    if t == "exec":
        cwd = resolve_in_roots(action.get("cwd") or _default_root() or "")
        if cwd is None:
            return {"ok": False, "error": "cwd_outside_allowed_roots"}
        if not isinstance(action.get("cmd", ""), str):
            return {"ok": False, "error": "cmd_must_be_string"}
        timeout = min(MAX_EXEC_TIMEOUT,
                      max(1.0, _cfg_float(action.get("timeout"), 60) or 60))
        if CFG.get("shell_mode") == "sandbox":
            try:
                return _sandbox.run_sandboxed(
                    action.get("cmd", ""), cwd, timeout,
                    protected_dirs=_protected_dirs())
            except _sandbox.SandboxUnavailable as e:
                # fail-closed: never downgrade to direct execution
                return {"ok": False, "error": "sandbox_unavailable",
                        "detail": f"沙箱没能建立，命令没有执行（不会自动"
                                  f"改成直接执行）：{e}",
                        "shell_mode": "sandbox"}
        result = run_shell(action.get("cmd", ""), cwd, timeout)
        if isinstance(result, dict):
            result.setdefault("shell_mode", "direct")
        return result
    if t == "read":
        p = resolve_in_roots(action.get("path", ""))
        if p is None:
            return {"ok": False, "error": "path_outside_allowed_roots"}
        if not os.path.isfile(p):
            return {"ok": False, "error": "not_found"}
        if os.path.getsize(p) > MAX_READ_BYTES:
            return {"ok": False, "error": "file_too_large",
                    "size": os.path.getsize(p)}
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                return {"ok": True, "path": p, "content": f.read()}
        except OSError as e:
            return {"ok": False, "error": f"read_failed:{e}"}
    if t == "write":
        p = resolve_in_roots(action.get("path", ""))
        if p is None:
            return {"ok": False, "error": "path_outside_allowed_roots"}
        if not isinstance(action.get("content", ""), str):
            return {"ok": False, "error": "content_must_be_string"}
        if os.path.isdir(p):
            return {"ok": False, "error": "path_is_directory"}
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(action.get("content", ""))
        except OSError as e:
            return {"ok": False, "error": f"write_failed:{e}"}
        return {"ok": True, "path": p}
    if t == "list":
        p = resolve_in_roots(action.get("path") or _default_root() or "")
        if p is None:
            return {"ok": False, "error": "path_outside_allowed_roots"}
        if not os.path.isdir(p):
            return {"ok": False, "error": "not_a_directory"}
        try:
            entries = [e for e in sorted(os.listdir(p))
                       if not _is_protected_path(
                           os.path.realpath(os.path.join(p, e)))]
            return {"ok": True, "path": p, "entries": entries}
        except OSError as e:
            return {"ok": False, "error": f"list_failed:{e}"}
    if t in ("ui_tree", "ui_click", "ui_wait", "ui_windows", "ui_minimize"):
        tool = {"ui_tree": "windows_snapshot", "ui_click": "windows_click",
                "ui_wait": "windows_wait_for", "ui_windows": "windows_list_windows", "ui_minimize": "windows_window_state"}[t]
        precise_info = None
        if t == "ui_click":
            # zoom-verify first; failure refuses the click entirely
            err, precise_info = precise_click_check(action)
            if err:
                return err
        if t == "ui_click":
            hwnd = action.get("hwnd") or action.get("window_handle") \
                or action.get("handle")
            if hwnd and _safety:
                verdict = _safety.ElevationDetector(
                    probe=_safety.windows_elevation_probe,
                    self_elevated=bool(_safety.self_elevated())).check(
                        hwnd, str(action.get("window") or ""))
                if not verdict["ok"]:
                    return verdict
            if action.get("coordinate_space") == "logical" \
                    and "x" in action and "y" in action:
                scale = action.get("dpi_scale")
                if not isinstance(scale, (int, float)) or \
                        isinstance(scale, bool) or scale <= 0:
                    scale = (_safety.window_dpi_scale(hwnd)
                             if _safety else None) or 1.0
                action["x"] = round(action["x"] * scale)
                action["y"] = round(action["y"] * scale)
                action["_dpi_info"] = {"scale": scale,
                                       "from": "logical"}
        args = {k: v for k, v in action.items()
                if k not in ("type", "unsafe", "cost", "precise",
                             "expect_b64", "precise_locate",
                             "screen_w", "screen_h", "guard",
                             "screenshot_id", "coordinate_space",
                             "dpi_scale", "_guard_info", "_dpi_info")}
        if t == "ui_minimize":
            args.setdefault("action", "minimize")
        if t == "ui_click" and action.get("ref"):
            # Installed FlaUI windows_click schema is exactly
            # ref/button/doubleClick/timeoutMs; coordinates and our
            # guard/window metadata must not leak into the bridge call.
            if not isinstance(action["ref"], str):
                return {"ok": False, "error": "bad_ref"}
            args = {"ref": action["ref"]}
            if action.get("button") is not None:
                if action["button"] not in ("left", "right", "middle"):
                    return {"ok": False, "error": "bad_button"}
                args["button"] = action["button"]
            double = action.get("doubleClick", action.get("double_click"))
            if double is not None:
                if not isinstance(double, bool):
                    return {"ok": False, "error": "bad_double_click"}
                args["doubleClick"] = double
            if action.get("timeoutMs") is not None:
                if not isinstance(action["timeoutMs"], int) or \
                        isinstance(action["timeoutMs"], bool) or \
                        action["timeoutMs"] <= 0:
                    return {"ok": False, "error": "bad_timeout_ms"}
                args["timeoutMs"] = action["timeoutMs"]
            result = flaui_tool(tool, args)
        elif t == "ui_click":
            if "x" not in action or "y" not in action:
                return {"ok": False, "error": "bad_click_target",
                        "detail": "ui_click 需要 ref，或 x/y 坐标"}
            try:
                if isinstance(action["x"], bool) or \
                        isinstance(action["y"], bool):
                    raise ValueError
                x, y = int(action["x"]), int(action["y"])
                if float(action["x"]) != x or float(action["y"]) != y:
                    raise ValueError
            except (TypeError, ValueError):
                return {"ok": False, "error": "bad_coordinates"}
            button = action.get("button") or "left"
            double = action.get("doubleClick",
                                 action.get("double_click", False))
            if button not in ("left", "right", "middle"):
                return {"ok": False, "error": "bad_button"}
            if not isinstance(double, bool):
                return {"ok": False, "error": "bad_double_click"}

            def native_click(cx, cy):
                ok = _cursor.click(cx, cy, button, double)
                return {"ok": bool(ok), "tool": "native_mouse_click",
                        "x": cx, "y": cy, "button": button,
                        "doubleClick": double,
                        **({} if ok else
                           {"error": "native_click_failed"})}
            if _pointer_lease and CFG.get("pointer_lease", True):
                # Borrow pointer, click, always restore user's position.
                result = _pointer_lease.click(x, y, native_click)
            else:
                result = native_click(x, y)
        else:
            result = flaui_tool(tool, args)
        if isinstance(result, dict):
            extra = {}
            if precise_info:
                extra["precise"] = precise_info
            if action.get("_guard_info"):
                extra["click_guard"] = action["_guard_info"]
            if action.get("_dpi_info"):
                extra["dpi"] = action["_dpi_info"]
            if extra:
                result = {**result, **extra}
        return result
    if t == "macro":
        # Every sub-step is authorized on its own tier. Previously steps
        # went straight to execute(), so a gui-tier macro could run
        # shell/write/unsafe steps with no permission check and no
        # per-action confirmation at all.
        if _depth > MAX_MACRO_DEPTH:
            return {"ok": False, "error": "macro_too_deep"}
        steps = action.get("steps")
        if not isinstance(steps, list) or len(steps) > MAX_MACRO_STEPS:
            return {"ok": False, "error": "bad_macro_steps"}
        results = []
        for step in steps:
            if not isinstance(step, dict):
                return {"ok": False, "error": "bad_macro_step",
                        "results": results}
            if step.get("type") == "sleep":
                secs = step.get("seconds", 1)
                if isinstance(secs, bool) or not isinstance(secs, (int, float)) \
                        or not math.isfinite(secs) or secs < 0:
                    return {"ok": False, "error": "bad_sleep_seconds",
                            "results": results}
                time.sleep(min(30.0, float(secs)))
                results.append({"ok": True, "type": "sleep"})
                continue
            blocked = authorize(step, {}, confirmed=_confirmed,
                                _depth=_depth + 1)
            if blocked:
                results.append({"type": step.get("type"), **blocked[1]})
                return {"ok": False, "results": results,
                        "failed_step": step.get("type"),
                        "status_code": blocked[0], **blocked[1]}
            r = execute(step, _confirmed=_confirmed, _depth=_depth + 1)
            results.append({"type": step.get("type"), **r})
            if not r.get("ok") and not step.get("continue_on_error"):
                return {"ok": False, "results": results, "failed_step": step.get("type")}
        return {"ok": True, "results": results}
    if t == "gui":
        # Forward JSON-RPC to the local FlaUI bridge (127.0.0.1:8100).
        import urllib.request
        key_path = CFG.get("flaui_bridge_key_file",
                           os.path.join(BASE, "flaui-bridge-key.txt"))
        try:
            with open(key_path, encoding="utf-8") as f:
                bkey = f.read().strip()
            payload = json.dumps({"method": action.get("method", "tools/call"),
                                  "params": action.get("params", {})}).encode()
            req = urllib.request.Request("http://127.0.0.1:8100/", data=payload,
                headers={"X-Bridge-Key": bkey, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return {"ok": True, "result": json.load(resp)}
        except Exception as e:
            return {"ok": False, "error": f"gui_forward_failed:{e}"}
    if t == "launch":
        app = action.get("app", "")
        if not isinstance(app, str) or not app or not os.path.exists(app):
            return {"ok": False, "error": "app_not_found"}
        args = action.get("args", "")
        if not isinstance(args, str):
            return {"ok": False, "error": "args_must_be_string"}
        # single-quote doubling: a quote in the path/args must not break
        # out into arbitrary PowerShell
        app_q = app.replace("'", "''")
        args_q = args.replace("'", "''")
        style = " -WindowStyle Minimized" if action.get("minimize", True) else ""
        ps = f"Start-Process -FilePath '{app_q}'{style}" + (f" -ArgumentList '{args_q}'" if args else "")
        return run_shell(ps, _default_root() or BASE, 30)
    if t == "wechatide":
        # Run wechatide directly in the desktop session (replaces queue bridge).
        import glob as _glob
        cands = _glob.glob("E:/*/wechatide.cmd") + _glob.glob("D:/*/wechatide.cmd")
        if not cands:
            return {"ok": False, "error": "wechatide_not_found"}
        ide_dir = os.path.dirname(cands[0])
        cmd = action.get("cmd", "")
        if not isinstance(cmd, str):
            return {"ok": False, "error": "cmd_must_be_string"}
        ps = f"$env:Path='{ide_dir};'+$env:Path; {cmd}"
        timeout = min(MAX_EXEC_TIMEOUT,
                      max(1.0, _cfg_float(action.get("timeout"), 120) or 120))
        return run_shell(ps, _default_root() or BASE, timeout)
    if t == "ocr":
        return run_ocr(action.get("region"))
    if t == "clipboard_get":
        return run_shell("Get-Clipboard -Raw", _default_root() or BASE, 15)
    if t == "clipboard_set":
        import base64 as _b64
        text = action.get("text", "")
        if not isinstance(text, str):
            return {"ok": False, "error": "text_must_be_string"}
        enc = _b64.b64encode(text.encode("utf-16le")).decode()
        ps = f"Set-Clipboard -Value ([System.Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{enc}'))); 'clipboard_set_ok'"
        return run_shell(ps, _default_root() or BASE, 15)
    if t == "upload_chunk":
        import base64 as _b64
        path = resolve_in_roots(action.get("path", ""))
        if path is None:
            return {"ok": False, "error": "path_outside_allowed_roots"}
        offset = action.get("offset", 0)
        if isinstance(offset, bool) or not isinstance(offset, int) \
                or offset < 0 or offset > 2 ** 31:
            return {"ok": False, "error": "bad_offset"}
        try:
            data = _b64.b64decode(action.get("data_b64", ""), validate=True)
        except Exception:
            return {"ok": False, "error": "bad_base64"}
        if len(data) > MAX_CHUNK_BYTES:
            return {"ok": False, "error": "chunk_too_large"}
        if os.path.isdir(path):
            return {"ok": False, "error": "path_is_directory"}
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            mode = "r+b" if os.path.exists(path) else "w+b"
            with open(path, mode) as f:
                f.seek(offset); f.write(data)
        except OSError as e:
            return {"ok": False, "error": f"write_failed:{e}"}
        return {"ok": True, "path": path, "size": os.path.getsize(path)}
    if t == "download_chunk":
        import base64 as _b64
        path = resolve_in_roots(action.get("path", ""))
        if path is None or not os.path.isfile(path):
            return {"ok": False, "error": "not_found"}
        offset = action.get("offset", 0)
        length = action.get("length", 262144)
        # length=-1 used to mean read()-everything; refuse non-positive
        if isinstance(offset, bool) or not isinstance(offset, int) \
                or offset < 0 or offset > 2 ** 31:
            return {"ok": False, "error": "bad_offset"}
        if isinstance(length, bool) or not isinstance(length, int) \
                or length <= 0:
            return {"ok": False, "error": "bad_length"}
        length = min(length, MAX_CHUNK_BYTES)
        with open(path, "rb") as f:
            f.seek(offset); data = f.read(length)
        return {"ok": True, "offset": offset, "total": os.path.getsize(path),
                "data_b64": _b64.b64encode(data).decode()}
    return {"ok": False, "error": "unknown_action_type"}

if _ops:
    _undo_stack = _ops.UndoStack(lambda a: _execute_inner(a))  # 25


CATEGORY = dict(_security.BASE_CATEGORY)

_TIER_RANK = dict(_security.TIER_RANK)

def _action_category(action):
    """Server-classified tier (audit P0-7): dangerous commands/
    paths and interpreter launches are raised here, not by any
    caller label; a caller "unsafe" label can only raise further."""
    if not isinstance(action, dict):
        return None
    return _classify(action)[0]

def _effective_category(action, _depth=0):
    cat = _classify(action, _depth)[0]
    return cat or "read"

def _needs_confirmation(action, _depth=0):
    cat = _classify(action, _depth)[0]
    if cat == "unsafe" or cat in CFG.get("confirm_required_for", []):
        return True
    ctx = _auth_ctx.get()
    if ctx and ctx.get("kind") == "bound" and \
            cat in (ctx.get("confirm_required_for") or []):
        return True
    if isinstance(action, dict) and action.get("type") == "macro" \
            and _depth <= MAX_MACRO_DEPTH:
        steps = action.get("steps")
        if isinstance(steps, list):
            return any(isinstance(st, dict) and st.get("type") != "sleep"
                       and _needs_confirmation(st, _depth + 1)
                       for st in steps)
    return False

def _validate_fields(action):
    """Shape-check known fields before queueing, so junk never reaches
    the human confirmation list. Returns error code or None."""
    t = action.get("type")
    if t in ("exec", "wechatide"):
        if not isinstance(action.get("cmd", ""), str):
            return "cmd_must_be_string"
        if "timeout" in action:
            v = action["timeout"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) \
                    or not math.isfinite(v) or v <= 0:
                return "bad_timeout"
    if t == "write" and not isinstance(action.get("content", ""), str):
        return "content_must_be_string"
    if t == "clipboard_set" and not isinstance(action.get("text", ""), str):
        return "text_must_be_string"
    if t == "launch" and not isinstance(action.get("app", ""), str):
        return "app_not_found"
    if t in ("upload_chunk", "download_chunk"):
        offset = action.get("offset", 0)
        if isinstance(offset, bool) or not isinstance(offset, int) \
                or offset < 0 or offset > 2 ** 31:
            return "bad_offset"
    if t == "download_chunk":
        length = action.get("length", 262144)
        if isinstance(length, bool) or not isinstance(length, int) \
                or length <= 0:
            return "bad_length"
    return None

def authorize(action, headers, confirmed=False, _depth=0):
    """Return (status_code, payload) if blocked/queued, else None to proceed."""
    if not isinstance(action, dict):
        return 400, {"ok": False, "error": "bad_action"}
    if (time.time() < _stop_until[0] or (_stop_hotkey and _stop_hotkey.stopped())) \
            and action.get("type") not in ("list", "read"):
        return 423, {"ok": False, "error": "emergency_stop_active"}
    cat, risk, reasons = _classify(action, _depth)
    if cat is None:
        return 400, {"ok": False, "error": "unknown_action_type"}
    if not _perm_allowed(cat):
        return 403, {"ok": False, "error": f"permission_disabled:{cat}",
                     "category": cat, "risk_level": risk,
                     "risk_reasons": reasons}
    bad = _validate_fields(action)
    if bad:
        return 400, {"ok": False, "error": bad}
    # path whitelist is checked before queueing so junk never reaches the user
    if action.get("type") in ("read", "write", "list",
                              "upload_chunk", "download_chunk"):
        if resolve_in_roots(action.get("path") or _default_root() or "") is None:
            return 403, {"ok": False, "error": "path_outside_allowed_roots"}
    if action.get("type") == "exec":
        if resolve_in_roots(action.get("cwd") or _default_root() or "") is None:
            return 403, {"ok": False, "error": "cwd_outside_allowed_roots"}
    if action.get("type") == "macro":
        if _depth > MAX_MACRO_DEPTH:
            return 400, {"ok": False, "error": "macro_too_deep"}
        steps = action.get("steps")
        if not isinstance(steps, list) or len(steps) > MAX_MACRO_STEPS:
            return 400, {"ok": False, "error": "bad_macro_steps"}
        for step in steps:
            if not isinstance(step, dict):
                return 400, {"ok": False, "error": "bad_macro_step"}
            if step.get("type") == "sleep":
                secs = step.get("seconds", 1)
                if isinstance(secs, bool) \
                        or not isinstance(secs, (int, float)) \
                        or not math.isfinite(secs) or secs < 0:
                    return 400, {"ok": False, "error": "bad_sleep_seconds"}
                continue
            # Permission/path/budget of every step, at its own tier.
            # confirmed=True here only skips re-queueing each step: the
            # whole macro is queued once below if any step needs it.
            blocked = authorize(step, headers, confirmed=True,
                                _depth=_depth + 1)
            if blocked:
                return blocked
    # budget: over-cap cost is refused before queueing/executing (402);
    # the charge itself happens in execute() once actually running
    over = budget_check(action)
    if over:
        return over
    if not confirmed and _needs_confirmation(action, _depth):
        source = _source_ctx()
        mode = approval_mode()
        # User-chosen approval tier. Only the main credential benefits:
        # bound/pairing/connector tokens always confirm per action, so
        # a leaked remote token can never ride the allow-all setting.
        if source.get("kind") == "main" and mode == "allow_all":
            _audit("approval_allow_all_used",
                   {"category": cat, "risk_level": risk,
                    "action_type": action.get("type")})
            return None
        if source.get("kind") == "main" and mode == "session" \
                and time.time() < _session_approval_until[0]:
            _audit("approval_session_used",
                   {"category": cat, "risk_level": risk,
                    "action_type": action.get("type")})
            return None
        # P2 session grant: human-approved, time-boxed, low-risk
        # write/gui only; shell/unsafe/sensitive never qualify.
        if _session_grants.allows(source.get("name"), cat, risk,
                                  reasons, action.get("type")):
            _audit("session_grant_used",
                   {"category": cat, "source_name": source.get("name"),
                    "action_type": action.get("type")})
            return None
        cid = queue_confirmation(cat, action, source=source,
                                 risk=risk, reasons=reasons)
        if cid is None:
            return 429, {"ok": False, "error": "confirmation_queue_full"}
        with _pending_lock:
            item = _pending.get(cid)
        return 202, {"ok": False, "status": "pending_confirmation",
                     "confirmation_id": cid, "category": cat,
                     "risk_level": risk, "risk_reasons": reasons,
                     "summary": _pending_public(item)["summary"]
                     if item else None}
    return None


def governed_undo(headers=None):
    """Undo goes through the same governance as the write it performs:
    emergency stop refuses it, write permission + per-action confirm
    policy apply, and the inverse path is re-checked against the
    current whitelist (roots may have shrunk since the action ran).
    Blocked (423/403) keeps the stack; queued (202) hands the inverse
    to the human confirmation queue like any other write."""
    if _undo_stack is None:
        return 200, {"ok": False, "error": "undo_unavailable"}
    item = _undo_stack.peek()
    if item is None:
        return 200, {"ok": False, "error": "nothing_to_undo"}
    blocked = authorize(item["inverse"], headers or {})
    if blocked:
        if blocked[0] == 202:  # queued for human confirm; claim it now
            _undo_stack.pop_top()
        return blocked
    _undo_stack.pop_top()
    return 200, {"ok": True, "undone": item["action"].get("type"),
                 "result": _execute_inner(item["inverse"])}

# ---------- official connector (Streamable HTTP MCP) ----------
def _connector_tool_result(name, args):
    """Run one MCP tool through the same governance as every entrance.
    Returns MCP result dict. No approve/admin tool exists here."""
    import base64 as _b64
    args = args if isinstance(args, dict) else {}
    def wrap(status, payload):
        if not isinstance(payload, dict):
            payload = {"ok": status == 200, "result": str(payload)[:2000]}
        out = {"http_status": status, **payload}
        if payload.get("status") == "pending_confirmation":
            out["note"] = ("Not executed. A human must approve this in the "
                           "Muse PC control center; approval is "
                           "intentionally not available via MCP.")
        return {"content": [{"type": "text",
                             "text": json.dumps(out, ensure_ascii=False)}],
                "structuredContent": out, "isError": status >= 400}
    def run_action(action):
        blocked = authorize(action, {})
        if blocked:
            return wrap(blocked[0], blocked[1])
        return wrap(200, execute(action))
    if name in ("pc_health", "pc_selfcheck", "pc_metrics",
                "pc_confirmations") and not _info_allowed():
        return wrap(403, {"ok": False,
                          "error": "permission_disabled:read",
                          "detail": "信息类工具受 read 档管辖"})
    if name == "pc_health":
        return wrap(200, {"ok": True, "agent": "muse-pc", "version": "0.9",
                          "device": device_info(),
                          "audit_chain": audit_chain_status(),
                          "permissions": CFG["permissions"],
                          "allowedRoots": _effective_roots(),
                          "shell_mode": CFG.get("shell_mode"),
                               "approval_mode": approval_mode(),
                          "sandbox_strength": _sandbox.strength(),
                          "connector_mode": connector_mode()})
    if name == "pc_selfcheck" and _ops:
        chain = audit_chain_status() or {}
        probes = {"agent": lambda: (True, "self"),
                  "audit_chain": lambda: (
                      chain.get("status") != "broken",
                      f"audit chain {chain.get('status')}"),
                  "flaui_bridge": _flaui_bridge_probe,
                  "apollo": _ops.tcp_probe("127.0.0.1", 47989)}
        report = _ops.SelfCheck(probes).run()
        report["audit_chain"] = audit_chain_status()
        report["device"] = device_info()
        return wrap(200, report)
    if name == "pc_metrics":
        return wrap(200, {"ok": True,
                          "metrics": _metrics.snapshot() if _metrics else {},
                          "undo_depth": _undo_stack.depth if _undo_stack else 0})
    if name == "pc_confirmations":
        # Own pending only, id redacted to a prefix: full
        # confirmation ids never leak to connector/bound callers.
        items = _list_pending(
            source_name=_source_ctx().get("name"), include_id=False)
        return wrap(200, {"ok": True, "pending": items})
    if name == "pc_screenshot":
        if not _perm_allowed("read"):
            return wrap(403, {"ok": False,
                              "error": "permission_disabled:read"})
        region = None
        if args.get("region"):
            try:
                x, y, w, h = [int(v) for v in str(args["region"]).split(",")]
                region = (x, y, x + w, y + h)
            except Exception:
                return wrap(400, {"ok": False, "error": "bad_region"})
        try:
            jpg, _etag = take_screenshot_jpeg(
                min(2560, max(320, int(args.get("width") or 960))),
                min(95, max(30, int(args.get("quality") or 55))), region)
        except Exception as e:
            return wrap(500, {"ok": False, "error": str(e)})
        replay_push(jpg)
        fid = _register_frame(jpg, region=region)
        _audit("screenshot", {"source_name": _source_ctx().get("name"),
                              "via": "connector"})
        content = [{"type": "image",
                    "data": _b64.b64encode(jpg).decode(),
                    "mimeType": "image/jpeg"}]
        if fid:
            content.append({"type": "text", "text": json.dumps(
                {"screenshot_id": fid,
                 "note": "ui_click 带 screenshot_id 可做服务端自采核对"})})
        return {"content": content, "isError": False}
    if name == "pc_undo":
        # Undo mutates state: full write governance (emergency stop,
        # write tier + bound caps, confirm policy, whitelist re-check).
        # It can never approve anything.
        status, payload = governed_undo()
        return wrap(status, payload)
    action_map = {
        "pc_list_files": lambda a: {"type": "list", "path": a.get("path", "")},
        "pc_read_file": lambda a: {"type": "read", "path": a.get("path", "")},
        "pc_write_file": lambda a: {"type": "write", "path": a.get("path", ""),
                                    "content": a.get("content", "")},
        "pc_exec": lambda a: {"type": "exec", "cmd": a.get("cmd", ""),
                              "cwd": a.get("cwd"),
                              "timeout": a.get("timeout", 60)},
        "pc_ui_windows": lambda a: {"type": "ui_windows"},
        "pc_ui_tree": lambda a: {"type": "ui_tree",
                                 "window": a.get("window")},
        "pc_ui_click": lambda a: {"type": "ui_click", "x": a.get("x"),
                                  "y": a.get("y"), "name": a.get("name"),
                                  "window": a.get("window"),
                                  "screenshot_id": a.get("screenshot_id")},
        "pc_ui_wait": lambda a: {"type": "ui_wait", "name": a.get("name"),
                                 "timeout": a.get("timeout", 10)},
        "pc_launch": lambda a: {"type": "launch", "app": a.get("app", ""),
                                "args": a.get("args", ""),
                                "minimize": a.get("minimize", True)},
        "pc_clipboard_get": lambda a: {"type": "clipboard_get"},
        "pc_clipboard_set": lambda a: {"type": "clipboard_set",
                                       "text": a.get("text", "")},
        "pc_ocr": lambda a: {"type": "ocr", "region": a.get("region")},
    }
    if name in action_map:
        return run_action(action_map[name](args))
    return {"content": [{"type": "text",
                         "text": f"unknown tool: {name}"}],
            "isError": True}

def _mcp_on_main_port():
    cfg = CFG.get("connector", {}) if isinstance(
        CFG.get("connector"), dict) else {}
    return cfg.get("expose_on_main_port", True) is True


_mcp_server = [None]
_mcp_listener_error = [None]
_mcp_lock = threading.Lock()


def _mcp_listener_status():
    srv = _mcp_server[0]
    return {"running": srv is not None,
            "port": connector_mcp_port(),
            "error": _mcp_listener_error[0]}


def _ensure_mcp_listener():
    """Start/stop the /mcp-only loopback listener to match the
    connector mode. Forwarding this port exposes /mcp and nothing
    else (audit P0-6); the main port keeps its full surface for
    tailnet/local use only."""
    with _mcp_lock:
        if connector_mode() == "off":
            if _mcp_server[0] is not None:
                _mcp_server[0].shutdown()
                _mcp_server[0].server_close()
                _mcp_server[0] = None
            return _mcp_listener_status()
        port = connector_mcp_port()
        srv = _mcp_server[0]
        if srv is not None and srv.server_address[1] == port:
            return _mcp_listener_status()
        if srv is not None:
            srv.shutdown(); srv.server_close(); _mcp_server[0] = None

        class Server(ThreadingHTTPServer):
            allow_reuse_address = False
            daemon_threads = True
        try:
            srv = Server(("127.0.0.1", port), McpOnlyHandler)
        except OSError as e:
            _mcp_listener_error[0] = f"mcp_listener_bind_failed:{e}"
            _audit("connector_listener_failed", {"port": port})
            return _mcp_listener_status()
        _mcp_listener_error[0] = None
        _mcp_server[0] = srv
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        _audit("connector_listener_started", {"port": port})
        return _mcp_listener_status()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 300  # slow-drip clients cannot hold a thread forever
    def log_message(self, *a):
        pass

    def handle_one_request(self):
        # One handler instance serves every request on a keep-alive
        # connection; per-request body state must not leak across.
        self._request_body_consumed = False
        return super().handle_one_request()

    def reply(self, obj, code=200, headers=None):
        body = json.dumps(_with_detail(obj), ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _discard_request_body(self):
        """Consume an unread request body before an early reply.

        HTTP/1.1 keep-alive (notably Tailscale Serve's connection
        pool) reuses the socket for the next request. Returning
        401/404/429 without reading the body leaves those bytes to
        be parsed as the next request line, producing alternating
        401/400 responses. Normal Content-Length bodies are drained
        in bounded chunks; malformed, oversized, or chunked bodies
        cannot be framed safely here, so close that connection.
        """
        if getattr(self, "_request_body_consumed", False):
            return
        self._request_body_consumed = True
        transfer_encoding = (
            self.headers.get("Transfer-Encoding", "") or "").lower()
        if transfer_encoding and transfer_encoding != "identity":
            self.close_connection = True
            return
        try:
            remaining = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            self.close_connection = True
            return
        if remaining < 0 or remaining > MAX_BODY_BYTES:
            self.close_connection = True
            return
        try:
            while remaining:
                chunk = self.rfile.read(min(64 * 1024, remaining))
                if not chunk:
                    self.close_connection = True
                    return
                remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, TimeoutError,
                OSError):
            self.close_connection = True

    def authed(self, admin=False):
        # Bound keys authenticate as themselves (X-Key-Name + source IP
        # must match the issued origin); /admin/* stays main-key only so
        # a bound key can never rotate/revoke keys or raise its own caps.
        provided = self.headers.get("X-Key")
        if admin:
            ok = is_main_key(provided)
            _auth_ctx.set({"kind": "main"} if ok else None)
        else:
            info = auth_info(provided, name=self.headers.get("X-Key-Name"),
                             origin=self.client_address[0])
            ok = info is not None
            _auth_ctx.set(info)
        if not ok:
            _audit("auth_failure",
                   {"path": urlparse(self.path).path[:64],
                    "admin": bool(admin)})
            self._discard_request_body()
            self.reply({"ok": False, "error": "unauthorized"}, 401)
            return False
        if CFG.get("require_signed_requests") and _anti_replay:
            verdict = _anti_replay.verify(urlparse(self.path).path, self.headers)
            if not verdict["ok"]:
                self._discard_request_body()
                self.reply({"ok": False, "error": verdict["error"]}, 401)
                return False
        return True

    def body_json(self):
        """(dict, None) or (None, (code, payload)). Oversized bodies are
        refused from the header alone; malformed/non-object JSON is a
        clean 400, never a dropped connection."""
        self._request_body_consumed = True
        transfer_encoding = (
            self.headers.get("Transfer-Encoding", "") or "").lower()
        if transfer_encoding and transfer_encoding != "identity":
            self.close_connection = True
            return None, (400, {"ok": False,
                                "error": "unsupported_transfer_encoding"})
        try:
            n = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            self.close_connection = True
            return None, (400, {"ok": False, "error": "bad_content_length"})
        if n < 0:
            self.close_connection = True
            return None, (400, {"ok": False, "error": "bad_content_length"})
        if n > MAX_BODY_BYTES:
            self.close_connection = True
            return None, (413, {"ok": False, "error": "body_too_large",
                                "max_bytes": MAX_BODY_BYTES})
        if not n:
            return {}, None
        raw = self.rfile.read(n)
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            return None, (400, {"ok": False, "error": "bad_json"})
        if not isinstance(data, dict):
            return None, (400, {"ok": False, "error": "bad_json"})
        return data, None

    def _admin_only_path(self, path):
        # Approving/rejecting a confirmation and undo are human/main-key
        # acts: a bound key must never approve its own queued action.
        return (path.startswith("/admin/") or path == "/undo"
                or (path.startswith("/confirmations/")
                    and self.command == "POST"))

    def do_GET(self):
        self._guarded(self._do_GET)

    def _guarded(self, fn):
        try:
            fn()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._discard_request_body()
                self.reply({"ok": False, "error": "internal_error",
                            "detail": f"{type(e).__name__}: {e}"}, 500)
            except Exception:
                pass

    def _do_GET(self):
        # GET bodies have no handler here; drain one if a proxy/client
        # sent it so keep-alive framing stays aligned.
        self._discard_request_body()
        u = urlparse(self.path)
        if u.path == "/mcp":
            reload_config_if_changed()
            if connector_mode() == "off" or (
                    not _mcp_on_main_port()
                    and getattr(self, "_mcp_only", False) is not True):
                self._discard_request_body()
                return self.reply({"ok": False, "error": "not_found"}, 404)
            # Streamable HTTP: no server-initiated SSE stream offered.
            self._discard_request_body()
            return self.reply({"ok": False,
                               "error": "method_not_allowed",
                               "detail": "连接器端点只接受 POST"}, 405)
        if u.path == "/approval":
            reload_config_if_changed()
            if not remote_approval_enabled():
                self._discard_request_body()
                return self.reply({"ok": False, "error": "not_found"}, 404)
            self._discard_request_body()
            body = _approval.PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if not self.authed(admin=self._admin_only_path(u.path)):
            return
        reload_config_if_changed()
        if u.path in ("/selfcheck", "/metrics", "/health",
                      "/confirmations") and not _info_allowed():
            return self.reply({"ok": False,
                               "error": "permission_disabled:read"}, 403)
        if u.path == "/selfcheck" and _ops:
            def _audit_probe():
                chain = audit_chain_status() or {}
                detail = f"audit chain {chain.get('status')}"
                if chain.get("broken_at") is not None:
                    detail += f" broken_at={chain['broken_at']}"
                if chain.get("legacy"):
                    detail += f" legacy={chain['legacy']}"
                return chain.get("status") != "broken", detail
            probes = {"agent": lambda: (True, "self"),
                      "audit_chain": _audit_probe,
                      "flaui_bridge": _flaui_bridge_probe,
                      "apollo": _ops.tcp_probe("127.0.0.1", 47989)}
            report = _ops.SelfCheck(probes).run()
            report["audit_chain"] = audit_chain_status()
            report["device"] = device_info()
            return self.reply(report)
        if u.path == "/metrics" and _metrics:
            return self.reply({"ok": True, "metrics": _metrics.snapshot(),
                               "undo_depth": _undo_stack.depth if _undo_stack else 0,
                               "config_errors": _config_errors})
        if u.path == "/admin/pairing/pending":
            if not pairing_enabled():
                return self.reply({"ok": False, "error": "pairing_disabled"}, 409)
            return self.reply({"ok": True,
                               "pending": _get_pairing_store().pending_claims()})
        if u.path == "/admin/connector":
            mode = connector_mode()
            mcp_port = connector_mcp_port()
            return self.reply({
                "ok": True, "mode": mode,
                "guidance": _connector.guidance(mode, mcp_port),
                "mcp_port": mcp_port,
                "mcp_listener": _mcp_listener_status(),
                "address": f"http://127.0.0.1:{mcp_port}/mcp",
                "message": _connector.connector_message(
                    f"http://127.0.0.1:{mcp_port}/mcp", mode)})
        if u.path == "/admin/budget":
            return self.reply({"ok": True, "budget": budget_status()})
        if u.path == "/admin/keys":
            with _bound_lock:
                store = _get_bound_store()
                keys = [{"name": n, "origin": r.get("origin"),
                         "revoked": r.get("revoked") is True,
                         "enabled": r.get("enabled", True) is True,
                         "permissions": r.get("permissions"),
                         "confirm_required_for":
                             r.get("confirm_required_for"),
                         "allowed_roots": r.get("allowed_roots"),
                         "purpose": r.get("purpose"),
                         # legacy tokens predate device snapshots:
                         # display the current device for them
                         "device": r.get("device") or device_info()}
                        for n, r in sorted(store.data.items())]
            return self.reply({"ok": True,
                               "bound_keys_enabled": bound_keys_enabled(),
                               "pairing_enabled": pairing_enabled(),
                               "device": device_info(),
                               "keys": keys})
        if u.path in ("/replay", "/replay/frame"):
            if not _perm_allowed("read"):
                return self.reply({"ok": False, "error": "permission_disabled:read"}, 403)
            buf = _sync_replay()
            if buf is None or not buf.enabled:
                return self.reply({"ok": False, "error": "replay_disabled",
                                   "enabled": False, "frames": [],
                                   "size_bytes": 0}, 409)
            if u.path == "/replay":
                with _replay_lock:
                    frames, size = buf.metadata(), buf.size_bytes
                return self.reply({"ok": True, "enabled": True,
                                   "max_seconds": buf.max_seconds,
                                   "max_bytes": buf.max_bytes,
                                   "size_bytes": size, "frames": frames})
            q = parse_qs(u.query)
            try:
                seconds_ago = float(q["seconds_ago"][0]) \
                    if q.get("seconds_ago") else None
                index = int((q.get("index") or ["-1"])[0])
                if seconds_ago is not None and not math.isfinite(seconds_ago):
                    raise ValueError
            except (TypeError, ValueError):
                return self.reply({"ok": False, "error": "bad_query"}, 400)
            with _replay_lock:
                if seconds_ago is not None:
                    frame = buf.look_back(seconds_ago)
                else:
                    frame = buf.frame_at(index)
            if frame is None:
                return self.reply({"ok": False, "error": "replay_frame_not_found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(frame)))
            self.end_headers()
            self.wfile.write(frame)
            return
        if u.path == "/device":
            info = device_info()
            return self.reply({"ok": True, "name": info["name"],
                               "id": info["id"], "device": info})
        if u.path == "/agent-tasks":
            if not _perm_allowed("read"):
                return self.reply({"ok": False,
                                   "error": "permission_disabled:read"},
                                  403)
            try:
                tasks = _get_agent_tasks_store().list()
            except _agent_tasks.TaskError as e:
                return self.reply({"ok": False, "error": e.code}, 500)
            counts = {}
            for task in tasks:
                counts[task["status"]] = counts.get(task["status"], 0) + 1
            return self.reply({"ok": True, "beta": True,
                               "tasks": tasks, "counts": counts})
        if u.path == "/health":
            buf = _sync_replay()
            return self.reply({"ok": True, "agent": "muse-pc", "version": "0.9",
                               "device": device_info(),
                               "audit_chain": audit_chain_status(),
                               "bind_host": CFG["bind_host"],
                               "permissions": CFG["permissions"],
                               "allowedRoots": _effective_roots(),
                               "root_warnings": _root_warnings(),
                               "emergency_stop_until": _stop_until[0],
                               "update_policy": CFG["update_policy"],
                               "budget": budget_status() if _safety else None,
                               "replay": {"enabled": bool(buf and buf.enabled),
                                          "frames": len(buf.frames) if buf else 0,
                                          "size_bytes": buf.size_bytes if buf else 0},
                               "bound_keys_enabled": bound_keys_enabled(),
                               "shell_mode": CFG.get("shell_mode"),
                               "approval_mode": approval_mode(),
                               "sandbox_strength": _sandbox.strength(),
                               "connector_mode": connector_mode(),
                               "connector_mcp_port": connector_mcp_port(),
                               "session_grants": _session_grants.status(),
                               "precise_click_enabled": CFG.get("precise_click", {}).get("enabled") is True,
                               "features": ["batch", "allowedRoots", "permission-tiers",
                                            "confirmations", "key-rotation", "screenshot-jpeg", "mjpeg-stream", "gui-forward", "shutdown", "keep-alive", "shell-pool", "launch", "wechatide", "region-delta", "ui-tree", "ui-wait", "macro", "dxgi-capture", "ocr", "clipboard", "file-chunks", "emergency-stop", "mask", "budget-ledger", "replay-buffer", "bound-keys", "precise-click", "pairing", "shell-sandbox", "remote-approval", "file-index", "connector-mcp-http", "audit-hash-chain", "agent-tasks-beta", "device-naming"]})
        if u.path == "/screenshot":
            if not _perm_allowed("read"):
                return self.reply({"ok": False, "error": "permission_disabled:read"}, 403)
            q = parse_qs(u.query)
            try:
                width = min(2560, max(320, int((q.get("width") or ["960"])[0])))
                quality = min(95, max(30, int((q.get("quality") or ["55"])[0])))
            except (TypeError, ValueError):
                return self.reply({"ok": False, "error": "bad_query"}, 400)
            region = None
            if q.get("region"):
                try:
                    x, y, w, h = [int(v) for v in q["region"][0].split(",")]
                    region = (x, y, x + w, y + h)
                except Exception:
                    return self.reply({"ok": False, "error": "bad_region"}, 400)
            try:
                jpg, etag = take_screenshot_jpeg(width, quality, region)
            except Exception as e:
                return self.reply({"ok": False, "error": str(e)}, 500)
            if q.get("mask"):
                from PIL import Image, ImageDraw
                _img = Image.open(io.BytesIO(jpg)); _d = ImageDraw.Draw(_img)
                try:
                    for part in q["mask"][0].split(";"):
                        mx, my, mw, mh = [int(v) for v in part.split(",")]
                        _d.rectangle([mx, my, mx + mw, my + mh], fill=(0, 0, 0))
                except Exception:
                    return self.reply({"ok": False, "error": "bad_mask"}, 400)
                _buf = io.BytesIO(); _img.save(_buf, "JPEG", quality=quality); jpg = _buf.getvalue()
            if ahash_similar(self.headers.get("If-None-Match") or "", etag):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            # replay buffer stores served (post-mask) changed frames only;
            # disabled = no-op. 304 near-duplicates are not stored.
            replay_push(jpg)
            fid = _register_frame(jpg, region=region)
            _audit("screenshot",
                   {"source_name": _source_ctx().get("name")})
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("ETag", etag)
            if fid:
                self.send_header("X-Screenshot-Id", fid)
            self.send_header("Content-Length", str(len(jpg)))
            self.end_headers()
            self.wfile.write(jpg)
            return
        if u.path == "/stream":
            if not _perm_allowed("read"):
                return self.reply({"ok": False, "error": "permission_disabled:read"}, 403)
            q = parse_qs(u.query)
            try:
                width = min(1920, max(320, int((q.get("width") or ["960"])[0])))
                fps = min(5.0, max(0.5, float((q.get("fps") or ["2"])[0])))
                if not math.isfinite(fps):
                    raise ValueError
            except (TypeError, ValueError):
                return self.reply({"ok": False, "error": "bad_query"}, 400)
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                while True:
                    jpg, _ = take_screenshot_jpeg(width, 60)
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n"
                                     b"Content-Length: " + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                    self.wfile.flush()
                    time.sleep(1.0 / fps)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if u.path == "/confirmations":
            ctx = _auth_ctx.get()
            if ctx and ctx.get("kind") == "bound":
                items = _list_pending(source_name=ctx.get("name"),
                                      include_id=False)
            else:
                items = _list_pending(include_id=True)
            return self.reply({"ok": True, "pending": items})
        if u.path == "/files/search":
            if not _perm_allowed("read"):
                return self.reply({"ok": False,
                                   "error": "permission_disabled:read"},
                                  403)
            q = parse_qs(u.query)
            idx = file_index()
            if idx.last_refresh is None:
                idx.refresh(_roots(),
                            protected_dirs=_protected_dirs())
            return self.reply({"ok": True,
                               "results": idx.search(
                                   (q.get("q") or [""])[0],
                                   (q.get("limit") or [50])[0]
                                   if str((q.get("limit") or [50])[0]
                                          ).isdigit() else 50,
                                   roots=_effective_roots(),
                                   protected=_protected_paths()
                                   + _protected_dirs()),
                               "indexed": idx.count()})
        if u.path in ("/files/list", "/files/read"):
            q = parse_qs(u.query)
            action = {"type": "list" if u.path.endswith("list") else "read",
                      "path": (q.get("path") or [""])[0]}
            blocked = authorize(action, self.headers)
            if blocked:
                return self.reply(blocked[1], blocked[0])
            return self.reply(execute(action))
        return self.reply({"ok": False, "error": "not_found"}, 404)


    def _connector_mcp(self):
        """Streamable HTTP MCP for the official custom connector.

        Auth: Bearer connector token only (purpose-isolated bound key,
        hash on disk). The main key and pairing credentials are refused
        here. Mode off -> 404 so a disabled entrance is invisible.
        Audit records method/tool names and counts only, never content.
        """
        reload_config_if_changed()
        mode = connector_mode()
        if mode == "off":
            self._discard_request_body()
            return self.reply({"ok": False, "error": "not_found"}, 404)
        if _mcp_server[0] is None and _mcp_listener_error[0] is None:
            _ensure_mcp_listener()  # self-heal after config-file toggle
        # Verify FIRST, then limit per-token + global. Source IP is
        # never a limiter key: behind Serve/Funnel all sources are
        # 127.0.0.1, so IP lockout would lock out the legitimate
        # connector too (audit P0-6). Invalid tokens burn
        # per-presented-hash + global-unauth buckets only.
        limiter = _get_connector_limiter()
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        verified = None
        if token and bound_keys_enabled():
            with _bound_lock:
                verified = _get_bound_store().verify_value(
                    token, purpose="connector")
        if verified is None:
            presented = hashlib.sha256(
                token.encode()).hexdigest()[:16] if token else "none"
            limited = limiter.auth_failure_limited(presented)
            limiter.record_failure(presented)
            _audit("connector_auth_failure", {"mode": mode})
            self._discard_request_body()
            if limited:
                return self.reply(
                    {"ok": False, "error": "rate_limited",
                     "detail": "无效令牌尝试太频繁，请稍后再试"}, 429)
            return self.reply({"ok": False, "error": "unauthorized",
                               "detail": "连接器令牌不对或已撤销；"
                                         "请在控制中心重新生成令牌，"
                                         "经安全录入卡片填写"}, 401)
        name, rec = verified
        if not limiter.allow_token(name):
            self._discard_request_body()
            return self.reply({"ok": False, "error": "rate_limited",
                               "detail": "请求太频繁（per-token/全局"
                                         "限流），请稍后再试"}, 429)
        _auth_ctx.set({"kind": "bound", "name": name,
                       "permissions": rec.get("permissions"),
                       "confirm_required_for":
                           rec.get("confirm_required_for"),
                       "allowed_roots": rec.get("allowed_roots"),
                       "purpose": rec.get("purpose")})
        d, body_err = self.body_json()
        if body_err:
            return self.reply(body_err[1], body_err[0])
        method = d.get("method", "")
        mid = d.get("id")
        if _privacy_log:
            _audit("connector_rpc",
                                {"method": str(method)[:64],
                                 "mode": mode})
        if mid is None:  # notification, e.g. notifications/initialized
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        params = d.get("params") if isinstance(d.get("params"), dict) else {}
        headers = {}
        if method == "initialize":
            sid = _connector_sessions.create(name)
            headers["Mcp-Session-Id"] = sid
            result = {
                "protocolVersion": params.get("protocolVersion")
                or _connector.PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "muse-pc-agent", "version": "0.9"},
                "instructions": ("Local PC control with safety governance: "
                                 "whitelist roots, permission tiers, "
                                 "per-action human confirmation. "
                                 "pending_confirmation means NOT "
                                 "executed yet."),
            }
        else:
            sid = self.headers.get("Mcp-Session-Id")
            if sid and not _connector_sessions.valid(sid, name):
                return self.reply(
                    {"jsonrpc": "2.0", "id": mid,
                     "error": {"code": -32000,
                               "message": "session expired; "
                                          "re-initialize"}}, 404)
            if method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [
                    {"name": n, "description": desc, "inputSchema": schema}
                    for n, _m, _p, _mode, desc, schema in _MCP_TOOLS]}
            elif method == "tools/call":
                tool = str(params.get("name") or "")
                if _privacy_log:
                    _audit("connector_tool",
                                        {"tool": tool[:64]})
                result = _connector_tool_result(
                    tool, params.get("arguments"))
            else:
                return self.reply(
                    {"jsonrpc": "2.0", "id": mid,
                     "error": {"code": -32601,
                               "message": f"method not found: {method}"}},
                    200, headers=headers)
        return self.reply({"jsonrpc": "2.0", "id": mid, "result": result},
                          200, headers=headers)

    def _agent_task_public(self, path):
        """Claim/result carry their own credentials, so they bypass
        the generic key auth: claim needs the admin (main) key OR
        loopback + the one-time claim code issued at creation;
        result needs the claim secret issued at claim. Audit
        records event type + status only, never title/detail/
        summary content. Beta: no DAG/worktree/orchestration."""
        reload_config_if_changed()
        parts = path.strip("/").split("/")
        task_id, action = parts[1], parts[2]
        d, body_err = self.body_json()
        if body_err:
            return self.reply(body_err[1], body_err[0])
        store = _get_agent_tasks_store()
        try:
            if action == "claim":
                admin = is_main_key(self.headers.get("X-Key"))
                loopback = self.client_address[0] in (
                    "127.0.0.1", "::1")
                if not admin and not loopback:
                    return self.reply(
                        {"ok": False, "error": "unauthorized",
                         "detail": "认领需本机 admin 密钥，或在本机"
                                   "用创建时发放的认领码"}, 401)
                if not admin and not d.get("claim_code"):
                    return self.reply({"ok": False,
                                       "error": "unauthorized"}, 401)
                task, secret = store.claim(
                    task_id, d.get("agent_name"),
                    claim_code=d.get("claim_code"), admin=admin)
                _audit("agent_task_claimed",
                       {"status": task["status"], "count": 1})
                return self.reply(
                    {"ok": True, "beta": True, "task": task,
                     "claim_secret": secret,
                     "detail": "claim_secret 只显示这一次，提交"
                               "结果时带上；结果还需用户确认"})
            task = store.result(task_id, d.get("claim_secret"),
                                d.get("summary"))
            _audit("agent_task_result",
                   {"status": task["status"], "count": 1})
            return self.reply({"ok": True, "beta": True, "task": task,
                               "detail": "已提交，等待用户确认"})
        except _agent_tasks.TaskError as e:
            code = {"task_not_found": 404,
                    "invalid_transition": 409,
                    "bad_claim_code": 401,
                    "bad_claim_secret": 401}.get(e.code, 400)
            return self.reply({"ok": False, "error": e.code}, code)

    def _pairing_public(self, path):
        """Unauthenticated pairing claim/status. The code alone grants
        nothing: claim only queues a local-approval request, status
        requires the claim secret, credential is minted at delivery
        after local approval and handed out exactly once. Rate-limited
        per origin; logs carry status/counts only, never code/secret."""
        reload_config_if_changed()
        if not pairing_enabled():
            self._discard_request_body()
            return self.reply({"ok": False, "error": "pairing_disabled"}, 409)
        if not _pairing_rate_ok(self.client_address[0]):
            self._discard_request_body()
            return self.reply({"ok": False,
                               "error": "pairing_rate_limited"}, 429)
        d, body_err = self.body_json()
        if body_err:
            return self.reply(body_err[1], body_err[0])
        store = _get_pairing_store()
        if path == "/pairing/claim":
            try:
                claim_id, secret = store.claim(
                    d.get("code"), d.get("client_name"),
                    self.client_address[0])
            except _pairing.PairingError as e:
                _audit("pairing_claim_rejected", {"code": e.code})
                _log.info("pairing claim rejected code=%s", e.code)
                status = 423 if e.code == "pairing_code_locked" else 401
                return self.reply({"ok": False, "error": e.code}, status)
            _log.info("pairing claim pending origin=%s",
                      self.client_address[0])
            return self.reply({"ok": True, "status": "pending_local_approval",
                               "claim_id": claim_id, "claim_secret": secret,
                               "detail": "已提交，请让用户在电脑的控制中心"
                                         "点同意；同意前不会发放任何凭证"})
        # /pairing/status
        try:
            status = store.poll(d.get("claim_id"), d.get("claim_secret"))
        except _pairing.PairingError as e:
            return self.reply({"ok": False, "error": e.code}, 401)
        if status != "approved":
            return self.reply({"ok": status == "pending",
                               "status": status})
        # Approved locally: mint the bound credential now, deliver once.
        rec = store.claim_record(d.get("claim_id")) or {}
        err = _ensure_bound_keys_enabled()
        if err:
            return self.reply({"ok": False, "error": err}, 500)
        base = "".join(ch if ch.isalnum() or ch in "-_" else "-"
                       for ch in str(rec.get("client_name") or "Muse"))[:32]
        name = f"pairing-{base or 'Muse'}-{secrets.token_hex(3)}"
        with _bound_lock:
            issued = _get_bound_store().issue(
                name, rec.get("origin") or self.client_address[0],
                permissions=dict(PAIRING_PERMISSIONS),
                confirm_required_for=list(PAIRING_CONFIRM_FOR),
                device=device_info())
        if not store.mark_delivered(d.get("claim_id"), name):
            with _bound_lock:
                _get_bound_store().revoke(name)
            return self.reply({"ok": False,
                               "error": "pairing_already_delivered"}, 409)
        _audit("pairing_credential_issued", {"name": name})
        _log.info("pairing credential delivered name=%s", name)
        return self.reply({"ok": True, "status": "approved",
                           "credential": {"name": name, "key": issued,
                                          "permissions": PAIRING_PERMISSIONS,
                                          "confirm_required_for":
                                              PAIRING_CONFIRM_FOR},
                           "detail": "凭证已发放：保存到本地安全位置，"
                                     "调用时带 X-Key 与 X-Key-Name 头；"
                                     "默认只读，其余动作逐次确认"})

    def _approval_public(self, path):
        """Phone approval: bind code -> session -> decide. Separate
        credential class; agent keys cannot use or mint these."""
        reload_config_if_changed()
        _auth_ctx.set(None)  # approval session is not an agent key
        if not remote_approval_enabled():
            self._discard_request_body()
            return self.reply({"ok": False, "error": "not_found"}, 404)
        d, body_err = self.body_json()
        if body_err:
            return self.reply(body_err[1], body_err[0])
        if path == "/approval/bind":
            token = _approval_store.bind(d.get("code"))
            if not token:
                _audit("approval_bind_failure", {})
                return self.reply({"ok": False,
                                   "error": "bind_failed",
                                   "detail": "绑定码不对或已过期，"
                                             "请在电脑上重新生成"}, 401)
            if _privacy_log:
                _audit("approval_bind", {})
            return self.reply({"ok": True, "session": token,
                               "expires_in": _approval.SESSION_TTL})
        if not _approval_store.valid_session(
                self.headers.get("X-Approval-Session")):
            return self.reply({"ok": False, "error": "session_expired",
                               "detail": "审批会话已过期，请重新绑定"}, 401)
        if path == "/approval/pending":
            # Full id + server summary: the session holder is the
            # human approver and must see what they are approving.
            return self.reply({"ok": True,
                               "pending": _list_pending(include_id=True)})
        if not isinstance(d.get("approve"), bool):
            # "false" is truthy: a type-confused approve must neither
            # approve nor consume the pending confirmation.
            return self.reply({"ok": False, "error": "bad_approve",
                               "detail": "approve 必须是布尔 true/false"},
                              400)
        item = pop_confirmation(str(d.get("id") or ""))
        if item is None:
            return self.reply({"ok": False,
                               "error": "confirmation_not_found_or_expired"},
                              404)
        minutes = d.get("session_minutes")
        if minutes is not None and (isinstance(minutes, bool)
                                    or not isinstance(
                                        minutes, (int, float))):
            return self.reply({"ok": False,
                               "error": "bad_session_minutes"}, 400)
        status, payload = _decide_confirmation(
            item, d["approve"], session_minutes=minutes,
            via="remote_approval")
        return self.reply(payload, status)

    def do_POST(self):
        self._guarded(self._do_POST)

    def _do_POST(self):
        u = urlparse(self.path)
        if u.path in ("/pairing/claim", "/pairing/status"):
            return self._pairing_public(u.path)
        if u.path in ("/approval/bind", "/approval/pending",
                      "/approval/decide"):
            return self._approval_public(u.path)
        _parts = u.path.strip("/").split("/")
        if len(_parts) == 3 and _parts[0] == "agent-tasks" \
                and _parts[2] in ("claim", "result"):
            return self._agent_task_public(u.path)
        if u.path == "/mcp":
            reload_config_if_changed()
            if not _mcp_on_main_port() and \
                    getattr(self, "_mcp_only", False) is not True:
                self._discard_request_body()
                return self.reply({"ok": False, "error": "not_found"},
                                  404)
            return self._connector_mcp()
        if not self.authed(admin=self._admin_only_path(u.path)):
            return
        reload_config_if_changed()
        d, body_err = self.body_json()
        if body_err:
            return self.reply(body_err[1], body_err[0])
        if u.path == "/agent-tasks":
            # Beta claim box: create needs existing auth + write tier
            if not _perm_allowed("write"):
                return self.reply({"ok": False,
                                   "error": "permission_disabled:write"},
                                  403)
            try:
                task, claim_code = _get_agent_tasks_store().create(
                    d.get("title"), d.get("detail"), _source_ctx())
            except _agent_tasks.TaskError as e:
                code = 409 if e.code == "task_queue_full" else 400
                return self.reply({"ok": False, "error": e.code}, code)
            _audit("agent_task_created",
                   {"status": task["status"], "count": 1})
            return self.reply(
                {"ok": True, "beta": True, "task": task,
                 "claim_code": claim_code,
                 "detail": "Beta 待领箱：claim_code 只显示这一次，"
                           "本机 agent 凭它认领（或用 admin 密钥"
                           "认领）；无 DAG/worktree/远程编排"})
        if u.path.startswith("/admin/agent-tasks/"):
            parts = u.path.strip("/").split("/")
            if len(parts) == 4 and parts[3] in ("confirm", "reject"):
                store = _get_agent_tasks_store()
                try:
                    task = store.get(parts[2])
                except _agent_tasks.TaskError as e:
                    return self.reply({"ok": False, "error": e.code},
                                      404)
                if not _task_decide_allowed(task, _source_ctx()):
                    _audit("agent_task_decide_blocked",
                           {"status": task["status"], "count": 1})
                    return self.reply(
                        {"ok": False,
                         "error": "creator_cannot_confirm"}, 403)
                try:
                    task = store.decide(parts[2],
                                        parts[3] == "confirm")
                except _agent_tasks.TaskError as e:
                    return self.reply({"ok": False, "error": e.code},
                                      409)
                _audit("agent_task_decided",
                       {"status": task["status"], "count": 1})
                return self.reply({"ok": True, "beta": True,
                                   "task": task})
            return self.reply({"ok": False, "error": "not_found"}, 404)
        if u.path == "/admin/device":
            name = _device.validate_device_name(d.get("name"))
            if name is None:
                return self.reply({"ok": False,
                                   "error": "bad_device_name"}, 400)
            info = device_info()  # ensure a persisted id exists
            err = _persist_device({"device_name": name})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            _audit("device_rename", {"count": 1})
            info = device_info()
            return self.reply({"ok": True, "name": info["name"],
                               "id": info["id"], "device": info})
        if u.path == "/admin/stop":
            # 9/18: floatball stop button / remote stop, code-level flag
            secs = d.get("seconds", 60)
            if isinstance(secs, bool) or not isinstance(secs, (int, float)) \
                    or not math.isfinite(secs) or secs < 0:
                return self.reply({"ok": False, "error": "bad_seconds"}, 400)
            _stop_until[0] = time.time() + min(3600.0, float(secs))
            if _stop_hotkey:
                _stop_hotkey.stop_until = _stop_until[0]
            return self.reply({"ok": True, "stopped_until": _stop_until[0]})
        if u.path == "/admin/resume":
            _stop_until[0] = 0.0
            if _stop_hotkey:
                _stop_hotkey.stop_until = 0.0
            return self.reply({"ok": True, "resumed": True})
        if u.path == "/undo":
            status, payload = governed_undo(self.headers)
            return self.reply(payload, status)
        if u.path == "/admin/shutdown":
            self.reply({"ok": True, "status": "shutting_down"})
            threading.Timer(0.3, lambda: os._exit(0)).start()
            return
        if u.path == "/admin/verify-pin":
            return self.reply({"ok": bool(CFG.get("pin_sha256")) and pin_ok(self.headers.get("X-Pin"))})
        if u.path == "/admin/permissions":
            perms = d.get("permissions", {})
            if not isinstance(perms, dict):
                return self.reply({"ok": False, "error": "bad_permissions"}, 400)
            new_perms = dict(CFG["permissions"])
            for k in ("read", "write", "shell", "gui", "unsafe"):
                if k in perms:
                    if not isinstance(perms[k], bool):
                        return self.reply(
                            {"ok": False, "error": "bad_permissions",
                             "detail": f"{k} 必须是布尔 true/false"}, 400)
                    new_perms[k] = perms[k]
            # persist first, then go live: a failed write must not leave
            # a permission enabled in memory but absent on disk
            err = _persist_config({"permissions": new_perms})
            if err:
                return self.reply({"ok": False, "error": "config_write_failed",
                                   "detail": err}, 500)
            _audit("permission_change",
                   {"permissions": dict(CFG["permissions"])})
            return self.reply({"ok": True, "permissions": CFG["permissions"]})
        if u.path == "/admin/allowed-roots":
            roots = d.get("roots")
            if not isinstance(roots, list) or not roots:
                return self.reply({"ok": False, "error": "bad_roots",
                                   "detail": "roots 必须是非空路径数组"},
                                  400)
            for r in roots:
                err = validate_new_root(r)
                if err:
                    return self.reply(
                        {"ok": False, "error": "root_overlaps_protected",
                         "detail": err}, 400)
            err = _persist_config({"allowedRoots": list(roots)})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            _audit("allowed_roots_change", {"count": len(roots)})
            return self.reply({"ok": True, "allowedRoots": _roots(),
                               "root_warnings": _root_warnings()})
        if u.path == "/admin/approval/session":
            grant = _session_grants.grant(
                str(d.get("source") or "main"),
                d.get("categories") or ["write", "gui"],
                d.get("minutes", 15))
            if not grant:
                return self.reply(
                    {"ok": False, "error": "bad_session_grant",
                     "detail": "仅 write/gui 低风险、1-60 分钟"}, 400)
            _audit("session_grant_created",
                   {"source_name": grant["source"],
                    "minutes": grant["minutes"], "via": "admin"})
            return self.reply({"ok": True, "session_grant": grant})
        if u.path == "/admin/approval/session/revoke":
            n = _session_grants.revoke(
                str(d["source"]) if d.get("source") else None)
            _audit("session_grant_revoked", {"count": n})
            return self.reply({"ok": True, "revoked": n,
                               "session_grants": _session_grants.status()})
        if u.path == "/admin/approval-mode":
            mode = d.get("mode")
            if mode not in APPROVAL_MODES:
                return self.reply({"ok": False, "error": "bad_approval_mode",
                                   "detail": "mode 只能是 per_action、session 或 allow_all"},
                                  400)
            err = _persist_config({"approval_mode": mode})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            if mode != "session":
                _session_approval_until[0] = 0.0
            _audit("approval_mode_change", {"mode": mode})
            _log.info("approval_mode -> %s", mode)
            return self.reply({"ok": True, "approval_mode": approval_mode()})
        if u.path == "/admin/shell-mode":
            mode = d.get("mode")
            if mode not in _sandbox.SHELL_MODES:
                return self.reply({"ok": False, "error": "bad_shell_mode",
                                   "detail": "mode 只能是 sandbox 或 direct"},
                                  400)
            err = _persist_config({"shell_mode": mode})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            if _privacy_log:
                _audit("shell_mode_change", {"mode": mode})
            _log.info("shell_mode -> %s", mode)
            return self.reply({"ok": True, "shell_mode": CFG["shell_mode"]})
        if u.path == "/admin/connector/mode":
            mode = d.get("mode")
            if mode not in _connector.MODES:
                return self.reply({"ok": False, "error": "bad_connector_mode",
                                   "detail": "mode 只能是 off、lan 或 public"},
                                  400)
            if mode == "public" and d.get("confirm_public") is not True:
                return self.reply(
                    {"ok": False, "error": "public_confirm_required",
                     "detail": "公网模式会把连接器入口暴露到公网，"
                               "靠令牌鉴权、限流与逐次确认兜底。"
                               "确认了解风险后再开启。"}, 409)
            err = _persist_config({"connector": {"mode": mode}})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            if mode == "off":
                _connector_sessions.clear()
            listener = _ensure_mcp_listener()
            _audit("connector_mode_change", {"mode": mode})
            _log.info("connector mode -> %s", mode)
            mcp_port = connector_mcp_port()
            return self.reply({
                "ok": True, "mode": mode,
                "guidance": _connector.guidance(mode, mcp_port),
                "mcp_port": mcp_port, "mcp_listener": listener,
                "address": f"http://127.0.0.1:{mcp_port}/mcp"})
        if u.path == "/admin/connector/token":
            err = _ensure_bound_keys_enabled()
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            token_roots, root_err = _validate_token_roots(
                d.get("allowed_roots"))
            if root_err:
                return self.reply({"ok": False, "error": root_err}, 400)
            name = "connector-" + secrets.token_hex(3)
            with _bound_lock:
                issued = _get_bound_store().issue(
                    name, "connector",
                    permissions=dict(PAIRING_PERMISSIONS),
                    confirm_required_for=list(PAIRING_CONFIRM_FOR),
                    purpose="connector", allowed_roots=token_roots,
                    device=device_info())
            if _privacy_log:
                _audit("connector_token_issue",
                                    {"name": name})
            return self.reply(
                {"ok": True, "name": name, "token": issued,
                 "allowed_roots": token_roots,
                 "address": f"http://127.0.0.1:{connector_mcp_port()}/mcp",
                 "detail": "令牌只显示这一次：经 Muse 安全录入卡片填写，"
                           "不要发到聊天里；默认只读，其余动作逐次确认，"
                           "可在权限页撤销"})
        if u.path == "/admin/remote-approval":
            if not isinstance(d.get("enabled"), bool):
                return self.reply({"ok": False, "error": "bad_enabled",
                                   "detail": "enabled 必须是布尔"}, 400)
            enabled = d["enabled"]
            err = _persist_config({"remote_approval":
                                   {"enabled": enabled}})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            if not enabled:
                _approval_store.revoke_all()
            if _privacy_log:
                _audit("remote_approval_toggle",
                                    {"enabled": enabled})
            return self.reply({"ok": True, "enabled": enabled,
                               "address": f"http://{CFG['bind_host']}:"
                                          f"{CFG['port']}/approval"})
        if u.path == "/admin/approval/code":
            if not remote_approval_enabled():
                return self.reply({"ok": False,
                                   "error": "remote_approval_disabled",
                                   "detail": "先在设置页开启远程审批"},
                                  409)
            code, expires = _approval_store.create_code()
            return self.reply({"ok": True, "code": code,
                               "expires_at": expires,
                               "address": f"http://{CFG['bind_host']}:"
                                          f"{CFG['port']}/approval",
                               "detail": "手机浏览器打开地址，输入绑定码；"
                                         "10 分钟有效、只能用一次"})
        if u.path == "/admin/index/rebuild":
            return self.reply({"ok": True, **file_index().refresh(
                _roots(), protected_dirs=_protected_dirs())})
        if u.path == "/admin/update/check":
            if CFG.get("update_policy") == "disabled":
                return self.reply({"ok": False, "status": "disabled",
                                   "detail": "更新检查已在配置中关闭。"})
            return self.reply(_update.check_update(
                CFG.get("update_repo") or d.get("repo")))
        if u.path == "/admin/rotate-key":
            # rotating requires current key (already checked); no PIN
            new_key = rotate_key()
            _audit("key_rotate", {"source_name": "main"})
            return self.reply({"ok": True, "new_key": new_key})
        if u.path == "/admin/pairing/code":
            if not pairing_enabled():
                return self.reply({"ok": False, "error": "pairing_disabled"}, 409)
            err = _ensure_bound_keys_enabled()
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            pcfg = CFG.get("pairing", {})
            ttl = min(3600, max(60, int(_cfg_float(
                pcfg.get("code_ttl_seconds"), 600) or 600)))
            max_att = min(20, max(1, int(_cfg_float(
                pcfg.get("max_attempts"), 5) or 5)))
            code, expires = _get_pairing_store().create_code(ttl, max_att)
            _log.info("pairing code created ttl=%s", ttl)
            return self.reply({"ok": True, "code": code, "expires_at": expires,
                               "ttl_seconds": ttl,
                               "address": f"http://{CFG['bind_host']}:{CFG['port']}",
                               "detail": "把地址和配对码告诉你的 Muse；"
                                         "10 分钟有效、只能用一次，"
                                         "Muse 提交后还需你本机点同意"})
        if u.path in ("/admin/pairing/approve", "/admin/pairing/reject"):
            if not pairing_enabled():
                return self.reply({"ok": False, "error": "pairing_disabled"}, 409)
            rec = _get_pairing_store().decide(
                str(d.get("claim_id") or ""),
                approve=u.path.endswith("approve"))
            if rec is None:
                return self.reply({"ok": False,
                                   "error": "pairing_claim_not_pending"}, 404)
            _audit("pairing_decide", {"status": rec["status"]})
            _log.info("pairing claim %s client=%s", rec["status"],
                      rec.get("client_name"))
            return self.reply({"ok": True, "status": rec["status"],
                               "client_name": rec.get("client_name")})
        if u.path == "/admin/budget":
            # configure caps/prices; 0 = unlimited (the default)
            upd = {}
            for k in ("daily_cap", "total_cap"):
                if k in d:
                    v = d[k]
                    if isinstance(v, bool) or not isinstance(v, (int, float)) \
                            or not math.isfinite(v) or v < 0:
                        return self.reply({"ok": False, "error": f"bad_{k}"}, 400)
                    upd[k] = float(v)
            if "prices" in d:
                if not isinstance(d["prices"], dict):
                    return self.reply({"ok": False, "error": "bad_prices"}, 400)
                prices = {}
                for k, v in d["prices"].items():
                    if isinstance(v, bool) or not isinstance(v, (int, float)) \
                            or not math.isfinite(v) or v < 0:
                        return self.reply({"ok": False, "error": "bad_prices"}, 400)
                    prices[str(k)] = float(v)
                upd["prices"] = prices
            err = _persist_config({"budget": upd})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            return self.reply({"ok": True, "budget": budget_status()})
        if u.path == "/budget/charge":
            # charge an external API call: check first, record only if it
            # fits; over cap -> 402 and nothing is recorded. Call this
            # before the external call to block it, or after with actuals.
            action = {"cost": d["cost"]} if "cost" in d else \
                {"cost": {"model": d.get("model", "direct"),
                          "tokens": d.get("tokens", 0)}}
            cost, model, tokens = _action_cost(action)
            if cost is None:
                return self.reply({"ok": False, "error": "bad_cost"}, 400)
            with _budget_lock:
                ledger = _budget_ledger()
                verdict = ledger.check_cost(cost)
                if not verdict["ok"]:
                    return self.reply({"ok": False, **verdict}, 402)
                ledger.record_cost(cost, model, tokens)
            return self.reply({"ok": True, "charged": cost, "model": model,
                               "tokens": tokens, "budget": budget_status()})
        if u.path == "/admin/replay":
            upd = {}
            if "enabled" in d:
                if not isinstance(d["enabled"], bool):
                    return self.reply({"ok": False,
                                       "error": "bad_enabled"}, 400)
                upd["enabled"] = d["enabled"]
            for k in ("max_seconds", "max_bytes"):
                if k in d and (isinstance(d[k], bool)
                               or not isinstance(d[k], (int, float))
                               or not math.isfinite(d[k])):
                    return self.reply({"ok": False, "error": f"bad_{k}"}, 400)
            if "max_seconds" in d:
                upd["max_seconds"] = max(1.0, float(d["max_seconds"]))
            if "max_bytes" in d:
                upd["max_bytes"] = max(1024, int(d["max_bytes"]))
            err = _persist_config({"replay": upd})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            buf = _sync_replay()  # disabling purges stored frames now
            return self.reply({"ok": True, "replay": {
                "enabled": bool(buf and buf.enabled),
                "max_seconds": buf.max_seconds if buf else None,
                "max_bytes": buf.max_bytes if buf else None,
                "frames": len(buf.frames) if buf else 0,
                "size_bytes": buf.size_bytes if buf else 0}})
        if u.path == "/admin/bound-keys":
            if not isinstance(d.get("enabled"), bool):
                return self.reply({"ok": False, "error": "bad_enabled",
                                   "detail": "enabled 必须是布尔"}, 400)
            err = _persist_config({"bound_keys": {"enabled": d["enabled"]}})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            return self.reply({"ok": True,
                               "bound_keys_enabled": bound_keys_enabled()})
        if u.path == "/admin/keys":
            if not bound_keys_enabled():
                return self.reply({"ok": False, "error": "bound_keys_disabled"}, 409)
            name = str(d.get("name") or "").strip()
            if not name or len(name) > 64:
                return self.reply({"ok": False, "error": "name_required"}, 400)
            # origin defaults to the caller's source address
            origin = str(d.get("origin") or self.client_address[0])[:128]
            supplied = d.get("key") or None
            if supplied and not isinstance(supplied, str):
                return self.reply({"ok": False, "error": "key_too_short"}, 400)
            if supplied and len(supplied) < 16:
                return self.reply({"ok": False, "error": "key_too_short"}, 400)
            if supplied and hmac.compare_digest(supplied, KEY):
                # revoking that bound key would tombstone the main key
                # itself and lock the admin out for good
                return self.reply({"ok": False,
                                   "error": "key_equals_main_key"}, 400)
            token_roots, root_err = _validate_token_roots(
                d.get("allowed_roots"))
            if root_err:
                return self.reply({"ok": False, "error": root_err}, 400)
            with _bound_lock:
                try:
                    issued = _get_bound_store().issue(
                        name, origin, supplied,
                        permissions=d.get("permissions")
                        if isinstance(d.get("permissions"), dict) else None,
                        confirm_required_for=d.get("confirm_required_for")
                        if isinstance(d.get("confirm_required_for"), list)
                        else None,
                        allowed_roots=token_roots,
                        device=device_info())
                except ValueError as e:
                    return self.reply({"ok": False, "error": str(e)}, 409)
            _audit("key_issue", {"name": name})
            return self.reply({"ok": True, "name": name, "origin": origin,
                               "allowed_roots": token_roots,
                               "device": device_info(),
                               "key": issued})
        if u.path in ("/admin/keys/update", "/admin/keys/rotate"):
            if not bound_keys_enabled():
                return self.reply({"ok": False,
                                   "error": "bound_keys_disabled"}, 409)
            name = str(d.get("name") or "").strip()
            if not name:
                return self.reply({"ok": False, "error": "name_required"},
                                  400)
            with _bound_lock:
                try:
                    if u.path.endswith("rotate"):
                        issued = _get_bound_store().rotate(name)
                        if _privacy_log:
                            _audit("key_rotate",
                                                {"name": name})
                        return self.reply({"ok": True, "name": name,
                                           "key": issued,
                                           "detail": "新令牌只显示这一次，"
                                                     "旧令牌已失效"})
                    upd_roots = "__keep__"
                    if "allowed_roots" in d:
                        upd_roots, root_err = _validate_token_roots(
                            d.get("allowed_roots"))
                        if root_err:
                            return self.reply(
                                {"ok": False, "error": root_err}, 400)
                    rec = _get_bound_store().update(
                        name, enabled=d.get("enabled"),
                        permissions=d.get("permissions")
                        if isinstance(d.get("permissions"), dict) else None,
                        confirm_required_for=d.get("confirm_required_for")
                        if isinstance(d.get("confirm_required_for"), list)
                        else None,
                        allowed_roots=upd_roots)
                except ValueError as e:
                    return self.reply({"ok": False, "error": str(e)}, 409)
            if _privacy_log:
                _audit("key_update", {"name": name})
            return self.reply({"ok": True, "name": name,
                               "enabled": rec.get("enabled", True) is True,
                               "permissions": rec.get("permissions"),
                               "allowed_roots": rec.get("allowed_roots")})
        if u.path == "/admin/keys/revoke":
            name = str(d.get("name") or "").strip()
            if not name:
                return self.reply({"ok": False, "error": "name_required"}, 400)
            with _bound_lock:
                _get_bound_store().revoke(name)
            _session_grants.revoke(name)
            _audit("key_revoke", {"name": name})
            return self.reply({"ok": True, "name": name, "revoked": True})
        if u.path == "/admin/precise-click":
            upd = {}
            if "enabled" in d:
                if not isinstance(d["enabled"], bool):
                    return self.reply({"ok": False,
                                       "error": "bad_enabled"}, 400)
                upd["enabled"] = d["enabled"]
            for k in ("zoom", "crop_w", "crop_h", "max_move_px", "max_drift"):
                if k in d and (isinstance(d[k], bool)
                               or not isinstance(d[k], (int, float))
                               or not math.isfinite(d[k])):
                    return self.reply({"ok": False, "error": f"bad_{k}"}, 400)
            for k in ("zoom", "crop_w", "crop_h", "max_move_px"):
                if k in d:
                    upd[k] = max(1, int(d[k]))
            if "max_drift" in d:
                upd["max_drift"] = min(1.0, max(0.0, float(d["max_drift"])))
            err = _persist_config({"precise_click": upd})
            if err:
                return self.reply({"ok": False, "error": err}, 500)
            return self.reply({"ok": True,
                               "precise_click": CFG["precise_click"]})
        if u.path.startswith("/confirmations/"):
            parts = u.path.strip("/").split("/")
            if len(parts) == 3 and parts[2] in ("approve", "reject"):
                item = pop_confirmation(parts[1])
                if item is None:
                    return self.reply({"ok": False, "error": "confirmation_not_found_or_expired"}, 404)
                minutes = d.get("session_minutes")
                if minutes is not None and (
                        isinstance(minutes, bool)
                        or not isinstance(minutes, (int, float))):
                    return self.reply(
                        {"ok": False, "error": "bad_session_minutes"}, 400)
                status, payload = _decide_confirmation(
                    item, parts[2] == "approve",
                    session_minutes=minutes, via="local")
                return self.reply(payload, status)
            return self.reply({"ok": False, "error": "not_found"}, 404)
        if u.path == "/batch":
            actions = d.get("actions", [])
            if not isinstance(actions, list):
                return self.reply({"ok": False, "error": "bad_actions"}, 400)
            if len(actions) > MAX_BATCH_ACTIONS:
                return self.reply({"ok": False, "error": "batch_too_large",
                                   "max_actions": MAX_BATCH_ACTIONS}, 400)
            results = []
            for a in actions:
                blocked = authorize(a, self.headers)
                if blocked:
                    results.append(_with_detail(
                        {"status_code": blocked[0], **blocked[1]}))
                else:
                    results.append(_with_detail(execute(a)))
            return self.reply({"ok": True, "results": results})
        single = {"/exec": "exec", "/files/write": "write", "/gui/action": "gui", "/launch": "launch", "/wechatide": "wechatide", "/ui/tree": "ui_tree", "/ui/click": "ui_click", "/ui/wait": "ui_wait", "/ui/windows": "ui_windows", "/ui/minimize": "ui_minimize", "/macro": "macro", "/ocr": "ocr", "/clipboard/get": "clipboard_get", "/clipboard/set": "clipboard_set", "/files/upload_chunk": "upload_chunk", "/files/download_chunk": "download_chunk"}
        if u.path in single:
            action = dict(d); action["type"] = single[u.path]
            blocked = authorize(action, self.headers)
            if blocked:
                return self.reply(blocked[1], blocked[0])
            return self.reply(execute(action))
        return self.reply({"ok": False, "error": "not_found"}, 404)

class McpOnlyHandler(H):
    """Handler for the independent connector port: /mcp only.
    Every other path 404s without auth, so forwarding this port
    (Serve/Funnel --set-path=/mcp) cannot expose /admin, /pairing,
    /approval or /exec."""
    _mcp_only = True

    def do_GET(self):
        if urlparse(self.path).path != "/mcp":
            self._discard_request_body()
            return self.reply({"ok": False, "error": "not_found"}, 404)
        return super().do_GET()

    def do_POST(self):
        if urlparse(self.path).path != "/mcp":
            self._discard_request_body()
            return self.reply({"ok": False, "error": "not_found"}, 404)
        return super().do_POST()


def main():
    host = CFG["bind_host"]
    if host in ("0.0.0.0", "::", "") and not CFG["allow_public_bind"]:
        raise SystemExit("refusing public bind: set bind_host to 127.0.0.1 or the "
                         "Tailscale interface IP (allow_public_bind stays off)")
    os.makedirs(_default_root() or BASE, exist_ok=True)
    threading.Thread(target=_esc_watcher, daemon=True).start()
    for warning in _root_warnings():
        print(f"WARNING root self-check: {warning['root']}: "
              f"{warning['detail']}")
        _audit("root_selfcheck_warning", {"issue": warning["issue"]})
    if connector_mode() != "off":
        print(f"connector /mcp-only listener: {_ensure_mcp_listener()}")
    print(f"muse-pc-agent v0.9 on {host}:{CFG['port']} roots={CFG['allowedRoots']}", flush=True)
    class Server(ThreadingHTTPServer):
        # POSIX: reuse lets the watchdog rebind immediately after a
        # crash/kill instead of failing on TIME_WAIT for ~60s.
        # Windows: SO_REUSEADDR would allow a second instance to bind
        # the same port, so keep exclusive bind there (single-instance
        # guarantee); watchdog retries until TIME_WAIT clears.
        allow_reuse_address = os.name != "nt"
        daemon_threads = True
    # Bind retry: after a kill/crash the old listener's connections can
    # sit in TIME_WAIT and Windows exclusive bind fails for a while;
    # exiting immediately made the watchdog respawn into the same wall
    # every cycle (~90s recovery). Retry briefly instead; a genuinely
    # running duplicate still wins and this process exits after the
    # window with the reason logged.
    try:
        retry_s = max(0.0, float(os.environ.get(
            "MUSE_AGENT_BIND_RETRY_SECONDS", "20")))
    except ValueError:
        retry_s = 20.0
    deadline = time.time() + retry_s
    while True:
        try:
            Server((host, CFG["port"]), H).serve_forever()
            break
        except OSError as e:
            if time.time() >= deadline:
                raise SystemExit(
                    f"another instance already running or bind failed: {e}")
            print(f"bind {host}:{CFG['port']} failed ({e}); "
                  f"retrying for up to {retry_s:.0f}s", flush=True)
            time.sleep(1)

if __name__ == "__main__":
    main()
