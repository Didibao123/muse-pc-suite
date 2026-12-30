"""Bugfix-round regression tests (2026-12-30): corrupt/type-confused
local state must degrade, never crash the control center.
Run: python3 -m unittest test_bugfix -v  (Qt parts skip without PySide6)"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
import data


class TDataSanitize(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="center-bugfix-")
        self._saved = (config.PROJECTS_FILE, config.SETTINGS_FILE)
        config.PROJECTS_FILE = os.path.join(self.tmp, "projects.json")
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")

    def tearDown(self):
        config.PROJECTS_FILE, config.SETTINGS_FILE = self._saved

    def test_projects_type_confusion_sanitized(self):
        with open(config.PROJECTS_FILE, "w") as f:
            json.dump(["junk", {"name": 123, "path": None},
                       {"name": "ok", "path": r"E:\Muse\x", "kind": 5},
                       {"path": r"E:\Muse\y"}], f)
        items = data.load_projects()
        self.assertTrue(all(isinstance(p, dict) for p in items))
        self.assertTrue(all(isinstance(p["name"], str)
                            and isinstance(p["path"], str) for p in items))
        self.assertEqual([p["name"] for p in items], ["ok", "y"])

    def test_projects_corrupt_falls_back_empty(self):
        # 审计 UX：新用户/损坏时不播种作者机器默认入口，空状态引导自己加
        with open(config.PROJECTS_FILE, "w") as f:
            f.write("{broken")
        self.assertEqual(data.load_projects(), [])

    def test_save_projects_atomic_no_tmp_left(self):
        data.save_projects([{"name": "a", "path": "p", "kind": "folder"}])
        self.assertFalse(os.path.exists(config.PROJECTS_FILE + ".tmp"))
        with open(config.PROJECTS_FILE) as f:
            self.assertEqual(json.load(f)[0]["name"], "a")

    def test_save_settings_atomic_no_tmp_left(self):
        data.save_settings({"floatball_enabled": True})
        self.assertFalse(os.path.exists(config.SETTINGS_FILE + ".tmp"))
        self.assertTrue(data.load_settings()["floatball_enabled"])

    def test_settings_string_false_not_on(self):
        with open(config.SETTINGS_FILE, "w") as f:
            json.dump({"floatball_enabled": "false",
                       "annotation_enabled": "true"}, f)
        settings = data.load_settings()
        self.assertFalse(settings["floatball_enabled"])
        self.assertFalse(settings["annotation_enabled"])
        merged = data.save_settings({"floatball_enabled": "false"})
        self.assertFalse(merged["floatball_enabled"])

    def test_open_project_quote_escaped(self):
        captured = {}
        with mock.patch.object(data, "powershell_async",
                               lambda s: captured.setdefault("s", s)):
            data.open_project({"kind": "miniapp",
                               "path": r"E:\Muse\it's\miniapp"})
        self.assertIn("it''s", captured["s"])
        self.assertNotIn("it's", captured["s"].replace("it''s", ""))

    def test_open_path_bad_path_no_crash(self):
        data.open_path("")          # empty: no-op, not an exception
        data.open_path(None)

    def test_agent_post_surfaces_error_detail(self):
        import urllib.error
        body = json.dumps({"ok": False, "error": "unauthorized",
                           "detail": "密钥不对"}).encode()
        err = urllib.error.HTTPError("http://x", 401, "Unauthorized",
                                     {}, None)
        err.read = lambda: body
        with mock.patch.object(data, "_read_agent_key", return_value="k"), \
                mock.patch("urllib.request.urlopen", side_effect=err):
            res = data.agent_post("/exec", {"cmd": "x"})
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("error"), "unauthorized")
        self.assertEqual(res.get("detail"), "密钥不对")


class TConfigEnv(unittest.TestCase):
    def test_bad_port_env_falls_back(self):
        self.assertEqual(config._env_int("MUSE_PC_NOPE_PORT", 8100), 8100)
        with mock.patch.dict(os.environ, {"X_PORT": "not-a-port"}):
            self.assertEqual(config._env_int("X_PORT", 8100), 8100)
        with mock.patch.dict(os.environ, {"X_PORT": "99999"}):
            self.assertEqual(config._env_int("X_PORT", 8100), 8100)
        with mock.patch.dict(os.environ, {"X_PORT": "9000"}):
            self.assertEqual(config._env_int("X_PORT", 8100), 9000)


try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from floatball import map_agent_state
    from annotation import AnnotationOverlay
    from PySide6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    HAVE_QT = True
except Exception:
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 not available")
class TQtGuards(unittest.TestCase):
    def test_map_agent_state_type_confusion(self):
        self.assertEqual(map_agent_state("junk", None, None)["state"],
                         "offline")
        mapped = map_agent_state(
            {"ok": True, "emergency_stop_until": "soon"},
            {"metrics": {"today_count": True}}, {"pending": "x"})
        self.assertEqual(mapped["state"], "idle")
        self.assertIsNone(mapped["today_count"])

    def test_annotation_malformed_skipped(self):
        overlay = AnnotationOverlay()
        overlay.set_annotations([(1, 2, 3, 4, "ok"), ("x",), None,
                                 (5, 5, -10, -10)])
        self.assertEqual(len(overlay.layer.items), 1)


if __name__ == "__main__":
    unittest.main()
