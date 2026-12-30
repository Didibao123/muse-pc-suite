"""浮标圆角/拖动/吸附/位置持久化/点击区分 offscreen 测试。
Run: QT_QPA_PLATFORM=offscreen python -m unittest test_floatball_drag -v"""
import os, sys, unittest
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from floatball import FloatBall, island_position, snap_position

app = QApplication.instance() or QApplication(sys.argv)


class FakeSettings:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def value(self, key, default=None):
        return self.data.get(key, default)

    def setValue(self, key, value):
        self.data[key] = value

    def sync(self):
        pass

    def remove(self, key):
        self.data.pop(key, None)


def mouse(kind, global_pos, buttons=Qt.LeftButton):
    return QMouseEvent(kind, QPointF(5, 5), QPointF(global_pos),
                       Qt.LeftButton, buttons, Qt.NoModifier)


class TestSnapMath(unittest.TestCase):
    AVAIL = (0, 0, 1919, 1079)

    def test_snaps_to_nearest_edge(self):
        x, y = snap_position(100, 500, 160, 48, self.AVAIL)
        self.assertEqual(x, 12)          # 离左边缘最近 → 贴左
        self.assertEqual(y, 500)
        x, y = snap_position(1700, 500, 160, 48, self.AVAIL)
        self.assertEqual(x, 1919 - 160 + 1 - 12)  # 贴右
        x, y = snap_position(900, 60, 160, 48, self.AVAIL)
        self.assertEqual(y, 12)          # 贴上

    def test_clamps_outside(self):
        x, y = snap_position(-500, 5000, 160, 48, self.AVAIL)
        self.assertGreaterEqual(x, 12)
        self.assertLessEqual(y + 48, 1080)


class TestDragAndPersist(unittest.TestCase):
    def make_ball(self, settings=None):
        ball = FloatBall(enabled=True, settings=settings or FakeSettings())
        ball.show()
        ball.move(200, 200)
        return ball

    def test_drag_moves_snaps_and_persists(self):
        settings = FakeSettings()
        ball = self.make_ball(settings)
        ball.mousePressEvent(mouse(QEvent.MouseButtonPress, QPoint(210, 210)))
        ball.mouseMoveEvent(mouse(QEvent.MouseMove, QPoint(150, 240)))
        self.assertEqual((ball.x(), ball.y()), (140, 230))
        ball.mouseReleaseEvent(mouse(QEvent.MouseButtonRelease, QPoint(150, 240),
                                     buttons=Qt.NoButton))
        # 松手吸附最近边缘（左）并持久化
        self.assertEqual(ball.x(), 12)
        self.assertEqual(settings.data["floatball/pos"], [ball.x(), ball.y()])

    def test_small_move_is_click_not_drag(self):
        settings = FakeSettings()
        ball = self.make_ball(settings)
        ball.mousePressEvent(mouse(QEvent.MouseButtonPress, QPoint(210, 210)))
        ball.mouseMoveEvent(mouse(QEvent.MouseMove, QPoint(212, 211)))
        ball.mouseReleaseEvent(mouse(QEvent.MouseButtonRelease, QPoint(212, 211),
                                     buttons=Qt.NoButton))
        self.assertEqual((ball.x(), ball.y()), (200, 200))
        self.assertNotIn("floatball/pos", settings.data)

    def test_snap_off_keeps_position(self):
        settings = FakeSettings({"floatball/snap": False})
        ball = self.make_ball(settings)
        self.assertFalse(ball.snap_enabled)
        ball.mousePressEvent(mouse(QEvent.MouseButtonPress, QPoint(210, 210)))
        ball.mouseMoveEvent(mouse(QEvent.MouseMove, QPoint(400, 300)))
        ball.mouseReleaseEvent(mouse(QEvent.MouseButtonRelease, QPoint(400, 300),
                                     buttons=Qt.NoButton))
        self.assertEqual((ball.x(), ball.y()), (390, 290))
        self.assertEqual(settings.data["floatball/pos"], [390, 290])

    def test_position_restored_on_start(self):
        settings = FakeSettings({"floatball/pos": [300, 150]})
        ball = FloatBall(enabled=False, settings=settings)
        ball.set_enabled(True)
        self.assertEqual((ball.x(), ball.y()), (300, 150))

    def test_saved_position_offscreen_falls_back(self):
        settings = FakeSettings({"floatball/pos": [99999, 99999]})
        ball = FloatBall(enabled=False, settings=settings)
        ball.set_enabled(True)
        self.assertLess(ball.x(), 5000)
        self.assertTrue(ball._island_anchored)  # 无效保存位 → 灵动岛默认位

    def test_default_is_top_center_island(self):
        self.assertEqual(island_position(160, 48, (0, 0, 1919, 1079)),
                         ((1920 - 160) // 2, 12))
        ball = FloatBall(enabled=False, settings=FakeSettings())
        ball.set_enabled(True)
        g = app.primaryScreen().availableGeometry()
        self.assertTrue(ball._island_anchored)
        self.assertEqual(ball.y(), g.top() + 12)
        self.assertAlmostEqual(ball.x() + ball.width() / 2,
                               g.left() + g.width() / 2, delta=1)

    def test_expansion_keeps_island_anchor(self):
        ball = FloatBall(enabled=False, settings=FakeSettings())
        ball.set_enabled(True)
        ball.apply_state({"state": "confirm", "text": "待确认 1 个动作",
                          "detail": {"recent": [{"label": "写文件：x.md",
                                                 "ok": True}],
                                     "today_count": 3, "pending": 1}})
        top = ball.y()
        ball.toggle_expanded()
        g = app.primaryScreen().availableGeometry()
        self.assertEqual(ball.y(), top)  # 向下展开，不顶出屏幕
        self.assertAlmostEqual(ball.x() + ball.width() / 2,
                               g.left() + g.width() / 2, delta=1)

    def test_dragged_position_respected_and_restore(self):
        settings = FakeSettings({"floatball/pos": [300, 150]})
        ball = FloatBall(enabled=False, settings=settings)
        ball.set_enabled(True)
        self.assertEqual((ball.x(), ball.y()), (300, 150))
        self.assertFalse(ball._island_anchored)
        ball.restore_default_position()
        self.assertNotIn("floatball/pos", settings.data)
        self.assertTrue(ball._island_anchored)
        g = app.primaryScreen().availableGeometry()
        self.assertEqual(ball.y(), g.top() + 12)


class TestShape(unittest.TestCase):
    def test_translucent_rounded_corners(self):
        ball = FloatBall(enabled=True, settings=FakeSettings())
        ball.show_idle()
        ball.show()
        app.processEvents()
        self.assertTrue(ball.testAttribute(Qt.WA_TranslucentBackground))
        img = ball.grab().toImage()
        # 四角透明（圆角外），中心不透明 —— 不是矩形块
        self.assertEqual(img.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(img.pixelColor(img.width() - 1, 0).alpha(), 0)
        self.assertGreater(img.pixelColor(img.width() // 2,
                                          img.height() // 2).alpha(), 200)
        # 胶囊：高度明显小于宽度，圆角半径=半高
        self.assertLess(ball.height(), ball.width())

    def test_idle_short_confirm_expands_with_stop(self):
        ball = FloatBall(enabled=True, settings=FakeSettings())
        ball.show()
        ball.apply_state({"state": "idle", "text": "空闲 · 代理在线"})
        idle_w = ball.width()
        self.assertEqual(ball.label.text(), "空闲")
        self.assertFalse(ball.stop_btn.isVisible())
        ball.apply_state({"state": "confirm", "text": "待确认 2 个动作"})
        self.assertIn("待确认 2", ball.label.text())
        self.assertTrue(ball.stop_btn.isVisible())
        self.assertGreater(ball.width(), idle_w)

    def test_no_focus_steal(self):
        ball = FloatBall(enabled=True, settings=FakeSettings())
        self.assertTrue(ball.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        self.assertEqual(ball.stop_btn.focusPolicy(), Qt.NoFocus)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestResize(unittest.TestCase):
    def grip_event(self, ball, kind, global_pos, buttons=Qt.LeftButton):
        local = QPointF(ball.width() - 5, ball.height() - 5)
        return QMouseEvent(kind, local, QPointF(global_pos),
                           Qt.LeftButton, buttons, Qt.NoModifier)

    def test_grip_drag_scales_and_persists(self):
        settings = FakeSettings()
        ball = FloatBall(enabled=True, settings=settings)
        ball.show(); ball.move(200, 200)
        ball.apply_state({"state": "confirm", "text": "待确认 1 个动作"})
        w0 = ball.width()
        ball.mousePressEvent(self.grip_event(
            ball, QEvent.MouseButtonPress, QPoint(200 + w0, 240)))
        ball.mouseMoveEvent(self.grip_event(
            ball, QEvent.MouseMove, QPoint(200 + w0 + 60, 270)))
        ball.mouseReleaseEvent(self.grip_event(
            ball, QEvent.MouseButtonRelease, QPoint(200 + w0 + 60, 270),
            buttons=Qt.NoButton))
        self.assertGreater(ball.scale, 1.0)
        self.assertGreater(ball.width(), w0)
        self.assertAlmostEqual(settings.data["floatball/scale"], ball.scale)
        self.assertEqual(settings.data["floatball/pos"], [ball.x(), ball.y()])
        self.assertFalse(ball._expanded)  # 缩放不触发展开

    def test_scale_clamped_min_max(self):
        ball = FloatBall(enabled=True, settings=FakeSettings())
        ball.set_scale(99)
        self.assertEqual(ball.scale, 1.6)
        ball.set_scale(0.01)
        self.assertEqual(ball.scale, 0.8)

    def test_scale_restored_on_start(self):
        ball = FloatBall(enabled=True,
                         settings=FakeSettings({"floatball/scale": 1.4}))
        self.assertAlmostEqual(ball.scale, 1.4)
        ball.apply_state({"state": "idle", "text": "空闲"})
        big = ball.width()
        small = FloatBall(enabled=True,
                          settings=FakeSettings({"floatball/scale": 0.8}))
        small.apply_state({"state": "idle", "text": "空闲"})
        self.assertGreater(big, small.width())
