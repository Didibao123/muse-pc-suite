"""10. Status float ball: frameless always-on-top pill showing current task
+ stop button. Default OFF; only shown when explicitly enabled (occupies
screen space, user must opt in). SayHand ball.rs simplified for PySide6.

接线（控制中心设置页开关，默认关）：Center 轮询 agent /health + /metrics
+ /confirmations，经 map_agent_state 映射到本浮标；停止按钮发
stop_requested（Center 调 /admin/stop 真停），停止态显示恢复按钮发
resume_requested（Center 调 /admin/resume）。
"""
import time

from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QRegion
from PySide6.QtWidgets import (QApplication, QWidget, QHBoxLayout,
                               QLabel, QPushButton, QVBoxLayout)

# 阴影留白：窗口比胶囊本体大一圈，阴影画在留白里，圆角外透明且点击穿透
SHADOW_MARGIN = 10
DRAG_THRESHOLD = 4          # 移动超过才算拖动，区分点击
SNAP_MARGIN = 12            # 吸附后离屏幕边缘距离
MIN_SCALE, MAX_SCALE = 0.8, 1.6   # 拖拽缩放范围（字号/内距等比）
GRIP_SIZE = 18              # 右下角缩放手柄热区


def clamp_scale(value):
    try:
        return min(MAX_SCALE, max(MIN_SCALE, float(value)))
    except (TypeError, ValueError):
        return 1.0
from styles import (DOT_COLORS as _DOT_COLORS, RESUME_SOLID,
                    RESUME_SOLID_HOVER, STOP_SOLID, STOP_SOLID_HOVER,
                    SUB, SUB_DARK, TEXT, TEXT_DARK)
import i18n
from i18n import tr
_SHORT_TEXT_KEYS = {"idle": "floatball.idle", "offline": "floatball.offline",
                    "auth": "floatball.auth_failed",
                    "stopped": "floatball.stopped"}


def snap_position(x, y, w, h, avail, margin=SNAP_MARGIN):
    """松手吸附最近屏幕边缘（纯函数）：先夹回可用区，再贴最近一条边。

    avail 为 (left, top, right, bottom) 含端点坐标。返回 (x, y)。
    """
    left, top, right, bottom = avail
    x = min(max(x, left + margin), max(left + margin, right - w + 1 - margin))
    y = min(max(y, top + margin), max(top + margin, bottom - h + 1 - margin))
    dists = {"left": x - left, "right": right - (x + w - 1),
             "top": y - top, "bottom": bottom - (y + h - 1)}
    edge = min(dists, key=dists.get)
    if edge == "left":
        x = left + margin
    elif edge == "right":
        x = right - w + 1 - margin
    elif edge == "top":
        y = top + margin
    else:
        y = bottom - h + 1 - margin
    return x, y


def island_position(w, h, avail, margin=SNAP_MARGIN):
    """灵动岛默认位（纯函数）：主屏顶部居中，离顶 margin。

    avail 为 (left, top, right, bottom) 含端点。宽度变化时以屏幕
    水平中心为锚向两侧对称伸缩，展开详情只向下长、不顶出屏幕。
    """
    left, top, right, bottom = avail
    x = left + (right - left + 1 - w) // 2
    x = min(max(x, left), max(left, right - w + 1))
    return x, top + margin


def _pending_count(confirmations):
    """待确认数：兼容 agent 现行 {"pending":[...]} 与旧 {"items":[...]}。"""
    if not isinstance(confirmations, dict):
        return 0
    for key in ("pending", "items"):
        items = confirmations.get(key)
        if isinstance(items, list):
            return len(items)
    return 0


def _today_count(metrics):
    """今日动作数：agent /metrics 形状 {"metrics": {"today_count": n}}，
    也容忍扁平 {"today_count": n}；拿不到返回 None。"""
    if not isinstance(metrics, dict):
        return None
    inner = metrics.get("metrics") if isinstance(metrics.get("metrics"), dict) else metrics
    value = inner.get("today_count")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def format_elapsed(seconds):
    """已用时长人话：12秒 / 1分05秒 / 1小时02分（随语言）。"""
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return tr("floatball.elapsed_s", s=0)
    if total < 60:
        return tr("floatball.elapsed_s", s=total)
    if total < 3600:
        return tr("floatball.elapsed_ms", m=total // 60, s=total % 60)
    return tr("floatball.elapsed_hm", h=total // 3600,
              m=(total % 3600) // 60)


def _detail(metrics, confirmations):
    """metrics/confirmations → 详情（纯函数）：当前动作/最近动作/今日数/
    延迟/待确认数。只含动作人话标签，不含内容（代理侧已保证）。"""
    inner = {}
    if isinstance(metrics, dict):
        inner = metrics.get("metrics") if isinstance(metrics.get("metrics"), dict) else metrics
    current = inner.get("current") if isinstance(inner.get("current"), dict) else None
    if current and not isinstance(current.get("label"), str):
        current = None
    recent = []
    for item in inner.get("recent") or []:
        if isinstance(item, dict) and isinstance(item.get("label"), str):
            recent.append({"label": item["label"][:60],
                           "ok": bool(item.get("ok"))})
    latency = inner.get("latency_ms") if isinstance(inner.get("latency_ms"), dict) else {}
    return {"current": ({"label": current["label"][:60],
                         "elapsed_s": current.get("elapsed_s") or 0}
                        if current else None),
            "recent": recent[:5],
            "today_count": _today_count(metrics),
            "latency_p50": latency.get("p50"),
            "pending": _pending_count(confirmations)}


def detail_text(detail):
    """详情卡文案（纯函数）：最近几条动作 + 今日数 + 延迟。"""
    if not isinstance(detail, dict):
        return ""
    lines = []
    if detail.get("recent"):
        lines.append(tr("floatball.recent"))
        lines += [f"{'✓' if r['ok'] else '✗'} {r['label']}"
                  for r in detail["recent"]]
    foot = []
    if detail.get("today_count") is not None:
        foot.append(tr("floatball.today_count",
                       n=int(detail["today_count"])))
    if detail.get("latency_p50") is not None:
        foot.append(tr("floatball.latency", ms=detail["latency_p50"]))
    if detail.get("pending"):
        foot.append(tr("floatball.pending_count", n=detail["pending"]))
    if foot:
        lines.append(" · ".join(foot))
    return "\n".join(lines) or tr("floatball.no_records")


def map_agent_state(health, metrics, confirmations, prev_today_count=None, now=None):
    """代理状态 → 浮标状态（纯函数，可单测）。

    返回 {"state", "text", "today_count"}；state ∈
    offline / stopped / confirm / running / idle，优先级即此序。
    agent /metrics 只有聚合计数、没有「当前任务」字段，执行中靠
    today_count 较上次轮询增长推断；首次轮询（prev 为 None）不误报。
    离线时 today_count 回 None，重连后重新起算、不假报执行中。
    """
    now = time.time() if now is None else now
    detail = _detail(metrics, confirmations)
    if not isinstance(health, dict) or not health.get("ok"):
        # 401=代理在线但密钥不对，与真离线分开说，别误导用户重启代理
        from data import is_auth_failure
        if is_auth_failure(health):
            return {"state": "auth", "text": tr("floatball.auth_failed"),
                    "today_count": None, "detail": detail}
        return {"state": "offline", "text": tr("floatball.offline"),
                "today_count": None, "detail": detail}
    today = _today_count(metrics)
    stop_until = health.get("emergency_stop_until")
    if isinstance(stop_until, (int, float)) \
            and not isinstance(stop_until, bool) and stop_until > now:
        return {"state": "stopped", "text": tr("floatball.stopped_frozen"),
                "today_count": today, "detail": detail}
    pending = _pending_count(confirmations)
    if pending:
        return {"state": "confirm",
                "text": tr("floatball.pending", n=pending),
                "today_count": today, "detail": detail}
    current = detail.get("current")
    if current:
        return {"state": "running",
                "text": f"{current['label']} · {format_elapsed(current['elapsed_s'])}",
                "today_count": today, "detail": detail}
    if today is not None and prev_today_count is not None and today > prev_today_count:
        return {"state": "running",
                "text": tr("floatball.running_today", n=int(today)),
                "today_count": today, "detail": detail}
    return {"state": "idle", "text": tr("floatball.idle_online"),
            "today_count": today, "detail": detail}


class FloatBall(QWidget):
    stop_requested = Signal()
    resume_requested = Signal()
    position_changed = Signal(int, int)

    def __init__(self, enabled=False, parent=None, settings=None, dark=False):
        super().__init__(parent)
        self.enabled = enabled
        self._dark = dark
        # 位置/吸附持久化走 QSettings（与主窗口几何同一处），可注入假存储单测
        self._settings = settings if settings is not None else QSettings("Muse", "PCCenter")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(QCursor(Qt.OpenHandCursor))
        self.dot = QLabel("●")
        self.dot.setObjectName("dot")
        self.label = QLabel(tr("floatball.idle"))
        for lab in (self.dot, self.label):
            lab.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            lab.setStyleSheet("background:transparent;border:none;")
        self.stop_btn = QPushButton(tr("floatball.stop"))
        self.stop_btn.setAccessibleName(tr("floatball.stop_a11y"))
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self.stop_requested.emit)
        self.resume_btn = QPushButton(tr("floatball.resume"))
        self.resume_btn.setAccessibleName(tr("floatball.resume_a11y"))
        self.resume_btn.setObjectName("resumeBtn")
        self.resume_btn.setVisible(False)
        self.resume_btn.clicked.connect(self.resume_requested.emit)
        for btn in (self.stop_btn, self.resume_btn):
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.detail_label = QLabel("")
        self.detail_label.setObjectName("detail")
        self.detail_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.detail_label.setVisible(False)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        top.addWidget(self.dot)
        top.addWidget(self.label)
        top.addWidget(self.stop_btn)
        top.addWidget(self.resume_btn)
        lay = QVBoxLayout(self)
        m = SHADOW_MARGIN
        lay.setContentsMargins(m + 12, m + 5, m + 10, m + 5)
        lay.setSpacing(4)
        lay.addLayout(top)
        lay.addWidget(self.detail_label)
        self._detail = {}
        self._expanded = False
        self._elapsed_base = None   # (elapsed_s, monotonic) 本地每秒刷新
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._on_tick)
        self.state = "idle"
        self._placed = False
        self._island_anchored = False  # 停在默认中上方时宽度变化保持居中
        self._press_global = None
        self._press_window = None
        self._dragging = False
        self._resizing = False
        self._scale = clamp_scale(self._settings.value("floatball/scale", 1.0))
        self._apply_scale()
        if not enabled:
            self.hide()

    # ---------- 外观 ----------
    def set_language(self, pref=None):
        """语言切换即时重译浮标文案（当前状态/按钮/详情）。"""
        if pref is not None:
            i18n.set_language(pref)
        self.stop_btn.setText(tr("floatball.stop"))
        self.stop_btn.setAccessibleName(tr("floatball.stop_a11y"))
        self.resume_btn.setText(tr("floatball.resume"))
        self.resume_btn.setAccessibleName(tr("floatball.resume_a11y"))
        key = _SHORT_TEXT_KEYS.get(self.state)
        if key:
            self.label.setText(tr(key))
        self._refresh_detail()
        self.adjustSize()
        self.update()

    def set_dark(self, dark):
        self._dark = bool(dark)
        self._apply_style()
        self.update()

    @property
    def scale(self):
        return self._scale

    def set_scale(self, value, persist=False):
        self._scale = clamp_scale(value)
        self._apply_scale()
        self.adjustSize()
        if persist:
            self._settings.setValue("floatball/scale", self._scale)
            if hasattr(self._settings, "sync"):
                self._settings.sync()

    def _apply_scale(self):
        lay = self.layout()
        if lay is not None:
            m = SHADOW_MARGIN
            lay.setContentsMargins(m + round(12 * self._scale),
                                   m + round(5 * self._scale),
                                   m + round(10 * self._scale),
                                   m + round(5 * self._scale))
        self._apply_style()

    def _apply_style(self):
        text = TEXT_DARK if self._dark else TEXT
        fs = round(13 * self._scale)
        self.label.setStyleSheet(
            f"color:{text};font-size:{fs}px;background:transparent;border:none;")
        self.dot.setStyleSheet(
            f"color:{_DOT_COLORS.get(self.state, SUB_DARK)};"
            f"font-size:{round(10 * self._scale)}px;"
            "background:transparent;border:none;")
        btn = ("QPushButton{color:#fff;border:none;"
               f"border-radius:{round(11 * self._scale)}px;"
               f"padding:{round(3 * self._scale)}px {round(13 * self._scale)}px;"
               f"font-size:{fs}px;font-weight:600;background:{STOP_SOLID};}}"
               f"QPushButton:hover{{background:{STOP_SOLID_HOVER};}}"
               f"QPushButton#resumeBtn{{background:{RESUME_SOLID};}}"
               f"QPushButton#resumeBtn:hover{{background:{RESUME_SOLID_HOVER};}}")
        self.stop_btn.setStyleSheet(btn)
        self.resume_btn.setStyleSheet(btn)
        sub = SUB_DARK if self._dark else SUB
        self.detail_label.setStyleSheet(
            f"color:{sub};font-size:{round(12 * self._scale)}px;"
            "background:transparent;border:none;")

    def _pill_rect(self):
        m = SHADOW_MARGIN
        return QRect(m, m, max(0, self.width() - 2 * m),
                     max(0, self.height() - 2 * m))

    def paintEvent(self, event):
        # 自绘胶囊：透明窗口 + 圆角本体 + 柔和阴影，不再是矩形块
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pill = self._pill_rect()
        radius = min(18.0, pill.height() / 2) if self._expanded else pill.height() / 2
        for i in range(4, 0, -1):  # 由外向内叠半透明圆角矩形模拟柔影
            shadow = pill.adjusted(-i, -i + 2, i, i + 2)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 10))
            painter.drawRoundedRect(shadow, radius + i, radius + i)
        bg = QColor(44, 44, 46, 242) if self._dark else QColor(255, 255, 255, 242)
        painter.setBrush(bg)
        painter.drawRoundedRect(pill, radius, radius)
        # 右下角缩放手柄：三条短斜线，克制提示可拖拽变大变小
        grip_color = QColor(255, 255, 255, 90) if self._dark else QColor(0, 0, 0, 70)
        painter.setPen(grip_color)
        gx, gy = pill.right() - 4, pill.bottom() - 4
        for i in (0, 4, 8):
            painter.drawLine(gx - i, gy, gx, gy - i)
        painter.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 圆角外区域点击穿透：mask 只留胶囊+阴影的圆角形状
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        r = min(18.0, rect.height() / 2) if self._expanded else rect.height() / 2
        path.addRoundedRect(rect, r, r)
        self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    # ---------- 拖动 / 吸附 / 位置持久化 ----------
    @property
    def snap_enabled(self):
        value = self._settings.value("floatball/snap", True)
        return value not in (False, "false", "False", 0)

    def set_snap_enabled(self, on):
        self._settings.setValue("floatball/snap", bool(on))

    def _saved_position(self):
        raw = self._settings.value("floatball/pos", None)
        try:
            if raw is None:
                return None
            x, y = int(raw[0]), int(raw[1])
        except Exception:
            return None
        for screen in QApplication.screens():
            if screen.availableGeometry().contains(QPoint(x + 20, y + 20)):
                return x, y
        return None  # 保存位置已不在任何屏幕（拔了显示器等）→ 回默认

    def _persist_position(self):
        self._settings.setValue("floatball/pos", [self.x(), self.y()])
        if hasattr(self._settings, "sync"):
            self._settings.sync()
        self.position_changed.emit(self.x(), self.y())

    def _avail_tuple(self):
        screen = QApplication.screenAt(self.frameGeometry().center()) \
            or QApplication.primaryScreen()
        if screen is None:
            return None
        g = screen.availableGeometry()
        return g.left(), g.top(), g.right(), g.bottom()

    def snap_to_edge(self):
        avail = self._avail_tuple()
        if avail is None:
            return
        x, y = snap_position(self.x(), self.y(), self.width(),
                             self.height(), avail)
        self.move(x, y)

    def _in_grip(self, pos):
        return (pos.x() >= self.width() - GRIP_SIZE
                and pos.y() >= self.height() - GRIP_SIZE)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._press_window = self.pos()
            self._dragging = False
            self._resizing = self._in_grip(event.position().toPoint())
            self._press_scale = self._scale
            self._press_width = max(1, self.width())
            self.setCursor(QCursor(Qt.SizeFDiagCursor if self._resizing
                                   else Qt.ClosedHandCursor))
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_global is None:
            self.setCursor(QCursor(Qt.SizeFDiagCursor
                                   if self._in_grip(event.position().toPoint())
                                   else Qt.OpenHandCursor))
        if self._press_global is not None and event.buttons() & Qt.LeftButton:
            delta = event.globalPosition().toPoint() - self._press_global
            if self._resizing:
                if delta.manhattanLength() >= DRAG_THRESHOLD:
                    self._dragging = True  # 借标记：松手不触发展开/吸附
                    self.set_scale(self._press_scale
                                   * (self._press_width + delta.x())
                                   / self._press_width)
                return
            if not self._dragging and delta.manhattanLength() < DRAG_THRESHOLD:
                return  # 未过阈值仍算点击，不挪窗
            self._dragging = True
            self.move(self._press_window + delta)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._press_global is not None:
            if self._resizing and self._dragging:
                self.set_scale(self._scale, persist=True)
                self._persist_position()
            elif self._dragging:
                self._island_anchored = False  # 用户拖过就尊重保存位置
                if self.snap_enabled:
                    self.snap_to_edge()
                self._persist_position()
            elif not self._resizing:
                self.toggle_expanded()
            self._resizing = False
            self._press_global = None
            self._press_window = None
            self._dragging = False
            self.setCursor(QCursor(Qt.OpenHandCursor))
        super().mouseReleaseEvent(event)

    # ---------- 显隐 / 状态 ----------
    def set_enabled(self, enabled):
        self.enabled = enabled
        self.setVisible(enabled)
        if enabled:
            self.adjustSize()
            self._place_default()
            self.raise_()

    def _island_xy(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            return None
        g = screen.availableGeometry().intersected(screen.geometry())
        return island_position(self.width(), self.height(),
                               (g.left(), g.top(), g.right(), g.bottom()))

    def _place_default(self):
        """首次显示：优先恢复上次拖到的位置，没有才停主屏顶部居中
        （灵动岛式）；展开时保持居中锚点、向下展开。"""
        if self._placed:
            return
        self.adjustSize()
        saved = self._saved_position()
        if saved is not None:
            self.move(*saved)
            self._island_anchored = False
            self._placed = True
            return
        xy = self._island_xy()
        if xy is None:
            return
        self.move(*xy)
        self._island_anchored = True
        self._placed = True

    def restore_default_position(self):
        """回到灵动岛默认位（屏幕中上方），清掉保存位置。"""
        if hasattr(self._settings, "remove"):
            self._settings.remove("floatball/pos")
        else:
            self._settings.setValue("floatball/pos", None)
        if hasattr(self._settings, "sync"):
            self._settings.sync()
        self.adjustSize()
        xy = self._island_xy()
        if xy is not None:
            self.move(*xy)
        self._island_anchored = True
        self._placed = True
        self.position_changed.emit(self.x(), self.y())

    def _recenter_if_island(self):
        """锚定灵动岛时，尺寸变化后重新顶部居中（两侧对称伸缩）。"""
        if not self._island_anchored:
            return
        xy = self._island_xy()
        if xy is not None:
            self.move(*xy)

    def _clamp_to_screen(self):
        avail = self._avail_tuple()
        if avail is None:
            return
        left, top, right, bottom = avail
        x = min(max(self.x(), left), max(left, right - self.width() + 1))
        y = min(max(self.y(), top), max(top, bottom - self.height() + 1))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def _show_state(self, state, text, stop=False, resume=False):
        self.state = state
        key = _SHORT_TEXT_KEYS.get(state)
        self.label.setText(tr(key) if key else text)
        self.stop_btn.setVisible(stop)
        self.resume_btn.setVisible(resume)
        self._apply_style()
        self._refresh_detail()
        if self.enabled:
            self.show()
            self._place_default()
        self.adjustSize()
        if self.enabled:
            self._recenter_if_island()
            self._clamp_to_screen()  # 展开变宽时不越出屏幕
        self.update()

    def toggle_expanded(self):
        self._expanded = not self._expanded
        self._refresh_detail()
        self.adjustSize()
        if self.enabled:
            self._recenter_if_island()
            self._clamp_to_screen()
        self.update()

    def _refresh_detail(self):
        show = self._expanded and self.state not in ("idle", "offline", "auth")
        self.detail_label.setText(detail_text(self._detail))
        self.detail_label.setVisible(show)

    def _on_tick(self):
        if self.state == "running" and self._elapsed_base:
            elapsed, mono = self._elapsed_base
            label = (self._detail.get("current") or {}).get(
                "label", tr("floatball.running_label"))
            self.label.setText(
                f"{label} · {format_elapsed(elapsed + time.monotonic() - mono)}")
            self.adjustSize()
            self._recenter_if_island()

    def apply_state(self, mapped):
        """吃 map_agent_state 的结果，一处决定按钮显隐。"""
        self._detail = mapped.get("detail") or {}
        current = self._detail.get("current")
        self._elapsed_base = ((current["elapsed_s"], time.monotonic())
                              if current else None)
        if current:
            self._tick.start()
        else:
            self._tick.stop()
        state = mapped.get("state", "idle")
        self._show_state(state, mapped.get("text", tr("floatball.idle")),
                         stop=state in ("running", "confirm"),
                         resume=state == "stopped")

    def show_task(self, name):
        self._show_state("running", tr("floatball.doing", name=name),
                         stop=True)

    def show_idle(self):
        self._show_state("idle", tr("floatball.idle"))

    def show_confirm(self, question):
        self._show_state("confirm", question, stop=True)

    def show_offline(self):
        self._show_state("offline", tr("floatball.offline"))

    def show_stopped(self):
        self._show_state("stopped", tr("floatball.stopped"), resume=True)
