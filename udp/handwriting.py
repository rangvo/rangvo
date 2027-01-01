"""Handwriting recognition (and a second opinion for hard-to-read print).

Tesseract – the OCR engine used for printed text – was built for print; on handwriting it gets most words
wrong. This uses PP-OCR (Baidu's PaddleOCR models, Apache-2.0) through RapidOCR + ONNX Runtime: the models
come inside the rapidocr package (~30 MB), so it works offline with nothing to download, on any CPU.

Measured on real handwritten pages (see tests): words read correctly went from 23–40 % (Tesseract) to
71–85 %; wrong characters fell from 30–40 % to 4–6 %. Neat writing is read well, fast cursive still has
mistakes – so every word comes with a confidence, and the app lets you check the doubtful ones.
PP-OCR alone reads English / Latin letters, digits and Chinese. For fast cursive and for Hindi / Bengali, read()
lets an AI model read the lines PP-OCR found (reader "local" = a model on this PC, "gemini" = Google's, see
ai_reader.py and vlm.py).
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field

DOUBTFUL = 0.80              # words below this confidence are shown for checking (and words not in the dictionary)
_engine = None
_lock = threading.Lock()


class HandwritingUnavailable(RuntimeError):
    pass


def available() -> bool:
    try:
        import onnxruntime  # noqa: F401
        import rapidocr  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _get_engine():
    global _engine
    with _lock:
        if _engine is None:
            if not available():
                raise HandwritingUnavailable("The handwriting engine isn't installed – run setup.bat again "
                                             "(it adds the rapidocr and onnxruntime packages).")
            import logging
            from rapidocr import RapidOCR
            logging.getLogger("RapidOCR").setLevel(logging.ERROR)
            _engine = RapidOCR()
        return _engine


@dataclass
class Word:
    text: str
    score: float
    box: tuple                  # x0, y0, x1, y1 in image pixels
    known: bool = True          # False: not an English word (a likely misreading, even when the engine is sure)
    suggestion: str = ""        # the nearest dictionary word, offered – never put in by itself

    @property
    def doubtful(self) -> bool:
        return self.score < DOUBTFUL or not self.known


@dataclass
class Line:
    text: str
    score: float                # the lowest word confidence (one bad word makes the line doubtful)
    box: tuple
    words: list = field(default_factory=list)

    @property
    def doubtful(self) -> bool:
        return self.score < DOUBTFUL or any(not w.known for w in self.words)


def word_doubtful(w: dict) -> bool:
    return w["score"] < DOUBTFUL or not w.get("known", True)


def line_doubtful(ln: dict) -> bool:
    """Still to be checked: a word read with low confidence, or a word that isn't in the dictionary."""
    if ln.get("checked"):
        return False
    return ln["score"] < DOUBTFUL or any(not w.get("known", True) for w in ln.get("words", ()))


# ---------------------------------------------------------------------- spelling
# The engine's confidence alone misses many misreadings: in the tests it was 100 % sure of "recognidiean",
# "operetes" and "dhildren". Nearly all of those aren't words at all – so words missing from an English
# dictionary are flagged too (with the nearest word as a suggestion; nothing is changed automatically,
# because names and special terms aren't in a dictionary either).
_speller = None
_UK = (("our", "or"), ("isation", "ization"), ("ise", "ize"), ("ising", "izing"), ("ised", "ized"),
       ("yse", "yze"), ("tre", "ter"), ("lled", "led"), ("lling", "ling"), ("ence", "ense"), ("ogue", "og"))
_EDGE = "\"'“”‘’()[]{}<>.,;:!?*_~`|/\\"


def _spell():
    global _speller
    with _lock:
        if _speller is None:
            try:
                from spellchecker import SpellChecker
                _speller = SpellChecker()
            except Exception:  # noqa: BLE001 – not installed: confidence only
                _speller = False
    return _speller or None


def _known(sp, w: str) -> bool:
    if w in sp:
        return True
    if w.endswith("'s") and w[:-2] in sp:
        return True
    return any(a in w and w.replace(a, b) in sp for a, b in _UK)      # British spelling (colour, centre…)


def check_word(text: str) -> tuple[bool, str]:
    """(is it a dictionary word – or something not to judge, like a number or an abbreviation; suggestion)"""
    sp = _spell()
    t = text.replace("’", "'").replace("‘", "'")
    core = t.strip(_EDGE)
    if sp is None or len(core) < 2 or not core.isascii() or any(c.isdigit() for c in core) \
            or not any(c.isalpha() for c in core) or core.isupper():
        return True, ""
    low = core.lower()
    parts = [x for x in re.split(r"[-–]", low) if x]
    if all(_known(sp, x) for x in parts):
        return True, ""
    fix = ""
    if len(parts) == 1 and len(low) <= 15:
        try:
            fix = sp.correction(low) or ""
        except Exception:  # noqa: BLE001
            fix = ""
    if fix and fix != low:
        if core[0].isupper():
            fix = fix[0].upper() + fix[1:]
        i = t.find(core)
        fix = t[:i] + fix + t[i + len(core):]
    else:
        fix = ""
    return False, fix


def _check_spelling(lines: list[Line]) -> None:
    for ln in lines:
        for w in ln.words:
            w.known, w.suggestion = check_word(w.text)


def _rect(pts) -> tuple:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))


def _along(pts, box) -> tuple[float, float]:
    """Where a word's upright box begins and ends along its (maybe slanted) line, as fractions of the line's length."""
    (ax, ay), (bx, by) = ((float(pts[i][0] + pts[3 - i][0]) / 2, float(pts[i][1] + pts[3 - i][1]) / 2) for i in (0, 1))
    dx, dy = bx - ax, by - ay
    n = dx * dx + dy * dy or 1.0
    if abs(dy) > abs(dx):                                   # (a standing line)
        x = (box[0] + box[2]) / 2
        t = sorted(((x - ax) * dx + (y - ay) * dy) / n for y in (box[1], box[3]))
    else:
        y = (box[1] + box[3]) / 2
        t = sorted(((x - ax) * dx + (y - ay) * dy) / n for x in (box[0], box[2]))
    return max(0.0, t[0]), min(1.0, t[1])


def _prepare(img):
    """Only a faint or greyish scan is evened out (measured: on clear scans clean-up didn't help)."""
    import cv2
    import numpy as np
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    lo, hi = np.percentile(g, 2), np.percentile(g, 98)
    if hi - lo >= 140:
        return img if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    g = cv2.normalize(g, None, 0, 255, cv2.NORM_MINMAX)
    return cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)


def _run(img, raw: list | None = None) -> list[Line]:
    from .ppocr import REREAD_BELOW, box_part, is_long, missing_spaces, reread
    eng = _get_engine()
    # the engine's own "is this line upside down?" guess turned good lines over in tests – off;
    # whole pages that are turned are handled below
    # (Phase 143: the engine keeps the last call's switches – after a line was read again on its own, a whole page was
    # no longer searched for text)
    r = eng(img, use_det=True, use_rec=True, use_cls=False, return_word_box=True)
    if not r or r.txts is None:
        return []
    lines = []
    for i, (box, text, score) in enumerate(zip(r.boxes, r.txts, r.scores)):
        words = []
        wr = r.word_results[i] if r.word_results and i < len(r.word_results) else ()
        for item in wr or ():
            try:
                t, s, b = item
                words.append(Word(t, float(s), _rect(b)))
            except (TypeError, ValueError):
                continue
        if not words:
            words = [Word(text, float(score), _rect(box))]
        if float(score) < REREAD_BELOW and is_long(box):   # Phase 75: a long, doubtful line – read it in pieces
            better = reread(eng, img, box, text, float(score))
            if better is not None:
                text, score, toks = better
                words = [Word(t, float(s), box_part(box, f0, f1)) for t, s, f0, f1 in toks] or words
        # Phase 132: a space the engine left out, but the picture shows
        more = missing_spaces(img, box, text, [(w.text, *_along(box, w.box)) for w in words])
        if more:
            words = [words[n] if t == words[n].text else Word(t, words[n].score, box_part(box, f0, f1))
                     for n, t, f0, f1 in more]
            text = " ".join(w.text for w in words)
        low = min([w.score for w in words] + [float(score)])
        lines.append(Line(text.strip(), low, _rect(box), words))
    if raw is not None:
        raw.extend(lines)                         # (as detected – before lines of one row are joined)
    return _reading_order(lines)


def _reading_order(lines: list[Line]) -> list[Line]:
    """Top to bottom, and left to right within a row (the engine sometimes lists a word of a line last)."""
    rows: list[list[Line]] = []
    for ln in sorted(lines, key=lambda l_: (l_.box[1] + l_.box[3]) / 2):
        cy, h = (ln.box[1] + ln.box[3]) / 2, ln.box[3] - ln.box[1]
        for row in rows:
            r0 = row[0]
            rcy, rh = (r0.box[1] + r0.box[3]) / 2, r0.box[3] - r0.box[1]
            # (Phase 75: parts of one row sit side by side – two lines of a slanted page overlap from left to
            #  right, and their upright boxes are tall enough to look like one row)
            over = min(ln.box[2], r0.box[2]) - max(ln.box[0], r0.box[0])
            if over > 0.3 * min(ln.box[2] - ln.box[0], r0.box[2] - r0.box[0]):
                continue
            if abs(cy - rcy) < 0.5 * min(h, rh):
                row.append(ln)
                break
        else:
            rows.append([ln])
    out = []
    for row in rows:
        row.sort(key=lambda l_: l_.box[0])
        if len(row) == 1:
            out.append(row[0])
            continue
        words = [w for ln in row for w in ln.words]
        box = (min(l_.box[0] for l_ in row), min(l_.box[1] for l_ in row), max(l_.box[2] for l_ in row),
               max(l_.box[3] for l_ in row))
        out.append(Line(" ".join(l_.text for l_ in row), min(l_.score for l_ in row), box, words))
    return out


def _quality(lines: list[Line]) -> float:
    n = sum(len(l_.text) for l_ in lines)
    return sum(sum(w.score * len(w.text) for w in l_.words) for l_ in lines) / n * min(1.0, n / 20) if n else 0.0


def _turned(img, turn: int):
    import cv2
    code = {90: cv2.ROTATE_90_COUNTERCLOCKWISE, 270: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180}.get(turn)
    return img if code is None else cv2.rotate(img, code)


def recognise(img, spell: bool = True, turns: bool = True, report: dict | None = None) -> tuple[list[Line], int]:
    """Lines of a page image (numpy BGR). A page that reads badly is also tried turned (90/180/270°) – the
    best reading wins. Returns (lines in reading order, turn in degrees that was used)."""
    import cv2
    img = _prepare(img)
    raw: list[Line] = []
    best, best_turn = _run(img, raw), 0
    long_ = [l_ for l_ in raw if len(l_.text.strip()) >= 3]   # (a single digit or letter is tall anyway)
    tall = [l_ for l_ in long_ if (l_.box[3] - l_.box[1]) > 1.5 * (l_.box[2] - l_.box[0])]
    sideways = len(tall) > 0.5 * max(1, len(long_)) and len(tall) > 0   # lines standing up: page turned 90°
    # measured: upright handwriting reads at 0.77–0.86, the same pages upside down at 0.36–0.48
    # (turns=False: Hindi / Bengali – the engine's English reading can't tell a turned page; only a page whose
    #  lines stand up is tried turned)
    if sideways and not turns:
        # Hindi / Bengali: which way to turn can't be told by reading with the English engine – say so instead
        # of guessing (tested: neither the headline nor PP-OCR's direction model tells it reliably)
        if report is not None:
            report["sideways"] = True
    elif sideways or (turns and _quality(best) < 0.65):
        order = ((90, cv2.ROTATE_90_COUNTERCLOCKWISE), (270, cv2.ROTATE_90_CLOCKWISE), (180, cv2.ROTATE_180)) \
            if sideways else ((180, cv2.ROTATE_180), (90, cv2.ROTATE_90_COUNTERCLOCKWISE),
                              (270, cv2.ROTATE_90_CLOCKWISE))
        best_q = _quality(best) * (0.5 if sideways else 1.0)   # (upright junk from a turned page scores high)
        margin = 0.05 if sideways else 0.15     # an upright page is only turned when that reads clearly better
        for turn, code in order:
            got = _run(cv2.rotate(img, code))
            if _quality(got) > best_q + margin:
                best, best_turn, best_q = got, turn, _quality(got)
    if spell:
        _check_spelling(best)
    return best, best_turn


def to_dict(lines: list[Line]) -> list[dict]:
    return [{**asdict(l_), "words": [asdict(w) for w in l_.words]} for l_ in lines]


def from_dict(data: list[dict]) -> list[Line]:
    return [Line(d["text"], d["score"], tuple(d["box"]),
                 [Word(w["text"], w["score"], tuple(w["box"]), w.get("known", True), w.get("suggestion", ""))
                  for w in d.get("words", [])]) for d in data]


# ====================================================================== pages of a PDF / photo
def page_zoom(page) -> float:
    """How finely to render a page. A scan or photo is used at its own resolution (blowing it up or shrinking it
    made the reading worse); other pages get about 2200 pixels on the long side."""
    import pymupdf as fitz
    best = None
    area = page.rect * page.derotation_matrix         # image boxes are in the page's unturned coordinates
    for info in page.get_image_info():
        r = fitz.Rect(info["bbox"]) & area
        if not r.is_empty and r.get_area() > 0.6 * area.get_area() and info.get("width"):
            best = max(info["width"], info["height"]) / max(r.width, r.height)
            break
    if best is None:
        best = 2200 / max(page.rect.width, page.rect.height)
    return max(1.0, min(300 / 72, best))


def _page_image(page, zoom: float):
    import numpy as np
    import pymupdf as fitz
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False, colorspace="rgb")
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    return img[:, :, ::-1].copy()                 # RGB -> BGR (what OpenCV and the models expect)


def read(path: str, pages: str = "", password: str = "", dpi: int = 0, only_scans: bool = False,
         spell: bool = True, reader: str = "ppocr", language: str = "English", ai_model: str = "",
         ai_gpu: bool = True, ai_mode: str = "", gemini_model: str = "", api_key: str = "",
         progress=None, stop=None) -> dict:
    """Read the handwriting on the pages of a PDF or photo. Returns a plain dict (it travels from the helper
    process back to the app): {"pages": [{"pno", "dpi", "turn", "img_w", "img_h", "lines": [...],
    "reader": "ppocr|local|gemini", "note": "…"}], "device": "…"}.

    reader "ppocr" = the offline engine alone (English letters); "local" (a model on this PC, see vlm) /
    "gemini" = the offline engine finds the lines, an AI model reads them (see ai_reader) – needed for Hindi
    and Bengali."""
    from . import ai_reader, vlm
    if reader not in ("ppocr", "local", "gemini"):
        reader = "ppocr"
    if reader == "ppocr" and language not in ("English", ""):
        raise ai_reader.AiReaderError("Hindi and Bengali handwriting need an AI reader (on this PC or Gemini) – "
                                      "the offline engine only knows English letters.")
    from .ocr import _as_pdf, _cleanup, page_needs_ocr
    from .pdf_tools import open_pdf, parse_ranges
    _get_engine()
    model = ai_model if ai_model in vlm.MODELS else vlm.DEFAULT_MODEL
    mode = ai_mode or vlm.MODELS[model].mode
    src, tmp = _as_pdf(path)
    try:
        doc = open_pdf(src, password, need="copy")
    finally:
        _cleanup(tmp)
    out = []
    server = None
    device = ""
    stopped = ""
    try:
        sel = parse_ranges(pages, doc.page_count)
        if reader == "local":
            server = vlm.Server(model, gpu=ai_gpu, url=os.environ.get("UDP_VLM_URL", ""))
            try:
                server.start(stop=stop)
            except vlm.VlmError as e:
                raise ai_reader.AiReaderError(str(e)) from None
            device = server.device
        for n, pno in enumerate(sel):
            if stop and stop.is_set():
                raise InterruptedError("stopped")
            if stopped:
                break
            page = doc[pno]
            if only_scans and not page_needs_ocr(page):
                continue
            zoom = dpi / 72 if dpi else page_zoom(page)
            img = _page_image(page, zoom)
            english = language in ("English", "")
            report: dict = {}
            lines, turn = recognise(img, spell and english and reader == "ppocr",
                                    turns=language in ("English", "", "Mixed"), report=report)
            h, w = img.shape[:2]
            if turn in (90, 270):
                w, h = h, w                               # the size of the picture that was read
            entry = {"pno": pno, "dpi": zoom * 72, "turn": turn, "img_w": w, "img_h": h, "reader": "ppocr"}
            if report.get("sideways"):
                _note(entry, "this page seems to lie on its side – turn it upright (PDF Tools → Organise pages) "
                             "and read it again for a good result")
            if reader != "ppocr":
                t0 = time.monotonic()
                try:
                    try:
                        lines = ai_reader.read_page(
                            _turned(img, turn), lines, reader, language, server=server, mode=mode,
                            gemini_model=gemini_model, api_key=api_key, stop=stop,
                            progress=(lambda f, n=n: progress((n + f) / len(sel))) if progress else None)
                        if english and spell:
                            _flag_unknown_words(lines)
                        entry["reader"] = reader
                    except ai_reader.AiPageError as e:      # this page: keep what the offline engine read
                        if server is not None and server.proc is not None and server.proc.poll() is not None:
                            raise ai_reader.AiReaderError(
                                "The AI on this PC stopped working: " + server.log_tail() + " – try again; if it "
                                "happens again, untick “Use the graphics card” or choose a smaller model.") from None
                        if english:
                            _check_spelling(lines)
                        else:
                            lines = []
                        for ln in lines:
                            ln.score = min(ln.score, DOUBTFUL - 0.01)   # (all of it needs checking)
                            for wd in ln.words:
                                wd.score = min(wd.score, DOUBTFUL - 0.01)
                        _note(entry, f"the AI couldn't read this page ({e}); " +
                              ("the offline reading is used" if english else "it was left out"))
                except ai_reader.AiReaderError as e:        # can't go on (limit reached, AI stopped…)
                    if not out:
                        raise
                    stopped = str(e)                        # – the pages read so far are kept
                    break
                entry["seconds"] = round(time.monotonic() - t0, 1)
            entry["lines"] = to_dict(lines)
            out.append(entry)
            if progress:
                progress((n + 1) / len(sel))
    finally:
        if server is not None:
            server.stop()
        doc.close()
    return {"pages": out, "device": device, "stopped": stopped}


def _note(entry: dict, text: str) -> None:
    entry["note"] = (entry["note"] + "; " if entry.get("note") else "") + text


def _flag_unknown_words(lines: list[Line]) -> None:
    """After an AI reading: words that aren't in the dictionary are flagged too (names, legal terms and real
    misreadings) – but the AI's spelling is kept, and no suggestion replaces what it read."""
    for ln in lines:
        for w in ln.words:
            known, sug = check_word(w.text)
            if not known:
                w.known, w.suggestion = False, sug


def stats(data: dict) -> tuple[int, int]:
    """(lines, doubtful lines)."""
    lines = [ln for p in data.get("pages", []) for ln in p["lines"]]
    return len(lines), sum(1 for ln in lines if line_doubtful(ln))


_fonts: dict = {}
_SCRIPT_FONTS = {"hwdeva": "NotoSansDevanagari.ttf", "hwbeng": "NotoSansBengali.ttf"}   # (OFL, in assets/fonts)


def _font_for(page, text: str):
    """(font name on the page, Font to measure with). Helvetica covers Latin-1; Hindi and Bengali use the bundled
    Noto Sans fonts (the built-in Unicode font has no Indian letters: the text would come out as blanks); anything
    else (’ – € or Chinese) the built-in Unicode font. Embedded once per page, cut down to the used letters on save."""
    import pymupdf as fitz
    if not any(ord(c) > 255 for c in text):
        return "helv", None
    deva = sum(0x0900 <= ord(c) <= 0x097F for c in text)
    beng = sum(0x0980 <= ord(c) <= 0x09FF for c in text)
    name = "hwdeva" if deva and deva >= beng else "hwbeng" if beng else "hwcjk"
    if name not in _fonts:
        if name == "hwcjk":
            _fonts[name] = fitz.Font("cjk")
        else:
            from .tools import resource_path
            path = resource_path("assets/fonts/" + _SCRIPT_FONTS[name])
            if path.exists():
                _fonts[name] = fitz.Font(fontfile=str(path))
            else:
                import logging
                logging.getLogger("udp").warning("font %s missing – Hindi/Bengali text won't be searchable", path)
                _fonts[name] = fitz.Font("cjk")
    if name not in {f[4] for f in page.get_fonts()}:
        page.insert_font(fontname=name, fontbuffer=_fonts[name].buffer)
    return name, _fonts[name]


def _put(page, text: str, box, scale: float) -> None:
    """Invisible text exactly over the handwriting (so search and copy find it there)."""
    import pymupdf as fitz
    if not text.strip():
        return
    x0, y0, x1, y1 = (v * scale for v in box)
    h = max(2.0, y1 - y0)
    size = h * 0.75
    name, font = _font_for(page, text)
    width = (font.text_length(text, fontsize=size) if font else
             fitz.get_text_length(text, fontname="helv", fontsize=size)) or 1.0
    origin = fitz.Point(x0, y1 - h * 0.22)
    page.insert_text(origin, text, fontname=name, fontsize=size, render_mode=3,
                     morph=(origin, fitz.Matrix(max(0.05, (x1 - x0) / width), 1)))


def _layer(p: dict):
    """A one-page PDF holding only the invisible text, the size of the (possibly turned) page picture."""
    import pymupdf as fitz
    scale = 72.0 / p["dpi"]
    w, h = p["img_w"] * scale, p["img_h"] * scale
    layer = fitz.open()
    pg = layer.new_page(width=w, height=h)
    for ln in from_dict(p["lines"]):
        words = ln.text.split()
        if len(words) == len(ln.words) and all(w_.box for w_ in ln.words):
            last = len(words) - 1
            for i, (t, w_) in enumerate(zip(words, ln.words)):  # (a corrected line with the same words keeps
                # their places; Phase 75: each but the last carries its space, or copied text runs words together)
                _put(pg, t + (" " if i < last else ""), w_.box, scale)
        else:
            _put(pg, ln.text, ln.box, scale)
    return layer


def overlay_page(page, p: dict) -> None:
    """Lay a page record's lines invisibly over the page (Phase 75: also used by OCR's Auto / PaddleOCR)."""
    import pymupdf as fitz
    layer = _layer(p)
    # where the rendered picture sits, in the coordinates show_pdf_page expects – this also holds for
    # turned pages whose MediaBox / CropBox don't start at 0,0
    cb, mb = page.cropbox, page.mediabox
    target = fitz.Rect(cb.x0, mb.y1 - cb.y1, cb.x1, mb.y1 - cb.y0) * page.transformation_matrix
    page.show_pdf_page(target, layer, 0, rotate=(page.rotation - p["turn"]) % 360, overlay=True)
    layer.close()


def write_pdf(path: str, out: str, data: dict, password: str = "") -> str:
    """Searchable PDF: the pages look exactly the same; the recognised (and checked) text is laid invisibly
    over the handwriting."""
    from .ocr import _as_pdf, _cleanup
    from .pdf_tools import open_pdf, save
    src, tmp = _as_pdf(path)
    try:
        doc = open_pdf(src, password, need="modify")
    finally:
        _cleanup(tmp)
    for p in data.get("pages", []):
        overlay_page(doc[p["pno"]], p)
    try:
        if any(ord(c) > 255 for p in data.get("pages", []) for ln in p["lines"] for c in ln["text"]):
            doc.subset_fonts()                    # (otherwise every page carries the whole 4 MB font)
        save(doc, out, garbage=3, deflate=True)
    finally:
        doc.close()
    return out


def _paragraphs(lines: list[dict]) -> list[list[dict]]:
    """Lines close under each other belong together; a bigger gap starts a new paragraph."""
    if not lines:
        return []
    heights = sorted(ln["box"][3] - ln["box"][1] for ln in lines)
    lh = heights[len(heights) // 2] or 1
    paras, cur = [], [lines[0]]
    for prev, ln in zip(lines, lines[1:]):
        gap = ln["box"][1] - prev["box"][3]
        indent = abs(ln["box"][0] - prev["box"][0]) > 3 * lh
        if gap > 0.9 * lh or indent:
            paras.append(cur)
            cur = []
        cur.append(ln)
    paras.append(cur)
    return paras


def write_docx(out: str, data: dict, mark_doubtful: bool = True) -> str:
    """Editable Word file: paragraphs in reading order. Words the engine wasn't sure about (and nobody checked)
    are highlighted yellow, so you know where to look."""
    import os
    from docx import Document
    from docx.enum.text import WD_COLOR_INDEX
    doc = Document()
    for i, p in enumerate(data.get("pages", [])):
        if i:
            doc.add_page_break()
        for para in _paragraphs(p["lines"]):
            dp = doc.add_paragraph()
            for j, ln in enumerate(para):
                if j:
                    dp.add_run(" ")
                words = ln["text"].split()
                flags = [word_doubtful(w) for w in ln.get("words", [])]
                if len(flags) == 1 and len(words) > 1:
                    flags = flags * len(words)        # (no word boxes from the engine: the line as a whole)
                if len(flags) != len(words) or ln.get("checked"):
                    flags = [False] * len(words)
                for k, (w, bad) in enumerate(zip(words, flags)):
                    run = dp.add_run(("" if k == 0 else " ") + w)
                    if mark_doubtful and bad:
                        run.font.highlight_color = WD_COLOR_INDEX.YELLOW
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    doc.save(out)
    return out


def write_text(out: str, data: dict) -> str:
    import os
    parts = []
    for p in data.get("pages", []):
        parts.append("\n\n".join(" ".join(ln["text"] for ln in para) for para in _paragraphs(p["lines"])))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n\n\f".join(parts))
    return out


def write(kind: str, path: str, out: str, data: dict, password: str = "", mark_doubtful: bool = True) -> str:
    if kind == "pdf":
        return write_pdf(path, out, data, password)
    if kind == "docx":
        return write_docx(out, data, mark_doubtful)
    return write_text(out, data)
