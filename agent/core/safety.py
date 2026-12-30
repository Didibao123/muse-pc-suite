"""Safety governance: click guard, dry-run, privacy log, elevation,
pointer lease, stop hotkey, bound keys, budget, anti-replay.
Moved verbatim from enhancements.py / enhancements2.py (2026-12-30 refactor);
behavior unchanged."""
import hashlib, hmac, json, math, os, secrets, threading, time, uuid

# ---------- 1. Click guard: verify screen region before clicking ----------
class ClickGuard:
    """Refuse a click if foreground window changed or target region drifted
    since the screenshot the decision was based on (SayHand executor check())."""
    def __init__(self, region_w=120, region_h=80, max_drift_ratio=0.08):
        self.region_w, self.region_h = region_w, region_h
        self.max_drift_ratio = max_drift_ratio

    def region_box(self, x, y, screen_w, screen_h):
        x0 = max(0, min(x - self.region_w // 2, screen_w - self.region_w))
        y0 = max(0, min(y - self.region_h // 2, screen_h - self.region_h))
        return (x0, y0, x0 + self.region_w, y0 + self.region_h)

    @staticmethod
    def drift_ratio(before: bytes, after: bytes) -> float:
        """Fraction of sampled bytes that changed materially (>16 levels)."""
        if not before or len(before) != len(after):
            return 1.0
        step = max(1, len(before) // 4096)
        changed = total = 0
        for i in range(0, len(before), step):
            total += 1
            if abs(before[i] - after[i]) > 16:
                changed += 1
        return changed / total if total else 1.0

    def check(self, *, window_before, window_now, region_before: bytes,
              region_now: bytes):
        if window_before != window_now:
            return {"ok": False, "error": "click_guard_window_changed",
                    "action": "re_screenshot"}
        drift = self.drift_ratio(region_before, region_now)
        if drift > self.max_drift_ratio:
            return {"ok": False, "error": "click_guard_region_drifted",
                    "drift": round(drift, 4), "action": "re_screenshot"}
        return {"ok": True, "drift": round(drift, 4)}

# ---------- 2. Dry-run executor ----------
class DryRunExecutor:
    """When enabled, actions are recorded/described, never executed."""
    def __init__(self, real_execute, enabled=False):
        self.real_execute = real_execute
        self.enabled = enabled
        self.recorded = []

    @staticmethod
    def _scrub(value):
        """Recursive masking: a macro's nested steps must not leak their
        cmd/content just because the sensitive key is one level down."""
        if isinstance(value, dict):
            return {k: (f"<{len(str(v))} chars>" if k in _SENSITIVE_KEYS
                        else DryRunExecutor._scrub(v))
                    for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [DryRunExecutor._scrub(v) for v in value]
        return value

    def describe(self, action):
        t = action.get("type", "?")
        detail = self._scrub({k: v for k, v in action.items()
                               if k not in ("type", "dry_run")})
        return f"would {t}: {detail}"

    def execute(self, action):
        if self.enabled or action.get("dry_run") is True:
            entry = {"type": action.get("type"), "description": self.describe(action)}
            self.recorded.append(entry)
            return {"ok": True, "dry_run": True, **entry}
        return self.real_execute(action)

_SENSITIVE_KEYS = {"content", "text", "cmd", "command", "password", "key",
                   "pin", "data_b64", "expect_b64", "region_before_b64",
                   "region_now_b64", "args", "path", "cwd", "app", "window",
                   "window_title", "title", "label", "url", "query",
                   "target", "command_preview", "args_preview", "token",
                   "secret", "session", "code", "claim_secret"}

class PrivacyLog:
    """Audit log that records action + sizes only, never input content.
    Retention cleanup by age; crash scrubbing strips sensitive values.

    Hash chain (tamper evidence): every new entry carries prev_hash
    and hash = SHA256(canonical JSON of the entry without hash,
    prev_hash included). Editing or deleting a chained entry breaks
    verification at that line. This is unsigned: someone who can
    rewrite the whole file can re-chain it, and truncating the tail
    is only detectable against an externally known head hash
    (verify()["head_hash"]).

    Legacy migration choice: pre-chain entries are NOT rewritten.
    They stay byte-exact as a legacy prefix segment; the first
    chained entry anchors them with
    prev_hash = "legacy:" + SHA256(raw legacy lines), so later
    edits to legacy lines are detected too. No row is dropped or
    altered by migration.

    Pruning (age cleanup / size rotation) drops a prefix and writes
    one anchor entry as the new first line:
    {type: "__chain_anchor__", detail: {dropped, reason},
     prev_hash: <prev_hash the first kept chained entry expects>,
     hash: ...}. Kept entries keep their original hashes; verify()
    trusts the anchor's prev_hash as the chain start (the dropped
    segment is gone by design) and checks everything after it."""
    GENESIS = "0" * 64
    ANCHOR_TYPE = "__chain_anchor__"

    def __init__(self, path, retention_days=14, clock=time.time,
                 max_bytes=5 * 1024 * 1024):
        self.path, self.retention_days, self.clock = path, retention_days, clock
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        # Startup integrity check: full streaming scan (file is
        # size-capped); result exposed for health/selfcheck.
        self.chain_status, self._next_prev, self._size = self._scan()

    @staticmethod
    def scrub(obj):
        if isinstance(obj, dict):
            return {k: (f"<{len(str(v))} chars>" if k in _SENSITIVE_KEYS else PrivacyLog.scrub(v))
                    for k, v in obj.items()}
        if isinstance(obj, list):
            return [PrivacyLog.scrub(v) for v in obj]
        return obj

    @staticmethod
    def _entry_hash(entry):
        body = {k: v for k, v in entry.items() if k != "hash"}
        canonical = json.dumps(body, sort_keys=True,
                               separators=(",", ":"),
                               ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _legacy_anchor(raw_lines):
        return "legacy:" + hashlib.sha256(b"".join(raw_lines)).hexdigest()

    def _scan(self):
        """Stream the file once. Returns (status_dict, next_prev,
        size). status: {status: ok|broken|legacy, ok, broken_at
        (0-based line or None), entries, chained, legacy, anchor,
        dropped, head_hash}."""
        status = {"status": "ok", "ok": True, "broken_at": None,
                  "entries": 0, "chained": 0, "legacy": 0,
                  "anchor": False, "dropped": 0, "head_hash": None}
        next_prev = self.GENESIS
        if not os.path.exists(self.path):
            return status, next_prev, 0
        try:
            size = os.path.getsize(self.path)
        except OSError:
            size = 0
        anchor_prev = None
        legacy_raw = []
        expected_prev = None  # for the next chained entry
        seen_chained = False
        try:
            f = open(self.path, "rb")
        except OSError:
            status.update(status="broken", ok=False, broken_at=0)
            return status, next_prev, 0
        with f:
            for idx, raw in enumerate(f):
                line = raw.strip()
                if not line:
                    status.update(status="broken", ok=False,
                                  broken_at=idx)
                    break
                try:
                    entry = json.loads(line.decode("utf-8"))
                except Exception:
                    entry = None
                if not isinstance(entry, dict):
                    status.update(status="broken", ok=False,
                                  broken_at=idx)
                    break
                has_hash = isinstance(entry.get("hash"), str)
                has_prev = isinstance(entry.get("prev_hash"), str)
                if entry.get("type") == self.ANCHOR_TYPE:
                    if idx != 0 or not (has_hash and has_prev) \
                            or self._entry_hash(entry) != entry["hash"]:
                        status.update(status="broken", ok=False,
                                      broken_at=idx)
                        break
                    status["anchor"] = True
                    dropped = (entry.get("detail") or {}).get("dropped")
                    status["dropped"] = dropped \
                        if isinstance(dropped, int) else 0
                    anchor_prev = entry["prev_hash"]
                    continue
                status["entries"] += 1
                if not has_hash and not has_prev:
                    if seen_chained:
                        status.update(status="broken", ok=False,
                                      broken_at=idx)
                        break
                    status["legacy"] += 1
                    legacy_raw.append(raw if raw.endswith(b"\n")
                                      else raw + b"\n")
                    continue
                if not (has_hash and has_prev) \
                        or self._entry_hash(entry) != entry["hash"]:
                    status.update(status="broken", ok=False,
                                  broken_at=idx)
                    break
                if not seen_chained:
                    if anchor_prev is not None:
                        expected_prev = anchor_prev
                    elif legacy_raw:
                        expected_prev = self._legacy_anchor(legacy_raw)
                    else:
                        expected_prev = self.GENESIS
                if entry["prev_hash"] != expected_prev:
                    status.update(status="broken", ok=False,
                                  broken_at=idx)
                    break
                seen_chained = True
                status["chained"] += 1
                status["head_hash"] = entry["hash"]
                expected_prev = entry["hash"]
        if status["ok"]:
            if status["legacy"] and not status["chained"]:
                status["status"] = "legacy"
            if seen_chained:
                next_prev = status["head_hash"]
            elif anchor_prev is not None:
                next_prev = anchor_prev
            elif legacy_raw:
                next_prev = self._legacy_anchor(legacy_raw)
        return status, next_prev, size

    def status(self):
        """Cached chain status from construction / last verify /
        record / prune — cheap enough for /health."""
        return dict(self.chain_status)

    def verify(self):
        """Re-scan and return the chain status dict (see _scan)."""
        with self._lock:
            self.chain_status, self._next_prev, self._size = self._scan()
            return dict(self.chain_status)

    def tail(self, n=50):
        """Last n parsed entries (anchor included if in range),
        read by seeking from EOF in blocks — never a full read.
        Unparseable lines are skipped."""
        if n <= 0 or not os.path.exists(self.path):
            return []
        block = 65536
        chunks, found = [], 0
        with open(self.path, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            while pos > 0 and found <= n:
                step = min(block, pos)
                pos -= step
                f.seek(pos)
                chunk = f.read(step)
                chunks.append(chunk)
                found += chunk.count(b"\n")
        lines = b"".join(reversed(chunks)).splitlines()
        out = []
        for line in lines[-n:]:
            try:
                entry = json.loads(line.decode("utf-8"))
            except Exception:
                continue
            if isinstance(entry, dict):
                out.append(entry)
        return out

    def record(self, action_type, detail=None):
        with self._lock:
            # External append/truncation since our last write:
            # resync chain state before extending it.
            try:
                size = os.path.getsize(self.path) \
                    if os.path.exists(self.path) else 0
            except OSError:
                size = self._size
            if size != self._size:
                self.chain_status, self._next_prev, self._size = \
                    self._scan()
            entry = {"ts": self.clock(), "type": action_type,
                     "detail": self.scrub(detail or {}),
                     "prev_hash": self._next_prev}
            entry["hash"] = self._entry_hash(entry)
            line = json.dumps(entry, ensure_ascii=False) + "\n"
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line)
            self._next_prev = entry["hash"]
            self._size += len(line.encode("utf-8"))
            if self.chain_status.get("status") == "legacy":
                self.chain_status = {**self.chain_status,
                                     "status": "ok", "chained": 1,
                                     "head_hash": entry["hash"]}
            # Size cap enforced here (cleanup() alone was never wired in):
            # age-prune first, then keep the newest half if still over.
            try:
                if os.path.getsize(self.path) > self.max_bytes:
                    self._cleanup_locked()
                    if os.path.getsize(self.path) > self.max_bytes:
                        self._rotate_locked()
            except OSError:
                pass
        return entry

    def _anchor_line(self, next_prev, dropped, reason):
        entry = {"ts": self.clock(), "type": self.ANCHOR_TYPE,
                 "detail": {"dropped": dropped, "reason": reason},
                 "prev_hash": next_prev}
        entry["hash"] = self._entry_hash(entry)
        return (json.dumps(entry, ensure_ascii=False) + "\n").encode()

    @staticmethod
    def _first_chained_prev(raw_lines):
        """prev_hash of the first chained entry in kept lines, or
        None if the kept segment has no chained entry."""
        for raw in raw_lines:
            try:
                entry = json.loads(raw.decode("utf-8"))
            except Exception:
                continue
            if isinstance(entry, dict) \
                    and isinstance(entry.get("prev_hash"), str) \
                    and isinstance(entry.get("hash"), str) \
                    and entry.get("type") != PrivacyLog.ANCHOR_TYPE:
                return entry["prev_hash"]
        return None

    def _write_anchored(self, kept_raw, dropped, reason):
        """Atomically replace the file with anchor + kept lines.
        dropped counts pruned entries (a replaced old anchor's
        count is carried in by the caller)."""
        next_prev = self._first_chained_prev(kept_raw)
        if next_prev is None:
            if kept_raw:
                next_prev = self._legacy_anchor(
                    [r if r.endswith(b"\n") else r + b"\n"
                     for r in kept_raw])
            else:
                next_prev = self._next_prev
        payload = self._anchor_line(next_prev, dropped, reason) \
            + b"".join(kept_raw)
        tmp = self.path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(payload)
        os.replace(tmp, self.path)
        self.chain_status, self._next_prev, self._size = self._scan()

    def _rotate_locked(self):
        """Keep the newest max_bytes//2 of lines (tail read only),
        anchor the pruned prefix."""
        size = os.path.getsize(self.path)
        keep_bytes = max(1, self.max_bytes // 2)
        with open(self.path, "rb") as f:
            f.seek(max(0, size - keep_bytes))
            tail = f.read()
        tail = tail[tail.find(b"\n") + 1:]
        kept = tail.splitlines(keepends=True)
        # Count pruned lines by streaming the prefix (count only,
        # no parse) and carry a replaced anchor's dropped count.
        prefix_len = size - len(tail)
        dropped, old_anchor_dropped = 0, 0
        with open(self.path, "rb") as f:
            first = f.readline()
            try:
                head = json.loads(first.decode("utf-8"))
            except Exception:
                head = None
            if isinstance(head, dict) \
                    and head.get("type") == self.ANCHOR_TYPE:
                d = (head.get("detail") or {}).get("dropped")
                old_anchor_dropped = d if isinstance(d, int) else 0
                dropped -= 1  # the old anchor line itself
            f.seek(0)
            remaining = prefix_len
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                dropped += chunk.count(b"\n")
                remaining -= len(chunk)
        self._write_anchored(kept, old_anchor_dropped + max(0, dropped),
                             "size_rotation")

    def cleanup(self):
        with self._lock:
            return self._cleanup_locked()

    def _cleanup_locked(self):
        if not os.path.exists(self.path):
            return 0
        cutoff = self.clock() - self.retention_days * 86400
        kept, removed, old_anchor_dropped = [], 0, 0
        with open(self.path, "rb") as f:
            for idx, raw in enumerate(f):
                try:
                    entry = json.loads(raw.decode("utf-8"))
                except Exception:
                    entry = None
                if idx == 0 and isinstance(entry, dict) \
                        and entry.get("type") == self.ANCHOR_TYPE:
                    d = (entry.get("detail") or {}).get("dropped")
                    old_anchor_dropped = d if isinstance(d, int) else 0
                    continue  # replaced below if anything is pruned
                ts = entry.get("ts", 0) if isinstance(entry, dict) else 0
                if isinstance(ts, (int, float)) \
                        and not isinstance(ts, bool) and ts >= cutoff:
                    kept.append(raw if raw.endswith(b"\n")
                                else raw + b"\n")
                else:
                    removed += 1
        if not removed:
            return 0
        self._write_anchored(kept, old_anchor_dropped + removed,
                             "retention_cleanup")
        return removed

    @staticmethod
    def scrub_crash(text):
        import re
        text = re.sub(r"(sk-[A-Za-z0-9]{8})[A-Za-z0-9]*", r"\1…", text)
        text = re.sub(r"(?i)(key|pin|password|token)(\s*[=:]\s*)\S+", r"\1\2<redacted>", text)
        return text

# ---------- 4. Elevated-window detection (injectable) ----------
class ElevationDetector:
    """probe(hwnd)->bool|None is platform code (Windows: OpenProcessToken +
    TokenElevation / integrity level). None = unknown."""
    def __init__(self, probe=None, self_elevated=False):
        self.probe = probe or (lambda hwnd: None)
        self.self_elevated = self_elevated

    def check(self, hwnd, title=""):
        elevated = self.probe(hwnd)
        if elevated and not self.self_elevated:
            return {"ok": False, "error": "target_window_elevated",
                    "detail": f"窗口「{title}」以管理员身份运行，普通权限点不动；"
                              "请手动操作或以管理员身份重启代理"}
        return {"ok": True, "elevated": bool(elevated), "known": elevated is not None}

def _token_elevation(token):
    """TokenElevation via ctypes with explicit prototypes: without
    them the 64-bit pseudo-handle from GetCurrentProcess overflows /
    truncates and the probe silently returns None on real Windows."""
    import ctypes
    from ctypes import wintypes
    advapi32 = ctypes.windll.advapi32
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    elevation = wintypes.DWORD(); size = wintypes.DWORD()
    ok = advapi32.GetTokenInformation(
        token, 20, ctypes.byref(elevation),
        ctypes.sizeof(elevation), ctypes.byref(size))
    return bool(elevation.value) if ok else None


def _open_process_token(process):
    import ctypes
    from ctypes import wintypes
    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(process, 0x0008, ctypes.byref(token)):
        return None
    return token


def windows_elevation_probe(hwnd):
    """Real Windows probe; returns None off-Windows. Wired on user's PC."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    PROCESS_QUERY_LIMITED = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED, False, pid.value)
    if not h:
        return True  # cannot open a same-session process => likely elevated
    try:
        token = _open_process_token(h)
        if not token:
            return None
        try:
            return _token_elevation(token)
        finally:
            ctypes.windll.kernel32.CloseHandle(token)
    finally:
        ctypes.windll.kernel32.CloseHandle(h)

def self_elevated():
    """True/False on Windows (own token elevation), None elsewhere."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.windll.kernel32
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    token = _open_process_token(kernel32.GetCurrentProcess())
    if not token:
        return None
    try:
        return _token_elevation(token)
    finally:
        ctypes.windll.kernel32.CloseHandle(token)


def foreground_window():
    """(hwnd, title) of the foreground window on Windows, else None.
    Used by server-side click self-check; pending real-machine verify."""
    if os.name != "nt":
        return None
    import ctypes
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    if not hwnd:
        return None
    buf = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, 512)
    return (int(hwnd), buf.value)


def window_dpi_scale(hwnd=None):
    """DPI scale (1.0 = 96dpi) for a window / system on Windows,
    else None. GetDpiForWindow needs Win10 1607+; fall back to
    GetDpiForSystem, then None (caller treats unknown as 1.0 and
    says so). Pending real-machine verification."""
    if os.name != "nt":
        return None
    import ctypes
    try:
        if hwnd:
            dpi = ctypes.windll.user32.GetDpiForWindow(int(hwnd))
        else:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        return dpi / 96.0 if dpi else None
    except Exception:
        return None


# ---------- 8. Pointer lease, simplified (injectable cursor) ----------
class PointerLease:
    """Save user cursor, click, restore. If user moves during our action,
    pause until they stop (idle_seconds), then signal re-screenshot.
    cursor: object with get()->(x,y), set(x,y). Hook layer injectable."""
    def __init__(self, cursor, idle_seconds=3.0, clock=time.time, sleep=time.sleep):
        self.cursor, self.idle_seconds = cursor, idle_seconds
        self.clock, self.sleep = clock, sleep
        self.paused = False

    def click(self, x, y, do_click):
        saved = self.cursor.get()
        self.cursor.set(x, y)
        try:
            result = do_click(x, y)
        finally:
            self.cursor.set(*saved)  # always give the pointer back
        return result

    def user_moved(self, expected, actual):
        return actual != expected

    def wait_user_idle(self, max_wait=30.0):
        """Poll cursor; return when still for idle_seconds. True=idle."""
        last_pos, still_since, start = self.cursor.get(), self.clock(), self.clock()
        while self.clock() - start < max_wait:
            self.sleep(0.2)
            pos = self.cursor.get()
            if pos != last_pos:
                last_pos, still_since = pos, self.clock()
            elif self.clock() - still_since >= self.idle_seconds:
                return True
        return False

# ---------- 9. Stop hotkey (code-level, injectable key source) ----------
class StopHotkey:
    """Double-Esc within window -> stop flag + release all held keys.
    Feed key events via on_key(); real hook feeds it on Windows."""
    def __init__(self, release_keys=None, window=1.0, stop_seconds=60, clock=time.time):
        self.release_keys = release_keys or (lambda: None)
        self.window, self.stop_seconds, self.clock = window, stop_seconds, clock
        self._last_esc = None
        self.stop_until = 0.0
        self.held = set()

    def hold(self, key):
        self.held.add(key)

    def on_key(self, key):
        if key != "esc":
            return False
        now = self.clock()
        if self._last_esc is not None and now - self._last_esc <= self.window:
            self.stop_until = now + self.stop_seconds
            self.release_keys()
            self.held.clear()
            self._last_esc = None
            return True
        self._last_esc = now
        return False

    def stopped(self):
        return self.clock() < self.stop_until

def _strict_caps(permissions):
    """Permission caps must be real bools: "false" is truthy in Python
    and must never grant a tier. Raises ValueError on type confusion."""
    if permissions is None:
        return None
    if not isinstance(permissions, dict):
        raise ValueError("bad_permissions")
    caps = {}
    for k, v in permissions.items():
        if k not in ("read", "write", "shell", "gui", "unsafe"):
            continue
        if not isinstance(v, bool):
            raise ValueError("bad_permissions")
        caps[k] = v
    return caps

def _clean_device(device):
    """Sanitize a token's device snapshot to {name, id} strings
    or None (legacy / type-confused records)."""
    if not isinstance(device, dict):
        return None
    name, did = device.get("name"), device.get("id")
    if not isinstance(name, str) or not isinstance(did, str) \
            or not name or not did:
        return None
    return {"name": name[:64], "id": did[:64]}


def _strict_roots(allowed_roots):
    """Per-token root subset: None = unrestricted (global roots),
    else a list of non-empty path strings. Anything else raises."""
    if allowed_roots is None:
        return None
    if not isinstance(allowed_roots, list) or \
            any(not isinstance(r, str) or not r for r in allowed_roots):
        raise ValueError("bad_allowed_roots")
    return list(allowed_roots)


# ---------- 12. Key bound to origin + tombstone revoke ----------
class BoundKeyStore:
    """Key is bound to the origin it was issued for; if config origin changes,
    the key does not follow. Revoke writes a tombstone: even env/.env copies
    of the same name stop working (SayHand key.rs design)."""
    def __init__(self, path):
        self.path = path
        self.data = self._load()

    def _load(self):
        """Corrupt or type-confused store -> empty (bound keys fail closed;
        the main key still works so an admin can re-issue/revoke to repair,
        instead of every request crashing in auth). Records are sanitized
        to known fields/types."""
        self.corrupt = False
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            self.corrupt = True
            return {}
        if not isinstance(raw, dict):
            self.corrupt = True
            return {}
        data = {}
        for name, rec in raw.items():
            if not isinstance(name, str) or not isinstance(rec, dict):
                continue
            digest = rec.get("key_sha256")
            origin = rec.get("origin")
            perms = rec.get("permissions")
            confirm = rec.get("confirm_required_for")
            data[name] = {
                "key_sha256": digest if isinstance(digest, str) else None,
                "origin": origin if isinstance(origin, str) else None,
                # Strict bools, fail closed: "false"/1 must never read as
                # true. A non-bool revoked is ambiguous -> tombstone it;
                # enabled only when literally True (missing = legacy on).
                "revoked": rec.get("revoked") is not False
                           and "revoked" in rec,
                "enabled": rec.get("enabled", True) is True,
                # per-credential caps (pairing-issued keys): None = no cap
                # beyond global config (legacy admin-issued keys).
                "permissions": ({k: v is True for k, v in perms.items()
                                 if k in ("read", "write", "shell", "gui",
                                          "unsafe")}
                                if isinstance(perms, dict) else None),
                "confirm_required_for": (
                    [c for c in confirm if c in ("read", "write", "shell",
                                                 "gui", "unsafe")]
                    if isinstance(confirm, list) else None),
                # purpose isolates credential classes: a connector token
                # must not work as a pairing key and vice versa.
                "purpose": rec.get("purpose")
                if rec.get("purpose") in ("connector",) else None,
                # per-token directory subset: None = full whitelist,
                # a list narrows this credential to those subtrees
                # (intersection with global roots enforced by agent).
                # Type-confused value fails closed to [] (no dirs).
                "allowed_roots": (
                    [r for r in rec["allowed_roots"]
                     if isinstance(r, str) and r]
                    if isinstance(rec.get("allowed_roots"), list)
                    else ([] if "allowed_roots" in rec
                          and rec.get("allowed_roots") is not None
                          else None)),
                # device snapshot at issue time ({name, id});
                # None on legacy records (display falls back to
                # the current device). Naming only, never an
                # authorization input.
                "device": _clean_device(rec.get("device")),
            }
        return data

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)  # atomic: crash never leaves half a store
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def is_value_tombstoned(self, presented):
        """True if this exact key value was revoked under any name."""
        if not presented or not isinstance(presented, str):
            return False
        digest = hashlib.sha256(presented.encode()).hexdigest()
        return any(rec.get("revoked") and rec.get("key_sha256")
                   and hmac.compare_digest(digest, rec["key_sha256"])
                   for rec in self.data.values())

    def issue(self, name, origin, key_value=None, permissions=None,
              confirm_required_for=None, purpose=None,
              allowed_roots=None, device=None):
        """Issue (or replace an active) bound key. A tombstoned name or a
        tombstoned key value can never be resurrected: raises ValueError."""
        if self.is_tombstoned(name):
            raise ValueError("key_tombstoned")
        key = key_value or secrets.token_hex(32)
        if self.is_value_tombstoned(key):
            raise ValueError("key_value_tombstoned")
        permissions = _strict_caps(permissions)
        allowed_roots = _strict_roots(allowed_roots)
        if confirm_required_for is not None:
            if not isinstance(confirm_required_for, list):
                raise ValueError("bad_confirm_required_for")
            confirm_required_for = [
                c for c in confirm_required_for
                if c in ("read", "write", "shell", "gui", "unsafe")]
        self.data[name] = {"key_sha256": hashlib.sha256(key.encode()).hexdigest(),
                           "origin": origin, "revoked": False,
                           "enabled": True,
                           "permissions": permissions,
                           "confirm_required_for": confirm_required_for,
                           "purpose": purpose,
                           "allowed_roots": allowed_roots,
                           "device": _clean_device(device)}
        self._save()
        return key

    def verify(self, name, presented, origin):
        return self.verify_record(name, presented, origin) is not None

    def verify_record(self, name, presented, origin):
        """Record dict on success (caps included), else None."""
        rec = self.data.get(name)
        if not rec or rec.get("revoked") or rec.get("enabled") is False:
            return None
        if rec.get("origin") != origin:
            return None  # config changed address: key does not follow
        if not isinstance(presented, str) or not rec.get("key_sha256"):
            return None
        digest = hashlib.sha256(presented.encode()).hexdigest()
        if not hmac.compare_digest(digest, rec["key_sha256"]):
            return None
        return dict(rec)

    def verify_value(self, presented, purpose):
        """(name, record) for a token presented without a name (Bearer
        auth on the connector entrance). Only records issued for this
        exact purpose match; origin is not checked because tunnel
        source addresses vary, the token itself is the credential."""
        if not presented or not isinstance(presented, str):
            return None
        digest = hashlib.sha256(presented.encode()).hexdigest()
        for name, rec in self.data.items():
            if rec.get("purpose") != purpose:
                continue
            if rec.get("revoked") or rec.get("enabled") is False:
                continue
            if rec.get("key_sha256") and hmac.compare_digest(
                    digest, rec["key_sha256"]):
                return name, dict(rec)
        return None

    def revoke(self, name):
        # Tombstone keeps the hash so the same value stays dead under any
        # name, not just this one.
        rec = self.data.get(name, {})
        self.data[name] = {"revoked": True, "enabled": False,
                           "key_sha256": rec.get("key_sha256"),
                           "origin": rec.get("origin"),
                           "permissions": rec.get("permissions"),
                           "confirm_required_for":
                               rec.get("confirm_required_for"),
                           "purpose": rec.get("purpose"),
                           "allowed_roots": rec.get("allowed_roots"),
                           "device": rec.get("device")}
        self._save()

    def update(self, name, enabled=None, permissions=None,
               confirm_required_for=None, allowed_roots="__keep__"):
        """Enable/disable or re-cap an active key (revoked stays dead)."""
        rec = self.data.get(name)
        if not rec or rec.get("revoked"):
            raise ValueError("key_not_active")
        if enabled is not None:
            if not isinstance(enabled, bool):
                raise ValueError("bad_enabled")
            rec["enabled"] = enabled
        if permissions is not None:
            rec["permissions"] = _strict_caps(permissions)
        if confirm_required_for is not None:
            rec["confirm_required_for"] = [
                c for c in confirm_required_for
                if c in ("read", "write", "shell", "gui", "unsafe")]
        if allowed_roots != "__keep__":
            rec["allowed_roots"] = _strict_roots(allowed_roots)
        self._save()
        return dict(rec)

    def rotate(self, name):
        """New key value, same name/origin/caps; old value dies now."""
        rec = self.data.get(name)
        if not rec or rec.get("revoked"):
            raise ValueError("key_not_active")
        # purpose must survive rotation: a connector token rotated
        # without it silently stops matching verify_value(purpose=...)
        # and the connector entrance dies. Enabled state too: rotating
        # a disabled key must not re-enable it.
        new_key = self.issue(name, rec.get("origin"),
                             permissions=rec.get("permissions"),
                             confirm_required_for=rec.get(
                                 "confirm_required_for"),
                             purpose=rec.get("purpose"),
                             allowed_roots=rec.get("allowed_roots"),
                             device=rec.get("device"))
        if rec.get("enabled") is False:
            self.data[name]["enabled"] = False
            self._save()
        return new_key

    def is_tombstoned(self, name):
        return self.data.get(name, {}).get("revoked") is True

# ---------- 13. Budget ledger ----------
class BudgetLedger:
    """Per-day and/or total spend cap for external APIs (0 = no cap).
    Unknown model priced at the most expensive known rate. In-flight
    reservations count against the cap."""
    def __init__(self, path, daily_cap=0.0, prices=None, clock=time.time,
                 total_cap=0.0, compact_bytes=1024 * 1024):
        self.path, self.daily_cap, self.clock = path, daily_cap, clock
        self.total_cap = total_cap
        self.prices = prices or {}  # model -> price per 1k tokens
        self._reserved = 0.0
        self.compact_bytes = compact_bytes

    @staticmethod
    def _valid_amount(v):
        return (isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v) and v >= 0)

    def price_of(self, model):
        valid = [v for v in self.prices.values() if self._valid_amount(v)]
        if model in self.prices and self._valid_amount(self.prices[model]):
            return self.prices[model]
        return max(valid) if valid else 0.0

    def _today(self):
        return time.strftime("%Y-%m-%d", time.localtime(self.clock()))

    def _entries(self):
        # Entries with non-numeric / NaN / negative cost are ignored: one
        # poisoned line must not turn every future spent_* into NaN (which
        # would silently disable the caps).
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(e, dict) and self._valid_amount(e.get("cost")):
                        yield e

    def spent_today(self):
        return sum(e.get("cost", 0.0) for e in self._entries()
                   if e.get("day") == self._today())

    def spent_total(self):
        return sum(e.get("cost", 0.0) for e in self._entries())

    def estimate(self, model, tokens):
        return self.price_of(model) * tokens / 1000.0

    def check_cost(self, cost):
        """Would spending `cost` more stay within caps? 0 cap = unlimited.
        NaN cost/cap fails closed (NaN comparisons are all False, which
        used to let any spend through)."""
        if not self._valid_amount(cost):
            return {"ok": False, "error": "bad_cost"}
        for cap in (self.daily_cap, self.total_cap):
            if isinstance(cap, float) and math.isnan(cap):
                return {"ok": False, "error": "budget_config_invalid"}
        if not self.daily_cap and not self.total_cap:
            return {"ok": True, "reason": "no_cap"}
        spent_day, spent_all = self.spent_today(), self.spent_total()
        base = {"spent_today": round(spent_day, 6),
                "spent_total": round(spent_all, 6),
                "daily_cap": self.daily_cap, "total_cap": self.total_cap}
        eps = 1e-9  # float dust: 1.3 + 0.1 must fit a 1.4 cap
        if self.daily_cap and spent_day + self._reserved + cost > self.daily_cap + eps:
            return {"ok": False, "error": "daily_budget_exceeded", **base}
        if self.total_cap and spent_all + self._reserved + cost > self.total_cap + eps:
            return {"ok": False, "error": "total_budget_exceeded", **base}
        return {"ok": True, "projected_today": round(spent_day + cost, 6),
                "projected_total": round(spent_all + cost, 6), **base}

    def check(self, model, tokens):
        return self.check_cost(self.estimate(model, tokens))

    def record_cost(self, cost, model="direct", tokens=0):
        if not self._valid_amount(cost):
            raise ValueError("bad_cost")
        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"day": self._today(), "model": model,
                                "tokens": tokens, "cost": cost}) + "\n")
        try:
            if os.path.getsize(self.path) > self.compact_bytes:
                self._compact()
        except OSError:
            pass
        return cost

    def _compact(self):
        """Aggregate history per day so the ledger (and every spent_* scan)
        stays bounded; totals and today's spend are preserved exactly."""
        by_day = {}
        for e in self._entries():
            day = e.get("day") if isinstance(e.get("day"), str) else "unknown"
            agg = by_day.setdefault(day, {"day": day, "model": "compacted",
                                          "tokens": 0, "cost": 0.0})
            agg["cost"] += e["cost"]
            if isinstance(e.get("tokens"), (int, float)) \
                    and not isinstance(e.get("tokens"), bool):
                agg["tokens"] += e["tokens"]
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for day in sorted(by_day):
                f.write(json.dumps(by_day[day]) + "\n")
        os.replace(tmp, self.path)

    def record(self, model, tokens):
        return self.record_cost(self.estimate(model, tokens), model, tokens)

# ---------- 27. Anti-replay signed requests ----------
class AntiReplay:
    """HMAC(timestamp + '.' + nonce + '.' + path) with the agent key.
    Expired timestamps and reused nonces are rejected."""
    def __init__(self, key, max_age_seconds=120, clock=time.time):
        self.key, self.max_age, self.clock = key, max_age_seconds, clock
        self._seen_nonces = {}
        self._lock = threading.Lock()

    def sign(self, path, timestamp=None, nonce=None):
        ts = str(int(timestamp if timestamp is not None else self.clock()))
        nonce = nonce or uuid.uuid4().hex
        sig = hmac.new(self.key.encode(), f"{ts}.{nonce}.{path}".encode(),
                       hashlib.sha256).hexdigest()
        return {"X-Timestamp": ts, "X-Nonce": nonce, "X-Signature": sig}

    def verify(self, path, headers):
        ts_raw = headers.get("X-Timestamp", "")
        nonce = headers.get("X-Nonce", "")
        sig = headers.get("X-Signature", "")
        if not nonce:
            return {"ok": False, "error": "bad_nonce"}
        try:
            ts = int(ts_raw)
        except ValueError:
            return {"ok": False, "error": "bad_timestamp"}
        if abs(self.clock() - ts) > self.max_age:
            return {"ok": False, "error": "request_expired"}
        expected = hmac.new(self.key.encode(),
                            f"{ts_raw}.{nonce}.{path}".encode(),
                            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return {"ok": False, "error": "bad_signature"}
        # prune + replay check, atomic: concurrent copies of one signed
        # request must not both pass the nonce check
        with self._lock:
            cutoff = self.clock() - self.max_age * 2
            self._seen_nonces = {n: t for n, t in self._seen_nonces.items()
                                 if t > cutoff}
            if nonce in self._seen_nonces:
                return {"ok": False, "error": "replayed_nonce"}
            self._seen_nonces[nonce] = self.clock()
        return {"ok": True}
