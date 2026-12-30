"""11. Annotation teaching mode: draw boxes/arrows on screen to guide the
user; annotations follow content when the page scrolls (SayHand track.rs
simplified). Pure coordinate logic + Qt overlay widget."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPen, QColor
from PySide6.QtWidgets import QWidget

from styles import DANGER_SOFT


class Annotation:
    """A box anchored to content coordinates; screen pos = content - scroll."""
    def __init__(self, x, y, w, h, label=""):
        self.x, self.y, self.w, self.h, self.label = x, y, w, h, label

    def screen_rect(self, scroll_x=0, scroll_y=0):
        return (self.x - scroll_x, self.y - scroll_y, self.w, self.h)

    def visible_in(self, view_w, view_h, scroll_x=0, scroll_y=0):
        sx, sy, w, h = self.screen_rect(scroll_x, scroll_y)
        return sx + w > 0 and sy + h > 0 and sx < view_w and sy < view_h


class AnnotationLayer:
    def __init__(self):
        self.items = []
        self.scroll_x = self.scroll_y = 0

    def add(self, ann):
        self.items.append(ann)
        return ann

    def on_scroll(self, dx, dy):
        self.scroll_x += dx
        self.scroll_y += dy

    def screen_rects(self, view_w, view_h):
        return [(a.screen_rect(self.scroll_x, self.scroll_y), a.label)
                for a in self.items
                if a.visible_in(view_w, view_h, self.scroll_x, self.scroll_y)]

    def clear(self):
        self.items = []


class AnnotationOverlay(QWidget):
    """Transparent click-through overlay that paints the layer.

    默认隐藏、不常驻占屏：控制中心设置页「标注模式」开关（默认关）
    经 set_enabled 控制显隐；关闭即 hide，开启才 show 并重绘红框。
    """
    def __init__(self, layer=None, parent=None):
        super().__init__(parent)
        self.layer = layer or AnnotationLayer()
        self.enabled = False
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.Tool | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.hide()

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self.setVisible(self.enabled)
        if self.enabled:
            self.update()

    def set_annotations(self, annotations):
        """整批替换标注（Annotation 列表，或 (x,y,w,h[,label]) 元组）。
        畸形条目跳过，不让一条坏数据打崩整个标注层。"""
        self.layer.clear()
        for ann in annotations or []:
            try:
                item = ann if isinstance(ann, Annotation) else Annotation(*ann)
                x, y, w, h = (float(item.x), float(item.y),
                              float(item.w), float(item.h))
            except Exception:
                continue
            if w <= 0 or h <= 0:
                continue
            item.x, item.y, item.w, item.h = x, y, w, h
            item.label = str(item.label or "")
            self.layer.add(item)
        if self.enabled:
            self.update()

    def clear_annotations(self):
        self.layer.clear()
        if self.enabled:
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        pen = QPen(QColor(DANGER_SOFT), 3)  # 设计令牌，勿自创标注色
        painter.setPen(pen)
        for (x, y, w, h), label in self.layer.screen_rects(self.width(), self.height()):
            painter.drawRect(x, y, w, h)
            if label:
                painter.drawText(x, max(14, y - 6), label)
        painter.end()
