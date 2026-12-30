#!/usr/bin/env python3
"""已装软件扫描测试：.lnk 解析、目录/注册表扫描、过滤、去重、批量添加。"""
import os, struct, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app_scan


def make_lnk(target, unicode_path=True):
    """拼一个最小 .lnk：Header + LinkInfo(LocalBasePath)。"""
    header = bytearray(76)
    header[:4] = b"L\x00\x00\x00"
    struct.pack_into("<I", header, 20, 0x2)  # HasLinkInfo
    if unicode_path:
        path_bytes = target.encode("utf-16-le") + b"\x00\x00"
        header_size = 0x24
    else:
        path_bytes = target.encode() + b"\x00"
        header_size = 0x1C
    link_info = bytearray(header_size)
    struct.pack_into("<I", link_info, 0, header_size + len(path_bytes))
    struct.pack_into("<I", link_info, 4, header_size)
    struct.pack_into("<I", link_info, 16, header_size)
    if unicode_path:
        struct.pack_into("<I", link_info, 28, header_size)
    return bytes(header) + bytes(link_info) + path_bytes


class TLnkParse(unittest.TestCase):
    def test_parse_unicode_and_ansi(self):
        self.assertEqual(
            app_scan.parse_lnk_target(make_lnk(r"C:\Apps\微信开发者工具.exe")),
            r"C:\Apps\微信开发者工具.exe")
        self.assertEqual(
            app_scan.parse_lnk_target(make_lnk(r"D:\Tools\app.exe", False)),
            r"D:\Tools\app.exe")

    def test_parse_garbage_returns_none(self):
        self.assertIsNone(app_scan.parse_lnk_target(b"not a lnk"))
        self.assertIsNone(app_scan.parse_lnk_target(b""))


class TScanDirs(unittest.TestCase):
    def test_scan_filter_and_missing_target(self):
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, "子目录"))
        for name in ("微信开发者工具.lnk", "卸载微信.lnk", "帮助文档.lnk",
                     "失效入口.lnk"):
            open(os.path.join(tmp, name), "wb").close()
        open(os.path.join(tmp, "子目录", "Cursor.lnk"), "wb").close()
        targets = {"微信开发者工具": r"D:\微信web开发者工具\微信开发者工具.exe",
                   "卸载微信": r"D:\微信\unins000.exe",
                   "帮助文档": r"D:\微信\help.exe",
                   "失效入口": r"D:\不存在\gone.exe",
                   "Cursor": r"C:\Users\x\AppData\Local\Programs\Cursor\Cursor.exe"}
        resolver = lambda p: targets[os.path.splitext(os.path.basename(p))[0]]
        found = app_scan.scan_shortcut_dirs(
            [tmp], resolver=resolver, exists=lambda p: "不存在" not in p)
        self.assertEqual(sorted(c["name"] for c in found),
                         ["Cursor", "微信开发者工具"])


class TScanRegistry(unittest.TestCase):
    def test_registry_filter_and_icon_path(self):
        entries = [
            {"DisplayName": "Visual Studio Code",
             "DisplayIcon": r'"C:\Apps\VS Code\Code.exe",0'},
            {"DisplayName": "某系统组件", "SystemComponent": 1,
             "DisplayIcon": r"C:\Apps\sys.exe"},
            {"DisplayName": "KB 更新补丁", "ParentKeyName": "x",
             "DisplayIcon": r"C:\Apps\kb.exe"},
            {"DisplayName": "卸载某某", "DisplayIcon": r"C:\Apps\unins.exe"},
            {"DisplayName": "剪映", "InstallLocation": r"D:\Jianying"},
            {"DisplayName": "多 exe 无主名", "InstallLocation": r"D:\Multi"},
        ]
        found = app_scan.scan_registry_entries(
            entries, exists=lambda p: True,
            listdir=lambda d: ["Jianying.exe"] if "Jianying" in d
            else ["a.exe", "b.exe"])
        names = [c["name"] for c in found]
        self.assertIn("Visual Studio Code", names)
        self.assertIn("剪映", names)
        self.assertNotIn("某系统组件", names)
        self.assertNotIn("多 exe 无主名", names)  # 猜不准不乱加
        code = [c for c in found if c["name"] == "Visual Studio Code"][0]
        self.assertEqual(code["path"], r"C:\Apps\VS Code\Code.exe")


class TMergeAndAdd(unittest.TestCase):
    def test_dedupe_across_sources_and_mark_existing(self):
        a = [{"name": "Cursor", "path": r"C:\Apps\Cursor.exe",
              "kind": "app", "source": "shortcut"}]
        b = [{"name": "Cursor 编辑器", "path": r"c:\apps\cursor.exe",
              "kind": "app", "source": "registry"},
             {"name": "记事本", "path": r"D:\Tools\notepad.exe",
              "kind": "app", "source": "registry"}]
        merged = app_scan.merge_candidates(a, b)
        self.assertEqual([c["name"] for c in merged], ["Cursor", "记事本"])
        marked = app_scan.mark_existing(
            merged, [{"name": "旧", "path": r"C:\APPS\CURSOR.EXE",
                      "kind": "app"}])
        self.assertTrue(marked[0]["already"])
        self.assertFalse(marked[1]["already"])

    def test_batch_add_dedupes(self):
        items = [{"name": "Cursor", "path": r"C:\Apps\Cursor.exe",
                  "kind": "app"}]
        selected = [{"name": "Cursor", "path": r"c:\apps\cursor.exe",
                     "kind": "app"},
                    {"name": "剪映", "path": r"D:\Jianying\Jianying.exe",
                     "kind": "app"}]
        items = app_scan.add_selected(items, selected)
        self.assertEqual([i["name"] for i in items], ["Cursor", "剪映"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
