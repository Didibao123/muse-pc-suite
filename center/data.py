"""数据层：PC Agent 通信、项目列表读写、PowerShell 探活、审计日志。

不碰 Qt；失败一律降级返回（None / {"ok": False} / 空），与原行为一致，
界面层只管把结果画出来。
"""
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request

import config
import i18n
from i18n import tr

CREATE_NO_WINDOW = 0x08000000  # Windows: 不弹控制台窗口

DEFAULT_PROJECTS = []  # 新用户空列表；真实项目存 projects.json


# ---------- PC Agent 通信 ----------
def _read_agent_key():
    with open(config.AGENT_KEY_FILE, encoding="utf-8") as f:
        return f.read().strip()


def _agent_request(path, data, timeout):
    headers = {"X-Key": _read_agent_key()}
    body = None
    method = "GET"
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode()
        method = "POST"
    req = urllib.request.Request(config.AGENT_URL + path, data=body,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            result = json.load(r)
    except urllib.error.HTTPError as e:
        # Surface the agent's error/detail instead of "HTTP Error 401"
        try:
            result = json.loads(e.read() or b"{}")
        except Exception:
            result = {"ok": False, "error": f"http_{e.code}"}
    if not isinstance(result, dict):
        return {"ok": False, "error": "bad_agent_response"}
    return result


def agent_post(path, data=None):
    try:
        return _agent_request(path, data or {}, timeout=10)
    except Exception as e:
        return {"ok": False, "error": str(e)}


def agent_get(path, timeout=2.5):
    # GET 默认 2.5 秒：本机/Tailscale 内网足够；旧 5 秒在代理卡住时
    # 浮标一轮串行三次=界面冻 15 秒，还误报离线。
    try:
        return _agent_request(path, None, timeout=timeout)
    except Exception:
        return None


def agent_health():
    return agent_get("/health",
                     timeout=getattr(config, "HEALTH_TIMEOUT_S", 2.5))


def is_auth_failure(health):
    """代理有响应但密钥不对（401）：代理在线，只是中心拿的密钥
    过期/指错文件。不能报「离线」，更不能请看门狗重启一个好代理。"""
    if not isinstance(health, dict) or health.get("ok"):
        return False
    return str(health.get("error") or "") in (
        "unauthorized", "http_401", "http_403")


class HealthTracker:
    """离线判定宽限（纯逻辑，时钟可注入单测）。

    旧判定单次探活失败即离线：代理重启窗口、Tailscale 抖动、/health
    偶发慢过超时都会让浮标闪「Agent offline」，且每轮都写
    launch-request 请看门狗拉起、可能打断正在启动的代理。
    现在：连续失败 >= OFFLINE_FAILURES 次且跨度 >= OFFLINE_MIN_SPAN_S
    才确认离线；宽限内返回 "suspect"，界面保持上一状态并退避复查
    （recheck_delay_s 指数退避）。成功一次即清零。401 返回 "auth"
    （代理在线、密钥不对），不计失败、不拉起。
    """

    def __init__(self, failures_to_offline=None, min_span_s=None,
                 launch_cooldown_s=None):
        self.failures_to_offline = (
            failures_to_offline
            if failures_to_offline is not None
            else getattr(config, "OFFLINE_FAILURES", 3))
        self.min_span_s = (
            min_span_s if min_span_s is not None
            else getattr(config, "OFFLINE_MIN_SPAN_S", 6.0))
        self.launch_cooldown_s = (
            launch_cooldown_s if launch_cooldown_s is not None
            else getattr(config, "LAUNCH_REQUEST_COOLDOWN_S", 30.0))
        self.failures = 0
        self.first_failure_at = None
        self.confirmed_offline = False
        self.auth_failed = False
        self._last_launch_at = None

    def record(self, health, now=None):
        """记一轮探活，返回 online / auth / suspect / offline。"""
        now = time.monotonic() if now is None else now
        if isinstance(health, dict) and health.get("ok"):
            self.failures = 0
            self.first_failure_at = None
            self.confirmed_offline = False
            self.auth_failed = False
            return "online"
        if is_auth_failure(health):
            self.failures = 0
            self.first_failure_at = None
            self.confirmed_offline = False
            self.auth_failed = True
            return "auth"
        self.auth_failed = False
        self.failures += 1
        if self.first_failure_at is None:
            self.first_failure_at = now
        if self.confirmed_offline or (
                self.failures >= self.failures_to_offline
                and now - self.first_failure_at >= self.min_span_s):
            self.confirmed_offline = True
            return "offline"
        return "suspect"

    def recheck_delay_s(self):
        """宽限/离线期复查退避：0.8→1.6→3.2→…封顶 8 秒，
        代理一恢复尽快发现，又不空转打满。"""
        if self.failures <= 0:
            return 0.8
        return min(8.0, 0.8 * (2 ** (self.failures - 1)))

    def should_request_launch(self, now=None):
        """请看门狗拉起的节流：首败就请（真离线别等宽限走完），
        之后冷却期内不重复写 launch-request 打断重启。"""
        if self.auth_failed:
            return False
        now = time.monotonic() if now is None else now
        return (self._last_launch_at is None
                or now - self._last_launch_at >= self.launch_cooldown_s)

    def mark_launch_requested(self, now=None):
        self._last_launch_at = time.monotonic() if now is None else now


# ---------- 设备名 / Agent 派活（后端契约已定，勿改名） ----------
def local_device_name():
    """本机名兜底：后端 /device 未就绪时 UI 显示这个，不崩。"""
    try:
        return socket.gethostname() or "PC"
    except Exception:
        return "PC"


def get_device_name():
    """GET /device -> 设备名；后端未就绪/离线/形状不对返回 None。"""
    data = agent_get("/device")
    if isinstance(data, dict) and data.get("ok") is not False:
        name = data.get("name") or (data.get("device") or {}).get("name") \
            if isinstance(data.get("device"), dict) else data.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def rename_device(name):
    """POST /admin/device {name} -> (ok, 新名或空)。"""
    res = agent_post("/admin/device", {"name": name})
    if isinstance(res, dict) and res.get("ok"):
        new = res.get("name")
        return True, new.strip() if isinstance(new, str) and new.strip() else name
    return False, ""


AGENT_TASK_STATUSES = ("pending_claim", "claimed", "pending_user_confirm",
                       "done", "rejected")


def get_agent_tasks():
    """GET /agent-tasks -> 任务列表；后端未就绪/离线返回 None
    （与「暂无派活」空列表区分，UI 降级提示不假报空）。"""
    data = agent_get("/agent-tasks")
    if isinstance(data, dict) and data.get("ok") is not False:
        raw = data.get("tasks")
        if raw is None:
            raw = data.get("items")
        if isinstance(raw, list):
            return [t for t in raw if isinstance(t, dict)]
    if isinstance(data, list):
        return [t for t in data if isinstance(t, dict)]
    return None


def decide_agent_task(task_id, approve):
    """POST /admin/agent-tasks/{id}/confirm|reject -> ok。"""
    import urllib.parse
    action = "confirm" if approve else "reject"
    res = agent_post("/admin/agent-tasks/{}/{}".format(
        urllib.parse.quote(str(task_id), safe=""), action))
    return isinstance(res, dict) and bool(res.get("ok"))


def request_agent_launch():
    """代理离线时写 launch-request，请看门狗把它拉起。"""
    try:
        with open(config.LAUNCH_REQUEST_FILE, "w", encoding="utf-8") as f:
            f.write(config.LAUNCH_REQUEST_CONTENT)
    except Exception:
        pass


# ---------- 项目列表 ----------
def _sanitize_projects(items):
    """Only well-formed {name, path, kind} string dicts survive; a
    hand-edited/corrupt projects.json must not crash rendering."""
    clean = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            if not isinstance(path, str) or not path:
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name:
                name = path.rstrip("\\/").replace("\\", "/").rsplit("/", 1)[-1] or path
            kind = item.get("kind")
            clean.append({"name": name, "path": path,
                          "kind": kind if isinstance(kind, str) else "folder"})
    return clean


def _atomic_write_json(path, obj):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_projects():
    try:
        with open(config.PROJECTS_FILE, encoding="utf-8") as f:
            # 文件存在就尊重其内容（含空列表：用户删光后显示空状态引导，
            # 不再被默认项目顶回来）；只有文件缺失/损坏才播种默认。
            return _sanitize_projects(json.load(f))
    except Exception:
        pass
    # 新用户不播种作者机器的默认入口（路径不存在只会误导）：
    # 空列表走总览空状态引导，扫描添加/手动添加自己加。
    save_projects([])
    return []


def save_projects(items):
    """落盘成功 True；失败 False，调用方必须给用户反馈（不静默）。"""
    try:
        _atomic_write_json(config.PROJECTS_FILE, _sanitize_projects(items))
        return True
    except Exception:
        return False


def infer_kind(path):
    """按路径推断快捷入口类型：exe/可执行=app，目录=folder，其余=file。"""
    lower = str(path).lower()
    if lower.endswith((".exe", ".bat", ".cmd", ".lnk", ".msi")):
        return "app"
    if os.path.isdir(path) or not os.path.splitext(lower)[1]:
        return "folder"
    return "file"


def add_project_item(items, name, path, kind=None):
    """追加快捷入口（同路径去重），返回新列表（不落盘，调用方 save）。"""
    items = _sanitize_projects(items)
    if any(it["path"].lower() == str(path).lower() for it in items):
        return items
    items.append({"name": name or os.path.basename(str(path).rstrip("\\/")),
                  "path": path, "kind": kind or infer_kind(path)})
    return items


def remove_project_item(items, index):
    items = _sanitize_projects(items)
    if 0 <= index < len(items):
        del items[index]
    return items


def move_project_item(items, index, delta):
    """上移/下移一位排序，越界原样返回。"""
    items = _sanitize_projects(items)
    target = index + delta
    if 0 <= index < len(items) and 0 <= target < len(items):
        items[index], items[target] = items[target], items[index]
    return items


# ---------- 控制中心设置（浮标/标注开关/深色/语言） ----------
# 默认双关：两者都占屏，必须用户在设置页主动开启；开启状态落
# settings.json，重启保持。文件缺失/损坏一律回默认关，不报错。
# language: auto/zh/en，默认 auto（首次按系统语言，见 i18n）。
# close_behavior: tray/quit/ask，默认 tray（保持旧版关窗缩托盘行为）。
CLOSE_BEHAVIORS = ("tray", "quit", "ask")
DEFAULT_SETTINGS = {"floatball_enabled": False, "annotation_enabled": False,
                    "dark_mode": False, "language": "auto",
                    "close_behavior": "tray"}
_BOOL_SETTINGS = ("floatball_enabled", "annotation_enabled", "dark_mode")


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(config.SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            for key in _BOOL_SETTINGS:
                if key in saved:
                    settings[key] = saved[key] is True  # "false" 字符串不得读成开
            if saved.get("language") in i18n.PREFS:
                settings["language"] = saved["language"]
            if saved.get("close_behavior") in CLOSE_BEHAVIORS:
                settings["close_behavior"] = saved["close_behavior"]
    except Exception:
        pass
    return settings


def save_settings(settings):
    merged = dict(DEFAULT_SETTINGS)
    merged.update({k: v is True for k, v in settings.items()
                   if k in _BOOL_SETTINGS})
    if settings.get("language") in i18n.PREFS:
        merged["language"] = settings["language"]
    if settings.get("close_behavior") in CLOSE_BEHAVIORS:
        merged["close_behavior"] = settings["close_behavior"]
    try:
        _atomic_write_json(config.SETTINGS_FILE, merged)
        merged["_saved"] = True
    except Exception:
        merged["_saved"] = False
    return merged


def open_path(path):
    """打开成功 True；路径不存在/打开失败 False，调用方给反馈。"""
    if not path or not isinstance(path, str):
        return False
    if not os.path.exists(path):
        return False
    try:
        os.startfile(path)  # noqa: S606 - Windows shell open, user-clicked
        return True
    except Exception:
        return False


def open_project(proj):
    if not isinstance(proj, dict):
        return False
    if proj.get("kind") == "miniapp":
        # single-quote doubling: a quote in the path must not break out
        path_q = str(proj.get("path", "")).replace("'", "''")
        try:
            powershell_async(
                f"wechatide -c Muse open_project_window --project '{path_q}' --window-mode fullMode")
            return True
        except Exception:
            return False
    return open_path(proj.get("path", ""))


# ---------- PowerShell / 本机探活 ----------
def ps(script, timeout=8):
    """同步跑 PowerShell 并返回 stdout（失败返回空串）。"""
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", script],
                              capture_output=True, text=True, timeout=timeout,
                              creationflags=CREATE_NO_WINDOW).stdout.strip()
    except Exception:
        return ""


def powershell_async(script):
    """后台跑 PowerShell，不等结果（重启服务、开项目用）。"""
    subprocess.Popen(["powershell", "-NoProfile", "-Command", script],
                     creationflags=CREATE_NO_WINDOW)


def port_open(host, port, timeout=1):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


# 一次 PowerShell 采齐：Apollo/开发者工具进程、CPU、内存、C/E 盘、占用 Top3，
# 以 | 分隔输出（字段顺序与 probe_host 的解包一致，改一处须改另一处）。
_PROBE_SCRIPT = (
    "$a=(Get-Process sunshine,sunshinesvc -ErrorAction SilentlyContinue).Count; "
    "$d=Get-Process '微信开发者工具' -ErrorAction SilentlyContinue; "
    "$memPct=0; $memUsed=0; $memTotal=0; $cpu=0; "
    "$c=Get-PSDrive C; $e=Get-PSDrive E; "
    "$top=Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 3 | "
    "ForEach-Object { $_.ProcessName + ' ' + [math]::Round($_.WorkingSet64/1GB,1) + 'G' }; "
    "Write-Output \"$a|$($d.Count)|$([math]::Round(($d|Measure-Object WorkingSet64 -Sum).Sum/1GB,1))|$cpu|$memPct|$memUsed|$memTotal|$([math]::Round($c.Free/1GB))|$([math]::Round($e.Free/1GB))|$($top -join ', ')\""
)


def _to_float(text, default=0):
    try:
        return float(text)
    except Exception:
        return default


def probe_host():
    """采集本机服务与健康数据。计数字段转 float 供判断，展示字段保留原始字符串。"""
    out = ps(_PROBE_SCRIPT, timeout=30)
    ok = bool(out and "|" in out)
    parts = (out.split("|") + ["0"] * 10)[:10]
    (apollo, dev_count, dev_mem, cpu, mem_pct,
     mem_used, mem_total, c_free, e_free, top) = [x.strip() for x in parts]
    result = {
        "ok": ok,
        "apollo_count": _to_float(apollo),
        "dev_count": _to_float(dev_count),
        "dev_mem": dev_mem,
        "cpu": _to_float(cpu),
        "mem_pct": _to_float(mem_pct),
        "mem_used": mem_used,
        "mem_total": mem_total,
        "c_free": c_free,
        "e_free": e_free,
        "top": top,
    }
    if ok:
        for key, drive in (("c_free", "C:\\"), ("e_free", "E:\\")):
            try:
                result[key] = str(round(shutil.disk_usage(drive).free / 1e9))
            except Exception:
                pass
    if ok and os.name == "nt":
        # WMI/CIM 在部分机器权限被拒会让整条探活失败；CPU/内存改走
        # Win32 API（GlobalMemoryStatusEx + GetSystemTimes 两次采样）。
        try:
            import ctypes
            class _MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = _MS(); ms.dwLength = ctypes.sizeof(_MS)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                total = ms.ullTotalPhys / 1e9
                used = (ms.ullTotalPhys - ms.ullAvailPhys) / 1e9
                result["mem_pct"] = ms.dwMemoryLoad
                result["mem_used"] = f"{used:.1f}"
                result["mem_total"] = f"{total:.1f}"
            def _times():
                idle = ctypes.c_ulonglong(); kern = ctypes.c_ulonglong(); user = ctypes.c_ulonglong()
                ctypes.windll.kernel32.GetSystemTimes(
                    ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
                return idle.value, kern.value + user.value
            i1, t1 = _times(); time.sleep(0.3); i2, t2 = _times()
            if t2 > t1:
                result["cpu"] = max(0, min(100, round(
                    (1 - (i2 - i1) / (t2 - t1)) * 100)))
        except Exception:
            pass
    return result


# ---------- 审计日志 ----------
# 性能：展示行只尾读（最后 50 行，窗口不够自动扩到 1MB）；今日计数
# 增量维护——记住已扫偏移与计数，文件只追加时只读新增段，截断/轮转
# （size 变小）或跨天才全量重扫。带搜索词时仍全量过滤（用户主动搜，
# 频率低），但同样走计数缓存，不重复数今日数。
_AUDIT_TAIL_BYTES = 64 * 1024
_AUDIT_TAIL_MAX = 1024 * 1024
_audit_count_cache = {"path": None, "offset": 0, "today": None, "count": 0}


def _audit_today_count(path, today):
    """今日动作数（增量）：只读上次偏移之后的新增段。"""
    cache = _audit_count_cache
    try:
        size = os.path.getsize(path)
    except Exception:
        cache.update(path=path, offset=0, today=today, count=0)
        return 0
    if (cache["path"] != path or cache["today"] != today
            or size < cache["offset"]):
        cache.update(path=path, offset=0, today=today, count=0)
    if size == cache["offset"]:
        return cache["count"]
    try:
        with open(path, "rb") as f:
            f.seek(cache["offset"])
            chunk = f.read()
    except Exception:
        return cache["count"]
    # 完整行入账推进偏移；末行可能写一半，只暂计不入账，下轮写完
    # 后由完整行计数接替，不重不漏。
    prefix = today.encode()
    last_nl = chunk.rfind(b"\n")
    complete = chunk[:last_nl + 1] if last_nl >= 0 else b""
    rest = chunk[last_nl + 1:] if last_nl >= 0 else chunk
    cache["count"] += sum(1 for ln in complete.splitlines()
                           if ln.startswith(prefix))
    cache["offset"] += len(complete)
    provisional = 1 if rest.strip().startswith(prefix) else 0
    return cache["count"] + provisional


def _audit_tail_lines(path, want=50):
    """尾读最后 want 条非空行（原始行，旧->新）。窗口不够翻倍扩。"""
    try:
        size = os.path.getsize(path)
    except Exception:
        return []
    window = _AUDIT_TAIL_BYTES
    while True:
        start = max(0, size - window)
        try:
            with open(path, "rb") as f:
                f.seek(start)
                raw = f.read()
        except Exception:
            return []
        text = raw.decode("utf-8", "replace")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if start:
            lines = lines[1:]  # 首行可能被窗口截断，丢弃
        if len(lines) >= want or start == 0 or window >= _AUDIT_TAIL_MAX:
            return lines[-want:]
        window *= 4


def read_audit(query=""):
    """返回 (展示行[最新在前,最多50], 今日动作数)。今日数按过滤前的全量算。"""
    path = config.AGENT_LOG_FILE
    today = time.strftime("%Y-%m-%d")
    today_count = _audit_today_count(path, today)
    q = query.strip().lower()
    if q:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = [ln.strip() for ln in f.readlines() if ln.strip()]
        except Exception:
            lines = []
        lines = [ln for ln in lines if q in ln.lower()][-50:]
    else:
        lines = _audit_tail_lines(path)
    return [_humanize_audit(ln, today) for ln in lines][::-1], today_count


_ACTION_LABEL_KEYS = {"read": "audit.read", "write": "audit.write",
                      "exec": "audit.exec", "gui": "audit.gui",
                      "ui": "audit.gui", "unsafe": "audit.unsafe",
                      "screenshot": "audit.screenshot",
                      "launch": "audit.launch", "batch": "audit.batch"}


def _humanize_audit(line, today):
    """原始日志行 -> 人话：今天只显时分秒，往日带日期；认不出原样返回。"""
    import re as _re
    m = _re.match(r"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})[,.]\d+ action type=(\S+)", line)
    if not m:
        return line
    date, clock, kind = m.groups()
    key = _ACTION_LABEL_KEYS.get(kind) or (
        "audit.gui" if kind.startswith("ui") else None)
    label = tr(key) if key else kind
    return f"{clock}  {label}" if date == today else f"{date} {clock}  {label}"


# ---------- 代理 config.json（白名单 / 改绑，中心可调整） ----------
def agent_config_path():
    """代理配置文件路径：环境变量优先，其次密钥同目录 config.json。"""
    path = getattr(config, "AGENT_CONFIG_FILE", "") or ""
    if path and os.path.exists(path):
        return path
    beside_key = os.path.join(os.path.dirname(config.AGENT_KEY_FILE or ""),
                              "config.json")
    if os.path.exists(beside_key):
        return beside_key
    return path or beside_key


def read_agent_config():
    """读代理 config.json；读不到/损坏返回 None（与空配置区分）。"""
    try:
        with open(agent_config_path(), encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else None
    except Exception:
        return None


def update_agent_config(patch):
    """合并写代理 config.json（原子写）。返回 (ok, 人话错误)。

    只写 patch 里的键，其余配置原样保留；代理 reload_config_if_changed
    热重载 allowedRoots 等，bind_host 需重启代理才生效（调用方明示）。
    """
    cfg = read_agent_config()
    if cfg is None:
        return False, tr("data.config_unreadable")
    cfg.update(patch)
    try:
        _atomic_write_json(agent_config_path(), cfg)
        return True, ""
    except Exception:
        return False, tr("data.config_save_failed")


def detect_tailscale(runner=None, which=None):
    """检测 Tailscale：{'installed': bool, 'ip': str|None}。

    与 agent first_run.detect_tailscale 同口径（中心无法 import agent）。
    """
    import shutil as _shutil
    which = which or _shutil.which
    exe = which("tailscale")
    if not exe and os.name == "nt":
        for cand in (r"C:\Program Files\Tailscale\tailscale.exe",
                     r"C:\Program Files (x86)\Tailscale\tailscale.exe"):
            if os.path.exists(cand):
                exe = cand
                break
    if not exe:
        return {"installed": False, "ip": None}
    runner = runner or (lambda cmd: subprocess.run(
        cmd, capture_output=True, text=True, timeout=5,
        creationflags=CREATE_NO_WINDOW))
    try:
        out = runner([exe, "ip", "-4"])
        lines = (out.stdout or "").strip().splitlines()
        ip = lines[0].strip() if lines else ""
        if ip.startswith("100."):
            return {"installed": True, "ip": ip}
    except Exception:
        pass
    return {"installed": True, "ip": None}


def wizard_marker_path():
    path = getattr(config, "WIZARD_MARKER_FILE", "") or ""
    if path:
        return path
    return os.path.join(os.path.dirname(agent_config_path()),
                        "wizard_done.json")


def read_wizard_marker():
    """首次引导标记：None=无标记（老用户/未跑过向导），
    否则 {'wizard_done': bool, 'skipped': bool, ...}。"""
    try:
        with open(wizard_marker_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def audit_log_exists():
    return os.path.exists(config.AGENT_LOG_FILE)
