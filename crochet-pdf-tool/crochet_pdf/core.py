"""Extract editable text segments + images from a PDF, and rebuild the PDF
from an (edited or translated) segments file.

A "segment" is a paragraph: consecutive lines that were wrapped by the
original layout tool (Canva often stores every visual line as its own block,
so we re-join wrapped lines, otherwise a sentence would be translated in
broken halves).
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

import pymupdf as fitz

HERE = Path(__file__).resolve().parent
FONT_DIR = HERE.parent / "fonts"

# Original fonts are embedded as *subsets* (only the letters the author used,
# no é/ñ/ü/ß and even no 'q'), so new text must use a full replacement font.
FONT_MAP = {
    # original family (prefix stripped) -> (css family, file)
    "Sukar-black": ("MaliBlack", "Mali-Bold.ttf"),
    "Sukar-Bold": ("Mali", "Mali-Medium.ttf"),
    "Poppins-Medium": ("Poppins", "Poppins-Medium.ttf"),
    "Asap-Regular": ("Asap", "Asap.ttf"),
}
DEFAULT_FONT = ("Mali", "Mali-Medium.ttf")


def _base_font(name: str) -> str:
    return name.split("+", 1)[-1]


def _hex(c: int) -> str:
    return f"{c:06x}"


# ----------------------------------------------------------------- extract
def _lines(page):
    out = []
    for b in page.get_text("dict")["blocks"]:
        if b["type"] != 0:
            continue
        for ln in b["lines"]:
            spans = [s for s in ln["spans"] if s["text"].strip() or s["text"] == " "]
            if not spans or not "".join(s["text"] for s in spans).strip():
                continue
            out.append({"bbox": list(ln["bbox"]), "spans": spans})
    # reading order: by top, then left
    out.sort(key=lambda l: (round(l["bbox"][1]), l["bbox"][0]))
    return out


def _col_right(line, lines, page_right, img_rects=()):
    """Right edge of the text column this line lives in (limited by a text
    column or a photo to its right)."""
    x0, y0, x1, y1 = line["bbox"]
    right = page_right
    for r in img_rects:
        if r.x0 > x1 - 1 and r.y0 < y1 and r.y1 > y0:
            right = min(right, r.x0 - 8)
    for o in lines:
        ox0, oy0, ox1, oy1 = o["bbox"]
        if ox0 > x1 - 1 and oy0 < y1 + 30 and oy1 > y0 - 30:  # a column to the right
            right = min(right, ox0 - 10)
    return right


def _runs_html(spans, default_color, default_font):
    parts = []
    for s in spans:
        t = html.escape(s["text"])
        col = _hex(s["color"])
        if col != default_color and t.strip():
            t = f'<span style="color:#{col}">{t}</span>'
        f = s.get("font")
        if f and _base_font(f) != default_font and t.strip():
            t = f"<b>{t}</b>"
        if s.get("u") and t.strip():
            t = f"<u>{t}</u>"
        parts.append(t)
    return "".join(parts)


def _align(seg, page):
    x0, _, x1, _ = seg["bbox"]
    mid = page.rect.width / 2
    ls = seg["_lines"]
    if len(ls) > 1 and all(l["bbox"][2] > l["col_right"] - 6 for l in ls[:-1]) \
            and ls[0]["bbox"][2] - ls[0]["bbox"][0] > 250:
        return "justify"
    if abs((x0 + x1) / 2 - mid) < 6 and x0 > 70:
        return "center"
    return "left"


def extract(pdf_path: str | Path, img_dir: str | Path | None = None) -> dict:
    doc = fitz.open(pdf_path)
    pages = []
    for page in doc:
        lines = _lines(page)
        page_right = max([l["bbox"][2] for l in lines] + [page.rect.width / 2])
        img_rects = [r for im in page.get_images() for r in page.get_image_rects(im[0])]
        bullets = [d["rect"] for d in page.get_drawings()
                   if d["rect"].width < 9 and d["rect"].height < 9 and d.get("fill") is not None]
        ulines = [d["rect"] for d in page.get_drawings()
                  if d["rect"].height < 3 and 8 < d["rect"].width < 400 and d.get("fill") is not None]
        for l in lines:
            l["underlines"] = []
            for sp in l["spans"]:
                sb = fitz.Rect(sp["bbox"])
                for u in ulines:
                    ov = min(sb.x1, u.x1) - max(sb.x0, u.x0)
                    if sb.y1 - 8 < u.y0 < sb.y1 + 4 and ov > 0.5 * max(sb.width, 1):
                        sp["u"] = True
                        if u not in l["underlines"]:
                            l["underlines"].append(u)
        for l in lines:
            l["col_right"] = _col_right(l, lines, page_right, img_rects)
            x0, y0, x1, y1 = l["bbox"]
            l["bullet"] = any(b.x1 <= x0 + 1 and x0 - b.x1 < 20 and y0 < (b.y0 + b.y1) / 2 < y1
                              for b in bullets)
        segs = []
        for l in lines:
            s0 = l["spans"][0]
            size = round(s0["size"])
            x0, y0, x1, y1 = l["bbox"]
            starts_item = l["bullet"] or bool(re.match(r"^(Row|Rnd|Round)\s*\d", s0["text"].strip()))
            target = None
            for cur in reversed(segs):          # find an open paragraph in the same column
                prev = cur["_lines"][-1]
                px0, py0, px1, py1 = prev["bbox"]
                if abs(x0 - cur["bbox"][0]) >= 4 or cur["_size"] != size:
                    continue
                width = prev["col_right"] - cur["bbox"][0]
                wrapped = px1 > prev["col_right"] - 0.22 * width
                close = -1 <= y0 - py1 < s0["size"] * 0.9
                if wrapped and close and not starts_item:
                    target = cur
                break
            if target is not None:
                target["_lines"].append(l)
                b = target["bbox"]
                target["bbox"] = [min(b[0], x0), min(b[1], y0), max(b[2], x1), max(b[3], y1)]
            else:
                segs.append({"_lines": [l], "_size": size, "bbox": list(l["bbox"])})
        segs.sort(key=lambda s: (round(s["bbox"][1]), s["bbox"][0]))

        out_segs = []
        for i, s in enumerate(segs):
            spans = []
            for l in s["_lines"]:   # join soft-wrapped lines with a space ("mixed-" + "color" -> no space)
                if spans:
                    joiner = "" if spans[-1]["text"].rstrip().endswith("-") else " "
                    spans[-1] = dict(spans[-1], text=spans[-1]["text"].rstrip() + joiner)
                spans.extend(l["spans"])
            first = s["_lines"][0]["spans"][0]
            color = _hex(first["color"])
            text = re.sub(r"\s+", " ", "".join(sp["text"] for sp in spans)).strip()
            out_segs.append({
                "id": f"p{page.number}_s{i}",
                "bbox": [round(v, 2) for v in s["bbox"]],
                "line_bboxes": [[round(v, 2) for v in l["bbox"]] for l in s["_lines"]],
                "underline_rects": [[round(v, 2) for v in u] for l in s["_lines"] for u in l["underlines"]],
                "col_right": round(s["_lines"][0]["col_right"], 2),
                "font": _base_font(first["font"]),
                "size": round(first["size"], 2),
                "bold": bool(first["flags"] & 16),
                "color": color,
                "align": _align(s, page),
                "bullet": s["_lines"][0]["bullet"],
                "text": text,
                "html": re.sub(r"\s+", " ", _runs_html(spans, color, _base_font(first["font"]))).strip(),
                "new_html": None,   # set this to change the text
            })
        # max box we may grow into = down to the next segment in the same column
        for s in out_segs:
            below = [o["bbox"][1] for o in out_segs
                     if o is not s and o["bbox"][1] >= s["bbox"][3] - 1
                     and o["bbox"][0] < s["col_right"] and o["bbox"][2] > s["bbox"][0]]
            s["max_bottom"] = round(min(below + [page.rect.height - 20]), 2)

        images = []
        for info in page.get_images(full=True):
            xref = info[0]
            for r in page.get_image_rects(xref):
                images.append({"xref": xref, "bbox": [round(v, 2) for v in r],
                               "w": info[2], "h": info[3], "replace_with": None,
                               "ocr_text": None, "new_text": None})
            if img_dir:
                Path(img_dir).mkdir(parents=True, exist_ok=True)
                save_image(doc, xref, Path(img_dir) / f"img_{xref}.png")
        pages.append({"number": page.number, "width": page.rect.width,
                      "height": page.rect.height, "segments": out_segs, "images": images})
    return {"source": str(pdf_path), "pages": pages}


def save_image(doc, xref, path):
    pix = fitz.Pixmap(doc, xref)
    smask = doc.xref_get_key(xref, "SMask")
    if smask[0] == "xref":
        pix = fitz.Pixmap(pix, fitz.Pixmap(doc, int(smask[1].split()[0])))
    if pix.n - pix.alpha > 3:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    pix.save(str(path))


# ----------------------------------------------------------------- rebuild
BOLD_FILE = {"Mali-Medium.ttf": "Mali-Bold.ttf", "Mali-Bold.ttf": "Mali-Bold.ttf"}


def _css(fonts_used):
    rules = []
    for fam, file in {FONT_MAP.get(f, DEFAULT_FONT) for f in fonts_used}:
        rules.append(f'@font-face {{font-family: {fam}; src: url({file});}}')
        rules.append(f'@font-face {{font-family: {fam}; src: url({BOLD_FILE.get(file, file)}); font-weight: bold;}}')
    return "\n".join(rules)


def rebuild(seg_doc: dict, out_path: str | Path, min_scale: float = 0.72) -> list[dict]:
    """Write a new PDF. Only segments with new_html (and images with
    replace_with) are touched; everything else stays byte-identical.
    Returns a report: one entry per changed segment (fit / shrunk / overflow)."""
    doc = fitz.open(seg_doc["source"])
    arch = fitz.Archive(str(FONT_DIR))
    report = []
    for pinfo in seg_doc["pages"]:
        page = doc[pinfo["number"]]
        changed = [s for s in pinfo["segments"] if s.get("new_html") is not None
                   and s["new_html"] != s["html"]]
        # 1) remove the old text, keep images + vector art untouched
        for s in changed:
            for lb in s["line_bboxes"]:
                r = fitz.Rect(lb)
                r.y0 += r.height * 0.2   # shrink a bit so we never clip neighbours
                r.y1 -= r.height * 0.2
                page.add_redact_annot(r, fill=False)
        if changed:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                  graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                                  text=fitz.PDF_REDACT_TEXT_REMOVE)
        # 1b) remove old underlines of changed text (they are drawn shapes, not text)
        ul = [r for s in changed for r in s.get("underline_rects", [])]
        for r in ul:
            page.add_redact_annot(fitz.Rect(r) + (-1, -1, 1, 1), fill=False)
        if ul:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                  graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                                  text=fitz.PDF_REDACT_TEXT_NONE)
        # 2) write the new text, re-flowed into the original column
        for s in changed:
            fam, _ = FONT_MAP.get(s["font"], DEFAULT_FONT)
            x0, y0, _, _ = s["bbox"]
            bottom = max(s["max_bottom"], s["bbox"][3]) + 1
            if s.get("align") == "center":
                half = min(page.rect.width / 2 - 30, max(s["bbox"][2] - s["bbox"][0], 200) * 0.75)
                mid = (s["bbox"][0] + s["bbox"][2]) / 2
                box = fitz.Rect(mid - half, y0 - 1, mid + half, bottom)
            else:
                box = fitz.Rect(x0, y0 - 1, max(s["col_right"], s["bbox"][2]) + 2, bottom)
            line_h = 1.0 + (s["line_bboxes"][1][1] - s["line_bboxes"][0][1] - s["size"]) / s["size"] \
                if len(s["line_bboxes"]) > 1 else 1.25
            css = _css([s["font"]]) + (
                f"\n* {{font-family:{fam}; font-size:{s['size'] * 0.93:.2f}px; color:#{s['color']};"
                f" line-height:{max(1.1, min(line_h, 1.6)):.2f}; margin:0; padding:0;}}")
            body = f'<div style="text-align:{s.get("align","left")}">{s["new_html"]}</div>'
            spare, scale = page.insert_htmlbox(box, body, css=css, archive=arch, scale_low=min_scale)
            status = "fit" if scale >= 0.999 else ("shrunk" if spare >= 0 else "overflow")
            report.append({"id": s["id"], "status": status, "scale": round(scale, 2),
                           "text": s["text"][:60]})
        # 3) image replacements (same position + size)
        for im in pinfo["images"]:
            if im.get("replace_with"):
                page.replace_image(im["xref"], filename=_fit_aspect(im["replace_with"], im["w"], im["h"]))
    doc.subset_fonts()
    doc.save(str(out_path), garbage=4, deflate=True, use_objstms=1)
    return report


def _fit_aspect(path, w, h):
    """Pad the new picture to the old picture's shape, so it is not stretched."""
    from PIL import Image
    img = Image.open(path).convert("RGBA")
    if abs(img.width / img.height - w / h) < 0.02:
        return str(path)
    scale = min(w / img.width, h / img.height)
    img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))))
    canvas = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    canvas.paste(img, ((w - img.width) // 2, (h - img.height) // 2))
    out = Path(path).with_suffix(".fit.png")
    canvas.save(out)
    return str(out)


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def dump(obj, p):
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
