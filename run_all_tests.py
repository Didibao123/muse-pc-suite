#!/usr/bin/env python3
"""Unified test runner: every test_*.py in agent + center, one command.

    python run_all_tests.py            # discover + run all
    python run_all_tests.py --list     # list discovered files only
    python run_all_tests.py pairing    # substring filter
    python run_all_tests.py --require-all   # CI: missing PySide6 = failure

Layouts auto-detected: staging/repo root (agent/ + center/), agent dir
(tests beside this file + ../muse-pc-center, ../center or the deployed
../pc-center), or explicit
--agent-dir/--center-dir. Each file runs as its own subprocess with
QT_QPA_PLATFORM=offscreen; center tests are SKIPPED (not silently
passed) when PySide6 is unavailable, unless --require-all. Exit code
is nonzero if any run file fails or times out.
"""
import argparse, os, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))


def discover(agent_dir=None, center_dir=None, here=None):
    here = HERE if here is None else here
    candidates = []
    if agent_dir:
        candidates.append(("agent", agent_dir))
    elif os.path.isdir(os.path.join(here, "agent")):
        candidates.append(("agent", os.path.join(here, "agent")))
    else:
        candidates.append(("agent", here))
    if center_dir is False:
        pass
    elif center_dir:
        candidates.append(("center", center_dir))
    else:
        for rel in ("center", os.path.join("..", "center"),
                    os.path.join("..", "muse-pc-center"),
                    os.path.join("..", "pc-center")):
            p = os.path.normpath(os.path.join(here, rel))
            if os.path.isdir(p):
                candidates.append(("center", p))
                break
    found = []
    for label, d in candidates:
        # Absolute paths: tests run with cwd=their own dir, so a relative
        # --agent-dir would resolve as agent/agent/test_*.py (CI failure).
        d = os.path.abspath(d)
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if name.startswith("test_") and name.endswith(".py"):
                found.append((label, os.path.join(d, name)))
    return found


def has_pyside6():
    import importlib.util
    return importlib.util.find_spec("PySide6") is not None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("filter", nargs="?", default="")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--require-all", action="store_true")
    ap.add_argument("--agent-dir")
    ap.add_argument("--center-dir")
    ap.add_argument("--no-center", action="store_true")
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args(argv)

    tests = [t for t in discover(args.agent_dir,
                                 False if args.no_center else args.center_dir)
             if args.filter in os.path.basename(t[1])]
    if args.list:
        for label, path in tests:
            print(f"{label}/{os.path.basename(path)}")
        print(f"{len(tests)} test files")
        return 0
    pyside = has_pyside6()
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
               MUSE_PC_SUITE_LANG="zh")  # CI locale is English/cp1252; tests assert zh text
    passed, failed, skipped = [], [], []
    for label, path in tests:
        name = f"{label}/{os.path.basename(path)}"
        if label == "center" and not pyside:
            if args.require_all:
                failed.append((name, "PySide6 missing (--require-all)"))
                print(f"FAIL {name}: PySide6 missing")
            else:
                skipped.append(name)
                print(f"SKIP {name}: PySide6 not installed")
            continue
        t0 = time.time()
        # Isolate each test file's audit chain from the live agent's
        # (and from other test files): concurrent appends to one
        # hash-chained file break it. Fresh file per test file.
        audit = os.path.join(
            tempfile.gettempdir(),
            f"muse-test-audit-{label}-{os.path.basename(path)}.jsonl")
        try:
            os.remove(audit)
        except OSError:
            pass
        file_env = dict(env, MUSE_AGENT_AUDIT_FILE=audit)
        if os.environ.get("RUNNER_OS") == "Windows":
            print(f"::notice title=RUN::{name}", flush=True)
        try:
            r = subprocess.run([sys.executable, path],
                               cwd=os.path.dirname(path), env=file_env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=args.timeout)
            ok = r.returncode == 0
            tail = (r.stdout + r.stderr).strip().splitlines()[-60:]
        except subprocess.TimeoutExpired:
            ok, tail = False, [f"timeout after {args.timeout}s"]
        dt = time.time() - t0
        if ok:
            passed.append(name)
            print(f"PASS {name} ({dt:.1f}s)")
        else:
            failed.append((name, "\n".join(tail)))
            print(f"FAIL {name} ({dt:.1f}s)")
            for line in tail:
                print("    " + line)
            if os.environ.get("GITHUB_ACTIONS"):
                msg = "%0A".join(tail).replace("%", "%25")[:3000]
                print(f"::error title=FAIL {name}::{msg}")
    if failed and os.environ.get("GITHUB_ACTIONS"):
        print("::error title=FAILED FILES::" +
              ", ".join(n for n, _ in failed))
    print(f"\n{len(passed)} passed, {len(failed)} failed, "
          f"{len(skipped)} skipped, {len(tests)} total")
    if skipped:
        print("skipped (install PySide6 to run): " + ", ".join(skipped))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
