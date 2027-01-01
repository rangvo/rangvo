"""OCR – text from scans and photos, with the Tesseract engine that is built into PyMuPDF.

Nothing extra to install: only the language files ("traineddata", 1–15 MB each) are downloaded once
from the official Tesseract project into the app's data folder. 100+ languages, including Hindi,
Bengali, Tamil, Telugu, Marathi, Gujarati, Kannada, Malayalam, Punjabi, Odia, Urdu.

* searchable PDF: the page looks exactly the same (the scan stays), an invisible text layer is added,
  so you can search, select and copy.
* editable Word: the recognised text as paragraphs, keeping sizes, headings, alignment and order.
"""
from __future__ import annotations

import os
import re
import shutil
import statistics
import threading
import urllib.request

import pymupdf as fitz

from . import paths
from .pdf_tools import PdfError, open_pdf, parse_ranges, save

LANGUAGES = [  # (name, Tesseract code)
    ("English", "eng"), ("Hindi", "hin"), ("Bengali", "ben"), ("Marathi", "mar"), ("Tamil", "tam"),
    ("Telugu", "tel"), ("Gujarati", "guj"), ("Kannada", "kan"), ("Malayalam", "mal"), ("Punjabi", "pan"),
    ("Odia", "ori"), ("Urdu", "urd"), ("Assamese", "asm"), ("Nepali", "nep"), ("Sanskrit", "san"),
    ("Arabic", "ara"), ("Chinese (simplified)", "chi_sim"), ("Chinese (traditional)", "chi_tra"),
    ("French", "fra"), ("German", "deu"), ("Italian", "ita"), ("Japanese", "jpn"), ("Korean", "kor"),
    ("Portuguese", "por"), ("Russian", "rus"), ("Spanish", "spa"), ("Turkish", "tur"), ("Indonesian", "ind"),
    ("Dutch", "nld"), ("Polish", "pol"),
]
SOURCES = {"fast": "https://github.com/tesseract-ocr/tessdata_fast/raw/main/{}.traineddata",
           "best": "https://github.com/tesseract-ocr/tessdata_best/raw/main/{}.traineddata"}
SYSTEM_TESSDATA = ["/usr/share/tesseract-ocr/5/tessdata", "/usr/share/tesseract-ocr/4.00/tessdata",
                   "/usr/share/tessdata", r"C:\Program Files\Tesseract-OCR\tessdata"]



def tell(progress, frac: float, label: str = "") -> None:
    """Phase 101: progress with what is being done ("page 3 of 17") – for a progress function that takes only the
    fraction, the fraction alone."""
    if progress is None:
        return
    try:
        progress(frac, label)
    except TypeError:
        progress(frac)

def tessdata_dir() -> str:
    d = paths.data_dir() / "tessdata"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def installed_languages() -> set[str]:
    """Language files available: the app's own folder plus a Tesseract installed on the PC."""
    have = set()
    for d in [tessdata_dir(), *SYSTEM_TESSDATA, os.environ.get("TESSDATA_PREFIX", "")]:
        if d and os.path.isdir(d):
            have |= {f[:-12] for f in os.listdir(d) if f.endswith(".traineddata")}
    return have


def _sync_system_languages() -> None:
    """Copy languages from an installed Tesseract into the app folder (PyMuPDF reads one folder)."""
    own = tessdata_dir()
    for d in SYSTEM_TESSDATA + [os.environ.get("TESSDATA_PREFIX", "")]:
        if d and os.path.isdir(d) and os.path.abspath(d) != os.path.abspath(own):
            for f in os.listdir(d):
                if f.endswith(".traineddata") and not os.path.exists(os.path.join(own, f)):
                    try:
                        shutil.copyfile(os.path.join(d, f), os.path.join(own, f))
                    except OSError:
                        pass


def download_language(code: str, quality: str = "fast", progress=None) -> str:
    target = os.path.join(tessdata_dir(), f"{code}.traineddata")
    url = SOURCES[quality].format(code)
    tmp = target + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "Rangvo"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    if os.path.getsize(tmp) < 10_000:
        os.remove(tmp)
        raise PdfError(f"The {code} language file didn't download correctly")
    os.replace(tmp, target)
    return target


def ensure_languages(codes: list[str], quality: str = "fast", progress=None) -> str:
    """Make sure every language is available; returns the tessdata folder."""
    _sync_system_languages()
    have = installed_languages()
    for c in codes:
        if c not in have:
            download_language(c, quality, progress)
        _fetch_dictionary(c)
    return tessdata_dir()


_DICT_TRIED: set[str] = set()


def _fetch_dictionary(code: str) -> None:
    """Phase 96: Hindi / Bengali come with their dictionary (hunspell_lite.py – LibreOffice's, GPL-2.0-or-later,
    2–5 MB), fetched once with the language; without it the words are still judged by how the script is
    written. Tried once per run – no waiting on every read when offline."""
    from . import hunspell_lite
    if code not in hunspell_lite.LANGS or code in _DICT_TRIED or hunspell_lite.have(code):
        return
    _DICT_TRIED.add(code)
    try:
        hunspell_lite.download(code)
    except Exception:  # noqa: BLE001 – offline / blocked: the next run tries again
        pass


def _lang(codes) -> str:
    return "+".join(codes) if isinstance(codes, (list, tuple)) else str(codes)


IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif")


def _as_pdf(path: str) -> tuple[str, str | None]:
    """Photos become a temporary PDF (all pages of a multi-page TIFF); returns (path, temp folder)."""
    if os.path.splitext(path)[1].lower() in IMAGE_EXTS:
        import tempfile
        from .pdf_convert import images_to_pdf
        tmp = tempfile.mkdtemp(prefix="udp_ocr_")
        return images_to_pdf([path], os.path.join(tmp, "scan.pdf")), tmp
    return path, None


def _cleanup(tmp: str | None) -> None:
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)


def page_needs_ocr(page: fitz.Page) -> bool:
    """A page is a scan when it has (almost) no text but a big picture."""
    if len(page.get_text().strip()) > 30:
        return False
    return bool(page.get_images()) or bool(page.get_drawings())


_GOOD = re.compile(r"[A-Za-z\u00c0-\u024f\u0900-\u0dff\u0600-\u06ff\u4e00-\u9fff]{3,}|\d{3,}")


def _recognise(pix, lang: str, tess: str) -> tuple[fitz.Document, int]:
    """OCR a picture; the score counts real-looking words (sideways text gives short junk)."""
    ocr = fitz.open("pdf", pix.pdfocr_tobytes(language=lang, tessdata=tess))
    return ocr, sum(len(t) for t in _GOOD.findall(ocr[0].get_text()))


def _overlay_ocr(page: fitz.Page, dpi: int, lang: str, tess: str) -> None:
    """Add the invisible text layer to a page. A turned page (/Rotate) is read the way it is shown; if
    that gives almost no real words it is also read unturned and the better reading wins (scans are
    sometimes turned the wrong way)."""
    _place_tess(page, *_tess_read(page, dpi, lang, tess))


def _tess_read(page: fitz.Page, dpi: int, lang: str, tess: str):
    """Tesseract's reading of a page: (one-page OCR document, the turn it was read at). Phase 91: a page scanned a
    little crooked is read straightened (its text then sits on the slanted words – see _place_tess), and a page
    that reads as almost nothing is tried turned a quarter, a half and three quarters (scanned sideways or upside
    down without saying so)."""
    rot = page.rotation
    pix = page.get_pixmap(dpi=dpi)
    pix, lean = straightened(pix)
    ocr, good = _recognise(pix, lang, tess)
    turn = rot
    if rot and good < 40:                         # a normal page gives hundreds; sideways junk almost 0
        page.set_rotation(0)
        alt_pix, alt_lean = straightened(page.get_pixmap(dpi=dpi))
        alt, alt_good = _recognise(alt_pix, lang, tess)
        page.set_rotation(rot)
        if alt_good > good:
            ocr.close()
            ocr, turn, good, lean = alt, 0, alt_good, alt_lean
        else:
            alt.close()
    if not rot and _real_share(ocr, lang) < 0.5:   # (Phase 91: sideways or upside down, with no /Rotate)
        q = upright_turn(page, lang, tess)
        if q:
            pix_q, lean_q = straightened(_turned_pixmap(page, dpi, q))
            alt, alt_good = _recognise(pix_q, lang, tess)
            if _real_share(alt, lang) > _real_share(ocr, lang):
                ocr.close()
                ocr, turn, good, lean = alt, q, alt_good, lean_q
            else:
                alt.close()
    ocr._udp_lean = lean                          # (how much the reading was straightened – _place_tess)
    return ocr, turn


def straightened(pix):
    """(the page picture set straight, the angle it leant) – a lean under 0.3° (or a page without lines of text) is
    left as it is: (pix, 0.0)."""
    try:
        import numpy as np
        from .docscan import skew_angle
        import cv2
    except ImportError:                            # (no OpenCV: read as it is)
        return pix, 0.0
    n = pix.n - (1 if pix.alpha else 0)
    arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, pix.n)[..., :n]
    gray = arr[..., 0] if n == 1 else cv2.cvtColor(np.ascontiguousarray(arr[..., :3]), cv2.COLOR_RGB2GRAY)
    a = skew_angle(gray)
    if abs(a) < 0.3:
        return pix, 0.0
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
    img = np.ascontiguousarray(arr[..., :3]) if n >= 3 else np.ascontiguousarray(gray)
    white = (255, 255, 255) if img.ndim == 3 else 255
    out = cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=white)
    cs = fitz.csRGB if out.ndim == 3 else fitz.csGRAY
    fixed = fitz.Pixmap(cs, w, h, out.tobytes(), False)
    fixed.set_dpi(pix.xres, pix.yres)
    return fixed, float(a)


def _turned_pixmap(page: fitz.Page, dpi: int, quarter: int):
    """The page drawn turned by `quarter` degrees clockwise (90, 180 or 270)."""
    m = fitz.Matrix(dpi / 72, dpi / 72).prerotate(quarter)
    pix = page.get_pixmap(matrix=m)
    pix.set_dpi(dpi, dpi)
    return pix


def upright_turn(page: fitz.Page, lang: str, tess: str) -> int:
    """Which quarter turn (0, 90, 180, 270 clockwise) makes a page read best – tried small (100 dpi) and quickly;
    0 unless another turn reads clearly better."""
    scores = {}
    for q in (0, 90, 180, 270):
        doc, _n = _recognise(_turned_pixmap(page, 120, q), lang, tess)
        scores[q] = _real_share(doc, lang)
        doc.close()
    best = max(scores, key=scores.get)
    return best if best and scores[best] > max(0.4, scores[0] + 0.2) else 0


def _real_share(ocr, lang: str) -> float:
    """How much of a reading is real words (0–1) – the dictionary for English (junk read from upside-down text
    still looks like words to a pattern), real-looking words otherwise."""
    words = [w[4] for w in ocr[0].get_text("words")]
    if not words:
        return 0.0
    langs = lang.split("+")
    if "eng" in langs:
        return quality(words, langs)
    good = sum(len(t) for t in _GOOD.findall(" ".join(words)))
    return min(1.0, good / max(1, sum(len(w) for w in words)))


def _replace_straight(doc, pno: int, ocr, turn: int) -> int:
    """The page swapped for its straightened reading (the straightened picture with its text), the same size and
    shown upright. Returns the page number."""
    src = doc[pno]
    w, h = src.rect.width, src.rect.height
    new = doc.new_page(pno, width=w if not turn % 180 else h, height=h if not turn % 180 else w)
    new.show_pdf_page(new.rect, ocr, 0)
    ocr.close()
    doc.delete_page(pno + 1)
    return pno


def _place_tess(page: fitz.Page, ocr, turn: int) -> None:
    rot = page.rotation
    lean = float(getattr(ocr, "_udp_lean", 0.0) or 0.0)
    op = ocr[0]
    for img in op.get_images():
        op.delete_image(img[0])                  # keep only the invisible text of the OCR page
    target = page.rect * page.derotation_matrix   # the page in its own (unturned) coordinates
    if turn == 0 and rot:
        target = fitz.Rect(0, 0, page.cropbox.width, page.cropbox.height)
    if abs(lean) >= 0.3:                          # Phase 91: read straightened – the text leans back with the scan
        import math
        a = math.radians(abs(lean))
        sw, sh = (target.height, target.width) if turn % 180 else (target.width, target.height)
        bw = sw * math.cos(a) + sh * math.sin(a)
        bh = sw * math.sin(a) + sh * math.cos(a)
        if turn % 180:
            bw, bh = bh, bw
        c = (target.tl + target.br) / 2
        target = fitz.Rect(c.x - bw / 2, c.y - bh / 2, c.x + bw / 2, c.y + bh / 2)
    page.show_pdf_page(target, ocr, 0, rotate=turn - lean if abs(lean) >= 0.3 else turn, overlay=True)
    ocr.close()


# ------------------------------------------------------------------ Phase 75: Auto = Tesseract, and PP-OCR when needed
ENGINES = ("auto", "tesseract", "paddle")
AUTO_GOOD = 0.92         # Tesseract's reading is kept as it is when this share of its letters is in real words
AUTO_MARGIN = 0.03       # … otherwise PP-OCR's reading wins when it is at least this much better


_EDGE = "\"'“”‘’()[]{}<>.,;:!?*_~`"
_NEUTRAL = {"/", "&", "-", "–", "—", "+", "%", "#", "•", "·"}


def quality(words: list[str], langs) -> float:
    """How much of a reading is real words (0–1, by letters). Numbers, codes ("INV-0042"), e-mail addresses and
    capitals ("UK") aren't judged; names (a capital first letter, not in the dictionary) count half; junk ("|",
    "=>", "oo", a lone "x") and – in English – lowercase non-words count against it."""
    from .scan_edit import _spell
    spell = _spell() if "eng" in (langs or ["eng"]) else None
    good = total = 0.0
    for w in words:
        w = w.strip()
        if not w or w in _NEUTRAL:
            continue
        core = w.strip(_EDGE)
        n = max(1, len(core) or len(w))
        if not core or not any(c.isalnum() for c in core):
            total += n                                # punctuation junk
            continue
        if any(c.isdigit() for c in core) or "@" in core or (core.isupper() and len(core) > 1):
            continue                                  # numbers, codes, e-mail addresses, abbreviations: not judged
        letters = core.replace("-", "").replace("'", "").replace("’", "")
        total += n
        if not letters.isalpha():
            continue                                  # letters mixed with symbols: junk
        if len(letters) == 1:
            good += n if letters in "aAI" or not letters.isascii() else 0
            continue
        if spell is None or not letters.isascii():
            vowels = not letters.isascii() or any(c in "aeiouyAEIOUY" for c in letters)
            good += n if vowels else 0
            continue
        low = letters.lower()
        if not spell.unknown([low]):
            good += n
        elif letters[0].isupper():
            good += n * 0.5                           # a name – or a misreading of a capitalised word
    return good / total if total else 0.0


def _page_bgr(page: fitz.Page, dpi: int):
    import numpy as np
    pix = page.get_pixmap(dpi=dpi, alpha=False, colorspace=fitz.csRGB)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return np.ascontiguousarray(rgb[:, :, ::-1]), pix.width, pix.height


def _pp_page(page: fitz.Page, dpi: int, langs) -> tuple[dict, float]:
    """PP-OCR's reading of a page as the handwriting reader's page record (lines in picture pixels) and its
    quality. A scan or photo is read at its own resolution (handwriting.page_zoom – blowing it up made the reading
    worse and slower)."""
    from . import handwriting, ppocr
    dpi = round(handwriting.page_zoom(page) * 72)
    img, w, h = _page_bgr(page, dpi)
    lines, turn = ppocr.read(img, spell=False)
    words = [wd for ln in lines for wd in ln.text.split()]
    rec = {"pno": page.number, "dpi": dpi, "img_w": w, "img_h": h, "turn": turn,
           "lines": handwriting.to_dict(lines)}
    return rec, quality(words, langs)


def _use_pp(engine: str, langs) -> bool:
    if engine not in ("auto", "paddle"):
        return False
    from . import ppocr
    return ppocr.usable(langs)


def _read_page(page: fitz.Page, dpi: int, langs, tess: str, engine: str):
    """("tess", (ocr document, turn)) or ("pp", page record) – Auto: Tesseract first; PP-OCR only when Tesseract's
    reading looks poor, and only kept when it is clearly better."""
    if engine == "paddle" and _use_pp(engine, langs):
        return "pp", _pp_page(page, dpi, langs)[0]
    first = _tess_read(page, dpi, _lang(langs), tess)
    if not _use_pp(engine, langs):
        return "tess", first
    words = [w[4] for w in first[0][0].get_text("words")]
    q_t = quality(words, langs)
    if q_t >= AUTO_GOOD:
        return "tess", first
    rec, q_p = _pp_page(page, dpi, langs)
    if q_p > q_t + AUTO_MARGIN:
        first[0].close()
        return "pp", rec
    return "tess", first


def _pp_overlay(page: fitz.Page, rec: dict) -> None:
    from .handwriting import overlay_page
    overlay_page(page, rec)


def ocr_pdf(path: str, out: str, languages: list[str] | None = None, pages: str = "", dpi: int = 300,
            only_scans: bool = True, progress=None, stop: threading.Event | None = None,
            password: str = "", engine: str = "tesseract", straighten: bool = False) -> tuple[str, int]:
    """Searchable PDF: every scanned page keeps its exact look and gets an invisible text layer.
    Photos / images are turned into PDF pages first. Returns (file, pages recognised).
    Phase 91: a crooked, sideways or upside-down scan is read set straight and its text sits on the words as they
    are; straighten=True also sets the pages themselves straight (turned pages by their page turn – nothing lost;
    leaning pages get the straightened picture)."""
    langs = languages or ["eng"]
    tess = ensure_languages(langs)
    path, tmp = _as_pdf(path)
    try:
        doc = open_pdf(path, password, need="modify")
    finally:
        _cleanup(tmp)
    sel = parse_ranges(pages, doc.page_count)
    done = 0
    wide = False
    for n, pno in enumerate(sel):
        if stop and stop.is_set():
            raise InterruptedError("stopped")
        page = doc[pno]
        if only_scans and not page_needs_ocr(page):
            continue
        kind, got = _read_page(page, dpi, langs, tess, engine)       # (Phase 75: Auto / PaddleOCR)
        if kind == "pp":
            _pp_overlay(page, got)
            wide |= any(ord(c) > 255 for ln in got["lines"] for c in ln["text"])
        elif straighten and abs(getattr(got[0], "_udp_lean", 0.0) or 0.0) >= 0.3:
            pno_new = _replace_straight(doc, pno, got[0], got[1])
            page = doc[pno_new]
        else:
            turn = got[1]
            _place_tess(page, *got)
            if straighten and turn % 360 != page.rotation % 360:
                page.set_rotation(turn % 360)             # (shown the way it was read: upright)
        done += 1
        if progress:
            tell(progress, (n + 1) / len(sel), f"page {n + 1} of {len(sel)}")
    if wide:
        doc.subset_fonts()                        # (a PP-OCR page's Chinese / Japanese font: only the letters used)
    save(doc, out, garbage=3, deflate=True)
    doc.close()
    return out, done


def _pp_blocks(rec: dict, page: fitz.Page) -> list[tuple]:
    """A PP-OCR page record as the Word blocks ocr_to_docx writes: (text, size, bold, align, left)."""
    from .handwriting import _paragraphs
    k = 72.0 / rec["dpi"]
    pw = rec["img_w"]
    blocks = []
    for para in _paragraphs(rec["lines"]):
        text = ""
        for ln in para:
            t = ln["text"].strip()
            text = text[:-1] + t if text.endswith("-") and t[:1].islower() else (text + " " + t).strip()
        hs = [(ln["box"][3] - ln["box"][1]) * k for ln in para]
        x0 = min(ln["box"][0] for ln in para)
        x1 = max(ln["box"][2] for ln in para)
        centre = abs((x0 + x1) / 2 - pw / 2) < pw * 0.06 and (x1 - x0) < pw * 0.7
        right = x1 > pw * 0.8 and x0 > pw * 0.5
        blocks.append((text, statistics.median(hs) * 0.72 if hs else 11, False,
                       "center" if centre else "right" if right else "left", x0 / pw))
    return blocks


def ocr_to_docx(path: str, out: str, languages: list[str] | None = None, pages: str = "", dpi: int = 300,
                progress=None, stop: threading.Event | None = None, password: str = "",
                engine: str = "tesseract") -> str:
    """Editable Word document from scans: paragraphs in reading order, with the original text sizes,
    headings (bigger text) and centred / right-aligned lines kept. Pages that already have real text
    are converted the same way without OCR."""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt
    langs = languages or ["eng"]
    tess = ensure_languages(langs)
    path, tmp = _as_pdf(path)
    try:
        src = open_pdf(path, password, need="copy")
    finally:
        _cleanup(tmp)
    sel = parse_ranges(pages, src.page_count)
    pages_blocks = []
    sizes = []
    for n, pno in enumerate(sel):
        if stop and stop.is_set():
            raise InterruptedError("stopped")
        page = src[pno]
        if page_needs_ocr(page) and _use_pp(engine, langs):          # (Phase 75: Auto / PaddleOCR)
            kind, got = _read_page(page, dpi, langs, tess, engine)
            if kind == "pp":
                blocks = _pp_blocks(got, page)
                sizes += [(b[1], len(b[0])) for b in blocks]
                pages_blocks.append(blocks)
                if progress:
                    tell(progress, (n + 1) / len(sel), f"page {n + 1} of {len(sel)}")
                continue
            got[0].close()
        from .pdf_edit import TEXT_ONLY
        from .scan_edit import is_scanned_page
        if page_needs_ocr(page) or is_scanned_page(src, pno):          # (Phase 96: a searchable scan too)
            pages_blocks.append(_scan_blocks(page, langs, tess, dpi))
            sizes += [(b[1], len(b[0])) for b in pages_blocks[-1]]
            if progress:
                tell(progress, (n + 1) / len(sel), f"page {n + 1} of {len(sel)}")
            continue
        tp = None
        data = page.get_text("dict", textpage=tp, sort=True) if tp else page.get_text("dict", sort=True, flags=TEXT_ONLY)
        blocks = []
        for b in data["blocks"]:
            lines = [ln for ln in b.get("lines", []) if "".join(s["text"] for s in ln["spans"]).strip()]
            if not lines:
                continue
            h = [ln["bbox"][3] - ln["bbox"][1] for ln in lines]
            spans = [s for ln in lines for s in ln["spans"] if s["text"].strip()]
            size = statistics.median([s["size"] for s in spans]) if spans else 11
            if tp:                                   # OCR spans report glyph-less sizes: use line height
                size = statistics.median(h) * 0.72
            sizes.append((size, sum(len(s["text"]) for s in spans)))
            bold = spans and sum(bool(s["flags"] & 16) for s in spans) > len(spans) / 2
            text = ""
            for ln in lines:
                t = "".join(s["text"] for s in ln["spans"]).strip()
                if text.endswith("-") and t[:1].islower():
                    text = text[:-1] + t
                else:
                    text = (text + " " + t).strip()
            x0, _y0, x1, _y1 = b["bbox"]
            pw = page.rect.width
            centre = abs((x0 + x1) / 2 - pw / 2) < pw * 0.06 and (x1 - x0) < pw * 0.7
            right = x1 > pw * 0.8 and x0 > pw * 0.5
            blocks.append((text, size, bool(bold), "center" if centre else "right" if right else "left",
                           x0 / pw))
        pages_blocks.append(blocks)
        if progress:
            tell(progress, (n + 1) / len(sel), f"page {n + 1} of {len(sel)}")
    body = _weighted_median(sizes) if sizes else 11           # the size most of the text has
    doc = Document()
    for i, blocks in enumerate(pages_blocks):
        if i:
            doc.add_page_break()
        for blk in blocks:
            text, size, bold, align, left = blk[:5]
            extra = blk[5] if len(blk) > 5 else {}
            kind = extra.get("kind", "p")
            if (kind == "p" and size > body * 1.45 and len(text) < 150 and extra.get("short", True)) or \
                    kind == "h":
                para = doc.add_heading(level=1 if size > body * 1.9 else 2)
            elif kind in ("bullet", "number"):
                try:                                       # (Phase 96: a list item stays a list item in Word)
                    style = "List Bullet" if kind == "bullet" else "List Number"
                    if extra.get("level", 1) > 1:
                        style += " 2"
                    para = doc.add_paragraph(style=style)
                except KeyError:
                    para = doc.add_paragraph()
            else:
                para = doc.add_paragraph()
            pt = Pt(max(6, min(72, round(size * 2) / 2)))
            for rt, rbold, mark in extra.get("runs") or [(text, bold, "")]:
                run = para.add_run(rt)
                run.font.size = pt
                run.bold = rbold or None
                _indic_size(run)
                if mark:                                   # ("[unreadable]", "[hidden]": grey, slanted)
                    from docx.shared import RGBColor
                    run.italic = True
                    run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)
            para.alignment = {"center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT}.get(
                align, WD_ALIGN_PARAGRAPH.LEFT)
    src.close()
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    doc.save(out)
    return out


def _indic_size(run) -> None:
    """Phase 133: Word takes the size (and the bold) of Bengali and Hindi letters from settings of their own – without them
    they came out tiny."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    look = run._r.get_or_add_rPr()
    for name, own in (("w:sz", "w:szCs"), ("w:b", "w:bCs")):
        el = look.find(qn(name))
        if el is not None and look.find(qn(own)) is None:
            new = OxmlElement(own)
            for k, v in el.attrib.items():
                new.set(k, v)
            el.addnext(new)


LIST_NUM = re.compile(r"^(\(?\d{1,3}[.)]|\(?[০-৯०-९]{1,3}[.),।]|\(?[a-zক-হक-ह][.)]|\(?[ivx]{1,4}[.)])\s")
# (১. ক) १. (क) too – and "९," : the reader often reads a Devanagari list number's full stop as a comma)


def _scan_blocks(page: fitz.Page, langs, tess: str, dpi: int) -> list[tuple]:
    """Phase 96 – a scanned page (searchable or not) as Word blocks with real text: read again from its picture,
    words judged honestly (restore.py – misreadings with one clear answer restored, noise left out, words under
    a black spot marked), bullets and numbers as list items, bold measured from the letters' strokes.
    Each block: (text, size, bold, align, left, {"kind": p | bullet | number, "runs": [(text, bold, mark)]})."""
    import cv2
    import numpy as np

    from . import restore
    from .docscan import letter_height
    tp = page.get_textpage_ocr(language=_lang(langs), dpi=dpi, full=True, tessdata=tess)
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
    gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()
    k = dpi / 72.0
    rows = {key: [{"text": t, "score": 1.0, "box": bx} for t, bx in ws]
            for key, ws in _run_words(page, tp, k).items()}          # (Hindi / Bengali words kept apart)
    lines = _same_baseline([{"text": " ".join(w["text"] for w in ws), "words": ws} for ws in rows.values()])
    ch = letter_height(gray)
    lines = reread_lines(gray, lines, langs, tess, ch)
    english = "eng" in (langs or ["eng"])
    try:
        rs = restore.Restorer() if english else None
    except Exception:  # noqa: BLE001
        rs = None
    spots = restore.blots(gray, ch)
    if spots:
        lines = restore.mark_hidden(lines, spots, rs)
    lines = restore.find_bullets(gray, lines)
    lines = restore.restore_lines(lines, rs, english=english)
    ink = gray < max(60, int(cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0]))
    dist = cv2.distanceTransform(ink.astype(np.uint8), cv2.DIST_L2, 3)

    def stroke(box):
        x0, y0, x1, y1 = (int(v) for v in box)
        d = dist[max(0, y0):y1, max(0, x0):x1]
        v = d[d > 0]
        return float(np.percentile(v, 75)) if v.size > 10 else 0.0   # (near each stroke's middle: its half-width)

    def geo(ln):
        bx = [w["box"] for w in ln["words"] if w.get("box")]
        if not bx:
            return None
        return (min(b[0] for b in bx), min(b[1] for b in bx), max(b[2] for b in bx), max(b[3] for b in bx))
    lines = [ln for ln in lines if geo(ln) is not None and (ln["text"].strip() or ln.get("unreadable"))]
    lines.sort(key=lambda ln: (geo(ln)[1] + geo(ln)[3]) / 2)
    if not lines:
        return []
    gs = [geo(ln) for ln in lines]
    heights = [g[3] - g[1] for g in gs]
    med_h = statistics.median(heights)
    letters = sum(len(w["text"]) for ln in lines for w in ln["words"]) or 1
    cw = max(1.0, sum(g[2] - g[0] for g in gs) / letters)
    right_edge = float(np.percentile([g[2] for g in gs], 90))
    # bold: a word's strokes against the words around it (5 lines) – a phone photo's strokes vary over the page
    per_line = [[(w, stroke(w["box"])) for w in ln["words"] if w.get("box") and len(w["text"]) >= 3]
                for ln in lines]
    pw = page.rect.width
    out: list[tuple] = []
    cur: dict | None = None

    def flush():
        nonlocal cur
        if cur and cur["runs"]:
            text = "".join(r[0] for r in cur["runs"]).strip()
            size = statistics.median(cur["h"]) * 0.72 / k
            x0 = cur["x0"] / k
            right = max(cur["x1"]) / k
            centre = abs((x0 + right) / 2 - pw / 2) < pw * 0.06 and (right - x0) < pw * 0.7
            bold = all(r[1] for r in cur["runs"] if r[0].strip())
            kind = cur["kind"]
            words_n = len(text.split())
            if kind == "p" and cur["n"] == 1 and len(text) < 90 and (right - x0) < 0.75 * pw and words_n >= 2 \
                    and (text[:1].isupper() or (text[:1].isalpha() and not text[:1].isascii())) \
                    and not text.endswith((".", ",", ";", ":", "।")):
                kind = "h"                                 # (a short line on its own, not a sentence: a heading)
            out.append((text, size, bold, "center" if centre else "left", x0 / pw,
                        {"kind": kind, "runs": cur["runs"], "short": cur["n"] == 1 and (right - x0) < 0.75 * pw}))
        cur = None
    for i, ln in enumerate(lines):
        words = [w for w in ln["words"] if w["text"] or w.get("status") == "unreadable"]
        if not words:
            continue
        text = ln["text"]
        x0, y0, x1, y1 = gs[i]
        kind = "bullet" if text[:1] in "•◦▪" else "number" if LIST_NUM.match(text) else "p"
        if i > 0:
            px0, _py0, px1, py1 = gs[i - 1]
            gap = y0 - py1
        else:
            px0 = px1 = py1 = gap = 0
        # the line before ended early on purpose only if this line's first word would have fitted after it
        # (how a word processor wraps: ragged right edges are not paragraph ends)
        fw = next((w["box"][2] - w["box"][0] for w in words if w.get("box") and w["text"]), 3 * cw)
        ended = i > 0 and (right_edge - px1) > fw + 1.5 * cw
        new_para = (cur is None or kind != "p" or ln.get("unreadable") or gap > 0.9 * med_h or ended or
                    (cur["kind"] == "p" and x0 - px0 > 2 * cw))
        if cur is not None and kind == "p" and cur["kind"] in ("bullet", "number") and gap <= 0.9 * med_h \
                and x0 >= cur["x0"] - cw and not ended:
            new_para = False                               # (the next line of a list item)
        if new_para:
            flush()
            cur = {"kind": kind, "runs": [], "h": [], "x0": x0, "x1": [], "n": 0}
        cur["n"] += 1
        if kind == "bullet":
            words = words[1:]
        elif kind == "number":
            m = LIST_NUM.match(text)
            words = words[len(m.group(0).split()):]
        window = [st for j in range(max(0, i - 2), min(len(lines), i + 3)) for _w, st in per_line[j] if st > 0]
        local = float(np.median(window)) if window else 0.0
        if cur["runs"]:
            last = cur["runs"][-1]
            if last[0].endswith("-") and words and words[0]["text"][:1].islower():
                cur["runs"][-1] = (last[0][:-1], last[1], last[2])
            else:
                cur["runs"][-1] = (last[0] + " ", last[1], last[2])
        prev_b = False
        for j, w in enumerate(words):
            mark = w.get("status") in ("unreadable", "hidden")
            t = (restore.UNREADABLE if w.get("status") == "unreadable" else w["text"]) + \
                (" " if j < len(words) - 1 else "")
            if len(w["text"]) >= 3 and w.get("box") and local:
                b = stroke(w["box"]) > 1.5 * local         # (only bold that stands out clearly – a phone photo's
            else:                                          #  strokes vary; better plain than wrongly bold)
                b = prev_b                                 # (short words: like the word before)
            prev_b = b
            if cur["runs"] and cur["runs"][-1][1] == b and not cur["runs"][-1][2] and not mark:
                cur["runs"][-1] = (cur["runs"][-1][0] + t, b, False)
            elif mark and cur["runs"] and cur["runs"][-1][2] and t.strip() == cur["runs"][-1][0].strip():
                continue                                   # (one mark for a run of unreadable words)
            else:
                cur["runs"].append((t, b, mark))
        cur["h"].append(y1 - y0)
        cur["x1"].append(x1)
    flush()
    marks = [blk[4] for blk in out if blk[5]["kind"] == "bullet"]
    if marks:                                              # (a bullet further in: one level down)
        first = min(marks)
        for blk in out:
            if blk[5]["kind"] == "bullet" and blk[4] - first > 2 * cw / k / pw:
                blk[5]["level"] = 2
    for blk in out:                                        # (one lone bold word is more likely noise than bold)
        runs = blk[5]["runs"]
        for i, (t, b, m) in enumerate(runs):
            if b and len(t.split()) < 2:
                runs[i] = (t, False, m)
    return out


def _weighted_median(pairs: list[tuple[float, int]]) -> float:
    pairs = sorted(pairs)
    total = sum(w for _s, w in pairs) or 1
    acc = 0
    for size, w in pairs:
        acc += w
        if acc >= total / 2:
            return size
    return pairs[-1][0]


def ocr_text(path: str, languages: list[str] | None = None, dpi: int = 300, pages: str = "",
             password: str = "", engine: str = "tesseract", progress=None) -> str:
    """Plain recognised text of an image or scanned PDF (for copying)."""
    from .pdf_tools import parse_ranges
    langs = languages or ["eng"]
    tess = ensure_languages(langs)
    path, tmp = _as_pdf(path)
    try:
        doc = open_pdf(path, password, need="copy")
    finally:
        _cleanup(tmp)
    parts = []
    sel = parse_ranges(pages, doc.page_count)
    for n, pno in enumerate(sel):
        tell(progress, n / max(1, len(sel)), f"page {n + 1} of {len(sel)}")     # (Phase 101)
        page = doc[pno]
        if page_needs_ocr(page) and _use_pp(engine, langs):          # (Phase 75: Auto / PaddleOCR)
            kind, got = _read_page(page, dpi, langs, tess, engine)
            if kind == "pp":
                parts.append("\n".join(ln["text"] for ln in got["lines"]) + "\n")
                continue
            parts.append(got[0][0].get_text())
            got[0].close()
        elif page_needs_ocr(page):
            tp = page.get_textpage_ocr(language=_lang(langs), dpi=dpi, full=True, tessdata=tess)
            parts.append(page.get_text(textpage=tp))
        else:
            parts.append(page.get_text())
    doc.close()
    return "\n".join(parts)


# ------------------------------------------------------------------ Phase 75: a picture's text (Copy text from the screen)
def _tess_lines(rgb, langs, tess: str) -> list[dict]:
    """Tesseract's lines of a picture: [{text, words: [{text, score, known, suggestion}]}] (Tesseract gives no
    confidence here – score 1; the dictionary check marks doubtful words)."""
    import numpy as np
    h, w = rgb.shape[:2]
    pix = fitz.Pixmap(fitz.csRGB, w, h, np.ascontiguousarray(rgb).tobytes(), 0)
    pix.set_dpi(300, 300)
    doc = fitz.open("pdf", pix.pdfocr_tobytes(language=_lang(langs), tessdata=tess))
    k = 300 / 72.0                                         # (page points → picture pixels: the pixmap is 300 dpi)
    try:
        rows = _run_words(doc[0], None, k)
    finally:
        doc.close()
    return _same_baseline([{"text": " ".join(t for t, _b in ws),
                            "words": [{"text": t, "score": 1.0, "box": bx} for t, bx in ws]} for ws in rows.values()])


def _run_words(page, textpage, k: float) -> dict:
    """Phase 96: the reader's words, from its runs of letters – Hindi and Bengali come without space characters
    (each word its own run), so PyMuPDF's "words" would join a whole line into one. {(block, line): [(text,
    box in pixels)]} – `k` turns page points into pixels."""
    from .pdf_edit import TEXT_ONLY
    rows: dict = {}
    got = page.get_text("rawdict", textpage=textpage) if textpage is not None else \
        page.get_text("rawdict", flags=TEXT_ONLY)
    for bn, blk in enumerate(got.get("blocks", [])):
        for lnn, line in enumerate(blk.get("lines", [])):
            for span in line.get("spans", []):
                cur: list = []
                for c in span.get("chars", []) + [None]:
                    if c is None or not c["c"].strip():
                        if cur:
                            t = "".join(x["c"] for x in cur)
                            x0 = min(x["bbox"][0] for x in cur)
                            y0 = min(x["bbox"][1] for x in cur)
                            x1 = max(x["bbox"][2] for x in cur)
                            y1 = max(x["bbox"][3] for x in cur)
                            rows.setdefault((bn, lnn), []).append((t, (x0 * k, y0 * k, x1 * k, y1 * k)))
                        cur = []
                    else:
                        cur.append(c)
    return rows


# ------------------------------------------------------------------ Phase 96: lines the page reading lost or broke
def _blank_cut(gray, ch: float) -> int | None:
    """The middle-most gap between words of a strip (x), or None."""
    import cv2
    ink = gray < max(60, int(cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0]))
    cols = ink.any(axis=0)
    w = cols.size
    best, x = None, 0
    while x < w:
        if not cols[x]:
            x1 = x
            while x1 < w and not cols[x1]:
                x1 += 1
            if x > 0 and x1 < w and x1 - x >= max(3, 0.25 * ch):
                mid = (x + x1) // 2
                if best is None or abs(mid - w / 2) < abs(best - w / 2):
                    best = mid
            x = x1
        else:
            x += 1
    return best if best is not None and 0.2 * w < best < 0.8 * w else None


def read_strip(gray, langs, tess: str, ch: float, depth: int = 3) -> list[dict]:
    """One line of a page read by itself (words with boxes in the strip's pixels). The built-in reader now and
    then returns nothing at all for a whole line it reads well in two halves (a Bengali line, 25 Nov) – then the
    line is cut at the gap between words nearest its middle and each half is read."""
    import cv2
    pad = 12
    rgb = cv2.cvtColor(cv2.copyMakeBorder(gray, pad, pad, pad, pad, cv2.BORDER_REPLICATE), cv2.COLOR_GRAY2RGB)
    got = _tess_lines(rgb, langs, tess)
    words = [dict(w, box=(w["box"][0] - pad, w["box"][1] - pad, w["box"][2] - pad, w["box"][3] - pad))
             for g in got for w in g["words"] if w.get("box")]
    if words or depth <= 0 or gray.shape[1] < 6 * ch:
        return sorted(words, key=lambda w: w["box"][0])
    cut = _blank_cut(gray, ch)
    if cut is None:
        return []
    left = read_strip(gray[:, :cut], langs, tess, ch, depth - 1)
    right = read_strip(gray[:, cut:], langs, tess, ch, depth - 1)
    return left + [dict(w, box=(w["box"][0] + cut, w["box"][1], w["box"][2] + cut, w["box"][3])) for w in right]


def _one_row(b, o) -> bool:
    """Two boxes are pieces of one line: side by side at the same height, or one row exactly (the reader's
    overlapping pieces of a Hindi / Bengali line). Lines of a curved photo – one above the other, both the width
    of the page – are not."""
    hmin = min(b[3] - b[1], o[3] - o[1])
    hmax = max(b[3] - b[1], o[3] - o[1])
    if hmin <= 0:
        return False
    ov = min(b[3], o[3]) - max(b[1], o[1])
    gap = max(b[0], o[0]) - min(b[2], o[2])               # (< 0: they overlap side to side)
    wmin = min(b[2] - b[0], o[2] - o[0])
    if ov > 0.8 * hmax and gap < 3 * hmin:
        return True
    return ov > 0.5 * hmin and -0.2 * wmin <= gap < 3 * hmin


def _join_pieces(lines: list[dict]) -> list[dict]:
    """Pieces of one line the reader returned as separate lines, joined (words in order)."""
    out: list[dict] = []
    def box(ln):
        bx = [w["box"] for w in ln["words"] if w.get("box")]
        return [min(b[0] for b in bx), min(b[1] for b in bx), max(b[2] for b in bx), max(b[3] for b in bx)] \
            if bx else None
    for ln in lines:
        b = box(ln)
        for o in out:
            ob = box(o)
            if b is None or ob is None:
                continue
            if _one_row(b, ob):
                o["words"] = sorted(o["words"] + ln["words"], key=lambda w: (w.get("box") or (0,))[0])
                o["text"] = " ".join(w["text"] for w in o["words"] if w.get("text"))
                if not ln.get("unreadable"):
                    o.pop("unreadable", None)
                break
        else:
            out.append(dict(ln))
    return out


def _bands(lines: list[dict]) -> list[list[float]]:
    """The lines' boxes, pieces of one line joined (the reader sometimes cuts a Hindi / Bengali line into
    overlapping pieces)."""
    boxes = []
    for ln in lines:
        bx = [w["box"] for w in ln["words"] if w.get("box")]
        if bx:
            boxes.append([min(b[0] for b in bx), min(b[1] for b in bx), max(b[2] for b in bx), max(b[3] for b in bx)])
    boxes.sort(key=lambda b: (b[1] + b[3]) / 2)
    out: list[list[float]] = []
    for b in boxes:
        for o in out:
            if _one_row(b, o):
                o[:] = [min(o[0], b[0]), min(o[1], b[1]), max(o[2], b[2]), max(o[3], b[3])]
                break
        else:
            out.append(list(b))
    return out


def _uncovered(gray, bands: list[list[float]], ch: float) -> list[list[float]]:
    """Lines of writing on the page that no reading covers (the reader dropped them)."""
    import cv2
    import numpy as np
    if ch <= 0:
        return []
    ink = (gray < max(60, int(cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0]))).astype(np.uint8)
    n, lab, st, _c = cv2.connectedComponentsWithStats(ink, 8)
    keep = np.zeros(n, bool)
    hs, ws_ = st[:, cv2.CC_STAT_HEIGHT], st[:, cv2.CC_STAT_WIDTH]
    keep[1:] = (hs[1:] >= 0.4 * ch) & (hs[1:] <= 3 * ch) & (ws_[1:] <= 20 * ch)      # (letters, not rules or pictures)
    ink = keep[lab].astype(np.uint8)
    for x0, y0, x1, y1 in bands:
        ink[max(0, int(y0 - 0.2 * ch)):int(y1 + 0.2 * ch) + 1, max(0, int(x0 - ch)):int(x1 + ch) + 1] = 0
    rows = ink.sum(axis=1)
    out, y, h = [], 0, rows.size
    while y < h:
        if rows[y] > 0:
            y1 = y
            while y1 < h and rows[y1] > 0:
                y1 += 1
            if y1 - y >= 0.5 * ch:
                xs = np.nonzero(ink[y:y1].any(axis=0))[0]
                if xs.size and (xs[-1] - xs[0]) >= 4 * ch and ink[y:y1].sum() >= 8 * ch:
                    out.append([float(xs[0]), float(y), float(xs[-1] + 1), float(y1)])
            y = y1
        else:
            y += 1
    return out


def _latin_inside(words: list[dict]) -> bool:
    """A line mostly in an Indian script with Latin words in it."""
    texts = [w["text"] for w in words if w.get("text")]
    latin = sum(1 for t in texts if any(c.isascii() and c.isalpha() for c in t))
    indic = sum(1 for t in texts if any(ord(c) >= 0x0900 for c in t))
    return bool(latin) and indic >= 0.6 * len(texts)


def reread_lines(gray, lines: list[dict], langs, tess: str, ch: float) -> list[dict]:
    """Lines of writing the page reading left out are read by themselves (any language); Hindi and Bengali pages
    are read line by line – the page reading cuts their words in the middle ("পরিবর্ তন") and loses lines."""
    codes = list(langs) if isinstance(langs, (list, tuple)) else str(langs).split("+")
    indic = any(c in INDIC for c in codes)
    bands = _bands(lines)
    extra = _uncovered(gray, bands, ch)
    if not extra and not indic:
        return lines
    todo = (bands + extra) if indic else extra
    redone = []
    h, w = gray.shape[:2]
    for x0, y0, x1, y1 in todo:
        pad = max(4, int(0.25 * ch))
        X0, Y0 = max(0, int(x0) - pad), max(0, int(y0) - pad)
        X1, Y1 = min(w, int(x1) + pad), min(h, int(y1) + pad)
        got = read_strip(gray[Y0:Y1, X0:X1], codes, tess, ch)
        if indic and _latin_inside(got):
            # an English-looking word inside a Hindi / Bengali line ("SCART" for बँटवारा): read in the line's own
            # language alone; kept when it reads the same number of words in its own script
            own = [c for c in codes if c in INDIC]
            alt = read_strip(gray[Y0:Y1, X0:X1], own, tess, ch)
            if alt and abs(len(alt) - len(got)) <= 1 and not _latin_inside(alt):
                got = alt
        words = [dict(wd, box=(wd["box"][0] + X0, wd["box"][1] + Y0, wd["box"][2] + X0, wd["box"][3] + Y0))
                 for wd in got]
        if words:
            redone.append({"text": " ".join(wd["text"] for wd in words), "words": words})
    if indic:
        return redone or lines
    return lines + redone


def _same_baseline(lines: list[dict]) -> list[dict]:
    """Phase 96: pieces of one printed line that Tesseract put in separate blocks (a justified line's wide gaps,
    a list's "1." on its own) joined again, left to right."""
    def band(ln):
        ys = [(w["box"][1], w["box"][3]) for w in ln["words"]]
        return min(a for a, _b in ys), max(b for _a, b in ys)
    rows: list[list[dict]] = []
    for ln in sorted(lines, key=lambda x: (band(x)[0] + band(x)[1]) / 2):
        y0, y1 = band(ln)
        x0 = min(w["box"][0] for w in ln["words"])
        x1 = max(w["box"][2] for w in ln["words"])
        if rows:
            here = [w for piece in rows[-1] for w in piece["words"]]
            r0, r1 = band({"words": here})
            over = min(y1, r1) - max(y0, r0)
            rx0 = min(w["box"][0] for w in here)
            rx1 = max(w["box"][2] for w in here)
            ov = min(x1, rx1) - max(x0, rx0)                  # (beside, not above: the reader's boxes may touch)
            side = ov <= 0.2 * min(x1 - x0, rx1 - rx0)
            if side and over > 0.35 * min(y1 - y0, r1 - r0):
                rows[-1].append(ln)
                continue
        rows.append([ln])
    out = []
    for pieces in rows:
        words = sorted((w for p in pieces for w in p["words"]), key=lambda w: w["box"][0])
        out.append({"text": " ".join(w["text"] for w in words), "words": words})
    return out


def _screen_scale(rgb):
    """Screen text is small (≈ 96 dpi): Tesseract reads it best enlarged to print size."""
    import cv2
    h, w = rgb.shape[:2]
    k = 3.0 if h < 400 else 2.0 if max(h, w) < 2600 else 1.0
    return rgb if k == 1.0 else cv2.resize(rgb, (int(w * k), int(h * k)), interpolation=cv2.INTER_CUBIC)


INDIC = {"hin": (0x0900, 0x097F), "mar": (0x0900, 0x097F), "nep": (0x0900, 0x097F), "san": (0x0900, 0x097F),
         "ben": (0x0980, 0x09FF), "asm": (0x0980, 0x09FF), "guj": (0x0A80, 0x0AFF), "pan": (0x0A00, 0x0A7F),
         "ori": (0x0B00, 0x0B7F), "tam": (0x0B80, 0x0BFF), "tel": (0x0C00, 0x0C7F), "kan": (0x0C80, 0x0CFF),
         "mal": (0x0D00, 0x0D7F)}
HEADLINE = ("hin", "mar", "nep", "san", "ben", "asm", "pan")     # (scripts that join their letters with a top line)
NAMES = {"eng": "English", "hin": "Hindi", "ben": "Bengali", "mar": "Marathi", "nep": "Nepali", "asm": "Assamese",
         "guj": "Gujarati", "pan": "Punjabi", "ori": "Odia", "tam": "Tamil", "tel": "Telugu", "kan": "Kannada",
         "mal": "Malayalam", "san": "Sanskrit"}


def has_headline(gray, share: float = 0.7, much: float = 3.0) -> bool:
    """Phase 96: a line of Devanagari / Bengali / Gurmukhi writing – its letters hang from one long top line
    (shirorekha), so one row of the line is dark across most of its width; Latin letters never do that. (Phase 129:
    `share` of the width and `much` × the other rows – set by a caller that already knows the line is Bengali.)"""
    import cv2
    import numpy as np
    if gray is None or gray.size == 0 or gray.shape[0] < 8:
        return False
    bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1] > 0
    cols = np.nonzero(bw.any(axis=0))[0]
    if cols.size < 10:
        return False
    span = bw[:, cols[0]:cols[-1] + 1]
    rows = span.mean(axis=1)
    top = int(np.argmax(rows))
    body = rows[rows > 0.02]
    if body.size < 3:
        return False
    # (measured: Hindi's top line 0.88 of the width, 3.8 × the rest; English 0.56 and 2.2)
    return bool(rows[top] > share and rows[top] > much * float(np.median(body)) and top < 0.6 * span.shape[0])


def script_share(text: str, lang: str) -> float:
    """The share of a reading's letters that belong to the language's own script (0–1)."""
    lo, hi = INDIC.get(lang, (0, 0))
    letters = [c for c in text if not c.isspace() and not c.isdigit() and c not in ".,;:!?()[]\"'-–—|/"]
    if not letters:
        return 0.0
    return sum(lo <= ord(c) <= hi for c in letters) / len(letters)


def _read_auto(rgb, engine: str) -> dict:
    """Phase 96 – the language found by itself, line by line: everything is read as English first; a line whose
    letters hang from a top line (Hindi, Bengali …) or that reads as poor English is read again in the Indian
    languages installed (with English, for English words inside it) and the reading in its own script wins. A
    line in another language therefore comes out in its own script – not as English gibberish."""
    import cv2

    from . import restore
    first = read_image(rgb, ["eng"], engine)
    have = installed_languages()
    indic = [code for code in INDIC if code in have]
    for code in indic:
        _fetch_dictionary(code)
    dicts = restore.indic_dictionaries()
    scaled = rgb if first["engine"] == "paddle" else _screen_scale(rgb)
    gray = cv2.cvtColor(scaled, cv2.COLOR_RGB2GRAY)
    found = {"eng"} if first["text"].strip() else set()
    wanted: set[str] = set()
    tess = tessdata_dir()
    def crop_of(ln):
        boxes = [w["box"] for w in ln["words"] if w.get("box")]
        if not boxes:
            return None
        y0 = max(0, int(min(b[1] for b in boxes)) - 4)
        y1 = min(gray.shape[0], int(max(b[3] for b in boxes)) + 4)
        x0 = max(0, int(min(b[0] for b in boxes)) - 4)
        x1 = min(gray.shape[1], int(max(b[2] for b in boxes)) + 4)
        return gray[y0:y1, x0:x1], x0, y0

    def fit(text: str, code: str) -> float:
        """How well a reading fits the language: its script's share, and – with the language's dictionary – the
        share of its words that are real words (Bengali read as Hindi comes out in Devanagari too, but as
        non-words)."""
        share = script_share(text, code)
        script = restore.script_of(text.replace(" ", "")) if share else None
        words = [w for w in text.split() if restore.script_of(restore._split(w)[1] or w) == script] if script else []
        if not words:
            return share
        dic = dicts.get(script)
        good = sum(1 for w in words if restore.indic_slip(restore._split(w)[1] or w, script) is None and
                   (dic is None or dic.known(restore._split(w)[1] or w)))
        return share + good / len(words)

    def reread(ln, tries) -> str | None:
        got_crop = crop_of(ln)
        if got_crop is None:
            return None
        crop, x0, y0 = got_crop
        best = None
        for code in tries:
            got = read_strip(crop, [code, "eng"], tess, ch)
            text = " ".join(g["text"] for g in got)
            if script_share(text, code) < 0.6:
                continue
            score = fit(text, code) + (0.15 if code in found else 0.0)   # (a page rarely mixes two of them)
            if best is None or score > best[0]:
                best = (score, code, text, got)
        if best is None:
            return None
        words = []
        for w_ in best[3]:
            b = w_["box"]                                   # (back to the picture's own places)
            words.append({"text": w_["text"], "score": w_.get("score", 1.0), "lang": best[1],
                          "box": (b[0] + x0, b[1] + y0, b[2] + x0, b[3] + y0)})
        ln["words"] = words
        ln["text"] = best[2]
        ln.pop("unreadable", None)
        ln.update(restore.restore_lines([ln], None, english=False, indic=dicts)[0])   # (its own dictionary)
        for w_ in ln["words"]:
            w_["known"] = w_.get("status") != "doubtful"
            w_.setdefault("suggestion", "")
        found.add(best[1])
        return best[1]

    from .docscan import letter_height
    ch = letter_height(gray)
    first["lines"] = _join_pieces(first["lines"])
    left: list = []
    for ln in first["lines"]:
        got_crop = crop_of(ln)
        if got_crop is None:
            continue
        top_line = has_headline(got_crop[0])
        poor = ln.get("unreadable") or quality([w["text"] for w in ln["words"] if w.get("text")], ["eng"]) < 0.5
        if not (top_line or poor):
            left.append(ln)
            continue
        tries = [c for c in indic if (c in HEADLINE) == top_line] or indic
        if not tries:
            if top_line:
                wanted.add("hin/ben")
            continue
        if reread(ln, tries) is None:
            left.append(ln)
    # a page in Bengali / Hindi: lines that passed as English are tried in it too ("APATOA PACS" was Bengali
    # whose top line the check missed) – the reading in the page's own script wins only where it fits
    page_codes = [c for c in found if c != "eng"]
    if page_codes:
        for ln in left:
            reread(ln, page_codes)
        # and lines of writing the first reading left out altogether
        for x0, y0, x1, y1 in _uncovered(gray, _bands(first["lines"]), ch):
            ln = {"text": "", "words": [{"text": "?", "box": (x0, y0, x1, y1)}]}
            if reread(ln, page_codes) is not None:
                first["lines"].append(ln)
        first["lines"].sort(key=lambda ln: min((w["box"][1] for w in ln["words"] if w.get("box")), default=0))
        first["lines"] = _join_pieces(first["lines"])        # (a rescued end of a line goes back onto it)
    first["text"] = "\n".join(ln["text"] for ln in first["lines"])
    first["fixed"] = restore.summary(first["lines"])       # (counted again: lines read again replaced their noise)
    first["languages"] = sorted(found, key=lambda c: (c != "eng", c))
    first["missing"] = sorted(wanted)
    first["doubtful"] = sum(1 for ln in first["lines"] for w in ln["words"] if w.get("status") == "doubtful")
    return first


def read_image(rgb, languages: list[str] | None = None, engine: str = "auto") -> dict:
    """The text of a picture (numpy RGB) – for Copy text from the screen. Auto as for pages: Tesseract first,
    PaddleOCR when Tesseract reads it badly (and it covers the languages). Returns {engine, text, lines: [{text,
    words: [{text, score, known, suggestion}]}], doubtful: count}."""
    import numpy as np

    from . import handwriting, ppocr
    langs = languages or ["eng"]
    rgb = np.ascontiguousarray(rgb[:, :, :3])
    if "auto" in langs:                                     # (Phase 96: the language found by itself)
        return _read_auto(rgb, engine)
    pp_ok = engine in ("auto", "paddle") and ppocr.usable(langs)
    used, lines = "tesseract", []
    if engine != "paddle" or not pp_ok:
        tess = ensure_languages(langs)
        lines = _tess_lines(_screen_scale(rgb), langs, tess)
    q_t = quality([w["text"] for ln in lines for w in ln["words"]], langs) if lines else 0.0
    if pp_ok and (engine == "paddle" or q_t < AUTO_GOOD):
        import cv2
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        if bgr.shape[0] < 64:                              # (one small line: the detector wants some room)
            bgr = cv2.copyMakeBorder(cv2.resize(bgr, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC),
                                     24, 24, 24, 24, cv2.BORDER_REPLICATE)
        got, _turn = handwriting.recognise(bgr, spell=False, turns=False)
        pp_lines = [{"text": ln.text, "words": [{"text": w.text, "score": w.score, "box": tuple(w.box)}
                                                for w in ln.words]} for ln in got]
        q_p = quality([w["text"] for ln in pp_lines for w in ln["words"]], langs) if pp_lines else 0.0
        if engine == "paddle" or q_p > q_t + AUTO_MARGIN or not lines:
            used, lines = "paddle", pp_lines
    check = "eng" in langs
    lines, fixed = _honest(lines, rgb if used == "paddle" else _screen_scale(rgb), check)
    doubtful = 0
    for ln in lines:
        words = ln["text"].split()
        judged = any("status" in w for w in ln["words"])    # (Phase 96: restore.py's words – kept, with boxes)
        ws = ln["words"] if judged or len(ln["words"]) == len(words) else \
            [{"text": t, "score": 1.0} for t in words]
        for w in ws:
            if "status" in w:                                  # (Phase 96: judged already – restore.py)
                w["known"] = w["status"] not in ("doubtful",)
                w.setdefault("suggestion", "")
                doubtful += w["status"] == "doubtful"
                continue
            core = w["text"].strip(_EDGE)
            judge = check and len(core) > 3 and not any(c in core for c in "\\/:@._=#")   # (paths, addresses,
            known, sug = handwriting.check_word(w["text"]) if judge else (True, "")  # "pdf": not judged)
            w["known"], w["suggestion"] = known, sug
            if not known or w["score"] < handwriting.DOUBTFUL:
                doubtful += 1
        ln["words"] = ws
    return {"engine": used, "text": "\n".join(ln["text"] for ln in lines), "lines": lines, "doubtful": doubtful,
            "fixed": fixed}


def _honest(lines: list[dict], rgb, english: bool) -> tuple[list[dict], dict]:
    """Phase 96 (restore.py): words under a black spot marked or completed, bullets put back, misread words restored
    only when there is one clear answer, the reader's noise left out ("[unreadable]"). Returns (lines, counts)."""
    from . import restore
    try:
        import cv2

        from .docscan import letter_height
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        ch = letter_height(gray)
        spots = restore.blots(gray, ch)
    except Exception:  # noqa: BLE001
        spots = []
    rs = None
    if english:
        try:
            rs = restore.Restorer()
        except Exception:  # noqa: BLE001 – no speller: noise and bullets only
            rs = None
    if spots:
        lines = restore.mark_hidden(lines, spots, rs)
    try:
        lines = restore.find_bullets(gray, lines)
    except Exception:  # noqa: BLE001 – (no picture: the reader's own bullets only)
        pass
    lines = restore.restore_lines(lines, rs, english=english)
    return lines, restore.summary(lines)
