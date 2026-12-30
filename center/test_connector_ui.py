#!/usr/bin/env python3
"""连接器双模式 UI 测试：话术一致、公网二次确认、模式同步。

运行：QT_QPA_PLATFORM=offscreen python test_connector_ui.py
"""
import os, sys, unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _cand in ("muse-agent-pc", "agent"):
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "..", _cand)
    if os.path.isfile(os.path.join(_p, "wizard_qt.py")):
        sys.path.insert(0, _p)
        break

from PySide6.QtWidgets import QApplication, QMessageBox

import widgets


class TConnectorMessage(unittest.TestCase):
    def test_message_no_token_secure_card(self):
        msg = widgets.connector_message("https://pc.ts.net/mcp", "lan")
        self.assertIn("https://pc.ts.net/mcp", msg)
        self.assertIn("内网模式", msg)
        self.assertIn("安全录入卡片", msg)
        self.assertIn("不要让我把令牌发到聊天里", msg)

    def test_wizard_center_core_same_wording(self):
        import wizard_qt
        self.assertEqual(
            wizard_qt.connector_message("https://x/mcp", "public"),
            widgets.connector_message("https://x/mcp", "public"))


class TConnectorModeUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _center(self):
        import app as center_app
        with mock.patch.object(center_app, "agent_health",
                               return_value=None), \
             mock.patch.object(center_app, "request_agent_launch",
                               return_value=None):
            center = center_app.Center()
        center.timer.stop()
        center.pairing_timer.stop()
        center.float_timer.stop()
        return center_app, center

    def test_public_cancel_keeps_mode(self):
        center_app, center = self._center()
        center._sync_connector_mode("off")
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.No), \
             mock.patch.object(center_app, "agent_post") as post:
            center.set_connector_mode("public")
        post.assert_not_called()
        self.assertEqual(center._connector_mode, "off")
        self.assertIn("已取消", center.connector_feedback.text())
        center.close()

    def test_public_confirm_sends_flag_and_syncs(self):
        center_app, center = self._center()
        center._sync_connector_mode("lan")
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.Yes), \
             mock.patch.object(
                 center_app, "agent_post",
                 return_value={"ok": True, "mode": "public",
                               "guidance": "公网模式说明",
                               "address": "http://127.0.0.1:8101/mcp"}) as post:
            center.set_connector_mode("public")
        post.assert_called_once_with(
            "/admin/connector/mode",
            {"mode": "public", "confirm_public": True})
        self.assertEqual(center._connector_mode, "public")
        self.assertEqual(center.connector_btns["public"].objectName(),
                         "primaryBtn")
        center.close()

    def test_token_generate_enables_copy(self):
        center_app, center = self._center()
        self.assertFalse(center.connector_copy_token_btn.isEnabled())
        with mock.patch.object(
                center_app, "agent_post",
                return_value={"ok": True, "token": "tok-123",
                              "address": "http://127.0.0.1:8101/mcp"}):
            center.generate_connector_token()
        self.assertTrue(center.connector_copy_token_btn.isEnabled())
        self.assertNotIn("tok-123", center.connector_feedback.text())
        center.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
