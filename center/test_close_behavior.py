"""回归：控制中心关闭时行为设置（托盘/退出/每次询问）。

Run: QT_QPA_PLATFORM=offscreen python -m unittest test_close_behavior -v
证明：默认缩托盘与旧版一致、设置页三选项持久化且重启保持、非法值
回退默认、询问对话框可选托盘/退出并勾选记住、取消保持打开、托盘
右键菜单打开/退出文案双语。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMenu

import app as center_app
import config
import data
import i18n

app = QApplication.instance() or QApplication(sys.argv)


def _probe_host():
    return {"apollo_count": 0, "dev_count": 0, "dev_mem": "0", "cpu": 0,
            "mem_pct": 0, "mem_used": "0", "mem_total": "0",
            "c_free": "0", "e_free": "0", "top": ""}


class CloseBase(unittest.TestCase):
    def setUp(self):
        self._prev_pref = i18n.preference()
        i18n.set_language("zh")
        self.tmp = tempfile.mkdtemp(prefix="pc-center-close-")
        self._saved = {n: getattr(config, n) for n in
                       ("SETTINGS_FILE", "PROJECTS_FILE",
                        "FLOATBALL_POLL_INTERVAL_MS", "AGENT_LOG_FILE")}
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        config.PROJECTS_FILE = os.path.join(self.tmp, "projects.json")
        config.FLOATBALL_POLL_INTERVAL_MS = 600000
        config.AGENT_LOG_FILE = os.path.join(self.tmp, "audit.log")
        self._patchers = [
            mock.patch.object(center_app, "agent_health",
                              lambda: {"ok": True, "version": "0.9",
                                       "permissions": {},
                                       "emergency_stop_until": 0}),
            mock.patch.object(center_app, "agent_get", lambda p: None),
            mock.patch.object(center_app, "probe_host", _probe_host),
            mock.patch.object(center_app, "port_open", lambda *a, **k: False),
            mock.patch.object(center_app, "read_audit", lambda q="": ([], 0)),
            mock.patch.object(center_app, "request_agent_launch",
                              lambda: None),
        ]
        for p in self._patchers:
            p.start()
        self._centers = []

    def tearDown(self):
        for center in self._centers:
            center.timer.stop()
            center.float_timer.stop()
            center._health_recheck_timer.stop()
            center.floatball.close()
            center.annotation_overlay.close()
            center.deleteLater()
        app.processEvents()
        for p in self._patchers:
            p.stop()
        for name, value in self._saved.items():
            setattr(config, name, value)
        i18n.set_language(self._prev_pref)

    def make_center(self):
        center = center_app.Center()
        center._quit_calls = 0
        center._quit_app = lambda: setattr(
            center, "_quit_calls", center._quit_calls + 1)
        self._centers.append(center)
        return center

    def read_settings(self):
        with open(config.SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)


class TestCloseBehaviorSettings(CloseBase):
    def test_default_tray_and_invalid_falls_back(self):
        self.assertEqual(data.load_settings()["close_behavior"], "tray")
        data.save_settings({"close_behavior": "bogus"})
        self.assertEqual(data.load_settings()["close_behavior"], "tray")
        with open(config.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"close_behavior": 42}, f)
        self.assertEqual(data.load_settings()["close_behavior"], "tray")

    def test_settings_page_buttons_persist_and_survive_restart(self):
        center = self.make_center()
        self.assertEqual(
            center.close_behavior_btns["tray"].objectName(), "primaryBtn")
        center.close_behavior_btns["ask"].click()
        self.assertEqual(self.read_settings()["close_behavior"], "ask")
        self.assertEqual(
            center.close_behavior_btns["ask"].objectName(), "primaryBtn")
        center2 = self.make_center()   # 重启读同一 settings.json
        self.assertEqual(center2._settings["close_behavior"], "ask")
        self.assertEqual(
            center2.close_behavior_btns["ask"].objectName(), "primaryBtn")
        # 语言切换重建后选中态不丢、文案双语
        center2.set_language("en")
        self.assertEqual(center2.close_behavior_btns["ask"].text(),
                         "Ask every time")
        self.assertEqual(
            center2.close_behavior_btns["ask"].objectName(), "primaryBtn")
        self.assertEqual(center2.close_behavior_btns["tray"].text(),
                         "Minimize to tray")


class TestCloseEvent(CloseBase):
    def test_tray_hides_without_quitting(self):
        center = self.make_center()
        center.show()
        event = QCloseEvent()
        center.closeEvent(event)
        self.assertFalse(event.isAccepted())
        self.assertFalse(center.isVisible())
        self.assertEqual(center._quit_calls, 0)

    def test_quit_accepts_and_quits(self):
        center = self.make_center()
        center.set_close_behavior("quit")
        center.show()
        event = QCloseEvent()
        center.closeEvent(event)
        self.assertTrue(event.isAccepted())
        self.assertEqual(center._quit_calls, 1)

    def test_ask_cancel_keeps_open(self):
        center = self.make_center()
        center.set_close_behavior("ask")
        center.show()
        center._ask_close_behavior = lambda: (None, False)
        event = QCloseEvent()
        center.closeEvent(event)
        self.assertFalse(event.isAccepted())
        self.assertTrue(center.isVisible())
        self.assertEqual(center._settings["close_behavior"], "ask")

    def test_ask_remember_persists_choice(self):
        center = self.make_center()
        center.set_close_behavior("ask")
        center.show()
        center._ask_close_behavior = lambda: ("quit", True)
        event = QCloseEvent()
        center.closeEvent(event)
        self.assertTrue(event.isAccepted())
        self.assertEqual(center._quit_calls, 1)
        self.assertEqual(self.read_settings()["close_behavior"], "quit")
        self.assertEqual(
            center.close_behavior_btns["quit"].objectName(), "primaryBtn")

    def test_ask_without_remember_keeps_ask(self):
        center = self.make_center()
        center.set_close_behavior("ask")
        center.show()
        center._ask_close_behavior = lambda: ("tray", False)
        event = QCloseEvent()
        center.closeEvent(event)
        self.assertFalse(event.isAccepted())
        self.assertFalse(center.isVisible())
        self.assertEqual(self.read_settings()["close_behavior"], "ask")


class TestCloseDialogAndTray(CloseBase):
    def test_dialog_buttons_and_remember_checkbox(self):
        center = self.make_center()
        dlg, state = center._build_close_dialog()
        self.assertEqual(dlg.windowTitle(), "关闭控制中心？")
        state["remember"].setChecked(True)
        dlg._close_buttons["quit"].click()
        self.assertEqual(state["choice"], "quit")
        self.assertTrue(state["remember"].isChecked())
        dlg2, state2 = center._build_close_dialog()
        dlg2._close_buttons["cancel"].click()
        self.assertIsNone(state2["choice"])
        dlg.deleteLater()
        dlg2.deleteLater()

    def test_tray_menu_open_quit_bilingual(self):
        center = self.make_center()
        menu = QMenu()
        menu.addAction("打开控制中心", center.show_from_tray)
        menu.addAction("退出", center._quit_app)
        tray = mock.Mock()
        tray.contextMenu.return_value = menu
        center.tray = tray
        center.set_language("en")
        self.assertEqual([a.text() for a in menu.actions()],
                         ["Open Control Center", "Quit"])
        # 右键「打开」恢复窗口；「退出」走退出回调
        center.hide()
        menu.actions()[0].trigger()
        self.assertTrue(center.isVisible())
        menu.actions()[1].trigger()
        self.assertEqual(center._quit_calls, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
