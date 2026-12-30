"""Audit hash-chain tests: normal chain, tamper/delete detection,
legacy-prefix migration, anchor after cleanup/rotation, tail read.
Run: python3 test_audit_chain.py"""
import json, os, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from core.safety import PrivacyLog


class TestAuditChain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="audit-chain-")
        self.path = os.path.join(self.tmp, "audit.jsonl")

    def _lines(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read().splitlines()

    def _write(self, lines):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

    def test_normal_chain_and_no_content(self):
        log = PrivacyLog(self.path)
        self.assertEqual(log.chain_status["status"], "ok")
        for i in range(5):
            log.record("read", {"count": i, "content": "SECRET"})
        raw = open(self.path, encoding="utf-8").read()
        self.assertNotIn("SECRET", raw)
        entries = [json.loads(x) for x in raw.splitlines()]
        self.assertEqual(entries[0]["prev_hash"], "0" * 64)
        for prev, cur in zip(entries, entries[1:]):
            self.assertEqual(cur["prev_hash"], prev["hash"])
        v = log.verify()
        self.assertEqual(v["status"], "ok")
        self.assertEqual(v["chained"], 5)
        self.assertEqual(v["head_hash"], entries[-1]["hash"])
        self.assertIsNone(v["broken_at"])

    def test_tamper_detected(self):
        log = PrivacyLog(self.path)
        for i in range(5):
            log.record("read", {"count": i})
        lines = self._lines()
        obj = json.loads(lines[2]); obj["detail"]["count"] = 999
        lines[2] = json.dumps(obj)
        self._write(lines)
        v = PrivacyLog(self.path).verify()  # startup check sees it too
        self.assertEqual(v["status"], "broken")
        self.assertEqual(v["broken_at"], 2)

    def test_delete_middle_detected(self):
        log = PrivacyLog(self.path)
        for i in range(5):
            log.record("read", {"count": i})
        lines = self._lines()
        self._write(lines[:2] + lines[3:])
        v = PrivacyLog(self.path).verify()
        self.assertEqual(v["status"], "broken")
        self.assertEqual(v["broken_at"], 2)

    def test_legacy_prefix_migration(self):
        legacy = "".join(
            json.dumps({"ts": 1000 + i, "type": "read", "detail": {}})
            + "\n" for i in range(3))
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(legacy)
        log = PrivacyLog(self.path)
        self.assertEqual(log.chain_status["status"], "legacy")
        self.assertEqual(log.chain_status["legacy"], 3)
        log.record("write", {"count": 1})
        raw = open(self.path, encoding="utf-8").read()
        # legacy rows byte-exact, none lost or rewritten
        self.assertTrue(raw.startswith(legacy))
        self.assertEqual(len(raw.splitlines()), 4)
        first_chained = json.loads(raw.splitlines()[3])
        self.assertTrue(
            first_chained["prev_hash"].startswith("legacy:"))
        v = log.verify()
        self.assertEqual((v["status"], v["legacy"], v["chained"]),
                         ("ok", 3, 1))
        # editing a legacy line after anchoring is detected
        lines = raw.splitlines()
        obj = json.loads(lines[0]); obj["ts"] = 42
        lines[0] = json.dumps(obj)
        self._write(lines)
        v = PrivacyLog(self.path).verify()
        self.assertEqual(v["status"], "broken")
        self.assertEqual(v["broken_at"], 3)

    def test_cleanup_anchor_keeps_chain_verifiable(self):
        now = [1_000_000.0]
        log = PrivacyLog(self.path, retention_days=14,
                         clock=lambda: now[0])
        log.record("read", {})
        now[0] += 20 * 86400
        log.record("read", {})
        self.assertEqual(log.cleanup(), 1)
        lines = self._lines()
        self.assertEqual(len(lines), 2)  # anchor + kept entry
        self.assertEqual(json.loads(lines[0])["type"],
                         "__chain_anchor__")
        v = log.verify()
        self.assertEqual(v["status"], "ok")
        self.assertTrue(v["anchor"])
        self.assertEqual(v["dropped"], 1)
        log.record("read", {})
        self.assertEqual(log.verify()["status"], "ok")
        self.assertEqual(log.cleanup(), 0)

    def test_rotation_anchor_keeps_chain_verifiable(self):
        log = PrivacyLog(self.path, max_bytes=4096)
        for i in range(200):
            log.record("read", {"pad": "x" * 20, "count": i})
        self.assertLessEqual(os.path.getsize(self.path), 8192)
        v = log.verify()
        self.assertEqual(v["status"], "ok")
        self.assertTrue(v["anchor"])
        self.assertGreater(v["dropped"], 0)

    def test_tail_reads_last_n(self):
        log = PrivacyLog(self.path)
        for i in range(20):
            log.record("read", {"count": i})
        tail = log.tail(5)
        self.assertEqual([e["detail"]["count"] for e in tail],
                         [15, 16, 17, 18, 19])
        self.assertEqual(log.tail(0), [])
        self.assertEqual(len(log.tail(1000)), 20)


if __name__ == "__main__":
    unittest.main(verbosity=2)
