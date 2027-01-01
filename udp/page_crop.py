"""Crop a page of the PDF that is open (30 Dec 2026): the frame drawn on the page becomes the page.

The picture of a page (what is seen, turned pages too) is cut to `frame`; with a `paper` the cut part becomes exactly that
sheet. Two ways: the rest is only hidden (the page's CropBox – "Show the whole page again" brings it back, in any PDF
program), or it is taken out for good (letters, comments, and the pictures' own pixels outside the frame).

What Rangvo keeps about a page – its editable tables and the lines read from a scan – moves along, so both can still be
edited after the crop. Used by the editor directly, and by the PDF helper process for many pages (`crop_file`)."""
from __future__ import annotations

import io
import logging
import re

import pymupdf as fitz

log = logging.getLogger(__name__)
MM = 72 / 25.4
LEAST = 10.0                       # points: a smaller page is a slip of the hand, not a crop
BOXES = ("CropBox", "TrimBox", "BleedBox", "ArtBox")
OWN = "own"

# key, what the list says, width and height in mm (upright), whether it is a real sheet size (None: a proportion only)
SHAPES = [
    ("free", "Free", None, None, False), ("orig", "Original", None, None, False), None,
    ("a3", "A3", 297.0, 420.0, True), ("a4", "A4", 210.0, 297.0, True), ("a5", "A5", 148.0, 210.0, True),
    ("a6", "A6", 105.0, 148.0, True), ("b5", "B5", 176.0, 250.0, True), ("letter", "Letter", 215.9, 279.4, True),
    ("legal", "Legal", 215.9, 355.6, True), ("tabloid", "Tabloid", 279.4, 431.8, True),
    ("executive", "Executive", 184.15, 266.7, True), ("foolscap", "Foolscap FS", 215.9, 342.9, True), None,
    ("square", "Square", 1.0, 1.0, False), ("3x4", "3 : 4", 3.0, 4.0, False), ("2x3", "2 : 3", 2.0, 3.0, False),
    ("9x16", "9 : 16", 9.0, 16.0, False), None,
    ("p46", "Photo 4 × 6 in", 101.6, 152.4, True), ("p57", "Photo 5 × 7 in", 127.0, 177.8, True),
    ("p810", "Photo 8 × 10 in", 203.2, 254.0, True), ("pass", "Passport photo 35 × 45 mm", 35.0, 45.0, True),
    ("card", "ID card 54 × 85.6 mm", 53.98, 85.6, True), None,
    (OWN, "My own size…", None, None, True),
]


def shape(key: str) -> tuple | None:
    return next((s for s in SHAPES if s and s[0] == key), None)


# ------------------------------------------------------------------ where things are
def seen(page: fitz.Page) -> fitz.Rect:
    """The page as it is seen, its corner at 0, 0."""
    r = page.rect
    return fitz.Rect(0, 0, r.width, r.height)


def whole(page: fitz.Page) -> fitz.Rect:
    """The page in its own (not turned) coordinates – what the editor's page works in."""
    cb = page.cropbox
    return fitz.Rect(0, 0, cb.width, cb.height)


def largest(area: fitz.Rect, w: float, h: float) -> fitz.Rect:
    """The largest box with these proportions, in the middle of `area`."""
    k = min(area.width / w, area.height / h)
    c = (area.tl + area.br) / 2
    return fitz.Rect(c.x - w * k / 2, c.y - h * k / 2, c.x + w * k / 2, c.y + h * k / 2)


def is_cropped(doc: fitz.Document, pno: int) -> bool:
    """Part of the page's sheet is hidden."""
    page = doc[pno]
    mb, cb = page.mediabox, page.cropbox
    return abs(mb.width - cb.width) > 0.5 or abs(mb.height - cb.height) > 0.5


def ink_box(page: fitz.Page) -> fitz.Rect | None:
    """What stands on the page's paper (as seen, corner at 0, 0): the even border round it left out – on a scan or a
    photo too, where the whole page is one picture. None: nothing there, or no border to take off."""
    import numpy as np
    full = seen(page)
    z = min(1.0, 900 / max(1.0, full.width, full.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csGRAY)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width].astype(np.int16)
    if min(a.shape) < 20:
        return None
    edge = np.concatenate([a[:3].ravel(), a[-3:].ravel(), a[:, :3].ravel(), a[:, -3:].ravel()])
    ink = np.abs(a - int(np.median(edge))) > 40
    # (specks of dust don't count: a row or column needs a few points, and a neighbour that has them too)
    def span(n, least):
        on = n >= least
        on &= np.convolve(on, [1, 1, 1], "same") >= 2
        at = np.flatnonzero(on)
        return (int(at[0]), int(at[-1]) + 1) if at.size else None
    ys, xs = span(ink.sum(axis=1), 2), span(ink.sum(axis=0), 2)
    if not ys or not xs:
        return None
    pad = 4 * MM
    r = fitz.Rect(xs[0] / z - pad, ys[0] / z - pad, xs[1] / z + pad, ys[1] / z + pad) & full
    return None if r.width > full.width - 2 and r.height > full.height - 2 else r


def plan(doc: fitz.Document, pnos, shown: int, frame, size=None, real: bool = False) -> list[dict]:
    """What the frame drawn on page `shown` (its own coordinates) means for each of the pages: the same place on a page
    of another size; with `size` (width, height in points, as the frame stands) its proportions stay exact. Pages that
    lie the other way than the one shown keep lying that way, unless the frame itself turns the shown page."""
    src = doc[shown]
    full = seen(src)
    f = (fitz.Rect(frame) * src.rotation_matrix).normalize()
    part = (f.x0 / full.width, f.y0 / full.height, f.x1 / full.width, f.y1 / full.height)
    lies = full.width > full.height
    keeps = size is None or size[0] == size[1] or (size[0] > size[1]) == lies
    out = []
    for pno in pnos:
        page = doc[pno]
        area = seen(page)
        if pno == shown:
            r, want = fitz.Rect(f), size
        else:
            r = fitz.Rect(part[0] * area.width, part[1] * area.height, part[2] * area.width, part[3] * area.height)
            want = size
            if size and keeps and (area.width > area.height) != lies:
                want = (size[1], size[0])
            if want:
                r = largest(r, *want)
        r &= area
        if r.width < LEAST or r.height < LEAST:
            raise ValueError(f"The frame is too small for page {pno + 1}")
        own = (r * page.derotation_matrix).normalize() & whole(page)
        paper = None
        if real and want:
            paper = (want[1], want[0]) if page.rotation % 180 == 90 else tuple(want)
        out.append({"page": pno, "frame": [round(v, 4) for v in own], "paper": paper})
    return out


# ------------------------------------------------------------------ what Rangvo keeps about a page goes along
def _line(ln: dict, s: float, dx: float, dy: float) -> dict:
    from . import scan_edit
    if ln.get("path"):
        r = fitz.Rect(ln["rect"])
        return scan_edit.moved_line(ln, r, fitz.Rect(r.x0 * s + dx, r.y0 * s + dy, r.x1 * s + dx, r.y1 * s + dy))
    out = dict(ln)
    x = lambda v: round(v * s + dx, 2)                                # noqa: E731
    y = lambda v: round(v * s + dy, 2)                                # noqa: E731
    r = ln["rect"]
    out["rect"] = [x(r[0]), y(r[1]), x(r[2]), y(r[3])]
    for k in ("base", "top", "bottom"):
        if ln.get(k) is not None:
            out[k] = y(ln[k])
    if s != 1.0:
        for k in ("size", "gap", "xh"):
            if ln.get(k) is not None:
                out[k] = round(ln[k] * s, 2)
        if ln.get("look"):                                            # (how typed words look, per script: the size is one of
            out["look"] = {k: [round(v * s, 2) if i == (1 if k == "l" else 0) else v for i, v in enumerate(lk)]    # them)
                           for k, lk in ln["look"].items()}
        if ln.get("z"):
            out["z"] = round(ln["z"] / s, 3)                          # (pixels per point)
    for k in ("lim", "near"):                                         # (how far it may reach up and down)
        if isinstance(ln.get(k), (list, tuple)):
            out[k] = [y(v) if isinstance(v, (int, float)) else v for v in ln[k]]
    out["words"] = [dict(w, x=[x(w["x"][0]), x(w["x"][1])]) for w in ln["words"]]
    return out


def carry(doc: fitz.Document, pno: int, s: float, dx: float, dy: float, wrap: fitz.Matrix | None = None) -> None:
    """The page's places moved: old place × s + (dx, dy). `wrap`: the matrix the page's drawing now stands in (PDF
    coordinates) – a table is drawn anew in the page's own ones."""
    from . import page_table, pdf_edit, scan_edit
    lines = scan_edit.load(doc, pno)
    if lines:
        scan_edit.save_lines(doc, pno, [_line(ln, s, dx, dy) for ln in lines])
    pdf_edit.bump(doc)
    for t in page_table.tables(doc, pno):
        m = page_table.model(doc, t)
        r = m["rect"]
        m["rect"] = [r[0] * s + dx, r[1] * s + dy, r[2] * s + dx, r[3] * s + dy]
        for k in ("w", "room", "most", "size"):
            if m.get(k):
                m[k] = m[k] * s
        if wrap is None:
            page_table._keep(doc, t.xref, m)
            continue
        old = doc.xref_get_key(t.xref, "Matrix")
        inner = fitz.Matrix(*(float(v) for v in old[1].strip("[]").split())) if old[0] == "array" else fitz.Matrix(1, 1)
        back = ~wrap * inner
        doc.xref_set_key(t.xref, "Matrix", "[" + " ".join(f"{v:.6f}" for v in back) + "]")
        page_table.update(doc, t, m)
    page_table._changed(doc)


# ------------------------------------------------------------------ the crop
def crop_page(doc: fitz.Document, pno: int, frame, paper=None, for_good: bool = False) -> None:
    """Page `pno` becomes what is inside `frame` (its own, not turned coordinates); `paper`: (width, height) in points it
    becomes exactly; `for_good`: the rest is removed, not only hidden."""
    from . import pdf_pages
    page = doc[pno]
    f = fitz.Rect(frame) & whole(page)
    if f.is_empty or f.width < LEAST or f.height < LEAST:
        raise ValueError("The frame is too small")
    if for_good:
        remove_outside(doc, pno, f)
        page = doc[pno]
    mb, cb = page.mediabox, page.cropbox
    if paper is None:
        box = f + (cb.x0, cb.y0, cb.x0, cb.y0)
        for key in BOXES[1:]:
            doc.xref_set_key(page.xref, key, "null")
        if for_good:                                       # (the sheet itself is the frame: nothing lies outside it)
            y1 = mb.y1
            doc.xref_set_key(page.xref, "CropBox", "null")
            doc.xref_set_key(page.xref, "MediaBox", "[%.4f %.4f %.4f %.4f]" % (box.x0, y1 - box.y1, box.x1, y1 - box.y0))
        else:
            page.set_cropbox(box)
        if f.x0 or f.y0:
            carry(doc, pno, 1.0, -f.x0, -f.y0)
        return
    tw, th = paper
    s = tw / f.width
    x0, _y0, _x1, y1 = pdf_pages._pdf_box(doc, page)
    fx, fy = x0 + f.x0, y1 - f.y1                          # the frame's lower left corner in the PDF's own coordinates
    if for_good:
        off = (0.0, 0.0)
        sheet = (tw, th)
    else:                                                  # (the hidden rest stays round the new sheet)
        low = page.mediabox
        left, bottom = low.x0, min(low.y0, low.y1)
        off = ((fx - left) * s, (fy - bottom) * s)
        sheet = (max(low.width * s, off[0] + tw), max(low.height * s, off[1] + th))
    tx, ty = off[0] - fx * s, off[1] - fy * s
    pdf_pages._transform_page(doc, page, s, tx, ty, *sheet, records=False)
    if not for_good:
        doc.xref_set_key(page.xref, "CropBox", "[%.4f %.4f %.4f %.4f]" % (off[0], off[1], off[0] + tw, off[1] + th))
    carry(doc, pno, s, -f.x0 * s, th - f.y1 * s, fitz.Matrix(s, 0, 0, s, tx, ty))


def show_whole(doc: fitz.Document, pno: int) -> bool:
    """The whole sheet again. False: nothing was hidden."""
    if not is_cropped(doc, pno):
        return False
    page = doc[pno]
    mb, cb = page.mediabox, page.cropbox
    for key in BOXES:
        doc.xref_set_key(page.xref, key, "null")
    if is_cropped(doc, pno):                               # (a CropBox given for all pages at once, higher up in the file)
        doc.xref_set_key(page.xref, "CropBox", doc.xref_get_key(page.xref, "MediaBox")[1])
    carry(doc, pno, 1.0, cb.x0 - mb.x0, cb.y0)
    return True


def crop_doc(doc: fitz.Document, todo: list[dict], for_good: bool = False, progress=None) -> int:
    for i, one in enumerate(todo):
        crop_page(doc, one["page"], one["frame"], one.get("paper"), for_good)
        if progress:
            progress((i + 1) / len(todo), f"Page {i + 1} of {len(todo)}")
    return len(todo)


def crop_file(path: str, out: str, todo: list[dict], for_good: bool = False, password: str = "", progress=None) -> str:
    """The same for a copy of the open file, in the PDF helper process (many pages, or big scans cut for good)."""
    doc = fitz.open(path)
    try:
        if doc.needs_pass and not doc.authenticate(password):
            raise ValueError("The password is wrong")
        crop_doc(doc, todo, for_good, progress)
        doc.save(out, garbage=1, encryption=fitz.PDF_ENCRYPT_KEEP)
        return out
    finally:
        doc.close()


# ------------------------------------------------------------------ taking the rest out for good
def _bands(full: fitz.Rect, f: fitz.Rect) -> list[fitz.Rect]:
    """The page round the frame, far beyond the sheet too (what a PDF hides there is taken out as well)."""
    a = full + (-5000, -5000, 5000, 5000)
    return [fitz.Rect(a.x0, a.y0, a.x1, f.y0), fitz.Rect(a.x0, f.y1, a.x1, a.y1),
            fitz.Rect(a.x0, f.y0, f.x0, f.y1), fitz.Rect(f.x1, f.y0, a.x1, f.y1)]


def _cut_pixels(doc, xref: int, u: fitz.Rect) -> tuple[int, fitz.Rect] | None:
    """A new picture: the part `u` (0–1, from the top left) of the one stored as `xref`, its own pixels – a JPEG stays a
    JPEG. Returns (its number, the part it really is: whole pixels). None: a kind left to the redaction."""
    from PIL import Image
    if doc.xref_get_key(xref, "ImageMask")[1] == "true" or doc.xref_get_key(xref, "Decode")[0] != "null" or \
            doc.xref_get_key(xref, "Mask")[0] != "null":
        return None
    got = doc.extract_image(xref)
    img = None
    if got and got.get("image"):
        try:
            img = Image.open(io.BytesIO(got["image"]))
            img.load()
        except Exception:  # noqa: BLE001 – (a format PIL doesn't read: from its pixels, below)
            img = None
    jpeg = img is not None and img.format == "JPEG"
    if img is None or img.mode not in ("1", "L", "RGB"):
        pix = fitz.Pixmap(doc, xref)
        if pix.colorspace is None:
            return None
        if pix.n - pix.alpha != 3 or pix.alpha:
            pix = fitz.Pixmap(fitz.csRGB, pix)
            pix = fitz.Pixmap(pix, 0) if pix.alpha else pix
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    W, H = img.size
    import math
    b = (max(0, math.floor(u.x0 * W + 1e-6)), max(0, math.floor(u.y0 * H + 1e-6)),
         min(W, math.ceil(u.x1 * W - 1e-6)), min(H, math.ceil(u.y1 * H - 1e-6)))
    if b[2] <= b[0] or b[3] <= b[1]:
        return None
    part = img.crop(b)
    space, bits = "/DeviceRGB" if part.mode == "RGB" else "/DeviceGray", 1 if part.mode == "1" else 8
    icc = doc.xref_get_key(xref, "ColorSpace")
    if bits == 8 and icc[0] in ("xref", "array") and "/ICCBased" in (doc.xref_object(int(icc[1].split()[0])) if icc[0] == "xref" else icc[1]):
        space = icc[1]                                     # (its colours are read the same way as before)
    head = f"<</Type/XObject/Subtype/Image/Width {part.width}/Height {part.height}/BitsPerComponent {bits}/ColorSpace {space}"
    new = doc.get_new_xref()
    if jpeg:
        buf = io.BytesIO()
        part.save(buf, "JPEG", quality=95, subsampling=0)
        doc.update_object(new, head + "/Filter/DCTDecode>>")
        doc.update_stream(new, buf.getvalue(), new=True, compress=False)
        doc.xref_set_key(new, "Filter", "/DCTDecode")
    else:
        doc.update_object(new, head + ">>")
        doc.update_stream(new, part.tobytes(), new=True, compress=True)
    done = fitz.Rect(b[0] / W, b[1] / H, b[2] / W, b[3] / H)
    kind, val = doc.xref_get_key(xref, "SMask")
    if kind == "xref":
        soft = _cut_pixels(doc, int(val.split()[0]), done)
        if soft is None:
            return None
        doc.xref_set_key(new, "SMask", f"{soft[0]} 0 R")
    return new, done


def _own_resources(doc, page) -> None:
    """A page that takes its fonts and pictures from the list higher up in the file gets that list itself."""
    at = page.xref
    for _ in range(40):
        kind, val = doc.xref_get_key(at, "Resources")
        if kind != "null":
            if at != page.xref:
                doc.xref_set_key(page.xref, "Resources", val)
            return
        kind, val = doc.xref_get_key(at, "Parent")
        if kind != "xref":
            return
        at = int(val.split()[0])


def _cut_pictures(doc, pno: int, f: fitz.Rect) -> bool:
    """The page's pictures: gone when outside the frame, cut to it when they cross it – each in its place in the page's
    order. False: one of them couldn't be done this way (the redaction paints its pixels over instead)."""
    from . import pdf_edit
    from .pdf_stream import _add_resource
    page = doc[pno]
    _own_resources(doc, page)
    page.wrap_contents()
    ok = True
    names = {}
    for x in page.get_images(full=True):
        names.setdefault(x[0], []).append((x[7], x[9]))
    body = page.read_contents()
    nr = 0
    seen_ = {}
    for info in page.get_image_info(xrefs=True):
        seen_.setdefault(info["xref"], []).append(info)
    for xref, infos in seen_.items():
        r = [fitz.Rect(i["bbox"]) for i in infos]
        if all(f.contains(b) for b in r):
            continue
        where = names.get(xref, [])
        if not xref or len(infos) != 1 or len(where) != 1 or where[0][1] != 0:
            ok = False
            continue
        name = where[0][0]
        use = re.compile(rb"/" + re.escape(name.encode("latin-1", "ignore")) + rb"\s+Do\b")
        if len(use.findall(body)) != 1:
            ok = False
            continue
        if (r[0] & f).is_empty:
            body = use.sub(b"", body)
            continue
        q = f.quad * ~fitz.Matrix(infos[0]["transform"])
        u = q.rect & fitz.Rect(0, 0, 1, 1)
        got = _cut_pixels(doc, xref, u) if not u.is_empty else None
        if got is None:
            ok = False
            continue
        new, u = got
        nr += 1
        while (label := f"RvCut{nr}").encode() in body or any(label == n for v in names.values() for n, _r in v):
            nr += 1
        _add_resource(doc, page, "XObject", label, f"{new} 0 R")
        body = use.sub(lambda _m, u=u, label=label: b"q %.8f 0 0 %.8f %.8f %.8f cm /%s Do Q" % (
            u.width, u.height, u.x0, 1 - u.y1, label.encode()), body)
        names[new] = [(label, 0)]
    first = doc.get_new_xref()
    doc.update_object(first, "<<>>")
    doc.update_stream(first, body)
    doc.xref_set_key(page.xref, "Contents", f"{first} 0 R")
    page = doc[pno]
    for xref in seen_:
        if xref:
            pdf_edit._drop_unused(doc, pno, xref)
    return ok


def remove_outside(doc: fitz.Document, pno: int, f: fitz.Rect) -> None:
    """Everything outside `f` leaves the page: comments, links, letters, pictures' pixels, drawings that lie there."""
    from . import page_table, scan_edit
    page = doc[pno]
    full = whole(page)
    for a in list(page.annots() or []):
        if (a.rect & f).is_empty:
            page.delete_annot(a)
    for w in list(page.widgets() or []):
        if (w.rect & f).is_empty:
            page.delete_widget(w)
    for link in page.get_links():
        if (fitz.Rect(link["from"]) & f).is_empty:
            page.delete_link(link)
    for key in ("Thumb", "PieceInfo"):
        doc.xref_set_key(page.xref, key, "null")
    lines = scan_edit.load(doc, pno)
    if lines:
        scan_edit.save_lines(doc, pno, [ln for ln in lines if f.contains(fitz.Rect(ln["rect"]) + (1, 1, -1, -1))])
    for t in page_table.tables(doc, pno):
        if not (f + (-1, -1, 1, 1)).contains(fitz.Rect(t.rect)):
            doc.xref_set_key(t.xref, page_table.KEY, "null")          # (half a table: a drawing from now on – what it
    page_table._changed(doc)                                          #  remembered of its other half goes too)
    clean = _cut_pictures(doc, pno, f)
    page = doc[pno]
    for r in _bands(full, f):
        if r.width > 0 and r.height > 0:
            page.add_redact_annot(r, fill=False)
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE if clean else fitz.PDF_REDACT_IMAGE_PIXELS,
                          graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED, text=fitz.PDF_REDACT_TEXT_REMOVE)
    page_table._changed(doc)
