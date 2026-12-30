"""Server-side security classification + confirmation summaries.

Audit fix (2026-12-30 P0-1/P0-7/P1/P2): the tier an action runs at is
decided HERE, by the server looking at the actual command/path/app —
never by a caller-supplied label. A caller may only raise its own
tier ("unsafe": true), never lower it. Confirmation summaries are
built server-side from the queued action so a human approves a
described action, not a category + id prefix; summaries carry
type/target/command-head/source/risk/expiry and never file content,
input text, clipboard text or secrets (secret-looking spans in a
command head are redacted before truncation).
"""
import os, re, threading, time

TIER_RANK = {"read": 0, "write": 1, "gui": 1, "shell": 2, "unsafe": 3}
BASE_CATEGORY = {
    "read": "read", "list": "read", "write": "write", "exec": "shell",
    "gui": "gui", "launch": "gui", "wechatide": "shell",
    "ui_tree": "gui", "ui_click": "gui", "ui_wait": "gui",
    "ui_windows": "gui", "ui_minimize": "gui", "macro": "gui",
    "ocr": "read", "clipboard_get": "read", "clipboard_set": "write",
    "upload_chunk": "write", "download_chunk": "read",
}
# Actions that read the human's screen/clipboard: read tier governs
# them (permission + bound caps), risk is privacy-medium, and they
# are never eligible for session-grant auto-approval.
SENSITIVE_READ = {"ocr", "clipboard_get"}

SHELL_INTERPRETERS = {
    "powershell", "powershell.exe", "pwsh", "pwsh.exe", "cmd", "cmd.exe",
    "bash", "bash.exe", "sh", "zsh", "fish", "python", "python.exe",
    "pythonw", "pythonw.exe", "python3", "node", "node.exe", "deno",
    "perl", "ruby", "php", "wscript", "wscript.exe", "cscript",
    "cscript.exe", "mshta", "mshta.exe", "rundll32", "rundll32.exe",
    "regsvr32", "regsvr32.exe", "conhost", "conhost.exe", "wt", "wt.exe",
    "windowsterminal", "windowsterminal.exe", "java", "javaw",
}
SCRIPT_EXTS = {".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse",
               ".wsf", ".wsh", ".sh", ".py", ".rb", ".pl"}
BINARY_EXTS = {".exe", ".dll", ".sys", ".msi", ".com", ".scr", ".ocx",
               ".cpl", ".drv"}

# (pattern, reason) — matched case-insensitively against the whole
# command string. Conservative on purpose: a false positive costs an
# unsafe-tier confirmation; a false negative is silent escalation.
_DANGEROUS_CMD = [
    (r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\b", "递归强制删除"),
    (r"\b(del|erase)\b[^|;&]*\s/[sq]\b", "递归删除"),
    (r"\b(rd|rmdir)\b[^|;&]*\s/s\b", "递归删除目录"),
    (r"remove-item\b[^|;&]*-recurse", "递归删除"),
    (r"\bformat(\.com)?\s+[a-z]:", "格式化磁盘"),
    (r"\bmkfs\b|\bfdisk\b|\bparted\b|\bdiskpart\b", "磁盘分区操作"),
    (r"\bdd\b[^|;&]*\bof=/dev/", "裸设备写入"),
    (r">\s*/dev/(sd|nvme|hd)", "裸设备写入"),
    (r"\b(shutdown|reboot|poweroff|halt)\b|restart-computer|stop-computer",
     "关机/重启"),
    (r"\breg\s+(add|delete|save|restore|import)\b", "注册表修改"),
    (r"\bnet\s+(user|localgroup)\b", "账号/组修改"),
    (r"\bsc(\.exe)?\s+(create|delete|config)\b", "服务修改"),
    (r"\bschtasks\b[^|;&]*/create", "创建计划任务"),
    (r"\bbcdedit\b|\bvssadmin\b[^|;&]*delete|\bwbadmin\b[^|;&]*delete",
     "启动/卷影删除"),
    (r"\bcipher\b[^|;&]*/w", "磁盘擦除"),
    (r"\btakeown\b|\bicacls\b[^|;&]*/grant", "权限接管"),
    (r"\bchmod\s+(-r\s+)?777\b|\bchown\s+-r\b", "权限放宽"),
    (r"\b(curl|wget|iwr|invoke-webrequest)\b[^|;&]*\|\s*(sh|bash|zsh|iex|"
     r"invoke-expression|python)", "下载后直接执行"),
    (r"\binvoke-expression\b|\biex\s*\(", "动态执行表达式"),
    (r"-(encodedcommand|enc|e)\s+[a-z0-9+/=]{16,}", "编码命令执行"),
    (r"\bcertutil\b[^|;&]*-(urlcache|decode)", "certutil 下载/解码"),
    (r"\bbitsadmin\b[^|;&]*/transfer", "bitsadmin 下载"),
    (r"\bmshta\b[^|;&]*https?://|rundll32[^|;&]*javascript:|"
     r"regsvr32[^|;&]*/i\s*:\s*https?://", "远程脚本执行"),
    (r"\b(sudo|runas|psexec)\b", "提权执行"),
    (r"set-mppreference[^|;&]*disable|stop-service[^|;&]*windefend|"
     r"netsh[^|;&]*advfirewall[^|;&]*state\s+off|\bufw\s+disable\b|"
     r"systemctl\s+(stop|disable)\s+(firewalld|ufw)", "关闭安全防护"),
    (r"\bgit\s+clean\b[^|;&]*-[a-z]*[fdx]|\bdocker\s+system\s+prune\b|"
     r"\bkubectl\s+delete\b|\bterraform\s+destroy\b", "批量销毁"),
    (r"mimikatz|lsass|\bntds\.dit\b|reg\s+save[^|;&]*(sam|system|security)",
     "凭证窃取痕迹"),
    (r"agent-key|bridge-key|\.agent-(key|pin)-cache|bound-keys|"
     r"id_(rsa|ed25519|ecdsa)|\.ssh[\\/]|\.aws[\\/]|\.gnupg[\\/]|"
     r"\.git-credentials|\.netrc\b", "触碰凭证文件"),
    (r"currentversion[\\/]+run\b|start\s*menu[\\/]+programs[\\/]+startup|"
     r"[\\/]startup[\\/]", "写入自启位置"),
    (r"-windowstyle\s+hidden|-w\s+hidden\b", "隐藏窗口执行"),
]
_DANGEROUS_RE = [(re.compile(p, re.IGNORECASE), why)
                 for p, why in _DANGEROUS_CMD]

_SYSTEM_PATH_HINTS = (
    "\\windows\\system32", "\\windows\\syswow64", "/etc/", "/usr/bin/",
    "/usr/sbin/", "/bin/", "/sbin/", "\\program files\\",
    "\\program files (x86)\\",
)


def _basename(path):
    if not isinstance(path, str):
        return ""
    return path.replace("\\", "/").rstrip("/").split("/")[-1]


def command_danger(cmd):
    """Reasons this command is unsafe-tier, [] if none matched."""
    if not isinstance(cmd, str) or not cmd:
        return []
    return [why for rx, why in _DANGEROUS_RE if rx.search(cmd)]


def _path_danger(path):
    if not isinstance(path, str) or not path:
        return []
    low = path.replace("/", "\\").lower()
    reasons = []
    if any(h in low or low.startswith(h) for h in _SYSTEM_PATH_HINTS):
        reasons.append("目标在系统目录")
    if "startup" in low and ("start menu" in low or "\\startup\\" in low):
        reasons.append("目标在自启目录")
    return reasons


def classify_action(action, shell_mode=None, sandbox_strength=None):
    """(category, risk_level, reasons). Server-side floor: the result
    is never below the base tier, and a caller "unsafe" label can
    only raise it. Macro steps are classified by the caller loop in
    agent (effective category); here a macro reports its own floor."""
    if not isinstance(action, dict):
        return None, "critical", ["动作格式不对"]
    t = action.get("type")
    cat = BASE_CATEGORY.get(t)
    if cat is None:
        return None, "critical", ["未知动作类型"]
    reasons = []
    floor = cat

    def raise_to(tier, why):
        nonlocal floor
        if TIER_RANK[tier] > TIER_RANK[floor]:
            floor = tier
        if why and why not in reasons:
            reasons.append(why)

    if t in ("exec", "wechatide"):
        for why in command_danger(action.get("cmd", "")):
            raise_to("unsafe", why)
        if shell_mode == "sandbox" and sandbox_strength in (
                "bubblewrap", "windows-restricted-token"):
            # Verified boundary: bubblewrap read-masking, or the
            # Windows restricted token whose live DACL evidence
            # holds (agent tree grants no Everyone/Users/... —
            # core.sandbox.windows_sandbox_evidence, re-checked on
            # every strength() call; loosening the ACL revokes it).
            # Scope honesty: Everyone/Users-writable locations
            # (e.g. a drive root granting Everyone) remain writable
            # by design of those ACLs; the verified boundary is
            # key/agent-tree unreadable + ordinary dirs denied.
            reasons.append(
                "沙箱执行（已验证）：代理密钥不可读、工作区外普通"
                "目录写被拒")
        elif shell_mode == "sandbox":
            # weak / windows-...-unverified / unknown / missing
            # strength: not a proven boundary, approve as unsafe
            # with the reason shown. Fail-closed on anything new.
            raise_to("unsafe",
                     "沙箱强度不足或证据未成立（无 bubblewrap 遮蔽，"
                     "或 Windows 代理目录 ACL 未收紧），命令可能读"
                     "白名单外文件")
        elif shell_mode == "direct":
            reasons.append("直接执行模式：命令不受白名单目录限制")
    elif t == "launch":
        app = action.get("app", "")
        base = _basename(app).lower()
        ext = os.path.splitext(base)[1]
        args = action.get("args", "") if isinstance(
            action.get("args", ""), str) else ""
        if base in SHELL_INTERPRETERS or ext in SCRIPT_EXTS:
            raise_to("shell", "启动的是解释器/脚本，等价于开 shell")
        for why in command_danger(args) + command_danger(app):
            raise_to("unsafe", why)
        if re.search(r"(^|\s)(/c|-c|-command|-encodedcommand|-enc|"
                     r"-file|-e)\b", args, re.IGNORECASE) and \
                TIER_RANK[floor] >= TIER_RANK["shell"]:
            raise_to("unsafe", "解释器带命令参数启动")
    elif t in ("write", "upload_chunk"):
        path = action.get("path", "")
        ext = os.path.splitext(_basename(path).lower())[1]
        if ext in BINARY_EXTS:
            raise_to("unsafe", "写入可执行/二进制文件")
        elif ext in SCRIPT_EXTS:
            reasons.append("写入脚本文件")
        for why in _path_danger(path):
            raise_to("unsafe", why)
    elif t == "gui":
        params = action.get("params") if isinstance(
            action.get("params"), dict) else {}
        blob = " ".join(str(params.get(k, "")) for k in
                        ("name", "tool", "method")) + " " + str(
                            action.get("method", ""))
        if re.search(r"exec|shell|command|powershell|cmd\b", blob,
                     re.IGNORECASE):
            raise_to("shell", "GUI 转发目标疑似命令执行")
        args = params.get("arguments")
        if isinstance(args, dict):
            for why in command_danger(str(args.get("cmd", ""))):
                raise_to("unsafe", why)
    elif t in SENSITIVE_READ:
        reasons.append("读取屏幕/剪贴板内容（隐私）")
    if action.get("unsafe") is True:
        raise_to("unsafe", "调用方自标 unsafe")

    if floor == "unsafe":
        risk = "critical"
    elif floor == "shell":
        risk = "high"
    elif t in SENSITIVE_READ or t == "ui_tree":
        risk = "medium"
    elif floor in ("write", "gui"):
        risk = "low"
    else:
        risk = "low"
    return floor, risk, reasons


_SECRET_SPAN = [
    (re.compile(r"(?i)\b(key|token|secret|password|passwd|pin|auth|"
                r"credential|api[_-]?key)(\s*[=:]\s*|\s+)\S+"),
     r"\1\2<redacted>"),
    (re.compile(r"(?i)bearer\s+\S+"), "Bearer <redacted>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "<redacted>"),
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), "<redacted>"),
    (re.compile(r"\b[A-Za-z0-9+/=_-]{40,}\b"), "<redacted>"),
]


def redact_text(text, limit=160):
    """Command/args head for human display: secret spans redacted,
    then truncated. Never returns more than `limit` chars."""
    if not isinstance(text, str):
        return ""
    out = " ".join(text.split())
    for rx, repl in _SECRET_SPAN:
        out = rx.sub(repl, out)
    if len(out) > limit:
        out = out[:limit] + f"…（共{len(text)}字）"
    return out


def summarize_action(action, category, risk, reasons, source,
                     created, ttl, resolved=None, depth=0,
                     shell_mode=None, sandbox_strength=None):
    """Desanitized-but-informative summary for the approving human.
    `resolved` may carry server-resolved full paths {target, cwd}.
    Content/text/clipboard payloads contribute sizes only."""
    resolved = resolved or {}
    t = action.get("type") if isinstance(action, dict) else "?"
    s = {
        "type": t,
        "category": category,
        "risk_level": risk,
        "risk_reasons": list(reasons or []),
        "source": {"kind": (source or {}).get("kind", "main"),
                   "name": (source or {}).get("name") or "main"},
        "created_at": created,
        "expires_at": created + ttl,
    }
    if t in ("read", "write", "list", "upload_chunk", "download_chunk"):
        s["target"] = resolved.get("target") or action.get("path", "")
    if t == "write" and isinstance(action.get("content"), str):
        s["content_bytes"] = len(action["content"].encode("utf-8"))
    if t == "upload_chunk" and isinstance(action.get("data_b64"), str):
        s["content_bytes"] = len(action["data_b64"]) * 3 // 4
    if t in ("exec", "wechatide"):
        s["command_preview"] = redact_text(action.get("cmd", ""))
        s["cwd"] = resolved.get("cwd") or action.get("cwd") or ""
        if isinstance(action.get("timeout"), (int, float)):
            s["timeout_seconds"] = action["timeout"]
    if t == "launch":
        s["target"] = action.get("app", "")
        if action.get("args"):
            s["args_preview"] = redact_text(str(action.get("args")), 120)
    if t in ("ui_click", "ui_tree", "ui_wait", "ui_windows",
             "ui_minimize", "gui"):
        for k in ("window", "window_title", "name", "label", "control",
                  "method"):
            v = action.get(k)
            if isinstance(v, str) and v:
                s[k] = v[:120]
        if "x" in action and "y" in action:
            s["coordinates"] = [action.get("x"), action.get("y")]
        if t == "gui" and isinstance(action.get("params"), dict):
            s["param_keys"] = sorted(str(k)[:40]
                                     for k in action["params"])[:20]
    if t == "clipboard_set" and isinstance(action.get("text"), str):
        s["text_chars"] = len(action["text"])
    if t == "ocr" and action.get("region"):
        s["region"] = str(action["region"])[:40]
    if t == "macro" and depth < 3:
        steps = action.get("steps")
        if isinstance(steps, list):
            s["steps"] = []
            for step in steps[:20]:
                if not isinstance(step, dict):
                    continue
                if step.get("type") == "sleep":
                    s["steps"].append({"type": "sleep",
                                       "seconds": step.get("seconds")})
                    continue
                scat, srisk, swhy = classify_action(
                    step, shell_mode=shell_mode,
                    sandbox_strength=sandbox_strength)
                s["steps"].append(summarize_action(
                    step, scat, srisk, swhy, source, created, ttl,
                    depth=depth + 1, shell_mode=shell_mode,
                    sandbox_strength=sandbox_strength))
            s["step_count"] = len(steps)
    return s


class SessionGrants:
    """P2 approval session tier: after a human approves, the same
    source may run same-category LOW-risk actions without per-action
    confirmation for a few minutes. In-memory only, expires on its
    own, never covers shell/unsafe/sensitive-read/dangerous actions.
    A grant is created only by a human act (local/remote approve with
    session_minutes, or the admin endpoint) — never by the agent."""

    ELIGIBLE_CATEGORIES = ("write", "gui")
    MAX_MINUTES = 60

    def __init__(self, clock=time.time):
        self.clock = clock
        self._lock = threading.Lock()
        self._grants = {}  # (source_name, category) -> expires

    def grant(self, source_name, categories, minutes):
        try:
            minutes = float(minutes)
        except (TypeError, ValueError):
            return None
        if not (0 < minutes <= self.MAX_MINUTES):
            return None
        cats = [c for c in (categories or [])
                if c in self.ELIGIBLE_CATEGORIES]
        if not cats or not source_name:
            return None
        expires = self.clock() + minutes * 60
        with self._lock:
            for c in cats:
                self._grants[(source_name, c)] = expires
        return {"source": source_name, "categories": cats,
                "expires_at": expires, "minutes": minutes}

    def allows(self, source_name, category, risk, reasons, action_type):
        if category not in self.ELIGIBLE_CATEGORIES:
            return False
        if risk != "low" or action_type in SENSITIVE_READ:
            return False
        # Any server danger reason beyond plain tier notes disqualifies.
        if reasons:
            return False
        with self._lock:
            exp = self._grants.get((source_name, category), 0)
            if exp <= self.clock():
                self._grants.pop((source_name, category), None)
                return False
            return True

    def revoke(self, source_name=None):
        with self._lock:
            if source_name is None:
                n = len(self._grants)
                self._grants.clear()
                return n
            keys = [k for k in self._grants if k[0] == source_name]
            for k in keys:
                del self._grants[k]
            return len(keys)

    def status(self):
        now = self.clock()
        with self._lock:
            live = [{"source": k[0], "category": k[1],
                     "expires_at": v,
                     "expires_in_seconds": round(v - now)}
                    for k, v in self._grants.items() if v > now]
        return live


def image_drift(a_bytes, b_bytes):
    """Mean per-pixel difference ratio of two images (0=same).
    Falls back to sampled byte drift when Pillow cannot decode."""
    try:
        import io
        from PIL import Image
        ia = Image.open(io.BytesIO(a_bytes)).convert("L").resize((64, 48))
        ib = Image.open(io.BytesIO(b_bytes)).convert("L").resize((64, 48))
        pa, pb = list(ia.getdata()), list(ib.getdata())
        return sum(abs(x - y) for x, y in zip(pa, pb)) / (len(pa) * 255)
    except Exception:
        if not a_bytes or len(a_bytes) != len(b_bytes):
            return 1.0
        step = max(1, len(a_bytes) // 4096)
        changed = total = 0
        for i in range(0, len(a_bytes), step):
            total += 1
            if abs(a_bytes[i] - b_bytes[i]) > 16:
                changed += 1
        return changed / total if total else 1.0


class ClickSelfCheck:
    """Server-side click verification: the BEFORE frame is one the
    server itself captured and stored (screenshot_id), the AFTER
    frame is captured by the server at click time. Caller-supplied
    image pairs are never trusted (two identical uploads used to
    pass). capture(region_box)->jpeg bytes and foreground()->
    (handle, title)|None are injected; real capture/foreground are
    Windows paths, logic is VM-verifiable with stubs."""

    def __init__(self, capture, foreground=None, clock=time.time,
                 max_age=120, max_drift=0.08, region_w=160, region_h=120):
        self.capture = capture
        self.foreground = foreground or (lambda: None)
        self.clock = clock
        self.max_age = max_age
        self.max_drift = max_drift
        self.region_w, self.region_h = region_w, region_h

    def check(self, x, y, frame):
        """frame: {jpeg, ts, width, height, screen_w, screen_h,
        window} as stored by the server at screenshot time."""
        if not frame or not frame.get("jpeg"):
            return {"ok": False, "error": "click_guard_no_server_frame",
                    "detail": "先经代理截图拿到 screenshot_id，再带它点击；"
                              "调用方自带图片不作核对依据"}
        age = self.clock() - frame.get("ts", 0)
        if age > self.max_age:
            return {"ok": False, "error": "click_guard_frame_expired",
                    "age_seconds": round(age, 1), "action": "re_screenshot"}
        stored_window = frame.get("window")
        now_window = self.foreground()
        if stored_window and now_window and \
                stored_window[0] != now_window[0]:
            return {"ok": False, "error": "click_guard_window_changed",
                    "action": "re_screenshot"}
        sw = frame.get("screen_w") or frame.get("width") or 0
        sh = frame.get("screen_h") or frame.get("height") or 0
        if not sw or not sh:
            return {"ok": False, "error": "click_guard_no_server_frame"}
        box = (max(0, min(int(x) - self.region_w // 2, sw - self.region_w)),
               max(0, min(int(y) - self.region_h // 2, sh - self.region_h)))
        box = (box[0], box[1], box[0] + self.region_w,
               box[1] + self.region_h)
        try:
            now_jpg = self.capture(box)
            before_crop = self._crop_stored(frame, box, sw, sh)
        except Exception as e:
            return {"ok": False, "error": f"click_guard_capture_failed:{e}"}
        drift = image_drift(before_crop, now_jpg)
        if drift > self.max_drift:
            return {"ok": False, "error": "click_guard_region_drifted",
                    "drift": round(drift, 4), "action": "re_screenshot"}
        return {"ok": True, "drift": round(drift, 4),
                "frame_age_seconds": round(age, 1),
                "verified_by": "server_self_capture"}

    @staticmethod
    def _crop_stored(frame, box, screen_w, screen_h):
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(frame["jpeg"])).convert("RGB")
        sx = img.width / screen_w
        sy = img.height / screen_h
        crop = img.crop((round(box[0] * sx), round(box[1] * sy),
                         round(box[2] * sx), round(box[3] * sy)))
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=80)
        return buf.getvalue()
