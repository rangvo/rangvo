"""Phase 133 – PDF → Word for the pages the flowing converters can't do: a background picture with a table or columns (they
came out overlapped, on two pages) and scans with a border, an emblem or stamps (pages of junk without the background).

Two ways: **exact** – the page without its text is one picture behind; every block of text lies in a text box where it was,
tables are real Word tables at their place. **flow** – the same picture behind, but real paragraphs, tables and columns that
move on when you type. `way()` says which page takes which; "" means the converters used before (pdf2docx, ocr.ocr_to_docx).

Each page is first made a `Sheet` (typed_sheet / scan_sheet), then written by `Writer`. All lengths are points. A scan is read
by scan_edit.recognise, the reader of the PDF editor. Text on a curve or a slant stays part of the picture."""
from __future__ import annotations

import difflib
import io
import re
import statistics
from dataclasses import dataclass, field
from xml.sax.saxutils import escape, quoteattr

import pymupdf as fitz

MODES = ("auto", "exact", "flow")
MOST = 1584.0                    # the longest side of a Word page (22 inches)
BIG = 0.45                       # a picture over this share of the page is its background
BASE = 0.8                       # where the letters stand in a line of a fixed height (measured: within 0.5 pt)
EMU = 12700
NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
      'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"')


# ------------------------------------------------------------------ what is on a page
@dataclass
class Run:
    text: str
    font: str
    size: float
    sx: float = 1.0              # how much wider than the font's own letters
    bold: bool = False
    italic: bool = False
    color: str = "000000"
    link: str = ""
    up: float = 0.0              # a raised letter (x²), points


@dataclass
class Line:
    x0: float
    x1: float
    base: float
    size: float
    runs: list
    fit: float = 1.0             # what makes the line as long as it was on the page
    first: float = 0.0           # how wide its first word is


@dataclass
class Block:
    lines: list
    align: str = "left"

    @property
    def rect(self) -> fitz.Rect:
        return fitz.Rect(min(ln.x0 for ln in self.lines), self.lines[0].base - 0.8 * self.lines[0].size,
                         max(ln.x1 for ln in self.lines), self.lines[-1].base + 0.22 * self.lines[-1].size)


@dataclass
class Cell:
    rect: fitz.Rect
    cols: int = 1
    rows: int = 1                # 0: the lower part of a cell joined downwards
    blocks: list = field(default_factory=list)
    sides: dict = field(default_factory=dict)       # side -> (width, colour)
    fill: str = ""


@dataclass
class Table:
    rect: fitz.Rect
    xs: list
    ys: list
    rows: list


@dataclass
class Sheet:
    w: float
    h: float
    picture: bytes | None
    blocks: list
    tables: list = field(default_factory=list)


# ------------------------------------------------------------------ which page goes which way
def way(doc: fitz.Document, pno: int, scanned: bool, layout: str = "auto") -> str:
    """"exact" / "flow", or "" – the page is converted as before Phase 133."""
    if layout == "exact":
        return "exact"
    if scanned:
        return "" if not decorated(doc, pno) else "exact" if layout == "auto" else "flow"
    if not has_background(doc[pno]):
        return ""
    if layout == "flow":
        return "flow"
    page = doc[pno]
    if find_tables(page):
        return "exact"
    bands = _bands([b.rect for b in _typed_blocks(doc, pno)[0]])
    return "exact" if bands is None or any(len(cols) > 1 for cols in bands) else ""


def has_background(page: fitz.Page) -> bool:
    """A picture or a coloured area behind most of the page."""
    area = BIG * abs(page.rect)
    if any(abs(fitz.Rect(i["bbox"]) & page.rect) > area for i in page.get_image_info()):
        return True
    return any(d.get("fill") and min(d["fill"]) < 0.985 and (d.get("fill_opacity") or 0) > 0.02 and
               abs(fitz.Rect(d["rect"]) & page.rect) > area for d in page.get_drawings())


def decorated(doc: fitz.Document, pno: int) -> bool:
    """A scan with more on it than text on paper: a border, an emblem, a ruled table. Specks, a signature and the dark edge
    of the scanner's glass don't count, and a page that leans is left to the old way (a text box can't lean along)."""
    import cv2
    import numpy as np

    from . import text_areas as ta
    page = doc[pno]
    z = min(200 / 72, 2000 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csRGB)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    found = ta.find(rgb, z)
    if found is None or not found.boxes or abs(found.lean) > 0.7:
        return False
    k = 1000 / max(rgb.shape[:2])
    small = cv2.resize(rgb, (round(rgb.shape[1] * k), round(rgb.shape[0] * k)), interpolation=cv2.INTER_AREA)
    H, W = small.shape[:2]
    text = ta._mask(found.boxes, W, H, k)
    q = (small >> 4).astype(np.int32)
    key = (q[:, :, 0] << 8) | (q[:, :, 1] << 4) | q[:, :, 2]
    paper = np.median(small[key == np.bincount(key.ravel()).argmax()], axis=0)
    ink = (np.abs(small.astype(np.int16) - paper.astype(np.int16)).max(axis=2) > 45).astype(np.uint8)

    def things(mask):
        n, _lab, stat, _c = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for x, y, w, h, a in stat[1:n].tolist():
            if x > 1 and y > 1 and x + w < W - 1 and y + h < H - 1:     # (not the desk or the edge of the glass)
                yield w, h, a
    page = 0.01 * W * H
    total = 0.0
    for w, h, _a in things(ink):                                       # (the text's boxes would cut a table's lines up)
        if w > 0.4 * W and h > 0.06 * H:                                # a frame, a ruled table
            return True
        if w > 0.6 * W and h <= 6:                                      # a rule across the page: one alone is nothing
            total += 0.4 * page
    total += sum(a for w, h, a in things(ink & (1 - text)) if a > 30 and not (w > 0.6 * W and h <= 6))
    return total > 0.9 * page


# ------------------------------------------------------------------ fonts
WORD = {"Helvetica": "Arial", "Times": "Times New Roman", "Courier": "Courier New"}


class _Fonts:
    """Names and widths of the fonts Word will use on this PC."""

    def __init__(self):
        self._typed: dict = {}
        self._ink: dict = {}

    def typed(self, name: str, flags: int):
        from . import pdf_edit as pe
        bold = bool(flags & 16) or "bold" in name.lower()
        italic = bool(flags & 2) or "italic" in name.lower() or "oblique" in name.lower()
        key = (name, bold, italic, flags & 12)
        if key not in self._typed:
            ch = pe.match_font(name, bold, italic, bool(flags & 4), bool(flags & 8))
            try:
                font = ch.font(bold, italic)
            except Exception:  # noqa: BLE001 – a font file MuPDF can't read
                font = None
            self._typed[key] = (WORD.get(ch.name, ch.name), font, ch.exact, bold, italic)
        return self._typed[key]

    def indic(self, s: str):
        """(name in Word, its file) for Bengali "b" / Hindi "d": Windows' own font for them, else the app's."""
        from . import pdf_edit as pe
        from . import scan_look as sl
        e = pe.font_index().get(pe._norm("Nirmala UI"))
        if e and e.get("regular"):
            return "Nirmala UI", e["regular"]
        import sys
        return ("Nirmala UI" if sys.platform == "win32" else sl.NAMES[s]), sl.file_of(s)

    def ink(self, words, path: str, base14: str, shaped: bool) -> dict:
        """{word: its ink in the font} (scan_look), measured once."""
        from . import scan_look as sl
        have = self._ink.setdefault((path, base14, shaped), {})
        todo = tuple(w for w in dict.fromkeys(words) if w not in have)
        if todo:
            try:
                have.update(sl._ink_boxes(todo, path, base14, shaped))
            except Exception:  # noqa: BLE001 – unreadable font: the sizes of the page's own reading stand
                pass
            for w in todo:
                have.setdefault(w, None)
        return have

    def wide(self, text: str, name: str, path: str, base14: str, shaped: bool, bold: bool) -> float | None:
        """How far a piece of text reaches in a font, in ems – with the spaces at its end (None: can't be said)."""
        from . import pdf_edit as pe
        key = ("wide", name, path, bold)
        if key not in self._typed:
            try:
                if shaped:
                    font = fitz.Font(fontfile=path)
                else:
                    ch = pe.match_font(name, bold, family=name) if path else pe.FontChoice(
                        {"tiro": "Times", "cour": "Courier"}.get(base14, "Helvetica"))
                    font = ch.font(bold)
            except Exception:  # noqa: BLE001 – a font file MuPDF can't read
                font = None
            self._typed[key] = font
        font = self._typed[key]
        if font is None:
            return None
        if not shaped:
            return font.text_length(text, 1)
        bare = text.strip()
        ink = self.ink([bare], path, base14, True).get(bare)
        return ink and ink[2] + (len(text) - len(bare)) * font.text_length(" ", 1)


# ------------------------------------------------------------------ a typed page
def _typed_blocks(doc: fitz.Document, pno: int, fonts: _Fonts | None = None, skip=(), links=()) -> tuple[list, list]:
    """The page's straight texts as Blocks (pdf_edit's paragraphs), and the thin strips their letters stand on."""
    from . import pdf_edit as pe
    fonts = fonts or _Fonts()
    blocks, strips = [], []
    texts = [tb for tb in pe.text_blocks(doc, pno) if not (tb.angle or tb.slant or tb.scan) and tb.spans]
    gutters = _gutters([(size, spans) for tb in texts for (_a, _b, _c, size), spans in zip(tb.lines, tb.spans)])
    for tb in texts:
        cols: dict = {}                                                 # (columns close together were read as one line)
        for (_x0, base, _x1, size), spans in zip(tb.lines, tb.spans):
            for k, part in _split_at(size, spans, gutters):
                ink = [s for s in part if s[0].strip()]
                if not ink:
                    continue
                ln = _typed_line(ink[0][5], base, max(s[7] for s in ink), size, part, fonts, links)
                if ln is not None:
                    cols.setdefault(k, []).append(ln)
                    strips += [fitz.Rect(s[5] + 0.2, s[6] - 0.32 * s[2], max(s[7] - 0.2, s[5] + 0.4), s[6] - 0.12 * s[2])
                               for s in ink]
        for lines in cols.values():
            blocks.append(Block(lines, _align(lines) if tb.align in ("left", "justify") else tb.align))
    return (_regrouped(blocks) if gutters else blocks), strips


def _regrouped(blocks: list) -> list:
    """Lines of columns that were read as one, put back under each other: the same left edge and size, evenly spaced."""
    lines = sorted((ln for b in blocks if b.align in ("left", "justify") for ln in b.lines), key=lambda ln: ln.base)
    if not lines:
        return blocks
    old = {id(ln): b.align for b in blocks for ln in b.lines}
    groups: list = []
    for ln in lines:
        for g in groups:
            q = g[-1]
            step = ln.base - q.base
            usual = g[-1].base - g[-2].base if len(g) > 1 else 1.45 * q.size
            if abs(ln.size - q.size) < 0.3 and (abs(ln.x0 - q.x0) < 1.5 or abs(ln.x0 - min(x.x0 for x in g)) < 1.5) and \
                    0.8 * q.size < step < 1.12 * max(usual, 1.1 * q.size):
                g.append(ln)
                break
        else:
            groups.append([ln])
    out = [b for b in blocks if b.align not in ("left", "justify")]
    out += [Block(g, _align(g) if len(g) > 1 else old[id(g[0])]) for g in groups]
    return sorted(out, key=lambda b: (b.rect.y0, b.rect.x0))


def _gutters(lines: list) -> list[float]:
    """Where columns start that stand so close to the one before that their lines were read as one: the same place, after a
    clear gap, in at least three lines. (The gaps of justified text are as wide now and then, but never under each other.)"""
    starts = sorted(b[5] for size, spans in lines for a, b in zip(spans, spans[1:])
                    if b[0].strip() and a[0].strip() and b[5] - a[7] > 0.75 * size)
    starts += sorted(c[5] for size, spans in lines for a, b, c in zip(spans, spans[1:], spans[2:])
                     if not b[0].strip() and c[0].strip() and a[0].strip() and c[5] - a[7] > 0.75 * size)
    out: list = []
    for v in sorted(starts):
        if out and v - out[-1][0] < 1.2:
            out[-1].append(v)
        else:
            out.append([v])
    return [min(g) for g in out if len(g) >= 3]


def _split_at(size: float, spans, gutters: list[float]):
    """The pieces of a line between the gutters: (number of its column, spans)."""
    out: list = [(0, [])]
    end = None
    for s in spans:
        if end is not None and s[0].strip() and s[5] - end > 0.75 * size:
            k = next((i for i, g in enumerate(gutters, 1) if -0.5 < s[5] - g < 1.3), 0)
            if k:
                out.append((k, []))
        out[-1][1].append(s)
        if s[0].strip():
            end = s[7]
    return out


def _align(lines: list) -> str:
    """How the lines of a text stand, by their two ends."""
    if len(lines) < 2:
        return "left"
    a, b = [ln.x0 for ln in lines], [ln.x1 for ln in lines]
    if max(a[1:]) - min(a[1:]) < 2:
        full = sum(max(b) - v < 1.5 for v in b[:-1])
        return "justify" if len(lines) > 2 and full >= max(2, 0.6 * (len(b) - 1)) else "left"
    if max(b) - min(b) < 2:
        return "right"
    mid = [(p + q) / 2 for p, q in zip(a, b)]
    return "center" if max(mid) - min(mid) < 2 else "left"


def _typed_line(x0, base, x1, size, spans, fonts, links) -> Line | None:
    runs, measure, sure = [], [], True
    end = None
    for text, name, sz, color, flags, x, b, sx1 in spans:
        text = re.sub("[\ue000-\uf8ff]", "•", text).replace("\u00a0", " ")          # (a symbol font's bullet)
        text = "".join(c for c in text if c >= " ")
        if not text:
            continue
        if not runs:
            text = text.lstrip()
        if end is not None and x - end > 0.15 * sz and not text.startswith(" ") and not runs[-1].text.endswith(" "):
            runs[-1].text += " "
        end = sx1
        word, font, exact, bold, italic = fonts.typed(name, flags)
        link = next((u for r, u in links if r.contains(fitz.Point((x + sx1) / 2, b - 0.3 * sz))), "")
        raised = base - b if 0.06 * size < abs(base - b) < 0.7 * size and sz < 0.9 * size else 0.0
        runs.append(Run(text, word, sz, 1.0, bold, italic, color.lstrip("#"), link, raised))
        if font is None or re.search("[\u0590-\u109f]", text):               # (letters that are shaped: not measured)
            sure = False
        else:
            sure = sure and all(font.has_glyph(ord(c)) for c in set(text) if c > " ")
        measure.append(font)
    while runs and not runs[-1].text.strip():
        runs.pop()
    if not runs:
        return None
    runs[-1].text = runs[-1].text.rstrip()
    wide = sum(font.text_length(r.text, r.size) for r, font in zip(runs, measure)) if sure else 0.0
    text = "".join(r.text for r in runs)
    word = text.split()[0]
    first = (x1 - x0) * len(word) / max(1, len(text))
    fit = (x1 - x0) / wide if sure and wide > 1 else 1.0
    return Line(x0, x1, base, size, runs, fit if 0.4 < fit < 2.5 else 1.0, first)


def _edges(page: fitz.Page, area: fitz.Rect) -> tuple[list, list, list]:
    """The lines and filled boxes drawn in an area: (across: (y, x0, x1, width, colour), down: (x, y0, y1, …), fills)."""
    across, down, fills = [], [], []

    def line(p, q, w, c):
        if c is None:
            return
        if abs(p.y - q.y) < 0.7 and abs(p.x - q.x) > 2:
            across.append(((p.y + q.y) / 2, min(p.x, q.x), max(p.x, q.x), w, c))
        elif abs(p.x - q.x) < 0.7 and abs(p.y - q.y) > 2:
            down.append(((p.x + q.x) / 2, min(p.y, q.y), max(p.y, q.y), w, c))
    grown = area + (-3, -3, 3, 3)
    for d in page.get_drawings():
        if not grown.intersects(fitz.Rect(d["rect"]) + (-0.1, -0.1, 0.1, 0.1)):
            continue
        w, c, f = d.get("width") or 0.5, d.get("color"), d.get("fill")
        for it in d["items"]:
            if it[0] == "l":
                line(it[1], it[2], w, c)
            elif it[0] in ("re", "qu"):
                r = fitz.Rect(it[1]) if it[0] == "re" else it[1].rect
                if f is not None and min(r.width, r.height) < 2.5:              # (a line drawn as a thin box)
                    line(fitz.Point(r.x0, (r.y0 + r.y1) / 2), fitz.Point(r.x1, (r.y0 + r.y1) / 2), max(0.25, r.height), f) \
                        if r.width > r.height else \
                        line(fitz.Point((r.x0 + r.x1) / 2, r.y0), fitz.Point((r.x0 + r.x1) / 2, r.y1), max(0.25, r.width), f)
                    continue
                if f is not None and (d.get("fill_opacity") or 1) > 0.95 and grown.contains(r):
                    fills.append((r, f))
                for p, q in ((r.tl, r.tr), (r.bl, r.br), (r.tl, r.bl), (r.tr, r.br)):
                    line(p, q, w, c)
    return across, down, fills


def _rgb(c) -> str:
    if isinstance(c, (int, float)):
        c = (c, c, c)
    return "".join(f"{round(max(0.0, min(1.0, v)) * 255):02x}" for v in (c if len(c) == 3 else (0, 0, 0)))


def _near(values, tol: float) -> list:
    out: list = []
    for v in sorted(values):
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(g) / len(g) for g in out]


def find_tables(page: fitz.Page) -> list[Table]:
    """The ruled tables of a page whose cells fit one grid. Anything else stays as lines in the picture, its words in boxes."""
    if not page.get_drawings():
        return []
    try:
        got = list(page.find_tables().tables)
    except Exception:  # noqa: BLE001 – a page the table finder can't read has none
        return []
    out = []
    words = [fitz.Rect(w[:4]) for w in page.get_text("words")]
    for t in got:
        cells = [fitz.Rect(c) for c in dict.fromkeys(tuple(c) for c in t.cells if c)]
        xs, ys = _near([v for c in cells for v in (c.x0, c.x1)], 2.5), _near([v for c in cells for v in (c.y0, c.y1)], 2.5)
        if len(xs) < 3 or len(ys) < 3 or len(xs) > 40:
            continue
        rect = fitz.Rect(xs[0], ys[0], xs[-1], ys[-1])
        filled = sum(any(c.contains((w.tl + w.br) / 2) for w in words) for c in cells)
        if filled < max(3, 0.3 * len(cells)) or any(abs(rect & o.rect) > 1 for o in out):
            continue
        table = _grid(page, rect, xs, ys, cells)
        if table is not None:
            out.append(table)
    return out


def _grid(page, rect, xs, ys, cells) -> Table | None:
    def at(v, edges):
        return min(range(len(edges)), key=lambda i: abs(edges[i] - v))
    n, m = len(ys) - 1, len(xs) - 1
    grid: list = [[None] * m for _ in range(n)]
    across, down, fills = _edges(page, rect)
    rows: list = [[] for _ in range(n)]
    for c in cells:
        a, b, r0, r1 = at(c.x0, xs), at(c.x1, xs), at(c.y0, ys), at(c.y1, ys)
        if b <= a or r1 <= r0:
            return None
        r = fitz.Rect(xs[a], ys[r0], xs[b], ys[r1])
        sides = {}
        for side, pos, lo, hi, edges in (("top", r.y0, r.x0, r.x1, across), ("bottom", r.y1, r.x0, r.x1, across),
                                         ("left", r.x0, r.y0, r.y1, down), ("right", r.x1, r.y0, r.y1, down)):
            on = [e for e in edges if abs(e[0] - pos) < 2 and min(e[2], hi) - max(e[1], lo) > 0.6 * (hi - lo)]
            pieces = [e for e in edges if abs(e[0] - pos) < 2 and min(e[2], hi) - max(e[1], lo) > 0]
            if not on and sum(min(e[2], hi) - max(e[1], lo) for e in pieces) > 0.6 * (hi - lo):
                on = pieces
            if on:
                sides[side] = (max(e[3] for e in on), _rgb(on[-1][4]))
        mid = fitz.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
        fill = next((_rgb(f) for q, f in reversed(fills) if q.contains(mid) and abs(q & r) > 0.8 * abs(r)), "")
        cell = Cell(r, b - a, r1 - r0, [], sides, fill)
        for i in range(r0, r1):
            for j in range(a, b):
                if grid[i][j] is not None:
                    return None
                grid[i][j] = cell
            rows[i].append((a, cell if i == r0 else Cell(fitz.Rect(xs[a], ys[i], xs[b], ys[i + 1]), b - a, 0, [], sides, fill)))
    if any(c is None for row in grid for c in row):                     # (holes: not a plain grid)
        return None
    return Table(rect, xs, ys, [[c for _a, c in sorted(row, key=lambda t: t[0])] for row in rows])


def typed_sheet(doc: fitz.Document, pno: int) -> Sheet:
    fonts = _Fonts()
    work = fitz.open()
    try:
        work.insert_pdf(doc, from_page=pno, to_page=pno)
        page = work[0]
        if page.rotation:
            page.remove_rotation()
            page = work[0]
        links = [(fitz.Rect(ln["from"]), ln["uri"]) for ln in page.get_links() if ln.get("uri")]
        tables = find_tables(page)
        all_, strips = _typed_blocks(work, 0, fonts, (), links)
        blocks, taken = [], set()
        for t in tables:                                               # each cell gets the lines that stand in it
            for row in t.rows:
                for c in row:
                    if not c.rows:
                        continue
                    for i, b in enumerate(all_):
                        mine = [ln for ln in b.lines if c.rect.contains(fitz.Point((ln.x0 + ln.x1) / 2, ln.base - 0.3 * ln.size))]
                        if mine:
                            taken |= {id(ln) for ln in mine}
                            c.blocks.append(Block(mine, b.align))
        for b in all_:
            rest = [ln for ln in b.lines if id(ln) not in taken]
            if rest:
                blocks.append(Block(rest, b.align))
        for r in strips:
            page.add_redact_annot(r, fill=False)
        if strips:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
        for t in tables:
            page.add_redact_annot(t.rect + (-2, -2, 2, 2), fill=False)
        if tables:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)
        w, h = page.rect.width, page.rect.height
        dpi = min(200.0, 72 * (24_000_000 / (w * h)) ** 0.5)
        pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), alpha=False, colorspace=fitz.csRGB)
        sheet = Sheet(w, h, _packed(pix), blocks, tables)
    finally:
        work.close()
    return _scaled(sheet, min(1.0, MOST / max(w, h)))


def _packed(pix: fitz.Pixmap) -> bytes | None:
    """The background as a file (None: bare white paper): PNG for lines and flat colours, JPEG for photos."""
    import cv2
    import numpy as np
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    if int(a.min()) >= 250:
        return None
    return _pack(a, cv2, np)


def _pack(rgb, cv2, np) -> bytes:
    bgr = rgb[:, :, ::-1]
    some = rgb[::7, ::7].reshape(-1, 3)
    if len(np.unique(some, axis=0)) < 300:
        return cv2.imencode(".png", bgr)[1].tobytes()
    return cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()


def _scaled(s: Sheet, k: float) -> Sheet:
    if abs(k - 1) < 1e-6:
        return s

    def block(b):
        for ln in b.lines:
            ln.x0, ln.x1, ln.base, ln.size, ln.first = (v * k for v in (ln.x0, ln.x1, ln.base, ln.size, ln.first))
            for r in ln.runs:
                r.size, r.up = r.size * k, r.up * k
    s.w, s.h = s.w * k, s.h * k
    for b in s.blocks:
        block(b)
    for t in s.tables:
        t.rect, t.xs, t.ys = t.rect * k, [v * k for v in t.xs], [v * k for v in t.ys]
        for c in (c for row in t.rows for c in row):
            c.rect = c.rect * k
            c.sides = {n: (w * k, col) for n, (w, col) in c.sides.items()}
            for b in c.blocks:
                block(b)
    return s


# ------------------------------------------------------------------ a scanned page
def scan_sheet(doc: fitz.Document, pno: int, langs: list[str], progress=None) -> Sheet | None:
    """The page read by the PDF editor's reader (None: nothing could be read – the old way is tried then)."""
    import os
    import shutil
    import tempfile

    import numpy as np

    from . import scan_edit as se
    folder = tempfile.mkdtemp(prefix="udp-word-page-")                 # (the reader keeps its working files beside the PDF)
    try:
        path = os.path.join(folder, "page.pdf")
        with fitz.open() as one:
            one.insert_pdf(doc, from_page=pno, to_page=pno)
            one.save(path)
        res = se.recognise(path, 0, languages=["auto"], hint=langs, progress=progress)
        if res.get("need"):                                           # (a language that isn't here: the chosen ones)
            res = se.recognise(path, 0, languages=langs, progress=progress)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if not res["lines"]:
        return None
    page = doc[pno]
    w, h = page.rect.width, page.rect.height
    z = min(se.picture_zoom(page, page.rect), 300 / 72, (24_000_000 / (w * h)) ** 0.5)
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csRGB)
    rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).copy()
    lines = [_once(ln, rgb, z, res["languages"]) for ln in res["lines"]]
    rows = _rows([ln for ln in lines if ln["words"]], rgb, z)
    fonts = _Fonts()
    blocks = []
    for g in _groups(rows):
        looks = _looks(g, fonts)
        lines = [_scan_line(r, looks, fonts) for r in g]
        mid = [(r["x0"] + r["x1"]) / 2 for r in g]
        centred = all(abs(m - w / 2) < 0.012 * w for m in mid) and (len(g) == 1 or max(r["x0"] for r in g) -
                                                                     min(r["x0"] for r in g) > 4) and g[0]["x0"] > 0.05 * w
        blocks.append(Block(lines, "center" if centred else "left"))
    import cv2
    sheet = Sheet(w, h, _pack(_bare(rgb, rows, z), cv2, np), blocks)
    # a photo without a real size (72–96 dpi) is a poster of 18 × 24 inches: on a sheet as high as A4 instead
    return _scaled(sheet, 842 / max(w, h) if max(w, h) > 1200 else 1.0)


def _lap(ws: list) -> bool:
    """Two words stand on the same spot. (Neighbours' boxes reach into each other by up to half: "মাথায় আমি".)"""
    ws = sorted(ws, key=lambda w: w["x"][0])
    return any(min(a["x"][1], b["x"][1]) - b["x"][0] > 0.75 * min(a["x"][1] - a["x"][0], b["x"][1] - b["x"][0])
               for i, a in enumerate(ws) for b in ws[i + 1:])


def _once(ln: dict, rgb, z: float, langs) -> dict:
    """A line whose words were read twice, in two ways ("Name 1" and "Namet ]" in a ruled table), read once more by itself;
    what still stands on the same spot is there once."""
    if not _lap(ln["words"]):
        return ln
    from . import scan_edit as se
    from .ocr import ensure_languages
    ws = ln["words"]
    keep: list = []
    for w in sorted(ws, key=lambda w: (-any(c.isalnum() for c in w["t"]), -int(_known(w["t"])), -len(w["t"]))):
        if not _lap([*keep, w]):
            keep.append(w)
    keep.sort(key=lambda w: w["x"][0])
    try:
        x0, y0, x1, y1 = (v * z for v in ln["rect"])
        got = se._read_alone(se._gray(rgb).astype("uint8"), (x0, y0, x1, y1), langs, ensure_languages(langs))
        fresh = [{**ws[0], "t": w[4], "x": [w[0] / z, w[2] / z], "b": int(statistics.median(q["b"] for q in ws))}
                 for w in got if w[4].strip()]
        # (read by itself a good line can turn into junk: only a reading that says about the same is taken)
        same = difflib.SequenceMatcher(None, *(" ".join(w["t"] for w in q) for q in (fresh, keep))).ratio()
        if fresh and same >= 0.6 and not _lap(fresh) and \
                fresh[-1]["x"][1] - fresh[0]["x"][0] > 0.7 * (ln["rect"][2] - ln["rect"][0]):
            return {**ln, "words": fresh}
    except Exception:  # noqa: BLE001 – then the first reading, without its doubles
        pass
    return {**ln, "words": keep}


def _rows(lines: list[dict], rgb, z: float) -> list[dict]:
    """The recognised pieces of one line joined, with the "|" the reader passes over between them."""
    import cv2
    import numpy as np
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    rows: list[dict] = []
    for ln in sorted(lines, key=lambda q: (q["base"], q["rect"][0])):
        if not ln["words"]:
            continue
        x0, y0, x1, y1 = ln["rect"]
        for r in rows:
            gap = max(x0 - r["x1"], r["x0"] - x1)
            if abs(r["base"] - ln["base"]) < 0.35 * ln["size"] and -2 < gap < 2.2 * ln["size"] and \
                    0.7 < r["size"] / ln["size"] < 1.43:
                r["parts"].append(ln)
                r["x0"], r["x1"] = min(r["x0"], x0), max(r["x1"], x1)
                r["top"], r["bottom"] = min(r["top"], y0), max(r["bottom"], y1)
                break
        else:
            rows.append({"base": ln["base"], "x0": x0, "x1": x1, "top": y0, "bottom": y1, "size": ln["size"], "parts": [ln]})
    for r in rows:
        ws = [dict(w, look=ln.get("look") or {}, ink=ln["ink"], font=ln["font"], lsize=ln["size"])
              for ln in r["parts"] for w in ln["words"]]
        ws.sort(key=lambda w: w["x"][0])
        size, out = r["size"], []
        dark = (float(r["parts"][0]["inkv"]) + float(r["parts"][0]["paperv"])) / 2
        under = r["parts"][0]["inkv"] < r["parts"][0]["paperv"]
        for a, b in zip(ws, [*ws[1:], None]):
            out.append(a)
            if b is None:
                break
            c0, c1 = round((a["x"][1] + 0.02 * size) * z), round((b["x"][0] - 0.02 * size) * z)
            if c1 - c0 < 0.35 * size * z:
                continue
            piece = gray[max(0, round((r["base"] - 0.62 * size) * z)):max(1, round((r["base"] + 0.12 * size) * z)), c0:c1]
            if not piece.size:
                continue
            on = piece < dark if under else piece > dark
            tall = np.flatnonzero(on.mean(axis=0) > 0.85)
            if not len(tall) or len(tall) > 0.18 * size * z:
                continue
            rest = on.any(axis=0)
            rest[max(0, tall[0] - 3):tall[-1] + 4] = False
            if not rest.any():                                          # a bar standing alone
                out.append({"t": "|", "x": [(c0 + tall[0]) / z, (c0 + tall[-1] + 1) / z], "b": 0, "look": a["look"],
                            "ink": a["ink"], "font": a["font"], "lsize": a["lsize"]})
        r["words"] = out
    return sorted(rows, key=lambda r: (round(r["base"] / 4), r["x0"]))


def _groups(rows: list[dict]) -> list[list[dict]]:
    """Rows that stand under each other as one text: the same left edge (or the same middle), size and spacing."""
    steps = sorted((b["base"] - a["base"]) / b["size"] for a, b in zip(rows, rows[1:])
                   if abs(a["x0"] - b["x0"]) < 0.5 * b["size"] and 0.8 < a["size"] / b["size"] < 1.25 and
                   0.9 < (b["base"] - a["base"]) / b["size"] < 2.4)
    far = max(1.4, 1.2 * steps[len(steps) // 3]) if len(steps) > 2 else 1.9     # (the page's own spacing of lines)
    out: list[list[dict]] = []
    for r in rows:
        for g in reversed(out[-6:]):
            q, step = g[-1], r["base"] - g[-1]["base"]
            if not 0.7 * r["size"] < step < far * max(statistics.median(x["size"] for x in g), r["size"] * 0.8) or \
                    not 0.75 < r["size"] / q["size"] < 1.33 or abs(g[0]["x0"] - r["x0"]) > 0.5 * r["size"]:
                continue
            if len(g) > 1 and step > 1.25 * (g[-1]["base"] - g[-2]["base"]):
                continue
            g.append(r)
            break
        else:
            out.append([r])
    return out


def _looks(g: list[dict], fonts: _Fonts) -> dict:
    """One font, size and stretch for each script of a text: {script: (Word's name, size, stretch, file, base-14, shaped)}."""
    from . import pdf_edit as pe
    from . import scan_look as sl
    out = {}
    for s in "lbd":
        ws = [w for r in g for w in r["words"] if sl.script(w["t"]) == s]
        if not ws:
            continue

        def mid(i, usual, ws=ws, s=s):
            return statistics.median([float((w["look"].get(s) or [None] * 4)[i] or usual(w)) for w in ws for _ in w["t"]])
        if s == "l":
            name = statistics.mode([(w["look"].get("l") or [w["font"]])[0] for w in ws])
            ch = pe.match_font(name, family=name)
            out[s] = (WORD.get(ch.name, ch.name), mid(1, lambda w: w["lsize"]), mid(2, lambda w: 1.0), ch.path,
                      {"Times": "tiro", "Courier": "cour"}.get(ch.name, "helv"), False)
            continue
        size, sx = mid(0, lambda w: w["lsize"]), mid(1, lambda w: 1.0)
        name, path = fonts.indic(s)
        own = sl.file_of(s)
        if path and own and path != own:                               # (measured in the app's font, written in Windows' own)
            texts = tuple(w["t"] for w in ws)
            a, b = fonts.ink(texts, own, "", True), fonts.ink(texts, path, "", True)
            pairs = [(a[t], b[t]) for t in dict.fromkeys(texts) if a.get(t) and b.get(t)]
            if pairs:
                k = statistics.median((p[1] + p[3]) / max(0.05, q[1] + q[3]) for p, q in pairs)
                wide = statistics.median((p[2] - p[0]) / max(0.05, q[2] - q[0]) for p, q in pairs)
                size, sx = size * k, sx * wide / k
        out[s] = (name, size, min(2.0, max(0.5, sx)), path or own, "", True)
    return out


def _scan_line(r: dict, looks: dict, fonts: _Fonts) -> Line:
    from . import scan_look as sl
    runs, fontof, wide, sure = [], [], 0.0, True
    ws = r["words"]
    for i, w in enumerate(ws):
        s = sl.script(w["t"])
        name, size, sx, path, base14, shaped = looks.get(s) or next(iter(looks.values()))
        # (a lone short line is never sure enough to be called bold: "To" was)
        bold = bool(w["b"]) and len(ws) > 3
        space = " " if i < len(ws) - 1 else ""
        color = w["ink"].lstrip("#")
        if runs and (runs[-1].font, runs[-1].size, runs[-1].bold, runs[-1].color) == (name, size, bold, color):
            runs[-1].text += w["t"] + space
        else:
            runs.append(Run(w["t"] + space, name, size, sx, bold, False, color))
            fontof.append((name, path, base14, shaped, bold))
    for run, of in zip(runs, fontof):
        got = fonts.wide(run.text, *of)
        if got is None:
            sure = False
        else:
            wide += got * run.size * run.sx
    fit = (r["x1"] - r["x0"]) / wide if sure and wide > 1 else 1.0
    return Line(r["x0"], r["x1"], r["base"], r["size"], runs, min(1.3, max(0.75, fit)), ws[0]["x"][1] - ws[0]["x"][0])


def _bare(rgb, rows: list[dict], z: float):
    """The page's picture without the texts that were read: only their letters go, the paper goes on under them."""
    import cv2
    import numpy as np

    from . import scan_fill as sf
    out = rgb.copy()
    H, W = rgb.shape[:2]
    for r in rows:
        s = r["size"] * z
        y0, y1 = max(0, int(r["top"] * z - 0.45 * s)), min(H, int(r["bottom"] * z + 0.45 * s))
        x0, x1 = max(0, int(r["x0"] * z - 0.8 * s)), min(W, int(r["x1"] * z + 0.8 * s))
        part = out[y0:y1, x0:x1]
        if min(part.shape[:2]) < 4:
            continue
        paper = sf.paper_of(part)
        n, lab, stat, mid = cv2.connectedComponentsWithStats(sf.ink_mask(part, paper=paper).astype(np.uint8), connectivity=8)
        top, low = r["top"] * z - y0 - 3 - 0.1 * s, r["bottom"] * z - y0 + 3 + 0.1 * s
        # (a comma or a bullet the reader passed over stands beside its line and stays in the picture)
        left, right = r["x0"] * z - x0 - 0.06 * s, r["x1"] * z - x0 + 0.06 * s
        x, y, w, h = stat[:, 0], stat[:, 1], stat[:, 2], stat[:, 3]
        cx, cy = x + w / 2, y + h / 2
        gone = (cy > top) & (cy < low) & (cx > left) & (cx < right) & (h < 1.7 * s) & ~((w > 6 * s) & (h < 0.2 * s))
        gone[0] = False
        out[y0:y1, x0:x1] = sf.paint_paper(part, gone[lab], paper)
    return out


# ------------------------------------------------------------------ reading order: bands and columns
def _bands(rects: list) -> list | None:
    """The page from top to bottom: [[column, column, …], …], a column = indices of `rects` from its top. None: the texts lap
    over each other sideways, so there is no order to flow in."""
    left = sorted(range(len(rects)), key=lambda i: (rects[i].y0, rects[i].x0))
    out: list = []
    while left:
        group, low = [left.pop(0)], 0.0
        low = rects[group[0]].y1
        while left and rects[left[0]].y0 < low - min(2.0, 0.2 * rects[left[0]].height):
            i = left.pop(0)
            group.append(i)
            low = max(low, rects[i].y1)
        cols: list = []                                                 # [x0, x1, [indices]]
        for i in sorted(group, key=lambda i: rects[i].x0):
            r = rects[i]
            if cols and r.x0 < cols[-1][1] - 1:
                cols[-1][1] = max(cols[-1][1], r.x1)
                cols[-1][2].append(i)
            else:
                cols.append([r.x0, r.x1, [i]])
        for c in cols:
            c[2].sort(key=lambda i: rects[i].y0)
            if any(rects[a].y1 - rects[b].y0 > 0.35 * min(rects[a].height, rects[b].height)
                   for a, b in zip(c[2], c[2][1:])):
                return None
        if len(cols) > 4:
            return None
        # the same columns going on after a small gap stay one band
        if out and len(cols) > 1 and len(out[-1]) == len(cols) and \
                all(abs(rects[a[0]].x0 - c[0]) < 6 for a, c in zip(out[-1], cols)):
            for a, c in zip(out[-1], cols):
                a.extend(c[2])
        else:
            out.append([c[2] for c in cols])
    return out


# ------------------------------------------------------------------ Word's XML
def _run(r: Run, k: float = 1.0) -> str:
    size = max(2, round(r.size * 2))
    wide = max(1, min(600, round(r.sx * k * 100)))
    f = quoteattr(r.font)
    toggles = "".join(f'<w:{t} w:val="{int(v)}"/>' for t, v in (("b", r.bold), ("bCs", r.bold), ("i", r.italic), ("iCs", r.italic)))
    line = '<w:u w:val="single"/>' if r.link else ""
    text = "".join(c for c in r.text if c >= " ")
    return (f'<w:r><w:rPr><w:rFonts w:ascii={f} w:hAnsi={f} w:eastAsia={f} w:cs={f}/>{toggles}<w:color w:val="{r.color}"/>'
            f'<w:w w:val="{wide}"/><w:position w:val="{round(r.up * 2)}"/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/>{line}'
            f'<w:lang w:val="en-US" w:bidi="{"hi-IN" if re.search("[ऀ-ॿ]", text) else "bn-IN"}"/></w:rPr>'
            f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r>')


def _p(runs: str, pitch: float, before: float = 0.0, left: float = 0.0, right: float = 0.0, first: float = 0.0,
       align: str = "left", sect: str = "") -> str:
    jc = {"justify": "both"}.get(align, align)
    hang = f'w:hanging="{round(-first * 20)}"' if first < -0.5 else f'w:firstLine="{round(max(0.0, first) * 20)}"'
    return (f'<w:p><w:pPr><w:widowControl w:val="0"/><w:spacing w:before="{round(max(0.0, before) * 20)}" w:after="0" '
            f'w:line="{max(20, round(pitch * 20))}" w:lineRule="exact"/><w:ind w:left="{round(left * 20)}" '
            f'w:right="{round(right * 20)}" {hang}/><w:jc w:val="{jc}"/>{sect}</w:pPr>{runs}</w:p>')


DOT = '<w:r><w:rPr><w:sz w:val="2"/><w:szCs w:val="2"/></w:rPr></w:r>'
BR = "<w:r><w:br/></w:r>"


def _tiny(inside: str = "", sect: str = "") -> str:
    """A paragraph one point high: it carries what floats, or ends a part of the page."""
    return _p(inside + DOT, 1.0, sect=sect)


def _pitch(lines: list) -> float:
    steps = [b.base - a.base for a, b in zip(lines, lines[1:])]
    return statistics.median(steps) if steps else 1.25 * lines[0].size


def _even(lines: list) -> list[list]:
    """A block cut where the spacing of its lines changes (one height of line holds for one text box)."""
    out = [[lines[0]]]
    for ln in lines[1:]:
        g = out[-1]
        step = ln.base - g[-1].base
        if step < 0.5 * ln.size or (len(g) > 1 and abs(step - (g[-1].base - g[-2].base)) > max(1.0, 0.08 * step)):
            out.append([ln])
        else:
            g.append(ln)
    return out


def _speaks_on(prev: Line, ln: Line, right: float) -> bool:
    """The next line is the same paragraph: its first word wouldn't have fitted after this one."""
    start = "".join(r.text for r in ln.runs)
    if re.match(r"^\s*([•\-–·*▪●◦►✓]|\(?[\d০-৯०-९]{1,3}[.)]|\(?[a-zA-Z][.)])\s", start):
        return False
    return right - prev.x1 < ln.first * 1.1 + 0.25 * ln.size


class Writer:
    """Sheets written one after the other into a Word file, each its own section with its own page size."""

    def __init__(self):
        from docx import Document
        self.doc = Document()
        self.body: list = []             # (xml) of everything so far
        self.last = ""                   # the last page's page setup
        self.pages = 0
        self._n = 0

    # ---- pieces
    def _anchor(self, x, y, w, h, behind: bool, inner: str, name: str) -> str:
        self._n += 1
        return ('<w:drawing><wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
                f'relativeHeight="{self._n + 1}" behindDoc="{int(behind)}" locked="0" layoutInCell="1" allowOverlap="1">'
                '<wp:simplePos x="0" y="0"/><wp:positionH relativeFrom="page"><wp:posOffset>'
                f'{round(x * EMU)}</wp:posOffset></wp:positionH><wp:positionV relativeFrom="page"><wp:posOffset>{round(y * EMU)}'
                f'</wp:posOffset></wp:positionV><wp:extent cx="{max(1, round(w * EMU))}" cy="{max(1, round(h * EMU))}"/>'
                '<wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
                f'<wp:docPr id="{self._n}" name="{name} {self._n}"/><wp:cNvGraphicFramePr/>{inner}</wp:anchor></w:drawing>')

    def _picture(self, data: bytes, w: float, h: float) -> str:
        rid, _image = self.doc.part.get_or_add_image(io.BytesIO(data))
        size = f'<a:off x="0" y="0"/><a:ext cx="{round(w * EMU)}" cy="{round(h * EMU)}"/>'
        return "<w:r>" + self._anchor(0, 0, w, h, True, (
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr>'
            '<pic:cNvPr id="0" name="Background"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
            f'<a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm>{size}</a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>'),
            "Background") + "</w:r>"

    def _box(self, x, y, w, h, inside: str) -> str:
        shape = self._anchor(x, y, w, h, False, (
            '<a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><wps:wsp>'
            f'<wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{max(1, round(w * EMU))}" '
            f'cy="{max(1, round(h * EMU))}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/><a:ln><a:noFill/>'
            f'</a:ln></wps:spPr><wps:txbx><w:txbxContent>{inside}</w:txbxContent></wps:txbx><wps:bodyPr wrap="none" lIns="0" '
            'tIns="0" rIns="0" bIns="0" anchor="t"><a:noAutofit/></wps:bodyPr></wps:wsp></a:graphicData></a:graphic>'), "Text")
        return f'<w:r><mc:AlternateContent><mc:Choice Requires="wps">{shape}</mc:Choice></mc:AlternateContent></w:r>'

    def _runs(self, runs: list, k: float = 1.0) -> str:
        out = ""
        for r in runs:
            if r.link:
                from docx.opc.constants import RELATIONSHIP_TYPE as RT
                rid = self.doc.part.relate_to(r.link, RT.HYPERLINK, is_external=True)
                out += f'<w:hyperlink r:id="{rid}">{_run(r, k)}</w:hyperlink>'
            else:
                out += _run(r, k)
        return out

    @staticmethod
    def _fit(ln: Line) -> float:
        return 1.0 if abs(ln.fit - 1) < 0.012 else ln.fit

    def _fixed(self, b: Block, s: Sheet) -> str:
        """A block in a text box (more than one where its lines are unevenly spaced), every line where it was. The box is a
        little wider than its text, as far as nothing else stands beside it: another PC's font may run a little longer."""
        out, own = "", b.rect
        free = min([s.w - 2, *(r.x0 - 1 for r in (*(o.rect for o in s.blocks), *(t.rect for t in s.tables))
                               if r.x0 >= own.x1 - 0.5 and r.y0 < own.y1 and r.y1 > own.y0)]) - own.x1
        taken = [r.x1 + 1 for r in (*(o.rect for o in s.blocks), *(t.rect for t in s.tables))
                 if r.x1 <= own.x0 + 0.5 and r.y0 < own.y1 and r.y1 > own.y0]
        more = max(0.5, min(free, 0.07 * own.width + 5))
        for g in _even(b.lines):
            pitch = _pitch(g)
            x0, x1 = min(ln.x0 for ln in g), max(ln.x1 for ln in g)
            centre = b.align == "center"
            wide = min(more, x0 - max([2.0, *taken])) if centre else more
            wide = max(0.0, wide)
            if centre or max(ln.x0 for ln in g) - x0 < max(1.0, 0.1 * g[0].size):
                inside = _p(BR.join(self._runs(ln.runs, self._fit(ln)) for ln in g), pitch, align="center" if centre else "left")
            else:                                                       # (a first-line indent, lines set to the right)
                inside = "".join(_p(self._runs(ln.runs, self._fit(ln)), pitch, left=ln.x0 - x0) for ln in g)
            out += self._box(x0 - (wide if centre else 0), g[0].base - BASE * pitch, x1 - x0 + wide * (2 if centre else 1),
                             pitch * len(g), inside)
        return out

    def _table(self, t: Table, left: float | None = None) -> str:
        """A real table: at its place on the page, or (`left`) in the text, this far from the margin."""
        def tw(v):
            return round(v * 20)
        at = (f'<w:tblpPr w:leftFromText="0" w:rightFromText="0" w:vertAnchor="page" w:horzAnchor="page" w:tblpX="{tw(t.rect.x0)}" '
              f'w:tblpY="{tw(t.rect.y0)}"/>') if left is None else ""
        ind = "" if left is None else f'<w:tblInd w:w="{tw(left)}" w:type="dxa"/>'
        x = (f'<w:tbl><w:tblPr>{at}<w:tblW w:w="{tw(t.rect.width)}" w:type="dxa"/>{ind}<w:tblLayout w:type="fixed"/><w:tblCellMar>'
             '<w:left w:w="0" w:type="dxa"/><w:right w:w="0" w:type="dxa"/></w:tblCellMar></w:tblPr><w:tblGrid>' +
             "".join(f'<w:gridCol w:w="{tw(b - a)}"/>' for a, b in zip(t.xs, t.xs[1:])) + "</w:tblGrid>")
        for i, row in enumerate(t.rows):
            rule = "exact" if left is None else "atLeast"
            x += f'<w:tr><w:trPr><w:trHeight w:val="{tw(t.ys[i + 1] - t.ys[i])}" w:hRule="{rule}"/></w:trPr>'
            for c in row:
                span = f'<w:gridSpan w:val="{c.cols}"/>' if c.cols > 1 else ""
                merge = '<w:vMerge w:val="restart"/>' if c.rows > 1 else "<w:vMerge/>" if c.rows == 0 else ""
                sides = "".join(f'<w:{s} w:val="single" w:sz="{max(2, min(96, round(c.sides[s][0] * 8)))}" w:space="0" '
                                f'w:color="{c.sides[s][1]}"/>' if s in c.sides else f'<w:{s} w:val="nil"/>'
                                for s in ("top", "left", "bottom", "right"))
                shade = f'<w:shd w:val="clear" w:color="auto" w:fill="{c.fill}"/>' if c.fill else ""
                x += (f'<w:tc><w:tcPr><w:tcW w:w="{tw(c.rect.width)}" w:type="dxa"/>{span}{merge}<w:tcBorders>{sides}</w:tcBorders>'
                      f'{shade}</w:tcPr>{self._cell(c)}</w:tc>')
            x += "</w:tr>"
        return x + "</w:tbl>"

    def _cell(self, c: Cell) -> str:
        out, y = "", c.rect.y0
        for ln in sorted((ln for b in c.blocks for ln in b.lines), key=lambda ln: (round(ln.base), ln.x0)):
            align = next(b.align for b in c.blocks if ln in b.lines)
            pitch = 1.2 * ln.size
            top = ln.base - BASE * pitch
            if top < y - 0.01 and out:
                pitch = max(0.9 * ln.size, pitch - (y - top) / (1 - BASE + 0.8))
                top = max(y, ln.base - BASE * pitch)
            left, right = max(0.0, ln.x0 - c.rect.x0), max(0.0, c.rect.x1 - ln.x1)
            if align == "center" and abs(left - right) < 3:
                left = right = 0.0
            elif align == "right":
                left = 0.0
            else:
                align, right = "left", 0.0
            out += _p(self._runs(ln.runs, self._fit(ln)), pitch, top - y, left, right, align=align)
            y = max(y, top) + pitch
        return out or _tiny()

    # ---- pages
    def _setup(self, s: Sheet, left: float, top: float, right: float, low: float, cols=(), first: bool = True) -> str:
        def tw(v):
            return round(v * 20)
        c = '<w:cols w:num="1"/>'
        if len(cols) > 1:
            c = f'<w:cols w:num="{len(cols)}" w:equalWidth="0">' + "".join(
                f'<w:col w:w="{tw(w)}" w:space="{tw(gap)}"/>' for w, gap in cols) + "</w:cols>"
        turned = ' w:orient="landscape"' if s.w > s.h else ""
        return (f'<w:sectPr><w:type w:val="{"nextPage" if first else "continuous"}"/><w:pgSz w:w="{tw(s.w)}" w:h="{tw(s.h)}"{turned}/>'
                f'<w:pgMar w:top="{tw(top)}" w:right="{tw(right)}" w:bottom="{tw(low)}" w:left="{tw(left)}" w:header="0" w:footer="0" '
                f'w:gutter="0"/>{c}</w:sectPr>')

    def _close(self) -> None:
        """The page before ends here: its setup goes into a last paragraph of its own (one point high)."""
        if self.last:
            self.body.append(_tiny(sect=self.last))
            self.last = ""

    def exact(self, s: Sheet) -> None:
        self._close()
        floating = self._picture(s.picture, s.w, s.h) if s.picture else ""
        self.body.append(_tiny(floating + "".join(self._fixed(b, s) for b in s.blocks)))
        for t in s.tables:
            self.body += [self._table(t), _tiny()]
        edge = min(36.0, 0.05 * min(s.w, s.h))
        self.last = self._setup(s, edge, edge, edge, edge)
        self.pages += 1

    def flow(self, s: Sheet) -> bool:
        """False: the page has no order to flow in (nothing was written)."""
        # what stands in the lowest strip (a page number, a printed frame's line) stays there when the text grows
        foot = [b for b in s.blocks if len(b.lines) < 3 and b.rect.y0 > 0.92 * s.h]
        items = [b for b in s.blocks if b not in foot] + list(s.tables)
        if not items:
            return False
        rects = [i.rect for i in items]
        bands = _bands(rects)
        if bands is None or any(isinstance(items[i], Table) and len(cols) > 1 and rects[i].width > 0.8 * s.w
                                for cols in bands for col in cols for i in col):
            return False
        L, R = min(r.x0 for r in rects), max(r.x1 for r in rects)
        T = min(self._top(i) for i in items)
        if T < 0 or L < 0:
            return False
        xml: list = []
        lead = (self._picture(s.picture, s.w, s.h) if s.picture else "") + "".join(self._fixed(b, s) for b in foot)
        y, late = T, 0.0
        if lead:
            xml.append(_tiny(lead))
            y += 1
        # neighbouring bands of one column are one part of the page
        parts: list = []
        for cols in bands:
            if parts and len(cols) == 1 and len(parts[-1]) == 1:
                parts[-1][0].extend(cols[0])
            else:
                parts.append([list(c) for c in cols])
        for n, cols in enumerate(parts):
            edges = [(min(rects[i].x0 for i in c), max(rects[i].x1 for i in c)) for c in cols]
            starts = [L] + [e[0] for e in edges[1:]] if len(cols) > 1 else [L]
            ends = [starts[k + 1] - max(2.0, min(12.0, 0.5 * (starts[k + 1] - edges[k][1]))) for k in range(len(cols) - 1)] + [R]
            low = y
            for k, col in enumerate(cols):
                if k:
                    xml.append(_p('<w:r><w:br w:type="column"/></w:r>', 1.0))
                at = y + (1 if k else 0)
                gap = min(self._top(items[i]) for i in col) - at
                if gap > 0.5:                                           # (space before is dropped at the top of a part)
                    xml.append(_p(DOT, gap))
                    at += gap
                limit = starts[k + 1] - 4 if k + 1 < len(cols) else s.w - 6
                for i in col:
                    at, over = self._flowing(items[i], at, starts[k], ends[k], limit, xml)
                    late = max(late, over)
                low = max(low, at)
            if late > 8:                                                # (it would push the page's end over the edge)
                return False
            widths = [(e - a, (starts[k + 1] - e) if k + 1 < len(cols) else 0) for k, (a, e) in enumerate(zip(starts, ends))]
            setup = self._setup(s, L, T, s.w - R, min(20.0, 0.5 * (s.h - low)) if low < s.h else 0, widths, n == 0)
            if n + 1 < len(parts):
                xml.append(_tiny(sect=setup))
                y = low + 1
            else:
                if xml[-1].endswith("</w:tbl>"):
                    xml.append(_tiny())
                last = setup
        self._close()
        self.body += xml
        self.last = last
        self.pages += 1
        return True

    @staticmethod
    def _top(i) -> float:
        return i.rect.y0 if isinstance(i, Table) else i.lines[0].base - BASE * _pitch(_even(i.lines)[0])

    def _flowing(self, item, y: float, left: float, right: float, limit: float, xml: list) -> tuple[float, float]:
        """One text or table in the flow from `y` down; returns where it ends and how far it came too late."""
        if isinstance(item, Table):
            gap, late = item.rect.y0 - y, max(0.0, y - item.rect.y0)
            if gap > 0.5:
                xml.append(_p(DOT, gap))
            xml += [self._table(item, item.rect.x0 - left), _tiny()]
            return max(y, item.rect.y0) + item.rect.height + 1, late
        late = 0.0
        x1, edge = max(ln.x1 for ln in item.lines), min(ln.x0 for ln in item.lines)
        for g in _even(item.lines):
            pitch = _pitch(g)
            paras = [[g[0]]]
            for a, b in zip(g, g[1:]):
                if item.align in ("left", "justify") and _speaks_on(a, b, x1):
                    paras[-1].append(b)
                else:
                    paras.append([b])
            for ps in paras:
                want = ps[0].base - BASE * pitch
                late = max(late, y - want)
                x0 = edge if abs(ps[0].x0 - edge) < 0.1 * ps[0].size else ps[0].x0
                body = min((ln.x0 for ln in ps[1:]), default=x0)
                body = edge if abs(body - edge) < 0.1 * ps[0].size else body
                # full lines wrap at the column's edge; a short line may grow to the end of the page before it wraps
                end = right if len(ps) > 1 and right - x1 < 0.12 * (right - left) else x1 + 1 if len(ps) > 1 else limit
                k = min(1.0, statistics.median(self._fit(ln) for ln in ps)) if len(ps) > 1 else self._fit(ps[0])
                ind = [body - left, right - end]
                if item.align == "center" and len(ps) == 1:
                    mid, half = (ps[0].x0 + ps[0].x1) / 2, (ps[0].x1 - ps[0].x0) / 2 + 6
                    half = max(half, min(mid - left, right - mid))
                    ind = [mid - half - left, right - mid - half]
                elif item.align == "right" and len(ps) == 1:
                    ind = [0.0, right - ps[0].x1]
                xml.append(_p(self._runs(_joined(ps), k), pitch, want - y, ind[0], ind[1], x0 - body, item.align
                              if item.align != "right" or len(ps) == 1 else "left"))
                y = max(y, want) + pitch * len(ps)
        return y, late

    def save(self, out: str) -> str:
        from docx.oxml import parse_xml
        root = parse_xml(f"<w:body {NS}>" + "".join(self.body) + self.last + "</w:body>")
        body = self.doc.element.body
        for el in list(body):
            body.remove(el)
        for el in list(root):
            body.append(el)
        self.doc.save(out)
        return out


def _joined(lines: list) -> list:
    """The runs of the lines of one paragraph, a space where a line ended (a word cut by a hyphen is put together)."""
    out: list = []
    for ln in lines:
        runs = [Run(**vars(r)) for r in ln.runs]
        if out and runs:
            a, b = out[-1].text, runs[0].text
            m, n = re.search(r"([^\W\d_]{2,})-$", a), re.match(r"[^\W\d_]+", b)
            if m and n and n.group()[0].islower():
                if _known(m.group(1) + n.group()):
                    out[-1].text = a[:-1]
            elif not a.endswith(" "):
                out[-1].text += " "
        for r in runs:
            if out and [getattr(out[-1], f) for f in _SAME] == [getattr(r, f) for f in _SAME]:
                out[-1].text += r.text
            else:
                out.append(r)
    return out


_SAME = ("font", "size", "sx", "bold", "italic", "color", "link", "up")


def _known(word: str) -> bool:
    from .scan_edit import _spell
    s = _spell()
    return bool(s and s.known([word.lower()]))
