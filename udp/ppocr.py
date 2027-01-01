"""Phase 75 – PaddleOCR (PP-OCR, through RapidOCR + ONNX Runtime) for *printed* text too, and the long-line fix.

Measured before building (7 Nov 2026, English pages in six qualities, share of words read right):

    page                        Tesseract   PP-OCR (with the long-line fix)
    clean scan                  100 %       100 %
    low resolution (100 dpi)     97 %       100 %
    noisy grey paper            100 %       100 %
    phone photo (tilted, shade)  55 %       100 %
    faint print                 100 %       100 %
    blurred print                99 %        95 %

PP-OCR is ~6× slower. So Tesseract stays the first reader; **Auto** (ocr.py) lets PP-OCR read a page too only when
Tesseract's reading looks poor (too few real words), and keeps the better one.

**The long-line fix** (also for the handwriting reader, which used PP-OCR before): the recogniser squeezes a line
into a fixed height; a very long line (wider than ~18 × its height) can come out as junk – a printed line "Invoice No.
INV-0042 / Ref: 7781-B. Contact: support@example.com, +91 98300 12345." came back as "1v 0 + dss :0 - . / 0 0. 005."
(score 0.57), while each half alone was read perfectly. A long line the engine is unsure of is now read again in
pieces cut at the gaps between words, and the piece reading is kept when the engine is surer of it.

PP-OCRv6 (the model inside rapidocr 3.9) reads English, the Latin-script languages, Chinese and Japanese – not Hindi,
Bengali or other Indian scripts (Tesseract stays for those; the AI reader for handwriting).
"""
from __future__ import annotations

MAX_RATIO = 18.0           # a line wider than this × its height is read again in pieces when unsure
REREAD_BELOW = 0.90        # … unsure = the engine's score for the whole line is below this

# the Tesseract language codes PP-OCRv6's model reads (rapidocr's ppocrv6_langs)
LANGS = {"eng", "fra", "deu", "ita", "spa", "por", "nld", "pol", "tur", "ind", "ces", "dan", "fin", "hun", "ron",
         "swe", "nor", "slk", "slv", "hrv", "est", "lav", "lit", "cat", "glg", "eus", "isl", "gle", "cym", "afr",
         "msa", "mlt", "sqi", "swa", "tgl", "vie", "aze", "uzb", "bos", "lat", "ltz", "oci", "srp_latn",
         "chi_sim", "chi_tra", "jpn"}


def available() -> bool:
    from .handwriting import available as hw
    return hw()


def covers(langs) -> bool:
    """PP-OCR can read every one of these languages."""
    langs = list(langs or ["eng"])
    return bool(langs) and all(lg in LANGS for lg in langs)


def usable(langs) -> bool:
    return covers(langs) and available()


# ------------------------------------------------------------------ the long-line fix
def _order(pts):
    """Four corner points as top-left, top-right, bottom-right, bottom-left (as the engine gives them)."""
    import numpy as np
    return np.asarray(pts, dtype="float32").reshape(4, 2)


def crop_line(img, pts):
    """The line straightened out of the picture (any slant)."""
    import cv2
    import numpy as np
    p = _order(pts)
    w = int(max(np.linalg.norm(p[0] - p[1]), np.linalg.norm(p[2] - p[3])))
    h = int(max(np.linalg.norm(p[0] - p[3]), np.linalg.norm(p[1] - p[2])))
    if w < 2 or h < 2:
        return None
    dst = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype="float32")
    m = cv2.getPerspectiveTransform(p, dst)
    return cv2.warpPerspective(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_CUBIC)


def cuts(crop, ratio: float = MAX_RATIO) -> list[int]:
    """Where to cut a long line: at the middle of the widest gap between words in each stretch of ~ratio × height
    (never through ink when a gap is there)."""
    import cv2
    h, w = crop.shape[:2]
    if w <= h * ratio:
        return []
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    thr = (int(g.max()) + int(g.min())) // 2
    ink = (g < min(200, thr)).sum(axis=0) > 0
    out, start = [], 0
    while w - start > h * ratio:
        lo, hi = start + int(h * ratio * 0.45), min(w - 1, start + int(h * ratio))
        best, run = None, 0
        for x in range(lo, hi):
            if not ink[x]:
                run += 1
                if best is None or run > best[0]:
                    best = (run, x - run // 2)
            else:
                run = 0
        cut = best[1] if best and best[0] >= max(2, h // 10) else hi
        if cut <= start:
            break
        out.append(cut)
        start = cut
    return out


def reread(eng, img, pts, text: str, score: float):
    """Read a long, doubtful line again in pieces. Returns (text, score, [(token, score, fraction from, to)]) – or
    None when the pieces don't read better."""
    crop = crop_line(img, pts)
    if crop is None:
        return None
    xs = cuts(crop)
    if not xs:
        return None
    w = crop.shape[1]
    bounds = [0, *xs, w]
    parts, total, weight = [], 0.0, 0
    for a, b in zip(bounds, bounds[1:]):
        piece = crop[:, a:b]
        r = eng(piece, use_det=False, use_cls=False, use_rec=True)
        t = (r.txts[0] if r is not None and r.txts else "").strip()
        s = float(r.scores[0]) if r is not None and r.scores else 0.0
        if t:
            parts.append((t, s, a / w, b / w))
            total += s * len(t)
            weight += len(t)
    if not weight:
        return None
    new = total / weight
    if new <= score:
        return None
    words = []
    for t, s, f0, f1 in parts:                      # each piece's words share its width by their lengths
        toks = t.split()
        n = sum(len(x) + 1 for x in toks) or 1
        pos = f0
        for tok in toks:
            step = (f1 - f0) * (len(tok) + 1) / n
            words.append((tok, s, pos, pos + step))
            pos += step
    return " ".join(p[0] for p in parts), new, words


def box_part(pts, f0: float, f1: float) -> tuple:
    """The upright box of the part of a line's quadrilateral from fraction f0 to f1 of its length."""
    p = _order(pts)
    top0, top1 = p[0] + (p[1] - p[0]) * f0, p[0] + (p[1] - p[0]) * f1
    bot0, bot1 = p[3] + (p[2] - p[3]) * f0, p[3] + (p[2] - p[3]) * f1
    xs = [top0[0], top1[0], bot0[0], bot1[0]]
    ys = [top0[1], top1[1], bot0[1], bot1[1]]
    return float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))


# ------------------------------------------------------------------ spaces the engine left out (Phase 132)
def _gaps(crop) -> tuple[list[tuple[int, int]], int]:
    """The blank stretches between the ink of a straightened line, left to right: ([(from, to)], number of columns)."""
    import cv2
    import numpy as np
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    h, w = g.shape
    k = max(3, h // 2) | 1
    paper = cv2.GaussianBlur(cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8)), (0, 0), h / 4)
    ink = g < 0.72 * paper                                   # (measured against the paper beside it: a photo is shaded)
    cols = ink[int(h * 0.12):int(h * 0.92)].any(axis=0)       # (not the edges: a neighbour line's tails)
    edge = np.flatnonzero(np.diff(np.concatenate(([0], cols.astype(np.int8), [0]))))
    return list(zip(edge[1:-1:2].tolist(), edge[2::2].tolist())), w


def word_gaps(gaps: list[tuple[int, int]], height: int) -> list[tuple[int, int]]:
    """The gaps that are spaces between words – only when the line leaves no doubt: they are clearly wider than every
    gap between letters. Handwriting and spaced-out headings have no such step: [] = leave the reading alone."""
    if len(gaps) < 8:
        return []
    width = sorted(b - a for a, b in gaps)
    least = max(2.0 * width[len(width) // 2], 0.16 * height)
    wide = [g for g in gaps if g[1] - g[0] >= least]
    rest = [x for x in width if x < least]
    if not wide or not rest or min(b - a for a, b in wide) < 1.4 * rest[-1]:
        return []
    return wide


def _cut_at(token: str, gaps, gap, x0: float, x1: float) -> int:
    """Before which letter of the token this gap stands (0 = can't be told)."""
    inside = [g for g in gaps if x0 < (g[0] + g[1]) / 2 < x1]
    if len(inside) + 1 == len(token):                        # every letter stands alone: counted
        i = inside.index(gap) + 1
        # (never before a full stop, and never inside an address – "example.com" in letters of one width)
        address = "@" in token or "/" in token or token.lower().startswith("www.")
        ok = (token[i].isalnum() or token[i] in "+(") and not (address and token[i - 1] == "." and token[i].islower())
        return i if ok else 0
    at = ((gap[0] + gap[1]) / 2 - x0) / max(1.0, x1 - x0) * len(token)
    near = [i for i in range(1, len(token)) if token[i - 1] in ".,;:!?)" and (token[i].isalnum() or token[i] in "+(")
            and abs(i - at) <= 2.0 and not (token[i - 1] == "." and token[i].islower())]
    # (else only after a punctuation mark at that place)
    return min(near, key=lambda i: abs(i - at)) if near else 0


def missing_spaces(img, pts, text: str, words: list[tuple]) -> list[tuple] | None:
    """The engine sometimes leaves out a space after a full stop, colon or comma ("7781-B.Contact:"). Where the picture
    shows a word's gap inside a word, the word is divided there. words = [(text, fraction from, to)] of the line;
    returns [(index of the word, text, from, to)] with the new words – None when nothing is missing."""
    said = len(text.split())
    if "".join(text.split()) != "".join(t for t, _a, _b in words) or not any(len(t) > 3 for t in text.split()):
        return None                                          # (the engine's words aren't this text: left alone)
    crop = crop_line(img, pts)
    if crop is None or crop.shape[0] < 8:
        return None
    gaps, w = _gaps(crop)
    wide = word_gaps(gaps, crop.shape[0])
    if len(wide) + 1 <= said or len(words) > len(wide) + 1:  # (as many gaps as the reading has spaces: all there)
        return None
    out = []
    for n, (word, f0, f1) in enumerate(words):
        x0, x1, start, left = f0 * w, f1 * w, 0, f0
        for g in wide:
            if g[0] < x0 + 0.2 * crop.shape[0] or g[1] > x1 - 0.2 * crop.shape[0]:
                continue                                     # (the gap beside the word, not inside it)
            i = _cut_at(word, gaps, g, x0, x1)
            if i > start:
                out.append((n, word[start:i], left, g[0] / w))
                start, left = i, g[1] / w
        out.append((n, word[start:], left, f1))
    return out if len(out) > said else None


def is_long(pts) -> bool:
    import numpy as np
    p = _order(pts)
    w = max(np.linalg.norm(p[0] - p[1]), np.linalg.norm(p[2] - p[3]))
    h = max(np.linalg.norm(p[0] - p[3]), np.linalg.norm(p[1] - p[2])) or 1
    return w > h * MAX_RATIO


# ------------------------------------------------------------------ reading a picture of print
def read(img_bgr, spell: bool = True):
    """Lines of printed text in a picture (numpy BGR) – the handwriting reader's pipeline (which also tries a page
    that reads badly turned), with the long-line fix. Returns (lines, turn)."""
    from . import handwriting
    return handwriting.recognise(img_bgr, spell=spell, turns=True)
