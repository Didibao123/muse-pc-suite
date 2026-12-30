"""Screenshot / OCR / average-hash. Moved verbatim from agent.py;
behavior unchanged. run_ocr takes base_dir for its temp PNG (agent passes
its own BASE, preserving the original path)."""
import os

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def run_ocr(region=None, base_dir=None):
    """Windows.Media.Ocr on a screenshot region; returns text lines with boxes."""
    try:
        import asyncio
        from PIL import ImageGrab
        bbox = None
        if region:
            x, y, w, h = [int(v) for v in str(region).split(",")]
            bbox = (x, y, x + w, y + h)
        img = ImageGrab.grab(bbox=bbox).convert("RGB") if bbox else ImageGrab.grab().convert("RGB")
        tmp = os.path.join(base_dir or _BASE, "ocr-tmp.png")
        img.save(tmp)
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.globalization import Language
        from winrt.windows.storage import StorageFile, FileAccessMode
        from winrt.windows.graphics.imaging import BitmapDecoder
        async def _run():
            f = await StorageFile.get_file_from_path_async(tmp)
            stream = await f.open_async(FileAccessMode.READ)
            decoder = await BitmapDecoder.create_async(stream)
            bmp = await decoder.get_software_bitmap_async()
            eng = OcrEngine.try_create_from_language(Language("zh-Hans")) or OcrEngine.try_create_from_user_profile_languages()
            return await eng.recognize_async(bmp)
        result = asyncio.run(_run())
        lines = []
        for line in result.lines:
            words = [{"text": w.text, "x": w.bounding_rect.x, "y": w.bounding_rect.y,
                      "w": w.bounding_rect.width, "h": w.bounding_rect.height} for w in line.words]
            lines.append({"text": line.text, "words": words})
        return {"ok": True, "text": result.text, "lines": lines}
    except Exception as e:
        return {"ok": False, "error": f"ocr_failed:{e}"}

_last_capture_size = [None]


def last_capture_size():
    """Original (pre-downscale) size of the last full capture, so
    the server can map click coordinates onto a stored frame."""
    return _last_capture_size[0]

_dxcam = None
def take_screenshot_jpeg(max_width=960, quality=55, region=None):
    """Desktop screenshot via PIL ImageGrab; scaled JPEG, optional crop region.
    Returns (jpeg_bytes, average_hash_hex) for delta checks."""
    import io
    img = None
    try:
        global _dxcam
        if _dxcam is None:
            import dxcam
            _dxcam = dxcam.create(processor_backend="numpy")
        frame = _dxcam.grab(region=region) if region else _dxcam.grab()
        if frame is not None:
            from PIL import Image
            img = Image.fromarray(frame).convert("RGB")
    except Exception:
        img = None
    if img is None:
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=region).convert("RGB") if region else ImageGrab.grab().convert("RGB")
    if region is None:
        _last_capture_size[0] = img.size
    small = img.convert("L").resize((16, 16))
    pixels = list(small.getdata())
    avg = sum(pixels) / len(pixels)
    bits = 0
    for px in pixels:
        bits = (bits << 1) | (1 if px > avg else 0)
    ahash = f"{bits:064x}"
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue(), ahash

def ahash_similar(a, b, threshold=8):
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1") <= threshold
    except Exception:
        return False
