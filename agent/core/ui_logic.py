"""UI geometry/routing logic: precise click, display layout, crop, UIA router.
Moved verbatim from enhancements.py / enhancements2.py; behavior unchanged."""
import io

# ---------- 7. Precise click (pure logic) ----------
class PreciseClick:
    """Zoom into target region, map a point found in the zoomed crop back to
    screen coordinates. The vision call itself is injected."""
    def __init__(self, zoom=3, crop_w=160, crop_h=120, enabled=True):
        self.zoom, self.crop_w, self.crop_h, self.enabled = zoom, crop_w, crop_h, enabled

    def crop_box(self, x, y, screen_w, screen_h):
        x0 = max(0, min(x - self.crop_w // 2, screen_w - self.crop_w))
        y0 = max(0, min(y - self.crop_h // 2, screen_h - self.crop_h))
        return (x0, y0, x0 + self.crop_w, y0 + self.crop_h)

    def map_back(self, box, zoomed_x, zoomed_y):
        """Point in zoomed crop pixels -> screen coordinates."""
        return (round(box[0] + zoomed_x / self.zoom),
                round(box[1] + zoomed_y / self.zoom))

    def refine(self, x, y, screen_w, screen_h, locate_in_crop):
        """locate_in_crop(box, zoom)->(zx, zy)|None. Falls back to (x, y)."""
        if not self.enabled:
            return {"x": x, "y": y, "refined": False, "reason": "disabled"}
        box = self.crop_box(x, y, screen_w, screen_h)
        found = locate_in_crop(box, self.zoom)
        if not found:
            return {"x": x, "y": y, "refined": False, "reason": "not_found_in_crop"}
        rx, ry = self.map_back(box, found[0], found[1])
        return {"x": rx, "y": ry, "refined": True, "moved_px": abs(rx - x) + abs(ry - y)}

# ---------- 21. DPI / multi-monitor coordinate transform ----------
class DisplayLayout:
    """Monitors in physical pixels (origin may be negative for left/top
    secondary screens), each with a scale factor (1.0/1.25/1.5...).
    Screenshot pixels are physical; logical coords = physical / scale."""
    def __init__(self, monitors):
        # monitors: [{x,y,w,h,scale}] physical-pixel rects
        self.monitors = monitors

    def monitor_at(self, px, py):
        for m in self.monitors:
            if m["x"] <= px < m["x"] + m["w"] and m["y"] <= py < m["y"] + m["h"]:
                return m
        return None

    def physical_to_logical(self, px, py):
        m = self.monitor_at(px, py) or self.monitors[0]
        return (round(m["x"] + (px - m["x"]) / m["scale"]),
                round(m["y"] + (py - m["y"]) / m["scale"]))

    def logical_to_physical(self, lx, ly):
        # find monitor whose logical rect contains the point
        for m in self.monitors:
            lw, lh = m["w"] / m["scale"], m["h"] / m["scale"]
            if m["x"] <= lx < m["x"] + lw and m["y"] <= ly < m["y"] + lh:
                return (round(m["x"] + (lx - m["x"]) * m["scale"]),
                        round(m["y"] + (ly - m["y"]) * m["scale"]))
        m = self.monitors[0]
        return (round(m["x"] + (lx - m["x"]) * m["scale"]),
                round(m["y"] + (ly - m["y"]) * m["scale"]))

    def screenshot_point_to_click(self, sx, sy, shot_w, shot_h, monitor_index=0):
        """Point in a (possibly downscaled) screenshot of one monitor ->
        physical click coordinates on the virtual desktop."""
        m = self.monitors[monitor_index]
        return (round(m["x"] + sx * m["w"] / shot_w),
                round(m["y"] + sy * m["h"] / shot_h))

# ---------- 23. Region screenshot crop + compress ----------
def crop_and_compress(image_bytes, region=None, max_width=960, quality=55):
    """Crop (x,y,w,h) then downscale+JPEG-compress. Returns (bytes, info).
    Uses Pillow; region is clamped to image bounds."""
    from PIL import Image
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    orig_size, orig_bytes = img.size, len(image_bytes)
    if region:
        x, y, w, h = region
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(img.width, x + w), min(img.height, y + h)
        if x1 <= x0 or y1 <= y0:
            raise ValueError("region_outside_image")
        img = img.crop((x0, y0, x1, y1))
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    out = buf.getvalue()
    return out, {"orig_size": orig_size, "size": img.size,
                 "orig_bytes": orig_bytes, "bytes": len(out)}

# ---------- 24. UIA-first routing ----------
class UiaRouter:
    """find_uia(target)->element|None (FlaUI on real machine);
    screenshot_locate(target)->(x,y)|None fallback."""
    def __init__(self, find_uia, screenshot_locate, click_element, click_xy):
        self.find_uia, self.screenshot_locate = find_uia, screenshot_locate
        self.click_element, self.click_xy = click_element, click_xy

    def click(self, target):
        el = self.find_uia(target)
        if el is not None:
            return {"ok": True, "route": "uia", "result": self.click_element(el)}
        pt = self.screenshot_locate(target)
        if pt is not None:
            return {"ok": True, "route": "screenshot",
                    "result": self.click_xy(pt[0], pt[1])}
        return {"ok": False, "error": "target_not_found_both_routes"}
