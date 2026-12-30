"""通用组件：卡片、状态 pill、行、页面骨架等无业务逻辑的拼装件。

只设 objectName，颜色/背景全在 styles.py（守层叠教训：标签/框架 transparent，
背景只给 #card/#permRow 等卡片层）。
"""
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QPushButton, QFrame, QSizePolicy)

from i18n import tr


def make_label(text, object_name=None, word_wrap=False):
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    if word_wrap:
        label.setWordWrap(True)
    if text:
        label.setAccessibleName(text.replace("\n", " "))
    return label


def make_button(text, object_name="btn", accessible_name=None):
    btn = QPushButton(text)
    btn.setObjectName(object_name)
    # 无障碍名默认取按钮文案（随语言）；上下文更具体的由调用方覆盖
    btn.setAccessibleName(accessible_name or text)
    return btn


def pairing_message(address, code):
    """一键复制给 Muse 的完整一句话：地址+配对码+按 SKILL 配对自检指令。

    不含主密钥；提醒配对码 10 分钟有效、只能用一次，要及时发送。
    与 muse-agent-pc/wizard_qt.py 同文案，改一处同步另一处。
    """
    return tr("msg.pairing", address=address, code=code)


def connector_message(address, mode):
    """连接器接入说明一键复制：地址+模式+安全卡片口径，不含令牌。
    与 agent core/connector.py 同文案，改一处同步另一处。"""
    mode_key = {"lan": "msg.connector_lan", "public": "msg.connector_public",
                "off": "msg.connector_off"}.get(mode)
    mode_text = tr(mode_key) if mode_key else mode
    return tr("msg.connector", address=address, mode=mode_text)


def format_pairing_countdown(expires, now):
    """配对码剩余时间文案（次级文案令牌展示，不自创样式）。"""
    if not expires:
        return tr("countdown.pairing_valid")
    remain = int(expires - now)
    if remain <= 0:
        return tr("countdown.pairing_expired")
    return tr("countdown.pairing_remain",
              mm=remain // 60, ss=remain % 60)


def pairing_refresh_decision(has_code, expires, now, pending_count,
                             consumed=False):
    """倒计时每秒决策：wait 等待 / hold 待确认冻结 / refresh 换新码 / none 无码。"""
    if pending_count:
        return "hold"
    if consumed:
        return "refresh"
    if not has_code:
        return "none"
    if expires and now >= expires:
        return "refresh"
    return "wait"


def copy_text(text, clipboard=None):
    """写剪贴板并读回校验，成功 True；剪贴板不可用/异常 False。"""
    try:
        from PySide6.QtWidgets import QApplication
        cb = clipboard if clipboard is not None else QApplication.clipboard()
        if cb is None:
            return False
        cb.setText(text)
        return cb.text() == text
    except Exception:
        return False


def make_copy_button(label, get_text, object_name="smallBtn", feedback=None,
                     feedback_text=None):
    """一键复制按钮：成功短暂变「已复制」，失败给人话提示。"""
    from PySide6.QtCore import QTimer
    btn = make_button(label, object_name)

    def _restore():
        try:
            btn.setText(label)
        except RuntimeError:  # 控件已销毁
            pass

    def _on_click():
        ok = copy_text(get_text())
        btn.setText(tr("common.copied") if ok else tr("common.copy_failed"))
        if feedback is not None:
            feedback.setText(
                (feedback_text or tr("common.copy_done_send"))
                if ok else tr("common.copy_failed_manual"))
        QTimer.singleShot(1600, _restore)

    btn.clicked.connect(_on_click)
    return btn


def card(title, desc, btn_text=None):
    """服务卡片：标题 + 描述 + 状态 pill + 按钮。返回 (frame, status, btn)。"""
    f = QFrame()
    f.setObjectName("card")
    f.setMaximumHeight(148)
    f.setMinimumHeight(124)
    f.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    lay = QVBoxLayout(f)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(6)
    row = QHBoxLayout()
    status = make_label(tr("service.checking"), "pillOff")
    btn = make_button(btn_text or tr("common.restart"),
                      accessible_name=tr("a11y.service_restart", name=title))
    row.addWidget(status)
    row.addStretch()
    row.addWidget(btn)
    lay.addWidget(make_label(title, "cardTitle"))
    lay.addWidget(make_label(desc, "cardDesc", word_wrap=True))
    lay.addLayout(row)
    return f, status, btn


def health_card(title):
    """健康指标小卡：标题 + 大字数值。返回 (frame, value_label)。"""
    f = QFrame()
    f.setObjectName("card")
    f.setMaximumHeight(104)
    f.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(4)
    value = make_label(tr("service.checking_dots"), "healthVal",
                       word_wrap=True)
    lay.addWidget(make_label(title, "cardDesc"))
    lay.addWidget(value)
    return f, value


def set_pill(label, text, on):
    label.setText(text)
    label.setObjectName("pillOn" if on else "pillOff")
    label.style().unpolish(label)
    label.style().polish(label)


def row_frame():
    """整行卡片（权限行/设置行/待确认行共用）。返回 (frame, hbox)。"""
    f = QFrame()
    f.setObjectName("permRow")
    lay = QHBoxLayout(f)
    lay.setContentsMargins(18, 12, 14, 12)
    lay.setSpacing(12)
    return f, lay


def page_scaffold(title, spacing):
    """五页共用骨架：统一边距 + 大标题。返回 (page, vbox)。"""
    page = QWidget()
    lay = QVBoxLayout(page)
    lay.setContentsMargins(36, 30, 36, 30)
    lay.setSpacing(spacing)
    lay.addWidget(make_label(title, "title"))
    return page, lay


def _make_scroll_area():
    """平滑滚动区：滚轮动画步进、触控板 pixelDelta 直跟、触摸惯性、
    滚动条常显可拖。默认 QScrollArea 步长小且无动画，滑动发涩。"""
    from PySide6.QtCore import Qt, QPropertyAnimation, QEasingCurve
    from PySide6.QtWidgets import QScrollArea, QScroller

    class _Area(QScrollArea):
        def __init__(self):
            super().__init__()
            self._target = None
            self._anim = QPropertyAnimation(
                self.verticalScrollBar(), b"value", self)
            self._anim.setDuration(220)
            self._anim.setEasingCurve(QEasingCurve.OutCubic)
            bar = self.verticalScrollBar()
            bar.setSingleStep(56)
            bar.setPageStep(420)
            QScroller.grabGesture(
                self.viewport(), QScroller.TouchGesture)

        def wheelEvent(self, event):
            bar = self.verticalScrollBar()
            if bar.maximum() <= 0:
                return super().wheelEvent(event)
            pixel = event.pixelDelta().y()
            if pixel:
                # 触控板：像素级直跟，不做动画不滞后
                self._anim.stop()
                self._target = None
                bar.setValue(bar.value() - pixel)
                event.accept()
                return
            steps = event.angleDelta().y() / 120.0
            if not steps:
                return super().wheelEvent(event)
            base = self._target if self._target is not None \
                else bar.value()
            self._target = max(
                0, min(bar.maximum(), base - steps * 168))
            self._anim.stop()
            self._anim.setStartValue(bar.value())
            self._anim.setEndValue(int(self._target))
            self._anim.start()
            event.accept()

    return _Area()


def wrap_page(inner):
    """内容限宽 960 并居中：窄窗填满，宽窗不拉成长条、右侧不留大片空白。
    内容超高时滚动，不挤压卡片（总览加快捷区后尤其需要）。"""
    from PySide6.QtCore import Qt
    inner.setMaximumWidth(960)
    inner.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    holder = QWidget()
    outer = QHBoxLayout(holder)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)
    outer.addStretch(1)
    outer.addWidget(inner, 8, Qt.AlignTop)
    outer.addStretch(1)
    scroll = _make_scroll_area()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setStyleSheet(
        "QScrollArea{background:transparent;border:none;}"
        "QScrollArea>QWidget>QWidget{background:transparent;}"
        "QScrollBar:vertical{background:transparent;width:10px;"
        "margin:2px 1px;border:none;}"
        "QScrollBar::handle:vertical{background:rgba(128,128,128,110);"
        "border-radius:5px;min-height:36px;}"
        "QScrollBar::handle:vertical:hover{"
        "background:rgba(128,128,128,170);}"
        "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{"
        "height:0px;}"
        "QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{"
        "background:transparent;}")
    scroll.setWidget(holder)
    return scroll


def clear_layout(layout):
    """清空布局里的全部控件（项目列表/待确认列表重绘前用）。"""
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()  # 立即隐藏，防 deleteLater 前与新内容重叠
            item.widget().deleteLater()
        elif item.layout():
            clear_layout(item.layout())


# ---------- 快捷入口卡片 ----------
def _line_icon(kind, dark=False, size=40):
    """纯黑描边线条占位图标（按类型区分），提不到 exe 图标时用。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    from styles import TEXT, TEXT_DARK
    pen = QPen(QColor(TEXT_DARK if dark else TEXT), 2)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    if kind == "folder":
        p.drawRoundedRect(6, 12, 28, 20, 4, 4)
        p.drawLine(6, 17, 18, 17)
    elif kind == "miniapp":
        p.drawRoundedRect(11, 5, 18, 30, 5, 5)
        p.drawLine(17, 30, 23, 30)
    elif kind == "file":
        p.drawRoundedRect(11, 5, 18, 30, 3, 3)
        p.drawLine(16, 15, 24, 15)
        p.drawLine(16, 21, 24, 21)
    else:  # app 窗口
        p.drawRoundedRect(6, 8, 28, 24, 4, 4)
        p.drawLine(6, 15, 34, 15)
        for x in (11, 17):
            p.drawEllipse(x - 1, 10, 2, 2)
    p.end()
    return pm


def shortcut_icon(path, kind, dark=False, size=40):
    """优先提取文件/exe 真实图标；提不到或不存在用线条占位图标。"""
    import os
    if path and os.path.exists(path):
        try:
            from PySide6.QtCore import QFileInfo, QSize
            from PySide6.QtWidgets import QFileIconProvider
            icon = QFileIconProvider().icon(QFileInfo(path))
            if not icon.isNull():
                pm = icon.pixmap(QSize(size, size))
                if not pm.isNull():
                    return pm
        except Exception:
            pass
    return _line_icon(kind, dark=dark, size=size)


def shortcut_card(proj, dark=False):
    """快捷入口卡：图标+名称+类型，点击区与小按钮由调用方接线。
    返回 (frame, open_btn, up_btn, down_btn, del_btn)。"""
    f = QFrame()
    f.setObjectName("card")
    f.setMinimumHeight(156)
    lay = QVBoxLayout(f)
    lay.setContentsMargins(16, 14, 16, 12)
    lay.setSpacing(6)
    icon = QLabel()
    icon.setPixmap(shortcut_icon(proj.get("path", ""), proj.get("kind", "folder"),
                                 dark=dark))
    lay.addWidget(icon)
    name = proj.get("name") or tr("common.unnamed")
    lay.addWidget(make_label(name, "cardTitle"))
    kind_key = {"app": "shortcut.kind_app", "folder": "shortcut.kind_folder",
                "miniapp": "shortcut.kind_miniapp",
                "file": "shortcut.kind_file"}.get(
                    proj.get("kind"), "shortcut.kind_entry")
    lay.addWidget(make_label(tr(kind_key), "cardDesc"))
    row = QHBoxLayout()
    row.setSpacing(6)
    open_btn = make_button(tr("common.open"), "smallBtn",
                           accessible_name=tr("a11y.shortcut_open", name=name))
    up_btn = make_button("↑", "smallBtn",
                         accessible_name=tr("a11y.shortcut_up", name=name))
    up_btn.setToolTip(tr("shortcut.move_up"))
    down_btn = make_button("↓", "smallBtn",
                           accessible_name=tr("a11y.shortcut_down", name=name))
    down_btn.setToolTip(tr("shortcut.move_down"))
    del_btn = make_button(tr("common.delete"), "dangerBtn",
                          accessible_name=tr("a11y.shortcut_delete", name=name))
    for b in (open_btn, up_btn, down_btn, del_btn):
        row.addWidget(b)
    row.addStretch()
    lay.addLayout(row)
    return f, open_btn, up_btn, down_btn, del_btn


# ---------- 待确认摘要（P0-1：确认不能是盲批） ----------
_CATEGORY_LABEL_KEYS = {
    "read": "cat.read", "write": "cat.write", "exec": "cat.exec",
    "shell": "cat.exec", "gui": "cat.gui", "ui": "cat.gui",
    "unsafe": "cat.unsafe", "launch": "cat.launch",
    "screenshot": "cat.screenshot", "batch": "cat.batch",
    "undo": "cat.undo",
}
_RISK_BY_CATEGORY = {
    "unsafe": "high", "exec": "high", "shell": "high",
    "write": "medium", "gui": "medium", "ui": "medium",
    "launch": "medium", "undo": "medium",
    "read": "low", "screenshot": "low",
}


def _first_text(*values):
    for v in values:
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return str(v)
    return ""


def confirmation_expiry(item):
    """待确认过期时刻（epoch 秒）或 None：summary/item 的
    expires_at 优先，其次 created+ttl。"""
    if not isinstance(item, dict):
        return None
    summary = item.get("summary") if isinstance(item.get("summary"), dict) else {}
    for src in (summary, item):
        exp = src.get("expires_at") or src.get("expires") or src.get("expire_at")
        if isinstance(exp, (int, float)) and not isinstance(exp, bool) and exp > 0:
            return float(exp)
    created = (item.get("created") or summary.get("created")
               or summary.get("created_at"))
    ttl = (summary.get("ttl_seconds") or summary.get("expires_in")
           or item.get("ttl_seconds") or item.get("expires_in"))
    if isinstance(created, (int, float)) and isinstance(ttl, (int, float)):
        return float(created) + float(ttl)
    return None


def format_countdown(expires, now):
    if not expires:
        return tr("countdown.none")
    remain = int(expires - now)
    if remain <= 0:
        return tr("countdown.expired")
    if remain >= 3600:
        return tr("countdown.hours", h=remain // 3600,
                  m=(remain % 3600) // 60)
    return tr("countdown.remain", mm=remain // 60, ss=remain % 60)


_RISK_LABEL_KEYS = {"critical": "risk.critical", "high": "risk.high",
                    "medium": "risk.medium", "low": "risk.low"}


def confirmation_summary_lines(item, now=None):
    """待确认一项 -> [(字段, 值)] 展示行。

    字段来自服务端 summary（core/security.summarize_action：
    type/category/risk_level/risk_reasons/source{kind,name}/
    target/command_preview/cwd/window*/expires_at/expires_in_seconds）；
    summary 缺失时从 action/category 兜底，仍缺的字段明说未提供，
    不让用户对着类别+ID 盲批。
    """
    import time as _time
    now = _time.time() if now is None else now
    item = item if isinstance(item, dict) else {}
    summary = item.get("summary") if isinstance(item.get("summary"), dict) else {}
    action = item.get("action") if isinstance(item.get("action"), dict) else {}
    category = _first_text(summary.get("category"), item.get("category"),
                           summary.get("type"), action.get("type"))
    cat_key = _CATEGORY_LABEL_KEYS.get(category)
    type_text = _first_text(summary.get("type_label"), summary.get("label"),
                            tr(cat_key) if cat_key else "",
                            category) or tr("confirm.action")
    raw_type = _first_text(summary.get("type"), action.get("type"))
    if raw_type and raw_type not in type_text:
        type_text = f"{type_text}（{raw_type}）"
    target = _first_text(summary.get("target"), summary.get("path"),
                         summary.get("window_title"), summary.get("window"),
                         summary.get("app"), action.get("path"),
                         action.get("window"), action.get("app"),
                         action.get("target"))
    control = _first_text(summary.get("control"), summary.get("name"),
                          summary.get("label"))
    if control and control != target:
        control_text = tr("confirm.control", name=control)
        target = f"{target} · {control_text}" if target else control_text
    command = _first_text(summary.get("command_preview"),
                          summary.get("command_head"), summary.get("command"),
                          summary.get("cmd"), action.get("command"),
                          action.get("cmd"))
    if len(command) > 160:
        command = command[:160] + "…"
    src = summary.get("source")
    if isinstance(src, dict):
        source = _first_text(src.get("name"), src.get("kind"))
        kind = _first_text(src.get("kind"))
        if kind and source and kind not in source:
            source = f"{source}（{kind}）"
    else:
        source = _first_text(src, summary.get("origin"),
                             summary.get("token_name"), summary.get("client"),
                             item.get("source"), item.get("origin"))
    risk_raw = _first_text(summary.get("risk_level"), summary.get("risk"),
                           item.get("risk"), _RISK_BY_CATEGORY.get(category))
    risk_key = _RISK_LABEL_KEYS.get(risk_raw.lower()) if risk_raw else None
    risk = (tr(risk_key) if risk_key else risk_raw) if risk_raw else ""
    reasons = summary.get("risk_reasons") or item.get("reasons")
    if isinstance(reasons, list) and reasons:
        reason_text = "；".join(str(r) for r in reasons[:4])
        risk = f"{risk}（{reason_text}）" if risk else reason_text
    lines = [(tr("confirm.field_type"), type_text)]
    if target or not command:
        lines.append((tr("confirm.field_target"),
                      target or tr("confirm.not_provided_caution")))
    if command or category in ("exec", "shell", "unsafe"):
        lines.append((tr("confirm.field_command"),
                      command or tr("confirm.not_provided_caution")))
    cwd = _first_text(summary.get("cwd"))
    if cwd:
        lines.append((tr("confirm.field_cwd"), cwd))
    if isinstance(summary.get("content_bytes"), (int, float)):
        lines.append((tr("confirm.field_size"),
                      tr("confirm.bytes", n=int(summary["content_bytes"]))))
    if isinstance(summary.get("step_count"), (int, float)):
        lines.append((tr("confirm.field_steps"),
                      tr("confirm.steps", n=int(summary["step_count"]))))
    lines.append((tr("confirm.field_source"),
                  source or tr("confirm.not_provided")))
    lines.append((tr("confirm.field_risk"),
                  risk or tr("confirm.not_provided")))
    expires = confirmation_expiry(item)
    if expires is None and isinstance(
            summary.get("expires_in_seconds"), (int, float)):
        expires = now + float(summary["expires_in_seconds"])
    lines.append((tr("confirm.field_countdown"),
                  format_countdown(expires, now)))
    return lines


def confirmation_headline(item):
    """托盘通知/标题用的一行摘要：类型 + 目标或命令首部。"""
    lines = dict(confirmation_summary_lines(item))
    detail = (lines.get(tr("confirm.field_command"))
              or lines.get(tr("confirm.field_target")) or "")
    if detail.startswith(tr("confirm.not_provided")):
        detail = ""
    head = lines.get(tr("confirm.field_type"), tr("confirm.action"))
    return f"{head}：{detail[:60]}" if detail else head
