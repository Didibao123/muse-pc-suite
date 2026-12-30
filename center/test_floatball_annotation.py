"""10/11 offscreen tests. Run: QT_QPA_PLATFORM=offscreen python -m unittest test_floatball_annotation -v"""
import os, sys, unittest
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from floatball import FloatBall
from annotation import Annotation, AnnotationLayer, AnnotationOverlay

app = QApplication.instance() or QApplication(sys.argv)

class T10FloatBall(unittest.TestCase):
    def test_default_off_hidden(self):
        b = FloatBall()
        self.assertFalse(b.enabled); self.assertFalse(b.isVisible())
    def test_state_transitions_and_stop_signal(self):
        b = FloatBall(enabled=True); b.show()
        fired = []
        b.stop_requested.connect(lambda: fired.append(1))
        b.show_task("打开开发者工具")
        self.assertEqual(b.state, "running")
        self.assertIn("打开开发者工具", b.label.text())
        self.assertTrue(b.stop_btn.isVisible())
        b.stop_btn.click()
        self.assertEqual(fired, [1])
        b.show_idle()
        self.assertEqual(b.state, "idle"); self.assertFalse(b.stop_btn.isVisible())
        b.show_confirm("清空回收站？")
        self.assertEqual(b.state, "confirm")

class T11Annotation(unittest.TestCase):
    def test_scroll_follow_math(self):
        layer = AnnotationLayer()
        layer.add(Annotation(100, 200, 50, 30, "点这里"))
        self.assertEqual(layer.screen_rects(1920, 1080)[0][0], (100, 200, 50, 30))
        layer.on_scroll(0, 150)  # page scrolled down: box moves up on screen
        self.assertEqual(layer.screen_rects(1920, 1080)[0][0], (100, 50, 50, 30))
    def test_offscreen_annotations_filtered(self):
        layer = AnnotationLayer()
        layer.add(Annotation(100, 5000, 50, 30))
        self.assertEqual(layer.screen_rects(1920, 1080), [])
    def test_overlay_paints_offscreen(self):
        layer = AnnotationLayer()
        layer.add(Annotation(10, 10, 80, 40, "目标"))
        ov = AnnotationOverlay(layer)
        ov.resize(400, 300); ov.show()
        pix = ov.grab()
        self.assertFalse(pix.isNull())
        img = pix.toImage()
        # border pixel at box corner should be the annotation red-ish color
        c = img.pixelColor(10, 10)
        self.assertGreater(c.red(), 150)

if __name__ == "__main__":
    unittest.main(verbosity=2)
