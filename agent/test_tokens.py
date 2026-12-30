"""Multi-Muse token management tests. Run: python3 test_tokens.py"""
import os, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from core.safety import BoundKeyStore


class TestTokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tokens-")
        self.store = BoundKeyStore(os.path.join(self.tmp, "keys.json"))

    def test_enable_disable_reversible(self):
        key = self.store.issue("muse-a", "127.0.0.1",
                               permissions={"read": True})
        self.assertTrue(self.store.verify("muse-a", key, "127.0.0.1"))
        self.store.update("muse-a", enabled=False)
        self.assertFalse(self.store.verify("muse-a", key, "127.0.0.1"))
        self.store.update("muse-a", enabled=True)
        self.assertTrue(self.store.verify("muse-a", key, "127.0.0.1"))

    def test_per_token_permissions(self):
        self.store.issue("muse-a", "127.0.0.1",
                         permissions={"read": True, "shell": False})
        self.store.issue("muse-b", "127.0.0.1",
                         permissions={"read": True, "shell": True})
        self.store.update("muse-a",
                          permissions={"read": True, "write": True})
        self.assertEqual(self.store.data["muse-a"]["permissions"],
                         {"read": True, "write": True})
        self.assertTrue(
            self.store.data["muse-b"]["permissions"]["shell"])

    def test_rotate_old_dies_caps_kept(self):
        old = self.store.issue("muse-a", "127.0.0.1",
                               permissions={"read": True})
        new = self.store.rotate("muse-a")
        self.assertNotEqual(old, new)
        self.assertFalse(self.store.verify("muse-a", old, "127.0.0.1"))
        rec = self.store.verify_record("muse-a", new, "127.0.0.1")
        self.assertEqual(rec["permissions"], {"read": True})

    def test_revoked_cannot_update_or_rotate(self):
        self.store.issue("muse-a", "127.0.0.1")
        self.store.revoke("muse-a")
        with self.assertRaises(ValueError):
            self.store.update("muse-a", enabled=True)
        with self.assertRaises(ValueError):
            self.store.rotate("muse-a")

    def test_rotate_connector_purpose_caps_confirm_origin_kept(self):
        old = self.store.issue(
            "connector-x", "connector",
            permissions={"read": True, "write": True, "shell": False},
            confirm_required_for=["write"], purpose="connector")
        new = self.store.rotate("connector-x")
        self.assertNotEqual(old, new)
        self.assertIsNone(self.store.verify_value(old, "connector"))
        name, rec = self.store.verify_value(new, "connector")
        self.assertEqual(name, "connector-x")
        self.assertEqual(rec["purpose"], "connector")
        self.assertEqual(rec["origin"], "connector")
        self.assertEqual(rec["permissions"],
                         {"read": True, "write": True, "shell": False})
        self.assertEqual(rec["confirm_required_for"], ["write"])

    def test_rotate_disabled_stays_disabled(self):
        self.store.issue("muse-a", "127.0.0.1", purpose="connector")
        self.store.update("muse-a", enabled=False)
        new = self.store.rotate("muse-a")
        self.assertIsNone(self.store.verify_value(new, "connector"))

    def test_strict_bool_caps_and_enabled(self):
        # "false" is truthy: must raise on write, fail closed on load.
        with self.assertRaises(ValueError):
            self.store.issue("a", "o", permissions={"shell": "false"})
        self.store.issue("a", "127.0.0.1", permissions={"read": True})
        with self.assertRaises(ValueError):
            self.store.update("a", enabled="false")
        with self.assertRaises(ValueError):
            self.store.update("a", permissions={"write": "false"})
        import hashlib, json
        path = os.path.join(self.tmp, "confused.json")
        key = "y" * 32
        json.dump({"a": {"key_sha256":
                         hashlib.sha256(key.encode()).hexdigest(),
                         "origin": "127.0.0.1", "revoked": False,
                         "enabled": "false",
                         "permissions": {"read": "false", "write": True}}},
                  open(path, "w"))
        from core.safety import BoundKeyStore
        store = BoundKeyStore(path)
        self.assertFalse(store.verify("a", key, "127.0.0.1"))
        self.assertEqual(store.data["a"]["permissions"],
                         {"read": False, "write": True})

    def test_legacy_record_defaults_enabled(self):
        import json
        path = os.path.join(self.tmp, "legacy.json")
        key = "x" * 32
        import hashlib
        json.dump({"old": {"key_sha256":
                           hashlib.sha256(key.encode()).hexdigest(),
                           "origin": "127.0.0.1", "revoked": False}},
                  open(path, "w"))
        store = BoundKeyStore(path)
        self.assertTrue(store.verify("old", key, "127.0.0.1"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
