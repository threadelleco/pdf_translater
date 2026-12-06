"""Canva-style editor back end.

open_project(): turns a PDF into an editable "project":
  * every paragraph becomes a text box (live text in a bundled, accent-capable font)
  * every normal picture becomes an image object you can move / resize / replace / delete
  * a clean background picture of each page (text and movable pictures removed)
    is rendered so the browser can draw the boxes on top of it.

export_pdf(): writes the new PDF from the ORIGINAL file. Untouched text and
pictures stay exactly as they were (original fonts, full quality); only the
boxes you changed are removed and drawn again.

Translation is NOT part of this file. It stays its own tool (cli.py translate).
"""
from __future__ import annotations

import html
import json
import re
import time
import uuid
from pathlib import Path

import pymupdf as fitz

from . import core

FONT_DIR = Path(__file__).resolve().parent.parent / "fonts"

# family -> (regular file, bold file, category). All free (OFL / Apache) and
# all have the accents needed for French, Spanish, German, Italian.
FONTS = {
    "Mali":           ("Mali-Medium.ttf", "Mali-Bold.ttf", "Cute"),
    "Sniglet":        ("Sniglet-Regular.ttf", "Sniglet-ExtraBold.ttf", "Cute"),
    "Fredoka":        ("Fredoka-Regular.ttf", "Fredoka-Bold.ttf", "Cute"),
    "Itim":           ("Itim-Regular.ttf", "Itim-Regular.ttf", "Cute"),
    "Poppins":        ("Poppins-Regular.ttf", "Poppins-Bold.ttf", "Clean"),
    "Poppins Medium": ("Poppins-Medium.ttf", "Poppins-Bold.ttf", "Clean"),
    "Nunito":         ("Nunito-Regular.ttf", "Nunito-Bold.ttf", "Clean"),
    "Lato":           ("Lato-Regular.ttf", "Lato-Bold.ttf", "Clean"),
    "Asap":           ("Asap-Regular.ttf", "Asap-Bold.ttf", "Clean"),
    "Arimo":          ("Arimo-Regular.ttf", "Arimo-Bold.ttf", "Clean"),
    "Lora":           ("Lora-Regular.ttf", "Lora-Bold.ttf", "Serif"),
    "Gelasio":        ("Gelasio-Regular.ttf", "Gelasio-Bold.ttf", "Serif"),
    "Kalam":          ("Kalam-Regular.ttf", "Kalam-Bold.ttf", "Handwritten"),
    "Patrick Hand":   ("PatrickHand-Regular.ttf", "PatrickHand-Regular.ttf", "Handwritten"),
    "Dancing Script": ("DancingScript-Regular.ttf", "DancingScript-Bold.ttf", "Handwritten"),
    "Pacifico":       ("Pacifico-Regular.ttf", "Pacifico-Regular.ttf", "Display"),
    "Amatic SC":      ("AmaticSC-Regular.ttf", "AmaticSC-Bold.ttf", "Display"),
    "Creepster":      ("Creepster-Regular.ttf", "Creepster-Regular.ttf", "Display"),
}


def font_list():
    return [{"name": k, "category": v[2], "regular": v[0], "bold": v[1]} for k, v in FONTS.items()]


def pick_font(orig: str):
    """Original PDF font name -> (family, bold, size factor)."""
    n = orig.lower()
    bold = any(w in n for w in ("bold", "black", "heavy", "semibold"))
    if n.startswith("sukar"):
        return "Mali", "black" in n, 0.93
    if "poppins" in n:
        return ("Poppins Medium" if "medium" in n else "Poppins"), bold, 1.0
    for fam in FONTS:
        if fam.lower().replace(" ", "") in n.replace(" ", ""):
            return fam, bold, 1.0
    if any(w in n for w in ("georgia", "times", "serif", "garamond", "baskerville", "cambria")) and "sans" not in n:
        return "Gelasio", bold, 1.0
    if any(w in n for w in ("comic", "chalk", "marker", "hand")):
        return "Kalam", bold, 0.95
    return "Arimo", bold, 1.0   # Helvetica / Arial / unknown sans


# --------------------------------------------------------------- open
MAX_TEXT_PER_PAGE = 220
MAX_IMAGES_PER_PAGE = 60


def _is_bold_font(name):
    n = name.lower()
    return any(w in n for w in ("bold", "black", "heavy", "semibold"))


def _rich_html(seg_spans, base_color, base_bold):
    out = []
    for s in seg_spans:
        t = html.escape(s["text"])
        if not t.strip():
            out.append(t)
            continue
        col = f"{s['color']:06x}"
        if col != base_color:
            t = f'<span style="color:#{col}">{t}</span>'
        if pick_font(s.get("font", ""))[1] and not base_bold:
            t = f"<b>{t}</b>"
        if s.get("u"):
            t = f"<u>{t}</u>"
        out.append(t)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _segment_spans(page, seg):
    """Spans of a segment's lines, in order (core.extract keeps only html)."""
    spans = []
    d = page.get_text("dict")
    want = [fitz.Rect(b) for b in seg["line_bboxes"]]
    for b in d["blocks"]:
        for ln in b.get("lines", []):
            r = fitz.Rect(ln["bbox"])
            if any(abs(r.x0 - w.x0) < .5 and abs(r.y0 - w.y0) < .5 for w in want):
                if spans:
                    spans[-1] = dict(spans[-1], text=spans[-1]["text"].rstrip() + " ")
                spans.extend(ln["spans"])
    return spans


def _image_objects(doc):
    """Placements of pictures that can be edited as objects, per page.
    A picture is only an object if EVERY place it is used qualifies (so a
    shared background picture is never cut out of another page)."""
    per_page, bad, uses = {}, set(), {}
    for page in doc:
        area = page.rect.width * page.rect.height
        infos = page.get_image_info(xrefs=True)
        too_many = len(infos) > MAX_IMAGES_PER_PAGE
        for i, info in enumerate(infos):
            x = info.get("xref") or 0
            if not x:
                continue
            a, b, c, d_, e, f = info["transform"]
            r = fitz.Rect(info["bbox"])
            ok = (not too_many and abs(b) < 1e-3 and abs(c) < 1e-3 and r.width >= 10 and r.height >= 10
                  and r.width * r.height < 0.80 * area)
            if not ok:
                bad.add(x)
            uses.setdefault(x, []).append(page.number)
            per_page.setdefault(page.number, []).append(
                {"xref": x, "rect": [round(v, 2) for v in r], "flipx": a < 0, "flipy": d_ < 0, "z": i})
    return {p: [im for im in ims if im["xref"] not in bad] for p, ims in per_page.items()}, uses


def _save_png(doc, xref, path, flipx=False, flipy=False):
    core.save_image(doc, xref, path)
    if flipx or flipy:
        from PIL import Image, ImageOps
        im = Image.open(path)
        if flipx:
            im = ImageOps.mirror(im)
        if flipy:
            im = ImageOps.flip(im)
        im.save(path)


class _Probe:
    """Finds which part of a picture is really visible on the page (PDFs often
    crop pictures or give them rounded corners with a clipping path)."""
    DPI = 72

    def __init__(self, pdf_path, xrefs):
        self.doc = fitz.open(pdf_path)
        self.xrefs = xrefs
        self.clear = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 4, 4), 1)
        self.clear.clear_with(0)
        self.magenta = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 4, 4), 0)
        self.magenta.set_rect(self.magenta.irect, (255, 0, 255))
        for x in xrefs:
            try:
                self.doc[0].replace_image(x, pixmap=self.clear)
            except Exception:
                pass

    def visible(self, pno, xref, rect):
        page = self.doc[pno]
        try:
            page.replace_image(xref, pixmap=self.magenta)
            clip = rect & page.rect
            if clip.is_empty:
                return None
            pix = page.get_pixmap(dpi=self.DPI, clip=clip, annots=False, alpha=False)
        finally:
            page.replace_image(xref, pixmap=self.clear)
        from PIL import Image, ImageFilter
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        w, h = im.size
        mask = Image.new("L", (w, h))
        mdata = [255 if (p[0] > 200 and p[1] < 60 and p[2] > 200) else 0 for p in im.getdata()]
        mask.putdata(mdata)
        bbox = mask.getbbox()
        if not bbox:
            return None
        sx, sy = clip.width / w, clip.height / h
        vrect = fitz.Rect(clip.x0 + bbox[0] * sx, clip.y0 + bbox[1] * sy, clip.x0 + bbox[2] * sx, clip.y0 + bbox[3] * sy)
        m = mask.crop(bbox).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.MinFilter(7))
        mw, mh = m.size
        full = sum(1 for v in m.getdata() if v) / max(1, mw * mh)
        core_box = m.crop((int(mw * .2), int(mh * .2), int(mw * .8), int(mh * .8)))
        core_full = sum(1 for v in core_box.getdata() if v) / max(1, core_box.size[0] * core_box.size[1])
        cropped = vrect.width < rect.width - 2 or vrect.height < rect.height - 2
        shaped = full < 0.985 and core_full > 0.98 and full > 0.5
        if not cropped and not shaped:
            return None
        return vrect, (m if shaped else None)


def _crop_png(src, dst, rect, vrect, mask):
    from PIL import Image
    im = Image.open(src).convert("RGBA")
    W, H = im.size
    box = (int((vrect.x0 - rect.x0) / rect.width * W), int((vrect.y0 - rect.y0) / rect.height * H),
           int(round((vrect.x1 - rect.x0) / rect.width * W)), int(round((vrect.y1 - rect.y0) / rect.height * H)))
    im = im.crop(box)
    if mask is not None:
        m = mask.resize(im.size, Image.LANCZOS)
        a = im.split()[3]
        from PIL import ImageChops
        im.putalpha(ImageChops.multiply(a, m))
    im.save(dst)


def _invisible_rects(page):
    try:
        return [fitz.Rect(t["bbox"]) for t in page.get_texttrace() if t.get("type") == 3 or t.get("opacity", 1) == 0]
    except Exception:
        return []


def open_project(pdf_path: Path, pdir: Path, name: str) -> dict:
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "img").mkdir(exist_ok=True)
    doc = fitz.open(pdf_path)
    seg_doc = core.extract(pdf_path)
    img_objs, _ = _image_objects(doc)
    pages, originals = [], {"text": {}, "image": {}}
    saved = set()
    probe = _Probe(pdf_path, {im["xref"] for ims in img_objs.values() for im in ims})
    for pinfo in seg_doc["pages"]:
        n = pinfo["number"]
        page = doc[n]
        items = []
        segs = pinfo["segments"] if len(pinfo["segments"]) <= MAX_TEXT_PER_PAGE else []
        invisible = _invisible_rects(page)
        # pictures first (they sit under the text)
        for k, im in enumerate(img_objs.get(n, [])):
            iid = f"p{n}_i{k}"
            fn = f"img_{im['xref']}{'_fx' if im['flipx'] else ''}{'_fy' if im['flipy'] else ''}.png"
            if fn not in saved:
                _save_png(doc, im["xref"], pdir / "img" / fn, im["flipx"], im["flipy"])
                saved.add(fn)
            x0, y0, x1, y1 = im["rect"]
            clipped = False
            vis = probe.visible(n, im["xref"], fitz.Rect(im["rect"]))
            if vis is not None:   # only part of the picture is shown (cropped / rounded corners)
                vrect, mask = vis
                cfn = f"img_{im['xref']}_{n}_{k}_crop.png"
                _crop_png(pdir / "img" / fn, pdir / "img" / cfn, fitz.Rect(im["rect"]), vrect, mask)
                fn, clipped = cfn, True
                x0, y0, x1, y1 = vrect
            item = {"id": iid, "type": "image", "x": round(x0, 2), "y": round(y0, 2), "w": round(x1 - x0, 2),
                    "h": round(y1 - y0, 2), "src": f"img/{fn}", "orig": True}
            items.append(item)
            originals["image"][iid] = dict(item, xref=im["xref"], page=n, file=fn, clipped=clipped,
                                           flipx=im["flipx"], flipy=im["flipy"])
        for s in segs:
            r0 = fitz.Rect(s["line_bboxes"][0])
            if any(r0.intersect(iv).get_area() > 0.6 * r0.get_area() for iv in invisible if r0.get_area()):
                continue   # hidden OCR text layer: leave it alone
            fam, bold_from_name, factor = pick_font(s["font"])
            spans = _segment_spans(page, s)
            base_bold = bold_from_name or s["bold"]
            rich = _rich_html(spans, s["color"], base_bold) if spans else s["html"]
            size = round(s["size"] * factor, 2)
            if len(s["line_bboxes"]) > 1:
                lh = (s["line_bboxes"][1][1] - s["line_bboxes"][0][1]) / s["size"]
                lh = max(1.05, min(lh, 1.8))
            else:
                lh = 1.25
            x0, y0, x1, y1 = s["bbox"]
            w = x1 - x0
            align = s.get("align", "left")
            pw = page.rect.width
            if align == "center":
                nw = min(w * 1.12 + 10, pw - 10)
                mid = (x0 + x1) / 2
                x0 = max(2, mid - nw / 2)
                w = min(nw, pw - x0 - 2)
            elif len(s["line_bboxes"]) > 1:
                w = max(w, s["col_right"] - x0) + 2
            else:
                w = min(max(w * 1.1 + 6, w), max(s["col_right"] - x0, w) + 4, pw - x0 - 2)
            item = {"id": s["id"], "type": "text", "x": round(x0, 2), "y": round(y0 - 1, 2), "w": round(w, 2),
                    "html": rich, "font": fam, "size": size, "bold": bool(base_bold),
                    "color": "#" + s["color"], "align": align, "lh": round(lh, 2), "orig": True}
            items.append(item)
            originals["text"][s["id"]] = dict(item, line_bboxes=s["line_bboxes"],
                                              underline_rects=s.get("underline_rects", []), page=n)
        pages.append({"id": f"pg{n}", "src": n, "w": page.rect.width, "h": page.rect.height,
                      "bg": f"bg_{n}.png", "items": items})
    _render_backgrounds(doc, pdir, originals)
    proj = {"id": pdir.name, "name": name, "created": time.time(), "updated": time.time(),
            "pages": pages, "version": 1}
    core.dump(originals, pdir / "originals.json")
    core.dump(proj, pdir / "project.json")
    core.dump(proj, pdir / "opened.json")   # first state, for "reset"
    return proj


def _render_backgrounds(doc, pdir, originals):
    """Page pictures without the editable text and pictures."""
    bg = fitz.open(doc.name)   # fresh copy: same object numbers as the original
    xrefs_by_page = {}
    for im in originals["image"].values():
        xrefs_by_page.setdefault(im["page"], set()).add(im["xref"])
    segs_by_page = {}
    for t in originals["text"].values():
        segs_by_page.setdefault(t["page"], []).append(t)
    for page in bg:
        n = page.number
        segs = segs_by_page.get(n, [])
        for t in segs:
            for lb in t["line_bboxes"]:
                r = fitz.Rect(lb)
                r.y0 += r.height * 0.15
                r.y1 -= r.height * 0.15
                page.add_redact_annot(r, fill=False)
        if segs:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                  graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                                  text=fitz.PDF_REDACT_TEXT_REMOVE)
        ul = [r for t in segs for r in t.get("underline_rects", [])]
        for r in ul:
            page.add_redact_annot(fitz.Rect(r) + (-1, -1, 1, 1), fill=False)
        if ul:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                  graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                                  text=fitz.PDF_REDACT_TEXT_NONE)
        for x in xrefs_by_page.get(n, ()):
            try:
                page.delete_image(x)
            except Exception:
                pass
    for page in bg:
        page.get_pixmap(dpi=150, annots=False).save(pdir / f"bg_{page.number}.png")
        # small un-edited preview for the home screen
        if page.number == 0:
            doc[0].get_pixmap(dpi=40).save(pdir / "cover.png")


# --------------------------------------------------------------- export
def _close(a, b, tol=0.6):
    return abs(float(a) - float(b)) <= tol


def _text_changed(item, orig):
    if item is None:
        return True
    for k in ("html", "font", "color", "align", "bold"):
        if item.get(k) != orig.get(k):
            return True
    return not all(_close(item.get(k, 0), orig.get(k, 0), 0.6 if k != "lh" else 0.01)
                   for k in ("x", "y", "w", "size", "lh"))


def _image_changed(item, orig):
    if item is None:
        return True
    if item.get("src") != orig.get("src"):
        return True
    return not all(_close(item[k], orig[k]) for k in ("x", "y", "w", "h"))


def _css(families):
    rules = []
    for fam in families:
        reg, bold, _ = FONTS.get(fam, FONTS["Mali"])
        rules.append(f'@font-face {{font-family: "{fam}"; src: url({reg});}}')
        rules.append(f'@font-face {{font-family: "{fam}"; src: url({bold}); font-weight: bold;}}')
    return "\n".join(rules)


ALLOWED = re.compile(r"</?(b|strong|u|br|span|a|div|p)(\s[^>]*)?/?>", re.I)


def clean_html(h: str) -> str:
    h = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", h or "", flags=re.S | re.I)
    h = re.sub(r"<[^>]+>", lambda m: m.group(0) if ALLOWED.fullmatch(m.group(0)) else "", h)
    h = h.replace("&nbsp;", " ")
    return h


def _draw_text(page, it, arch, scale_low=0.8):
    fam = it.get("font", "Mali")
    size = float(it.get("size", 12))
    css = _css([fam]) + (
        f'\n* {{margin:0; padding:0; font-family:"{fam}"; font-size:{size:.2f}px; color:{it.get("color", "#000000")};'
        f' line-height:{float(it.get("lh", 1.25)):.2f}; font-weight:{"bold" if it.get("bold") else "normal"};}}'
        f'\nb, strong {{font-weight:bold;}}')
    x, y, w = float(it["x"]), float(it["y"]), float(it["w"])
    h = float(it.get("h") or size * 2)
    box = fitz.Rect(x, y, x + w + 2, y + h * 1.25 + size)
    body = f'<div style="text-align:{it.get("align", "left")}">{clean_html(it.get("html", ""))}</div>'
    spare, scale = page.insert_htmlbox(box, body, css=css, archive=arch, scale_low=scale_low)
    return "fit" if scale >= 0.999 else ("shrunk" if spare >= 0 else "overflow"), scale


def _insert_image(page, rect, pdir, it, originals, src_doc):
    src = it.get("src", "")
    o = originals["image"].get(it.get("id")) if it.get("orig") else None
    if o and src == o["src"] and not (o["flipx"] or o["flipy"] or o.get("clipped")):
        # moved / resized original picture: re-use the original bytes (no quality loss)
        smask = src_doc.xref_get_key(o["xref"], "SMask")
        if smask[0] != "xref":
            try:
                raw = src_doc.extract_image(o["xref"])
                if raw and raw.get("ext") in ("jpeg", "jpg", "png", "jpx"):
                    page.insert_image(rect, stream=raw["image"], keep_proportion=False)
                    return
            except Exception:
                pass
    page.insert_image(rect, filename=str(pdir / src), keep_proportion=False)


def export_pdf(pdir: Path, proj: dict, out_path: Path) -> dict:
    originals = core.load(pdir / "originals.json")
    src_path = pdir / "source.pdf"
    doc = fitz.open(src_path)
    src_doc = fitz.open(src_path)
    arch = fitz.Archive(str(FONT_DIR))
    report = {"changed_text": 0, "changed_images": 0, "problems": []}

    # what the person kept, by original id
    cur = {}
    for pg in proj["pages"]:
        for it in pg["items"]:
            if it.get("orig"):
                cur[it["id"]] = it
    deleted_pages = {pg_n for pg_n in range(len(doc))} - {pg["src"] for pg in proj["pages"] if pg.get("src") is not None}

    # pictures whose PDF object must be removed (changed somewhere, or on a deleted page: ignore)
    changed_img_ids = {iid for iid, o in originals["image"].items()
                       if o["page"] not in deleted_pages and _image_changed(cur.get(iid), o)}
    dead_xrefs = {originals["image"][i]["xref"] for i in changed_img_ids}

    # 1) work on every original page that is still used
    for n in range(len(doc)):
        if n in deleted_pages:
            continue
        page = doc[n]
        pg = next(p for p in proj["pages"] if p.get("src") == n)
        # images to draw again on this page
        redraw_imgs = [it for it in pg["items"] if it["type"] == "image" and (
            not it.get("orig") or it["id"] in changed_img_ids or
            (it["id"] in originals["image"] and originals["image"][it["id"]]["xref"] in dead_xrefs))]
        # same picture also used on this page by an item that was moved to another page? (cross-page moves
        # are not possible in the UI, so items always stay on their page)
        img_rects = [fitz.Rect(it["x"], it["y"], it["x"] + it["w"], it["y"] + it["h"]) for it in redraw_imgs]

        orig_text_here = {tid: o for tid, o in originals["text"].items() if o["page"] == n}
        redo_text = set()
        for tid, o in orig_text_here.items():
            it = cur.get(tid)
            if _text_changed(it, o):
                redo_text.add(tid)
            elif img_rects and any(fitz.Rect(lb).intersects(r) for lb in o["line_bboxes"] for r in img_rects):
                redo_text.add(tid)   # keep text above a picture that is drawn again
        # remove old text
        for tid in redo_text:
            for lb in orig_text_here[tid]["line_bboxes"]:
                r = fitz.Rect(lb)
                r.y0 += r.height * 0.15
                r.y1 -= r.height * 0.15
                page.add_redact_annot(r, fill=False)
        if redo_text:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                  graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                                  text=fitz.PDF_REDACT_TEXT_REMOVE)
            ul = [r for tid in redo_text for r in orig_text_here[tid].get("underline_rects", [])]
            for r in ul:
                page.add_redact_annot(fitz.Rect(r) + (-1, -1, 1, 1), fill=False)
            if ul:
                page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                      graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                                      text=fitz.PDF_REDACT_TEXT_NONE)
        # remove old pictures
        for x in {o["xref"] for o in originals["image"].values() if o["page"] == n and o["xref"] in dead_xrefs}:
            try:
                page.delete_image(x)
            except Exception as e:
                report["problems"].append(f"page {n + 1}: could not remove a picture ({e})")
        _draw_page_items(page, pg, redraw_imgs, redo_text, pdir, originals, src_doc, arch, report)

    # 2) new blank pages
    order = []
    for pg in proj["pages"]:
        if pg.get("src") is None:
            page = doc.new_page(width=pg["w"], height=pg["h"])
            imgs = [it for it in pg["items"] if it["type"] == "image"]
            _draw_page_items(page, pg, imgs, set(), pdir, originals, src_doc, arch, report)
            order.append(page.number)
        else:
            order.append(pg["src"])
    doc.select(order)
    doc.subset_fonts()
    doc.save(str(out_path), garbage=4, deflate=True, use_objstms=1)
    return report


def _draw_page_items(page, pg, redraw_imgs, redo_text, pdir, originals, src_doc, arch, report):
    if pg.get("bgcolor") and pg.get("src") is None:
        page.draw_rect(page.rect, color=None, fill=_rgb(pg["bgcolor"]))
    ids = {it["id"] for it in redraw_imgs}
    for it in pg["items"]:          # list order = layer order
        if it["type"] == "image" and it["id"] in ids:
            r = fitz.Rect(it["x"], it["y"], it["x"] + it["w"], it["y"] + it["h"])
            _insert_image(page, r, pdir, it, originals, src_doc)
            report["changed_images"] += 1
        elif it["type"] == "text" and (not it.get("orig") or it["id"] in redo_text):
            if not (it.get("html") or "").strip():
                continue
            status, scale = _draw_text(page, it, arch)
            report["changed_text"] += 1
            if status != "fit":
                plain = re.sub(r"<[^>]+>", "", it.get("html", ""))[:40]
                report["problems"].append(
                    f"page {page.number + 1}: text “{html.unescape(plain)}” made {int(scale * 100)}% smaller to fit")


def _rgb(hexcol):
    h = hexcol.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def new_id():
    return uuid.uuid4().hex[:10]
