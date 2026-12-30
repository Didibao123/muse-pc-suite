#!/usr/bin/env python3
"""20. On-machine acceptance checklist. Usage:
  python3 acceptance.py [agent_url] [key]
HTTP checks run anywhere; Windows-only checks report
pending_real_machine off-Windows (never fake a pass)."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core.ops import default_acceptance

if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else None
    key = sys.argv[2] if len(sys.argv) > 2 else None
    result = default_acceptance(url, key).run()
    for name, r in result["checks"].items():
        print(f"{r['status']:22s} {name}: {r['detail']}")
    print(json.dumps(result["summary"], ensure_ascii=False))
    sys.exit(0 if result["ok"] else 1)
