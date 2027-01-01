"""Clean background: the grey or yellowish tone of a scanned or photographed page becomes white paper (Phase 68).

Scan & enhance has done this to new scans since Phase 33 ("Whiten paper"); now it works on any page open in
Edit text & pictures, so a scan that was saved with grey paper can be cleaned without scanning it again.

How (a scanned page – one big picture):

* the paper's own brightness is found everywhere on the page (docscan.even_background: the ink is grown over,
  smoothed, enlarged) and every pixel is divided by it – shadows, uneven light and a yellow tint go, ink stays;
* **strength** 0–100 %: how much of that is used (100 % = clean white paper; less keeps some of the old tone);
* **photos stay as they are** (on by default): the photos found on the page (page_objects.scan_pictures) keep
  their pixels – whitening would wash out their light parts – with a soft edge so no frame shows;
* the result is written into the scan's own picture (the same object, so nothing else in the PDF changes, and
  the old grey isn't kept in the file). Recognised lines (Phase 28) learn the new paper colour, so text typed
  into them afterwards is set on white, not on the old grey.

A page that isn't a scan (made by a program) has its tone as a drawing or a picture under everything: cleaning
it removes the page-sized background fills and background pictures (text, drawings and pictures stay).

Phase 133A (the owner: "sometimes users delete the background to get the white background and this app does not allow"):
the paper can always be deleted. Until now it was refused as soon as anything lay on top of the scan (a stamp that was
moved, a picture that was added), or when the scan's picture was used twice, turned, mirrored or see-through. What lies on
top doesn't matter to the paper under it; in the other cases the page gets a clean picture of its own in the old one's
place (`_own_picture`). Photos and solid drawings keep their colours by their own outline, not by a box round them.
"""
from __future__ import annotations

import pymupdf as fitz  # (Phase 79: PyMuPDF retires the old name "fitz")

from . import page_objects as po


def _np():
    import numpy as np
    return np


def clean_pixels(img, strength: float = 1.0, protect=(), shapes=None):
    """`img` RGB (or gray) pixels; `protect` – (x0, y0, x1, y1) pixel boxes that keep their pixels, `shapes` – a mask of
    pixels that keep theirs (Phase 133A: a photo or drawing by its outline)."""
    np = _np()
    import cv2

    from . import docscan
    s = max(0.0, min(1.0, float(strength)))
    if s <= 0:
        return img.copy()
    even = docscan.white_paper(img)                        # (2.43.1: no halo, white paper, dark letters)
    out = img.astype(np.float32) * (1 - s) + even.astype(np.float32) * s
    if protect or shapes is not None:
        H, W = img.shape[:2]
        m = np.zeros((H, W), np.float32) if shapes is None else (shapes > 0).astype(np.float32)
        for x0, y0, x1, y1 in protect:
            m[max(0, int(y0)):min(H, int(y1)), max(0, int(x0)):min(W, int(x1))] = 1.0
        sigma = max(1.0, 0.004 * max(H, W)) if protect else 1.0
        m = cv2.GaussianBlur(m, (0, 0), sigma)
        m = np.maximum(m, (cv2.erode((m > 0.99).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0) * 1.0)
        if img.ndim == 3:
            m = m[:, :, None]
        out = out * (1 - m) + img.astype(np.float32) * m
    return np.clip(out, 0, 255).astype(np.uint8)


def _photos_px(doc, pno, to_px, W, H) -> list:
    from . import scan_edit
    page = doc[pno]
    out = []
    for p in po.scan_pictures(doc, pno):
        if p.thing is not None:                             # (Phase 133A: `_solid_px` keeps those by their outline)
            continue
        disp = fitz.Rect(p.rect) * page.rotation_matrix
        disp.normalize()
        out.append(scan_edit._px(disp, to_px, W, H))
    return out


def _solid_px(doc, pno, to_px, W, H):
    """The solid drawings of a scan (the lion in the seal) as a mask in its pixels – None: there are none."""
    np = _np()
    import cv2
    m = None
    for p in po.scan_pictures(doc, pno):
        t = p.thing
        if t is None or t.kind != "solid":
            continue
        k = p.scale
        small = np.zeros((t.mask.shape[0] + 2, t.mask.shape[1] + 2), np.float32)
        small[1:-1, 1:-1] = cv2.erode(t.mask.astype(np.uint8), np.ones((3, 3), np.uint8))
        a = np.float32([[to_px.a / k, 0, (t.box[0] - 0.5) * to_px.a / k + to_px.e],
                        [0, to_px.d / k, (t.box[1] - 0.5) * to_px.d / k + to_px.f]])
        big = cv2.warpAffine(small, a, (W, H), flags=cv2.INTER_LINEAR) > 0.5
        m = big if m is None else m | big
    return None if m is None else m.astype(np.uint8)


def is_scan(doc, pno) -> bool:
    return po.scan_base(doc, pno) is not None


def backgrounds(doc, pno) -> list:
    """What makes the tone of a page that isn't a scan: page-sized fills and pictures under everything."""
    from . import pdf_edit as pe
    page = doc[pno]
    area = abs(page.rect)
    out = [s for s in po.shapes(doc, pno) if s.kind == "background"]
    if not is_scan(doc, pno):
        pics = pe.images(doc, pno)
        if pics and abs(fitz.Rect(pics[0].rect) & page.rect) >= 0.85 * area:
            out.append(pics[0])                         # (the first one drawn, under everything else)
    return out


def clean(doc: fitz.Document, pno: int, strength: float = 1.0, keep_photos: bool = True) -> str:
    """Clean one page. Returns "scan" (the scan's pixels were cleaned), "page" (background fills / pictures
    removed) or "" (nothing to clean)."""
    from . import scan_edit
    page = doc[pno]
    base = po.scan_base(doc, pno)
    if base is None:
        found = backgrounds(doc, pno)
        for it in reversed(found):
            po.remove(doc, it)
        return "page" if found else ""
    disp = fitz.Rect(base[1]) * page.rotation_matrix
    disp.normalize()
    got = scan_edit._scan_picture(page, disp, under=True)
    np = _np()
    if got is None:
        return _own_picture(doc, pno, base, strength, keep_photos)
    xref, pix, to_px = got
    W, H, n = pix.width, pix.height, pix.n
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(H, W, n)
    img = img[:, :, 0].copy() if n == 1 else img.copy()
    protect = _photos_px(doc, pno, to_px, W, H) if keep_photos else []
    out = clean_pixels(img, strength, protect, _solid_px(doc, pno, to_px, W, H) if keep_photos else None)
    scan_edit._store_picture(doc, xref, out)
    _new_paper(doc, pno, out, to_px)
    po.forget(doc)
    return "scan"


def _own_picture(doc, pno, base, strength: float, keep_photos: bool) -> str:
    """Phase 133A: a scan whose picture can't be changed in place (used on other pages too, turned, mirrored or partly
    see-through): it is cleaned as it is seen and put back in the same box, under everything else; only this page changes.
    "" when it isn't a picture that can be read."""
    from . import pdf_edit as pe
    from . import scan_edit
    np = _np()
    page = doc[pno]
    box = fitz.Rect(base[0]["bbox"])
    item = next((i for i in pe.images(doc, pno) if i.xref == base[0].get("xref") and
                 all(abs(a - b) < 0.5 for a, b in zip(i.rect, box))), None)
    if item is None:
        raise ValueError("The background of this page couldn't be read")
    pic = po._picture_pil(doc, item)                       # (as it is seen on an unturned page; see-through = white)
    rgba = np.asarray(pic)
    a = rgba[:, :, 3:4].astype(np.float32) / 255
    img = (rgba[:, :, :3] * a + 255 * (1 - a) + 0.5).astype(np.uint8)
    H, W = img.shape[:2]
    # (page coordinates → its pixels; what is found on the page is in display coordinates, turned with the page)
    to_px = fitz.Matrix(W / box.width, 0, 0, H / box.height, -box.x0 * W / box.width, -box.y0 * H / box.height)
    upright = page.rotation == 0
    protect = _photos_px(doc, pno, to_px, W, H) if keep_photos and upright else []
    out = clean_pixels(img, strength, protect, _solid_px(doc, pno, to_px, W, H) if keep_photos and upright else None)
    for s in [s for s in po.shapes(doc, pno) if s.kind == "background"]:
        try:
            po.remove(doc, s)                              # (a page-sized fill under the scan is background too)
        except Exception:  # noqa: BLE001
            pass
    pe._remove_one(doc, item)
    pix = scan_edit._pixmap(out)
    page = doc[pno]
    page.insert_image(box, stream=pix.tobytes("jpg", jpg_quality=94), keep_proportion=False, overlay=False)
    if upright:
        _new_paper(doc, pno, out, to_px)
    po.forget(doc)
    return "scan"


def _new_paper(doc, pno, img, to_px) -> None:
    """Recognised lines remember the paper around them (text typed in later is set on it) – now it's lighter."""
    from . import scan_edit
    np = _np()
    lines = scan_edit.load(doc, pno)
    if not lines:
        return
    H, W = img.shape[:2]
    for ln in lines:
        x0, y0, x1, y1 = scan_edit._px(fitz.Rect(ln["rect"]), to_px, W, H)
        part = img[y0:y1, x0:x1]
        if part.size == 0:
            continue
        flat = part.reshape(-1, part.shape[2] if part.ndim == 3 else 1).astype(np.float32)
        lum = flat.mean(axis=1)
        light = flat[lum >= np.percentile(lum, 70)]
        col = np.median(light, axis=0) if len(light) else np.array([255.0] * flat.shape[1])
        rgb = [int(col[0])] * 3 if len(col) == 1 else [int(c) for c in col[:3]]
        if ln.get("flat"):                                   # (Phase 133A: a curved line's strip, too)
            ln["flat"] = dict(ln["flat"], paperv=round(float(sum(rgb)) / 3))
        ln["paper"] = "#" + "".join(f"{v:02x}" for v in rgb)
        ln["paperv"] = round(float(sum(rgb)) / 3)
    scan_edit.save_lines(doc, pno, lines)


def preview(doc: fitz.Document, pno: int, strength: float = 1.0, keep_photos: bool = True, max_side: int = 560):
    """(before, after) RGB pictures of the page at screen size – what Clean background will do."""
    np = _np()
    page = doc[pno]
    d = page.rect * page.rotation_matrix
    d.normalize()
    z = max_side / max(d.width, d.height)
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csRGB)
    before = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
    if po.scan_base(doc, pno) is None:
        tmp = fitz.open()
        try:
            tmp.insert_pdf(doc, from_page=pno, to_page=pno)
            for it in reversed(backgrounds(tmp, 0)):
                try:
                    po.remove(tmp, it)
                except Exception:  # noqa: BLE001
                    pass
            p2 = tmp[0].get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csRGB)
            after = np.frombuffer(p2.samples, np.uint8).reshape(p2.height, p2.width, p2.n)[:, :, :3].copy()
        finally:
            tmp.close()
        return before, after
    protect = []
    if keep_photos:
        for p in po.scan_pictures(doc, pno):
            r = fitz.Rect(p.rect) * page.rotation_matrix
            r.normalize()
            protect.append((r.x0 * z, r.y0 * z, r.x1 * z, r.y1 * z))
    return before, clean_pixels(before, strength, protect)
