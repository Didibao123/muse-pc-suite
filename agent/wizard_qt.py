#!/usr/bin/env python3
"""Muse PC Suite 首次引导向导（PySide6，与控制中心同一设计系统）。

设计令牌与 muse-pc-center/styles.py 定版一致：浅 #f5f5f7 底/白卡/
#1d1d1f 字/#6e6e73 次级，绿仅表开与正常、红仅表危险；深色对应。
字号标题28/700、卡题16/600、正文14、次级12；圆角卡18、按钮胶囊；
无装饰色无渐变无描边，靠底色分层。Qt 层叠：全局只设字体/文字色，
背景只给根容器/导航/卡片，标签透明。

逻辑与 UI 分离：本模块只展示与收集选择，落盘走 first_run 逻辑函数。
六步：欢迎 → 白名单目录 → 权限说明 → Tailscale → 连接信息 → 完成。
零密码：密钥自动生成，用户不用输入任何密码/PIN。
"""
import json, locale, os, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import first_run

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)

STEPS = ["欢迎", "白名单目录", "权限", "Tailscale", "连接信息", "完成"]
_STEP_KEYS = ["wiz.step_welcome", "wiz.step_workspace", "wiz.step_permissions",
              "wiz.step_tailscale", "wiz.step_connect", "wiz.step_done"]

# ---- 多语言镜像表（agent 包无法 import center/i18n，与样式镜像同一规矩：
# msg.*/countdown.*/common.* 与 center/i18n.py 同 key 同文案，测试锁死；
# wiz.* 为向导专属。缺译回退中文，语言偏好 auto/zh/en 来自
# 环境变量 MUSE_PC_SUITE_LANG 或控制中心 settings.json 的 language。----
_lang = "zh"


def _system_language(env=None, locale_name=None):
    env = os.environ if env is None else env
    candidates = [env.get("LC_ALL"), env.get("LC_MESSAGES"),
                  env.get("LANG"), env.get("LANGUAGE")]
    if locale_name is None:
        try:
            locale_name = locale.getlocale()[0] or ""
        except Exception:
            locale_name = ""
    candidates.append(locale_name)
    for raw in candidates:
        if not raw:
            continue
        text = str(raw).strip().lower().replace("-", "_")
        if text in ("zh", "cn", "chinese") or text.startswith(
                ("zh_", "chinese")):
            return "zh"
        if text in ("en", "english") or text.startswith(
                ("en_", "english")):
            return "en"
        if text not in ("c", "posix", "c.utf_8", "c.utf8"):
            return "zh"
    return "zh"


def _set_language(pref):
    global _lang
    _lang = pref if pref in ("zh", "en") else _system_language()
    return _lang


def _tr(key, **fmt):
    entry = _TRANSLATIONS.get(key)
    if not isinstance(entry, dict):
        text = key
    else:
        text = entry.get(_lang) or entry.get("zh") or key
    if fmt:
        try:
            return text.format(**fmt)
        except (KeyError, IndexError, ValueError):
            return text
    return text


def _t(zh, en):
    return {"zh": zh, "en": en}


_TRANSLATIONS = {
    "common.copied": _t("已复制", "Copied"),
    "common.copy_failed": _t("复制失败", "Copy failed"),
    "common.copy_failed_manual": _t(
        "复制失败，请手动选中上面的文字复制。",
        "Copy failed. Select the text above and copy it manually."),
    "common.copy_done_send": _t(
        "已复制，粘贴发给 Muse 就行，记得 10 分钟内发送。",
        "Copied. Paste it to Muse within 10 minutes."),
    "msg.pairing": _t(
        "请按 SKILL.md 的配对流程连接我的电脑：地址 {address}，配对码 "
        "{code}。配对码 10 分钟有效、只能用一次，请尽快提交配对并自检；"
        "提交后我会在这台电脑上点同意。",
        "Please connect to my PC following the pairing flow in SKILL.md: "
        "address {address}, pairing code {code}. The code is valid for "
        "10 minutes and single use; please submit pairing and self-check "
        "soon. I will approve on this PC after you submit."),
    "msg.connector_lan": _t("内网模式（Tailscale Serve，仅我的 Tailnet 内可达）",
                            "LAN mode (Tailscale Serve, reachable only inside my Tailnet)"),
    "msg.connector_public": _t("公网模式（Funnel/自有隧道，公网可达、靠令牌鉴权）",
                               "Public mode (Funnel/your own tunnel, publicly reachable, token-guarded)"),
    "msg.connector_off": _t("尚未开启", "not enabled yet"),
    "msg.connector": _t(
        "请把我的电脑注册为 Muse 官方自定义连接器：MCP 地址 {address}，"
        "当前连接模式：{mode}。令牌我会通过安全录入卡片填写，不要让我把"
        "令牌发到聊天里。注册后先只读自检（pc_health / pc_read_file），"
        "写、命令、界面操作等动作会逐次等我本机确认，"
        "pending_confirmation 表示还没执行。",
        "Please register my PC as an official Muse custom connector: MCP "
        "address {address}, current connection mode: {mode}. I will enter "
        "the token through the secure entry card; do not ask me to send "
        "it in chat. After registering, run a read-only self-check first "
        "(pc_health / pc_read_file). Write, command, and GUI actions wait "
        "for my per-action confirmation on this PC; "
        "pending_confirmation means not executed yet."),
    "countdown.pairing_valid": _t("10 分钟有效，过期自动刷新新码",
                                  "Valid 10 minutes; a new code is generated automatically on expiry"),
    "countdown.pairing_expired": _t("配对码已过期，正在自动刷新…",
                                    "Pairing code expired, refreshing automatically…"),
    "countdown.pairing_remain": _t("{mm:02d}:{ss:02d} 后过期，过期自动刷新新码",
                                   "Expires in {mm:02d}:{ss:02d}; a new code is generated automatically"),
    "wiz.title": _t("Muse PC Suite · 首次引导",
                    "Muse PC Suite · First-run guide"),
    "wiz.brand_sub": _t("本地执行层", "Local execution layer"),
    "wiz.step_welcome": _t("欢迎", "Welcome"),
    "wiz.step_workspace": _t("白名单目录", "Allowlisted folder"),
    "wiz.step_permissions": _t("权限", "Permissions"),
    "wiz.step_tailscale": _t("Tailscale", "Tailscale"),
    "wiz.step_connect": _t("连接信息", "Connection"),
    "wiz.step_done": _t("完成", "Done"),
    "wiz.step_a11y": _t("步骤 {n}：{name}", "Step {n}: {name}"),
    "wiz.back": _t("上一步", "Back"),
    "wiz.skip": _t("稍后再说", "Later"),
    "wiz.next": _t("下一步", "Next"),
    "wiz.start": _t("开始使用", "Start"),
    "wiz.welcome_title": _t("欢迎使用 Muse PC Suite",
                            "Welcome to Muse PC Suite"),
    "wiz.welcome_sub": _t("让 Muse 安全地操作这台电脑，你全程看得见、管得住。",
                          "Let Muse operate this PC safely, with you seeing "
                          "and controlling everything."),
    "wiz.welcome_card": _t("接下来用一分钟完成设置",
                           "One minute to finish setup"),
    "wiz.welcome_card_desc": _t(
        "选好 Muse 能碰的目录、看清权限、确认内网连接。全程不用输入任何"
        "密码：点「开始使用」启动代理后，在控制中心把配对码告诉你的 "
        "Muse，它提交后你在这台电脑上点同意，就连上了。",
        "Choose which folders Muse can touch, review permissions, and "
        "confirm the LAN connection. No passwords anywhere: after "
        "\"Start\" launches the agent, give the pairing code to your "
        "Muse in the Control Center and approve on this PC."),
    "wiz.welcome_card2": _t("默认很克制", "Restraint by default"),
    "wiz.welcome_card2_desc": _t(
        "默认只读，写文件、跑命令、操作界面都要你先在控制中心开启，"
        "且每个敏感动作逐次确认，不批不执行。",
        "Read-only by default. Writing files, running commands, and GUI "
        "control must first be enabled by you in the Control Center, and "
        "every sensitive action is confirmed one by one."),
    "wiz.workspace_title": _t("Muse 能碰哪个目录",
                              "Which folder can Muse touch?"),
    "wiz.workspace_sub": _t(
        "白名单之外的文件，Muse 一律碰不到。之后可在控制中心调整。",
        "Files outside the allowlist are completely out of Muse's reach. "
        "You can change this later in the Control Center."),
    "wiz.workspace_card": _t("白名单目录", "Allowlisted folder"),
    "wiz.workspace_change": _t("换一个目录…", "Choose another folder…"),
    "wiz.workspace_hint": _t(
        "建议用一个专门放 Muse 工作文件的目录，不要直接开放整个磁盘或个人资料夹。",
        "Use a dedicated folder for Muse's work files; do not open a "
        "whole drive or your personal folders."),
    "wiz.workspace_pick": _t("选择白名单目录", "Choose an allowlisted folder"),
    "wiz.perm_title": _t("权限默认只读", "Read-only by default"),
    "wiz.perm_sub": _t("用到哪档开哪档，敏感动作逐次确认。",
                       "Enable each tier only when needed; sensitive "
                       "actions are confirmed one by one."),
    "wiz.perm_read": _t("读取", "Read"),
    "wiz.perm_write": _t("写入", "Write"),
    "wiz.perm_shell": _t("命令", "Commands"),
    "wiz.perm_gui": _t("界面操作", "GUI control"),
    "wiz.perm_unsafe": _t("高风险", "High risk"),
    "wiz.on": _t("开", "On"),
    "wiz.off": _t("关", "Off"),
    "wiz.perm_read_desc": _t("看白名单里的文件、截图、读界面",
                             "View allowlisted files, screenshots, and UI"),
    "wiz.perm_write_desc": _t("写文件；开启后每个动作仍逐次确认",
                              "Write files; each action still confirmed one by one"),
    "wiz.perm_shell_desc": _t("跑 Shell 命令；开启后逐次确认",
                              "Run shell commands; confirmed one by one"),
    "wiz.perm_gui_desc": _t("点击、输入；开启后逐次确认",
                            "Click and type; confirmed one by one"),
    "wiz.perm_unsafe_desc": _t("unsafe 动作；开启后强制逐次确认",
                               "Unsafe actions; mandatory per-action confirmation"),
    "wiz.acl_tightened": _t(
        "目录权限：安装/数据目录已收紧为仅本人+SYSTEM+Administrators"
        "（已移除 Everyone 等并复核）；Windows 沙箱已实机验证，"
        "命令模式默认 sandbox（ACL 证据成立时按 shell 档执行）。",
        "Folder permissions: install/data folders are restricted to "
        "you + SYSTEM + Administrators (Everyone etc. removed and "
        "verified). The Windows sandbox is hardware-verified, so "
        "commands default to sandbox while the ACL evidence holds."),
    "wiz.acl_not_tightened": _t(
        "目录权限：安装/数据目录 ACL 未完全收紧；命令模式保持 "
        "direct，不默认启用沙箱。详情见启动日志/数据目录 acl-state.json。",
        "Folder permissions: install/data ACLs could not be fully "
        "tightened; commands stay on direct and the sandbox is not "
        "enabled by default. See acl-state.json in the data folder."),
    "wiz.ts_title": _t("内网连接", "LAN connection"),
    "wiz.ts_sub": _t(
        "Muse 经 Tailscale 内网连这台电脑，不暴露公网。后装/后连也不用"
        "重装：装好连上后点「重新检测」。",
        "Muse connects over your Tailscale LAN, never exposed publicly. "
        "Installing or connecting later needs no reinstall: just use "
        "\"Detect again\" once connected."),
    "wiz.detect_again": _t("重新检测", "Detect again"),
    "wiz.ts_connected": _t("Tailscale 已连接", "Tailscale connected"),
    "wiz.ts_address": _t("内网地址 {ip}", "LAN address {ip}"),
    "wiz.ts_ready": _t("已就绪", "Ready"),
    "wiz.ts_installed": _t("Tailscale 已安装，还没连上",
                           "Tailscale installed, not connected yet"),
    "wiz.ts_installed_desc": _t(
        "请确认已登录并连接，然后点「重新检测」。在那之前只能本机回环连接。",
        "Sign in and connect, then detect again. Until then only local "
        "loopback connections work."),
    "wiz.ts_waiting": _t("待连接", "Waiting to connect"),
    "wiz.ts_missing": _t("还没装 Tailscale", "Tailscale not installed yet"),
    "wiz.ts_missing_desc": _t(
        "到 tailscale.com/download 安装并登录与 Muse 相同的账号，装好后"
        "点「重新检测」即可改绑内网地址。在那之前只能本机回环连接。",
        "Install from tailscale.com/download and sign in with the same "
        "account as Muse, then detect again to bind the LAN address. "
        "Until then only local loopback connections work."),
    "wiz.ts_not_installed": _t("未安装", "Not installed"),
    "wiz.ts_detecting": _t("正在检测 Tailscale…", "Detecting Tailscale…"),
    "wiz.ts_detect_failed": _t("检测失败，请确认 Tailscale 已安装后重试。",
                               "Detection failed. Check Tailscale is installed and retry."),
    "wiz.ts_no_ip": _t(
        "已安装但还没拿到内网地址：确认已登录并连接，再点「重新检测」。",
        "Installed but no LAN address yet: sign in and connect, then detect again."),
    "wiz.ts_not_found": _t(
        "还没检测到 Tailscale：安装登录后点「重新检测」即可改绑。",
        "Tailscale not detected yet: install, sign in, then detect again to bind."),
    "wiz.ts_bound_pending": _t(
        "已检测到内网地址 {ip}，开始使用后代理将绑定该地址。",
        "Detected LAN address {ip}; the agent will bind it after you start."),
    "wiz.ts_bound": _t(
        "已改绑到内网地址 {ip}，开始使用后 Muse 经内网连接。",
        "Bound to LAN address {ip}; Muse connects over the LAN after you start."),
    "wiz.ts_bind_failed": _t(
        "检测到内网地址 {ip}，但改绑保存失败：开始使用后到控制中心设置页"
        "「内网连接」重新检测改绑。",
        "Detected LAN address {ip}, but saving the binding failed: after "
        "starting, detect and bind again under LAN connection in Settings."),
    "wiz.connect_title": _t("把地址和配对码告诉 Muse",
                            "Give Muse the address and pairing code"),
    "wiz.connect_sub": _t(
        "代理启动后点「复制给 Muse 的话」粘贴发给它，不用手抄。主密钥不用发、不用看。",
        "After the agent starts, use \"Copy message for Muse\" and paste "
        "it; no manual copying. Never send or view the master key."),
    "wiz.code_card": _t("配对码（10 分钟有效，只能用一次）",
                        "Pairing code (valid 10 minutes, single use)"),
    "wiz.code_card_desc": _t(
        "Muse 提交后控制中心会弹出请求，你点「同意」才连上；过期自动刷新，"
        "刷新后重新复制再发送。",
        "After Muse submits, the Control Center pops up a request; it "
        "connects only when you approve. Expired codes refresh "
        "automatically; copy and send again after a refresh."),
    "wiz.copy_code": _t("复制配对码", "Copy pairing code"),
    "wiz.code_none_card": _t("配对码", "Pairing code"),
    "wiz.code_none_desc": _t(
        "完成设置后在控制中心「设置」页点「生成配对码」，再点那里的"
        "「复制给 Muse 的话」粘贴发给它，它提交后你本机点同意即可。",
        "After setup, generate a pairing code on the Settings page of "
        "the Control Center, copy the message for Muse there, and "
        "approve on this PC after it submits."),
    "wiz.copy_for_claude": _t("复制给 Muse 的话",
                              "Copy message for Muse"),
    "wiz.address_card": _t("连接地址", "Connection address"),
    "wiz.copy_address": _t("复制地址", "Copy address"),
    "wiz.connector_card": _t("也可以用官方连接器接入（可选）",
                             "Or use the official connector (optional)"),
    "wiz.connector_desc": _t(
        "完成设置后在控制中心「设置」页选择连接模式：关闭（默认）/内网"
        "（仅 Tailnet）/公网（Funnel，开启需二次确认）。选好后生成连接器"
        "令牌，经 Muse 安全录入卡片填写，不要把令牌发到聊天里；配对码流程保留不变。",
        "After setup, choose a connection mode in Settings: Off "
        "(default), LAN (Tailnet only), or Public (Funnel, needs "
        "confirmation). Then generate a connector token and enter it "
        "through Muse's secure entry card, never in chat. The pairing "
        "code flow remains available."),
    "wiz.copy_connector": _t("复制连接器接入说明",
                             "Copy connector instructions"),
    "wiz.gate_no_code": _t("配对码生成后才能一键复制，先完成设置到控制中心生成。",
                           "One-click copy needs a pairing code; finish "
                           "setup and generate one in the Control Center."),
    "wiz.gate_checking": _t("正在检测代理是否已启动…",
                            "Checking whether the agent has started…"),
    "wiz.gate_not_running": _t(
        "代理还没启动，现在发过去 Muse 连不上。先点下一步完成设置并"
        "「开始使用」，代理启动后到控制中心设置页点「复制给 Muse 的话」"
        "发送；配对码过期会自动刷新。",
        "The agent has not started yet, so Muse could not connect. "
        "Finish setup and press Start first, then copy the message for "
        "Muse from Settings; expired codes refresh automatically."),
    "wiz.gate_ready": _t("代理已运行，可以复制发送了，记得 10 分钟内发送。",
                         "Agent is running. You can copy and send now; "
                         "remember the 10-minute window."),
    "wiz.pair_hold": _t("已提交，等待你在控制中心点同意，期间不刷新配对码。",
                        "Submitted. Waiting for your approval in the "
                        "Control Center; the code will not refresh meanwhile."),
    "wiz.code_refreshed": _t("配对码已刷新，请重新复制再发送。",
                             "The pairing code was refreshed. Copy and send it again."),
    "wiz.code_refresh_failed": _t(
        "配对码已过期，自动刷新失败，请到控制中心设置页重新生成。",
        "The pairing code expired and automatic refresh failed; "
        "generate a new one in Settings."),
    "wiz.done_title": _t("设置完成", "Setup complete"),
    "wiz.done_sub": _t(
        "点「开始使用」后代理在后台运行，控制中心打开；然后在控制中心设置页复制配对的话发给 Muse。",
        "After Start, the agent runs in the background and the Control "
        "Center opens; then copy the pairing message from Settings and "
        "send it to Muse."),
    "wiz.autostart_card": _t("开机自启（可选）", "Start on login (optional)"),
    "wiz.autostart_desc": _t("登录后自动启动，免管理员，写启动文件夹方式。",
                             "Starts automatically after login, no admin "
                             "needed, via the Startup folder."),
    "wiz.autostart": _t("开机自启", "Start on login"),
    "wiz.done_hint": _t(
        "之后在控制中心里管权限、批确认、查审计；紧急停止一键冻结全部动作。",
        "Manage permissions, approvals, and audit in the Control Center; "
        "emergency stop freezes all actions in one click."),
}

STYLE = """
QWidget { color:#1d1d1f; font-family:"Microsoft YaHei UI","PingFang SC",sans-serif; font-size:14px; background:transparent; }
#root { background:#f5f5f7; }
QLabel, QFrame, QStackedWidget { background:transparent; border:none; }
#nav { background:#ececf0; border:none; }
#brand { font-size:20px; font-weight:700; line-height:1.35; }
#brandSub { color:#5f5f66; font-size:12px; }
#stepBtn { background:transparent; color:#5f5f66; border:2px solid transparent; border-radius:10px; padding:9px 12px; text-align:left; font-size:15px; }
#stepBtn:checked { background:#ffffff; color:#1d1d1f; font-weight:700; }
#title { font-size:28px; font-weight:700; }
#subtitle { color:#5f5f66; font-size:14px; }
#card { background:#ffffff; border-radius:18px; border:none; }
#cardTitle { font-size:16px; font-weight:600; }
#cardDesc { color:#5f5f66; font-size:12px; }
#mono { font-size:13px; }
#pairCode { font-size:34px; font-weight:700; letter-spacing:3px; }
#pillOn { background:#e8f6ec; color:#1d7434; border-radius:10px; padding:3px 12px; font-size:12px; font-weight:600; }
#pillOff { background:#f0f0f2; color:#5f5f66; border-radius:10px; padding:3px 12px; font-size:12px; font-weight:600; }
#btn { background:#f0f0f2; color:#1d1d1f; border:2px solid transparent; border-radius:10px; padding:6px 18px; }
#btn:hover { background:#e9e9ea; }
#btn:disabled { color:#a1a1a6; }
#primaryBtn { background:#1d1d1f; color:#ffffff; border:2px solid transparent; border-radius:10px; padding:6px 22px; font-weight:600; }
#primaryBtn:hover { background:#3a3a3c; }
#primaryBtn:disabled { background:#d1d1d6; color:#ffffff; }
#divider { background:#e5e5ea; }
QCheckBox { spacing:8px; }
QCheckBox::indicator { width:18px; height:18px; border-radius:5px; background:#f0f0f2; }
QCheckBox::indicator:checked { background:#248a3d; }
QCheckBox { spacing:8px; }
QPushButton:focus, QLineEdit:focus, QListWidget:focus, QCheckBox:focus { border:2px solid #1d1d1f; }
#card:focus { border:2px solid #1d1d1f; }
"""

DARK_STYLE = """
QWidget { color:#f5f5f7; font-family:"Microsoft YaHei UI","PingFang SC",sans-serif; font-size:14px; background:transparent; }
#root { background:#1c1c1e; }
QLabel, QFrame, QStackedWidget { background:transparent; border:none; }
#nav { background:#242426; border:none; }
#brand { font-size:20px; font-weight:700; line-height:1.35; color:#f5f5f7; }
#brandSub { color:#a1a1a6; font-size:12px; }
#stepBtn { background:transparent; color:#a1a1a6; border:2px solid transparent; border-radius:10px; padding:9px 12px; text-align:left; font-size:15px; }
#stepBtn:checked { background:#3a3a3c; color:#f5f5f7; font-weight:700; }
#title { font-size:28px; font-weight:700; color:#f5f5f7; }
#subtitle { color:#a1a1a6; font-size:14px; }
#card { background:#2c2c2e; border-radius:18px; border:none; }
#cardTitle { font-size:16px; font-weight:600; color:#f5f5f7; }
#cardDesc { color:#a1a1a6; font-size:12px; }
#mono { font-size:13px; color:#f5f5f7; }
#pairCode { font-size:34px; font-weight:700; letter-spacing:3px; color:#f5f5f7; }
#pillOn { background:#1d3a24; color:#4ade80; border-radius:10px; padding:3px 12px; font-size:12px; font-weight:600; }
#pillOff { background:#3a3a3c; color:#b8b8bd; border-radius:10px; padding:3px 12px; font-size:12px; font-weight:600; }
#btn { background:#3a3a3c; color:#f5f5f7; border:2px solid transparent; border-radius:10px; padding:6px 18px; }
#btn:hover { background:#48484a; }
#btn:disabled { color:#6e6e73; }
#primaryBtn { background:#f5f5f7; color:#1d1d1f; border:2px solid transparent; border-radius:10px; padding:6px 22px; font-weight:600; }
#primaryBtn:hover { background:#e5e5ea; }
#primaryBtn:disabled { background:#48484a; color:#a1a1a6; }
#divider { background:#3a3a3c; }
QCheckBox { spacing:8px; }
QCheckBox::indicator { width:18px; height:18px; border-radius:5px; background:#3a3a3c; }
QCheckBox::indicator:checked { background:#248a3d; }
QCheckBox { spacing:8px; }
QPushButton:focus, QLineEdit:focus, QListWidget:focus, QCheckBox:focus { border:2px solid #f5f5f7; }
#card:focus { border:2px solid #f5f5f7; }
"""


def _label(text, name=None, wrap=True):
    lab = QLabel(text)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(wrap)
    if text:
        lab.setAccessibleName(text.replace("\n", " "))
    return lab


def _card(title, desc=None):
    card = QFrame()
    card.setObjectName("card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(6)
    lay.addWidget(_label(title, "cardTitle"))
    if desc:
        lay.addWidget(_label(desc, "cardDesc"))
    return card, lay


def pairing_message(address, code):
    """一键复制给 Muse 的完整一句话：地址+配对码+按 SKILL 配对自检指令。

    不含主密钥；提醒配对码 10 分钟有效、只能用一次，要及时发送。
    与 muse-pc-center/widgets.py 同文案，改一处同步另一处。
    """
    return _tr("msg.pairing", address=address, code=code)


def connector_message(address, mode):
    """连接器接入说明：与 core/connector.py、控制中心同文案，不含令牌。"""
    mode_key = {"lan": "msg.connector_lan", "public": "msg.connector_public",
                "off": "msg.connector_off"}.get(mode)
    mode_text = _tr(mode_key) if mode_key else mode
    return _tr("msg.connector", address=address, mode=mode_text)


def format_pairing_countdown(expires, now):
    """与 muse-pc-center/widgets.py 同文案，改一处同步另一处。"""
    if not expires:
        return _tr("countdown.pairing_valid")
    remain = int(expires - now)
    if remain <= 0:
        return _tr("countdown.pairing_expired")
    return _tr("countdown.pairing_remain", mm=remain // 60, ss=remain % 60)


def pairing_refresh_decision(has_code, expires, now, pending_count,
                             consumed=False):
    """与 muse-pc-center/widgets.py 同逻辑：wait/hold/refresh/none。"""
    if pending_count:
        return "hold"
    if consumed:
        return "refresh"
    if not has_code:
        return "none"
    if expires and now >= expires:
        return "refresh"
    return "wait"


def copy_text(text, clipboard=None):
    """写剪贴板并读回校验，成功 True；剪贴板不可用/异常 False。"""
    try:
        cb = clipboard if clipboard is not None else QApplication.clipboard()
        if cb is None:
            return False
        cb.setText(text)
        return cb.text() == text
    except Exception:
        return False


def _copy_button(label, get_text, primary=False, feedback=None):
    """一键复制按钮：成功短暂变「已复制」，失败给人话提示。"""
    btn = QPushButton(label)
    btn.setObjectName("primaryBtn" if primary else "btn")
    btn.setAccessibleName(label)

    def _on_click():
        ok = copy_text(get_text())
        btn.setText(_tr("common.copied") if ok else _tr("common.copy_failed"))
        if feedback is not None:
            feedback.setText(
                _tr("common.copy_done_send") if ok
                else _tr("common.copy_failed_manual"))
        QTimer.singleShot(1600, lambda: _restore(btn, label))

    btn.clicked.connect(_on_click)
    return btn


def _restore(btn, label):
    try:
        btn.setText(label)
    except RuntimeError:  # 控件已销毁
        pass


def _page(title, subtitle):
    page = QWidget()
    lay = QVBoxLayout(page)
    lay.setContentsMargins(36, 30, 36, 18)
    lay.setSpacing(14)
    lay.addWidget(_label(title, "title"))
    lay.addWidget(_label(subtitle, "subtitle"))
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}"
                         "QScrollArea>QWidget>QWidget{background:transparent;}")
    scroll.setWidget(page)
    return scroll, lay


class Wizard(QWidget):
    """六步首次引导。result: {'start': bool, 'autostart': bool,
    'workspace': str, 'wizard_done': bool, 'bind_host': str}"""
    _agent_probe_done = Signal(bool)
    _tailscale_done = Signal(object)

    def __init__(self, info, exe_path=None, dark=False,
                 pairing_refresher=None, clock=time.time,
                 agent_probe=None, language=None):
        super().__init__()
        _set_language(language if language is not None
                      else _language_from_settings(info))
        self.info = info
        self.exe_path = exe_path
        self._clock = clock
        self._pairing_refresher = pairing_refresher
        self._pair_code = info.get("pairing_code")
        self._pair_expires = info.get("pairing_expires")
        self._pair_consumed = False
        self.pair_code_label = None
        self.pair_countdown_label = None
        self.pair_main_btn = None
        self.connector_copy_btn = None
        self.address_label = None
        # 代理时序：向导在代理启动前跑，此时发配对话术 Muse 连不上。
        # info 明示 agent_running 时直接用；否则后台探活 /health，
        # 探到运行才放行「复制给 Muse 的话」。
        self._agent_probe = agent_probe
        self._agent_running = info.get("agent_running")
        if not isinstance(self._agent_running, bool):
            self._agent_running = None
        self.result = {"start": False, "autostart": False,
                       "wizard_done": False,
                       "bind_host": info.get("bind_host", ""),
                       "workspace": info["allowed_roots"][0]}
        self._agent_probe_done.connect(self._on_agent_probe)
        self._tailscale_done.connect(self._on_tailscale_detected)
        self.setWindowTitle(_tr("wiz.title"))
        self.resize(820, 560)
        self.setMinimumSize(720, 500)
        self.setStyleSheet(DARK_STYLE if dark else STYLE)

        root = QWidget()
        root.setObjectName("root")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(root)
        cols = QHBoxLayout(root)
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(0)

        nav = QFrame()
        nav.setObjectName("nav")
        nav.setFixedWidth(208)
        nlay = QVBoxLayout(nav)
        nlay.setContentsMargins(18, 26, 18, 18)
        nlay.setSpacing(6)
        nlay.addWidget(_label("Muse PC Suite", "brand"))
        nlay.addWidget(_label(_tr("wiz.brand_sub"), "brandSub"))
        nlay.addSpacing(18)
        self.step_btns = []
        for i, key in enumerate(_STEP_KEYS):
            name = _tr(key)
            btn = QPushButton(f"{i + 1}  {name}")
            btn.setObjectName("stepBtn")
            btn.setCheckable(True)
            btn.setEnabled(False)  # 只作进度指示，不跳步
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setAccessibleName(_tr("wiz.step_a11y", n=i + 1, name=name))
            nlay.addWidget(btn)
            self.step_btns.append(btn)
        nlay.addStretch(1)
        cols.addWidget(nav)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.stack = QStackedWidget()
        for build in (self._p_welcome, self._p_workspace, self._p_permissions,
                      self._p_tailscale, self._p_connect, self._p_done):
            self.stack.addWidget(build())
        right.addWidget(self.stack, 1)

        bar = QHBoxLayout()
        bar.setContentsMargins(36, 10, 36, 24)
        bar.setSpacing(12)
        self.btn_back = QPushButton(_tr("wiz.back"))
        self.btn_back.setObjectName("btn")
        self.btn_back.setAccessibleName(_tr("wiz.back"))
        self.btn_back.clicked.connect(lambda: self._go(self.stack.currentIndex() - 1))
        bar.addWidget(self.btn_back)
        bar.addStretch(1)
        self.btn_skip = QPushButton(_tr("wiz.skip"))
        self.btn_skip.setObjectName("btn")
        self.btn_skip.setAccessibleName(_tr("wiz.skip"))
        self.btn_skip.clicked.connect(self._finish_skip)
        bar.addWidget(self.btn_skip)
        self.btn_next = QPushButton(_tr("wiz.next"))
        self.btn_next.setObjectName("primaryBtn")
        self.btn_next.setAccessibleName(_tr("wiz.next"))
        self.btn_next.clicked.connect(self._next)
        bar.addWidget(self.btn_next)
        right.addLayout(bar)
        cols.addLayout(right, 1)
        self._pair_timer = QTimer(self)
        self._pair_timer.timeout.connect(lambda: self._pairing_tick())
        self._pair_timer.start(1000)
        self._pairing_tick()
        self._sync_copy_gate()
        if self._agent_running is None:
            self._probe_agent_async()
        self._go(0)

    # ---------- 六步页面 ----------
    def _p_welcome(self):
        page, lay = _page(_tr("wiz.welcome_title"), _tr("wiz.welcome_sub"))
        card, clay = _card(_tr("wiz.welcome_card"),
                           _tr("wiz.welcome_card_desc"))
        lay.addWidget(card)
        card2, _ = _card(_tr("wiz.welcome_card2"),
                         _tr("wiz.welcome_card2_desc"))
        lay.addWidget(card2)
        lay.addStretch(1)
        return page

    def _p_workspace(self):
        page, lay = _page(_tr("wiz.workspace_title"),
                          _tr("wiz.workspace_sub"))
        card, clay = _card(_tr("wiz.workspace_card"))
        self.ws_label = _label(self.result["workspace"], "mono")
        clay.addWidget(self.ws_label)
        row = QHBoxLayout()
        btn = QPushButton(_tr("wiz.workspace_change"))
        btn.setObjectName("btn")
        btn.setAccessibleName(_tr("wiz.workspace_change"))
        btn.clicked.connect(self._pick_workspace)
        row.addWidget(btn)
        row.addStretch(1)
        clay.addLayout(row)
        lay.addWidget(card)
        lay.addWidget(_label(_tr("wiz.workspace_hint"), "subtitle"))
        lay.addStretch(1)
        return page

    def _p_permissions(self):
        page, lay = _page(_tr("wiz.perm_title"), _tr("wiz.perm_sub"))
        rows = [(_tr("wiz.perm_read"), _tr("wiz.on"), True,
                 _tr("wiz.perm_read_desc")),
                (_tr("wiz.perm_write"), _tr("wiz.off"), False,
                 _tr("wiz.perm_write_desc")),
                (_tr("wiz.perm_shell"), _tr("wiz.off"), False,
                 _tr("wiz.perm_shell_desc")),
                (_tr("wiz.perm_gui"), _tr("wiz.off"), False,
                 _tr("wiz.perm_gui_desc")),
                (_tr("wiz.perm_unsafe"), _tr("wiz.off"), False,
                 _tr("wiz.perm_unsafe_desc"))]
        card = QFrame()
        card.setObjectName("card")
        clay = QVBoxLayout(card)
        clay.setContentsMargins(18, 8, 18, 8)
        clay.setSpacing(0)
        for i, (name, state, on, desc) in enumerate(rows):
            row = QHBoxLayout()
            row.setContentsMargins(0, 10, 0, 10)
            row.setSpacing(12)
            texts = QVBoxLayout()
            texts.setSpacing(2)
            texts.addWidget(_label(name, "cardTitle"))
            texts.addWidget(_label(desc, "cardDesc"))
            row.addLayout(texts, 1)
            row.addWidget(_label(state, "pillOn" if on else "pillOff",
                                 wrap=False), alignment=Qt.AlignVCenter)
            clay.addLayout(row)
            if i < len(rows) - 1:
                line = QFrame()
                line.setFixedHeight(1)
                line.setObjectName("divider")  # 深浅色由样式表 #divider 决定
                clay.addWidget(line)
        lay.addWidget(card)
        acl = self.info.get("acl") or {}
        if acl.get("applicable"):
            lay.addWidget(_label(
                _tr("wiz.acl_tightened" if acl.get("tightened")
                    else "wiz.acl_not_tightened"), "subtitle"))
        lay.addStretch(1)
        return page

    def _p_tailscale(self):
        page, lay = _page(_tr("wiz.ts_title"), _tr("wiz.ts_sub"))
        self.ts_box = QVBoxLayout()
        self.ts_box.setSpacing(14)
        lay.addLayout(self.ts_box)
        self._render_tailscale(self.info["tailscale"])
        row = QHBoxLayout()
        row.setSpacing(12)
        self.ts_detect_btn = QPushButton(_tr("wiz.detect_again"))
        self.ts_detect_btn.setObjectName("btn")
        self.ts_detect_btn.setAccessibleName(_tr("wiz.detect_again"))
        self.ts_detect_btn.clicked.connect(self._detect_tailscale_async)
        row.addWidget(self.ts_detect_btn)
        row.addStretch(1)
        lay.addLayout(row)
        self.ts_feedback = _label("", "cardDesc")
        lay.addWidget(self.ts_feedback)
        lay.addStretch(1)
        return page

    def _render_tailscale(self, ts):
        while self.ts_box.count():
            item = self.ts_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if ts.get("ip"):
            card, clay = _card(_tr("wiz.ts_connected"),
                               _tr("wiz.ts_address", ip=ts["ip"]))
            clay.addWidget(_label(_tr("wiz.ts_ready"), "pillOn", wrap=False),
                           alignment=Qt.AlignLeft)
        elif ts.get("installed"):
            card, clay = _card(_tr("wiz.ts_installed"),
                               _tr("wiz.ts_installed_desc"))
            clay.addWidget(_label(_tr("wiz.ts_waiting"), "pillOff",
                                  wrap=False),
                           alignment=Qt.AlignLeft)
        else:
            card, clay = _card(_tr("wiz.ts_missing"),
                               _tr("wiz.ts_missing_desc"))
            clay.addWidget(_label(_tr("wiz.ts_not_installed"), "pillOff",
                                  wrap=False),
                           alignment=Qt.AlignLeft)
        self.ts_box.addWidget(card)

    def _detect_tailscale_async(self):
        self.ts_detect_btn.setEnabled(False)
        self.ts_feedback.setText(_tr("wiz.ts_detecting"))

        def _run():
            try:
                ts = first_run.detect_tailscale()
            except Exception:
                ts = None
            try:
                self._tailscale_done.emit(ts)
            except RuntimeError:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _on_tailscale_detected(self, ts):
        self.ts_detect_btn.setEnabled(True)
        if not isinstance(ts, dict):
            self.ts_feedback.setText(_tr("wiz.ts_detect_failed"))
            return
        self.info["tailscale"] = ts
        self._render_tailscale(ts)
        ip = ts.get("ip")
        if ip:
            self._apply_bind(ip)
        elif ts.get("installed"):
            self.ts_feedback.setText(_tr("wiz.ts_no_ip"))
        else:
            self.ts_feedback.setText(_tr("wiz.ts_not_found"))

    def _apply_bind(self, ip):
        """改绑到 Tailscale 内网地址：写 config bind_host（代理启动时
        按新地址监听），同步连接页地址；写失败明说，不假报。"""
        port = self.info.get("port") or 8101
        self.info["bind_host"] = ip
        self.info["address"] = f"http://{ip}:{port}"
        self.result["bind_host"] = ip
        if self.address_label is not None:
            self.address_label.setText(self.info["address"])
        config_file = self.info.get("config_file")
        if not config_file or not os.path.exists(config_file):
            self.ts_feedback.setText(_tr("wiz.ts_bound_pending", ip=ip))
            return
        try:
            with open(config_file, encoding="utf-8") as f:
                cfg = json.load(f)
            cfg["bind_host"] = ip
            tmp = config_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            os.replace(tmp, config_file)
            self.ts_feedback.setText(_tr("wiz.ts_bound", ip=ip))
        except Exception:
            self.ts_feedback.setText(_tr("wiz.ts_bind_failed", ip=ip))

    def _p_connect(self):
        page, lay = _page(_tr("wiz.connect_title"), _tr("wiz.connect_sub"))
        self.copy_feedback = _label("", "cardDesc")
        # 配对码卡放最前：最小窗口下也必须在可视区，不被裁掉
        code = self._pair_code
        if code:
            card2, clay2 = _card(_tr("wiz.code_card"),
                                 _tr("wiz.code_card_desc"))
            row2 = QHBoxLayout()
            row2.setSpacing(12)
            self.pair_code_label = _label(code, "pairCode", wrap=False)
            row2.addWidget(self.pair_code_label, 1)
            row2.addWidget(_copy_button(_tr("wiz.copy_code"),
                                        lambda: self._pair_code or "",
                                        feedback=self.copy_feedback),
                           alignment=Qt.AlignVCenter)
            clay2.addLayout(row2)
            self.pair_countdown_label = _label("", "cardDesc")
            clay2.addWidget(self.pair_countdown_label)
        else:
            card2, clay2 = _card(_tr("wiz.code_none_card"),
                                 _tr("wiz.code_none_desc"))
        lay.addWidget(card2)
        main_btn = _copy_button(
            _tr("wiz.copy_for_claude"),
            lambda: pairing_message(self.info["address"],
                                    self._pair_code or ""),
            primary=True, feedback=self.copy_feedback)
        self.pair_main_btn = main_btn
        lay.addWidget(main_btn, alignment=Qt.AlignLeft)
        lay.addWidget(self.copy_feedback)
        card, clay = _card(_tr("wiz.address_card"))
        row = QHBoxLayout()
        row.setSpacing(12)
        self.address_label = _label(self.info["address"], "mono")
        row.addWidget(self.address_label, 1)
        row.addWidget(_copy_button(_tr("wiz.copy_address"),
                                   lambda: self.info["address"],
                                   feedback=self.copy_feedback))
        clay.addLayout(row)
        lay.addWidget(card)
        card3, clay3 = _card(_tr("wiz.connector_card"),
                             _tr("wiz.connector_desc"))
        self.connector_copy_btn = _copy_button(
            _tr("wiz.copy_connector"),
            lambda: connector_message(
                self.info["address"].rstrip("/") + "/mcp", "off"),
            feedback=self.copy_feedback)
        clay3.addWidget(self.connector_copy_btn, alignment=Qt.AlignLeft)
        lay.addWidget(card3)
        lay.addStretch(1)
        return page

    # ---------- 代理时序门控 ----------
    def _probe_agent_async(self):
        address = self.info.get("address", "")

        def _run():
            ok = False
            try:
                if self._agent_probe is not None:
                    ok = bool(self._agent_probe(address))
                else:
                    import urllib.request
                    with urllib.request.urlopen(
                            address.rstrip("/") + "/health",
                            timeout=2) as resp:
                        ok = resp.status == 200
            except Exception:
                ok = False
            try:
                self._agent_probe_done.emit(ok)
            except RuntimeError:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _on_agent_probe(self, running):
        self._agent_running = bool(running)
        self._sync_copy_gate()

    def _sync_copy_gate(self):
        """代理未启动时不让发配对话术：复制按钮禁用并说明时序；
        代理已运行（重开引导）才放行。"""
        ready = self._agent_running is True and bool(self._pair_code)
        if self.pair_main_btn is not None:
            self.pair_main_btn.setEnabled(ready)
        if self.connector_copy_btn is not None:
            self.connector_copy_btn.setEnabled(
                self._agent_running is True)
        feedback = getattr(self, "copy_feedback", None)
        if feedback is None:
            return
        if not self._pair_code:
            text = _tr("wiz.gate_no_code")
        elif self._agent_running is None:
            text = _tr("wiz.gate_checking")
        elif not self._agent_running:
            text = _tr("wiz.gate_not_running")
        else:
            text = _tr("wiz.gate_ready")
        # 不覆盖复制成功/配对码已刷新等一次性反馈
        if feedback.text() in ("", getattr(self, "_gate_text", "")):
            feedback.setText(text)
        self._gate_text = text

    # ---------- 配对码倒计时 / 过期自动刷新 ----------
    def _pending_pairing_count(self):
        data_dir = self.info.get("data_dir")
        if not data_dir:
            return 0
        try:
            return first_run.pairing_pending_count(data_dir)
        except Exception:
            return 0

    def _mint_pairing_code(self):
        if self._pairing_refresher is not None:
            return self._pairing_refresher()
        data_dir = self.info.get("data_dir")
        if not data_dir:
            return None, None
        return first_run.create_pairing_code(data_dir)

    def _pairing_tick(self, now=None):
        """每秒更新倒计时；过期自动换新码（旧码立即失效）。

        待确认期间冻结不刷新，避免打断认领；认领被消耗且请求处理完后
        自动生成新码。复制按钮读当前状态，刷新后复制到的就是新码。
        """
        if not self._pair_code and not self._pair_consumed:
            return
        now = self._clock() if now is None else now
        pending = self._pending_pairing_count()
        if pending:
            self._pair_consumed = True
        decision = pairing_refresh_decision(
            bool(self._pair_code), self._pair_expires, now, pending,
            consumed=self._pair_consumed)
        if decision == "hold":
            if self.pair_countdown_label is not None:
                self.pair_countdown_label.setText(_tr("wiz.pair_hold"))
            return
        if decision == "refresh":
            code, expires = self._mint_pairing_code()
            if code:
                self._pair_code = code
                self._pair_expires = expires
                self._pair_consumed = False
                self.info["pairing_code"] = code
                self.info["pairing_expires"] = expires
                if self.pair_code_label is not None:
                    self.pair_code_label.setText(code)
                self._sync_copy_gate()
                if getattr(self, "copy_feedback", None) is not None:
                    self.copy_feedback.setText(_tr("wiz.code_refreshed"))
            elif getattr(self, "copy_feedback", None) is not None:
                self.copy_feedback.setText(_tr("wiz.code_refresh_failed"))
                return
        if self.pair_countdown_label is not None:
            self.pair_countdown_label.setText(
                format_pairing_countdown(self._pair_expires, now))

    def _p_done(self):
        page, lay = _page(_tr("wiz.done_title"), _tr("wiz.done_sub"))
        card, clay = _card(_tr("wiz.autostart_card"),
                           _tr("wiz.autostart_desc"))
        self.auto_check = QCheckBox(_tr("wiz.autostart"))
        self.auto_check.setAccessibleName(_tr("wiz.autostart"))
        clay.addWidget(self.auto_check)
        lay.addWidget(card)
        lay.addWidget(_label(_tr("wiz.done_hint"), "subtitle"))
        lay.addStretch(1)
        return page

    # ---------- 导航 ----------
    def _pick_workspace(self):
        picked = QFileDialog.getExistingDirectory(
            self, _tr("wiz.workspace_pick"), self.result["workspace"])
        if picked:
            self.result["workspace"] = picked
            self.ws_label.setText(picked)

    def _go(self, idx):
        idx = max(0, min(idx, len(STEPS) - 1))
        self.stack.setCurrentIndex(idx)
        for i, btn in enumerate(self.step_btns):
            btn.setChecked(i == idx)
        self.btn_back.setEnabled(idx > 0)
        self.btn_next.setText(_tr("wiz.start") if idx == len(STEPS) - 1
                              else _tr("wiz.next"))
        self.btn_next.setAccessibleName(self.btn_next.text())
        self.btn_skip.setVisible(idx < len(STEPS) - 1)

    def _write_wizard_marker(self, done, skipped):
        """wizard_done 标记落 data_dir：控制中心设置页据此显示
        引导状态并提供重开入口，「稍后再说」可恢复不丢失。"""
        self.result["wizard_done"] = bool(done)
        data_dir = self.info.get("data_dir")
        if not data_dir:
            return
        try:
            os.makedirs(data_dir, exist_ok=True)
            path = os.path.join(data_dir, "wizard_done.json")
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"wizard_done": bool(done),
                           "skipped": bool(skipped),
                           "updated_at": int(time.time())}, f,
                          ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            pass  # 标记写失败不阻塞引导本身，设置页仍有重开入口

    def _next(self):
        idx = self.stack.currentIndex()
        if idx == len(STEPS) - 1:
            self.result["start"] = True
            self.result["autostart"] = self.auto_check.isChecked()
            self._write_wizard_marker(done=True, skipped=False)
            self.close()
        else:
            self._go(idx + 1)

    def _finish_skip(self):
        # 稍后再说：不启动，配置已按安全默认落盘；写标记，
        # 控制中心设置页可重新打开引导继续，不会永不再来
        self.result["start"] = False
        self._write_wizard_marker(done=False, skipped=True)
        self.close()


def _dark_from_settings(info):
    """深色跟随控制中心：环境变量优先，其次中心 settings.json 的
    dark_mode（持久化），都没有用浅色。"""
    env = os.environ.get("MUSE_PC_SUITE_DARK")
    if env in ("0", "1"):
        return env == "1"
    candidates = [os.environ.get("MUSE_PC_SETTINGS_FILE") or ""]
    data_dir = (info or {}).get("data_dir") or ""
    if data_dir:
        candidates.append(os.path.join(data_dir, "settings.json"))
        candidates.append(os.path.join(data_dir, "..", "pc-center",
                                       "settings.json"))
    for path in candidates:
        if not path:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict) and "dark_mode" in saved:
                return saved["dark_mode"] is True
        except Exception:
            continue
    return False


def _language_from_settings(info):
    """语言跟随控制中心：环境变量优先，其次中心 settings.json 的
    language（auto/zh/en），都没有跟随系统、认不出用中文。"""
    env = os.environ.get("MUSE_PC_SUITE_LANG")
    if env in ("auto", "zh", "en"):
        return env
    candidates = [os.environ.get("MUSE_PC_SETTINGS_FILE") or ""]
    data_dir = (info or {}).get("data_dir") or ""
    if data_dir:
        candidates.append(os.path.join(data_dir, "settings.json"))
        candidates.append(os.path.join(data_dir, "..", "pc-center",
                                       "settings.json"))
    for path in candidates:
        if not path:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict) and saved.get("language") in (
                    "auto", "zh", "en"):
                return saved["language"]
        except Exception:
            continue
    return "auto"


def show_wizard_qt(info, exe_path=None):
    """跑 Qt 向导，返回 result dict。无显示环境时由调用方降级。"""
    app = QApplication.instance() or QApplication(sys.argv)
    wiz = Wizard(info, exe_path=exe_path, dark=_dark_from_settings(info),
                 language=_language_from_settings(info))
    wiz.show()
    app.exec()
    return wiz.result
