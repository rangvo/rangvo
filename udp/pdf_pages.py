"""Phase 79 – page tools and standards for PDF Tools (no windows here; the screens are udp/gui/pdf_pagetools.py):

* **Crop** – margins taken off (as seen on screen, also on turned pages) or the white border found by itself; the
  page's CropBox is set, nothing is thrown away (another program can still undo it).
* **Resize** – pages put on another paper size (A4, Letter, A5, Legal, A3 or your own): the content scaled to fit
  and centred, or kept at its size on a bigger / smaller sheet. The page's own drawing commands are wrapped in one
  transformation, so text stays text; comments, links and form fields move with it.
* **Page labels** – the numbers a viewer shows (i, ii, iii for the front matter, then 1, 2, 3; A-1, A-2 …).
* **Headers & footers** – up to six pieces of text (left / centre / right, top and bottom) with {n}, {total},
  {date}, {file}, {title}, {label}; **Bates numbers** (ABC000001 …), continuing across several files; a **picture
  watermark** (a logo, see-through, once or tiled); a **background** (a colour or a picture behind the page).
* **Where the space goes** – the file's bytes by kind: pictures, fonts, page content, comments and forms, attached
  files, colour profiles, metadata, structure.
* **PDF → HTML** (exact layout, or text that reflows) and **PDF → RTF** (Word, WordPad, LibreOffice open it: fonts,
  sizes, bold / italic, colours, pictures).
* **PDF/A** – an archive copy following PDF/A-2b (or 3b with attachments): an sRGB output intent, XMP metadata that
  matches the document info, no JavaScript, no encryption, every comment printable – and pages whose fonts aren't
  in the file rebuilt as a picture with the text kept searchable. `pdfa_check` lists what stands in the way. (A
  full validation needs veraPDF, a Java program; the app checks the rules that decide most files.)
* **Accessibility check** – Acrobat's list: tagged, title, language, real text, fonts that give back their
  letters, bookmarks, form-field descriptions, tab order, link descriptions, permissions – with what can be fixed
  here (title, language, title shown in the window, tab order, field descriptions).
"""
from __future__ import annotations

import base64
import datetime as _dt
import io
import os
import re

import pymupdf as fitz

from .pdf_tools import PdfError, _html_text, _visual_box, open_pdf, parse_ranges, save

MM = 72 / 25.4
PAPERS = {"a4": ("A4", 595.276, 841.89), "letter": ("Letter", 612.0, 792.0), "legal": ("Legal", 612.0, 1008.0),
          "a5": ("A5", 419.528, 595.276), "a3": ("A3", 841.89, 1190.551), "tabloid": ("Tabloid", 792.0, 1224.0),
          # Phase 98: Indian court and office "FS" paper (the name means other sizes elsewhere – the label says)
          "foolscap": ("Foolscap FS", 612.0, 972.0),
          "a6": ("A6", 297.638, 419.528), "b5": ("B5", 498.898, 708.661), "executive": ("Executive", 522.0, 756.0)}
LABEL_STYLES = {"D": "1, 2, 3", "r": "i, ii, iii", "R": "I, II, III", "a": "a, b, c", "A": "A, B, C",
                "": "No number (the prefix only)"}
SPOTS = ("top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right")
SPOT_NAMES = {"top-left": "Top left", "top-center": "Top centre", "top-right": "Top right",
              "bottom-left": "Bottom left", "bottom-center": "Bottom centre", "bottom-right": "Bottom right"}
VARIABLES = {"{n}": "page number", "{total}": "number of pages", "{date}": "today's date",
             "{file}": "file name", "{title}": "the document's title", "{label}": "the page's label"}


def _page_list(doc, pages: str) -> list[int]:
    chosen = parse_ranges(pages, doc.page_count)
    if not chosen:
        raise PdfError("No pages chosen")
    return chosen


def _hex(color) -> tuple[float, float, float]:
    if isinstance(color, (tuple, list)):
        return tuple(float(c) for c in color[:3])
    c = str(color or "#000000").lstrip("#")
    if len(c) == 3:
        c = "".join(x * 2 for x in c)
    try:
        return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except ValueError:
        return 0.0, 0.0, 0.0


# ------------------------------------------------------------------ crop
def content_box(page: fitz.Page) -> fitz.Rect | None:
    """Where something is drawn on the page (unrotated page coordinates) – a fill covering (almost) the whole page
    (a white background) doesn't count."""
    full = fitz.Rect(0, 0, page.cropbox.width, page.cropbox.height)
    area = full.get_area() or 1.0
    box = None
    for kind, r in page.get_bboxlog():
        whole = fitz.Rect(r)
        r = whole & full
        if r.is_empty or r.get_area() == 0 and kind != "fill-text":
            continue
        if kind in ("fill-path", "fill-image", "fill-shade") and (r.get_area() >= 0.9 * area or
                                                                  whole.get_area() >= 0.9 * area):
            continue
        box = r if box is None else box | r
    return box


def crop_pages(path: str, out: str, margins_mm=(0.0, 0.0, 0.0, 0.0), auto: bool = False, pad_mm: float = 5.0,
               same: bool = True, pages: str = "", password: str = "") -> tuple[str, int]:
    """Crop the chosen pages: `margins_mm` (left, top, right, bottom as seen) – or, with `auto`, to what is on the
    page plus `pad_mm` (with `same`, one box for all the chosen pages, so they stay the same size). Returns
    (file, pages cropped)."""
    from . import page_crop
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = _page_list(doc, pages)
        boxes = {}
        if auto:
            for pno in chosen:
                b = content_box(doc[pno])
                if b is not None:
                    boxes[pno] = b
            if not boxes:
                raise PdfError("These pages are empty – nothing to crop to")
            if same:
                union = None
                for b in boxes.values():
                    union = b if union is None else union | b
                boxes = {pno: union for pno in chosen}
        n = 0
        for pno in chosen:
            page = doc[pno]
            cb = page.cropbox
            full = fitz.Rect(0, 0, cb.width, cb.height)               # unrotated, relative to the crop box
            if auto:
                b = boxes.get(pno)
                if b is None:
                    continue
                pad = pad_mm * MM
                r = (b + (-pad, -pad, pad, pad)) & full
            else:
                left, top, right, bottom = (max(0.0, float(v)) * MM for v in margins_mm)
                vis = page.rect                                        # as seen
                vr = fitz.Rect(vis.x0 + left, vis.y0 + top, vis.x1 - right, vis.y1 - bottom)
                if vr.is_empty or vr.width < 10 or vr.height < 10:
                    raise PdfError(f"The margins are bigger than page {pno + 1}")
                r = (vr * page.derotation_matrix).normalize() & full
            if r.is_empty or r.width < 10 or r.height < 10:
                continue
            page.set_cropbox(r + (cb.x0, cb.y0, cb.x0, cb.y0))
            page_crop.carry(doc, pno, 1.0, -r.x0, -r.y0)       # (30 Dec: editable tables and read lines go along)
            n += 1
        save(doc, out)
        return out, n
    finally:
        doc.close()


def uncrop_pages(path: str, out: str, pages: str = "", password: str = "") -> tuple[str, int]:
    """Undo any crop: the pages show their whole sheet again."""
    from . import page_crop
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = _page_list(doc, pages)
        for pno in chosen:
            page_crop.show_whole(doc, pno)
        save(doc, out)
        return out, len(chosen)
    finally:
        doc.close()


# ------------------------------------------------------------------ resize
def _nums(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?", text)]


def _pdf_box(doc, page) -> tuple[float, float, float, float]:
    """The visible part of the page in the PDF's own coordinates (y up)."""
    mb, cb = page.mediabox, page.cropbox
    return cb.x0, mb.y1 - cb.y1, cb.x1, mb.y1 - cb.y0


def resize_pages(path: str, out: str, paper: str = "a4", width_mm: float = 0.0, height_mm: float = 0.0,
                 mode: str = "fit", margin_mm: float = 0.0, orient: str = "auto", pages: str = "",
                 password: str = "") -> tuple[str, int]:
    """Put the chosen pages on another paper size. mode "fit": scaled to fit inside `margin_mm` and centred;
    "keep": the same size, centred on the new sheet (cut off when the sheet is smaller). orient: auto (as the page
    is), portrait, landscape. Returns (file, pages)."""
    if paper == "custom":
        W, H = max(20.0, width_mm) * MM, max(20.0, height_mm) * MM
    else:
        if paper not in PAPERS:
            raise PdfError(f"Unknown paper size {paper}")
        _n, W, H = PAPERS[paper]
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = _page_list(doc, pages)
        for pno in chosen:
            page = doc[pno]
            x0, y0, x1, y1 = _pdf_box(doc, page)
            w, h = x1 - x0, y1 - y0
            tw, th = W, H
            vis_land = (w > h) if page.rotation % 180 == 0 else (h > w)      # (as seen)
            want_land = vis_land if orient == "auto" else orient == "landscape"
            # the sheet in the page's own (unrotated) frame
            if (want_land if page.rotation % 180 == 0 else not want_land) != (tw > th):
                tw, th = th, tw
            m = max(0.0, margin_mm) * MM
            if mode == "fit":
                s = min((tw - 2 * m) / w, (th - 2 * m) / h)
                if s <= 0:
                    raise PdfError("The margin is bigger than the paper")
            else:
                s = 1.0
            tx = (tw - w * s) / 2 - x0 * s
            ty = (th - h * s) / 2 - y0 * s
            _transform_page(doc, page, s, tx, ty, tw, th)
        save(doc, out)
        return out, len(chosen)
    finally:
        doc.close()


def _transform_page(doc, page, s: float, tx: float, ty: float, tw: float, th: float, records: bool = True) -> None:
    """records: the editable tables and read scan lines on the page move along (30 Dec 2026; page_crop does it itself)."""
    x0, _y0, _x1, y1 = _pdf_box(doc, page)
    page.wrap_contents()
    conts = page.get_contents()
    pre = doc.get_new_xref()
    doc.update_object(pre, "<<>>")
    doc.update_stream(pre, f"q {s:.6f} 0 0 {s:.6f} {tx:.4f} {ty:.4f} cm\n".encode())
    post = doc.get_new_xref()
    doc.update_object(post, "<<>>")
    doc.update_stream(post, b"\nQ\n")
    doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in [pre, *conts, post]) + "]")
    for key in ("CropBox", "TrimBox", "BleedBox", "ArtBox"):
        doc.xref_set_key(page.xref, key, "null")
    doc.xref_set_key(page.xref, "MediaBox", f"[0 0 {tw:.4f} {th:.4f}]")

    def mapped(vals: list[float]) -> str:
        outv = []
        for i, v in enumerate(vals):
            outv.append(v * s + (tx if i % 2 == 0 else ty))
        return "[" + " ".join(f"{v:.4f}" for v in outv) + "]"
    for axref, _t, _id in page.annot_xrefs():                 # comments, links and form fields move with it
        for key in ("Rect", "QuadPoints", "L", "Vertices"):
            kind, val = doc.xref_get_key(axref, key)
            if kind == "array":
                nums = _nums(val)
                if nums:
                    doc.xref_set_key(axref, key, mapped(nums))
        kind, val = doc.xref_get_key(axref, "InkList")
        if kind == "array":
            parts = re.findall(r"\[([^\[\]]*)\]", val)
            if parts:
                doc.xref_set_key(axref, "InkList", "[" + " ".join(mapped(_nums(p)) for p in parts) + "]")
    if records:
        from .page_crop import carry
        carry(doc, page.number, s, x0 * s + tx, th - (y1 * s + ty), fitz.Matrix(s, 0, 0, s, tx, ty))


# ------------------------------------------------------------------ page labels
def page_labels(path: str, password: str = "") -> list[dict]:
    doc = open_pdf(path, password)
    try:
        return [dict(r) for r in doc.get_page_labels()]
    finally:
        doc.close()


def label_preview(rules: list[dict], count: int, limit: int = 0) -> list[str]:
    """The labels the rules give to pages 1 … count (as a viewer shows them)."""
    d = fitz.open()
    for _ in range(max(1, count)):
        d.new_page(width=10, height=10)
    try:
        d.set_page_labels(_clean_rules(rules, count))
        n = count if not limit else min(limit, count)
        return [d[i].get_label() or str(i + 1) for i in range(n)]
    finally:
        d.close()


def _clean_rules(rules: list[dict], count: int) -> list[dict]:
    out, seen = [], set()
    for r in rules:
        sp = int(r.get("startpage", 0))
        if not 0 <= sp < count or sp in seen:
            continue
        style = r.get("style", "D")
        if style not in LABEL_STYLES:
            style = "D"
        seen.add(sp)
        out.append({"startpage": sp, "prefix": str(r.get("prefix", "")), "style": style,
                    "firstpagenum": max(1, int(r.get("firstpagenum", 1)))})
    out.sort(key=lambda r: r["startpage"])
    if out and out[0]["startpage"] != 0:
        out.insert(0, {"startpage": 0, "prefix": "", "style": "D", "firstpagenum": 1})
    return out


def set_page_labels(path: str, out: str, rules: list[dict], password: str = "") -> tuple[str, int]:
    """rules: [{startpage (0-based), style (D r R a A or ""), prefix, firstpagenum}] – [] removes the labels."""
    doc = open_pdf(path, password, need="modify")
    try:
        clean = _clean_rules(rules, doc.page_count)
        doc.set_page_labels(clean)
        save(doc, out)
        return out, len(clean)
    finally:
        doc.close()


# ------------------------------------------------------------------ headers, footers, Bates
def _fill(text: str, n: int, total: int, file: str, title: str, label: str) -> str:
    today = _dt.date.today().strftime("%d %b %Y")
    return (text.replace("{n}", str(n)).replace("{total}", str(total)).replace("{date}", today)
            .replace("{file}", file).replace("{title}", title).replace("{label}", label))


def _stamp_text(page, spot: str, text: str, size: float, color: str, margin: float):
    vis = page.rect
    h = size * 2.2
    top = spot.startswith("top")
    y0 = margin - h / 2 if top else vis.height - margin - h / 2
    y0 = max(0.0, min(vis.height - h, y0))
    box = fitz.Rect(margin, y0, vis.width - margin, y0 + h)
    align = "center" if spot.endswith("center") else ("right" if spot.endswith("right") else "left")
    rect, rot = _visual_box(page, box)
    page.insert_htmlbox(rect, _html_text(text, size, color, align), rotate=rot)


def headers_footers(path: str, out: str, texts: dict, size: float = 9.0, color: str = "#000000",
                    margin_mm: float = 10.0, start: int = 1, skip_first: bool = False, pages: str = "",
                    password: str = "") -> tuple[str, int]:
    """texts: {spot: text} for the six SPOTS; {n} counts from `start` over the chosen pages. Returns (file,
    pages)."""
    texts = {k: v for k, v in (texts or {}).items() if k in SPOTS and str(v).strip()}
    if not texts:
        raise PdfError("Type a header or a footer first")
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = _page_list(doc, pages)
        if skip_first and chosen and chosen[0] == 0:
            chosen = chosen[1:]
        total = len(chosen) + start - 1
        file = os.path.splitext(os.path.basename(path))[0]
        title = (doc.metadata or {}).get("title") or file
        for i, pno in enumerate(chosen):
            page = doc[pno]
            label = page.get_label() or str(pno + 1)
            for spot, text in texts.items():
                _stamp_text(page, spot, _fill(text, start + i, total, file, title, label), size, color,
                            max(4.0, margin_mm * MM))
        save(doc, out)
        return out, len(chosen)
    finally:
        doc.close()


def bates_text(prefix: str, number: int, digits: int, suffix: str) -> str:
    return f"{prefix}{str(number).zfill(max(1, int(digits)))}{suffix}"


def bates(path: str, out: str, prefix: str = "", start: int = 1, digits: int = 6, suffix: str = "",
          spot: str = "bottom-right", size: float = 9.0, color: str = "#000000", margin_mm: float = 8.0,
          password: str = "") -> tuple[str, int, int]:
    """Bates numbers on every page (prefix + zero-padded number + suffix). Returns (file, first, last)."""
    if spot not in SPOTS:
        spot = "bottom-right"
    doc = open_pdf(path, password, need="modify")
    try:
        for i, page in enumerate(doc):
            _stamp_text(page, spot, bates_text(prefix, start + i, digits, suffix), size, color,
                        max(4.0, margin_mm * MM))
        last = start + doc.page_count - 1
        save(doc, out)
        return out, start, last
    finally:
        doc.close()


def bates_files(paths: list[str], out_dir: str = "", prefix: str = "", start: int = 1, digits: int = 6,
                suffix: str = "", spot: str = "bottom-right", size: float = 9.0, color: str = "#000000",
                margin_mm: float = 8.0, password: str = "", progress=None) -> list[tuple[str, int, int]]:
    """One numbering across several files, in this order: each file gets the numbers after the last one's.
    Results are "<name>_Bates.pdf" next to each file (or in `out_dir`)."""
    from .pdf_tools import out_path
    res, n = [], start
    for k, p in enumerate(paths):
        o = out_path(p, "_Bates", ".pdf", out_dir)
        o, a, b = bates(p, o, prefix, n, digits, suffix, spot, size, color, margin_mm, password)
        res.append((o, a, b))
        n = b + 1
        if progress:
            progress((k + 1) / len(paths))
    return res


# ------------------------------------------------------------------ picture watermark, background
def _see_through_png(image: str, opacity: float) -> tuple[bytes, int, int]:
    from PIL import Image
    try:
        im = Image.open(image)
        im.load()
    except Exception as e:  # noqa: BLE001
        raise PdfError(f"Can't read the picture: {e}") from None
    im = im.convert("RGBA")
    if opacity < 0.999:
        a = im.getchannel("A").point(lambda v: int(v * max(0.0, min(1.0, opacity))))
        im.putalpha(a)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue(), im.width, im.height


def _put_image(page, vis_rect: fitz.Rect, png: bytes, behind: bool):
    rect, rot = _visual_box(page, vis_rect)
    page.insert_image(rect, stream=png, overlay=not behind, keep_proportion=False, rotate=rot)


def image_watermark(path: str, out: str, image: str, opacity: float = 0.3, width_pct: float = 40.0,
                    layout: str = "center", behind: bool = False, pages: str = "",
                    password: str = "") -> tuple[str, int]:
    """A picture (a logo) on the pages: `width_pct` of the page's width, centred – or tiled ("tile") – see-through,
    on top of the page or behind it. Returns (file, pages)."""
    png, iw, ih = _see_through_png(image, opacity)
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = _page_list(doc, pages)
        for pno in chosen:
            page = doc[pno]
            vis = page.rect
            w = vis.width * max(5.0, min(100.0, width_pct)) / 100
            h = w * ih / max(1, iw)
            if h > vis.height:
                w, h = w * vis.height / h, vis.height
            if layout == "tile":
                gap = w * 0.5
                y = gap / 2
                while y < vis.height:
                    x = gap / 2
                    while x < vis.width:
                        _put_image(page, fitz.Rect(x, y, x + w, y + h), png, behind)
                        x += w + gap
                    y += h + gap
            else:
                cx, cy = vis.width / 2, vis.height / 2
                _put_image(page, fitz.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), png, behind)
        save(doc, out)
        return out, len(chosen)
    finally:
        doc.close()


def background(path: str, out: str, color: str = "", image: str = "", opacity: float = 1.0, pages: str = "",
               password: str = "") -> tuple[str, int]:
    """A colour or a picture behind the content of the chosen pages (the picture stretched to the page)."""
    if not color and not image:
        raise PdfError("Choose a colour or a picture for the background")
    png = _see_through_png(image, opacity)[0] if image else None
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = _page_list(doc, pages)
        for pno in chosen:
            page = doc[pno]
            full = fitz.Rect(0, 0, page.cropbox.width, page.cropbox.height)
            if png is not None:
                _put_image(page, page.rect, png, True)
            else:
                page.draw_rect(full, color=None, fill=_hex(color), fill_opacity=max(0.0, min(1.0, opacity)),
                               overlay=False, width=0)
        save(doc, out)
        return out, len(chosen)
    finally:
        doc.close()


# ------------------------------------------------------------------ where the space goes
SPACE_KINDS = {"images": "Pictures", "fonts": "Fonts", "content": "Page content (text and drawings)",
               "forms": "Reused drawings (form XObjects)", "annots": "Comments, links and form fields",
               "files": "Attached files", "icc": "Colour profiles", "metadata": "Metadata (XMP)",
               "thumbs": "Page thumbnails", "other": "Other data", "structure": "Structure (objects, index)"}


def space_report(path: str, password: str = "") -> dict:
    """{"total": bytes, "rows": [(kind, label, bytes, count)] biggest first} – stream sizes as stored in the file
    (compressed); "structure" is everything else (dictionaries, the cross-reference table)."""
    total = os.path.getsize(path)
    doc = open_pdf(path, password)
    try:
        kind_of: dict[int, str] = {}
        for page in doc:
            for x in page.get_contents():
                kind_of[x] = "content"
            for axref, _t, _i in page.annot_xrefs():
                kind_of.setdefault(axref, "annots")
                for k, v in _ap_xrefs(doc, axref):
                    kind_of.setdefault(v, "annots")
            th = doc.xref_get_key(page.xref, "Thumb")
            if th[0] == "xref":
                kind_of[int(th[1].split()[0])] = "thumbs"
        sizes: dict[str, list[int]] = {}
        for xref in range(1, doc.xref_length()):
            try:
                if not doc.xref_is_stream(xref):
                    continue
                raw = doc.xref_stream_raw(xref) or b""
            except Exception:  # noqa: BLE001
                continue
            t = doc.xref_get_key(xref, "Type")[1]
            st = doc.xref_get_key(xref, "Subtype")[1]
            if t == "/ObjStm" or t == "/XRef":
                continue                                   # (the structure – counted as the rest)
            k = kind_of.get(xref)
            if k is None:
                if st == "/Image":
                    k = "images"
                elif t == "/EmbeddedFile":
                    k = "files"
                elif t == "/Metadata":
                    k = "metadata"
                elif st == "/Form":
                    k = "forms"
                elif doc.xref_get_key(xref, "Length1")[0] != "null" or st in ("/Type1C", "/CIDFontType0C",
                                                                                "/OpenType"):
                    k = "fonts"
                elif doc.xref_get_key(xref, "N")[0] == "int" and doc.xref_get_key(xref, "Alternate")[0] != "null":
                    k = "icc"
                else:
                    k = _font_file(doc, xref) or "other"
            sizes.setdefault(k, [0, 0])
            sizes[k][0] += len(raw)
            sizes[k][1] += 1
        counted = sum(v[0] for v in sizes.values())
        sizes["structure"] = [max(0, total - counted), 0]
        rows = [(k, SPACE_KINDS[k], v[0], v[1]) for k, v in sizes.items() if v[0] > 0]
        rows.sort(key=lambda r: -r[2])
        return {"total": total, "rows": rows, "pages": doc.page_count}
    finally:
        doc.close()


_FONTFILES: dict[int, set] = {}


def _font_file(doc, xref: int) -> str | None:
    key = id(doc)
    if key not in _FONTFILES:
        found = set()
        for x in range(1, doc.xref_length()):
            try:
                if doc.xref_get_key(x, "Type")[1] == "/FontDescriptor":
                    for ff in ("FontFile", "FontFile2", "FontFile3"):
                        kind, val = doc.xref_get_key(x, ff)
                        if kind == "xref":
                            found.add(int(val.split()[0]))
            except Exception:  # noqa: BLE001
                continue
        _FONTFILES.clear()
        _FONTFILES[key] = found
    return "fonts" if xref in _FONTFILES[key] else None


def _ap_xrefs(doc, axref: int):
    kind, val = doc.xref_get_key(axref, "AP")
    if kind == "dict":
        for m in re.finditer(r"/(\w+)\s+(\d+)\s+0\s+R", val):
            yield m.group(1), int(m.group(2))
    elif kind == "xref":
        x = int(val.split()[0])
        for m in re.finditer(r"/(\w+)\s+(\d+)\s+0\s+R", doc.xref_object(x)):
            yield m.group(1), int(m.group(2))


# ------------------------------------------------------------------ PDF → HTML, RTF
_HTML_HEAD = ("<!DOCTYPE html>\n<html><head><meta charset='utf-8'><title>{title}</title>\n<style>\n"
              "body{{background:#e9e9ee;margin:0;padding:24px 0;font-family:sans-serif}}\n"
              ".page{{background:#fff;margin:0 auto 24px;box-shadow:0 1px 4px rgba(0,0,0,.2);position:relative;"
              "overflow:hidden}}\n.flow{{background:#fff;max-width:820px;margin:0 auto 24px;padding:32px 48px;"
              "box-shadow:0 1px 4px rgba(0,0,0,.2)}}\n.flow img{{max-width:100%;height:auto}}\n"
              "</style></head><body>\n")


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def pdf_to_html(path: str, out: str, layout: str = "exact", pages: str = "", password: str = "") -> str:
    """layout "exact": every page as it looks (text placed where it is, pictures inside the file);
    "flow": the text as paragraphs and headings that reflow (for reading on a phone, or copying into a site)."""
    doc = open_pdf(path, password, need="copy")
    try:
        chosen = _page_list(doc, pages)
        title = (doc.metadata or {}).get("title") or os.path.splitext(os.path.basename(path))[0]
        parts = [_HTML_HEAD.format(title=_esc(title))]
        for pno in chosen:
            page = doc[pno]
            if layout == "flow":
                body = page.get_text("xhtml")
                parts.append(f"<div class='flow' id='p{pno + 1}'>{body}</div>\n")
            else:
                body = page.get_text("html")
                body = re.sub(r"^<div id=\"page0\" style=\"", "<div class='page' style=\"", body.strip(), count=1)
                parts.append(f"<!-- page {pno + 1} -->\n{body}\n")
        parts.append("</body></html>\n")
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(parts))
        return out
    finally:
        doc.close()


def _rtf_text(s: str) -> str:
    outp = []
    for ch in s:
        o = ord(ch)
        if ch in "\\{}":
            outp.append("\\" + ch)
        elif ch == "\t":
            outp.append("\\tab ")
        elif o < 128:
            outp.append(ch)
        elif o <= 0xFFFF:
            outp.append(f"\\u{o if o < 32768 else o - 65536}?")
        else:                                              # (outside the BMP: a surrogate pair)
            o -= 0x10000
            for u in (0xD800 + (o >> 10), 0xDC00 + (o & 0x3FF)):
                outp.append(f"\\u{u - 65536}?")
    return "".join(outp)


def _rtf_font(name: str) -> str:
    n = re.sub(r"^[A-Z]{6}\+", "", name or "")             # (a subset prefix)
    n = re.split(r"[-,]", n)[0] or "Calibri"
    n = re.sub(r"(MT|PS)$", "", n)
    n = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", n)              # TimesNewRoman → Times New Roman
    return n.strip() or "Calibri"


def pdf_to_rtf(path: str, out: str, pages: str = "", pictures: bool = True, password: str = "") -> str:
    """Text with its fonts, sizes, bold / italic, colours, one paragraph per block, a page break between pages,
    and the pictures – as Rich Text (.rtf)."""
    doc = open_pdf(path, password, need="copy")
    try:
        chosen = _page_list(doc, pages)
        fonts: dict[str, int] = {}
        colors: dict[int, int] = {}
        body: list[str] = []
        for k, pno in enumerate(chosen):
            page = doc[pno]
            d = page.get_text("dict", flags=fitz.TEXT_PRESERVE_IMAGES | fitz.TEXT_PRESERVE_WHITESPACE)
            for b in d.get("blocks", []):
                if b.get("type") == 1:
                    if pictures and b.get("image"):
                        body.append(_rtf_picture(b))
                    continue
                para = []
                for ln in b.get("lines", []):
                    for sp in ln.get("spans", []):
                        t = sp.get("text", "")
                        if not t:
                            continue
                        fi = fonts.setdefault(_rtf_font(sp.get("font", "")), len(fonts))
                        ci = colors.setdefault(int(sp.get("color", 0)), len(colors) + 1)
                        fl = int(sp.get("flags", 0))
                        bold = bool(fl & 16) or "bold" in sp.get("font", "").lower()
                        ital = bool(fl & 2) or "italic" in sp.get("font", "").lower()
                        size = max(2, int(round(float(sp.get("size", 11)) * 2)))
                        para.append("{" + f"\\f{fi}\\fs{size}\\cf{ci}" + ("\\b" if bold else "") +
                                    ("\\i" if ital else "") + " " + _rtf_text(t) + "}")
                    para.append(" ")
                if para:
                    body.append("{\\pard\\sa120 " + "".join(para).rstrip() + "\\par}\n")
            if k < len(chosen) - 1:
                body.append("\\page\n")
        ftbl = "".join("{" + f"\\f{i}\\fnil\\fcharset0 {name};" + "}" for name, i in
                       sorted(fonts.items(), key=lambda x: x[1])) or "{\\f0\\fnil Calibri;}"
        ctbl = ";" + "".join(f"\\red{(c >> 16) & 255}\\green{(c >> 8) & 255}\\blue{c & 255};"
                             for c, _i in sorted(colors.items(), key=lambda x: x[1]))
        rtf = ("{\\rtf1\\ansi\\ansicpg1252\\deff0\\uc1{\\fonttbl" + ftbl + "}{\\colortbl" + ctbl + "}\n"
               "\\viewkind4\\paperw11906\\paperh16838\n" + "".join(body) + "}\n")
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
        with open(out, "w", encoding="ascii", newline="\n") as f:
            f.write(rtf)
        return out
    finally:
        doc.close()


def _rtf_picture(block: dict) -> str:
    try:
        pix = fitz.Pixmap(block["image"])
        if pix.alpha or pix.n - pix.alpha not in (1, 3):
            pix = fitz.Pixmap(fitz.csRGB, pix)
        png = pix.tobytes("png")
    except Exception:  # noqa: BLE001
        return ""
    r = fitz.Rect(block["bbox"])
    tw, th = int(r.width * 20), int(r.height * 20)            # (twips)
    return ("{\\pard\\qc{\\pict\\pngblip" + f"\\picw{pix.width}\\pich{pix.height}\\picwgoal{tw}\\pichgoal{th} "
            + png.hex() + "}\\par}\n")


# ------------------------------------------------------------------ PDF/A
PDFA_PARTS = {"2b": "PDF/A-2b (most used for archives)", "3b": "PDF/A-3b (keeps attached files)"}


def _icc_srgb() -> bytes:
    from PIL import ImageCms
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _xmp_date(d: _dt.datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def _pdf_date(d: _dt.datetime) -> str:
    return d.strftime("D:%Y%m%d%H%M%S") + "Z"


def _xmp(meta: dict, part: int, now: _dt.datetime) -> str:
    def e(s):
        return _esc(str(s or "")).replace('"', "&quot;")
    title, author, subject = meta.get("title", ""), meta.get("author", ""), meta.get("subject", "")
    keywords, producer, creator = meta.get("keywords", ""), meta.get("producer", ""), meta.get("creator", "")
    return f"""<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/" xmlns:dc="http://purl.org/dc/elements/1.1/"
 xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
<pdfaid:part>{part}</pdfaid:part><pdfaid:conformance>B</pdfaid:conformance>
<dc:format>application/pdf</dc:format>
<dc:title><rdf:Alt><rdf:li xml:lang="x-default">{e(title)}</rdf:li></rdf:Alt></dc:title>
{f'<dc:creator><rdf:Seq><rdf:li>{e(author)}</rdf:li></rdf:Seq></dc:creator>' if author else ''}
{f'<dc:description><rdf:Alt><rdf:li xml:lang="x-default">{e(subject)}</rdf:li></rdf:Alt></dc:description>' if subject else ''}
{f'<pdf:Keywords>{e(keywords)}</pdf:Keywords>' if keywords else ''}
<pdf:Producer>{e(producer)}</pdf:Producer>
<xmp:CreatorTool>{e(creator)}</xmp:CreatorTool>
<xmp:CreateDate>{_xmp_date(now)}</xmp:CreateDate><xmp:ModifyDate>{_xmp_date(now)}</xmp:ModifyDate>
<xmp:MetadataDate>{_xmp_date(now)}</xmp:MetadataDate>
</rdf:Description>
</rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""


def unembedded_fonts(page) -> list[str]:
    out = []
    for f in page.get_fonts(full=True):
        xref, ext, ftype, basefont = f[0], f[1], f[2], f[3]
        if ftype == "Type3":
            continue
        if ext in ("n/a", "", None):
            out.append(re.sub(r"^[A-Z]{6}\+", "", basefont or "?"))
    return sorted(set(out))


def pdfa_check(path: str, password: str = "") -> list[tuple[str, str]]:
    """What stands between this file and PDF/A-2b: [(level 'ok' | 'fail' | 'note', text)]."""
    try:
        doc = open_pdf(path, password)
    except PdfError:
        raise
    try:
        out: list[tuple[str, str]] = []
        meta = doc.metadata or {}
        xmp = doc.get_xml_metadata() or ""
        m = re.search(r"pdfaid:part>(\d)<|pdfaid:part=\"(\d)\"", xmp)
        out.append(("ok", f"Says it is PDF/A-{(m.group(1) or m.group(2))}") if m else
                   ("fail", "Doesn't say it is PDF/A (no PDF/A identification in its metadata)"))
        out.append(("fail", "It is encrypted – PDF/A files can't be") if meta.get("encryption") else
                   ("ok", "Not encrypted"))
        cat = doc.pdf_catalog()
        oi = doc.xref_get_key(cat, "OutputIntents")
        out.append(("ok", "Has a colour output intent") if oi[0] != "null" else
                   ("fail", "No colour output intent (an ICC profile that says what the colours mean)"))
        js = _has_javascript(doc)
        out.append(("fail", "Has JavaScript") if js else ("ok", "No JavaScript"))
        bad = {}
        for page in doc:
            for name in unembedded_fonts(page):
                bad.setdefault(name, []).append(page.number + 1)
        if bad:
            first = ", ".join(f"{k} (page {v[0]}{'…' if len(v) > 1 else ''})" for k, v in list(bad.items())[:5])
            out.append(("fail", f"Fonts not in the file: {first}"))
        else:
            out.append(("ok", "Every font is in the file"))
        hidden = 0
        for page in doc:
            for a in page.annots() or []:
                if not (a.flags & fitz.PDF_ANNOT_IS_PRINT) or (a.flags & fitz.PDF_ANNOT_IS_HIDDEN):
                    hidden += 1
        out.append(("fail", f"{hidden} comment(s) not set to print") if hidden else
                   ("ok", "Comments (if any) print as shown"))
        if doc.embfile_count():
            out.append(("note", f"{doc.embfile_count()} attached file(s) – allowed in PDF/A-3, not in PDF/A-2"))
        out.append(("note", "Checked by the app's own rules – a full validation needs veraPDF (a free Java program)"))
        return out
    finally:
        doc.close()


def _has_javascript(doc) -> bool:
    cat = doc.pdf_catalog()
    names = doc.xref_get_key(cat, "Names")
    if names[0] != "null" and "JavaScript" in (doc.xref_object(int(names[1].split()[0])) if names[0] == "xref"
                                                else names[1]):
        return True
    oa = doc.xref_get_key(cat, "OpenAction")
    if "JavaScript" in oa[1]:
        return True
    for x in range(1, doc.xref_length()):
        try:
            if doc.xref_get_key(x, "S")[1] == "/JavaScript":
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _remove_javascript(doc) -> None:
    """Every JavaScript action out: the document's open action and named scripts, additional actions (/AA) of the
    document, pages, comments and fields, and link / button actions that run a script."""
    doc.scrub(attached_files=False, clean_pages=False, embedded_files=False, hidden_text=False, javascript=True,
              metadata=False, redactions=False, redact_images=0, remove_links=False, reset_fields=False,
              reset_responses=False, thumbnails=False, xml_metadata=False)
    cat = doc.pdf_catalog()
    if "JavaScript" in doc.xref_get_key(cat, "OpenAction")[1] or _js_ref(doc, doc.xref_get_key(cat, "OpenAction")):
        doc.xref_set_key(cat, "OpenAction", "null")
    names = doc.xref_get_key(cat, "Names")
    if names[0] == "xref":
        doc.xref_set_key(int(names[1].split()[0]), "JavaScript", "null")
    elif names[0] == "dict" and "JavaScript" in names[1]:
        doc.xref_set_key(cat, "Names/JavaScript", "null")
    doc.xref_set_key(cat, "AA", "null")
    for x in range(1, doc.xref_length()):
        try:
            if doc.xref_get_key(x, "AA")[0] != "null":
                doc.xref_set_key(x, "AA", "null")
            a = doc.xref_get_key(x, "A")
            if "JavaScript" in a[1] or _js_ref(doc, a):
                doc.xref_set_key(x, "A", "null")
            if doc.xref_get_key(x, "S")[1] == "/JavaScript":
                doc.xref_set_key(x, "S", "null")
                doc.xref_set_key(x, "JS", "null")
        except Exception:  # noqa: BLE001
            continue


def _js_ref(doc, got) -> bool:
    if got[0] != "xref":
        return False
    try:
        return doc.xref_get_key(int(got[1].split()[0]), "S")[1] == "/JavaScript"
    except Exception:  # noqa: BLE001
        return False


def _text_font() -> str:
    from .tools import resource_path
    return str(resource_path("assets/fonts/Inter-Regular.ttf"))


def _rebuild_page(doc, pno: int, dpi: int = 200) -> None:
    """Replace a page by a picture of it with its text kept, invisible, in an embedded font (searchable)."""
    page = doc[pno]
    rot = page.rotation
    page.set_rotation(0)
    words = page.get_text("words")
    pix = page.get_pixmap(dpi=dpi, annots=True)
    w, h = page.rect.width, page.rect.height
    new = doc.new_page(pno, width=w, height=h)               # (before the old one)
    new.insert_image(new.rect, stream=pix.tobytes("jpeg", jpg_quality=88))
    font = fitz.Font(fontfile=_text_font())
    tw = fitz.TextWriter(new.rect)
    for x0, y0, x1, y1, word, *_r in words:
        size = max(1.0, (y1 - y0) * 0.85)
        adv = font.text_length(word, fontsize=size) or 1.0
        try:
            tw.append(fitz.Point(x0, y1 - (y1 - y0) * 0.2), word, font=font, fontsize=size * min(4.0, (x1 - x0) / adv))
        except Exception:  # noqa: BLE001  (a letter the font hasn't – that word stays out of the text layer)
            continue
    tw.write_text(new, render_mode=3)
    new.set_rotation(rot)
    doc.delete_page(pno + 1)


def make_pdfa(path: str, out: str, part: str = "2b", rebuild: bool = True, password: str = "") -> tuple[str, list]:
    """An archive copy following PDF/A-2b (or 3b). Returns (file, [notes on what was changed])."""
    if part not in PDFA_PARTS:
        part = "2b"
    doc = open_pdf(path, password, need="modify")
    notes: list[str] = []
    try:
        doc._udp_protection = None                            # (PDF/A can't be encrypted)
        if _has_javascript(doc):
            _remove_javascript(doc)
            notes.append("JavaScript removed")
        if part == "2b" and doc.embfile_count():
            for name in doc.embfile_names():
                doc.embfile_del(name)
            notes.append("Attached files removed (PDF/A-2 doesn't allow them – choose PDF/A-3b to keep them)")
        rebuilt = []
        for pno in range(doc.page_count):
            if unembedded_fonts(doc[pno]):
                if not rebuild:
                    raise PdfError(f"Page {pno + 1} uses fonts that aren't in the file – tick “Rebuild such pages”")
                _rebuild_page(doc, pno)
                rebuilt.append(pno + 1)
        if rebuilt:
            notes.append(f"{len(rebuilt)} page(s) whose fonts weren't in the file rebuilt as a picture with "
                         f"searchable text: {', '.join(map(str, rebuilt[:10]))}{'…' if len(rebuilt) > 10 else ''}")
        n_fixed = 0
        for page in doc:
            for a in page.annots() or []:
                fl = (a.flags | fitz.PDF_ANNOT_IS_PRINT) & ~fitz.PDF_ANNOT_IS_HIDDEN & ~fitz.PDF_ANNOT_IS_INVISIBLE
                if fl != a.flags:
                    a.set_flags(fl)
                    a.update()
                    n_fixed += 1
        if n_fixed:
            notes.append(f"{n_fixed} comment(s) set to print")
        # the output intent: sRGB
        icc = doc.get_new_xref()
        doc.update_object(icc, "<< /N 3 /Alternate /DeviceRGB >>")
        doc.update_stream(icc, _icc_srgb())
        cat = doc.pdf_catalog()
        doc.xref_set_key(cat, "OutputIntents",
                         f"[<< /Type /OutputIntent /S /GTS_PDFA1 /OutputConditionIdentifier (sRGB IEC61966-2.1) "
                         f"/Info (sRGB IEC61966-2.1) /DestOutputProfile {icc} 0 R >>]")
        # the metadata, the same in the document info and XMP
        now = _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)
        meta = dict(doc.metadata or {})
        title = meta.get("title") or os.path.splitext(os.path.basename(path))[0]
        from . import APP_NAME
        info = {"title": title, "author": meta.get("author", ""), "subject": meta.get("subject", ""),
                "keywords": meta.get("keywords", ""), "creator": meta.get("creator", "") or APP_NAME,
                "producer": f"{APP_NAME} (PyMuPDF)", "creationDate": _pdf_date(now), "modDate": _pdf_date(now)}
        doc.set_metadata(info)
        doc.set_xml_metadata(_xmp(info, int(part[0]), now))
        doc.xref_set_key(cat, "MarkInfo", doc.xref_get_key(cat, "MarkInfo")[1] if
                         doc.xref_get_key(cat, "MarkInfo")[0] != "null" else "<< /Marked false >>")
        save(doc, out, encryption=fitz.PDF_ENCRYPT_NONE, no_new_id=False)
        return out, notes
    finally:
        doc.close()


# ------------------------------------------------------------------ accessibility
A11Y_LANGS = {"en-US": "English (US)", "en-GB": "English (UK)", "en-IN": "English (India)", "hi-IN": "Hindi",
              "bn-IN": "Bengali", "ta-IN": "Tamil", "te-IN": "Telugu", "mr-IN": "Marathi", "gu-IN": "Gujarati",
              "kn-IN": "Kannada", "ml-IN": "Malayalam", "pa-IN": "Punjabi", "ur-IN": "Urdu", "fr-FR": "French",
              "de-DE": "German", "es-ES": "Spanish"}


def a11y_check(path: str, password: str = "") -> list[dict]:
    """Acrobat's accessibility checklist, as far as it can be checked: [{key, status ok | fail | manual, text,
    fix (can the app fix it)}]."""
    doc = open_pdf(path, password)
    try:
        cat = doc.pdf_catalog()
        res = []

        def add(key, status, text, fix=False):
            res.append({"key": key, "status": status, "text": text, "fix": fix})
        mark = doc.xref_get_key(cat, "MarkInfo")
        marked = mark[0] != "null" and "/Marked true" in (doc.xref_object(int(mark[1].split()[0]))
                                                          if mark[0] == "xref" else mark[1])
        tree = doc.xref_get_key(cat, "StructTreeRoot")[0] != "null"
        add("tagged", "ok" if (marked and tree) else "fail",
            "Tagged: the reading order and the parts (headings, lists, tables) are marked" if marked and tree else
            "Not tagged – screen readers guess the reading order (tag it in Word / LibreOffice when you make the "
            "PDF, or with Acrobat's Autotag)")
        title = (doc.metadata or {}).get("title", "").strip()
        vp = doc.xref_get_key(cat, "ViewerPreferences")
        vpt = doc.xref_object(int(vp[1].split()[0])) if vp[0] == "xref" else vp[1]
        shows = "/DisplayDocTitle true" in (vpt or "")
        add("title", "ok" if title and shows else "fail",
            f"Title: “{title}”" + ("" if shows else " – but the window shows the file name instead") if title else
            "No title", fix=not (title and shows))
        lang = doc.xref_get_key(cat, "Lang")
        add("lang", "ok" if lang[0] != "null" else "fail",
            f"Language: {lang[1].strip('()')}" if lang[0] != "null" else "No language set – screen readers may "
            "read it with the wrong voice", fix=lang[0] == "null")
        scanned, garbled = [], 0
        sample = ""
        for page in doc:
            t = page.get_text()
            if not t.strip() and (page.get_images() or page.get_drawings()):
                scanned.append(page.number + 1)
            sample += t[:2000]
        add("text", "fail" if scanned else "ok",
            f"Pages with no text (scans?): {', '.join(map(str, scanned[:10]))} – run OCR" if scanned else
            "Every page has real text")
        garbled = sample.count("\ufffd")
        add("fonts", "fail" if garbled > 3 else "ok",
            "Some letters can't be read back (fonts without a Unicode map)" if garbled > 3 else
            "The letters can be read back from the fonts")
        if doc.page_count > 20:
            add("bookmarks", "ok" if doc.get_toc() else "fail",
                "Has bookmarks" if doc.get_toc() else "Long document with no bookmarks (add them in Bookmarks, "
                "links & more)")
        fields = [w for p in doc for w in (p.widgets() or [])]
        if fields:
            missing = [w for w in fields if doc.xref_get_key(w.xref, "TU")[0] == "null"]
            add("fields", "fail" if missing else "ok",
                f"{len(missing)} form field(s) without a description" if missing else "Form fields described",
                fix=bool(missing))
        with_annots = [p for p in doc if p.annot_xrefs()]
        no_tabs = [p for p in with_annots if doc.xref_get_key(p.xref, "Tabs")[1] != "/S"]
        if with_annots:
            add("tabs", "fail" if no_tabs else "ok",
                "Tab order doesn't follow the document's structure" if no_tabs else "Tab order follows the "
                "structure", fix=bool(no_tabs))
        links = [x for p in doc for x, t, _i in p.annot_xrefs() if t == fitz.PDF_ANNOT_LINK]
        if links:
            bare = [x for x in links if doc.xref_get_key(x, "Contents")[0] == "null"]
            add("links", "manual" if bare else "ok",
                f"{len(bare)} link(s) have no description – check that their text says where they go" if bare else
                "Links are described")
        perm = doc.permissions
        enc = (doc.metadata or {}).get("encryption")
        add("security", "fail" if enc and not (perm & fitz.PDF_PERM_ACCESSIBILITY) else "ok",
            "The security settings block screen readers" if enc and not (perm & fitz.PDF_PERM_ACCESSIBILITY)
            else "Screen readers are allowed")
        imgs = sum(len(p.get_images()) for p in doc)
        if imgs:
            add("alt", "manual", f"{imgs} picture(s): check they have alternate text"
                + ("" if tree else " (it needs tags to carry it)"))
        add("order", "manual", "Reading order and colour contrast: check by eye (or with a screen reader)")
        return res
    finally:
        doc.close()


def a11y_fix(path: str, out: str, title: str = "", lang: str = "", password: str = "") -> tuple[str, list]:
    """Fix what can be fixed here: the title (given, or the file name) shown in the window, the language, the tab
    order, form-field descriptions (from their names). Returns (file, [what was done])."""
    doc = open_pdf(path, password, need="modify")
    done = []
    try:
        cat = doc.pdf_catalog()
        meta = dict(doc.metadata or {})
        t = (title or meta.get("title") or "").strip() or os.path.splitext(os.path.basename(path))[0]
        if t != meta.get("title"):
            meta["title"] = t
            doc.set_metadata({k: v for k, v in meta.items() if k in ("title", "author", "subject", "keywords",
                                                                      "creator", "producer", "creationDate",
                                                                      "modDate", "trapped")})
            done.append(f"Title set: “{t}”")
        vp = doc.xref_get_key(cat, "ViewerPreferences")
        if vp[0] == "xref":
            doc.xref_set_key(int(vp[1].split()[0]), "DisplayDocTitle", "true")
        else:
            body = vp[1] if vp[0] == "dict" else "<<>>"
            if "/DisplayDocTitle" in body:
                body = re.sub(r"/DisplayDocTitle\s+\w+", "/DisplayDocTitle true", body)
            else:
                body = body.rstrip()[:-2] + " /DisplayDocTitle true >>"
            doc.xref_set_key(cat, "ViewerPreferences", body)
        done.append("The window shows the title")
        if lang:
            doc.xref_set_key(cat, "Lang", fitz.get_pdf_str(lang))
            done.append(f"Language: {A11Y_LANGS.get(lang, lang)}")
        tabs = 0
        for p in doc:
            if p.annot_xrefs() and doc.xref_get_key(p.xref, "Tabs")[1] != "/S":
                doc.xref_set_key(p.xref, "Tabs", "/S")
                tabs += 1
        if tabs:
            done.append(f"Tab order follows the structure on {tabs} page(s)")
        fields = 0
        for p in doc:
            for w in p.widgets() or []:
                if doc.xref_get_key(w.xref, "TU")[0] == "null" and w.field_name:
                    nice = re.sub(r"[_\-.]+", " ", w.field_name).strip()
                    doc.xref_set_key(w.xref, "TU", fitz.get_pdf_str(nice[:1].upper() + nice[1:]))
                    fields += 1
        if fields:
            done.append(f"{fields} form field(s) described (from their names – check the wording)")
        save(doc, out)
        return out, done
    finally:
        doc.close()


# ------------------------------------------------------------------ web capture with depth
def web_capture(url: str, out: str, depth: int = 1, max_pages: int = 20, same_folder: bool = False,
                progress=None) -> tuple[str, int, int]:
    """A web page and the pages it links to on the same site (`depth` clicks away, at most `max_pages`), each
    printed by Edge / Chrome, joined into one PDF with a bookmark per page (its title). Obeys robots.txt, waits a
    little between pages. Returns (file, pages captured, pages that failed)."""
    import shutil
    import tempfile

    from . import config, pdf_convert, spider
    if "://" not in url:
        url = "https://" + url
    if not pdf_convert.browser_exe():
        raise PdfError("Web pages are printed with Microsoft Edge or Google Chrome – neither was found.")
    s = config.load()
    opts = spider.SpiderOptions(max_depth=max(0, int(depth)), max_pages=max(1, int(max_pages)), same_site=True,
                                path_prefix=bool(same_folder), include_images=False, delay=0.3)
    if progress:
        progress(0.02)
    res = spider.crawl(url, s, opts, progress=(lambda v, _f, _u: progress(min(0.3, 0.02 + 0.28 * v / max_pages))
                                               if progress else None))
    urls = res.pages[:max_pages] or [url]
    tmp = tempfile.mkdtemp(prefix="udp_capture_")
    joined = fitz.open()
    toc, failed = [], 0
    try:
        for k, u in enumerate(urls):
            one = os.path.join(tmp, f"{k:03d}.pdf")
            try:
                pdf_convert.web_to_pdf(u, one)
                d = fitz.open(one)
            except Exception:  # noqa: BLE001  (a page that can't be printed is left out and counted)
                failed += 1
                continue
            title = (d.metadata or {}).get("title") or u
            toc.append([1, title[:200], joined.page_count + 1])
            joined.insert_pdf(d)
            d.close()
            if progress:
                progress(0.3 + 0.7 * (k + 1) / len(urls))
        if not joined.page_count:
            raise PdfError("No page could be printed (they may need a login, or block printing)")
        joined.set_toc(toc)
        joined.set_metadata({"title": toc[0][1] if toc else url, "subject": url})
        save(joined, out)
        return out, len(toc), failed
    finally:
        joined.close()
        shutil.rmtree(tmp, ignore_errors=True)
