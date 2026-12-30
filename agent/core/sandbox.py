"""Optional write-restricted sandbox for shell execution (item 40).

Audit fix P0-3 (2026-12-30): bubblewrap now also masks READS —
the real home directory, credential stores (~/.ssh, ~/.aws, ...)
and the agent install/data dirs are tmpfs-masked, only the cwd is
bound back in. Without bubblewrap the strength is "weak" and the
agent raises such commands to the unsafe tier with the reason
shown (never a silent boundary claim).

Windows restricted-token sandbox: real-machine verified on
Y9000P (Win11, 2026-12-30) through the formal /exec channel —
command runs, workspace write succeeds, reading the agent key is
denied (UnauthorizedAccessException), writing outside the
workspace is denied. The label is nevertheless EVIDENCE-GATED,
not a blanket claim: the restricting SIDs include Everyone /
Authenticated Users / Builtin Users / RESTRICTED (PowerShell
init needs them), so the boundary holds only while the agent
install/data tree grants none of those broad principals. Every
strength() call re-checks the DACLs of the agent directory and
the key file; only when neither grants a broad principal beyond
traverse/synchronize is the label "windows-restricted-token"
(classified shell tier). Any broad grant, NULL DACL, unreadable
DACL or missing key file keeps
"windows-restricted-token-unverified" (raised to unsafe) —
fail-closed, so loosening the ACL later automatically revokes
the verified label.

Two modes, chosen by the user in the control center:
- "sandbox" (default for NEW POSIX installs; Windows defaults to
  direct until the restricted-token path runs on real hardware AND
  the install/data ACL is tightened — see default_shell_mode):
  each command runs one-shot with
  cwd inside the whitelist, sensitive environment variables stripped,
  output capped, timeout kills the whole process tree, and writes
  restricted to the working directory where the platform supports it:
  * POSIX with bubblewrap: root fs read-only, cwd bind-mounted rw
    (real write restriction, verified on the VM).
  * POSIX without bubblewrap: directory/env/timeout constraints only;
    the result reports sandbox_strength="weak" so nobody mistakes it
    for a hard boundary.
  * Windows: restricted token + Job Object via ctypes, verified
    on Y9000P 2026-12-30 (see evidence gate above). ANY failure
    raises SandboxUnavailable and the command does NOT run —
    fail-closed, never a silent downgrade to direct execution.
- "direct" (existing installs without shell_mode keep this): the
  resident shell pool, unchanged behavior.

Sandboxing does not replace confirmation: shell/unsafe tiers still
require per-action confirmation in both modes.
"""
import base64, hashlib, json, os, re, shutil, subprocess, sys
import threading, time

SHELL_MODES = ("sandbox", "direct")
MAX_OUTPUT_CHARS = 1_000_000

_SENSITIVE_ENV = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|SESSION|COOKIE|"
    r"PRIVATE|BEARER|API_?KEY)", re.IGNORECASE)


class SandboxUnavailable(Exception):
    """Sandbox could not be established; command must not run at all."""


def normalize_shell_mode(value, default="direct"):
    return value if value in SHELL_MODES else default


# Windows sandbox verification gate. Evidence (2026-12-30, Y9000P
# Win11, agent restarted onto this sandbox.py, formal /exec
# channel, shell_mode=sandbox, cwd=E:\Muse\sandbox-verify):
# PowerShell child runs (marker + cwd + MUSE_SANDBOX=1), workspace
# write+readback succeeds, reading the agent key is denied
# (UnauthorizedAccessException, no key material returned), writing
# E:\Muse\sandbox-verify-outside.txt is denied and the file does
# not exist afterwards. Agent-tree ACL at the time: user +
# muse-agent + SYSTEM + Administrators only (no Everyone/Users).
# This constant records that the mechanism runs on real hardware;
# it is NOT sufficient alone — strength() additionally re-checks
# the live DACL evidence on every call (see
# windows_sandbox_evidence), and default_shell_mode additionally
# requires the install/data ACL tightening (first_run.tighten_*).
WINDOWS_SANDBOX_VERIFIED = True


def default_shell_mode(platform=None, acl_tightened=False,
                       windows_verified=None):
    """Default for new installs. POSIX: sandbox (bubblewrap verified
    / weak labelled). Windows: sandbox only when BOTH gates pass —
    install/data ACL tightened+verified (acl_tightened, so the
    Everyone restricting SID cannot read the agent key) AND the
    restricted-token sandbox verified on real hardware
    (WINDOWS_SANDBOX_VERIFIED, True since the 2026-12-30 Y9000P
    formal-channel evidence above). Without the ACL gate Windows
    defaults to direct. Explicit user choice of sandbox is still
    honored (fail-closed, never silent downgrade), and strength()
    keeps the unverified label until the live DACL evidence holds.
    """
    if (platform or os.name) != "nt":
        return "sandbox"
    verified = (WINDOWS_SANDBOX_VERIFIED if windows_verified is None
                else windows_verified)
    return "sandbox" if (acl_tightened and verified) else "direct"


def resolve_shell_mode(cfg, config_existed, acl_tightened=False):
    """New installs default per default_shell_mode(); an existing
    config without the field keeps direct so upgrades never change
    behavior silently."""
    if isinstance(cfg, dict) and cfg.get("shell_mode") in SHELL_MODES:
        return cfg["shell_mode"]
    if config_existed:
        return "direct"
    return default_shell_mode(acl_tightened=acl_tightened)


def scrub_env(env, cwd):
    """Strip sensitive variables; point HOME/TEMP inside the workspace."""
    out = {k: v for k, v in (env or {}).items()
           if not _SENSITIVE_ENV.search(k)}
    tmp = os.path.join(cwd, ".muse-sandbox-tmp")
    out["HOME"] = cwd
    out["USERPROFILE"] = cwd
    out["APPDATA"] = os.path.join(tmp, "AppData", "Roaming")
    out["LOCALAPPDATA"] = os.path.join(tmp, "AppData", "Local")
    out["TMP"] = out["TEMP"] = out["TMPDIR"] = tmp
    out["MUSE_SANDBOX"] = "1"
    return out


def _kill_tree(proc):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=10)
        else:
            os.killpg(os.getpgid(proc.pid), 9)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _run_capped(argv, cwd, env, timeout, strength):
    """One-shot run: drain-and-truncate output, timeout kills the tree."""
    try:
        proc = subprocess.Popen(
            argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", bufsize=1,
            start_new_session=(os.name != "nt"))
    except Exception as e:
        raise SandboxUnavailable(f"sandbox_start_failed:{e}")
    lines, total, truncated = [], 0, False

    def _drain():
        nonlocal total, truncated
        try:
            for line in proc.stdout:
                if total < MAX_OUTPUT_CHARS:
                    lines.append(line[:MAX_OUTPUT_CHARS - total])
                    total += len(line)
                else:
                    truncated = True
        except Exception:
            pass

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        reader.join(timeout=2)
        return {"ok": False, "stdout": "".join(lines), "stderr": "timeout",
                "code": -1, "shell_mode": "sandbox",
                "sandbox_strength": strength}
    reader.join(timeout=2)
    out = "".join(lines)
    if truncated:
        out += "\n[output truncated at 1MB]"
    return {"ok": code == 0, "stdout": out, "stderr": "", "code": code,
            "shell_mode": "sandbox", "sandbox_strength": strength}


WIN_STRENGTH_VERIFIED = "windows-restricted-token"
WIN_STRENGTH_UNVERIFIED = "windows-restricted-token-unverified"

# Restricting SIDs that are also broad principals: if the agent
# tree grants any of these, the restricted child passes the second
# access check through them and can read the key. Everyone
# S-1-1-0, Authenticated Users S-1-5-11, Builtin Users
# S-1-5-32-545, RESTRICTED S-1-5-12. (User/SYSTEM/Administrators/
# muse-agent grants do not help the child: none is a restricting
# SID.) Keep in sync with _restricting_sids.
_BROAD_SIDS = frozenset({(1, (0,)), (5, (11,)), (5, (32, 545)),
                         (5, (12,))})
# Masks that do not expose content: FILE_TRAVERSE/EXECUTE (0x20,
# needed on ancestors) and SYNCHRONIZE (0x00100000). Any other
# granted bit (read/write/delete/generic-*) counts as broad access.
_HARMLESS_MASK = 0x20 | 0x00100000
_ACE_ALLOW = 0
_ACE_DENY = 1


def _parse_dacl_aces(raw):
    """Parse a Windows ACL byte blob -> [{type, flags, mask, sid}].
    Pure (POSIX-testable). ValueError on anything malformed or on
    ACE types we do not model (object/callback ACEs): callers treat
    that as no evidence, fail-closed."""
    if not raw or len(raw) < 8:
        raise ValueError("acl_too_short")
    acl_size = int.from_bytes(raw[2:4], "little")
    ace_count = int.from_bytes(raw[4:6], "little")
    if acl_size > len(raw) or ace_count > 4096:
        raise ValueError("acl_header_implausible")
    aces, off = [], 8
    for _ in range(ace_count):
        if off + 8 > acl_size:
            raise ValueError("ace_truncated")
        ace_type, ace_flags = raw[off], raw[off + 1]
        ace_size = int.from_bytes(raw[off + 2:off + 4], "little")
        mask = int.from_bytes(raw[off + 4:off + 8], "little")
        if ace_size < 8 or off + ace_size > acl_size:
            raise ValueError("ace_size_implausible")
        if ace_type not in (_ACE_ALLOW, _ACE_DENY):
            raise ValueError(f"ace_type_unmodelled:{ace_type}")
        sid = _sid_tuple_from_bytes(raw[off + 8:off + ace_size])
        aces.append({"type": ace_type, "flags": ace_flags,
                     "mask": mask, "sid": sid})
        off += ace_size
    return aces


def _aces_grant_broad(aces):
    """True if any ALLOW ACE grants a broad principal more than
    traverse/synchronize. DENY ACEs are ignored (never let a deny
    cancel an allow in this check — stricter is fail-closed)."""
    for ace in aces or []:
        if ace.get("type") != _ACE_ALLOW:
            continue
        if ace.get("sid") in _BROAD_SIDS and \
                ace.get("mask", 0) & ~_HARMLESS_MASK:
            return True
    return False


def _evidence_ok(ace_lists):
    """All checked paths must have a readable, non-NULL DACL with
    no broad grant. None entry = NULL/unreadable DACL = no
    evidence. Empty = nothing checked = no evidence."""
    if not ace_lists:
        return False
    return all(aces is not None and not _aces_grant_broad(aces)
               for aces in ace_lists)


def _strength_label(os_name, verified, has_bwrap):
    if os_name == "nt":
        return WIN_STRENGTH_VERIFIED if verified \
            else WIN_STRENGTH_UNVERIFIED
    return "bubblewrap" if has_bwrap else "weak"


def _agent_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _evidence_paths(base=None):
    """Paths whose DACLs carry the verified claim: the agent
    install/data directory and the key file (config key_file when
    set, else <base>/agent-key.txt)."""
    base = base or _agent_base_dir()
    key = os.path.join(base, "agent-key.txt")
    try:
        with open(os.path.join(base, "config.json"),
                  encoding="utf-8") as f:
            configured = json.load(f).get("key_file")
        if isinstance(configured, str) and configured:
            key = configured
    except Exception:
        pass
    return [base, key]


def _read_dacl_aces(path):
    """ACE list for path's DACL, or None on NULL DACL / any error
    (no evidence). Windows only."""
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
                return None  # error or NULL DACL (grants everyone)
            acl_size = int.from_bytes(
                ctypes.string_at(dacl.value, 8)[2:4], "little")
            if not 8 <= acl_size <= 1 << 20:
                return None
            return _parse_dacl_aces(
                ctypes.string_at(dacl.value, acl_size))
        finally:
            if sd.value:
                kernel32.LocalFree(sd)
    except Exception:
        return None


_evidence_cache = {"ts": 0.0, "key": None, "value": None}
_EVIDENCE_TTL = 5.0


def windows_sandbox_evidence(paths=None):
    """Live evidence for the verified label. verified only when
    the mechanism is hardware-verified (WINDOWS_SANDBOX_VERIFIED)
    AND every checked path exists with a DACL granting no broad
    principal. Cached 5s so health/classify spam stays cheap;
    loosening the ACL revokes the label within the TTL."""
    if os.name != "nt":
        return {"verified": False, "checked": [], "broad": [],
                "reason": "not_windows"}
    paths = list(paths) if paths else _evidence_paths()
    key = tuple(paths)
    now = time.time()
    if _evidence_cache["key"] == key and \
            now - _evidence_cache["ts"] < _EVIDENCE_TTL:
        return dict(_evidence_cache["value"])
    ace_lists, broad, missing = [], [], []
    for p in paths:
        if not os.path.exists(p):
            missing.append(p)
            ace_lists.append(None)
            continue
        aces = _read_dacl_aces(p)
        ace_lists.append(aces)
        if aces is None or _aces_grant_broad(aces):
            broad.append(p)
    verified = bool(WINDOWS_SANDBOX_VERIFIED
                    and _evidence_ok(ace_lists))
    if verified:
        reason = "acl_tightened_no_broad_grant"
    elif not WINDOWS_SANDBOX_VERIFIED:
        reason = "mechanism_unverified"
    elif missing:
        reason = "evidence_path_missing"
    else:
        reason = "broad_grant_or_unreadable_dacl"
    value = {"verified": verified, "checked": paths,
             "broad": broad, "missing": missing, "reason": reason}
    _evidence_cache.update(ts=now, key=key, value=value)
    return dict(value)


def strength():
    """Current sandbox strength label, for tier classification.
    bubblewrap = write-restricted + read-masked; weak = no bwrap
    (agent raises to unsafe); windows-restricted-token = verified
    on hardware AND live DACL evidence holds (shell tier);
    windows-...-unverified = evidence missing (raised to unsafe)."""
    verified = windows_sandbox_evidence()["verified"] \
        if os.name == "nt" else False
    return _strength_label(os.name, verified,
                           bool(shutil.which("bwrap")))


_SENSITIVE_HOME_SUBDIRS = (".ssh", ".aws", ".gnupg", ".azure", ".kube",
                           ".docker", ".config/gcloud", ".mozilla",
                           ".config/google-chrome", ".config/chromium")
_SENSITIVE_HOME_FILES = (".netrc", ".git-credentials", ".npmrc",
                         ".pypirc")


def _mask_args(cwd, environ, protected_dirs=()):
    """bubblewrap mount args masking credential/sensitive reads.
    Order matters: masks first, cwd bound back LAST so only the
    working directory is re-exposed (even when cwd lives inside a
    masked home/agent dir, e.g. <agent>/workspace). Only paths that
    exist on the host get a mount point; bwrap would fail otherwise
    and fail-closed would break every command."""
    cwd_real = os.path.realpath(cwd)
    masks = []
    dirs = []
    home = (environ or {}).get("HOME") or os.path.expanduser("~")
    if home and os.path.isdir(home):
        dirs.append(os.path.realpath(home))
        for sub in _SENSITIVE_HOME_SUBDIRS:
            p = os.path.join(home, sub)
            if os.path.isdir(p):
                dirs.append(os.path.realpath(p))
    for p in protected_dirs or ():
        if p and isinstance(p, str) and os.path.isdir(p):
            dirs.append(os.path.realpath(p))
    for d in dict.fromkeys(dirs):
        if d == cwd_real:
            continue  # cwd itself is the workspace, bound rw below
        masks += ["--tmpfs", d]
    if home:
        for name in _SENSITIVE_HOME_FILES:
            p = os.path.join(home, name)
            if os.path.isfile(p) and os.path.realpath(p) != cwd_real:
                masks += ["--ro-bind", "/dev/null", os.path.realpath(p)]
    return masks


def _posix_argv(cmd, cwd, env, environ=None, protected_dirs=()):
    """bubblewrap argv when available (write restriction + read
    masking), else plain bash labelled weak. (argv, strength)."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return ["bash", "-c", cmd], "weak"
    argv = [bwrap, "--ro-bind", "/", "/"]
    argv += _mask_args(cwd, environ, protected_dirs)
    argv += ["--bind", cwd, cwd,
             "--dev", "/dev", "--proc", "/proc",
             "--chdir", cwd, "--die-with-parent",
             "--unshare-pid", "--new-session",
             "bash", "-c", cmd]
    return argv, "bubblewrap"


# ---------------------------------------------------------------------
# Windows restricted-token sandbox.
#
# 2026-12-30 real-machine failure: every child died in DLL init
# (0xc0000142). Suspects fixed here, following the standard Win32
# restricted-token recipe (MSDN "CreateRestrictedToken" remarks and
# the Chromium sandbox approach):
#   1. Restricting SIDs were only Everyone + RESTRICTED. The logon
#      SID (from TokenGroups, SE_GROUP_LOGON_ID) and a synthetic
#      per-workspace SID (S-1-5-21-<hash>) are now included. With
#      WRITE_RESTRICTED, every write access check is repeated
#      against the restricting SIDs only, so an object the child
#      must write has to grant one of them.
#   2. The workspace and its TEMP subdir get an inheritable
#      read/write/execute ACE for the synthetic workspace SID
#      (GetNamedSecurityInfoW/SetEntriesInAclW/
#      SetNamedSecurityInfoW). No icacls shell-out: the API path
#      avoids quoting/locale issues, and any failure is
#      fail-closed. The ACE is left in place (deterministic SID,
#      SetEntriesInAcl merges, so repeat runs do not pile up ACEs;
#      removing it after each run would race concurrent runs and
#      files created by the child inherit it anyway).
#   3. The process window station and thread desktop get a
#      GENERIC_ALL ACE for the logon + workspace SIDs
#      (GetProcessWindowStation/GetThreadDesktop, opened by name
#      with READ_CONTROL|WRITE_DAC, GetSecurityInfo/
#      SetSecurityInfo). Deliberately NOT Everyone/RESTRICTED:
#      the write-restricted second check passes if ANY restricting
#      SID is granted, and granting Everyone GENERIC_ALL on the
#      interactive desktop would weaken the whole logon session.
#      Failure is fail-closed, never silently skipped.
#   4. Output goes through an anonymous pipe with inheritable
#      write end + PROC_THREAD_ATTRIBUTE_HANDLE_LIST (only stdin
#      NUL + pipe write are inherited), STARTF_USESTDHANDLES.
#      No TEMP output file (the child had no write access to it,
#      which alone could kill the redirect). A reader thread
#      drains continuously (no pipe deadlock), caps stored output
#      at MAX_OUTPUT_CHARS and keeps draining past the cap.
#   5. Every ctypes prototype is declared (64-bit handle/pointer
#      truncation is itself a 0xc0000142/0xc0000005 cause), every
#      handle has a close path, and every failure raises
#      SandboxUnavailable with the Win32 error code
#      ("sandbox_<stage>_failed:winerr=<n>") for real-machine
#      diagnosis. Verified on Y9000P 2026-12-30 (formal channel);
#      the label stays evidence-gated on the agent-tree DACL
#      (windows_sandbox_evidence), never a blanket claim.
# ---------------------------------------------------------------------

_WIN_WARNING = ("Windows 沙箱证据未成立（代理目录/密钥文件 ACL 仍给 "
                "Everyone/Users 等宽主体授权，或 DACL 不可读）："
                "同用户读密钥可能未被遮蔽，已按 unsafe 档确认")

_SE_GROUP_LOGON_ID = 0xC0000000
_WIN_GENERIC_ALL = 0x10000000
# FILE_GENERIC_READ|WRITE|EXECUTE | DELETE | FILE_DELETE_CHILD
_WIN_FILE_RW_MASK = 0x00120089 | 0x00120116 | 0x001200A0 | 0x00010000 | 0x40
_WIN_OBJECT_INHERIT = 0x1
_WIN_CONTAINER_INHERIT = 0x2
_WIN_GRANT_ACCESS = 1


def _sid_bytes(authority, subauthorities):
    """Pure SID wire-format construction (Revision, SubAuthorityCount,
    6-byte big-endian IdentifierAuthority, little-endian DWORD subs).
    Equivalent to InitializeSid+GetSidSubAuthority, but testable on
    POSIX and impossible to get pointer sizes wrong."""
    subs = tuple(int(v) for v in subauthorities)
    if not 0 <= int(authority) < 1 << 48:
        raise ValueError("sid_authority_out_of_range")
    if len(subs) > 15 or any(not 0 <= v < 1 << 32 for v in subs):
        raise ValueError("sid_subauthority_out_of_range")
    return (bytes([1, len(subs)]) + int(authority).to_bytes(6, "big")
            + b"".join(v.to_bytes(4, "little") for v in subs))


def _sid_tuple_from_bytes(raw):
    """Inverse of _sid_bytes; ValueError on anything malformed."""
    if len(raw) < 8 or raw[0] != 1:
        raise ValueError("sid_malformed")
    count = raw[1]
    if len(raw) != 8 + 4 * count:
        raise ValueError("sid_length_mismatch")
    authority = int.from_bytes(raw[2:8], "big")
    subs = tuple(int.from_bytes(raw[8 + 4 * i:12 + 4 * i], "little")
                 for i in range(count))
    return authority, subs


def _sid_string(authority, subauthorities):
    return "S-1-%d" % authority + "".join("-%d" % v
                                          for v in subauthorities)


def _workspace_sid(cwd):
    """Synthetic per-workspace SID S-1-5-21-<sha256(cwd) words>.
    Deterministic so the DACL ACE granted once keeps matching;
    distinct per workspace so one workspace's child cannot write
    another workspace through this SID."""
    norm = os.path.normcase(os.path.abspath(cwd))
    digest = hashlib.sha256(norm.encode("utf-8")).digest()
    subs = (21,) + tuple(int.from_bytes(digest[i:i + 4], "little")
                          for i in (0, 4, 8))
    return 5, subs


def _is_logon_sid(authority, subauthorities, attributes):
    return bool(attributes & _SE_GROUP_LOGON_ID == _SE_GROUP_LOGON_ID
                or (authority == 5 and subauthorities[:1] == (5,)
                    and len(subauthorities) >= 3))


def _select_logon_sid(groups):
    """groups: [(authority, subs, attributes)] from TokenGroups.
    Prefer the SE_GROUP_LOGON_ID attribute; fall back to the
    S-1-5-5-x-y shape. None when absent (caller fails closed)."""
    for authority, subs, attrs in groups:
        if attrs & _SE_GROUP_LOGON_ID == _SE_GROUP_LOGON_ID:
            return authority, subs
    for authority, subs, attrs in groups:
        if _is_logon_sid(authority, subs, attrs):
            return authority, subs
    return None


def _restricting_sids(logon_sid, workspace_sid):
    """Everyone, Authenticated Users, Builtin Users, RESTRICTED,
    logon, workspace — deduplicated. Deliberately NOT the user
    SID: this is a fully restricted token (no WRITE_RESTRICTED),
    so reads pass a second access check against these SIDs only.
    Everyone is required for PowerShell/.NET init on Y9000P
    (0xc0000142 without it, 2026-12-30 probe matrix); the agent
    install/data tree must therefore NOT grant Everyone — the
    first-run wizard tightens those ACLs via icacls to
    user+SYSTEM+Administrators only (first_run.tighten_install_acl,
    verified after the fact) — so the master key stays unreadable
    and writes outside the
    workspace synthetic-SID grant stay denied. Missing logon SID
    is fail-closed: without it the child cannot pass checks on
    session objects (window station/desktop, named pipes/
    sections PowerShell/.NET create during init)."""
    if not logon_sid:
        raise SandboxUnavailable("sandbox_logon_sid_missing")
    out = []
    for sid in ((1, (0,)), (5, (11,)), (5, (32, 545)), (5, (12,)),
                logon_sid, workspace_sid):
        if sid not in out:
            out.append(sid)
    return out


def _default_dacl_sids(user_sid, logon_sid, workspace_sid):
    """SIDs granted GENERIC_ALL in the restricted token's default
    DACL: user, SYSTEM, logon, workspace. Objects the child
    creates without an explicit descriptor (its own process/thread
    objects, events/sections during DLL init) inherit this DACL;
    without a restricting SID (logon/workspace) in it, the second
    access check fails and the child dies 0xc0000142 before any
    output (Y9000P, 2026-12-30)."""
    out = []
    for sid in (user_sid, (5, (18,)), logon_sid, workspace_sid):
        if sid and sid not in out:
            out.append(sid)
    return out


def _window_grant_sids(logon_sid, workspace_sid):
    """SIDs granted GENERIC_ALL on winsta/desktop. Only logon +
    workspace: one match passes the write-restricted check, and
    Everyone/RESTRICTED would expose the interactive desktop to
    far more than this child."""
    out = []
    for sid in (logon_sid, workspace_sid):
        if sid and sid not in out:
            out.append(sid)
    return out


def _file_ace_spec(sid):
    return {"sid": sid, "mask": _WIN_FILE_RW_MASK,
            "inheritance": _WIN_OBJECT_INHERIT | _WIN_CONTAINER_INHERIT,
            "mode": _WIN_GRANT_ACCESS}


def _traverse_ace_spec(sid):
    # FILE_LIST_DIRECTORY|FILE_TRAVERSE (0x21), no inherit:
    # ancestors of the workspace (e.g. a profile Temp chain
    # granting only the user) otherwise block the restricted child
    # before it reaches the workspace — traverse-only (0x20) was
    # tried and PowerShell Set-Location still denied (Y9000P
    # 2026-12-30); list+traverse exposes directory names only, no
    # file content. Granted to RESTRICTED (a constant restricting
    # SID), not the per-workspace SID: SetNamedSecurityInfo on a
    # profile ancestor propagates through the whole subtree and
    # took minutes on Y9000P when repeated per unique workspace;
    # a constant SID is granted once and then skipped via
    # _aces_grant_traverse.
    return {"sid": sid, "mask": 0x21, "inheritance": 0,
            "mode": _WIN_GRANT_ACCESS}


def _aces_satisfy_spec(aces, spec):
    """True if an ALLOW ACE already grants spec's SID at least
    spec's mask with at least spec's inheritance. Lets callers
    skip SetNamedSecurityInfo (subtree ACL propagation) when the
    grant is already in place."""
    for ace in aces or []:
        if ace.get("type") != _ACE_ALLOW or ace.get("sid") != spec["sid"]:
            continue
        mask = ace.get("mask", 0)
        if mask & _WIN_GENERIC_ALL or \
                mask & spec["mask"] == spec["mask"]:
            if ace.get("flags", 0) & spec["inheritance"] == \
                    spec["inheritance"]:
                return True
    return False


def _aces_grant_traverse(aces, extra_sids=()):
    """True if a broad/restricting principal (or extra SID) already
    has traverse on this directory, so no ancestor grant is
    needed at all."""
    sids = _BROAD_SIDS | set(extra_sids)
    for ace in aces or []:
        if ace.get("type") != _ACE_ALLOW or ace.get("sid") not in sids:
            continue
        mask = ace.get("mask", 0)
        # List+traverse both required (Set-Location); generic
        # all/read+execute combinations also satisfy.
        if mask & _WIN_GENERIC_ALL or mask & 0x21 == 0x21 or \
                mask & (0x80000000 | 0x20000000) == \
                (0x80000000 | 0x20000000):
            return True
    return False


def _dacl_needs_grant(dacl_value):
    """A NULL DACL grants everyone full access, so the
    write-restricted check already passes and no ACE is needed.
    Merging into it via SetEntriesInAcl would produce a DACL with
    ONLY our ACE and lock everyone else (including the user) out
    of their own workspace/desktop — never do that."""
    return bool(dacl_value)


def _window_ace_specs(sids):
    return [{"sid": sid, "mask": _WIN_GENERIC_ALL, "inheritance": 0,
             "mode": _WIN_GRANT_ACCESS} for sid in sids]


class _OutputCollector:
    """Drain-and-cap byte collector for the output pipe. feed()
    always consumes (reader never blocks the child on a full pipe)
    but stores at most `limit` bytes."""

    def __init__(self, limit=MAX_OUTPUT_CHARS):
        self.limit = limit
        self.chunks = []
        self.stored = 0
        self.truncated = False

    def feed(self, data):
        if self.stored < self.limit:
            keep = data[:self.limit - self.stored]
            self.chunks.append(keep)
            self.stored += len(keep)
            if len(keep) < len(data):
                self.truncated = True
        elif data:
            self.truncated = True

    def text(self):
        out = b"".join(self.chunks).decode("utf-8", errors="replace")
        if self.truncated:
            out += "\n[output truncated at 1MB]"
        return out


def _env_block(env):
    """Windows environment block: sorted k=v entries, each NUL
    terminated, final extra NUL."""
    parts = []
    for key in sorted(env, key=str.upper):
        if not key or "=" in key or "\0" in key or "\0" in env[key]:
            raise SandboxUnavailable("sandbox_env_block_invalid")
        parts.append(f"{key}={env[key]}\0")
    return "".join(parts) + "\0"


def _powershell_cmdline(ps_path, cmd, cwd=None):
    """-EncodedCommand avoids all quoting/escaping of the user
    command (the old f-string redirect broke on embedded quotes).
    UTF-8 console encoding so pipe output decodes cleanly on
    zh-CN Windows instead of the OEM codepage."""
    # ProgressPreference off: module-prep progress otherwise lands
    # in the pipe as CLIXML noise around the real output.
    script = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
              "$OutputEncoding=[System.Text.Encoding]::UTF8; "
              "$ProgressPreference='SilentlyContinue'; ")
    if cwd:
        # lpCurrentDirectory is ignored when the restricted token
        # cannot traverse an ancestor at creation time (child lands
        # in C:\); Set-Location after the traverse grants fixes it.
        script += "Set-Location -LiteralPath '%s'; " % (
            cwd.replace("'", "''"))
    script += cmd
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return (f'"{ps_path}" -NoProfile -NonInteractive '
            f'-EncodedCommand {encoded}')


def _handle_list(handles):
    """PROC_THREAD_ATTRIBUTE_HANDLE_LIST values: drop null/invalid,
    deduplicate (stdout and stderr share one pipe write end, and
    the API rejects duplicate entries)."""
    out = []
    for h in handles:
        if h and h != -1 and h not in out:
            out.append(h)
    return out


# Win32 structures (module level so sizes/offsets are unit-testable
# on POSIX against the known Win64 layouts).
import ctypes as _ctypes

# Fixed-width Win32 types. ctypes.wintypes maps DWORD/BOOL to
# c_ulong/c_long, which are 8 bytes on LP64 POSIX — using them
# would make these structures untestable off Windows and relies
# on the host ABI matching Win32. These do not.
_DWORD = _ctypes.c_uint32
_WORD = _ctypes.c_uint16
_BOOL = _ctypes.c_int32
_HANDLE = _ctypes.c_void_p
_LPVOID = _ctypes.c_void_p
_LPWSTR = _ctypes.c_wchar_p


class _WinSidAndAttributes(_ctypes.Structure):
    _fields_ = [("Sid", _LPVOID), ("Attributes", _DWORD)]


class _WinSecurityAttributes(_ctypes.Structure):
    _fields_ = [("nLength", _DWORD),
                ("lpSecurityDescriptor", _LPVOID),
                ("bInheritHandle", _BOOL)]


class _WinTrustee(_ctypes.Structure):
    _fields_ = [("pMultipleTrustee", _LPVOID),
                ("MultipleTrusteeOperation", _ctypes.c_int),
                ("TrusteeForm", _ctypes.c_int),
                ("TrusteeType", _ctypes.c_int),
                ("ptstrName", _LPVOID)]  # PSID when TRUSTEE_IS_SID


class _WinExplicitAccess(_ctypes.Structure):
    _fields_ = [("grfAccessPermissions", _DWORD),
                ("grfAccessMode", _ctypes.c_int),
                ("grfInheritance", _DWORD),
                ("Trustee", _WinTrustee)]


class _WinStartupInfo(_ctypes.Structure):
    _fields_ = [("cb", _DWORD), ("lpReserved", _LPWSTR),
                ("lpDesktop", _LPWSTR), ("lpTitle", _LPWSTR),
                ("dwX", _DWORD), ("dwY", _DWORD),
                ("dwXSize", _DWORD), ("dwYSize", _DWORD),
                ("dwXCountChars", _DWORD),
                ("dwYCountChars", _DWORD),
                ("dwFillAttribute", _DWORD),
                ("dwFlags", _DWORD),
                ("wShowWindow", _WORD), ("cbReserved2", _WORD),
                ("lpReserved2", _LPVOID),
                ("hStdInput", _HANDLE), ("hStdOutput", _HANDLE),
                ("hStdError", _HANDLE)]


class _WinStartupInfoEx(_ctypes.Structure):
    _fields_ = [("StartupInfo", _WinStartupInfo),
                ("lpAttributeList", _LPVOID)]


class _WinProcessInfo(_ctypes.Structure):
    _fields_ = [("hProcess", _HANDLE), ("hThread", _HANDLE),
                ("dwProcessId", _DWORD), ("dwThreadId", _DWORD)]


class _WinJobBasicLimit(_ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", _ctypes.c_int64),
                ("PerJobUserTimeLimit", _ctypes.c_int64),
                ("LimitFlags", _DWORD),
                ("MinimumWorkingSetSize", _ctypes.c_size_t),
                ("MaximumWorkingSetSize", _ctypes.c_size_t),
                ("ActiveProcessLimit", _DWORD),
                ("Affinity", _ctypes.c_size_t),
                ("PriorityClass", _DWORD),
                ("SchedulingClass", _DWORD)]


class _WinIoCounters(_ctypes.Structure):
    _fields_ = [(n, _ctypes.c_uint64) for n in (
        "ReadOperationCount", "WriteOperationCount",
        "OtherOperationCount", "ReadTransferCount",
        "WriteTransferCount", "OtherTransferCount")]


class _WinTokenDefaultDacl(_ctypes.Structure):
    _fields_ = [("DefaultDacl", _LPVOID)]


class _WinJobExtLimit(_ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _WinJobBasicLimit),
                ("IoInfo", _WinIoCounters),
                ("ProcessMemoryLimit", _ctypes.c_size_t),
                ("JobMemoryLimit", _ctypes.c_size_t),
                ("PeakProcessMemoryUsed", _ctypes.c_size_t),
                ("PeakJobMemoryUsed", _ctypes.c_size_t)]


def _run_windows_restricted(cmd, cwd, env, timeout):
    """Restricted token + Job Object + pipe output via ctypes.

    Fail-closed: any API failure raises SandboxUnavailable with the
    Win32 error code; the caller must not fall back to direct
    execution. Verified on Y9000P 2026-12-30; the reported strength
    label is evidence-gated (windows_sandbox_evidence)."""
    if os.name != "nt":
        raise SandboxUnavailable("sandbox_windows_only")
    evidence = windows_sandbox_evidence()
    strength_label = _strength_label("nt", evidence["verified"], False)
    import ctypes
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    H, DW, BOOL, LPVOID = _HANDLE, _DWORD, _BOOL, _LPVOID
    LPCWSTR = LPWSTR = _LPWSTR
    PH = ctypes.POINTER(H)
    PDW = ctypes.POINTER(DW)
    PV = ctypes.POINTER(LPVOID)

    def _proto(fn, restype, argtypes):
        fn.restype = restype
        fn.argtypes = argtypes
        return fn

    # --- prototypes: every API used, no exceptions -----------------
    _proto(kernel32.GetCurrentProcess, H, [])
    _proto(kernel32.GetCurrentThreadId, DW, [])
    _proto(kernel32.CloseHandle, BOOL, [H])
    _proto(kernel32.SetErrorMode, DW, [DW])
    _proto(kernel32.CreateJobObjectW, H, [LPVOID, LPCWSTR])
    _proto(kernel32.SetInformationJobObject, BOOL,
           [H, ctypes.c_int, LPVOID, DW])
    _proto(kernel32.AssignProcessToJobObject, BOOL, [H, H])
    _proto(kernel32.TerminateJobObject, BOOL, [H, ctypes.c_uint])
    _proto(kernel32.TerminateProcess, BOOL, [H, ctypes.c_uint])
    _proto(kernel32.ResumeThread, DW, [H])
    _proto(kernel32.WaitForSingleObject, DW, [H, DW])
    _proto(kernel32.GetExitCodeProcess, BOOL, [H, PDW])
    _proto(kernel32.CreatePipe, BOOL, [PH, PH, LPVOID, DW])
    _proto(kernel32.SetHandleInformation, BOOL, [H, DW, DW])
    _proto(kernel32.CreateFileW, H,
           [LPCWSTR, DW, DW, LPVOID, DW, DW, H])
    _proto(kernel32.ReadFile, BOOL, [H, LPVOID, DW, PDW, LPVOID])
    _proto(kernel32.CancelIoEx, BOOL, [H, LPVOID])
    _proto(kernel32.LocalFree, LPVOID, [LPVOID])
    _proto(kernel32.InitializeProcThreadAttributeList, BOOL,
           [LPVOID, DW, DW, ctypes.POINTER(ctypes.c_size_t)])
    _proto(kernel32.UpdateProcThreadAttribute, BOOL,
           [LPVOID, DW, ctypes.c_size_t, LPVOID, ctypes.c_size_t,
            LPVOID, LPVOID])
    _proto(kernel32.DeleteProcThreadAttributeList, None, [LPVOID])
    _proto(advapi32.OpenProcessToken, BOOL, [H, DW, PH])
    _proto(advapi32.GetTokenInformation, BOOL,
           [H, ctypes.c_int, LPVOID, DW, PDW])
    _proto(advapi32.SetTokenInformation, BOOL,
           [H, ctypes.c_int, LPVOID, DW])
    _proto(advapi32.IsValidSid, BOOL, [LPVOID])
    _proto(advapi32.GetLengthSid, DW, [LPVOID])
    _proto(advapi32.CreateRestrictedToken, BOOL,
           [H, DW, DW, LPVOID, DW, LPVOID, DW, LPVOID, PH])
    _proto(advapi32.CreateProcessAsUserW, BOOL,
           [H, LPCWSTR, LPWSTR, LPVOID, LPVOID, BOOL, DW, LPVOID,
            LPCWSTR, LPVOID, LPVOID])
    _proto(advapi32.GetNamedSecurityInfoW, DW,
           [LPCWSTR, ctypes.c_int, DW, PV, PV, PV, PV, PV])
    _proto(advapi32.SetNamedSecurityInfoW, DW,
           [LPWSTR, ctypes.c_int, DW, LPVOID, LPVOID, LPVOID, LPVOID])
    _proto(advapi32.GetSecurityInfo, DW,
           [H, ctypes.c_int, DW, PV, PV, PV, PV, PV])
    _proto(advapi32.SetSecurityInfo, DW,
           [H, ctypes.c_int, DW, LPVOID, LPVOID, LPVOID, LPVOID])
    _proto(advapi32.SetEntriesInAclW, DW, [DW, LPVOID, LPVOID, PV])
    _proto(user32.GetProcessWindowStation, H, [])
    _proto(user32.GetThreadDesktop, H, [DW])
    _proto(user32.GetUserObjectInformationW, BOOL,
           [H, ctypes.c_int, LPVOID, DW, PDW])
    _proto(user32.OpenWindowStationW, H, [LPCWSTR, BOOL, DW])
    _proto(user32.OpenDesktopW, H, [LPCWSTR, DW, BOOL, DW])
    _proto(user32.CloseWindowStation, BOOL, [H])
    _proto(user32.CloseDesktop, BOOL, [H])

    TOKEN_ASSIGN_PRIMARY, TOKEN_DUPLICATE, TOKEN_QUERY = 0x1, 0x2, 0x8
    TOKEN_ADJUST_DEFAULT = 0x0080
    TOKEN_USER_CLASS, TOKEN_GROUPS_CLASS = 1, 2
    TOKEN_DEFAULT_DACL_CLASS = 6
    DISABLE_MAX_PRIVILEGE, LUA_TOKEN = 0x1, 0x4
    DACL_SECURITY_INFORMATION = 0x4
    SE_FILE_OBJECT, SE_WINDOW_OBJECT = 1, 7
    READ_CONTROL, WRITE_DAC = 0x00020000, 0x00040000
    ERROR_INSUFFICIENT_BUFFER, ERROR_BROKEN_PIPE = 122, 109
    WAIT_OBJECT_0, WAIT_TIMEOUT = 0x0, 0x102
    HANDLE_FLAG_INHERIT = 0x1
    STARTF_USESHOWWINDOW, STARTF_USESTDHANDLES = 0x1, 0x100
    PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
    CREATE_SUSPENDED = 0x4
    CREATE_UNICODE_ENVIRONMENT = 0x400
    EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    CREATE_NO_WINDOW = 0x08000000
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JOB_EXTENDED_LIMIT_CLASS = 9
    UOI_NAME = 2

    handles = {"token": None, "restricted": None, "job": None,
               "proc": None, "thread": None, "pipe_read": None,
               "pipe_write": None, "stdin": None}
    local_frees = []      # security descriptors / new DACLs
    keepalive = []        # buffers whose address is handed to Win32
    attr_buf = None
    attr_initialized = False
    reader = None
    collector = _OutputCollector()
    reader_error = []

    def _fail(stage):
        raise SandboxUnavailable(
            f"sandbox_{stage}_failed:winerr={ctypes.get_last_error()}")

    def _fail_code(stage, code):
        raise SandboxUnavailable(
            f"sandbox_{stage}_failed:winerr={code}")

    def _close(name):
        h = handles.get(name)
        if h:
            handles[name] = None
            kernel32.CloseHandle(h)

    def _sid_addr(sid):
        raw = _sid_bytes(*sid)
        buf = ctypes.create_string_buffer(len(raw))
        ctypes.memmove(buf, raw, len(raw))
        keepalive.append(buf)
        addr = ctypes.addressof(buf)
        if not advapi32.IsValidSid(addr):
            _fail("sid_invalid")
        return addr

    def _explicit_access(specs):
        entries = (_WinExplicitAccess * len(specs))()
        for entry, spec in zip(entries, specs):
            entry.grfAccessPermissions = spec["mask"]
            entry.grfAccessMode = spec["mode"]
            entry.grfInheritance = spec["inheritance"]
            entry.Trustee.pMultipleTrustee = None
            entry.Trustee.MultipleTrusteeOperation = 0  # NO_MULTIPLE_TRUSTEE
            entry.Trustee.TrusteeForm = 0               # TRUSTEE_IS_SID
            entry.Trustee.TrusteeType = 0               # TRUSTEE_IS_UNKNOWN
            entry.Trustee.ptstrName = _sid_addr(spec["sid"])
        keepalive.append(entries)
        return entries

    def _merged_dacl(old_dacl, specs, stage):
        entries = _explicit_access(specs)
        new_dacl = LPVOID()
        rc = advapi32.SetEntriesInAclW(
            len(specs), ctypes.addressof(entries), old_dacl,
            ctypes.byref(new_dacl))
        if rc != 0:
            _fail_code(stage + "_set_entries_in_acl", rc)
        if new_dacl:
            local_frees.append(new_dacl)
        return new_dacl

    def _grant_file_dacl(path, specs):
        dacl, sd = LPVOID(), LPVOID()
        rc = advapi32.GetNamedSecurityInfoW(
            path, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
            None, None, ctypes.byref(dacl), None, ctypes.byref(sd))
        if rc != 0:
            _fail_code("workspace_dacl_get", rc)
        if sd:
            local_frees.append(sd)
        if not _dacl_needs_grant(dacl.value):
            return  # NULL DACL: already grants everyone
        # Skip the set when every grant already exists:
        # SetNamedSecurityInfo propagates through the subtree and
        # took minutes on profile ancestors (Y9000P, 2026-12-30).
        existing = _read_dacl_aces(path)
        if existing is not None and all(
                _aces_satisfy_spec(existing, spec) for spec in specs):
            return
        new_dacl = _merged_dacl(dacl, specs, "workspace_dacl")
        rc = advapi32.SetNamedSecurityInfoW(
            path, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
            None, None, new_dacl, None)
        if rc != 0:
            _fail_code("workspace_dacl_set", rc)

    def _grant_handle_dacl(handle, specs, stage):
        dacl, sd = LPVOID(), LPVOID()
        rc = advapi32.GetSecurityInfo(
            handle, SE_WINDOW_OBJECT, DACL_SECURITY_INFORMATION,
            None, None, ctypes.byref(dacl), None, ctypes.byref(sd))
        if rc != 0:
            _fail_code(stage + "_dacl_get", rc)
        if sd:
            local_frees.append(sd)
        if not _dacl_needs_grant(dacl.value):
            return  # NULL DACL: already grants everyone
        new_dacl = _merged_dacl(dacl, specs, stage + "_dacl")
        rc = advapi32.SetSecurityInfo(
            handle, SE_WINDOW_OBJECT, DACL_SECURITY_INFORMATION,
            None, None, new_dacl, None)
        if rc != 0:
            _fail_code(stage + "_dacl_set", rc)

    def _object_name(handle):
        buf = ctypes.create_unicode_buffer(256)
        needed = DW()
        if user32.GetUserObjectInformationW(
                handle, UOI_NAME, ctypes.addressof(buf),
                ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value or None
        return None

    def _grant_window_object(kind, specs):
        """Grant on the actual winsta/desktop this process uses
        (not a hardcoded name that is wrong in a service session).
        Open by name with WRITE_DAC first; the inherited handle is
        the fallback. Either way failure is fail-closed."""
        if kind == "winsta":
            orig = user32.GetProcessWindowStation()
            stage = "window_station"
        else:
            orig = user32.GetThreadDesktop(
                kernel32.GetCurrentThreadId())
            stage = "desktop"
        if not orig:
            _fail(stage + "_get")
        opened = None
        name = _object_name(orig)
        if name:
            if kind == "winsta":
                opened = user32.OpenWindowStationW(
                    name, False, READ_CONTROL | WRITE_DAC)
            else:
                opened = user32.OpenDesktopW(
                    name, 0, False, READ_CONTROL | WRITE_DAC)
        try:
            if opened:
                try:
                    _grant_handle_dacl(opened, specs, stage)
                    return
                except SandboxUnavailable as first:
                    try:
                        _grant_handle_dacl(orig, specs, stage)
                        return
                    except SandboxUnavailable as second:
                        raise SandboxUnavailable(
                            f"{first};fallback:{second}")
            _grant_handle_dacl(orig, specs, stage)
        finally:
            if opened:
                if kind == "winsta":
                    user32.CloseWindowStation(opened)
                else:
                    user32.CloseDesktop(opened)

    try:
        # 1. Current token -> logon SID -> restricting SIDs.
        token = H()
        # CreateRestrictedToken requires TOKEN_DUPLICATE on the
        # existing token; TOKEN_QUERY alone fails winerr=5 on real
        # hardware (Y9000P, 2026-12-30). TOKEN_ASSIGN_PRIMARY is
        # included for CreateProcessAsUserW; TOKEN_ADJUST_DEFAULT
        # for SetTokenInformation(TokenDefaultDacl) below (winerr=5
        # without it, Y9000P 2026-12-30).
        if not advapi32.OpenProcessToken(
                kernel32.GetCurrentProcess(),
                TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_QUERY
                | TOKEN_ADJUST_DEFAULT,
                ctypes.byref(token)):
            _fail("token_open")
        handles["token"] = token.value
        size = DW()
        advapi32.GetTokenInformation(
            token, TOKEN_GROUPS_CLASS, None, 0, ctypes.byref(size))
        if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER \
                or not size.value:
            _fail("token_groups_size")
        groups_buf = ctypes.create_string_buffer(size.value)
        keepalive.append(groups_buf)
        if not advapi32.GetTokenInformation(
                token, TOKEN_GROUPS_CLASS, ctypes.addressof(groups_buf),
                size.value, ctypes.byref(size)):
            _fail("token_groups")
        count = DW.from_address(ctypes.addressof(groups_buf)).value
        if count > 4096:
            raise SandboxUnavailable("sandbox_token_groups_implausible")
        offset = ctypes.alignment(_WinSidAndAttributes)
        entries = (_WinSidAndAttributes * count).from_address(
            ctypes.addressof(groups_buf) + offset)
        groups = []
        for entry in entries:
            if not entry.Sid:
                continue
            if not advapi32.IsValidSid(entry.Sid):
                _fail("token_groups_sid_invalid")
            raw = ctypes.string_at(entry.Sid,
                                   advapi32.GetLengthSid(entry.Sid))
            try:
                authority, subs = _sid_tuple_from_bytes(raw)
            except ValueError:
                raise SandboxUnavailable(
                    "sandbox_token_groups_sid_malformed")
            groups.append((authority, subs, entry.Attributes))
        workspace_sid = _workspace_sid(cwd)
        logon_sid = _select_logon_sid(groups)
        restricting = _restricting_sids(logon_sid, workspace_sid)

        # 2. Workspace + TEMP DACL for the synthetic SID.
        temp_dir = env.get("TEMP") or os.path.join(
            cwd, ".muse-sandbox-tmp")
        for path in dict.fromkeys((cwd, temp_dir)):
            if not os.path.isdir(path):
                raise SandboxUnavailable(
                    f"sandbox_workspace_missing:{path}")
            _grant_file_dacl(path, [_file_ace_spec(workspace_sid)])
            ancestor = os.path.dirname(os.path.abspath(path))
            while ancestor and os.path.dirname(ancestor) != ancestor:
                # Traverse for RESTRICTED (constant restricting
                # SID, granted once ever per ancestor), skipped
                # entirely when a broad principal already traverses.
                if not _aces_grant_traverse(
                        _read_dacl_aces(ancestor),
                        extra_sids=(workspace_sid,)):
                    try:
                        _grant_file_dacl(
                            ancestor, [_traverse_ace_spec((5, (12,)))])
                    except SandboxUnavailable:
                        pass  # drive roots may refuse; child check decides
                ancestor = os.path.dirname(ancestor)

        # 3. Window station + desktop DACL (logon + workspace).
        window_specs = _window_ace_specs(
            _window_grant_sids(logon_sid, workspace_sid))
        _grant_window_object("winsta", window_specs)
        _grant_window_object("desktop", window_specs)

        # Restricted token.
        sid_entries = (_WinSidAndAttributes * len(restricting))()
        for entry, sid in zip(sid_entries, restricting):
            entry.Sid = _sid_addr(sid)
            entry.Attributes = 0
        keepalive.append(sid_entries)
        restricted = H()
        # Fully restricted (no WRITE_RESTRICTED): reads as well as
        # writes must pass the restricting-SID check, otherwise a
        # same-user child reads the agent key straight off disk.
        if not advapi32.CreateRestrictedToken(
                token,
                DISABLE_MAX_PRIVILEGE | LUA_TOKEN,
                0, None, 0, None, len(restricting),
                ctypes.addressof(sid_entries), ctypes.byref(restricted)):
            _fail("restricted_token")
        handles["restricted"] = restricted.value

        # Default DACL with restricting SIDs (see
        # _default_dacl_sids): without it DLL init dies 0xc0000142.
        usize = DW()
        advapi32.GetTokenInformation(
            token, TOKEN_USER_CLASS, None, 0, ctypes.byref(usize))
        if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER \
                or not usize.value:
            _fail("token_user_size")
        user_buf = ctypes.create_string_buffer(usize.value)
        keepalive.append(user_buf)
        if not advapi32.GetTokenInformation(
                token, TOKEN_USER_CLASS, ctypes.addressof(user_buf),
                usize.value, ctypes.byref(usize)):
            _fail("token_user")
        user_sid_addr = LPVOID.from_address(
            ctypes.addressof(user_buf)).value
        if not user_sid_addr or not advapi32.IsValidSid(user_sid_addr):
            _fail("token_user_sid_invalid")
        user_raw = ctypes.string_at(
            user_sid_addr, advapi32.GetLengthSid(user_sid_addr))
        try:
            user_sid = _sid_tuple_from_bytes(user_raw)
        except ValueError:
            raise SandboxUnavailable("sandbox_token_user_sid_malformed")
        dacl_specs = _window_ace_specs(_default_dacl_sids(
            user_sid, logon_sid, workspace_sid))
        default_dacl = _merged_dacl(None, dacl_specs, "default_dacl")
        default_dacl_info = _WinTokenDefaultDacl()
        default_dacl_info.DefaultDacl = default_dacl
        keepalive.append(default_dacl_info)
        if not advapi32.SetTokenInformation(
                restricted, TOKEN_DEFAULT_DACL_CLASS,
                ctypes.addressof(default_dacl_info),
                ctypes.sizeof(default_dacl_info)):
            _fail("default_dacl_set")

        # Job Object, kill-on-close so timeout/close reaps the tree.
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            _fail("job_create")
        handles["job"] = job
        info = _WinJobExtLimit()
        info.BasicLimitInformation.LimitFlags = \
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
                job, JOB_EXTENDED_LIMIT_CLASS, ctypes.addressof(info),
                ctypes.sizeof(info)):
            _fail("job_configure")

        # 4. Anonymous pipe for stdout+stderr, NUL for stdin.
        sa = _WinSecurityAttributes()
        sa.nLength = ctypes.sizeof(sa)
        sa.lpSecurityDescriptor = None
        sa.bInheritHandle = True
        pipe_read, pipe_write = H(), H()
        if not kernel32.CreatePipe(
                ctypes.byref(pipe_read), ctypes.byref(pipe_write),
                ctypes.addressof(sa), 0):
            _fail("pipe_create")
        handles["pipe_read"] = pipe_read.value
        handles["pipe_write"] = pipe_write.value
        if not kernel32.SetHandleInformation(
                pipe_read, HANDLE_FLAG_INHERIT, 0):
            _fail("pipe_read_no_inherit")
        stdin = kernel32.CreateFileW(
            "NUL", 0x80000000, 0x1 | 0x2, ctypes.addressof(sa), 3,
            0x80, None)
        if not stdin or stdin == -1:
            _fail("stdin_nul_open")
        handles["stdin"] = stdin

        inherit = _handle_list([stdin, pipe_write.value])
        handle_array = (H * len(inherit))(*inherit)
        keepalive.append(handle_array)
        attr_size = ctypes.c_size_t(0)
        kernel32.InitializeProcThreadAttributeList(
            None, 1, 0, ctypes.byref(attr_size))
        if not attr_size.value:
            _fail("attribute_list_size")
        attr_buf = ctypes.create_string_buffer(attr_size.value)
        keepalive.append(attr_buf)
        if not kernel32.InitializeProcThreadAttributeList(
                ctypes.addressof(attr_buf), 1, 0,
                ctypes.byref(attr_size)):
            _fail("attribute_list_init")
        attr_initialized = True
        if not kernel32.UpdateProcThreadAttribute(
                ctypes.addressof(attr_buf), 0,
                PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.addressof(handle_array),
                ctypes.sizeof(handle_array), None, None):
            _fail("attribute_list_handle_list")

        ps = shutil.which("powershell") or shutil.which("powershell.exe")
        if not ps:
            raise SandboxUnavailable("sandbox_powershell_not_found")
        si = _WinStartupInfoEx()
        si.StartupInfo.cb = ctypes.sizeof(si)
        si.StartupInfo.dwFlags = (STARTF_USESHOWWINDOW
                                  | STARTF_USESTDHANDLES)
        si.StartupInfo.wShowWindow = 0  # SW_HIDE
        si.StartupInfo.hStdInput = stdin
        si.StartupInfo.hStdOutput = pipe_write.value
        si.StartupInfo.hStdError = pipe_write.value
        si.lpAttributeList = ctypes.addressof(attr_buf)
        # CreateProcessAsUser otherwise assigns a noninteractive
        # window station/desktop whose DACL we did not grant;
        # user32/.NET DLL init then dies 0xc0000142. Name the
        # current (granted) winsta\desktop explicitly.
        winsta_name = _object_name(user32.GetProcessWindowStation())
        desktop_name = _object_name(user32.GetThreadDesktop(
            kernel32.GetCurrentThreadId()))
        if winsta_name and desktop_name:
            desktop_buf = ctypes.create_unicode_buffer(
                f"{winsta_name}\\{desktop_name}")
            keepalive.append(desktop_buf)
            si.StartupInfo.lpDesktop = ctypes.cast(
                ctypes.addressof(desktop_buf), LPWSTR)
        pi = _WinProcessInfo()
        cmdline_buf = ctypes.create_unicode_buffer(
            _powershell_cmdline(ps, cmd, cwd))
        env_buf = ctypes.create_unicode_buffer(_env_block(env))
        keepalive += [cmdline_buf, env_buf, si, pi]
        # Suppress system error dialogs in the child (a DLL-init
        # failure must report to the agent, never pop an
        # application-error box on the user's screen).
        old_err_mode = kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
        try:
            ok = advapi32.CreateProcessAsUserW(
                restricted, ps, cmdline_buf, None, None, True,
                CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT
                | CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT,
                ctypes.addressof(env_buf), cwd,
                ctypes.addressof(si), ctypes.addressof(pi))
        finally:
            kernel32.SetErrorMode(old_err_mode)
        if not ok:
            _fail("create_process")
        handles["proc"] = pi.hProcess
        handles["thread"] = pi.hThread
        # Parent copies of the child's ends must close now, or the
        # pipe never reaches EOF.
        _close("pipe_write")
        _close("stdin")
        if attr_initialized:
            kernel32.DeleteProcThreadAttributeList(
                ctypes.addressof(attr_buf))
            attr_initialized = False

        read_handle = handles["pipe_read"]

        def _drain_pipe():
            buf = ctypes.create_string_buffer(65536)
            while True:
                nread = DW()
                ok = kernel32.ReadFile(
                    read_handle, ctypes.addressof(buf),
                    65536, ctypes.byref(nread), None)
                if not ok:
                    err = ctypes.get_last_error()
                    if err != ERROR_BROKEN_PIPE:
                        reader_error.append(err)
                    return
                if not nread.value:
                    return
                collector.feed(buf.raw[:nread.value])

        reader = threading.Thread(target=_drain_pipe, daemon=True)
        reader.start()
        try:
            if not kernel32.AssignProcessToJobObject(job, pi.hProcess):
                kernel32.TerminateProcess(pi.hProcess, 1)
                _fail("job_assign")
            if kernel32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                kernel32.TerminateJobObject(job, 1)
                _fail("resume_thread")
            rc = kernel32.WaitForSingleObject(
                pi.hProcess, int(timeout * 1000))
            if rc == WAIT_TIMEOUT:
                kernel32.TerminateJobObject(job, 1)
                kernel32.WaitForSingleObject(pi.hProcess, 5000)
                reader.join(timeout=2)
                result = {"ok": False, "stdout": collector.text(),
                          "stderr": "timeout", "code": -1,
                          "shell_mode": "sandbox",
                          "sandbox_strength": strength_label,
                          "sandbox_evidence": evidence}
                if not evidence["verified"]:
                    result["sandbox_warning"] = _WIN_WARNING
                return result
            if rc != WAIT_OBJECT_0:
                kernel32.TerminateJobObject(job, 1)
                _fail("wait_process")
            code = DW()
            if not kernel32.GetExitCodeProcess(pi.hProcess,
                                               ctypes.byref(code)):
                _fail("exit_code")
        except SandboxUnavailable:
            if handles["job"]:
                kernel32.TerminateJobObject(handles["job"], 1)
            raise
        # Closing the job kills any straggler grandchildren, which
        # closes their inherited pipe write ends -> reader EOF.
        _close("job")
        reader.join(timeout=2)
        stderr = ""
        if reader_error:
            stderr = f"pipe_read_failed:winerr={reader_error[0]}"
        result = {"ok": code.value == 0, "stdout": collector.text(),
                  "stderr": stderr, "code": code.value,
                  "shell_mode": "sandbox",
                  "sandbox_strength": strength_label,
                  "sandbox_evidence": evidence}
        if not evidence["verified"]:
            result["sandbox_warning"] = _WIN_WARNING
        return result
    finally:
        if attr_initialized and attr_buf is not None:
            kernel32.DeleteProcThreadAttributeList(
                ctypes.addressof(attr_buf))
        if reader is not None and reader.is_alive():
            if handles.get("pipe_read"):
                kernel32.CancelIoEx(handles["pipe_read"], None)
            reader.join(timeout=1)
        for name in ("pipe_write", "stdin", "pipe_read", "thread",
                     "proc", "job", "restricted", "token"):
            _close(name)
        for ptr in local_frees:
            kernel32.LocalFree(ptr)


def run_sandboxed(cmd, cwd, timeout=60, environ=None, windows_runner=None,
                  protected_dirs=()):
    """Run cmd in the sandbox. Raises SandboxUnavailable (fail-closed)
    when the sandbox cannot be established; never runs unrestricted."""
    if not isinstance(cmd, str):
        return {"ok": False, "stdout": "", "stderr": "cmd_must_be_string",
                "code": -1, "shell_mode": "sandbox"}
    if not cwd or not os.path.isdir(cwd):
        raise SandboxUnavailable("sandbox_cwd_missing")
    try:
        timeout = max(0.1, min(3600.0, float(timeout)))
    except (TypeError, ValueError):
        timeout = 60.0
    env = scrub_env(os.environ if environ is None else environ, cwd)
    os.makedirs(env["TMPDIR"], exist_ok=True)
    if os.name == "nt" or windows_runner is not None:
        runner = windows_runner or _run_windows_restricted
        return runner(cmd, cwd, env, timeout)
    argv, strength_label = _posix_argv(
        cmd, cwd, env, environ=os.environ if environ is None else environ,
        protected_dirs=protected_dirs)
    result = _run_capped(argv, cwd, env, timeout, strength_label)
    if strength_label == "weak" and isinstance(result, dict):
        result["sandbox_warning"] = (
            "弱沙箱：本机无 bubblewrap，命令可读白名单外文件；"
            "已按 unsafe 档确认后执行")
    return result
