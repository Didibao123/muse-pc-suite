#!/usr/bin/env python3
"""Tray icon: shows agent status, right-click to open folder / quit tray."""
import os, sys
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "vendor"))
try:
    import pystray
    from PIL import Image, ImageDraw
except Exception:
    raise SystemExit(0)
img = Image.new("RGB", (64, 64), (20, 20, 30))
d = ImageDraw.Draw(img)
d.ellipse((10, 10, 54, 54), outline=(255, 255, 255), width=4)
d.ellipse((26, 26, 38, 38), fill=(255, 255, 255))
icon = pystray.Icon("muse-pc-agent", img, "Muse PC Agent", menu=pystray.Menu(
    pystray.MenuItem("Open folder", lambda: os.startfile(BASE)),
    pystray.MenuItem("Quit tray", lambda: icon.stop()),
))
icon.run()
