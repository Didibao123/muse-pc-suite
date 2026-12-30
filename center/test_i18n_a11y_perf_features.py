"""多语言 / 无障碍 / 刷新性能 / 设备名与 Agent 派活 Beta 回归测试。

Run: QT_QPA_PLATFORM=offscreen python -m unittest test_i18n_a11y_perf_features -v
证明：翻译表双语全覆盖与缺译回退、系统语言判定、语言持久化与即时切换、
向导镜像表与中心共享文案一致、焦点顺序与快捷键、交互控件无障碍名覆盖、
主要文本/按钮对比度达 WCAG AA、签名缓存不重建与审计尾读/增量计数、
只刷可见页、设备名降级/改名接线、派活五状态渲染与确认/拒绝接线。
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QPushButton)

import app as center_app
import config
import data
import i18n
import styles
from i18n import tr

app = QApplication.instance() or QApplication(sys.argv)

for _cand in ("muse-agent-pc", "agent"):  # source layout / staging layout
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", _cand)
    if os.path.isfile(os.path.join(_p, "wizard_qt.py")):
        sys.path.insert(0, _p)
        break
import wizard_qt  # noqa: E402


class FakeAgent:
    def __init__(self):
        self.posts = []
        self.gets = []
        self.pending = []
        self.device = None          # GET /device 返回（None=后端未就绪）
        self.tasks = {"ok": True, "tasks": []}
        self.post_result = {"ok": True}

    def health(self):
        return {"ok": True, "version": "0.9", "permissions": {},
                "emergency_stop_until": 0}

    def get(self, path):
        self.gets.append(path)
        if path == "/metrics":
            return {"ok": True, "metrics": {"today_count": 3}}
        if path == "/confirmations":
            return {"ok": True, "pending": list(self.pending)}
        if path == "/device":
            return self.device
        if path == "/agent-tasks":
            return self.tasks
        return None

    def post(self, path, payload=None):
        self.posts.append((path, payload))
        return self.post_result


def _probe_host():
    return {"apollo_count": 0, "dev_count": 0, "dev_mem": "0", "cpu": 0,
            "mem_pct": 0, "mem_used": "0", "mem_total": "0",
            "c_free": "0", "e_free": "0", "top": ""}


class CenterBase(unittest.TestCase):
    def setUp(self):
        self._prev_pref = i18n.preference()
        i18n.set_language("zh")
        self.tmp = tempfile.mkdtemp(prefix="pc-center-i18n-")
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
            mock.patch.object(center_app, "agent_post", self.agent.post),
            mock.patch.object(center_app, "probe_host", _probe_host),
            mock.patch.object(center_app, "port_open", lambda *a, **k: False),
            mock.patch.object(center_app, "request_agent_launch",
                              lambda: None),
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
        for name, value in self._saved.items():
            setattr(config, name, value)
        i18n.set_language(self._prev_pref)

    def make_center(self):
        center = center_app.Center()
        self._centers.append(center)
        return center


class TestI18nTable(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("zh")

    def test_every_key_bilingual_nonempty(self):
        self.assertGreater(len(i18n.TRANSLATIONS), 200)
        for key, entry in i18n.TRANSLATIONS.items():
            self.assertTrue(entry.get("zh"), key)
            self.assertTrue(entry.get("en"), key)

    def test_missing_en_falls_back_to_zh_and_unknown_key(self):
        i18n.TRANSLATIONS["test.only_zh"] = {"zh": "只有中文", "en": ""}
        try:
            i18n.set_language("en")
            self.assertEqual(tr("test.only_zh"), "只有中文")
            self.assertEqual(tr("test.no_such_key"), "test.no_such_key")
        finally:
            del i18n.TRANSLATIONS["test.only_zh"]

    def test_format_placeholders_both_languages(self):
        i18n.set_language("zh")
        self.assertIn("PC1", tr("device.name", name="PC1"))
        i18n.set_language("en")
        self.assertIn("PC1", tr("device.name", name="PC1"))
        self.assertEqual(tr("countdown.pairing_remain", mm=9, ss=5),
                         "Expires in 09:05; a new code is generated "
                         "automatically")

    def test_system_language_detection(self):
        cases = [
            ({"LANG": "zh_CN.UTF-8"}, "", "zh"),
            ({"LANG": "en_US.UTF-8"}, "", "en"),
            ({"LC_ALL": "en_GB.UTF-8", "LANG": "zh_CN.UTF-8"}, "", "en"),
            ({"LANG": "C.UTF-8"}, "en_US", "en"),
            ({"LANG": "POSIX"}, "", "zh"),
            ({"LANG": "fr_FR.UTF-8"}, "", "zh"),   # 其它语言回退中文
            ({}, "Chinese (Simplified)_China", "zh"),
            ({}, "English_United States", "en"),
        ]
        for env, loc, want in cases:
            self.assertEqual(i18n.system_language(env, loc), want, (env, loc))

    def test_wizard_mirror_shared_keys_match_center(self):
        for key, entry in wizard_qt._TRANSLATIONS.items():
            self.assertTrue(entry.get("zh"), key)
            self.assertTrue(entry.get("en"), key)
            if key.startswith(("msg.", "countdown.", "common.")):
                self.assertEqual(entry, i18n.TRANSLATIONS[key], key)

    def test_wizard_english_render(self):
        info = {"allowed_roots": ["/tmp/ws"], "address": "http://x:8101",
                "tailscale": {"installed": False, "ip": ""},
                "bind_host": "127.0.0.1", "agent_running": True}
        wiz = wizard_qt.Wizard(info, language="en")
        try:
            self.assertEqual(wiz.step_btns[0].text(), "1  Welcome")
            self.assertEqual(wiz.btn_next.text(), "Next")
            self.assertIn("Step 1", wiz.step_btns[0].accessibleName())
            wiz._go(5)
            self.assertEqual(wiz.btn_next.text(), "Start")
            self.assertEqual(wiz.auto_check.text(), "Start on login")
        finally:
            wiz.close()
            wiz.deleteLater()
            wizard_qt._set_language("zh")


class TestLanguagePersistence(CenterBase):
    def test_language_persists_and_invalid_falls_back(self):
        data.save_settings({"language": "en"})
        self.assertEqual(data.load_settings()["language"], "en")
        data.save_settings({"language": "fr"})
        self.assertEqual(data.load_settings()["language"], "auto")
        with open(config.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"language": "xx", "dark_mode": "false"}, f)
        loaded = data.load_settings()
        self.assertEqual(loaded["language"], "auto")
        self.assertFalse(loaded["dark_mode"])  # 字符串不读成开

    def test_switch_language_rebuilds_immediately_keeps_page(self):
        center = self.make_center()
        center.switch_page(4)
        center.set_language("en")
        self.assertEqual(center.stack.currentIndex(), 4)
        self.assertEqual([b.text() for b in center.nav_btns],
                         ["Overview", "Projects", "Permissions", "Actions",
                          "Settings"])
        self.assertEqual(center.windowTitle(), "Muse PC Control Center")
        self.assertEqual(center.language_btns["en"].objectName(),
                         "primaryBtn")
        self.assertIn("Stop", center.floatball.stop_btn.text())
        with open(config.SETTINGS_FILE, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["language"], "en")
        center.set_language("zh")
        self.assertEqual(center.nav_btns[0].text(), "总览")
        self.assertEqual(center.stack.currentIndex(), 4)


class TestAccessibility(CenterBase):
    def test_nav_focus_order(self):
        center = self.make_center()
        center.show()
        app.processEvents()
        order, seen, w = [], set(), center.nav_btns[0]
        for _ in range(300):
            if w in center.nav_btns and w not in seen:
                seen.add(w)
                order.append(center.nav_btns.index(w))
            w = w.nextInFocusChain()
            if w is None or w is center.nav_btns[0]:
                break
        self.assertEqual(order, [0, 1, 2, 3, 4])

    def test_interactive_controls_have_accessible_names(self):
        self.agent.pending = [{
            "id": "c1", "category": "write",
            "summary": {"title": "写文件", "path": "a.txt"}}]
        center = self.make_center()
        center.refresh()
        center.render_agent_tasks([{
            "id": "t1", "status": "pending_user_confirm", "title": "任务"}])
        missing = []
        for cls in (QPushButton, QLineEdit, QListWidget, QCheckBox):
            for w in center.findChildren(cls):
                if not w.accessibleName():
                    missing.append((cls.__name__, getattr(w, "text",
                                                          lambda: "")()))
        self.assertEqual(missing, [])

    def test_shortcuts_stop_and_confirm_card(self):
        self.agent.pending = [{
            "id": "c1", "category": "write",
            "summary": {"title": "写文件", "path": "a.txt"}}]
        center = self.make_center()
        self.assertEqual(center._stop_shortcut.key().toString(), "Ctrl+.")
        self.assertEqual(center._stop_shortcut.context(),
                         Qt.ApplicationShortcut)
        center.refresh()
        cards = [w for w in center.findChildren(type(center.stack))
                 if w.objectName() == "card"]
        shortcuts = center.findChildren(QShortcut)
        keys = {s.key().toString(): s for s in shortcuts}
        self.assertIn("Ctrl+Y", keys)
        self.assertIn("Ctrl+N", keys)
        # 仅确认卡聚焦时触发，防误触
        self.assertEqual(keys["Ctrl+Y"].context(),
                         Qt.WidgetWithChildrenShortcut)
        self.assertEqual(keys["Ctrl+N"].context(),
                         Qt.WidgetWithChildrenShortcut)

    def test_contrast_main_text_and_buttons_aa(self):
        pairs = [
            ("#1d1d1f", "#ffffff"), ("#1d1d1f", "#f5f5f7"),
            ("#5f5f66", "#ffffff"), ("#5f5f66", "#f5f5f7"),
            ("#5f5f66", "#ececf0"), ("#5f5f66", "#f0f0f2"),
            ("#1d7434", "#e8f6ec"), ("#1d7434", "#ececf0"),
            ("#c0392b", "#fdecea"), ("#ffffff", "#1d1d1f"),
            ("#ffffff", "#1d7434"), ("#ffffff", "#c0392b"),
            ("#f5f5f7", "#2c2c2e"), ("#f5f5f7", "#1c1c1e"),
            ("#a1a1a6", "#2c2c2e"), ("#a1a1a6", "#1c1c1e"),
            ("#a1a1a6", "#242426"), ("#b8b8bd", "#3a3a3c"),
            ("#4ade80", "#1d3a24"), ("#4ade80", "#242426"),
            ("#ff6b6b", "#3a1d1d"), ("#ff6b6b", "#242426"),
            ("#1d1d1f", "#f5f5f7"),
        ]
        for fg, bg in pairs:
            self.assertGreaterEqual(styles.contrast_ratio(fg, bg), 4.5,
                                    (fg, bg))


class TestPerformance(CenterBase):
    def test_confirmation_cards_not_rebuilt_when_unchanged(self):
        self.agent.pending = [{
            "id": "c1", "category": "write",
            "summary": {"title": "写文件", "path": "a.txt"}}]
        center = self.make_center()
        center.refresh()
        first = [center.confirm_box.itemAt(i).widget()
                 for i in range(center.confirm_box.count())]
        center.refresh()
        center.refresh()
        again = [center.confirm_box.itemAt(i).widget()
                 for i in range(center.confirm_box.count())]
        self.assertEqual(first, again)  # 同一批控件，未全量重建
        self.agent.pending = [{
            "id": "c2", "category": "exec",
            "summary": {"title": "跑命令", "command": "dir"}}]
        center.refresh()
        changed = [center.confirm_box.itemAt(i).widget()
                   for i in range(center.confirm_box.count())]
        self.assertNotEqual(first, changed)

    def test_only_visible_page_pulls_agent_tasks(self):
        center = self.make_center()
        self.agent.gets.clear()
        center.switch_page(0)
        center.refresh()
        self.assertNotIn("/agent-tasks", self.agent.gets)
        center.switch_page(3)   # 动作页
        self.assertIn("/agent-tasks", self.agent.gets)

    def test_audit_tail_and_incremental_count(self):
        today = time.strftime("%Y-%m-%d")
        with open(config.AGENT_LOG_FILE, "w", encoding="utf-8") as f:
            for i in range(200):
                f.write(f"2020-01-01 00:00:00,000 action type=read n={i}\n")
            for i in range(30):
                f.write(f"{today} 10:00:00,000 action type=write n={i}\n")
        shown, count = data.read_audit()
        self.assertEqual(len(shown), 50)
        self.assertEqual(count, 30)
        with open(config.AGENT_LOG_FILE, "a", encoding="utf-8") as f:
            for i in range(5):
                f.write(f"{today} 11:00:00,000 action type=exec n={i}\n")
        shown, count = data.read_audit()
        self.assertEqual(count, 35)          # 增量追加计数
        self.assertIn("命令", shown[0])       # 最新在前
        with open(config.AGENT_LOG_FILE, "w", encoding="utf-8") as f:
            f.write(f"{today} 12:00:00,000 action type=read n=0\n")
        shown, count = data.read_audit()
        self.assertEqual((len(shown), count), (1, 1))  # 截断后重扫


class TestDeviceAndAgentTasks(CenterBase):
    def test_device_fallback_local_name_when_backend_missing(self):
        center = self.make_center()   # GET /device 返回 None
        self.assertIn(data.local_device_name(), center.device_label.text())
        self.assertTrue(center.device_note.text())  # 降级说明可见

    def test_device_from_backend_and_rename_success(self):
        self.agent.device = {"ok": True, "name": "书房电脑"}
        center = self.make_center()
        self.assertIn("书房电脑", center.device_label.text())
        self.assertIn("书房电脑", center.settings_device_label.text())
        with mock.patch.object(QInputDialog, "getText",
                               return_value=("新名字", True)):
            center.rename_device_ui()
        self.assertIn(("/admin/device", {"name": "新名字"}), self.agent.posts)
        self.assertIn("新名字", center.device_label.text())

    def test_device_rename_failure_keeps_old_name(self):
        self.agent.device = {"ok": True, "name": "旧名字"}
        self.agent.post_result = None     # 后端未就绪
        center = self.make_center()
        with mock.patch.object(QInputDialog, "getText",
                               return_value=("想改的名字", True)):
            center.rename_device_ui()
        self.assertIn("旧名字", center.device_label.text())
        self.assertIn("未改变", center.overview_feedback.text())

    def _task_buttons(self, center):
        btns = []
        for i in range(center.agent_task_box.count()):
            w = center.agent_task_box.itemAt(i).widget()
            if w is not None:
                btns.extend(w.findChildren(QPushButton))
        return btns

    def _task_texts(self, center):
        texts = []
        for i in range(center.agent_task_box.count()):
            w = center.agent_task_box.itemAt(i).widget()
            if w is not None:
                texts.extend(lab.text() for lab in w.findChildren(QLabel))
                if isinstance(w, QLabel):
                    texts.append(w.text())
        return texts

    def test_agent_tasks_five_statuses_and_buttons(self):
        center = self.make_center()
        tasks = [{"id": f"t{i}", "status": s, "title": f"任务{i}"}
                 for i, s in enumerate(
                     ["pending_claim", "claimed", "pending_user_confirm",
                      "done", "rejected"])]
        center.render_agent_tasks(tasks)
        texts = " ".join(self._task_texts(center))
        for label in ("待 Agent 认领", "Agent 已认领", "待你确认",
                      "已完成", "已拒绝"):
            self.assertIn(label, texts)
        btns = self._task_buttons(center)
        self.assertEqual(sorted(b.text() for b in btns),
                         ["拒绝派活", "确认派活"])
        confirm = next(b for b in btns if b.text() == "确认派活")
        confirm.click()
        self.assertIn(("/admin/agent-tasks/t2/confirm", None),
                      self.agent.posts)

    def test_agent_tasks_reject_and_empty_and_unavailable(self):
        center = self.make_center()
        center.render_agent_tasks([{
            "id": "t9", "status": "pending_user_confirm", "title": "x"}])
        reject = next(b for b in self._task_buttons(center)
                      if b.text() == "拒绝派活")
        reject.click()
        self.assertIn(("/admin/agent-tasks/t9/reject", None),
                      self.agent.posts)
        center.render_agent_tasks([])
        self.assertIn("暂无派活", " ".join(self._task_texts(center)))
        center.render_agent_tasks(None)
        self.assertIn("读不到", " ".join(self._task_texts(center)))


if __name__ == "__main__":
    unittest.main()
