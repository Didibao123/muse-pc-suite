"""结构冒烟：各模块可 import、offscreen 构建 Center 五页不报错。

Run: QT_QPA_PLATFORM=offscreen python -m unittest test_structure_smoke -v
构建前把 config 指到本机空端口+临时文件，不碰真实 agent 与 E 盘路径。
"""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

import config

app = QApplication.instance() or QApplication(sys.argv)


class TStructureSmoke(unittest.TestCase):
    def test_modules_importable(self):
        import annotation  # noqa: F401
        import app as center_app
        import data  # noqa: F401
        import floatball  # noqa: F401
        import styles
        import widgets  # noqa: F401
        self.assertTrue(hasattr(center_app, "Center"))
        self.assertTrue(hasattr(center_app, "single_instance"))
        self.assertIn("#root", styles.STYLE)
        self.assertIn("#root", styles.DARK_STYLE)

    def test_center_builds_offscreen(self):
        tmp = tempfile.mkdtemp(prefix="pc-center-smoke-")
        key_file = os.path.join(tmp, "agent-key.txt")
        with open(key_file, "w", encoding="utf-8") as f:
            f.write("smoke-key")
        saved = {name: getattr(config, name) for name in
                 ("AGENT_URL", "AGENT_KEY_FILE", "AGENT_LOG_FILE",
                  "PROJECTS_FILE", "LAUNCH_REQUEST_FILE")}
        config.AGENT_URL = "http://127.0.0.1:9"  # 空端口：走离线降级路径
        config.AGENT_KEY_FILE = key_file
        config.AGENT_LOG_FILE = os.path.join(tmp, "agent-actions.log")
        config.PROJECTS_FILE = os.path.join(tmp, "projects.json")
        config.LAUNCH_REQUEST_FILE = os.path.join(tmp, "launch-request.txt")
        try:
            from app import Center
            center = Center()
            try:
                self.assertEqual(center.stack.count(), 5)
                self.assertEqual(len(center.nav_btns), 5)
                self.assertEqual(len(center.cards), 4)
                self.assertEqual(len(center.health_cards), 6)
                self.assertEqual(len(center.perm_labels), 5)
                for idx in range(5):
                    center.switch_page(idx)
                    self.assertEqual(center.stack.currentIndex(), idx)
            finally:
                center.timer.stop()
                center.deleteLater()
                app.processEvents()
        finally:
            for name, value in saved.items():
                setattr(config, name, value)


if __name__ == "__main__":
    unittest.main(verbosity=2)
