#!/usr/bin/env python3
"""全面审计 UX/UI 修复回归（2026-12-30）。

覆盖：确认详情展示（summary/降级）、向导四修（裁剪渲染守卫/时序
门控/稍后再说标记/Tailscale 改绑）、不可逆二次确认、令牌轮换显示、
空状态与错误区分、离线不显假数据、作者专属卡隐藏、白名单中心调整、
深色持久化、托盘提醒去重、扫描失败与零结果区分。

运行：QT_QPA_PLATFORM=offscreen python -m unittest test_audit_ux -v
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _cand in ("muse-agent-pc", "agent"):
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "..", _cand)
    if os.path.isfile(os.path.join(_p, "wizard_qt.py")):
        sys.path.append(_p)  # append 防 agent 同名 test_bugfix 串扰发现
        break

from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

import config
import data
import widgets

ADDR = "http://100.64.0.9:8101"


def _wizard_info(tmp, **over):
    info = {"allowed_roots": [tmp],
            "tailscale": {"installed": True, "ip": "100.64.0.9"},
            "address": ADDR, "bind_host": "100.64.0.9", "port": 8101,
            "data_dir": tmp, "pairing_code": "ABCD-EFGH",
            "pairing_expires": time.time() + 600,
            "agent_running": True}
    info.update(over)
    return info


class TSummaryLines(unittest.TestCase):
    def test_real_server_summary_shape(self):
        item = {"id": "x" * 32, "category": "exec",
                "created": time.time(),
                "summary": {
                    "type": "exec", "category": "exec",
                    "risk_level": "high",
                    "risk_reasons": ["shell command"],
                    "source": {"kind": "bound", "name": "Muse-1"},
                    "command_preview": "rm -rf build",
                    "cwd": "/home/u/ws",
                    "expires_at": time.time() + 125,
                    "expires_in_seconds": 125}}
        lines = dict(widgets.confirmation_summary_lines(item))
        self.assertIn("执行命令", lines["类型"])
        self.assertEqual(lines["命令"], "rm -rf build")
        self.assertEqual(lines["工作目录"], "/home/u/ws")
        self.assertIn("Muse-1", lines["来源"])
        self.assertIn("高", lines["风险"])
        self.assertIn("后过期", lines["倒计时"])
        self.assertIn("rm -rf", widgets.confirmation_headline(item))

    def test_missing_summary_degrades_not_blind(self):
        lines = dict(widgets.confirmation_summary_lines(
            {"id": "abc", "category": "write"}))
        self.assertIn("未提供", lines["目标"])
        self.assertIn("批准前请谨慎", lines["目标"])
        self.assertEqual(lines["风险"], "中")  # 按类别兜底


class TWizardFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _wizard(self, tmp, **over):
        import wizard_qt
        wiz = wizard_qt.Wizard(_wizard_info(tmp, **over))
        wiz._pair_timer.stop()
        return wiz

    def test_connect_page_pair_code_visible_at_min_size(self):
        """渲染守卫：最小窗口 720x500 连接页配对码+主按钮在可视区。"""
        tmp = tempfile.mkdtemp()
        wiz = self._wizard(tmp)
        wiz.resize(720, 500)
        wiz.show()
        wiz._go(4)
        self.app.processEvents()
        for widget in (wiz.pair_code_label, wiz.pair_main_btn):
            top_left = widget.mapTo(wiz, widget.rect().topLeft())
            bottom = top_left.y() + widget.height()
            self.assertGreaterEqual(top_left.y(), 0)
            self.assertLessEqual(
                bottom, wiz.btn_back.mapTo(
                    wiz, wiz.btn_back.rect().topLeft()).y(),
                f"{widget} 被裁出可视区 bottom={bottom}")
            self.assertTrue(widget.isVisible())
        wiz.close()

    def test_agent_not_running_gates_pairing_message(self):
        tmp = tempfile.mkdtemp()
        wiz = self._wizard(tmp, agent_running=False)
        wiz._go(4)
        self.assertFalse(wiz.pair_main_btn.isEnabled())
        self.assertIn("代理还没启动", wiz.copy_feedback.text())
        wiz._on_agent_probe(True)
        self.assertTrue(wiz.pair_main_btn.isEnabled())
        wiz.close()

    def test_skip_writes_marker_and_finish_clears_it(self):
        tmp = tempfile.mkdtemp()
        wiz = self._wizard(tmp)
        wiz._finish_skip()
        with open(os.path.join(tmp, "wizard_done.json"), encoding="utf-8") as f:
            marker = json.load(f)
        self.assertFalse(marker["wizard_done"])
        self.assertTrue(marker["skipped"])
        wiz2 = self._wizard(tmp)
        wiz2._go(5)
        wiz2._next()
        with open(os.path.join(tmp, "wizard_done.json"), encoding="utf-8") as f:
            marker = json.load(f)
        self.assertTrue(marker["wizard_done"])
        self.assertTrue(wiz2.result["start"])

    def test_tailscale_redetect_rebinds(self):
        tmp = tempfile.mkdtemp()
        cfg = os.path.join(tmp, "config.json")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"bind_host": "127.0.0.1", "port": 8101}, f)
        wiz = self._wizard(
            tmp, tailscale={"installed": False, "ip": None},
            address="http://127.0.0.1:8101", bind_host="127.0.0.1",
            config_file=cfg)
        wiz._on_tailscale_detected({"installed": True, "ip": "100.64.0.9"})
        with open(cfg, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["bind_host"], "100.64.0.9")
        self.assertEqual(wiz.info["address"], ADDR)
        self.assertIn("已改绑", wiz.ts_feedback.text())
        wiz.close()

    def test_dark_follows_center_settings(self):
        import wizard_qt
        tmp = tempfile.mkdtemp()
        settings = os.path.join(tmp, "settings.json")
        with open(settings, "w", encoding="utf-8") as f:
            json.dump({"dark_mode": True}, f)
        with mock.patch.dict(os.environ,
                             {"MUSE_PC_SETTINGS_FILE": settings}):
            os.environ.pop("MUSE_PC_SUITE_DARK", None)
            self.assertTrue(wizard_qt._dark_from_settings({"data_dir": tmp}))


class TCenterFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="center-ux-")
        self._saved = {name: getattr(config, name) for name in
                       ("SETTINGS_FILE", "PROJECTS_FILE", "AGENT_KEY_FILE",
                        "AGENT_CONFIG_FILE", "WIZARD_MARKER_FILE",
                        "AGENT_LOG_FILE")}
        config.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        config.PROJECTS_FILE = os.path.join(self.tmp, "projects.json")
        config.AGENT_KEY_FILE = os.path.join(self.tmp, "agent-key.txt")
        config.AGENT_CONFIG_FILE = os.path.join(self.tmp, "config.json")
        config.WIZARD_MARKER_FILE = os.path.join(self.tmp, "wizard_done.json")
        config.AGENT_LOG_FILE = os.path.join(self.tmp, "agent-actions.log")
        with open(config.AGENT_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"allowedRoots": [self.tmp], "bind_host": "127.0.0.1"}, f)

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(config, name, value)

    def _center(self, health=None, get=None):
        import app as center_app
        with mock.patch.object(center_app, "agent_health",
                               return_value=health), \
             mock.patch.object(center_app, "agent_get",
                               side_effect=get or (lambda p: None)), \
             mock.patch.object(center_app, "request_agent_launch",
                               return_value=None):
            center = center_app.Center()
        for timer in (center.timer, center.pairing_timer,
                      center.float_timer, center.alert_timer):
            timer.stop()
        return center_app, center

    def test_confirmation_card_shows_detail(self):
        item = {"id": "a" * 32, "category": "write",
                "summary": {"type": "write", "category": "write",
                            "target": "/home/u/ws/report.md",
                            "risk_level": "medium",
                            "source": {"kind": "bound", "name": "Muse-1"},
                            "expires_in_seconds": 240}}
        _, center = self._center(
            get=lambda p: {"ok": True, "pending": [item]}
            if p == "/confirmations" else {"ok": True, "pending": []})
        center.refresh_confirmations()
        texts = [w.text() for w in center.confirm_box.parentWidget()
                 .findChildren(QLabel)] if False else [
            w.text() for w in center.findChildren(QLabel)]
        joined = "\n".join(texts)
        self.assertIn("/home/u/ws/report.md", joined)
        self.assertIn("Muse-1", joined)
        self.assertIn("后过期", joined)
        center.close()

    def test_offline_distinct_from_empty(self):
        _, center = self._center()  # agent_get 全 None = 离线
        center.refresh_confirmations()
        center.refresh_tokens()
        texts = "\n".join(w.text() for w in center.findChildren(QLabel))
        self.assertIn("读不到待确认列表", texts)
        self.assertIn("读不到令牌列表", texts)
        # 离线权限未知禁用，不显旧状态
        self.assertTrue(all(not b.isEnabled()
                            for b in center.perm_labels.values()))
        self.assertTrue(all(b.text() == "—"
                            for b in center.perm_labels.values()))
        center.close()

    def test_author_cards_hidden_by_default(self):
        _, center = self._center()
        self.assertFalse(center._service_visible["Apollo 串流"])
        self.assertFalse(center._service_visible["微信开发者工具"])
        self.assertFalse(center._health_visible["开发者工具"])
        center.close()

    def test_irreversible_actions_ask_first(self):
        center_app, center = self._center(
            health={"ok": True, "permissions": {"unsafe": False}})
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.No), \
             mock.patch.object(center_app, "agent_post") as post:
            center.freeze_all()
            center.token_revoke("k1")
            center.token_rotate("k1")
            center.rotate_key()
            center.set_shell_mode("direct")
            center.toggle_perm("unsafe")
        post.assert_not_called()
        center.close()

    def test_token_rotate_shows_new_token(self):
        center_app, center = self._center()
        shown = {}
        center._show_token_dialog = lambda t, tok, n: shown.update(
            title=t, token=tok)
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.Yes), \
             mock.patch.object(center_app, "agent_post",
                               return_value={"ok": True, "key": "new-tok"}), \
             mock.patch.object(center, "refresh_tokens"):
            center.token_rotate("k1")
        self.assertEqual(shown["token"], "new-tok")
        center.close()

    def test_whitelist_add_remove_writes_config(self):
        _, center = self._center()
        center._allowed_roots = [self.tmp]
        center.render_allowed_roots()
        other = tempfile.mkdtemp()
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.Yes):
            center._write_allowed_roots([self.tmp, other], "已添加")
            center.remove_allowed_root(other)
        with open(config.AGENT_CONFIG_FILE, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["allowedRoots"], [self.tmp])
        center.close()

    def test_dark_mode_persists(self):
        _, center = self._center()
        self.assertFalse(center._dark)
        with mock.patch.object(center, "refresh"):
            center.toggle_dark()
        self.assertTrue(data.load_settings()["dark_mode"])
        _, center2 = self._center()
        self.assertTrue(center2._dark)
        self.assertEqual(center2.dark_btn.text(), "开")
        center.close()
        center2.close()

    def test_tray_notify_dedupes(self):
        _, center = self._center()
        tray = mock.Mock()
        center.tray = tray
        item = {"id": "a" * 32, "category": "exec",
                "summary": {"type": "exec", "category": "exec",
                            "command_preview": "ls"}}
        center._notify_pending([item], "confirm")
        center._notify_pending([item], "confirm")
        self.assertEqual(tray.showMessage.call_count, 1)
        self.assertIn("ls", tray.showMessage.call_args[0][1])
        center.close()

    def test_wizard_row_shows_skipped(self):
        with open(config.WIZARD_MARKER_FILE, "w", encoding="utf-8") as f:
            json.dump({"wizard_done": False, "skipped": True}, f)
        _, center = self._center()
        self.assertIn("稍后再说", center.wizard_feedback.text())
        center.close()


class TDataFixes(unittest.TestCase):
    def test_detect_tailscale_fake(self):
        class Out:
            stdout = "100.64.0.9\n"
        ts = data.detect_tailscale(runner=lambda cmd: Out(),
                                   which=lambda name: "/usr/bin/tailscale")
        self.assertEqual(ts, {"installed": True, "ip": "100.64.0.9"})
        ts = data.detect_tailscale(which=lambda name: None)
        self.assertEqual(ts, {"installed": False, "ip": None})

    def test_probe_failure_not_fake_zeros(self):
        with mock.patch.object(data, "ps", return_value=""):
            self.assertFalse(data.probe_host()["ok"])

    def test_scan_failure_vs_empty(self):
        from app_picker import AppPickerDialog
        app = QApplication.instance() or QApplication(sys.argv)
        dlg = AppPickerDialog([], candidates=[])
        self.assertIn("没扫到", dlg.hint.text())
        dlg._scan_done(None)
        self.assertIn("扫描失败", dlg.hint.text())
        dlg.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
