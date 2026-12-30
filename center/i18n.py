"""界面多语言：中英双语翻译表 + 当前语言状态（无 Qt 依赖）。

文案一律抽到 TRANSLATIONS（key -> {"zh": ..., "en": ...}），业务代码
只写 tr("key", name=...)，动态拼接用 {name} 占位，不散落硬编码。
缺译（en 缺失/为空）回退中文；key 不存在回退 key 本身，方便发现漏抽。
语言偏好 auto/zh/en：auto 按系统语言判定（zh* -> 中文，en* -> English，
其它回退中文）；偏好持久化在 settings.json 的 language 字段
（data.load_settings/save_settings），切换后控制中心即时重建界面。
向导在 agent 包内无法 import 本模块，wizard_qt.py 内有一份镜像表
（与样式镜像同一规矩，改文案两处同步，测试锁共享 key）。
"""
import locale
import os

SUPPORTED = ("zh", "en")
PREFS = ("auto", "zh", "en")

_pref = "auto"
_lang = "zh"


def system_language(env=None, locale_name=None):
    """系统语言判定：环境变量优先，其次 locale；认不出回退中文。"""
    env = os.environ if env is None else env
    candidates = [env.get("MUSE_PC_SUITE_LANG"), env.get("LC_ALL"),
                  env.get("LC_MESSAGES"), env.get("LANG"),
                  env.get("LANGUAGE")]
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
        # POSIX/C 等无语言信息的值不算判定，继续看下一个候选
        if text not in ("c", "posix", "c.utf_8", "c.utf8"):
            return "zh"  # 其它语言暂无翻译，回退中文
    return "zh"


def resolve(pref, **kw):
    if pref in SUPPORTED:
        return pref
    return system_language(**kw)


def set_language(pref):
    """设置语言偏好（auto/zh/en），返回实际生效语言 zh/en。"""
    global _pref, _lang
    _pref = pref if pref in PREFS else "auto"
    _lang = resolve(_pref)
    return _lang


def preference():
    return _pref


def language():
    return _lang


def tr(key, **fmt):
    entry = TRANSLATIONS.get(key)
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


TRANSLATIONS = {
    # ---- 通用 / 导航 ----
    "app.title": _t("Muse PC 控制中心", "Muse PC Control Center"),
    "app.brand": _t("Muse PC\n控制中心", "Muse PC\nControl Center"),
    "app.brand_sub": _t("本地执行层", "Local execution layer"),
    "nav.overview": _t("总览", "Overview"),
    "nav.projects": _t("项目", "Projects"),
    "nav.permissions": _t("权限", "Permissions"),
    "nav.actions": _t("动作", "Actions"),
    "nav.settings": _t("设置", "Settings"),
    "common.on": _t("开", "On"),
    "common.off": _t("关", "Off"),
    "common.unknown": _t("—", "—"),
    "common.open": _t("打开", "Open"),
    "common.cancel": _t("取消", "Cancel"),
    "common.close": _t("关闭", "Close"),
    "common.delete": _t("删除", "Delete"),
    "common.remove": _t("移除", "Remove"),
    "common.restart": _t("重启", "Restart"),
    "common.search": _t("搜索", "Search"),
    "common.copied": _t("已复制", "Copied"),
    "common.copy_failed": _t("复制失败", "Copy failed"),
    "common.copy_failed_manual": _t(
        "复制失败，请手动选中上面的文字复制。",
        "Copy failed. Select the text above and copy it manually."),
    "common.copy_done_send": _t(
        "已复制，粘贴发给 Muse 就行，记得 10 分钟内发送。",
        "Copied. Paste it to Muse within 10 minutes."),
    "common.name_label": _t("名称：", "Name:"),
    "common.unnamed": _t("未命名", "Untitled"),
    "overall.checking": _t("● 检测中", "● Checking"),
    "overall.ok": _t("● 全部正常", "● All normal"),
    "overall.ok_pending": _t("● 全部正常 · {n} 个待确认",
                             "● All normal · {n} awaiting confirmation"),
    "overall.offline": _t("● 代理离线，自动拉起中",
                          "● Agent offline, restarting automatically"),
    "overall.auth_failed": _t("● 代理在线，但密钥不对（检查密钥文件）",
                              "● Agent online, but the key is wrong "
                              "(check the key file)"),
    "overall.stop_hint": _t("Ctrl+. 紧急停止", "Ctrl+. Emergency stop"),
    "tray.open": _t("打开控制中心", "Open Control Center"),
    "tray.quit": _t("退出", "Quit"),
    "tray.pending": _t("Muse PC 控制中心 · {n} 个动作待确认",
                       "Muse PC Control Center · {n} actions awaiting confirmation"),
    "tray.confirm_title": _t("Muse 有动作待你确认",
                             "Muse has an action awaiting your confirmation"),
    "tray.confirm_more": _t("（共 {n} 个待确认）",
                            " ({n} awaiting confirmation)"),
    "tray.pairing": _t("有 Muse 请求配对，请在动作页确认",
                       "A Muse is requesting pairing. Confirm on the Actions page."),
    # ---- 总览 ----
    "overview.banner_stopped": _t(
        "⛔ 紧急停止中（双 Esc 触发），动作已冻结",
        "⛔ Emergency stop active, actions are frozen"),
    "overview.shortcuts": _t("快捷入口", "Shortcuts"),
    "overview.scan_add": _t("扫描添加", "Scan & add"),
    "overview.scan_add_tip": _t("自动扫描已装软件，勾选加入",
                                "Scan installed apps and pick which to add"),
    "overview.manual_add": _t("＋ 手动添加", "+ Add manually"),
    "overview.manual_add_tip": _t("自己选 exe、文件或文件夹添加",
                                  "Pick an exe, file, or folder yourself"),
    "overview.no_shortcuts": _t("还没有快捷入口", "No shortcuts yet"),
    "overview.no_shortcuts_desc": _t(
        "点右上「扫描添加」勾选已装软件，或「＋ 手动添加」自己选，"
        "一键打开。例如微信开发者工具、你的项目文件夹、常用软件。",
        "Use \"Scan & add\" at the top right to pick installed apps, or "
        "\"+ Add manually\" to choose your own, then open them in one click. "
        "For example WeChat DevTools, your project folders, or everyday apps."),
    "overview.file_search": _t("文件搜索", "File search"),
    "overview.file_search_hint": _t("搜白名单目录里的文件名，如 报告 / .py",
                                    "Search file names in allowlisted folders, e.g. report / .py"),
    "overview.search_empty": _t("输入文件名关键词再搜。",
                                "Enter a file name keyword first."),
    "overview.search_failed": _t(
        "搜索失败：代理没响应，确认代理在线后重试。",
        "Search failed: the agent did not respond. Check it is online and retry."),
    "overview.search_none": _t(
        "没找到。换个关键词，或确认文件在白名单目录里。",
        "Nothing found. Try another keyword, or check the file is in an allowlisted folder."),
    "overview.open_folder": _t("打开所在文件夹", "Open containing folder"),
    "overview.health": _t("电脑健康", "PC health"),
    "overview.metrics": _t("代理延迟 {lat}ms · 今日动作 {n}",
                           "Agent latency {lat} ms · {n} actions today"),
    "overview.metrics_offline": _t(
        "代理离线 · 今日动作 {n}（自动拉起中，恢复后自动刷新）",
        "Agent offline · {n} actions today (restarting automatically)"),
    "service.agent_desc": _t("命令 · 文件 · 截图 · OCR\n端口 {port}",
                             "Commands · Files · Screenshots · OCR\nPort {port}"),
    "service.flaui": _t("FlaUI 桥", "FlaUI bridge"),
    "service.flaui_desc": _t("GUI 操作 · UIA 树\n端口 {port}",
                             "GUI control · UIA tree\nPort {port}"),
    "service.apollo": _t("Apollo 串流", "Apollo streaming"),
    "service.apollo_desc": _t("平板串流 · 虚拟屏",
                              "Tablet streaming · Virtual display"),
    "service.wechat": _t("微信开发者工具", "WeChat DevTools"),
    "service.wechat_desc": _t("小程序模拟器 · 云函数",
                              "Mini-program simulator · Cloud functions"),
    "service.running": _t("运行中", "Running"),
    "service.running_v": _t("运行中 v{version}", "Running v{version}"),
    "service.offline": _t("离线", "Offline"),
    "service.not_running": _t("未运行", "Not running"),
    "service.checking": _t("检测中", "Checking"),
    "service.checking_dots": _t("检测中…", "Checking…"),
    "health.cpu": _t("CPU", "CPU"),
    "health.memory": _t("内存", "Memory"),
    "health.c_free": _t("C 盘剩余", "C: free"),
    "health.e_free": _t("E 盘剩余", "E: free"),
    "health.devtools": _t("开发者工具", "DevTools"),
    "health.top": _t("占用最高", "Top process"),
    "health.no_data": _t("暂无数据", "No data"),
    "overview.open_failed": _t("打不开：{path} 不存在或已被移动。",
                               "Cannot open: {path} does not exist or was moved."),
    "overview.open_project_failed": _t(
        "打不开「{name}」：{path} 不存在或已被移动，可删除这个入口后重新添加。",
        "Cannot open \"{name}\": {path} does not exist or was moved. "
        "Delete this shortcut and add it again."),
    "overview.save_failed": _t(
        "保存失败：入口列表写不进去，检查目录权限后重试。",
        "Save failed: the shortcut list could not be written. "
        "Check folder permissions and retry."),
    "shortcut.pick_file": _t("选择应用或文件（选文件夹请取消后用项目页添加）",
                             "Choose an app or file (cancel and use Projects for folders)"),
    "shortcut.file_filter": _t("程序 (*.exe *.bat *.cmd *.lnk);;所有文件 (*)",
                               "Programs (*.exe *.bat *.cmd *.lnk);;All files (*)"),
    "shortcut.pick_folder": _t("选择文件夹或项目目录",
                               "Choose a folder or project directory"),
    "shortcut.name_title": _t("入口名称", "Shortcut name"),
    "shortcut.delete_title": _t("删除快捷入口？", "Delete shortcut?"),
    "shortcut.delete_body": _t(
        "删除「{name}」入口？只删入口，不删文件本身，之后可重新添加。",
        "Delete the \"{name}\" shortcut? Only the shortcut is removed, "
        "not the file itself. You can add it again later."),
    "shortcut.this": _t("这个入口", "this shortcut"),
    "shortcut.kind_app": _t("应用", "App"),
    "shortcut.kind_folder": _t("文件夹", "Folder"),
    "shortcut.kind_miniapp": _t("小程序", "Mini program"),
    "shortcut.kind_file": _t("文件", "File"),
    "shortcut.kind_entry": _t("入口", "Shortcut"),
    "shortcut.move_up": _t("上移，调整顺序", "Move up to reorder"),
    "shortcut.move_down": _t("下移，调整顺序", "Move down to reorder"),
    # ---- 项目 ----
    "projects.add": _t("＋ 添加项目", "+ Add project"),
    "projects.empty": _t(
        "还没有项目。点下方「添加项目」，把常用文件夹加进来，一键打开。",
        "No projects yet. Use \"Add project\" below to add folders you use often."),
    "projects.folder": _t("文件夹", "Folder"),
    "projects.pick": _t("选择项目文件夹", "Choose a project folder"),
    "projects.name_title": _t("项目名称", "Project name"),
    # ---- 设备名（新功能） ----
    "device.title": _t("这台设备", "This device"),
    "device.name": _t("设备名：{name}", "Device name: {name}"),
    "device.rename": _t("改名", "Rename"),
    "device.rename_title": _t("设备改名", "Rename device"),
    "device.rename_label": _t("新设备名：", "New device name:"),
    "device.renamed": _t("设备名已改为「{name}」。",
                         "Device renamed to \"{name}\"."),
    "device.rename_failed": _t(
        "改名失败：代理没响应或后端暂未支持改名，设备名未改变。",
        "Rename failed: the agent did not respond or the backend does not "
        "support renaming yet. The name was not changed."),
    "device.local_fallback": _t(
        "后端暂未返回设备名，先显示本机名；代理在线后会自动更新。",
        "The backend has not returned a device name yet, so the local PC "
        "name is shown. It updates automatically when the agent is online."),
    "device.empty_name": _t("设备名不能为空。", "Device name cannot be empty."),
    # ---- 权限 ----
    "perm.read": _t("读取 / 截图 / OCR", "Read / screenshots / OCR"),
    "perm.write": _t("写文件（白名单目录内）", "Write files (allowlisted folders)"),
    "perm.shell": _t("Shell 命令", "Shell commands"),
    "perm.gui": _t("GUI 操作", "GUI control"),
    "perm.unsafe": _t("Unsafe（高风险动作，开启后逐次确认）",
                      "Unsafe (high-risk actions, confirmed one by one)"),
    "perm.label_read": _t("读取", "Read"),
    "perm.label_write": _t("写文件", "Write files"),
    "perm.label_shell": _t("Shell 命令", "Shell commands"),
    "perm.label_gui": _t("GUI 操作", "GUI control"),
    "perm.label_unsafe": _t("Unsafe 高风险动作", "Unsafe high-risk actions"),
    "perm.freeze_all": _t("一键全停", "Stop everything"),
    "perm.rotate_key": _t("轮换密钥", "Rotate key"),
    "perm.roots": _t("白名单目录", "Allowlisted folders"),
    "perm.roots_desc": _t(
        "Muse 只能碰这些目录里的文件。添加目录等于扩大它的可达范围，"
        "请只加专门的工作目录，不要加整个磁盘或个人资料夹。改动立即生效。",
        "Muse can only touch files in these folders. Adding a folder widens "
        "its reach: add dedicated work folders only, not a whole drive or "
        "personal folders. Changes take effect immediately."),
    "perm.roots_offline": _t(
        "代理离线，读不到当前白名单。代理在线后这里会显示，也能在这里调整。",
        "Agent offline, so the current allowlist cannot be read. It will "
        "appear here, and can be changed here, once the agent is online."),
    "perm.add_root": _t("＋ 添加白名单目录", "+ Add allowlisted folder"),
    "perm.keep_one_root": _t("至少保留一个白名单目录",
                             "Keep at least one allowlisted folder"),
    "perm.keep_one_root_msg": _t("至少保留一个白名单目录。",
                                 "Keep at least one allowlisted folder."),
    "perm.root_exists": _t("这个目录已经在白名单里了。",
                           "This folder is already allowlisted."),
    "perm.pick_root": _t("选择要加入白名单的目录",
                         "Choose a folder to allowlist"),
    "perm.root_broad_warn": _t(
        "这是整个磁盘/个人主目录，范围非常大，强烈不建议。",
        "This is a whole drive or your home folder, a very wide scope. "
        "Strongly not recommended."),
    "perm.add_root_title": _t("把目录加入白名单？", "Allowlist this folder?"),
    "perm.add_root_body": _t(
        "Muse 将能读取（开启写权限后还能修改）这个目录及子目录里的文件：\n"
        "{folder}\n{warn}确认添加吗？",
        "Muse will be able to read (and, with write permission on, modify) "
        "files in this folder and its subfolders:\n{folder}\n{warn}Add it?"),
    "perm.add_root_cancelled": _t("已取消，白名单未改变。",
                                  "Cancelled. The allowlist was not changed."),
    "perm.root_added": _t("已添加 {folder}，立即生效。",
                          "Added {folder}, effective immediately."),
    "perm.remove_root_title": _t("移出白名单？", "Remove from allowlist?"),
    "perm.remove_root_body": _t(
        "移出后 Muse 立即碰不到这个目录：\n{root}\n确认移出吗？",
        "Muse will immediately lose access to this folder:\n{root}\nRemove it?"),
    "perm.root_removed": _t("已移出 {root}，立即生效。",
                            "Removed {root}, effective immediately."),
    "perm.tokens": _t("Muse 令牌", "Muse tokens"),
    "perm.tokens_desc": _t(
        "每个 Muse 一把独立令牌、独立权限；停用可恢复，撤销不可恢复，"
        "轮换后旧令牌立即失效。",
        "Each Muse has its own token and permissions. Disabling is "
        "reversible, revoking is not, and rotating invalidates the old "
        "token immediately."),
    "perm.tokens_unreadable": _t(
        "读不到令牌列表：代理离线或未启用绑定令牌。这不代表没有令牌，"
        "代理在线后会自动刷新。",
        "Cannot read the token list: the agent is offline or bound tokens "
        "are not enabled. This does not mean there are no tokens; it "
        "refreshes automatically when the agent is online."),
    "perm.tokens_empty": _t(
        "暂无令牌。在设置页生成配对码，配对成功后令牌会出现在这里。",
        "No tokens yet. Generate a pairing code on the Settings page; "
        "after pairing, the token appears here."),
    "perm.token_perms": _t("权限：{perms}", "Permissions: {perms}"),
    "perm.token_perms_global": _t("权限：跟随全局",
                                  "Permissions: follows global settings"),
    "perm.token_revoked": _t("已撤销", "Revoked"),
    "perm.token_enabled": _t("启用中", "Enabled"),
    "perm.token_disabled": _t("已停用", "Disabled"),
    "perm.token_disable": _t("停用", "Disable"),
    "perm.token_enable": _t("启用", "Enable"),
    "perm.token_rotate": _t("轮换", "Rotate"),
    "perm.token_revoke": _t("撤销", "Revoke"),
    "perm.token_state_changed": _t("令牌「{name}」已{state}。",
                                   "Token \"{name}\" {state}."),
    "perm.token_enabled_verb": _t("启用", "enabled"),
    "perm.token_disabled_verb": _t("停用", "disabled"),
    "perm.token_state_failed": _t(
        "{state}失败：代理没响应，令牌状态未改变，确认代理在线后重试。",
        "Failed to {state}: the agent did not respond and the token state "
        "was not changed. Check the agent is online and retry."),
    "perm.token_rotate_title": _t("轮换令牌？", "Rotate token?"),
    "perm.token_rotate_body": _t(
        "轮换后「{name}」的旧令牌立即失效，对应的 Muse 要用新令牌重新接入。"
        "确认轮换吗？",
        "Rotating immediately invalidates the old token for \"{name}\"; "
        "that Muse must reconnect with the new token. Rotate it?"),
    "perm.token_rotated": _t("令牌已轮换", "Token rotated"),
    "perm.token_rotated_note": _t(
        "旧令牌已失效。新令牌只显示这一次，请通过安全录入卡片交给对应的 "
        "Muse，不要发到聊天里。",
        "The old token is invalid. The new token is shown only this once; "
        "hand it to that Muse through the secure entry card, not in chat."),
    "perm.token_rotated_no_value": _t(
        "旧令牌已失效，但代理没返回新令牌内容，请重新配对发放。",
        "The old token is invalid, but the agent did not return the new "
        "token. Pair again to issue one."),
    "perm.rotate_failed": _t("轮换失败", "Rotation failed"),
    "perm.token_rotate_failed": _t(
        "代理没响应或令牌已撤销，旧令牌状态未改变。",
        "The agent did not respond or the token was revoked; the old "
        "token state was not changed."),
    "perm.token_revoke_title": _t("撤销令牌？", "Revoke token?"),
    "perm.token_revoke_body": _t(
        "撤销「{name}」后不可恢复，对应的 Muse 立即断开，要重新配对才能再连。"
        "确认撤销吗？",
        "Revoking \"{name}\" cannot be undone; that Muse disconnects "
        "immediately and must pair again. Revoke it?"),
    "perm.token_revoked_msg": _t("令牌「{name}」已撤销。",
                                 "Token \"{name}\" revoked."),
    "perm.revoke_failed": _t("撤销失败", "Revoke failed"),
    "perm.token_revoke_failed": _t(
        "代理没响应，令牌可能仍有效，请确认代理在线后重试。",
        "The agent did not respond; the token may still be valid. "
        "Check the agent is online and retry."),
    "perm.offline_unknown": _t(
        "代理离线，权限状态未知，未做任何改动。代理在线后再开关。",
        "Agent offline, permission state unknown, nothing was changed. "
        "Toggle again once the agent is online."),
    "perm.unsafe_title": _t("开启 Unsafe？", "Turn on Unsafe?"),
    "perm.unsafe_body": _t(
        "Unsafe 是高风险动作档：开启后这类动作可以被请求，但每个动作仍要你"
        "逐次确认详情后才执行。不用时请关掉。确认开启吗？",
        "Unsafe is the high-risk tier: such actions can be requested, but "
        "each still needs your per-action confirmation before it runs. "
        "Turn it off when not needed. Turn it on?"),
    "perm.unsafe_cancelled": _t("已取消，Unsafe 保持关闭。",
                                "Cancelled. Unsafe stays off."),
    "perm.toggled": _t("{label}已{state}。", "{label} turned {state}."),
    "perm.state_on": _t("开启", "on"),
    "perm.state_off": _t("关闭", "off"),
    "perm.toggle_failed": _t(
        "开关失败：代理没响应，权限未改变，确认代理在线后重试。",
        "Toggle failed: the agent did not respond and permissions were "
        "not changed. Check the agent is online and retry."),
    "perm.freeze_title": _t("一键全停？", "Stop everything?"),
    "perm.freeze_body": _t(
        "立即关闭全部权限（读取/写文件/命令/GUI/Unsafe），Muse 将什么都"
        "做不了，直到你逐个重新开启。确认全停吗？",
        "Immediately turn off all permissions (read/write/commands/GUI/"
        "Unsafe). Muse will be able to do nothing until you turn them "
        "back on one by one. Stop everything?"),
    "perm.frozen": _t("已全停：全部权限已关闭。",
                      "Stopped: all permissions are off."),
    "perm.freeze_failed_title": _t("全停失败", "Stop failed"),
    "perm.freeze_failed": _t(
        "代理没响应，权限可能仍开启。请确认代理在线后重试，或直接退出代理进程。",
        "The agent did not respond; permissions may still be on. Check "
        "the agent is online and retry, or quit the agent process."),
    "perm.rotate_key_title": _t("轮换主密钥？", "Rotate the master key?"),
    "perm.rotate_key_body": _t(
        "轮换后旧主密钥立即作废。已配对的 Muse 用的是独立绑定凭证，"
        "不受影响。确认轮换吗？",
        "The old master key becomes invalid immediately. Paired Muses "
        "use independent bound credentials and are unaffected. Rotate it?"),
    "perm.key_rotated": _t("主密钥已轮换", "Master key rotated"),
    "perm.key_rotated_note": _t(
        "旧主密钥已作废。新主密钥只显示这一次，请妥善保存，不要发到聊天里。",
        "The old master key is invalid. The new one is shown only this "
        "once; store it safely and do not send it in chat."),
    "perm.done": _t("完成", "Done"),
    "perm.key_rotated_short": _t("密钥已轮换，旧密钥作废。",
                                 "Key rotated; the old key is invalid."),
    "perm.key_rotate_failed": _t(
        "代理没响应，旧密钥状态未改变，确认代理在线后重试。",
        "The agent did not respond; the old key state was not changed. "
        "Check the agent is online and retry."),
    "token.copy_new": _t("复制新令牌", "Copy new token"),
    "token.copied_note": _t(
        "已复制。粘贴到安全录入卡片，不要发到聊天里。",
        "Copied. Paste it into the secure entry card, not in chat."),
    "token.copy_manual": _t(
        "自动复制失败：令牌已选中，按 Ctrl+C 手动复制。",
        "Automatic copy failed: the token is selected, press Ctrl+C to copy it."),
    # ---- 动作 / 待确认 / 配对 ----
    "actions.pairing_requests": _t("配对请求", "Pairing requests"),
    "actions.pending": _t("待确认", "Awaiting confirmation"),
    "actions.pending_hint": _t(
        "确认卡聚焦时可用快捷键：Ctrl+Y 批准、Ctrl+N 拒绝。",
        "With a confirmation card focused: Ctrl+Y approves, Ctrl+N rejects."),
    "actions.audit": _t("审计记录", "Audit log"),
    "actions.audit_search_hint": _t("搜索动作（exec / gui / unsafe…）",
                                    "Search actions (exec / gui / unsafe…)"),
    "actions.confirm_unreadable": _t(
        "读不到待确认列表：代理离线。这不代表没有动作在等你确认，"
        "代理在线后会自动刷新。",
        "Cannot read the pending list: the agent is offline. This does "
        "not mean nothing is waiting; it refreshes when the agent is online."),
    "actions.confirm_empty": _t(
        "暂无待确认动作。Muse 请求写文件、跑命令等敏感动作时，会先停在"
        "这里等你看清详情再批准。",
        "No actions awaiting confirmation. When Muse requests sensitive "
        "actions such as writing files or running commands, they pause "
        "here for you to review before approving."),
    "actions.approve": _t("批准", "Approve"),
    "actions.reject": _t("拒绝", "Reject"),
    "actions.approve_a11y": _t("批准：{headline}（Ctrl+Y）",
                               "Approve: {headline} (Ctrl+Y)"),
    "actions.reject_a11y": _t("拒绝：{headline}（Ctrl+N）",
                              "Reject: {headline} (Ctrl+N)"),
    "actions.pairing_unreadable": _t(
        "读不到配对请求：代理离线。这不代表没有 Muse 在等配对，"
        "代理在线后会自动刷新。",
        "Cannot read pairing requests: the agent is offline. This does "
        "not mean no Muse is waiting to pair; it refreshes when online."),
    "actions.pairing_empty": _t(
        "暂无配对请求。在设置页生成配对码，把地址和配对码告诉你的 Muse，"
        "它提交后会出现在这里。",
        "No pairing requests. Generate a pairing code on the Settings "
        "page and give the address and code to your Muse; its request "
        "will appear here."),
    "actions.pairing_request": _t("{name} 请求配对（来自 {origin}）",
                                  "{name} requests pairing (from {origin})"),
    "actions.pairing_unknown_origin": _t("未知地址", "unknown address"),
    "actions.agree_pairing": _t("同意配对", "Approve pairing"),
    "actions.pairing_agreed_title": _t("已同意", "Approved"),
    "actions.pairing_agreed": _t(
        "已同意配对，Muse 会拿到一把可撤销的绑定凭证（不是主密钥），"
        "默认只读，其余动作逐次确认。",
        "Pairing approved. Muse receives a revocable bound credential "
        "(not the master key), read-only by default, with other actions "
        "confirmed one by one."),
    "actions.pairing_rejected": _t("已拒绝这次配对请求。",
                                   "This pairing request was rejected."),
    "actions.pairing_failed": _t(
        "处理失败：代理没响应，配对请求可能还在，确认代理在线后重试。",
        "Failed: the agent did not respond and the pairing request may "
        "still be pending. Check the agent is online and retry."),
    "actions.pairing_code_refreshed": _t(
        "配对码已刷新，请重新复制再发送。",
        "The pairing code was refreshed. Copy and send it again."),
    "actions.pairing_code_failed": _t("生成失败：{detail}",
                                      "Generation failed: {detail}"),
    "actions.agent_not_running": _t("代理未运行", "agent not running"),
    "actions.pairing_code_text": _t(
        "地址 {address}\n配对码 {code}（10 分钟有效，只能用一次）\n"
        "点「复制给 Muse 的话」粘贴发给它，它提交后到「动作」页点同意。",
        "Address {address}\nPairing code {code} (valid 10 minutes, "
        "single use)\nUse \"Copy message for Muse\", paste it to Muse, "
        "then approve on the Actions page after it submits."),
    "actions.pairing_hold": _t(
        "已提交，等待你在动作页点同意，期间不刷新配对码。",
        "Submitted. Waiting for your approval on the Actions page; "
        "the pairing code will not refresh meanwhile."),
    "actions.decided_approved": _t("已批准，动作已执行。",
                                   "Approved. The action has run."),
    "actions.decided_rejected": _t("已拒绝，动作未执行。",
                                   "Rejected. The action did not run."),
    "actions.decide_expired": _t("这个动作已过期或已被处理，未执行。",
                                 "This action expired or was already handled; it did not run."),
    "actions.decide_failed": _t(
        "处理失败：代理没响应，动作可能仍在待确认，确认代理在线后重试。",
        "Failed: the agent did not respond and the action may still be "
        "pending. Check the agent is online and retry."),
    "actions.audit_no_match": _t("没找到匹配的审计记录，换个关键词试试。",
                                 "No matching audit records. Try another keyword."),
    "actions.audit_none_no_log": _t(
        "暂无审计记录：代理还没干过活，或日志文件未生成。Muse 干活后这里会显示。",
        "No audit records yet: the agent has not done anything, or the "
        "log file does not exist yet. Muse's actions will appear here."),
    "actions.audit_none": _t("暂无审计记录，Muse 干活后这里会显示。",
                             "No audit records yet. Muse's actions will appear here."),
    # ---- Agent 派活 Beta（新功能） ----
    "agent_tasks.title": _t("Agent 派活（Beta）", "Agent tasks (Beta)"),
    "agent_tasks.beta_note": _t(
        "Beta 边界：这里只展示派活状态并让你确认/拒绝；真正执行仍走权限与"
        "逐次确认规则，不会绕过待确认。",
        "Beta boundary: this only shows task status and lets you confirm "
        "or reject. Execution still follows permissions and per-action "
        "confirmation; nothing bypasses pending confirmations."),
    "agent_tasks.empty": _t(
        "暂无派活。Muse 给这台电脑的 Agent 派活后，任务会出现在这里；"
        "需要你确认的会标明并给出确认/拒绝按钮。",
        "No agent tasks yet. When Muse assigns work to this PC's agent, "
        "tasks appear here; ones needing your confirmation are marked "
        "with Confirm/Reject buttons."),
    "agent_tasks.unreadable": _t(
        "读不到派活列表：代理离线或后端暂未支持派活。这不代表没有任务，"
        "代理在线后会自动刷新。",
        "Cannot read the task list: the agent is offline or the backend "
        "does not support agent tasks yet. This does not mean there are "
        "no tasks; it refreshes when the agent is online."),
    "agent_tasks.status_pending_claim": _t("待 Agent 认领",
                                           "Waiting for agent to claim"),
    "agent_tasks.status_claimed": _t("Agent 已认领", "Claimed by agent"),
    "agent_tasks.status_pending_user_confirm": _t("待你确认",
                                                  "Awaiting your confirmation"),
    "agent_tasks.status_done": _t("已完成", "Done"),
    "agent_tasks.status_rejected": _t("已拒绝", "Rejected"),
    "agent_tasks.status_unknown": _t("状态 {status}", "Status {status}"),
    "agent_tasks.untitled": _t("未命名派活", "Untitled task"),
    "agent_tasks.confirm": _t("确认派活", "Confirm task"),
    "agent_tasks.reject": _t("拒绝派活", "Reject task"),
    "agent_tasks.confirm_a11y": _t("确认派活：{title}",
                                   "Confirm task: {title}"),
    "agent_tasks.reject_a11y": _t("拒绝派活：{title}",
                                  "Reject task: {title}"),
    "agent_tasks.confirmed": _t("已确认派活，Agent 可以继续。",
                                "Task confirmed. The agent may continue."),
    "agent_tasks.rejected_msg": _t("已拒绝派活，任务不会执行。",
                                   "Task rejected. It will not run."),
    "agent_tasks.decide_failed": _t(
        "处理失败：代理没响应，派活状态未改变，确认代理在线后重试。",
        "Failed: the agent did not respond and the task state was not "
        "changed. Check the agent is online and retry."),
    "agent_tasks.meta": _t("编号 {id}", "ID {id}"),
    # ---- 设置 ----
    "settings.dark": _t("深色模式", "Dark mode"),
    "settings.language": _t("界面语言", "Interface language"),
    "settings.language_desc": _t(
        "切换后立即生效，不用重启。跟随系统按系统语言判定，认不出时用中文。",
        "Applies immediately, no restart needed. \"Follow system\" uses "
        "the system language, falling back to Chinese if unknown."),
    "settings.lang_zh": _t("中文", "中文"),
    "settings.lang_en": _t("English", "English"),
    "settings.lang_auto": _t("跟随系统", "Follow system"),
    "settings.close_behavior": _t("关闭窗口时", "When closing the window"),
    "settings.close_behavior_desc": _t(
        "最小化到托盘后浮标与待确认提醒照常工作，托盘右键可打开或退出；"
        "直接退出会关掉控制中心（代理不受影响）。",
        "Minimizing to the tray keeps the float ball and pending-action "
        "alerts working; right-click the tray icon to open or quit. "
        "Quitting closes the control center (the agent keeps running)."),
    "settings.close_tray": _t("最小化到托盘", "Minimize to tray"),
    "settings.close_quit": _t("直接退出", "Quit"),
    "settings.close_ask": _t("每次询问", "Ask every time"),
    "close_dialog.title": _t("关闭控制中心？", "Close the control center?"),
    "close_dialog.body": _t(
        "最小化到托盘后浮标与待确认提醒照常工作；退出则关掉控制中心"
        "（代理不受影响）。",
        "Minimizing to the tray keeps the float ball and alerts working; "
        "quitting closes the control center (the agent keeps running)."),
    "close_dialog.remember": _t("记住我的选择，下次不再询问",
                                "Remember my choice, don't ask again"),
    "a11y.close_behavior_option": _t("关闭窗口时：{name}",
                                     "When closing the window: {name}"),
    "settings.floatball": _t("状态浮标（代理状态 · 停止按钮）",
                             "Status float ball (agent state · stop button)"),
    "settings.annotation": _t("标注模式（屏幕红框指引）",
                              "Annotation mode (on-screen red-box guides)"),
    "settings.floatball_snap": _t("浮标吸附屏幕边缘（拖动松手自动贴边）",
                                  "Snap float ball to screen edge on release"),
    "settings.floatball_home": _t(
        "浮标默认停屏幕中上方（灵动岛式），拖动后记住位置",
        "Float ball rests at top center by default; dragging remembers its place"),
    "settings.floatball_home_btn": _t("恢复默认位置", "Restore default position"),
    "settings.shell_mode": _t("命令执行模式", "Command execution mode"),
    "settings.shell_mode_desc": _t(
        "沙箱模式：命令只能写白名单工作区，敏感环境变量被剥离，更安全"
        "（新装默认）。直接执行：命令以你的完整权限运行，兼容性最好但"
        "风险更高。是否逐次确认由下方审批模式决定；沙箱建不"
        "起来时命令不会执行，不会自动改成直接执行。",
        "Sandbox: commands can only write to allowlisted workspaces and "
        "sensitive environment variables are stripped; safer (default for "
        "new installs). Direct: commands run with your full permissions; "
        "best compatibility, higher risk. Whether actions are confirmed one by one is set by the approval mode below; if the sandbox cannot start, "
        "the command does not run and never falls back to direct."),
    "settings.approval_mode": _t("审批模式", "Approval mode"),
    "settings.approval_mode_desc": _t(
        "逐条确认：每个危险动作都要你批准（默认）。会话批准：批准一次后"
        "30 分钟内不再逐条问。全部允许：不再逐条确认、直接执行，审计"
        "照常记录，随时可切回。配对/连接器令牌不受此设置影响，永远逐条确认。",
        "Per action: you approve every risky action (default). Session: "
        "approve once, no per-action prompts for 30 minutes. Allow all: "
        "no per-action confirmation, actions run directly, audit still "
        "records everything, switch back anytime. Pairing/connector "
        "tokens ignore this setting and always confirm per action."),
    "settings.approval_per_action": _t("逐条确认", "Per action"),
    "settings.approval_session": _t("会话批准", "Session"),
    "settings.approval_allow_all": _t("全部允许", "Allow all"),
    "settings.approval_allow_all_warn": _t(
        "⚠ 当前全部允许：危险动作不再逐条确认、直接执行（审计照记）。"
        "点「逐条确认」随时关掉。",
        "⚠ Allow all is ON: risky actions run without per-action "
        "confirmation (audit still records). Tap Per action to turn off."),
    "settings.approval_allow_all_title": _t("开启全部允许？", "Turn on Allow all?"),
    "settings.approval_allow_all_body": _t(
        "开启后 Muse 的危险动作（命令、写文件、点击等）不再逐条让你"
        "批准，直接执行；审计日志照常记录，可随时切回逐条确认。"
        "配对/连接器令牌仍逐条确认。确定开启？",
        "Muse's risky actions (commands, file writes, clicks) will run "
        "without per-action approval; audit still records everything and "
        "you can switch back anytime. Pairing/connector tokens still "
        "confirm per action. Turn it on?"),
    "settings.approval_on": _t("审批模式已切换", "Approval mode updated"),
    "settings.approval_failed": _t("切换失败，代理没响应", "Switch failed, agent not responding"),
    "settings.approval_cancelled": _t("已取消，保持逐条确认", "Cancelled, staying per-action"),
    "settings.shell_sandbox": _t("沙箱模式", "Sandbox"),
    "settings.shell_direct": _t("直接执行", "Direct"),
    "settings.pair_title": _t("配对你的 Muse", "Pair your Muse"),
    "settings.pair_desc": _t(
        "生成配对码后，点「复制给 Muse 的话」粘贴发给它，它提交后你在"
        "动作页点同意。主密钥不用发、不用看；发放的是可撤销的绑定凭证，"
        "默认只读。",
        "Generate a pairing code, then use \"Copy message for Muse\" and "
        "paste it to Muse; approve on the Actions page after it submits. "
        "Never send or view the master key; what is issued is a revocable "
        "bound credential, read-only by default."),
    "settings.copy_address": _t("复制地址", "Copy address"),
    "settings.copy_code": _t("复制配对码", "Copy pairing code"),
    "settings.copy_for_claude": _t("复制给 Muse 的话",
                                   "Copy message for Muse"),
    "settings.generate_code": _t("生成配对码", "Generate pairing code"),
    "settings.connector_title": _t("官方连接器接入（Muse 原生调用）",
                                   "Official connector access (native Muse calls)"),
    "settings.connector_desc": _t(
        "关闭：连接器入口不响应，配对码流程照常用（默认）。内网：经 "
        "Tailscale Serve 暴露，仅你的 Tailnet 内可达，公网扫不到。公网："
        "经 Funnel 或自有隧道暴露，任何 Muse 填地址即可连，但入口公网"
        "可达，靠令牌、限流与逐次确认兜底。令牌经 Muse 安全录入卡片"
        "填写，不发聊天。",
        "Off: the connector endpoint does not respond; pairing codes work "
        "as usual (default). LAN: exposed via Tailscale Serve, reachable "
        "only inside your Tailnet. Public: exposed via Funnel or your own "
        "tunnel; any Muse with the address can connect, guarded by "
        "tokens, rate limits, and per-action confirmation. Tokens are "
        "entered through Muse's secure entry card, never in chat."),
    "settings.connector_token_btn": _t("生成连接器令牌",
                                       "Generate connector token"),
    "settings.copy_token": _t("复制令牌", "Copy token"),
    "settings.copy_token_done": _t(
        "令牌已复制，粘贴到 Muse 安全录入卡片，不要发到聊天里。",
        "Token copied. Paste it into Muse's secure entry card, not in chat."),
    "settings.copy_connector": _t("复制接入说明", "Copy connector instructions"),
    "settings.copy_connector_done": _t(
        "接入说明已复制，粘贴发给 Muse 就行，里面不含令牌。",
        "Connector instructions copied. Paste them to Muse; they contain no token."),
    "settings.connector_off": _t("关闭", "Off"),
    "settings.connector_lan": _t("内网", "LAN"),
    "settings.connector_public": _t("公网", "Public"),
    "settings.approval_title": _t("跨设备远程审批（手机浏览器）",
                                  "Remote approval (phone browser)"),
    "settings.approval_desc": _t(
        "默认关闭。开启后生成绑定码，手机浏览器打开审批页输入绑定码，"
        "即可审批待确认动作；绑定码 10 分钟有效、只能用一次，审批会话 "
        "1 小时过期。",
        "Off by default. When on, generate a binding code and enter it on "
        "the approval page in your phone browser to approve pending "
        "actions. The code is valid 10 minutes, single use; the approval "
        "session expires after 1 hour."),
    "settings.approval_code_btn": _t("生成绑定码", "Generate binding code"),
    "settings.update_title": _t("检查更新", "Check for updates"),
    "settings.update_desc": _t("只检查不自动安装；有新版时提示你到发布页下载。",
                               "Checks only, never installs automatically; "
                               "you are pointed to the release page for new versions."),
    "settings.tailscale_title": _t("内网连接（Tailscale）",
                                   "LAN connection (Tailscale)"),
    "settings.tailscale_desc": _t(
        "Muse 经 Tailscale 内网连这台电脑。装好或连上 Tailscale 后点"
        "「重新检测」，检测到内网地址可一键改绑。",
        "Muse connects to this PC over your Tailscale LAN. After "
        "installing or connecting Tailscale, use \"Detect again\"; a "
        "detected LAN address can be bound in one click."),
    "settings.detect_again": _t("重新检测", "Detect again"),
    "settings.rebind": _t("改绑到内网地址", "Bind to LAN address"),
    "settings.wizard_title": _t("首次引导", "First-run guide"),
    "settings.wizard_reopen": _t("重新打开引导", "Reopen guide"),
    "settings.note": _t(
        "关窗口行为可在上方设置，托盘右键可打开或退出。\n项目列表保存在 {projects}，"
        "可在项目页添加。\n状态浮标与标注模式默认关闭，开启后才占屏；"
        "深色模式与开关保存在 {settings}，重启保持。\n"
        "快捷键：Ctrl+. 紧急停止；动作页确认卡聚焦时 Ctrl+Y 批准、"
        "Ctrl+N 拒绝。",
        "Close behavior is set above; right-click the tray icon to open "
        "or quit.\nProjects are stored in {projects} and can be "
        "added on the Projects page.\nThe float ball and annotation mode "
        "are off by default and only take screen space when on; dark mode "
        "and switches are stored in {settings} and survive restarts.\n"
        "Shortcuts: Ctrl+. emergency stop; on the Actions page with a "
        "confirmation card focused, Ctrl+Y approves and Ctrl+N rejects."),
    "settings.shell_direct_title": _t("切换为直接执行？",
                                      "Switch to direct execution?"),
    "settings.shell_direct_body": _t(
        "直接执行下命令以你的完整权限运行，不再限制只能写白名单工作区，"
        "敏感环境变量也不剥离。Shell 与高风险动作仍逐次确认。确认切换吗？",
        "In direct mode commands run with your full permissions, are no "
        "longer limited to allowlisted workspaces, and sensitive "
        "environment variables are not stripped. Shell and high-risk "
        "actions are still confirmed one by one. Switch?"),
    "settings.shell_cancelled": _t("已取消，保持沙箱模式。",
                                   "Cancelled. Sandbox mode kept."),
    "settings.shell_sandbox_on": _t("已切换为沙箱模式，立即生效。",
                                    "Switched to sandbox mode, effective immediately."),
    "settings.shell_direct_on": _t(
        "已切换为直接执行，立即生效。命令将以你的完整权限运行，请留意逐次确认。",
        "Switched to direct execution, effective immediately. Commands "
        "run with your full permissions; watch the per-action confirmations."),
    "settings.shell_switch_failed": _t(
        "切换失败：代理没响应，模式未改变。确认代理在线后重试。",
        "Switch failed: the agent did not respond and the mode was not "
        "changed. Check the agent is online and retry."),
    "settings.connector_public_title": _t("开启公网模式？",
                                          "Turn on public mode?"),
    "settings.connector_public_body": _t(
        "公网模式会把连接器入口暴露到公网，任何拿到地址的人都能尝试连接，"
        "靠令牌鉴权、限流与逐次确认兜底。令牌泄露时请立即在权限页撤销。"
        "确认开启吗？",
        "Public mode exposes the connector endpoint to the internet; "
        "anyone with the address can try to connect, guarded by token "
        "auth, rate limits, and per-action confirmation. If a token "
        "leaks, revoke it immediately on the Permissions page. Turn it on?"),
    "settings.connector_cancelled": _t("已取消，连接模式未改变。",
                                       "Cancelled. Connection mode unchanged."),
    "settings.connector_switched": _t("连接模式已切换。",
                                      "Connection mode switched."),
    "settings.connector_switch_failed": _t(
        "切换失败：代理没响应，模式未改变。",
        "Switch failed: the agent did not respond and the mode was not changed."),
    "settings.connector_token_done": _t(
        "令牌已生成，只显示这一次。点「复制令牌」粘贴到 Muse 安全录入"
        "卡片，不要发到聊天里；可在权限页撤销。",
        "Token generated, shown only this once. Use \"Copy token\" and "
        "paste it into Muse's secure entry card, not in chat; it can be "
        "revoked on the Permissions page."),
    "settings.generate_failed": _t(
        "生成失败：代理没响应，确认代理在线后重试。",
        "Generation failed: the agent did not respond. Check it is online and retry."),
    "settings.approval_on": _t(
        "远程审批已开启。手机浏览器打开 {address}，再点「生成绑定码」输入绑定。",
        "Remote approval is on. Open {address} in your phone browser, "
        "then generate a binding code and enter it."),
    "settings.approval_off": _t(
        "远程审批已关闭，已绑定的手机会话全部失效。",
        "Remote approval is off; all bound phone sessions are invalidated."),
    "settings.approval_switch_failed": _t(
        "切换失败：代理没响应，状态未改变。",
        "Switch failed: the agent did not respond and the state was not changed."),
    "settings.approval_code": _t(
        "绑定码 {code}（10 分钟有效、只能用一次）。手机打开 {address} 输入绑定码。",
        "Binding code {code} (valid 10 minutes, single use). Open "
        "{address} on your phone and enter the code."),
    "settings.approval_code_failed": _t(
        "生成失败：先开启远程审批，确认代理在线后重试。",
        "Generation failed: turn on remote approval first and check the "
        "agent is online, then retry."),
    "settings.update_failed": _t(
        "检查失败：代理没响应，不影响正常使用，稍后再试。",
        "Check failed: the agent did not respond. Normal use is "
        "unaffected; try again later."),
    "settings.wizard_none": _t(
        "需要时可重新走一遍首次引导：白名单目录、权限说明、内网连接与配对。",
        "Re-run the first-run guide any time: allowlisted folders, "
        "permissions, LAN connection, and pairing."),
    "settings.wizard_done": _t(
        "首次引导已完成。需要改白名单或重新配对时，可重新打开引导，"
        "或直接用本页与权限页的设置。",
        "First-run guide completed. To change the allowlist or pair "
        "again, reopen the guide or use this page and Permissions."),
    "settings.wizard_skipped": _t(
        "上次引导选了「稍后再说」，还没完成。点「重新打开引导」继续，设置不会丢。",
        "Last time you chose \"Later\" and the guide is unfinished. "
        "Reopen it to continue; your settings are kept."),
    "settings.wizard_missing": _t(
        "找不到引导程序文件，无法重开。可在权限页调整白名单、在本页生成"
        "配对码，效果相同。",
        "Guide program files not found, so it cannot reopen. Adjust the "
        "allowlist on Permissions and generate a pairing code here instead."),
    "settings.wizard_opened": _t(
        "引导已打开，在引导窗口里完成设置；完成后回这里刷新即可。",
        "Guide opened. Finish setup in the guide window, then come back here."),
    "settings.wizard_open_failed": _t(
        "引导打开失败。可在权限页调整白名单、在本页生成配对码，效果相同。",
        "The guide failed to open. Adjust the allowlist on Permissions "
        "and generate a pairing code here instead."),
    "settings.ts_detecting": _t("正在检测 Tailscale…", "Detecting Tailscale…"),
    "settings.ts_detect_failed": _t(
        "检测失败，请确认 Tailscale 已安装后重试。",
        "Detection failed. Check Tailscale is installed and retry."),
    "settings.ts_unknown_bind": _t("未知（代理离线）", "unknown (agent offline)"),
    "settings.ts_already_bound": _t(
        "Tailscale 已连接，代理已绑定内网地址 {ip}，无需改绑。",
        "Tailscale is connected and the agent is already bound to LAN "
        "address {ip}; no rebinding needed."),
    "settings.ts_found": _t(
        "检测到 Tailscale 内网地址 {ip}，代理当前绑定 {current}。点"
        "「改绑到内网地址」后重启代理生效，Muse 就能经内网连进来。",
        "Detected Tailscale LAN address {ip}; the agent is currently "
        "bound to {current}. Use \"Bind to LAN address\" and restart the "
        "agent, then Muse can connect over the LAN."),
    "settings.ts_installed_not_connected": _t(
        "Tailscale 已安装但还没连上：请确认已登录并连接，再点「重新检测」。"
        "在那之前只能本机连接。",
        "Tailscale is installed but not connected: sign in and connect, "
        "then detect again. Until then only local connections work."),
    "settings.ts_not_installed": _t(
        "还没装 Tailscale：到 tailscale.com/download 安装并登录与 Muse "
        "相同的账号，装好后点「重新检测」。在那之前只能本机连接。",
        "Tailscale is not installed: install it from "
        "tailscale.com/download and sign in with the same account as "
        "Muse, then detect again. Until then only local connections work."),
    "settings.ts_rebind_first": _t(
        "先点「重新检测」拿到内网地址，再改绑。",
        "Detect again first to get the LAN address, then bind."),
    "settings.ts_rebind_title": _t("改绑到 Tailscale 内网地址？",
                                   "Bind to the Tailscale LAN address?"),
    "settings.ts_rebind_body": _t(
        "代理将改绑到 {ip}（仅 Tailnet 内可达，不暴露公网），重启代理后"
        "生效，连接地址随之变化，配对码需重新生成。确认改绑吗？",
        "The agent will bind to {ip} (reachable only inside your Tailnet, "
        "not public), effective after restarting the agent. The "
        "connection address changes and pairing codes must be regenerated. Bind it?"),
    "settings.ts_rebound": _t(
        "已改绑到 {ip}。重启代理后生效：可在总览点 PC Agent 的「重启」，"
        "或退出后重新打开 Muse PC Suite。",
        "Bound to {ip}, effective after restarting the agent: use "
        "\"Restart\" on the PC Agent card in Overview, or quit and reopen "
        "Muse PC Suite."),
    "settings.dark_save_failed": _t(
        "深色已切换，但保存失败，重启后可能恢复浅色。",
        "Dark mode switched, but saving failed; it may revert to light on restart."),
    "settings.switch_save_failed": _t(
        "开关已切换，但保存失败，重启后可能恢复原样。",
        "Switch changed, but saving failed; it may revert on restart."),
    "settings.language_save_failed": _t(
        "语言已切换，但保存失败，重启后可能恢复原语言。",
        "Language switched, but saving failed; it may revert on restart."),
    # ---- 浮标 / 停止恢复 ----
    "floatball.idle": _t("空闲", "Idle"),
    "floatball.offline": _t("代理离线", "Agent offline"),
    "floatball.auth_failed": _t("代理在线 · 密钥不对",
                                "Agent online · wrong key"),
    "floatball.stopped": _t("已停止", "Stopped"),
    "floatball.stop": _t("停止", "Stop"),
    "floatball.resume": _t("恢复", "Resume"),
    "floatball.stop_a11y": _t("停止 Muse 动作", "Stop Muse actions"),
    "floatball.resume_a11y": _t("恢复 Muse 动作", "Resume Muse actions"),
    "floatball.stopped_frozen": _t("已停止 · 动作冻结",
                                   "Stopped · actions frozen"),
    "floatball.pending": _t("待确认 {n} 个动作",
                            "{n} actions awaiting confirmation"),
    "floatball.running_today": _t("执行中 · 今日 {n} 个动作",
                                  "Running · {n} actions today"),
    "floatball.idle_online": _t("空闲 · 代理在线", "Idle · agent online"),
    "floatball.running_label": _t("执行中", "Running"),
    "floatball.doing": _t("正在：{name}", "Doing: {name}"),
    "floatball.recent": _t("最近动作", "Recent actions"),
    "floatball.today_count": _t("今日 {n} 个动作", "{n} actions today"),
    "floatball.latency": _t("延迟 {ms}ms", "Latency {ms} ms"),
    "floatball.pending_count": _t("待确认 {n} 个", "{n} awaiting confirmation"),
    "floatball.no_records": _t("暂无动作记录", "No action records yet"),
    "floatball.elapsed_s": _t("{s}秒", "{s}s"),
    "floatball.elapsed_ms": _t("{m}分{s:02d}秒", "{m}m {s:02d}s"),
    "floatball.elapsed_hm": _t("{h}小时{m:02d}分", "{h}h {m:02d}m"),
    "stop.failed": _t(
        "停止失败：代理没响应，动作可能仍在执行。打开控制中心用「一键全停」，"
        "或退出代理进程。",
        "Stop failed: the agent did not respond and actions may still be "
        "running. Use \"Stop everything\" in the Control Center, or quit "
        "the agent process."),
    "stop.failed_title": _t("停止失败", "Stop failed"),
    "stop.failed_short": _t("代理没响应，动作可能仍在执行",
                            "Agent did not respond; actions may still be running"),
    "stop.done": _t("已紧急停止：动作冻结 60 秒。",
                    "Emergency stop: actions frozen for 60 seconds."),
    "resume.failed": _t("恢复失败：代理没响应，仍保持停止状态。",
                        "Resume failed: the agent did not respond; still stopped."),
    "annotation.on": _t("标注模式已开启", "Annotation mode is on"),
    # ---- 服务重启 / 探活 ----
    "restart.agent": _t("代理正在重启，稍等几秒自动恢复。",
                        "Agent is restarting; it recovers automatically in a few seconds."),
    "restart.agent_offline": _t("代理没响应，可能已经离线，正在尝试自动拉起。",
                                "Agent did not respond and may be offline; trying to restart it."),
    "restart.flaui_missing": _t(
        "找不到 FlaUI 桥程序，无法重启。GUI 操作暂不可用，其余功能不受影响。",
        "FlaUI bridge program not found, cannot restart it. GUI control "
        "is unavailable; other features are unaffected."),
    "restart.flaui": _t("FlaUI 桥正在重启…", "FlaUI bridge is restarting…"),
    "restart.wechat_closed": _t(
        "已关闭微信开发者工具，需要时从快捷入口重新打开。",
        "WeChat DevTools closed. Reopen it from Shortcuts when needed."),
    "restart.apollo": _t(
        "Apollo 请在它自己的界面里重启，控制中心只显示状态。",
        "Restart Apollo in its own interface; the Control Center only shows status."),
    "probe.running_mem": _t("运行中 · {mem}G", "Running · {mem}G"),
    "probe.memory_value": _t("{pct}%（{used}/{total}G）",
                             "{pct}% ({used}/{total}G)"),
    # ---- widgets：配对/连接器话术、倒计时、确认摘要 ----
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
    "countdown.none": _t("未提供（批准前请尽快决定）",
                         "Not provided (decide soon before approving)"),
    "countdown.expired": _t("已过期，批准也不会执行",
                            "Expired; approving will not run it"),
    "countdown.hours": _t("{h} 小时 {m} 分后过期",
                          "Expires in {h}h {m}m"),
    "countdown.remain": _t("{mm:02d}:{ss:02d} 后过期",
                           "Expires in {mm:02d}:{ss:02d}"),
    "confirm.field_type": _t("类型", "Type"),
    "confirm.field_target": _t("目标", "Target"),
    "confirm.field_command": _t("命令", "Command"),
    "confirm.field_cwd": _t("工作目录", "Working directory"),
    "confirm.field_size": _t("内容大小", "Content size"),
    "confirm.field_steps": _t("批量步数", "Batch steps"),
    "confirm.field_source": _t("来源", "Source"),
    "confirm.field_risk": _t("风险", "Risk"),
    "confirm.field_countdown": _t("倒计时", "Countdown"),
    "confirm.not_provided": _t("未提供", "Not provided"),
    "confirm.not_provided_caution": _t(
        "未提供（代理未返回详情，批准前请谨慎）",
        "Not provided (agent returned no details; be careful before approving)"),
    "confirm.control": _t("控件 {name}", "Control {name}"),
    "confirm.bytes": _t("{n} 字节", "{n} bytes"),
    "confirm.steps": _t("{n} 步", "{n} steps"),
    "confirm.action": _t("动作", "Action"),
    "cat.read": _t("读取", "Read"),
    "cat.write": _t("写文件", "Write file"),
    "cat.exec": _t("执行命令", "Run command"),
    "cat.gui": _t("界面操作", "GUI action"),
    "cat.unsafe": _t("高风险动作", "High-risk action"),
    "cat.launch": _t("启动程序", "Launch program"),
    "cat.screenshot": _t("截图", "Screenshot"),
    "cat.batch": _t("批量动作", "Batch actions"),
    "cat.undo": _t("撤销动作", "Undo action"),
    "risk.critical": _t("极高", "Critical"),
    "risk.high": _t("高", "High"),
    "risk.medium": _t("中", "Medium"),
    "risk.low": _t("低", "Low"),
    # ---- 扫描添加对话框 ----
    "picker.title": _t("扫描添加", "Scan & add"),
    "picker.heading": _t("添加已装软件", "Add installed apps"),
    "picker.scanning": _t("正在扫描开始菜单、桌面与已安装程序…",
                          "Scanning Start menu, desktop, and installed programs…"),
    "picker.scanning_manual": _t(
        "正在扫描开始菜单、桌面与已安装程序…扫描期间可以先点「手动添加…」。",
        "Scanning Start menu, desktop, and installed programs… "
        "You can use \"Add manually…\" meanwhile."),
    "picker.search_hint": _t("搜索软件名", "Search app names"),
    "picker.manual": _t("手动添加…", "Add manually…"),
    "picker.manual_tip": _t("自己选 exe、文件或文件夹添加",
                            "Pick an exe, file, or folder yourself"),
    "picker.add_selected": _t("添加所选", "Add selected"),
    "picker.add_selected_n": _t("添加所选（{n}）", "Add selected ({n})"),
    "picker.scan_failed": _t(
        "扫描失败，没能读取已装软件列表。点「手动添加…」自己选 exe、文件或文件夹。",
        "Scan failed; the installed-apps list could not be read. Use "
        "\"Add manually…\" to pick an exe, file, or folder."),
    "picker.already": _t("（已添加）", " (already added)"),
    "picker.found": _t(
        "扫到 {n} 个软件，勾选后点「添加所选」；没扫到的点「手动添加…」自己选。",
        "Found {n} apps. Tick some and use \"Add selected\"; for anything "
        "missing, use \"Add manually…\"."),
    "picker.found_none": _t(
        "没扫到可添加的软件，点「手动添加…」自己选 exe、文件或文件夹。",
        "No addable apps found. Use \"Add manually…\" to pick an exe, "
        "file, or folder."),
    # ---- data 层人话 ----
    "audit.read": _t("读取文件", "Read file"),
    "audit.write": _t("写文件", "Write file"),
    "audit.exec": _t("执行命令", "Run command"),
    "audit.gui": _t("界面操作", "GUI action"),
    "audit.unsafe": _t("高风险动作", "High-risk action"),
    "audit.screenshot": _t("截图", "Screenshot"),
    "audit.launch": _t("启动程序", "Launch program"),
    "audit.batch": _t("批量动作", "Batch actions"),
    "data.config_unreadable": _t(
        "读不到代理配置文件，无法保存。确认代理已安装后重试。",
        "Cannot read the agent config file, so saving is impossible. "
        "Check the agent is installed and retry."),
    "data.config_save_failed": _t(
        "保存失败：配置文件写不进去，检查目录权限后重试。",
        "Save failed: the config file could not be written. Check folder "
        "permissions and retry."),
    # ---- 无障碍名 ----
    "a11y.nav": _t("{name}页", "{name} page"),
    "a11y.toggle_state": _t("{label}：{state}", "{label}: {state}"),
    "a11y.service_restart": _t("重启{name}", "Restart {name}"),
    "a11y.shortcut_open": _t("打开{name}", "Open {name}"),
    "a11y.shortcut_up": _t("上移{name}", "Move {name} up"),
    "a11y.shortcut_down": _t("下移{name}", "Move {name} down"),
    "a11y.shortcut_delete": _t("删除{name}入口", "Delete {name} shortcut"),
    "a11y.file_search": _t("文件搜索输入框", "File search input"),
    "a11y.audit_search": _t("审计记录搜索框", "Audit log search"),
    "a11y.audit_list": _t("审计记录列表", "Audit log list"),
    "a11y.stop_shortcut": _t("紧急停止（Ctrl+.）", "Emergency stop (Ctrl+.)"),
    "a11y.language_option": _t("界面语言：{name}", "Interface language: {name}"),
    "a11y.device_rename": _t("改设备名，当前 {name}",
                             "Rename device, currently {name}"),
    "a11y.perm_toggle": _t("{label}权限：{state}",
                           "{label} permission: {state}"),
    "a11y.picker_search": _t("搜索软件名输入框", "Search app names input"),
    "a11y.picker_list": _t("已装软件列表", "Installed apps list"),
}

