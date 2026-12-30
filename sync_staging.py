#!/usr/bin/env python3
"""Sync the GitHub staging tree from the working copies (anti-drift).

Three copies exist: muse-agent-pc/ (agent source of truth),
muse-pc-center/ (center source of truth) and muse-pc-suite-github/
(staging: agent/ + center/ + repo docs). Hand-copying drifted before;
this script is the one way to sync:

    python sync_staging.py            # --check: report drift, exit 1 if any
    python sync_staging.py --apply    # copy source -> staging
    python sync_staging.py --apply --prune   # also delete staging-only
                                      # files under agent/ and center/

Repo-level staging files (README*, SKILL.md, docs/, .github/, LICENSE)
are staging-owned and never touched. Runtime state, secrets, caches
and source-only files (see EXCLUDES) never cross into staging.
Paths default to the sibling layout; override with
--agent-src/--center-src/--staging.
"""
import argparse, filecmp, os, re, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))

EXCLUDE_DIRS = {"__pycache__", ".git", ".venv-test", "workspace",
                "build", "dist", "screenshots-audit-ux"}
# audit/QA screenshot dumps are never release files
EXCLUDE_DIR_PREFIXES = ("screenshots",)
EXCLUDE_FILES = {
    # runtime state / secrets -- must never enter the staging repo
    "config.json", "agent-key.txt", "agent-pairing.json",
    "agent-bound-keys.json", "agent-audit.jsonl", "agent-actions.log",
    "agent-tasks.json",
    "agent-index.db", ".agent-key-cache", ".agent-pin-cache",
    "launcher.lock", "watchdog-alert.log", "alert-webhook.txt",
    "ocr-tmp.png", "projects.json", "VERSION",
    # source-only: staging has its own README/docs; agent2 is deprecated
    "README.md", "docs-build.md", "docs-mcp.md", "agent2.py",
    "sync_staging.py",  # lives at staging root instead (see below)
}
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".log", ".db")
# Staging-owned files inside agent//center/: the source copy is the
# author's operational version with machine-specific defaults, the
# staging copy is the env-configured release version. Never overwrite.
STAGING_OWNED = {("agent", "client.py")}
# Leak gate: refuse to copy a file carrying a real CGNAT/Tailscale IP
# (100.64.0.x test fixtures exempt) or the author's home path.
LEAK_PATTERNS = [
    re.compile(r"\b100\.(?!64\.0\.)(6[4-9]|[7-9]\d|1[01]\d|12[0-7])"
               r"\.\d+\.\d+\b"),
    re.compile(r"/home/(?!u[/\s\"'])[\w.-]+")]


def tree_files(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS
                       and not d.startswith(EXCLUDE_DIR_PREFIXES)]
        for name in filenames:
            if name in EXCLUDE_FILES or name.endswith(EXCLUDE_SUFFIXES) \
                    or ":" in name:  # stray Windows-path files on POSIX
                continue
            full = os.path.join(dirpath, name)
            out[os.path.relpath(full, root)] = full
    return out


def plan(pairs):
    """pairs: [(src_dir, dst_dir)] -> (changed, missing, extra) rel paths
    prefixed with the dst label for reporting."""
    changed, missing, extra = [], [], []
    for label, src, dst in pairs:
        src_files, dst_files = tree_files(src), tree_files(dst)
        for rel in [r for (lab, r) in STAGING_OWNED if lab == label]:
            src_files.pop(rel, None)
            dst_files.pop(rel, None)
        for rel, full in sorted(src_files.items()):
            target = os.path.join(dst, rel)
            if rel not in dst_files:
                missing.append((label, rel, full, target))
            elif not filecmp.cmp(full, target, shallow=False):
                changed.append((label, rel, full, target))
        for rel in sorted(dst_files):
            if rel not in src_files:
                extra.append((label, rel, dst_files[rel],
                              os.path.join(dst, rel)))
    return changed, missing, extra


def default_pairs(agent_src=None, center_src=None, staging=None, here=None):
    here = HERE if here is None else here
    if agent_src is None and os.path.exists(os.path.join(here, "agent",
                                                         "agent.py")) \
            and not os.path.exists(os.path.join(here, "agent.py")):
        # running the staging-root copy: sources live elsewhere
        return [], here
    agent_src = agent_src or here
    if center_src is None:
        for rel in (os.path.join("..", "muse-pc-center"),
                    os.path.join("..", "center"),
                    os.path.join("..", "pc-center")):
            p = os.path.normpath(os.path.join(here, rel))
            if os.path.isdir(p):
                center_src = p
                break
    if staging is None:
        for rel in (os.path.join("..", "muse-pc-suite-github"), ".."):
            p = os.path.normpath(os.path.join(here, rel))
            if os.path.isdir(os.path.join(p, "agent")) and \
                    os.path.isdir(os.path.join(p, "center")):
                staging = p
                break
    pairs = [("agent", agent_src, os.path.join(staging, "agent"))]
    if center_src:
        pairs.append(("center", center_src, os.path.join(staging, "center")))
    return pairs, staging


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--prune", action="store_true")
    ap.add_argument("--agent-src")
    ap.add_argument("--center-src")
    ap.add_argument("--staging")
    args = ap.parse_args(argv)
    pairs, staging = default_pairs(args.agent_src, args.center_src,
                                   args.staging)
    if not pairs:
        print("这是暂存根目录的副本：请从源目录运行，或传 "
              "--agent-src/--center-src/--staging")
        return 2
    if not staging or not os.path.isdir(staging):
        print("staging dir not found; pass --staging")
        return 2
    # build_windows.ps1 is canonical in agent source, mirrored to the
    # staging root and staging/agent; sync_staging.py + run_all_tests.py
    # also live at the staging root for repo users/CI.
    changed, missing, extra = plan(pairs)
    root_mirrors = []
    for name in ("build_windows.ps1", "sync_staging.py",
                 "run_all_tests.py"):
        src = os.path.join(pairs[0][1], name)
        dst = os.path.join(staging, name)
        if os.path.exists(src) and (not os.path.exists(dst)
                                    or not filecmp.cmp(src, dst,
                                                       shallow=False)):
            root_mirrors.append((name, src, dst))
    drift = len(changed) + len(missing) + len(extra) + len(root_mirrors)
    for kind, items in (("changed", changed), ("missing-in-staging", missing),
                        ("staging-only", extra)):
        for label, rel, _s, _d in items:
            print(f"{kind}: {label}/{rel}")
    for name, _s, _d in root_mirrors:
        print(f"changed: (root)/{name}")
    leaks = []
    for label, rel, full, _t in changed + missing:
        try:
            text = open(full, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        if any(p.search(text) for p in LEAK_PATTERNS):
            leaks.append(f"{label}/{rel}")
    for rel in leaks:
        print(f"LEAK-BLOCKED: {rel} (personal IP/path; sanitize "
              f"source or mark staging-owned)")
    if leaks:
        return 3
    if not args.apply:
        print(f"{drift} drift item(s); run with --apply to sync"
              if drift else "staging in sync")
        return 1 if drift else 0
    for _label, _rel, src, dst in changed + missing:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    for _name, src, dst in root_mirrors:
        shutil.copy2(src, dst)
    pruned = 0
    if args.prune:
        for _label, _rel, _s, dst in extra:
            os.remove(dst)
            pruned += 1
    print(f"synced {len(changed) + len(missing) + len(root_mirrors)} file(s)"
          + (f", pruned {pruned}" if args.prune else
             f"; {len(extra)} staging-only file(s) kept (use --prune)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
