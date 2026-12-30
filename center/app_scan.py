"""已装软件扫描：开始菜单/桌面快捷方式 + 注册表卸载项。

纯逻辑、不碰 Qt，来源可注入（假目录/假注册表/假 .lnk 解析器）方便单测；
真实 Windows 读取只在默认参数下发生。扫描结果是候选列表
[{name, path, kind, source}]，与 projects.json 同形状，确认后批量入列。
"""
import os
import re
import struct

# 过滤：卸载程序、帮助/说明、官网链接、更新器之类不是「打开来用」的入口
_NAME_BLOCK = re.compile(
    r"(uninstall|卸载|help|帮助|readme|说明文档|用户手册|website|官网|"
    r"主页|home ?page|release notes|更新日志|check for updates|检查更新)",
    re.IGNORECASE)
_EXE_BLOCK = re.compile(
    r"(unins\d*|uninstall|setup|install|update|updater|helper|crashpad|"
    r"notification_helper)\.exe$", re.IGNORECASE)
# 系统目录里的工具不算用户软件（记事本等真想加可走手动添加）
_SYSTEM_DIRS = ("\\windows\\system32\\", "\\windows\\syswow64\\",
                "\\windows\\winsxs\\", "\\windows\\servicing\\")


def _norm(path):
    return os.path.normpath(str(path)).replace("/", "\\").lower()


def is_candidate(name, path):
    """名称/路径是否像一个可打开的应用入口。"""
    if not name or not path:
        return False
    if _NAME_BLOCK.search(str(name)):
        return False
    base = os.path.basename(str(path).replace("/", "\\"))
    if _EXE_BLOCK.search(base):
        return False
    if not base.lower().endswith((".exe", ".bat", ".cmd", ".lnk")):
        return False
    low = _norm(path)
    if any(d in low for d in _SYSTEM_DIRS):
        return False
    return True


def parse_lnk_target(data):
    """解析 .lnk 二进制里的目标路径（LinkInfo 的 LocalBasePath）。

    只实现 Shell Link 规范里够用的部分；解析不了返回 None，
    调用方再走 PowerShell COM 兜底。"""
    try:
        if len(data) < 76 or data[:4] != b"L\x00\x00\x00":
            return None
        flags = struct.unpack_from("<I", data, 20)[0]
        offset = 76
        if flags & 0x1:  # HasLinkTargetIDList
            id_size = struct.unpack_from("<H", data, offset)[0]
            offset += 2 + id_size
        if not flags & 0x2:  # 无 HasLinkInfo
            return None
        link_info_size = struct.unpack_from("<I", data, offset)[0]
        header_size = struct.unpack_from("<I", data, offset + 4)[0]
        local_base_off = struct.unpack_from("<I", data, offset + 16)[0]
        if not local_base_off:
            return None
        start = offset + local_base_off
        end_limit = offset + link_info_size
        # header >= 0x24 时有 Unicode 版 LocalBasePath，优先用它
        if header_size >= 0x24:
            uni_off = struct.unpack_from("<I", data, offset + 28)[0]
            if uni_off:
                start = offset + uni_off
                raw = data[start:end_limit]
                units = [raw[i:i + 2] for i in range(0, len(raw) - 1, 2)]
                text = b"".join(units[:units.index(b"\x00\x00")] if b"\x00\x00" in units else units) \
                    .decode("utf-16-le", errors="ignore") \
                    .split("\x00")[0].strip()
                return text or None
        raw = data[start:end_limit].split(b"\x00")[0]
        for enc in ("utf-8", "gbk"):
            try:
                text = raw.decode(enc).strip()
                break
            except UnicodeDecodeError:
                text = ""
        return text or None
    except Exception:
        return None


def resolve_lnk(path, _read=None, _ps=None):
    """解析 .lnk 目标：先二进制解析，失败再 PowerShell WScript.Shell。"""
    try:
        data = _read(path) if _read else open(path, "rb").read()
        target = parse_lnk_target(data)
        if target:
            return target
    except Exception:
        pass
    if _ps is None:
        if os.name != "nt":
            return None
        from data import ps as _ps  # 延迟导入，避免循环
    quoted = str(path).replace("'", "''")
    out = _ps("(New-Object -ComObject WScript.Shell)"
              f".CreateShortcut('{quoted}').TargetPath")
    return out.strip() or None


def scan_shortcut_dirs(dirs, resolver=None, exists=None):
    """递归扫目录里的 .lnk，返回候选（名称取快捷方式文件名）。"""
    resolver = resolver or resolve_lnk
    exists = exists or os.path.exists
    found = []
    for root in dirs or []:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, _sub, files in os.walk(root):
            for fn in sorted(files):
                if not fn.lower().endswith(".lnk"):
                    continue
                name = os.path.splitext(fn)[0].strip()
                target = resolver(os.path.join(dirpath, fn))
                if target and exists(target) and is_candidate(name, target):
                    found.append({"name": name, "path": target,
                                  "kind": "app", "source": "shortcut"})
    return found


def _exe_from_install_location(location, display_name, exists, listdir=None):
    """注册表只有安装目录时，在目录顶层挑最像主程序的 exe。"""
    if not location or not exists(location):
        return None
    listdir = listdir or os.listdir
    try:
        exes = [f for f in listdir(location) if f.lower().endswith(".exe")]
    except Exception:
        return None
    exes = [f for f in exes if not _EXE_BLOCK.search(f)]
    if not exes:
        return None
    stem = re.sub(r"[^a-z0-9]", "", str(display_name).lower())
    for f in exes:  # 与软件名最像的优先
        if re.sub(r"[^a-z0-9]", "", os.path.splitext(f)[0].lower()) == stem:
            return os.path.join(location, f)
    return os.path.join(location, sorted(exes)[0]) if len(exes) == 1 else None


def scan_registry_entries(entries, exists=None, listdir=None):
    """注册表卸载项（注入的 dict 列表）-> 候选。"""
    exists = exists or os.path.exists
    found = []
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        if e.get("SystemComponent") or e.get("ParentKeyName"):
            continue  # 系统组件/补丁子项不显示
        name = str(e.get("DisplayName") or "").strip()
        if not name or _NAME_BLOCK.search(name):
            continue
        icon = str(e.get("DisplayIcon") or "").strip()
        m = re.search(r'"([^"]+\.exe)"|([^,]+\.exe)', icon, re.IGNORECASE)
        icon = (m.group(1) or m.group(2)).strip() if m else ""
        path = icon if icon.lower().endswith(".exe") and exists(icon) else None
        if not path:
            path = _exe_from_install_location(
                str(e.get("InstallLocation") or "").strip().strip('"'),
                name, exists, listdir)
        if path and is_candidate(name, path):
            found.append({"name": name, "path": path,
                          "kind": "app", "source": "registry"})
    return found


def read_registry_entries():
    """Windows 真实注册表：HKLM/HKCU 卸载项（含 WOW6432Node）。"""
    if os.name != "nt":
        return []
    import winreg
    entries = []
    roots = [(winreg.HKEY_LOCAL_MACHINE,
              r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
             (winreg.HKEY_LOCAL_MACHINE,
              r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
             (winreg.HKEY_CURRENT_USER,
              r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
    for hive, sub in roots:
        try:
            key = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        for i in range(winreg.QueryInfoKey(key)[0]):
            try:
                name = winreg.EnumKey(key, i)
                with winreg.OpenKey(key, name) as item:
                    entry = {}
                    for field in ("DisplayName", "DisplayIcon",
                                  "InstallLocation", "SystemComponent",
                                  "ParentKeyName"):
                        try:
                            entry[field] = winreg.QueryValueEx(item, field)[0]
                        except OSError:
                            pass
                    entries.append(entry)
            except OSError:
                continue
        winreg.CloseKey(key)
    return entries


def default_shortcut_dirs(env=None):
    """开始菜单（用户+公共）与桌面（用户+公共）目录。"""
    env = env if env is not None else os.environ
    dirs = []
    for var, suffix in (("APPDATA", r"Microsoft\Windows\Start Menu\Programs"),
                        ("ProgramData", r"Microsoft\Windows\Start Menu\Programs"),
                        ("USERPROFILE", "Desktop"),
                        ("PUBLIC", "Desktop")):
        base = env.get(var)
        if base:
            dirs.append(os.path.join(base, suffix))
    return dirs


def merge_candidates(*groups):
    """多来源合并去重：同目标路径只留一个，先到先得（快捷方式名通常更友好），
    按名称排序方便勾选。"""
    seen, merged = set(), []
    for group in groups:
        for cand in group or []:
            key = _norm(cand.get("path", ""))
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(cand)
    return sorted(merged, key=lambda c: c["name"].lower())


def scan_installed_apps(shortcut_dirs=None, registry_entries=None,
                        resolver=None, exists=None, listdir=None):
    """全量扫描入口：默认读真实系统，测试时注入假数据。"""
    if shortcut_dirs is None:
        shortcut_dirs = default_shortcut_dirs()
    if registry_entries is None:
        registry_entries = read_registry_entries()
    return merge_candidates(
        scan_shortcut_dirs(shortcut_dirs, resolver=resolver, exists=exists),
        scan_registry_entries(registry_entries, exists=exists,
                              listdir=listdir))


def mark_existing(candidates, existing_items):
    """给候选标 already=True/False（已在快捷区的不重复选）。"""
    have = {_norm(it.get("path", "")) for it in existing_items or []}
    return [dict(c, already=_norm(c.get("path", "")) in have)
            for c in candidates or []]


def add_selected(items, selected):
    """批量加入勾选候选（同路径去重），返回新列表（不落盘）。"""
    from data import add_project_item
    for cand in selected or []:
        items = add_project_item(items, cand.get("name", ""),
                                 cand.get("path", ""), cand.get("kind"))
    return items
