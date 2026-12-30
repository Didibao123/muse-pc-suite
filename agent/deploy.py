#!/usr/bin/env python3
"""Deploy/rollback CLI. Usage:
  python3 deploy.py deploy <source_dir> <target_dir> <version>
  python3 deploy.py rollback <target_dir>
  python3 deploy.py version <target_dir>
Deploy copies the full source tree recursively (core/ included), backs
up the old target with a timestamp (secrets/runtime state excluded from
the backup), preserves live config/key, stamps VERSION, and removes
stale code files. Rollback stages the newest backup beside the target
and swaps by rename -- the live directory is kept as
<target>.pre-rollback-<stamp>, never deleted before the restore copy
succeeds."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core.ops import Deployer

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "deploy" and len(sys.argv) == 5:
            result = Deployer(sys.argv[3]).deploy(sys.argv[2], sys.argv[4])
        elif cmd == "rollback" and len(sys.argv) == 3:
            result = Deployer(sys.argv[2]).rollback()
        elif cmd == "version" and len(sys.argv) == 3:
            print(Deployer(sys.argv[2]).current_version())
            raise SystemExit(0)
        else:
            print(__doc__)
            raise SystemExit(2)
    except SystemExit:
        raise
    except Exception as e:  # report, don't traceback-dump on the user
        result = {"ok": False, "error": f"{e.__class__.__name__}:{e}"}
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result.get("ok") else 1)
