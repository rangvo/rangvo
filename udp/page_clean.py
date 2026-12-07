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

A scan picture used twice in the document, turned or mirrored inside the page, or with transparency can't be
changed in place – that is said, and nothing is changed (Scan & enhance → Whiten paper can make a new copy).
"""
from __future__ import annotations

import pymupdf as fitz  # (Phase 79: PyMuPDF retires the old name "fitz")

from . import page_objects as po


def _np():
    import numpy as np
    return np


def clean_pixels(img, strength: float = 1.0, protect=()):
    """`img` RGB (or gray) pixels; `protect` – (x0, y0, x1, y1) pixel boxes that keep their pixels."""
    np = _np()
    import cv2

    from . import docscan
    s = max(0.0, min(1.0, float(strength)))
    if s <= 0:
        return img.copy()
    even = docscan.white_paper(img)                        # (2.43.1: no halo, white paper, dark letters)
    out = img.astype(np.float32) * (1 - s) + even.astype(np.float32) * s
    if protect:
        H, W = img.shape[:2]
        m = np.zeros((H, W), np.float32)
        for x0, y0, x1, y1 in protect:
            m[max(0, int(y0)):min(H, int(y1)), max(0, int(x0)):min(W, int(x1))] = 1.0
        sigma = max(1.0, 0.004 * max(H, W))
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
        disp = fitz.Rect(p.rect) * page.rotation_matrix
        disp.normalize()
        out.append(scan_edit._px(disp, to_px, W, H))
    return out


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
    removed) or "" (nothing to clean). ValueError when the scan can't be changed in place."""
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
    got = scan_edit._scan_picture(page, disp)
    if got is None:
        raise ValueError("This scan's picture is used more than once, turned inside the page or partly see-through, "
                         "so it can't be cleaned in place – Scan & enhance → Whiten paper makes a clean copy")
    np = _np()
    xref, pix, to_px = got
    W, H, n = pix.width, pix.height, pix.n
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(H, W, n)
    img = img[:, :, 0].copy() if n == 1 else img.copy()
    protect = _photos_px(doc, pno, to_px, W, H) if keep_photos else []
    out = clean_pixels(img, strength, protect)
    scan_edit._store_picture(doc, xref, out)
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
