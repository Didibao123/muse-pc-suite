"""动作人话标签 + 当前/最近动作指标测试（隐私：不含内容）。"""
import unittest
from core.ops import Metrics, action_label


class TestActionLabel(unittest.TestCase):
    def test_write_shows_basename_not_content(self):
        label = action_label({"type": "write", "path": "E:/Work/项目说明.md",
                              "content": "秘密内容"})
        self.assertEqual(label, "写文件：项目说明.md")
        self.assertNotIn("秘密", label)

    def test_exec_hides_command(self):
        self.assertEqual(action_label({"type": "exec", "cmd": "rm -rf x"}),
                         "执行命令中")

    def test_click_window_and_target(self):
        self.assertEqual(
            action_label({"type": "ui_click", "window": "微信开发者工具",
                          "name": "编译按钮"}),
            "点击：微信开发者工具 编译按钮")

    def test_clipboard_hides_text(self):
        self.assertNotIn("abc", action_label(
            {"type": "clipboard_set", "text": "abc"}))


class TestMetricsCurrentRecent(unittest.TestCase):
    def test_current_elapsed_and_recent(self):
        clock = [1000.0]
        m = Metrics(clock=lambda: clock[0])
        m.begin("写文件：a.md")
        clock[0] += 12
        snap = m.snapshot()
        self.assertEqual(snap["current"]["label"], "写文件：a.md")
        self.assertEqual(snap["current"]["elapsed_s"], 12.0)
        m.end(True, 30)
        snap = m.snapshot()
        self.assertIsNone(snap["current"])
        self.assertEqual(snap["recent"][0]["label"], "写文件：a.md")
        self.assertTrue(snap["recent"][0]["ok"])

    def test_nested_current_stack(self):
        m = Metrics()
        m.begin("执行宏")
        m.begin("点击：确定")
        self.assertEqual(m.snapshot()["current"]["label"], "点击：确定")
        m.end(True, 1)
        self.assertEqual(m.snapshot()["current"]["label"], "执行宏")


if __name__ == "__main__":
    unittest.main(verbosity=2)
