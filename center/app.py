"""Muse PC 控制中心 v1.0 — 五页：总览/项目/权限/动作/设置。

结构：config.py 配置 / data.py 数据层 / widgets.py 组件 / styles.py 样式，
本文件只留 Center 页面组装、入口与 single_instance。
"""
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                               QLabel, QPushButton, QFrame, QSystemTrayIcon, QMenu, QLineEdit,
                               QListWidget, QStackedWidget, QFileDialog, QInputDialog, QMessageBox,
                               QDialog, QScrollArea, QCheckBox)
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtCore import QObject, QThread, QTimer, QSettings, QEvent, Qt, Signal

import config
import i18n
from i18n import tr
from data import (agent_post, agent_get, agent_health, load_projects, save_projects, ps,  # noqa: F401 旧名兼容
                  DEFAULT_PROJECTS,  # noqa: F401 旧名兼容
                  open_path, open_project, powershell_async, port_open, probe_host,
                  read_audit, request_agent_launch, load_settings, save_settings,
                  add_project_item, remove_project_item, move_project_item,
                  read_agent_config, update_agent_config, detect_tailscale,
                  read_wizard_marker, audit_log_exists, local_device_name,
                  AGENT_TASK_STATUSES, HealthTracker)
from app_picker import AppPickerDialog
import app_scan
from floatball import FloatBall, map_agent_state
from annotation import Annotation, AnnotationOverlay
from styles import (STYLE, DARK_STYLE, OVERALL_OK, OVERALL_OK_DARK,
                    OVERALL_OFFLINE, OVERALL_OFFLINE_DARK, toggle_style)
from widgets import (make_label, make_button, card, health_card, set_pill,
                     row_frame, page_scaffold, wrap_page, clear_layout,
                     shortcut_card, make_copy_button, pairing_message, connector_message,
                     format_pairing_countdown, pairing_refresh_decision,
                     confirmation_summary_lines, confirmation_headline,
                     confirmation_expiry, format_countdown, copy_text)

# 旧名兼容：原 app.py 顶层常量/函数，外部若有引用不用改
AGENT = config.AGENT_URL
KEY_FILE = config.AGENT_KEY_FILE
LOG_FILE = config.AGENT_LOG_FILE
PROJECTS_FILE = config.PROJECTS_FILE


class _FnWorker(QObject):
    """后台结果信号桥：threading 线程跑 fn，finished 回 UI 线程。

    旧版 QThread+moveToThread+started.connect(worker.run) 在真机上
    worker.run 从不执行（探活永远「检测中」），改普通线程+信号桥，
    回调经 Center 的槽方法排队回 UI 线程，不在子线程碰控件。"""
    finished = Signal(object)


class Center(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("root")
        self.resize(920, 640)
        self.setMinimumSize(760, 520)
        self._last_confirm_count = 0
        self._today_actions = 0
        self._agent_online = None     # None 未知 / True 在线 / False 离线
        # 离线判定宽限：单次探活失败不翻状态（代理重启/Tailscale 抖动
        # 不误报），连续失败够次数+跨度才确认，见 data.HealthTracker
        self._health = HealthTracker()
        self._rebuilding_ui = False   # 语言重建防重入/合并连点
        self._pending_language = None
        self._allowed_roots = []
        self._bind_host = ""
        self._notified_confirm_ids = set()
        self._notified_pairing_ids = set()
        self._confirm_countdown_labels = []   # [(label, expires)]
        self._bg_threads = []
        self._bg_callbacks = {}  # token -> on_done，信号桥回 UI 线程取
        self._sig = {}          # 列表签名缓存：不变不重建（性能）
        self._device_name = None        # None=后端未返回，显示本机名
        self._device_tick = -99
        self._approval_on = False
        # 状态浮标/标注模式/深色/语言：settings.json 持久化，重启保持；
        # 语言默认 auto=首次按系统语言（i18n.system_language）
        self._settings = load_settings()
        self._dark = bool(self._settings.get("dark_mode"))
        i18n.set_language(self._settings.get("language", "auto"))
        self.setWindowTitle(tr("app.title"))
        app_inst = QApplication.instance()
        if app_inst is not None and app_inst.property("muse_dark") != self._dark:
            app_inst.setProperty("muse_dark", self._dark)
            app_inst.setStyleSheet(DARK_STYLE if self._dark else STYLE)
        self._floatball_today_count = None
        # 状态浮标 + 标注层：顶层小窗，不挂父窗口（控制中心缩托盘时浮标
        # 仍要在；标注层同理）。默认双关、隐藏、不占屏。
        self.floatball = FloatBall(enabled=False)
        self.floatball.stop_requested.connect(self._on_floatball_stop)
        self.floatball.resume_requested.connect(self._on_floatball_resume)
        self.annotation_overlay = AnnotationOverlay()
        self.floatball.set_dark(self._dark)
        self._root_lay = QHBoxLayout(self)
        self._root_lay.setContentsMargins(0, 0, 0, 0)
        self._root_lay.setSpacing(0)
        self._nav = None
        self._build_ui()
        # 紧急停止快捷键 Ctrl+.（与常见编辑快捷键不冲突，界面已标注）：
        # 应用级，控制中心/浮标任一窗口激活时都可触发
        self._stop_shortcut = QShortcut(QKeySequence("Ctrl+."), self)
        self._stop_shortcut.setContext(Qt.ApplicationShortcut)
        self._stop_shortcut.activated.connect(self._on_floatball_stop)
        # 浮标独立轮询：只在开启时跑，主窗口最小化/缩托盘不停（那正是
        # 浮标的用途）；关闭即停，零开销。
        self.float_timer = QTimer(self)
        self.float_timer.timeout.connect(self._poll_floatball)
        self._apply_floatball_setting()
        self._apply_annotation_setting()
        self._sync_setting_buttons()
        self._sync_wizard_row()
        self.switch_page(0)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(config.POLL_INTERVAL_MS)
        self.pairing_timer = QTimer(self)
        self.pairing_timer.timeout.connect(lambda: self._pairing_tick())
        self.pairing_timer.start(1000)
        # 待确认提醒独立轮询：缩托盘/最小化时主刷新暂停，但待确认
        # 必须照样提醒（系统通知 + 托盘提示），不能等用户打开才知道。
        self.alert_timer = QTimer(self)
        self.alert_timer.timeout.connect(self._poll_pending_alerts)
        self.alert_timer.start(config.POLL_INTERVAL_MS)
        # 探活宽限/离线期退避复查（单次定时，不叠加）
        self._health_recheck_timer = QTimer(self)
        self._health_recheck_timer.setSingleShot(True)
        self._health_recheck_timer.timeout.connect(self._health_recheck)
        self.refresh()

    def _build_ui(self):
        """导航 + 五页组装。语言切换时整套重建即时生效（状态在
        _rebuild_ui 里保留），文案全部经 tr() 取当前语言。"""
        # 左侧导航
        nav = QFrame()
        nav.setObjectName("nav")
        nav.setFixedWidth(196)
        nav_lay = QVBoxLayout(nav)
        nav_lay.setContentsMargins(16, 24, 16, 24)
        nav_lay.setSpacing(8)
        nav_lay.addWidget(make_label(tr("app.brand"), "brand"))
        nav_lay.addWidget(make_label(tr("app.brand_sub"), "brandSub"))
        nav_lay.addSpacing(18)
        self.nav_btns = []
        self.stack = QStackedWidget()
        pages = [("nav.overview", self.page_overview),
                 ("nav.projects", self.page_projects),
                 ("nav.permissions", self.page_permissions),
                 ("nav.actions", self.page_actions),
                 ("nav.settings", self.page_settings)]
        for i, (key, builder) in enumerate(pages):
            name = tr(key)
            btn = make_button(name, "navBtn",
                              accessible_name=tr("a11y.nav", name=name))
            btn.setCheckable(True)
            btn.clicked.connect(lambda _=False, idx=i: self.switch_page(idx))
            nav_lay.addWidget(btn)
            self.nav_btns.append(btn)
            self.stack.addWidget(builder())
        # Tab 顺序：导航五项依次，再进页面内容（创建序即页面序）
        for first, second in zip(self.nav_btns, self.nav_btns[1:]):
            QWidget.setTabOrder(first, second)
        nav_lay.addStretch()
        # 英文状态文案较长，允许换行避免导航底部截断
        self.overall = make_label(tr("overall.checking"), "overall",
                                  word_wrap=True)
        nav_lay.addWidget(self.overall)
        stop_hint = make_label(tr("overall.stop_hint"), "brandSub")
        stop_hint.setAccessibleName(tr("a11y.stop_shortcut"))
        nav_lay.addWidget(stop_hint)
        self._nav = nav
        self._root_lay.addWidget(nav)
        self._root_lay.addWidget(self.stack, 1)
        if hasattr(self, "dark_btn"):
            self.dark_btn.setText(tr("common.on") if self._dark
                                  else tr("common.off"))
            self.dark_btn.setStyleSheet(toggle_style(self._dark, self._dark))

    # ---------- 语言切换重建（防频闪） ----------
    def _scroll_areas(self):
        return [self.stack.widget(i) for i in range(self.stack.count())
                if isinstance(self.stack.widget(i), QScrollArea)]

    def _capture_view_state(self):
        """重建前记下滚动位置/焦点/搜索词，重建后原样恢复，
        切换语言不把用户甩回页首、焦点不丢。"""
        scrolls = [(a.verticalScrollBar().value(),
                    a.horizontalScrollBar().value())
                   for a in self._scroll_areas()]
        focus_key = None
        focused = QApplication.focusWidget()
        if focused is not None and self.isAncestorOf(focused):
            for pref, btn in getattr(self, "language_btns", {}).items():
                if focused is btn:
                    focus_key = ("language", pref)
                    break
            if focus_key is None:
                for i, btn in enumerate(getattr(self, "nav_btns", [])):
                    if focused is btn:
                        focus_key = ("nav", i)
                        break
            if focus_key is None:
                for attr in ("file_search_input", "audit_search"):
                    if focused is getattr(self, attr, None):
                        focus_key = ("attr", attr)
                        break
            if focus_key is None:
                focusable = [w for w in self.findChildren(QWidget)
                             if w.focusPolicy() != Qt.NoFocus]
                if focused in focusable:
                    focus_key = ("index", focusable.index(focused))
        searches = {attr: getattr(self, attr).text()
                    for attr in ("file_search_input", "audit_search")
                    if hasattr(self, attr)}
        return scrolls, focus_key, searches

    def _restore_view_state(self, scrolls, focus_key, searches):
        for attr, text in searches.items():
            field = getattr(self, attr, None)
            if field is not None and text and not field.text():
                field.setText(text)
        areas = self._scroll_areas()

        def _apply_scroll():
            for area, (v, h) in zip(areas, scrolls):
                try:
                    vbar, hbar = (area.verticalScrollBar(),
                                  area.horizontalScrollBar())
                    vbar.setValue(max(vbar.minimum(),
                                      min(v, vbar.maximum())))
                    hbar.setValue(max(hbar.minimum(),
                                      min(h, hbar.maximum())))
                except RuntimeError:
                    pass  # 已被下一次重建替换

        _apply_scroll()
        # 布局/滚动条量程在首帧后才定，下一轮事件再对齐一次
        QTimer.singleShot(0, _apply_scroll)
        if not focus_key:
            return
        kind, value = focus_key
        target = None
        if kind == "language":
            target = getattr(self, "language_btns", {}).get(value)
        elif kind == "nav" and value < len(getattr(self, "nav_btns", [])):
            target = self.nav_btns[value]
        elif kind == "attr":
            target = getattr(self, value, None)
        elif kind == "index":
            focusable = [w for w in self.findChildren(QWidget)
                         if w.focusPolicy() != Qt.NoFocus]
            if value < len(focusable):
                target = focusable[value]
        if target is not None and target.isEnabled():
            def _apply_focus():
                try:
                    if target.isEnabled():
                        # 旧焦点控件被删会让窗口失活，先激活再给焦点，
                        # 否则 setFocus 静默无效、键盘用户焦点丢失
                        if self.isVisible():
                            self.activateWindow()
                        target.setFocus(Qt.OtherFocusReason)
                except RuntimeError:
                    pass

            _apply_focus()
            QTimer.singleShot(0, _apply_focus)

    def _rebuild_ui(self):
        """语言切换即时重建：保留当前页与配对/连接器/模式等状态。

        防频闪：整个重建期间抑制重绘（旧树拆除、新五页组装、状态
        同步都在一帧内完成，中间态不上屏）；旧树先摘下父级再
        deleteLater，不与新树同屏重叠；托盘菜单复用只改文案，
        不新建弹窗/菜单；数据刷新延后到首帧之后，不让同步探活
        堵住新语言界面上屏。滚动位置与焦点恢复见 _capture_view_state。
        """
        page_idx = self.stack.currentIndex()
        scrolls, focus_key, searches = self._capture_view_state()
        keep = {name: getattr(self, name, None) for name in (
            "_pairing_address", "_pairing_code", "_pairing_expires",
            "_pairing_consumed", "_pairing_pending_count",
            "_connector_mode", "_connector_address", "_connector_token",
            "_tailscale_ip", "_approval_on")}
        shell_mode = getattr(self, "_shell_mode", None)
        old_nav, old_stack = self._nav, self.stack
        self.setUpdatesEnabled(False)
        try:
            self._root_lay.removeWidget(old_nav)
            self._root_lay.removeWidget(old_stack)
            old_nav.hide()
            old_stack.hide()
            # 不摘父级：setParent(None) 会让旧树成顶层孤儿窗口堆积
            old_nav.deleteLater()
            old_stack.deleteLater()
            self._sig.clear()       # 新控件树，签名缓存失效
            self._confirm_countdown_labels = []
            self._build_ui()
            for name, value in keep.items():
                if value is not None:
                    setattr(self, name, value)
            if getattr(self, "_pairing_code", ""):
                self._render_pairing_code()
                for btn in getattr(self, "pairing_copy_btns", []):
                    btn.setEnabled(True)
            self._sync_connector_mode(getattr(self, "_connector_mode", "off"))
            if getattr(self, "_connector_token", ""):
                self.connector_copy_token_btn.setEnabled(True)
            if shell_mode:
                self._sync_shell_mode(shell_mode)
            if getattr(self, "_approval_on", False):
                # 文案/样式/无障碍名一起同步到新语言
                self._sync_toggle_btn(self.approval_toggle_btn, True)
            if getattr(self, "_tailscale_ip", ""):
                self.tailscale_rebind_btn.setEnabled(True)
            self._sync_setting_buttons()
            self._sync_wizard_row()
            self._sync_language_buttons()
            self._render_device_name()
            self.setWindowTitle(tr("app.title"))
            tray = getattr(self, "tray", None)
            if tray is not None:
                menu = tray.contextMenu()
                if menu is None:
                    menu = QMenu()
                    menu.addAction(tr("tray.open"), self.show_from_tray)
                    menu.addAction(tr("tray.quit"),
                                   QApplication.instance().quit)
                    tray.setContextMenu(menu)
                else:
                    # 复用同一菜单只换文案，不新建弹窗/菜单（防闪+防泄漏）
                    actions = menu.actions()
                    if len(actions) >= 2:
                        actions[0].setText(tr("tray.open"))
                        actions[1].setText(tr("tray.quit"))
                tray.setToolTip(tr("app.title"))
            self.switch_page(page_idx, refresh=False)
            self._restore_view_state(scrolls, focus_key, searches)
        finally:
            self.setUpdatesEnabled(True)
        self.update()
        # 刷新延后一轮事件：新语言先上屏，同步探活不堵首帧
        QTimer.singleShot(0, self.refresh)

    def set_language(self, pref):
        """设置页语言切换：持久化 + 即时重建界面（含浮标）。

        点当前语言不重建（无谓频闪）；重建中连点只记最后一次，
        当前重建完再应用，不叠多轮拆除/组装。
        """
        if pref not in i18n.PREFS:
            return
        if self._rebuilding_ui:
            self._pending_language = pref
            return
        if pref == self._settings.get("language", "auto"):
            self._sync_language_buttons()
            return
        self._rebuilding_ui = True
        try:
            self._settings["language"] = pref
            self._settings = save_settings(self._settings)
            saved = self._settings.get("_saved", True)
            i18n.set_language(pref)
            self.floatball.setUpdatesEnabled(False)
            try:
                self.floatball.set_language()
            finally:
                self.floatball.setUpdatesEnabled(True)
                self.floatball.update()
            self._rebuild_ui()
            if not saved:
                self.wizard_feedback.setText(
                    tr("settings.language_save_failed"))
        finally:
            self._rebuilding_ui = False
        pending, self._pending_language = self._pending_language, None
        if pending is not None:
            self.set_language(pending)

    def switch_page(self, idx, refresh=True):
        self.stack.setCurrentIndex(idx)
        for i, btn in enumerate(self.nav_btns):
            btn.setChecked(i == idx)
        if not refresh:
            return
        # 切页即刷该页数据：动作页审计/派活、总览探活、设备名，
        # 不等下一轮定时器（只刷可见页，性能）
        if idx == 3 and hasattr(self, "audit"):
            self.refresh_audit()
            self.refresh_agent_tasks()
        elif idx == 0 and hasattr(self, "cards"):
            self.probe_services()
            self.refresh_device()
        elif idx == 4:
            self.refresh_device()

    def _pause_polling(self):
        if self.timer.isActive():
            self.timer.stop()

    def _resume_polling(self):
        if self.isMinimized() or not self.isVisible():
            return
        self.refresh()
        if not self.timer.isActive():
            self.timer.start(config.POLL_INTERVAL_MS)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            if self.isMinimized():
                self._pause_polling()
            elif self.isVisible():
                self._resume_polling()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._pause_polling()

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_ever_shown", False):
            self._ever_shown = True  # 首次显示数据已在 __init__ 刷过，不重复采集
            if not self.timer.isActive():
                self.timer.start(config.POLL_INTERVAL_MS)
            self.probe_services()  # 构造期未显示跳过了探活，显示时补采
            return
        if not self.isMinimized():
            self._resume_polling()

    # ---------- 通用反馈 / 确认 / 后台任务 ----------
    def _confirm(self, title, text):
        """不可逆/高风险动作二次确认，默认停在「否」。"""
        answer = QMessageBox.question(
            self, title, text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return answer == QMessageBox.Yes

    def _bg_done(self, payload):
        """信号桥槽（UI 线程）：按 token 取回调执行。"""
        token, result = payload
        on_done = self._bg_callbacks.pop(token, None)
        if on_done is None:
            return
        try:
            on_done(result)
        except RuntimeError:
            pass  # 窗口已销毁

    def _run_bg(self, fn, on_done):
        """后台线程跑 fn，结果回 UI 线程 on_done(result)；不冻界面。"""
        bridge = _FnWorker(self)
        token = id(bridge)
        self._bg_callbacks[token] = on_done
        bridge.finished.connect(self._bg_done)

        def _work():
            try:
                result = fn()
            except Exception:
                result = None
            try:
                bridge.finished.emit((token, result))
            except RuntimeError:
                pass  # 窗口已销毁

        thread = threading.Thread(target=_work, daemon=True)
        self._bg_threads.append(thread)
        thread.start()
        return thread

    def _show_token_dialog(self, title, token, note):
        """新令牌弹窗：可选中、可复制，复制失败有手动退路。"""
        dlg = QDialog(self)
        dlg.setObjectName("root")
        dlg.setWindowTitle(title)
        dlg.setMinimumWidth(460)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(make_label(title, "cardTitle"))
        lay.addWidget(make_label(note, "cardDesc", word_wrap=True))
        field = QLineEdit(token)
        field.setObjectName("search")
        field.setReadOnly(True)
        field.setCursorPosition(0)
        lay.addWidget(field)
        feedback = make_label("", "cardDesc", word_wrap=True)
        row = QHBoxLayout()
        row.setSpacing(8)
        copy_btn = make_button(tr("token.copy_new"), "primaryBtn")
        field.setAccessibleName(title)

        def _copy():
            if copy_text(token):
                copy_btn.setText(tr("common.copied"))
                feedback.setText(tr("token.copied_note"))
            else:
                field.selectAll()
                field.setFocus()
                feedback.setText(tr("token.copy_manual"))

        copy_btn.clicked.connect(_copy)
        close_btn = make_button(tr("common.close"))
        close_btn.clicked.connect(dlg.accept)
        row.addWidget(copy_btn)
        row.addStretch()
        row.addWidget(close_btn)
        lay.addLayout(row)
        lay.addWidget(feedback)
        dlg.exec()

    def _notify_pending(self, items, kind="confirm"):
        """新待确认/配对请求系统通知（按 ID 去重，缩托盘也发）；
        托盘提示同步待确认数。kind: confirm / pairing。"""
        seen = (self._notified_confirm_ids if kind == "confirm"
                else self._notified_pairing_ids)
        fresh = []
        for it in items:
            iid = str(it.get("id") or it.get("claim_id") or "")
            if iid and iid not in seen:
                seen.add(iid)
                fresh.append(it)
        # 已处理的不再占去重集，同一 ID 不会复用，防集合无限涨
        current = {str(it.get("id") or it.get("claim_id") or "")
                   for it in items}
        seen.intersection_update(current | {str(it.get("id") or
                                                it.get("claim_id") or "")
                                           for it in fresh})
        tray = getattr(self, "tray", None)
        if tray is not None:
            n = len(items) if kind == "confirm" else self._last_confirm_count
            tray.setToolTip(tr("tray.pending", n=n) if n
                            else tr("app.title"))
        if not fresh or tray is None:
            return
        if kind == "confirm":
            head = confirmation_headline(fresh[0])
            more = tr("tray.confirm_more", n=len(items)) \
                if len(items) > 1 else ""
            tray.showMessage(tr("tray.confirm_title"), head + more,
                             QSystemTrayIcon.Warning, 8000)
        else:
            tray.showMessage(tr("app.title"), tr("tray.pairing"),
                             QSystemTrayIcon.Warning, 8000)

    def _poll_pending_alerts(self):
        """缩托盘/最小化期间的待确认轮询：只拉待确认+配对并发通知，
        不重绘页面（打开窗口时主刷新会重绘）。"""
        if self.isVisible() and not self.isMinimized():
            return  # 可见时 refresh 已在轮询，不重复拉
        data = agent_get("/confirmations") or {}
        items = []
        if isinstance(data, dict):
            raw = data.get("pending") or data.get("items") or []
            if isinstance(raw, list):
                items = [it for it in raw if isinstance(it, dict)]
        self._last_confirm_count = len(items)
        self._notify_pending(items, "confirm")
        pdata = agent_get("/admin/pairing/pending") or {}
        pitems = pdata.get("pending") if isinstance(pdata, dict) else None
        pitems = [it for it in pitems if isinstance(it, dict)] \
            if isinstance(pitems, list) else []
        self._notify_pending(pitems, "pairing")

    def open_actions_page(self):
        """托盘点击/通知落点：打开窗口并切到动作页看确认详情。"""
        self.showNormal()
        self.activateWindow()
        self.raise_()
        self.switch_page(3)

    # ---------- 总览 ----------
    def page_overview(self):
        page, lay = page_scaffold(tr("nav.overview"), spacing=16)
        self.banner = make_label("", "banner")
        self.banner.hide()
        lay.addWidget(self.banner)
        self.metrics = make_label("", "cardDesc")
        lay.addWidget(self.metrics)
        # 设备名：后端 /device 返回优先，未就绪降级显示本机名，可改名
        device_row, device_lay = row_frame()
        device_texts = QVBoxLayout()
        device_texts.setSpacing(4)
        self.device_label = make_label("", "cardTitle")
        device_texts.addWidget(self.device_label)
        self.device_note = make_label("", "cardDesc", word_wrap=True)
        device_texts.addWidget(self.device_note)
        device_lay.addLayout(device_texts, 1)
        self.device_rename_btn = make_button(tr("device.rename"))
        self.device_rename_btn.clicked.connect(self.rename_device_ui)
        device_lay.addWidget(self.device_rename_btn)
        lay.addWidget(device_row)
        self.overview_feedback = make_label("", "cardDesc", word_wrap=True)
        lay.addWidget(self.overview_feedback)
        # 快捷入口：与项目页共用 projects.json，自定义添加应用/文件夹/项目
        head = QHBoxLayout()
        head.addWidget(make_label(tr("overview.shortcuts"), "sec"))
        head.addStretch()
        scan_btn = make_button(tr("overview.scan_add"))
        scan_btn.setToolTip(tr("overview.scan_add_tip"))
        scan_btn.clicked.connect(self.scan_add_shortcut)
        head.addWidget(scan_btn)
        add_shortcut = make_button(tr("overview.manual_add"))
        add_shortcut.setToolTip(tr("overview.manual_add_tip"))
        add_shortcut.clicked.connect(self.add_shortcut)
        head.addWidget(add_shortcut)
        lay.addLayout(head)
        self.shortcut_box = QVBoxLayout()
        self.shortcut_box.setSpacing(12)
        lay.addLayout(self.shortcut_box)
        self.render_shortcuts()
        self.service_grid = QGridLayout()
        self.service_grid.setSpacing(14)
        self.cards = {}
        self.service_frames = {}
        from urllib.parse import urlparse as _urlparse
        _port = _urlparse(config.AGENT_URL).port or 8101
        # 内部键保持中文旧名（可见性/探活逻辑与测试引用），显示名走 tr
        specs = [("PC Agent", "PC Agent",
                  tr("service.agent_desc", port=_port)),
                 ("FlaUI 桥", tr("service.flaui"),
                  tr("service.flaui_desc", port=config.FLAUI_PORT)),
                 ("Apollo 串流", tr("service.apollo"),
                  tr("service.apollo_desc")),
                 ("微信开发者工具", tr("service.wechat"),
                  tr("service.wechat_desc"))]
        for name, title, desc in specs:
            f, status, btn = card(title, desc)
            self.cards[name] = status
            self.service_frames[name] = f
            btn.clicked.connect(lambda _=False, n=name: self.restart_service(n))
        self.service_grid.setColumnStretch(0, 1)
        self.service_grid.setColumnStretch(1, 1)
        lay.addLayout(self.service_grid)
        # 作者机器专属服务卡通用检测：没装/没在跑就不显示，不给新用户
        # 看一排与自己无关的离线卡。PC Agent 恒显；其余先按本机存在性
        # 判断，探活结果回来再按进程更新。
        self._service_visible = {"PC Agent": True,
                                 "FlaUI 桥": os.path.exists(config.FLAUI_EXE),
                                 "Apollo 串流": False,
                                 "微信开发者工具": False}
        self._relayout_services()
        lay.addWidget(make_label(tr("overview.file_search"), "sec"))
        search_row = QHBoxLayout(); search_row.setSpacing(8)
        self.file_search_input = QLineEdit()
        self.file_search_input.setPlaceholderText(
            tr("overview.file_search_hint"))
        self.file_search_input.setObjectName("search")
        self.file_search_input.setAccessibleName(tr("a11y.file_search"))
        self.file_search_input.returnPressed.connect(self.search_files)
        search_btn = make_button(tr("common.search"), "primaryBtn")
        search_btn.clicked.connect(self.search_files)
        search_row.addWidget(self.file_search_input, 1)
        search_row.addWidget(search_btn)
        lay.addLayout(search_row)
        self.file_search_box = QVBoxLayout()
        self.file_search_box.setSpacing(8)
        lay.addLayout(self.file_search_box)
        lay.addWidget(make_label(tr("overview.health"), "sec"))
        self.health_grid = QGridLayout()
        self.health_grid.setSpacing(12)
        self.health_cards = {}
        self.health_frames = {}
        health_titles = {"CPU": "health.cpu", "内存": "health.memory",
                         "C 盘剩余": "health.c_free",
                         "E 盘剩余": "health.e_free",
                         "开发者工具": "health.devtools",
                         "占用最高": "health.top"}
        for key, title_key in health_titles.items():
            f, value = health_card(tr(title_key))
            self.health_cards[key] = value
            self.health_frames[key] = f
        for c in range(3):
            self.health_grid.setColumnStretch(c, 1)
        lay.addLayout(self.health_grid)
        # 没有的盘/没装的工具不占卡：按本机实际存在性显示
        self._health_visible = {
            "CPU": True, "内存": True, "占用最高": True,
            "C 盘剩余": os.path.exists("C:\\"),
            "E 盘剩余": os.path.exists("E:\\"),
            "开发者工具": False}
        self._relayout_health()
        lay.addStretch()
        self._render_device_name()
        return wrap_page(page)

    # ---------- 设备名（GET /device，POST /admin/device {name}） ----------
    def _render_device_name(self):
        name = self._device_name or local_device_name()
        for label in (getattr(self, "device_label", None),
                      getattr(self, "settings_device_label", None)):
            if label is not None:
                label.setText(tr("device.name", name=name))
                label.setAccessibleName(tr("device.name", name=name))
        note = tr("device.local_fallback") if not self._device_name else ""
        for label in (getattr(self, "device_note", None),
                      getattr(self, "settings_device_note", None)):
            if label is not None:
                label.setText(note)
        for btn in (getattr(self, "device_rename_btn", None),
                    getattr(self, "settings_device_rename_btn", None)):
            if btn is not None:
                btn.setAccessibleName(tr("a11y.device_rename", name=name))

    def refresh_device(self, force=False):
        """拉设备名（节流：刷新轮次间隔内不重复拉）。后端未就绪/
        离线时保持本机名降级显示，不崩、不假报。"""
        tick = getattr(self, "_refresh_tick", 0)
        if not force and tick - self._device_tick < 6 \
                and self._device_name:
            return
        self._device_tick = tick
        data = agent_get("/device")
        name = None
        if isinstance(data, dict) and data.get("ok") is not False:
            raw = data.get("name")
            if not (isinstance(raw, str) and raw.strip()) \
                    and isinstance(data.get("device"), dict):
                raw = data["device"].get("name")
            if isinstance(raw, str) and raw.strip():
                name = raw.strip()
        if name != self._device_name:
            self._device_name = name
            self._render_device_name()

    def rename_device_ui(self):
        current = self._device_name or local_device_name()
        name, ok = QInputDialog.getText(
            self, tr("device.rename_title"), tr("device.rename_label"),
            text=current)
        if not ok:
            return
        name = name.strip()
        feedback = self.overview_feedback \
            if self.stack.currentIndex() == 0 else self.wizard_feedback
        if not name:
            feedback.setText(tr("device.empty_name"))
            return
        res = agent_post("/admin/device", {"name": name[:64]})
        if isinstance(res, dict) and res.get("ok"):
            new = res.get("name")
            self._device_name = new.strip() \
                if isinstance(new, str) and new.strip() else name[:64]
            self._render_device_name()
            feedback.setText(tr("device.renamed", name=self._device_name))
        else:
            # 后端未就绪/离线：明说未改变，继续显示本机名/旧名
            feedback.setText(tr("device.rename_failed"))

    def _relayout_services(self):
        grid = self.service_grid
        while grid.count():
            grid.takeAt(0)
        visible = [n for n, f in self.service_frames.items()
                   if self._service_visible.get(n)]
        for i, name in enumerate(visible):
            frame = self.service_frames[name]
            # 先入布局再显示：无父级时 show() 会成顶层弹窗闪现
            # （语言切换重建时一串套娃弹窗的根因）
            grid.addWidget(frame, i // 2, i % 2)
            frame.show()
        for name, frame in self.service_frames.items():
            if name not in visible:
                frame.hide()

    def _relayout_health(self):
        grid = self.health_grid
        while grid.count():
            grid.takeAt(0)
        visible = [k for k in self.health_frames
                   if self._health_visible.get(k)]
        for i, key in enumerate(visible):
            frame = self.health_frames[key]
            grid.addWidget(frame, i // 3, i % 3)
            frame.show()
        for key, frame in self.health_frames.items():
            if key not in visible:
                frame.hide()

    def search_files(self):
        q = self.file_search_input.text().strip()
        clear_layout(self.file_search_box)
        if not q:
            self.file_search_box.addWidget(make_label(
                tr("overview.search_empty"), "cardDesc"))
            return
        from urllib.parse import quote as _quote
        data = agent_get(f"/files/search?q={_quote(q)}")
        if not isinstance(data, dict) or data.get("ok") is False:
            # 搜索失败与「没找到」区分：离线时别让用户以为文件不存在
            self.file_search_box.addWidget(make_label(
                tr("overview.search_failed"), "cardDesc", word_wrap=True))
            return
        results = data.get("results")
        if not results:
            self.file_search_box.addWidget(make_label(
                tr("overview.search_none"), "cardDesc", word_wrap=True))
            return
        for rec in results[:10]:
            row, rlay = row_frame()
            texts = QVBoxLayout(); texts.setSpacing(4)
            texts.addWidget(QLabel(str(rec.get("name") or "")))
            texts.addWidget(make_label(str(rec.get("path") or ""),
                                       "cardDesc", word_wrap=True))
            rlay.addLayout(texts, 1)
            open_btn = make_button(tr("overview.open_folder"))
            open_btn.clicked.connect(
                lambda _=False, p=str(rec.get("path") or ""):
                self._open_with_feedback(os.path.dirname(p)))
            rlay.addWidget(open_btn)
            self.file_search_box.addWidget(row)

    # ---------- 快捷入口（总览，数据与项目页共用） ----------
    def render_shortcuts(self):
        clear_layout(self.shortcut_box)
        projects = load_projects()
        if not projects:
            empty = QFrame()
            empty.setObjectName("card")
            elay = QVBoxLayout(empty)
            elay.setContentsMargins(18, 16, 18, 16)
            elay.setSpacing(6)
            elay.addWidget(make_label(tr("overview.no_shortcuts"),
                                      "cardTitle"))
            elay.addWidget(make_label(
                tr("overview.no_shortcuts_desc"),
                "cardDesc", word_wrap=True))
            self.shortcut_box.addWidget(empty)
            return
        grid = QGridLayout()
        grid.setSpacing(12)
        for i, proj in enumerate(projects):
            f, open_btn, up_btn, down_btn, del_btn = shortcut_card(
                proj, dark=self._dark)
            open_btn.clicked.connect(
                lambda _=False, p=proj: self._open_project_feedback(p))
            up_btn.clicked.connect(lambda _=False, idx=i: self.move_shortcut(idx, -1))
            down_btn.clicked.connect(lambda _=False, idx=i: self.move_shortcut(idx, 1))
            del_btn.clicked.connect(lambda _=False, idx=i: self.delete_shortcut(idx))
            up_btn.setEnabled(i > 0)
            down_btn.setEnabled(i < len(projects) - 1)
            grid.addWidget(f, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        self.shortcut_box.addLayout(grid)

    def _sync_project_views(self):
        self.render_shortcuts()
        if hasattr(self, "project_box"):
            self.render_projects()

    def _open_with_feedback(self, path):
        if not open_path(path):
            self.overview_feedback.setText(
                tr("overview.open_failed", path=path))

    def _open_project_feedback(self, proj):
        if not open_project(proj):
            self.overview_feedback.setText(tr(
                "overview.open_project_failed",
                name=proj.get("name", ""), path=proj.get("path", "")))

    def _save_projects_feedback(self, items):
        if not save_projects(items):
            self.overview_feedback.setText(tr("overview.save_failed"))
            return False
        return True

    def add_shortcut(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("shortcut.pick_file"), "",
            tr("shortcut.file_filter"))
        kind = None
        if not path:
            path = QFileDialog.getExistingDirectory(
                self, tr("shortcut.pick_folder"))
            if not path:
                return
            kind = "folder"
        default_name = os.path.splitext(os.path.basename(path.rstrip("\\/")))[0]
        name, ok = QInputDialog.getText(self, tr("shortcut.name_title"),
                                        tr("common.name_label"),
                                        text=default_name)
        if not ok or not name.strip():
            return
        self._save_projects_feedback(add_project_item(
            load_projects(), name.strip(), path.replace("/", "\\"), kind))
        self._sync_project_views()

    def scan_add_shortcut(self):
        """扫描已装软件勾选添加；手动添加入口并列保留。"""
        dlg = AppPickerDialog(load_projects(), dark=self._dark, parent=self)
        if dlg.exec() == AppPickerDialog.Accepted:
            self._save_projects_feedback(app_scan.add_selected(
                load_projects(), dlg.selected()))
            self._sync_project_views()
        elif dlg.manual_requested:
            self.add_shortcut()

    def delete_shortcut(self, index):
        projects = load_projects()
        if not (0 <= index < len(projects)):
            return
        name = projects[index].get("name") or tr("shortcut.this")
        if not self._confirm(tr("shortcut.delete_title"),
                             tr("shortcut.delete_body", name=name)):
            return
        self._save_projects_feedback(
            remove_project_item(projects, index))
        self._sync_project_views()

    def move_shortcut(self, index, delta):
        self._save_projects_feedback(
            move_project_item(load_projects(), index, delta))
        self._sync_project_views()

    # ---------- 项目 ----------
    def page_projects(self):
        page, lay = page_scaffold(tr("nav.projects"), spacing=14)
        self.project_box = QVBoxLayout()
        self.project_box.setSpacing(12)
        lay.addLayout(self.project_box)
        add = make_button(tr("projects.add"))
        add.clicked.connect(self.add_project)
        lay.addWidget(add)
        lay.addStretch()
        self.render_projects()
        return wrap_page(page)

    def render_projects(self):
        clear_layout(self.project_box)
        projects = load_projects()
        if not projects:
            self.project_box.addWidget(make_label(
                tr("projects.empty"), "cardDesc", word_wrap=True))
        for proj in projects:
            f = QFrame()
            f.setObjectName("card")
            row = QHBoxLayout(f)
            info = QVBoxLayout()
            info.addWidget(make_label(
                proj.get("name") or tr("common.unnamed"), "cardTitle"))
            info.addWidget(make_label(proj.get("path", ""), "cardDesc"))
            row.addLayout(info)
            row.addStretch()
            open_btn = make_button(
                tr("common.open"),
                accessible_name=tr("a11y.shortcut_open",
                                   name=proj.get("name", "")))
            open_btn.clicked.connect(
                lambda _=False, p=proj: self._open_project_feedback(p))
            folder_btn = make_button(tr("projects.folder"))
            folder_btn.clicked.connect(
                lambda _=False, p=proj: self._open_with_feedback(p.get("path", "")))
            row.addWidget(open_btn)
            row.addWidget(folder_btn)
            self.project_box.addWidget(f)

    def add_project(self):
        folder = QFileDialog.getExistingDirectory(self, tr("projects.pick"))
        if not folder:
            return
        name, ok = QInputDialog.getText(self, tr("projects.name_title"),
                                        tr("common.name_label"),
                                        text=os.path.basename(folder.rstrip("\\/")))
        if not ok or not name.strip():
            return
        items = load_projects()
        items.append({"name": name.strip(), "path": folder.replace("/", "\\"), "kind": "folder"})
        self._save_projects_feedback(items)
        self._sync_project_views()

    # ---------- 权限 ----------
    def page_permissions(self):
        page, lay = page_scaffold(tr("nav.permissions"), spacing=12)
        self.perm_labels = {}
        for key in ("read", "write", "shell", "gui", "unsafe"):
            label = tr("perm." + key)
            row, rlay = row_frame()
            rlay.addWidget(make_label(label))
            rlay.addStretch()
            state = make_button(tr("common.unknown"), "toggle",
                                accessible_name=tr(
                                    "a11y.perm_toggle", label=label,
                                    state=tr("common.unknown")))
            state.clicked.connect(lambda _=False, k=key: self.toggle_perm(k))
            rlay.addWidget(state)
            self.perm_labels[key] = state
            lay.addWidget(row)
        tools = QHBoxLayout()
        freeze = make_button(tr("perm.freeze_all"), "dangerBtn")
        freeze.clicked.connect(self.freeze_all)
        rotate = make_button(tr("perm.rotate_key"))
        rotate.clicked.connect(self.rotate_key)
        tools.addWidget(freeze)
        tools.addWidget(rotate)
        tools.addStretch()
        lay.addLayout(tools)
        self.perm_feedback = make_label("", "cardDesc", word_wrap=True)
        lay.addWidget(self.perm_feedback)
        # 白名单目录：承诺可在中心调整，这里给真 UI（写代理 config，
        # 代理热重载；添加是扩权，必须二次确认并明示范围）
        lay.addWidget(make_label(tr("perm.roots"), "sec"))
        lay.addWidget(make_label(
            tr("perm.roots_desc"), "cardDesc", word_wrap=True))
        self.roots_box = QVBoxLayout()
        self.roots_box.setSpacing(8)
        lay.addLayout(self.roots_box)
        add_root = make_button(tr("perm.add_root"))
        add_root.clicked.connect(self.add_allowed_root)
        lay.addWidget(add_root, alignment=Qt.AlignLeft)
        lay.addWidget(make_label(tr("perm.tokens"), "sec"))
        lay.addWidget(make_label(
            tr("perm.tokens_desc"), "cardDesc", word_wrap=True))
        self.token_box = QVBoxLayout()
        lay.addLayout(self.token_box)
        lay.addStretch()
        return wrap_page(page)

    def render_allowed_roots(self):
        if not hasattr(self, "roots_box"):
            return
        clear_layout(self.roots_box)
        roots = self._allowed_roots
        if not roots:
            self.roots_box.addWidget(make_label(
                tr("perm.roots_offline"), "cardDesc", word_wrap=True))
            return
        for root in roots:
            row, rlay = row_frame()
            rlay.addWidget(make_label(root, "mono", word_wrap=True), 1)
            del_btn = make_button(tr("common.remove"), "dangerBtn")
            del_btn.setEnabled(len(roots) > 1)
            if len(roots) <= 1:
                del_btn.setToolTip(tr("perm.keep_one_root"))
            del_btn.clicked.connect(
                lambda _=False, r=root: self.remove_allowed_root(r))
            rlay.addWidget(del_btn)
            self.roots_box.addWidget(row)

    def _write_allowed_roots(self, roots, done_text):
        ok, err = update_agent_config({"allowedRoots": roots})
        if ok:
            self._allowed_roots = list(roots)
            self.render_allowed_roots()
            self.perm_feedback.setText(done_text)
        else:
            self.perm_feedback.setText(err)
        return ok

    def add_allowed_root(self):
        folder = QFileDialog.getExistingDirectory(
            self, tr("perm.pick_root"))
        if not folder:
            return
        folder = folder.replace("/", "\\") if os.name == "nt" else folder
        if any(folder.lower() == r.lower() for r in self._allowed_roots):
            self.perm_feedback.setText(tr("perm.root_exists"))
            return
        broad = (len(folder.rstrip("\\/")) <= 2
                 or os.path.normpath(folder) == os.path.expanduser("~"))
        warn = tr("perm.root_broad_warn") if broad else ""
        if not self._confirm(
                tr("perm.add_root_title"),
                tr("perm.add_root_body", folder=folder, warn=warn)):
            self.perm_feedback.setText(tr("perm.add_root_cancelled"))
            return
        self._write_allowed_roots(
            self._allowed_roots + [folder],
            tr("perm.root_added", folder=folder))

    def remove_allowed_root(self, root):
        if len(self._allowed_roots) <= 1:
            self.perm_feedback.setText(tr("perm.keep_one_root_msg"))
            return
        if not self._confirm(
                tr("perm.remove_root_title"),
                tr("perm.remove_root_body", root=root)):
            return
        self._write_allowed_roots(
            [r for r in self._allowed_roots if r != root],
            tr("perm.root_removed", root=root))

    def refresh_tokens(self):
        if not hasattr(self, "token_box"):
            return
        data = agent_get("/admin/keys")
        if not isinstance(data, dict) or data.get("ok") is False:
            if self._sig.get("tokens") == "offline":
                return
            self._sig["tokens"] = "offline"
            clear_layout(self.token_box)
            self.token_box.addWidget(make_label(
                tr("perm.tokens_unreadable"), "cardDesc", word_wrap=True))
            return
        keys = data.get("keys")
        sig = repr(keys)
        if self._sig.get("tokens") == sig:
            return  # 不变不重建（性能）
        self._sig["tokens"] = sig
        clear_layout(self.token_box)
        if not keys:
            self.token_box.addWidget(make_label(
                tr("perm.tokens_empty"), "cardDesc", word_wrap=True))
            return
        for rec in keys:
            name = str(rec.get("name") or "")
            perms = rec.get("permissions")
            perm_text = (tr("perm.token_perms", perms="、".join(
                k for k, v in perms.items() if v))
                if isinstance(perms, dict) and any(perms.values())
                else tr("perm.token_perms_global"))
            state = (tr("perm.token_revoked") if rec.get("revoked")
                     else tr("perm.token_enabled") if rec.get("enabled")
                     else tr("perm.token_disabled"))
            row, rlay = row_frame()
            texts = QVBoxLayout(); texts.setSpacing(4)
            texts.addWidget(make_label(f"{name} · {state}"))
            texts.addWidget(make_label(perm_text, "cardDesc"))
            rlay.addLayout(texts, 1)
            if not rec.get("revoked"):
                toggle = make_button(tr("perm.token_disable")
                                     if rec.get("enabled")
                                     else tr("perm.token_enable"))
                toggle.clicked.connect(
                    lambda _=False, n=name, e=not rec.get("enabled"):
                    self.token_update(n, e))
                rotate = make_button(tr("perm.token_rotate"))
                rotate.clicked.connect(
                    lambda _=False, n=name: self.token_rotate(n))
                revoke = make_button(tr("perm.token_revoke"), "dangerBtn")
                revoke.clicked.connect(
                    lambda _=False, n=name: self.token_revoke(n))
                for b in (toggle, rotate, revoke):
                    rlay.addWidget(b)
            self.token_box.addWidget(row)

    def token_update(self, name, enabled):
        res = agent_post("/admin/keys/update",
                         {"name": name, "enabled": enabled})
        state = tr("perm.token_enabled_verb" if enabled
                   else "perm.token_disabled_verb")
        if isinstance(res, dict) and res.get("ok"):
            self.perm_feedback.setText(
                tr("perm.token_state_changed", name=name, state=state))
        else:
            self.perm_feedback.setText(
                tr("perm.token_state_failed", state=state))
        self._sig.pop("tokens", None)
        self.refresh_tokens()

    def token_rotate(self, name):
        if not self._confirm(
                tr("perm.token_rotate_title"),
                tr("perm.token_rotate_body", name=name)):
            return
        res = agent_post("/admin/keys/rotate", {"name": name})
        if isinstance(res, dict) and res.get("ok"):
            token = res.get("key") or res.get("token") or ""
            if token:
                self._show_token_dialog(
                    tr("perm.token_rotated"), token,
                    tr("perm.token_rotated_note"))
            else:
                QMessageBox.warning(
                    self, tr("perm.token_rotated"),
                    tr("perm.token_rotated_no_value"))
        else:
            QMessageBox.warning(self, tr("perm.rotate_failed"),
                                tr("perm.token_rotate_failed"))
        self._sig.pop("tokens", None)
        self.refresh_tokens()

    def token_revoke(self, name):
        if not self._confirm(
                tr("perm.token_revoke_title"),
                tr("perm.token_revoke_body", name=name)):
            return
        res = agent_post("/admin/keys/revoke", {"name": name})
        if isinstance(res, dict) and res.get("ok"):
            self.perm_feedback.setText(
                tr("perm.token_revoked_msg", name=name))
        else:
            QMessageBox.warning(self, tr("perm.revoke_failed"),
                                tr("perm.token_revoke_failed"))
        self._sig.pop("tokens", None)
        self.refresh_tokens()

    def toggle_perm(self, key):
        h = agent_health()
        perms = h.get("permissions") if isinstance(h, dict) else None
        if not isinstance(perms, dict):
            self.perm_feedback.setText(tr("perm.offline_unknown"))
            return
        cur = perms.get(key) is True
        if key == "unsafe" and not cur and not self._confirm(
                tr("perm.unsafe_title"), tr("perm.unsafe_body")):
            self.perm_feedback.setText(tr("perm.unsafe_cancelled"))
            return
        res = agent_post("/admin/permissions", {"permissions": {key: not cur}})
        if isinstance(res, dict) and res.get("ok"):
            self.perm_feedback.setText(tr(
                "perm.toggled", label=tr("perm.label_" + key),
                state=tr("perm.state_on" if not cur else "perm.state_off")))
        else:
            self.perm_feedback.setText(tr("perm.toggle_failed"))
        self.refresh()

    def freeze_all(self):
        if not self._confirm(tr("perm.freeze_title"),
                             tr("perm.freeze_body")):
            return
        res = agent_post("/admin/permissions", {"permissions":
            {"read": False, "write": False, "shell": False, "gui": False, "unsafe": False}})
        if isinstance(res, dict) and res.get("ok"):
            self.perm_feedback.setText(tr("perm.frozen"))
        else:
            QMessageBox.warning(
                self, tr("perm.freeze_failed_title"),
                tr("perm.freeze_failed"))
        self.refresh()

    def rotate_key(self):
        if not self._confirm(tr("perm.rotate_key_title"),
                             tr("perm.rotate_key_body")):
            return
        res = agent_post("/admin/rotate-key")
        if isinstance(res, dict) and res.get("ok"):
            token = res.get("new_key") or res.get("key") or ""
            if token:
                self._show_token_dialog(
                    tr("perm.key_rotated"), token,
                    tr("perm.key_rotated_note"))
            else:
                QMessageBox.information(self, tr("perm.done"),
                                        tr("perm.key_rotated_short"))
        else:
            QMessageBox.warning(
                self, tr("perm.rotate_failed"),
                tr("perm.key_rotate_failed"))

    # ---------- 动作 ----------
    def page_actions(self):
        page, lay = page_scaffold(tr("nav.actions"), spacing=12)
        self.action_feedback = make_label("", "cardDesc", word_wrap=True)
        lay.addWidget(self.action_feedback)
        lay.addWidget(make_label(tr("actions.pairing_requests"), "sec"))
        self.pairing_box = QVBoxLayout()
        lay.addLayout(self.pairing_box)
        lay.addWidget(make_label(tr("actions.pending"), "sec"))
        lay.addWidget(make_label(tr("actions.pending_hint"), "cardDesc",
                                 word_wrap=True))
        self.confirm_box = QVBoxLayout()
        lay.addLayout(self.confirm_box)
        # Agent 派活 Beta：状态列表 + 待用户确认时确认/拒绝
        lay.addWidget(make_label(tr("agent_tasks.title"), "sec"))
        lay.addWidget(make_label(tr("agent_tasks.beta_note"), "cardDesc",
                                 word_wrap=True))
        self.agent_task_box = QVBoxLayout()
        self.agent_task_box.setSpacing(8)
        lay.addLayout(self.agent_task_box)
        lay.addWidget(make_label(tr("actions.audit"), "sec"))
        self.audit_search = QLineEdit()
        self.audit_search.setPlaceholderText(
            tr("actions.audit_search_hint"))
        self.audit_search.setObjectName("search")
        self.audit_search.setAccessibleName(tr("a11y.audit_search"))
        # 搜索防抖：打字不每键全量读日志（性能）
        self._audit_search_timer = QTimer(self)
        self._audit_search_timer.setSingleShot(True)
        self._audit_search_timer.setInterval(250)
        self._audit_search_timer.timeout.connect(self.refresh_audit)
        self.audit_search.textChanged.connect(
            lambda _t: self._audit_search_timer.start())
        lay.addWidget(self.audit_search)
        self.audit = QListWidget()
        self.audit.setObjectName("audit")
        self.audit.setAccessibleName(tr("a11y.audit_list"))
        lay.addWidget(self.audit, 1)
        return wrap_page(page)

    def refresh_confirmations(self):
        data = agent_get("/confirmations")
        if not isinstance(data, dict) or data.get("ok") is False:
            # 离线 ≠ 暂无待确认：别让用户以为没有动作在等
            if self._sig.get("confirmations") == "offline":
                return
            self._sig["confirmations"] = "offline"
            clear_layout(self.confirm_box)
            self._confirm_countdown_labels = []
            self.confirm_box.addWidget(make_label(
                tr("actions.confirm_unreadable"), "cardDesc",
                word_wrap=True))
            return
        # agent 现行形状 {"pending":[{id,category,summary,...}]}
        raw = data.get("pending") or data.get("items") or []
        items = [it for it in raw if isinstance(it, dict)] \
            if isinstance(raw, list) else []
        self._last_confirm_count = len(items)
        self._notify_pending(items, "confirm")
        sig = repr([(it.get("id"), it.get("category"),
                     it.get("summary")) for it in items])
        if self._sig.get("confirmations") == sig:
            return  # 不变不重建卡片（性能；倒计时标签继续 tick）
        self._sig["confirmations"] = sig
        clear_layout(self.confirm_box)
        self._confirm_countdown_labels = []
        if not items:
            self.confirm_box.addWidget(make_label(
                tr("actions.confirm_empty"), "cardDesc", word_wrap=True))
            return
        for it in items:
            self.confirm_box.addWidget(self._confirmation_card(it))

    def _confirmation_card(self, it):
        """待确认详情卡：类型/目标/命令/来源/风险/倒计时全展示，
        字段来自服务端 summary，缺失明说未提供，不盲批。"""
        frame = QFrame()
        frame.setObjectName("card")
        # 卡片可聚焦：Tab 到卡片/按钮时 Ctrl+Y 批准、Ctrl+N 拒绝
        # （WidgetWithChildren 上下文，焦点不在本卡时不触发，防误触）
        frame.setFocusPolicy(Qt.StrongFocus)
        headline = confirmation_headline(it)
        frame.setAccessibleName(headline)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(6)
        lay.addWidget(make_label(headline, "cardTitle", word_wrap=True))
        expires = confirmation_expiry(it)
        for field, value in confirmation_summary_lines(it):
            row = QHBoxLayout()
            row.setSpacing(12)
            name = make_label(field, "cardDesc")
            name.setFixedWidth(64)
            row.addWidget(name)
            if field == tr("confirm.field_countdown"):
                val = make_label(value, "cardDesc", word_wrap=True)
                self._confirm_countdown_labels.append((val, expires))
            elif field in (tr("confirm.field_target"),
                           tr("confirm.field_command")):
                val = make_label(value, "mono", word_wrap=True)
                val.setTextInteractionFlags(
                    Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            else:
                val = make_label(value, "cardDesc", word_wrap=True)
            row.addWidget(val, 1)
            lay.addLayout(row)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        ok_btn = make_button(
            tr("actions.approve"), "approveBtn",
            accessible_name=tr("actions.approve_a11y", headline=headline))
        no_btn = make_button(
            tr("actions.reject"),
            accessible_name=tr("actions.reject_a11y", headline=headline))
        ok_btn.setToolTip("Ctrl+Y")
        no_btn.setToolTip("Ctrl+N")
        ok_btn.clicked.connect(
            lambda _=False, i=it.get("id"): self.decide(i, True))
        no_btn.clicked.connect(
            lambda _=False, i=it.get("id"): self.decide(i, False))
        for keys, approve in (("Ctrl+Y", True), ("Ctrl+N", False)):
            shortcut = QShortcut(QKeySequence(keys), frame)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(
                lambda a=approve, i=it.get("id"): self.decide(i, a))
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(no_btn)
        btn_row.addStretch()
        lay.addLayout(btn_row)
        return frame

    def refresh_pairing(self):
        """配对请求：Muse 用配对码提交后在这里等本机同意，不批不发凭证。"""
        box = getattr(self, "pairing_box", None)
        if box is None:
            return
        data = agent_get("/admin/pairing/pending")
        if not isinstance(data, dict) or data.get("ok") is False:
            if self._sig.get("pairing") == "offline":
                return
            self._sig["pairing"] = "offline"
            clear_layout(box)
            box.addWidget(make_label(
                tr("actions.pairing_unreadable"), "cardDesc",
                word_wrap=True))
            return
        items = data.get("pending")
        items = [it for it in items if isinstance(it, dict)] \
            if isinstance(items, list) else []
        self._notify_pending(items, "pairing")
        prev_pending = getattr(self, "_pairing_pending_count", 0)
        self._pairing_pending_count = len(items)
        if items and getattr(self, "_pairing_code", ""):
            self._pairing_consumed = True  # 认领已消耗当前码
        self._last_pairing_count = len(items)
        sig = repr([(it.get("claim_id"), it.get("client_name"),
                     it.get("origin")) for it in items])
        if not items:
            # 待确认处理完（同意/拒绝/过期）且码已被消耗：自动生成新码
            if (prev_pending and getattr(self, "_pairing_consumed", False)
                    and getattr(self, "_pairing_code", "")):
                self.generate_pairing_code(auto=True)
        if self._sig.get("pairing") == sig:
            return  # 不变不重建（性能）
        self._sig["pairing"] = sig
        clear_layout(box)
        if not items:
            box.addWidget(make_label(
                tr("actions.pairing_empty"), "cardDesc", word_wrap=True))
            return
        for it in items:
            row, lay = row_frame()
            lay.addWidget(make_label(tr(
                "actions.pairing_request",
                name=it.get("client_name") or "Muse",
                origin=it.get("origin")
                or tr("actions.pairing_unknown_origin"))))
            lay.addStretch()
            ok_btn = make_button(tr("actions.agree_pairing"), "approveBtn")
            no_btn = make_button(tr("actions.reject"))
            ok_btn.clicked.connect(
                lambda _=False, i=it.get("claim_id"): self.decide_pairing(i, True))
            no_btn.clicked.connect(
                lambda _=False, i=it.get("claim_id"): self.decide_pairing(i, False))
            lay.addWidget(ok_btn)
            lay.addWidget(no_btn)
            box.addWidget(row)

    def decide_pairing(self, claim_id, approve):
        if not claim_id:
            return
        res = agent_post("/admin/pairing/approve" if approve
                         else "/admin/pairing/reject",
                         {"claim_id": claim_id})
        if isinstance(res, dict) and res.get("ok"):
            if approve:
                QMessageBox.information(
                    self, tr("actions.pairing_agreed_title"),
                    tr("actions.pairing_agreed"))
            else:
                self.action_feedback.setText(
                    tr("actions.pairing_rejected"))
        else:
            self.action_feedback.setText(tr("actions.pairing_failed"))
        self._sig.pop("pairing", None)
        self.refresh()

    def generate_pairing_code(self, auto=False):
        res = agent_post("/admin/pairing/code")
        if res.get("ok") and res.get("code"):
            self._pairing_address = res.get("address", "")
            self._pairing_code = res["code"]
            self._pairing_expires = res.get("expires_at")
            self._pairing_consumed = False
            self._render_pairing_code()
            for btn in getattr(self, "pairing_copy_btns", []):
                btn.setEnabled(True)
            if auto:
                self.pairing_copy_feedback.setText(
                    tr("actions.pairing_code_refreshed"))
            self._pairing_tick()
        else:
            self.pairing_code_label.setText(tr(
                "actions.pairing_code_failed",
                detail=str(res.get("detail") or res.get("error")
                           or tr("actions.agent_not_running"))))

    def _render_pairing_code(self):
        self.pairing_code_label.setText(tr(
            "actions.pairing_code_text",
            address=self._pairing_address, code=self._pairing_code))

    def _pairing_tick(self, now=None):
        """配对码倒计时每秒更新；过期自动刷新，待确认期间冻结。

        复制按钮读当前 _pairing_code，刷新后复制到的就是新码；旧码在
        代理侧生成新码时立即失效。
        """
        now = time.time() if now is None else now
        for cd_label, expires in getattr(self, "_confirm_countdown_labels", []):
            try:
                cd_label.setText(format_countdown(expires, now))
            except RuntimeError:
                pass
        label = getattr(self, "pairing_countdown_label", None)
        if label is None or not getattr(self, "_pairing_code", ""):
            return
        decision = pairing_refresh_decision(
            True, getattr(self, "_pairing_expires", None), now,
            getattr(self, "_pairing_pending_count", 0),
            consumed=getattr(self, "_pairing_consumed", False))
        if decision == "hold":
            label.setText(tr("actions.pairing_hold"))
        elif decision == "refresh":
            self.generate_pairing_code(auto=True)
        else:
            label.setText(format_pairing_countdown(
                getattr(self, "_pairing_expires", None), now))

    def decide(self, cid, approve):
        if not cid:
            return
        import urllib.parse
        res = agent_post("/confirmations/{}/{}".format(
            urllib.parse.quote(str(cid), safe=""),
            "approve" if approve else "reject"))
        if isinstance(res, dict) and res.get("ok"):
            self.action_feedback.setText(
                tr("actions.decided_approved") if approve
                else tr("actions.decided_rejected"))
        elif isinstance(res, dict) and res.get("error") in (
                "confirmation_not_found_or_expired", "not_found"):
            self.action_feedback.setText(tr("actions.decide_expired"))
        else:
            self.action_feedback.setText(tr("actions.decide_failed"))
        self._sig.pop("confirmations", None)
        self.refresh()

    # ---------- Agent 派活 Beta ----------
    def refresh_agent_tasks(self):
        """GET /agent-tasks -> 列表渲染；后端未就绪/离线降级提示，
        与「暂无派活」区分。只在动作页调用（可见页刷新）。"""
        box = getattr(self, "agent_task_box", None)
        if box is None:
            return
        data = agent_get("/agent-tasks")
        tasks = None
        if isinstance(data, dict) and data.get("ok") is not False:
            raw = data.get("tasks")
            if raw is None:
                raw = data.get("items")
            if isinstance(raw, list):
                tasks = [t for t in raw if isinstance(t, dict)]
        elif isinstance(data, list):
            tasks = [t for t in data if isinstance(t, dict)]
        self.render_agent_tasks(tasks)

    def render_agent_tasks(self, tasks):
        """派活列表渲染（可注入假数据单测）。tasks=None=读不到。"""
        box = getattr(self, "agent_task_box", None)
        if box is None:
            return
        sig = "unreadable" if tasks is None else repr(
            [(t.get("id"), t.get("status"), t.get("title"),
              t.get("summary")) for t in tasks])
        if self._sig.get("agent_tasks") == sig:
            return  # 不变不重建（性能）
        self._sig["agent_tasks"] = sig
        clear_layout(box)
        if tasks is None:
            box.addWidget(make_label(tr("agent_tasks.unreadable"),
                                     "cardDesc", word_wrap=True))
            return
        if not tasks:
            box.addWidget(make_label(tr("agent_tasks.empty"),
                                     "cardDesc", word_wrap=True))
            return
        for task in tasks:
            box.addWidget(self._agent_task_card(task))

    def _agent_task_card(self, task):
        frame = QFrame()
        frame.setObjectName("card")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(6)
        title = str(task.get("title") or task.get("summary")
                    or task.get("prompt") or task.get("description")
                    or tr("agent_tasks.untitled"))
        status = str(task.get("status") or "")
        status_key = "agent_tasks.status_" + status
        status_text = tr(status_key) if status in AGENT_TASK_STATUSES \
            else tr("agent_tasks.status_unknown", status=status or "?")
        head = QHBoxLayout()
        head.addWidget(make_label(title, "cardTitle", word_wrap=True), 1)
        pill = make_label(
            status_text,
            "pillOn" if status == "done" else "pillOff")
        head.addWidget(pill)
        lay.addLayout(head)
        detail = str(task.get("detail") or task.get("description")
                     or "")
        if detail and detail != title:
            lay.addWidget(make_label(detail, "cardDesc", word_wrap=True))
        if task.get("id") is not None:
            lay.addWidget(make_label(
                tr("agent_tasks.meta", id=task.get("id")), "cardDesc"))
        if status == "pending_user_confirm":
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            ok_btn = make_button(
                tr("agent_tasks.confirm"), "approveBtn",
                accessible_name=tr("agent_tasks.confirm_a11y",
                                   title=title))
            no_btn = make_button(
                tr("agent_tasks.reject"),
                accessible_name=tr("agent_tasks.reject_a11y",
                                   title=title))
            ok_btn.clicked.connect(
                lambda _=False, i=task.get("id"):
                self.decide_agent_task(i, True))
            no_btn.clicked.connect(
                lambda _=False, i=task.get("id"):
                self.decide_agent_task(i, False))
            btn_row.addWidget(ok_btn)
            btn_row.addWidget(no_btn)
            btn_row.addStretch()
            lay.addLayout(btn_row)
        return frame

    def decide_agent_task(self, task_id, approve):
        if task_id is None:
            return
        import urllib.parse
        res = agent_post("/admin/agent-tasks/{}/{}".format(
            urllib.parse.quote(str(task_id), safe=""),
            "confirm" if approve else "reject"))
        if isinstance(res, dict) and res.get("ok"):
            self.action_feedback.setText(
                tr("agent_tasks.confirmed") if approve
                else tr("agent_tasks.rejected_msg"))
        else:
            self.action_feedback.setText(
                tr("agent_tasks.decide_failed"))
        self._sig.pop("agent_tasks", None)
        self.refresh_agent_tasks()

    def refresh_audit(self):
        query = self.audit_search.text()
        lines, self._today_actions = read_audit(query)
        if lines:
            shown = lines
        elif query.strip():
            shown = [tr("actions.audit_no_match")]
        elif not audit_log_exists():
            shown = [tr("actions.audit_none_no_log")]
        else:
            shown = [tr("actions.audit_none")]
        sig = (query, tuple(shown))
        if self._sig.get("audit") == sig:
            return  # 不变不重填列表（性能）
        self._sig["audit"] = sig
        self.audit.clear()
        self.audit.addItems(shown)

    # ---------- 设置 ----------
    def _toggle_btn(self, label, on=False):
        btn = make_button(tr("common.on") if on else tr("common.off"),
                          "toggle")
        btn.setProperty("a11y_label", label)
        btn.setAccessibleName(tr(
            "a11y.toggle_state", label=label,
            state=tr("common.on") if on else tr("common.off")))
        return btn

    def page_settings(self):
        page, lay = page_scaffold(tr("nav.settings"), spacing=14)
        # 界面语言：中文/English/跟随系统，切换即时重建、持久化
        # 按钮下排（同关闭行）：英文说明与三按钮同排会把整页撑宽、
        # 右侧开关被推出窗口（912px 窗实测溢出 150px）
        row, rlay = row_frame()
        lang_col = QVBoxLayout()
        lang_col.setSpacing(8)
        lang_texts = QVBoxLayout()
        lang_texts.setSpacing(4)
        lang_texts.addWidget(make_label(tr("settings.language")))
        lang_texts.addWidget(make_label(
            tr("settings.language_desc"), "cardDesc", word_wrap=True))
        lang_col.addLayout(lang_texts)
        lang_btn_row = QHBoxLayout()
        lang_btn_row.setSpacing(8)
        self.language_btns = {}
        for pref, key in (("zh", "settings.lang_zh"),
                          ("en", "settings.lang_en"),
                          ("auto", "settings.lang_auto")):
            btn = make_button(
                tr(key),
                accessible_name=tr("a11y.language_option", name=tr(key)))
            btn.clicked.connect(
                lambda _=False, p=pref: self.set_language(p))
            self.language_btns[pref] = btn
            lang_btn_row.addWidget(btn)
        lang_btn_row.addStretch()
        lang_col.addLayout(lang_btn_row)
        rlay.addLayout(lang_col, 1)
        lay.addWidget(row)
        self._sync_language_buttons()
        # 关闭窗口时：最小化到托盘 / 直接退出 / 每次询问（默认托盘，
        # 与旧版行为一致；选询问时关窗弹对话框，可勾选记住选择）
        row, rlay = row_frame()
        # 按钮下排（同配对行）：英文三按钮与说明同排会溢出卡片右缘
        close_col = QVBoxLayout()
        close_col.setSpacing(8)
        close_texts = QVBoxLayout()
        close_texts.setSpacing(4)
        close_texts.addWidget(make_label(tr("settings.close_behavior")))
        close_texts.addWidget(make_label(
            tr("settings.close_behavior_desc"), "cardDesc",
            word_wrap=True))
        close_col.addLayout(close_texts)
        close_btn_row = QHBoxLayout()
        close_btn_row.setSpacing(8)
        self.close_behavior_btns = {}
        for behavior, key in (("tray", "settings.close_tray"),
                              ("quit", "settings.close_quit"),
                              ("ask", "settings.close_ask")):
            btn = make_button(
                tr(key),
                accessible_name=tr("a11y.close_behavior_option",
                                   name=tr(key)))
            btn.clicked.connect(
                lambda _=False, b=behavior: self.set_close_behavior(b))
            self.close_behavior_btns[behavior] = btn
            close_btn_row.addWidget(btn)
        close_btn_row.addStretch()
        close_col.addLayout(close_btn_row)
        rlay.addLayout(close_col, 1)
        lay.addWidget(row)
        self._sync_close_behavior_buttons()
        # 设备名（与总览同一状态）：显示 + 改名，后端未就绪降级本机名
        row, rlay = row_frame()
        device_texts = QVBoxLayout()
        device_texts.setSpacing(4)
        self.settings_device_label = make_label("", "cardTitle")
        device_texts.addWidget(self.settings_device_label)
        self.settings_device_note = make_label("", "cardDesc",
                                               word_wrap=True)
        device_texts.addWidget(self.settings_device_note)
        rlay.addLayout(device_texts, 1)
        self.settings_device_rename_btn = make_button(tr("device.rename"))
        self.settings_device_rename_btn.clicked.connect(
            self.rename_device_ui)
        rlay.addWidget(self.settings_device_rename_btn)
        lay.addWidget(row)
        row, rlay = row_frame()
        rlay.addWidget(make_label(tr("settings.dark")))
        rlay.addStretch()
        self.dark_btn = self._toggle_btn(tr("settings.dark"))
        self.dark_btn.clicked.connect(self.toggle_dark)
        rlay.addWidget(self.dark_btn)
        lay.addWidget(row)
        # 状态浮标 / 标注模式：默认关，开启才占屏，开关落 settings.json
        for key, attr, handler in [
                ("settings.floatball", "floatball_btn",
                 self.toggle_floatball),
                ("settings.annotation", "annotation_btn",
                 self.toggle_annotation)]:
            row, rlay = row_frame()
            rlay.addWidget(make_label(tr(key)))
            rlay.addStretch()
            btn = self._toggle_btn(tr(key))
            btn.clicked.connect(handler)
            rlay.addWidget(btn)
            setattr(self, attr, btn)
            lay.addWidget(row)
        row, rlay = row_frame()
        rlay.addWidget(make_label(tr("settings.floatball_snap")))
        rlay.addStretch()
        self.floatball_snap_btn = self._toggle_btn(
            tr("settings.floatball_snap"), on=True)
        self.floatball_snap_btn.clicked.connect(self.toggle_floatball_snap)
        rlay.addWidget(self.floatball_snap_btn)
        lay.addWidget(row)
        row, rlay = row_frame()
        rlay.addWidget(make_label(tr("settings.floatball_home"),
                                  word_wrap=True), 1)
        rlay.addStretch()
        self.floatball_home_btn = make_button(
            tr("settings.floatball_home_btn"))
        self.floatball_home_btn.clicked.connect(
            lambda: self.floatball.restore_default_position())
        rlay.addWidget(self.floatball_home_btn)
        lay.addWidget(row)
        # 命令执行模式：沙箱（写受限）/ 直接执行，二选一，即时生效
        row, rlay = row_frame()
        mode_texts = QVBoxLayout()
        mode_texts.setSpacing(4)
        mode_texts.addWidget(make_label(tr("settings.shell_mode")))
        mode_texts.addWidget(make_label(
            tr("settings.shell_mode_desc"), "cardDesc", word_wrap=True))
        self.shell_mode_feedback = make_label("", "cardDesc",
                                             word_wrap=True)
        mode_texts.addWidget(self.shell_mode_feedback)
        rlay.addLayout(mode_texts, 1)
        self.shell_mode_btns = {}
        for mode, key in (("sandbox", "settings.shell_sandbox"),
                          ("direct", "settings.shell_direct")):
            text = tr(key)
            btn = make_button(text)
            btn.clicked.connect(
                lambda _=False, m=mode: self.set_shell_mode(m))
            self.shell_mode_btns[mode] = btn
            rlay.addWidget(btn)
        lay.addWidget(row)
        # 审批模式三档：逐条确认（默认）/ 会话批准 / 全部允许
        row, rlay = row_frame()
        ap_texts = QVBoxLayout()
        ap_texts.setSpacing(4)
        ap_texts.addWidget(make_label(tr("settings.approval_mode")))
        ap_texts.addWidget(make_label(
            tr("settings.approval_mode_desc"), "cardDesc", word_wrap=True))
        self.approval_warn = make_label(
            tr("settings.approval_allow_all_warn"), "cardDesc",
            word_wrap=True)
        self.approval_warn.setVisible(False)
        ap_texts.addWidget(self.approval_warn)
        self.approval_feedback = make_label("", "cardDesc",
                                            word_wrap=True)
        ap_texts.addWidget(self.approval_feedback)
        rlay.addLayout(ap_texts, 1)
        self.approval_btns = {}
        for mode, key in (("per_action", "settings.approval_per_action"),
                          ("session", "settings.approval_session"),
                          ("allow_all", "settings.approval_allow_all")):
            btn = make_button(tr(key))
            btn.clicked.connect(
                lambda _=False, m=mode: self.set_approval_mode(m))
            self.approval_btns[mode] = btn
            rlay.addWidget(btn)
        lay.addWidget(row)
        row, rlay = row_frame()
        pair_texts = QVBoxLayout()
        pair_texts.setSpacing(4)
        pair_texts.addWidget(make_label(tr("settings.pair_title")))
        self.pairing_code_label = make_label(
            tr("settings.pair_desc"), "cardDesc", word_wrap=True)
        pair_texts.addWidget(self.pairing_code_label)
        self._pairing_address = ""
        self._pairing_code = ""
        self._pairing_expires = None
        self._pairing_consumed = False
        self._pairing_pending_count = 0
        self.pairing_countdown_label = make_label("", "cardDesc",
                                                  word_wrap=True)
        pair_texts.addWidget(self.pairing_countdown_label)
        self.pairing_copy_feedback = make_label("", "cardDesc", word_wrap=True)
        copy_row = QHBoxLayout()
        copy_row.setSpacing(8)
        self.pairing_copy_btns = [
            make_copy_button(tr("settings.copy_address"),
                             lambda: self._pairing_address,
                             feedback=self.pairing_copy_feedback),
            make_copy_button(tr("settings.copy_code"),
                             lambda: self._pairing_code,
                             feedback=self.pairing_copy_feedback),
            make_copy_button(
                tr("settings.copy_for_claude"),
                lambda: pairing_message(self._pairing_address,
                                        self._pairing_code),
                object_name="primaryBtn",
                feedback=self.pairing_copy_feedback),
        ]
        for btn in self.pairing_copy_btns:
            btn.setEnabled(False)  # 生成配对码后才可复制
            copy_row.addWidget(btn)
        copy_row.addStretch()
        pair_texts.addLayout(copy_row)
        pair_texts.addWidget(self.pairing_copy_feedback)
        # 生成按钮下排：英文复制按钮行与它同排会撑宽整页（同语言行）
        gen_btn = make_button(tr("settings.generate_code"), "primaryBtn")
        gen_btn.clicked.connect(self.generate_pairing_code)
        gen_row = QHBoxLayout()
        gen_row.addWidget(gen_btn)
        gen_row.addStretch()
        pair_texts.addLayout(gen_row)
        rlay.addLayout(pair_texts, 1)
        lay.addWidget(row)
        # 官方连接器接入：暴露面用户自己选，默认关闭
        row, rlay = row_frame()
        conn_texts = QVBoxLayout(); conn_texts.setSpacing(4)
        conn_texts.addWidget(make_label(tr("settings.connector_title")))
        conn_texts.addWidget(make_label(
            tr("settings.connector_desc"), "cardDesc", word_wrap=True))
        self.connector_feedback = make_label("", "cardDesc", word_wrap=True)
        conn_texts.addWidget(self.connector_feedback)
        self._connector_mode = "off"
        self._connector_address = ""
        self._connector_token = ""
        copy_row = QHBoxLayout(); copy_row.setSpacing(8)
        self.connector_token_btn = make_button(
            tr("settings.connector_token_btn"))
        self.connector_token_btn.clicked.connect(self.generate_connector_token)
        copy_row.addWidget(self.connector_token_btn)
        self.connector_copy_token_btn = make_copy_button(
            tr("settings.copy_token"), lambda: self._connector_token,
            feedback=self.connector_feedback,
            feedback_text=tr("settings.copy_token_done"))
        self.connector_copy_token_btn.setEnabled(False)
        copy_row.addWidget(self.connector_copy_token_btn)
        copy_row.addWidget(make_copy_button(
            tr("settings.copy_connector"),
            lambda: connector_message(self._connector_address,
                                      self._connector_mode),
            object_name="primaryBtn", feedback=self.connector_feedback,
            feedback_text=tr("settings.copy_connector_done")))
        copy_row.addStretch()
        conn_texts.addLayout(copy_row)
        # 模式按钮下排：英文复制行与三模式按钮同排撑宽整页（同语言行）
        mode_row = QHBoxLayout(); mode_row.setSpacing(8)
        self.connector_btns = {}
        for mode, key in (("off", "settings.connector_off"),
                          ("lan", "settings.connector_lan"),
                          ("public", "settings.connector_public")):
            btn = make_button(tr(key))
            btn.clicked.connect(
                lambda _=False, m=mode: self.set_connector_mode(m))
            self.connector_btns[mode] = btn
            mode_row.addWidget(btn)
        mode_row.addStretch()
        conn_texts.addLayout(mode_row)
        rlay.addLayout(conn_texts, 1)
        lay.addWidget(row)
        row, rlay = row_frame()
        appr_texts = QVBoxLayout(); appr_texts.setSpacing(4)
        appr_texts.addWidget(make_label(tr("settings.approval_title")))
        self.approval_feedback = make_label(
            tr("settings.approval_desc"), "cardDesc", word_wrap=True)
        appr_texts.addWidget(self.approval_feedback)
        rlay.addLayout(appr_texts, 1)
        self.approval_toggle_btn = self._toggle_btn(
            tr("settings.approval_title"))
        self.approval_toggle_btn.clicked.connect(
            self.toggle_remote_approval)
        rlay.addWidget(self.approval_toggle_btn)
        self.approval_code_btn = make_button(
            tr("settings.approval_code_btn"))
        self.approval_code_btn.clicked.connect(
            self.generate_approval_code)
        rlay.addWidget(self.approval_code_btn)
        lay.addWidget(row)
        row, rlay = row_frame()
        upd_texts = QVBoxLayout(); upd_texts.setSpacing(4)
        upd_texts.addWidget(make_label(tr("settings.update_title")))
        self.update_feedback = make_label(
            tr("settings.update_desc"), "cardDesc", word_wrap=True)
        upd_texts.addWidget(self.update_feedback)
        rlay.addLayout(upd_texts, 1)
        upd_btn = make_button(tr("settings.update_title"))
        upd_btn.clicked.connect(self.check_update)
        rlay.addWidget(upd_btn)
        lay.addWidget(row)
        # 内网连接：Tailscale 后装/后连时重新检测并改绑，不用重装
        row, rlay = row_frame()
        ts_texts = QVBoxLayout(); ts_texts.setSpacing(4)
        ts_texts.addWidget(make_label(tr("settings.tailscale_title")))
        self.tailscale_feedback = make_label(
            tr("settings.tailscale_desc"), "cardDesc", word_wrap=True)
        ts_texts.addWidget(self.tailscale_feedback)
        rlay.addLayout(ts_texts, 1)
        self.tailscale_detect_btn = make_button(tr("settings.detect_again"))
        self.tailscale_detect_btn.clicked.connect(self.detect_tailscale_ui)
        rlay.addWidget(self.tailscale_detect_btn)
        self.tailscale_rebind_btn = make_button(tr("settings.rebind"),
                                                "primaryBtn")
        self.tailscale_rebind_btn.setEnabled(False)
        self.tailscale_rebind_btn.clicked.connect(self.rebind_tailscale)
        rlay.addWidget(self.tailscale_rebind_btn)
        self._tailscale_ip = ""
        lay.addWidget(row)
        # 首次引导：稍后再说可恢复，这里随时重开
        row, rlay = row_frame()
        wiz_texts = QVBoxLayout(); wiz_texts.setSpacing(4)
        wiz_texts.addWidget(make_label(tr("settings.wizard_title")))
        self.wizard_feedback = make_label("", "cardDesc", word_wrap=True)
        wiz_texts.addWidget(self.wizard_feedback)
        rlay.addLayout(wiz_texts, 1)
        wiz_btn = make_button(tr("settings.wizard_reopen"))
        wiz_btn.clicked.connect(self.reopen_wizard)
        rlay.addWidget(wiz_btn)
        lay.addWidget(row)
        note = make_label(tr("settings.note",
                             projects=config.PROJECTS_FILE,
                             settings=config.SETTINGS_FILE),
                          "cardDesc", word_wrap=True)
        note_card = QFrame()
        note_card.setObjectName("card")
        note_lay = QVBoxLayout(note_card)
        note_lay.setContentsMargins(18, 14, 18, 14)
        note_lay.addWidget(note)
        lay.addWidget(note_card)
        lay.addStretch()
        return wrap_page(page)

    def _sync_shell_mode(self, mode):
        if mode in ("sandbox", "direct"):
            self._shell_mode = mode
        for m, btn in getattr(self, "shell_mode_btns", {}).items():
            btn.setObjectName("primaryBtn" if m == mode else "btn")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def set_shell_mode(self, mode):
        if mode == "direct" and not self._confirm(
                tr("settings.shell_direct_title"),
                tr("settings.shell_direct_body")):
            self.shell_mode_feedback.setText(
                tr("settings.shell_cancelled"))
            return
        res = agent_post("/admin/shell-mode", {"mode": mode})
        if isinstance(res, dict) and res.get("ok"):
            self._sync_shell_mode(res.get("shell_mode", mode))
            self.shell_mode_feedback.setText(
                tr("settings.shell_sandbox_on") if mode == "sandbox"
                else tr("settings.shell_direct_on"))
        else:
            self.shell_mode_feedback.setText(
                tr("settings.shell_switch_failed"))

    def _sync_approval_mode(self, mode):
        if mode in ("per_action", "session", "allow_all"):
            self._approval_mode = mode
        else:
            mode = getattr(self, "_approval_mode", "per_action")
        for m, btn in getattr(self, "approval_btns", {}).items():
            if m == mode and m == "allow_all":
                name = "dangerBtn"  # 醒目：全部允许是危险档
            elif m == mode:
                name = "primaryBtn"
            else:
                name = "btn"
            btn.setObjectName(name)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        warn = getattr(self, "approval_warn", None)
        if warn is not None:
            warn.setVisible(mode == "allow_all")

    def set_approval_mode(self, mode):
        if mode == "allow_all" and getattr(
                self, "_approval_mode", "per_action") != "allow_all" \
                and not self._confirm(
                    tr("settings.approval_allow_all_title"),
                    tr("settings.approval_allow_all_body")):
            self.approval_feedback.setText(
                tr("settings.approval_cancelled"))
            return
        res = agent_post("/admin/approval-mode", {"mode": mode})
        if isinstance(res, dict) and res.get("ok"):
            self._sync_approval_mode(res.get("approval_mode", mode))
            self.approval_feedback.setText(tr("settings.approval_on"))
        else:
            self.approval_feedback.setText(
                tr("settings.approval_failed"))

    def _sync_connector_mode(self, mode):
        if mode not in ("off", "lan", "public"):
            return
        self._connector_mode = mode
        for m, btn in getattr(self, "connector_btns", {}).items():
            btn.setObjectName("primaryBtn" if m == mode else "btn")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def set_connector_mode(self, mode):
        confirm = False
        if mode == "public" and self._connector_mode != "public":
            answer = QMessageBox.question(
                self, tr("settings.connector_public_title"),
                tr("settings.connector_public_body"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                self.connector_feedback.setText(
                    tr("settings.connector_cancelled"))
                return
            confirm = True
        res = agent_post("/admin/connector/mode",
                         {"mode": mode, "confirm_public": confirm})
        if isinstance(res, dict) and res.get("ok"):
            self._sync_connector_mode(res.get("mode", mode))
            self._connector_address = res.get("address", "")
            self.connector_feedback.setText(
                res.get("guidance") or tr("settings.connector_switched"))
        else:
            detail = (res or {}).get("detail") if isinstance(res, dict) else None
            self.connector_feedback.setText(
                detail or tr("settings.connector_switch_failed"))

    def generate_connector_token(self):
        res = agent_post("/admin/connector/token", {})
        if isinstance(res, dict) and res.get("ok"):
            self._connector_token = res.get("token", "")
            self._connector_address = res.get("address",
                                              self._connector_address)
            self.connector_copy_token_btn.setEnabled(
                bool(self._connector_token))
            self.connector_feedback.setText(
                tr("settings.connector_token_done"))
        else:
            self.connector_feedback.setText(
                tr("settings.generate_failed"))

    def toggle_remote_approval(self):
        on = not self._approval_on
        res = agent_post("/admin/remote-approval", {"enabled": on})
        if isinstance(res, dict) and res.get("ok"):
            self._approval_on = on
            self._sync_toggle_btn(self.approval_toggle_btn, on)
            self.approval_feedback.setText(
                tr("settings.approval_on", address=res.get("address"))
                if on else tr("settings.approval_off"))
        else:
            self.approval_feedback.setText(
                tr("settings.approval_switch_failed"))

    def generate_approval_code(self):
        res = agent_post("/admin/approval/code", {})
        if isinstance(res, dict) and res.get("ok"):
            self.approval_feedback.setText(tr(
                "settings.approval_code", code=res.get("code"),
                address=res.get("address")))
        else:
            self.approval_feedback.setText(
                tr("settings.approval_code_failed"))

    def check_update(self):
        res = agent_post("/admin/update/check", {})
        if isinstance(res, dict) and res.get("detail"):
            self.update_feedback.setText(str(res["detail"]))
        else:
            self.update_feedback.setText(tr("settings.update_failed"))

    def _sync_wizard_row(self):
        label = getattr(self, "wizard_feedback", None)
        if label is None:
            return
        marker = read_wizard_marker()
        if marker is None:
            label.setText(tr("settings.wizard_none"))
        elif marker.get("wizard_done"):
            label.setText(tr("settings.wizard_done"))
        else:
            label.setText(tr("settings.wizard_skipped"))

    def reopen_wizard(self):
        """重新打开首次引导：找 agent 目录的 wizard_qt/first_run 并拉起；
        深色跟随中心（环境变量），找不到给人话退路不静默。"""
        import subprocess
        candidates = []
        for base in (os.path.dirname(config.AGENT_KEY_FILE or ""),
                     os.path.dirname(os.path.abspath(__file__)),
                     os.path.join(os.path.dirname(
                         os.path.abspath(__file__)), "..", "muse-agent-pc"),
                     os.path.join(os.path.dirname(
                         os.path.abspath(__file__)), "..", "agent")):
            base = os.path.normpath(base)
            if base not in candidates:
                candidates.append(base)
        agent_dir = next(
            (d for d in candidates
             if os.path.isfile(os.path.join(d, "wizard_qt.py"))
             and os.path.isfile(os.path.join(d, "first_run.py"))), None)
        if agent_dir is None:
            self.wizard_feedback.setText(tr("settings.wizard_missing"))
            return
        env = dict(os.environ)
        env["MUSE_PC_SUITE_DARK"] = "1" if self._dark else "0"
        env["MUSE_PC_SUITE_LANG"] = self._settings.get("language", "auto")
        env["MUSE_PC_SETTINGS_FILE"] = config.SETTINGS_FILE
        cfg_dir = os.path.dirname(config.AGENT_CONFIG_FILE or "")
        if cfg_dir and os.path.isdir(cfg_dir):
            env["MUSE_PC_SUITE_HOME"] = cfg_dir
        code = ("import first_run; info = first_run.run_first_run(); "
                "first_run.show_wizard(info)")
        try:
            subprocess.Popen([sys.executable, "-c", code], cwd=agent_dir,
                             env=env)
            self.wizard_feedback.setText(tr("settings.wizard_opened"))
        except Exception:
            self.wizard_feedback.setText(
                tr("settings.wizard_open_failed"))

    def detect_tailscale_ui(self):
        self.tailscale_detect_btn.setEnabled(False)
        self.tailscale_feedback.setText(tr("settings.ts_detecting"))

        def _done(ts):
            self.tailscale_detect_btn.setEnabled(True)
            if not isinstance(ts, dict):
                self.tailscale_feedback.setText(
                    tr("settings.ts_detect_failed"))
                return
            ip = ts.get("ip") or ""
            self._tailscale_ip = ip
            current = self._bind_host or tr("settings.ts_unknown_bind")
            if ip and ip == self._bind_host:
                self.tailscale_rebind_btn.setEnabled(False)
                self.tailscale_feedback.setText(
                    tr("settings.ts_already_bound", ip=ip))
            elif ip:
                self.tailscale_rebind_btn.setEnabled(True)
                self.tailscale_feedback.setText(
                    tr("settings.ts_found", ip=ip, current=current))
            elif ts.get("installed"):
                self.tailscale_rebind_btn.setEnabled(False)
                self.tailscale_feedback.setText(
                    tr("settings.ts_installed_not_connected"))
            else:
                self.tailscale_rebind_btn.setEnabled(False)
                self.tailscale_feedback.setText(
                    tr("settings.ts_not_installed"))

        self._run_bg(detect_tailscale, _done)

    def rebind_tailscale(self):
        ip = getattr(self, "_tailscale_ip", "")
        if not ip:
            self.tailscale_feedback.setText(
                tr("settings.ts_rebind_first"))
            return
        if not self._confirm(
                tr("settings.ts_rebind_title"),
                tr("settings.ts_rebind_body", ip=ip)):
            return
        ok, err = update_agent_config({"bind_host": ip})
        if not ok:
            self.tailscale_feedback.setText(err)
            return
        self._bind_host = ip
        self.tailscale_rebind_btn.setEnabled(False)
        self.tailscale_feedback.setText(
            tr("settings.ts_rebound", ip=ip))

    def toggle_dark(self):
        self._dark = not self._dark
        QApplication.instance().setProperty("muse_dark", self._dark)
        QApplication.instance().setStyleSheet(DARK_STYLE if self._dark else STYLE)
        self._sync_toggle_btn(self.dark_btn, self._dark)
        self.floatball.set_dark(self._dark)
        # 深色持久化：重启保持，向导重开时也跟随（环境变量传递）
        self._settings["dark_mode"] = self._dark
        self._settings = save_settings(self._settings)
        if not self._settings.get("_saved", True):
            self.wizard_feedback.setText(
                tr("settings.dark_save_failed"))
        self._sync_setting_buttons()
        self.render_shortcuts()  # 占位图标随深浅色重绘
        self.refresh()

    def _sync_toggle_btn(self, btn, on):
        """开关按钮文案/样式/无障碍名同步（随语言）。"""
        btn.setText(tr("common.on") if on else tr("common.off"))
        btn.setStyleSheet(toggle_style(on, self._dark))
        label = btn.property("a11y_label")
        if label:
            btn.setAccessibleName(tr(
                "a11y.toggle_state", label=label,
                state=tr("common.on") if on else tr("common.off")))

    def _sync_language_buttons(self):
        pref = self._settings.get("language", "auto")
        for p, btn in getattr(self, "language_btns", {}).items():
            btn.setObjectName("primaryBtn" if p == pref else "btn")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _sync_close_behavior_buttons(self):
        behavior = self._settings.get("close_behavior", "tray")
        for b, btn in getattr(self, "close_behavior_btns", {}).items():
            btn.setObjectName("primaryBtn" if b == behavior else "btn")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def set_close_behavior(self, behavior):
        """设置页/关闭对话框共用：持久化关闭行为并同步按钮选中态。"""
        if behavior not in ("tray", "quit", "ask"):
            return
        self._settings["close_behavior"] = behavior
        self._settings = save_settings(self._settings)
        if not self._settings.get("_saved", True) \
                and hasattr(self, "wizard_feedback"):
            self.wizard_feedback.setText(
                tr("settings.switch_save_failed"))
        self._sync_close_behavior_buttons()

    # ---------- 状态浮标 / 标注模式 ----------
    def _sync_setting_buttons(self):
        for attr, key in (("floatball_btn", "floatball_enabled"),
                          ("annotation_btn", "annotation_enabled")):
            btn = getattr(self, attr, None)
            if btn is None:
                continue
            self._sync_toggle_btn(btn, bool(self._settings.get(key)))
        snap_btn = getattr(self, "floatball_snap_btn", None)
        if snap_btn is not None:
            self._sync_toggle_btn(snap_btn, self.floatball.snap_enabled)
        if hasattr(self, "dark_btn"):
            self._sync_toggle_btn(self.dark_btn, self._dark)

    def _save_setting(self, key, value):
        self._settings[key] = bool(value)
        self._settings = save_settings(self._settings)
        if not self._settings.get("_saved", True):
            self.wizard_feedback.setText(
                tr("settings.switch_save_failed"))
        self._sync_setting_buttons()

    def toggle_floatball(self):
        self._save_setting("floatball_enabled",
                           not self._settings.get("floatball_enabled"))
        self._apply_floatball_setting()

    def toggle_floatball_snap(self):
        self.floatball.set_snap_enabled(not self.floatball.snap_enabled)
        if self.floatball.snap_enabled and self.floatball.isVisible():
            self.floatball.snap_to_edge()
            self.floatball._persist_position()
        self._sync_setting_buttons()

    def _apply_floatball_setting(self):
        on = bool(self._settings.get("floatball_enabled"))
        self.floatball.set_enabled(on)
        if on:
            self._floatball_today_count = None  # 重新起算，不假报执行中
            self._poll_floatball()
            if not self.float_timer.isActive():
                self.float_timer.start(config.FLOATBALL_POLL_INTERVAL_MS)
        else:
            self.float_timer.stop()

    def _maybe_request_launch(self):
        """请看门狗拉起代理（节流）：首败就请、冷却内不重复，
        密钥不对（auth）不请——代理活着，重启解决不了密钥。"""
        if self._health.should_request_launch():
            request_agent_launch()
            self._health.mark_launch_requested()

    def _schedule_health_recheck(self):
        """宽限/离线期退避复查：代理一恢复尽快发现，不等下一轮
        10 秒主刷新；已有复查在排队就不叠加。"""
        timer = getattr(self, "_health_recheck_timer", None)
        if timer is not None and not timer.isActive():
            timer.start(int(self._health.recheck_delay_s() * 1000))

    def _health_recheck(self):
        if self._settings.get("floatball_enabled"):
            self._poll_floatball()
        elif self.isVisible() and not self.isMinimized():
            self.refresh()

    def _poll_floatball(self):
        """轮询 health/metrics/confirmations → 浮标状态（复用 data 层）。

        先探 health：失败先走宽限（保持上一状态+退避复查），确认
        离线才翻浮标；health 不通时不再串行打 metrics/confirmations
        （旧版三连超时冻界面十几秒）。401 单独报密钥不对。
        """
        if not self._settings.get("floatball_enabled"):
            return
        if getattr(self, "_polling_floatball", False):
            return
        self._polling_floatball = True
        try:
            health = agent_health()
            status = self._health.record(health)
            if status == "suspect":
                self._maybe_request_launch()
                self._schedule_health_recheck()
                return  # 宽限内保持上一状态，不闪离线
            if status in ("offline", "auth"):
                if status == "offline":
                    self._agent_online = False
                    self._maybe_request_launch()
                    self._schedule_health_recheck()
                mapped = map_agent_state(
                    health, None, None,
                    prev_today_count=self._floatball_today_count)
            else:
                self._agent_online = True
                mapped = map_agent_state(
                    health, agent_get("/metrics"),
                    agent_get("/confirmations"),
                    prev_today_count=self._floatball_today_count)
            self._floatball_today_count = mapped["today_count"]
            self.floatball.apply_state(mapped)
        finally:
            self._polling_floatball = False

    def _on_floatball_stop(self):
        """停止真停（浮标按钮/Ctrl+. 共用）：/admin/stop 冻结 60 秒。"""
        res = agent_post("/admin/stop", {"seconds": 60})
        if isinstance(res, dict) and res.get("ok"):
            self.floatball.show_stopped()  # 先给反馈，下一轮轮询再核对
            if hasattr(self, "overview_feedback"):
                self.overview_feedback.setText(tr("stop.done"))
        else:
            self.overview_feedback.setText(tr("stop.failed"))
            tray = getattr(self, "tray", None)
            if tray is not None:
                tray.showMessage(tr("stop.failed_title"),
                                 tr("stop.failed_short"),
                                 QSystemTrayIcon.Warning, 8000)
            self._poll_floatball()

    def _on_floatball_resume(self):
        res = agent_post("/admin/resume", {})
        if isinstance(res, dict) and res.get("ok"):
            self._poll_floatball()
        else:
            self.overview_feedback.setText(tr("resume.failed"))
            self.floatball.show_stopped()

    def toggle_annotation(self):
        self._save_setting("annotation_enabled",
                           not self._settings.get("annotation_enabled"))
        self._apply_annotation_setting()

    def _apply_annotation_setting(self):
        on = bool(self._settings.get("annotation_enabled"))
        if on:
            screen = QApplication.primaryScreen()
            if screen is not None:
                self.annotation_overlay.setGeometry(screen.geometry())
            if not self.annotation_overlay.layer.items:
                # 还没有真实标注时给一个示范红框，确认模式已开启；
                # show_annotations() 整批替换它。
                self.annotation_overlay.set_annotations(
                    [Annotation(24, 24, 340, 64, tr("annotation.on"))])
        self.annotation_overlay.set_enabled(on)

    def show_annotations(self, annotations):
        """显示一批标注红框（Annotation 或 (x,y,w,h[,label]) 元组）；
        标注模式关闭时只存不显，开启后才占屏。"""
        self.annotation_overlay.set_annotations(annotations)
        if self._settings.get("annotation_enabled"):
            self._apply_annotation_setting()

    def clear_annotations(self):
        self.annotation_overlay.clear_annotations()

    # ---------- 服务与刷新 ----------
    def restart_service(self, name):
        if name == "PC Agent":
            res = agent_post("/admin/shutdown")
            self.overview_feedback.setText(
                tr("restart.agent")
                if isinstance(res, dict) and res.get("ok") else
                tr("restart.agent_offline"))
            if not (isinstance(res, dict) and res.get("ok")):
                request_agent_launch()
        elif name == "FlaUI 桥":
            if not os.path.exists(config.FLAUI_EXE):
                self.overview_feedback.setText(tr("restart.flaui_missing"))
                return
            exe = config.FLAUI_EXE.replace("'", "''")
            powershell_async(
                "Get-Process FlaUI.Mcp -ErrorAction SilentlyContinue | Stop-Process -Force; "
                f"Start-Process '{exe}' -WindowStyle Minimized")
            self.overview_feedback.setText(tr("restart.flaui"))
        elif name == "微信开发者工具":
            powershell_async(
                "Get-Process '微信开发者工具' -ErrorAction SilentlyContinue | Stop-Process -Force")
            self.overview_feedback.setText(tr("restart.wechat_closed"))
        elif name == "Apollo 串流":
            self.overview_feedback.setText(tr("restart.apollo"))
            return
        QTimer.singleShot(4000, self.refresh)

    def probe_services(self):
        """本机探活异步跑（PowerShell 最重可达数秒），不冻界面；
        探活失败显示暂无数据，不拿 0% 冒充真数据。"""
        if getattr(self, "_probing", False) or not self.isVisible():
            return  # 未显示不探活（构造期/缩托盘），显示时再采
        self._probing = True

        def _collect():
            return (port_open(config.FLAUI_HOST, config.FLAUI_PORT,
                              timeout=1), probe_host())

        def _apply(result):
            self._probing = False
            if not result:
                for key in self.health_cards:
                    self.health_cards[key].setText(tr("health.no_data"))
                return
            flaui_on, d = result
            if flaui_on or os.path.exists(config.FLAUI_EXE):
                self._service_visible["FlaUI 桥"] = True
            set_pill(self.cards["FlaUI 桥"],
                     tr("service.running") if flaui_on
                     else tr("service.offline"), flaui_on)
            if not isinstance(d, dict) or not d.get("ok"):
                for key in self.health_cards:
                    self.health_cards[key].setText(tr("health.no_data"))
                self._relayout_services()
                return
            self._probe_ok = True
            # 作者专属服务：进程在跑才显示卡，没装/没跑不占位
            self._service_visible["Apollo 串流"] = bool(d["apollo_count"])
            self._service_visible["微信开发者工具"] = bool(d["dev_count"])
            self._health_visible["开发者工具"] = bool(d["dev_count"])
            if d.get("e_free") not in ("", "0", None):
                self._health_visible["E 盘剩余"] = True
            self._relayout_services()
            self._relayout_health()
            set_pill(self.cards["Apollo 串流"],
                     tr("service.running") if d["apollo_count"]
                     else tr("service.not_running"),
                     bool(d["apollo_count"]))
            set_pill(self.cards["微信开发者工具"],
                     tr("probe.running_mem", mem=d["dev_mem"])
                     if d["dev_count"] else tr("service.not_running"),
                     bool(d["dev_count"]))
            hc = self.health_cards
            hc["CPU"].setText(f"{int(d['cpu'])}%")
            hc["内存"].setText(tr(
                "probe.memory_value", pct=int(d["mem_pct"]),
                used=d["mem_used"], total=d["mem_total"]))
            hc["C 盘剩余"].setText(f"{d['c_free']} GB")
            hc["E 盘剩余"].setText(f"{d['e_free']} GB")
            hc["开发者工具"].setText(
                f"{d['dev_mem']} GB" if d["dev_count"]
                else tr("service.not_running"))
            hc["占用最高"].setText(
                (d["top"] or tr("health.no_data")).split(",")[0].strip())

        self._run_bg(_collect, _apply)

    def refresh(self):
        if getattr(self, '_ever_shown', False) and (self.isMinimized() or not self.isVisible()):
            return
        t0 = time.time()
        h = agent_health()
        lat = int((time.time() - t0) * 1000)
        health_status = self._health.record(h)
        if health_status == "suspect":
            # 宽限内：单次探活失败不翻离线（重启窗口/Tailscale 抖动），
            # 保持上一状态，退避复查；从未在线过则权限保持未知禁用、
            # 总览保持「检测中」，不假报也不假装正常。其余列表照常
            # 刷新（/health 慢不等于其它接口也挂），已有列表不因
            # 一轮失败翻成「读不到」再翻回来。
            self._maybe_request_launch()
            self._schedule_health_recheck()
            if self._agent_online is None:
                for k, lab in self.perm_labels.items():
                    lab.setText(tr("common.unknown"))
                    lab.setEnabled(False)
        elif health_status == "online":
            self._agent_online = True
            stop_until = h.get("emergency_stop_until")
            if isinstance(stop_until, (int, float)) \
                    and stop_until > time.time():
                self.banner.setText(tr("overview.banner_stopped"))
                self.banner.show()
            else:
                self.banner.hide()
            self.overall.setText(
                tr("overall.ok_pending", n=self._last_confirm_count)
                if self._last_confirm_count else tr("overall.ok"))
            self.overall.setStyleSheet(
                OVERALL_OK_DARK if self._dark else OVERALL_OK)
            set_pill(self.cards["PC Agent"],
                     tr("service.running_v", version=h.get("version", "")),
                     True)
            perms = h.get("permissions")
            for k, lab in self.perm_labels.items():
                on = perms.get(k) is True if isinstance(perms, dict) else False
                lab.setText(tr("common.on") if on else tr("common.off"))
                lab.setEnabled(True)
                lab.setStyleSheet(toggle_style(on, self._dark))
                lab.setAccessibleName(tr(
                    "a11y.perm_toggle", label=tr("perm." + k),
                    state=tr("common.on") if on else tr("common.off")))
            roots = h.get("allowedRoots")
            if isinstance(roots, list):
                new_roots = [str(r) for r in roots if isinstance(r, str)]
                if new_roots != self._allowed_roots:
                    self._allowed_roots = new_roots
                    self.render_allowed_roots()
            if isinstance(h.get("bind_host"), str):
                self._bind_host = h["bind_host"]
            self._sync_shell_mode(h.get("shell_mode"))
            self._sync_approval_mode(h.get("approval_mode"))
            self._sync_connector_mode(h.get("connector_mode"))
        else:
            # offline=确认离线；auth=代理在线但密钥不对（不拉起、
            # 文案分开说，免得用户去重启一个好代理）
            self._agent_online = False
            self.overall.setText(tr(
                "overall.auth_failed" if health_status == "auth"
                else "overall.offline"))
            self.overall.setStyleSheet(
                OVERALL_OFFLINE_DARK if self._dark else OVERALL_OFFLINE)
            set_pill(self.cards["PC Agent"], tr("service.offline"), False)
            # 离线不显假数据：权限开关置未知并禁用，不留旧状态冒充
            for k, lab in self.perm_labels.items():
                lab.setText(tr("common.unknown"))
                lab.setEnabled(False)
                lab.setAccessibleName(tr(
                    "a11y.perm_toggle", label=tr("perm." + k),
                    state=tr("common.unknown")))
            if self._allowed_roots:
                self._allowed_roots = []
                self.render_allowed_roots()
            if health_status == "offline":
                self._maybe_request_launch()
                self._schedule_health_recheck()
        # 降负：只刷可见页的重活——探活只在总览每 3 轮、令牌只在
        # 权限页、审计/派活只在动作页、设备名节流拉取；待确认/配对
        # 每轮只拉计数与通知，列表不变时签名缓存跳过重建。
        self._refresh_tick = getattr(self, "_refresh_tick", 0) + 1
        page = self.stack.currentIndex()
        if page == 0 and (self._refresh_tick % 3 == 1 or not getattr(self, "_probe_ok", False)):
            self.probe_services()
        if page in (0, 4):
            self.refresh_device()
        suspect = health_status == "suspect"
        if not (suspect and self._sig.get("confirmations")
                not in (None, "offline")):
            self.refresh_confirmations()
        if not (suspect and self._sig.get("pairing")
                not in (None, "offline")):
            self.refresh_pairing()
        if page == 2:
            self.refresh_tokens()
        if page == 3:
            self.refresh_audit()
            self.refresh_agent_tasks()
        else:
            # 今日动作数：尾读+增量计数，不再全量读日志
            _, self._today_actions = read_audit()
        if self._agent_online:
            self.metrics.setText(tr(
                "overview.metrics", lat=lat, n=self._today_actions))
        elif health_status != "suspect":
            self.metrics.setText(tr(
                "overview.metrics_offline", n=self._today_actions))
        # suspect 且从未在线：指标行保持原样，不提前写「代理离线」

    def show_from_tray(self):
        """托盘右键「打开」/单实例唤起：恢复并置前（最小化也要回来）。"""
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def _build_close_dialog(self):
        """关闭询问对话框（复用 widgets/styles 组件与令牌）。
        返回 (dlg, state)；state["choice"] 为 tray/quit/None，
        state["remember"] 为勾选框，方便离屏测试点按钮验证。"""
        dlg = QDialog(self)
        dlg.setObjectName("root")
        dlg.setWindowTitle(tr("close_dialog.title"))
        dlg.setMinimumWidth(420)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(make_label(tr("close_dialog.title"), "cardTitle"))
        lay.addWidget(make_label(tr("close_dialog.body"), "cardDesc",
                                 word_wrap=True))
        remember = QCheckBox(tr("close_dialog.remember"))
        remember.setAccessibleName(tr("close_dialog.remember"))
        lay.addWidget(remember)
        state = {"choice": None, "remember": remember}
        row = QHBoxLayout()
        row.setSpacing(8)
        tray_btn = make_button(tr("settings.close_tray"), "primaryBtn")
        quit_btn = make_button(tr("settings.close_quit"))
        cancel_btn = make_button(tr("common.cancel"))

        def _choose(choice):
            state["choice"] = choice
            dlg.accept()

        tray_btn.clicked.connect(lambda: _choose("tray"))
        quit_btn.clicked.connect(lambda: _choose("quit"))
        cancel_btn.clicked.connect(dlg.reject)
        row.addWidget(tray_btn)
        row.addWidget(quit_btn)
        row.addStretch()
        row.addWidget(cancel_btn)
        lay.addLayout(row)
        dlg._close_state = state
        dlg._close_buttons = {"tray": tray_btn, "quit": quit_btn,
                              "cancel": cancel_btn}
        return dlg, state

    def _ask_close_behavior(self):
        """弹关闭询问，返回 (choice|None, remember)。取消/关对话框
        返回 (None, False)，窗口保持打开。"""
        dlg, state = self._build_close_dialog()
        dlg._close_buttons["tray"].setFocus()  # 默认焦点在主行动上
        if dlg.exec() != QDialog.Accepted or not state["choice"]:
            return None, False
        return state["choice"], state["remember"].isChecked()

    def _quit_app(self):
        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.quit()

    def closeEvent(self, event):
        if not self.isMaximized():
            QSettings("Muse", "PCCenter").setValue(
                "geometry", self.saveGeometry())
        behavior = self._settings.get("close_behavior", "tray")
        if behavior == "ask":
            choice, remember = self._ask_close_behavior()
            if choice is None:
                event.ignore()      # 取消：窗口保持打开
                return
            if remember:
                self.set_close_behavior(choice)
            behavior = choice
        if behavior == "quit":
            event.accept()
            self._quit_app()
        else:                       # tray（默认）：缩托盘不退出
            event.ignore()
            self.hide()


def single_instance():
    """第一实例返回监听 socket；已有实例则发唤起信号并返回 None。"""
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", config.SINGLE_INSTANCE_PORT))
        sock.listen(5)
        sock.setblocking(False)
        return sock
    except OSError:
        try:
            c = socket.create_connection(("127.0.0.1", config.SINGLE_INSTANCE_PORT), timeout=2)
            c.sendall(b"wake")
            c.close()
        except OSError:
            pass
        return None


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)  # Center 构建时按持久化深色覆盖
    lock = single_instance()
    if lock is None:
        return 0
    settings = QSettings("Muse", "PCCenter")
    w = Center()
    geo = settings.value("geometry")
    if geo:
        w.restoreGeometry(geo)
    screen = app.primaryScreen()
    if screen:
        avail = screen.availableGeometry()
        if w.width() > avail.width() * 0.9 or w.height() > avail.height() * 0.9 or w.width() < 700 or w.height() < 480:
            w.resize(920, 640)
            w.move(avail.center().x() - 460, avail.center().y() - 320)
    if w.isMaximized():
        w.showNormal()
        w.resize(920, 640)
    w.show()
    tray = QSystemTrayIcon(QIcon(), app)
    menu = QMenu()
    menu.addAction(tr("tray.open"), w.show_from_tray)
    menu.addAction(tr("tray.quit"), app.quit)
    tray.setContextMenu(menu)
    tray.setToolTip(tr("app.title"))
    w.tray = tray
    # 点托盘：有待确认直达动作页看详情，否则打开总览
    tray.activated.connect(
        lambda *_: w.open_actions_page() if w._last_confirm_count
        else (w.showNormal(), w.activateWindow(), w.raise_()))
    tray.show()

    def _poll_wake():
        try:
            while True:
                conn, _ = lock.accept()
                conn.recv(16)
                conn.close()
                w.showNormal()
                w.activateWindow()
                w.raise_()
        except (BlockingIOError, OSError):
            pass

    wake_timer = QTimer()
    wake_timer.timeout.connect(_poll_wake)
    wake_timer.start(300)

    def _wait_bg():
        for thread in list(w._bg_threads):
            thread.join(2)

    app.aboutToQuit.connect(_wait_bg)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
