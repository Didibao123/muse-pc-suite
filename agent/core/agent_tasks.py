"""Agent dispatch inbox, Beta minimum (2026-12-30).

A controlled claim box: a credential with the write tier creates a
task, a worker claims it (admin key, or loopback + one-time claim
code issued at creation), submits a result with the claim secret
issued at claim time, and the human admin confirms or rejects.
State machine, no other transitions:

    pending_claim -> claimed -> pending_user_confirm
                  -> confirmed | rejected   (terminal)

Beta boundary: no DAG/dependencies, no worktree isolation, no
remote orchestration, no scheduling/retry. One task, one claim,
one result, one human decision. Persistence is a single JSON file
(agent-tasks.json, atomic replace, 0600) holding title/detail/
summary content — treat it as secret-bearing state: never indexed,
never in backups, audit records event types/counts only.
Claim code and claim secret are stored as SHA256 hashes only and
shown exactly once (at creation / at claim)."""
import hashlib, hmac, json, os, secrets, threading, time, uuid

STATUSES = ("pending_claim", "claimed", "pending_user_confirm",
            "confirmed", "rejected")
MAX_TITLE = 200
MAX_DETAIL = 20_000
MAX_SUMMARY = 20_000
MAX_AGENT_NAME = 64
MAX_OPEN_TASKS = 200
MAX_CLAIM_CODE_ATTEMPTS = 10


class TaskError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _clean_text(value, limit, code, allow_empty=False):
    if not isinstance(value, str):
        raise TaskError(code)
    value = value.strip()
    if (not value and not allow_empty) or len(value) > limit:
        raise TaskError(code)
    return value


class AgentTaskStore:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        self._lock = threading.Lock()
        self.corrupt = False
        self._tasks = self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            tasks = raw["tasks"]
            if not isinstance(tasks, list) or any(
                    not isinstance(t, dict)
                    or t.get("status") not in STATUSES
                    or not isinstance(t.get("id"), str)
                    for t in tasks):
                raise ValueError("bad task store")
            return tasks
        except Exception:
            # Fail closed: never silently drop queued tasks by
            # starting empty over a corrupt file.
            self.corrupt = True
            return []

    def _save_locked(self):
        tmp = self.path + ".tmp"
        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"tasks": self._tasks}, f, ensure_ascii=False)
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _check(self):
        if self.corrupt:
            raise TaskError("task_store_corrupt")

    def _find_locked(self, task_id):
        for task in self._tasks:
            if task["id"] == task_id:
                return task
        raise TaskError("task_not_found")

    @staticmethod
    def public(task):
        """Wire view: content included (the UI/worker need it),
        credential hashes never."""
        return {k: task.get(k) for k in (
            "id", "title", "detail", "status", "creator",
            "created_at", "claimed_by", "claimed_at", "summary",
            "result_at", "decided_at")}

    def create(self, title, detail, creator):
        """creator: {"kind": "main"|"bound", "name": str} — the
        credential identity, recorded for the no-self-approval
        check. Returns (public_task, claim_code shown once)."""
        title = _clean_text(title, MAX_TITLE, "bad_title")
        detail = _clean_text(detail if detail is not None else "",
                             MAX_DETAIL, "bad_detail",
                             allow_empty=True)
        with self._lock:
            self._check()
            open_count = sum(1 for t in self._tasks
                             if t["status"] not in ("confirmed",
                                                    "rejected"))
            if open_count >= MAX_OPEN_TASKS:
                raise TaskError("task_queue_full")
            claim_code = secrets.token_hex(16)
            task = {
                "id": uuid.uuid4().hex,
                "title": title, "detail": detail,
                "status": "pending_claim",
                "creator": {"kind": str((creator or {}).get("kind")
                                        or "none"),
                            "name": str((creator or {}).get("name")
                                        or "none")},
                "created_at": self.clock(),
                "claimed_by": None, "claimed_at": None,
                "summary": None, "result_at": None,
                "decided_at": None,
                "claim_code_sha256": _hash(claim_code),
                "claim_code_attempts": 0,
                "claim_secret_sha256": None,
            }
            self._tasks.append(task)
            self._save_locked()
            return self.public(task), claim_code

    def list(self):
        with self._lock:
            self._check()
            return [self.public(t) for t in self._tasks]

    def get(self, task_id):
        with self._lock:
            self._check()
            return self.public(self._find_locked(task_id))

    def claim(self, task_id, agent_name, claim_code=None,
              admin=False):
        """pending_claim -> claimed. Authorized by the admin key
        (admin=True, checked by the caller) or by the one-time
        claim code (caller additionally restricts that path to
        loopback). Returns (public_task, claim_secret shown once).
        Failed code attempts are capped; past the cap the code is
        dead and only the admin path can claim."""
        agent_name = _clean_text(agent_name, MAX_AGENT_NAME,
                                 "bad_agent_name")
        with self._lock:
            self._check()
            task = self._find_locked(task_id)
            if task["status"] != "pending_claim":
                raise TaskError("invalid_transition")
            if not admin:
                expected = task.get("claim_code_sha256")
                ok = bool(expected) and isinstance(claim_code, str) \
                    and task.get("claim_code_attempts", 0) \
                        < MAX_CLAIM_CODE_ATTEMPTS \
                    and hmac.compare_digest(_hash(claim_code),
                                            expected)
                if not ok:
                    task["claim_code_attempts"] = \
                        task.get("claim_code_attempts", 0) + 1
                    self._save_locked()
                    raise TaskError("bad_claim_code")
            claim_secret = secrets.token_hex(24)
            task.update(status="claimed", claimed_by=agent_name,
                        claimed_at=self.clock(),
                        claim_secret_sha256=_hash(claim_secret),
                        claim_code_sha256=None)
            self._save_locked()
            return self.public(task), claim_secret

    def result(self, task_id, claim_secret, summary):
        """claimed -> pending_user_confirm, claim secret required."""
        summary = _clean_text(summary, MAX_SUMMARY, "bad_summary")
        with self._lock:
            self._check()
            task = self._find_locked(task_id)
            if task["status"] != "claimed":
                raise TaskError("invalid_transition")
            expected = task.get("claim_secret_sha256")
            if not expected or not isinstance(claim_secret, str) \
                    or not hmac.compare_digest(_hash(claim_secret),
                                               expected):
                raise TaskError("bad_claim_secret")
            task.update(status="pending_user_confirm",
                        summary=summary, result_at=self.clock())
            self._save_locked()
            return self.public(task)

    def decide(self, task_id, approve):
        """pending_user_confirm -> confirmed|rejected. The caller
        enforces admin-only + no-self-approval before calling."""
        if not isinstance(approve, bool):
            raise TaskError("bad_approve")
        with self._lock:
            self._check()
            task = self._find_locked(task_id)
            if task["status"] != "pending_user_confirm":
                raise TaskError("invalid_transition")
            task.update(status="confirmed" if approve else "rejected",
                        decided_at=self.clock())
            self._save_locked()
            return self.public(task)
