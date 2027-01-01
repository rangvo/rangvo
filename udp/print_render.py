"""Phase 131 – where each page lands on the paper, and its picture for the printer. No Qt here: the same code runs in the
app and in the PDF helper process (`job`), so a heavy page is drawn away from the window.

A picture is made at the size it has **on the paper** (at most 300 dpi there): an A0 drawing shrunk to A4 costs what an
A4 page costs, and a small page enlarged stays sharp. A very big sheet (a plotter) is drawn in strips of at most
BAND_PIXELS, so memory stays small and nothing is reduced."""
from __future__ import annotations

import json
import os
import time

import pymupdf as fitz

BAND_PIXELS = 9_000_000            # one picture at most (an A4 page at 300 dpi is 8.7 million)
AHEAD = 2                          # pictures the helper draws before the app has taken them
GIVE_UP_S = 3600.0                 # the app took nothing for an hour: the helper ends


def place(w_pt: float, h_pt: float, area, res: int, scaling: str, per_sheet: int):
    """(turn, x, y, w, h): whether the page is turned to suit the paper, and where it goes in `area` (x, y, w, h), in
    printer pixels. w_pt / h_pt: the page as it is shown, in points."""
    ax, ay, aw, ah = area
    turn = (w_pt > h_pt) != (aw > ah) and abs(w_pt - h_pt) > 1
    if turn:
        w_pt, h_pt = h_pt, w_pt
    nw, nh = max(1, int(w_pt / 72 * res)), max(1, int(h_pt / 72 * res))
    saw, sah = round(aw), round(ah)
    rw = sah * nw // nh
    fw, fh = (rw, sah) if rw <= saw else (saw, saw * nh // nw)
    if per_sheet > 1 or scaling == "fit" or (scaling == "shrink" and (nw > aw or nh > ah)):
        w, h = fw, fh
    else:
        w, h = nw, nh
    x = ax + (aw - w) / 2
    y = ay + (ah - h) / 2 if (scaling != "actual" or per_sheet > 1) else ay
    return turn, x, max(ay, y), w, h


def tiles(page: fitz.Page, area, sheet, res: int, scaling: str, per_sheet: int, out_scale: float, gray: bool):
    """The page's picture(s) as dicts: x, y, w, h (printer pixels on the sheet), pw, ph, n, stride, samples.
    `sheet` (w, h): what lies outside it is not drawn. out_scale: picture pixels per printer pixel (≤ 1)."""
    r = page.rect
    turn, x, y, w, h = place(r.width, r.height, area, res, scaling, per_sheet)
    if w < 1 or h < 1 or r.is_empty:
        return
    across, down = (r.height, r.width) if turn else (r.width, r.height)
    zoom = fitz.Matrix(w * out_scale / across, h * out_scale / down)
    mat = fitz.Matrix(90) * zoom if turn else zoom               # (turned clockwise, then sized)
    full = (r * mat).irect
    if full.width < 1 or full.height < 1:
        return
    sx, sy = w / full.width, h / full.height                     # printer pixels per picture pixel
    x0 = full.x0 + max(0, int(-x / sx))
    y0 = full.y0 + max(0, int(-y / sy))
    x1 = full.x0 + min(full.width, int((sheet[0] - x) / sx) + 1)
    y1 = full.y0 + min(full.height, int((sheet[1] - y) / sy) + 1)
    if x1 <= x0 or y1 <= y0:
        return
    band = max(1, BAND_PIXELS // (x1 - x0))
    back = ~mat
    top = y0
    while top < y1:
        end = min(y1, top + band)
        whole = top == full.y0 and end == full.y1 and x0 == full.x0 and x1 == full.x1
        clip = None if whole else fitz.Rect(x0, top - (1 if top > y0 else 0), x1, end) * back   # (1 px over: no seam)
        pix = page.get_pixmap(matrix=mat, clip=clip, alpha=False, colorspace=fitz.csGRAY if gray else fitz.csRGB)
        yield {"x": x + (pix.x - full.x0) * sx, "y": y + (pix.y - full.y0) * sy, "w": pix.width * sx,
               "h": pix.height * sy, "pw": pix.width, "ph": pix.height, "n": pix.n, "stride": pix.stride,
               "samples": pix.samples}
        top = end


def tile_path(folder: str, k: int) -> str:
    return os.path.join(folder, f"t{k}.bin")


def _put(folder: str, k: int, head: dict, data: bytes = b"") -> None:
    """File k for the app: a line of JSON, then the pixels. It appears whole (renamed into place)."""
    waited = time.monotonic()
    while k >= AHEAD and os.path.exists(tile_path(folder, k - AHEAD)):     # (the app hasn't taken it yet)
        if time.monotonic() - waited > GIVE_UP_S or not os.path.isdir(folder):
            raise InterruptedError("Stopped")
        time.sleep(0.02)
    tmp = tile_path(folder, k) + ".part"
    with open(tmp, "wb") as f:
        f.write(json.dumps(head).encode("ascii") + b"\n")
        f.write(data)
    os.replace(tmp, tile_path(folder, k))


def job(folder: str, items: list, sheet: list, res: int, scaling: str, per_sheet: int, out_scale: float,
        gray: bool) -> int:
    """The helper's side (pdf_jobs "print_pages"). folder/source.pdf is read and removed at once. items:
    [index, page, ax, ay, aw, ah]. Returns how many pictures were made."""
    source = os.path.join(folder, "source.pdf")
    with open(source, "rb") as f:
        data = f.read()
    os.remove(source)
    doc = fitz.open("pdf", data)
    k = 0
    for index, pno, *area in items:
        first = True
        for t in tiles(doc[pno], area, sheet, res, scaling, per_sheet, out_scale, gray):
            samples = t.pop("samples")
            _put(folder, k, dict(t, i=index, first=first), samples)
            first = False
            k += 1
    _put(folder, k, {"end": True})
    return k
