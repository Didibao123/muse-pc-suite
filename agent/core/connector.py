"""Official-connector entrance: Streamable HTTP MCP, user-chosen exposure.

Modes (user picks in the control center, default off):
  off    /mcp answers 404; nothing new is exposed.
  lan    user exposes via Tailscale Serve (Tailnet only, HTTPS with a
         publicly trusted cert on the MagicDNS name).
  public user exposes via Tailscale Funnel or their own tunnel
         (publicly reachable; token auth + rate limit + per-action
         confirmation carry the risk; enabling needs a second confirm).

Exposure shape (audit P0-6): /mcp also listens on its OWN loopback
port (connector.port, default main port + 1) whose handler serves
nothing but /mcp. Forward ONLY that port, mounted at /mcp:
  tailscale serve  --bg --set-path=/mcp http://127.0.0.1:<mcp_port>/mcp
  tailscale funnel --bg --set-path=/mcp http://127.0.0.1:<mcp_port>/mcp
Never forward the main agent port: that would put /admin/*,
/pairing/*, /approval and /exec on the same public surface.
Rate limiting is per-token + global, never per-source-IP: behind a
tunnel every source collapses to 127.0.0.1, so IP lockout would let
an attacker's bad tokens lock out the legitimate connector.

The agent itself never opens a tunnel and never changes its bind host:
exposure is the user's explicit act outside this process. Auth is a
dedicated bound token (purpose="connector", hash-only on disk); the
main key is never accepted here, so a leaked connector token cannot
reach /admin/* or approve its own queued actions.
"""
import secrets
import threading
import time

MODES = ("off", "lan", "public")
PROTOCOL_VERSION = "2025-03-26"
SESSION_TTL = 3600


def normalize_mode(value):
    return value if value in MODES else "off"


def connector_message(address, mode):
    """Copy-paste instruction for Muse. Contains no token: the token
    goes through Muse's secure credential card, never chat plaintext."""
    mode_text = {"lan": "内网模式（Tailscale Serve，仅我的 Tailnet 内可达）",
                 "public": "公网模式（Funnel/自有隧道，公网可达、靠令牌鉴权）",
                 "off": "尚未开启"}.get(mode, mode)
    return (f"请把我的电脑注册为 Muse 官方自定义连接器：MCP 地址 {address}，"
            f"当前连接模式：{mode_text}。令牌我会通过安全录入卡片填写，"
            "不要让我把令牌发到聊天里。注册后先只读自检（pc_health / "
            "pc_read_file），写、命令、界面操作等动作会逐次等我本机确认，"
            "pending_confirmation 表示还没执行。")


GUIDANCE = {
    "off": "连接器入口关闭，/mcp 不响应。配对码流程不受影响。",
    "lan": ("内网模式：只暴露 /mcp 独立端口。在电脑上运行 "
            "tailscale serve --bg --set-path=/mcp "
            "http://127.0.0.1:{mcp_port}/mcp，把 MagicDNS 的 HTTPS "
            "地址加 /mcp 告诉 Muse。不要转发代理主端口（那会把 "
            "/admin、/pairing、/exec 一起暴露）。入口只在你的 "
            "Tailnet 内，公网扫不到。"),
    "public": ("公网模式：只暴露 /mcp 独立端口。在电脑上运行 "
               "tailscale funnel --bg --set-path=/mcp "
               "http://127.0.0.1:{mcp_port}/mcp（或用自有域名隧道"
               "只转发该端口的 /mcp），把 HTTPS 地址加 /mcp 告诉 "
               "Muse。不要转发代理主端口。入口公网可达，靠令牌"
               "鉴权、限流与逐次确认兜底；令牌泄露请立即在权限页"
               "撤销。用 tailscale funnel status 核对只挂了 /mcp。"),
}


def guidance(mode, mcp_port):
    return GUIDANCE[normalize_mode(mode)].format(mcp_port=mcp_port)


class RateLimiter:
    """Per-token + global sliding windows; auth-failure brake keyed
    by the PRESENTED token hash, never by source IP.

    Behind Serve/Funnel every request arrives from 127.0.0.1, so the
    old per-origin lockout let an attacker's bad tokens lock out the
    legitimate connector (audit P0-6). Now: a valid token is limited
    by its own bucket + a global bucket; invalid tokens burn a
    per-presented-hash bucket and a global unauthenticated bucket,
    and can never lock a valid token out.
    """

    def __init__(self, per_minute=120, fail_limit=10, lock_seconds=300,
                 global_per_minute=None):
        self.per_minute = max(1, int(per_minute))
        self.global_per_minute = max(
            self.per_minute,
            int(global_per_minute) if global_per_minute
            else self.per_minute * 4)
        self.fail_limit = max(1, int(fail_limit))
        self.lock_seconds = max(1, int(lock_seconds))
        self._hits = {}          # token name -> [ts]
        self._global_hits = []
        self._fails = {}         # presented-token hash -> [ts]
        self._global_fails = []
        self._locked_until = {}  # presented-token hash -> ts
        self._lock = threading.Lock()

    @staticmethod
    def _prune_list(hits, now, window=60):
        return [t for t in hits if now - t < window]

    def allow_token(self, token_name, now=None):
        """Authenticated request: per-token AND global bucket."""
        now = time.time() if now is None else now
        with self._lock:
            hits = self._prune_list(self._hits.get(token_name, []), now)
            self._global_hits = self._prune_list(self._global_hits, now)
            if len(hits) >= self.per_minute or \
                    len(self._global_hits) >= self.global_per_minute:
                self._hits[token_name] = hits
                return False
            hits.append(now)
            self._hits[token_name] = hits
            self._global_hits.append(now)
            return True

    def auth_failure_limited(self, presented_hash, now=None):
        """True if this presented (invalid) token hash is locked or
        the global unauthenticated flood cap is hit. Only ever
        consulted for INVALID tokens, so it cannot连坐 a valid one."""
        now = time.time() if now is None else now
        with self._lock:
            if now < self._locked_until.get(presented_hash, 0):
                return True
            self._global_fails = self._prune_list(self._global_fails, now)
            return len(self._global_fails) >= self.fail_limit * 10

    def record_failure(self, presented_hash, now=None):
        """Record an invalid-token attempt. Returns True if this
        presented hash just got locked."""
        now = time.time() if now is None else now
        with self._lock:
            fails = self._prune_list(
                self._fails.get(presented_hash, []), now)
            fails.append(now)
            self._global_fails = self._prune_list(self._global_fails, now)
            self._global_fails.append(now)
            if len(fails) >= self.fail_limit:
                self._locked_until[presented_hash] = \
                    now + self.lock_seconds
                self._fails[presented_hash] = []
                return True
            self._fails[presented_hash] = fails
            return False

    def record_success(self, token_name):
        # Success does not clear other hashes' failures (that would
        # let interleaved valid requests launder a brute-force), and
        # needs no clearing for itself: valid tokens never consult
        # the failure buckets.
        return None

    def locked(self, presented_hash, now=None):
        now = time.time() if now is None else now
        with self._lock:
            return now < self._locked_until.get(presented_hash, 0)

    # Legacy generic-bucket API (kept for old callers/tests): the key
    # is an opaque bucket name, NOT a source IP in agent use.
    def allow(self, key, now=None):
        return self.allow_token(key, now=now)


class Sessions:
    """Mcp-Session-Id registry. Stateless tools, but the Streamable
    HTTP transport expects a session id from initialize; unknown or
    expired ids are refused so a stolen id has a bounded lifetime."""

    def __init__(self, ttl=SESSION_TTL):
        self.ttl = ttl
        self._sessions = {}
        self._lock = threading.Lock()

    def create(self, token_name, now=None):
        now = time.time() if now is None else now
        sid = secrets.token_hex(16)
        with self._lock:
            self._prune(now)
            self._sessions[sid] = {"name": token_name, "created": now}
        return sid

    def _prune(self, now):
        for sid in [s for s, v in self._sessions.items()
                    if now - v["created"] > self.ttl]:
            del self._sessions[sid]

    def valid(self, sid, token_name, now=None):
        if not sid or not isinstance(sid, str):
            return False
        now = time.time() if now is None else now
        with self._lock:
            self._prune(now)
            rec = self._sessions.get(sid)
            return bool(rec and rec["name"] == token_name)

    def drop(self, sid):
        with self._lock:
            self._sessions.pop(sid, None)

    def clear(self):
        with self._lock:
            self._sessions.clear()
