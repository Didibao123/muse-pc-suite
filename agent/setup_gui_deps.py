#!/usr/bin/env python3
"""One-step GUI dependency setup for source installs.

Decision (2026-12-30 audit P0-5): the agent core (files/shell/launch/
pairing/governance) is standard-library only. Screenshot needs Pillow;
OCR additionally needs the WinRT OCR bindings (Windows only). The exe
build bundles both, so exe users need nothing here. Source users run:

    python setup_gui_deps.py          # pip-install Pillow (+WinRT on Windows)
    python setup_gui_deps.py --check  # report tiers only, install nothing

UI control-tree actions (ui_tree/ui_click/...) need the external FlaUI
bridge process on 127.0.0.1:8100. It is a separate .NET component with
no source in this repo, so it is NOT bundled and this script cannot
install it; --check reports whether it is reachable and where its key
file is expected. Without it those actions fail explicitly and every
other tier keeps working.
"""
import os, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import first_run


def packages_for_platform(platform=None):
    platform = sys.platform if platform is None else platform
    if platform.startswith("win"):
        return list(first_run.GUI_PIP_PACKAGES)
    return ["Pillow"]  # WinRT OCR bindings exist only on Windows


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    caps = first_run.gui_capabilities()
    for line in first_run.gui_capability_lines(caps):
        print(line)
    if "--check" in argv:
        return 0
    if getattr(sys, "frozen", False):
        print("当前是 exe 版：Pillow/WinRT 应已随包打包；若上面显示缺失，"
              "说明安装包不完整，请重新下载完整便携包。")
        return 0 if caps["screenshot"] else 1
    pkgs = packages_for_platform()
    print("安装：" + " ".join(pkgs))
    r = subprocess.run([sys.executable, "-m", "pip", "install", *pkgs])
    if r.returncode != 0:
        print("pip 安装失败；可手动运行：python -m pip install "
              + " ".join(pkgs))
        return r.returncode
    caps = first_run.gui_capabilities()
    for line in first_run.gui_capability_lines(caps):
        print(line)
    return 0 if caps["screenshot"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
