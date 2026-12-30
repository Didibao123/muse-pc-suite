"""集中配置：环境变量覆盖 + 通用默认值（不含机器专属地址/路径；
真实值由 launcher 经环境变量注入，单独运行中心时也可自行设置）。

改地址/路径只改这里，或用同名环境变量覆盖（冒烟测试靠这个把
agent 指向本机空端口、文件指向临时目录，避免碰真实服务与 E 盘路径）。
data.py 每次读 config.<名字>，测试可直接改这里的属性生效。
"""
import ipaddress
import json
import os

# 中心自身目录：相对默认路径以它为锚，不随启动时的工作目录漂移
# （快捷方式/托盘唤起时 CWD 不保证是安装目录，旧版 ../agent/... 会
# 指错地方，代理明明在线也探活失败、浮标误报离线）。
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# 代理目录候选：发布布局 ../agent，源码布局 ../muse-agent-pc
_AGENT_DIR_CANDIDATES = ("agent", "muse-agent-pc")


def _env(name, default):
    return os.environ.get(name) or default


def _agent_file(filename):
    """代理同目录文件（密钥/config/日志）的默认路径：候选目录里
    已存在的优先，都不存在时回发布布局路径（等代理装好后自然命中）。"""
    for dirname in _AGENT_DIR_CANDIDATES:
        cand = os.path.normpath(
            os.path.join(BASE_DIR, "..", dirname, filename))
        if os.path.exists(cand):
            return cand
    return os.path.normpath(os.path.join(BASE_DIR, "..", "agent", filename))


def agent_url_from_config(cfg):
    """代理 config.json -> 中心探活地址（纯函数，可单测）。

    代理绑 Tailscale IP 时 127.0.0.1 探不到（连接拒绝=误报离线），
    没经 launcher 注入 MUSE_AGENT_URL 时按 config 的 bind_host/port
    推导。只认回环与 Tailscale CGNAT(100.64/10) 地址，公网绑定
    不自动跟随（防被改过的 config 把中心引向外网）；0.0.0.0 等
    通配绑定走回环。形状不对返回 None，调用方回默认回环地址。
    """
    if not isinstance(cfg, dict):
        return None
    host = cfg.get("bind_host")
    port = cfg.get("port", 8101)
    if not isinstance(host, str) or not host.strip():
        return None
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 1 <= port <= 65535:
        return None
    host = host.strip()
    if host in ("0.0.0.0", "::", "*"):
        host = "127.0.0.1"
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return None
    if not (addr.is_loopback
            or addr in ipaddress.ip_network("100.64.0.0/10")):
        return None
    return f"http://{host}:{port}"


def _discover_agent_url():
    """无环境变量时从代理 config.json 推导地址，推不出回回环默认。"""
    for dirname in _AGENT_DIR_CANDIDATES:
        path = os.path.normpath(
            os.path.join(BASE_DIR, "..", dirname, "config.json"))
        try:
            with open(path, encoding="utf-8") as f:
                url = agent_url_from_config(json.load(f))
        except Exception:
            continue
        if url:
            return url
    return "http://127.0.0.1:8101"


def _env_int(name, default):
    """Bad env value must not crash import (control center won't start)."""
    try:
        value = int(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return default
    return value if 1 <= value <= 65535 else default


# PC Agent 通信（launcher 经环境变量注入为准；没注入时按代理
# config.json 的 bind_host 自发现，见 _discover_agent_url）
AGENT_URL = _env("MUSE_AGENT_URL", "") or _discover_agent_url()
AGENT_KEY_FILE = _env("MUSE_AGENT_KEY_FILE", "") or _agent_file("agent-key.txt")
AGENT_LOG_FILE = _env("MUSE_AGENT_LOG_FILE", "") or _agent_file(
    "agent-actions.log")
# 代理离线时写这个文件请看门狗拉起（原 refresh 里的硬编码路径）
LAUNCH_REQUEST_FILE = _env(
    "MUSE_PC_LAUNCH_REQUEST_FILE",
    os.path.join(BASE_DIR, "launch-request.txt"))
LAUNCH_REQUEST_CONTENT = "pythonw|../agent/agent.py"

# 项目列表（规范名 MUSE_PC_PROJECTS_FILE；旧名 MUSE_CENTER_PROJECTS_FILE
# 仍可读，launcher 两个都写，避免升级后项目列表指向不一致）
PROJECTS_FILE = (_env("MUSE_PC_PROJECTS_FILE", "")
                 or _env("MUSE_CENTER_PROJECTS_FILE", "")
                 or os.path.join(BASE_DIR, "projects.json"))

# 控制中心自身设置（状态浮标/标注模式开关，默认关，见 data.load_settings）
SETTINGS_FILE = _env("MUSE_PC_SETTINGS_FILE", "") or os.path.join(BASE_DIR, "settings.json")

# 代理 config.json（白名单 allowedRoots / bind_host 在中心调整时写这里，
# 代理热重载配置；launcher 经 MUSE_AGENT_CONFIG 传入真实路径）
AGENT_CONFIG_FILE = _env("MUSE_AGENT_CONFIG", "") or _agent_file(
    "config.json")
# 首次引导完成标记 wizard_done.json（空=按代理配置目录推导，见 data）
WIZARD_MARKER_FILE = _env("MUSE_PC_WIZARD_MARKER_FILE", "")

# FlaUI 桥可执行文件（重启桥时用；路径因机器而异，环境变量覆盖）
FLAUI_EXE = _env("MUSE_FLAUI_EXE", "") or os.path.normpath(os.path.join(BASE_DIR, "..", "FlaUI-MCP", "FlaUI.Mcp.exe"))

# FlaUI 桥探活端口 / 单实例唤起端口
FLAUI_HOST = _env("MUSE_PC_FLAUI_HOST", "127.0.0.1")
FLAUI_PORT = _env_int("MUSE_PC_FLAUI_PORT", 8100)
SINGLE_INSTANCE_PORT = _env_int("MUSE_PC_SINGLE_INSTANCE_PORT", 48101)

# 健康探活超时（秒）：浮标 3 秒一轮，超时必须短于轮询间隔，
# 否则一轮卡满 5 秒、定时器积压，界面冻住又误报离线。
HEALTH_TIMEOUT_S = 2.5
# 离线判定宽限：连续失败次数 + 失败跨度都够才确认离线（单次超时/
# 代理重启窗口内不翻状态），见 data.HealthTracker。
OFFLINE_FAILURES = 3
OFFLINE_MIN_SPAN_S = 6.0
# 请看门狗拉起代理的冷却（秒）：重启要时间，别每轮都写 launch-request
LAUNCH_REQUEST_COOLDOWN_S = 30.0

# 轮询间隔（毫秒）
POLL_INTERVAL_MS = 10000
# 状态浮标独立轮询：只在浮标开启时跑（关窗到托盘也要更新状态/待确认），
# 关闭即停、零开销。比主刷新密一点，停止/待确认状态别等太久。
FLOATBALL_POLL_INTERVAL_MS = 3000
