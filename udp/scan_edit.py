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
import contextlib
import itertools
import json
import math
import os
import re
import statistics
import threading
import time
import unicodedata
import zlib

import pymupdf as fitz

KEY = "UDPScanText"
VERSION = 1
# (font name used when writing, PyMuPDF base font with the same metrics, serif, mono)
FONTS = (("Arial", "helv", False, False), ("Times New Roman", "tiro", True, False),
         ("Courier New", "cour", False, True))
last_font_scores: list = []     # Phase 104: the last page's font comparison (best first) – for checking
last_fit = 1.0           # Phase 143: how much smaller the last text was made to stay in its table cell (1 = not)
last_route = ""          # how the last replace() changed the picture: "in place" | "covered" (see _bake)
_CAP = {"helv": 0.718, "tiro": 0.662, "cour": 0.571}          # capital-letter height / font size
_XH = {"helv": 0.519, "tiro": 0.448, "cour": 0.423}           # x-height / font size


_HANG = 0.6            # top line to baseline / font size (Noto Sans Bengali and Devanagari)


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
    for ln in [*found["lines"], *found.get("curved", [])]:       # (Phase 133A: and the texts on stamps, seals, ribbons)
        new.append({**ln, "id": nxt})
        nxt += 1
    save_lines(doc, pno, old + new)
    return len(found["lines"])


def forget(doc: fitz.Document, pno: int) -> None:
    save_lines(doc, pno, [])


# ================================================================== which pages are scans
def _visible_chars(page: fitz.Page) -> int:
    n = 0
    from .pdf_edit import TEXT_ONLY                      # (Phase 128: no picture is unpacked to count letters)
    for b in page.get_text("dict", flags=TEXT_ONLY)["blocks"]:
        for ln in b.get("lines", []):
            for s in ln["spans"]:
                if s.get("alpha", 255) and s["text"].strip():
                    n += len(s["text"].strip())
    return n


def is_scanned_page(doc: fitz.Document, pno: int) -> bool:
    """A page that is (mostly) one picture with no visible text – a scan or a photo. Invisible OCR text (a
    "searchable" scan) doesn't count: it can't be edited where you see it."""
    from .pdf_edit import memo
    return memo(doc, "scanned", pno, lambda: _is_scanned_page(doc, pno))


def _is_scanned_page(doc: fitz.Document, pno: int) -> bool:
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
    g = _gray(rgb[::2] if rgb.shape[0] > 1600 else rgb).astype(np.float32)       # (a big page: every other row)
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


_speller: list = []


def _spell():
    """The English word list (read once: ~0.2 s)."""
    if not _speller:
        try:
            from spellchecker import SpellChecker
            _speller.append(SpellChecker())
        except Exception:  # noqa: BLE001
            return None
    return _speller[0]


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
        # Phase 128: by the reader's own runs of letters, as the OCR tool does since Phase 96 – Bengali and Hindi words
        # come without space characters, and PyMuPDF's "words" joined a whole line into one ("তুইআমাকেতোরবাড়ি"): it
        # couldn't be edited word by word, and typing in it lost every space
        from .ocr import _run_words
        return [(x0 * sx, y0 * sy, x1 * sx, y1 * sy, t, b, ln)
                for (b, ln), row in _run_words(page, None, 1.0).items() for t, (x0, y0, x1, y1) in row]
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
    full = dark.mean(axis=0) > 0.9
    return bool(full.any()) and not (x1 - x0 > 6 and full.mean() > 0.9)     # (Phase 129: all of it = a dark band)


def _border_in(gray, x0: int, x1: int, mid: float, h: float) -> bool:
    """A table border between two words of a line `h` high. 31 Dec 2026: it goes on above and below the letters – the straight stroke of
    the M in "… OFFICE MANAGEMENT" was taken for one, and the line was cut in two there."""
    return _rule_in(gray, x0, x1, int(mid - 0.5 * h), int(mid + 0.5 * h) + 1) and \
        _rule_in(gray, x0, x1, int(mid - 0.68 * h), int(mid + 0.68 * h) + 1)


def _band(seg) -> tuple[float, float]:
    """(middle, height) of a line from its words – the median, so one misplaced word box doesn't count."""
    return (statistics.median((w[1] + w[3]) / 2 for w in seg), statistics.median(w[3] - w[1] for w in seg))


def _no_bar_at_end(seg: list) -> list:
    while seg and seg[-1][4] == "|":
        seg = seg[:-1]
    return seg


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
            if w[4].strip() in ("|", "¦"):        # (a "|" that was read by itself: looked at below, where it stands)
                pieces.append(w)
                continue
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
            if cur and w[4].strip() in ("|", "¦") and 1 < w[2] - w[0] < 0.6 * h and w[0] - cur[-1][2] <= 1.6 * h and \
                    not _rule_in(gray, int(w[0]) - 2, int(w[2]) + 3, int(y0 - 0.45 * h), int(y1 + 0.45 * h)):
                cur.append((w[0], w[1], w[2], w[3], "|") + tuple(w[5:]))        # (31 Dec 2026: "Rule 1 | Room 2" is one line; only a
                continue                                                         #  border that goes on above and below ends a cell)
            if not t or _JUNK.match(t) and ("|" in w[4] or "_" in w[4] or "—" in t or len(t) > 2):
                if cur:
                    segs.append(cur)              # a border read as "|" / "__": the cell ends here
                cur = []
                continue
            w = (w[0], w[1], w[2], w[3], t) + tuple(w[5:])
            if cur and (w[0] - cur[-1][2] > 1.6 * h or _border_in(gray, int(cur[-1][2]) + 1, int(w[0]), mid, h)):
                segs.append(cur)
                cur = []
            cur.append(w)
        if cur:
            segs.append(cur)
    segs = [s for s in (_no_bar_at_end(s) for s in segs) if s]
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
                    not _border_in(gray, int(o[-1][2]) + 1, int(s[0][0]), bm, h):
                o.extend(s)
                placed = True
                break
        if not placed:
            out.append(list(s))
    return [seg for seg in out if re.search(r"[0-9A-Za-z\u00c0-\uffff]", " ".join(w[4] for w in seg))]


def _hangs(t: str) -> bool:
    """A word of Bengali, Hindi or Punjabi letters: they hang from one top line."""
    return sum("\u0900" <= c <= "\u0a7f" for c in t) >= 2


def _top_line(seg, mask, x0: int, lo: int, hi: int) -> int | None:
    """The row (in the line's strip) of the top line that Bengali, Hindi and Punjabi letters hang from – None for a
    line without such words."""
    np = _np()
    cols = np.zeros(mask.shape[1], bool)
    n = total = 0
    for w in seg:
        hang = sum("\u0900" <= c <= "\u0a7f" for c in w[4])
        n += hang
        total += sum(c.isalnum() for c in w[4])
        if hang >= 2:
            cols[max(0, int(w[0]) - x0):max(0, int(math.ceil(w[2])) - x0)] = True
    if n < 0.3 * max(1, total) or not cols.any():
        return None
    rows = mask[:, cols].mean(axis=1)
    lo = max(0, lo)
    at = lo + int(np.argmax(rows[lo:hi]))
    if rows[at] < 0.45:
        return None
    while at + 1 < hi and rows[at + 1] >= 0.8 * rows[at]:        # (its lower edge isn't wanted: its middle is)
        at += 1
        if rows[at] < 0.45:
            break
    return max(lo, at - 1)


def _snap_words(seg, cols, x0: int, hh: float) -> list[tuple]:
    """The words of a line with their borders moved to the gaps the picture shows: between two words the widest blank
    stretch near where the reader put the border (a moved word lost a slice of its last letter otherwise)."""
    np = _np()
    seg = sorted(seg, key=lambda w: w[0])
    edge = np.flatnonzero(np.diff(np.concatenate(([0], cols.astype(np.int8), [0]))))
    gaps = list(zip(edge[1:-1:2].tolist(), edge[2::2].tolist()))       # (blank stretches between ink)
    cuts, last = [], -1
    for a, b in zip(seg, seg[1:]):
        at = (a[2] + b[0]) / 2 - x0
        near = [(e - s - 0.15 * abs((s + e) / 2 - at), s, e) for s, e in gaps
                if s > last and abs((s + e) / 2 - at) <= 0.6 * hh and e - s >= 2]
        if near:
            _v, s, e = max(near)
            cuts.append((s + x0, e + x0))
            last = e
        else:
            cuts.append((a[2], b[0]))
    out = []
    for n, w in enumerate(seg):
        left = cuts[n - 1][1] if n else w[0] - 0.1 * hh
        right = cuts[n][0] if n < len(cuts) else w[2] + 0.1 * hh
        out.append((left, w[1], right, w[3]) + tuple(w[4:]) if right - left >= 2 else w)
    return out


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
    if not any(_hangs(w[4]) for w in seg):           # (30 Dec 2026: the first or last figure cut in half by its box – see below)
        strip = gray[max(0, int(mid - 0.5 * hh)):int(mid + 0.5 * hh) + 1]
        part = strip[:, x0:x1]
        if part.size and float(np.median(part)) >= 128:
            half = (float(np.percentile(part, 2)) + float(np.percentile(part, 90))) / 2
            inked = lambda c: 0 < float((strip[:, c] < half).mean()) < 0.9       # noqa: E731 – (a table's line isn't a letter)
            end, begin = min(W, x1 + int(hh)), max(0, x0 - int(hh))
            while x1 < end and inked(x1 - 1):
                x1 += 1
            while x0 > begin and inked(x0):
                x0 -= 1
    g = gray[y0:y1, x0:x1].astype(np.float32)
    lo, hi = float(np.percentile(g, 2)), float(np.percentile(g, 90))
    if hi - lo < 30:
        return None                                  # no contrast: nothing readable here
    light = float((g < (hi + lo) / 2.0).mean()) > 0.6 and float(np.median(g)) < 128
    if light:                                        # Phase 129: light letters on a dark band – measured turned over
        g = 255.0 - g
        lo, hi = float(np.percentile(g, 2)), float(np.percentile(g, 90))
    mask = g < (hi + lo) / 2.0
    cv2 = _cv2()
    if cv2 is not None:                              # underlines and borders: long straight runs, not letters
        # (Phase 129: the top line of a Bengali / Hindi word is as long as the word – it is part of its letters)
        k = max(9, int((9 if any(_hangs(w[4]) for w in seg) else 1.4) * hh))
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
    # Phase 129: Bengali / Hindi letters hang from a top line, and the ink stops most sharply right under it – taken
    # for the baseline, the line got a third or three times its height. The baseline is looked for below it.
    first = max(lo_r, int(m - 0.1 * hh))
    head = _top_line(seg, mask, x0, lo_r, hi_r)
    if head is not None:
        first = min(hi_r - 1, int(head + 0.3 * hh))
    drops = [(prof[r - 1] - prof[r + 1], r) for r in range(first, hi_r)]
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
    if head is not None and base - head >= 3:       # (vowel signs stand above the top line)
        xh = base - head
        top = max(min(top, head), head - int(0.8 * xh))
    elif any(c.islower() for w in seg for c in w[4]):  # ascenders and capitals reach ~1.4x the x-height, no more
        top = max(top, xtop - int(0.62 * xh))
    else:                                           # CAPITALS / digits only: no x-height to go by
        xh = max(2, int(0.72 * (base - top)))
    if head is None:                                # nor far above Tesseract's box
        top = max(top, int(statistics.median(w[1] for w in seg) - y0 - 0.12 * hh))
    bottom, blank, r = base, 0, base
    while r < len(rows) - 1 and r - base < 0.5 * (base - top if head is None else xh):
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
    if head is not None:                             # (Phase 129: Bengali / Hindi word boxes cut through letters)
        seg = _snap_words(seg, lm[top:bottom].any(axis=0), x0, hh)
    across = lm[top:bottom].any(axis=0)
    for w in seg:
        a = max(0, int(w[0]) - x0)
        b = min(x1 - x0, int(math.ceil(w[2])) - x0)
        xs = np.where(lm[top:bottom, a:b].any(axis=0))[0] if b > a else np.array([])
        if xs.size:
            a, b = a + int(xs[0]), a + int(xs[-1]) + 1
            if head is None:                         # (30 Dec 2026: the box of a lone 6, 7 or 8 ended in the middle of it –
                # when the line was edited, half of the figure went)
                far = min((o[0] - x0 for o in seg if o is not w and o[0] - x0 >= b), default=x1 - x0)
                back = max((o[2] - x0 for o in seg if o is not w and o[2] - x0 <= a), default=0)
                while b < min(far, a + 3 * hh + len(w[4]) * hh) and across[b]:
                    b += 1
                while a > max(back, 0) and across[a - 1]:
                    a -= 1
        wm = lm[top:base, a:b].copy()
        wm[wm.mean(axis=1) > 0.8] = False            # an underline under just this word
        words.append({"t": w[4], "x": [ox + (x0 + a) / z, ox + (x0 + b) / z], "sw": _stroke(wm)})
    words.sort(key=lambda w: w["x"][0])
    return {"rect": [words[0]["x"][0], oy + (y0 + top) / z, max(w["x"][1] for w in words), oy + (y0 + bottom) / z],
            "base": oy + (y0 + base) / z, "top": oy + (y0 + top) / z, "bottom": oy + (y0 + bottom) / z,
            "ink": _hex(ink), "paper": _hex(paper),
            "inkv": 255.0 - float(np.median(lum[darkest])) if light else float(np.median(lum[darkest])),
            "paperv": 255.0 - hi if light else hi, "words": words, "hpx": (base - top), "xh": xh / z,
            "hangs": head is not None}


def _keep_apart(lines: list[dict], gray, z: float, ox: float, oy: float) -> None:
    """Phase 129: lines set so close that the signs of one reach the other (Bengali, Hindi): the row between them with
    the least ink is their border – `lim` [from, to] of a line, None where there is room – and changing one line never
    goes over it."""
    np = _np()
    thr = {id(ln): (ln["inkv"] + ln["paperv"]) / 2 for ln in lines}
    order = sorted(lines, key=lambda ln: ln["base"])
    for ln in order:                                      # Phase 133A: the dot of a ড় / র hung out below the measured line
        h = ln["base"] - ln["top"]
        if ln["inkv"] > ln["paperv"] or not any(_hangs(w["t"]) for w in ln["words"]):
            continue
        x0, x1 = (int((v - ox) * z) for v in (ln["rect"][0], ln["rect"][2]))
        y0, y1 = int((ln["base"] - oy) * z) + 1, int((ln["base"] + 0.32 * h - oy) * z)
        rows = np.flatnonzero((gray[max(0, y0):y1, max(0, x0):x1] < thr[id(ln)]).any(axis=1))
        if rows.size:
            ln["bottom"] = ln["rect"][3] = max(ln["bottom"], round(oy + (y0 + int(rows[-1]) + 1.5) / z, 2))
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            x0, x1 = max(a["rect"][0], b["rect"][0]), min(a["rect"][2], b["rect"][2])
            if x1 - x0 < 2 or b["base"] - a["base"] < 0.5 * (b["base"] - b["top"]):
                continue
            pad = 2 * max(0.6, 0.12 * (a["base"] - a["top"]))
            if a["bottom"] + pad <= b["top"] or a["inkv"] > a["paperv"] or b["inkv"] > b["paperv"]:
                break                                     # (room enough – and the lines further down are further away)
            y0, y1 = int((a["base"] - oy) * z) + 1, int((b["base"] - b["xh"] - oy) * z) - 1
            if y1 - y0 < 2:
                break
            part = gray[y0:y1, max(0, int((x0 - ox) * z)):int((x1 - ox) * z)]
            rows = (part < min(thr[id(a)], thr[id(b)])).sum(axis=1)
            low = np.flatnonzero(rows == rows.min())
            at = round(oy + (y0 + float(low[len(low) // 2]) + 0.5) / z, 2)
            for ln, side, near in ((a, 1, b["base"] - b["xh"]), (b, 0, a["base"])):
                ln["lim"] = list(ln.get("lim") or (None, None))
                ln["lim"][side] = at
                ln["near"] = list(ln.get("near") or (None, None))       # (where the other line's letters stand: its
                ln["near"][side] = round(near, 2)                       #  baseline above, its top line below)
            a["bottom"] = a["rect"][3] = min(a["bottom"], at)
            b["top"] = b["rect"][1] = max(b["top"], at)
            break


def _true_gaps(lines: list[dict], gray, z: float, ox: float, oy: float) -> None:
    """Phase 133A: where one word ends and the next begins, from the ink itself – the recogniser's boxes touched ("যেতে বারণ" had
    1.4 points between them, 7 on the page), so a typed or moved word stood too close."""
    np = _np()
    for ln in lines:
        s = 1.1 * (ln["base"] - ln["top"])
        y0, y1 = int((ln["top"] - oy) * z), int((ln["base"] - oy) * z)
        thr = (ln["inkv"] + ln["paperv"]) / 2
        light = ln["inkv"] > ln["paperv"]
        for a, b in zip(ln["words"], ln["words"][1:]):
            now = b["x"][0] - a["x"][1]
            if now > 0.2 * s or now < -0.5 * s:
                continue
            x0 = max(a["x"][1] - 0.35 * s, a["x"][0] + 0.2 * s)
            x1 = min(b["x"][0] + 0.35 * s, b["x"][1] - 0.2 * s)
            c0, c1 = int((x0 - ox) * z), int((x1 - ox) * z)
            if c1 - c0 < 3 or c0 < 0 or y0 < 0:
                continue
            part = gray[y0:y1, c0:c1]
            ink = ((part > thr) if light else (part < thr)).any(axis=0)
            edge = np.flatnonzero(np.diff(np.concatenate(([1], ink.astype(np.int8), [1]))))
            runs = [(int(q - p), int(p), int(q)) for p, q in zip(edge[::2], edge[1::2]) if p > 0 and q < len(ink)]
            if not runs:
                continue
            n, p, q = max(runs)
            if n / z > max(now, 0) + 0.03 * s and n / z > 0.08 * s:
                a["x"][1], b["x"][0] = ox + (c0 + p) / z, ox + (c0 + q) / z


def nominal_size(ln: dict) -> float:
    """The size shown for a line: that of the script most of it is written in."""
    from . import scan_look
    lk = ln.get("look")
    if not lk:
        return ln["size"]
    n: dict = {}
    for w in ln["words"]:
        k = scan_look.script(w["t"])
        n[k] = n.get(k, 0) + len(w["t"])
    k = max(n, key=n.get) if n else "l"
    return round(float(lk[k][1] if k == "l" else lk[k][0]), 1)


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


def _foreign(t: str) -> bool:
    """A word in a script the three compared fonts don't have (Bengali, Hindi …): it says nothing about them, and its
    width in them is the width of empty boxes."""
    return any("\u0590" <= c <= "\u1fff" or c >= "\u2e80" for c in t)


def _compare_line(ln: dict, gray, z: float, ox: float, oy: float, fonts) -> dict:
    """Correlation of every word with each font (name -> list per word, None where it can't be judged)."""
    np = _np()
    if any(_foreign(w["t"]) for w in ln["words"]) and \
            all(_foreign(w["t"]) or len(_core(w["t"])) < 4 for w in ln["words"]):
        return {}                                      # (Phase 129: no word here could vote)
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
    act = gray[Y0:Y1, X0:X1].astype(np.float32)
    if ln["inkv"] <= ln["paperv"]:                      # (light letters on a dark band are ink as they are)
        act = 255.0 - act
    act[:, act.mean(axis=0) > 0.8 * 255] = 0       # table borders
    out = {}
    for name in fonts:
        size = height / _CAP[_base14(name)] if has_tall else ln["xh"] / _XH[_base14(name)]
        items = [(_core(w["t"]) or w["t"], w["x"][0] - (ox + X0 / z), base - (oy + Y0 / z), size)
                 for w in ln["words"] if not _foreign(w["t"])]
        ren = _render_band(items, name, (X1 - X0) / z, (Y1 - Y0) / z, z, act.shape)
        scores = []
        for w in ln["words"]:
            c = _core(w["t"])
            if not c or _foreign(c):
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
        mine = [w for w in ln["words"] if not _foreign(w["t"])]        # (Phase 129: only the letters the font has)
        units = sum(ink_length(fb if w["b"] else fr, _core(w["t"]) or w["t"]) for w in mine)
        ink_w = sum(w["x"][1] - w["x"][0] for w in mine)
        if len(mine) < len(ln["words"]) and sum(len(_core(w["t"])) for w in mine) < 4:
            units = 0                                  # (a "/" or a number between Bengali words is too little)
        has_tall = any(re.search(r"[A-Zbdfhklt0-9]", w["t"]) for w in ln["words"])
        by_height = (ln["base"] - ln["top"]) / _CAP[ln["fam"]] if has_tall else ln["xh"] / _XH[ln["fam"]]
        if ln.get("hangs"):
            by_height = ln["xh"] / _HANG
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


def _word_pictures(texts: list[str], path: str, size: float, z: float) -> list:
    """Words written in a font file at `size`, each as ink on 0 (z pixels per point; None: no ink) – all on one page
    (Phase 129: a page and the font put in for every word took 2 s of the 10 s a page needed on the owner's PC)."""
    np = _np()
    font = fitz.Font(fontfile=path)
    d = fitz.open()
    try:
        row = 2.0 * size
        page = d.new_page(width=max(font.text_length(t, size) for t in texts) + size, height=row * len(texts))
        page.insert_font(fontname="F0", fontfile=path)
        for i, t in enumerate(texts):
            page.insert_text((0.3 * size, row * i + 1.4 * size), t, fontname="F0", fontsize=size)
        pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csGRAY)
        a = 255.0 - np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).astype(np.float32)
    finally:
        d.close()
    return [_ink_crop(a[int(row * i * z):int(row * (i + 1) * z)]) for i in range(len(texts))]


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
            if len(t) < 4 or not t.isalpha() or _foreign(t):
                continue
            X0, X1 = max(0, int((w["x"][0] - ox) * z) - 2), min(gray.shape[1], int(math.ceil((w["x"][1] - ox) * z)) + 2)
            Y0 = max(0, int((ln["top"] - 0.3 * (ln["base"] - ln["top"]) - oy) * z))
            Y1 = min(gray.shape[0], int(math.ceil((ln["bottom"] + 0.1 * (ln["base"] - ln["top"]) - oy) * z)))
            act = _ink_crop(abs((255.0 if ln["inkv"] <= ln["paperv"] else 0.0) -
                                gray[Y0:Y1, X0:X1].astype(np.float32))) if X1 - X0 > 4 and Y1 - Y0 > 4 else None
            if act is not None:
                picks.append((t, act, ln["base"] - ln["top"], ln["xh"], has_tall))
        if len(picks) >= 24:
            break
    if len(picks) < 6:
        return {}
    seen, fonts = set(), []
    for shape_key, cands in LOOKALIKES.items():
        for cand in cands:
            ch = match_font(cand, family=cand)
            if ch.path and ch.name.lower() == cand.lower() and ch.path not in seen:      # (else: not on this PC)
                seen.add(ch.path)
                fonts.append((ch.name, ch.path, shape_key))
    # (Phase 129: every font on every third word first, then the best three on all of them – a third of the time)
    def judge(some, words):
        scores = {}
        for name, path, shape_key in some:
            if stop is not None and stop.is_set():
                raise InterruptedError("stopped")
            vals = []
            shown = _word_pictures([w[0] for w in words], path, 40.0, 2.0)      # (any size: shapes and proportions)
            for (_t, act, _height, _xh_pt, _tall), ren in zip(words, shown):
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
                scores[name] = (float(np.median(vals)), shape_key)
        return scores
    if len(fonts) > 6 and len(picks) >= 20:
        first = judge(fonts, picks[::3])
        top = sorted(first, key=lambda n: -first[n][0])[:3]
        fonts = [f for f in fonts if f[0] in top]
    scores = judge(fonts, picks)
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


def _mark_of(ch: str) -> str:
    return ch if unicodedata.category(ch).startswith("P") else ""


def space_between(words: list[dict], a: int | None, b: int | None, ta: str, tb: str, gap: float, font: float = 0.0) -> float:
    """The space from ink to ink between two words of a line that is typed anew (`a`, `b`: their numbers among its printed words, None: typed).
    An untouched pair keeps its own. 31 Dec 2026: beside a typed word it is the space the page has there – after a full stop or a comma
    it is wider than between two letters, and "bridge.Bring" looked glued together – when the word that stood there ended (or began) alike.
    Else the line's usual one, but not smaller than the typed word's own font has it (`font`: Bengali words stand closer than Latin ones)."""
    if a is not None and b == a + 1:
        return words[b]["x"][0] - words[a]["x"][1]
    got = None
    if b and a is None and _mark_of(words[b - 1]["t"][-1:] or "x") == _mark_of(ta[-1:] or "x"):
        got = words[b]["x"][0] - words[b - 1]["x"][1]
    elif a is not None and b is None and a + 1 < len(words) and _mark_of(words[a + 1]["t"][:1] or "x") == _mark_of(tb[:1] or "x"):
        got = words[a + 1]["x"][0] - words[a]["x"][1]
    return max(gap, min(0.92 * font, 2.5 * gap)) if got is None else max(0.5 * gap, min(3.0 * gap, got))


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


BLURRED = 0.45                     # sharpness() under this: a blurry page


def recognise(path: str, pno: int = 0, area: tuple | None = None, languages: list[str] | None = None,
              quality: str = "fast", password: str = "", progress=None,
              stop: threading.Event | None = None, hint: list[str] | None = None, curved: bool = True) -> dict:
    """Read one page (or the part of it in `area`, unrotated page coordinates – a picture) and return the lines
    found, ready for add_lines(). Runs in the helper process (`pdf_jobs` job "scan_read").

    languages ["auto"] (Phase 129): the languages are found by themselves – "languages" in the result says which;
    `hint` = the languages chosen elsewhere in the app. When the page needs a language file that isn't on this PC
    nothing is read or downloaded: the result has "need": [codes] and no lines."""
    beside: list = []                                  # (what a helper still reads: ended when this one ends early)
    try:
        return _recognise(path, pno, area, languages, quality, password, progress, stop, hint, curved, beside)
    finally:
        for b in beside:
            b(drop=True)


def _recognise(path, pno, area, languages, quality, password, progress, stop, hint, curved, beside: list) -> dict:
    from .ocr import ensure_languages
    from .pdf_tools import open_pdf
    started = time.monotonic()
    langs = languages or ["eng"]
    auto = "auto" in langs
    if auto:
        langs = ["eng"]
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
    # Phase 129: where the lines of text are; a page with a border, pictures or stamps is read with only them on it
    from . import text_areas as ta
    if progress:
        progress(0.05)
    found = ta.find(rgb, z)
    if found is not None and not found.boxes:
        return _nothing(disp, rot, langs, found, started)
    plain = found is None or ta.is_plain(rgb, found.boxes)
    cv2 = _cv2()
    gray = _gray(rgb) if cv2 is None else cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)      # (0.3 s quicker on a big page)
    def text_of(img, k=1.0):
        return img if plain else ta.only_text(img, found.boxes, k)
    if auto:
        langs, need = _languages_in(gray, found, hint or [], tess)
        if need:                                       # (never downloaded unasked – the window asks)
            return dict(_nothing(disp, rot, langs, found, started), need=need)
    if stop is not None and stop.is_set():
        raise InterruptedError("stopped")
    bent, arcs = None, []                              # (Phase 133A: a page with only text has none)
    if curved and not plain and not rot and area is None:
        usual = statistics.median(b[3] - b[1] for b in found.boxes)     # (a box this tall lies over an arc of letters)
        flat = [b for b in found.boxes if b[3] - b[1] <= 2.5 * usual or b[2] - b[0] > 5 * (b[3] - b[1])]
        arcs = [b for b in found.boxes if b not in flat]
        bent = _curved(rgb, native, flat, z, ox, oy, langs, tess, os.path.dirname(path), quality, found, stop,
                       beside=(HELPERS if HELPERS is not None else os.cpu_count() or 1) >= 4)
        if callable(bent):
            beside.append(bent)
    base = text_of(rgb)
    crisp = sharpness(base)
    spell = _spell() if "eng" in langs else None
    # Measured on blurred 80-110 dpi copies of a real circular: Tesseract reads the smoothly enlarged picture
    # best; sharpening and black-and-white made it worse (41-58 % of the words right instead of 52-83 %),
    # so they aren't used. A blurry or poorly read picture is also read enlarged 1.5x and with more contrast,
    # and the reading with the most real words wins.
    variants = [("as scanned", lambda: base, 1.0)]
    big = 1.5 if rgb.shape[0] * rgb.shape[1] * 2.25 <= 60_000_000 else 1.0
    if big > 1:
        def enlarged():
            d = open_pdf(path, password, need="copy")
            try:
                return text_of(_to_array(d[pno].get_pixmap(matrix=fitz.Matrix(z * big, z * big), clip=disp,
                                                            alpha=False, colorspace=fitz.csRGB)), big)
            finally:
                d.close()
        variants.append(("enlarged", enlarged, big))
    if _cv2() is not None:
        variants.append(("more contrast", lambda: _contrast(base), 1.0))
    best = None
    tried = []
    steps = len(variants) + 1
    for k, (name, make, up) in enumerate(variants):
        if stop is not None and stop.is_set():
            raise InterruptedError("stopped")
        img = make()
        if img is None:
            continue
        words = _page_words(img, found, up, langs, tess, path, stop)
        if up != 1.0:
            words = [(x0 / up, y0 / up, x1 / up, y1 / up, t, b, ln) for x0, y0, x1, y1, t, b, ln in words]
        share, good = word_score([w[4] for w in words], spell)
        tried.append((name, round(share, 3), good))
        if best is None or good > best[2]:
            best = (name, share, good, words)
        if progress:                                   # (Phase 133A: "blurry" is said only when the page is)
            if crisp < BLURRED:
                try:
                    progress((k + 1) / steps, "the page is blurry, so it is read a few ways")
                except TypeError:
                    progress((k + 1) / steps)
            else:
                progress((k + 1) / steps)
        if k == 0 and crisp >= BLURRED and share >= 0.8 and good > 30:
            break                                      # a crisp page read cleanly: no need to try harder
    name, share, good, words = best
    if found is not None:
        words = _mend(gray, found, words, langs, tess, stop)
    lines = [m for m in (_measure(seg, gray, rgb, z, ox, oy) for seg in _segments(words, gray)) if m]
    lines = [ln for ln in lines if _plausible([w["t"] for w in ln["words"]])]
    _keep_apart(lines, gray, z, ox, oy)
    _true_gaps(lines, gray, z, ox, oy)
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
                    "z": round(z, 3), **({"lim": ln["lim"], "near": ln.get("near"), "xh": round(ln["xh"], 2)} if ln.get("lim") else {}),
                    "words": [{"t": w["t"], "x": [round(w["x"][0], 2), round(w["x"][1], 2)], "b": w["b"],
                               "k": "img", "sw": round(float(w.get("sw") or 0), 2)} for w in ln["words"]]})
    out.sort(key=lambda ln: (round(ln["base"] / 4), ln["rect"][0]))
    ends = [ln["rect"][2] for ln in out if len(ln["words"]) >= 6]
    for ln in out:                       # a line ending at the common right margin: justified text
        ln["full"] = int(len(ln["words"]) >= 4 and sum(abs(ln["rect"][2] - e) < 2.5 for e in ends) >= 3)
    _alignments(out)
    from . import scan_look                            # Phase 133A: how typed words must look to match, per script
    try:
        scan_look.fit(out, gray, z, ox, oy)
        for ln in out:
            ln["size"] = nominal_size(ln)
        out = scan_look.trim(out)
    except Exception:  # noqa: BLE001 – (measured when the line is edited)
        pass
    bent = beside.pop()() if beside else bent or []
    kept = _not_over_arcs(out, bent, found, arcs, z, ox, oy) if arcs else out
    if len(kept) < len(out):
        out = kept
        _alignments(out)
    bent = [c for c in bent if not any((fitz.Rect(c["rect"]) & fitz.Rect(ln["rect"])).get_area() >
                                       0.6 * fitz.Rect(c["rect"]).get_area() for ln in out)]       # (it is a line of the page)
    if progress:
        progress(1.0)
    return {"lines": out, "curved": bent, "area": list(disp), "rot": rot, "variant": name, "score": round(share, 3),
            "sharpness": round(crisp, 3), "tried": tried, "seconds": round(time.monotonic() - started, 1),
            "languages": langs, "left": found.left if found is not None else 0}


def _not_over_arcs(lines: list[dict], bent: list[dict], found, arcs, z: float, ox: float, oy: float) -> list[dict]:
    """The lines without those that are a text on a curve read as if it were straight ("a fe) ( Y oC" for the upper half of a
    round seal). Whether the reader gives nothing there or such junk hangs on a hair – the same seal with its letters a pixel
    apart. Only where the text on the curve itself was read surely, and only out of the tall box that lies over it (`arcs`): a
    straight line in the middle of the seal stays."""
    from . import scan_curve
    np = _np()
    curves = []
    for c in bent:
        if c.get("unsure") or not c["words"]:
            continue
        q, _n = scan_curve._path_of(c).frame(np.linspace(c["words"][0]["x"][0], c["words"][-1]["x"][1], 40))
        e = q[-1] - q[0]
        bow = np.abs((q - q[0]) @ np.array([-e[1], e[0]])).max() / max(1.0, float(np.hypot(*e)))
        if bow > 0.5 * c["path"]["h"]:
            curves.append(q)

    def inside(q, r) -> float:
        return float(np.mean((q[:, 0] > r[0]) & (q[:, 0] < r[2]) & (q[:, 1] > r[1]) & (q[:, 1] < r[3])))

    boxes = [(b in arcs, fitz.Rect(b[0] / z + ox, b[1] / z + oy, b[2] / z + ox, b[3] / z + oy)) for b in found.boxes]
    out = []
    for ln in lines:
        r = fitz.Rect(ln["rect"])
        home = min((b for b in boxes if (b[1] & r).get_area() > 0.6 * r.get_area()), key=lambda b: b[1].get_area(), default=None)
        if home is None or not home[0] or not any(inside(q, home[1]) > 0.6 and inside(q, r) > 0.05 for q in curves):
            out.append(ln)
    return out


def _curved(rgb, own_z: float, boxes, z: float, ox: float, oy: float, langs, tess: str, folder: str, quality: str, found, stop,
            beside: bool = False):
    """Phase 133A: the texts on a curve or a slant – on stamps, seals and ribbons (scan_curve). Never in the way of the
    others: whatever goes wrong here, the page is read as before. `beside`: read in a helper process while the page itself
    is read here (10 s of 25 on a page with four stamps) – returns a function that waits for them."""
    if _cv2() is None or found is None:
        return (lambda: []) if beside else []
    q = 1.0
    if 0 < own_z < 0.93 * z:                              # (the page was drawn larger than the scan's own pixels: jagged)
        q = own_z / z
        rgb = _cv2().resize(rgb, (round(rgb.shape[1] * q), round(rgb.shape[0] * q)), interpolation=_cv2().INTER_AREA)
        z *= q
    np = _np()
    turned = [[[float(x * q), float(y * q)] for x, y in quad] for quad in found.turned]
    boxes = [[float(v * q) for v in b] for b in boxes]
    args = dict(boxes=boxes, turned=turned, lean=float(found.lean), z=float(z), ox=float(ox), oy=float(oy), languages=list(langs),
                tess=tess, folder=folder, quality=quality)
    if not beside:
        return read_curves(rgb, **args, stop=stop)
    import os
    import tempfile
    from .pdf_jobs import Started
    pic, job = "", None

    def tidy():
        try:
            os.remove(pic)
        except OSError:
            pass
    try:
        fd, pic = tempfile.mkstemp(suffix=".npy", dir=folder or None)
        os.close(fd)
        np.save(pic, rgb, allow_pickle=False)
        job = Started("scan_curves", picture=pic, **args)
    except Exception:  # noqa: BLE001 – then after the page, here
        tidy()
        return lambda: read_curves(rgb, **args, stop=stop)

    def wait(drop: bool = False) -> list[dict]:
        try:
            if drop:
                job.drop()
                return []
            return job.result(stop)
        except InterruptedError:
            raise
        except Exception:  # noqa: BLE001
            return read_curves(rgb, **args, stop=stop)
        finally:
            tidy()
    return wait


def read_curves(picture, boxes, turned, lean: float, z: float, ox: float, oy: float, languages, tess: str, folder: str,
                quality: str, stop=None) -> list[dict]:
    """The curved and slanted texts of a page picture (an array, or a file of one: job "scan_curves")."""
    try:
        from . import scan_curve, scan_objects
        rgb = _np().load(picture, allow_pickle=False) if isinstance(picture, str) else picture
        boxes = [tuple(b) for b in boxes]
        turned = [[tuple(p) for p in quad] for quad in turned]
        things = scan_objects.find(rgb, boxes)
        framed = [t for t in things if t.kind == scan_objects.FRAMED]
        if not framed and not turned:
            return []
        k = scan_objects.scale_of(rgb)
        plain = scan_curve.without(rgb, [t for t in things if t.kind == scan_objects.SOLID], k)
        paths = scan_curve.find(plain, [tuple(v / k for v in t.box) for t in framed], turned, lean, boxes)
        if not paths:
            return []
        got = scan_curve.read(plain, paths, languages, tess, folder, quality, stop)
        return [ln for ln in (scan_curve.as_line(g, plain, z, ox, oy) for g in got) if ln is not None]
    except InterruptedError:
        raise
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).exception("curved text")
        return []


# ------------------------------------------------------------------ Phase 129: any page, any language
def _no_ornaments(row: list[tuple]) -> list[tuple]:
    """The words of one line without a border that was read as letters; nothing at all when what is left makes no
    sense either ("AAXAAAQAAAX… eee ee")."""
    from .text_areas import is_ornament
    keep = [w for w in row if not is_ornament(w[4])]
    return row if len(keep) == len(row) else keep if word_score([w[4] for w in keep], _spell())[0] >= 0.5 else []


AS_WIDE = 0.045          # a line's letters this close to the font's own width are that wide: one pixel more or less at the top and
#                          the foot of 12 pt letters at 300 dpi is 4 % (his PC measured 0.970 where Linux measured 0.983)
HELPERS = None           # how many parts of a page are read at the same time (None: by the PC's cores)


def read_part(picture: str, languages: str, tess: str) -> list:
    """The words of one part of a page (job "scan_part": a helper process of its own)."""
    return _ocr_words(_np().load(picture, allow_pickle=False), languages, tess)


def _split(boxes, n: int) -> list[tuple[int, int]]:
    """The page cut between its lines into up to n parts: [(from, to)] lines. The first one is read here, while the
    helpers of the others still start: it gets half as much again."""
    total = sum(b[2] - b[0] for b in boxes)
    ends = [(k + 1.5) / (n + 0.5) for k in range(n)]
    out, start, acc, low = [], 0, 0.0, 0.0
    for i, b in enumerate(boxes):
        if i > start and len(out) < n - 1 and acc >= total * ends[len(out)] and \
                min(c[1] for c in boxes[i:]) >= low - 0.35 * (b[3] - b[1]):        # (never through a line beside it)
            out.append((start, i))
            start = i
        acc += b[2] - b[0]
        low = max(low, b[3])
    return [*out, (start, len(boxes))]


def _words_in_parts(img, found, up: float, lang: str, tess: str, path: str, n: int, stop) -> list[tuple] | None:
    """The page read in n parts at the same time, each in a helper process (PyMuPDF holds Python's lock while it reads,
    so threads would take turns). None: not worth it, or something went wrong – it is read in one go."""
    import os
    from .pdf_jobs import Started
    np = _np()
    parts = _split(found.boxes, n)
    if len(parts) < 2:
        return None
    h, w = img.shape[:2]
    groups = [found.boxes[a:b] for a, b in parts]
    edges = [0.0]
    for one, two in zip(groups, groups[1:]):                       # (half-way between the parts: no line in two)
        edges.append((max(b[3] for b in one) + min(b[1] for b in two)) / 2 * up)
    edges.append(float(h))
    cuts = []
    for some, y0, y1 in zip(groups, edges, edges[1:]):
        pad = 0.6 * max(b[3] - b[1] for b in some) * up
        cuts.append((max(0, int(min(b[0] for b in some) * up - pad)), max(int(y0), int(min(b[1] for b in some) * up - pad)),
                     min(w, int(max(b[2] for b in some) * up + pad)), min(int(y1), int(max(b[3] for b in some) * up + pad))))
    jobs, files = [], []
    try:
        for i, (x0, y0, x1, y1) in enumerate(cuts[1:]):
            files.append(f"{path}.part{i + 1}.npy")              # (beside the page's own temporary file)
            np.save(files[-1], img[y0:y1, x0:x1], allow_pickle=False)
            jobs.append(Started("scan_part", picture=files[-1], languages=lang, tess=tess))
        x0, y0, x1, y1 = cuts[0]
        got = [_ocr_words(np.ascontiguousarray(img[y0:y1, x0:x1]), lang, tess)]
        while jobs:
            got.append(jobs.pop(0).result(stop))
    except InterruptedError:
        raise
    except Exception:  # noqa: BLE001 – read in one go instead
        return None
    finally:
        for j in jobs:
            j.drop()
        for f in files:
            try:
                os.remove(f)
            except OSError:
                pass
    return [(wd[0] + cuts[i][0], wd[1] + cuts[i][1], wd[2] + cuts[i][0], wd[3] + cuts[i][1], wd[4],
             wd[5] + 10_000 * i, wd[6]) for i, ws in enumerate(got) for wd in ws]


def _page_words(img, found, up: float, langs, tess: str, path: str, stop=None) -> list[tuple]:
    """The reader's words of a page, without a border it took for letters (that isn't a bad reading of the text). A full
    page on a PC with four cores is read in parts at the same time."""
    import os
    from .ocr import _lang
    n = HELPERS if HELPERS is not None else min(4, os.cpu_count() or 1)
    words = None
    if found is not None and n >= 2 and sum(b[2] - b[0] for b in found.boxes) > 7 * img.shape[1] / up:
        words = _words_in_parts(img, found, up, _lang(langs), tess, path, n, stop)
    rows: dict[tuple, list] = {}
    for w in words if words is not None else _ocr_words(img, _lang(langs), tess):
        rows.setdefault((w[5], w[6]), []).append(w)
    return [w for row in rows.values() for w in _no_ornaments(row)]


def _nothing(disp, rot, langs, found, started) -> dict:
    return {"lines": [], "area": list(disp), "rot": rot, "variant": "as scanned", "score": 0.0, "sharpness": 0.0,
            "tried": [], "seconds": round(time.monotonic() - started, 1), "languages": langs, "left": found.left}


def _read_alone(gray, box, langs, tess: str, part: bool = False) -> list[tuple]:
    """One line (or a part of it) read by itself: words with their places in the page's picture."""
    import cv2
    from .ocr import _lang
    from .text_areas import alone
    if box[2] - box[0] < 3 or box[3] - box[1] < 6:
        return []
    g, dx, dy = alone(gray, box, part=part)
    # the reader now and then gives nothing at all for a word it reads well a little smaller
    for k in (1.0, 0.7):
        pic = g if k == 1.0 else cv2.resize(g, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        got = _ocr_words(cv2.cvtColor(pic, cv2.COLOR_GRAY2RGB), _lang(langs), tess)
        if any(c.isalnum() for w in got for c in w[4]):
            break
    return sorted((x0 / k - dx, y0 / k - dy, x1 / k - dx, y1 / k - dy, t) for x0, y0, x1, y1, t, _b, _l in got)


def _languages_in(gray, found, hint: list[str], tess: str) -> tuple[list[str], list[str]]:
    """(the languages to read this page in, language files it needs that aren't on this PC). The script is seen in the
    picture – words that hang from a top line – and which of Bengali / Hindi it is comes from a short read of one or
    two such lines (~0.1 s each). English is always read along (names, numbers, English words)."""
    from . import text_areas as ta
    from .ocr import HEADLINE, INDIC, installed_languages, script_share
    have = installed_languages()
    # English, and what was chosen elsewhere in the app – but no Bengali / Hindi that isn't on this page
    langs = ["eng"] + [c for c in hint if c != "eng" and c not in HEADLINE and c in have]
    if found is None:                                  # (no detector: what was chosen, as before)
        return ["eng"] + [c for c in hint if c != "eng" and c in have], []
    lines = ta.headline_lines(gray, found)
    # (languages of one script: the chosen one, or the first on this PC)
    twins = {"hin", "mar", "nep", "san"}, {"ben", "asm"}, {"pan"}
    picks = [next((c for c in hint if c in t and c in have), next((c for c in HEADLINE if c in t and c in have), None))
             for t in twins]
    picks = [c for c in picks if c]
    if lines and picks:
        # the lines with the most such words first (a single short word is easily misread), then some over the page
        best = sorted(lines, key=lambda t: -t[0])
        rest = [t for t in lines if t not in best[:2] and t[0] >= 2]
        few = best[:2] + rest[::max(1, math.ceil(len(rest) / 3))]
        letters = dict.fromkeys(picks, 0)
        lines_of = dict.fromkeys(picks, 0)

        def script(box, order):
            # read in all of them at once: alone, the Hindi reader turns Bengali into Devanagari letters
            text = "".join(ch for w in _read_alone(gray, box, order, tess) for ch in w[4] if ord(ch) >= 0x0900)
            return next(((c, len(text)) for c in order if len(text) >= 3 and script_share(text, c) >= 0.7), (None, 0))
        for n, (_n, b) in enumerate(few):
            if n and len(picks) == 1:
                break
            c, k = script(b, picks)
            if c and not letters[c] and any(letters.values()) and script(b, picks[::-1])[0] != c:
                continue                               # (another script than so far: only when read twice alike)
            if c:
                letters[c] += k
                lines_of[c] += 1
        main = max(picks, key=lambda c: letters[c])
        # (a second script counts only with a good part of the page: with the Punjabi file on the PC two misread words
        #  of a Bengali letter added Punjabi, and the page took half as long again)
        langs += [c for c in picks if letters[c] and
                  (c == main or (lines_of[c] >= 2 and letters[c] >= 0.4 * letters[main]))]
    if lines and not any(c in HEADLINE for c in langs) and not picks:
        # Bengali or Hindi, but neither is on this PC. Sure only when several words of a line hang from a top line
        # and the line makes no sense as English (a table's border looks a little like a top line too)
        sure = [b for n, b in lines if n >= 3]
        if sure:
            eng = [w[4] for b in sure[:2] for w in _read_alone(gray, b, ["eng"], tess)]
            if not any(ta.is_ornament(t) for t in eng) and word_score(eng, _spell())[0] < 0.5:
                return langs, ["ben", "hin"]
    if len(langs) == 1 and not lines:
        # a script without a top line (Tamil, Gujarati …), or a Bengali page whose top line wasn't seen: when a line
        # makes no sense as English the other Indian languages on this PC are tried
        wide = sorted(found.boxes, key=lambda b: b[0] - b[2])[:2]
        eng = [w[4] for b in wide for w in _read_alone(gray, b, ["eng"], tess)]
        if word_score(eng, _spell())[0] < 0.5:
            best = None
            for c in (c for c in INDIC if c in have):
                t = " ".join(w[4] for b in wide for w in _read_alone(gray, b, [c], tess))
                n = script_share(t, c) * word_score(t.split())[1]
                if script_share(t, c) >= 0.6 and (best is None or n > best[0]):
                    best = (n, c)
            if best:
                langs.append(best[1])
    return langs, []


def _mend(gray, found, words: list[tuple], langs, tess: str, stop=None) -> list[tuple]:
    """After the page reading, with the lines the detector found:
    * the words on one found line are one line (the reader gave "অভিভাবকদের" / "জন্য বসার …" as two), and a word's box
      that reaches over two lines gets its line's height;
    * a line that came back empty is read by itself (in halves if need be – as the OCR tool does since Phase 96);
    * a Bengali / Hindi word read as Latin letters ("TWAT" for বজ্রপাত) is read again in its own language;
    * words joined by mistake are cut at the gap in the picture."""
    from . import restore, text_areas as ta
    from .ocr import INDIC, has_headline, read_strip, script_share
    own = [c for c in langs if c in INDIC]
    first = 200_000                                    # (line numbers the reader itself never uses)

    def halt():
        if stop is not None and stop.is_set():
            raise InterruptedError("stopped")

    def on_line(w, i):
        b = found.boxes[i]
        h = b[3] - b[1]
        y0, y1 = w[1], w[3]
        if _hangs(w[4]) and y1 - y0 > 0.72 * h:       # (its signs above and below make the box reach the next lines)
            y0, y1 = b[1] + 0.14 * h, b[3] - 0.14 * h
        elif y1 - y0 > 1.02 * h or y1 - y0 < 0.3 * h or abs((y0 + y1) - (b[1] + b[3])) > 0.4 * h:
            y0, y1 = b[1] + 0.1 * h, b[3] - 0.1 * h
        return w[0], y0, w[2], y1, w[4], first + i, 0

    lines: dict[int, list] = {}
    rest = []
    for w in words:
        i = next((i for i, b in enumerate(found.boxes) if ta.belongs(w, b)), None)
        if i is None:
            rest.append(w)
        else:
            lines.setdefault(i, []).append(on_line(w, i))
    empty = set(ta.missed(gray, found, [w for ws in lines.values() for w in ws]))
    for i, b in enumerate(found.boxes):
        if b not in empty:
            continue
        halt()
        g, dx, dy = ta.alone(gray, b)
        # (Phase 133A: a word that hangs from a top line is read in its own language first – with English first the
        # reader made "i" of বাউটি, and the word stayed a picture)
        hangs = bool(own) and has_headline(g, 0.6, 2.3)       # (measured: Bengali lines yes, English ones no)
        got = _read_alone(gray, b, own + [c for c in langs if c not in own] if hangs else langs, tess)
        if not any(c.isalnum() for w in got for c in w[4]):
            got = [(w["box"][0] - dx, w["box"][1] - dy, w["box"][2] - dx, w["box"][3] - dy, w["text"])
                   for w in read_strip(g, langs, tess, 0.6 * (b[3] - b[1]))]
        got = _no_ornaments(got)
        if sum(len(w[4]) for w in got) > sum(len(w[4]) for w in lines.get(i, [])):
            lines[i] = [on_line(w, i) for w in got]
    if not own:
        return rest + [w for ws in lines.values() for w in ws]

    dicts: dict = {}

    def known(t: str) -> bool:
        if not dicts:                                  # (0.5 s for two of them – only when there is a word to judge)
            dicts.update(restore.indic_dictionaries() or {"": None})
        core = restore._split(t)[1] or t
        dic = dicts.get(restore.script_of(core))
        return dic is not None and dic.known(core)

    spell = _spell() if "eng" in langs else None
    tries = 0
    for i, ws in lines.items():
        if not any(script_share(w[4], c) >= 0.6 for w in ws for c in own):
            continue
        b = found.boxes[i]
        for n, w in enumerate(ws):
            t = _core(w[4])
            if len(t) < 2 or not t.isascii() or not t.isalpha() or tries >= 16:
                continue
            if not t.isupper() and spell is not None and not spell.unknown([t.lower()]):
                continue                               # ("of" between Bengali words is "of")
            latin = sum(1 for x in ws if _core(x[4]).isascii() and _core(x[4]).isalpha()) - 1
            mostly = latin < sum(1 for x in ws if _foreign(x[4]))
            halt()
            tries += 1
            box = (w[0], b[1], w[2], b[3])
            new = [t for t in ("".join(g_[4] for g_ in _read_alone(gray, box, own, tess, part)).rstrip(":;'|")
                               for part in (False, True)) if t and max(script_share(t, c) for c in own) >= 0.99]
            if new and (has_headline(ta._crop(gray, box, found.lean)[0], 0.8, 2.3) or
                        (mostly and any(len(t) >= 3 and known(t) for t in new))):
                ws[n] = w[:4] + (next((t for t in new if known(t)), new[0]),) + w[5:]
    halt()
    return rest + ta.split_joined(gray, found, [w for ws in lines.values() for w in ws],
                                  lambda box: "".join(w[4] for w in _read_alone(gray, box, own, tess, True)), known)


# ================================================================== the editor's view of the lines
def blocks(doc: fitz.Document, pno: int, lines: list[dict] | None = None) -> list:
    """The recognised lines as text blocks for the editor (unrotated page coordinates, like all others)."""
    from .pdf_edit import TextBlock
    page = doc[pno]
    der = page.derotation_matrix
    out = []
    for ln in (load(doc, pno) if lines is None else lines):
        words = ln["words"]
        if not words and not ln.get("path"):
            continue
        r = fitz.Rect(ln["rect"]) * der
        r.normalize()
        if ln.get("path"):                                       # Phase 133A
            unsure = bool(ln.get("unsure"))
            out.append(TextBlock(pno, tuple(r), "" if unsure else " ".join(w["t"] for w in words), ln["font"], ln["size"],
                                 ln["ink"], bool(words) and all(w.get("b") for w in words), False, bool(ln.get("serif")),
                                 False, "center", single=True, sizes=(ln["size"],), scan=ln["id"], curve=True,
                                 unsure=unsure))
            continue
        out.append(TextBlock(pno, tuple(r), " ".join(w["t"] for w in words), ln["font"], ln["size"], ln["ink"],
                             all(w.get("b") for w in words), all(w.get("i") for w in words),
                             bool(ln.get("serif")), bool(ln.get("mono")), ln.get("align", "left"),
                             single=True, sizes=(ln["size"],), scan=ln["id"]))
    return out


def curve_at(doc: fitz.Document, pno: int, x: float, y: float) -> int:
    """The id of the curved text whose letters lie at a point (display coordinates), 0 – none."""
    from . import scan_curve
    best = (1e9, 0)
    for ln in load(doc, pno):
        if ln.get("path"):
            d = scan_curve.away(ln, x, y)
            if d < best[0]:
                best = (d, ln["id"])
    return best[1] if best[0] < 1.0 else 0


def place_curve(ln: dict) -> None:
    """The box round a curved line, from its path (after it was moved, turned or typed anew)."""
    from . import scan_curve
    scan_curve.place(ln)


def moved_line(ln: dict, old: fitz.Rect, new: fitz.Rect) -> dict:
    """Phase 133A: a curved or slanted line that went along with the thing it is on (box `old` → `new`)."""
    kx, ky = new.width / max(1e-6, old.width), new.height / max(1e-6, old.height)
    at = lambda x, y: [round(new.x0 + (x - old.x0) * kx, 2), round(new.y0 + (y - old.y0) * ky, 2)]   # noqa: E731
    out = dict(ln, pic=1, path=dict(ln["path"], pts=[at(x, y) for x, y in ln["path"]["pts"]]))
    out["path"]["h"] = round(ln["path"]["h"] * (kx + ky) / 2, 3)
    out["size"] = round(ln["size"] * (kx + ky) / 2, 2)
    out["k"] = ln["k"] / max(1e-6, (kx + ky) / 2)            # (its strip stays as it is: more of its points to one here)
    place_curve(out)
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


def picture_pngs(rgb, alpha) -> tuple[bytes, bytes]:
    """A see-through patch as _put_picture() stores it: its picture and its see-through layer (any thread)."""
    cv2, np = _cv2(), _np()
    return tuple(cv2.imencode(".png", a)[1].tobytes()
                 for a in (np.ascontiguousarray(rgb[:, :, 2::-1]), np.ascontiguousarray(alpha)))


def _put_picture(page: fitz.Page, disp: fitz.Rect, rgb, alpha=None, jpeg: bool = False, pngs=None) -> int:
    """Place a patch (display coordinates) on the page, upright however the page is turned. `pngs`: picture_pngs() of it,
    made already. Returns the picture's number in the file."""
    rect = fitz.Rect(disp) * page.derotation_matrix
    rect.normalize()
    if alpha is not None and _cv2() is not None:
        # (picture and see-through layer apart: joined first, MuPDF makes hidden pixels black – and that black showed as a dotted
        #  line round the patch when the page was zoomed)
        pic, mask = pngs or picture_pngs(rgb, alpha)
        return page.insert_image(rect, stream=pic, mask=mask, keep_proportion=False, rotate=page.rotation)
    pix = _pixmap(rgb, alpha)
    if jpeg and alpha is None:
        return page.insert_image(rect, stream=pix.tobytes("jpg", jpg_quality=92), keep_proportion=False,
                                 rotate=page.rotation)
    return page.insert_image(rect, pixmap=pix, keep_proportion=False, rotate=page.rotation)


def _clear_text(page: fitz.Page, spans: list[tuple[float, float]], ln: dict) -> None:
    """Text written into the line earlier (and an invisible OCR layer) between x positions goes for real."""
    pad = max(0.6, 0.08 * ln["size"])
    for a, b in spans:
        if b - a < 0.3:
            continue
        cut = 0.2 * (b - a) if b - a < 4 else 0.8
        # Phase 129: a letter goes when its whole box is touched, and a box is much taller than its letter – so only a
        # narrow band above the baseline is given: a word typed into the next line went too
        deep = min(ln["base"] - ln["top"], ln["size"])
        band = (ln["base"] - 0.5 * deep, ln["base"] - 0.15 * deep) if ln.get("lim") else \
            (ln["top"] - pad, ln["bottom"] + pad)
        inner = fitz.Rect(a + cut, band[0], b - cut, band[1]) * page.derotation_matrix
        inner.normalize()
        if page.get_text("text", clip=inner).strip():
            page.add_redact_annot(inner, fill=False)
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)


def _cover(g, paper: float, ink: float):
    """How much of each pixel is ink (0–1), for dark letters on light paper or light letters on a dark band."""
    np = _np()
    if ink > paper:
        return np.clip((g - paper - 6) / max(20.0, ink - paper - 6), 0, 1)
    return np.clip((paper - 6 - g) / max(20.0, paper - 6 - ink), 0, 1)


def _reach(ln: dict, up: float, down: float) -> tuple[float, float]:
    """(top, bottom) of a line with some room around it – never into the line above or below it when the lines stand
    so close that a vowel sign of one nearly touches the other (Phase 129, `_keep_apart`)."""
    lo, hi = ln.get("lim") or (None, None)
    top, bottom = ln["top"] - up, ln["bottom"] + down
    return (top if lo is None else max(top, lo)), (bottom if hi is None else min(bottom, hi))


def _own_ink(gray, ln: dict, lo: int | None, hi: int | None, row=None):
    """Which pixels of a strip belong to this line when another one nearly touches it: a sign that reaches over the
    border (rows `lo` / `hi`) goes with the line that holds the most of it – cut at the border, a speck of a removed
    word stayed behind and a moved one lost its tip. None: no line that close (or no OpenCV)."""
    np = _np()
    cv2 = _cv2()
    if cv2 is None or lo is None and hi is None:
        return None
    rows = None
    if row is not None:                                      # (the rows that are surely one line's or the other's)
        up, down = ln.get("near") or (None, None)
        lim, s_ = ln.get("lim") or (None, None), 0.2 * ln["size"]
        up = up if up is not None else (lim[0] - s_ if lim[0] is not None else -1e6)
        down = down if down is not None else (lim[1] + s_ if lim[1] is not None else 1e6)
        rows = (row(ln["base"] - float(ln.get("xh") or 0.55 * (ln["base"] - ln["top"]))), row(ln["base"]) + 1, row(up) if up > -1e5 else -1,
                row(down) if down < 1e5 else 10**9)
    lo, hi = max(0, lo or 0), min(gray.shape[0], gray.shape[0] if hi is None else hi)
    thr = (float(ln.get("paperv", 240)) + float(ln.get("inkv", 60))) / 2
    ink = gray < thr
    n, lab = cv2.connectedComponents(ink.astype(np.uint8))
    inside = np.zeros(gray.shape[0], bool)
    inside[lo:hi] = True
    size = np.bincount(lab.ravel(), minlength=n)
    part = np.bincount(lab[inside].ravel(), minlength=n) / np.maximum(1, size)
    mine = part > 0.5
    mine[0] = False
    ours = mine[lab]
    both = (part > 0.12) & (part < 0.88)                    # Phase 133A: a sign of one line touches a letter of the other
    both[0] = False
    if rows is not None and both.any():
        kern = np.ones((3, 3), np.uint8)
        for k in np.flatnonzero(both):
            shape = lab == k
            ys, xs = np.nonzero(shape)
            y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
            s = shape[y0:y1, x0:x1].astype(np.uint8)
            at = np.arange(y0, y1)
            a = s * ((at >= rows[0]) & (at < rows[1]))[:, None].astype(np.uint8)       # (surely this line's)
            b = s * ((at < rows[2]) | (at >= rows[3]))[:, None].astype(np.uint8)       # (surely the other's)
            if not a.any() or not b.any():
                continue
            thin = s
            for _ in range(3):                                  # (where two strokes only touch, a hair less parts them)
                thin = cv2.erode(cv2.copyMakeBorder(thin, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0),
                                 cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3)))[1:-1, 1:-1]
                m, l2 = cv2.connectedComponents(thin)
                ia, ib = np.unique(l2[(a > 0) & (thin > 0)]), np.unique(l2[(b > 0) & (thin > 0)])
                if not len(ia) or not len(ib):
                    break
                if not np.intersect1d(ia, ib).size:
                    a = a | np.isin(l2, ia[ia > 0]).astype(np.uint8)
                    b = b | np.isin(l2, ib[ib > 0]).astype(np.uint8)
                    break
            free = s & (1 - a) & (1 - b)
            for _ in range(int(y1 - y0)):                       # (both grow through the ink till they meet)
                a2 = cv2.dilate(a, kern) & free
                b2 = cv2.dilate(b, kern) & free & (1 - a2)
                if not a2.any() and not b2.any():
                    break
                a, b = a | a2, b | b2
                free = free & (1 - a2) & (1 - b2)
            ours[y0:y1, x0:x1][s > 0] = a[s > 0] > 0
    # (the soft edge of a letter goes with it: the nearer ink decides)
    d_ours = cv2.distanceTransform((~ours).astype(np.uint8), cv2.DIST_L2, 3)
    d_other = cv2.distanceTransform((~((lab > 0) & ~ours)).astype(np.uint8), cv2.DIST_L2, 3)
    return (inside[:, None] | (d_ours <= 3)) & (d_ours <= d_other)


def _letters_mask(gray, ln: dict, rows: tuple[int, int], px_per_pt: float):
    """The letters' ink in a strip of picture (1 = ink): long straight lines (borders, underlines) excluded,
    grown a little so the soft edges of the letters go too."""
    np = _np()
    cv2 = _cv2()
    thr = (float(ln.get("paperv", 240)) + float(ln.get("inkv", 60))) / 2
    light = float(ln.get("inkv", 60)) > float(ln.get("paperv", 240))          # (Phase 129: light on a dark band)
    mask = ((gray > thr) if light else (gray < thr)).astype(np.uint8)
    keep = np.zeros_like(mask)
    keep[max(0, rows[0]):max(0, rows[1]), :] = 1
    if cv2 is None:
        return mask & keep
    hh = max(4, int((ln["base"] - ln["top"]) * px_per_pt))
    long_ = 9 if any(_hangs(w["t"]) for w in ln.get("words", [])) else 1.4         # (Phase 129: not their top line)
    lines_h = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, max(9, int(long_ * hh))), np.uint8))
    lines_v = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((max(9, int(1.8 * hh)), 1), np.uint8))
    mask = mask & (1 - lines_h) & (1 - lines_v) & keep
    grow = max(1, int(round(0.09 * ln["size"] * px_per_pt)))
    if ln.get("soft"):                                    # (Phase 133A: an unrolled strip is finer than its picture – the
        grow = max(grow, int(math.ceil(4.2 * ln["soft"])))         #  faint halo round its letters is wider)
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


def _bare(img, box, mask, ln: dict, px_per_pt: float):
    """The piece `box` of a scan with its masked letters gone. Phase 133A: bare paper measured round about (scan_fill) –
    the old filling drew the dark of a letter standing close by into the gap, a smudge between two lines."""
    np = _np()
    cv2 = _cv2()
    x0, y0, x1, y1 = box
    part = img[y0:y1, x0:x1]
    if cv2 is None:
        return _fill(part, mask, ln, px_per_pt)
    from . import scan_fill
    H, W = img.shape[:2]
    pad = max(12, int(1.2 * (y1 - y0)))
    a, b, c, d = max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad)
    crop = img[b:d, a:c]
    three = np.repeat(crop[:, :, None], 3, axis=2) if crop.ndim == 2 else np.ascontiguousarray(crop[:, :, :3])
    m = np.zeros(three.shape[:2], bool)
    m[y0 - b:y1 - b, x0 - a:x1 - a] = mask > 0
    near = np.zeros(m.shape, bool)
    near[y0 - b:y1 - b, x0 - a:x1 - a] = True
    k = (300 / 72) / px_per_pt
    if k < 0.77:                                           # (a finer scan is filled at 300 dpi – far less work – and
        h, w = m.shape                                      #  only the letters' pixels take the result, as in Phase 69)
        size = (max(1, int(round(w * k))), max(1, int(round(h * k))))
        small = cv2.resize(three, size, interpolation=cv2.INTER_AREA)
        ms = cv2.resize(m.astype(np.uint8) * 255, size, interpolation=cv2.INTER_AREA) > 0
        ns = cv2.resize(near.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0
        big = cv2.resize(scan_fill.paint_paper(small, ms, scan_fill.paper_of(small, ns)), (w, h),
                         interpolation=cv2.INTER_LINEAR)
        soft = cv2.GaussianBlur(m.astype(np.float32), (0, 0), 1.5)
        soft = np.maximum(soft, m.astype(np.float32))[:, :, None]
        done = np.clip(three * (1 - soft) + big * soft + 0.5, 0, 255).astype(np.uint8)
    else:
        done = scan_fill.paint_paper(three, m, scan_fill.paper_of(three, near))
    done = done[y0 - b:y1 - b, x0 - a:x1 - a]
    return cv2.cvtColor(done, cv2.COLOR_RGB2GRAY) if part.ndim == 2 else done


def _scan_picture(page: fitz.Page, need: fitz.Rect, under: bool = False):
    """The scan picture under an area (display coordinates) when it can be changed in place: it covers the
    area, nothing is drawn over it there, it is used only once in the document, plain RGB / grey pixels without
    transparency, and upright on screen. Returns (xref, pixmap, display->pixel matrix) or None. `under` (Phase 133A):
    pictures lying on top of it don't matter (its paper is made white under a stamp that was moved)."""
    from .pdf_edit import _placements
    doc = page.parent
    unrot = fitz.Rect(need) * page.derotation_matrix
    unrot.normalize()
    from .pdf_edit import image_infos                    # (Phase 69: without decoding every picture)
    infos = [i for i in image_infos(doc, page.number) if i.get("xref")]
    infos = [i for i in infos if fitz.Rect(i["bbox"]).intersects(unrot) and not _clear_there(doc, i, unrot)]
    holds = [n for n, i in enumerate(infos) if fitz.Rect(i["bbox"]).contains(unrot)]
    if not holds:
        return None
    n = holds[0] if under else holds[-1]
    info = infos[n]
    if not under and any(fitz.Rect(i["bbox"]).intersects(unrot) for i in infos[n + 1:]):
        return None                                   # another picture lies on top there
    xref = info["xref"]
    try:
        if _placements(doc, xref) != 1:
            return None
        for key in ("SMask", "Mask", "Decode", "ImageMask"):
            if doc.xref_get_key(xref, key)[0] not in ("null",) and not (key == "SMask" and _hides_nothing(doc, xref)):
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


def _clear_there(doc, info: dict, area: fitz.Rect) -> bool:
    """31 Dec 2026 (the owner's recording: the word he typed was blacker than its line): a picture on the page that is wholly see-through
    in this area – a border that was moved is one as large as the page, with nothing in its middle. It is no reason to lay a patch over
    the scan instead of changing its own pixels."""
    np = _np()
    try:
        kind, ref = doc.xref_get_key(info["xref"], "SMask")
        if kind != "xref":
            return False
        mask = int(ref.split()[0])
        kept = getattr(doc, "_udp_masks", None)
        if kept is None:
            kept = doc._udp_masks = {}
        key = (mask, doc.xref_get_key(mask, "Length")[1])
        if key not in kept:
            pix = fitz.Pixmap(doc, mask)
            if pix.n != 1:
                return False
            while len(kept) > 12:
                kept.pop(next(iter(kept)))
            kept[key] = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width].copy()
        a = kept[key]
        r = fitz.Rect(area & fitz.Rect(info["bbox"])) * ~fitz.Matrix(info["transform"]) * fitz.Matrix(a.shape[1], a.shape[0])
        r.normalize()
        part = a[max(0, int(r.y0) - 1):int(math.ceil(r.y1)) + 1, max(0, int(r.x0) - 1):int(math.ceil(r.x1)) + 1]
        return part.size > 0 and int(part.max()) <= 8
    except Exception:  # noqa: BLE001 – (then it counts as something that lies there)
        return False


def _hides_nothing(doc, xref: int) -> bool:
    """Phase 133A (the owner opens his PNG itself): a picture's transparency layer that is solid all over. Most PNGs carry one;
    because of it no edit went into the scan's own pixels – each was a patch laid over it."""
    kind, ref = doc.xref_get_key(xref, "SMask")
    if kind != "xref":
        return False
    mask = int(ref.split()[0])
    cache = _pix_cache(doc)
    key = ("solid", mask, doc.xref_get_key(mask, "Length")[1])
    solid = getattr(doc, "_udp_solid", None)
    if solid is None:
        solid = {}
        try:
            doc._udp_solid = solid
        except AttributeError:
            solid = cache
    if key not in solid:
        pix = fitz.Pixmap(doc, mask)
        solid[key] = pix.n == 1 and int(_np().frombuffer(pix.samples, dtype=_np().uint8).min()) >= 250
    return bool(solid[key])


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
    arr = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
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
    W, H = pix.width, pix.height
    img = _pixels_now(xref, pix)
    orig = img.copy()
    k = to_px.a
    soft = 2.0 / k                                     # (Phase 133A: two of the picture's own pixels – on a coarse one the soft
    pad = max(0.6, 0.08 * ln["size"], soft)            #  top edge of the letters stayed behind as a faint row of dashes)
    gone: list = []
    for a, b in spans:
        lim = ln.get("lim") or (None, None)
        far = 0.95 * ln["size"]                         # (enough of a line that close to see which ink is whose: whole letters)
        x0, y0, x1, y1 = _px(fitz.Rect(a, ln["top"] - (pad if lim[0] is None else far), b,
                                       ln["bottom"] + (pad if lim[1] is None else far)), to_px, W, H)
        up = ln["top"] - (max(0.35, soft) if lim[0] is None else far)
        down = ln["bottom"] + (max(0.7, soft) if lim[1] is None else far)
        if x1 - x0 < 1 or y1 - y0 < 1:
            continue
        part = img[y0:y1, x0:x1]
        g = part if part.ndim == 2 else _gray(part)
        t0 = int(round(up * to_px.d + to_px.f)) - y0
        t1 = int(round(down * to_px.d + to_px.f)) - y0
        mask = _letters_mask(g, ln, (t0, t1), k)
        own = _own_ink(g, ln, *(None if v is None else int(round(v * to_px.d + to_px.f)) - y0 for v in lim),
                       row=lambda v, y0=y0: int(round(v * to_px.d + to_px.f)) - y0)
        if own is not None:
            mask = mask & own
        if mask.any():
            gone.append((x0, y0, x1, y1, mask))
    if gone:                                               # (Phase 133A: all of them filled in one go)
        x0, y0 = min(g[0] for g in gone), min(g[1] for g in gone)
        x1, y1 = max(g[2] for g in gone), max(g[3] for g in gone)
        whole = np.zeros((y1 - y0, x1 - x0), np.uint8)
        for a0, b0, a1, b1, m in gone:
            whole[b0 - y0:b1 - y0, a0 - x0:a1 - x0] |= (np.asarray(m) > 0).astype(np.uint8)
        img[y0:y1, x0:x1] = _bare(img, (x0, y0, x1, y1), whole, ln, k)
    paper, ink = float(ln.get("paperv", 240)), float(ln.get("inkv", 60))
    for x0w, x1w, shift in moves:
        lim = ln.get("lim") or (None, None)
        far = 0.95 * ln["size"]
        sx0, sy0, sx1, sy1 = _px(fitz.Rect(x0w - 0.4, ln["top"] - (pad if lim[0] is None else far), x1w + 0.4,
                                           ln["bottom"] + (pad if lim[1] is None else far)), to_px, W, H)
        dx_px, dy_px = int(round(shift * k)), int(round(dy * to_px.d))
        tx0, ty0 = sx0 + dx_px, sy0 + dy_px
        tx1, ty1 = tx0 + (sx1 - sx0), ty0 + (sy1 - sy0)
        if tx0 < 0 or ty0 < 0 or tx1 > W or ty1 > H or sx1 <= sx0 or sy1 <= sy0:
            return False                              # (checked before anything was changed on the page)
        src = orig[sy0:sy1, sx0:sx1].astype(np.float32)
        g = src if src.ndim == 2 else _gray(src.astype(np.uint8)).astype(np.float32)
        # Phase 133A: exactly the ink of each pixel, in the ink's own colour – laid over with their pale edges the moved
        # words came out thinner than the ones that stayed
        alpha = np.clip((paper - g) / (paper - ink), 0, 1) if abs(paper - ink) > 8 else _cover(g, paper, ink)
        alpha = np.where(alpha < 0.05, 0, alpha)
        own = _own_ink(g, ln, *(None if v is None else int(round(v * to_px.d + to_px.f)) - sy0 for v in lim),
                       row=lambda v, y0=sy0: int(round(v * to_px.d + to_px.f)) - y0)
        if own is not None:
            alpha = alpha * own
        full = alpha > 0.9
        if src.ndim == 3:
            col = np.array([int(ln["ink"][i:i + 2], 16) for i in (1, 3, 5)], np.float32)
            src = np.where(full[:, :, None], src, col[None, None, :])
            alpha = alpha[:, :, None]
        else:
            src = np.where(full, src, ink)
        dst = img[ty0:ty1, tx0:tx1].astype(np.float32)
        img[ty0:ty1, tx0:tx1] = np.clip(dst * (1 - alpha) + src * alpha, 0, 255).astype(np.uint8)
    _keep_or_store(page.parent, xref, img)
    return True


def lift(rgb, ln: dict, k: float, ox: float, oy: float, fine: float = 0.0):
    """31 Dec 2026, for the picture shown while typing (`_bake` does the same to the scan itself): (the page without the line's writing, its
    pixels where they are printed, its ink alone for words that move – the last two as RGBA). `rgb`: the page drawn `k` pixels a point, its
    corner at (ox, oy) of the whole; `fine`: the scan's own pixels a point. The tails of the lines above and below stay where they are. None: no OpenCV."""
    np = _np()
    cv2 = _cv2()
    if cv2 is None:
        return None
    H, W = rgb.shape[:2]
    soft = 2.0 / (min(k, fine) if fine > 0 else k)
    pad = max(0.6, 0.08 * ln["size"], soft)
    lim = ln.get("lim") or (None, None)
    far = 0.95 * ln["size"]
    x0, x1 = int((ln["rect"][0] - pad) * k - ox), int((ln["rect"][2] + pad) * k - ox) + 1
    y0 = int((ln["top"] - (pad if lim[0] is None else far)) * k - oy)
    y1 = int((ln["bottom"] + (pad if lim[1] is None else far)) * k - oy) + 1
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None

    def row(v):
        return int(round(v * k - oy)) - y0
    part = rgb[y0:y1, x0:x1]
    g = _gray(part)
    mask = _letters_mask(g, ln, (row(ln["top"] - (max(0.35, soft) if lim[0] is None else far)),
                                 row(ln["bottom"] + (max(0.7, soft) if lim[1] is None else far))), k)
    own = _own_ink(g, ln, *(None if v is None else row(v) for v in lim), row=row)
    if own is not None:
        mask = mask & own
    if not mask.any():
        return None
    bare = rgb.copy()
    bare[y0:y1, x0:x1] = _bare(rgb, (x0, y0, x1, y1), mask, ln, k)
    paper, ink = float(ln.get("paperv", 240)), float(ln.get("inkv", 60))
    gf = g.astype(np.float32)
    alpha = np.clip((paper - gf) / (paper - ink), 0, 1) if abs(paper - ink) > 8 else _cover(gf, paper, ink)
    alpha = np.where(alpha < 0.05, 0, alpha) * (mask > 0)
    col = np.array([int(ln["ink"][i:i + 2], 16) for i in (1, 3, 5)], np.uint8)
    there, moved = np.zeros((H, W, 4), np.uint8), np.zeros((H, W, 4), np.uint8)
    there[y0:y1, x0:x1] = np.dstack([part, (mask > 0).astype(np.uint8) * 255])
    moved[y0:y1, x0:x1] = np.dstack([np.where((alpha > 0.9)[:, :, None], part, col[None, None, :]).astype(np.uint8),
                                     (alpha * 255 + 0.5).astype(np.uint8)])
    return bare, there, moved


_held: dict | None = None   # Phase 104: during one change, the changed pictures wait here and are saved once


def _keep_or_store(doc, xref: int, img) -> None:
    if _held is not None:
        _held[xref] = img
    else:
        _store_picture(doc, xref, img)


def _pixels_now(xref: int, pix):
    """A copy of a picture's pixels as they are now – also while a change waits to be saved."""
    if _held is not None and xref in _held:
        return _held[xref].copy()
    img = _np().frombuffer(pix.samples, dtype=_np().uint8).reshape(pix.height, pix.width, pix.n)
    return img[:, :, 0].copy() if pix.n == 1 else img.copy()


@contextlib.contextmanager
def together(doc):
    """Phase 133A: several changes of one scan as one: its picture is saved once at the end, not after each of them."""
    global _held
    if _held is not None:
        yield
        return
    _held = {}
    try:
        yield
    finally:
        _flush_held(doc)


def settle(doc) -> None:
    """What waits is saved now (the page is about to be looked at)."""
    global _held
    if _held:
        _flush_held(doc)
        _held = {}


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
    Phase 133A: Hindi and Bengali too, laid out with their letters joined. Only when the picture can be changed in place.
    Returns the indexes of the words that were drawn in."""
    np = _np()
    cv2 = _cv2()
    if cv2 is None or page.rotation:
        return set()
    ours = [n for n, p in enumerate(typed) if p["simple"] or p.get("own")]      # (Phase 133A: Bengali and Hindi too)
    if not ours:
        return set()
    need = fitz.Rect()
    for n in ours:
        p = typed[n]
        need |= fitz.Rect(p["x"] - p["lsb"] - 2, base - 1.2 * p["s"], p["x"] + p["w"] + 2, base + 0.6 * p["s"])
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
    if ln.get("soft"):                                    # (Phase 133A: a strip rolled back onto its curve: it says itself)
        sigma = float(ln["soft"])
    elif _screenshot(strip, to_px.a):                     # (Phase 143: a program's own letters aren't blurred at all)
        sigma = 0.0
    ink = np.array([int(ln["ink"][i:i + 2], 16) for i in (1, 3, 5)], np.float32)
    if img.ndim == 2:
        ink = np.array([float(ln.get("inkv", ink.mean()))], np.float32)
    done = set()
    for n in ours:
        p = typed[n]
        got = letters_cover(p, to_px, base)
        if got is None:
            continue
        cov, x0, y0 = got
        # (cut to the picture)
        cx, cy = max(0, -x0), max(0, -y0)
        cov = cov[cy:max(cy, min(cov.shape[0], H - y0)), cx:max(cx, min(cov.shape[1], W - x0))]
        x0, y0 = x0 + cx, y0 + cy
        if cov.size == 0:
            continue
        if not sigma:
            cov = np.clip(cov * float(np.clip(p.get("hv", 1.0), 1.0, 1.5)), 0, 1)      # (as dark as the letters beside it)
        else:
            cov = _as_heavy(cov, p.get("hv", 1.0))
            cov = np.clip(cv2.GaussianBlur(cov, (0, 0), sigma) * (1.08 if p.get("hv", 1.0) == 1.0 else 1.0), 0, 1)
        dst = img[y0:y0 + cov.shape[0], x0:x0 + cov.shape[1]].astype(np.float32)
        a = cov if dst.ndim == 2 else cov[:, :, None]
        col = ink[0] if dst.ndim == 2 else ink[None, None, :]
        meet = np.maximum if float(ln.get("inkv", 60)) > float(ln.get("paperv", 240)) else np.minimum
        img[y0:y0 + cov.shape[0], x0:x0 + cov.shape[1]] = np.clip(dst * (1 - a) + meet(dst, col) * a, 0, 255).astype(np.uint8)
        done.add(n)
    if not done:
        return set()
    _keep_or_store(doc, xref, img)
    _hidden_text(doc, page, [typed[n] for n in sorted(done)], base)
    return done


def _screenshot(strip, per_pt: float) -> bool:
    """A line of a screenshot: few pixels to a point, and a paper of exactly one colour – no camera, no scanner."""
    np = _np()
    if strip.size == 0 or per_pt > 2.6:
        return False
    g = strip if strip.ndim == 2 else strip.astype(np.int32) @ np.array([65536, 256, 1][:strip.shape[2]], np.int32)
    _v, n = np.unique(g, return_counts=True)
    return bool(n.max() > 0.35 * g.size)


def _as_heavy(cov, heavy: float):
    """Strokes made a hair thicker or thinner until they hold as much ink as the printed ones (`heavy` times the font's)."""
    np, cv2 = _np(), _cv2()
    if 0.97 < heavy < 1.04 or not cov.any():
        return cov
    was = float(cov.sum())
    kern = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    for _ in range(3):
        next_ = cv2.dilate(cov, kern) if heavy > 1 else cv2.erode(cov, kern)
        a, b = float(cov.sum()) / was, float(next_.sum()) / was
        if (b >= heavy) if heavy > 1 else (b <= heavy):
            t = (heavy - a) / (b - a) if abs(b - a) > 1e-6 else 0.0
            return cov * (1 - t) + next_ * t
        cov = next_
    return np.clip(cov, 0, 1)


def letters_cover(p: dict, to_px, base: float):
    """How much of each pixel a typed word covers (0–1), drawn at the pixels of a picture: (cover, x0, y0) – its top left
    pixel. The word is laid out flat on a page of its own and drawn at the picture's scale, as wide as its stretch says."""
    np = _np()
    size, sx = p["s"], p["sx"]
    flat = fitz.open()
    try:
        wide = max(60.0, size * (0.9 * len(p["t"]) + 3))
        fp = flat.new_page(width=wide, height=4 * size)
        _type_now(flat, fp, p["choice"], p["t"], size + p["lsb"] / sx, 2 * size, size, "#000000", p["b"], p["i"],
                  p["lsb"] / sx, p["simple"])
        # flat (size, 2·size) is the word's origin; in the picture that is (x − lsb, base)
        ox = (p["x"] - p["lsb"]) * to_px.a + to_px.e
        oy = base * to_px.d + to_px.f
        a, d = to_px.a * sx, to_px.d
        m = fitz.Matrix(a, 0, 0, d, ox - size * a, oy - 2 * size * d)
        pad = 3
        x0, y0 = int(math.floor(ox + p["lsb"] * to_px.a)) - pad, int(math.floor(oy - 1.35 * size * d)) - pad
        x1 = int(math.ceil(ox + (p["lsb"] + p["w"]) * to_px.a)) + pad
        y1 = int(math.ceil(oy + 0.75 * size * d)) + pad
        clip = fitz.Rect(x0, y0, x1, y1) * ~m
        pix = fp.get_pixmap(matrix=m, clip=clip, alpha=False, colorspace=fitz.csGRAY)
        cov = 1.0 - np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).astype(np.float32) / 255
        return (cov, pix.x, pix.y) if cov.size else None
    finally:
        flat.close()


def _hidden_text(doc, page: fitz.Page, words: list, base: float) -> None:
    """The words drawn into the picture written once more as invisible text (found by search, copied, read aloud)."""
    from .pdf_edit import _register, _rgb, plain_text_layer
    n0 = doc.xref_length()
    try:
        for p in words:
            alias, _f = _register(page, p["choice"], p["b"], p["i"])
            at = fitz.Point(p["x"] - p["lsb"], base)
            kw = {"morph": (at, fitz.Matrix(p["sx"], 0, 0, 1, 0, 0))} if abs(p["sx"] - 1) > 0.004 else {}
            page.insert_text(at, p["t"], fontname=alias, fontsize=p["s"], color=_rgb(p["c"]), render_mode=3, **kw)
    finally:
        plain_text_layer(doc, n0)


def deflate(raw: bytes, level: int = 2) -> bytes:
    """zlib.compress() on all processor cores (Phase 140: 26 MB of a 300-dpi page held the window for 1.1 s): the bytes are
    packed in pieces that together are one ordinary zlib stream, as the program pigz does it."""
    n = min(8, os.cpu_count() or 1)
    if n < 2 or len(raw) < 1 << 20:
        return zlib.compress(raw, level)
    from concurrent.futures import ThreadPoolExecutor
    view, size = memoryview(raw), -(-len(raw) // n)
    parts = [view[i:i + size] for i in range(0, len(raw), size)]

    def pack(k: int) -> bytes:
        c = zlib.compressobj(level, zlib.DEFLATED, -15)
        return c.compress(parts[k]) + c.flush(zlib.Z_FINISH if k == len(parts) - 1 else zlib.Z_SYNC_FLUSH)
    with ThreadPoolExecutor(n) as pool:
        return b"\x78\x01" + b"".join(pool.map(pack, range(len(parts)))) + zlib.adler32(raw).to_bytes(4, "big")


PLAIN_MAX = 80_000_000          # Phase 140b: a picture up to this many bytes (a 300-dpi A4 page: 26 MB) lies unpacked in an open PDF
_pads = itertools.count(1)


def pad_bytes() -> bytes:
    """A few bytes after an unpacked picture, another number each time: the length of its data tells an old state from a new
    one (page_key, _decoded), and unpacked pictures would all be equally long. Readers don't look past the pixels."""
    return bytes(next(_pads) % 4096 + 1)


def pack_plain(doc: fitz.Document) -> int:
    """Phase 140b: the unpacked pictures of a PDF that is about to be saved are packed – on all cores, much quicker than
    MuPDF does it. Not for the PDF you have open: there they lie unpacked so that a page is drawn in a moment. How many."""
    n = 0
    for x in range(1, doc.xref_length()):
        try:
            if doc.xref_get_key(x, "Subtype")[1] != "/Image" or doc.xref_get_key(x, "Filter")[0] != "null":
                continue
            raw = doc.xref_stream_raw(x)
            if not raw or len(raw) < 100_000:
                continue
            w, h, bits = (int(doc.xref_get_key(x, k)[1]) for k in ("Width", "Height", "BitsPerComponent"))
            size = len(raw) // max(1, w * h) * w * h        # (1 or 3 bytes for each pixel, also with a colour profile of its own)
            if bits == 8 and size and size < len(raw) <= size + 4096:
                raw = raw[:size]                          # (without pad_bytes)
            doc.update_stream(x, deflate(raw), compress=False)
            doc.xref_set_key(x, "Filter", "/FlateDecode")
            doc.xref_set_key(x, "DecodeParms", "null")
            n += 1
        except Exception:  # noqa: BLE001 – (an odd object: saved as it is)
            continue
    return n


def is_jpeg(doc, xref: int) -> bool:
    return "DCT" in str(doc.xref_get_key(xref, "Filter")[1])


def jpeg_facts(doc, xref: int) -> tuple[int, int]:
    """(how big its data is, the quality it was saved at)."""
    return len(doc.xref_stream_raw(xref) or b"") or 1, _jpeg_quality(doc, xref)


def jpeg_bytes(img, was: int, q: int) -> bytes | None:
    """A changed JPEG picture's new data (any thread – no document is touched). Phase 69: once, at the picture's own quality
    (read from its JPEG tables), with OpenCV's fast encoder; only if the file would grow by more than half is it saved
    again a little lower."""
    cv2, data = _cv2(), None
    if cv2 is None:
        return None
    src = img if img.ndim == 2 else cv2.cvtColor(_np().ascontiguousarray(img[:, :, :3]), cv2.COLOR_RGB2BGR)
    for qq in (q, max(60, q - 10)):
        ok, enc = cv2.imencode(".jpg", src, [cv2.IMWRITE_JPEG_QUALITY, int(qq)])
        if ok:
            data = enc.tobytes()
            if len(data) <= 1.5 * was:
                break
    return data


def _store_picture(doc: fitz.Document, xref: int, img, data: bytes | None = None) -> None:
    """Write new pixels into a picture object in place (same object, so nothing else in the PDF changes and no
    copy of the old pixels stays behind). A JPEG stays a JPEG (at about its own quality), anything else is
    stored lossless."""
    np = _np()
    H, W = img.shape[:2]
    gray = img.ndim == 2
    jpeg = is_jpeg(doc, xref)
    plain = not jpeg and getattr(doc, "_udp_live", False) and img.nbytes <= PLAIN_MAX
    raw = b"" if jpeg and _cv2() is not None else np.ascontiguousarray(img).tobytes()
    if jpeg:
        was, q = jpeg_facts(doc, xref)
        if data is None:                                 # (Phase 140b: worked out already while the thing was selected)
            data = jpeg_bytes(img, was, q)
        if data is None:
            raw = raw or np.ascontiguousarray(img).tobytes()
            pix = fitz.Pixmap(fitz.csGRAY if gray else fitz.csRGB, W, H, raw, 0)
            for qq in (q, max(60, q - 10)):
                data = pix.tobytes("jpg", jpg_quality=qq)
                if len(data) <= 1.5 * was:
                    break
    elif plain:
        data = raw + pad_bytes()
    else:
        data = deflate(raw)                            # (Phase 133A: 3 times quicker than 6, a tenth larger – Enter took 4 s on a PNG page)
    doc.update_stream(xref, data, compress=False)
    from .pdf_edit import bump
    bump(doc)                                            # (Phase 69: what was cached about the page is stale)
    for key, val in (("Filter", "/DCTDecode" if jpeg else "null" if plain else "/FlateDecode"), ("DecodeParms", "null"),
                     ("ColorSpace", "/DeviceGray" if gray else "/DeviceRGB"), ("BitsPerComponent", "8"),
                     ("Width", str(W)), ("Height", str(H)), ("Length", str(len(data)))):
        doc.xref_set_key(xref, key, val)
    if doc.xref_get_key(xref, "SMask")[0] == "xref":         # (only one that hides nothing comes this far: not needed)
        doc.xref_set_key(xref, "SMask", "null")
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
        up, down = _reach(ln, 0.35, 0.7)
        rows = (int(round((up - disp.y0) * z)), int(round((down - disp.y0) * z)))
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
    up, down = _reach(ln, pad, pad)
    t = max(0, int((up - src_disp.y0) * z))
    u = min(src.shape[0], int(math.ceil((down - src_disp.y0) * z)))
    if b - a < 1 or u - t < 1:
        return None, None
    crop = src[t:u, a:b]
    g = _gray(crop).astype(np.float32)
    paper, ink = float(ln.get("paperv", 240)), float(ln.get("inkv", 60))
    # how much ink covers each pixel; the colour is the ink's own (a soft edge isn't made lighter twice)
    alpha = _cover(g, paper, ink)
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


def _typed_word(doc, page: fitz.Page, ln: dict, text: str, fam, sz: float, sx: float, b: bool, it: bool) -> dict:
    """Everything needed to write a word into a line: its font, size and stretch, the width of its ink and where that
    starts. Phase 133A: Bengali and Hindi in the app's own font, the same one the typing box shows."""
    from . import scan_look
    s = scan_look.script(text)
    choice = scan_look.choice_of(s) if s != "l" and fam is None else None
    if choice is not None:
        box = scan_look.ink_of(text, choice, shaped=True)
        if box is not None:
            return {"t": text, "w": (box[2] - box[0]) * sz * sx, "b": b, "i": it, "f": None, "s": sz, "sx": sx,
                    "choice": choice, "lsb": box[0] * sz * sx, "simple": False, "own": True}
    choice = _font(doc, ln, None, fam, b, it, text)
    width, lsb, simple = _measure_typed(doc, page, choice, text, sz, b, it)
    if simple and not choice.buffer and not it:
        box = scan_look.ink_of(text, choice, b)
        if box is not None:
            width, lsb = (box[2] - box[0]) * sz, box[0] * sz
    if not simple:
        sx = 1.0                                           # (letters borrowed by the text layout: as they are)
    return {"t": text, "w": width * sx, "b": b, "i": it, "f": fam, "s": sz, "sx": sx, "choice": choice,
            "lsb": lsb * sx, "simple": simple}


def _type_now(doc, page: fitz.Page, choice, text: str, x_ink: float, base: float, size: float, color: str,
          bold: bool, italic: bool, lsb: float, simple: bool, sx: float = 1.0) -> None:
    """Write one word as real text with its ink starting at x_ink, on the baseline (display coordinates). `sx`: how wide
    its letters are drawn (Phase 133A)."""
    from . import pdf_edit as pe
    if abs(sx - 1.0) > 0.004 and not page.rotation:
        at = fitz.Point(x_ink - lsb, base)
        if simple:
            alias, _f = pe._register(page, choice, bold, italic)
            page.insert_text(at, text, fontname=alias, fontsize=size, color=pe._rgb(color),
                             morph=(at, fitz.Matrix(sx, 0, 0, 1, 0, 0)))
            return
        flat = fitz.open()                                 # (laid out flat, then shown narrower – the letters stay joined)
        try:
            wide = max(60.0, size * (0.9 * len(text) + 3))
            fp = flat.new_page(width=wide, height=4 * size)
            pe._write(fp, fitz.Rect(size, 0, wide, 4 * size), text, choice, size, color, bold, italic, "left",
                      baseline=2 * size)
            page.show_pdf_page(fitz.Rect(at.x - size * sx, base - 2 * size, at.x + (wide - size) * sx, base + 2 * size),
                               flat, 0, keep_proportion=False)
        finally:
            flat.close()
        return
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

def paragraph(ln: dict, lines: list[dict]) -> list[dict]:
    """The lines of the paragraph a line stands in, from the top: same left edge, about the same size, evenly spaced."""
    left, size = ln["rect"][0], float(ln["size"])
    near = [x for x in lines if not x.get("path") and x["words"] and abs(x["rect"][0] - left) < 0.6 * size and
            0.8 < float(x["size"]) / size < 1.25]
    near.sort(key=lambda x: x["base"])
    at = next((i for i, x in enumerate(near) if x["id"] == ln["id"]), None)
    if at is None:
        return [ln]
    steps = [b["base"] - a["base"] for a, b in zip(near, near[1:]) if b["base"] - a["base"] < 2.4 * size]
    if not steps:
        return [ln]
    pitch = min((d for a, b, d in zip(near, near[1:], (y["base"] - x["base"] for x, y in zip(near, near[1:])))
                 if ln in (a, b)), default=statistics.median(steps))
    if pitch > 2.4 * size:
        return [ln]
    a = b = at
    while a > 0 and near[a]["base"] - near[a - 1]["base"] < 1.18 * pitch:
        a -= 1
    while b < len(near) - 1 and near[b + 1]["base"] - near[b]["base"] < 1.18 * pitch:
        b += 1
    return near[a:b + 1]


def _right_edge(page: fitz.Page, ln: dict, lines: list[dict]) -> float:
    """How far a line may reach: its paragraph's right edge, else the widest text of the page, never off the page."""
    par = paragraph(ln, lines)
    if len(par) == 1:                                        # (a line on its own: as far as the page goes)
        return page.rect.x1 - 1
    most = max(x["rect"][2] for x in par)
    if most < ln["rect"][0] + 14 * float(ln["size"]):     # (a list of short lines: an address)
        most = max(x["rect"][2] for x in lines if not x.get("path"))
    edge = page.rect.x1 - min(24.0, 0.04 * page.rect.width)
    return min(edge, max(most, ln["rect"][2]))


def _take_along(doc, page: fitz.Page, ln: dict, old: list, plan: list) -> list:
    """Words that go on to the next line: a printed one with its own pixels (nothing is read and typed again), a typed one
    with its look."""
    np = _np()
    out = []
    for q, p in zip([None, *plan], plan):
        # (two words that stood side by side stay as far apart as they were)
        keep = {"before": p["x"] - q["x"] - q["w"]} if q is not None else {}
        if not p["img"]:
            out.append({**{k: v for k, v in p.items() if k not in ("x", "src")}, **keep})
            continue
        x0w, x1w = old[p["src"]]["x"]
        lim = ln.get("lim") or (None, None)
        far, pad = 0.95 * ln["size"], max(0.6, 0.08 * ln["size"])
        r = fitz.Rect(x0w - 0.4, ln["top"] - (pad if lim[0] is None else far), x1w + 0.4,
                      ln["bottom"] + (pad if lim[1] is None else far)) & page.rect
        got = _scan_picture(page, r)
        if got is not None:
            _x, pix, to_px = got
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            a, b, c, d = _px(r, to_px, pix.width, pix.height)
            src = img[b:d, a:c]
            src = np.repeat(src, 3, axis=2) if pix.n == 1 else src[:, :, :3]
        else:
            z = float(ln.get("z") or 300 / 72)
            to_px = fitz.Matrix(z, 0, 0, z, -math.floor(r.x0 * z), -math.floor(r.y0 * z))
            src, a, b = _render(page, r, z), 0, 0
        src = src.astype(np.float32)
        g = _gray(src.astype(np.uint8)).astype(np.float32)
        paper, ink = float(ln.get("paperv", 240)), float(ln.get("inkv", 60))
        alpha = np.clip((paper - g) / (paper - ink), 0, 1) if abs(paper - ink) > 8 else _cover(g, paper, ink)
        alpha = np.where(alpha < 0.05, 0, alpha)
        row = lambda v, y0=b: int(round(v * to_px.d + to_px.f)) - y0       # noqa: E731
        own = _own_ink(g, ln, *(None if v is None else row(v) for v in lim), row=row)
        if own is not None:
            alpha = alpha * own
        col = np.array([int(ln["ink"][i:i + 2], 16) for i in (1, 3, 5)], np.float32)
        src = np.where((alpha > 0.9)[:, :, None], src, col[None, None, :])
        out.append({"t": p["t"], "w": p["w"], "b": p["b"], "i": p["i"], "img": False, **keep,
                    "patch": {"rgb": src.astype(np.uint8), "alpha": alpha.astype(np.float32), "z": (to_px.a, to_px.d),
                              "dx": (a - to_px.e) / to_px.a - x0w, "dy": (b - to_px.f) / to_px.d - ln["base"]}})
    return out


def _put_words(doc, page: fitz.Page, words: list, base: float) -> None:
    """Printed words that came from the line above, put into the scan at their new places (else laid over it)."""
    np = _np()
    cv2 = _cv2()
    for p in words:
        q = p["patch"]
        h, w = q["alpha"].shape
        x, y = p["x"] + q["dx"], base + q["dy"]
        need = fitz.Rect(x, y, x + w / q["z"][0], y + h / q["z"][1])
        got = _scan_picture(page, need) if page.rect.contains(need) else None
        if got is None:
            _put_picture(page, need, q["rgb"], (q["alpha"] * 255).astype(np.uint8))
            continue
        xref, pix, to_px = got
        if _held is not None and xref in _held:
            img = _held[xref]
        else:
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            img = img[:, :, 0].copy() if pix.n == 1 else img.copy()
        rgb, alpha = q["rgb"], q["alpha"]
        if cv2 is not None and (abs(to_px.a - q["z"][0]) > 1e-3 or abs(to_px.d - q["z"][1]) > 1e-3):
            size = (max(1, round(w * to_px.a / q["z"][0])), max(1, round(h * to_px.d / q["z"][1])))
            rgb, alpha = cv2.resize(rgb, size), cv2.resize(alpha, size)
            h, w = alpha.shape
        x0, y0 = int(round(x * to_px.a + to_px.e)), int(round(y * to_px.d + to_px.f))
        cx, cy = max(0, -x0), max(0, -y0)
        w, h = min(w, img.shape[1] - x0), min(h, img.shape[0] - y0)
        if w <= cx or h <= cy:
            continue
        a = alpha[cy:h, cx:w]
        dst = img[y0 + cy:y0 + h, x0 + cx:x0 + w].astype(np.float32)
        src = rgb[cy:h, cx:w].astype(np.float32)
        if dst.ndim == 2:
            src = src @ np.array([0.299, 0.587, 0.114], np.float32)
        else:
            a = a[:, :, None]
        img[y0 + cy:y0 + h, x0 + cx:x0 + w] = np.clip(dst * (1 - a) + src * a, 0, 255).astype(np.uint8)
        _keep_or_store(doc, xref, img)


def _flow_on(doc, pno: int, line_id: int, over: list) -> fitz.Rect:
    """The words that didn't fit any more put in front of the paragraph's next line – or on a new line under it when it was
    the last one and there is room. Returns the area that changed (display coordinates)."""
    from .pdf_edit import TextBlock
    page = doc[pno]
    lines = load(doc, pno)
    ln = next(x for x in lines if x["id"] == line_id)
    par = paragraph(ln, lines)
    at = next(i for i, x in enumerate(par) if x["id"] == line_id)
    text = " ".join(p["t"] for p in over)
    if at + 1 < len(par):
        nxt = par[at + 1]
        text += " " + " ".join(w["t"] for w in nxt["words"])
    else:
        pitch = par[at]["base"] - par[at - 1]["base"] if at else 1.3 * float(ln["size"])
        width = sum(p["w"] for p in over) + float(ln["gap"]) * len(over)
        room = fitz.Rect(ln["rect"][0], max(ln["bottom"], ln["base"] + pitch - 0.95 * ln["size"]),
                         min(page.rect.x1 - 4, ln["rect"][0] + width), ln["base"] + pitch + 0.35 * ln["size"])
        if room.y1 > page.rect.y1 - 6 or not _empty(page, room, ln):
            raise ValueError("There is no room for another line under this one – make the text shorter or its size smaller")
        nxt = {k: v for k, v in ln.items() if k not in ("lim", "near", "full")}
        nxt = dict(nxt, id=max(x["id"] for x in lines) + 1, words=[], base=round(ln["base"] + pitch, 2),
                   top=round(ln["top"] + pitch, 2), bottom=round(ln["bottom"] + pitch, 2),
                   rect=[ln["rect"][0], round(ln["top"] + pitch, 2), ln["rect"][0] + 0.1, round(ln["bottom"] + pitch, 2)])
        lines.append(nxt)
        save_lines(doc, pno, lines)
    r = fitz.Rect(nxt["rect"]) * page.derotation_matrix
    r.normalize()
    ws = nxt["words"]
    tb = TextBlock(pno, tuple(r), " ".join(w["t"] for w in ws), nxt["font"], nxt["size"], nxt["ink"],
                   bool(ws) and all(w.get("b") for w in ws), bool(ws) and all(w.get("i") for w in ws),
                   bool(nxt.get("serif")), bool(nxt.get("mono")), nxt.get("align", "left"), single=True,
                   sizes=(nxt["size"],), scan=nxt["id"])
    got = replace(doc, tb, text, _lead=over) * page.rotation_matrix
    got.normalize()
    return got


def _empty(page: fitz.Page, r: fitz.Rect, ln: dict) -> bool:
    """Whether an area shows bare paper only."""
    np = _np()
    if _cv2() is None:
        return True
    from . import scan_fill
    z = max(1.0, min(float(ln.get("z") or 2.0), 3.0))
    around = r + (-8, -8, 8, 8)
    rgb = np.ascontiguousarray(_render(page, around & page.rect, z))
    p = int(8 * z)
    ink = scan_fill.ink_mask(rgb)[p:-p, p:-p]
    return ink.size == 0 or float(ink.mean()) < 0.002


def replace(doc: fitz.Document, block, new_text: str, family: str | None = None, size: float | None = None,
            color: str | None = None, bold: bool | None = None, italic: bool | None = None,
            align: str | None = None, frame: tuple | None = None, _lead: list | None = None, _tight: bool = False) -> fitz.Rect:
    """Change a recognised line (see the module notes). Returns the area that changed (unrotated). Phase 133A: words that
    don't fit in the paragraph's width go on to its next line (`_lead` – the words coming from the line above), as in a
    text box; the size never changes by itself."""
    import difflib
    page = doc[block.page]
    lines = load(doc, block.page)
    ln = next((x for x in lines if x["id"] == block.scan), None)
    if ln is None:
        raise ValueError("This line was changed meanwhile – click it again")
    if ln.get("path"):                                       # Phase 133A: on a curve or a slant
        from . import scan_curve
        return scan_curve.change(doc, block.page, ln, lines, " ".join(new_text.split()), family,
                                 size / block.size if size and abs(size - block.size) > 0.05 else 1.0, color, bold, italic)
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
    lead = _lead or []
    for tag, i1, i2, j1, _j2 in difflib.SequenceMatcher(None, [w["t"] for w in old], new[len(lead):],
                                                        autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                src[len(lead) + j1 + k] = i1 + k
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
    from . import scan_look
    look = scan_look.of_line(doc, block.page, ln) if any(x is None or restyle for x in src) else ln.get("look")
    scale = 1.0
    if look and abs(S - float(ln["size"])) > 0.02:       # (another size picked: every script of the line follows)
        n: dict = {}
        for w in old:
            n[scan_look.script(w["t"])] = n.get(scan_look.script(w["t"]), 0) + len(w["t"])
        main = max(n, key=n.get) if n else "l"
        scale = S / float(look[main][1 if main == "l" else 0] or S)
    for j in range(k, len(new)):
        s = src[j]
        if j < len(lead):                                     # (from the line above, as it was)
            plan.append(dict(lead[j], src=None))
            continue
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
        sx = heavy = 1.0
        if s is not None and not restyle:
            sx, heavy = float(old[s].get("sx", 1.0)), float(old[s].get("hv", 1.0))
        elif family is None and look and not page.rotation:  # Phase 133A: as the line's own words are printed
            lf, lsz, sx, heavy, _script = scan_look.for_word(look, new[j])
            sz = round(lsz * scale, 2)
            if restyle and abs(sx - 1.0) < (AS_WIDE if abs(S - block.size) > 0.05 else 0.03):
                sx = 1.0                                     # (another size picked: exactly that size)
            fam = lf if fam is None else fam
        p = _typed_word(doc, page, ln, new[j], fam, sz, sx, b, it)
        plan.append(dict(p, src=s, img=False, c=col, hv=1.0 if b != bool(block.bold) else heavy))
    # where each word goes
    def gap_before(j):
        if j < len(lead) and lead[j].get("before") is not None:
            return max(0.15 * S, lead[j]["before"])
        if not j:
            return gap
        return space_between(old, src[j - 1], src[j], new[j - 1], new[j], gap, own_space(j))

    def own_space(j):
        p = next((plan[n - k] for n in (j, j - 1) if 0 <= n - k < len(plan) and src[n] is None and plan[n - k].get("choice") is not None), None)
        return scan_look.space_of(new[j - 1], new[j], p["choice"], p["b"], p["s"], p["sx"]) if p is not None else 0.0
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
    global last_fit
    if not _tight:
        last_fit = 1.0
    if ln.get("cell") and frame is None and plan and not page.rotation:
        # Phase 143: a table's cell in a screenshot – the text never runs over the cell's lines; it gets smaller before
        c0, c1 = ln["cell"][0] + 0.12 * S, ln["cell"][1] - 0.12 * S
        start = old[k - 1]["x"][1] + gap if k > 0 else x_first if want_align == "left" else c0
        if total > c1 - start + 0.05:
            whole = (total + (start - x_first if k > 0 else 0.0))
            f = (c1 - (x_first if want_align == "left" else c0)) / max(0.1, whole) * 0.985
            if _tight or f < 0.55:
                raise ValueError("This is too long for its cell – shorten it, or right-click the picture and choose "
                                 "“Make a clean table”: its rows grow with the text")
            got = replace(doc, block, new_text, family, round(S * f, 2), color, bold, italic, align, None, _lead, True)
            last_fit = f
            return got
    if k > 0:
        x = old[k - 1]["x"][1] + (space_between(old, k - 1, None, new[k - 1], new[k], gap, own_space(k)) if 0 < k < len(new) else gap)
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
    over: list = []                                          # Phase 133A: what goes on to the next line
    if want_align == "left" and plan and not page.rotation and not dx and not dy and len(paragraph(ln, lines)) > 1:
        limit = _right_edge(page, ln, lines) + 0.12 * S
        for n, p in enumerate(plan):
            if p["x"] + p["w"] > limit and k + n > 0:
                over = _take_along(doc, page, ln, old, plan[n:])
                plan = plan[:n]
                new = new[:k + n]
                break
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
    fresh = [p for p in plan if p.get("patch")]
    moves = [(old[p["src"]]["x"][0], old[p["src"]]["x"][1], p["x"] - old[p["src"]]["x"][0]) for p in movers]
    if len(movers) == len(old) == len(plan) > 1 and max(m[2] for m in moves) - min(m[2] for m in moves) < 0.05 and \
            all(b["x"][0] - a["x"][1] < 2 * ln["size"] for a, b in zip(old, old[1:])):
        # (Phase 133A: the whole line goes – in one piece, with the "|" between its words)
        moves, movers = [(moves[0][0], moves[-1][1], moves[0][2])], movers[:1]
    need = fitz.Rect(src_disp)
    for x0w, x1w, shift in moves:
        need |= fitz.Rect(x0w + shift - 1, ln["top"] - pad - 1 + dy, x1w + shift + 1, ln["bottom"] + pad + 1 + dy)
    spans_t = [tuple(sp) for sp in spans]
    # 1. text typed into the line before goes for real; 2. the scan picture itself is changed: the old words'
    # pixels painted out with the paper around them, moved words put back at their new place (or, when that
    # picture can't be changed in place, the same drawn over it)
    global last_route, _held
    _clear_text(page, spans_t, ln)
    waits = _held is not None        # (Phase 133A: one of several changes – together() saves the picture)
    if not waits:
        _held = {}                   # (the picture is saved once, after both steps – Phase 104)
    try:
        last_route = "in place" if spans_t or moves else ""
        if (spans_t or moves) and not _bake(page, ln, spans_t, moves, dy, need):
            last_route = "covered"
            settle(doc)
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
        if fresh:
            _put_words(doc, page, fresh, base)
        typed = [p for p in plan if not p["img"] and not p.get("patch")]
        baked = _bake_typed(doc, page, ln, typed, base) if typed and last_route != "covered" and TYPED_LOOK else set()
        for n, p in enumerate(typed):
            if n not in baked:
                _type(doc, page, p["choice"], p["t"], p["x"], base, p["s"], p["c"], p["b"], p["i"], p["lsb"],
                      p["simple"], p["sx"])
    finally:
        if not waits:
            _flush_held(doc)
    # what the line is now
    words = [dict(w) for w in old[:k]]
    for p in plan:
        if p["img"]:
            w = dict(old[p["src"]])
            w["t"] = p["t"]
            w["x"] = [round(p["x"], 2), round(p["x"] + p["w"], 2)]
        elif p.get("patch"):
            w = {"t": p["t"], "x": [round(p["x"], 2), round(p["x"] + p["w"], 2)], "b": int(p["b"]), "k": "img"}
        else:
            w = {"t": p["t"], "x": [round(p["x"], 2), round(p["x"] + p["w"], 2)], "b": int(p["b"]),
                 "i": int(p["i"]), "k": "txt", "f": p["f"], "s": round(p["s"], 2), "c": p["c"],
                 "sx": round(p["sx"], 3), "hv": round(p["hv"], 2)}
        words.append(w)
    before = fitz.Rect(ln["rect"])
    if words:
        tall = max([float(w.get("s", ln["size"])) for w in words if w.get("k") == "txt"] + [0.0])
        ln["words"] = words
        ln["top"] = round(min(ln["top"] + dy, base - 0.75 * tall) if tall else ln["top"] + dy, 2)
        ln["bottom"] = round(max(ln["bottom"] + dy, base + 0.22 * tall), 2)
        ln["base"] = round(base, 2)
        if dy:
            ln.pop("lim", None)                          # (moved away from its neighbours)
        ln["rect"] = [round(words[0]["x"][0], 2), ln["top"], round(max(w["x"][1] for w in words), 2), ln["bottom"]]
        if restyle:
            ln["size"], ln["ink"] = round(S, 1), ink
            ln["gap"] = round(gap, 2)
            if family is not None:
                ln["font"] = next((p["choice"].name for p in plan if p.get("choice")), ln["font"])
            if ln.get("look"):                               # (its next words follow the new look)
                lk = ln["look"]
                lk["l"] = [family or lk["l"][0], round(lk["l"][1] * scale, 2) if family is None else round(S, 2),
                           lk["l"][2] if family is None else 1.0, lk["l"][3] if family is None else 1.0]
                for q in ("b", "d"):
                    lk[q] = [round(lk[q][0] * scale, 2), *lk[q][1:]]
        ln["align"] = want_align
        save_lines(doc, block.page, lines)
    else:
        save_lines(doc, block.page, [x for x in lines if x["id"] != ln["id"]])
    changed = before | fitz.Rect(ln["rect"]) if words else before
    if over:
        route = last_route
        changed |= _flow_on(doc, block.page, ln["id"], over)
        last_route = "covered" if "covered" in (route, last_route) else route or last_route
    out = changed * page.derotation_matrix
    out.normalize()
    return out
