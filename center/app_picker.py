"""「扫描添加」选择对话框：搜索 + 勾选已装软件，批量加入快捷入口。

手动添加入口与扫描并列保留（对话框底部按钮 + 总览页按钮都在）。
扫描在对话框打开后异步跑，界面不冻结；候选可注入方便渲染测试。
"""
from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QIcon
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QVBoxLayout)

import app_scan
from i18n import tr
from styles import SUB_DARK
from widgets import make_button, make_label, shortcut_icon


class _ScanWorker(QObject):
    """后台扫描已装软件：扫描可能要几秒，绝不在 UI 线程跑。"""
    finished = Signal(object)   # list 候选，或 None 表示扫描失败

    def run(self):
        try:
            found = app_scan.scan_installed_apps()
        except Exception:
            found = None
        self.finished.emit(found)


class AppPickerDialog(QDialog):
    """勾选已装软件。exec() 返回 Accepted 时 selected() 给勾选候选；
    点「手动添加…」时 manual_requested=True，由调用方走手动流程。"""

    def __init__(self, existing_items, candidates=None, dark=False,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("root")
        self.setWindowTitle(tr("picker.title"))
        self.resize(560, 640)
        self.setMinimumSize(460, 480)
        self._dark = dark
        self._existing = existing_items or []
        self._candidates = candidates  # None = 打开后真扫描
        self.manual_requested = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(12)
        lay.addWidget(make_label(tr("picker.heading"), "title"))
        self.hint = make_label(tr("picker.scanning"),
                               "cardDesc", word_wrap=True)
        lay.addWidget(self.hint)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText(tr("picker.search_hint"))
        self.search.setAccessibleName(tr("a11y.picker_search"))
        self.search.textChanged.connect(self._filter)
        lay.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("appList")
        self.list.setAccessibleName(tr("a11y.picker_list"))
        self.list.itemChanged.connect(lambda _item: self._sync_count())
        lay.addWidget(self.list, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        manual = make_button(tr("picker.manual"))
        manual.setToolTip(tr("picker.manual_tip"))
        manual.clicked.connect(self._manual)
        row.addWidget(manual)
        row.addStretch()
        cancel = make_button(tr("common.cancel"))
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.confirm = make_button(tr("picker.add_selected"), "primaryBtn")
        self.confirm.setEnabled(False)
        self.confirm.clicked.connect(self.accept)
        row.addWidget(self.confirm)
        lay.addLayout(row)

        self._scan_thread = None
        self._scan_worker = None
        if self._candidates is None:
            QTimer.singleShot(30, self._scan)
        else:
            self._fill(self._candidates)

    def _scan(self):
        """异步扫描：界面保持可操作（可搜索/取消/手动添加）。"""
        self.hint.setText(tr("picker.scanning_manual"))
        worker = _ScanWorker()
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._scan_done)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        self._scan_worker, self._scan_thread = worker, thread
        thread.start()

    def _scan_done(self, found):
        if found is None:
            # 扫描失败与「扫到零个」区分，不假报没软件
            self.hint.setText(tr("picker.scan_failed"))
            self._sync_count()
            return
        self._fill(found)

    def closeEvent(self, event):
        thread = getattr(self, "_scan_thread", None)
        if thread is not None and thread.isRunning():
            thread.quit()
            thread.wait(2000)
        super().closeEvent(event)

    def _fill(self, candidates):
        marked = app_scan.mark_existing(candidates, self._existing)
        self.list.clear()
        for cand in marked:
            label = cand["name"] + (tr("picker.already")
                                    if cand["already"] else "")
            item = QListWidgetItem(
                QIcon(shortcut_icon(cand["path"], cand.get("kind", "app"),
                                    dark=self._dark, size=32)), label)
            item.setData(Qt.UserRole, cand)
            if cand["already"]:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled
                              & ~Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked)
                item.setForeground(QBrush(QColor(SUB_DARK)))
            else:
                item.setCheckState(Qt.Unchecked)
            self.list.addItem(item)
        if marked:
            self.hint.setText(tr("picker.found", n=len(marked)))
        else:
            self.hint.setText(tr("picker.found_none"))
        self._sync_count()

    def _filter(self, text):
        needle = text.strip().lower()
        for i in range(self.list.count()):
            item = self.list.item(i)
            cand = item.data(Qt.UserRole) or {}
            item.setHidden(bool(needle) and needle not in
                           cand.get("name", "").lower())

    def _sync_count(self):
        n = len(self.selected())
        self.confirm.setText(tr("picker.add_selected_n", n=n) if n
                             else tr("picker.add_selected"))
        self.confirm.setEnabled(bool(n))

    def selected(self):
        picked = []
        for i in range(self.list.count()):
            item = self.list.item(i)
            cand = item.data(Qt.UserRole) or {}
            if item.checkState() == Qt.Checked and not cand.get("already"):
                picked.append(cand)
        return picked

    def _manual(self):
        self.manual_requested = True
        self.reject()
