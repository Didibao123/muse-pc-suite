#!/usr/bin/env python3
"""配对码倒计时 + 过期自动刷新测试。

覆盖：倒计时文案计算、刷新决策矩阵（待确认冻结/过期刷新/认领消耗
后刷新）、向导过期自动换新码且旧码立即失效、待确认期间不刷新、
复制内容随新码更新、向导与控制中心文案/逻辑一致。

运行：QT_QPA_PLATFORM=offscreen python test_pairing_countdown.py
"""
import os, sys, tempfile, time, unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
for _cand in ("muse-agent-pc", "agent"):  # 源码布局 / 暂存包布局
    _p = os.path.join(HERE, "..", _cand)
    if os.path.isfile(os.path.join(_p, "wizard_qt.py")):
        sys.path.insert(0, _p)
        AGENT_DIR = _p
        break

from PySide6.QtWidgets import QApplication, QPushButton

import widgets

ADDR = "http://100.64.0.9:8101"


class TCountdownMath(unittest.TestCase):
    def test_format(self):
        now = 1_000_000.0
        self.assertEqual(widgets.format_pairing_countdown(now + 572, now),
                         "09:32 后过期，过期自动刷新新码")
        self.assertEqual(widgets.format_pairing_countdown(now + 61, now),
                         "01:01 后过期，过期自动刷新新码")
        self.assertIn("已过期", widgets.format_pairing_countdown(now - 1, now))
        self.assertIn("自动刷新", widgets.format_pairing_countdown(None, now))

    def test_decision_matrix(self):
        now = 1_000_000.0
        d = widgets.pairing_refresh_decision
        self.assertEqual(d(True, now + 100, now, 0), "wait")
        self.assertEqual(d(True, now - 1, now, 0), "refresh")       # 过期刷新
        self.assertEqual(d(True, now - 1, now, 1), "hold")          # 待确认冻结
        self.assertEqual(d(True, now + 100, now, 1), "hold")
        self.assertEqual(d(True, now + 100, now, 0, consumed=True),
                         "refresh")                                  # 认领消耗后刷新
        self.assertEqual(d(True, now + 100, now, 1, consumed=True), "hold")
        self.assertEqual(d(False, None, now, 0), "none")

    def test_wizard_mirror_same(self):
        import wizard_qt
        now = 1_000_000.0
        self.assertEqual(wizard_qt.format_pairing_countdown(now + 572, now),
                         widgets.format_pairing_countdown(now + 572, now))
        self.assertEqual(
            wizard_qt.pairing_refresh_decision(True, now - 1, now, 0),
            widgets.pairing_refresh_decision(True, now - 1, now, 0))


class TWizardAutoRefresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _setup(self, expires_offset=600):
        import wizard_qt
        from core.pairing import PairingStore, PairingError
        self.PairingError = PairingError
        tmp = tempfile.mkdtemp(prefix="pair-countdown-")
        store = PairingStore(os.path.join(tmp, "agent-pairing.json"))
        code, expires = store.create_code(ttl=600)
        info = {"allowed_roots": [tmp],
                "tailscale": {"installed": True, "ip": "100.64.0.9"},
                "address": ADDR, "data_dir": tmp,
                "pairing_code": code,
                "pairing_expires": time.time() + expires_offset,
                "agent_running": True}  # 代理已运行才放行复制话术
        wiz = wizard_qt.Wizard(info)
        wiz._go(4)
        wiz._pair_timer.stop()
        return wiz, store, code

    def _buttons(self, wiz):
        return {b.text(): b for b in wiz.findChildren(QPushButton)}

    def test_countdown_shows_and_ticks(self):
        wiz, store, code = self._setup(expires_offset=572)
        wiz._pairing_tick(now=wiz._pair_expires - 572)
        self.assertEqual(wiz.pair_countdown_label.text(),
                         "09:32 后过期，过期自动刷新新码")
        wiz._pairing_tick(now=wiz._pair_expires - 61)
        self.assertEqual(wiz.pair_countdown_label.text(),
                         "01:01 后过期，过期自动刷新新码")
        self.assertEqual(wiz._pair_code, code)  # 未过期不换码

    def test_expired_auto_refresh_old_code_dead_copy_new(self):
        wiz, store, old_code = self._setup(expires_offset=-1)
        wiz._pairing_tick()
        new_code = wiz._pair_code
        self.assertNotEqual(new_code, old_code)
        self.assertEqual(wiz.pair_code_label.text(), new_code)
        self.assertIn("配对码已刷新，请重新复制", wiz.copy_feedback.text())
        self.assertIn("后过期", wiz.pair_countdown_label.text())
        # 旧码立即失效
        with self.assertRaises(self.PairingError):
            store.claim(old_code, "Muse", "100.64.0.2")
        # 复制内容随新码更新
        btns = self._buttons(wiz)
        btns["复制给 Muse 的话"].click()
        clip = QApplication.clipboard().text()
        self.assertIn(new_code, clip)
        self.assertNotIn(old_code, clip)
        btns["复制配对码"].click()
        self.assertEqual(QApplication.clipboard().text(), new_code)
        # 新码可认领
        claim_id, _secret = store.claim(new_code, "Muse", "100.64.0.2")
        self.assertTrue(claim_id)

    def test_pending_hold_no_refresh_then_consumed_refresh(self):
        # 先认领制造待确认（码被消耗），再开向导且码已过期
        import wizard_qt
        from core.pairing import PairingStore
        tmp = tempfile.mkdtemp(prefix="pair-countdown-")
        store = PairingStore(os.path.join(tmp, "agent-pairing.json"))
        code, _exp = store.create_code(ttl=600)
        claim_id, _secret = store.claim(code, "Muse", "100.64.0.2")
        info = {"allowed_roots": [tmp],
                "tailscale": {"installed": True, "ip": "100.64.0.9"},
                "address": ADDR, "data_dir": tmp,
                "pairing_code": code,
                "pairing_expires": time.time() - 1}
        wiz = wizard_qt.Wizard(info)
        wiz._go(4)
        wiz._pair_timer.stop()
        wiz._pairing_tick()  # 已过期但待确认 -> 冻结
        self.assertEqual(wiz._pair_code, code)
        self.assertIn("等待", wiz.pair_countdown_label.text())
        self.assertIn("不刷新", wiz.pair_countdown_label.text())
        # 本机拒绝后，下一 tick 自动生成新码
        store.decide(claim_id, approve=False)
        wiz._pairing_tick()
        self.assertNotEqual(wiz._pair_code, code)
        self.assertIn("配对码已刷新，请重新复制", wiz.copy_feedback.text())




class TCenterTick(unittest.TestCase):
    """控制中心设置页 tick 接线（假 self + 假 agent_post，不起整窗）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _center(self):
        import app as center_app
        from PySide6.QtWidgets import QLabel
        c = center_app.Center.__new__(center_app.Center)
        c._pairing_address = ADDR
        c._pairing_code = "ABCD-EFGH"
        c._pairing_expires = time.time() + 572
        c._pairing_consumed = False
        c._pairing_pending_count = 0
        c.pairing_code_label = QLabel("")
        c.pairing_countdown_label = QLabel("")
        c.pairing_copy_feedback = QLabel("")
        c.pairing_copy_btns = []
        return center_app, c

    def test_center_countdown_and_auto_refresh(self):
        center_app, c = self._center()
        c._pairing_tick(now=c._pairing_expires - 572)
        self.assertEqual(c.pairing_countdown_label.text(),
                         "09:32 后过期，过期自动刷新新码")
        orig = center_app.agent_post
        center_app.agent_post = lambda path, body=None: {
            "ok": True, "code": "JKLM-NPQR", "address": ADDR,
            "expires_at": time.time() + 600}
        try:
            c._pairing_tick(now=c._pairing_expires + 1)  # 过期自动刷新
        finally:
            center_app.agent_post = orig
        self.assertEqual(c._pairing_code, "JKLM-NPQR")
        self.assertIn("配对码已刷新，请重新复制",
                      c.pairing_copy_feedback.text())
        self.assertIn("JKLM-NPQR", c.pairing_code_label.text())

    def test_center_pending_hold(self):
        center_app, c = self._center()
        c._pairing_pending_count = 1
        c._pairing_tick(now=c._pairing_expires + 100)
        self.assertEqual(c._pairing_code, "ABCD-EFGH")  # 不刷新
        self.assertIn("不刷新", c.pairing_countdown_label.text())

if __name__ == "__main__":
    unittest.main(verbosity=2)
