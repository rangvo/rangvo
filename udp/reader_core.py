"""Document engine for the Reader (PyMuPDF): PDF, EPUB, MOBI, FB2, CBZ, CBR, XPS, TXT, HTML.

Rendering with 12 colour themes (night, sepia, eye-care green, blue-light filter …), reflowable
books re-laid out for any font size, text extraction (reflow view, text-to-speech), search, table
of contents, PDF annotations (highlight, underline, strike-out, squiggly, notes, freehand ink) and
PDF form filling saved back into the file.

Licence note: PyMuPDF is AGPL-3.0 (free for personal use; selling a closed-source app that
includes it needs a commercial PyMuPDF licence).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass

import pymupdf

from .system import NO_WINDOW
from .tools import extract_command, sevenzip_exe

log = logging.getLogger(__name__)

from .formats import BOOK_EXTS, REFLOW_EXTS  # noqa: E402,F401  (kept here for older imports)

# name: (paper colour, ink colour)
THEMES: dict[str, tuple[str, str]] = {
    "Normal": ("#ffffff", "#000000"),
    "Paper": ("#faf8f1", "#2e2e2e"),
    "Sepia": ("#f4ecd8", "#5b4636"),
    "Blue-light filter": ("#fff1dc", "#2b1d0e"),
    "Eye-care green": ("#cce8cf", "#1e3320"),
    "Gray": ("#e4e4e4", "#1f1f1f"),
    "Solarized light": ("#fdf6e3", "#586e75"),
    "Night": ("#121212", "#cfcfcf"),
    "Dark": ("#1e1f24", "#e6e6e6"),
    "Solarized dark": ("#002b36", "#93a1a1"),
    "Midnight blue": ("#0b1a2e", "#c8d3e6"),
    "Amber night": ("#140f00", "#ffbf47"),
}
ANNOT_KINDS = ("highlight", "underline", "strikeout", "squiggly")
ANNOT_COLORS = {"highlight": (1, 0.92, 0.23), "underline": (0.1, 0.45, 1), "strikeout": (0.9, 0.1, 0.1),
                "squiggly": (0.1, 0.7, 0.3)}


def _rgb_int(hex_color: str) -> int:
    return int(hex_color.lstrip("#"), 16)


class UnsupportedFormat(Exception):
    pass


@dataclass
class Document:
    path: str
    doc: pymupdf.Document
    reflowable: bool
    is_pdf: bool
    temp_dir: str = ""
    font_size: float = 11.0

    @property
    def page_count(self) -> int:
        return self.doc.page_count

    def close(self) -> None:
        try:
            self.doc.close()
        finally:
            if self.temp_dir:
                shutil.rmtree(self.temp_dir, ignore_errors=True)


def _cbr_to_cbz(path: str) -> tuple[str, str]:
    exe = sevenzip_exe()
    if not exe:
        raise UnsupportedFormat("CBR comics are RAR files – install 7-Zip (7-zip.org) or WinRAR to open them")
    tmp = tempfile.mkdtemp(prefix="udp_cbr_")
    out = os.path.join(tmp, "x")
    os.makedirs(out, exist_ok=True)
    r = subprocess.run(extract_command(exe, path, out), capture_output=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise UnsupportedFormat("Could not open this CBR file")
    imgs = sorted((os.path.join(dp, f) for dp, _d, fs in os.walk(out) for f in fs
                   if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"))),
                  key=lambda p: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p)])
    cbz = os.path.join(tmp, "book.cbz")
    with zipfile.ZipFile(cbz, "w") as z:
        for i, p in enumerate(imgs):
            z.write(p, f"{i:05d}{os.path.splitext(p)[1]}")
    return cbz, tmp


def open_document(path: str, font_size: float = 11.0, width: float = 420, height: float = 595,
                  convert: bool = True) -> Document:
    """Phase 64: Word, DjVu (and .doc / .odt / .rtf) open through their readable copy (reader_formats) – made
    now if `convert` (the Library makes it in the background first), else UnsupportedFormat until it exists."""
    ext = os.path.splitext(path)[1].lower()
    from . import reader_formats as rf
    if rf.converted(path):
        if ext not in BOOK_EXTS:
            raise UnsupportedFormat(f"{ext} can't be opened in the Reader")
        real = rf.cached(path)
        if not real:
            if not convert:
                raise UnsupportedFormat("not converted yet")
            try:
                real = rf.prepare(path)
            except rf.NeedsProgram:
                raise
            except (rf.ConvertError, OSError) as e:
                raise UnsupportedFormat(str(e)) from e
        try:
            doc = pymupdf.open(real)
        except Exception as e:  # noqa: BLE001
            raise UnsupportedFormat(str(e)) from e
        d = Document(path, doc, doc.is_reflowable, False, "", font_size)     # (not a PDF: nothing is saved into it)
        if d.reflowable:
            relayout(d, font_size, width, height)
        return d
    if ext == ".chm":
        raise UnsupportedFormat("CHM help files are not supported (old Windows format)")
    if ext not in BOOK_EXTS:
        raise UnsupportedFormat(f"{ext or 'This file'} can't be opened in the Reader")
    tmp = ""
    real = path
    if ext == ".cbr":
        real, tmp = _cbr_to_cbz(path)
    elif ext in (".azw", ".azw3"):
        tmp = tempfile.mkdtemp(prefix="udp_azw_")
        real = os.path.join(tmp, "book.mobi")           # unprotected Kindle files are MOBI inside
        shutil.copy(path, real)
    elif ext == ".md":
        tmp = tempfile.mkdtemp(prefix="udp_md_")
        real = os.path.join(tmp, "book.txt")
        shutil.copy(path, real)
    try:
        doc = pymupdf.open(real)
    except Exception as e:  # noqa: BLE001
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
        msg = str(e)
        if "drm" in msg.lower() or "encrypt" in msg.lower():
            msg = "This book is DRM-protected and can only be read in the store's own app"
        raise UnsupportedFormat(msg) from e
    if doc.needs_pass:
        doc.close()
        raise UnsupportedFormat("This document is password-protected")
    d = Document(path, doc, doc.is_reflowable, doc.is_pdf, tmp, font_size)
    if d.reflowable:
        relayout(d, font_size, width, height)
    return d


def relayout(d: Document, font_size: float, width: float = 420, height: float = 595) -> None:
    """Reflowable books (EPUB/MOBI/FB2/TXT…): new font size / page shape."""
    if d.reflowable:
        d.doc.layout(width=width, height=height, fontsize=font_size)
        d.font_size = font_size


def render_page(d: Document, index: int, zoom: float = 1.5, theme: str = "Normal",
                annots: bool = True, ink_darken: bool = False) -> pymupdf.Pixmap:
    page = d.doc[index]
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, annots=annots)
    if ink_darken:                                      # Phase 110: faded scans – the page picture only, never the file
        from .reader_comfort import ink_darken as _darken
        pix = _darken(pix)
    paper, ink = THEMES.get(theme, THEMES["Normal"])
    if (paper, ink) != THEMES["Normal"]:
        if pix.n != 3:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        pix.tint_with(_rgb_int(ink), _rgb_int(paper))   # black -> ink, white -> paper
    return pix


def page_text(d: Document, index: int, trim_blank_lines: bool = True) -> str:
    text = d.doc[index].get_text("text")
    if trim_blank_lines:
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def reflow_text(d: Document, index: int, trim_blank_lines: bool = True) -> list[str]:
    """Paragraphs of a page for the reflow view (lines inside a block joined, hyphens mended)."""
    paras = []
    for b in d.doc[index].get_text("blocks"):
        if b[6] != 0:          # image block
            continue
        t = b[4].replace("-\n", "").replace("\n", " ").strip()
        t = re.sub(r"\s{2,}", " ", t)
        if t or not trim_blank_lines:
            paras.append(t)
    return paras


def toc(d: Document) -> list[tuple[int, str, int]]:
    """(level, title, page index)."""
    return [(lvl, title, max(0, page - 1)) for lvl, title, page, *_ in d.doc.get_toc()]


MAX_HITS = 500


def search_page(d: Document, index: int, text: str) -> list[pymupdf.Rect]:
    """Where the words stand on one page (Phase 143: the Reader looks through a long book page by page)."""
    try:
        return d.doc[index].search_for(text)
    except Exception:  # noqa: BLE001 – (one damaged page must not end the search)
        return []


def search(d: Document, text: str, max_hits: int = MAX_HITS) -> list[tuple[int, pymupdf.Rect]]:
    hits = []
    for i in range(d.page_count):
        for r in search_page(d, i, text):
            hits.append((i, r))
            if len(hits) >= max_hits:
                return hits
    return hits


def word_at(d: Document, index: int, x: float, y: float) -> str:
    for w in d.doc[index].get_text("words"):
        if w[0] <= x <= w[2] and w[1] <= y <= w[3]:
            return re.sub(r"^\W+|\W+$", "", w[4])
    return ""


# ------------------------------------------------------------------- annotations (PDF)
def add_text_markup(d: Document, index: int, rect: pymupdf.Rect, kind: str = "highlight") -> int:
    """Mark the words inside `rect` (page coordinates). Returns how many words were marked."""
    if not d.is_pdf:
        raise UnsupportedFormat("Annotations can be saved into PDF files only")
    page = d.doc[index]
    words = [pymupdf.Rect(w[:4]) for w in page.get_text("words") if pymupdf.Rect(w[:4]).intersects(rect)]
    if not words:
        return 0
    quads = [w.quad for w in words]
    fn = {"highlight": page.add_highlight_annot, "underline": page.add_underline_annot,
          "strikeout": page.add_strikeout_annot, "squiggly": page.add_squiggly_annot}[kind]
    a = fn(quads)
    a.set_colors(stroke=ANNOT_COLORS[kind])
    a.update()
    return len(words)


def page_words(d: Document, index: int) -> list[tuple]:
    """Phase 91: the page's words in reading order – (x0, y0, x1, y1, word, block, line, n)."""
    try:
        return in_reading_order(d.doc[index].get_text("words"))
    except Exception:  # noqa: BLE001 – a page that can't be read has no words
        return []


GUTTER = 6.0                 # points between two columns of text


def in_reading_order(words: list[tuple]) -> list[tuple]:
    """30 Dec 2026: line by line down the page, and a column to its end before the next one (before, marking three lines of
    the left column marked the right column's lines too). A table is no column: its rows stay together."""
    lines: dict = {}
    for w in words:
        lines.setdefault((w[5], w[6]), []).append(w)
    boxes = []
    for ws in lines.values():
        ws.sort(key=lambda w: w[0])
        boxes.append((min(w[0] for w in ws), min(w[1] for w in ws), max(w[2] for w in ws), max(w[3] for w in ws), ws))
    boxes.sort(key=lambda b: ((b[1] + b[3]) / 2, b[0]))
    rows: list[list] = []
    for b in boxes:                                              # (what stands side by side is one row)
        mid = (b[1] + b[3]) / 2
        if rows and rows[-1][0][1] <= mid <= rows[-1][0][3] and not any(b[0] < o[2] and o[0] < b[2] for o in rows[-1]):
            rows[-1].append(b)
        else:
            rows.append([b])

    def spans(have: list, row: list) -> list:
        out: list = []
        for x0, x1 in sorted([*have, *((b[0], b[2]) for b in row)]):
            if out and x0 - out[-1][1] < GUTTER:
                out[-1] = (out[-1][0], max(out[-1][1], x1))
            else:
                out.append((x0, x1))
        return out

    def columns(part: list, cols: list) -> list | None:
        """The lines of each column – None when it is something else (a table, a list with numbers beside it)."""
        got = [[b for row in part for b in row if c[0] <= b[0] <= c[1]] for c in cols]
        if all(len(g) >= 3 and c[1] - c[0] >= 90 and sum(len(b[4]) for b in g) / len(g) >= 3 for g, c in zip(got, cols)):
            return got
        return None
    out: list = []
    i = 0
    while i < len(rows):
        have, best = [], None
        for j in range(i, len(rows)):
            if j > i:                                            # (a wide empty stripe: what comes below is something else)
                above, here = max(b[3] for b in rows[j - 1]), min(b[1] for b in rows[j])
                if here - above > 2.5 * (rows[j][0][3] - rows[j][0][1]):
                    break
            have = spans(have, rows[j])
            if len(have) >= 2:
                best = (j, have)
            elif best is not None or j - i >= 2:
                break
        got = columns(rows[i:best[0] + 1], best[1]) if best else None
        if got is None:
            out += [w for b in sorted(rows[i]) for w in b[4]]
            i += 1
        else:
            out += [w for col in got for b in col for w in b[4]]
            i = best[0] + 1
    return out


def words_between(words: list[tuple], a: tuple[float, float], b: tuple[float, float], near: float = 24.0) -> list[tuple]:
    """The words a drag from a to b marks (30 Dec 2026): along the lines, as in every reader – and none when the drag
    is away from any text. A click marks the word under it."""
    if abs(a[0] - b[0]) + abs(a[1] - b[1]) < 3:
        return [w for w in words if w[0] - 1 <= a[0] <= w[2] + 1 and w[1] - 1 <= a[1] <= w[3] + 1][:1]
    box = (min(a[0], b[0]) - near, min(a[1], b[1]) - near, max(a[0], b[0]) + near, max(a[1], b[1]) + near)
    if not any(w[0] < box[2] and w[2] > box[0] and w[1] < box[3] and w[3] > box[1] for w in words):
        return []
    return select_words(words, a, b)


def select_words(words: list[tuple], a: tuple[float, float], b: tuple[float, float]) -> list[tuple]:
    """Phase 91: the words from the one nearest point a to the one nearest point b, in reading order (dragging
    across lines takes the lines between whole, like any reader)."""
    if not words:
        return []

    def nearest(pt):
        x, y = pt
        best, bi = None, 0
        for i, w in enumerate(words):
            dx = max(w[0] - x, 0.0, x - w[2])
            dy = max(w[1] - y, 0.0, y - w[3])
            dist = dy * 4 + dx                             # (the line counts more than the place along it)
            if best is None or dist < best:
                best, bi = dist, i
        return bi
    i, j = nearest(a), nearest(b)
    if i > j:
        i, j = j, i
    return list(words[i:j + 1])


def words_text(words: list[tuple]) -> str:
    """The selected words as text: spaces within a line, a new line between lines, a blank line between blocks."""
    out, last = [], None
    for w in words:
        key = (w[5], w[6])
        if last is not None:
            out.append(" " if key == last else ("\n" if key[0] == last[0] else "\n\n"))
        out.append(w[4])
        last = key
    return "".join(out)


def add_markup_words(d: Document, index: int, words: list[tuple], kind: str = "highlight") -> int:
    """Phase 91: mark exactly these words (a selection)."""
    if not d.is_pdf:
        raise UnsupportedFormat("Annotations can be saved into PDF files only")
    if not words:
        return 0
    page = d.doc[index]
    fn = {"highlight": page.add_highlight_annot, "underline": page.add_underline_annot,
          "strikeout": page.add_strikeout_annot, "squiggly": page.add_squiggly_annot}[kind]
    a = fn([pymupdf.Rect(w[:4]).quad for w in words])
    a.set_colors(stroke=ANNOT_COLORS[kind])
    a.update()
    return len(words)


def link_at(d: Document, index: int, x: float, y: float) -> dict | None:
    """Phase 91: the link under a point of a page – {"kind": "uri", "uri": …} or {"kind": "page", "page": n}."""
    try:
        for ln in d.doc[index].get_links():
            if pymupdf.Rect(ln["from"]).contains((x, y)):
                if ln.get("uri"):
                    return {"kind": "uri", "uri": ln["uri"]}
                if ln.get("page", -1) >= 0:
                    return {"kind": "page", "page": int(ln["page"])}
    except Exception:  # noqa: BLE001
        return None
    return None


def add_note(d: Document, index: int, x: float, y: float, text: str) -> None:
    if not d.is_pdf:
        raise UnsupportedFormat("Annotations can be saved into PDF files only")
    a = d.doc[index].add_text_annot((x, y), text, icon="Note")
    a.update()


def add_ink(d: Document, index: int, strokes: list[list[tuple[float, float]]], color=(0.9, 0.1, 0.1),
            width: float = 2.0) -> None:
    if not d.is_pdf:
        raise UnsupportedFormat("Annotations can be saved into PDF files only")
    a = d.doc[index].add_ink_annot(strokes)
    a.set_colors(stroke=color)
    a.set_border(width=width)
    a.update()


def list_annotations(d: Document, index: int) -> list[tuple[int, str, str]]:
    if not d.is_pdf:
        return []
    return [(a.xref, a.type[1], a.info.get("content", "")) for a in d.doc[index].annots()]


def delete_annotation(d: Document, index: int, xref: int) -> None:
    page = d.doc[index]
    for a in page.annots():
        if a.xref == xref:
            page.delete_annot(a)
            return


# ------------------------------------------------------------------- forms (PDF)
def form_fields(d: Document) -> list[dict]:
    out = []
    if not d.is_pdf:
        return out
    for i in range(d.page_count):
        for w in d.doc[i].widgets() or []:
            out.append({"page": i, "name": w.field_name, "type": w.field_type_string,
                        "value": w.field_value, "choices": list(w.choice_values or [])})
    return out


def set_field(d: Document, page_index: int, name: str, value) -> bool:
    for w in d.doc[page_index].widgets() or []:
        if w.field_name == name:
            if w.field_type_string == "CheckBox":
                w.field_value = w.on_state() if value in (True, "Yes", "On", "1", 1) else "Off"
            else:
                w.field_value = value
            w.update()
            return True
    return False


def save(d: Document, path: str | None = None) -> str:
    """Save annotations / form values. Same file (incremental) when possible."""
    target = path or d.path
    if target == d.path and d.doc.can_save_incrementally():
        d.doc.saveIncr()
    else:
        d.doc.save(target, garbage=3, deflate=True)
    return target


# ------------------------------------------------------------------- dictionary
def define(word: str, timeout: float = 8) -> list[str]:
    """English definitions from the free dictionaryapi.dev (needs internet)."""
    import httpx
    word = word.strip().lower()
    if not word:
        return []
    r = httpx.get(f"https://api.dictionaryapi.dev/api/v2/entries/en/{word}", timeout=timeout)
    if r.status_code == 404:
        return []
    r.raise_for_status()
    out = []
    for entry in r.json():
        for m in entry.get("meanings", []):
            pos = m.get("partOfSpeech", "")
            for d in m.get("definitions", [])[:3]:
                out.append(f"({pos}) {d.get('definition', '')}")
    return out[:8]


def translate_url(text: str, target: str = "hi") -> str:
    from urllib.parse import quote
    return f"https://translate.google.com/?sl=auto&tl={target}&text={quote(text)}&op=translate"
