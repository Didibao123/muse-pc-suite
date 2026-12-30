"""浮标详细状态测试：文案生成/展开收起/隐私边界。
Run: QT_QPA_PLATFORM=offscreen python -m unittest test_floatball_detail -v"""
import os, sys, unittest
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from floatball import FloatBall, detail_text, format_elapsed, map_agent_state
from test_floatball_drag import FakeSettings

app = QApplication.instance() or QApplication(sys.argv)

HEALTH = {"ok": True}
METRICS = {"metrics": {
    "today_count": 12,
    "current": {"label": "写文件：项目说明.md", "elapsed_s": 65},
    "recent": [{"label": "点击：微信开发者工具 编译按钮", "ok": True},
               {"label": "执行命令中", "ok": False}],
    "latency_ms": {"p50": 89.0}}}


class TestDetailText(unittest.TestCase):
    def test_format_elapsed(self):
        self.assertEqual(format_elapsed(12), "12秒")
        self.assertEqual(format_elapsed(65), "1分05秒")
        self.assertEqual(format_elapsed(3720), "1小时02分")
        self.assertEqual(format_elapsed(None), "0秒")

    def test_running_shows_action_and_elapsed(self):
        mapped = map_agent_state(HEALTH, METRICS, {"pending": []})
        self.assertEqual(mapped["state"], "running")
        self.assertEqual(mapped["text"], "写文件：项目说明.md · 1分05秒")
        self.assertEqual(mapped["detail"]["pending"], 0)

    def test_confirm_shows_pending_count(self):
        mapped = map_agent_state(HEALTH, METRICS,
                                 {"pending": [{"id": 1}, {"id": 2}]})
        self.assertEqual(mapped["state"], "confirm")
        self.assertIn("待确认 2", mapped["text"])
        self.assertIn("待确认 2 个", detail_text(mapped["detail"]))

    def test_detail_text_recent_today_latency(self):
        mapped = map_agent_state(HEALTH, METRICS, {"pending": []})
        text = detail_text(mapped["detail"])
        self.assertIn("✓ 点击：微信开发者工具 编译按钮", text)
        self.assertIn("✗ 执行命令中", text)
        self.assertIn("今日 12 个动作", text)
        self.assertIn("延迟 89.0ms", text)

    def test_idle_no_current(self):
        mapped = map_agent_state(HEALTH, {"metrics": {"today_count": 3}},
                                 {"pending": []}, prev_today_count=3)
        self.assertEqual(mapped["state"], "idle")
        self.assertIsNone(mapped["detail"]["current"])


class TestExpandCollapse(unittest.TestCase):
    def click(self, ball):
        for kind, buttons in ((QEvent.MouseButtonPress, Qt.LeftButton),
                              (QEvent.MouseButtonRelease, Qt.NoButton)):
            ev = QMouseEvent(kind, QPointF(5, 5), QPointF(205, 205),
                             Qt.LeftButton, buttons, Qt.NoModifier)
            (ball.mousePressEvent if kind == QEvent.MouseButtonPress
             else ball.mouseReleaseEvent)(ev)

    def test_click_expands_then_collapses(self):
        ball = FloatBall(enabled=True, settings=FakeSettings())
        ball.show(); ball.move(200, 200)
        ball.apply_state(map_agent_state(HEALTH, METRICS, {"pending": []}))
        self.assertFalse(ball.detail_label.isVisible())
        collapsed_h = ball.height()
        self.click(ball)
        self.assertTrue(ball._expanded)
        self.assertTrue(ball.detail_label.isVisible())
        self.assertIn("最近动作", ball.detail_label.text())
        self.assertGreater(ball.height(), collapsed_h)
        self.click(ball)
        self.assertFalse(ball._expanded)
        self.assertFalse(ball.detail_label.isVisible())

    def test_idle_stays_small_capsule(self):
        ball = FloatBall(enabled=True, settings=FakeSettings())
        ball.show()
        ball.apply_state(map_agent_state(
            HEALTH, {"metrics": {"today_count": 0}}, {"pending": []},
            prev_today_count=0))
        self.click(ball)  # 空闲点开也不展开详情，不打扰
        self.assertFalse(ball.detail_label.isVisible())
        self.assertEqual(ball.label.text(), "空闲")


if __name__ == "__main__":
    unittest.main(verbosity=2)
