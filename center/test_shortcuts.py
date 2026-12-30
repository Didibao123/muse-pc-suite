#!/usr/bin/env python3
"""快捷入口数据层测试：增删排序持久化、空列表尊重、类型推断。"""
import json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config, data


class TShortcuts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = config.PROJECTS_FILE
        config.PROJECTS_FILE = os.path.join(self.tmp, "projects.json")

    def tearDown(self):
        config.PROJECTS_FILE = self.orig

    def test_add_dedupe_and_infer_kind(self):
        items = data.add_project_item([], "微信开发者工具",
                                      r"D:\微信web开发者工具\微信开发者工具.exe")
        items = data.add_project_item(items, "重复",
                                      r"d:\微信web开发者工具\微信开发者工具.exe")
        items = data.add_project_item(items, "项目", r"C:\Users\You\Projects\miniapp",
                                      kind="miniapp")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["kind"], "app")
        self.assertEqual(items[1]["kind"], "miniapp")

    def test_move_and_remove(self):
        items = [{"name": n, "path": f"C:\\{n}", "kind": "folder"}
                 for n in "abc"]
        items = data.move_project_item(items, 2, -1)
        self.assertEqual([i["name"] for i in items], ["a", "c", "b"])
        items = data.move_project_item(items, 0, -1)  # 越界不变
        self.assertEqual([i["name"] for i in items], ["a", "c", "b"])
        items = data.remove_project_item(items, 1)
        self.assertEqual([i["name"] for i in items], ["a", "b"])
        self.assertEqual(data.remove_project_item(items, 9), items)

    def test_persist_and_empty_list_respected(self):
        items = data.add_project_item([], "记事本", r"C:\Windows\notepad.exe")
        data.save_projects(items)
        self.assertEqual(data.load_projects(), items)
        data.save_projects([])
        self.assertEqual(data.load_projects(), [])  # 删光显示空状态，不顶默认
        with open(config.PROJECTS_FILE, encoding="utf-8") as f:
            self.assertEqual(json.load(f), [])

    def test_existing_projects_compatible(self):
        legacy = [{"name": "我的小程序", "path": r"C:\Users\You\Projects\miniapp",
                   "kind": "miniapp"}]
        data.save_projects(legacy)
        self.assertEqual(data.load_projects(), legacy)


if __name__ == "__main__":
    unittest.main(verbosity=2)
