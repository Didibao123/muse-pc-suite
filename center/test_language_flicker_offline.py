"""回归：语言切换频闪 + 浮标误报 Agent offline（2026-12-30）。

Run: QT_QPA_PLATFORM=offscreen python -m unittest \
    test_language_flicker_offline -v
证明：重建期间抑制重绘且事后恢复、点当前语言不重建、切换后滚动
位置/焦点/搜索词恢复、托盘菜单复用不新建；离线判定宽限（单次
失败不翻状态、够次数+跨度才离线、成功清零）、launch-request
节流、401 报密钥不对而非离线、代理地址按 config bind_host
自发现（Tailscale 绑定时 127.0.0.1 探不到的误报根源）。
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication, QMenu, QScrollArea, QWidget

import app as center_app
import config
import data
import i18n
from data import HealthTracker
from floatball import map_agent_state

app = QApplication.instance() or QApplication(sys.argv)


class TestHealthTracker(unittest.TestCase):
    def test_single_failure_is_suspect_not_offline(self):
        t = HealthTracker()
        self.assertEqual(t.record({"ok": True}, now=0), "online")
        self.assertEqual(t.record(None, now=3), "suspect")
        self.assertFalse(t.confirmed_offline)

    def test_offline_needs_count_and_span(self):
        t = HealthTracker()
        t.record({"ok": True}, now=0)
        # 次数够但跨度不够（重启窗口内密集失败）仍不确认
        self.assertEqual(t.record(None, now=1), "suspect")
        self.assertEqual(t.record(None, now=2), "suspect")
        self.assertEqual(t.record(None, now=3), "suspect")
        # 跨度够了才确认离线，之后保持离线直到成功
        self.assertEqual(t.record(None, now=8), "offline")
        self.assertEqual(t.record(None, now=9), "offline")
        self.assertEqual(t.record({"ok": True}, now=10), "online")
        self.assertEqual(t.failures, 0)
        self.assertFalse(t.confirmed_offline)

    def test_auth_is_not_offline_and_never_launches(self):
        t = HealthTracker()
        self.assertEqual(
            t.record({"ok": False, "error": "unauthorized"}, now=0),
            "auth")
        self.assertFalse(t.confirmed_offline)
        self.assertFalse(t.should_request_launch(now=0))
        self.assertTrue(data.is_auth_failure(
            {"ok": False, "error": "http_401"}))
        self.assertFalse(data.is_auth_failure(None))
        self.assertFalse(data.is_auth_failure({"ok": True}))

    def test_launch_cooldown_and_backoff(self):
        t = HealthTracker()
        t.record(None, now=0)
        self.assertTrue(t.should_request_launch(now=0))
        t.mark_launch_requested(now=0)
        self.assertFalse(t.should_request_launch(now=10))
        self.assertTrue(t.should_request_launch(now=31))
        delays = []
        for i in range(6):
            t.record(None, now=i)
            delays.append(t.recheck_delay_s())
        self.assertEqual(delays, sorted(delays))       # 单调退避
        self.assertLessEqual(delays[-1], 8.0)          # 封顶

    def test_map_agent_state_auth_distinct_from_offline(self):
        i18n.set_language("en")
        try:
            m = map_agent_state(
                {"ok": False, "error": "unauthorized"}, None, None)
            self.assertEqual(m["state"], "auth")
            self.assertIn("wrong key", m["text"])
            m = map_agent_state(None, None, None)
            self.assertEqual(m["state"], "offline")
        finally:
            i18n.set_language("zh")


class TestAgentUrlDiscovery(unittest.TestCase):
    def test_bind_host_derivation(self):
        url = config.agent_url_from_config
        # Tailscale 绑定：必须探这个地址，探 127.0.0.1 必误报离线
        self.assertEqual(url({"bind_host": "100.64.0.9", "port": 8101}),
                         "http://100.64.0.9:8101")
        self.assertEqual(url({"bind_host": "127.0.0.1"}),
                         "http://127.0.0.1:8101")
        self.assertEqual(url({"bind_host": "0.0.0.0", "port": 9000}),
                         "http://127.0.0.1:9000")
        # 公网绑定不自动跟随；形状不对一律 None 回默认
        self.assertIsNone(url({"bind_host": "8.8.8.8", "port": 8101}))
        self.assertIsNone(url({"bind_host": "192.168.1.5", "port": 8101}))
        self.assertIsNone(url({"bind_host": "100.64.0.9", "port": "x"}))
        self.assertIsNone(url({"bind_host": "", "port": 8101}))
        self.assertIsNone(url(None))
        self.assertIsNone(url({"port": 8101}))


class FakeAgent:
    def __init__(self):
        self.online = True
        self.auth = False
        self.launches = 0

    def health(self):
        if self.auth:
            return {"ok": False, "error": "unauthorized"}
        if not self.online:
            return None
        return {"ok": True, "version": "0.9", "permissions": {},
                "emergency_stop_until": 0}

    def get(self, path):
        if path == "/metrics":
            return {"ok": True, "metrics": {"today_count": 1}}
        if path == "/confirmations":
            return {"ok": True, "pending": []}
        return None

    def launch(self):
        self.launches += 1


def _probe_host():
    return {"apollo_count": 0, "dev_count": 0, "dev_mem": "0", "cpu": 0,
            "mem_pct": 0, "mem_used": "0", "mem_total": "0",
            "c_free": "0", "e_free": "0", "top": ""}


class CenterBase(unittest.TestCase):
    def setUp(self):
        self._prev_pref = i18n.preference()
        i18n.set_language("zh")
        self.tmp = tempfile.mkdtemp(prefix="pc-center-flicker-")
        self.agent = FakeAgent()
        self._saved = {n: getattr(config, n) for n in
                       ("SETTINGS_FILE", "PROJECTS_FILE",
                        "FLOATBALL_POLL_INTERVAL_MS", "AGENT_LOG_FILE")}
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        config.PROJECTS_FILE = os.path.join(self.tmp, "projects.json")
        config.FLOATBALL_POLL_INTERVAL_MS = 600000
        config.AGENT_LOG_FILE = os.path.join(self.tmp, "audit.log")
        self._patchers = [
            mock.patch.object(center_app, "agent_health", self.agent.health),
            mock.patch.object(center_app, "agent_get", self.agent.get),
            mock.patch.object(center_app, "agent_post",
                              lambda *a, **k: {"ok": True}),
            mock.patch.object(center_app, "probe_host", _probe_host),
            mock.patch.object(center_app, "port_open", lambda *a, **k: False),
            mock.patch.object(center_app, "read_audit", lambda q="": ([], 0)),
            mock.patch.object(center_app, "request_agent_launch",
                              self.agent.launch),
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
            center.close()
            center.deleteLater()
        app.processEvents()
        for p in self._patchers:
            p.stop()
        for name, value in self._saved.items():
            setattr(config, name, value)
        i18n.set_language(self._prev_pref)

    def make_center(self):
        center = center_app.Center()
        self._centers.append(center)
        return center


class TestLanguageSwitchNoFlicker(CenterBase):
    def test_scroll_focus_search_restored_and_updates_reenabled(self):
        center = self.make_center()
        center.resize(760, 520)
        center.show()
        center.switch_page(4)
        app.processEvents()
        area = center.stack.widget(4)
        self.assertIsInstance(area, QScrollArea)
        vbar = area.verticalScrollBar()
        self.assertGreater(vbar.maximum(), 0)
        vbar.setValue(vbar.maximum() // 2)
        old_scroll = vbar.value()
        center.file_search_input.setText("report")
        center.language_btns["en"].setFocus()
        app.processEvents()
        center.set_language("en")
        app.processEvents()
        self.assertTrue(center.updatesEnabled())
        self.assertEqual(center.nav_btns[4].text(), "Settings")
        self.assertEqual(center.stack.currentIndex(), 4)
        new_vbar = center.stack.widget(4).verticalScrollBar()
        self.assertEqual(new_vbar.value(),
                         min(old_scroll, new_vbar.maximum()))
        self.assertGreater(new_vbar.value(), 0)
        self.assertIs(app.focusWidget(), center.language_btns["en"])
        self.assertEqual(center.file_search_input.text(), "report")

    def test_same_language_click_does_not_rebuild(self):
        center = self.make_center()
        center.set_language("en")
        nav_before = center.nav_btns[0]
        stack_before = center.stack
        center.set_language("en")     # 点当前语言：不拆除/组装
        self.assertIs(center.nav_btns[0], nav_before)
        self.assertIs(center.stack, stack_before)

    def test_rebuild_suppresses_repaint(self):
        center = self.make_center()
        seen = []
        orig_build = center._build_ui

        def spy_build():
            seen.append(center.updatesEnabled())
            return orig_build()

        center._build_ui = spy_build
        center.set_language("en")
        self.assertEqual(seen, [False])        # 组装期间抑制重绘
        self.assertTrue(center.updatesEnabled())

    def test_tray_menu_reused_not_recreated(self):
        center = self.make_center()
        menu = QMenu()
        menu.addAction("打开控制中心", center.show)
        menu.addAction("退出", app.quit)
        tray = mock.Mock()
        tray.contextMenu.return_value = menu
        center.tray = tray
        center.set_language("en")
        tray.setContextMenu.assert_not_called()   # 复用，不新建
        self.assertEqual([a.text() for a in menu.actions()],
                         ["Open Control Center", "Quit"])
        center.set_language("zh")
        self.assertEqual([a.text() for a in menu.actions()],
                         ["打开控制中心", "退出"])

    def test_switch_shows_no_top_level_popups(self):
        # 套娃弹窗回归：卡片先 show 后入布局时无父级成顶层窗口闪现
        center = self.make_center()
        center.show()
        app.processEvents()
        shown = []

        class Spy(QObject):
            def eventFilter(self, obj, ev):
                if ev.type() == QEvent.Show and isinstance(obj, QWidget) \
                        and obj.isWindow() and obj is not center:
                    shown.append(type(obj).__name__)
                return False

        spy = Spy()
        app.installEventFilter(spy)
        try:
            for pref in ("en", "zh", "en", "zh"):
                center.set_language(pref)
                app.processEvents()
        finally:
            app.removeEventFilter(spy)
        self.assertEqual(shown, [])


class TestOfflineGraceIntegration(CenterBase):
    def test_floatball_survives_transient_failure_then_recovers(self):
        center = self.make_center()
        center.floatball_btn.click()
        self.assertEqual(center.floatball.state, "idle")
        self.agent.online = False
        center._poll_floatball()               # 单次失败：保持在线态
        self.assertEqual(center.floatball.state, "idle")
        self.assertEqual(self.agent.launches, 1)
        center._poll_floatball()               # 跨度不够：仍保持
        self.assertEqual(center.floatball.state, "idle")
        self.assertEqual(self.agent.launches, 1)   # 冷却内不重复拉起
        center._health.first_failure_at -= 10  # 持续失败够久
        center._poll_floatball()
        self.assertEqual(center.floatball.state, "offline")
        self.agent.online = True               # 恢复一次即回在线
        center._poll_floatball()
        self.assertEqual(center.floatball.state, "idle")

    def test_auth_failure_shows_wrong_key_not_offline(self):
        center = self.make_center()
        center.floatball_btn.click()
        self.agent.auth = True
        center._poll_floatball()
        self.assertEqual(center.floatball.state, "auth")
        self.assertEqual(self.agent.launches, 0)   # 不重启好代理
        center.refresh()
        self.assertIn("密钥不对", center.overall.text())

    def test_refresh_suspect_keeps_overall_ok(self):
        center = self.make_center()
        center.refresh()
        ok_text = center.overall.text()
        self.assertIn("全部正常", ok_text)
        self.agent.online = False
        center.refresh()                       # 单次失败不翻离线
        self.assertEqual(center.overall.text(), ok_text)
        self.assertTrue(center._agent_online)


if __name__ == "__main__":
    unittest.main(verbosity=2)
