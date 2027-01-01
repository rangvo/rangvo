"""Phase 143 (the register part): a picture with a table in it, read into cells.

`look(raw)` says in a few hundredths of a second what a picture is (a table, text on paper, a photo) – the right-click
menu shows only what fits. `read(path)` finds the table's lines, puts every text into its cell and says which cells are
doubtful. Both work on the processor alone, offline, with what Rangvo already has: OpenCV for the lines, PP-OCR (through
RapidOCR, see handwriting.py) for the text, Tesseract for the scripts PP-OCR can't read (Bengali, Hindi …).

Rules of the reading (the owner's word: "no wrong number left unmarked" is the aim, never a promise):
* a digit is never changed. A value that breaks its column's pattern (a date that can't exist, a serial number out of
  order) is marked doubtful, not corrected;
* every cell is read twice, the second time from its own cut-out with more contrast. Where the two differ, the cell is
  marked;
* crossed-out rows and empty ruled lines are left out of a photographed page, and counted, so the user is told.

What comes out ("the table", a plain dict, also what page_table.py keeps in the PDF):
  cols   the columns' widths as shares of 1
  rows   [{"head": bool, "cells": [{"t": text, "q": 1 = doubtful, "al": "left|center|right", "bg": "#rrggbb",
           "span": n (joined with the n - 1 cells to its right; those are {"t": "", "skip": 1})}, …]}, …]
  above / below   the lines of text over and under the table
and beside it "boxes": where each cell lies in the picture (pixels), "left_out": {"crossed": n, "empty": n}.
"""
from __future__ import annotations

import io
import re

DOUBT_HAND = 0.97            # a handwritten text read with less than this is marked
DOUBT_PRINT = 0.80
MAX_ROWS, MAX_COLS = 200, 40

_DATE = re.compile(r"^(\d{1,2})\s*[-./]\s*(\d{1,2})\s*[-./]\s*(\d{2}|\d{4})\.?$")


class NoTable(RuntimeError):
    pass


def _np():
    import numpy
    return numpy


def _cv2():
    import cv2
    return cv2


# ================================================================== what kind of picture is it?
def small(raw: bytes, side: int = 1100):
    """The picture in grey and colour, made small while it is decoded (a 12-megapixel photo in ~40 ms)."""
    np = _np()
    from PIL import Image
    im = Image.open(io.BytesIO(raw))
    im.draft("RGB", (side, side))
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        paper = Image.new("RGBA", im.size, "white")
        im = Image.alpha_composite(paper, im)
    im = im.convert("RGB")
    if max(im.size) > side:
        im.thumbnail((side, side))
    return np.asarray(im)


def look(raw) -> str:
    """"table" | "text" | "ink" (a signature, a stamp, a note: little ink on much paper) | "photo". `raw`: the picture's
    bytes, or its colours as an array."""
    np, cv2 = _np(), _cv2()
    try:
        rgb = small(raw) if isinstance(raw, (bytes, bytearray)) else raw
    except Exception:  # noqa: BLE001
        return "photo"
    h, w = rgb.shape[:2]
    if min(h, w) < 24:
        return "photo"
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    ink = _ink(g)
    hor, ver = _rules(ink, g.shape)
    if _crossing(hor, ver, w, h):
        return "table"
    paper = _paper_share(rgb)
    n, _lab, st, _c = cv2.connectedComponentsWithStats(ink, 8)
    st = st[1:]
    letters = st[(st[:, 3] >= 5) & (st[:, 3] < h * 0.2) & (st[:, 2] < w * 0.25) & (st[:, 4] >= 6)]
    share = float((ink > 0).mean())
    if paper > 0.45 and share < 0.30:
        if len(letters) >= 25 and _in_lines(letters, h):
            return "table" if _in_columns(ink, letters, w, h) else "text"
        if len(letters) >= 1 or n > 1:
            return "ink"
    return "photo"


def _paper_share(rgb) -> float:
    """How much of the picture is one even, light surface (paper, a program's white background)."""
    np, cv2 = _np(), _cv2()
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype("int16")
    soft = cv2.blur(rgb, (31, 31))
    lit = cv2.cvtColor(soft, cv2.COLOR_RGB2GRAY)
    light = lit > max(110, float(np.percentile(lit, 90)) * 0.72)
    flat = np.abs(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype("int16") - lit) < 22
    plain = (np.abs(lab[..., 1] - 128) < 22) & (np.abs(lab[..., 2] - 128) < 28)
    return float((light & flat & plain).mean())


def _in_columns(ink, letters, w: int, h: int) -> bool:
    """Words that stand in columns without any ruled line: white gaps run down through most of the rows."""
    np, cv2 = _np(), _cv2()
    tall = float(np.percentile(letters[:, 3], 60)) or 8.0
    only = np.zeros_like(ink)
    for x, y, bw, bh, _a in letters:
        only[y:y + bh, x:x + bw] = 255
    wide = cv2.morphologyEx(only, cv2.MORPH_CLOSE, np.ones((max(3, int(tall * 0.7)), max(3, int(tall * 1.0))), np.uint8))
    n, _l, st, _c = cv2.connectedComponentsWithStats(wide, 8)
    words = [_Text("x", 1.0, (float(x), float(y), float(x + bw), float(y + bh))) for x, y, bw, bh, _a in st[1:]]
    if not 6 <= len(words) <= 1500:
        return False
    grid = _from_texts(words, w, h)
    if grid is None:
        return False
    rows, cols = len(grid.ys) - 1, len(grid.xs) - 1
    inside = [t for t in words if grid.ys[0].b <= t.cy <= grid.ys[-1].b]
    return rows >= 3 and cols >= 2 and len(inside) >= 0.6 * rows * cols and len(inside) >= 0.7 * len(words)


def _in_lines(boxes, h: int) -> bool:
    np = _np()
    mid = np.sort(boxes[:, 1] + boxes[:, 3] / 2)
    tall = float(np.median(boxes[:, 3])) or 1.0
    rows = 1 + int((np.diff(mid) > tall * 0.7).sum())
    return len(boxes) / max(1, rows) >= 4


# ================================================================== the lines
def _ink(g):
    np, cv2 = _np(), _cv2()
    block = max(15, (max(g.shape) // 40) | 1)
    g = cv2.GaussianBlur(g, (3, 3), 0) if max(g.shape) > 900 else g
    return cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, block, 9)


class Rule:
    """A ruled line of the page: a position that may lean a little (pos = a * along + b), from `lo` to `hi`."""
    __slots__ = ("a", "b", "lo", "hi", "got", "thick")

    def __init__(self, a, b, lo, hi, got, thick):
        self.a, self.b, self.lo, self.hi, self.got, self.thick = a, b, lo, hi, got, thick

    def at(self, along: float) -> float:
        return self.a * along + self.b


def _chains(mask, horizontal: bool) -> list[Rule]:
    """The short straight strokes of a mask joined into long rules – a photographed page's lines lean and break."""
    np, cv2 = _np(), _cv2()
    n, _lab, st, _c = cv2.connectedComponentsWithStats(mask, 8)
    segs = []
    lab = _lab
    for i in range(1, n):
        x, y, w, h, area = st[i]
        along, across = (w, h) if horizontal else (h, w)
        if along < 12 or across > along * 0.5:
            continue
        ys, xs = np.nonzero(lab[y:y + h, x:x + w] == i)
        u, v = (xs + x, ys + y) if horizontal else (ys + y, xs + x)
        a, b = np.polyfit(u, v, 1) if along >= 24 else (0.0, float(v.mean()))
        segs.append((int(u.min()), int(u.max()), float(a), float(b), area / max(1, along)))
    segs.sort(key=lambda s: s[0])
    chains: list[list] = []
    for s in segs:
        best, how = None, 1e9
        for c in chains:
            last = c[-1]
            gap = s[0] - last[1]
            if gap < -6:
                continue
            total = sum(q[1] - q[0] for q in c)
            u0 = np.concatenate([[q[0], q[1]] for q in c])
            v0 = np.concatenate([[q[2] * q[0] + q[3], q[2] * q[1] + q[3]] for q in c])
            a, b = np.polyfit(u0, v0, 1) if total >= 40 else (0.0, float(v0[-1]))
            off = abs((s[2] * s[0] + s[3]) - (a * s[0] + b))
            if off < 5 + 0.012 * max(0, gap) and off < how:
                best, how = c, off
        if best is None:
            chains.append([s])
        else:
            best.append(s)
    out = []
    for c in chains:
        u0 = np.concatenate([np.linspace(q[0], q[1], 5) for q in c])
        v0 = np.concatenate([np.linspace(q[2] * q[0] + q[3], q[2] * q[1] + q[3], 5) for q in c])
        wt = np.concatenate([np.full(5, max(1.0, q[1] - q[0])) for q in c])
        a, b = np.polyfit(u0, v0, 1, w=np.sqrt(wt)) if c[-1][1] - c[0][0] > 20 else (0.0, float(v0.mean()))
        out.append(Rule(float(a), float(b), c[0][0], c[-1][1], sum(q[1] - q[0] for q in c),
                        float(np.median([q[4] for q in c]))))
    return out


def _letter(ink) -> float:
    """How tall the letters are (0 when there are hardly any)."""
    np, cv2 = _np(), _cv2()
    n, _l, st, _c = cv2.connectedComponentsWithStats(ink, 8)
    h, w = ink.shape
    st = st[1:]
    ok = st[(st[:, 3] >= 6) & (st[:, 3] < h * 0.25) & (st[:, 2] < w * 0.2) & (st[:, 2] < st[:, 3] * 6) & (st[:, 4] >= 10)]
    return float(np.percentile(ok[:, 3], 75)) if len(ok) >= 8 else 0.0


def _rules(ink, shape) -> tuple[list[Rule], list[Rule]]:
    """The long horizontal and vertical rules in a black-and-white picture (ink = 255)."""
    np, cv2 = _np(), _cv2()
    h, w = shape[:2]
    letter = _letter(ink)
    kx, ky = max(14, w // 32, int(letter * 1.6)), max(14, h // 40, int(letter * 1.7))     # (longer than any letter's stem)
    fat_h = cv2.dilate(ink, np.ones((3, 1), np.uint8))
    fat_v = cv2.dilate(ink, np.ones((1, 3), np.uint8))
    hor = _chains(cv2.morphologyEx(fat_h, cv2.MORPH_OPEN, np.ones((1, kx), np.uint8)), True)
    ver = _chains(cv2.morphologyEx(fat_v, cv2.MORPH_OPEN, np.ones((ky, 1), np.uint8)), False)
    hor = [r for r in hor if r.hi - r.lo >= w * 0.22 and r.got >= 0.45 * (r.hi - r.lo) and abs(r.a) < 0.12
           and r.thick < max(14, h * 0.02)]
    ver = [r for r in ver if r.hi - r.lo >= h * 0.15 and r.hi - r.lo >= letter * 2.5 and r.got >= 0.40 * (r.hi - r.lo) and abs(r.a) < 0.12
           and r.thick < max(14, w * 0.02)]
    return sorted(hor, key=lambda r: r.at(w / 2)), sorted(ver, key=lambda r: r.at(h / 2))


def _crossing(hor, ver, w, h) -> bool:
    """Rules that make a grid: at least three across, and one down that meets most of them (not only a frame)."""
    if len(hor) < 3 or not ver:
        return False
    met = 0
    for v in ver:
        n = 0
        for r in hor:
            x = v.at(r.at(v.b))
            if r.lo - 12 <= x <= r.hi + 12 and v.lo - 12 <= r.at(x) <= v.hi + 12:
                n += 1
        inner = any(r.lo + 0.04 * w < v.at(r.at(v.b)) < r.hi - 0.04 * w for r in hor)
        if n >= 3 and inner:
            met += 1
    return met >= 1


def _merge_near(rules: list[Rule], mid: float, least: float) -> list[Rule]:
    """A double line is one border."""
    out: list[Rule] = []
    for r in rules:
        if out and abs(r.at(mid) - out[-1].at(mid)) < least:
            if r.got > out[-1].got:
                r.lo, r.hi = min(r.lo, out[-1].lo), max(r.hi, out[-1].hi)
                out[-1] = r
            else:
                out[-1].lo, out[-1].hi = min(r.lo, out[-1].lo), max(r.hi, out[-1].hi)
            continue
        out.append(r)
    return out


# ================================================================== reading
class _Text:
    """One piece of text and where it is (pixels of the picture that was read)."""
    __slots__ = ("t", "s", "box")

    def __init__(self, t, s, box):
        self.t, self.s, self.box = t, s, box

    @property
    def cx(self):
        return (self.box[0] + self.box[2]) / 2

    @property
    def cy(self):
        return (self.box[1] + self.box[3]) / 2


def _engine():
    from . import handwriting
    return handwriting._get_engine()


def _ppocr_ready() -> bool:
    from . import handwriting
    return handwriting.available()


def _find_texts(bgr, langs, tess: str) -> list[_Text]:
    """Every text in the picture. PP-OCR, or Tesseract when a script is asked for that PP-OCR can't read."""
    if _use_ppocr(langs):
        from .handwriting import _run
        raw: list = []
        h, w = bgr.shape[:2]
        if h * 6 < w:                                  # (a very wide, low strip: the engine wouldn't look for texts in it)
            np = _np()
            tall = np.empty((w // 6 + 1, w, 3), np.uint8)
            tall[:] = np.median(bgr.reshape(-1, 3)[::11], axis=0)
            tall[:h] = bgr
            bgr = tall
        _run(bgr, raw)
        return [t for ln in raw if ln.text.strip() for t in _apart(ln, bgr)]
    from . import scan_edit
    out: list[_Text] = []
    row: list = []
    rgb = bgr[:, :, ::-1].copy()
    for w in scan_edit._ocr_words(rgb, "+".join(langs), tess):      # (x0, y0, x1, y1, text, …)
        x0, y0, x1, y1, t = w[:5]
        if row and abs((y0 + y1) / 2 - row[-1][2]) < (y1 - y0) * 0.5 and x0 - row[-1][1] < (y1 - y0) * 0.9:
            row[-1][1], row[-1][3] = x1, row[-1][3] + " " + t
            row[-1][4] = (row[-1][4][0], min(row[-1][4][1], y0), x1, max(row[-1][4][3], y1))
        else:
            row.append([x0, x1, (y0 + y1) / 2, t, (x0, y0, x1, y1)])
    out = [_Text(r[3], 0.9, r[4]) for r in row if r[3].strip()]
    return out


def _apart(ln, bgr) -> list[_Text]:
    """A line of the reader cut where a wide white gap shows that two columns were read as one ("7   140   980")."""
    np, cv2 = _np(), _cv2()
    whole = _Text(ln.text, float(ln.score), tuple(float(v) for v in ln.box))
    toks = ln.text.split()
    x0, y0, x1, y1 = (int(v) for v in whole.box)
    tall = y1 - y0
    if len(toks) < 2 or x1 - x0 < 4 * tall or tall < 6:
        return [whole]
    cut = bgr[max(0, y0):y1, max(0, x0):x1]
    if cut.size == 0:
        return [whole]
    g = cv2.cvtColor(cut, cv2.COLOR_BGR2GRAY)
    paper = float(np.median(g))
    inked = (np.abs(g.astype("float32") - paper) > max(28.0, 0.35 * float(np.abs(g - paper).max()))).any(axis=0)
    xs = np.nonzero(inked)[0]
    if len(xs) < 2:
        return [whole]
    jumps = np.nonzero(np.diff(xs) > 1.25 * tall)[0]
    if not len(jumps):
        return [whole]
    edges = [int(xs[0])] + [v for q in jumps for v in (int(xs[q]) + 1, int(xs[q + 1]))] + [int(xs[-1]) + 1]
    runs = [(edges[n], edges[n + 1]) for n in range(0, len(edges), 2)]
    if len(runs) == len(toks):
        parts = [[t] for t in toks]
    else:                                                 # (words shared out by how much room each part has)
        parts, left = [], list(toks)
        room, letters = sum(b - a for a, b in runs), sum(len(t) for t in toks)
        for n, (a, b) in enumerate(runs):
            want, got, mine = letters * (b - a) / max(1, room), 0, []
            while left and (not mine or got + len(left[0]) / 2 <= want) and len(left) > len(runs) - n - 1:
                mine.append(left.pop(0))
                got += len(mine[-1])
            parts.append(mine)
        if left:
            parts[-1] += left
    return [_Text(" ".join(p), whole.s, (float(max(0, x0) + a), whole.box[1], float(max(0, x0) + b), whole.box[3]))
            for p, (a, b) in zip(parts, runs) if p]


def _use_ppocr(langs) -> bool:
    from . import ppocr
    return _ppocr_ready() and (not langs or ppocr.covers(langs))


def _second(bgr, box, langs) -> tuple[str, float]:
    """The cell's own cut-out read once more, with more contrast (only the recogniser: no text is searched)."""
    np, cv2 = _np(), _cv2()
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    h, w = bgr.shape[:2]
    pad = max(2, int((y1 - y0) * 0.12))
    cut = bgr[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - 2 * pad):min(w, x1 + 2 * pad)]
    if cut.size == 0 or min(cut.shape[:2]) < 6:
        return "", 0.0
    g = cv2.cvtColor(cut, cv2.COLOR_BGR2GRAY)
    lo, hi = np.percentile(g, 2), np.percentile(g, 80)
    g = np.clip((g.astype("float32") - lo) * 255.0 / max(20.0, hi - lo), 0, 255).astype("uint8")
    if g.shape[0] < 60:
        k = 60 / g.shape[0]
        g = cv2.resize(g, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
    r = _engine()(cv2.cvtColor(g, cv2.COLOR_GRAY2BGR), use_det=False, use_cls=False, use_rec=True)
    if r is None or not r.txts:
        return "", 0.0
    return r.txts[0].strip(), float(r.scores[0])


def _digital(bgr) -> bool:
    """A screenshot: large parts are exactly one colour, without the noise of a camera or a scanner."""
    np = _np()
    a = bgr[::2, ::2].astype("int16")
    same = (np.abs(np.diff(a, axis=1)).max(axis=2) == 0).mean()
    return bool(same > 0.55)


def read(path: str, languages: list[str] | None = None, progress=None, stop=None) -> dict:
    """The table in a picture file. Raises NoTable when there is none."""
    np, cv2 = _np(), _cv2()
    from .docscan import load

    def step(f: float) -> None:
        if stop is not None and stop.is_set():
            raise RuntimeError("Stopped")
        if progress:
            progress(f)
    from . import ocr
    langs = [lg for lg in (languages or []) if lg and lg != "auto"]
    if not langs and not _ppocr_ready():
        langs = ["eng"]
    try:
        tess = ocr.tessdata_dir() if langs and not _use_ppocr(langs) else ""
    except Exception:  # noqa: BLE001
        tess = ""
    img = load(path)
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    H0, W0 = img.shape[:2]
    digital = _digital(img)
    k = 1.0
    if digital and max(H0, W0) < 2200:                # (small letters of a screenshot are read enlarged)
        k = 2.0
    elif max(H0, W0) < 1100:
        k = 2.0
    elif max(H0, W0) > 3200:
        k = 3200 / max(H0, W0)
    pic = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC if k > 1 else cv2.INTER_AREA) if k != 1 else img
    step(0.05)
    pic, turn = _level(pic)
    g = cv2.cvtColor(pic, cv2.COLOR_BGR2GRAY)
    H, W = g.shape
    ink = _ink(g)
    hor, ver = _rules(ink, g.shape)
    step(0.12)
    if _crossing(hor, ver, W, H):
        grid = _grid(hor, ver, W, H)
    else:
        grid = None
    if grid is not None:
        texts, boxes_of = _read_ruled(pic, ink, grid, langs, tess)
    else:
        texts, boxes_of = _find_texts(pic, langs, tess), None
        grid = _from_texts(texts, W, H)
        if grid is None:
            raise NoTable("No table was found in this picture.")
    step(0.65)
    got = _build(pic, ink, grid, texts, digital, langs, step)
    got["digital"] = digital
    # back to the pixels of the picture as it is in the PDF
    inv = cv2.invertAffineTransform(turn) if turn is not None else None

    def home(b):
        if b is None:
            return None
        pts = np.array([[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]], dtype="float32")
        if inv is not None:
            pts = cv2.transform(pts[None], inv)[0]
        x0, y0 = pts.min(axis=0) / k
        x1, y1 = pts.max(axis=0) / k
        return [int(max(0, x0)), int(max(0, y0)), int(min(W0, x1)), int(min(H0, y1))]
    got["boxes"] = [[home(b) for b in row] for row in got["boxes"]]
    got["area"] = home(got["area"])
    got["size"] = [W0, H0]
    step(1.0)
    return got


def _level(pic):
    """A page that leans is set straight before its lines are looked for. Returns (picture, the turn or None)."""
    np, cv2 = _np(), _cv2()
    g = cv2.cvtColor(pic, cv2.COLOR_BGR2GRAY)
    s = min(1.0, 1200 / max(g.shape))
    sm = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else g
    ink = _ink(sm)
    lines = cv2.HoughLinesP(ink, 1, np.pi / 720, 120, minLineLength=int(sm.shape[1] * 0.18), maxLineGap=6)
    if lines is None:
        return pic, None
    q = np.asarray(lines).reshape(-1, 4).astype("float32")
    ang = np.degrees(np.arctan2(q[:, 3] - q[:, 1], q[:, 2] - q[:, 0]))
    size = np.hypot(q[:, 2] - q[:, 0], q[:, 3] - q[:, 1])
    near = np.abs(ang) < 20
    if near.sum() < 3:
        return pic, None
    order = np.argsort(ang[near])
    a, wt = ang[near][order], size[near][order]
    deg = float(a[np.searchsorted(np.cumsum(wt), wt.sum() / 2)])
    if abs(deg) < 0.35:
        return pic, None
    h, w = pic.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0)
    c, sn = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sn + w * c), int(h * c + w * sn)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    return cv2.warpAffine(pic, m, (nw, nh), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE), m


class Grid:
    """The table's lines: `ys` and `xs` are Rules (borders the page doesn't draw are added), `ruled` = drawn lines."""

    def __init__(self, ys, xs, ruled=True, reach=0.0):
        self.ys, self.xs, self.ruled = ys, xs, ruled
        self.reach = reach                     # how far the first column's writing may start left of its border

    def x(self, i, y):
        return self.xs[i].at(y)

    def y(self, i, x):
        return self.ys[i].at(x)

    def cell(self, r, c):
        """(x0, y0, x1, y1) of a cell, by its lines at its middle."""
        ym = (self.ys[r].at(self.xs[c].b) + self.ys[r + 1].at(self.xs[c].b)) / 2
        x0, x1 = self.xs[c].at(ym), self.xs[c + 1].at(ym)
        xm = (x0 + x1) / 2
        return x0, self.ys[r].at(xm), x1, self.ys[r + 1].at(xm)


def _grid(hor, ver, W, H) -> Grid | None:
    np = _np()
    # the rules that belong together: those the widest group of vertical ones crosses
    lo = float(np.median([r.lo for r in hor]))
    hi = float(np.median([r.hi for r in hor]))
    hor = [r for r in hor if r.lo < hi and r.hi > lo and (min(r.hi, hi) - max(r.lo, lo)) > 0.5 * (hi - lo)]
    if len(hor) < 3:
        return None
    mid = (lo + hi) / 2
    hor.sort(key=lambda r: r.at(mid))
    top, bottom = hor[0].at(mid), hor[-1].at(mid)
    inside = []
    for v in ver:
        x = v.at((top + bottom) / 2)
        if lo - 0.03 * W <= x <= hi + 0.03 * W:
            share = (min(v.hi, bottom) - max(v.lo, top)) / max(1.0, bottom - top)
            if share > 0.45:
                inside.append(v)
    if not inside:
        return None
    # the table reaches as far as its vertical lines do (a page's edge or a title's underline above it isn't part of it)
    v0, v1 = float(np.median([v.lo for v in inside])), float(np.median([v.hi for v in inside]))
    slack = 0.012 * H + 6
    hor = [r for r in hor if v0 - slack <= r.at(mid) <= v1 + slack]
    if len(hor) < 3:
        return None
    top, bottom = hor[0].at(mid), hor[-1].at(mid)
    gaps = np.diff([r.at(mid) for r in hor])
    pitch = float(np.median(gaps[gaps > 8])) if (gaps > 8).any() else 20.0
    hor = _merge_near(hor, mid, max(5.0, pitch * 0.38))
    ym = (top + bottom) / 2
    inside.sort(key=lambda v: v.at(ym))
    inside = _merge_near(inside, ym, max(5.0, 0.008 * W))
    reach = 0.0
    first, last = inside[0].at(ym), inside[-1].at(ym)
    lean = float(np.median([v.a for v in inside]))
    if first - lo > 0.02 * W:
        inside.insert(0, Rule(lean, lo - lean * ym, top, bottom, 0, 1))
        reach = 0.55 * (first - lo)
    if hi - last > 0.02 * W:
        inside.append(Rule(lean, hi - lean * ym, top, bottom, 0, 1))
    if len(inside) < 3 or len(hor) < 3:
        return None
    return Grid(hor[:MAX_ROWS + 1], inside[:MAX_COLS + 1], True, reach)


def _without_rules(pic, ink, across: bool = True):
    """The picture with its ruled lines painted over (across=False: only those that run down)."""
    np, cv2 = _np(), _cv2()
    h, w = ink.shape
    long_h = cv2.morphologyEx(cv2.dilate(ink, np.ones((3, 1), np.uint8)), cv2.MORPH_OPEN, np.ones((1, max(30, w // 22)), np.uint8))
    long_v = cv2.morphologyEx(cv2.dilate(ink, np.ones((1, 3), np.uint8)), cv2.MORPH_OPEN, np.ones((max(40, h // 30), 1), np.uint8))
    mask = cv2.dilate(cv2.bitwise_or(long_h, long_v), np.ones((3, 3), np.uint8))
    if not across:
        mask = cv2.dilate(long_v, np.ones((3, 3), np.uint8))
    paper = cv2.medianBlur(cv2.dilate(pic, np.ones((9, 9), np.uint8)), 21)
    out = pic.copy()
    out[mask > 0] = paper[mask > 0]
    return out, mask


def _read_ruled(pic, ink, grid: Grid, langs, tess):
    """The columns laid out beside each other with wide gaps between them, then read in one go: a text never runs on
    into the next column. The text over and under the table is read with them."""
    np, cv2 = _np(), _cv2()
    H, W = ink.shape
    if not _use_ppocr(langs):
        return _read_cells(pic, ink, grid, langs, tess)
    clean, _mask = _without_rules(pic, ink, across=False)      # (letters stand on the lines: painted over, they break)
    n = len(grid.xs) - 1
    top = min(grid.ys[0].at(x.b) for x in grid.xs)
    bottom = max(grid.ys[-1].at(x.at(H / 2)) for x in grid.xs)
    y0, y1 = int(max(0, top - 4)), int(min(H, bottom + 4))
    gap = int(max(40, 0.035 * W))
    strips, place, at = [], [], gap
    for c in range(n):
        xa = min(grid.x(c, y0), grid.x(c, y1))
        xb = max(grid.x(c + 1, y0), grid.x(c + 1, y1))
        if c == 0:
            xa -= grid.reach
        xa, xb = int(max(0, xa - 2)), int(min(W, xb + 2))
        s = clean[y0:y1, xa:xb].copy()
        yy = np.arange(y0, y1)
        tone = np.median(s.reshape(-1, 3), axis=0) if s.size else (255, 255, 255)
        for side in (0, 1):                                   # (what lies beyond the leaning border is another cell)
            line = grid.xs[c + side].a * yy + grid.xs[c + side].b - xa
            cols = np.arange(s.shape[1])[None, :]
            if side == 0:
                over = cols < (line - (grid.reach if c == 0 else 0))[:, None]
            else:
                over = cols > (line + 3)[:, None]
            s[over] = tone
        strips.append(s)
        place.append((at, xa, xb - xa))
        at += s.shape[1] + gap
    tone = np.median(np.concatenate([s.reshape(-1, 3)[::7] for s in strips if s.size]), axis=0)
    sheet = np.empty((y1 - y0 + 2 * gap, at, 3), np.uint8)
    sheet[:] = tone
    for s, (x, _xa, w) in zip(strips, place):
        sheet[gap:gap + s.shape[0], x:x + w] = s
    out = []
    for t in _find_texts(sheet, langs, tess):
        for c, (x, xa, w) in enumerate(place):
            if x - gap / 2 <= t.cx < x + w + gap / 2:
                bx = (t.box[0] - x + xa, t.box[1] - gap + y0, t.box[2] - x + xa, t.box[3] - gap + y0)
                out.append((c, _Text(t.t, t.s, bx)))
                break
    left, right = grid.xs[0].at(H / 2), grid.xs[-1].at(H / 2)
    beside = []
    t0, t1 = grid.ys[0], grid.ys[-1]
    more = int(0.04 * H)                                       # (a strip cut close to the letters is read badly)
    for a, b in ((0, int(max(t0.at(left), t0.at(right))) + more), (int(min(t1.at(left), t1.at(right))) - more, H)):
        a, b = max(0, a), min(H, b)
        for t in _find_texts(pic[a:b], langs, tess) if b - a > more + 14 else ():
            box = (t.box[0], t.box[1] + a, t.box[2], t.box[3] + a)
            y = (box[1] + box[3]) / 2
            if t0.at(t.cx) <= y <= t1.at(t.cx) or not left - 0.03 * W < t.cx < right + 0.03 * W:
                continue
            if t.s >= 0.75 or len(re.findall(r"\w", t.t)) >= 4:   # (less certain words stay, marked: nothing goes silently)
                beside.append((-1, _Text(t.t, t.s, box)))
    return out + beside, clean


def _read_cells(pic, ink, grid: Grid, langs, tess):
    """Bengali, Hindi …: every cell read on its own by Tesseract (a whole table at once confuses it)."""
    np, cv2 = _np(), _cv2()
    from . import scan_edit
    H, W = ink.shape
    # only the table's own lines go: the line over Bengali and Hindi letters is as long as a ruled one
    mask = np.zeros_like(ink)
    for q in grid.ys:
        cv2.line(mask, (0, int(round(q.b))), (W, int(round(q.at(W)))), 255, 9)
    for q in grid.xs:
        cv2.line(mask, (int(round(q.b)), 0), (int(round(q.at(H))), H), 255, 9)
    bare = cv2.bitwise_and(ink, cv2.bitwise_not(mask))
    clean = pic.copy()
    paper = cv2.medianBlur(cv2.dilate(pic, np.ones((9, 9), np.uint8)), 21)
    clean[mask > 0] = paper[mask > 0]
    g = cv2.cvtColor(clean, cv2.COLOR_BGR2GRAY)
    out = []

    def one(c, box):
        x0, y0, x1, y1 = (int(v) for v in box)
        part = bare[max(0, y0):y1, max(0, x0):x1]
        ys, xs = np.nonzero(part)
        if len(xs) < 12:
            return
        inner = (max(0, x0 + int(xs.min()) - 3), max(0, y0 + int(ys.min()) - 3), min(W, x0 + int(xs.max()) + 4),
                 min(H, y0 + int(ys.max()) + 4))
        words = scan_edit._read_alone(g, inner, langs, tess)
        text = " ".join(str(w[4]) for w in words).strip()
        if text:
            out.append((c, _Text(text, 0.9, tuple(float(v) for v in inner))))
    for r in range(len(grid.ys) - 1):
        for c in range(len(grid.xs) - 1):
            x0, y0, x1, y1 = grid.cell(r, c)
            one(c, (x0 + 3, y0 + 3, x1 - 3, y1 - 3))
    left, right = grid.xs[0].at(H / 2), grid.xs[-1].at(H / 2)
    for a, b in ((0, int(grid.ys[0].at(W / 2)) - 3), (int(grid.ys[-1].at(W / 2)) + 3, H)):
        if b - a > 14:
            for t in _find_texts(pic[a:b], langs, tess):
                if left - 0.03 * W < t.cx < right + 0.03 * W:
                    out.append((-1, _Text(t.t, t.s, (t.box[0], t.box[1] + a, t.box[2], t.box[3] + a))))
    return out, clean


def _from_texts(texts: list[_Text], W, H) -> Grid | None:
    """A table without lines: rows by the texts' heights, columns by the white gaps that run down most rows."""
    np = _np()
    ts = [t for t in texts if t.t.strip()]
    if len(ts) < 6:
        return None
    tall = float(np.median([t.box[3] - t.box[1] for t in ts]))
    rows: list[list[_Text]] = []
    for t in sorted(ts, key=lambda q: q.cy):
        if rows and abs(t.cy - np.mean([q.cy for q in rows[-1]])) < tall * 0.6:
            rows[-1].append(t)
        else:
            rows.append([t])
    body = [r for r in rows if len(r) >= 2]
    if len(body) < 3:
        return None
    run: list[list] = []                                  # the longest stretch of rows with columns
    for r in rows:
        if len(r) >= 2 or (run and run[-1] and len(r) == 1 and r[0].cy - run[-1][-1][0].cy < tall * 2.4):
            if not run:
                run.append([])
            run[-1].append(r)
        elif run and run[-1]:
            run.append([])
    part = max(run, key=len)
    while part and len(part[0]) < 2:
        part.pop(0)
    while part and len(part[-1]) < 2:
        part.pop()
    if len(part) < 3:
        return None
    cover = np.zeros(W + 2, "int32")
    for r in part:
        for t in r:
            cover[max(0, int(t.box[0])):int(t.box[2]) + 1] += 1
    few = cover <= max(0, int(len(part) * 0.08))
    xs, x = [], 0
    lo, hi = min(t.box[0] for r in part for t in r), max(t.box[2] for r in part for t in r)
    while x < W:
        if few[x]:
            e = x
            while e < W and few[e]:
                e += 1
            if x > lo and e < hi and e - x >= max(2.0, tall * 0.2):
                xs.append((x + e) / 2)
            x = e
        else:
            x += 1
    if not xs:
        return None
    xs = [lo - tall * 0.5] + xs + [hi + tall * 0.5]
    c = 1
    while c < len(xs) - 1:                               # (a heading at the left and numbers at the right of one column:
        both = any(any(xs[c - 1] <= t.cx < xs[c] for t in r) and any(xs[c] <= t.cx < xs[c + 1] for t in r) for r in part)
        if both:                                         #  the two never stand in the same row)
            c += 1
        else:
            xs.pop(c)
    if len(xs) < 3:
        return None
    mids = [float(np.mean([t.cy for t in r])) for r in part]
    ys = [mids[0] - tall] + [(a + b) / 2 for a, b in zip(mids, mids[1:])] + [mids[-1] + tall]
    return Grid([Rule(0.0, y, lo, hi, 0, 1) for y in ys], [Rule(0.0, x, ys[0], ys[-1], 0, 1) for x in xs], False)


# ================================================================== from texts to cells
def _struck(cell, tall: float) -> bool:
    """Crossed out: strokes run through the middle of the writing along most of its width, with ink round them."""
    np, cv2 = _np(), _cv2()
    if cell.size == 0 or cell.shape[0] < 8 or (cell > 0).sum() < tall * tall * 0.12:
        return False
    h = cell.shape[0]
    fat = cv2.dilate(cell, np.ones((3, 1), np.uint8))
    runs = cv2.morphologyEx(fat, cv2.MORPH_OPEN, np.ones((1, max(12, int(tall * 1.0))), np.uint8))
    mid = runs[int(h * 0.12):max(int(h * 0.12) + 1, int(h * 0.9))]
    full = np.nonzero((mid > 0).any(axis=1))[0]
    if len(full) < 3:
        return False
    ys, xs = np.nonzero(cell)
    x0, x1 = np.percentile(xs, 3), np.percentile(xs, 97)
    along = int((mid > 0).any(axis=0).sum())
    return bool(along >= 0.6 * max(1.0, x1 - x0) and x1 - x0 > tall)


def _build(pic, ink, grid: Grid, texts, digital: bool, langs, step) -> dict:
    np, cv2 = _np(), _cv2()
    H, W = ink.shape
    nr, nc = len(grid.ys) - 1, len(grid.xs) - 1
    cells: list[list[list[_Text]]] = [[[] for _ in range(nc)] for _ in range(nr)]
    above, below = [], []
    top, bottom = grid.ys[0], grid.ys[-1]
    for t in texts:
        c, t = t if isinstance(t, tuple) else (None, t)
        if c == -1 or t.cy < top.at(t.cx) or t.cy > bottom.at(t.cx):
            (above if t.cy < (top.at(t.cx) + bottom.at(t.cx)) / 2 else below).append(t)
            continue
        if c is None:
            c = next((i for i in range(nc) if grid.x(i, t.cy) <= t.cx < grid.x(i + 1, t.cy)), None)
            if c is None:
                continue
        r = next((i for i in range(nr) if grid.y(i, t.cx) <= t.cy < grid.y(i + 1, t.cx)), None)
        if r is not None:
            cells[r][c].append(t)
    if grid.ruled:
        grid, cells = _split_rows(grid, cells)
        nr = len(cells)
    _clean, rule_mask = _without_rules(pic, ink)
    bare = cv2.bitwise_and(ink, cv2.bitwise_not(rule_mask))
    lines = np.zeros_like(ink)                                 # (only the table's own lines: a stroke through a word stays)
    if grid.ruled:
        for q in grid.ys:
            cv2.line(lines, (0, int(round(q.b))), (W, int(round(q.at(W)))), 255, 9)
        for q in grid.xs:
            cv2.line(lines, (int(round(q.b)), 0), (int(round(q.at(H))), H), 255, 9)
    written = cv2.bitwise_and(ink, cv2.bitwise_not(lines))
    if grid.ruled:
        joined = _joined(ink, grid, nr, nc)
        for r in range(nr):
            for c in range(nc):
                if joined[r][c] > 1:                          # (a heading over several columns: one text)
                    for q in range(c + 1, c + joined[r][c]):
                        cells[r][c] += cells[r][q]
                        cells[r][q] = []
    else:
        joined = [[1] * nc for _ in range(nr)]
    tall = float(np.median([t.box[3] - t.box[1] for row in cells for ce in row for t in ce] or [20]))
    hand = not digital and _handwritten(texts)
    rows, boxes, crossed, empty, marks = [], [], 0, 0, 0
    total = max(1, sum(1 for row in cells for ce in row if ce))
    done = 0
    for r in range(nr):
        out, box_row, struck, filled = [], [], 0, 0
        skip = 0
        through: set = set()
        for c in range(nc):
            box = grid.cell(r, c)
            if skip:
                skip -= 1
                out.append({"t": "", "skip": 1})
                box_row.append(None)
                continue
            n = joined[r][c]
            if n > 1:
                box = (box[0], box[1], grid.cell(r, c + n - 1)[2], box[3])
                skip = n - 1
            ts = _lines(cells[r][c])
            text = " ".join(t.t.strip() for t in ts).strip()
            score = min([t.s for t in ts], default=1.0)
            cell: dict = {"t": text}
            if n > 1:
                cell["span"] = n
            around = _around(box, ts, grid.reach if c == 0 else 0, W, H)
            cut = bare[around[1]:around[3], around[0]:around[2]]
            if not digital and _struck(written[int(box[1]) + 1:int(box[3]) - 1,
                                               int(max(0, box[0] - (grid.reach if c == 0 else 0))) + 1:int(box[2]) - 1], tall):
                struck += 1
                through.add(c)
            if text:
                filled += 1
                doubt = score < (DOUBT_HAND if hand else DOUBT_PRINT)
                if _use_ppocr(langs) and len(ts) == 1 and text != '"':
                    again, s2 = _second(pic if not grid.ruled else _clean, ts[0].box, langs)
                    if again and _plain(again) != _plain(text):
                        doubt = True
                        if s2 > score + 0.08 and not re.search(r"\d", text + again):
                            cell["t"] = text = again          # (words only: the surer reading; still marked)
                elif not _use_ppocr(langs):                   # (Tesseract gives no certainty: only a number that the
                    doubt = True                              #  other reader reads the same counts as read)
                    if _ppocr_ready() and len(ts) == 1 and re.fullmatch(r"[\d\s.,/:%-]+", text):
                        again, s2 = _second(pic, ts[0].box, langs)
                        doubt = s2 < 0.9 or _plain(again) != _plain(text)
                done += 1
                if done % 6 == 0:
                    step(0.65 + 0.3 * done / total)
                if not digital and _ditto(cut, tall, text):
                    cell["t"], doubt = '"', True
                elif not digital and score < 0.6 and not re.search(r"[A-Za-z0-9\u0900-\u09ff]{2}", text):
                    cell["t"], doubt = ("?" if "?" in text or "？" in text else ""), True
                if doubt:
                    cell["q"] = 1
            elif not digital and (cut > 0).sum() > tall * tall * 0.05 and _solid(cut, tall):
                if _ditto(cut, tall, ""):
                    cell["t"] = '"'
                cell["q"] = 1                                 # (something is written there that wasn't read)
                filled += 1 if cell["t"] else 0
            if digital:
                tone = _tone(pic, box)
                if tone:
                    cell["bg"] = tone
            cell["_x"] = [ts[0].box[0], max(t.box[2] for t in ts)] if ts else None
            out.append(cell)
            box_row.append([around[0], around[1], around[2], around[3]])
        rest = [c for c, ce in enumerate(out) if ce.get("t") and c not in through]
        if struck >= 2 and len(rest) <= 1 and filled:
            crossed += 1
            for c in rest:                                    # (a word squeezed in under the entry above belongs to it)
                if rows and rows[-1]["cells"][c].get("t"):
                    rows[-1]["cells"][c]["t"] += " " + out[c]["t"]
                    rows[-1]["cells"][c]["q"] = 1
            continue
        if hand and any(ce.get("q") for ce in out) and filled <= 1 and all(len(ce["t"]) <= 1 and not ce["t"].isdigit() for ce in out):
            marks += 1                                        # (a signature, a stamp, a stroke: no entry)
            continue
        if not filled and not digital:
            if any(ce.get("q") for ce in out) and hand and sum(1 for ce in out if ce.get("q")) > 1:
                pass                                          # (writing that couldn't be read: the row stays)
            else:
                empty += 1
                continue
        rows.append({"head": False, "cells": out})
        boxes.append(box_row)
    if not rows:
        raise NoTable("No text was found in the table.")
    _headings(rows)
    keep = [c for c in range(nc)]
    for at in (0, -1):                                         # (a border nobody drew, with nothing in it: no column)
        while len(keep) > 2 and not any(row["cells"][keep[at]].get("t") or row["cells"][keep[at]].get("span") for row in rows) and \
                (grid.xs[keep[at] if at == 0 else keep[at] + 1].got == 0 or
                 grid.x(keep[at] + 1, H / 2) - grid.x(keep[at], H / 2) < 0.04 * (grid.x(nc, H / 2) - grid.x(0, H / 2))):
            keep.pop(at)
    if grid.ruled and len(keep) < nc:
        for row in rows:
            row["cells"] = [row["cells"][c] for c in keep]
        boxes = [[b[c] for c in keep] for b in boxes]
    if grid.ruled is False:
        keep = [c for c in range(nc) if any(row["cells"][c].get("t") for row in rows)]
        for row in rows:
            row["cells"] = [row["cells"][c] for c in keep]
        boxes = [[b[c] for c in keep] for b in boxes]
    mid = H / 2
    widths = [grid.x(c + 1, mid) - grid.x(c, mid) for c in keep]
    widths = [max(4.0, w) for w in widths]
    _patterns(rows, hand)
    _align(rows, grid, keep, digital)
    for row in rows:
        for ce in row["cells"]:
            ce.pop("_x", None)
    if digital:
        _plain_paper(rows)
    s = sum(widths)
    x0, x1 = grid.xs[0].at(mid), grid.xs[-1].at(mid)
    return {"v": 1, "cols": [w / s for w in widths], "rows": rows, "boxes": boxes,
            "above": _outside(above, tall), "below": _outside(below, tall), "lined": grid.ruled,
            "hand": hand, "left_out": {"crossed": crossed, "empty": empty, "marks": marks},
            "area": [x0 - grid.reach, grid.ys[0].at(W / 2), x1, grid.ys[-1].at(W / 2)], "tall": tall}


def _around(box, ts, reach, W, H) -> tuple[int, int, int, int]:
    """The cell and the writing that stands over its edge (tails of letters)."""
    x0, y0, x1, y1 = box
    x0 -= reach
    for t in ts:
        x0, y0, x1, y1 = min(x0, t.box[0]), min(y0, t.box[1]), max(x1, t.box[2]), max(y1, t.box[3])
    return int(max(0, x0 + 1)), int(max(0, y0)), int(min(W, x1 - 1)), int(min(H, y1 + 1))


def _split_rows(grid: Grid, cells):
    """A table with only a few lines across (one under its heading, one at the end): the rows between them are found by
    the texts themselves."""
    np = _np()
    if len(cells) > 4:
        return grid, cells
    ys, out = [grid.ys[0]], []
    nc = len(cells[0])
    changed = False
    for r, row in enumerate(cells):
        ts = sorted((t for ce in row for t in ce), key=lambda t: t.cy)
        lines: list[list] = []
        if ts:
            tall = float(np.median([t.box[3] - t.box[1] for t in ts]))
            for t in ts:
                if lines and abs(t.cy - np.mean([q.cy for q in lines[-1]])) < tall * 0.55:
                    lines[-1].append(t)
                else:
                    lines.append([t])
        if len(lines) >= 4 and sum(1 for ln in lines if len(ln) >= 2) >= 0.6 * len(lines):
            changed = True
            mids = [float(np.mean([t.cy for t in ln])) for ln in lines]
            for i, ln in enumerate(lines):
                new = [[] for _ in range(nc)]
                for c in range(nc):
                    new[c] = [t for t in row[c] if any(t is q for q in ln)]
                out.append(new)
                if i + 1 < len(lines):
                    y = (mids[i] + mids[i + 1]) / 2
                    ys.append(Rule(0.0, y, grid.ys[0].lo, grid.ys[0].hi, 0, 1))
        else:
            out.append(row)
        ys.append(grid.ys[r + 1])
    if not changed:
        return grid, cells
    return Grid(ys, grid.xs, True, grid.reach), out


def _joined(ink, grid: Grid, nr, nc) -> list[list[int]]:
    """How many columns each cell runs over: the line between two cells is missing there."""
    np = _np()
    H, W = ink.shape
    spans = [[1] * nc for _ in range(nr)]
    for r in range(nr):
        c = 0
        while c < nc:
            n = 1
            while c + n < nc and grid.xs[c + n].got > 0:
                _x0, y0, x1, y1 = grid.cell(r, c + n - 1)
                x = int(round(x1))
                h = y1 - y0
                band = ink[int(max(0, y0 + 0.2 * h)):int(y1 - 0.2 * h), max(0, x - 5):min(W, x + 6)]
                if band.size == 0 or (band > 0).any(axis=1).mean() > 0.35:
                    break
                n += 1
            spans[r][c] = n
            c += n
    return spans


def _lines(ts: list[_Text]) -> list[_Text]:
    """The texts of one cell in reading order."""
    if len(ts) < 2:
        return ts
    np = _np()
    tall = float(np.median([t.box[3] - t.box[1] for t in ts]))
    rows: list[list[_Text]] = []
    for t in sorted(ts, key=lambda q: q.cy):
        if rows and abs(t.cy - rows[-1][0].cy) < tall * 0.6:
            rows[-1].append(t)
        else:
            rows.append([t])
    return [t for r in rows for t in sorted(r, key=lambda q: q.box[0])]


def _plain(t: str) -> str:
    return re.sub(r"[\W_]+", "", t).lower() or t.strip()


def _solid(cut, tall: float) -> bool:
    """Writing, not specks: at least one mark of some size."""
    cv2 = _cv2()
    n, _l, st, _c = cv2.connectedComponentsWithStats(cut, 8)
    return any(st[i][4] > tall * tall * 0.06 and max(st[i][2], st[i][3]) > tall * 0.3 for i in range(1, n))


def _ditto(cut, tall: float, text: str) -> bool:
    """A small mark alone in its cell ( " , 〃 ): the same as above."""
    np, cv2 = _np(), _cv2()
    if len(text) > 2 or text in ("-", "–", "?") or (text.isdigit() and text not in ("9", "11")) or (cut > 0).sum() == 0:
        return False
    n, _l, st, _c = cv2.connectedComponentsWithStats(cut, 8)
    big = [st[i] for i in range(1, n) if st[i][4] > tall * tall * 0.02]
    if not big or len(big) > 2:
        return False
    return max(s[3] for s in big) < tall * 0.6 and max(s[2] for s in big) < tall * 0.6 and \
        max(s[3] / max(1, s[2]) for s in big) > 0.8


def _handwritten(texts) -> bool:
    """Handwriting is read with less certainty and its letters' heights vary."""
    np = _np()
    ts = [t if not isinstance(t, tuple) else t[1] for t in texts]
    s = [t.s for t in ts if len(t.t) > 1]
    return bool(s) and float(np.mean([v < 0.975 for v in s])) > 0.3


def _tone(pic, box) -> str:
    """The cell's own paper colour (the colour most of its pixels have)."""
    np = _np()
    x0, y0, x1, y1 = (int(v) for v in box)
    a = pic[max(0, y0 + 4):y1 - 4, max(0, x0 + 4):x1 - 4]
    if a.size == 0:
        return ""
    v = (a[..., 0].astype("int32") << 16) | (a[..., 1].astype("int32") << 8) | a[..., 2]
    vals, n = np.unique(v[::2, ::2], return_counts=True)
    b = int(vals[n.argmax()])
    if n.max() < 0.3 * n.sum():
        return ""
    return f"#{b & 255:02x}{(b >> 8) & 255:02x}{(b >> 16) & 255:02x}"


def _plain_paper(rows) -> None:
    """The colour most cells have is the paper: only the others keep theirs. (A dark screenshot comes out on white.)"""
    from collections import Counter
    n = Counter(ce.get("bg") for r in rows for ce in r["cells"] if ce.get("bg"))
    if not n:
        return
    paper = n.most_common(1)[0][0]
    dark = sum(int(paper[i:i + 2], 16) for i in (1, 3, 5)) < 3 * 110
    for r in rows:
        for ce in r["cells"]:
            if ce.get("bg") == paper or dark:
                ce.pop("bg", None)


def _headings(rows) -> None:
    """The first row is the heading when it holds words and the rows under it hold numbers or dates – or when its cells
    are coloured."""
    if len(rows) < 2:
        return
    first = [ce for ce in rows[0]["cells"] if ce.get("t")]
    rest = [ce["t"] for r in rows[1:] for ce in r["cells"] if ce.get("t")]
    if len(first) < 2 or not rest:
        return
    words = sum(1 for ce in first if not re.search(r"\d", ce["t"]))
    if words >= 0.75 * len(first) and any(re.search(r"\d", t) for t in rest):
        rows[0]["head"] = True


def _date_ok(t: str) -> bool:
    m = _DATE.match(t)
    if not m:
        return False
    a, b = int(m[1]), int(m[2])
    return 1 <= a <= 31 and 1 <= b <= 31 and (a <= 12 or b <= 12)


def _patterns(rows, hand: bool) -> None:
    """What a column holds tells which cell can't be right: it is marked, its digits are never changed."""
    from collections import Counter
    for ce in (ce for r in rows for ce in r["cells"] if ce.get("t")):
        t = ce["t"].strip()
        if re.search(r"\d\s+\d", t) and _date_ok(re.sub(r"\s+", "", t)):       # ("02/1 2/2026", Windows' Arial: only a gap)
            ce["t"] = re.sub(r"\s+", "", t)
            if hand:
                ce["q"] = 1
    body = [r for r in rows if not r["head"]]
    if len(body) < 4:
        return
    for c in range(len(rows[0]["cells"])):
        col = [r["cells"][c] for r in body if not r["cells"][c].get("skip")]
        full = [ce for ce in col if ce.get("t") and ce["t"] not in ('"', "-", "–")]
        if len(full) < 4:
            continue
        dates = [ce for ce in full if len(re.findall(r"\d", ce["t"])) >= 4 and re.search(r"\d\s*[-./]\s*\d", ce["t"])]
        if len(dates) >= 0.6 * len(full):
            seps = Counter(ch for ce in dates for ch in re.findall(r"(?<=\d)\s*([-./])\s*(?=\d)", ce["t"]))
            sep = seps.most_common(1)[0][0] if seps else "-"
            for ce in full:
                t = re.sub(r"[-./]{2,}", lambda m: sep, ce["t"].strip(" .,:;|'`"))
                if hand and _DATE.match(t) and "/" not in t:   # (a pen's dash that looks like a dot: not a digit)
                    t = re.sub(r"\s*[-.]\s*", sep if sep != "/" else "-", t)
                if _date_ok(t):
                    ce["t"] = t
                else:
                    ce["q"] = 1
            years = [len(_DATE.match(ce["t"])[3]) for ce in full if _DATE.match(ce["t"])]
            if years:
                usual = Counter(years).most_common(1)[0][0]
                for ce in full:
                    m = _DATE.match(ce["t"])
                    if m and len(m[3]) != usual:
                        ce["q"] = 1
            continue
        nums = [(i, int(re.sub(r"\D", "", ce["t"]))) for i, ce in enumerate(col)
                if ce.get("t") and re.fullmatch(r"\D{0,1}\d{1,9}\D{0,2}", ce["t"].strip())]
        if len(nums) >= 0.7 * len(full):
            steps = [b[1] - a[1] for a, b in zip(nums, nums[1:])]
            if steps and sum(1 for s in steps if s == 1) >= 0.6 * len(steps):
                want = Counter(v - n for n, (_i, v) in enumerate(nums)).most_common(1)[0][0]     # a serial number
                for n, (i, v) in enumerate(nums):
                    if v - n != want:
                        col[i]["q"] = 1
                    elif hand:
                        col[i]["t"] = re.sub(r"[^\d]+$", "", col[i]["t"].strip()) or col[i]["t"]
            for ce in full:
                if not re.fullmatch(r"\D{0,1}\d[\d,. ]*\D{0,2}", ce["t"].strip()):
                    ce["q"] = 1
            continue
        money = [ce for ce in full if re.fullmatch(r"[^\w]{0,2}[\d][\d,.\s]*[%]?", ce["t"].strip())]
        if len(money) >= 0.7 * len(full):
            for ce in full:
                if ce not in money and re.search(r"\d", ce["t"]):
                    ce["q"] = 1


def _align(rows, grid, keep, digital) -> None:
    np = _np()
    body = [r for r in rows if not r["head"]] or rows
    for n, c in enumerate(keep):
        cells = [r["cells"][n] for r in body]
        full = [ce for ce in cells if ce.get("t")]
        if not full:
            how = "left"
        elif digital:
            xs = np.array([ce["_x"] for ce in full if ce.get("_x")], dtype="float32")
            if len(xs) >= 2:
                spread = {"left": float(np.std(xs[:, 0])), "right": float(np.std(xs[:, 1])),
                          "center": float(np.std(xs.mean(axis=1))) * 1.05}
                how = min(spread, key=spread.get)
                if spread["left"] <= spread[how] + 1.5:
                    how = "left"
                    if spread["right"] < 2.5 and all(re.search(r"\d", ce["t"]) for ce in full):
                        how = "right"
            else:
                how = "left"
        else:
            short = np.mean([len(ce["t"]) <= 11 and not re.search(r"[^\W\d_]{4}", ce["t"]) for ce in full])
            how = "center" if short > 0.7 else "left"
        for r in rows:
            if n < len(r["cells"]):
                r["cells"][n]["al"] = "center" if r["head"] and not digital else how


def _outside(ts: list[_Text], tall: float) -> list[dict]:
    """The lines of text over / under the table, each with its size compared with the table's writing."""
    out: list[dict] = []
    rows: list[list[_Text]] = []
    for t in sorted(ts, key=lambda q: q.cy):
        h = t.box[3] - t.box[1]
        if rows and abs(t.cy - rows[-1][0].cy) < 0.6 * max(h, rows[-1][0].box[3] - rows[-1][0].box[1]):
            rows[-1].append(t)
        else:
            rows.append([t])
    for r in rows[:12]:
        r.sort(key=lambda q: q.box[0])
        h = max(t.box[3] - t.box[1] for t in r)
        out.append({"t": "   ".join(t.t.strip() for t in r), "k": round(min(2.0, max(0.8, h / max(1.0, tall))), 2),
                    **({"q": 1} if min(t.s for t in r) < 0.85 else {})})
    return out


# ================================================================== typing inside the picture itself ("same look")
def read_in_place(path: str, pno: int = 0, area: tuple | None = None, languages=None, quality: str = "fast", hint=None,
                  progress=None, stop=None) -> dict:
    """scan_edit.recognise for a picture on a page – with the table's lines taken out of the copy that is read, so a
    border beside a word isn't taken for a letter ("[tem", "loty"), and every cell's text compared with PP-OCR's reading.
    The PDF at `path` is a throw-away copy; the user's picture isn't touched."""
    np, cv2 = _np(), _cv2()
    import pymupdf as fitz

    from . import pdf_edit as pe
    from . import scan_edit
    texts, at, hor, ver = [], None, [], []
    try:
        doc = fitz.open(path)
        r = fitz.Rect(area)
        item = max((i for i in pe.images(doc, pno)), key=lambda i: (fitz.Rect(i.rect) & r).get_area() /
                   max(1.0, (fitz.Rect(i.rect) | r).get_area()))
        img = cv2.imdecode(np.frombuffer(pe.image_bytes(doc, item), np.uint8), cv2.IMREAD_COLOR)
        k = 2 if max(img.shape[:2]) < 1600 else 1
        big = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC) if k > 1 else img
        g = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
        ink = _ink(g)
        hor, ver = _rules(ink, g.shape)
        clean = _bare_of(big, ink, hor, ver) if hor or ver else big
        langs = [lg for lg in (languages or []) if lg != "auto"]
        if _use_ppocr(langs):
            texts = _find_texts(clean, langs, "")
        ok, png = cv2.imencode(".png", clean)
        if ok:
            pe._remove_one(doc, item)
            doc[pno].insert_image(fitz.Rect(item.rect), stream=png.tobytes(), keep_proportion=False)
            doc.save(path + ".bare.pdf")
            at = (fitz.Rect(item.rect) * doc[pno].rotation_matrix, clean.shape[1], clean.shape[0])
        doc.close()
    except Exception:  # noqa: BLE001 – (then it is read as it is)
        at = None
    use = path + ".bare.pdf" if at else path
    try:
        got = scan_edit.recognise(use, pno, area, languages, quality, hint=hint, progress=progress, stop=stop)
    finally:
        if at:
            import os
            try:
                os.remove(use)
            except OSError:
                pass
    if at and texts and got.get("lines"):
        _compare(got["lines"], texts, at)
    if at and got.get("lines") and hor and ver:
        _cells_of(got["lines"], hor, ver, at)
    return got


def _cells_of(lines: list[dict], hor, ver, at) -> None:
    """Between which of the table's lines each text stands, and to which side: a longer number grows into its own cell."""
    box, w, h = at
    kx, ky = w / box.width, h / box.height
    for ln in lines:
        if ln.get("path"):
            continue
        y = ((ln["base"] + ln["top"]) / 2 - box.y0) * ky
        x0, x1 = (ln["rect"][0] - box.x0) * kx, (ln["rect"][2] - box.x0) * kx
        xs = sorted(v.at(y) for v in ver if v.lo - 4 <= y <= v.hi + 4)
        left = max((x for x in xs if x <= x0 + 3), default=None)
        right = min((x for x in xs if x >= x1 - 3), default=None)
        if left is None or right is None:
            continue
        ln["cell"] = [box.x0 + left / kx, box.x0 + right / kx]
        a, b = x0 - left, right - x1
        ln["align"] = "center" if abs(a - b) < 0.16 * (right - left) and min(a, b) > 0.1 * (right - left) else \
            "right" if b < a else "left"


def _bare_of(pic, ink, hor, ver):
    """The picture without its ruled lines: each found line painted over with the colour beside it."""
    np, cv2 = _np(), _cv2()
    H, W = ink.shape
    mask = np.zeros_like(ink)
    for r in hor:
        t = int(max(3, r.thick + 2)) | 1
        cv2.line(mask, (int(r.lo), int(round(r.at(r.lo)))), (int(r.hi), int(round(r.at(r.hi)))), 255, t)
    for r in ver:
        t = int(max(3, r.thick + 2)) | 1
        cv2.line(mask, (int(round(r.at(r.lo))), int(r.lo)), (int(round(r.at(r.hi))), int(r.hi)), 255, t)
    paper = cv2.morphologyEx(pic, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    out = pic.copy()
    out[mask > 0] = paper[mask > 0]
    return out


def _compare(lines: list[dict], texts: list[_Text], at) -> None:
    """Where the second reader is sure and reads the same words a little differently, its spelling is taken – what the
    typing box shows; the picture's own pixels stay as they are until a word is changed."""
    import difflib
    box, w, h = at
    kx, ky = w / box.width, h / box.height
    for ln in lines:
        ws = ln.get("words") or []
        if not ws or ln.get("path"):
            continue
        x0, x1 = min(q["x"][0] for q in ws), max(q["x"][1] for q in ws)
        y = ((ln["base"] + ln["top"]) / 2 - box.y0) * ky
        a, b = (x0 - box.x0) * kx, (x1 - box.x0) * kx
        for t in texts:
            short = len(t.t) <= 4
            if t.box[1] <= y <= t.box[3] and t.s >= (0.85 if short else 0.93) and \
                    min(b, t.box[2]) - max(a, t.box[0]) > (0.3 if short else 0.7) * max(b - a, t.box[2] - t.box[0]):
                new, old = t.t.split(), [q["t"] for q in ws]
                near = difflib.SequenceMatcher(None, "".join(new), "".join(old)).ratio()
                if len(new) == len(old) and new != old and (near >= 0.5 or len(t.t) <= 4):     # (a lone "7" read as "vi")
                    for q, n in zip(ws, new):
                        q["t"] = n
                break
