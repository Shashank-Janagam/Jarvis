"""On-demand local OCR for text printed inside images and thumbnails."""
import base64
import io

from PIL import Image, ImageEnhance, ImageOps


def read_region(core, args, image=None):
    sw, sh = core.pyautogui.size() if image is None else image.size
    fields = ("x1", "y1", "x2", "y2")
    supplied = [field in args for field in fields]
    if any(supplied) and not all(supplied):
        return {"ok": False, "error": "Provide all four region coordinates."}, None
    if all(supplied):
        try:
            values = [float(args[field]) for field in fields]
        except (TypeError, ValueError):
            return {"ok": False, "error": "Invalid region coordinates."}, None
        if not all(0 <= value <= 1000 for value in values):
            return {"ok": False, "error": "Region coordinates must be 0 to 1000."}, None
        left = round(values[0] * sw / 1000)
        top = round(values[1] * sh / 1000)
        right = round(values[2] * sw / 1000)
        bottom = round(values[3] * sh / 1000)
    else:
        left, top, right, bottom = core._active_window_bbox() or (0, 0, sw, sh)
    left, right = max(0, left), min(sw, right)
    top, bottom = max(0, top), min(sh, bottom)
    if right - left < 24 or bottom - top < 20:
        return {"ok": False, "error": "Select a visible region at least 24 by 20 pixels."}, None
    crop = image.crop((left, top, right, bottom)) if image is not None else core.ImageGrab.grab(
        bbox=(left, top, right, bottom))
    factor = min(3.0, max(1.0, 1000 / max(crop.size)))
    factor = min(factor, 2600 / max(crop.size))
    if factor > 1.1:
        crop = crop.resize((round(crop.width * factor), round(crop.height * factor)),
                           Image.Resampling.LANCZOS)
    enhanced = ImageOps.autocontrast(crop.convert("RGB"), cutoff=1)
    enhanced = ImageEnhance.Contrast(enhanced).enhance(1.4)
    ocr = core._ocr_extract_lines(img=enhanced, timeout=2.5)
    lines = []
    for line in ocr:
        text = str(line.get("t") or "").strip()
        if text:
            lines.append({"text": text[:300],
                          "x": left + round(line.get("cx", 0) / factor),
                          "y": top + round(line.get("cy", 0) / factor)})
    output = io.BytesIO()
    crop.convert("RGB").save(output, format="JPEG", quality=88)
    return {
        "ok": True, "ocr_found": bool(lines), "lines": lines[:80],
        "text": " ".join(line["text"] for line in lines[:80]),
        "region_px": [left, top, right, bottom],
        "zoom": round(factor, 2),
        "message": "Read the cropped image itself if OCR misses stylized text."
    }, base64.b64encode(output.getvalue()).decode("ascii")
