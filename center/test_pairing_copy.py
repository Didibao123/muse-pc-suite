#!/usr/bin/env python3
"""一键复制按钮测试：复制话术生成、成功/失败反馈、向导连接步接线。

运行：QT_QPA_PLATFORM=offscreen python test_pairing_copy.py
"""
import os, sys, unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _cand in ("muse-agent-pc", "agent"):  # 源码布局 / 暂存包布局
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", _cand)
    if os.path.isfile(os.path.join(_p, "wizard_qt.py")):
        sys.path.insert(0, _p)
        break

from PySide6.QtWidgets import QApplication, QLabel, QPushButton

import widgets

ADDR = "http://100.64.0.9:8101"
CODE = "ABCD-EFGH"


class TPairingMessage(unittest.TestCase):
    def test_message_contains_address_code_and_instruction(self):
        msg = widgets.pairing_message(ADDR, CODE)
        self.assertIn(ADDR, msg)
        self.assertIn(CODE, msg)
        self.assertIn("SKILL.md", msg)
        self.assertIn("配对", msg)
        self.assertIn("自检", msg)
        self.assertIn("10 分钟", msg)
        self.assertIn("只能用一次", msg)
        self.assertNotIn("主密钥", msg)
        self.assertNotIn("X-Key", msg)

    def test_wizard_and_center_same_wording(self):
        import wizard_qt
        self.assertEqual(wizard_qt.pairing_message(ADDR, CODE),
                         widgets.pairing_message(ADDR, CODE))


class TCopyText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_copy_success_reads_back(self):
        self.assertTrue(widgets.copy_text("hello-copy"))
        self.assertEqual(QApplication.clipboard().text(), "hello-copy")

    def test_copy_failure_returns_false(self):
        class BadClipboard:
            def setText(self, text):
                raise RuntimeError("clipboard unavailable")

            def text(self):
                return ""

        self.assertFalse(widgets.copy_text("x", clipboard=BadClipboard()))


class TCopyButtonFeedback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_success_button_and_feedback(self):
        feedback = QLabel("")
        btn = widgets.make_copy_button(
            "复制给 Muse 的话",
            lambda: widgets.pairing_message(ADDR, CODE),
            feedback=feedback)
        btn.click()
        self.assertEqual(btn.text(), "已复制")
        self.assertIn("已复制", feedback.text())
        self.assertIn("10 分钟", feedback.text())
        self.assertEqual(QApplication.clipboard().text(),
                         widgets.pairing_message(ADDR, CODE))

    def test_failure_button_and_feedback(self):
        orig = widgets.copy_text
        widgets.copy_text = lambda text, clipboard=None: False
        try:
            feedback = QLabel("")
            btn = widgets.make_copy_button("复制地址", lambda: ADDR,
                                           feedback=feedback)
            btn.click()
            self.assertEqual(btn.text(), "复制失败")
            self.assertIn("手动", feedback.text())
        finally:
            widgets.copy_text = orig


class TWizardConnectPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _wizard(self, code):
        import wizard_qt
        # agent_running=True：代理已运行才放行复制话术（时序门控）
        info = {"allowed_roots": ["/tmp/ws"],
                "tailscale": {"installed": True, "ip": "100.64.0.9"},
                "address": ADDR, "pairing_code": code,
                "agent_running": True}
        wiz = wizard_qt.Wizard(info)
        wiz._go(4)  # 连接信息步
        return wiz

    def _buttons(self, wiz):
        return {b.text(): b for b in wiz.findChildren(QPushButton)}

    def test_three_copy_buttons_work(self):
        wiz = self._wizard(CODE)
        btns = self._buttons(wiz)
        for label in ("复制地址", "复制配对码", "复制给 Muse 的话"):
            self.assertIn(label, btns)
            self.assertTrue(btns[label].isEnabled())
        btns["复制地址"].click()
        self.assertEqual(QApplication.clipboard().text(), ADDR)
        btns["复制配对码"].click()
        self.assertEqual(QApplication.clipboard().text(), CODE)
        btns["复制给 Muse 的话"].click()
        self.assertEqual(QApplication.clipboard().text(),
                         widgets.pairing_message(ADDR, CODE))
        self.assertEqual(btns["复制给 Muse 的话"].text(), "已复制")
        self.assertIn("10 分钟", wiz.copy_feedback.text())
        wiz.close()

    def test_no_code_main_button_disabled(self):
        wiz = self._wizard(None)
        btns = self._buttons(wiz)
        self.assertFalse(btns["复制给 Muse 的话"].isEnabled())
        self.assertTrue(btns["复制地址"].isEnabled())
        wiz.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
