"""Text inside pictures.

detect(): OCR every image (optional, needs `pip install rapidocr-onnxruntime`).
render_text_image(): draw a replacement picture (transparent PNG, same pixel
size) with the translated words, for title/banner images. Photos with text
written on them cannot be redrawn this way - they need a manual edit.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"


def detect(png_path, min_conf=0.5):
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return None  # OCR not installed
    global _OCR
    try:
        _OCR
    except NameError:
        _OCR = RapidOCR()
    res, _ = _OCR(str(png_path))
    words = [r[1] for r in (res or []) if float(r[2]) >= min_conf and len(r[1].strip()) > 1]
    return " ".join(words) or None


def _wrap(draw, text, font, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


def render_text_image(text, size, out_path, font_file="Creepster-Regular.ttf",
                      color=(0, 0, 0, 255), shadow=True, max_lines=3):
    W, H = size
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    best = None
    for fs in range(int(H * 0.9), 10, -2):
        font = ImageFont.truetype(str(FONT_DIR / font_file), fs)
        lines = _wrap(d, text, font, W * 0.97)
        lh = fs * 1.05
        if len(lines) <= max_lines and lh * len(lines) <= H * 0.95 \
                and all(d.textlength(l, font=font) <= W * 0.97 for l in lines):
            best = (font, lines, lh)
            break
    font, lines, lh = best
    y = (H - lh * len(lines)) / 2
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    for l in lines:
        x = (W - ld.textlength(l, font=font)) / 2
        ld.text((x, y), l, font=font, fill=color)
        y += lh
    if shadow:
        sh = layer.split()[3].filter(ImageFilter.GaussianBlur(4))
        shadow_img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        shadow_img.putalpha(sh.point(lambda a: a * 0.35))
        img = Image.alpha_composite(img, shadow_img.transform(img.size, Image.AFFINE, (1, 0, -4, 0, 1, -4)))
    img = Image.alpha_composite(img, layer)
    img.save(out_path)
    return out_path
