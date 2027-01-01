"""Edit text and pictures inside a PDF.

A PDF has no paragraphs or pages that re-flow like a Word file: text is placed piece by piece. So
editing works per text block (a paragraph or a line, as the PDF groups it): the old text is removed
for real and the new text is set in the same box, wrapping inside it, in the same size and colour and
the same font – or, when the PDF only embedded the letters it used, the closest installed font
(Arial for Helvetica, Times New Roman for Times, the same family name when it's installed, …).
Pictures can be moved, resized, swapped for another picture, deleted or added.
"""
from __future__ import annotations

import dataclasses
import html
import json
import logging
import os
import functools
import re
import sys
import tempfile
import threading
import zlib
from dataclasses import dataclass, field

import pymupdf as fitz

from . import paths

# Phase 128: what get_text("dict") / ("rawdict") reads when only the TEXT is wanted. PyMuPDF's default also hands over
# every picture of the page, packed again as a PNG – 0.7 s for one full-page picture, 2.5 s for three, on EVERY call
# (the owner's freezes.log of 21 Dec 2026: 2.6–3.2 s for each click in a PDF, always at this place).
TEXT_ONLY = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES


# ================================================================== fonts
def font_dirs() -> list[str]:
    own = str(paths.data_dir() / "fonts")           # Phase 68: free fonts the app downloaded (font_get.py)
    if sys.platform == "win32":
        return [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts"), own]
    if sys.platform == "darwin":
        return ["/System/Library/Fonts", "/Library/Fonts", os.path.expanduser("~/Library/Fonts"), own]
    return ["/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
            os.path.expanduser("~/.local/share/fonts"), own]


_STYLE_WORDS = r"(?:\s+(?:regular|bold|italic|oblique|book|medium|semibold|light|normal|plain))+\s*$"


def _norm(name: str) -> str:
    n = re.sub(r"^[A-Z]{6}\+", "", name or "")
    n = re.sub(_STYLE_WORDS, "", n, flags=re.I)          # "Liberation Serif Regular" -> "Liberation Serif"
    n = re.split(r"[-,]", n)[0]
    n = re.sub(r"(PSMT|PS|MT)$", "", n)
    return re.sub(r"[^a-z0-9]", "", n.lower())


ALIASES = {  # PDF standard fonts / common names -> families usually installed
    # (Phase 68: the free fonts with the same letter widths – Arimo, Tinos, Cousine, Carlito, Caladea – come right
    # after the original; the editor can download them, see font_get.py)
    "helvetica": ["arial", "arimo", "liberationsans", "dejavusans"], "arial": ["arial", "arimo", "liberationsans"],
    "helveticaneue": ["arial", "arimo", "liberationsans"],
    "times": ["timesnewroman", "tinos", "liberationserif", "dejavuserif"],
    "timesroman": ["timesnewroman", "tinos", "liberationserif"],
    "timesnewroman": ["timesnewroman", "tinos", "liberationserif"],
    "courier": ["couriernew", "cousine", "liberationmono", "dejavusansmono"],
    "couriernew": ["couriernew", "cousine", "liberationmono"],
    "calibri": ["calibri", "carlito", "arial", "liberationsans"], "cambria": ["cambria", "caladea", "timesnewroman"],
    "georgia": ["georgia", "gelasio", "timesnewroman"],
    "symbol": ["symbol"], "zapfdingbats": ["wingdings"],
}
SERIF, SANS, MONO = ["timesnewroman", "liberationserif", "dejavuserif"], \
    ["arial", "segoeui", "liberationsans", "dejavusans"], ["couriernew", "consolas", "liberationmono", "dejavusansmono"]
# Phase 140 (the owner's screen, 27 Dec: a PDF in Nimbus Sans was edited in Times New Roman): many files call a sans font
# "serif", or say nothing. What the font is called counts first; the PDF's own flag only for a name that says nothing.
_SANS_NAMES = ("sans", "nimbussan", "helvet", "heros", "arial", "arimo", "verdana", "tahoma", "trebuchet", "calibri", "carlito", "segoe",
               "roboto", "poppins", "montserrat", "univers", "frutiger", "futura", "gothic", "grotesk",
               "grotesque", "myriad", "swiss", "ubuntu", "raleway", "nunito", "aptos")
_SERIF_NAMES = ("times", "tinos", "termes", "romno9", "nimbusroman", "georgia", "gelasio", "garamond", "cambria", "caladea",
                "palatino", "pagella", "bookman", "bonum", "schoolbook", "schola", "minion", "baskerville", "caslon", "didot",
                "bodoni", "merriweather", "playfair", "serif")
_MONO_NAMES = ("mono", "nimbusmon", "courier", "cousine", "consolas", "cursor", "typewriter", "menlo", "inconsolata")


def font_kind(pdf_font: str, serif: bool = False, mono: bool = False) -> str:
    """"sans", "serif" or "mono" – by the font's name, else by what the PDF says."""
    n = re.sub(r"[^a-z0-9]", "", re.sub(r"^[A-Z]{6}\+", "", pdf_font or "").lower())
    if any(w in n.replace("monotype", "") for w in _MONO_NAMES):
        return "mono"
    if n.startswith(("inter", "lato")) or any(w in n for w in _SANS_NAMES):
        return "sans"
    if any(w in n for w in _SERIF_NAMES):
        return "serif"
    return "mono" if mono else "serif" if serif else "sans"


_index: dict | None = None
FONT_INDEX_VERSION = 4      # Phase 109.4: 3 -> 4 – an index built by the old code is built again once


def _name_text(table, name_id: int) -> str | None:
    """One name from a font's name table – the English one when the font has it.
    Phase 109.4 (the owner's PC, 6 Dec): Windows' Arial, Times New Roman, Segoe UI … carry their names in dozens of
    languages; the index kept the LAST record of each name, so arialbd.ttf's style was read as e.g. "Negrita" or
    "Gras", matched none of the four cuts and the file was left out – Bold and Italic of Arial and Times were never
    found, and text made bold in the PDF editor came out regular."""
    best = None
    for rec in table.names:
        if rec.nameID != name_id:
            continue
        try:
            text = rec.toUnicode()
        except Exception:  # noqa: BLE001
            continue
        if not text:
            continue
        lang = (rec.platformID, rec.langID)
        rank = 0 if lang == (3, 0x409) else 1 if lang == (1, 0) else 2 if rec.platformID == 3 else 3
        if best is None or rank < best[0]:
            best = (rank, text)
            if rank == 0:
                break
    return best[1] if best else None


def _style_bits(t) -> str | None:
    """The cut from the font's own style bits (OS/2 fsSelection, else head.macStyle) – used only when the font has
    no style name at all."""
    try:
        sel = t["OS/2"].fsSelection
        bold, italic = bool(sel & 0x20), bool(sel & 0x01)
    except Exception:  # noqa: BLE001
        try:
            mac = t["head"].macStyle
            bold, italic = bool(mac & 1), bool(mac & 2)
        except Exception:  # noqa: BLE001
            return None
    return _style(bold, italic)


_font_lock = threading.Lock()


def font_index() -> dict:
    """{normalised family: {"name": display name, "regular"/"bold"/"italic"/"bolditalic": path}} –
    built once from the installed fonts and cached. (Phase 131: also built ahead by idle_work's thread – one builds,
    the others wait for it.)"""
    if _index is not None:
        return _index
    with _font_lock:
        return _index if _index is not None else _build_font_index()


def _build_font_index() -> dict:
    global _index
    cache = paths.data_dir() / "font_index.json"
    dirs = [d for d in font_dirs() if d and os.path.isdir(d)]
    stamp = [(d, int(os.path.getmtime(d))) for d in dirs]
    global _ps_index
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("stamp") == stamp and data.get("v") == FONT_INDEX_VERSION and data.get("narrow"):     # (Phase 133A)
            _index, _ps_index = data["fonts"], data.get("ps", {})
            return _index
    except Exception:  # noqa: BLE001
        pass
    fonts: dict[str, dict] = {}
    ps: dict[str, str] = {}                  # PostScript name ("TimesNewRomanPS-BoldMT") -> the exact file
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        TTFont = None  # noqa: N806
    for d in dirs:
        for root, _ds, files in os.walk(d):
            for f in files:
                if not f.lower().endswith((".ttf", ".otf")):
                    continue
                p = os.path.join(root, f)
                fam, sub, bits = os.path.splitext(f)[0], "Regular", None
                if TTFont:
                    try:
                        t = TTFont(p, lazy=True, fontNumber=0)
                        names = {i: _name_text(t["name"], i) for i in (1, 2, 6, 16, 17)}
                        fam = names.get(16) or names.get(1) or fam
                        sub = names.get(17) or names.get(2) or ""
                        if names.get(1) and names.get(1) != fam and re.search(r"narrow|cond|compress", sub, re.I):
                            # (Phase 133A: Windows' Arial Narrow calls itself "Arial", cut "Narrow" – it was left out)
                            fam, sub = names[1], names.get(2) or "Regular"
                        if not sub:
                            bits = _style_bits(t)
                        if names.get(6):
                            ps.setdefault(_ps_key(names[6]), p)
                        t.close()
                    except Exception:  # noqa: BLE001
                        continue
                s = " ".join(sub.lower().split())
                # only the four plain cuts (SemiBold, Condensed Bold… are other fonts, not "bold")
                style = {"regular": "regular", "normal": "regular", "book": "regular", "roman": "regular",
                         "bold": "bold", "italic": "italic", "oblique": "italic", "bold italic": "bolditalic",
                         "bold oblique": "bolditalic", "bolditalic": "bolditalic"}.get(s) if s else bits
                if not style:
                    continue
                e = fonts.setdefault(_norm(fam), {"name": fam})
                e.setdefault(style, p)
    try:
        cache.write_text(json.dumps({"v": FONT_INDEX_VERSION, "narrow": 1, "stamp": stamp, "fonts": fonts, "ps": ps}),
                         encoding="utf-8")
    except OSError:
        pass
    _index, _ps_index = fonts, ps
    return fonts


_ps_index: dict | None = None


def _ps_key(name: str) -> str:
    """'ABCDEF+TimesNewRomanPS-BoldMT' -> 'timesnewromanpsboldmt'"""
    name = re.sub(r"^[A-Z]{6}\+", "", name or "")
    return "".join(ch for ch in name.lower() if ch.isalnum())


def ps_font_file(pdf_font: str) -> str | None:
    """The installed file whose PostScript name is the PDF's font name – the exact cut (bold, italic…).
    PDFs name fonts this way: 'ArialMT', 'TimesNewRomanPS-BoldMT', 'Calibri-Bold'."""
    font_index()
    idx = _ps_index or {}
    key = _ps_key(pdf_font)
    if key in idx:
        return idx[key]
    for suffix in ("psmt", "mt", "ps"):
        if key.endswith(suffix) and key[:-len(suffix)] in idx:
            return idx[key[:-len(suffix)]]
    return None


def installed_families() -> list[str]:
    return sorted({v["name"] for v in font_index().values() if "regular" in v}, key=str.lower)


@dataclass
class FontChoice:
    name: str               # family shown to the user
    path: str = ""          # font file used ("" = PDF built-in Helvetica/Times/Courier)
    exact: bool = False     # the same font as in the PDF
    buffer: bytes | None = None       # the PDF's own copy of the font (used when it has all the letters)
    borrow: "FontChoice | None" = None   # Phase 103: the matched font for the letters `buffer` lacks

    def font(self, bold: bool = False, italic: bool = False) -> fitz.Font:
        """For measuring text (a built-in font in the bold / italic cut it will be written in)."""
        if self.buffer:
            return fitz.Font(fontbuffer=self.buffer)
        if self.path:
            return fitz.Font(fontfile=self.path)
        return fitz.Font(_BASE14[({"Times": "tiro", "Courier": "cour"}.get(self.name, "helv"), bool(bold), bool(italic))])


def _style(bold: bool, italic: bool) -> str:
    return "bolditalic" if bold and italic else "bold" if bold else "italic" if italic else "regular"


def match_font(pdf_font: str, bold: bool = False, italic: bool = False, serif: bool = False,
               mono: bool = False, family: str | None = None) -> FontChoice:
    """The installed font to use for text written in `pdf_font` (or in the family the user picked)."""
    idx = font_index()
    if not family:
        exact = ps_font_file(pdf_font)            # the very file the PDF's text was made with
        if exact and _styles(pdf_font) == (bold, italic):
            fam = next((e["name"] for e in idx.values() if exact in e.values()), re.sub(r"^[A-Z]{6}\+", "", pdf_font))
            return FontChoice(fam, exact, exact=True)
    want = _norm(family) if family else _norm(pdf_font)
    style = _style(bold, italic)
    cands = [want] + ALIASES.get(want, [])
    kind = font_kind(family or pdf_font, serif, mono)
    if not family:
        cands += {"mono": MONO, "serif": SERIF}.get(kind, SANS)
    for c in cands:
        e = idx.get(c)
        if e and (e.get(style) or e.get("regular")):
            # "exact" only when the bold / italic cut itself is installed (otherwise the look differs)
            return FontChoice(e["name"], e.get(style) or e["regular"], exact=(c == want and bool(e.get(style))))
    return FontChoice({"mono": "Courier", "serif": "Times"}.get(kind, "Helvetica"))


# ================================================================== model
@dataclass
class TextBlock:
    page: int
    rect: tuple
    text: str
    font: str
    size: float
    color: str              # #rrggbb
    bold: bool
    italic: bool
    serif: bool
    mono: bool
    align: str = "left"
    baseline: float | None = None     # first line's baseline (new text is lined up with it)
    angle: int = 0                    # text direction: 0 = normal, 90/180/270 = turned
    frame: tuple | None = None        # the box the text is written into (a table cell's width, or its own)
    line_height: float = 1.15         # line spacing as a multiple of the size, measured from the PDF
    sizes: tuple = ()                 # all text sizes in the block (a warning when there are several)
    single: bool = True               # one line (grows sideways instead of wrapping)
    lines: tuple = ()                 # (x0, baseline, x1, size) of each line – only these are wiped
    spans: tuple = ()                 # per line: (text, font, size, colour, flags, x, baseline, x1) of each run
    scan: int = 0                     # a line recognised in a scan (its id in scan_edit's list), 0 = real text
    slant: float = 0.0                # Phase 103: a line at any other angle (degrees, counter-clockwise): its
    origin: tuple = ()                #  first letter's starting point, and each letter's box (only these go)
    chars: tuple = ()
    curve: bool = False               # Phase 133A: a scan's text on a curve or a slant (scan_curve)
    unsure: bool = False              # … that couldn't be read reliably: its text is empty until you type it

    @property
    def box(self) -> fitz.Rect:
        """What the user sees selected: the frame, and never smaller than the text itself."""
        f, r = self.frame, self.rect
        if f and f[0] < f[2] and f[1] < f[3] and r[0] < r[2] and r[1] < r[3]:       # (Phase 128: plain numbers – a
            return fitz.Rect(min(f[0], r[0]), min(f[1], r[1]), max(f[2], r[2]), max(f[3], r[3]))   # full table asks
        return fitz.Rect(self.frame) | fitz.Rect(self.rect) if self.frame else fitz.Rect(self.rect)


@dataclass
class ImageItem:
    page: int
    rect: tuple
    xref: int                   # 0 = an inline picture (written straight into the page's commands – Phase 68)
    width: int
    height: int
    inline: int = -1            # inline pictures: their number among the page's inline pictures
    name: str = field(default="", compare=False)      # 30 Dec 2026: what it was called in the scan it was lifted from
    path: tuple = field(default=(), compare=False)    # 31 Dec 2026 (page_tree): the groups it lies in,
    part: str = field(default="", compare=False)      # what it was in the scan,
    locked: bool = field(default=False, compare=False)
    hidden: bool = field(default=False, compare=False)


def _hex(c: int) -> str:
    return f"#{(c >> 16) & 255:02x}{(c >> 8) & 255:02x}{c & 255:02x}"


def _rules(doc: fitz.Document, pno: int) -> tuple[list, list]:
    """Horizontal and vertical lines drawn on the page (table borders). (Phase 128: kept until the page changes – it
    was kept for good, so a border you had deleted still split the text.)"""
    return memo(doc, "rules", pno, lambda: _find_rules(doc, pno))


def drawings_of(doc: fitz.Document, pno: int) -> list[dict]:
    """page.get_drawings(), once per page as it is now (0.4 s on a page with 15,000 paths)."""
    return memo(doc, "drawings", pno, lambda: doc[pno].get_drawings())


def _find_rules(doc: fitz.Document, pno: int) -> tuple[list, list]:
    hs, vs = [], []
    try:
        drawings = drawings_of(doc, pno)
    except Exception:  # noqa: BLE001
        drawings = []
    area = abs(doc[pno].rect.get_area()) or 1.0
    for d in drawings[:20000]:
        fill = d.get("fill")
        quiet = "s" not in (d.get("type") or "") and fill is not None and \
            (min(fill) >= 0.95 or (d.get("fill_opacity") or 1.0) < 0.2)     # (white, or a faint shadow)
        for it in d.get("items", []):
            if it[0] == "l":
                a, b = it[1], it[2]
                if abs(a.y - b.y) < 0.8 and abs(a.x - b.x) > 3:
                    hs.append((min(a.x, b.x), a.y, max(a.x, b.x)))
                elif abs(a.x - b.x) < 0.8 and abs(a.y - b.y) > 3:
                    vs.append((a.x, min(a.y, b.y), max(a.y, b.y)))
            elif it[0] == "re":
                r = fitz.Rect(it[1])
                if r.height < 1.6 and r.width > 3:
                    hs.append((r.x0, (r.y0 + r.y1) / 2, r.x1))
                elif r.width < 1.6 and r.height > 3:
                    vs.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
                elif r.width > 3 and r.height > 3:              # a cell drawn as a rectangle: its edges
                    if quiet or abs(r.get_area()) > 0.3 * area:
                        continue        # (Phase 97: a white box, a page-sized card or shadow – no border to see)
                    hs += [(r.x0, r.y0, r.x1), (r.x0, r.y1, r.x1)]
                    vs += [(r.x0, r.y0, r.y1), (r.x1, r.y0, r.y1)]
    return hs, vs


def _cell(r: fitz.Rect, rules) -> fitz.Rect | None:
    """The table cell around a piece of text: the nearest vertical borders on both sides."""
    _hs, vs = rules
    ym = (r.y0 + r.y1) / 2
    left = [x for x, y0, y1 in vs if y0 - 1 <= ym <= y1 + 1 and x <= r.x0 + 1]
    right = [x for x, y0, y1 in vs if y0 - 1 <= ym <= y1 + 1 and x >= r.x1 - 1]
    if not left or not right:
        return None
    L, R = max(left), min(right)
    return fitz.Rect(L, r.y0, R, r.y1) if R - L > r.width - 2 else None


def _rule_between(y_top: float, y_bottom: float, x0: float, x1: float, rules) -> bool:
    return any(y_top - 0.5 <= y <= y_bottom + 0.5 and min(x1, hx1) - max(x0, hx0) > 2 for hx0, y, hx1 in rules[0])


def _segments(page: fitz.Page, rules=None) -> list[dict]:
    """Every line of text, split where a big gap separates columns (cells of one table row)."""
    out = []
    for bi, b in enumerate(page.get_text("dict", flags=TEXT_ONLY)["blocks"]):
        if b.get("type") != 0:
            continue
        for ln in b["lines"]:
            # invisible text (the hidden layer of a "searchable" scan) isn't where you see it: not editable here
            spans = [s for s in ln["spans"] if s["text"] and s.get("alpha", 255) != 0]
            if not "".join(s["text"] for s in spans).strip():
                continue
            groups, cur = [], []
            for sp in spans:
                if cur and ln["dir"][0] > 0.9:
                    gap = sp["bbox"][0] - cur[-1]["bbox"][2]
                    if gap > 1.5 * max(sp["size"], cur[-1]["size"]) and cur[-1]["text"].strip() and sp["text"].strip():
                        groups.append(cur)
                        cur = []
                cur.append(sp)
            groups.append(cur)
            for g in groups:
                if not "".join(s["text"] for s in g).strip():
                    continue
                bbox = fitz.Rect()
                for sp in g:
                    if sp["text"].strip():
                        bbox |= fitz.Rect(sp["bbox"])
                out.append(_seg(bi, ln["dir"], g, bbox))
    return _join_same_line(out, rules)


def _seg(bi, direction, spans, bbox) -> dict:
    main = max((s for s in spans if s["text"].strip()), key=lambda s: len(s["text"]))
    return {"block": bi, "dir": direction, "spans": spans, "bbox": bbox,
            "text": "".join(s["text"] for s in spans).strip(),
            "size": max(s["size"] for s in spans if s["text"].strip()),
            "baseline": next(s["origin"][1] for s in spans if s["text"].strip() and      # (Phase 100: the main
                             s["size"] >= max(x["size"] for x in spans if x["text"].strip()) - 0.01),   # letters')
            "style": (re.sub(r"^[A-Z]{6}\+", "", main["font"]), main["flags"] & (16 | 2))}


def _raised_homes(segs: list[dict]) -> dict:
    """Phase 100 (the owner: "st, th, nd, rd … never appear as standalone layers"): a small piece of text raised
    or lowered beside a line (1st, x², H₂O, a footnote mark) belongs to that line. Strict, so nothing else is
    swallowed: clearly smaller (at most 85 % of the line's size), touching the line's height, its baseline off
    the line's by 8–65 % of the size, and right beside it (at most 0.6 × the size away). Returns {id(piece):
    the line's baseline}."""
    out: dict = {}
    # Phase 128: only pieces at the same height are compared (it was every pair of the page: 0.7 s on a full table)
    strip = 24.0
    strips: dict[int, list[int]] = {}
    small = min((s["size"] for s in segs), default=0)
    for i, m in enumerate(segs):
        if small <= 0.85 * m["size"]:                            # (big enough to carry a raised piece at all)
            for k in range(int(m["bbox"].y0 // strip), int(m["bbox"].y1 // strip) + 1):
                strips.setdefault(k, []).append(i)
    if not strips:
        return out
    for g in segs:
        best = None
        near_ = sorted({i for k in range(int(g["bbox"].y0 // strip), int(g["bbox"].y1 // strip) + 1)
                        for i in strips.get(k, ())})             # (in the page's order, as before)
        for m in (segs[i] for i in near_):
            if m is g or g["size"] > 0.85 * m["size"]:
                continue
            a, b = m["bbox"], g["bbox"]
            if not (b.y0 < a.y1 and b.y1 > a.y0):
                continue                                         # not touching the line's height
            shift = m["baseline"] - g["baseline"]               # > 0: raised, < 0: lowered
            if not (0.08 * m["size"] <= abs(shift) <= 0.65 * m["size"]):
                continue
            near = -0.6 * m["size"] <= b.x0 - a.x1 <= 0.6 * m["size"] or \
                -0.6 * m["size"] <= a.x0 - b.x1 <= 0.6 * m["size"]
            if near and (best is None or m["size"] > best["size"]):
                best = m
        if best is not None:
            out[id(g)] = best["baseline"]
    return out


def shifted_span(size: float, base: float, line_size: float, line_base: float) -> str:
    """Phase 100: "sup" / "sub" for a run raised / lowered against its line, else ""."""
    if size > 0.88 * line_size:
        return ""
    if base < line_base - 0.08 * line_size:
        return "sup"
    if base > line_base + 0.06 * line_size:
        return "sub"
    return ""


def _join_same_line(segs: list[dict], rules=None) -> list[dict]:
    """Pieces of one line that the PDF stores apart (a label and its value written separately, or text written
    later by an edit) become one line again – so an edited line stays one piece of text."""
    horiz = [g for g in segs if g["dir"][0] > 0.9]
    home = _raised_homes(horiz)              # Phase 100: 1st, H₂O – a raised / lowered piece and its line
    horiz.sort(key=lambda g: (round(home.get(id(g), g["baseline"])), g["bbox"].x0))
    rest = [g for g in segs if g["dir"][0] <= 0.9]
    out: list[dict] = []
    for g in horiz:
        prev = out[-1] if out else None
        if prev is not None:
            a, b = prev["bbox"], g["bbox"]
            size = max(prev["size"], g["size"])
            vover = min(a.y1, b.y1) - max(a.y0, b.y0)
            gap = b.x0 - a.x1
            ym = (max(a.y0, b.y0) + min(a.y1, b.y1)) / 2
            border = rules and any(a.x1 - 0.5 <= x <= b.x0 + 0.5 and y0 - 1 <= ym <= y1 + 1 for x, y0, y1 in rules[1])
            shifted = id(g) in home or id(prev) in home
            same_base = abs(home.get(id(g), g["baseline"]) - home.get(id(prev), prev["baseline"])) < 0.5 * size
            if ((vover > 0.5 * min(a.height, b.height) or (shifted and vover > 0)) and same_base
                    and -1 <= gap <= (0.6 if shifted else 1.5) * size and not border):
                spans = list(prev["spans"])
                if gap > 0.2 * size and not spans[-1]["text"].endswith(" ") and not g["spans"][0]["text"].startswith(" "):
                    last = spans[-1]                  # the distance was a space: keep it as one (never drawn)
                    spans.append({**last, "text": " ", "origin": (a.x1, last["origin"][1]),
                                  "bbox": (a.x1, last["bbox"][1], b.x0, last["bbox"][3])})
                out[-1] = _seg(prev["block"], prev["dir"], spans + list(g["spans"]), a | b)
                continue
        out.append(g)
    return out + rest


def _pitches(segs: list) -> dict:
    """Each text size's usual line pitch on a page – from 3 steps or more between left-aligned lines of that size."""
    pitch: dict = {}
    by_size: dict = {}
    for sg in segs:
        if sg["dir"][0] >= 0.9:
            by_size.setdefault(round(sg["size"], 1), []).append(sg)
    for k, group in by_size.items():
        group.sort(key=lambda g: g["baseline"])
        steps = sorted(b["baseline"] - a["baseline"] for a, b in zip(group, group[1:])
                       if abs(a["bbox"].x0 - b["bbox"].x0) <= 2 and 1.0 * k <= b["baseline"] - a["baseline"] <= 2.0 * k)
        if len(steps) >= 3:
            pitch[k] = steps[len(steps) // 2]
    return pitch


def text_blocks(doc: fitz.Document, pno: int) -> list[TextBlock]:
    """The editable pieces of text on a page: paragraphs (lines stacked under each other) and single
    lines – each table cell on its own, even when the PDF stores a whole table row as one block. (Phase 128: read once,
    kept until the page changes.)"""
    return list(memo(doc, "text", pno, lambda: _outside_tables(doc, pno, _find_text_blocks(doc, pno))))


def _outside_tables(doc, pno: int, things: list) -> list:
    """Phase 143: the letters and lines of an editable table belong to it (page_table)."""
    from . import page_table
    if not page_table.tables(doc, pno):
        return things
    return [t for t in things if not page_table.over(doc, pno, t.rect)]


def _find_text_blocks(doc: fitz.Document, pno: int) -> list[TextBlock]:
    page = doc[pno]
    rules = _rules(doc, pno)
    units: list[list[dict]] = []
    segs = list(_segments(page, rules))
    # Phase 97 (the owner: "if the gap is narrower than the line height, it must treat them as a continuous
    # paragraph"): the page's usual line pitch for each text size – web pages and Word files often space lines
    # 1.7–1.9 × the size, and every line is a block of its own there
    pitch = _pitches(segs)
    # Phase 103 (Phase 100's finding: a web page's paragraph cut down to two lines split in two – one step can't
    # teach the page's spacing): a size with too few lines takes the spacing the page uses for its other sizes
    # (as a multiple of the size – web pages use one line height everywhere), else the neighbouring pages'
    ratios = sorted(v / k for k, v in pitch.items() if k)
    if not ratios:
        for q in (pno - 1, pno + 1, pno - 2, pno + 2):
            if 0 <= q < doc.page_count:
                try:
                    near = memo(doc, "pitches", q, lambda q=q: _pitches(list(_segments(doc[q], None))))
                except Exception:  # noqa: BLE001
                    near = {}
                ratios = sorted(v / k for k, v in near.items() if k)
                if ratios:
                    break
    if ratios:
        ratio = ratios[len(ratios) // 2]
        for sg in segs:
            k = round(sg["size"], 1)
            if sg["dir"][0] >= 0.9 and k not in pitch:
                pitch[k] = ratio * k
    for sg in segs:
        home = None
        for u in reversed(units[-12:]):
            last = u[-1]
            if tuple(last["dir"]) != tuple(sg["dir"]) or sg["dir"][0] < 0.9:
                continue
            a, b = last["bbox"], sg["bbox"]
            step = sg["baseline"] - last["baseline"]
            usual = pitch.get(round(last["size"], 1))
            close = step <= 1.6 * last["size"] or (usual is not None and abs(step - usual) <= 0.12 * usual)
            if last["block"] != sg["block"] and (not close or abs(a.x0 - b.x0) > 2):
                continue                          # (lines the PDF keeps apart: only when clearly one paragraph)
            overlap = min(a.x1, b.x1) - max(a.x0, b.x0)
            same_look = abs(sg["size"] - last["size"]) <= 0.05 * last["size"] and sg["style"] == last["style"]
            if (same_look and 0.8 * last["size"] <= step <= 2.3 * last["size"]
                    and overlap > 0.25 * min(a.width, b.width)
                    and not _rule_between(last["baseline"] + 0.1 * last["size"], sg["baseline"] - 0.6 * sg["size"],
                                          b.x0, b.x1, rules)):
                home = u
                break
        if home is not None:
            home.append(sg)
        else:
            units.append([sg])
    singles = [u[0]["bbox"] for u in units if len(u) == 1]
    out = []
    for u in units:
        spans = [s for sg in u for s in sg["spans"] if s["text"].strip()]
        main = max(spans, key=lambda s: len(s["text"]))
        dx, dy = u[0]["dir"]
        angle = 0 if dx > 0.9 else 90 if dy < -0.9 else 180 if dx < -0.9 else 270 if dy > 0.9 else -1
        if angle < 0:                     # Phase 103: a slanted line (a watermark, a stamp) – a block of its own
            sl = _slanted_block(page, pno, u, main)
            if sl is not None:
                out.append(sl)
            continue
        ink = fitz.Rect()
        for sg in u:
            ink |= sg["bbox"]
        cell = _cell(ink, rules) if angle == 0 else None
        frame = fitz.Rect(cell.x0 + 1.5, ink.y0, cell.x1 - 1.5, ink.y1) if cell else fitz.Rect(ink)
        starts = [sg["bbox"].x0 for sg in u]
        ends = [sg["bbox"].x1 for sg in u]
        align = "left"
        if len(u) > 1:
            if max(starts) - min(starts) > 4 and max(ends) - min(ends) < 3:
                align = "right"
            elif max(starts) - min(starts) > 4 and \
                    all(abs((s_ + e) / 2 - (ink.x0 + ink.x1) / 2) < 3 for s_, e in zip(starts, ends)):
                align = "center"
            elif max(starts) - min(starts) < 2 and len(u) > 2 and max(ends[:-1]) - min(ends[:-1]) < 1.5 and \
                    ends[-1] < ends[0] - 10:
                align = "justify"
        elif cell:
            lg, rg = ink.x0 - cell.x0, cell.x1 - ink.x1
            if abs(lg - rg) <= max(2.0, 0.06 * cell.width) and lg > 2:
                align = "center"
            elif rg < 5 and lg > rg + 4:
                align = "right"
        else:
            cx = (ink.x0 + ink.x1) / 2
            others = [r for r in singles if r != ink and abs(r.y0 - ink.y0) > 2]
            if any(abs((r.x0 + r.x1) / 2 - cx) < 1.5 and abs(r.x0 - ink.x0) > 3 for r in others):
                align = "center"
            elif any(abs(r.x1 - ink.x1) < 1.5 and abs(r.x0 - ink.x0) > 3 for r in others):
                align = "right"
        # text: a line that runs to the right edge wrapped by itself – join it; a short line was a real break
        # A line broke by itself when the next word wouldn't have fitted at its end – those lines are joined, so
        # the paragraph re-wraps when edited. It's only clear in a real paragraph (2+ full lines) or a table cell.
        full = sum(1 for sg in u[:-1] if sg["bbox"].x1 > frame.x1 - 1.5 * sg["size"])
        wraps = align in ("left", "justify") and (cell is not None or full >= 2)
        parts = [u[0]["text"]]
        for prev, sg in zip(u, u[1:]):
            word = sg["text"].split()[0] if sg["text"].split() else ""
            room = frame.x1 - prev["bbox"].x1
            listed = re.match(r"^\s*([•\-–·*▪●◦►✓]|\(?\d{1,3}[.)]|\(?[a-zA-Z][.)])\s", sg["text"])
            soft = wraps and not listed and room < fitz.get_text_length(word + " ", fontsize=prev["size"]) * 1.05
            parts.append((" " if soft else "\n") + sg["text"])
        text = "".join(parts)
        steps = [b["baseline"] - a["baseline"] for a, b in zip(u, u[1:])]
        size = round(main["size"], 1)
        lh = sorted(steps)[len(steps) // 2] / main["size"] if steps else 1.15
        f = main["flags"]
        name = main["font"]
        out.append(TextBlock(pno, tuple(ink), text, name, size, _hex(main["color"]),
                             bool(f & 16) or "bold" in name.lower(), bool(f & 2) or "italic" in name.lower(),
                             bool(f & 4), bool(f & 8), align,
                             u[0]["baseline"] if angle == 0 else None, angle, tuple(frame),
                             round(max(0.9, min(3.0, lh)), 3),
                             tuple(sorted({round(s_["size"], 1) for sg in u for s_ in sg["spans"] if s_["text"].strip()
                                           and not shifted_span(s_["size"], s_["origin"][1], sg["size"],
                                                                sg["baseline"])})), len(u) == 1,
                             tuple((sg["bbox"].x0, sg["baseline"], sg["bbox"].x1, sg["size"]) for sg in u),
                             tuple(tuple((sp["text"], sp["font"], sp["size"], _hex(sp["color"]), sp["flags"],
                                          sp["origin"][0], sp["origin"][1], sp["bbox"][2]) for sp in sg["spans"])
                                   for sg in u)))
    # Phase 103: words drawn by a comment, a stamp or a form field ("APPROVED", a field's value) are the comment's
    # or the field's, not the page's – they are listed as such (page_objects.annotations), never as text to edit
    try:
        on_top = [fitz.Rect(a.rect) for a in page.annots() if a.type[1] not in ("Popup", "Link")] + \
            [fitz.Rect(w.rect) for w in page.widgets()]
    except Exception:  # noqa: BLE001
        on_top = []
    if on_top:
        out = [b for b in out if not any((fitz.Rect(b.rect) & a).get_area() > 0.7 * max(fitz.Rect(b.rect).get_area(),
                                                                                         0.01) for a in on_top)]
    from . import scan_edit
    scanned = scan_edit.load(doc, pno)
    if scanned:                           # text typed into a recognised line belongs to that line
        boxes = [fitz.Rect(ln["rect"]) * page.derotation_matrix for ln in scanned if not ln.get("path")]
        for bx in boxes:
            bx.normalize()
        out = [b for b in out if not any((fitz.Rect(b.rect) & bx).get_area() > 0.6 * fitz.Rect(b.rect).get_area()
                                         for bx in boxes)]
        out += scan_edit.blocks(doc, pno, scanned)
    return out


def items_around(doc: fitz.Document, pno: int, exclude=None) -> list[tuple[tuple, str]]:
    """Phase 103: the page's other texts and pictures – (box, what to call it) – leaving out the one being edited
    (`exclude`: its box). Taken before an edit, so `runs_over` can tell afterwards what the grown text covers."""
    ex = fitz.Rect(exclude) if exclude else None
    out = []
    try:
        for b in text_blocks(doc, pno):
            r = fitz.Rect(b.rect)
            if b.text.strip() and not (ex is not None and r.intersects(ex)):
                t = " ".join(b.text.split())
                out.append((tuple(r), f"“{t[:28]}…”" if len(t) > 28 else f"“{t}”"))
        for im in images(doc, pno):
            r = fitz.Rect(im.rect)
            if not (ex is not None and (r & ex).get_area() > 0.5 * max(r.get_area(), 1)):
                out.append((tuple(r), "a picture"))
    except Exception:  # noqa: BLE001 - a hint only
        return []
    return out


def runs_over(items: list, new_rect) -> str:
    """Phase 103 (the owner's plan: "a quiet hint when grown text now runs over the next item"): what the newly
    written text now lies on – the first text or picture it covers by more than a sliver – or ""."""
    r = fitz.Rect(new_rect)
    if r.is_empty:
        return ""
    for box, label in items:
        b = fitz.Rect(box)
        if (b & r).get_area() > max(4.0, 0.12 * b.get_area()):
            return label
    return ""


def _slanted_block(page: fitz.Page, pno: int, u: list, main: dict) -> "TextBlock | None":
    """Phase 103 (the owner's plan: "slanted text editable"): a line of text at an angle that isn't a quarter turn
    – "DRAFT" across the page, a stamp drawn at −12° – as a block: its angle, where it starts and each letter's box
    (taken out letter by letter, so the text under a watermark stays)."""
    import math
    dx, dy = u[0]["dir"]
    deg = round(math.degrees(math.atan2(-dy, dx)), 2)
    spans = [s for sg in u for s in sg["spans"] if s["text"].strip()]
    raw = page.get_text("rawdict", clip=fitz.Rect(u[0]["bbox"]) + (-1, -1, 1, 1), flags=TEXT_ONLY)
    want = "".join("".join(s["text"].split()) for s in spans)
    chars = []
    for blk in raw.get("blocks", []):
        for ln in blk.get("lines", []):
            if abs(ln["dir"][0] - dx) > 0.01 or abs(ln["dir"][1] - dy) > 0.01:
                continue
            for sp in ln.get("spans", []):
                for ch in sp.get("chars", []):
                    if ch["c"].strip():
                        chars.append((ch["c"], tuple(ch["bbox"]), tuple(ch["origin"])))
    if not chars or "".join(c for c, _b, _o in chars) != want:
        return None                                 # (other slanted text mixed in: not safely one line)
    text = " ".join(sg["text"].strip() for sg in u)
    name, f = main["font"], main["flags"]
    return TextBlock(pno, tuple(u[0]["bbox"]), text, name, round(main["size"], 1), _hex(main["color"]),
                     bool(f & 16) or "bold" in name.lower(), bool(f & 2) or "italic" in name.lower(),
                     bool(f & 4), bool(f & 8), "left", None, 0, tuple(u[0]["bbox"]), 1.15,
                     (round(main["size"], 1),), True, (), (), 0, deg, tuple(spans[0]["origin"]),
                     tuple(chars))


def _replace_slanted(doc: fitz.Document, block: TextBlock, new_text: str, family: str | None, size: float | None,
                     color: str | None, bold: bool | None, italic: bool | None) -> fitz.Rect:
    """Phase 103: a slanted line rewritten at the same angle, from the same starting point. Its old letters are
    taken out one by one (a small mark where no other letter reaches); when that isn't possible the edit is
    refused and nothing changes."""
    page = doc[block.page]
    bold = block.bold if bold is None else bold
    italic = block.italic if italic is None else italic
    size = size or block.size
    color = color or block.color
    if new_text.strip():                              # off the page at this angle: refused before anything changes
        ch0 = font_for(doc, block, new_text, bold, italic, family)
        reach = _slant_rect(block.origin, block.slant, ch0.font(bold, italic).text_length(
            new_text.replace("\n", " "), fontsize=size), size)
        area = page.rect * page.derotation_matrix
        if not (area + (-2, -2, 2, 2)).contains(reach):
            raise ValueError("At this angle the new text would run off the page – make it shorter or smaller.")
    own_box = fitz.Rect(block.rect)
    by_commands = _cut_slanted(page, block)
    marks = []
    if not by_commands:
        foreign = [tuple(c["bbox"]) for blk in page.get_text("rawdict", clip=own_box + (-20, -20, 20, 20),
                                                                     flags=TEXT_ONLY)
                   .get("blocks", []) for ln in blk.get("lines", []) for sp in ln.get("spans", [])
                   for c in sp["chars"] if c["c"].strip() and not any(_close_box(c["bbox"], b)
                                                                       for _c, b, _o in block.chars)]
        for _c, b, _o in block.chars:
            r = fitz.Rect(b)
            d = max(0.2, min(r.width, r.height) * 0.06)
            spot = None
            for fx, fy in ((0.5, 0.5), (0.42, 0.5), (0.58, 0.5), (0.5, 0.42), (0.5, 0.58), (0.45, 0.45),
                           (0.55, 0.55), (0.45, 0.55), (0.55, 0.45)):
                cx, cy = r.x0 + fx * r.width, r.y0 + fy * r.height
                cand = fitz.Rect(cx - d, cy - d, cx + d, cy + d)
                if not any(cand.intersects(fitz.Rect(f)) for f in foreign):
                    spot = cand
                    break
            if spot is None:
                raise ValueError("Another text lies right on this slanted text, so it wasn't changed – use Erase "
                                 "area (E) to clear it first.")
            marks.append(spot)
    before = sorted((round(w[0], 1), round(w[1], 1), w[4]) for w in page.get_text("words")
                    if not (_part_of(w[4], block.text) and fitz.Rect(w[:4]).intersects(own_box)))
    choice = font_for(doc, block, new_text or block.text, bold, italic, family)
    if marks:
        for m in marks:
            page.add_redact_annot(m)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
    if not new_text.strip():
        return fitz.Rect(block.rect)
    o = fitz.Point(block.origin)
    line = new_text.replace("\n", " ")
    alias, fobj = _register(page, choice, bold, italic)
    if any(ord(c) >= 0x0590 for c in line) or not _has_all(fobj, line, choice):
        # Bengali, Hindi … need their letters joined (insert_text can't): laid out flat, then turned into place
        css, archive = _css(choice, size, color, bold, italic, "left", 1.15)
        _place_turned(page, o, html.escape(line), css, archive, block.slant)
    else:
        page.insert_text(o, line, fontname=alias, fontsize=size, color=_rgb(color),
                         morph=(o, fitz.Matrix(block.slant)))
    after = [w for w in page.get_text("words")]
    lost = [t for (x, y, t) in before if not any(abs(w[0] - x) < 0.6 and abs(w[1] - y) < 0.6 and w[4] == t
                                                  for w in after)]
    if lost:
        raise ValueError(f"Changing this text would also remove “{' '.join(lost[:4])}”, so it wasn't changed.")
    return _slant_rect(block.origin, block.slant, fobj.text_length(line, fontsize=size), size)


def _slant_rect(origin, deg: float, width: float, size: float) -> fitz.Rect:
    """The box a line of `width` at `deg` from `origin` takes on the page."""
    import math
    o = fitz.Point(origin)
    a = math.radians(deg)
    ux, uy = math.cos(a), -math.sin(a)                    # along the line (page y runs down)
    vx, vy = -uy, ux                                      # across it, downwards
    pts = [o + (vx * -0.8 * size, vy * -0.8 * size), o + (vx * 0.25 * size, vy * 0.25 * size)]
    pts += [p + (ux * width, uy * width) for p in pts]
    r = fitz.Rect(pts[0], pts[0])
    for p in pts[1:]:
        r |= p
    return r


def _place_turned(page: fitz.Page, origin, body: str, css: str, archive, deg: float) -> fitz.Rect:
    """Phase 103: a line laid out flat on a scratch page (the HTML layout – letters joined for every script), then
    shown on the page turned by `deg`, its baseline starting exactly at `origin`."""
    import math
    src = fitz.open()
    sp = src.new_page(width=4000, height=1200)
    sp.insert_htmlbox(fitz.Rect(200, 200, 3800, 1000), f"<p>{body}</p>", css=css, archive=archive)
    spans = [x for b in sp.get_text("dict")["blocks"] for ln in b.get("lines", []) for x in ln["spans"]
             if x["text"].strip()]
    if not spans:
        raise ValueError("This text couldn't be laid out")
    t = fitz.Rect()
    for x in spans:
        t |= fitz.Rect(x["bbox"])
    t = (t + (-1, -1, 1, 1)) & sp.rect
    base = spans[0]["origin"]
    sp.set_cropbox(t)
    a = math.radians(deg)

    def turn(x, y):                                      # counter-clockwise on the page (its y runs down)
        return x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)
    c = ((t.x0 + t.x1) / 2, (t.y0 + t.y1) / 2)
    bx, by = turn(base[0] - c[0], base[1] - c[1])
    cx, cy = origin[0] - bx, origin[1] - by
    corners = [turn(x - c[0], y - c[1]) for x, y in ((t.x0, t.y0), (t.x1, t.y0), (t.x0, t.y1), (t.x1, t.y1))]
    target = fitz.Rect(min(cx + p[0] for p in corners), min(cy + p[1] for p in corners),
                       max(cx + p[0] for p in corners), max(cy + p[1] for p in corners))
    page.show_pdf_page(target, src, 0, rotate=deg)
    src.close()
    return target


def _cut_slanted(page: fitz.Page, block: TextBlock) -> bool:
    """A slanted line taken out by its own drawing commands, when its text objects hold only its letters (a
    watermark usually is one of its own) – the text under it is never touched. False: not that simple."""
    from . import pdf_stream
    try:
        page.clean_contents()
        if len(page.get_contents()) != 1:
            return False
        trace = page.get_texttrace()
    except Exception:  # noqa: BLE001
        return False
    seqs = sorted({sp["seqno"] for sp in trace})
    if len(seqs) != pdf_stream.drawn_text_groups(page):
        return False
    mine = [o for _c, _b, o in block.chars]

    def own(ch) -> bool:
        return any(abs(ch[2][0] - x) < 0.5 and abs(ch[2][1] - y) < 0.5 for x, y in mine)
    per: dict = {}
    for sp in trace:
        for ch in sp["chars"]:
            if ch[0] >= 0 and chr(ch[0]).strip():
                t = per.setdefault(sp["seqno"], [0, 0])
                t[0] += 1
                t[1] += own(ch)
    owned = [seqs.index(q) for q, (total, n) in per.items() if n]
    if not owned or any(n and n != total for total, n in per.values()) or \
            sum(n for _t, n in per.values()) < len(block.chars):
        return False
    return pdf_stream.cut_text(page, owned)


def _close_box(a, b, tol: float = 0.3) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def page_key(page: fitz.Page) -> bytes:
    """Changes whenever what the page shows can have changed – its commands, its resources, its pictures' data
    (Phase 69: cheap – no picture is decoded)."""
    import hashlib
    doc = page.parent
    h = hashlib.blake2b(digest_size=16)
    try:
        h.update(str(getattr(doc, "_udp_gen", 0)).encode())       # (bumped when pixels are changed in place)
        h.update(re.sub(r"/RangvoTree\s*\d+ 0 R", "", doc.xref_object(page.xref, compressed=True)).encode())
        for c in page.get_contents():
            h.update(doc.xref_stream_raw(c) or b"")
        for img in page.get_images(full=True):
            h.update(repr((img[0], img[2], img[3], img[7], img[9], doc.xref_get_key(img[0], "Length"))).encode())
    except Exception:  # noqa: BLE001
        h.update(repr(id(page)).encode() + os.urandom(4))
    return h.digest()


def content_key(page: fitz.Page) -> bytes:
    """Phase 128: page_key and everything else the page's things can come from – shared resources, the groups (form
    XObjects) it shows, its comments and form fields with how they look. Two pages with the same key hold the same
    things, so what was found on the page is still true."""
    import hashlib
    doc = page.parent
    h = hashlib.blake2b(page_key(page), digest_size=16)
    try:
        res = doc.xref_get_key(page.xref, "Resources")
        if res[0] == "xref":
            h.update(doc.xref_object(int(res[1].split()[0]), compressed=True).encode())
        for x in page.get_xobjects():
            h.update(doc.xref_object(x[0], compressed=True).encode())
            h.update(doc.xref_stream_raw(x[0]) or b"")
        for x, *_ in page.annot_xrefs():
            h.update(doc.xref_object(x, compressed=True).encode())
            look = doc.xref_get_key(x, "AP/N")
            if look[0] == "xref":
                h.update(doc.xref_stream_raw(int(look[1].split()[0])) or b"")
    except Exception:  # noqa: BLE001  (unreadable: never taken from the cache)
        h.update(os.urandom(8))
    return h.digest()


MEMO_PAGES = 24                 # pages whose things are kept per PDF (the ones looked at last)


def memo(doc: fitz.Document, what: str, pno: int, find):
    """Phase 128: `find()` – what is on page `pno` – done once and kept until the page changes. The editor asks for the
    same things many times a second (each mouse move, click, the list, the status bar); a page was read again from the
    start each time. The answer is shared: callers that change the list take a copy."""
    kept = getattr(doc, "_udp_memo", None)
    if kept is None:
        kept = {}
        try:
            doc._udp_memo = kept
        except AttributeError:
            pass
    key = content_key(doc[pno])
    page = kept.pop(pno, None)
    if page is None or page[0] != key:
        page = (key, {})
    kept[pno] = page                                  # (the newest at the end)
    while len(kept) > MEMO_PAGES:
        kept.pop(next(iter(kept)))
    if what not in page[1]:
        page[1][what] = find()
    return page[1][what]


def bump(doc) -> None:
    """Pixels of a picture were changed in place (the page's commands didn't change): forget what was cached."""
    try:
        doc._udp_gen = getattr(doc, "_udp_gen", 0) + 1
    except AttributeError:
        pass


def image_infos(doc: fitz.Document, pno: int) -> list[dict]:
    """page.get_image_info(xrefs=True) – without its cost (Phase 69). PyMuPDF finds each picture's object number
    by decoding every picture to compare fingerprints (0.25 s for one 600-dpi scan, every time it is asked). Here
    the boxes come from the plain list and the object numbers from the page's own commands ("/Im0 Do");
    only a picture inside a form falls back to the slow way. Cached per page until it changes."""
    page = doc[pno]
    key = page_key(page)
    cache = getattr(doc, "_udp_infos", None)
    if cache is None:
        cache = {}
        try:
            doc._udp_infos = cache
        except AttributeError:
            pass
    hit_ = cache.get(pno)
    if hit_ is not None and hit_[0] == key:
        return hit_[1]
    infos = [dict(i) for i in page.get_image_info()]
    from . import pdf_stream as ps
    content = ps.read(page, clean=False)
    placed = list(content.pictures) if content is not None else []
    inline = list(content.inline) if content is not None else []
    # Phase 94: a box painted through a soft mask (a web page's shadow) shows MuPDF the mask's own picture – it
    # isn't a picture on the page (it was listed as "Picture 2297 × 3337 (inline)", covered the whole page,
    # couldn't be deleted and was picked instead of what you clicked). It is a "Shadow" in page_objects now.
    masks = [p.rect for p in content.paths if p.soft] if content is not None else []

    def _mask(info) -> bool:
        r = fitz.Rect(info.get("bbox") or (0, 0, 0, 0))
        return not info.get("xref") and any(all(abs(a - b) <= 0.6 for a, b in zip(m, r)) for m in masks)
    infos = [i for i in infos if not _mask(i)]
    ok = content is not None
    for info in infos:
        r = fitz.Rect(info.get("bbox") or (0, 0, 0, 0))
        m = next((p for p in placed if all(abs(a - b) <= 0.6 for a, b in zip(p.rect, r))), None)
        if m is not None:
            placed.remove(m)
            info["xref"] = m.xref
            continue
        n = next((q for q in inline if all(abs(a - b) <= 0.6 for a, b in zip(q.rect, r))), None)
        if n is not None:
            inline.remove(n)
            info["xref"] = 0
            continue
        ok = False                                           # (inside a form: only PyMuPDF knows)
        break
    if not ok:
        infos = [i for i in page.get_image_info(xrefs=True) if not _mask(i)]
    cache[pno] = (key, infos)
    return infos


def images(doc: fitz.Document, pno: int, with_hidden: bool = False) -> list[ImageItem]:
    """Every picture on the page, in the order they are drawn – also inline pictures (Phase 68: before, a
    picture without an object number of its own was skipped, so it couldn't be selected). What was hidden in the list
    (31 Dec 2026) is left out."""
    out = []
    k = 0
    for info in image_infos(doc, pno):
        bbox = fitz.Rect(info.get("bbox") or (0, 0, 0, 0))
        if bbox.is_empty or bbox.is_infinite:
            continue
        if info.get("width", 2) <= 1 and info.get("height", 2) <= 1:
            continue                       # Phase 94: the see-through 1 × 1 left where a picture was deleted
        if info.get("xref"):
            it = picture_item(doc, pno, tuple(bbox), info["xref"], info["width"], info["height"])
            if with_hidden or not it.hidden:
                out.append(it)
        else:
            out.append(ImageItem(pno, tuple(bbox), 0, info.get("width", 0), info.get("height", 0), k))
            k += 1
    return out


def picture_item(doc: fitz.Document, pno: int, rect: tuple, xref: int, width: int, height: int) -> ImageItem:
    """A picture with what is written at it: its name, its groups (31 Dec 2026: page_tree)."""
    import json
    got = {k: doc.xref_get_key(xref, k) for k in ("RangvoName", "RangvoPath", "RangvoPart", "RangvoLock")}
    it = ImageItem(pno, rect, xref, width, height, name=got["RangvoName"][1] if got["RangvoName"][0] == "string" else "")
    try:
        it.path = tuple(json.loads(got["RangvoPath"][1])) if got["RangvoPath"][0] == "string" else ()
    except ValueError:
        it.path = ()
    it.part = got["RangvoPart"][1] if got["RangvoPart"][0] == "string" else ""
    it.locked = got["RangvoLock"][1] == "true"
    it.hidden = doc.xref_get_key(xref, "RangvoMask")[0] != "null"
    return it


def hit(doc: fitz.Document, pno: int, x: float, y: float):
    """The text block or object at a point (text wins when it sits on a picture; Phase 68: of the objects, the
    smallest one there – a logo on a coloured box, a photo inside a scan, a drawing – see page_objects)."""
    blocks = [b for b in text_blocks(doc, pno) if not b.curve]
    for b in blocks:                       # on the text itself
        if fitz.Rect(b.rect).contains(fitz.Point(x, y)):
            return b
    from . import page_objects
    obj = page_objects.hit(doc, pno, x, y)
    # Phase 133A: a text on a curve – when no stamp or seal is there it is what a click means (else the stamp is, and a
    # double-click opens the text on it: hit_curve)
    base = page_objects.scan_base(doc, pno)
    if obj is None or isinstance(obj, page_objects.ScanPaper) or isinstance(obj, ImageItem) and base is not None and \
            obj.xref == base[0].get("xref"):
        b = hit_curve(doc, pno, x, y)
        if b is not None:
            return b
    if isinstance(obj, page_objects.ShapeItem) and obj.kind == "line":
        return obj                         # Phase 94: right on a line (under a heading, a table border): the line
    for b in blocks:                       # in its frame (the rest of a table cell)
        if b.box.contains(fitz.Point(x, y)):
            return b
    return obj


def hit_curve(doc: fitz.Document, pno: int, x: float, y: float):
    """The curved or slanted text of a scan at a point (None: no letters there)."""
    from . import scan_edit
    d = fitz.Point(x, y) * doc[pno].rotation_matrix
    got = scan_edit.curve_at(doc, pno, d.x, d.y)
    return next((b for b in text_blocks(doc, pno) if b.curve and b.scan == got), None) if got else None


# ================================================================== fonts inside the PDF
def pdf_fonts(doc: fitz.Document, pno: int) -> list[tuple[int, str]]:
    """(xref, name) of the fonts embedded on a page."""
    out, seen = [], set()
    for f in doc[pno].get_fonts():
        xref, ext, _typ, base = f[0], f[1], f[2], f[3]
        name = re.sub(r"^[A-Z]{6}\+", "", base or "")
        if xref and ext not in ("n/a", "") and name not in seen:
            seen.add(name)
            out.append((xref, name))
    return out


def _styles(name: str) -> tuple[bool, bool]:
    low = name.lower()
    return ("bold" in low or "black" in low or "heavy" in low), ("italic" in low or "oblique" in low)


def _embedded(doc: fitz.Document, pno: int, font_name: str) -> bytes | None:
    plain = re.sub(r"^[A-Z]{6}\+", "", font_name)
    fonts = pdf_fonts(doc, pno)
    hit = next((x for x, n in fonts if n == plain), None)            # the very same font first
    if hit is None:                                                  # then the family – in the same weight / slant
        hit = next((x for x, n in fonts if _norm(n) == _norm(plain) and _styles(n) == _styles(plain)), None)
    for xref, name in ([(hit, "")] if hit else []):
            try:
                buf = doc.extract_font(xref)[3]
            except Exception:  # noqa: BLE001
                return None
            return buf or None
    return None


def _covers(buf: bytes, text: str) -> bool:
    """Does the PDF's copy of a font have every letter of the new text? (PDFs usually keep only the
    letters the document uses, and often without a character map – then it can't be reused.)

    2.43.1 (the owner's screenshot: a line came out as empty boxes after an edit): the letters must be in the font's
    **Unicode** character map. MuPDF's has_glyph also finds letters through a font's older, non-Unicode maps,
    which the layout that re-wraps a paragraph doesn't use – it then drew the "missing letter" box. A copy without
    a full Unicode map isn't reused: the installed font is used instead."""
    chars = {c for c in text if not c.isspace()}
    if not chars:
        return False
    try:
        import io

        from fontTools.ttLib import TTFont
        cmap = TTFont(io.BytesIO(buf), lazy=True, fontNumber=0).getBestCmap() or {}
    except Exception:  # noqa: BLE001  (not a TrueType / OpenType file – a bare CFF or Type 1 copy)
        return False
    if not all(ord(c) in cmap and cmap[ord(c)] != ".notdef" for c in chars):
        return False
    try:
        f = fitz.Font(fontbuffer=buf)
    except Exception:  # noqa: BLE001
        return False
    return all(f.has_glyph(ord(c)) for c in chars)


def font_for(doc: fitz.Document, block: TextBlock, text: str, bold: bool, italic: bool,
             family: str | None = None) -> FontChoice:
    """The font the new text is written in:
    1. the same font installed on this PC (full character set, identical look);
    2. the PDF's own copy of the font, when it contains every letter of the new text;
    3. the closest installed font (Times New Roman for Times, Arial for Helvetica…).
    `family` = a font the user picked ("pdf:<xref>" = one of the PDF's own fonts)."""
    if family and family.startswith("pdf:"):
        try:
            name, _ext, _t, buf = doc.extract_font(int(family[4:]))
        except Exception:  # noqa: BLE001
            buf, name = b"", ""
        name = re.sub(r"^[A-Z]{6}\+", "", name or "")
        if buf and _covers(buf, text):
            return FontChoice(name, exact=True, buffer=buf)
        fallback = match_font(name, bold, italic, block.serif, block.mono)
        fallback.exact = False
        return fallback
    choice = match_font(block.font, bold, italic, block.serif, block.mono, family)
    if family or choice.exact:
        return choice
    if bold == block.bold and italic == block.italic:
        buf = _embedded(doc, block.page, block.font)
        if buf and _covers(buf, text):
            return FontChoice(re.sub(r"^[A-Z]{6}\+", "", block.font), exact=True, buffer=buf)
        # Phase 103: the PDF's copy lacks a few of the letters – it is kept for the letters it has (most of the
        # text keeps its exact look) and the matched font lends only the missing ones; not when most are missing
        if buf and choice.path and _covers(buf, block.text):
            have = _cover_set(buf)
            letters = [c for c in text if not c.isspace()]
            missing = [c for c in letters if ord(c) not in have]
            if letters and len(missing) <= max(3, len(letters) // 5) and \
                    _has_all(choice.font(bold, italic), "".join(missing), choice):
                return FontChoice(re.sub(r"^[A-Z]{6}\+", "", block.font), exact=True, buffer=buf, borrow=choice)
    return choice


# ================================================================== writing text
@functools.lru_cache(maxsize=48)
def font_data(path: str) -> bytes:
    """The bytes of an installed font file, as the PDF editor gives them to MuPDF.
    Phase 109.4 (the owner's PC, test_phase68): Windows' Arial (and other fonts) draws the no-break space with the
    very glyph of the ordinary space; MuPDF then wrote that glyph back as U+00A0 – text the editor wrote looked
    right but was found / copied as "Keep\xa0this\xa0sentence" (Ctrl+F for "Keep this" found nothing). So such a
    font is given without its U+00A0 entry: every space it writes is read back as a space."""
    with open(path, "rb") as fh:
        data = fh.read()
    try:
        import io

        from fontTools.ttLib import TTFont
        t = TTFont(io.BytesIO(data), fontNumber=0)
        changed = False
        for sub in t["cmap"].tables:
            m = getattr(sub, "cmap", None)
            if m and m.get(0xA0) is not None and m.get(0xA0) == m.get(0x20):
                del m[0xA0]
                changed = True
        if changed:
            out = io.BytesIO()
            t.save(out)
            data = out.getvalue()
        t.close()
    except Exception:  # noqa: BLE001 – (no fontTools, an odd font: the file as it is)
        pass
    return data


def _css(choice: FontChoice, size: float, color: str, bold: bool, italic: bool, align: str,
         line_height: float = 1.15) -> tuple[str, object]:
    archive = None
    if choice.buffer:
        archive = fitz.Archive()
        archive.add((_no_latin_ligatures(choice.buffer), "pdffont.ttf"))
        face = '@font-face {font-family: EditFont; src: url("pdffont.ttf");}'
        family, weight, style = "EditFont", "normal", "normal"
        if choice.borrow is not None and choice.borrow.path:
            try:
                archive.add((font_data(choice.borrow.path), "borrow.ttf"))
                face += (' @font-face {font-family: EditBorrow; src: url("borrow.ttf");}'
                         ' span.borrow {font-family: EditBorrow;}')
            except OSError:
                pass                                   # (MuPDF's own fallback lends the letters then)
    elif choice.path:
        archive = fitz.Archive()
        archive.add((font_data(choice.path), "editfont.ttf"))
        face = '@font-face {font-family: EditFont; src: url("editfont.ttf");}'
        family = "EditFont"
        weight = "normal"                # the file already is the bold / italic cut
        style = "normal"
    else:
        face = ""
        family = {"Times": "serif", "Courier": "monospace"}.get(choice.name, "sans-serif")
        weight = "bold" if bold else "normal"
        style = "italic" if italic else "normal"
    css = (f"{face} body, p {{margin: 0; padding: 0;}} * {{font-family: {family}; font-size: {size}pt; "
           f"color: {color}; font-weight: {weight}; font-style: {style}; line-height: {line_height:.3f}; "
           f"text-align: {align};}}")
    return css, archive


def runs5(styled) -> list | None:
    """Phase 98: runs as (text, bold, italic, underline, strikethrough) – the 4-part runs of Phase 97 taken too."""
    if not styled:
        return None
    return [tuple(r) + (False,) * (5 - len(r)) for r in styled]


def runs6(styled) -> list | None:
    """Phase 100: runs as (text, bold, italic, underline, strikethrough, "sup" / "sub" / "")."""
    if not styled:
        return None
    return [tuple(r[:5]) + (False,) * (5 - min(5, len(r))) + ((r[5] or "",) if len(r) > 5 else ("",))
            for r in styled]


def _shift_marks(block: TextBlock) -> list[str] | None:
    """Phase 100: for each letter of block.text, "sup" / "sub" / "" – from the PDF's own runs. None when the
    text has none (or its runs can't be lined up with it)."""
    if block.angle != 0 or not block.spans or block.scan:
        return None
    offs = _line_offsets(block)
    if offs is None:
        return None
    marks = [""] * len(block.text)
    for li, ((s0, e0, lead), runs) in enumerate(zip(offs, block.spans)):
        _x0, base, _x1, lsize = block.lines[li] if li < len(block.lines) else (0, None, 0, block.size)
        if base is None:
            continue
        per = [shifted_span(r[2], r[6], lsize, base) for r in runs for _c in r[0]]
        for k in range(e0 - s0):
            if lead + k < len(per):
                marks[s0 + k] = per[lead + k]
    return marks if any(marks) else None


def _carry_marks(old: str, marks: list[str], new: str) -> list[str]:
    """The raised / lowered letters of the old text carried to the new one: unchanged letters keep theirs, a
    letter typed in place of one takes its place's ("1st" → "2nd"), a letter typed inside a raised piece is
    raised; anything else typed is on the line."""
    import difflib
    out = [""] * len(new)
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op == "equal":
            out[j1:j2] = marks[i1:i2]
        elif op == "replace":
            for k in range(j2 - j1):
                out[j1 + k] = marks[min(i1 + k, i2 - 1)] if new[j1 + k].strip() else ""
        elif op == "insert":
            before = marks[i1 - 1] if i1 > 0 else ""
            after = marks[i1] if i1 < len(marks) else ""
            if before and before == after:
                out[j1:j2] = [before] * (j2 - j1)
    return out


def _with_marks(styled, text: str, bold: bool, italic: bool, marks: list[str]):
    """Runs (6 parts) for `text` with its raised / lowered letters – over the editor's own runs when given."""
    base = runs6(styled) or [(text, bold, italic, False, False, "")]
    if "".join(r[0] for r in base) != text or len(marks) != len(text):
        return runs6(styled)
    out: list = []
    pos = 0
    for r in base:
        for ch in r[0]:
            st = tuple(r[1:5]) + (marks[pos] if ch != "\n" else "",)
            if out and tuple(out[-1][1:]) == st and out[-1][0] != "\n" and ch != "\n":
                out[-1][0] += ch
            else:
                out.append([ch, *st])
            pos += 1
    return [tuple(r) for r in out]


def has_italic(name: str) -> bool:
    """Phase 98: the family has an italic of its own (most Bengali / Devanagari fonts have none – the Italic
    button dims instead of slanting the letters falsely). PDF built-ins and fonts not installed: True."""
    if not name or name in ("Helvetica", "Times", "Courier"):
        return True
    idx = font_index()
    want = _norm(name)
    for c in [want] + ALIASES.get(want, []):
        e = idx.get(c)
        if e:
            return bool(e.get(_style(False, True)) or e.get(_style(True, True)))
    return True


def _styled_html(styled: list) -> str:
    """Runs of (text, bold, italic, underline, strikethrough) as the HTML the layout writes."""
    out = []
    for t, b, i, u, st, va in runs6(styled):
        h = "<br>".join(html.escape(part) for part in t.split("\n"))
        if va in ("sup", "sub"):                       # (Phase 100: raised / lowered letters stay so)
            h = f"<{va}>{h}</{va}>"
        if st:
            h = f"<s>{h}</s>"
        elif u:                                        # (MuPDF draws one line per letter: never both)
            h = f"<u>{h}</u>"
        if i:
            h = f"<i>{h}</i>"
        if b:
            h = f"<b>{h}</b>"
        out.append(h)
    return "".join(out) or "&nbsp;"


def _css_styled(choice: FontChoice, size: float, color: str, align: str, line_height: float,
                styled: list) -> tuple[str, object]:
    """Phase 97: the paragraph's font in each cut the runs need – the PDF's own font or its installed twin for
    the plain text, the family's bold / italic files for the rest (the built-in Helvetica / Times / Courier when
    the family has no such file)."""
    archive = fitz.Archive()
    faces = []
    need = {(bool(r[1]), bool(r[2])) for r in styled}
    for b, i in sorted(need):
        alt = match_font(choice.name, b, i, family=choice.name) if (b or i) else choice
        name = f"f{int(b)}{int(i)}.ttf"
        data = None
        if (b, i) == (False, False) and choice.buffer:
            data = choice.buffer
        elif alt.path:
            try:
                data = font_data(alt.path)
            except OSError:
                data = None
        if data:
            archive.add((data, name))
            faces.append(f'@font-face {{font-family: EditFont; src: url("{name}"); '
                         f'font-weight: {"bold" if b else "normal"}; font-style: {"italic" if i else "normal"};}}')
    family = "EditFont" if faces else {"Times": "serif", "Courier": "monospace"}.get(choice.name, "sans-serif")
    css = (" ".join(faces) + f" body, p {{margin: 0; padding: 0;}} body, p {{font-family: {family}; "
           f"font-size: {size}pt; color: {color}; line-height: {line_height:.3f}; text-align: {align}; "
           f"font-weight: normal; font-style: normal;}} b {{font-weight: bold;}} i {{font-style: italic;}} "
           f"u {{text-decoration: underline;}} s {{text-decoration: line-through;}} "
           f"sup, sub {{font-size: 70%;}}")                 # (Phase 100: raised / lowered letters as Word sizes them)
    return css, archive


def _borrowed_html(line: str, choice: FontChoice) -> str:
    """Phase 103: a line as HTML, the letters the PDF's font copy lacks in `<span class="borrow">` (the matched
    font) – the rest in the PDF's own font."""
    if choice.borrow is None or not choice.buffer:
        return html.escape(line)
    have = _cover_set(choice.buffer)
    out, cur, borrowed = [], "", None
    for c in line:
        b = not c.isspace() and ord(c) not in have
        if c.isspace() and borrowed is not None:
            b = borrowed
        if borrowed is not None and b != borrowed:
            out.append(f'<span class="borrow">{html.escape(cur)}</span>' if borrowed else html.escape(cur))
            cur = ""
        cur += c
        borrowed = b
    if cur:
        out.append(f'<span class="borrow">{html.escape(cur)}</span>' if borrowed else html.escape(cur))
    return "".join(out)


_NOLIG: dict = {}


def _no_latin_ligatures(buf: bytes) -> bytes:
    """Phase 103: the PDF's own copy of a Latin font without its ligatures (fi, fl, ff …) – laid out again, a copy
    made for the PDF joins "fi" into one glyph with no letter behind it, and the edited word can then no longer
    be found or copied ("\\x14nal" for "final"). Only for a font with no letters beyond Latin, Greek and Cyrillic:
    Bengali, Hindi and other scripts need their joining rules. Any problem: the copy as it was."""
    import hashlib
    key = hashlib.sha1(buf).hexdigest()
    if key in _NOLIG:
        return _NOLIG[key]
    out = buf
    try:
        import io

        from fontTools.ttLib import TTFont
        f = TTFont(io.BytesIO(buf), fontNumber=0)
        cmap = f.getBestCmap() or {}
        if "GSUB" in f and cmap and max(cmap) < 0x0530:
            del f["GSUB"]
            b = io.BytesIO()
            f.save(b)
            out = b.getvalue()
    except Exception:  # noqa: BLE001
        out = buf
    if len(_NOLIG) > 32:
        _NOLIG.clear()
    _NOLIG[key] = out
    return out


def _first_baseline(page: fitz.Page, clip: fitz.Rect | None = None) -> float | None:
    for b in page.get_text("dict", clip=clip, flags=TEXT_ONLY)["blocks"]:
        for ln in b.get("lines", []):
            for sp in ln["spans"]:
                if sp["text"].strip():
                    return sp["origin"][1]
    return None


def fit_single_line(frame: fitz.Rect, width: float, align: str, page_rect: fitz.Rect) -> fitz.Rect:
    """A one-line text that got longer grows sideways (as a text box in Word would), not onto a second
    line: to the right for left-aligned text, to the left for right-aligned, both ways for centred."""
    r = fitz.Rect(frame)
    need = width + 1.5
    if need <= r.width:
        return r
    extra = need - r.width
    if align == "right":
        r.x0 -= extra
    elif align == "center":
        r.x0 -= extra / 2
        r.x1 += extra / 2
    else:
        r.x1 += extra
    lo, hi = page_rect.x0 + 4, page_rect.x1 - 4       # stay on the page
    if r.x0 < lo:
        r.x1 = min(hi, r.x1 + (lo - r.x0))
        r.x0 = lo
    if r.x1 > hi:
        r.x0 = max(lo, r.x0 - (r.x1 - hi))
        r.x1 = hi
    return r


def _write(page: fitz.Page, rect: fitz.Rect, text: str, choice: FontChoice, size: float, color: str,
           bold: bool, italic: bool, align: str, baseline: float | None = None, angle: int = 0,
           line_height: float = 1.15, single: bool = False, styled: list | None = None) -> fitz.Rect:
    if styled:
        body = _styled_html(styled)
        css, archive = _css_styled(choice, size, color, align, line_height, styled)
    else:
        body = "<br>".join(_borrowed_html(line, choice) for line in text.split("\n")) or "&nbsp;"
        css, archive = _css(choice, size, color, bold, italic, align, line_height)
    area = page.rect * page.derotation_matrix             # the page in the (unturned) text coordinates
    bottom = area.y1 - 18
    r = fitz.Rect(rect)
    if single and angle == 0 and "\n" not in text:
        try:
            r = fit_single_line(r, choice.font().text_length(text, fontsize=size), align, area)
        except Exception:  # noqa: BLE001
            pass
    if baseline is not None:          # measure on a scratch page, then line the first baseline up exactly
        scratch = fitz.open()
        sp = scratch.new_page(width=page.rect.width, height=page.rect.height)
        sp.insert_htmlbox(fitz.Rect(r.x0, r.y0, r.x1, bottom), f"<p>{body}</p>", css=css, archive=archive)
        got = _first_baseline(sp)
        scratch.close()
        if got is not None:
            r = r + (0, baseline - got, 0, baseline - got)
    # 1) the box as it is  2) let it grow downwards – the text size itself is never changed
    for grow in (0, 1):
        if grow and angle == 0:
            r = fitz.Rect(r.x0, r.y0, r.x1, max(r.y1, bottom))
        elif grow:                                    # turned text grows along the page's other axis
            r = fitz.Rect(r) + ((-r.width, 0, 0, 0) if angle == 90 else (0, 0, r.width, 0) if angle == 270 else
                                (0, -r.height, 0, 0))
        spare, _scale = page.insert_htmlbox(r, f"<p>{body}</p>", css=css, archive=archive, scale_low=1,
                                            rotate=angle)
        if spare >= 0:
            return fitz.Rect(r.x0, r.y0, r.x1, r.y1 - spare) if angle == 0 else r
    raise ValueError("The text doesn't fit on the page at this size – drag the box wider, or make the text "
                     "shorter or smaller")


# ------------------------------------------------------------------ writing a line exactly
# A line of text is written with insert_text() at its original baseline, in its own font file and size:
# no layout engine, so nothing is re-measured, kerned differently, wrapped or squeezed. Only a paragraph that
# has to re-wrap uses the HTML layout (insert_htmlbox) – in the paragraph's font and size.

_BASE14 = {("helv", False, False): "helv", ("helv", True, False): "hebo", ("helv", False, True): "heit",
           ("helv", True, True): "hebi", ("tiro", False, False): "tiro", ("tiro", True, False): "tibo",
           ("tiro", False, True): "tiit", ("tiro", True, True): "tibi", ("cour", False, False): "cour",
           ("cour", True, False): "cobo", ("cour", False, True): "coit", ("cour", True, True): "cobi"}


def _register(page: fitz.Page, choice: FontChoice, bold: bool, italic: bool) -> tuple[str, fitz.Font]:
    """Make the font usable on this page; returns (name to write with, font for measuring)."""
    import hashlib
    if choice.buffer:
        alias = "UDe" + hashlib.sha1(choice.buffer).hexdigest()[:10]
        page.insert_font(fontname=alias, fontbuffer=choice.buffer)
        return alias, fitz.Font(fontbuffer=choice.buffer)
    if choice.path:
        alias = "UDf" + hashlib.sha1(choice.path.encode("utf-8")).hexdigest()[:10]
        data = font_data(choice.path)
        page.insert_font(fontname=alias, fontbuffer=data)
        return alias, fitz.Font(fontbuffer=data)
    fam = {"Times": "tiro", "Courier": "cour"}.get(choice.name, "helv")
    alias = _BASE14[(fam, bool(bold), bool(italic))]
    return alias, fitz.Font(alias)


def _has_all(font: fitz.Font, text: str, choice: FontChoice | None = None) -> bool:
    """insert_text can't borrow missing letters (₹, Hindi…) from another font the way the HTML layout can,
    and the built-in fonts only write Latin-1 letters."""
    chars = {c for c in text if not c.isspace()}
    if choice is not None and not choice.path and not choice.buffer and any(ord(c) > 255 for c in chars):
        return False
    return all(font.has_glyph(ord(c)) for c in chars)


def _rgb(color: str) -> tuple:
    c = (color or "#000000").lstrip("#")
    return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4)) if len(c) == 6 else (0, 0, 0)


def _run_font(doc: fitz.Document, pno: int, font_name: str, flags: int, text: str):
    """The font for one run of text, judged by its own name and style (bold labels stay bold…).
    Returns (choice, bold, italic)."""
    bold = bool(flags & 16) or "bold" in font_name.lower()
    italic = bool(flags & 2) or "italic" in font_name.lower() or "oblique" in font_name.lower()
    blk = TextBlock(pno, (0, 0, 0, 0), text, font_name, 10, "#000000", bold, italic, bool(flags & 4), bool(flags & 8))
    return font_for(doc, blk, text, bold, italic), bold, italic


def _line_offsets(block: TextBlock) -> list[tuple[int, int, int]] | None:
    """Where each line sits in block.text: (start, end, leading spaces in the line's runs)."""
    out, pos = [], 0
    for i, runs in enumerate(block.spans):
        raw = "".join(r[0] for r in runs)
        seg = raw.strip()
        lead = len(raw) - len(raw.lstrip())
        if block.text[pos:pos + len(seg)] != seg:
            return None
        out.append((pos, pos + len(seg), lead))
        pos += len(seg) + (1 if i < len(block.spans) - 1 else 0)
    return out if pos == len(block.text) else None


def _new_run_texts(runs, old_raw: str, new_raw: str) -> list[str]:
    """Spread the edited line over its runs: unchanged letters stay in their own run (font, colour…), typed
    letters go into the run where they were typed."""
    import difflib
    owner = [j for j, r in enumerate(runs) for _c in r[0]]
    texts = [""] * len(runs)
    sm = difflib.SequenceMatcher(None, old_raw, new_raw, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for k in range(i2 - i1):
                texts[owner[i1 + k]] += old_raw[i1 + k]
        elif op in ("replace", "insert"):
            at = owner[i1] if op == "replace" else (owner[i1 - 1] if i1 > 0 else (owner[0] if owner else 0))
            texts[at] += new_raw[j1:j2]
    return texts


def _plan_runs(doc: fitz.Document, block: TextBlock, new_text: str):
    """When the change sits inside one line, rewrite only what has to move on that line, run by run – every run
    keeps its own font, size, colour, style and baseline (a bold label stays bold next to a regular value, a
    superscript stays up). Returns (line index, runs to write, first x to wipe) or None when the paragraph has
    to re-wrap instead."""
    if block.angle != 0 or not block.spans or block.text == new_text:
        return None
    offs = _line_offsets(block)
    if offs is None:
        return None
    old = block.text
    p = 0
    while p < min(len(old), len(new_text)) and old[p] == new_text[p]:
        p += 1
    q = 0
    while q < min(len(old), len(new_text)) - p and old[-1 - q] == new_text[-1 - q]:
        q += 1
    a, b = p, len(old) - q                           # old[a:b] became new_text[p:len-q]
    ins = new_text[p:len(new_text) - q]
    if "\n" in ins:
        return None
    if a > 0 and old[a - 1] == " " and ins.endswith(" ") and any(e0 == a - 1 for _s, e0, _l in offs):
        a, b, ins = a - 1, b - 1, " " + ins[:-1]      # typed at the end of a line, not the start of the next
    li = next((i for i, (s0, e0, _l) in enumerate(offs) if s0 <= a <= e0 and b <= e0), None)
    if li is None:
        return None
    s0, e0, lead = offs[li]
    runs = block.spans[li]
    old_raw = "".join(r[0] for r in runs)
    seg_new = old[s0:a] + ins + old[b:e0]
    new_raw = old_raw[:lead] + seg_new + old_raw[lead + (e0 - s0):]
    texts = _new_run_texts(runs, old_raw, new_raw)
    page = doc[block.page]
    plan, width, prev_end = [], 0.0, None
    first_changed = next((j for j, (r, t) in enumerate(zip(runs, texts)) if r[0] != t), None)
    if first_changed is None:
        return None
    for j, (r, t) in enumerate(zip(runs, texts)):
        _t0, font, size, color, flags, ox, base, x1 = r
        gap = max(0.0, ox - prev_end) if prev_end is not None else 0.0
        prev_end = x1
        changed = t != r[0]
        if not changed:
            w = x1 - ox                               # an untouched run keeps its exact width
            choice = bold = italic = None
            if t.strip():
                choice, bold, italic = _run_font(doc, block.page, font, flags, t)
                if not _has_all(choice.font(bold, italic), t, choice):
                    return None                       # it may have to move and can't be redrawn faithfully
        else:
            pieces = _letters_borrowed(doc, block, font, flags, r[0], t)
            if pieces:                                # Phase 103: only the letters the PDF's font lacks come
                for k, (pt, pch, pb, pi) in enumerate(pieces):     # from the matched font – the rest stay
                    pw = pch.font(pb, pi).text_length(pt, fontsize=size)     # in the PDF's own
                    plan.append([gap if k == 0 else 0.0, pt, pch, size, color, pb, pi, pw, base, True, ox])
                    width += (gap if k == 0 else 0.0) + pw
                continue
            choice, bold, italic = _run_font(doc, block.page, font, flags, t or r[0])
            fobj = choice.font(bold, italic)
            if t and not _has_all(fobj, t, choice):
                return None                           # a letter this font hasn't got: let the layout find one
            w = fobj.text_length(t, fontsize=size) if t else 0.0
        plan.append([gap, t, choice, size, color, bold, italic, w, base, changed, ox])
        width += gap + w
    line_x0 = runs[0][5]
    line_x1 = max(r[7] for r in runs)
    align = block.align
    if align == "justify" and li < len(block.spans) - 1:
        return None                                   # a justified line must be re-justified: re-wrap instead
    if align == "center":
        f = fitz.Rect(block.frame) if block.frame else fitz.Rect(line_x0, 0, line_x1, 0)
        x = (f.x0 + f.x1) / 2 - width / 2
    elif align == "right":
        x = line_x1 - width
    else:
        x = line_x0
    frame = fitz.Rect(block.box)
    area = page.rect * page.derotation_matrix
    if block.single:
        if x < area.x0 + 2 or x + width > area.x1 - 2:
            return None                               # off the page: wrap it instead
        if block.frame and fitz.Rect(block.frame) != fitz.Rect(block.rect) and \
                (x < frame.x0 - 1 or x + width > frame.x1 + 1):
            return None                               # wider than its table cell: wrap inside the cell
    elif x + width > frame.x1 + max(1.5, 0.2 * block.size) or x < frame.x0 - 1:
        return None                                   # the line got too long for the paragraph: re-wrap it
    out = []
    start_wipe = None
    for gap, t, choice, size, color, bold, italic, w, base, changed, ox in plan:
        x += gap
        moved = abs(x - ox) > 0.01
        if (changed or moved) and start_wipe is None:
            start_wipe = min(x, ox)                   # runs before the change aren't touched at all
        if start_wipe is not None and t.strip():      # (spaces are only distance – nothing to draw)
            out.append((x, t, choice, size, color, bold, italic, base))
        x += w
    return li, out, start_wipe if start_wipe is not None else line_x0


_COVER: dict = {}


def _cover_set(buf: bytes) -> frozenset:
    """The letters the PDF's copy of a font really has (in its Unicode map, and drawn) – kept per font copy."""
    import hashlib
    key = hashlib.sha1(buf).hexdigest()
    if key not in _COVER:
        got: set = set()
        try:
            import io

            from fontTools.ttLib import TTFont
            cmap = TTFont(io.BytesIO(buf), lazy=True, fontNumber=0).getBestCmap() or {}
            f = fitz.Font(fontbuffer=buf)
            got = {cp for cp, g in cmap.items() if g != ".notdef" and f.has_glyph(cp)}
        except Exception:  # noqa: BLE001 - a copy that can't be read: it covers nothing
            pass
        if len(_COVER) > 64:
            _COVER.clear()
        _COVER[key] = frozenset(got)
    return _COVER[key]


def _letters_borrowed(doc: fitz.Document, block: TextBlock, font: str, flags: int, old: str, new: str):
    """Phase 103 (the owner's plan: "a typed letter the PDF's font lacks taken from a matched font for that letter
    only"): a run written in the PDF's own copy of a font (no installed twin), and the new text has letters that
    copy lacks – the new text in pieces: (text, font, bold, italic), the PDF's font wherever it has the letter, the
    matched installed font only for the missing ones. Before, the whole line changed to the matched font. None when
    the PDF's font has every letter (the usual way), isn't reused at all, or the matched font lacks one too."""
    if not new.strip() or not old.strip():
        return None
    own, bold, italic = _run_font(doc, block.page, font, flags, old)
    if not own.buffer:
        return None
    have = _cover_set(own.buffer)
    if all(c.isspace() or ord(c) in have for c in new):
        return None
    other = match_font(re.sub(r"^[A-Z]{6}\+", "", font), bold, italic, bool(flags & 4), bool(flags & 8))
    out: list = []
    for c in new:
        use = own if (ord(c) in have or (c.isspace() and ord(c) in have)) else \
            (out[-1][1] if c.isspace() and out else other)
        if out and out[-1][1] is use:
            out[-1][0] += c
        else:
            out.append([c, use])
    pieces = [(t, ch, bold, italic) for t, ch in out]
    if not all(_has_all(ch.font(b, i), t, ch) for t, ch, b, i in pieces if t.strip()):
        return None
    return pieces


def _write_runs(page: fitz.Page, runs) -> fitz.Rect:
    r = fitz.Rect()
    for x, t, choice, size, color, bold, italic, base in runs:
        alias, font = _register(page, choice, bold, italic)
        page.insert_text((x, base), t, fontname=alias, fontsize=size, color=_rgb(color))
        r |= fitz.Rect(x, base - 0.8 * size, x + font.text_length(t, fontsize=size), base + 0.25 * size)
    return r


def _line_anchor_x(block: TextBlock, width: float, align: str, frame: fitz.Rect) -> float:
    ink = fitz.Rect(block.rect)
    if align == "center":
        return (frame.x0 + frame.x1) / 2 - width / 2
    if align == "right":
        return (ink.x1 if fitz.Rect(block.frame or ink) == ink else frame.x1) - width
    return ink.x0 if frame.x0 <= ink.x0 <= frame.x1 else frame.x0


# ---------------------------------------------------------------- the text layer of written text (2.42.2)
# In some fonts (Arial among them) the hyphen and the invisible "soft hyphen" are one and the same shape, and so are
# the space and the non-breaking space. When text is written in such a font, the PDF's text layer (what search,
# copy and Compare read) can name the invisible ones: "N-85" then reads "N85" although the page shows N-85. The text
# you type is a hyphen and a space – so the fonts written here say so.
_PLAIN = {"00a0": "0020", "00ad": "002d"}


def _plain_code(h: str) -> str:
    return _PLAIN.get(h.lower(), h)


def _plain_cmap(cmap: str) -> str:
    """A ToUnicode CMap with soft hyphens read as hyphens and non-breaking spaces as spaces."""
    out = []
    mode = ""
    for line in cmap.splitlines():
        t = line.strip()
        if t.endswith("beginbfchar"):
            mode = "char"
        elif t.endswith("beginbfrange"):
            mode = "range"
        elif t in ("endbfchar", "endbfrange"):
            mode = ""
        elif mode == "char":
            m = re.fullmatch(r"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]{4})>", t)
            if m and m.group(2).lower() in _PLAIN:
                line = f"<{m.group(1)}> <{_plain_code(m.group(2))}>"
        elif mode == "range":
            m = re.fullmatch(r"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]{4})>", t)
            if m:
                lo, hi, dst = int(m.group(1), 16), int(m.group(2), 16), int(m.group(3), 16)
                if any(dst <= int(k, 16) <= dst + hi - lo for k in _PLAIN):
                    w = len(m.group(1))
                    codes = " ".join(f"<{_plain_code(f'{dst + i:04x}')}>" for i in range(hi - lo + 1))
                    line = f"<{lo:0{w}x}> <{hi:0{w}x}> [{codes}]"   # (same line count: an array range)
            elif "[" in t:
                line = re.sub(r"<([0-9a-fA-F]{4})>(?=[^\[]*\])", lambda x: f"<{_plain_code(x.group(1))}>", line)
        out.append(line)
    return "\n".join(out) + ("\n" if cmap.endswith("\n") else "")


def plain_text_layer(doc: fitz.Document, first_xref: int = 1) -> int:
    """Fonts from `first_xref` on (the ones just written): their text layer says hyphen and space. Returns how
    many fonts were changed."""
    fixed = 0
    for x in range(max(1, first_xref), doc.xref_length()):
        try:
            if doc.xref_get_key(x, "Type") != ("name", "/Font"):
                continue
            kind, val = doc.xref_get_key(x, "ToUnicode")
            if kind != "xref":
                continue
            tu = int(val.split()[0])
            old = doc.xref_stream(tu).decode("latin-1")
        except Exception:  # noqa: BLE001  (an odd object: left as it is)
            continue
        new = _plain_cmap(old)
        if new != old:
            doc.update_stream(tu, new.encode("latin-1"))
            fixed += 1
    return fixed


def _plain_text(fn):
    """Whatever `fn` writes into the PDF gets a plain text layer (see plain_text_layer)."""
    @functools.wraps(fn)
    def run(doc, *a, **k):
        n0 = doc.xref_length()
        try:
            return fn(doc, *a, **k)
        finally:
            plain_text_layer(doc, n0)
    return run


@_plain_text
def replace_text(doc: fitz.Document, block: TextBlock, new_text: str, family: str | None = None,
                 size: float | None = None, color: str | None = None, bold: bool | None = None,
                 italic: bool | None = None, align: str | None = None, frame: tuple | None = None,
                 line_height: float | None = None, styled: list | None = None) -> fitz.Rect:
    """Remove a text block for real and write the new text in its place (or in `frame`, when the box was
    moved or resized). Returns the area the new text covers. Phase 97: `styled` – the text as runs of
    (text, bold, italic, underline), for a word or a letter made bold, italic or underlined; written through the
    HTML layout in the font's own bold / italic cuts.

    How it's written, from most to least exact:
    1. the look wasn't changed and the edit sits inside one line → only that line is rewritten, run by run,
       each in its own font, size and colour, at its baseline (nothing else on the page moves);
    2. a one-line text → written at its baseline in one font (grows sideways when longer, never squeezed);
    3. a paragraph that has to re-wrap → laid out in its box, in its font, size and line spacing."""
    if block.scan:                                     # a line of a scan: only the changed words are redrawn
        from . import scan_edit
        return scan_edit.replace(doc, block, new_text, family, size, color, bold, italic, align, frame)
    if block.slant:                                    # Phase 103: a slanted line – at its own angle
        return _replace_slanted(doc, block, new_text, family, size, color, bold, italic)
    page = doc[block.page]
    look_same = (family is None and (size is None or abs(size - block.size) < 0.05)
                 and (color is None or color.lower() == block.color.lower())
                 and (bold is None or bold == block.bold) and (italic is None or italic == block.italic)
                 and (align is None or align == block.align) and frame is None and line_height is None)
    bold = block.bold if bold is None else bold
    italic = block.italic if italic is None else italic
    styled = runs5(styled)
    if styled and not any(b_ != bold or i_ != italic or u_ or s_ for _t, b_, i_, u_, s_ in styled):
        styled = None                                  # (all in the box's own look: written the usual way)
    if styled:
        look_same = False
    if look_same and new_text == block.text:
        return fitz.Rect(block.rect)                   # nothing changed: nothing is rewritten
    if look_same and new_text.strip():
        plan = _plan_runs(doc, block, new_text)
        if plan is not None:
            li, runs, wipe_from = plan
            x0, b_, x1, sz = block.lines[li]
            tops = [r[6] for r in block.spans[li]]
            # (Phase 100: from just inside the first letter that moves – half a point to the left also took the
            #  last letter before it when that one ended right there, as a raised "st" does)
            band = fitz.Rect(wipe_from + 0.25, min(tops) - 0.72 * sz, x1 + 0.5, max(tops) + 0.18 * sz)
            only = dataclasses.replace(block, rect=tuple(band), lines=())
            try:
                _wipe(page, only, [band])
            except ValueError:
                pass                                   # (Phase 97: other text lies on it – the whole text is
            else:                                      #  rewritten below, taken out by its own commands)
                return _write_runs(page, runs) | fitz.Rect(block.rect)
    marks = _shift_marks(block)                        # Phase 100: 1st, H₂O stay raised / lowered when the
    if marks:                                          #  text is laid out again
        carried = _carry_marks(block.text, marks, new_text)
        if any(carried):
            styled = _with_marks(styled, new_text, bold, italic, carried)
    choice = font_for(doc, block, new_text, bold, italic, family)
    size = size or block.size
    color = color or block.color
    align = align or block.align
    r = fitz.Rect(block.rect)
    box = fitz.Rect(block.box)
    moved_only = frame is not None and abs(fitz.Rect(frame).width - box.width) < 1.5
    one_line = block.angle == 0 and "\n" not in new_text and block.single and (frame is None or moved_only)
    if one_line and new_text.strip() and block.baseline is not None and not styled:
        target = fitz.Rect(frame) if frame is not None else box
        dx, dy = (target.x0 - box.x0, target.y0 - box.y0) if frame is not None else (0.0, 0.0)
        fobj = choice.font(bold, italic)
        width = fobj.text_length(new_text, fontsize=size)
        x = _line_anchor_x(block, width, align, box) + dx
        area = page.rect * page.derotation_matrix
        cell = block.frame and fitz.Rect(block.frame) != fitz.Rect(block.rect)
        fits = _has_all(fobj, new_text, choice) and area.x0 + 2 <= x and x + width <= area.x1 - 2 and \
            (not cell or (box.x0 + dx - 1 <= x and x + width <= box.x1 + dx + 1))
        if fits:
            _wipe(page, block)
            return _write_runs(page, [(x, new_text, choice, size, color, bold, italic, block.baseline + dy)])
    if not new_text.strip():
        _wipe(page, block)
        return r
    if frame is not None:
        target = fitz.Rect(frame)
        baseline = None
        if block.baseline is not None and block.angle == 0:
            baseline = block.baseline + (target.y0 - box.y0)             # moved: the text keeps its place in the box
    elif block.angle == 0:
        target = fitz.Rect(box)
        target.y1 += 1
        baseline = block.baseline
    else:
        target = fitz.Rect(block.rect) + (-1, -1, 1, 1)
        baseline = block.baseline
    if block.angle == 0:
        target.x1 += max(1.5, 0.2 * size)                              # a hair of room: no early re-wrap
    kw = dict(baseline=baseline, angle=block.angle, line_height=line_height or block.line_height,
              single=block.single and (frame is None or moved_only), styled=styled)
    trial = fitz.open()                                # does it fit? find out before anything is removed
    try:
        _write(trial.new_page(width=page.rect.width, height=page.rect.height), target, new_text, choice, size,
               color, bold, italic, align, **kw)
    finally:
        trial.close()
    _wipe(page, block)
    return _write(page, target, new_text, choice, size, color, bold, italic, align, **kw)


def _wipe_by_commands(page: fitz.Page, block: TextBlock) -> bool:
    """Phase 97 (the owner: "the user is there to understand the error or app will give freedom to edit each
    layers?"): the block's text taken out by its own drawing commands – every text object of the page is a
    layer of its own, so text lying on other text (a web page's title bar printed over a line) is removed alone,
    whatever overlaps it. Only when every text object is either all this block's or none of it; checked
    afterwards (the other text all there, this one gone) and undone when not. False: the area way is used."""
    from . import pdf_stream
    doc = page.parent
    own = _own_chars(page, block)
    if not own:
        return False
    try:
        page.clean_contents()
        conts = page.get_contents()
        if len(conts) != 1:
            return False
        xref = conts[0]
        old = doc.xref_stream(xref) or b""
        trace = page.get_texttrace()
    except Exception:  # noqa: BLE001
        return False
    seqs = sorted({sp["seqno"] for sp in trace})
    if len(seqs) != pdf_stream.drawn_text_groups(page):
        return False                                   # (MuPDF split a text object: no safe one-to-one match)
    index = {q: i for i, q in enumerate(seqs)}
    mine: dict = {}
    for ch in own:
        mine.setdefault((ch["c"], round(ch["origin"][1])), []).append(ch["origin"][0])

    def is_own(c: str, x: float, y: float) -> bool:
        return any(abs(x - x0) < 0.4 for x0 in mine.get((c, round(y)), ()))
    owned, found = set(), 0
    per: dict = {}
    for sp in trace:
        for ch in sp["chars"]:
            c = chr(ch[0]) if ch[0] >= 0 else ""
            if not c.strip():
                continue
            o = is_own(c, ch[2][0], ch[2][1])
            t = per.setdefault(sp["seqno"], [0, 0])
            t[0] += 1
            t[1] += o
    for q, (total, n_own) in per.items():
        if n_own and n_own != total:
            return False                               # (one text object with this text and other text in it)
        if n_own:
            owned.add(index[q])
            found += n_own
    if not owned or found < len([c for c in own if c["c"].strip()]):
        return False
    def words(pg):
        return {(round(w[0], 1), round(w[5], 1), w[4]) for w in _words_on_lines(pg, fitz.Rect(pg.rect))}
    before = words(page)
    if not pdf_stream.cut_text(page, owned):
        return False
    lines = [(*ln, block.text) for ln in block.lines] + [(sp[5], sp[6], sp[7], sp[2], sp[0])
                                                        for ln in block.spans for sp in ln]
    others_lost = [w for w in before - words(page)              # (words gone that are not this text's own)
                   if not any(abs(w[1] - base) < 0.3 * size and x0 - 1 <= w[0] <= x1 + 1 and _part_of(w[2], text)
                              for x0, base, x1, size, text in lines)]
    if others_lost or _own_letters_left(page, block):
        doc.update_stream(xref, old)                  # (not exactly this text: as it was, the area way next)
        return False
    return True


def _unpack_safely(page: fitz.Page) -> bool:
    """Phase 103: the page's text forms unpacked into its own commands (`pdf_stream.unpack_text_forms`) – only when
    the page looks exactly the same afterwards (a small picture of it compared, and its words); otherwise put
    back as it was. True when something was unpacked."""
    from . import pdf_stream
    doc = page.parent
    try:
        if not any(pdf_stream._has_text(doc, x) for x in pdf_stream._forms_of(page).values()):
            return False
        page.clean_contents()
        conts = page.get_contents()
        if len(conts) != 1:
            return False
        old = doc.xref_stream(conts[0]) or b""
        pix0 = page.get_pixmap(dpi=48, alpha=False).samples
        words0 = sorted((round(w[0]), round(w[1]), w[4]) for w in page.get_text("words"))
        if not pdf_stream.unpack_text_forms(page):
            return False
        same = page.get_pixmap(dpi=48, alpha=False).samples == pix0 and \
            sorted((round(w[0]), round(w[1]), w[4]) for w in page.get_text("words")) == words0
        if not same:
            doc.update_stream(page.get_contents()[0], old)
        return same
    except Exception:  # noqa: BLE001 - never worse than before: the edit is refused as it was
        return False


def _part_of(word: str, text: str) -> bool:
    """Phase 103: is this word (as the page reads it) one of the text's own? Another text printed across the same
    line ("PRINTED OVER IT" over a court's name, 2 points lower) sits on the baseline too, but its words aren't
    in this text – before, it was wiped along with it. Spaces and case don't matter; a word the page reads split
    or joined still matches through its letters."""
    w = "".join(word.split()).casefold()
    if not w:
        return True
    return w in "".join((text or "").split()).casefold()


def _wipe(page: fitz.Page, block: TextBlock, bands: list | None = None) -> None:
    """Remove this block's text for real – only its own lines (a tight band around each baseline), so a
    heading or the line next to it can't be touched. Tried on a copy of the page first: if any other text
    would lose letters, nothing is changed and the edit is refused. Phase 97: first by the text's own drawing
    commands (`_wipe_by_commands`)."""
    if bands is None and block.angle == 0 and _wipe_by_commands(page, block):
        return
    if bands is None:
        if block.angle == 0 and block.lines:
            bands = [fitz.Rect(x0 - 0.5, base - 0.72 * size, x1 + 0.5, base + 0.18 * size)
                     for x0, base, x1, size in block.lines]
        else:
            bands = [fitz.Rect(block.rect) + (0.5, 0.5, -0.5, -0.5)]
    zone = fitz.Rect()
    for b in bands:
        zone |= b
    reach = max(8.0, 2.5 * max((ln[3] for ln in block.lines), default=block.size))
    zone += (-reach, -reach, reach, reach)            # whole neighbouring lines (only words fully inside count)
    mine = fitz.Rect(block.rect)
    for b in bands:
        mine |= b

    runs = [(x, base, x1, size, t) for line in block.spans for (t, _f, size, _c, _fl, x, base, x1) in line] \
        if block.angle == 0 and block.spans else []        # (Phase 97: also for one line's part – its runs)
    runs += [(*ln, block.text) for ln in (block.lines if block.angle == 0 else ())]

    def is_mine(w) -> bool:
        if runs:                                    # (Phase 96: by its line – a smaller line tucked under this
            cx = (w[0] + w[2]) / 2                  #  one lies mostly inside its box but is not part of it)
            return any(x0 - 0.5 <= cx <= x1 + 0.5 and abs(w[5] - base) <= 0.3 * size and
                       (not w[6] or abs(w[6] - size) <= 0.2 * size)      # (Phase 97: and its size – a smaller
                       and _part_of(w[4], text)                          #  title printed over a line isn't it;
                       for x0, base, x1, size, text in runs)            #  Phase 103: and its own words)
        return (fitz.Rect(w[:4]) & mine).get_area() > 0.5 * fitz.Rect(w[:4]).get_area()

    def others(pg):
        return sorted((round(w[0], 1), round(w[1], 1), w[4]) for w in _words_on_lines(pg, zone) if not is_mine(w))
    before = others(page)
    if before:
        doc = page.parent
        trial = fitz.open()
        try:
            trial.insert_pdf(doc, from_page=page.number, to_page=page.number)
            tp = trial[0]
            for b in bands:
                tp.add_redact_annot(b)
            tp.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
            after = set(others(tp))                # (read once – it was read again for every word)
            lost = [t for (x, y, t) in before if (x, y, t) not in after]
        finally:
            trial.close()
        if lost:
            # Phase 96 – exactly: only this text's own letters (a small mark at the middle of each), so the text
            # sharing its line keeps every letter
            exact = _letter_marks(page, block)
            if exact:
                trial = fitz.open()
                try:
                    trial.insert_pdf(doc, from_page=page.number, to_page=page.number)
                    tp = trial[0]
                    for b in exact:
                        tp.add_redact_annot(b)
                    tp.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
                    after = set(others(tp))
                    lost = [t for (x, y, t) in before if (x, y, t) not in after]
                    left = _own_letters_left(tp, block)
                finally:
                    trial.close()
                if not lost and not left:
                    bands = exact
        if lost and block.angle == 0 and _unpack_safely(page) and _wipe_by_commands(page, block):
            return                                     # (Phase 103: text inside a form, other text across it –
        if lost:                                       #  unpacked into the page, then taken out by its commands)
            raise ValueError(f"Changing this text would also remove “{' '.join(lost[:4])}” next to it, so it "
                             "wasn't changed.")
    for b in bands:
        page.add_redact_annot(b)
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)


def _words_on_lines(page: fitz.Page, clip: fitz.Rect) -> list:
    """The words in `clip` with the baseline each sits on and their size: (x0, y0, x1, y1, text, baseline, size)."""
    out = []
    raw = page.get_text("rawdict", clip=clip, flags=TEXT_ONLY)
    for blk in raw.get("blocks", []):
        for ln in blk.get("lines", []):
            for sp in ln.get("spans", []):
                cur: list = []
                for ch in sp.get("chars", []) + [None]:
                    if ch is None or not ch["c"].strip():
                        if cur:
                            r = fitz.Rect(cur[0]["bbox"])
                            for c in cur[1:]:
                                r |= fitz.Rect(c["bbox"])
                            out.append((r.x0, r.y0, r.x1, r.y1, "".join(c["c"] for c in cur), cur[0]["origin"][1],
                                        sp.get("size", 0.0)))
                        cur = []
                    else:
                        cur.append(ch)
    return out


def _own_chars(page: fitz.Page, block: TextBlock) -> list:
    """The letters of this block's runs (by their places on their lines)."""
    out = []
    if block.angle != 0 or not block.spans:
        return out
    area = fitz.Rect(block.rect) + (-2, -2, 2, 2)
    raw = page.get_text("rawdict", clip=area, flags=TEXT_ONLY)
    runs = [(x, x1, base, size, t) for line in block.spans for (t, _f, size, _c, _fl, x, base, x1) in line]
    for blk in raw.get("blocks", []):
        for ln in blk.get("lines", []):
            for sp in ln.get("spans", []):
                st = "".join(c["c"] for c in sp.get("chars", []))
                for ch in sp.get("chars", []):
                    if not ch["c"].strip():
                        continue
                    r = fitz.Rect(ch["bbox"])
                    cx, oy = (r.x0 + r.x1) / 2, ch["origin"][1]
                    sz = sp.get("size", 0.0)
                    if any(x - 0.3 <= cx <= x1 + 0.3 and abs(oy - base) <= 0.3 * size and
                           (not sz or abs(sz - size) <= 0.2 * size)       # (Phase 97: its size too)
                           and _part_of(st, t)                            # (Phase 103: and its own text)
                           for x, x1, base, size, t in runs):
                        out.append(ch)
    return out


def _letter_marks(page: fitz.Page, block: TextBlock) -> list:
    """A small mark on each of this block's own letters, where no other letter's box reaches – redacting them
    removes exactly those (a letter goes when its box touches a redaction). [] when a letter has no such spot."""
    own = _own_chars(page, block)
    if not own:
        return []
    mine = {(round(c["bbox"][0], 2), round(c["bbox"][1], 2), c["c"]) for c in own}
    area = fitz.Rect(block.rect) + (-20, -20, 20, 20)
    foreign = []
    for blk in page.get_text("rawdict", clip=area, flags=TEXT_ONLY).get("blocks", []):
        for ln in blk.get("lines", []):
            for sp in ln.get("spans", []):
                for c in sp.get("chars", []):
                    if (round(c["bbox"][0], 2), round(c["bbox"][1], 2), c["c"]) not in mine:
                        foreign.append(tuple(c["bbox"]))       # (plain numbers: thousands of checks)
    marks = []
    for ch in own:
        r = fitz.Rect(ch["bbox"])
        d = max(0.15, min(r.width, r.height) * 0.08)
        spot = None
        for fx in (0.5, 0.3, 0.7):
            for fy in (0.5, 0.35, 0.65, 0.2, 0.8, 0.1, 0.9):
                cx, cy = r.x0 + fx * r.width, r.y0 + fy * r.height
                a0, b0, a1, b1 = cx - d, cy - d, cx + d, cy + d
                if not any(a0 < f2 and f0 < a1 and b0 < f3 and f1 < b1 for f0, f1, f2, f3 in foreign):
                    spot = fitz.Rect(a0, b0, a1, b1)
                    break
            if spot is not None:
                break
        if spot is None:
            return []
        marks.append(spot)
    # neighbouring marks of one line joined wherever the joined mark touches no other letter – a handful of
    # redactions instead of one per letter (each one costs; 120 of them took half a second)
    marks.sort(key=lambda m: (round((m.y0 + m.y1) / 2), m.x0))
    out: list = []
    for m in marks:
        if out:
            last = out[-1]
            if abs((last.y0 + last.y1) / 2 - (m.y0 + m.y1) / 2) < 0.5 * max(last.height, m.height, 0.3):
                j0, j1 = min(last.x0, m.x0), max(last.x1, m.x1)
                k0, k1 = min(last.y0, m.y0), max(last.y1, m.y1)
                if not any(j0 < f2 and f0 < j1 and k0 < f3 and f1 < k1 for f0, f1, f2, f3 in foreign):
                    out[-1] = fitz.Rect(j0, k0, j1, k1)
                    continue
        out.append(m)
    return out


def _own_letters_left(page: fitz.Page, block: TextBlock) -> bool:
    """Are any of this block's letters still there (an exact removal that missed some)?"""
    return bool(_own_chars(page, block))


def find_replace(doc: fitz.Document, find: str, replace: str, match_case: bool = True,
                 pages: list[int] | None = None) -> tuple[int, list[str]]:
    """Replace every occurrence of `find`, keeping each line's own fonts, sizes and colours: one occurrence
    at a time, so each is a small change inside its line. A place that can't be changed is left exactly as
    it was and reported. Returns (number replaced, problems)."""
    count, problems = 0, []
    for _pno, count, problems in find_replace_steps(doc, find, replace, match_case, pages):
        pass
    return count, problems


def find_replace_steps(doc: fitz.Document, find: str, replace: str, match_case: bool = True,
                       pages: list[int] | None = None):
    """find_replace a page at a time (Phase 92): yields (page done, replaced so far, problems so far) after each
    page, so a long document keeps the window answering and can be stopped. Pages without the words are skipped
    at once (their plain text is checked first – a 1,000-page PDF with one match took minutes before)."""
    if not find:
        return
    pat = re.compile(re.escape(find), 0 if match_case else re.I)
    loose = re.compile(r"\s*".join(re.escape(c) for c in find if not c.isspace()), 0 if match_case else re.I)
    count, problems = 0, []
    from . import scan_edit
    for pno in (range(doc.page_count) if pages is None else pages):
        if not loose.search(doc[pno].get_text()) and not scan_edit.has_lines(doc, pno):
            # (quick: the words aren't on this page at all – a scan's recognised lines are always looked at)
            yield pno, count, problems
            continue
        from . import page_table
        for item in page_table.tables(doc, pno):     # (Phase 143: the words in an editable table)
            m = page_table.model(doc, item)
            n = page_table.replace_words(m, find, replace, match_case)
            if n:
                page_table.update(doc, item, m)
                count += n
        for block in text_blocks(doc, pno):          # editing one block never moves the others
            matches = list(pat.finditer(block.text))
            cur = block
            for m in reversed(matches):              # from the end: earlier positions stay valid
                if cur.text[:m.start()] != block.text[:m.start()]:
                    break
                new = cur.text[:m.start()] + replace + cur.text[m.end():]
                if new == cur.text:
                    continue
                try:
                    r = replace_text(doc, cur, new)
                    count += 1
                except Exception as e:  # noqa: BLE001
                    problems.append(f"p. {pno + 1}: “{block.text[:40]}” – {e}")
                    break
                area = fitz.Rect(block.rect) | r
                cur = next((b for b in text_blocks(doc, pno) if fitz.Rect(b.rect).intersects(area)
                            and b.text.startswith(block.text[:m.start()][:20])), None)
                if cur is None:
                    break
        yield pno, count, problems


@_plain_text
def add_text(doc: fitz.Document, pno: int, rect: tuple, text: str, family: str = "Arial", size: float = 12,
             color: str = "#000000", bold: bool = False, italic: bool = False, align: str = "left",
             styled: list | None = None) -> fitz.Rect:
    """New text in a box. Phase 98: `styled` – runs as in replace_text (bold / italic / underline / struck words)."""
    page = doc[pno]
    styled = runs5(styled)
    if styled and not any(b_ != bold or i_ != italic or u_ or s_ for _t, b_, i_, u_, s_ in styled):
        styled = None
    if family and family.startswith("pdf:"):
        dummy = TextBlock(pno, tuple(rect), "", "", size, color, bold, italic, False, False)
        choice = font_for(doc, dummy, text, bold, italic, family)
    else:
        choice = match_font(family, bold, italic, family=family)
    return _write(page, fitz.Rect(rect), text, choice, size, color, bold, italic, align, styled=styled)


# ================================================================== pictures
def _image_bytes(doc: fitz.Document, xref: int) -> bytes:
    pix = fitz.Pixmap(doc, xref)
    smask = doc.xref_get_key(xref, "SMask")
    if smask[0] == "xref":
        try:
            pix = fitz.Pixmap(pix, fitz.Pixmap(doc, int(smask[1].split()[0])))
        except Exception:  # noqa: BLE001
            pass
    if pix.n - pix.alpha > 3:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    return pix.tobytes("png")


def _info(doc: fitz.Document, item: ImageItem) -> dict | None:
    """The page's own record of this placement (its transform tells how the picture is turned / mirrored)."""
    r = fitz.Rect(item.rect)
    k = 0
    for info in image_infos(doc, item.page):
        x = info.get("xref") or 0
        if item.inline >= 0:
            if not x:
                if k == item.inline:
                    return info
                k += 1
        elif x == item.xref and fitz.Rect(info["bbox"]) == r:
            return info
    return None


def _inline_bytes(doc: fitz.Document, item: ImageItem) -> bytes:
    """An inline picture's pixels (PNG): from the page's picture blocks, else drawn from the page."""
    page = doc[item.page]
    r = fitz.Rect(item.rect)
    try:
        for b in page.get_text("dict", clip=r + (-1, -1, 1, 1))["blocks"]:
            if b.get("type") == 1 and b.get("image") and all(abs(a - c) < 0.6 for a, c in zip(b["bbox"], r)):
                pix = fitz.Pixmap(b["image"])
                if pix.n - pix.alpha > 3:
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                return pix.tobytes("png")
    except Exception:  # noqa: BLE001
        pass
    z = max(1.0, min(4.0, max(item.width / max(1.0, r.width), item.height / max(1.0, r.height))))
    return page.get_pixmap(matrix=fitz.Matrix(z, z), clip=r, alpha=False).tobytes("png")


def image_bytes(doc: fitz.Document, item: ImageItem) -> bytes:
    """The picture as you see it on the page (PNG): turned and mirrored the way it is placed, so placing it
    again upright looks exactly the same (Phase 68 – before, a mirrored picture lost its mirroring when moved)."""
    raw = _inline_bytes(doc, item) if item.inline >= 0 or not item.xref else _image_bytes(doc, item.xref)
    info = _info(doc, item)
    if info is None or not info.get("transform"):
        return raw
    t = fitz.Matrix(info["transform"])
    p00, p10, p01 = fitz.Point(0, 0) * t, fitz.Point(1, 0) * t, fitz.Point(0, 1) * t
    u, v = p10 - p00, p01 - p00
    ops = []
    if abs(u.x) >= abs(u.y):
        ops += ["lr"] if u.x < 0 else []
        ops += ["tb"] if v.y < 0 else []
    else:
        ops.append("transpose")
        ops += ["lr"] if v.x < 0 else []
        ops += ["tb"] if u.y < 0 else []
    if not ops:
        return raw
    from io import BytesIO

    from PIL import Image
    img = Image.open(BytesIO(raw))
    for o in ops:
        img = img.transpose({"lr": Image.Transpose.FLIP_LEFT_RIGHT, "tb": Image.Transpose.FLIP_TOP_BOTTOM,
                             "transpose": Image.Transpose.TRANSPOSE}[o])
    buf = BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _placements(doc: fitz.Document, xref: int) -> int:
    n = 0
    for page in doc:
        n += sum(1 for info in image_infos(doc, page.number) if info.get("xref") == xref)
        if n > 1:
            break
    return n


def _remove_inline(doc: fitz.Document, item: ImageItem) -> None:
    """Cut an inline picture out of the page's commands (only it – pictures under or over it stay)."""
    from . import pdf_stream as ps
    page = doc[item.page]
    content = ps.read(page, clean=True)
    found = ps.match(content.inline, [item.rect]) if content is not None else None
    if not found:
        raise ValueError("This picture is part of a group with other things, so it can't be removed on its own")
    ps.change(page, content, drop=found)


def _remove_one(doc: fitz.Document, item: ImageItem) -> None:
    """Remove just this placement of a picture. The same picture elsewhere (a logo on every page)
    stays; pictures overlapping this one stay too."""
    if item.inline >= 0 or not item.xref:
        _remove_inline(doc, item)
        return
    page = doc[item.page]
    from . import pdf_stream as ps                      # Phase 68: cut just this "show the picture" command out
    content = ps.read(page, clean=True)                 # of the page (page.delete_image left an invisible 1 × 1
    if content is not None and content.xref:            # picture in its place)
        found = ps.match([p for p in content.pictures if p.xref == item.xref], [item.rect])
        if found:
            ps.change(page, content, drop=found)
            _drop_unused(doc, item.page, item.xref)
            return
    if _placements(doc, item.xref) == 1:
        page.delete_image(item.xref)
        return
    r = fitz.Rect(item.rect)
    others = [fitz.Rect(i.rect) for i in images(doc, item.page)
              if (i.xref != item.xref or fitz.Rect(i.rect) != r) and fitz.Rect(i.rect).intersects(r)]
    if others:
        raise ValueError("This picture is used on other pages too and overlaps another picture here, so it "
                         "can't be removed on its own")
    page.add_redact_annot(r)
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_REMOVE, graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                          text=fitz.PDF_REDACT_TEXT_NONE)


class _Spot:
    """30 Dec 2026: where in the pile a picture lies, so that what takes its place lies there, too. A turned, cut or brightened
    picture was placed anew on top of everything: a seal that was turned a little hid the lion that lay on it."""

    def __init__(self, doc: fitz.Document, item: ImageItem):
        from . import pdf_stream as ps
        self.doc, self.item, self.at = doc, item, None
        self.keep = marks_of(doc, item.xref)
        content = ps.read(doc[item.page], clean=True) if item.inline < 0 and item.xref else None
        found = ps.match([p for p in content.pictures if p.xref == item.xref], [item.rect]) if content is not None else None
        if found and content.xref and not found[0].clipped and len(found[0].ctm) == 6:
            m = fitz.Matrix(*found[0].ctm)
            if abs(m.a * m.d - m.b * m.c) > 1e-9:
                self.at = content, found[0], ~m

    def fill(self, put) -> int:
        """Take the picture out and put another one there: `put()` places it on the page and returns its number (or None)."""
        from . import pdf_stream as ps
        doc, item, page = self.doc, self.item, self.doc[self.item.page]
        if self.at is None:
            _remove_one(doc, item)
            xref = put()
        else:
            content, was, back = self.at
            before = list(page.get_contents())
            xref = put()
            after = page.get_contents()
            new = [x for x in after if x not in before]
            if len(new) == 1 and after[-1] == new[0] and doc.xref_stream(content.xref) == content.data:
                show = b"q " + b" ".join(ps.fine(v) for v in back) + b" cm " + (doc.xref_stream(new[0]) or b"").strip() + b" Q"
                doc.update_stream(content.xref, ps._splice(content.data, [(was.start, was.end, show)]))
                doc.update_stream(new[0], b" ")
                _drop_unused(doc, item.page, item.xref)
            else:                                        # (not laid out as expected: on top, as before)
                _remove_one(doc, item)
        put_marks(doc, xref, self.keep)
        return xref


def insert_see_through(page: fitz.Page, rect, img) -> int:
    """A PIL picture with see-through parts put on the page, its colours and its see-through layer apart. The hidden pixels get
    the colour of the visible ones beside them: they were black, and that black stood as a dotted line round a turned seal."""
    from io import BytesIO

    from PIL import Image, ImageFilter
    img = img.convert("RGBA")
    a = img.getchannel("A")
    if a.getextrema()[0] == 255:
        buf = BytesIO()
        img.convert("RGB").save(buf, "PNG")
        return page.insert_image(fitz.Rect(rect), stream=buf.getvalue(), keep_proportion=False)
    seen = a.point(lambda v: 255 if v else 0)
    base = Image.composite(img, Image.new("RGBA", img.size, (0, 0, 0, 0)), seen).convert("RGBa")
    near = base.filter(ImageFilter.BoxBlur(3)).convert("RGBA").convert("RGB")       # (the mean of the visible pixels near by)
    rgb = Image.composite(img.convert("RGB"), near, seen)
    out = []
    for part in (rgb, a):
        buf = BytesIO()
        part.info.pop("icc_profile", None)               # (a colour profile on the see-through layer: MuPDF complains)
        part.save(buf, "PNG", compress_level=3)
        out.append(buf.getvalue())
    return page.insert_image(fitz.Rect(rect), stream=out[0], mask=out[1], keep_proportion=False)


MARKS = ("RangvoName", "RangvoPath", "RangvoPart", "RangvoLock")


def marks_of(doc: fitz.Document, xref: int) -> list:
    """What stands at a picture for the tree (page_tree): its name, its groups, what it was in the scan, its lock."""
    return [(k, doc.xref_get_key(xref, k)) for k in MARKS] if xref else []


def put_marks(doc: fitz.Document, xref: int, marks: list) -> None:
    for k, (kind, v) in marks if xref else ():
        if kind == "string":
            doc.xref_set_key(xref, k, fitz.get_pdf_str(v))
        elif kind == "bool":
            doc.xref_set_key(xref, k, v)


def lift_over(doc: fitz.Document, pno: int, base: int, xref: int) -> bool:
    """Picture `xref`, which lies under picture `base` (a scan) or anywhere over it, comes to lie right above it."""
    from . import pdf_stream as ps
    content = ps.read(doc[pno], clean=True)
    if content is None or not content.xref:
        return False
    low = next((p for p in content.pictures if p.xref == base), None)
    mine = next((p for p in content.pictures if p.xref == xref), None)
    if low is None or mine is None or low.clipped or len(low.ctm) != 6:
        return False
    if mine.start > low.start:                               # (31 Dec 2026: from higher up)
        if mine.clipped or len(mine.ctm) != 6:
            return False
    # (31 Dec 2026: reckoned with all places – MuPDF's own matrices are rounded, and a ribbon came to lie a pixel off)
    under, at = tuple(low.ctm), low.end
    head = re.search(rb"q\s+((?:[-+.\d]+\s+){6})cm\s+$", content.data[max(0, low.start - 240):low.start])
    tail = re.match(rb"\s*Q", content.data[low.end:low.end + 12])
    if head and tail:                                        # (beside its block, not inside it: no matrix on top of a matrix)
        w = [float(v) for v in head.group(1).split()]
        det = w[0] * w[3] - w[1] * w[2]
        if abs(det) > 1e-9:
            back = (w[3] / det, -w[1] / det, -w[2] / det, w[0] / det, (w[2] * w[5] - w[3] * w[4]) / det, (w[1] * w[4] - w[0] * w[5]) / det)
            under = tuple(round(v, 9) for v in ps._mul(back, under))
            at = low.end + tail.end()
    a, b, c, d, e, f = under
    det = a * d - b * c
    if abs(det) < 1e-9:
        return False
    m = ps._mul(tuple(mine.ctm), (d / det, -b / det, -c / det, a / det, (c * f - d * e) / det, (b * e - a * f) / det))
    show = b" q " + b" ".join(ps.fine(v) for v in m) + b" cm " + content.data[mine.start:mine.end] + b" Q "
    doc.update_stream(content.xref, ps._splice(content.data, [(mine.start, mine.end, b""), (at, at, show)]))
    return True


def _drop_unused(doc: fitz.Document, pno: int, xref: int) -> None:
    """Phase 143: a picture taken off the page also leaves the page's list of pictures. It wasn't shown any more, but the
    list still named it, so the whole photo stayed hidden in the saved PDF – a person who sends the file wouldn't know."""
    page = doc[pno]
    typ, val = doc.xref_get_key(page.xref, "Resources")
    if typ == "xref":
        res, path = int(val.split()[0]), ""
        if any(p != pno and doc.xref_get_key(doc.page_xref(p), "Resources")[1] == val for p in range(doc.page_count)):
            return                                       # (one list for several pages: another one may show it)
    elif typ == "dict":
        res, path = page.xref, "Resources/"
    else:
        return                                           # (inherited from the whole document)
    typ, val = doc.xref_get_key(res, path + "XObject")
    if typ == "xref":
        res, path = int(val.split()[0]), ""
        names = doc.xref_get_keys(res)
    elif typ == "dict":
        path += "XObject/"
        names = re.findall(r"/([^\s/<>\[\]()]+)\s+\d+\s+0\s+R", val)
    else:
        return
    shown = page.read_contents()
    for name in names:
        if doc.xref_get_key(res, path + name)[1] == f"{xref} 0 R" and \
                not re.search(rb"/" + re.escape(name.encode("latin-1", "ignore")) + rb"\s+Do\b", shown):
            doc.xref_set_key(res, path + name, "null")


def name_picture(doc: fitz.Document, xref: int, name: str) -> None:
    """A thing lifted out of a scan keeps its name in the list, also in the saved file (the owner, 30 Dec: "Stamp" became
    "Picture 177 × 201")."""
    if xref and name:
        doc.xref_set_key(xref, "RangvoName", fitz.get_pdf_str(name))


def move_image(doc: fitz.Document, item: ImageItem, new_rect: tuple) -> None:
    """Move and/or resize a picture. 30 Dec 2026: it keeps its place in the pile (what lay over it still does, a group keeps
    its look) and its own pixels – as in Acrobat, PowerPoint and Canva. Only where that can't be done it is placed anew."""
    page = doc[item.page]
    if item.inline < 0 and item.xref:
        from . import pdf_stream as ps
        content = ps.read(page, clean=True)
        found = ps.match([p for p in content.pictures if p.xref == item.xref], [item.rect]) if content is not None else None
        if found and ps.place(page, content, found[0], new_rect):
            return
    data = image_bytes(doc, item)
    keep = [(k, doc.xref_get_key(item.xref, k)) for k in ("RangvoFrom", "RangvoTurn")] if item.xref else []
    xref = _Spot(doc, item).fill(lambda: page.insert_image(fitz.Rect(new_rect), stream=data, keep_proportion=False))
    for k, (kind, v) in keep:                            # Phase 133A: a turned picture still knows what it was turned from
        if kind != "null":
            doc.xref_set_key(xref, k, v)


def replace_image(doc: fitz.Document, item: ImageItem, new_path: str, keep_aspect: bool = True) -> None:
    """Swap a picture for another one in the same place (fitted inside the old frame)."""
    pic = prepare_picture(new_path)

    def put():
        place_picture(doc, item.page, item.rect, pic, keep_proportion=keep_aspect)
    _Spot(doc, item).fill(put)


def delete_image(doc: fitz.Document, item: ImageItem) -> None:
    _remove_one(doc, item)


def add_image(doc: fitz.Document, pno: int, rect: tuple, path: str) -> None:
    place_picture(doc, pno, rect, prepare_picture(path))


# ------------------------------------------------------------------ Phase 94: adding a picture without a freeze
@dataclass
class Picture:
    """A picture made ready to go into a PDF (prepare_picture – safe in a background thread; it doesn't touch the
    document). Its pixels are the file's own: nothing is scaled down, so a small box still holds the full
    picture (zoom in, print or export at full quality)."""
    width: int
    height: int
    jpeg: bytes = b""            # a photo: the file's own bytes, unchanged
    data: bytes = b""            # anything else: its pixels, compressed without loss
    gray: bool = False
    alpha: bytes = b""           # see-through parts (compressed), if any
    name: str = ""


def prepare_picture(path: str) -> Picture:
    """The heavy part of adding a picture (reading, turning it the right way up, compressing a large PNG):
    1–3 s for a big photo on an ordinary PC – done away from the window, so it never freezes."""
    import zlib
    from PIL import Image, ImageOps
    from .memory_guard import MAX_PIXELS, check_picture
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    name = os.path.basename(path)
    with Image.open(path) as im:
        check_picture(im.width, im.height, f"“{name}”")
        try:
            turn = im.getexif().get(0x0112, 1)
        except Exception:  # noqa: BLE001
            turn = 1
        if im.format == "JPEG" and turn in (0, 1) and im.mode in ("RGB", "L"):
            with open(path, "rb") as f:
                return Picture(im.width, im.height, jpeg=f.read(), name=name)
        if getattr(im, "n_frames", 1) > 1:
            im.seek(0)
        pic = ImageOps.exif_transpose(im)
        alpha = b""
        if pic.mode in ("RGBA", "LA", "PA") or (pic.mode == "P" and "transparency" in pic.info):
            pic = pic.convert("RGBA")
            a = pic.getchannel("A")
            if a.getextrema() != (255, 255):
                alpha = zlib.compress(a.tobytes(), 6)
            pic = pic.convert("RGB")
        elif pic.mode not in ("RGB", "L"):
            pic = pic.convert("RGB")
        return Picture(pic.width, pic.height, data=zlib.compress(pic.tobytes(), 6), gray=pic.mode == "L",
                       alpha=alpha, name=name)


def _image_object(doc: fitz.Document, w: int, h: int, data: bytes, cs: str, smask: int = 0) -> int:
    x = doc.get_new_xref()
    doc.update_object(x, f"<</Type/XObject/Subtype/Image/Width {w}/Height {h}/ColorSpace/{cs}"
                         f"/BitsPerComponent 8{f'/SMask {smask} 0 R' if smask else ''}>>")
    doc.update_stream(x, data, compress=False)
    doc.xref_set_key(x, "Filter", "/FlateDecode")       # (the bytes are compressed already – said after writing)
    return x


def place_picture(doc: fitz.Document, pno: int, rect, pic: Picture, keep_proportion: bool = True) -> fitz.Rect:
    """Put a prepared picture into the box (fitted inside it, its proportions kept) – a fraction of a second.
    Returns where it went."""
    page = doc[pno]
    r = fitz.Rect(rect)
    if keep_proportion and pic.width and pic.height:   # (where it lands: centred in the box, like insert_image)
        k = min(r.width / pic.width, r.height / pic.height)
        w, h = pic.width * k, pic.height * k
        r = fitz.Rect(r.x0 + (r.width - w) / 2, r.y0 + (r.height - h) / 2, 0, 0)
        r.x1, r.y1 = r.x0 + w, r.y0 + h
    if pic.jpeg:
        page.insert_image(r, stream=pic.jpeg, keep_proportion=False)
        return r
    smask = _image_object(doc, pic.width, pic.height, pic.alpha, "DeviceGray") if pic.alpha else 0
    x = _image_object(doc, pic.width, pic.height, pic.data, "DeviceGray" if pic.gray else "DeviceRGB", smask)
    page.insert_image(r, xref=x, keep_proportion=False)
    return r


# ------------------------------------------------------------------ Phase 94: a picture's look
LOOKS = ("brightness", "contrast", "gray", "opacity", "border")


def adjust_picture(doc: fitz.Document, item: "ImageItem", brightness: float = 1.0, contrast: float = 1.0,
                   gray: bool = False, opacity: float = 1.0, border: float = 0.0,
                   border_rgb: tuple = (0, 0, 0)) -> None:
    """The essentials of a picture editor, in place: brightness and contrast (1 = as it is), black & white,
    opacity (1 = solid) and a frame around it (`border` points wide). The picture keeps its full size."""
    from io import BytesIO

    from PIL import Image, ImageEnhance, ImageOps
    im = Image.open(BytesIO(image_bytes(doc, item)))
    im.load()
    has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    a = im.convert("RGBA").getchannel("A") if has_alpha else None
    im = im.convert("RGB")
    if abs(brightness - 1) > 0.005:
        im = ImageEnhance.Brightness(im).enhance(brightness)
    if abs(contrast - 1) > 0.005:
        im = ImageEnhance.Contrast(im).enhance(contrast)
    if gray:
        im = ImageOps.grayscale(im).convert("RGB")
    if opacity < 0.995:
        base = a if a is not None else Image.new("L", im.size, 255)
        a = base.point(lambda v: round(v * max(0.0, opacity)))
    if a is not None:
        im.putalpha(a)
    buf = BytesIO()
    im.save(buf, "PNG")
    r = fitz.Rect(item.rect)
    page = doc[item.page]
    pic = _picture_from_png(buf.getvalue())
    _Spot(doc, item).fill(lambda: place_picture(doc, item.page, r, pic, keep_proportion=False) and 0)
    if border > 0:
        page.draw_rect(r + (border / 2, border / 2, -border / 2, -border / 2), color=border_rgb, width=border)


def _picture_from_png(png: bytes) -> Picture:
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".png")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(png)
        return prepare_picture(tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


# ================================================================== undo
SHRINK_OVER = 4_000_000                      # Phase 140b: only undo steps bigger than this are packed


def file_bytes(doc: fitz.Document, encryption: int = fitz.PDF_ENCRYPT_NONE) -> bytes:
    """Phase 128: doc.tobytes(encryption=…), 4 × faster: MuPDF writes into its own memory. PyMuPDF hands every few bytes
    to a Python file object – 700,000 calls for a 66 MB PDF, before every single change."""
    try:
        from pymupdf import mupdf
        pdf = fitz._as_pdf_document(doc)
        opts = mupdf.PdfWriteOptions()
        opts.do_encrypt = encryption
        opts.permissions = 4095
        opts.do_preserve_metadata = 1
        pdf.m_internal.resynth_required = 0
        fitz.JM_embedded_clean(pdf)
        fitz.JM_ensure_identity(pdf)
        buf = mupdf.fz_new_buffer(1 << 20)
        out = mupdf.FzOutput(buf)
        mupdf.pdf_write_document(pdf, out, opts)
        out.fz_close_output()
        data = mupdf.fz_buffer_extract_copy(buf)
        if data[:5] == b"%PDF-":
            return data
    except Exception:  # noqa: BLE001  (another PyMuPDF version: the ordinary way)
        pass
    return doc.tobytes(encryption=encryption)


class _Small(bytes):
    """An older undo step, packed (Phase 140b)."""


def _shrink(data: bytes) -> bytes:
    """Phase 140b: an undo step with unpacked pictures (26 MB for one A4 photo) packed – or itself, if that saves little."""
    n = len(data)
    parts = [data[int(n * k):int(n * k) + 200_000] for k in (0.1, 0.35, 0.6, 0.85)]
    if sum(len(zlib.compress(p, 1)) for p in parts) > 0.8 * sum(map(len, parts)):
        return data
    from .scan_edit import deflate
    return _Small(deflate(data))


class EditSession:
    """An open PDF (held in memory, so the file isn't locked) with undo for every change – text, pictures and
    pages (Phase 34). Undo keeps up to UNDO_STEPS snapshots, and only as many as fit in UNDO_BYTES (a 300 MB
    scan keeps a few steps instead of filling the memory); the newest step is always kept."""
    UNDO_STEPS = 100
    UNDO_BYTES = 768 * 1024 * 1024

    def __init__(self, path: str, password: str = ""):
        from .pdf_tools import open_pdf
        self.path = path
        self.is_pdf = os.path.splitext(path)[1].lower() == ".pdf"   # other files are never overwritten
        self.password = password
        self.doc = open_pdf(path, password, need="modify")
        self.doc._udp_live = True            # Phase 140b: its pictures may lie unpacked (scan_edit.PLAIN_MAX)
        self._prot = getattr(self.doc, "_udp_protection", None)
        self._undo: list[bytes] = []
        self._redo: list[bytes] = []
        self._ready: bytes | None = None     # Phase 97: the copy of the file as it is now, made while you look
        self._smaller: dict[int, tuple[bytes, bytes]] = {}     # Phase 140b: id → (undo step, the same packed)
        self._shrinking = False
        self.dirty = False
        self._saved_dirty = False
        self._clean_at = 0                   # 106.1: how many undo steps the saved file is (-1: no longer reachable)
        self.version = 0                     # Phase 82: goes up with every change, undo and redo (autosave)
        self.signed = signatures(self.doc, path)   # Phase 98: a signed original is never written over
        self.signed_path = os.path.abspath(path)

    def _snapshot(self) -> bytes:
        # a plain doc.tobytes() would strip the encryption from the open document itself
        return file_bytes(self.doc, fitz.PDF_ENCRYPT_KEEP if self._prot else fitz.PDF_ENCRYPT_NONE)

    def recovery_copy(self) -> bytes:
        """Phase 82: the PDF as it is now, for the recovery folder (a protected PDF keeps its password)."""
        return self._snapshot()

    def prepare(self) -> None:
        """Phase 97: the undo copy of the file as it is now, made in a quiet moment after a change (the editor
        calls it when the page is drawn) – so the next change doesn't wait for a copy of the whole file first."""
        if self._ready is None:
            self._ready = self._snapshot()

    def checkpoint(self) -> None:
        self.version += 1
        self._saved_dirty = self.dirty
        if len(self._undo) < self._clean_at:
            self._clean_at = -1              # (a new change after undoing past the save: the saved state is gone)
        ready, self._ready = self._ready, None
        self._undo.append(ready if ready is not None else self._snapshot())
        self._redo.clear()
        self._tidy()
        self._trim()
        self.dirty = True

    def _tidy(self) -> None:
        """Phase 140b: undo steps older than the last two are packed in a thread; put into the list here, by the window's
        own thread – so nothing moves in the list while it is being used."""
        for i, step in enumerate(self._undo):
            done = self._smaller.get(id(step))
            if done is not None and done[0] is step:
                self._undo[i] = done[1]
        old = [s for s in self._undo[:-2] if len(s) > SHRINK_OVER and not isinstance(s, _Small)
               and id(s) not in self._smaller]
        kept = set(map(id, self._undo))
        for k, v in list(self._smaller.items()):
            if k not in kept or v[1] is not v[0]:             # (one that saves little is remembered: tried once)
                self._smaller.pop(k, None)
        if not old or self._shrinking:
            return
        self._shrinking = True
        found = self._smaller

        def work():
            try:
                for s in old:
                    found[id(s)] = (s, _shrink(s))
            except Exception:  # (no memory for it: the steps stay as they are)
                logging.getLogger(__name__).info("undo steps were not packed", exc_info=True)
            finally:
                self._shrinking = False
        threading.Thread(target=work, daemon=True, name="undo-pack").start()

    def _trim(self) -> None:
        total = sum(map(len, self._undo)) + sum(map(len, self._redo))
        while len(self._undo) > 1 and (len(self._undo) > self.UNDO_STEPS or total > self.UNDO_BYTES):
            total -= len(self._undo.pop(0))
            self._clean_at = self._clean_at - 1 if self._clean_at > 0 else -1

    def undo_steps(self) -> int:
        return len(self._undo)

    def rollback(self) -> None:
        """A change failed half-way: go back to the last checkpoint without adding a redo step."""
        if self._undo:
            self._reload(self._undo.pop())
        self.dirty = self._saved_dirty

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self._snapshot())
        self._reload(self._undo.pop())
        while len(self._redo) > 1 and sum(map(len, self._redo)) + sum(map(len, self._undo)) > self.UNDO_BYTES:
            self._redo.pop(0)
        self.dirty = len(self._undo) != self._clean_at       # (106.1: undone back to the saved file: not dirty)
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self._snapshot())
        self._reload(self._redo.pop())
        self.dirty = len(self._undo) != self._clean_at
        return True

    def _reload(self, data: bytes) -> None:
        if isinstance(data, _Small):
            data = zlib.decompress(data)
        self.version += 1
        self.doc.close()
        self._ready = data                   # (the file is exactly this copy again)
        self.doc = fitz.open("pdf", data)
        if self.doc.needs_pass:
            self.doc.authenticate(self.password)
        elif self.password:
            self.doc.authenticate(self.password)
        self.doc._udp_protection = dict(self._prot) if self._prot else None
        self.doc._udp_live = True
        self.dirty = True

    # ------------------------------------------------------------------ pages (Phase 34)
    # Every change is one undo step. Each returns the new page order as a list: for each page now in the
    # document, its number before the change (-1 = a new page), so the caller can follow pages around; None
    # when nothing changed (no undo step is added then).
    def _pages(self, pnos) -> list[int]:
        n = self.doc.page_count
        return sorted({int(p) for p in pnos if 0 <= int(p) < n})

    def _change(self, fn) -> None:
        self.checkpoint()
        try:
            fn()
        except Exception:
            self.rollback()
            raise

    def change_pages(self, fn) -> list[int]:
        """30 Dec 2026: any change of pages that stay where they are (Crop page), as one undo step."""
        self._change(fn)
        return list(range(self.doc.page_count))

    def take(self, data: bytes) -> None:
        """The file as the helper process gave it back (inside change_pages)."""
        self._reload(data)

    def move_pages(self, pnos, before: int) -> list[int] | None:
        """Move the pages `pnos` (any selection, kept in their order) in front of page `before` (numbers as
        they are now; page_count = to the end)."""
        n = self.doc.page_count
        pick = self._pages(pnos)
        if not pick:
            return None
        rest = [p for p in range(n) if p not in set(pick)]
        at = sum(1 for p in rest if p < before)
        order = rest[:at] + pick + rest[at:]
        if order == list(range(n)):
            return None
        self._change(lambda: self.doc.select(order))    # bookmarks, links and form fields follow their pages
        return order

    def delete_pages(self, pnos) -> list[int] | None:
        pick = self._pages(pnos)
        if not pick:
            return None
        if len(pick) >= self.doc.page_count:
            raise ValueError("A PDF needs at least one page")
        self._change(lambda: self.doc.delete_pages(pick))
        gone = set(pick)
        return [p for p in range(self.doc.page_count + len(pick)) if p not in gone]

    def rotate_pages(self, pnos, angle: int) -> list[int] | None:
        pick = self._pages(pnos)
        if not pick or angle % 360 == 0:
            return None

        def turn():
            for p in pick:
                page = self.doc[p]
                page.set_rotation((page.rotation + angle) % 360)
        self._change(turn)
        return list(range(self.doc.page_count))

    def duplicate_pages(self, pnos, before: int | None = None) -> list[int] | None:
        """Real copies (not a second view of the same page – editing one never changes the other), placed as a
        block right after the last selected page – or in front of page `before` (Phase 72: Ctrl / Alt + drag in
        the Pages panel; numbers as they are now, page_count = at the end)."""
        pick = self._pages(pnos)
        if not pick:
            return None
        n = self.doc.page_count
        at = pick[-1] + 1 if before is None else max(0, min(n, int(before)))

        def copy():
            for k, p in enumerate(pick):
                to = at + k
                src = p + k if p >= at else p              # (pages copied in front of it pushed it along)
                self.doc.fullcopy_page(src, to if to < self.doc.page_count else -1)
        self._change(copy)
        return list(range(at)) + [-1] * len(pick) + list(range(at, n))

    def blank_page(self, at: int, width: float | None = None, height: float | None = None) -> list[int]:
        """A blank page in front of page `at` – the size of the page before it (A4 in an empty spot)."""
        n = self.doc.page_count
        at = max(0, min(int(at), n))
        if width is None or height is None:
            ref = self.doc[at - 1 if at else 0].rect if n else fitz.paper_rect("a4")
            width, height = ref.width, ref.height
        self._change(lambda: self.doc.new_page(pno=at if at < n else -1, width=width, height=height))
        return list(range(at)) + [-1] + list(range(at, n))

    def insert_doc(self, src: fitz.Document, at: int, replace=()) -> list[int]:
        """The pages of another document in front of page `at`; `replace`: pages removed in the same step
        (a page swapped for a signed scan of it, say)."""
        n = self.doc.page_count
        at = max(0, min(int(at), n))
        k = src.page_count
        if not k:
            raise ValueError("That file has no pages")
        gone = self._pages(replace)

        def put():
            self.doc.insert_pdf(src, start_at=at if at < n else -1)
            if gone:
                self.doc.delete_pages([p if p < at else p + k for p in gone])
        self._change(put)
        order = list(range(at)) + [-1] * k + list(range(at, n))
        return [o for o in order if o not in set(gone)] if gone else order

    def extract(self, pnos, out: str) -> str:
        """The selected pages as a new PDF – a copy of this document with only those pages, so their bookmarks,
        links, form fields and properties come along; a protected PDF's copy keeps its protection."""
        from .pdf_tools import save
        pick = self._pages(pnos)
        if not pick:
            raise ValueError("No pages selected")
        copy = fitz.open("pdf", self._snapshot())
        try:
            if copy.needs_pass or self.password:
                copy.authenticate(self.password)
            copy.select(pick)
            copy._udp_protection = dict(self._prot) if self._prot else None
            folder = os.path.dirname(os.path.abspath(out))
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=folder)
            os.close(fd)
            try:
                save(copy, tmp)
                os.replace(tmp, out)
            except Exception:
                _silent_remove(tmp)
                raise
        finally:
            copy.close()
        return out

    def page_key(self, pno: int) -> bytes:
        """Changes whenever what page `pno` shows changes (text, pictures, rotation) – but not when it only moves,
        so thumbnails are drawn again only for pages that really changed."""
        import hashlib
        doc = self.doc
        page = doc[pno]
        h = hashlib.blake2b(digest_size=16)
        h.update(re.sub(r"/Parent \d+ 0 R", "", doc.xref_object(page.xref, compressed=True)).encode())
        h.update(str(page.rotation).encode())
        try:
            res = doc.xref_get_key(page.xref, "Resources")
            if res[0] == "xref":
                h.update(doc.xref_object(int(res[1].split()[0]), compressed=True).encode())
            for c in page.get_contents():
                h.update(doc.xref_stream_raw(c) or b"")
        except Exception:  # noqa: BLE001
            h.update(os.urandom(8))                     # unreadable: just draw it again
        return h.digest()

    def save_as(self, out: str, writer=None) -> str:
        """Writes a temporary file first and only then replaces the target, so a failure (the file open in
        another program) never loses the edits. A protected PDF stays protected. writer (Phase 131, gui/save_live):
        writes a big PDF away from the window – f(doc, path, subset, garbage) -> True when it did."""
        from .pdf_tools import PdfError, save
        if os.path.abspath(out) == os.path.abspath(self.path) and not self.is_pdf:
            raise PdfError("The original isn't a PDF – use “Save as…” to save a new PDF")
        if self.signed and os.path.abspath(out) == self.signed_path:
            raise PdfError("This PDF is digitally signed – saving over it would break the signature. Your changes "
                           "go to a copy: use “Save as…”.")
        folder = os.path.dirname(os.path.abspath(out))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=folder)
        os.close(fd)
        try:
            away = bool(writer and not self._prot and writer(self.doc, tmp, True, 4))
            target = self.doc
            if not self._prot and not away:
                # fonts written by edits are whole font files (Arial ~1 MB); keep only the letters used – on a
                # copy, so later edits in this session can still use every letter (Phase 28)
                try:
                    target = fitz.open("pdf", file_bytes(self.doc))
                    target.subset_fonts()
                except Exception:  # noqa: BLE001
                    target = self.doc
            if not away:
                save(target, tmp, garbage=4, deflate=True)   # Phase 98: 4 – the same picture / stream stored many
            # times kept once (a browser's print stores a page's pictures again on every page: the judgment PDF,
            # 131 pictures stored, 39 different – 3.2 MB → 1.2 MB; 300 pages with pictures: 0.4 s more)
            if target is not self.doc:
                target.close()
            os.replace(tmp, out)
        except PermissionError:
            _silent_remove(tmp)
            raise PdfError(f"Can't write {os.path.basename(out)} – it is open in another program. Close it "
                           "there and save again (your changes are still here).") from None
        except Exception:
            _silent_remove(tmp)
            raise
        self.path = out
        self.is_pdf = True
        self.dirty = False
        self._clean_at = len(self._undo)
        return out


def signatures(doc: fitz.Document, path: str = "") -> int:
    """Phase 98: how many digital signatures the PDF carries (signed signature fields; 0 if none). With the
    file's `path`, only signatures still in place count: each one's byte range must still frame its signature
    ("<" … ">") – a copy written again by an editor (its signature already broken) counts 0."""
    try:
        if not doc.is_pdf or not (doc.get_sigflags() or 0) > 0:
            return 0
        data = None
        if path:
            with open(path, "rb") as fh:
                data = fh.read()
        n = 0
        for p in doc:
            for w in (p.widgets() or []):
                if w.field_type != fitz.PDF_WIDGET_TYPE_SIGNATURE:
                    continue
                kind, v = doc.xref_get_key(w.xref, "V")
                if kind != "xref":
                    continue
                if data is not None:
                    kind, br = doc.xref_get_key(int(v.split()[0]), "ByteRange")
                    try:
                        a, b, c, d = (int(x) for x in br.strip("[] ").split())
                    except ValueError:
                        continue
                    if not (a == 0 and b < c <= len(data) and data[b:b + 1] == b"<" and data[c - 1:c] == b">"):
                        continue
                n += 1
        return n
    except Exception:  # noqa: BLE001
        return 0


def _silent_remove(p: str) -> None:
    try:
        os.remove(p)
    except OSError:
        pass
