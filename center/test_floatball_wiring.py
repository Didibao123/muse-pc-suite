"""状态浮标 + 标注模式接线测试（offscreen，mock data 层，不碰真实 agent）。

Run: QT_QPA_PLATFORM=offscreen python -m unittest test_floatball_wiring -v
证明：默认双关不占屏 / 开关落 settings.json 且重启保持 / 停止按钮发出
POST /admin/stop、恢复发出 /admin/resume / health+metrics+confirmations
→ 浮标状态映射 / 标注开启显红框、关闭即隐藏 / unsafe 文案未改。
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QLabel

import app as center_app
import config
import data
from annotation import Annotation
from floatball import map_agent_state

app = QApplication.instance() or QApplication(sys.argv)


class FakeAgent:
    """mock data 层：记录 agent_post，health/metrics/confirmations 可调。"""

    def __init__(self):
        self.posts = []
        self.today_count = 5
        self.pending = []
        self.stop_until = 0
        self.online = True

    def health(self):
        if not self.online:
            return None
        return {"ok": True, "version": "0.9", "permissions": {},
                "emergency_stop_until": self.stop_until}

    def get(self, path):
        if path == "/metrics":
            return {"ok": True, "metrics": {"today_count": self.today_count}}
        if path == "/confirmations":
            return {"ok": True, "pending": list(self.pending)}
        return None

    def post(self, path, payload=None):
        self.posts.append((path, payload))
        if path == "/admin/stop":
            self.stop_until = time.time() + (payload or {}).get("seconds", 60)
        elif path == "/admin/resume":
            self.stop_until = 0
        return {"ok": True}


def _probe_host():
    return {"apollo_count": 0, "dev_count": 0, "dev_mem": "0", "cpu": 0,
            "mem_pct": 0, "mem_used": "0", "mem_total": "0",
            "c_free": "0", "e_free": "0", "top": ""}


class WiringBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pc-center-wiring-")
        self.settings_file = os.path.join(self.tmp, "settings.json")
        self.agent = FakeAgent()
        self._saved_config = {name: getattr(config, name) for name in
                              ("SETTINGS_FILE", "PROJECTS_FILE",
                               "FLOATBALL_POLL_INTERVAL_MS")}
        config.SETTINGS_FILE = self.settings_file
        config.PROJECTS_FILE = os.path.join(self.tmp, "projects.json")
        config.FLOATBALL_POLL_INTERVAL_MS = 600000  # 测试里不靠定时器触发
        self._patchers = [
            mock.patch.object(center_app, "agent_health", self.agent.health),
            mock.patch.object(center_app, "agent_get", self.agent.get),
            mock.patch.object(center_app, "agent_post", self.agent.post),
            mock.patch.object(center_app, "probe_host", _probe_host),
            mock.patch.object(center_app, "port_open", lambda *a, **k: False),
            mock.patch.object(center_app, "read_audit", lambda q="": ([], 0)),
            mock.patch.object(center_app, "request_agent_launch", lambda: None),
        ]
        for p in self._patchers:
            p.start()
        self._centers = []

    def tearDown(self):
        for center in self._centers:
            center.timer.stop()
            center.float_timer.stop()
            center.floatball.close()
            center.annotation_overlay.close()
            center.deleteLater()
        app.processEvents()
        for p in self._patchers:
            p.stop()
        for name, value in self._saved_config.items():
            setattr(config, name, value)

    def make_center(self):
        center = center_app.Center()
        self._centers.append(center)
        return center

    def read_settings_file(self):
        with open(self.settings_file, encoding="utf-8") as f:
            return json.load(f)


class TestDefaultsAndPersistence(WiringBase):
    def test_default_off_not_on_screen(self):
        center = self.make_center()
        self.assertFalse(center.floatball.enabled)
        self.assertFalse(center.floatball.isVisible())
        self.assertFalse(center.annotation_overlay.enabled)
        self.assertFalse(center.annotation_overlay.isVisible())
        self.assertFalse(center.float_timer.isActive())
        self.assertEqual(center.floatball_btn.text(), "关")
        self.assertEqual(center.annotation_btn.text(), "关")
        self.assertEqual(data.load_settings(),
                         {"floatball_enabled": False,
                          "annotation_enabled": False,
                          "dark_mode": False,
                          "language": "auto",
                          "close_behavior": "tray"})

    def test_corrupt_settings_file_falls_back_to_off(self):
        with open(self.settings_file, "w", encoding="utf-8") as f:
            f.write("{不是 json")
        center = self.make_center()
        self.assertFalse(center.floatball.isVisible())
        self.assertFalse(center.annotation_overlay.isVisible())

    def test_toggles_persist_and_survive_restart(self):
        center = self.make_center()
        center.floatball_btn.click()
        center.annotation_btn.click()
        self.assertTrue(center.floatball.isVisible())
        self.assertTrue(center.float_timer.isActive())
        self.assertTrue(center.annotation_overlay.isVisible())
        self.assertEqual(self.read_settings_file(),
                         {"floatball_enabled": True,
                          "annotation_enabled": True,
                          "dark_mode": False,
                          "language": "auto",
                          "close_behavior": "tray"})
        # 重启：新 Center 读同一 settings.json，两开关保持开
        center2 = self.make_center()
        self.assertTrue(center2.floatball.enabled)
        self.assertTrue(center2.floatball.isVisible())
        self.assertTrue(center2.annotation_overlay.isVisible())
        self.assertEqual(center2.floatball_btn.text(), "开")
        self.assertEqual(center2.annotation_btn.text(), "开")
        # 关掉同样落盘，浮标/标注立即隐藏、轮询停
        center2.floatball_btn.click()
        center2.annotation_btn.click()
        self.assertFalse(center2.floatball.isVisible())
        self.assertFalse(center2.float_timer.isActive())
        self.assertFalse(center2.annotation_overlay.isVisible())
        self.assertEqual(self.read_settings_file(),
                         {"floatball_enabled": False,
                          "annotation_enabled": False,
                          "dark_mode": False,
                          "language": "auto",
                          "close_behavior": "tray"})


class TestStopResumeRequests(WiringBase):
    def test_stop_and_resume_hit_admin_endpoints(self):
        center = self.make_center()
        center.floatball_btn.click()  # 开浮标，首轮轮询：空闲在线
        ball = center.floatball
        self.assertEqual(ball.state, "idle")
        self.assertFalse(ball.stop_btn.isVisible())
        # 今日动作数增长 → 执行中，停止按钮出现
        self.agent.today_count += 1
        center._poll_floatball()
        self.assertEqual(ball.state, "running")
        self.assertTrue(ball.stop_btn.isVisible())
        # 点停止 → 真发 /admin/stop，浮标转停止态并给出恢复按钮
        ball.stop_btn.click()
        self.assertEqual(self.agent.posts, [("/admin/stop", {"seconds": 60})])
        self.assertEqual(ball.state, "stopped")
        self.assertTrue(ball.resume_btn.isVisible())
        self.assertFalse(ball.stop_btn.isVisible())
        # 点恢复 → /admin/resume，轮询核对后回空闲
        ball.resume_btn.click()
        self.assertEqual(self.agent.posts[-1], ("/admin/resume", {}))
        self.assertEqual(ball.state, "idle")
        self.assertFalse(ball.resume_btn.isVisible())


class TestStateMapping(unittest.TestCase):
    def test_mapping_priority_and_shapes(self):
        now = 1000.0
        ok = {"ok": True, "emergency_stop_until": 0}
        metrics = {"metrics": {"today_count": 7}}
        # 离线（health None / ok=False），today_count 清空防重连误报
        for health in (None, {"ok": False}):
            m = map_agent_state(health, metrics, {"pending": []}, 7, now)
            self.assertEqual((m["state"], m["today_count"]), ("offline", None))
        # 停止优先于待确认
        stopped = {"ok": True, "emergency_stop_until": now + 30}
        m = map_agent_state(stopped, metrics,
                            {"pending": [{"id": "a"}]}, 7, now)
        self.assertEqual(m["state"], "stopped")
        # 待确认：pending 与旧 items 两种形状都认
        for conf in ({"pending": [{"id": "a"}, {"id": "b"}]},
                     {"items": [{"id": "a"}, {"id": "b"}]}):
            m = map_agent_state(ok, metrics, conf, 7, now)
            self.assertEqual(m["state"], "confirm")
            self.assertIn("2", m["text"])
        # 执行中：today_count 增长；首次轮询 prev=None 不误报
        self.assertEqual(map_agent_state(ok, metrics, {}, 6, now)["state"],
                         "running")
        self.assertEqual(map_agent_state(ok, metrics, {}, None, now)["state"],
                         "idle")
        # 无增长 → 空闲在线；metrics 缺失也降级空闲不崩
        self.assertEqual(map_agent_state(ok, metrics, {}, 7, now)["state"],
                         "idle")
        self.assertEqual(map_agent_state(ok, None, None, 7, now)["state"],
                         "idle")

    def test_poll_linkage_confirm_and_offline(self):
        # 经 Center 轮询的联动：待确认 → confirm，代理掉线 → offline
        case = TestStopResumeRequests("test_stop_and_resume_hit_admin_endpoints")
        case.setUp()
        try:
            center = case.make_center()
            center.floatball_btn.click()
            case.agent.pending = [{"id": "x1", "category": "unsafe"}]
            center._poll_floatball()
            self.assertEqual(center.floatball.state, "confirm")
            self.assertIn("待确认 1", center.floatball.label.text())
            case.agent.online = False
            # 单次探活失败不翻离线（宽限防重启窗口误报），保持上一状态
            center._poll_floatball()
            self.assertEqual(center.floatball.state, "confirm")
            # 持续失败够次数+跨度才确认离线
            center._health.first_failure_at -= 10
            center._poll_floatball()
            center._poll_floatball()
            self.assertEqual(center.floatball.state, "offline")
        finally:
            case.tearDown()


class TestAnnotationMode(WiringBase):
    def test_enable_shows_red_box_disable_hides(self):
        center = self.make_center()
        overlay = center.annotation_overlay
        self.assertFalse(overlay.isVisible())
        center.annotation_btn.click()
        self.assertTrue(overlay.isVisible())
        rects = overlay.layer.screen_rects(overlay.width(), overlay.height())
        self.assertTrue(rects)  # 示范红框在屏内
        # 真实标注整批替换示范框
        center.show_annotations([Annotation(10, 10, 80, 40, "点这里")])
        rects = overlay.layer.screen_rects(overlay.width(), overlay.height())
        self.assertEqual(rects, [((10, 10, 80, 40), "点这里")])
        center.annotation_btn.click()
        self.assertFalse(overlay.isVisible())  # 关闭即隐藏，不常驻占屏


class TestUnchangedCopy(WiringBase):
    def test_unsafe_label_unchanged(self):
        center = self.make_center()
        texts = [w.text() for w in center.findChildren(QLabel)]
        self.assertIn("Unsafe（高风险动作，开启后逐次确认）", texts)


if __name__ == "__main__":
    unittest.main(verbosity=2)
