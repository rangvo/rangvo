"""Phase 129 – read any page: where the text of a scan is, and in which script it is written.

Tesseract reads a decorated page badly: a border, a picture or a stamp is read as letters (~25 junk rows on the
owner's letter) and whole lines of the text are lost next to them. Measured on that page (23 Dec 2026): the page as
it is 8.2 s, 11 of 14 lines, ~25 junk rows – the same page with everything but its lines of text painted out 2.2 s,
14 of 14 lines, 0 junk.

* `find()` – the lines of text on a small copy of the page, with the line detector of PP-OCR (the 10 MB model inside
  rapidocr, on the processor; it finds lines in any script, it doesn't read them). Turned text (a stamp), text that
  stands up and curved text (a seal, a ribbon) are not lines that can be typed in: they stay picture.
* `only_text()` – the page with only those lines on it, the rest filled with the paper around them.
* `is_plain()` – nothing but text (and ruled lines) on the page: it is read as it is, as before.
* `headline_lines()` – lines with words that hang from a top line (Bengali, Hindi …): the script is seen in the
  picture, before anything is read – also when no language file for it is on the PC.
* `missed()` – lines that were found but came back empty from the reader.
* `split_joined()` – two words read as one ("তোরমাথায়") cut where the picture shows a clear gap.

Without the detector (the optional handwriting part isn't installed) `find()` gives None and the page is read as
before Phase 129.
"""
from __future__ import annotations

import math
import os
import statistics
import threading

DET_SIDE = 960           # the long side of the copy the lines are looked for on, at least …
DET_SCALE = 1.22         # … and at least this many pixels a point (A4: 1027; 6.5 pt print is still found)
TURNED = 4.0             # degrees off the page's own lean: turned text (a stamp)


class Found:
    """The lines of a page: upright boxes (x0, y0, x1, y1) in the picture's pixels, top to bottom; `left` = how many
    turned / standing texts were left out; `lean` = degrees the lines lean."""

    def __init__(self, boxes: list[tuple], left: int = 0, lean: float = 0.0, turned=()):
        self.boxes = boxes
        self.left = left
        self.lean = lean
        self.turned = list(turned)       # Phase 133A: the corners of the slanted ones (scan_curve reads them)


_session = None
_lock = threading.Lock()


def model_path() -> str:
    """The line detector's model file inside rapidocr ("" – not on this PC)."""
    import glob
    import importlib.util
    try:
        spec = importlib.util.find_spec("rapidocr")        # (looked up only: importing all of rapidocr takes ~1 s)
    except (ImportError, ValueError):
        spec = None
    for d in (spec.submodule_search_locations or []) if spec else []:
        got = sorted(glob.glob(os.path.join(glob.escape(d), "models", "*det*.onnx")))
        if got:
            return got[-1]
    return ""


def _get_session():
    global _session
    with _lock:
        if _session is None:
            path = model_path()
            if not path:
                return None
            import onnxruntime as ort
            opt = ort.SessionOptions()
            opt.log_severity_level = 3
            _session = ort.InferenceSession(path, opt, providers=["CPUExecutionProvider"])
        return _session


def _detect(bgr):
    """The detector's four-cornered boxes [[x, y] × 4: top-left, top-right, bottom-right, bottom-left] (None: it isn't
    there or didn't work). The same steps as rapidocr's own (limits 0.3 / 0.5, boxes grown by 1.6)."""
    import cv2
    import numpy as np
    try:
        ses = _get_session()
        if ses is None:
            return None
        h, w = bgr.shape[:2]
        k = max(1.0, min(736 / min(h, w), 2000 / max(h, w)))
        H, W = max(32, round(h * k / 32) * 32), max(32, round(w * k / 32) * 32)
        x = cv2.resize(bgr, (W, H)).astype(np.float32) / 127.5 - 1.0
        prob = ses.run(None, {ses.get_inputs()[0].name: x.transpose(2, 0, 1)[None]})[0][0, 0]
    except Exception:  # noqa: BLE001 – not installed / damaged: the page is read whole, as before
        return None
    seen = cv2.dilate((prob > 0.3).astype(np.uint8), np.ones((2, 2), np.uint8))
    out = []
    for c in cv2.findContours(seen, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0][:1500]:
        (cx, cy), (bw, bh), ang = cv2.minAreaRect(c)
        if min(bw, bh) < 2:
            continue
        x0, y0, cw, ch = cv2.boundingRect(c)
        m = np.zeros((ch, cw), np.uint8)
        cv2.fillPoly(m, [np.round(cv2.boxPoints(((cx - x0, cy - y0), (bw, bh), ang))).astype(np.int32)], 1)
        if cv2.mean(prob[y0:y0 + ch, x0:x0 + cw], m)[0] < 0.5:
            continue
        d = 1.6 * bw * bh / (2 * (bw + bh))
        pts = cv2.boxPoints(((cx, cy), (bw + 2 * d, bh + 2 * d), ang))
        pts = pts[np.argsort(pts[:, 0], kind="stable")]             # the two left corners, the two right ones
        left, right = pts[:2][np.argsort(pts[:2, 1])], pts[2:][np.argsort(pts[2:, 1])]
        out.append(np.float32([left[0], right[0], right[1], left[1]]) * (w / W, h / H))
    return out


def _side(p, q) -> float:
    return math.hypot(float(q[0] - p[0]), float(q[1] - p[1]))


def _angle(b) -> float:
    return math.degrees(math.atan2(float(b[1][1] - b[0][1]), float(b[1][0] - b[0][0])))


def find(rgb, z: float = 0.0) -> Found | None:
    """The lines of text in a picture (numpy RGB, `z` pixels a point). None: the detector isn't there, or the page
    lies on its side."""
    import cv2
    h, w = rgb.shape[:2]
    k = min(1.0, max(DET_SIDE / max(h, w), min(DET_SCALE / z, 2000 / max(h, w)) if z else 0.0))
    small = rgb if k == 1.0 else cv2.resize(rgb, (max(1, round(w * k)), max(1, round(h * k))),
                                            interpolation=cv2.INTER_AREA)
    quads = _detect(small[:, :, ::-1].copy())
    if quads is None:
        return None
    items = []                                              # (width, height, angle, upright box)
    for b in quads:
        bw = (_side(b[0], b[1]) + _side(b[3], b[2])) / 2
        bh = (_side(b[0], b[3]) + _side(b[1], b[2])) / 2
        xs, ys = [float(p[0]) / k for p in b], [float(p[1]) / k for p in b]
        items.append((bw / k, bh / k, _angle(b), (max(0.0, min(xs)), max(0.0, min(ys)),
                                                 min(float(w), max(xs)), min(float(h), max(ys)))))
    if not items:
        return Found([])
    long_ = [it for it in items if it[0] >= 3 * it[1]]
    standing = [it for it in items if it[1] >= 2.5 * it[0]]
    if len(standing) > 2 * max(1, len(long_)):
        return None                                         # a page on its side: not for this
    lean = _median([(it[2], it[0]) for it in long_]) if long_ else 0.0      # (a page scanned a little crooked)
    usual = statistics.median(it[1] for it in (long_ or items))
    boxes, left, turned = [], 0, []
    for (bw, bh, ang, box), quad in zip(items, quads):
        # a short box's angle is known less well (a pixel up or down over a small width)
        if abs(ang - lean) > TURNED + math.degrees(math.atan2(0.2 * bh, max(1.0, bw))):
            left += 1
            turned.append([(float(p[0]) / k, float(p[1]) / k) for p in quad])
        elif bh > 1.6 * bw and bh > 1.6 * usual:            # (a lone "1" is tall too, but no taller than a line)
            left += 1
        else:
            boxes.append(box)
    boxes = [b for b in boxes if not _is_border(rgb, b)]
    boxes.sort(key=lambda b: ((b[1] + b[3]) / 2, b[0]))
    return Found(boxes, left, lean, turned)


def _is_border(rgb, box) -> bool:
    """A stretch of a woven border taken for a line of text (Phase 133A: read as "RE SE BE LL"): a filled band without
    paper in it whose picture repeats itself. Measured: borders 0.64-0.82, lines of text up to 0.58."""
    import cv2
    import numpy as np
    x0, y0, x1, y1 = (max(0, int(v)) for v in box)
    piece = rgb[y0:y1, x0:x1]
    tall, h = piece.shape[0], 24
    if tall < 4 or piece.shape[1] < 4 * tall:
        return False
    g = cv2.cvtColor(cv2.resize(piece, (round(piece.shape[1] * h / tall), h), interpolation=cv2.INTER_AREA),
                     cv2.COLOR_RGB2GRAY).astype(np.float32)
    paper = float(np.percentile(rgb[::16, ::16].mean(axis=2), 80))
    if float((g > paper - 40).mean()) > 0.3:
        return False
    for lag in range(h // 3, min(3 * h, g.shape[1] // 2)):
        a, b = g[:, :-lag] - g[:, :-lag].mean(), g[:, lag:] - g[:, lag:].mean()
        if float((a * b).sum()) >= 0.62 * float(np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6):
            return True
    return False


def _median(pairs: list[tuple[float, float]]) -> float:
    pairs = sorted(pairs)
    total, acc = sum(w for _v, w in pairs), 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2:
            return v
    return 0.0


# ------------------------------------------------------------------ the page with only its text
def _padded(box, w: int, h: int, k: float = 1.0) -> tuple[int, int, int, int]:
    """A line's box in the pixels of a picture `k` times as big, with a little paper around it (a vowel sign above,
    a tail below)."""
    x0, y0, x1, y1 = (v * k for v in box)
    py, px = 0.14 * (y1 - y0), 0.25 * (y1 - y0)
    return max(0, int(x0 - px)), max(0, int(y0 - py)), min(w, math.ceil(x1 + px)), min(h, math.ceil(y1 + py))


def _mask(boxes, w: int, h: int, k: float = 1.0):
    import numpy as np
    m = np.zeros((h, w), np.uint8)
    for b in boxes:
        x0, y0, x1, y1 = _padded(b, w, h, k)
        m[y0:y1, x0:x1] = 1
    return m


def is_plain(rgb, boxes) -> bool:
    """Only text on this page, not even a ruled line: there is nothing to leave out and it is read as it is. (The
    frames of a small table made the reader lose all of its 27 cells – painted out it reads every one.)"""
    import cv2
    import numpy as np
    h, w = rgb.shape[:2]
    k = min(1.0, 1000 / max(h, w))
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    if k < 1.0:
        g = cv2.resize(g, (max(1, round(w * k)), max(1, round(h * k))), interpolation=cv2.INTER_AREA)
    H, W = g.shape
    paper = cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))        # (shade isn't ink)
    ink = ((paper.astype(np.int16) - g) > 40).astype(np.uint8)
    ink |= cv2.morphologyEx((g < 110).astype(np.uint8), cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))   # (a dark area)
    text = _mask(boxes, W, H, k)
    return int((ink & (1 - text)).sum()) <= max(20, 0.01 * int((ink & text).sum()))


def only_text(rgb, boxes, k: float = 1.0):
    """The picture (`k` times the size the boxes were found at) with only the lines in `boxes` on it: everything
    else gets the colour of the paper around the nearest line, so no edge shows on a shaded page."""
    import cv2
    import numpy as np
    h, w = rgb.shape[:2]
    if not boxes:
        return rgb
    f = 1 / 16
    sw, sh = max(1, round(w * f)), max(1, round(h * f))
    lights, spots = [], []
    for b in boxes:
        x0, y0, x1, y1 = _padded(b, w, h, k)
        piece = rgb[y0:y1:2, x0:x1:2].reshape(-1, 3)
        if not len(piece):
            continue
        lum = piece.sum(axis=1)
        lights.append(np.median(piece[lum >= np.percentile(lum, 60)], axis=0))
        spots.append(((x0 + x1) / 2 * f, (y0 + y1) / 2 * f, max(1.0, (x1 - x0) / 2 * f), max(1.0, (y1 - y0) / 2 * f)))
    usual = float(np.median([c.sum() for c in lights]))
    keep = [i for i, c in enumerate(lights) if c.sum() > 0.7 * usual]       # (white text on a dark band: not its colour)
    small = np.empty((sh, sw, 3), np.uint8)
    small[:] = np.median([lights[i] for i in keep], axis=0)
    seeds = np.ones((sh, sw), np.uint8)
    for i in keep:
        cx, cy, rx, ry = spots[i]
        a, b_, c, d = int(max(0, cx - rx)), int(max(0, cy - ry)), int(min(sw, cx + rx + 1)), int(min(sh, cy + ry + 1))
        seeds[b_:d, a:c] = 0
        small[b_:d, a:c] = lights[i]
    if keep and (seeds == 0).any():
        _d, lab = cv2.distanceTransformWithLabels(seeds, cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
        ys, xs = np.nonzero(seeds == 0)
        look = np.zeros((int(lab.max()) + 1, 3), np.uint8)
        look[lab[ys, xs]] = small[ys, xs]
        small = cv2.GaussianBlur(look[lab], (0, 0), 6)
    out = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    for b in boxes:
        x0, y0, x1, y1 = _padded(b, w, h, k)
        out[y0:y1, x0:x1] = rgb[y0:y1, x0:x1]
    return out


# ------------------------------------------------------------------ the script, seen in the picture
def _crop(gray, box, lean: float = 0.0):
    """(a line's own picture, where it starts) – a leaning line is set level, so its top line is one row."""
    import cv2
    import numpy as np
    x0, y0, x1, y1 = max(0, int(box[0])), max(0, int(box[1])), int(box[2]), int(box[3])
    g = gray[y0:y1, x0:x1]
    if abs(lean) >= 0.3 and g.size:
        t = math.tan(math.radians(lean))
        m = np.float32([[1, 0, 0], [-t, 1, t * g.shape[1] / 2]])
        g = cv2.warpAffine(g, m, (g.shape[1], g.shape[0]), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return g, x0, y0


def _ink_columns(g):
    import cv2
    return cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1].any(axis=0)


def _runs(cols) -> list[tuple[int, int]]:
    """Stretches of ink in a row of columns: [(from, to)]."""
    import numpy as np
    edge = np.flatnonzero(np.diff(np.concatenate(([0], cols.astype(np.int8), [0]))))
    return list(zip(edge[::2].tolist(), edge[1::2].tolist()))


def _pieces(g, gap: float) -> list[tuple[int, int]]:
    """The words of a line's picture: stretches of ink between gaps of at least `gap` × its height."""
    if g.size == 0 or g.shape[0] < 6 or g.shape[1] < 4:
        return []
    least = max(2, gap * g.shape[0])
    out: list[list[int]] = []
    for a, b in _runs(_ink_columns(g)):
        if out and a - out[-1][1] < least:
            out[-1][1] = b
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def headline_lines(gray, found: Found) -> list[tuple[int, tuple]]:
    """[(how many words hang from a top line, the box around the first ones of them)] – Bengali, Hindi and their
    sisters, also a word or two inside an English line; top to bottom."""
    from .ocr import has_headline
    out = []
    for b in found.boxes:
        g, x, _y = _crop(gray, b, found.lean)
        runs: list[list[int]] = []                          # neighbours in one go: (count, from, to)
        for s, e in _pieces(g, 0.08):
            if e - s >= 0.9 * g.shape[0] and has_headline(g[:, s:e]):
                if runs and s - runs[-1][2] < g.shape[0]:
                    runs[-1][0] += 1
                    runs[-1][2] = e
                else:
                    runs.append([1, s, e])
        if runs:
            _n, s, e = max(runs)
            e = min(e, s + 12 * g.shape[0])                 # (enough to tell the language)
            out.append((sum(r[0] for r in runs), (x + s, b[1], x + e, b[3])))
    return out


def _only_line(g, light: int, top: float, low: float):
    """A line's strip without what only reaches in from above and below – a ruled line, the rim of a stamp, slices of the next
    line. (With those in it the reader gave nothing at all for "সম্মানীয় দাদা" under a stamp, and the line was lost.)"""
    import cv2
    import numpy as np
    h, w = g.shape
    ink = (g < light - 45).astype(np.uint8)
    n, lab, st, _c = cv2.connectedComponentsWithStats(ink, connectivity=8)
    mid0, mid1 = top + 0.3 * (low - top), low - 0.3 * (low - top)
    away = np.zeros(n, bool)
    for i in range(1, n):
        x, y, ww, hh, _n = (int(v) for v in st[i])
        edge = y <= 1 or y + hh >= h - 1
        outside = y + hh <= mid0 or y >= mid1                 # (nothing of it in the middle of the line)
        rule = ww > 0.6 * w and hh < 0.12 * h
        away[i] = outside and (edge or rule)
    if not away.any():
        return g
    gone = cv2.dilate(away[lab].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    gone &= ~(((lab > 0) & ~away[lab]) > 0)
    out = g.copy()
    out[gone] = light
    return out


def alone(gray, box, pad: int = 24, part: bool = False):
    """(a line on paper of its own, x and y to take off a place in it) – for reading it by itself. The frame is the
    line's plain paper colour: its edge drawn on outwards made streaks the reader took for letters. `part`: a word or
    a piece of one – nothing beside it is taken along (slices of its neighbours made the reader give nothing)."""
    import cv2
    import numpy as np
    x0, y0, x1, y1 = _padded(box, gray.shape[1], gray.shape[0])
    if part:
        x0, x1 = max(0, int(box[0])), min(gray.shape[1], math.ceil(box[2]))
    g = gray[y0:y1, x0:x1]
    light = int(np.percentile(g, 80))
    if light < 110 or np.mean(g > (int(g.max()) + int(g.min())) / 2) < 0.4:      # light letters on a dark band
        g = 255 - g
        light = int(np.percentile(g, 80))
    if not part:
        g = _only_line(g, light, box[1] - y0, box[3] - y0)
    return cv2.copyMakeBorder(g, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=light), pad - x0, pad - y0


# ------------------------------------------------------------------ after the reading
def belongs(word, box) -> bool:
    """This word belongs to this line (its middle lies in it)."""
    return box[1] <= (word[1] + word[3]) / 2 <= box[3] and box[0] - 4 <= (word[0] + word[2]) / 2 <= box[2] + 4


def _covered(s: float, e: float, spans) -> float:
    got, at = 0.0, s
    for x0, x1 in sorted(spans):
        a, b = max(at, x0), min(e, x1)
        if b > a:
            got += b - a
            at = b
    return got


def missed(gray, found: Found, words) -> list[tuple]:
    """Lines that were found but that the reader gave back empty, or with less than half of their ink read."""
    out = []
    for b in found.boxes:
        g, x, _y = _crop(gray, b, found.lean)
        pieces = [(s + x, e + x) for s, e in _pieces(g, 0.18)]
        ink = sum(e - s for s, e in pieces)
        if ink < 0.3 * g.shape[0]:
            continue
        mine = [(w[0], w[2]) for w in words if belongs(w, b) and any(c.isalnum() for c in w[4])]
        if sum(_covered(s, e, mine) for s, e in pieces) < 0.5 * ink:
            out.append(b)
    return out


def is_ornament(token: str) -> bool:
    """A border read as letters ("RAAAAAAAAAGAC…", "0.0.0.0,0.0,0…"): one very long "word", mostly one letter. (Dotted
    leaders "……" and long numbers with spaces are none.)"""
    if len(token) < 20:
        return False
    top = max(set(token), key=token.count)
    return top.isalnum() and token.count(top) >= 0.28 * len(token)


def _starts(t: str, i: int) -> bool:
    """A word can begin at letter i: not on a vowel sign, a halant or a mark, and not right after a halant."""
    import unicodedata
    return 0 < i < len(t) and unicodedata.category(t[i])[0] in "LN" and \
        unicodedata.normalize("NFD", t[i - 1])[-1] not in "\u094d\u09cd\u0a4d"


def cut_at(text: str, left: str, right: str, share: float) -> int | None:
    """Where to cut a joined word, from what its two halves read as by themselves (their letters may differ a little
    from the word's own – those are kept) – None when the halves don't look like this word."""
    import difflib
    best = None
    for i in range(1, len(text)):
        if not _starts(text, i):
            continue
        same = (difflib.SequenceMatcher(None, text[:i], left, autojunk=False).ratio() * i +
                difflib.SequenceMatcher(None, text[i:], right, autojunk=False).ratio() * (len(text) - i)) / len(text)
        same -= 0.1 * abs(i / len(text) - share)
        if best is None or same > best[0]:
            best = (same, i)
    return best[1] if best is not None and best[0] >= 0.7 else None


def _width(t: str) -> float:
    """About how wide a Bengali / Hindi text is, in letters: signs above and below take no room, those beside half."""
    import unicodedata
    return sum(0.0 if unicodedata.category(c) == "Mn" else 0.5 if unicodedata.category(c) == "Mc" else 1.0 for c in t) or 1.0


def cut_near(text: str, share: float, known=None) -> int | None:
    """Where to cut a joined word when its halves can't be read by themselves: the place nearest to the gap (`share` of
    its width) – two real words of the language first."""
    at = [(abs(_width(text[:i]) / _width(text) - share), i) for i in range(1, len(text)) if _starts(text, i)]
    near = sorted(p for p in at if p[0] <= 0.16)
    if known is not None:
        for _d, i in near:
            if known(text[:i]) and known(text[i:]):
                return i
    return near[0][1] if near and near[0][0] <= 0.1 else None


def _two_words(text: str, share: float, known) -> int | None:
    """The place at the gap where this is two real words of the language (three letters or more each way), or None."""
    for i in range(3, len(text) - 2):
        if _starts(text, i) and abs(_width(text[:i]) / _width(text) - share) <= 0.1 and known(text[:i]) and known(text[i:]):
            return i
    return None


def split_joined(gray, found: Found, words: list[tuple], read, known=None, most: int = 80) -> list[tuple]:
    """Words of a script without spaces of its own in the reading (Bengali, Hindi …) that came out joined, cut where
    the picture shows a gap as wide as between the line's other words. `read(box) -> text` reads a part by itself;
    `known(word)`: a real word of the language is never cut."""
    out, reads = [], 0
    for b in found.boxes:
        mine = sorted((w for w in words if belongs(w, b)), key=lambda w: w[0])
        if not any(_indic(w[4]) for w in mine):
            continue
        g, x, _y = _crop(gray, b, found.lean)
        if g.shape[0] < 8 or g.shape[1] < 8:
            continue
        runs = _runs(_ink_columns(g))
        gaps = [(a[1] + x, b_[0] + x) for a, b_ in zip(runs, runs[1:])]
        between = [e - s for s, e in gaps for p, q in zip(mine, mine[1:])
                   if s <= q[0] + 2 and e >= p[2] - 2 and p[2] <= q[0] + 0.2 * g.shape[0]]
        least = max(3.0, 0.08 * g.shape[0], 0.65 * statistics.median(between) if between else 0.12 * g.shape[0])
        for w in mine:
            t = w[4]
            if _indic(t) < 4 or reads >= most:
                continue
            edge = 0.35 * g.shape[0]
            seen = [(s, e) for s, e in gaps if e - s >= 0.03 * g.shape[0] and s >= w[0] + edge and e <= w[2] - edge]
            if not seen or (known is not None and known(t)):
                continue
            # (letters of two words can stand 4 pixels apart: a gap that small counts only between two real words of
            #  the language, exactly there)
            cuts = [(s, e) for s, e in seen if e - s >= least or known is not None and _two_words(
                t, (s - w[0]) / max(1.0, w[2] - w[0]), known)]
            parts, rest = [], w
            for s, e in cuts:
                a, c = (rest[0], b[1], s, b[3]), (e, b[1], rest[2], b[3])
                share = (s - rest[0]) / max(1.0, rest[2] - rest[0])
                left, right = read(a), read(c)
                reads += 2
                i = None
                if _indic(left) >= 2 and _indic(right):
                    i = cut_at(rest[4], left.replace(" ", ""), right.replace(" ", ""), share)
                if i is None and known is not None:
                    i = _two_words(rest[4], share, known)
                if i is None and between and e - s >= 0.75 * statistics.median(between):       # (a gap like the others)
                    i = cut_near(rest[4], share, known)
                if i is None:
                    continue
                parts.append((rest[0], rest[1], s, rest[3], rest[4][:i]) + tuple(rest[5:]))
                rest = (e, rest[1], rest[2], rest[3], rest[4][i:]) + tuple(rest[5:])
            if parts:
                out.append((w, [*parts, rest]))
    if not out:
        return words
    new = {id(w): p for w, p in out}
    return [q for w in words for q in new.get(id(w), [w])]


def _indic(t: str) -> int:
    return sum(1 for c in t if "\u0900" <= c <= "\u0dff")
