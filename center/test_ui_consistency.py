"""UI 一致性守卫：每次改动保持 UI 一致（用户 2026-12-30 强调）。

规则见暂存 docs/design-system.md：
- 业务代码禁止自创颜色（十六进制只准出现在 styles.py 令牌区）；
- 按钮层级：toggle 只表开/关，approveBtn 只表批准/同意，
  页面主行动用 primaryBtn，次级用 btn/smallBtn，危险用 dangerBtn；
- 向导 wizard_qt.py 与控制中心 styles.py 共用选择器数值必须一致
  （向导在 agent 包内无法 import center，靠本测试锁镜像）。
"""
import pathlib
import re
import unittest

HERE = pathlib.Path(__file__).parent
WIZARD = HERE.parent / "muse-agent-pc" / "wizard_qt.py"
HEX = re.compile(r"#[0-9a-fA-F]{6}\b")


class TestNoMagicColors(unittest.TestCase):
    def test_hex_only_in_styles(self):
        for p in sorted(HERE.glob("*.py")):
            if p.name == "styles.py" or p.name.startswith("test_"):
                continue
            hits = HEX.findall(p.read_text(encoding="utf-8"))
            self.assertEqual(hits, [], f"{p.name} 自创颜色 {hits}，请用 styles 令牌")


class TestButtonHierarchy(unittest.TestCase):
    def test_toggle_only_for_on_off(self):
        src = (HERE / "app.py").read_text(encoding="utf-8")
        for label in re.findall(r'make_button\("([^"]+)", "toggle"\)', src):
            self.assertIn(label, ("开", "关", "—"),
                          f"toggle 被当行动按钮用：{label}")

    def test_approve_only_for_approve(self):
        for name in ("app.py", "app_picker.py"):
            src = (HERE / name).read_text(encoding="utf-8")
            for label in re.findall(r'make_button\("([^"]+)", "approveBtn"\)', src):
                self.assertTrue("批准" in label or "同意" in label,
                                f"{name} approveBtn 误用：{label}")

    def test_primary_exists_both_themes(self):
        import styles
        for sheet in (styles.STYLE, styles.DARK_STYLE):
            for sel in ("#primaryBtn", "#btn", "#smallBtn", "#approveBtn",
                        "#dangerBtn", "#toggle", "#card", "#title",
                        "#brandSub", "#subtitle", "#mono", "#pairCode",
                        "#divider"):
                self.assertIn(sel, sheet, f"样式表缺 {sel}")


def _rules(sheet):
    out = {}
    for m in re.finditer(r"([^{}]+)\{([^}]+)\}", sheet):
        body = re.sub(r"\s+", " ", m.group(2).strip())
        for sel in m.group(1).split(","):
            out[sel.strip()] = body
    return out


class TestWizardMirror(unittest.TestCase):
    def test_shared_selectors_match_center(self):
        if not WIZARD.exists():
            self.skipTest("向导源码不在相邻目录（暂存包内跳过）")
        import styles
        wiz = WIZARD.read_text(encoding="utf-8")
        sheets = re.findall(r'"""(.*?)"""', wiz, re.S)
        wiz_sheets = [s for s in sheets if "#primaryBtn" in s]
        self.assertEqual(len(wiz_sheets), 2, "向导应有浅/深两套样式")
        shared = ["#root", "#nav", "#brand", "#brandSub", "#title",
                  "#subtitle", "#card", "#cardTitle", "#cardDesc", "#mono",
                  "#pairCode", "#pillOn", "#pillOff", "#btn", "#btn:hover",
                  "#btn:disabled", "#primaryBtn", "#primaryBtn:hover",
                  "#primaryBtn:disabled", "#divider"]
        for wiz_sheet, center_sheet in zip(wiz_sheets,
                                           (styles.STYLE, styles.DARK_STYLE)):
            wr, cr = _rules(wiz_sheet), _rules(center_sheet)
            for sel in shared:
                self.assertIn(sel, wr, f"向导缺 {sel}")
                self.assertEqual(wr[sel], cr[sel],
                                 f"{sel} 向导与控制中心不一致")


if __name__ == "__main__":
    unittest.main()
