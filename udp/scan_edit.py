"""Editing the text of scanned pages and of pictures (Phase 28).

A scanned page is one big picture: there is no text in it to edit. "Make the text editable" reads the page (or
one picture) with the Tesseract engine that is built into PyMuPDF – the same free, offline engine as the OCR
tool – and remembers every line it found: its words and where each word sits, the size, the font it looks
like (Arial, Times New Roman or Courier New), the ink and paper colours and which words are bold.

Editing a recognised line changes as little of the picture as possible:

* words before the first change are not touched at all (every pixel stays);
* unchanged words after it keep their own pixels – they are only moved sideways, never re-typed, so a word the
  OCR misread can't become wrong on the page;
* only the words you typed are written – as real text, in the matched font, size and ink colour, on the line's
  own baseline;
* the old ink under the moved / changed part is painted out with the paper around it (OpenCV inpainting, so
  paper texture and shading stay; a flat paper colour when OpenCV isn't there).

Blurry or small text: a blurry or poorly read page is also read enlarged 1.5x and with more contrast, and the
reading with the most real words wins (English words are checked against pyspellchecker's dictionary).
Sharpening and black-and-white cleaning were measured too and made Tesseract worse, so they aren't used.
Honest limit: on a very blurry 80-dpi copy about half of the words are read right – the words you don't
touch stay pixel-perfect anyway, but check the words you change.

What was recognised is kept inside the PDF (a private key on the page, compressed JSON), so undo / redo and
reopening the saved file keep it – nothing has to be read twice.

Coordinates in the stored lines are those of the page as it is shown (rotated pages included); `blocks()`
turns them into the unrotated coordinates the rest of the editor uses.
"""
from __future__ import annotations

import base64
import json
import math
import re
import statistics
import threading
import time
import zlib

import pymupdf as fitz

KEY = "UDPScanText"
VERSION = 1
# (font name used when writing, PyMuPDF base font with the same metrics, serif, mono)
FONTS = (("Arial", "helv", False, False), ("Times New Roman", "tiro", True, False),
         ("Courier New", "cour", False, True))
last_font_scores: list = []     # Phase 104: the last page's font comparison (best first) – for checking
last_route = ""          # how the last replace() changed the picture: "in place" | "covered" (see _bake)
_CAP = {"helv": 0.718, "tiro": 0.662, "cour": 0.571}          # capital-letter height / font size
_XH = {"helv": 0.519, "tiro": 0.448, "cour": 0.423}           # x-height / font size


# ================================================================== what is stored in the page
def load(doc: fitz.Document, pno: int) -> list[dict]:
    """The recognised lines of a page ([] when the page was never read, or was turned since)."""
    try:
        page = doc[pno]
        typ, val = doc.xref_get_key(page.xref, KEY)
        if typ != "string" or not val:
            return []
        data = json.loads(zlib.decompress(base64.b64decode(val)).decode("utf-8"))
    except Exception:  # noqa: BLE001  (a damaged key: as if never read)
        return []
    if data.get("v") != VERSION or data.get("rot", 0) != page.rotation:
        return []
    return data.get("lines", [])


def save_lines(doc: fitz.Document, pno: int, lines: list[dict]) -> None:
    page = doc[pno]
    if not lines:
        doc.xref_set_key(page.xref, KEY, "null")
        return
    raw = json.dumps({"v": VERSION, "rot": page.rotation, "lines": lines}, separators=(",", ":"))
    doc.xref_set_key(page.xref, KEY, "(" + base64.b64encode(zlib.compress(raw.encode("utf-8"), 9)).decode() + ")")


def has_lines(doc: fitz.Document, pno: int) -> bool:
    return bool(load(doc, pno))


def add_lines(doc: fitz.Document, pno: int, found: dict) -> int:
    """Keep what recognise() found. Lines read earlier in the same area are replaced. Returns the line count."""
    page = doc[pno]
    if found.get("rot", 0) != page.rotation:
        raise ValueError("The page was turned while it was being read – read it again")
    area = fitz.Rect(found["area"])
    old = [ln for ln in load(doc, pno) if not fitz.Rect(ln["rect"]).intersects(area)]
    nxt = max((ln["id"] for ln in old), default=0) + 1
    new = []
    for ln in found["lines"]:
        new.append({**ln, "id": nxt})
        nxt += 1
    save_lines(doc, pno, old + new)
    return len(new)


def forget(doc: fitz.Document, pno: int) -> None:
    save_lines(doc, pno, [])


# ================================================================== which pages are scans
def _visible_chars(page: fitz.Page) -> int:
    n = 0
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            for s in ln["spans"]:
                if s.get("alpha", 255) and s["text"].strip():
                    n += len(s["text"].strip())
    return n


def is_scanned_page(doc: fitz.Document, pno: int) -> bool:
    """A page that is (mostly) one picture with no visible text – a scan or a photo. Invisible OCR text (a
    "searchable" scan) doesn't count: it can't be edited where you see it."""
    page = doc[pno]
    if _visible_chars(page) > 30:
        return False
    area = abs(page.rect)
    for info in page.get_image_info():
        r = fitz.Rect(info["bbox"]) & page.rect if info.get("bbox") else fitz.Rect()
        if abs(r) > 0.45 * area:
            return True
    return False


def lean_of(doc: fitz.Document, pno: int) -> float:
    """Phase 91: how many degrees the lines of a scanned page lean (0 below 0.4° or when unsure)."""
    try:
        import numpy as np
        from .docscan import skew_angle
    except ImportError:
        return 0.0
    pix = doc[pno].get_pixmap(dpi=110, colorspace=fitz.csGRAY, alpha=False)
    a = skew_angle(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width))
    return float(a) if abs(a) >= 0.4 else 0.0


def straighten_page(doc: fitz.Document, pno: int) -> float:
    """Phase 91: a leaning scanned page set straight, in place, before its text is recognised for editing (lines
    that lean can't be edited word by word). The page becomes its own picture, levelled, at the scan's resolution
    (at most 300 dpi); notes and links on it stay. Returns the angle it leant (0: nothing done – a straight page,
    or a page turned by its /Rotate, which is left as it is)."""
    from .ocr import straightened
    page = doc[pno]
    if page.rotation or not lean_of(doc, pno):
        return 0.0
    z = max(150 / 72, min(picture_zoom(page, page.rect), 300 / 72))
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csRGB)
    fixed, a = straightened(pix)
    if not a:
        return 0.0
    forget(doc, pno)
    for xref in page.get_contents():
        doc.update_stream(xref, b"")
    page.insert_image(page.rect, pixmap=fixed)
    return a


def picture_zoom(page: fitz.Page, area: fitz.Rect) -> float:
    """Pixels per point of the sharpest picture under an area (unrotated coordinates) – the scan's own
    resolution; 300 dpi when there is none."""
    best = 0.0
    for info in page.get_image_info():
        r = fitz.Rect(info.get("bbox") or (0, 0, 0, 0))
        if r.is_empty or not r.intersects(area) or not info.get("width"):
            continue
        best = max(best, info["width"] / max(1.0, r.width), info["height"] / max(1.0, r.height))
    return best or 300 / 72


# ================================================================== reading (runs in the helper process)
def _np():
    import numpy as np
    return np


def _cv2():
    try:
        import cv2
        return cv2
    except Exception:  # noqa: BLE001
        return None


def _to_array(pix: fitz.Pixmap):
    np = _np()
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    return a[:, :, :3].copy()


def _gray(rgb):
    np = _np()
    return (rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114).astype(np.uint8)


def sharpness(rgb) -> float:
    """How crisp the text is: the strongest edges, compared with the ink's darkness (0 = a blur, ~1 = crisp)."""
    np = _np()
    g = _gray(rgb).astype(np.float32)
    dx = np.abs(np.diff(g, axis=1))
    if dx.size == 0:
        return 0.0
    contrast = max(20.0, float(np.percentile(g, 95) - np.percentile(g, 2)))
    return float(np.percentile(dx, 99.7)) / contrast


def _contrast(rgb):
    """Faint or grey text made darker (local contrast, CLAHE) – for faded copies and photos."""
    np = _np()
    cv2 = _cv2()
    if cv2 is None:
        return None
    g = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(_gray(rgb))
    return np.dstack([g] * 3)


_WORD = re.compile(r"^[\(\[\"'“‘]*([A-Za-z][a-z]+|[A-Z]{2,}|[A-Z]|\d[\d.,:/\-]*|[\u0900-\u0dff\u0600-\u06ff]{2,})"
                   r"[\)\]\"'”’.,:;!?%/\-]*$")
_CODE = re.compile(r"^[\(\[\"'“‘]*[A-Za-z0-9\u0900-\u0dff]+([./\-:,&'’+][A-Za-z0-9\u0900-\u0dff]+)*"
                   r"[\)\]\"'”’.,:;!?%/\-]*$")


def _spell():
    try:
        from spellchecker import SpellChecker
        return SpellChecker()
    except Exception:  # noqa: BLE001
        return None


def word_score(words: list[str], spell=None) -> tuple[float, int]:
    """(share of letters in real-looking words, letters in real-looking words) of a reading."""
    good = total = 0
    for w in words:
        n = len(w)
        total += n
        m = _WORD.match(w)
        if not m:
            continue
        core = m.group(1)
        if spell is not None and core.isalpha() and core.isascii() and len(core) > 2 and not core.isupper():
            if spell.unknown([core.lower()]):
                continue
        elif core.isalpha() and core.isascii() and len(core) > 3 and not re.search(r"[aeiouyAEIOUY]", core):
            continue
        good += n
    return (good / total if total else 0.0), good


def _plausible(words: list[str]) -> bool:
    """Not the leftovers of a logo, stamp or border: most of the letters are in word- or code-like tokens
    ("F.No.", "1/6/2020-PCI", "(Part-III)")."""
    total = sum(len(w) for w in words)
    good = sum(len(w) for w in words if _CODE.match(w) and (len(w) > 1 or w.isalnum()))
    return total > 0 and good >= 0.5 * total


def _ocr_words(rgb, lang: str, tess: str):
    """Tesseract words of a picture: (x0, y0, x1, y1, text, block, line) in the picture's pixels."""
    h, w = rgb.shape[:2]
    pix = fitz.Pixmap(fitz.csRGB, w, h, rgb.tobytes(), 0)
    pix.set_dpi(300, 300)
    ocr = fitz.open("pdf", pix.pdfocr_tobytes(language=lang, tessdata=tess))
    try:
        page = ocr[0]
        sx = w / page.rect.width
        sy = h / page.rect.height
        return [(x0 * sx, y0 * sy, x1 * sx, y1 * sy, t, b, ln)
                for x0, y0, x1, y1, t, b, ln, _n in page.get_text("words") if t.strip()]
    finally:
        ocr.close()


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(int(max(0, min(255, round(float(v))))) for v in rgb[:3])




def _stroke(mask) -> float:
    """Average stroke width (pixels) of the ink in a mask: its area divided by half its outline."""
    m = mask.astype(bool)
    area = int(m.sum())
    if area < 6:
        return 0.0
    inner = m.copy()
    inner[1:, :] &= m[:-1, :]
    inner[:-1, :] &= m[1:, :]
    inner[:, 1:] &= m[:, :-1]
    inner[:, :-1] &= m[:, 1:]
    edge = int((m & ~inner).sum())
    return float(area) / max(1.0, edge / 2.0)


_JUNK = re.compile(r"^[|¦_\-—–~=\[\]{}!;:'\"`.,]+$")


def _rule_in(gray, x0: int, x1: int, y0: int, y1: int) -> bool:
    """Is there a vertical line (a table border) in this strip of the picture?"""
    np = _np()
    y0, y1 = max(0, y0), min(gray.shape[0], y1)
    x0, x1 = max(0, x0), min(gray.shape[1], x1)
    if x1 <= x0 or y1 - y0 < 3:
        return False
    g = gray[y0:y1, x0:x1]
    dark = g < (float(np.percentile(gray[y0:y1, max(0, x0 - 20):x1 + 20], 90)) - 60)
    return bool((dark.mean(axis=0) > 0.9).any())


def _band(seg) -> tuple[float, float]:
    """(middle, height) of a line from its words – the median, so one misplaced word box doesn't count."""
    return (statistics.median((w[1] + w[3]) / 2 for w in seg), statistics.median(w[3] - w[1] for w in seg))


def _segments(words, gray) -> list[list[tuple]]:
    """Words grouped into lines: Tesseract's lines, split where a table border or a big gap separates cells
    or columns, and joined where Tesseract cut one line of text in two."""
    rows: dict[tuple, list] = {}
    for w in words:
        rows.setdefault((w[5], w[6]), []).append(w)
    segs = []
    for row in rows.values():
        row.sort(key=lambda w: w[0])
        mid, h = _band(row)
        y0, y1 = int(mid - 0.5 * h), int(mid + 0.5 * h) + 1         # a border is taller than letters
        cur: list = []
        pieces = []
        for w in row:                             # "SC_|ST_": two cells and the borders between them
            parts = re.split(r"[|¦]", w[4])
            if len(parts) > 1:
                n = max(1, len(w[4]))
                pos = 0
                for i, part in enumerate(parts):
                    a = w[0] + (w[2] - w[0]) * pos / n
                    pos += len(part)
                    b = w[0] + (w[2] - w[0]) * pos / n
                    pieces.append((a, w[1], b, w[3], part) + tuple(w[5:]))
                    if i < len(parts) - 1:
                        pieces.append((b, w[1], b, w[3], "|") + tuple(w[5:]))
                        pos += 1
            else:
                pieces.append(w)
        for w in pieces:
            t = w[4].strip("|¦_")
            if not t or _JUNK.match(t) and ("|" in w[4] or "_" in w[4] or "—" in t or len(t) > 2):
                if cur:
                    segs.append(cur)              # a border read as "|" / "__": the cell ends here
                cur = []
                continue
            w = (w[0], w[1], w[2], w[3], t) + tuple(w[5:])
            if cur and (w[0] - cur[-1][2] > 1.6 * h or _rule_in(gray, int(cur[-1][2]) + 1, int(w[0]), y0, y1)):
                segs.append(cur)
                cur = []
            cur.append(w)
        if cur:
            segs.append(cur)
    # one line of text that Tesseract keeps in two blocks: join it again (never across a table border)
    out: list[list[tuple]] = []
    for s in sorted(segs, key=lambda s: s[0][0]):
        bm, bh = _band(s)
        placed = False
        for o in out:
            am, ah = _band(o)
            h = min(ah, bh)
            gap = s[0][0] - o[-1][2]
            if abs(am - bm) < 0.3 * h and -2 <= gap <= 1.2 * h and \
                    not _rule_in(gray, int(o[-1][2]) + 1, int(s[0][0]), int(bm - 0.5 * h), int(bm + 0.5 * h) + 1):
                o.extend(s)
                placed = True
                break
        if not placed:
            out.append(list(s))
    return [seg for seg in out if re.search(r"[0-9A-Za-z\u00c0-\uffff]", " ".join(w[4] for w in seg))]


def _measure(seg, gray, rgb, z: float, ox: float, oy: float) -> dict | None:
    """Everything about one line, measured in the picture itself (Tesseract's boxes are only a guide): tight
    box, baseline, colours, each word's ink – in page points (display coordinates); ox/oy = where the
    picture starts on the page."""
    np = _np()
    H, W = gray.shape
    mid, hh = _band(seg)
    x0 = max(0, int(min(w[0] for w in seg)) - 2)
    x1 = min(W, int(math.ceil(max(w[2] for w in seg))) + 2)
    y0 = max(0, int(mid - 1.1 * hh))
    y1 = min(H, int(math.ceil(mid + 1.1 * hh)))
    if x1 - x0 < 3 or y1 - y0 < 4:
        return None
    g = gray[y0:y1, x0:x1].astype(np.float32)
    lo, hi = float(np.percentile(g, 2)), float(np.percentile(g, 90))
    if hi - lo < 30:
        return None                                  # no contrast: nothing readable here
    mask = g < (hi + lo) / 2.0
    cv2 = _cv2()
    if cv2 is not None:                              # underlines and borders: long straight runs, not letters
        k = max(9, int(1.4 * hh))
        long_h = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((1, k), np.uint8)) > 0
        mask &= ~long_h
    c0, c1 = max(0, int(mid - 1.0 * hh) - y0), max(1, int(mid + 1.0 * hh) - y0)
    mask[:, mask[c0:c1].mean(axis=0) > 0.9] = False  # table borders crossing the line (taller than letters)
    rows = mask.sum(axis=1).astype(np.float32)
    if cv2 is None:
        rows[rows > 0.95 * (x1 - x0)] = 0            # a rule across the whole line (OpenCV removed them above)
    if rows.max() <= 0:
        return None
    # the baseline is where the ink stops sharply (only descenders go lower), the x-height where it starts;
    # ascenders / capitals and descenders are followed from there – never into the next line
    prof = np.convolve(rows, np.ones(3) / 3, mode="same")
    m = mid - y0
    lo_r, hi_r = max(1, int(m - 0.75 * hh)), min(len(prof) - 2, int(m + 0.75 * hh))
    if hi_r - lo_r < 4:
        return None
    drops = [(prof[r - 1] - prof[r + 1], r) for r in range(max(lo_r, int(m - 0.1 * hh)), hi_r)]
    if not drops:
        return None
    base = max(drops)[1] + 1
    # the letters: the ink rows joined to the baseline (an i's dot or an accent may leave a tiny gap)
    allow = max(2, int(round(0.7 * z)))
    core = float(np.median(prof[max(0, base - max(2, int(0.2 * hh))):base])) or 1.0
    speck = max(1.0, 0.02 * core)                  # a row with only a few dots of noise counts as empty
    top, blank, r = base - 1, 0, base - 1
    while r > 0:
        r -= 1
        if rows[r] > speck:
            top, blank = r, 0
        else:
            blank += 1
            if blank > allow:
                break
    # the x-height: going up from the baseline, where the dense body of the small letters ends
    xtop = base - 1
    while xtop > top and prof[xtop - 1] >= 0.35 * core:
        xtop -= 1
    xh = max(2, base - xtop)
    if any(c.islower() for w in seg for c in w[4]):  # ascenders and capitals reach ~1.4x the x-height, no more
        top = max(top, xtop - int(0.62 * xh))
    else:                                           # CAPITALS / digits only: no x-height to go by
        xh = max(2, int(0.72 * (base - top)))
    top = max(top, int(statistics.median(w[1] for w in seg) - y0 - 0.12 * hh))   # nor far above Tesseract's box
    bottom, blank, r = base, 0, base
    while r < len(rows) - 1 and r - base < 0.5 * (base - top):
        if rows[r] > speck:
            bottom, blank = r + 1, 0
        else:
            blank += 1
            if blank > allow:
                break
        r += 1
    if base - top < 3:
        return None
    lm = np.zeros_like(mask)
    lm[top:bottom] = mask[top:bottom]
    sel = rgb[y0:y1, x0:x1][lm]
    if sel.shape[0] < 8:
        return None
    lum = g[lm]
    darkest = lum <= np.percentile(lum, 40)
    ink = np.median(sel[darkest], axis=0)
    paper_px = rgb[y0:y1, x0:x1][top:bottom][g[top:bottom] > hi - 0.15 * (hi - lo)]
    paper = np.median(paper_px, axis=0) if paper_px.shape[0] > 10 else np.array([hi] * 3)
    words = []
    for w in seg:
        a = max(0, int(w[0]) - x0)
        b = min(x1 - x0, int(math.ceil(w[2])) - x0)
        xs = np.where(lm[top:bottom, a:b].any(axis=0))[0] if b > a else np.array([])
        if xs.size:
            a, b = a + int(xs[0]), a + int(xs[-1]) + 1
        wm = lm[top:base, a:b].copy()
        wm[wm.mean(axis=1) > 0.8] = False            # an underline under just this word
        words.append({"t": w[4], "x": [ox + (x0 + a) / z, ox + (x0 + b) / z], "sw": _stroke(wm)})
    words.sort(key=lambda w: w["x"][0])
    return {"rect": [words[0]["x"][0], oy + (y0 + top) / z, max(w["x"][1] for w in words), oy + (y0 + bottom) / z],
            "base": oy + (y0 + base) / z, "top": oy + (y0 + top) / z, "bottom": oy + (y0 + bottom) / z,
            "ink": _hex(ink), "paper": _hex(paper), "inkv": float(np.median(lum[darkest])),
            "paperv": hi, "words": words, "hpx": (base - top), "xh": xh / z}


def ink_length(font: fitz.Font, text: str) -> float:
    """Width of the ink of a text at size 1 (the advance without the first and last letters' side bearings)."""
    adv = font.text_length(text, fontsize=1)
    try:
        first = font.glyph_bbox(ord(text[0]))
        last = font.glyph_bbox(ord(text[-1]))
        lsb = max(0.0, first.x0)
        rsb = max(0.0, font.text_length(text[-1], fontsize=1) - last.x1)
        if adv - lsb - rsb > 0.2 * adv:
            return adv - lsb - rsb
    except Exception:  # noqa: BLE001
        pass
    return adv


_STYLE = {"helv": ("helv", "hebo"), "tiro": ("tiro", "tibo"), "cour": ("cour", "cobo")}


def _render_band(items, fontname: str, w_pt: float, h_pt: float, z: float, shape):
    """Words drawn in a base font on an empty band (items: text, x, baseline, size – band coordinates)."""
    np = _np()
    d = fitz.open()
    try:
        p = d.new_page(width=max(1.0, w_pt), height=max(1.0, h_pt))
        f = fitz.Font(fontname)
        for t, x, base, size in items:
            try:
                lsb = max(0.0, f.glyph_bbox(ord(t[0])).x0) * size
            except Exception:  # noqa: BLE001
                lsb = 0.0
            p.insert_text((x - lsb, base), t, fontname=fontname, fontsize=size)
        pm = p.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csGRAY)
        a = np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width).astype(np.float32)
    finally:
        d.close()
    if a.shape != shape:
        cv2 = _cv2()
        a = cv2.resize(a, (shape[1], shape[0])) if cv2 is not None else np.resize(a, shape)
    return 255.0 - a


def _likeness(act, ren, sigma: float) -> float | None:
    """How alike two pictures of the same word are (normalised correlation after stretching to the same
    width; 1 = identical)."""
    np = _np()
    cv2 = _cv2()
    ca = np.where(act.max(axis=0) > 70)[0]
    cr = np.where(ren.max(axis=0) > 70)[0]
    if ca.size < 2 or cr.size < 2 or cv2 is None:
        return None
    a = act[:, ca[0]:ca[-1] + 1]
    r = cv2.resize(ren[:, cr[0]:cr[-1] + 1], (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
    a = cv2.GaussianBlur(a, (0, 0), sigma)
    r = cv2.GaussianBlur(r, (0, 0), sigma)
    a = a - a.mean()
    r = r - r.mean()
    den = float(np.sqrt((a * a).sum() * (r * r).sum()))
    return float((a * r).sum() / den) if den > 0 else None


def _core(t: str) -> str:
    return re.sub(r"^[^\w]+|[^\w]+$", "", t)


def _compare_line(ln: dict, gray, z: float, ox: float, oy: float, fonts) -> dict:
    """Correlation of every word with each font (name -> list per word, None where it can't be judged)."""
    np = _np()
    top, base = ln["top"], ln["base"]
    height = base - top
    has_tall = any(re.search(r"[A-Zbdfhklt0-9]", w["t"]) for w in ln["words"])
    bx0 = ln["rect"][0] - 2
    bx1 = ln["rect"][2] + 2
    by0 = top - 0.25 * height
    by1 = ln["bottom"] + 0.15 * height
    X0, X1 = max(0, int((bx0 - ox) * z)), min(gray.shape[1], int(math.ceil((bx1 - ox) * z)))
    Y0, Y1 = max(0, int((by0 - oy) * z)), min(gray.shape[0], int(math.ceil((by1 - oy) * z)))
    if X1 - X0 < 4 or Y1 - Y0 < 4:
        return {}
    act = 255.0 - gray[Y0:Y1, X0:X1].astype(np.float32)
    act[:, act.mean(axis=0) > 0.8 * 255] = 0       # table borders
    out = {}
    for name in fonts:
        size = height / _CAP[_base14(name)] if has_tall else ln["xh"] / _XH[_base14(name)]
        items = [(_core(w["t"]) or w["t"], w["x"][0] - (ox + X0 / z), base - (oy + Y0 / z), size)
                 for w in ln["words"]]
        ren = _render_band(items, name, (X1 - X0) / z, (Y1 - Y0) / z, z, act.shape)
        scores = []
        for w in ln["words"]:
            c = _core(w["t"])
            if not c:
                scores.append(None)
                continue
            a = max(0, int((w["x"][0] - ox) * z) - X0 - 2)
            b = min(act.shape[1], int(math.ceil((w["x"][1] - ox) * z)) - X0 + 2)
            scores.append(_likeness(act[:, a:b], ren[:, a:b], max(0.6, 0.045 * size * z)) if b - a > 3 else None)
        out[name] = scores
    return out


def _base14(name: str) -> str:
    for fam, (reg, bold) in _STYLE.items():
        if name in (reg, bold):
            return fam
    return "helv"


def _choose_fonts(lines: list[dict], gray, z: float, ox: float, oy: float, stop=None) -> None:
    """Font family per line (the page's usual one unless a line clearly looks different), bold per word, and
    the size that makes the words as wide as in the picture."""
    # family: words of 4+ letters vote, compared with Helvetica (Arial), Times and Courier
    page_votes = {"helv": 0.0, "tiro": 0.0, "cour": 0.0}
    per_line = []
    for ln in lines:
        if stop is not None and stop.is_set():
            raise InterruptedError("stopped")
        scores = _compare_line(ln, gray, z, ox, oy, ("helv", "tiro", "cour"))
        mine = {}
        for fam, sc in scores.items():
            vals = [s for s, w in zip(sc, ln["words"]) if s is not None and len(_core(w["t"])) >= 4]
            mine[fam] = sum(vals)
            page_votes[fam] += sum(vals)
        per_line.append((mine, sum(1 for w in ln["words"] if len(_core(w["t"])) >= 4)))
    usual = max(page_votes, key=page_votes.get)
    for ln, (mine, n) in zip(lines, per_line):
        fam = usual
        if n >= 3 and mine:
            other = max(mine, key=mine.get)
            if other != usual and mine[other] - mine[usual] > 0.06 * n:
                fam = other
        ln["fam"] = fam
    # bold: thicker strokes than the page's usual text. Measured on a 200-dpi scan (Arial): regular words
    # 0.8-1.25x the page's typical stroke, bold 1.25-1.7x – so: clearly thick (1.3x) is bold; a bit thick
    # (1.15x) next to a bold word is bold too (a bold phrase); in a mostly bold line 1.05x is enough.
    rels = [w["sw"] / ln["hpx"] for ln in lines for w in ln["words"] if w.get("sw") and len(_core(w["t"])) >= 3]
    typical = statistics.median(rels) if len(rels) >= 3 else 0
    for ln in lines:
        ws = ln["words"]
        rel = [(w["sw"] / ln["hpx"] / typical) if typical and w.get("sw") else 0.0 for w in ws]
        bold = [r >= (1.3 if len(_core(w["t"])) >= 2 else 1.45) for r, w in zip(rel, ws)]
        changed = True
        while changed:
            changed = False
            for i, r in enumerate(rel):
                if not bold[i] and r >= 1.15 and ((i and bold[i - 1]) or (i + 1 < len(ws) and bold[i + 1])):
                    bold[i] = changed = True
        measured = [i for i, r in enumerate(rel) if r]
        mostly = measured and sum(bold[i] for i in measured) >= 2 / 3 * len(measured)
        for i, r in enumerate(rel):
            if not r:
                bold[i] = bool(mostly)
            elif mostly and r >= 1.05:
                bold[i] = True
        for w, f in zip(ws, bold):
            w["b"] = int(f)
    # size: the words' ink widths in the chosen font (bold words in bold), checked against the height
    for ln in lines:
        reg, bold = _STYLE[ln["fam"]]
        fr, fb = fitz.Font(reg), fitz.Font(bold)
        units = sum(ink_length(fb if w["b"] else fr, _core(w["t"]) or w["t"]) for w in ln["words"])
        ink_w = sum(w["x"][1] - w["x"][0] for w in ln["words"])
        has_tall = any(re.search(r"[A-Zbdfhklt0-9]", w["t"]) for w in ln["words"])
        by_height = (ln["base"] - ln["top"]) / _CAP[ln["fam"]] if has_tall else ln["xh"] / _XH[ln["fam"]]
        size = ink_w / units if units > 0 else by_height
        if not 0.7 * by_height <= size <= 1.4 * by_height:
            size = by_height                          # misread words: trust the height
        ln["size"] = size
    # one document size: lines within 3 % of each other get exactly the same size
    sizes = sorted((ln["size"], sum(len(w["t"]) for w in ln["words"])) for ln in lines)
    groups: list[list] = []
    for s, wt in sizes:
        if groups and s <= groups[-1][0][0] * 1.03:
            groups[-1].append((s, wt))
        else:
            groups.append([(s, wt)])
    for g in groups:
        total = sum(wt for _s, wt in g) or 1
        acc, mid = 0, g[0][0]
        for s, wt in g:
            acc += wt
            if acc >= total / 2:
                mid = s
                break
        mid = round(mid * 2) / 2 if abs(round(mid * 2) / 2 - mid) < 0.04 * mid else round(mid, 1)
        for ln in lines:
            if any(abs(ln["size"] - s) < 1e-9 for s, _w in g):
                ln["size_final"] = mid
    for ln in lines:
        ln["size"] = round(ln.pop("size_final", ln["size"]), 1)
    # a short line (a word or two) measures its size poorly: near the text's usual size, it is that size
    if lines:
        weight: dict[float, int] = {}
        for ln in lines:
            weight[ln["size"]] = weight.get(ln["size"], 0) + sum(len(w["t"]) for w in ln["words"])
        body = max(weight, key=weight.get)
        for ln in lines:
            if sum(len(w["t"]) for w in ln["words"]) < 14 and abs(ln["size"] - body) <= 0.16 * body:
                ln["size"] = body


# Phase 104 (the owner: "precise font naming"): the installed fonts each of the three shapes is compared with –
# the common Windows ones first; only fonts on this PC count (a scan's font is written with what is here)
LOOKALIKES = {"tiro": ("Times New Roman", "Cambria", "Georgia", "Book Antiqua", "Bookman Old Style", "Garamond",
                       "Century Schoolbook", "Palatino Linotype", "Constantia", "Liberation Serif", "DejaVu Serif"),
              "helv": ("Arial", "Calibri", "Verdana", "Tahoma", "Segoe UI", "Trebuchet MS", "Century Gothic",
                       "Liberation Sans", "DejaVu Sans", "Carlito", "Caladea"),
              "cour": ("Courier New", "Consolas", "Lucida Console", "Liberation Mono", "DejaVu Sans Mono")}


def _render_band_file(items, path: str, w_pt: float, h_pt: float, z: float, shape):
    """_render_band with an installed font file."""
    np = _np()
    d = fitz.open()
    try:
        p = d.new_page(width=max(1.0, w_pt), height=max(1.0, h_pt))
        p.insert_font(fontname="LK", fontfile=path)
        f = fitz.Font(fontfile=path)
        for t, x, base, size in items:
            try:
                lsb = max(0.0, f.glyph_bbox(ord(t[0])).x0) * size
            except Exception:  # noqa: BLE001
                lsb = 0.0
            p.insert_text((x - lsb, base), t, fontname="LK", fontsize=size)
        pm = p.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csGRAY)
        a = np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width).astype(np.float32)
    finally:
        d.close()
    if a.shape != shape:
        a = _cv2().resize(a, (shape[1], shape[0]))
    return 255.0 - a


def _ink_crop(a):
    """The part of a word picture (ink bright, paper 0) that has ink."""
    np = _np()
    cols = np.where(a.max(axis=0) > 70)[0]
    rows = np.where(a.max(axis=1) > 70)[0]
    if cols.size < 2 or rows.size < 2:
        return None
    return a[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


def _word_picture(text: str, path: str, size: float, z: float):
    """A word written alone in a font file at `size`, as ink on 0 (at z pixels per point)."""
    np = _np()
    d = fitz.open()
    try:
        p = d.new_page(width=size * (len(text) + 2), height=size * 2)
        p.insert_font(fontname="LK", fontfile=path)
        p.insert_text((size * 0.5, size * 1.4), text, fontname="LK", fontsize=size)
        pm = p.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csGRAY)
        return 255.0 - np.frombuffer(pm.samples, dtype=np.uint8).reshape(pm.height, pm.width).astype(np.float32)
    finally:
        d.close()


def _name_font(lines: list[dict], gray, z: float, ox: float, oy: float, stop=None) -> dict:
    """Phase 104 (the owner: "precise font naming"): the installed font the page's words look most like –
    {"tiro": "Cambria"} – each sample word (up to 24, from the longest lines) written alone in every look-alike on
    this PC at the measured height and compared: the same width (fonts differ most there) and the same shapes.
    Against every shape's look-alikes, so a sans page the shape vote took for a serif one is still named right.
    Named only with a clear lead ({} otherwise)."""
    np = _np()
    cv2 = _cv2()
    if cv2 is None or not lines:
        return {}
    from .pdf_edit import match_font
    picks = []
    for ln in sorted(lines, key=lambda ln: -len(ln["words"])):
        has_tall = any(re.search(r"[A-Zbdfhklt0-9]", w["t"]) for w in ln["words"])
        for w in ln["words"]:
            t = _core(w["t"])
            if len(t) < 4 or not t.isalpha():
                continue
            X0, X1 = max(0, int((w["x"][0] - ox) * z) - 2), min(gray.shape[1], int(math.ceil((w["x"][1] - ox) * z)) + 2)
            Y0 = max(0, int((ln["top"] - 0.3 * (ln["base"] - ln["top"]) - oy) * z))
            Y1 = min(gray.shape[0], int(math.ceil((ln["bottom"] + 0.1 * (ln["base"] - ln["top"]) - oy) * z)))
            act = _ink_crop(255.0 - gray[Y0:Y1, X0:X1].astype(np.float32)) if X1 - X0 > 4 and Y1 - Y0 > 4 else None
            if act is not None:
                picks.append((t, act, ln["base"] - ln["top"], ln["xh"], has_tall))
        if len(picks) >= 24:
            break
    if len(picks) < 6:
        return {}
    seen, scores = set(), {}
    for shape_key, cands in LOOKALIKES.items():
        for cand in cands:
            if stop is not None and stop.is_set():
                raise InterruptedError("stopped")
            ch = match_font(cand, family=cand)
            if not ch.path or ch.name.lower() != cand.lower() or ch.path in seen:
                continue                                   # (not on this PC)
            seen.add(ch.path)
            vals = []
            for t, act, _height, _xh_pt, _tall in picks:
                ren = _ink_crop(_word_picture(t, ch.path, 40.0, 2.0))      # (any size: shapes and proportions)
                if ren is None:
                    continue
                ra = (ren.shape[1] / ren.shape[0]) / (act.shape[1] / act.shape[0])
                r = cv2.resize(ren, (act.shape[1], act.shape[0]), interpolation=cv2.INTER_AREA)
                sig = max(0.6, 0.04 * act.shape[0])
                a1 = cv2.GaussianBlur(act, (0, 0), sig)
                r1 = cv2.GaussianBlur(r, (0, 0), sig)
                a1, r1 = a1 - a1.mean(), r1 - r1.mean()
                den = float(np.sqrt((a1 * a1).sum() * (r1 * r1).sum()))
                if den <= 0:
                    continue
                vals.append(float((a1 * r1).sum() / den) - 1.5 * abs(math.log(ra)))
            if len(vals) >= 6:
                scores[ch.name] = (float(np.median(vals)), shape_key)
    if len(scores) < 2:
        return {}
    ranked = sorted(scores.items(), key=lambda kv: -kv[1][0])
    global last_font_scores
    last_font_scores = [(n, round(v[0], 3)) for n, v in ranked]
    best, (top_score, shape) = ranked[0]
    if top_score < 0.5 or top_score - ranked[1][1][0] < 0.015:
        return {}
    for ln in lines:                                       # (the shape follows the named font)
        ln["fam"] = shape
    return {shape: best}


def _alignments(lines: list[dict]) -> None:
    """Centred and right-aligned lines, judged against the text's own margins (where most lines start and
    the justified lines end) – a line in a table cell on the right is still left-aligned."""
    if len(lines) < 4:
        for ln in lines:
            ln["align"] = "left"
        return
    starts = sorted(round(ln["rect"][0]) for ln in lines)
    left = statistics.median(starts[:max(1, len(starts) // 3)])
    fulls = [ln["rect"][2] for ln in lines if ln.get("full")]
    right = statistics.median(fulls) if len(fulls) >= 3 else max(ln["rect"][2] for ln in lines)
    mid = (left + right) / 2
    width = max(1.0, right - left)
    for ln in lines:
        x0, _y, x1, _y2 = ln["rect"]
        ln["align"] = "left"
        if ln.get("full"):
            continue
        if abs(x1 - right) < 2.5 and x0 > mid:
            ln["align"] = "right"
        elif abs((x0 + x1) / 2 - mid) < 0.012 * width and x0 > left + 0.08 * width:
            ln["align"] = "center"


def recognise(path: str, pno: int = 0, area: tuple | None = None, languages: list[str] | None = None,
              quality: str = "fast", password: str = "", progress=None,
              stop: threading.Event | None = None) -> dict:
    """Read one page (or the part of it in `area`, unrotated page coordinates – a picture) and return the lines
    found, ready for add_lines(). Runs in the helper process (`pdf_jobs` job "scan_read")."""
    from .ocr import _lang, ensure_languages
    from .pdf_tools import open_pdf
    started = time.monotonic()
    langs = languages or ["eng"]
    tess = ensure_languages(langs, quality)
    doc = open_pdf(path, password, need="copy")
    try:
        page = doc[pno]
        unrot = fitz.Rect(area) if area else page.rect * page.derotation_matrix
        disp = (unrot * page.rotation_matrix) & page.rect            # what is shown
        if disp.is_empty or disp.width < 4 or disp.height < 4:
            raise ValueError("That area is outside the page")
        native = picture_zoom(page, unrot)
        z = max(300 / 72, min(native, 600 / 72))
        while disp.width * z * disp.height * z > 40_000_000 and z > 2:
            z *= 0.85
        pix = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=disp, alpha=False, colorspace=fitz.csRGB)
        rgb = _to_array(pix)
        rot = page.rotation
        ox, oy = disp.x0, disp.y0
    finally:
        doc.close()
    crisp = sharpness(rgb)
    spell = _spell() if "eng" in langs else None
    # Measured on blurred 80-110 dpi copies of a real circular: Tesseract reads the smoothly enlarged picture
    # best; sharpening and black-and-white made it worse (41-58 % of the words right instead of 52-83 %),
    # so they aren't used. A blurry or poorly read picture is also read enlarged 1.5x and with more contrast,
    # and the reading with the most real words wins.
    variants = [("as scanned", lambda: rgb, 1.0)]
    big = 1.5 if rgb.shape[0] * rgb.shape[1] * 2.25 <= 60_000_000 else 1.0
    if big > 1:
        def enlarged():
            d = open_pdf(path, password, need="copy")
            try:
                return _to_array(d[pno].get_pixmap(matrix=fitz.Matrix(z * big, z * big), clip=disp, alpha=False,
                                                    colorspace=fitz.csRGB))
            finally:
                d.close()
        variants.append(("enlarged", enlarged, big))
    if _cv2() is not None:
        variants.append(("more contrast", lambda: _contrast(rgb), 1.0))
    best = None
    tried = []
    steps = len(variants) + 1
    for k, (name, make, up) in enumerate(variants):
        if stop is not None and stop.is_set():
            raise InterruptedError("stopped")
        img = make()
        if img is None:
            continue
        words = _ocr_words(img, _lang(langs), tess)
        if up != 1.0:
            words = [(x0 / up, y0 / up, x1 / up, y1 / up, t, b, ln) for x0, y0, x1, y1, t, b, ln in words]
        share, good = word_score([w[4] for w in words], spell)
        tried.append((name, round(share, 3), good))
        if best is None or good > best[2]:
            best = (name, share, good, words)
        if progress:
            progress((k + 1) / steps)
        if k == 0 and crisp >= 0.45 and share >= 0.8 and good > 30:
            break                                      # a crisp page read cleanly: no need to try harder
    name, share, good, words = best
    gray = _gray(rgb)
    lines = [m for m in (_measure(seg, gray, rgb, z, ox, oy) for seg in _segments(words, gray)) if m]
    lines = [ln for ln in lines if _plausible([w["t"] for w in ln["words"]])]
    _choose_fonts(lines, gray, z, ox, oy, stop)
    named = _name_font(lines, gray, z, ox, oy, stop)   # Phase 104: which installed font it looks like
    if lines:                                          # leftovers of stamps, logos and borders
        usual = statistics.median(ln["size"] for ln in lines)
        lines = [ln for ln in lines if 0.3 * usual <= ln["size"] <= 4 * usual]
    out = []
    for ln in lines:
        sz = ln["size"]
        gaps = [b["x"][0] - a["x"][1] for a, b in zip(ln["words"], ln["words"][1:])]
        gap = statistics.median(gaps) if gaps else 0.28 * sz
        name_, _b, serif, mono = next(f for f in FONTS if f[1] == ln["fam"])
        if named.get(ln["fam"]):
            name_ = named[ln["fam"]]                   # (the font it looks most like – typed words use it)
        out.append({"rect": [round(v, 2) for v in ln["rect"]], "base": round(ln["base"], 2),
                    "top": round(ln["top"], 2), "bottom": round(ln["bottom"], 2), "size": sz,
                    "font": name_, "serif": serif, "mono": mono, "ink": ln["ink"], "paper": ln["paper"],
                    "inkv": round(ln["inkv"]), "paperv": round(ln["paperv"]),
                    "gap": round(max(0.15 * sz, min(0.9 * sz, gap)), 2), "align": "left",
                    "z": round(z, 3),
                    "words": [{"t": w["t"], "x": [round(w["x"][0], 2), round(w["x"][1], 2)], "b": w["b"],
                               "k": "img"} for w in ln["words"]]})
    out.sort(key=lambda ln: (round(ln["base"] / 4), ln["rect"][0]))
    ends = [ln["rect"][2] for ln in out if len(ln["words"]) >= 6]
    for ln in out:                       # a line ending at the common right margin: justified text
        ln["full"] = int(len(ln["words"]) >= 4 and sum(abs(ln["rect"][2] - e) < 2.5 for e in ends) >= 3)
    _alignments(out)
    if progress:
        progress(1.0)
    return {"lines": out, "area": list(disp), "rot": rot, "variant": name, "score": round(share, 3),
            "sharpness": round(crisp, 3), "tried": tried, "seconds": round(time.monotonic() - started, 1),
            "languages": langs}


# ================================================================== the editor's view of the lines
def blocks(doc: fitz.Document, pno: int, lines: list[dict] | None = None) -> list:
    """The recognised lines as text blocks for the editor (unrotated page coordinates, like all others)."""
    from .pdf_edit import TextBlock
    page = doc[pno]
    der = page.derotation_matrix
    out = []
    for ln in (load(doc, pno) if lines is None else lines):
        words = ln["words"]
        if not words:
            continue
        r = fitz.Rect(ln["rect"]) * der
        r.normalize()
        out.append(TextBlock(pno, tuple(r), " ".join(w["t"] for w in words), ln["font"], ln["size"], ln["ink"],
                             all(w.get("b") for w in words), all(w.get("i") for w in words),
                             bool(ln.get("serif")), bool(ln.get("mono")), ln.get("align", "left"),
                             single=True, sizes=(ln["size"],), scan=ln["id"]))
    return out


# ================================================================== changing a line
def _render(page: fitz.Page, disp: fitz.Rect, z: float):
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=disp, alpha=False, colorspace=fitz.csRGB)
    return _to_array(pix)


def _pixmap(rgb, alpha=None) -> fitz.Pixmap:
    h, w = rgb.shape[:2]
    pix = fitz.Pixmap(fitz.csRGB, w, h, _np().ascontiguousarray(rgb).tobytes(), 0)
    if alpha is not None:
        mask = fitz.Pixmap(fitz.csGRAY, w, h, _np().ascontiguousarray(alpha).tobytes(), 0)
        pix = fitz.Pixmap(pix, mask)
    return pix


def _put_picture(page: fitz.Page, disp: fitz.Rect, rgb, alpha=None, jpeg: bool = False) -> None:
    """Place a patch (display coordinates) on the page, upright however the page is turned."""
    pix = _pixmap(rgb, alpha)
    rect = fitz.Rect(disp) * page.derotation_matrix
    rect.normalize()
    if jpeg and alpha is None:
        page.insert_image(rect, stream=pix.tobytes("jpg", jpg_quality=92), keep_proportion=False,
                          rotate=page.rotation)
    else:
        page.insert_image(rect, pixmap=pix, keep_proportion=False, rotate=page.rotation)


def _clear_text(page: fitz.Page, spans: list[tuple[float, float]], ln: dict) -> None:
    """Text written into the line earlier (and an invisible OCR layer) between x positions goes for real."""
    pad = max(0.6, 0.08 * ln["size"])
    for a, b in spans:
        if b - a < 0.3:
            continue
        cut = 0.2 * (b - a) if b - a < 4 else 0.8
        inner = fitz.Rect(a + cut, ln["top"] - pad, b - cut, ln["bottom"] + pad) * page.derotation_matrix
        inner.normalize()
        if page.get_text("text", clip=inner).strip():
            page.add_redact_annot(inner, fill=False)
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)


def _letters_mask(gray, ln: dict, rows: tuple[int, int], px_per_pt: float):
    """The letters' ink in a strip of picture (1 = ink): long straight lines (borders, underlines) excluded,
    grown a little so the soft edges of the letters go too."""
    np = _np()
    cv2 = _cv2()
    thr = (float(ln.get("paperv", 240)) + float(ln.get("inkv", 60))) / 2
    mask = (gray < thr).astype(np.uint8)
    keep = np.zeros_like(mask)
    keep[max(0, rows[0]):max(0, rows[1]), :] = 1
    if cv2 is None:
        return mask & keep
    hh = max(4, int((ln["base"] - ln["top"]) * px_per_pt))
    lines_h = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, max(9, int(1.4 * hh))), np.uint8))
    lines_v = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((max(9, int(1.8 * hh)), 1), np.uint8))
    mask = mask & (1 - lines_h) & (1 - lines_v) & keep
    grow = max(1, int(round(0.09 * ln["size"] * px_per_pt)))
    return cv2.dilate(mask, np.ones((2 * grow + 1, 2 * grow + 1), np.uint8)) & keep


def _fill(rgb, mask, ln: dict, px_per_pt: float):
    """The masked pixels painted with the paper around them (inpainting keeps its texture and shading)."""
    np = _np()
    cv2 = _cv2()
    if cv2 is not None:
        three = rgb if rgb.ndim == 3 else np.dstack([rgb] * 3)
        k = (300 / 72) / px_per_pt if px_per_pt > 1.2 * 300 / 72 else 1.0
        if k < 1.0 and min(three.shape[:2]) * k >= 8:
            # Phase 69: a scan finer than 300 dpi is filled at 300-dpi detail (4–16× less work), and only the
            # letters' pixels take the result – the rest of the strip keeps its own pixels
            h, w = three.shape[:2]
            sw, sh = max(1, int(round(w * k))), max(1, int(round(h * k)))
            small = cv2.resize(np.ascontiguousarray(three[:, :, ::-1]), (sw, sh), interpolation=cv2.INTER_AREA)
            smask = (cv2.resize(mask.astype(np.uint8), (sw, sh), interpolation=cv2.INTER_AREA) > 0).astype(np.uint8)
            grow = max(1, int(round(0.09 * ln["size"] * px_per_pt * k)))
            filled = cv2.inpaint(small, smask * 255, max(3, grow + 2), cv2.INPAINT_TELEA)
            big = cv2.resize(filled, (w, h), interpolation=cv2.INTER_CUBIC)[:, :, ::-1]
            out = three.copy()
            sel = mask.astype(bool)
            out[sel] = big[sel]
            return out if rgb.ndim == 3 else out[:, :, 0]
        grow = max(1, int(round(0.09 * ln["size"] * px_per_pt)))
        out = cv2.inpaint(np.ascontiguousarray(three[:, :, ::-1]), mask * 255, max(3, grow + 2),
                          cv2.INPAINT_TELEA)[:, :, ::-1]
        return out if rgb.ndim == 3 else out[:, :, 0]
    paper = [int(ln["paper"][i:i + 2], 16) for i in (1, 3, 5)]
    out = rgb.copy()
    out[mask.astype(bool)] = paper if rgb.ndim == 3 else int(sum(paper) / 3)
    return out


def _scan_picture(page: fitz.Page, need: fitz.Rect):
    """The scan picture under an area (display coordinates) when it can be changed in place: it covers the
    area, nothing is drawn over it there, it is used only once in the document, plain RGB / grey pixels without
    transparency, and upright on screen. Returns (xref, pixmap, display->pixel matrix) or None."""
    from .pdf_edit import _placements
    doc = page.parent
    unrot = fitz.Rect(need) * page.derotation_matrix
    unrot.normalize()
    from .pdf_edit import image_infos                    # (Phase 69: without decoding every picture)
    infos = [i for i in image_infos(doc, page.number) if i.get("xref")]
    under = [n for n, i in enumerate(infos) if fitz.Rect(i["bbox"]).contains(unrot)]
    if not under:
        return None
    n = under[-1]
    info = infos[n]
    if any(fitz.Rect(i["bbox"]).intersects(unrot) for i in infos[n + 1:]):
        return None                                   # another picture lies on top there
    xref = info["xref"]
    try:
        if _placements(doc, xref) != 1:
            return None
        for key in ("SMask", "Mask", "Decode", "ImageMask"):
            if doc.xref_get_key(xref, key)[0] not in ("null",):
                return None
        to_px = page.derotation_matrix * ~fitz.Matrix(info["transform"]) * fitz.Matrix(info["width"], info["height"])
        if abs(to_px.b) > 1e-3 * abs(to_px.a) or abs(to_px.c) > 1e-3 * abs(to_px.d) or to_px.a <= 0 or to_px.d <= 0:
            return None                               # turned or mirrored inside the page: leave it alone
        pix = _decoded(doc, xref)
        if pix.alpha or pix.n not in (1, 3) or pix.width != info["width"] or pix.height != info["height"]:
            return None
    except Exception:  # noqa: BLE001
        return None
    return xref, pix, to_px


class _Pixels:
    """The decoded pixels of a scan picture, kept in memory between edits (Phase 69) – looks like a Pixmap to the
    code that reads `width`, `height`, `n`, `alpha` and `samples`."""

    def __init__(self, arr):
        self.arr = arr
        self.height, self.width = arr.shape[:2]
        self.n = 1 if arr.ndim == 2 else arr.shape[2]
        self.alpha = 0

    @property
    def samples(self):
        return self.arr.data


PIXEL_CACHE = 2                                      # pictures kept decoded (a 600-dpi A4 page is about 100 MB)


def _pix_cache(doc) -> dict:
    c = getattr(doc, "_udp_pix", None)
    if c is None:
        c = {}
        try:
            doc._udp_pix = c
        except AttributeError:
            pass
    return c


def _decoded(doc, xref: int):
    """The picture's pixels: from memory when they are the ones stored now (its data's length is the same), else
    decoded once (0.4 s for a 600-dpi page) and kept."""
    np = _np()
    length = doc.xref_get_key(xref, "Length")[1]
    cache = _pix_cache(doc)
    got = cache.get(xref)
    if got is not None and got[0] == length:
        return _Pixels(got[1])
    pix = fitz.Pixmap(doc, xref)
    if pix.alpha or pix.n not in (1, 3):
        return pix
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    arr = arr[:, :, 0].copy() if pix.n == 1 else arr.copy()
    _keep(cache, xref, length, arr)
    return _Pixels(arr)


def _keep(cache: dict, xref: int, length: str, arr) -> None:
    cache.pop(xref, None)
    cache[xref] = (length, arr)
    while len(cache) > PIXEL_CACHE:
        cache.pop(next(iter(cache)))


def _jpeg_quality(doc, xref: int) -> int:
    """The quality a JPEG picture was saved at, estimated from its luminance quantisation table on libjpeg's own
    scale (the values are compared sorted, so the table's order doesn't matter) – an edited scan is then saved once,
    at its own quality (Phase 69: it used to try up to five qualities)."""
    cache = getattr(doc, "_udp_q", None)
    if cache is None:
        cache = {}
        try:
            doc._udp_q = cache
        except AttributeError:
            pass
    if xref in cache:
        return cache[xref]
    std = [16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56, 14,
           17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92, 49,
           64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99]
    q = 88
    try:
        from io import BytesIO

        from PIL import Image
        with Image.open(BytesIO(doc.xref_stream_raw(xref) or b"")) as im:
            table = list(im.quantization.get(0) or [])
        if len(table) == 64:
            scale = sum(100.0 * t / s_ for t, s_ in zip(sorted(table), sorted(std))) / 64
            q = round((200 - scale) / 2) if scale <= 100 else round(5000 / scale)
    except Exception:  # noqa: BLE001
        pass
    q = max(60, min(95, int(q)))
    cache[xref] = q
    return q


def _px(rect: fitz.Rect, to_px: fitz.Matrix, w: int, h: int) -> tuple[int, int, int, int]:
    r = fitz.Rect(rect) * to_px
    r.normalize()
    return max(0, int(r.x0)), max(0, int(r.y0)), min(w, int(math.ceil(r.x1))), min(h, int(math.ceil(r.y1)))


def _bake(page: fitz.Page, ln: dict, spans, moves, dy: float, need: fitz.Rect) -> bool:
    """Change the scan picture itself: the old words' pixels are really gone (not just covered – nobody can
    take them out of the PDF again), moved words are put into the picture at their new place. False = this
    picture can't be changed in place (then the change is drawn over it)."""
    np = _np()
    got = _scan_picture(page, need)
    if got is None:
        return False
    xref, pix, to_px = got
    W, H, n = pix.width, pix.height, pix.n
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(H, W, n)
    img = img[:, :, 0].copy() if n == 1 else img.copy()
    orig = img.copy()
    k = to_px.a
    pad = max(0.6, 0.08 * ln["size"])
    for a, b in spans:
        x0, y0, x1, y1 = _px(fitz.Rect(a, ln["top"] - pad, b, ln["bottom"] + pad), to_px, W, H)
        if x1 - x0 < 1 or y1 - y0 < 1:
            continue
        part = img[y0:y1, x0:x1]
        g = part if part.ndim == 2 else _gray(part)
        t0 = int(round((ln["top"] - 0.35) * to_px.d + to_px.f)) - y0
        t1 = int(round((ln["bottom"] + 0.7) * to_px.d + to_px.f)) - y0
        mask = _letters_mask(g, ln, (t0, t1), k)
        if mask.any():
            img[y0:y1, x0:x1] = _fill(part, mask, ln, k)
    paper, ink = float(ln.get("paperv", 240)), float(ln.get("inkv", 60))
    for x0w, x1w, shift in moves:
        sx0, sy0, sx1, sy1 = _px(fitz.Rect(x0w - 0.4, ln["top"] - pad, x1w + 0.4, ln["bottom"] + pad), to_px, W, H)
        dx_px, dy_px = int(round(shift * k)), int(round(dy * to_px.d))
        tx0, ty0 = sx0 + dx_px, sy0 + dy_px
        tx1, ty1 = tx0 + (sx1 - sx0), ty0 + (sy1 - sy0)
        if tx0 < 0 or ty0 < 0 or tx1 > W or ty1 > H or sx1 <= sx0 or sy1 <= sy0:
            return False                              # (checked before anything was changed on the page)
        src = orig[sy0:sy1, sx0:sx1].astype(np.float32)
        g = src if src.ndim == 2 else _gray(src.astype(np.uint8)).astype(np.float32)
        alpha = np.clip((paper - 6 - g) / max(20.0, paper - 6 - ink), 0, 1)
        if src.ndim == 3:
            alpha = alpha[:, :, None]
        dst = img[ty0:ty1, tx0:tx1].astype(np.float32)
        img[ty0:ty1, tx0:tx1] = np.clip(dst * (1 - alpha) + src * alpha, 0, 255).astype(np.uint8)
    _keep_or_store(page.parent, xref, img)
    return True


_held: dict | None = None   # Phase 104: during one change, the changed pictures wait here and are saved once


def _keep_or_store(doc, xref: int, img) -> None:
    if _held is not None:
        _held[xref] = img
    else:
        _store_picture(doc, xref, img)


def _flush_held(doc) -> None:
    global _held
    held, _held = _held, None
    for xref, img in (held or {}).items():
        _store_picture(doc, xref, img)


TYPED_LOOK = True       # Phase 104: typed words drawn into the scan (tests switch it off to compare)


def _bake_typed(doc, page: fitz.Page, ln: dict, typed: list, base: float) -> set:
    """Phase 104 (the owner: "typed-looking scanned text"): the words you typed drawn into the scan picture itself
    – in the line's ink colour and as soft as the scan's own letters, so they don't stand out as crisp digital
    text on a grey photocopy – and written again as invisible text on top (found by search, copied, read aloud).
    Only for words that can be written letter by letter (Hindi / Bengali go the usual way, as text, since their
    letters are joined by the text layout) and only when the picture can be changed in place. Returns the
    indexes of the words that were drawn in."""
    np = _np()
    cv2 = _cv2()
    if cv2 is None or page.rotation:
        return set()
    simple = [n for n, p in enumerate(typed) if p["simple"]]
    if not simple:
        return set()
    need = fitz.Rect()
    for n in simple:
        p = typed[n]
        need |= fitz.Rect(p["x"] - p["lsb"] - 2, base - 1.2 * p["s"], p["x"] + p["w"] + 2, base + 0.45 * p["s"])
    got = _scan_picture(page, need)
    if got is None:
        return set()
    xref, pix, to_px = got
    W, H, nch = pix.width, pix.height, pix.n
    if _held is not None and xref in _held:
        img = _held[xref]                             # (the old words just painted out of it, not saved yet)
    else:
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(H, W, nch)
        img = img[:, :, 0].copy() if nch == 1 else img.copy()
    # how soft the scan's own letters are: the line's strip, crisp ≈ 1, a blur ≈ 0.3
    lx0, ly0, lx1, ly1 = _px(fitz.Rect(ln["rect"][0], ln["top"], ln["rect"][2], ln["bottom"]), to_px, W, H)
    strip = img[ly0:ly1, lx0:lx1]
    sharp = sharpness(strip if strip.ndim == 3 else np.dstack([strip] * 3)) if strip.size else 1.0
    sigma = float(np.clip((1.0 - sharp) * 1.8, 0.35, 1.8)) * max(1.0, to_px.a / (300 / 72))
    ink = np.array([int(ln["ink"][i:i + 2], 16) for i in (1, 3, 5)], np.float32)
    if img.ndim == 2:
        ink = np.array([float(ln.get("inkv", ink.mean()))], np.float32)
    scratch = fitz.open()
    done = set()
    try:
        sp = scratch.new_page(width=page.rect.width, height=page.rect.height)
        for n in simple:
            p = typed[n]
            _type_now(scratch, sp, p["choice"], p["t"], p["x"], base, p["s"], "#000000", p["b"], p["i"], p["lsb"],
                      True)
        for n in simple:
            p = typed[n]
            r = fitz.Rect(p["x"] - p["lsb"] - 2, base - 1.2 * p["s"], p["x"] + p["w"] + 2, base + 0.45 * p["s"])
            x0, y0, x1, y1 = _px(r, to_px, W, H)
            if x1 - x0 < 2 or y1 - y0 < 2:
                continue
            clip = fitz.Rect((x0 - to_px.e) / to_px.a, (y0 - to_px.f) / to_px.d,
                             (x1 - to_px.e) / to_px.a, (y1 - to_px.f) / to_px.d)
            shot = sp.get_pixmap(matrix=fitz.Matrix(to_px.a, to_px.d), clip=clip, alpha=False,
                                 colorspace=fitz.csGRAY)
            cov = 1.0 - np.frombuffer(shot.samples, np.uint8).reshape(shot.height, shot.width).astype(np.float32) / 255
            cov = cv2.resize(cov, (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR)
            cov = np.clip(cv2.GaussianBlur(cov, (0, 0), sigma) * 1.08, 0, 1)
            dst = img[y0:y1, x0:x1].astype(np.float32)
            a = cov if dst.ndim == 2 else cov[:, :, None]
            col = ink[0] if dst.ndim == 2 else ink[None, None, :]
            img[y0:y1, x0:x1] = np.clip(dst * (1 - a) + np.minimum(dst, col) * a, 0, 255).astype(np.uint8)
            done.add(n)
    finally:
        scratch.close()
    if not done:
        return set()
    _keep_or_store(doc, xref, img)
    from .pdf_edit import _register, _rgb, plain_text_layer
    n0 = doc.xref_length()
    try:
        for n in sorted(done):
            p = typed[n]
            alias, _f = _register(page, p["choice"], p["b"], p["i"])
            page.insert_text(fitz.Point(p["x"] - p["lsb"], base), p["t"], fontname=alias, fontsize=p["s"],
                             color=_rgb(p["c"]), render_mode=3)          # (invisible: the picture shows it)
    finally:
        plain_text_layer(doc, n0)
    return done


def _store_picture(doc: fitz.Document, xref: int, img) -> None:
    """Write new pixels into a picture object in place (same object, so nothing else in the PDF changes and no
    copy of the old pixels stays behind). A JPEG stays a JPEG (at about its own quality), anything else is
    stored lossless."""
    np = _np()
    H, W = img.shape[:2]
    gray = img.ndim == 2
    jpeg = "DCT" in str(doc.xref_get_key(xref, "Filter")[1])
    raw = b"" if jpeg and _cv2() is not None else np.ascontiguousarray(img).tobytes()
    if jpeg:
        # Phase 69: once, at the picture's own quality (read from its JPEG tables), with OpenCV's fast encoder;
        # only if the file would grow by more than half is it saved again a little lower
        was = len(doc.xref_stream_raw(xref) or b"") or 1
        q = _jpeg_quality(doc, xref)
        cv2 = _cv2()
        data = None
        if cv2 is not None:
            src = img if gray else np.ascontiguousarray(img[:, :, ::-1])
            for qq in (q, max(60, q - 10)):
                ok, enc = cv2.imencode(".jpg", src, [cv2.IMWRITE_JPEG_QUALITY, int(qq)])
                if ok:
                    data = enc.tobytes()
                    if len(data) <= 1.5 * was:
                        break
        if data is None:
            raw = raw or np.ascontiguousarray(img).tobytes()
            pix = fitz.Pixmap(fitz.csGRAY if gray else fitz.csRGB, W, H, raw, 0)
            for qq in (q, max(60, q - 10)):
                data = pix.tobytes("jpg", jpg_quality=qq)
                if len(data) <= 1.5 * was:
                    break
    else:
        data = zlib.compress(raw, 6)
    doc.update_stream(xref, data, compress=False)
    from .pdf_edit import bump
    bump(doc)                                            # (Phase 69: what was cached about the page is stale)
    for key, val in (("Filter", "/DCTDecode" if jpeg else "/FlateDecode"), ("DecodeParms", "null"),
                     ("ColorSpace", "/DeviceGray" if gray else "/DeviceRGB"), ("BitsPerComponent", "8"),
                     ("Width", str(W)), ("Height", str(H)), ("Length", str(len(data)))):
        doc.xref_set_key(xref, key, val)
    # the new pixels stay in memory for the next edit (no decoding again – Phase 69)
    _keep(_pix_cache(doc), xref, doc.xref_get_key(xref, "Length")[1], np.ascontiguousarray(img))


def _erase(page: fitz.Page, ln: dict, spans: list[tuple[float, float]]) -> None:
    """Paint out the ink of a line between x positions (display coordinates) with a patch drawn over the
    picture – used only when the picture itself can't be changed (see _bake): letters only, the paper around
    them, table borders and underlines stay."""
    z = float(ln.get("z") or 300 / 72)
    pad = max(0.6, 0.08 * ln["size"])
    for a, b in spans:
        if b - a < 0.3:
            continue
        disp = fitz.Rect(a, ln["top"] - pad, b, ln["bottom"] + pad) & page.rect
        if disp.is_empty:
            continue
        rgb = _render(page, disp, z)
        rows = (int(round((ln["top"] - 0.35 - disp.y0) * z)), int(round((ln["bottom"] + 0.7 - disp.y0) * z)))
        mask = _letters_mask(_gray(rgb), ln, rows, z)
        if mask.any():
            _put_picture(page, disp, _fill(rgb, mask, ln, z), jpeg=True)


def _word_patch(src, src_disp: fitz.Rect, ln: dict, x0: float, x1: float):
    """The pixels of one word (with a soft see-through mask, so only the ink is carried along)."""
    np = _np()
    z = float(ln.get("z") or 300 / 72)
    pad = max(0.6, 0.08 * ln["size"])
    a = max(0, int((x0 - 0.4 - src_disp.x0) * z))
    b = min(src.shape[1], int(math.ceil((x1 + 0.4 - src_disp.x0) * z)))
    t = max(0, int((ln["top"] - pad - src_disp.y0) * z))
    u = min(src.shape[0], int(math.ceil((ln["bottom"] + pad - src_disp.y0) * z)))
    if b - a < 1 or u - t < 1:
        return None, None
    crop = src[t:u, a:b]
    g = _gray(crop).astype(np.float32)
    paper, ink = float(ln.get("paperv", 240)), float(ln.get("inkv", 60))
    # how much ink covers each pixel; the colour is the ink's own (a soft edge isn't made lighter twice)
    alpha = np.clip((paper - 6 - g) / max(20.0, paper - 6 - ink), 0, 1)
    colour = np.array([int(ln["ink"][i:i + 2], 16) for i in (1, 3, 5)])
    rgb = np.empty_like(crop)
    rgb[:, :] = colour.astype(np.uint8)
    rect = fitz.Rect(src_disp.x0 + a / z, src_disp.y0 + t / z, src_disp.x0 + b / z, src_disp.y0 + u / z)
    return (rgb, (alpha * 255).astype(np.uint8)), rect


def _font(doc, ln: dict, word: dict | None, family, bold: bool, italic: bool, text: str):
    from . import pdf_edit as pe
    tb = pe.TextBlock(0, (0, 0, 0, 0), text, ln["font"], ln["size"], ln["ink"], bold, italic,
                      bool(ln.get("serif")), bool(ln.get("mono")))
    fam = family if family is not None else (word or {}).get("f")
    return pe.font_for(doc, tb, text, bold, italic, fam)


def _measure_typed(doc, page: fitz.Page, choice, text: str, size: float, bold: bool, italic: bool):
    """(ink width, left side bearing, simple) of a word in a font; simple = can be written letter by letter
    (else it goes through the text layout, which shapes Hindi / Bengali and borrows missing letters)."""
    from . import pdf_edit as pe
    f = choice.font(bold, italic)
    if pe._has_all(f, text, choice) and not re.search(r"[\u0900-\u0dff]", text):
        try:
            lsb = max(0.0, f.glyph_bbox(ord(text[0])).x0) * size
        except Exception:  # noqa: BLE001
            lsb = 0.0
        return ink_length(f, text) * size, lsb, True
    scratch = fitz.open()
    try:
        sp = scratch.new_page(width=max(200.0, size * (len(text) + 4)), height=size * 4)
        pe._write(sp, fitz.Rect(0, 0, sp.rect.width, sp.rect.height), text, choice, size, "#000000", bold, italic,
                  "left", baseline=size * 2)
        ws = sp.get_text("words")
        if ws:
            x0 = min(w[0] for w in ws)
            return max(w[2] for w in ws) - x0, x0, False
    finally:
        scratch.close()
    return f.text_length(text, fontsize=size), 0.0, False


def _type_now(doc, page: fitz.Page, choice, text: str, x_ink: float, base: float, size: float, color: str,
          bold: bool, italic: bool, lsb: float, simple: bool) -> None:
    """Write one word as real text with its ink starting at x_ink, on the baseline (display coordinates)."""
    from . import pdf_edit as pe
    if simple:
        alias, _f = pe._register(page, choice, bold, italic)
        page.insert_text(fitz.Point(x_ink - lsb, base) * page.derotation_matrix, text, fontname=alias,
                         fontsize=size, color=pe._rgb(color), rotate=page.rotation)
        return
    if page.rotation:
        raise ValueError("Words in this script can only be typed on pages that aren't turned – turn the page "
                         "upright first (Pages tool)")
    pe._write(page, fitz.Rect(x_ink - lsb, base - 2 * size, page.rect.x1 - 2, base + 2 * size), text, choice,
              size, color, bold, italic, "left", baseline=base)



def _type(doc, *a, **k):
    """_type_now, and the text layer says hyphen and space (2.42.2 – see pdf_edit.plain_text_layer)."""
    from .pdf_edit import plain_text_layer
    n0 = doc.xref_length()
    try:
        return _type_now(doc, *a, **k)
    finally:
        plain_text_layer(doc, n0)

def replace(doc: fitz.Document, block, new_text: str, family: str | None = None, size: float | None = None,
            color: str | None = None, bold: bool | None = None, italic: bool | None = None,
            align: str | None = None, frame: tuple | None = None) -> fitz.Rect:
    """Change a recognised line (see the module notes). Returns the area that changed (unrotated)."""
    import difflib
    page = doc[block.page]
    lines = load(doc, block.page)
    ln = next((x for x in lines if x["id"] == block.scan), None)
    if ln is None:
        raise ValueError("This line was changed meanwhile – click it again")
    if "\n" in new_text.strip():
        raise ValueError("A line of a scan is changed one line at a time – type it without a line break (use "
                         "Add text for more lines)")
    rot_m = page.rotation_matrix
    old = ln["words"]
    new = new_text.split()
    restyle = (family is not None or (size is not None and abs(size - block.size) > 0.05)
               or (color is not None and color.lower() != block.color.lower())
               or (bold is not None and bold != block.bold) or (italic is not None and italic != block.italic))
    S = float(size or ln["size"])
    ink = color or ln["ink"]
    want_align = align or ln.get("align", "left")
    dx = dy = 0.0
    if frame is not None:
        f = fitz.Rect(frame) * rot_m
        f.normalize()
        dx, dy = f.x0 - ln["rect"][0], f.y0 - ln["rect"][1]
        if abs(dx) < 0.3 and abs(dy) < 0.3:
            dx = dy = 0.0
    if not restyle and not dx and not dy and want_align == ln.get("align", "left") and \
            [w["t"] for w in old] == new:
        return fitz.Rect(block.rect)                     # nothing changed
    src = [None] * len(new)
    for tag, i1, i2, j1, _j2 in difflib.SequenceMatcher(None, [w["t"] for w in old], new,
                                                        autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                src[j1 + k] = i1 + k
    # the words before the first change are left alone (left-aligned lines only)
    k = 0
    if not restyle and not dx and not dy and want_align == "left" == ln.get("align", "left"):
        while k < len(new) and k < len(old) and src[k] == k:
            k += 1
    gap = float(ln.get("gap") or 0.28 * S)
    if restyle and size:
        gap *= S / ln["size"]
    # the look of every word that will be laid out again
    plan = []
    for j in range(k, len(new)):
        s = src[j]
        if s is not None:
            w = old[s]
            b = bool(w.get("b")) if (bold is None or bold == block.bold) else bold
            it = bool(w.get("i")) if (italic is None or italic == block.italic) else italic
            if not restyle and w.get("k", "img") == "img":
                plan.append({"t": new[j], "src": s, "img": True, "w": w["x"][1] - w["x"][0], "b": b, "i": it})
                continue
            fam = family if family is not None else w.get("f")
            sz = S if restyle else float(w.get("s", S))
            col = ink if restyle else w.get("c", ink)
        else:
            near = next((old[src[q]] for q in list(range(j - 1, -1, -1)) + list(range(j + 1, len(new)))
                         if src[q] is not None), None)
            b = (bool(near.get("b")) if near else block.bold) if (bold is None or bold == block.bold) else bold
            it = (bool(near.get("i")) if near else False) if (italic is None or italic == block.italic) else italic
            fam = family if family is not None else (near or {}).get("f")
            sz = S if (restyle or not near) else float(near.get("s", S)) if near.get("k") == "txt" else S
            col = ink if (restyle or not near) else near.get("c", ink) if near.get("k") == "txt" else ink
        choice = _font(doc, ln, None, fam, b, it, new[j])
        width, lsb, simple = _measure_typed(doc, page, choice, new[j], sz, b, it)
        plan.append({"t": new[j], "src": s, "img": False, "w": width, "b": b, "i": it, "f": fam, "s": sz,
                     "c": col, "choice": choice, "lsb": lsb, "simple": simple})
    # where each word goes
    def gap_before(j):
        if j and src[j] is not None and src[j - 1] is not None and src[j] == src[j - 1] + 1:
            return old[src[j]]["x"][0] - old[src[j - 1]]["x"][1]      # an untouched pair keeps its spacing
        return gap
    gaps = {j: gap_before(j) for j in range(k + 1, len(new))}
    total = sum(p["w"] for p in plan) + sum(gaps.values())
    x_first, x_last = ln["rect"][0], ln["rect"][2]
    if want_align == "left" and not dx and plan and gaps and ln.get("full"):
        # a line of a justified paragraph that got longer: tighter word spacing keeps it inside the margin
        start = old[k - 1]["x"][1] if k > 0 else x_first
        room = x_last - start - (old[k]["x"][0] - old[k - 1]["x"][1] if 0 < k < len(old) else 0)
        need = total - room
        if need > 0:
            spare = sum(max(0.0, g - 0.2 * S) for g in gaps.values())
            if spare > 0:
                f = min(1.0, need / spare)
                gaps = {j: g - f * max(0.0, g - 0.2 * S) for j, g in gaps.items()}
    if k > 0:
        x = old[k - 1]["x"][1] + (old[k]["x"][0] - old[k - 1]["x"][1] if k < len(old) else gap)
    elif want_align == "center":
        x = (x_first + x_last) / 2 - total / 2 + dx
    elif want_align == "right":
        x = x_last - total + dx
    else:
        x = x_first + dx
    for n, p in enumerate(plan):
        j = k + n
        if n:
            x += gaps[j]
        p["x"] = x
        x += p["w"]
    area = page.rect
    if plan and (plan[0]["x"] < area.x0 + 1 or plan[-1]["x"] + plan[-1]["w"] > area.x1 - 1):
        raise ValueError("The line doesn't fit on the page any more – make it shorter or the text smaller")
    # what has to go: every old word from k on that isn't staying exactly where it is
    stays = set(range(k))
    for p in plan:
        if p["img"] and not dy and abs(p["x"] - old[p["src"]]["x"][0]) < 0.05:
            stays.add(p["src"])
            p["stay"] = True
    gone = [i for i in range(len(old)) if i not in stays]
    spans: list[list[float]] = []
    for i in gone:
        a = old[i]["x"][0] - 0.45 * gap
        b = old[i]["x"][1] + 0.45 * gap
        if i - 1 in stays:
            a = max(a, old[i - 1]["x"][1] + 0.15 * gap)
        if i + 1 in stays:
            b = min(b, old[i + 1]["x"][0] - 0.15 * gap)
        if spans and a <= spans[-1][1] + 0.5:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    z = float(ln.get("z") or 300 / 72)
    pad = max(0.6, 0.08 * ln["size"])
    src_disp = fitz.Rect(ln["rect"][0] - 2, ln["top"] - pad - 1, ln["rect"][2] + 2, ln["bottom"] + pad + 1) & page.rect
    movers = [p for p in plan if p["img"] and not p.get("stay")]
    moves = [(old[p["src"]]["x"][0], old[p["src"]]["x"][1], p["x"] - old[p["src"]]["x"][0]) for p in movers]
    need = fitz.Rect(src_disp)
    for x0w, x1w, shift in moves:
        need |= fitz.Rect(x0w + shift - 1, ln["top"] - pad - 1 + dy, x1w + shift + 1, ln["bottom"] + pad + 1 + dy)
    spans_t = [tuple(sp) for sp in spans]
    # 1. text typed into the line before goes for real; 2. the scan picture itself is changed: the old words'
    # pixels painted out with the paper around them, moved words put back at their new place (or, when that
    # picture can't be changed in place, the same drawn over it)
    global last_route, _held
    _clear_text(page, spans_t, ln)
    _held = {}                       # (the picture is saved once, after both steps – Phase 104)
    try:
        last_route = "in place" if spans_t or moves else ""
        if (spans_t or moves) and not _bake(page, ln, spans_t, moves, dy, need):
            last_route = "covered"
            patches = []
            if movers:
                src_img = _render(page, src_disp, z)
                for p, (x0w, x1w, shift) in zip(movers, moves):
                    pic, r = _word_patch(src_img, src_disp, ln, x0w, x1w)
                    if pic is not None:
                        patches.append((pic, r + (shift, dy, shift, dy)))
            _erase(page, ln, spans_t)
            for (rgb, alpha), r in patches:
                _put_picture(page, r, rgb, alpha)
        # 3. the new words – Phase 104: typed into the scan's own pixels (its ink, its softness) with an invisible
        # copy for search and copying, when the picture can be changed in place; else as real text over it
        base = ln["base"] + dy
        typed = [p for p in plan if not p["img"]]
        baked = _bake_typed(doc, page, ln, typed, base) if typed and last_route != "covered" and TYPED_LOOK else set()
        for n, p in enumerate(typed):
            if n not in baked:
                _type(doc, page, p["choice"], p["t"], p["x"], base, p["s"], p["c"], p["b"], p["i"], p["lsb"],
                      p["simple"])
    finally:
        _flush_held(doc)
    # what the line is now
    words = [dict(w) for w in old[:k]]
    for p in plan:
        if p["img"]:
            w = dict(old[p["src"]])
            w["t"] = p["t"]
            w["x"] = [round(p["x"], 2), round(p["x"] + p["w"], 2)]
        else:
            w = {"t": p["t"], "x": [round(p["x"], 2), round(p["x"] + p["w"], 2)], "b": int(p["b"]),
                 "i": int(p["i"]), "k": "txt", "f": p["f"], "s": round(p["s"], 2), "c": p["c"]}
        words.append(w)
    before = fitz.Rect(ln["rect"])
    if words:
        tall = max([float(w.get("s", ln["size"])) for w in words if w.get("k") == "txt"] + [0.0])
        ln["words"] = words
        ln["top"] = round(min(ln["top"] + dy, base - 0.75 * tall) if tall else ln["top"] + dy, 2)
        ln["bottom"] = round(max(ln["bottom"] + dy, base + 0.22 * tall), 2)
        ln["base"] = round(base, 2)
        ln["rect"] = [round(words[0]["x"][0], 2), ln["top"], round(max(w["x"][1] for w in words), 2), ln["bottom"]]
        if restyle:
            ln["size"], ln["ink"] = round(S, 1), ink
            ln["gap"] = round(gap, 2)
            if family is not None:
                ln["font"] = plan[0]["choice"].name if plan else ln["font"]
        ln["align"] = want_align
        save_lines(doc, block.page, lines)
    else:
        save_lines(doc, block.page, [x for x in lines if x["id"] != ln["id"]])
    changed = before | fitz.Rect(ln["rect"]) if words else before
    out = changed * page.derotation_matrix
    out.normalize()
    return out
