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
