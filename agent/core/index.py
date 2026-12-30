"""Lightweight filename index over allowlisted roots (item 44).

sqlite3 (stdlib), incremental: refresh walks roots, upserts changed
(name/path/mtime/size), prunes vanished paths. Search is a
case-insensitive substring match on the file name, newest first.
No external dependency (no Everything), no content indexing.

Performance (2026-12-30, 6000 files): refresh uses os.scandir
(DirEntry.stat reuses directory data on Windows) and checks
protected subtrees per directory only — files under a pruned
directory are never visited, so no per-file realpath. Search
pushes LIMIT into SQL and, when a roots filter applies, streams
rows in batches and stops once `limit` visible hits are collected
instead of materializing + realpath-ing every match."""
import os, sqlite3, threading, time

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".muse-sandbox-tmp"}
# Secret-bearing basenames are never indexed/returned, wherever they
# sit (a backup dir under a whitelist root used to leak the old
# master key's existence and path — audit P0-2).
SECRET_BASENAMES = {"agent-key.txt", ".agent-key-cache",
                    ".agent-pin-cache", "agent-bound-keys.json",
                    "agent-pairing.json", "agent-audit.jsonl",
                    "agent-index.db", "bridge-key.txt",
                    "config.json.last-good", "agent-tasks.json",
                    "agent-device.json"}
SECRET_SUFFIXES = (".key", ".pem")
MAX_ENTRIES = 200_000


class FileIndex:
    def __init__(self, db_path):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS files ("
            "path TEXT PRIMARY KEY, name TEXT, name_lower TEXT,"
            " mtime REAL, size INTEGER)")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_name_lower"
            " ON files(name_lower)")
        # ORDER BY mtime DESC + LIMIT can then walk in order and
        # stop early instead of sorting every LIKE match.
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_mtime"
            " ON files(mtime DESC)")
        self._db.commit()
        self.last_refresh = None

    def refresh(self, roots, protected_dirs=()):
        """Incremental refresh; returns {indexed, removed, seconds}.
        Protected subtrees (agent install/data dirs) and secret
        basenames are never indexed, even under a wide root."""
        t0 = time.time()
        seen = {}
        windows = os.name == "nt"
        protected = []
        for d in protected_dirs:
            if isinstance(d, str) and d:
                real = os.path.realpath(d)
                protected.append(real.casefold() if windows else real)

        def _in_protected(real):
            a = real.casefold() if windows else real
            return any(a == b or a.startswith(b.rstrip(os.sep) + os.sep)
                       for b in protected)

        def _scan(dirpath):
            # Directory-level protection only: a protected subtree
            # is pruned here, so its files are never visited (the
            # old code realpath'd every file to re-derive this).
            if protected and _in_protected(os.path.realpath(dirpath)):
                return
            try:
                with os.scandir(dirpath) as it:
                    entries = list(it)
            except OSError:
                return
            for entry in entries:
                if len(seen) >= MAX_ENTRIES:
                    return
                name = entry.name
                try:
                    # Symlinked dirs are not descended (os.walk
                    # followlinks=False semantics preserved).
                    if entry.is_dir(follow_symlinks=False):
                        if name not in SKIP_DIRS:
                            _scan(entry.path)
                        continue
                    if entry.is_symlink() and entry.is_dir():
                        continue  # symlink to a dir: never indexed
                except OSError:
                    continue
                if name in SECRET_BASENAMES \
                        or name.lower().endswith(SECRET_SUFFIXES):
                    continue
                try:
                    st = entry.stat()  # follows symlinks, like os.stat
                except OSError:
                    continue
                seen[entry.path] = (name, name.lower(), st.st_mtime,
                                    st.st_size)

        for root in roots:
            if root and os.path.isdir(root):
                _scan(root)
        with self._lock:
            existing = {r[0]: (r[1], r[2]) for r in self._db.execute(
                "SELECT path, mtime, size FROM files")}
            upserts = [(p, *v) for p, v in seen.items()
                       if existing.get(p) != (v[2], v[3])]
            removed = [p for p in existing if p not in seen]
            self._db.executemany(
                "INSERT OR REPLACE INTO files VALUES (?,?,?,?,?)",
                upserts)
            self._db.executemany("DELETE FROM files WHERE path=?",
                                 [(p,) for p in removed])
            self._db.commit()
            count = self._db.execute(
                "SELECT COUNT(*) FROM files").fetchone()[0]
        self.last_refresh = time.time()
        return {"indexed": count, "updated": len(upserts),
                "removed": len(removed),
                "seconds": round(time.time() - t0, 3)}

    def search(self, query, limit=50, roots=None, protected=()):
        """Substring search. When roots is given, results are re-checked
        against the CURRENT whitelist (the index may hold paths from a
        wider, older whitelist) and protected files (agent key material)
        are never returned, even if a root contains them."""
        q = str(query or "").strip().lower()
        if not q:
            return []
        limit = max(1, min(200, int(limit)))
        like = "%" + q.replace("%", "\\%").replace("_", "\\_") + "%"
        if roots is None:
            with self._lock:
                rows = self._db.execute(
                    "SELECT path, name, mtime, size FROM files"
                    " WHERE name_lower LIKE ? ESCAPE '\\'"
                    " ORDER BY mtime DESC LIMIT ?",
                    (like, limit)).fetchall()
            return [{"path": p, "name": n, "mtime": m, "size": s}
                    for p, n, m, s in rows]
        root_reals = [os.path.realpath(r) for r in roots
                      if isinstance(r, str) and r]
        protected_reals = {os.path.realpath(x) for x in protected
                           if isinstance(x, str) and x}
        windows = os.name == "nt"

        def _norm(path):
            return path.casefold() if windows else path

        root_prefixes = [_norm(r).rstrip(os.sep) + os.sep
                         for r in root_reals]
        root_norms = [_norm(r) for r in root_reals]
        protected_prefixes = [_norm(x).rstrip(os.sep) + os.sep
                              for x in protected_reals]
        protected_norms = {_norm(x) for x in protected_reals}

        def _visible(path):
            real = os.path.realpath(path)
            if os.path.basename(real) in SECRET_BASENAMES or \
                    real.lower().endswith(SECRET_SUFFIXES):
                return False
            norm = _norm(real)
            # protected entries may be files or whole dirs
            if norm in protected_norms or any(
                    norm.startswith(p) for p in protected_prefixes):
                return False
            return norm in root_norms or any(
                norm.startswith(p) for p in root_prefixes)

        # Stream matches newest-first and stop as soon as `limit`
        # visible hits are collected: a common substring over a
        # large index no longer materializes/realpaths every match.
        out = []
        with self._lock:
            cur = self._db.execute(
                "SELECT path, name, mtime, size FROM files"
                " WHERE name_lower LIKE ? ESCAPE '\\'"
                " ORDER BY mtime DESC", (like,))
            while len(out) < limit:
                batch = cur.fetchmany(256)
                if not batch:
                    break
                for p, n, m, s in batch:
                    if _visible(p):
                        out.append({"path": p, "name": n,
                                    "mtime": m, "size": s})
                        if len(out) >= limit:
                            break
        return out

    def count(self):
        with self._lock:
            return self._db.execute(
                "SELECT COUNT(*) FROM files").fetchone()[0]
