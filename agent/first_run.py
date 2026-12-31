#!/usr/bin/env python3
"""Muse PC Suite first-run wizard: logic (testable) + Qt UI (wizard_qt).

Double-click flow: generate key (never overwrite), write safe default
config (read-only, per-action confirmation, no public bind), detect
Tailscale, show connection info, optional autostart. Zero password:
no PIN gate anywhere; safety comes from whitelist/permissions/confirm.
"""
import json, os, posixpath, re, secrets, shutil, subprocess, sys

APP_NAME = "MusePCSuite"
DEFAULT_PORT = 8101


def default_data_dir(env=None, platform=None):
    env = os.environ if env is None else env
    if env.get("MUSE_PC_SUITE_HOME"):
        return env["MUSE_PC_SUITE_HOME"]
    platform = sys.platform if platform is None else platform
    if platform.startswith("win"):
        base = env.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, APP_NAME)          # user dir, no admin needed
    return os.path.join(os.path.expanduser("~"), ".local", "share", APP_NAME)


def default_workspace(env=None):
    env = os.environ if env is None else env
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    if not os.path.isdir(docs):
        docs = os.path.expanduser("~")
    return os.path.join(docs, "MusePCSuiteFiles")


def ensure_key(key_path):
    """Create key only if absent (O_EXCL); never overwrite. Returns created?"""
    os.makedirs(os.path.dirname(key_path) or ".", exist_ok=True)
    try:
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(secrets.token_hex(32))
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return True


def port_available(host, port):
    import socket
    s = socket.socket()
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def choose_port(host, start=DEFAULT_PORT, checker=None):
    checker = checker or port_available
    for p in range(start, start + 10):
        if checker(host, p):
            return p
    return start


def _is_windows(platform=None):
    platform = sys.platform if platform is None else platform
    return platform == "nt" or str(platform).startswith("win")


# Mirror of core.sandbox.WINDOWS_SANDBOX_VERIFIED (keep in sync;
# test_first_run asserts equality). Duplicated deliberately: in
# the frozen launcher exe the dynamic core.sandbox import failed
# on clean installs (2026-12-30 clean first-run evidence: ACL
# tightened+verified yet config defaulted to direct), so the
# gate must not depend on that import succeeding.
_WINDOWS_SANDBOX_VERIFIED = True


def _shell_mode_default(platform=None, acl_tightened=False):
    """New-install shell default, same two gates as
    core.sandbox.default_shell_mode: Windows sandbox only if ACL
    tightened+verified AND sandbox verified on hardware
    (Y9000P 2026-12-30, formal channel); POSIX sandbox. The
    core.sandbox import is preferred when available; the local
    mirror above is the fallback, never a silent direct."""
    plat = "nt" if _is_windows(platform) else "posix"
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from core.sandbox import default_shell_mode
        return default_shell_mode(plat, acl_tightened=acl_tightened)
    except Exception:
        if plat != "nt":
            return "sandbox"
        return "sandbox" if (acl_tightened
                             and _WINDOWS_SANDBOX_VERIFIED) else "direct"


def safe_default_config(data_dir, workspace, bind_host="127.0.0.1",
                        port=DEFAULT_PORT, platform=None,
                        acl_tightened=False):
    return {
        "bind_host": bind_host,               # loopback or Tailscale IP, never public
        "allow_public_bind": False,
        "port": port,
        "allowedRoots": [workspace],
        "permissions": {"read": True, "write": False, "shell": False,
                        "gui": False, "unsafe": False},
        "confirm_required_for": ["write", "shell", "gui", "unsafe"],
        "confirmation_ttl_seconds": 300,
        # Windows: direct unless ACL tightened AND sandbox verified
        # on hardware (see core.sandbox.default_shell_mode); explicit
        # sandbox choice in center still fail-closed.
        "shell_mode": _shell_mode_default(platform, acl_tightened),
        "update_policy": "notify_only",
        "key_file": os.path.join(data_dir, "agent-key.txt"),
        "pin_sha256": "",
        # pairing issues revocable bound credentials (never the main key)
        "bound_keys": {"enabled": True,
                       "store_file": os.path.join(data_dir,
                                                  "agent-bound-keys.json")},
        "pairing": {"enabled": True,
                    "store_file": os.path.join(data_dir, "agent-pairing.json"),
                    "code_ttl_seconds": 600, "max_attempts": 5},
    }


def ensure_config(config_path, data_dir, workspace, bind_host="127.0.0.1",
                  port=DEFAULT_PORT, platform=None, acl_tightened=False):
    """Write default config only if absent; existing config untouched."""
    if os.path.exists(config_path):
        return False
    os.makedirs(os.path.dirname(config_path) or ".", exist_ok=True)
    tmp = config_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(safe_default_config(data_dir, workspace, bind_host, port,
                                      platform=platform,
                                      acl_tightened=acl_tightened), f,
                  ensure_ascii=False, indent=2)
    os.replace(tmp, config_path)
    return True


# ---------------------------------------------------------------------
# Windows ACL tightening (new-install flow).
#
# The restricted-token sandbox includes Everyone / Authenticated
# Users / BUILTIN\Users / RESTRICTED as restricting SIDs (Everyone
# is required for PowerShell/.NET init, Y9000P 2026-12-30 probe), so
# any of those granted on the install/data tree lets a sandboxed
# child read the master key. The wizard therefore tightens both
# trees with icacls to exactly: current user + SYSTEM +
# Administrators, removes inheritance and every other principal,
# then re-reads the DACL to verify. Only a verified tightening
# counts (acl_tightened) toward allowing a sandbox default; any
# failure leaves the default on direct and is reported, never
# silently assumed. Existing configs are never flipped.
# ---------------------------------------------------------------------

_ACL_KEEP_SIDS = ("S-1-5-18", "S-1-5-32-544")          # SYSTEM, Admins
_ACL_REMOVE_SIDS = ("S-1-1-0",        # Everyone
                    "S-1-5-11",       # Authenticated Users
                    "S-1-5-32-545",   # BUILTIN\Users
                    "S-1-5-12")       # RESTRICTED
_ACL_KNOWN_NAME_SIDS = {
    "everyone": "S-1-1-0", "所有人": "S-1-1-0",
    "nt authority\\authenticated users": "S-1-5-11",
    "authenticated users": "S-1-5-11",
    "builtin\\users": "S-1-5-32-545", "users": "S-1-5-32-545",
    "nt authority\\restricted": "S-1-5-12", "restricted": "S-1-5-12",
    "creator owner": "S-1-3-0", "creator group": "S-1-3-1",
}
ACL_STATE_FILE = "acl-state.json"


def _acl_default_runner(cmd):
    return subprocess.run(cmd, capture_output=True, text=True,
                          errors="replace", timeout=300)


def _norm_path(p):
    return posixpath.normpath(str(p).replace("\\", "/")).casefold()


def _path_contains(parent, child):
    parent, child = _norm_path(parent), _norm_path(child)
    return child == parent or child.startswith(parent.rstrip("/") + "/")


def parse_icacls_principals(output, path):
    """Principals from `icacls <path>` output (one per ACE line)."""
    principals = []
    for line in (output or "").splitlines():
        if ":(" not in line:
            continue
        principal = line.split(":(", 1)[0].strip()
        # First line is "<path> <principal>"; path may contain
        # spaces, so strip only an exact (case-insensitive) prefix.
        if principal[:len(path)].casefold() == path.casefold() and \
                len(principal) > len(path):
            principal = principal[len(path):].strip()
        if principal and principal not in principals:
            principals.append(principal)
    return principals


def _icacls_failed_count(output):
    text = output or ""
    m = re.search(r"Failed processing (\d+)", text) or \
        re.search(r"处理 (\d+) 个文件时失败", text)
    return int(m.group(1)) if m else 0


def _is_keep_principal(principal, user_sid=None, user_name=None):
    p = principal.strip().casefold()
    if p in ("s-1-5-18", "system", "nt authority\\system"):
        return True
    if p in ("s-1-5-32-544", "administrators",
             "builtin\\administrators") or p.endswith("\\管理员"):
        return True
    if user_sid and p == user_sid.casefold():
        return True
    if user_name:
        name = user_name.strip().casefold()
        if p == name or p.endswith("\\" + name.split("\\")[-1]):
            return True
    return False


def verify_acl_output(output, path, user_sid=None, user_name=None):
    """(ok, problems): DACL must grant exactly user+SYSTEM+Admins,
    with no restricting-SID or other principal left."""
    principals = parse_icacls_principals(output, path)
    problems = []
    if not principals:
        problems.append("读不到 ACL（icacls 输出无主体）")
    for principal in principals:
        if not _is_keep_principal(principal, user_sid, user_name):
            problems.append(f"仍有非保留主体：{principal}")
    joined = [p.casefold() for p in principals]
    if not any(_is_keep_principal(p, user_sid, user_name)
               and p.casefold() not in ("s-1-5-18", "system",
                                        "nt authority\\system",
                                        "s-1-5-32-544", "administrators",
                                        "builtin\\administrators")
               and not p.casefold().endswith("\\管理员")
               for p in principals):
        problems.append("缺少当前用户主体（有锁死风险）")
    if not any(p in ("s-1-5-18", "system", "nt authority\\system")
               for p in joined):
        problems.append("缺少 SYSTEM 主体")
    if not any(p in ("s-1-5-32-544", "administrators",
                     "builtin\\administrators")
               or p.endswith("\\管理员") for p in joined):
        problems.append("缺少 Administrators 主体")
    return (not problems), problems


def _sid_string_from_bytes(raw):
    """SID wire bytes -> "S-1-..." string; ValueError if malformed."""
    if len(raw) < 8 or raw[0] != 1:
        raise ValueError("sid_malformed")
    count = raw[1]
    if len(raw) != 8 + 4 * count:
        raise ValueError("sid_length_mismatch")
    authority = int.from_bytes(raw[2:8], "big")
    subs = [int.from_bytes(raw[8 + 4 * i:12 + 4 * i], "little")
            for i in range(count)]
    return "S-1-%d" % authority + "".join("-%d" % v for v in subs)


def read_dacl_sids(path):
    """Principal SIDs in path's DACL (allow+deny), or None when the
    DACL is NULL/unreadable/not Windows. This is the ONLY trusted
    enumeration for ACL tightening: icacls text output is localized
    and, under a mismatched console codepage, the current user's
    (e.g. Chinese) name comes back garbled -- name matching then
    misclassifies the owner as an extra principal and /remove
    strips the owner's own grant (Y9000P 2026-12-30 incident).
    SIDs never garble."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        dacl, sd = ctypes.c_void_p(), ctypes.c_void_p()
        # SE_FILE_OBJECT=1, DACL_SECURITY_INFORMATION=0x4
        rc = advapi32.GetNamedSecurityInfoW(
            path, 1, 0x4, None, None, ctypes.byref(dacl), None,
            ctypes.byref(sd))
        try:
            if rc != 0 or not dacl.value:
                return None
            raw = ctypes.string_at(dacl.value, 8)
            acl_size = int.from_bytes(raw[2:4], "little")
            ace_count = int.from_bytes(raw[4:6], "little")
            if not 8 <= acl_size <= 1 << 20 or ace_count > 4096:
                return None
            raw = ctypes.string_at(dacl.value, acl_size)
            sids, off = [], 8
            for _ in range(ace_count):
                if off + 8 > acl_size:
                    return None
                ace_size = int.from_bytes(raw[off + 2:off + 4],
                                          "little")
                if ace_size < 8 or off + ace_size > acl_size:
                    return None
                sid = _sid_string_from_bytes(
                    raw[off + 8:off + ace_size])
                if sid not in sids:
                    sids.append(sid)
                off += ace_size
            return sids
        finally:
            if sd.value:
                kernel32.LocalFree(sd)
    except Exception:
        return None


def acl_remove_targets(user_sid, dacl_sids=None, before_principals=None):
    """icacls /remove arguments, SID-only, current user excluded
    BY SID. With a DACL SID list: every non-keep SID is removed by
    *SID and names are ignored entirely. Without one (DACL
    unreadable): only the known broad/creator SIDs are removed --
    an unknown named principal is NEVER removed, because it may be
    the garbled current user; verification then fails closed
    (not tightened, default stays direct) instead of locking the
    owner out."""
    keep = {s.casefold() for s in _ACL_KEEP_SIDS}
    if user_sid:
        keep.add(user_sid.casefold())
    remove = ["*" + sid for sid in _ACL_REMOVE_SIDS]
    if dacl_sids is not None:
        for sid in dacl_sids:
            target = "*" + sid
            if sid.casefold() not in keep and target not in remove:
                remove.append(target)
        return remove
    for principal in before_principals or []:
        sid = _ACL_KNOWN_NAME_SIDS.get(principal.strip().casefold())
        if sid and sid.casefold() not in keep:
            target = "*" + sid
            if target not in remove:
                remove.append(target)
    return remove


def verify_acl_sids(sids, user_sid):
    """(ok, problems): DACL SIDs must be exactly user+SYSTEM+Admins."""
    if sids is None:
        return False, ["读不到 DACL SID（NULL/不可读）"]
    have = {s.casefold() for s in sids}
    keep = {s.casefold() for s in _ACL_KEEP_SIDS}
    if user_sid:
        keep.add(user_sid.casefold())
    problems = []
    for sid in sids:
        if sid.casefold() not in keep:
            problems.append(f"仍有非保留主体 SID：{sid}")
    if not user_sid or user_sid.casefold() not in have:
        problems.append("缺少当前用户主体 SID（有锁死风险）")
    if "s-1-5-18" not in have:
        problems.append("缺少 SYSTEM 主体")
    if "s-1-5-32-544" not in have:
        problems.append("缺少 Administrators 主体")
    return (not problems), problems


def current_user_identity(runner=None, env=None):
    """(sid, name) of the current user; (None, name) or (None, None)
    when unknown. Never guess a grant target: tightening without a
    known user could lock the owner out, so callers fail closed."""
    env = os.environ if env is None else env
    runner = runner or _acl_default_runner
    try:
        out = runner(["whoami", "/user", "/fo", "csv", "/nh"])
        text = getattr(out, "stdout", "") or ""
        sid = re.search(r"S-1-5-21-[\d-]+", text)
        name = re.search(r'"([^"]+)"', text)
        if sid:
            return sid.group(0), (name.group(1) if name else None)
    except Exception:
        pass
    user = env.get("USERNAME")
    if user:
        domain = env.get("USERDOMAIN")
        return None, (f"{domain}\\{user}" if domain else user)
    return None, None


def acl_guard_reason(path, workspace=None, env=None,
                     allow_containing_workspace=False):
    """Refuse to recursively re-ACL roots/system/shared dirs."""
    env = os.environ if env is None else env
    if not path or not os.path.isdir(path):
        return "目录不存在"
    norm = _norm_path(path)
    if norm in ("/", ".") or re.fullmatch(r"[a-z]:/?", norm):
        return "拒绝收紧磁盘根目录"
    home = env.get("USERPROFILE") or env.get("HOME") or \
        os.path.expanduser("~")
    if home and norm == _norm_path(home):
        return "拒绝收紧用户主目录本身"
    for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)",
                "ProgramData", "LOCALAPPDATA", "APPDATA"):
        base = env.get(var)
        if base and _path_contains(base, path) and \
                var in ("SystemRoot", "ProgramFiles",
                        "ProgramFiles(x86)", "ProgramData"):
            return f"位于系统/共享目录（{var}）内，不递归改 ACL"
        if base and norm == _norm_path(base):
            return f"拒绝收紧 {var} 本身"
    if workspace:
        if _path_contains(workspace, path):
            return "位于白名单工作区内，不收紧工作区"
        if _path_contains(path, workspace) and \
                not allow_containing_workspace:
            return "包含白名单工作区，不递归收紧"
    return None


def verify_children_acl(path, user_sid, dacl_reader, limit=5000):
    """Problems for child files/dirs whose DACL is empty/unreadable
    or lacks the user. Root-only verification missed empty-DACL
    children on Y9000P 2026-12-30 (audit log + exes unreadable /
    unexecutable while the root looked tightened)."""
    problems = []
    if not dacl_reader or not user_sid:
        return problems
    seen = 0
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            seen += 1
            if seen > limit:
                problems.append(f"子项超过 {limit} 个，未全量复核 ACL")
                return problems
            child = os.path.join(root, name)
            sids = dacl_reader(child)
            if not sids:
                problems.append(f"子项 DACL 为空/不可读：{child}")
            elif user_sid.casefold() not in {s.casefold() for s in sids}:
                problems.append(f"子项缺少当前用户主体：{child}")
            if len(problems) >= 5:
                return problems
    return problems


def tighten_dir_acl(path, runner=None, user_sid=None, user_name=None,
                    dacl_reader=None):
    """icacls one tree to user+SYSTEM+Administrators, then verify.
    Removal targets are built from DACL SIDs with the current user
    excluded by SID (acl_remove_targets); icacls display names are
    never trusted for removal (localized/garbled names stripped the
    owner's grant on Y9000P 2026-12-30). Without a known user SID
    nothing is touched. Returns {path, ok, detail}."""
    real_runner = runner is None
    runner = runner or _acl_default_runner
    if dacl_reader is None and real_runner:
        dacl_reader = read_dacl_sids
    if not user_sid:
        return {"path": path, "ok": False,
                "detail": "无法确定当前用户 SID，未改 ACL（防锁死；"
                          "不按名称猜测移除名单）"}
    try:
        pre = runner(["icacls", path])
        if getattr(pre, "returncode", 1) != 0:
            return {"path": path, "ok": False,
                    "detail": f"icacls 读取失败 rc={pre.returncode}"}
        before = parse_icacls_principals(pre.stdout, path)
        before_sids = dacl_reader(path) if dacl_reader else None
        grant = runner(["icacls", path, "/inheritance:r",
                        "/grant:r", f"*{user_sid}:(OI)(CI)F",
                        "*S-1-5-18:(OI)(CI)F",
                        "*S-1-5-32-544:(OI)(CI)F",
                        "/T", "/C", "/Q"])
        if getattr(grant, "returncode", 1) != 0 or \
                _icacls_failed_count(grant.stdout):
            return {"path": path, "ok": False,
                    "detail": "icacls 授权/去继承失败"
                              f" rc={grant.returncode} "
                              f"failed={_icacls_failed_count(grant.stdout)}"}
        remove = acl_remove_targets(user_sid, before_sids, before)
        removed = runner(["icacls", path, "/remove"] + remove +
                         ["/T", "/C", "/Q"])
        if getattr(removed, "returncode", 1) != 0 or \
                _icacls_failed_count(removed.stdout):
            return {"path": path, "ok": False,
                    "detail": "icacls 移除多余主体失败"
                              f" rc={removed.returncode} "
                              f"failed={_icacls_failed_count(removed.stdout)}"}
        if dacl_reader:
            ok, problems = verify_acl_sids(dacl_reader(path), user_sid)
            problems = problems + verify_children_acl(
                path, user_sid, dacl_reader)
            ok = not problems
        else:
            after = runner(["icacls", path])
            if getattr(after, "returncode", 1) != 0:
                return {"path": path, "ok": False,
                        "detail": "icacls 复核读取失败 "
                                  f"rc={after.returncode}"}
            ok, problems = verify_acl_output(after.stdout, path,
                                             user_sid, user_name)
        return {"path": path, "ok": ok,
                "detail": ("已收紧为本人+SYSTEM+Administrators 并复核通过"
                           if ok else "复核未通过：" + "；".join(problems))}
    except Exception as e:
        return {"path": path, "ok": False, "detail": f"ACL 收紧异常：{e}"}


def _acl_targets(install_dir, data_dir, workspace, env):
    """[(path, allow_containing_workspace)] deduped: a nested tree
    is covered by its outer tree unless the outer is guard-refused."""
    raw = []
    if install_dir:
        raw.append((install_dir, True))
    if data_dir and _norm_path(data_dir) not in \
            [_norm_path(p) for p, _ in raw]:
        raw.append((data_dir, False))
    targets = []
    for path, allow_ws in raw:
        covered = any(
            other != path and _path_contains(other, path)
            and not acl_guard_reason(other, workspace, env, other_allow)
            for other, other_allow in raw)
        if not covered:
            targets.append((path, allow_ws))
    return targets


def tighten_install_acl(install_dir, data_dir, workspace=None,
                        runner=None, env=None, platform=None,
                        dacl_reader=None):
    """Tighten install+data trees. tightened only if every target
    verified; that (plus sandbox hardware verification) is what
    allows a sandbox default on Windows."""
    if (env or os.environ).get("MUSE_PC_SUITE_SKIP_ACL") == "1":
        return {"applicable": False, "tightened": False, "dirs": [],
                "detail": "已按环境变量跳过 ACL 收紧（CI 冒烟）"}
    if not _is_windows(platform):
        return {"applicable": False, "tightened": False, "dirs": [],
                "detail": "非 Windows，无需 icacls 收紧"}
    env = os.environ if env is None else env
    runner = runner or _acl_default_runner
    user_sid, user_name = current_user_identity(runner, env)
    dirs = []
    for path, allow_ws in _acl_targets(install_dir, data_dir,
                                       workspace, env):
        reason = acl_guard_reason(path, workspace, env, allow_ws)
        if reason:
            dirs.append({"path": path, "ok": False, "detail": reason})
        else:
            dirs.append(tighten_dir_acl(path, runner, user_sid,
                                        user_name,
                                        dacl_reader=dacl_reader))
    tightened = bool(dirs) and all(d["ok"] for d in dirs)
    return {"applicable": True, "tightened": tightened, "dirs": dirs,
            "user_sid": user_sid, "user_name": user_name,
            "detail": ("安装/数据目录 ACL 已收紧并复核通过"
                       if tightened else
                       "ACL 未完全收紧：" + "；".join(
                           f"{d['path']} {d['detail']}"
                           for d in dirs if not d["ok"]))}


def verify_install_acl(install_dir, data_dir, workspace=None,
                       runner=None, env=None, platform=None,
                       user_sid=None, user_name=None, dacl_reader=None):
    """Read-only re-check (later launches): no recursive icacls."""
    if not _is_windows(platform):
        return {"applicable": False, "tightened": False, "dirs": [],
                "detail": "非 Windows，无需 icacls 收紧"}
    env = os.environ if env is None else env
    if dacl_reader is None and runner is None:
        dacl_reader = read_dacl_sids
    runner = runner or _acl_default_runner
    if not user_sid and not user_name:
        user_sid, user_name = current_user_identity(runner, env)
    dirs = []
    for path, _allow in _acl_targets(install_dir, data_dir,
                                     workspace, env):
        try:
            if dacl_reader and user_sid:
                ok, problems = verify_acl_sids(dacl_reader(path),
                                               user_sid)
                dirs.append({"path": path, "ok": ok,
                             "detail": "复核通过" if ok else
                             "复核未通过：" + "；".join(problems)})
                continue
            out = runner(["icacls", path])
            if getattr(out, "returncode", 1) != 0:
                dirs.append({"path": path, "ok": False,
                             "detail": f"icacls 读取失败 rc={out.returncode}"})
                continue
            ok, problems = verify_acl_output(out.stdout, path,
                                             user_sid, user_name)
            dirs.append({"path": path, "ok": ok,
                         "detail": "复核通过" if ok else
                         "复核未通过：" + "；".join(problems)})
        except Exception as e:
            dirs.append({"path": path, "ok": False,
                         "detail": f"ACL 复核异常：{e}"})
    tightened = bool(dirs) and all(d["ok"] for d in dirs)
    return {"applicable": True, "tightened": tightened, "dirs": dirs,
            "user_sid": user_sid, "user_name": user_name,
            "detail": ("安装/数据目录 ACL 已收紧并复核通过"
                       if tightened else "ACL 复核未通过")}


def _acl_for_run(data_dir, install_dir, workspace, runner, env,
                 platform, force, dacl_reader=None):
    """New installs (force) and pre-ACL installs tighten once;
    verified installs only re-check; a recorded failure is not
    retried recursively on every launch (delete acl-state.json
    in the data dir to retry after fixing permissions)."""
    if not _is_windows(platform):
        return {"applicable": False, "tightened": False, "dirs": [],
                "detail": "非 Windows，无需 icacls 收紧"}
    state_path = os.path.join(data_dir, ACL_STATE_FILE)
    targets_key = [_norm_path(p) for p in (install_dir, data_dir) if p]
    marker = None
    try:
        with open(state_path, encoding="utf-8") as f:
            marker = json.load(f)
    except Exception:
        marker = None
    if marker and marker.get("targets") == targets_key and not force:
        if marker.get("tightened"):
            checked = verify_install_acl(
                install_dir, data_dir, workspace, runner, env, platform,
                user_sid=marker.get("user_sid"),
                user_name=marker.get("user_name"),
                dacl_reader=dacl_reader)
            if checked["tightened"]:
                return checked
            # Everyone crept back: fall through and re-tighten.
        else:
            return {"applicable": True, "tightened": False, "dirs": [],
                    "detail": marker.get("detail", "ACL 上次收紧失败")
                    + "（未重复尝试；修复权限后删数据目录 "
                    + ACL_STATE_FILE + " 再启动可重试）"}
    result = tighten_install_acl(install_dir, data_dir, workspace,
                                 runner, env, platform,
                                 dacl_reader=dacl_reader)
    try:
        tmp = state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"tightened": result["tightened"],
                       "targets": targets_key,
                       "detail": result["detail"],
                       "user_sid": result.get("user_sid"),
                       "user_name": result.get("user_name")},
                      f, ensure_ascii=False, indent=2)
        os.replace(tmp, state_path)
    except OSError:
        pass
    return result


def default_install_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def detect_tailscale(runner=None, which=None):
    """Return {'installed': bool, 'ip': str|None, 'hint': str}."""
    which = which or shutil.which
    exe = which("tailscale")
    if not exe and sys.platform.startswith("win"):
        for p in (r"C:\Program Files\Tailscale\tailscale.exe",
                  r"C:\Program Files (x86)\Tailscale\tailscale.exe"):
            if os.path.exists(p):
                exe = p
                break
    if not exe:
        return {"installed": False, "ip": None,
                "hint": "未检测到 Tailscale：请到 https://tailscale.com/download "
                        "安装并登录同一账号，Muse 才能经内网连到这台电脑；"
                        "装好后重开本软件即可自动识别。"}
    runner = runner or (lambda cmd: subprocess.run(
        cmd, capture_output=True, text=True, timeout=5))
    try:
        out = runner([exe, "ip", "-4"])
        ip = (out.stdout or "").strip().splitlines()[0].strip()
        if ip.startswith("100."):
            return {"installed": True, "ip": ip, "hint": ""}
    except Exception:
        pass
    return {"installed": True, "ip": None,
            "hint": "Tailscale 已安装但没拿到内网 IP：请确认已登录并连接，"
                    "然后重开本软件。"}


def autostart_command(exe_path):
    return f'"{exe_path}"'


def install_autostart(exe_path, method="startup", runner=None, startup_dir=None):
    """method: 'startup' (.cmd in Startup folder, no admin) or
    'schtasks' (logon scheduled task). Returns description string."""
    if method == "schtasks":
        cmd = ["schtasks", "/Create", "/TN", APP_NAME, "/TR",
               autostart_command(exe_path), "/SC", "ONLOGON", "/F"]
        runner = runner or (lambda c: subprocess.run(c, capture_output=True, text=True))
        r = runner(cmd)
        if getattr(r, "returncode", 0) != 0:
            raise RuntimeError(f"schtasks failed: {getattr(r, 'stderr', '')}")
        return "已创建登录计划任务 MusePCSuite"
    startup_dir = startup_dir or os.path.join(
        os.environ.get("APPDATA", os.path.expanduser("~")),
        "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
    os.makedirs(startup_dir, exist_ok=True)
    path = os.path.join(startup_dir, APP_NAME + ".cmd")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f'@echo off\r\nstart "" {autostart_command(exe_path)}\r\n')
    return f"已写入启动文件夹：{path}"


def run_first_run(data_dir=None, workspace=None, tailscale=None,
                  install_dir=None, acl_runner=None, platform=None,
                  env=None, acl_dacl_reader=None):
    """Idempotent setup. Returns info dict for UI/CLI display.

    Windows: install/data ACLs are tightened (icacls) BEFORE the
    key/config are created, so both inherit the tightened DACL and
    the new config's shell_mode can take the verified result into
    account. Existing configs keep their shell_mode either way."""
    data_dir = data_dir or default_data_dir()
    workspace = workspace or default_workspace()
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(workspace, exist_ok=True)
    key_path = os.path.join(data_dir, "agent-key.txt")
    config_path = os.path.join(data_dir, "config.json")
    ts = tailscale if tailscale is not None else detect_tailscale()
    bind = ts["ip"] or "127.0.0.1"
    acl = _acl_for_run(data_dir, install_dir or default_install_dir(),
                       workspace, acl_runner, env, platform,
                       force=not os.path.exists(config_path),
                       dacl_reader=acl_dacl_reader)
    created_key = ensure_key(key_path)
    port = choose_port(bind) if not os.path.exists(config_path) else DEFAULT_PORT
    created_cfg = ensure_config(config_path, data_dir, workspace, bind,
                                port, platform=platform,
                                acl_tightened=acl["tightened"])
    # report effective bind from existing config if there was one
    shell_mode = None
    try:
        with open(config_path, encoding="utf-8") as f:
            cfg = json.load(f)
        bind, port = cfg.get("bind_host", bind), cfg.get("port", DEFAULT_PORT)
        roots = cfg.get("allowedRoots", [workspace])
        shell_mode = cfg.get("shell_mode")
    except Exception:
        port, roots = DEFAULT_PORT, [workspace]
    pairing_code, pairing_expires = (None, None)
    if created_key or created_cfg:
        pairing_code, pairing_expires = create_pairing_code(data_dir)
    return {
        "pairing_code": pairing_code, "pairing_expires": pairing_expires,
        "data_dir": data_dir, "workspace": workspace, "key_file": key_path,
        "config_file": config_path, "created_key": created_key,
        "created_config": created_cfg, "bind_host": bind, "port": port,
        "allowed_roots": roots, "tailscale": ts, "acl": acl,
        "shell_mode": shell_mode,
        "address": f"http://{bind}:{port}",
        "first_run": created_key or created_cfg,
    }


def create_pairing_code(data_dir, ttl=600, max_attempts=5):
    """Mint a pairing code into the shared store the agent reads on
    boot (wizard runs before the agent starts). Returns (code, expires)
    or (None, None) if the pairing module is unavailable."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from core.pairing import PairingStore
        store = PairingStore(os.path.join(data_dir, "agent-pairing.json"))
        return store.create_code(ttl=ttl, max_attempts=max_attempts)
    except Exception:
        return None, None


def pairing_pending_count(data_dir):
    """待本机同意的配对请求数；读不到按 0（不阻塞向导倒计时刷新）。"""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from core.pairing import PairingStore
        store = PairingStore(os.path.join(data_dir, "agent-pairing.json"))
        return len(store.pending_claims())
    except Exception:
        return 0


# GUI capability tiers (clean-environment honesty): file/shell/launch
# need only the standard library. Screenshot/OCR need Pillow (+ WinRT
# OCR bindings on Windows); ui_* control-tree actions need the external
# FlaUI bridge process, which is NOT bundled (separate .NET component,
# no source in this repo). The exe build bundles Pillow+WinRT; source
# installs add them via setup_gui_deps.py. Missing pieces degrade only
# their own tier and are reported here, never silently.
GUI_PIP_PACKAGES = ("Pillow", "winrt-Windows.Media.Ocr",
                    "winrt-Windows.Globalization", "winrt-Windows.Storage",
                    "winrt-Windows.Graphics.Imaging")


def gui_capabilities(env=None, probe=None, find_spec=None):
    """Return per-tier availability + one-step fix hints. Pure-ish:
    probe(host, port)->bool and find_spec(name) are injectable for tests."""
    import importlib.util
    env = os.environ if env is None else env
    find_spec = find_spec or importlib.util.find_spec

    def has(mod):
        try:
            return find_spec(mod) is not None
        except Exception:
            return False

    pillow = has("PIL")
    winrt = has("winrt.windows.media.ocr")
    if probe is None:
        def probe(host, port):
            import socket
            try:
                with socket.create_connection((host, port), timeout=1):
                    return True
            except OSError:
                return False
    bridge_up = bool(probe("127.0.0.1", 8100))
    key_candidates = [env.get("MUSE_FLAUI_BRIDGE_KEY"),
                      os.path.join(default_data_dir(env),
                                   "flaui-bridge-key.txt")]
    bridge_key = any(p and os.path.exists(p) for p in key_candidates)
    frozen = bool(getattr(sys, "frozen", False))
    caps = {
        "screenshot": pillow,
        "ocr": bool(pillow and winrt),
        "ui_tree_click": bool(bridge_up and bridge_key),
        "pillow": pillow, "winrt_ocr": winrt,
        "flaui_bridge_up": bridge_up, "flaui_bridge_key": bridge_key,
        "frozen": frozen, "hints": [],
    }
    if not pillow or (sys.platform.startswith("win") and not winrt):
        if frozen:
            caps["hints"].append(
                "截图/OCR 依赖本应随 exe 打包，当前缺失说明安装包不完整："
                "请重新下载完整便携包，或用源码版运行 setup_gui_deps.py 补装。")
        else:
            caps["hints"].append(
                "截图/OCR 依赖未装（源码版）：运行 python setup_gui_deps.py "
                "一键补装 Pillow" + ("+WinRT OCR" if sys.platform.startswith("win") else "")
                + "；不装不影响文件/Shell/启动程序。")
    if not caps["ui_tree_click"]:
        caps["hints"].append(
            "UI 控件树/按控件点击需要外部 FlaUI 桥（127.0.0.1:8100，"
            "不在安装包内、需另行部署并把桥密钥放到数据目录 "
            "flaui-bridge-key.txt 或设 MUSE_FLAUI_BRIDGE_KEY）；"
            "没有它时 ui_* 动作会明确报错，其余功能不受影响，"
            "截图+坐标点击仍可用（需 Pillow）。")
    return caps


def gui_capability_lines(caps=None):
    caps = caps or gui_capabilities()
    def mark(ok):
        return "可用" if ok else "不可用"
    lines = [f"GUI 能力：截图 {mark(caps['screenshot'])} / "
             f"OCR {mark(caps['ocr'])} / "
             f"UI 控件点击 {mark(caps['ui_tree_click'])}"
             "（文件/Shell/启动程序不依赖这些）"]
    lines.extend(caps["hints"])
    return lines


def acl_line(info):
    """One honest ACL/shell-default line for wizard/CLI, or None
    off Windows. Sandbox default needs BOTH the ACL tightening and
    the hardware-verified sandbox (2026-12-30 Y9000P evidence)."""
    acl = info.get("acl") or {}
    if not acl.get("applicable"):
        return None
    if acl.get("tightened"):
        return ("目录权限：安装/数据目录已收紧为仅本人+SYSTEM+"
                "Administrators（已移除 Everyone 等并复核）；"
                f"命令模式默认 {info.get('shell_mode') or 'direct'}"
                "（沙箱已实机验证，ACL 证据成立时按 shell 档执行；"
                "ACL 被放宽会自动降回 unsafe 确认）。")
    return ("目录权限：安装/数据目录 ACL 未完全收紧（"
            + acl.get("detail", "原因未知")
            + "）；命令模式保持 direct，不默认启用沙箱。")


def info_text(info):
    lines = [
        "Muse PC Suite 已就绪" if not info["first_run"] else "首次运行设置完成",
        f"连接地址：{info['address']}",
        f"白名单目录：{', '.join(info['allowed_roots'])}",
        "默认权限：只读；写文件/命令/GUI 需在控制中心开启且逐次确认。",
    ]
    if acl_line(info):
        lines.append(acl_line(info))
    if info.get("pairing_code"):
        lines.append(f"配对码：{info['pairing_code']}（10 分钟有效、只能用一次）")
        lines.append("把连接地址和配对码告诉你的 Muse，它提交后你在控制中心"
                     "点同意即可；主密钥不用发、也不用看。")
    else:
        lines.append("在控制中心设置页生成配对码，把地址和配对码告诉你的 Muse，"
                     "它提交后你本机点同意即可；主密钥不用发、也不用看。")
    if info["tailscale"]["hint"]:
        lines.append(info["tailscale"]["hint"])
    lines.extend(gui_capability_lines(info.get("gui_capabilities")))
    return "\n".join(lines)


def _overlaps(a, b):
    """True if real paths a/b are equal or one contains the other."""
    a, b = os.path.realpath(a), os.path.realpath(b)
    if os.name == "nt":
        a, b = a.casefold(), b.casefold()
    sep = os.sep
    return a == b or a.startswith(b.rstrip(sep) + sep) or \
        b.startswith(a.rstrip(sep) + sep)


def validate_allowed_root(workspace, data_dir=None, install_dir=None):
    """选根校验（审计 P0-2）：白名单根不得与代理安装/数据目录重叠
    （含其子树、被其包含、或包含它），否则文件接口能读写配置/代码/
    备份密钥。唯一例外是安装目录下的 workspace 子目录（默认工作区，
    其余安装子树仍被代理整棵拒绝）。返回错误字符串或 None。"""
    if not workspace or not isinstance(workspace, str):
        return "白名单目录不能为空"
    install_dir = install_dir or os.path.dirname(
        os.path.abspath(__file__))
    ws = os.path.join(install_dir, "workspace")
    if _overlaps(workspace, ws) and (
            os.path.realpath(workspace) == os.path.realpath(ws)
            or os.path.realpath(workspace).startswith(
                os.path.realpath(ws) + os.sep)):
        pass  # designated workspace subtree is allowed
    elif _overlaps(workspace, install_dir):
        return ("白名单目录不能与代理安装目录重叠（会暴露配置/代码/"
                "密钥），请选一个独立目录")
    if data_dir and _overlaps(workspace, data_dir):
        return ("白名单目录不能与代理数据目录重叠（会暴露配置/密钥），"
                "请选一个独立目录")
    return None


def set_allowed_root(config_path, workspace):
    """向导里改白名单目录：更新 config 的 allowedRoots 并建目录。
    与安装/数据目录重叠的根直接拒绝（ValueError），不落盘。"""
    with open(config_path, encoding="utf-8") as f:
        cfg = json.load(f)
    if cfg.get("allowedRoots") == [workspace]:
        return False  # unchanged legacy root: startup self-check warns
    data_dir = os.path.dirname(os.path.abspath(config_path))
    err = validate_allowed_root(workspace, data_dir=data_dir)
    if err:
        raise ValueError(err)
    os.makedirs(workspace, exist_ok=True)
    cfg["allowedRoots"] = [workspace]
    tmp = config_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, config_path)
    return True


def apply_wizard_result(info, result, exe_path=None):
    """把向导选择落盘：白名单目录 + 开机自启。返回是否启动。"""
    if result.get("workspace"):
        set_allowed_root(info["config_file"], result["workspace"])
    if result.get("autostart") and exe_path:
        install_autostart(exe_path, method="startup")
    return bool(result.get("start"))


def cli_wizard(info, exe_path=None, input_fn=None, print_fn=print):
    """无 PySide6 时的命令行引导：同六步口径，不崩、零密码。"""
    if input_fn is None:
        import builtins
        input_fn = builtins.input
    print_fn("Muse PC Suite 首次引导（命令行版）")
    print_fn("1/6 欢迎：让 Muse 安全地操作这台电脑，全程不用输入密码，"
             "密钥已自动生成保存在本机。")
    print_fn(f"2/6 白名单目录：{', '.join(info['allowed_roots'])}"
             "（白名单之外 Muse 碰不到，之后可在控制中心调整）")
    print_fn("3/6 权限：默认只读；写入/命令/界面/高风险默认关，"
             "开启后敏感动作逐次确认。")
    if acl_line(info):
        print_fn("    " + acl_line(info))
    for line in gui_capability_lines(info.get("gui_capabilities")):
        print_fn("    " + line)
    ts = info["tailscale"]
    if ts.get("ip"):
        print_fn(f"4/6 Tailscale：已连接，内网地址 {ts['ip']}")
    else:
        print_fn("4/6 Tailscale：" + (ts.get("hint") or "未连接，暂时只能本机回环。"))
    print_fn(f"5/6 连接地址：{info['address']}")
    if info.get("pairing_code"):
        print_fn(f"    配对码：{info['pairing_code']}（10 分钟有效、只能用一次）")
        print_fn("    把地址和配对码告诉你的 Muse，它提交后你在控制中心点同意；"
                 "主密钥不用发、也不用看。")
    else:
        print_fn("    在控制中心设置页生成配对码告诉 Muse，本机点同意即可。")
    try:
        auto = input_fn("6/6 开机自启？[y/N] ").strip().lower() == "y"
        start = input_fn("现在开始使用？[Y/n] ").strip().lower() != "n"
    except EOFError:
        auto, start = False, True
    return apply_wizard_result(
        info, {"start": start, "autostart": auto,
               "workspace": info["allowed_roots"][0]}, exe_path=exe_path)


def show_wizard(info, exe_path=None):
    """Qt 向导优先（与控制中心同一设计系统）；无 PySide6 降级命令行。
    返回 True 表示用户选择现在启动。"""
    try:
        import wizard_qt
    except Exception:
        return cli_wizard(info, exe_path=exe_path)
    try:
        result = wizard_qt.show_wizard_qt(info, exe_path=exe_path)
    except Exception:
        return cli_wizard(info, exe_path=exe_path)
    return apply_wizard_result(info, result, exe_path=exe_path)


if __name__ == "__main__":
    info = run_first_run()
    if "--check" in sys.argv or "--init" in sys.argv:
        print(info_text(info))
    else:
        show_wizard(info, exe_path=sys.executable if getattr(sys, "frozen", False) else None)
