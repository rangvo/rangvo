"""Everything on a PDF page that isn't text – as things you can select, delete, move, copy and replace (Phase 68).

Before Phase 68 the editor knew one kind of object: a picture stored on its own in the PDF. Three kinds of
things on a page could not be selected:

* **inline pictures** – small pictures written straight into the page's commands (icons, stamps; many
  programs do this). PyMuPDF lists them without an object number, so they were skipped. They are pictures
  like any other now (`pdf_edit.ImageItem` with `inline` set);
* **drawings** – logos, charts, coloured boxes and page backgrounds made of lines and fills (no picture at
  all). `ShapeItem`: the painted paths that lie close together form one drawing; a page-sized fill (a grey or
  coloured page background) is a drawing of its own ("Page background"). Plain horizontal / vertical lines and
  empty rectangles are left out on purpose – they are table borders and frames, and clicking a table cell must
  not pick up the table's grid. White fills are left out too (they show nothing);
* **photos inside a scan** – a scanned page is one big picture, so a photo printed on the page was only a part
  of that picture. `ScanPicture`: the photo-like areas of the scan are found on this PC (OpenCV: areas that are
  not paper and are filled densely or in many tones – unlike text, which is thin strokes on paper), and any area
  dragged around with the mouse becomes one too.

What each change does:

| | delete | move / resize | copy | replace with a picture |
|---|---|---|---|---|
| picture | removed from the page (`pdf_edit`) | placed again | a second placement | swapped |
| drawing | its paths paint nothing any more (`pdf_stream.change`) | the paths are re-placed as one group | the group placed again | drawing deleted, picture added |
| photo in a scan | the scan's own pixels there are painted with the paper colour around it | cut out of the scan (paper left behind) and placed as a picture of its own – from then on it is an ordinary picture | the cut-out placed as a picture | paper left behind, picture added |

A scan whose picture can't be changed in place (used twice, transparent, turned inside the page) is covered
with a patch of paper instead – the result says so (`last_route == "covered"`), as for edited scan text.
"""
from __future__ import annotations

from .page_table import TableItem

import contextlib
import math
from dataclasses import dataclass, field

import pymupdf as fitz  # (Phase 79: PyMuPDF retires the old name "fitz")

from . import pdf_stream as ps

SHAPE_GAP = 3.0                  # drawings closer than this (points) belong together
SEE_THROUGH = ps.SEE_THROUGH      # Phase 94: paint less solid than this is a shadow / see-through box
LINE_REACH = 3.5                 # Phase 94: a click this close (points) to a line picks the line
LINE_GROUP_MAX = 400             # (a page of thousands of rules: each stays on its own – no slow grouping)
MIN_SHAPE = 2.0
last_route = "changed"           # "changed" | "covered" – how the last scan change was made


@dataclass
class ShapeItem:
    page: int
    rect: tuple
    parts: tuple                 # the boxes of its paths in the page's own content
    forms: tuple = ()            # the boxes of the forms (groups of commands) in it
    kind: str = "drawing"        # drawing | background | shadow | line (Phase 94)
    colour: str = ""             # its main colour (#rrggbb), for its name in the list
    inner: tuple = ()            # Phase 94: boxes of drawings inside a group that also holds text or pictures


@dataclass
class ScanPicture:
    page: int
    rect: tuple                  # unrotated page coordinates, like every other item
    auto: bool = True            # found by the app (False: an area dragged with the mouse)
    thing: object = field(default=None, compare=False, repr=False)     # Phase 133A: a stamp, seal, emblem or solid
    scale: float = field(default=1.0, compare=False, repr=False)       # drawing (scan_objects.Thing), pixels per point


@dataclass
class CurveText:
    """Phase 133A: the row of a curved or slanted text in the "On this page" list – under the stamp, seal or ribbon it is on.
    Picking it opens the text itself (`block`, a pdf_edit.TextBlock)."""
    page: int
    rect: tuple
    block: object = field(compare=False, repr=False, default=None)


@dataclass
class ScanPaper:
    """2.43.1 (the owner: "user can select the background and press delete"): the paper of a scanned page. Delete
    makes it white (page_clean – the text and the photos stay); it can't be moved."""
    page: int
    rect: tuple


@dataclass
class AnnotItem:
    """Phase 103 (the owner's plan: "annotations and form fields as their own groups in the objects list, with
    Flatten into the page"): a comment, highlight, stamp, link note … (kind "comment") or a form field (kind
    "field") – things lying *on* the page, not in it. They can be selected, moved, deleted, or flattened (baked
    into the page, so every viewer shows them the same and nobody can change them any more)."""
    page: int
    rect: tuple
    xref: int
    kind: str = "comment"        # comment | field
    what: str = ""               # "Sticky note", "Highlight", "Stamp", "Text field" …
    text: str = ""               # its words or value (shortened)


ANNOT_NAMES = {"Text": "Sticky note", "FreeText": "Text box", "Highlight": "Highlight", "Underline": "Underline",
               "StrikeOut": "Strike-through", "Squiggly": "Squiggly line", "Stamp": "Stamp", "Ink": "Drawing",
               "Square": "Box", "Circle": "Circle", "Line": "Line", "Polygon": "Shape", "PolyLine": "Lines",
               "FileAttachment": "Attached file", "Caret": "Insert mark", "Redact": "Redaction mark",
               "Sound": "Sound"}
FIELD_NAMES = {"Text": "Text field", "CheckBox": "Tick box", "RadioButton": "Option", "ComboBox": "Drop-down",
               "ListBox": "List", "Button": "Button", "Signature": "Signature field"}


def annotations(doc: fitz.Document, pno: int) -> list[AnnotItem]:
    """The page's comments and form fields (links and pop-up windows aren't listed – they aren't drawn)."""
    page = doc[pno]
    out: list[AnnotItem] = []
    try:
        for a in page.annots():
            kind = a.type[1]
            if kind in ("Popup", "Link", "Widget"):
                continue
            words = (a.info.get("content") or "").strip()
            if kind == "Stamp" and not words:
                words = (a.info.get("name") or "").strip()
            out.append(AnnotItem(pno, tuple(a.rect), a.xref, "comment", ANNOT_NAMES.get(kind, kind),
                                 " ".join(words.split())[:40]))
        for w in page.widgets():
            val = w.field_value
            val = "" if val in (None, False, "Off") else ("ticked" if val is True else str(val))
            out.append(AnnotItem(pno, tuple(w.rect), w.xref, "field",
                                 FIELD_NAMES.get(w.field_type_string, "Field"),
                                 " ".join(f"{w.field_name or ''}{': ' + val if val else ''}".split())[:40]))
    except Exception:  # noqa: BLE001 - a damaged comment: the rest of the page still works
        pass
    return out


def _annot(page: fitz.Page, item: AnnotItem):
    """(The page is passed in and kept by the caller: a comment taken from a page that is gone is unusable.)"""
    if item.kind == "field":
        return next((w for w in page.widgets() if w.xref == item.xref), None)
    return next((a for a in page.annots() if a.xref == item.xref), None)


def flatten(doc: fitz.Document, kind: str) -> int:
    """Bake every comment (`kind` "comment") or every form field ("field") of the PDF into its pages. Returns how
    many were flattened."""
    n = sum(1 for p in doc for a in annotations(doc, p.number) if a.kind == kind)
    if n:
        doc.bake(annots=kind == "comment", widgets=kind == "field")
        forget(doc)
    return n


def is_object(item) -> bool:
    from .pdf_edit import ImageItem
    return isinstance(item, (ImageItem, ShapeItem, ScanPicture, ScanPaper, AnnotItem, TableItem))


def label(item) -> str:
    """Its name in the "Objects on this page" list."""
    from .pdf_edit import ImageItem, TextBlock
    if isinstance(item, CurveText):
        t = " ".join(item.block.text.split())
        return f"↳ Text: {t[:34]}{'…' if len(t) > 34 else ''}" if t else "↳ Text – couldn't be read, type it"
    if isinstance(item, TextBlock):
        t = " ".join(item.text.split())
        if item.unsure:                                      # Phase 133A: said on the item, never made up
            return "Text on a curve – couldn't be read"
        return f"Text: {t[:38]}{'…' if len(t) > 38 else ''}"
    if isinstance(item, ImageItem):
        return item.name or f"Picture {item.width} × {item.height}" + (" (inline)" if item.inline >= 0 else "")
    if isinstance(item, ShapeItem):
        if item.kind == "background":
            return f"Page background {_colour_name(item.colour)}".strip()
        if item.kind == "shadow":
            return "Shadow / see-through box"
        if item.kind == "line":
            n = len(item.parts) or 1
            return "Line" if n == 1 else "Table lines" if n >= 4 else f"Lines ({n})"
        return "Drawing" + (f" {_colour_name(item.colour)}" if item.colour else "")
    if isinstance(item, ScanPicture):
        if item.thing is not None:
            if item.thing.exact:
                return item.thing.name
            if item.thing.kind == "part":
                return f"{item.thing.name} in the scan"
            return "Drawing in the scan" if item.thing.kind == "solid" else "Stamp, seal or emblem"
        return "Photo in the scan" if item.auto else "Area of the scan"
    if isinstance(item, ScanPaper):
        return "Paper – the scan's background"
    if isinstance(item, AnnotItem):
        return item.what + (f": {item.text}" if item.text else "")
    if isinstance(item, TableItem):
        return f"Table {item.rows} × {item.cols}" + (f" – {item.doubts} to check" if item.doubts else "")
    return "?"


def _keep_place(doc: fitz.Document, item, xref: int, copy: bool = False) -> None:
    """A part lifted out of a scan stays in its group, with its name (31 Dec 2026)."""
    if _exact(item) and xref:
        from . import page_tree
        page_tree.lifted(doc, item, xref, copy)


def lifted_name(item) -> str:
    """What a thing is called once it is taken out of the scan: the same as before, without "in the scan"."""
    return label(item).replace(" in the scan", "").replace(" of the scan", "") if isinstance(item, ScanPicture) else ""


def _colour_name(c: str) -> str:
    if not c or len(c) != 7:
        return ""
    r, g, b = (int(c[i:i + 2], 16) for i in (1, 3, 5))
    if max(r, g, b) - min(r, g, b) < 24:
        return "(grey)" if max(r, g, b) < 235 else "(white)"
    hue = max((r, "red"), (g, "green"), (b, "blue"))[1]
    if r > 180 and g > 150 and b < 120:
        hue = "yellow"
    return f"({hue})"


def _hex(c) -> str:
    if not c:
        return ""
    return "#" + "".join(f"{max(0, min(255, round(v * 255))):02x}" for v in c[:3])


# ------------------------------------------------------------------ cache
def _page_key(page: fitz.Page) -> bytes:
    from .pdf_edit import page_key                       # (Phase 69: cheap – no picture decoded)
    return page_key(page)


def _cache(doc) -> dict:
    c = getattr(doc, "_udp_objects", None)
    if c is None:
        c = {}
        try:
            doc._udp_objects = c
        except AttributeError:
            pass
    return c


def forget(doc) -> None:
    try:
        doc._udp_objects = {}
    except AttributeError:
        pass


# ------------------------------------------------------------------ drawings
def shapes(doc: fitz.Document, pno: int) -> list[ShapeItem]:
    page = doc[pno]
    key = ("shapes", pno, _page_key(page))
    cache = _cache(doc)
    if key in cache:
        return cache[key]
    from .pdf_edit import _outside_tables
    out = _outside_tables(doc, pno, _find_shapes(doc, pno))
    cache[key] = out
    return out


def _find_shapes(doc: fitz.Document, pno: int) -> list[ShapeItem]:
    page = doc[pno]
    content = ps.read(page, clean=False)
    if content is None:
        return []
    area = abs(page.rect)
    looks = {}
    try:
        from .pdf_edit import drawings_of
        for i, d in enumerate(drawings_of(doc, pno)):
            looks.setdefault(tuple(round(v) for v in d["rect"]), d)
            looks[("all", i)] = d
    except Exception:  # noqa: BLE001
        pass

    def look(r):
        d = looks.get(tuple(round(v) for v in r))
        return d or {}

    out: list[ShapeItem] = []
    units = []                                          # (rect, path or None, form or None)
    rules = []                                          # Phase 94: lines, frames and table borders (rect, path)
    for p in content.paths:
        r = fitz.Rect(p.rect) & page.rect
        if r.is_empty and not (p.rect.width < 0.01 or p.rect.height < 0.01):
            continue
        d = look(p.rect)
        filled = p.op not in ("S", "s")
        fill = d.get("fill")
        # Phase 94 (the owner: a web page saved as PDF – a "picture" covering the page couldn't be deleted): a box
        # painted through a soft mask or almost see-through is a shadow – a thing of its own, picked last
        if filled and (p.soft or p.alpha < SEE_THROUGH):
            if not r.is_empty:
                out.append(ShapeItem(pno, tuple(r), (tuple(p.rect),), (), "shadow", _hex(fill)))
            continue
        white = filled and fill is not None and min(fill[:3]) > 0.94 and not d.get("color")
        if filled and abs(fitz.Rect(p.rect) & page.rect) >= 0.85 * area:
            if fill is not None and min(fill[:3]) <= 0.94:
                out.append(ShapeItem(pno, tuple(page.rect & p.rect), (tuple(p.rect),), (), "background", _hex(fill)))
            continue
        if white:
            continue
        thin = p.rect.width < 1.6 or p.rect.height < 1.6
        # Phase 94 (the owner: "the line below Smart Summary can't be selected"): rules, frames and table borders
        # were left out so a click in a table cell didn't pick up the table's grid. They are things you can select
        # now – but only by clicking on the line itself (see hit), and the lines that touch are one thing.
        if thin and p.straight:
            rules.append((fitz.Rect(p.rect), p, _hex(fill or d.get("color"))))
            continue
        if not filled and p.only_rects:
            rules.append((fitz.Rect(p.rect), p, _hex(d.get("color"))))
            continue
        if not filled and p.straight and not p.curved and d.get("items") and \
                all(it[0] == "re" or (it[0] == "l" and (abs(it[1].x - it[2].x) < 0.5 or abs(it[1].y - it[2].y) < 0.5))
                    for it in d["items"]):
            rules.append((fitz.Rect(p.rect), p, _hex(d.get("color"))))
            continue
        units.append((fitz.Rect(p.rect), p, None, _hex(fill or d.get("color"))))
    out += _line_groups(pno, rules, page.rect)
    mixed = []                                          # Phase 94: groups holding text / pictures and drawings
    for f in content.forms:
        r = fitz.Rect(f.rect) & page.rect
        if not (f.ours or ps.only_drawings(doc, f.xref)):
            if not r.is_empty:
                mixed.append(fitz.Rect(f.rect))
            continue                                    # it holds text or pictures too
        if r.is_empty or (abs(r) > 0.6 * area and not f.ours):
            continue                                    # a whole page in one group: not one drawing
        tight = fitz.Rect()                             # what it really draws (its box has room for line widths)
        tint = ""
        for key, d in looks.items():
            if key[0] != "all":
                continue
            dr = fitz.Rect(d["rect"])
            if fitz.Rect(f.rect).contains(dr) and not dr.is_empty:
                tight |= dr
                tint = tint or _hex(d.get("fill") or d.get("color"))
        fr = fitz.Rect(f.rect)
        if f.ours and (fr.width < 12 or fr.height < 12) and (tight.is_empty or min(tight.width, tight.height) < 1.6):
            # Phase 94: a line the editor moved or pasted (its group's box has room for the line's width) – still a
            # line: picked on the line itself, named "Line"
            m = 4.0
            line = fitz.Rect(fr.x0 + m, fr.y0 + m, fr.x1 - m, fr.y1 - m) if tight.is_empty else tight
            if line.x1 < line.x0:
                line.x0 = line.x1 = (fr.x0 + fr.x1) / 2
            if line.y1 < line.y0:
                line.y0 = line.y1 = (fr.y0 + fr.y1) / 2
            out.append(ShapeItem(pno, tuple(line), (), (tuple(f.rect),), "line", tint))
            continue
        units.append((tight if not tight.is_empty else fitz.Rect(f.rect), None, f, tint))
    # Phase 94 (the owner: "every layer should be selectable"): the drawings inside a group that also holds text
    # or pictures – a web page printed as PDF puts whole sections in one – were not listed at all. They are
    # things of their own now (deleting one clears just its box: clear_area).
    if mixed:
        own = {tuple(round(v) for v in p.rect) for p in content.paths}
        for key, d in looks.items():
            if key[0] != "all":
                continue
            dr = fitz.Rect(d["rect"])
            if dr.is_empty and not (dr.width < 0.01 or dr.height < 0.01):
                continue
            if tuple(round(v) for v in dr) in own or not any(m.contains(dr) for m in mixed) or \
                    any(fitz.Rect(f.rect).contains(dr) for f in content.forms
                        if f.ours or fitz.Rect(f.rect) not in mixed):
                continue                                # (the page's own, or a drawing-only group's)
            fill = d.get("fill")
            if (d.get("fill_opacity") or 1) < SEE_THROUGH and fill is not None:
                continue                                # (a shadow inside a group: left alone)
            if fill is not None and min(fill[:3]) > 0.94 and not d.get("color"):
                continue                                # (white: shows nothing)
            if abs(dr & page.rect) >= 0.85 * area:
                continue
            units.append((dr, None, None, _hex(fill or d.get("color")), True))
    # the drawings close to each other are one drawing (forms the editor placed stay on their own)
    n = len(units)
    parent = list(range(n))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    # Phase 72: plain numbers in a grid of cells – only drawings sharing a cell are compared (it was every pair
    # side by side across the page through PyMuPDF's Rect: 3–5 s per change on a page of 3,000 drawn shapes)
    g = SHAPE_GAP
    grown = [(u[0].x0 - g, u[0].y0 - g, u[0].x1 + g, u[0].y1 + g) for u in units]
    cell = max(24.0, (abs(page.rect) / max(1, n)) ** 0.5 * 2)
    buckets: dict[tuple, list[int]] = {}
    for i, (x0, y0, x1, y1) in enumerate(grown):
        if units[i][2] is not None and units[i][2].ours:
            continue                                    # (the editor's own drawings stay on their own)
        cx0, cy0, cx1, cy1 = int(x0 // cell), int(y0 // cell), int(x1 // cell), int(y1 // cell)
        if (cx1 - cx0 + 1) * (cy1 - cy0 + 1) > 400:     # a huge one (rare): compared with every drawing
            buckets.setdefault(("big",), []).append(i)
            continue
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                buckets.setdefault((cx, cy), []).append(i)
    big = buckets.pop(("big",), [])

    def touch(i, j):
        a, b = grown[i], grown[j]
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3] and \
            a[0] < a[2] and a[1] < a[3] and b[0] < b[2] and b[1] < b[3]           # (= PyMuPDF's intersects)
    for members in buckets.values():
        for k, i in enumerate(members):
            ri = root(i)
            x0, y0, x1, y1 = grown[i]
            if not (x0 < x1 and y0 < y1):
                continue
            for j in members[k + 1:]:                   # (Phase 128: the same test written out – a map with 15,000
                b = grown[j]                            #  shapes asks it millions of times)
                if x0 < b[2] and b[0] < x1 and y0 < b[3] and b[1] < y1 and b[0] < b[2] and b[1] < b[3]:
                    rj = parent[j]
                    if rj != ri:
                        rj = root(j)
                        if rj != ri:
                            parent[ri] = rj
                            ri = rj
    others = [i for i in range(n) if not (units[i][2] is not None and units[i][2].ours)]
    for i in big:
        for j in others:
            if i != j and root(i) != root(j) and touch(i, j):
                parent[root(i)] = root(j)
    groups: dict[int, list] = {}
    for i in range(n):
        groups.setdefault(root(i), []).append(units[i])
    for g in groups.values():
        r = fitz.Rect()
        for u in g:
            r |= u[0]
        if r.width < MIN_SHAPE and r.height < MIN_SHAPE:
            continue
        colours = [u[3] for u in g if u[3]]
        out.append(ShapeItem(pno, tuple(r), tuple(tuple(u[0]) for u in g if u[1] is not None),
                             tuple(tuple(u[2].rect) for u in g if u[2] is not None), "drawing",
                             max(set(colours), key=colours.count) if colours else "",
                             tuple(tuple(u[0]) for u in g if len(u) > 4)))
    return out


def _line_groups(pno: int, rules: list, page_rect) -> list[ShapeItem]:
    """Lines and frames that touch (a table's borders) are one thing; a line on its own is one thing."""
    n = len(rules)
    if not n:
        return []
    parent = list(range(n))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    if n <= LINE_GROUP_MAX:
        g = 1.0
        grown = [(r.x0 - g, r.y0 - g, r.x1 + g, r.y1 + g) for r, _p, _c in rules]
        order = sorted(range(n), key=lambda i: grown[i][0])
        for k, i in enumerate(order):                   # (sweep along x: only boxes that can touch are compared)
            a = grown[i]
            for j in order[k + 1:]:
                b = grown[j]
                if b[0] > a[2]:
                    break
                if a[1] <= b[3] and b[1] <= a[3] and root(i) != root(j):
                    parent[root(i)] = root(j)
    groups: dict[int, list] = {}
    for i in range(n):
        groups.setdefault(root(i), []).append(rules[i])
    out = []
    for g_ in groups.values():
        box = fitz.Rect(min(r.x0 for r, _p, _c in g_), min(r.y0 for r, _p, _c in g_),   # (by hand: PyMuPDF's
                        max(r.x1 for r, _p, _c in g_), max(r.y1 for r, _p, _c in g_))   # "|" skips flat boxes)
        pr_ = fitz.Rect(page_rect) + (-2, -2, 2, 2)     # (clamped by hand: a line has no height, and PyMuPDF's
        box = fitz.Rect(max(box.x0, pr_.x0), max(box.y0, pr_.y0),     # "&" makes such a box empty)
                        min(box.x1, pr_.x1), min(box.y1, pr_.y1))
        if box.x1 < box.x0 or box.y1 < box.y0:
            continue
        colours = [c for _r, _p, c in g_ if c]
        out.append(ShapeItem(pno, tuple(box), tuple(tuple(r) for r, _p, _c in g_), (), "line",
                             max(set(colours), key=colours.count) if colours else ""))
    return out


def near_line(item: ShapeItem, x: float, y: float, reach: float = LINE_REACH) -> bool:
    """Phase 94: the point is on one of the item's lines (not inside a frame – a click in a table cell is for
    the text there)."""
    for part in item.parts or (item.rect,):
        r = fitz.Rect(part)
        if not (r.x0 - reach <= x <= r.x1 + reach and r.y0 - reach <= y <= r.y1 + reach):
            continue
        if r.width <= 2 * reach or r.height <= 2 * reach:
            return True                                 # (a thin line)
        if not (r.x0 + reach < x < r.x1 - reach and r.y0 + reach < y < r.y1 - reach):
            return True                                 # (on a frame's edge, not inside it)
    return False


def _content_for(page: fitz.Page, item: ShapeItem):
    content = ps.read(page, clean=True)
    if content is None:
        raise ValueError("This page's drawing commands can't be changed safely")
    paths = ps.match(content.paths, item.parts)
    forms = ps.match(content.forms, item.forms)
    if paths is None or forms is None:
        raise ValueError("This drawing is part of a group with other things, so it can't be changed on its own")
    return content, paths, forms


def remove_shape(doc: fitz.Document, item: ShapeItem) -> None:
    page = doc[item.page]
    if item.parts or item.forms:
        content, paths, forms = _content_for(page, item)
        ps.change(page, content, hide=paths, drop=forms)
    for r in item.inner:                                # (Phase 94: inside a group – just its box is cleared)
        clear_area(doc, item.page, r, pictures=False, drawings=True)
    forget(doc)


def _shape_pdf(doc: fitz.Document, item: ShapeItem) -> fitz.Document:
    """A one-page copy of the page with only this drawing on it (its own commands – nothing redrawn)."""
    tmp = fitz.open()
    try:
        tmp.insert_pdf(doc, from_page=item.page, to_page=item.page)
        tp = tmp[0]
        tp.set_rotation(0)
        tp.add_redact_annot(tp.rect, fill=False)       # text and pictures out – the drawings stay
        tp.apply_redactions(images=fitz.PDF_REDACT_IMAGE_REMOVE, graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                            text=fitz.PDF_REDACT_TEXT_REMOVE)
        try:
            content, paths, forms = _content_for(tp, item)
            loose = bool(item.inner)
        except ValueError:                              # Phase 94: inside a group – see below
            content, paths, forms, loose = ps.read(tp, clean=True), [], [], True
        if content is None:
            raise ValueError("This page's drawing commands can't be changed safely")
        keep_p = {p.start for p in paths}
        keep_f = {f.start for f in forms}
        if not loose:
            ps.change(tp, content, hide=[p for p in content.paths if p.start not in keep_p],
                      drop=[f for f in content.forms if f.start not in keep_f] + list(content.inline))
        else:
            # Phase 94: a drawing inside a group that also holds other things – the page's own other paths are
            # hidden, the groups stay, and every drawing lying completely outside its box is removed (what is
            # left inside the box is what you selected; the copy is cut to the box when it is placed)
            ps.change(tp, content, hide=[p for p in content.paths if p.start not in keep_p],
                      drop=list(content.inline))
            box = fitz.Rect(item.rect) + (-1, -1, 1, 1)
            big = fitz.Rect(tp.rect) + (-50, -50, 50, 50)
            for band in (fitz.Rect(big.x0, big.y0, big.x1, box.y0), fitz.Rect(big.x0, box.y1, big.x1, big.y1),
                         fitz.Rect(big.x0, box.y0, box.x0, box.y1), fitz.Rect(box.x1, box.y0, big.x1, box.y1)):
                if not band.is_empty:
                    tp.add_redact_annot(band, fill=False)
            tp.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED, text=fitz.PDF_REDACT_TEXT_NONE)
    except Exception:
        tmp.close()
        raise
    return tmp


def _show_shape(doc: fitz.Document, pno: int, tmp: fitz.Document, src, new_rect, overlay: bool = True,
                flip: str = "") -> None:
    """Show the drawing of `tmp` (at `src` there) in `new_rect` of page `pno`, as one group. Phase 72:
    `overlay` False – under everything else on the page (Send to back); `flip` "h" / "v" – mirrored in its box."""
    page = doc[pno]
    src = fitz.Rect(src)
    dst = fitz.Rect(new_rect)
    sx = dst.width / src.width if src.width >= 1 else 1.0      # (Phase 94: a line has no height – it keeps it)
    sy = dst.height / src.height if src.height >= 1 else 1.0
    m = 4.0                                             # (room for line widths around the shapes)
    clip = src + (-m, -m, m, m)
    target = fitz.Rect(dst.x0 - m * sx, dst.y0 - m * sy, dst.x1 + m * sx, dst.y1 + m * sy)
    rot = page.rotation
    before = {x[0] for x in page.get_xobjects()}
    if rot:
        page.set_rotation(0)
    try:
        page.show_pdf_page(target, tmp, 0, clip=clip, keep_proportion=False, overlay=overlay)
    finally:
        if rot:
            page.set_rotation(rot)
    for x in page.get_xobjects():                      # the group the page itself shows: one drawing from now on
        if x[0] not in before and not x[2]:
            ps.mark_ours(doc, x[0])
            if flip:
                _flip_form(doc, page, x[0], dst, flip)


def _flip_form(doc: fitz.Document, page: fitz.Page, xref: int, box, how: str) -> None:
    """Phase 72: a placed drawing (a form) mirrored inside its box – its /Matrix followed by a mirror about the
    box's centre (in the page's own PDF coordinates), so it stays lines and fills, nothing becomes pixels."""
    import re as _re
    kind, val = doc.xref_get_key(xref, "Matrix")
    m = [float(v) for v in _re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", val)] if kind == "array" else []
    m = fitz.Matrix(*m) if len(m) == 6 else fitz.Matrix(1, 0, 0, 1, 0, 0)
    b = fitz.Rect(box)
    c = fitz.Point((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2) * ~page.transformation_matrix   # (PDF coordinates)
    mirror = fitz.Matrix(-1, 0, 0, 1, 2 * c.x, 0) if how == "h" else fitz.Matrix(1, 0, 0, -1, 0, 2 * c.y)
    n = m * mirror
    doc.xref_set_key(xref, "Matrix", f"[{n.a:g} {n.b:g} {n.c:g} {n.d:g} {n.e:g} {n.f:g}]")


def _place_shape(doc: fitz.Document, item: ShapeItem, new_rect, overlay: bool = True, flip: str = "") -> None:
    """The drawing's own commands (nothing else of the page) placed into `new_rect` as one group."""
    tmp = _shape_pdf(doc, item)
    try:
        _show_shape(doc, item.page, tmp, item.rect, new_rect, overlay, flip)
    finally:
        tmp.close()


def move_shape(doc: fitz.Document, item: ShapeItem, new_rect, overlay: bool = True, flip: str = "") -> None:
    """Phase 94: the drawing is copied first, then taken away, then placed – so a drawing inside a group (whose
    old place is cleared by its box) never clears its own new copy."""
    tmp = _shape_pdf(doc, item)                        # (refused before anything changes)
    try:
        try:
            remove_shape(doc, item)
        except ValueError:
            for part in (item.parts or (item.rect,)) + tuple(item.forms):
                clear_area(doc, item.page, part, pictures=False, drawings=True)
        _show_shape(doc, item.page, tmp, item.rect, new_rect, overlay, flip)
    finally:
        tmp.close()
    forget(doc)


def copy_shape(doc: fitz.Document, item: ShapeItem, new_rect) -> None:
    _place_shape(doc, item, new_rect)
    forget(doc)


# ------------------------------------------------------------------ photos inside a scan
def _np():
    import numpy as np
    return np


def _cv2():
    try:
        import cv2
        return cv2
    except Exception:  # noqa: BLE001
        return None


def scan_base(doc: fitz.Document, pno: int):
    """The picture a scanned page consists of: (its info dict, its box) – or None."""
    from .pdf_edit import memo
    return memo(doc, "scan base", pno, lambda: _find_scan_base(doc, pno))


def _find_scan_base(doc: fitz.Document, pno: int):
    from . import scan_edit
    page = doc[pno]
    try:
        if not (scan_edit.is_scanned_page(doc, pno) or scan_edit.has_lines(doc, pno)):
            return None
    except Exception:  # noqa: BLE001
        return None
    area = abs(page.rect)
    best = None
    from .pdf_edit import image_infos
    for info in image_infos(doc, pno):
        r = fitz.Rect(info.get("bbox") or (0, 0, 0, 0)) & page.rect
        if abs(r) > 0.45 * area and (best is None or abs(r) > abs(best[1])):
            best = (info, r)
    return best


def scan_pictures(doc: fitz.Document, pno: int) -> list[ScanPicture]:
    """The pictures, stamps, frames … of a scanned page. Phase 140: while the search runs in the background
    (`search_scan`), what is known so far is given inside `softly()`; everywhere else this waits for the search."""
    key, cache = _scan_key(doc, pno), _cache(doc)
    if key in cache:
        return cache[key]
    job = _searches(doc).get(key)
    if job is not None:
        if _soft:
            return list(job.left)                       # (30 Dec: what was there before a move and still is)
        job.begin()
        job.done.wait()
        out = job.out
    else:
        out = _find_scan_pictures(doc, pno)
    cache[key] = out
    return out


def _find_scan_pictures(doc: fitz.Document, pno: int) -> list[ScanPicture]:
    try:
        src = _scan_source(doc, pno)
        return _scan_things(src) if src is not None else []
    except Exception:  # noqa: BLE001
        return []


# ---- Phase 140 (freezes.log: 19 stops of 1.0–1.5 s on 26 Dec, each while a scanned page was looked through): the page is
# drawn once on the window's thread (MuPDF works on one thread only); the search itself, OpenCV and NumPy on that
# picture, runs in a thread of its own.
_soft = 0


class _Search:
    def __init__(self):
        import threading
        self.done = threading.Event()
        self.out: list = []
        self.left: list = []                            # 30 Dec 2026: things known from before the last change
        self.begin = lambda *_a: None                   # draws the page and starts the search (once)


def _scan_key(doc: fitz.Document, pno: int) -> tuple:
    return "scan", pno, _page_key(doc[pno])


def _searches(doc) -> dict:
    s = getattr(doc, "_udp_searches", None)
    if s is None:
        s = {}
        try:
            doc._udp_searches = s
        except AttributeError:
            pass
    return s


@contextlib.contextmanager
def softly():
    """Inside: a scan that is still being looked through gives what is known so far – nothing waits (the pointer moving,
    the list, a click). Only for the window's thread."""
    global _soft
    _soft += 1
    try:
        yield
    finally:
        _soft -= 1


def searching(doc: fitz.Document, pno: int) -> bool:
    """This page's search is running, and nobody has its result yet."""
    s = getattr(doc, "_udp_searches", None)
    return bool(s) and _scan_key(doc, pno) in s


def _state_key(doc: fitz.Document, pno: int) -> bytes:
    """What a page shows, by its contents alone: the same after Undo as it was before the change (_scan_key isn't)."""
    import hashlib
    h = hashlib.blake2b(digest_size=16)
    page = doc[pno]
    h.update(f"{pno} {tuple(page.rect)} {page.rotation}".encode())
    for c in page.get_contents():
        h.update(b" ".join((doc.xref_stream(c) or b"").split()))
    for img in page.get_images(full=True):
        h.update(f"{img[2]} {img[3]} {img[7]}".encode())
        h.update(doc.xref_stream_raw(img[0]) or b"")
    return h.digest()


def _still_there(src: dict, item: ScanPicture) -> bool:
    """A thing found before a change: its ink is where it was."""
    np, cv2 = _np(), _cv2()
    t = item.thing
    if _exact(item):
        return _exact_there(src, item)
    if t is None or abs(item.scale - src["z"]) > 1e-6:
        return False
    x0, y0, x1, y1 = (int(v) for v in t.box)
    part = src["rgb"][max(0, y0):y1, max(0, x0):x1]
    if x0 < 0 or y0 < 0 or part.shape[:2] != t.mask.shape or not t.mask.any():
        return False
    gray = cv2.cvtColor(np.ascontiguousarray(src["rgb"]), cv2.COLOR_RGB2GRAY)
    paper = float(np.percentile(gray, 90))
    ink = np.abs(part.astype(np.int16) - np.median(src["rgb"][gray > paper - 12], axis=0)).max(axis=2) > 24
    return float(ink[t.mask > 0].mean()) > 0.8


def _exact_there(src: dict, item: ScanPicture) -> bool:
    np = _np()
    if src.get("full") is None:
        return False
    img, to_px, _bare = src["full"]
    t, k = item.thing, to_px.a / item.scale
    ys, xs = np.nonzero(t.mask)
    if not len(ys):
        return False
    step = max(1, len(ys) // 3000)
    x = np.round((xs[::step] + t.box[0] - t.at[0]) * k + to_px.e).astype(int)
    y = np.round((ys[::step] + t.box[1] - t.at[1]) * k + to_px.f).astype(int)
    ok = (x >= 0) & (y >= 0) & (x < img.shape[1]) & (y < img.shape[0])
    if ok.mean() < 0.98:
        return False
    if "light" not in src:
        some = img[::9, ::9].reshape(-1, 3).astype(np.int16)
        lum = some.sum(axis=1)
        src["light"] = np.median(some[lum >= np.percentile(lum, 70)], axis=0)
    return float((np.abs(img[y[ok], x[ok]].astype(np.int16) - src["light"]).max(axis=1) > 12).mean()) > 0.7


def _still_all(known: dict | None, src: dict, pno: int) -> list | None:
    """31 Dec 2026: after a change of the page (a text edited, a picture added) its parts are still what they were: they are
    looked at, not searched again – the tree stays as it is. None: too much is different, everything is looked for anew."""
    read, parts = (known or {}).get(("parts", pno), (None, []))
    if not parts or read != src["read"] or not any(_exact(o) for o in parts):
        return None
    here = [o for o in parts if o.thing is None or _still_there(src, o)]
    return here if len(here) >= 0.8 * len(parts) else None


def _with_left(out: list, src: dict, left: list) -> list:
    """The search's result and what is still there from before: a move of one thing doesn't make others disappear from the list
    (it went 18 → 16 → 17)."""
    more = []
    for o in left:
        r = fitz.Rect(o.rect)
        if not any((fitz.Rect(n.rect) & r).get_area() > 0.5 * max(r.get_area(), fitz.Rect(n.rect).get_area(), 1e-6) for n in out) \
                and _still_there(src, o):
            more.append(o)
    return more + out


def search_scan(doc: fitz.Document, pno: int, run, found, later=None, known: dict | None = None, left=()) -> bool:
    """Look through a scanned page in the background. `run(fn, done)` runs fn in a thread and calls done(result) on the
    window's thread afterwards; `found(pno)` is called then. `later(fn)` calls fn in the window's next free moment (the page
    is on the screen before it is drawn again for the search). False: nothing to look for (no scan, or known already)."""
    key, cache = _scan_key(doc, pno), _cache(doc)
    if key in cache:
        return False
    if key in _searches(doc):
        return True
    if _cv2() is None or scan_base(doc, pno) is None:
        cache[key] = []
        return False
    state = None
    if known is not None:                               # 30 Dec 2026: a page as it was before (Undo, Redo): known at once
        try:
            state = _state_key(doc, pno)
        except Exception:  # noqa: BLE001
            state = None
        if state is not None and state in known:
            cache[key] = known[state] = known.pop(state)
            _remember_parts(doc, pno, known, cache[key])
            return False
        rest = [o for o in left if o.page == pno]
        read, had = known.get(("parts", pno), (None, []))
        if rest and had and read == _is_read(doc, pno) and all(any(o is h for h in had) for o in rest) and \
                all(_exact(o) or o.thing is None for o in rest):
            cache[key] = rest                           # (31 Dec 2026: only the moved thing left the scan: nothing to look for)
            _remember_parts(doc, pno, known, rest)
            if state is not None:
                known[state] = rest
            return False
    job = _Search()
    job.left = [o for o in left if o.page == pno]
    mine = _searches(doc)
    mine[key] = job
    src: list = []

    def work():
        try:
            job.out = []
            if src:
                same = _still_all(known, src[0], pno)
                job.out = same if same is not None else _scan_things(src[0]) if src[0].get("full") is not None and \
                    not src[0]["turned"] else _with_left(_scan_things(src[0]), src[0], job.left)
        except Exception:  # noqa: BLE001 – (as before: a page that can't be looked through has no such things)
            job.out = []
        finally:
            job.done.set()

    def done(_r=None):
        mine.pop(key, None)
        if doc.is_closed:
            return
        _cache(doc).setdefault(key, job.out)
        if known is not None:
            _remember_parts(doc, pno, known, job.out)
        if state is not None:
            known[state] = job.out
            while len(known) > 60:
                known.pop(next(iter(known)))
        kept = getattr(doc, "_udp_memo", None)             # (the page's list was made without them)
        if kept and pno in kept:
            kept[pno][1].pop("objects", None)
        found(pno)

    def begin(rest: bool = True):
        """`rest` False: only the first half now, the other in the window's next free moment (31 Dec 2026: the page drawn small and the
        scan's own pixels unpacked in one go held the window up for a quarter of a second on the owner's PC)."""
        if doc.is_closed or _scan_key(doc, pno) != key:              # (changed since: that state's search is another one)
            job.begin = lambda *_a: None
            mine.pop(key, None)
            job.done.set()
            return
        try:
            if not src:
                src.extend(s for s in [_scan_source(doc, pno, full=False)] if s is not None)
                if src and not rest and not src[0]["turned"]:
                    later(lambda: job.begin())
                    return
            if src:
                src[0]["full"] = None if src[0]["turned"] else _own_scan(doc[pno], scan_base(doc, pno))
        except Exception:  # noqa: BLE001
            pass
        job.begin = lambda *_a: None
        run(work, done)
    job.begin = begin
    if later is None:
        begin()
    else:
        later(lambda: job.begin(False))
    return True


def _is_read(doc, pno: int) -> bool:
    from . import scan_edit
    return scan_edit.has_lines(doc, pno)


def _remember_parts(doc, pno: int, known: dict, parts: list) -> None:
    known.pop(("parts", pno), None)
    known["parts", pno] = _is_read(doc, pno), parts


def _scan_source(doc: fitz.Document, pno: int, full: bool = True) -> dict | None:
    """Everything the search needs of the page: its picture, the boxes of its text, its other pictures."""
    if _cv2() is None:
        return None
    base = scan_base(doc, pno)
    if base is None:
        return None
    from . import scan_edit
    np = _np()
    page = doc[pno]
    disp_page = page.rect * page.rotation_matrix
    disp_page.normalize()
    z = min(3.0, 1100.0 / max(1.0, max(disp_page.width, disp_page.height)))
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csRGB)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    text_boxes = _ocr_boxes(doc, pno, z)
    own, over = [], []                                  # the other pictures, in the same pixels (`over`: without the parts
    from .pdf_edit import image_infos
    for info in image_infos(doc, pno):
        r = fitz.Rect(info.get("bbox") or (0, 0, 0, 0))
        if r.is_empty or (info.get("xref") and info["xref"] == base[0].get("xref") and r == fitz.Rect(base[0]["bbox"])):
            continue
        dr = r * page.rotation_matrix * fitz.Matrix(z, z)
        dr.normalize()
        own.append(tuple(dr))                           # that were lifted out of this very scan: it is looked at below them)
        if not info.get("xref") or doc.xref_get_key(info["xref"], "RangvoPart")[0] == "null":
            over.append(tuple(dr))
    boxes = []
    if not page.rotation:
        boxes = list(text_boxes) + [tuple(v * z for v in ln["rect"]) for ln in scan_edit.load(doc, pno) if not ln.get("path")]
        boxes += [tuple(v * z for v in ln["bbox"]) for b in page.get_text("dict", flags=0)["blocks"] for ln in b.get("lines", ())
                  if abs(ln["dir"][1]) < 0.02]                     # (text added or pasted on the scan is text, too)
    return {"pno": pno, "rgb": rgb, "z": z, "disp": fitz.Rect(disp_page), "back": fitz.Matrix(page.derotation_matrix),
            "turned": bool(page.rotation), "text": text_boxes, "own": own, "over": over, "boxes": boxes,
            "read": scan_edit.has_lines(doc, pno), "full": None if page.rotation or not full else _own_scan(page, base)}


def _own_scan(page: fitz.Page, base):
    """31 Dec 2026: the scan's own pixels, for scan_parts: (a copy of them, display coordinates → those pixels, whether they are the
    scan's alone, without what lies over it). None: they can't be
    had as they are (a scan of several pictures, turned or see-through) – then the page is drawn as large as the scan is."""
    from . import scan_edit
    np = _np()
    box = fitz.Rect(base[1])
    try:
        got = scan_edit._scan_picture(page, box + (1, 1, -1, -1), under=True)
        if got is not None:
            xref, pix, to_px = got
            img = scan_edit._pixels_now(xref, pix)
            return (np.repeat(img[:, :, None], 3, axis=2) if img.ndim == 2 else img[:, :, :3]), fitz.Matrix(to_px), True
        k = min(4.0, max(1.0, scan_edit.picture_zoom(page, box)), 3000.0 / max(box.width, box.height))
        pix = page.get_pixmap(matrix=fitz.Matrix(k, k), clip=box, alpha=False, colorspace=fitz.csRGB)
        a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3].reshape(pix.height, pix.width, 3)
        return a.copy(), fitz.Matrix(k, 0, 0, k, -pix.x, -pix.y), False
    except Exception:  # noqa: BLE001
        return None


def _scan_things(src: dict) -> list[ScanPicture]:
    """The search itself (any thread: nothing of the document is touched)."""
    np, cv2 = _np(), _cv2()
    pno, rgb, z, disp_page, back = src["pno"], src["rgb"], src["z"], src["disp"], src["back"]
    text_boxes, own = src["text"], src["own"]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    H, W = gray.shape
    paper = float(np.percentile(gray, 90))
    ink = float(np.percentile(gray, 3))
    if paper - ink < 40:                                # (Phase 133A: little on the page but a stamp)
        ink = float(np.percentile(gray, 0.2))
    if paper - ink < 40:
        return []                                       # an even picture all over (a photo page): no parts
    dark = gray < paper - 38
    colour = (hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 40)
    mask = (dark | colour).astype(np.uint8)
    k = max(3, int(0.012 * W))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    closed = cv2.morphologyEx(closed, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, _c = cv2.connectedComponentsWithStats(closed, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if w < 0.05 * W or h < 0.04 * H or w * h < 0.012 * W * H or w * h > 0.85 * W * H:
            continue
        sub = labels[y:y + h, x:x + w] == i
        raw = mask[y:y + h, x:x + w].astype(bool) & sub
        density = raw.sum() / max(1, sub.sum())
        g = gray[y:y + h, x:x + w][sub]
        mid = ((g > ink + 35) & (g < paper - 38)).mean()
        col = colour[y:y + h, x:x + w][sub].mean()
        fill = sub.mean()                                # a photo is a filled shape, text lines aren't
        photo = (density >= 0.42 and fill >= 0.6) or (mid >= 0.2 and density >= 0.25 and fill >= 0.55) or \
            (col >= 0.3 and fill >= 0.55)
        if not photo:
            continue
        box_px = (x, y, x + w, y + h)
        if any(_overlap(box_px, o) > 0.6 * w * h for o in own):
            continue                                    # a picture of its own lies there (a photo moved earlier)
        if text_boxes:
            covered = sum(_overlap(box_px, t) for t in text_boxes)
            if covered > 0.4 * w * h:
                continue
        # stroke test: text, even closed, has thin strokes – the share of mask pixels that survive a 5-px erosion
        er = cv2.erode(raw.astype(np.uint8), np.ones((5, 5), np.uint8)).sum() / max(1, raw.sum())
        if er < 0.25 and col < 0.3:
            continue
        pad = 1.0 / z
        disp = fitz.Rect(x / z - pad, y / z - pad, (x + w) / z + pad, (y + h) / z + pad) & disp_page
        unrot = disp * back
        unrot.normalize()
        out.append(ScanPicture(pno, tuple(unrot), True))
    # Phase 73: documents lying on the scanned sheet (ID cards, a ration card, receipts) – mostly printed text on a
    # tinted card, so the photo test above doesn't take them
    for (x0, y0, x1, y1) in _find_documents(rgb):
        if any(_overlap((x0, y0, x1, y1), o) > 0.5 * (x1 - x0) * (y1 - y0) for o in own):
            continue
        d = fitz.Rect(x0 / z, y0 / z, x1 / z, y1 / z) & disp_page
        unrot = d * back
        unrot.normalize()
        if any(_overlap(tuple(unrot), o.rect) > 0.5 * abs(unrot) for o in out):
            continue
        out.append(ScanPicture(pno, tuple(unrot), True))
    # 31 Dec 2026: every part with its exact edge, in groups and with a name (scan_parts)
    if src.get("full") is not None and not src["turned"]:
        got = _exact_parts(src, out)
        if got is not None:
            return got
    # Phase 133A: stamps, seals, emblems and solid drawings, each with its own outline
    from . import scan_objects
    seen = scan_objects.Seen(rgb)                       # (Phase 140: the paper is worked out once, not three times)
    things = scan_objects.find(rgb, text_boxes, seen)
    if not src["turned"]:
        photos = [scan_objects.Thing("photo", tuple(int(v * z) for v in o.rect),
                                     np.ones((max(1, int(o.rect[3] * z) - int(o.rect[1] * z)),
                                              max(1, int(o.rect[2] * z) - int(o.rect[0] * z))), bool)) for o in out]
        photos = [p for p in photos if p.box[0] >= 0 and p.box[1] >= 0 and p.box[2] <= W and p.box[3] <= H]
        things = scan_objects.parts(rgb, things + photos, src["boxes"], src["read"], seen) + things     # (these lie lowest)
    for t in things:
        x0, y0, x1, y1 = t.box
        if any(_overlap(t.box, o) > 0.5 * (x1 - x0) * (y1 - y0) for o in own):
            continue
        d = fitz.Rect(x0 / z, y0 / z, x1 / z, y1 / z) & disp_page
        unrot = d * back
        unrot.normalize()
        if t.kind != "part" and (t.kind == "solid" or not src["turned"]):           # (its outline says more than the box found above)
            out = [o for o in out if not (_overlap(tuple(unrot), o.rect) > 0.7 * abs(unrot) and
                                          _overlap(tuple(unrot), o.rect) > 0.7 * abs(fitz.Rect(o.rect)))]
        out.append(ScanPicture(pno, tuple(unrot), True, t, z))
    return out


def _exact_parts(src: dict, photos: list) -> list[ScanPicture] | None:
    """What scan_parts finds, as things of the page: (any thread). `photos`: the photo-like areas found before – one that lies in
    a part (the lion) is that part."""
    cv2 = _cv2()
    from . import scan_parts
    img, to_px, bare = src["full"]
    z = src["z"]
    k = min(1.0, scan_parts.MOST / max(img.shape[:2]))
    pic = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img
    sx, sy = to_px.a * k, to_px.d * k                       # pixels of `pic` per point
    if abs(sx - sy) > 0.01 * sx:
        return None                                         # (stretched unevenly: the old way)

    def px(r):
        return (r[0] * sx + to_px.e * k, r[1] * sy + to_px.f * k, r[2] * sx + to_px.e * k, r[3] * sy + to_px.f * k)

    def lay(boxes):
        return [px(tuple(v / z for v in b)) for b in boxes]
    flat = [o for o in photos if _is_photo(src, o)]          # (photos and cards with straight edges stay whole boxes)
    things = scan_parts.find(pic, lay(src["boxes"]), src["read"], [px(o.rect) for o in flat] + lay(src["over" if bare else "own"]))
    if things is None:
        return None
    out = list(flat)
    for t in things:
        t.at = (to_px.e * k, to_px.f * k)
        x0, y0, x1, y1 = t.box
        r = fitz.Rect((x0 - t.at[0]) / sx, (y0 - t.at[1]) / sy, (x1 - t.at[0]) / sx, (y1 - t.at[1]) / sy)
        out.append(ScanPicture(src["pno"], tuple(r), True, t, sx))
    return out


def _is_photo(src: dict, o: ScanPicture) -> bool:
    """A photo or a card on the sheet: an upright box filled right to its edges – not a drawing with an outline of its own."""
    np = _np()
    z, rgb = src["z"], src["rgb"]
    x0, y0, x1, y1 = (int(round(v * z)) for v in o.rect)
    part = rgb[max(0, y0):y1, max(0, x0):x1].astype(np.int16)
    if part.shape[0] < 8 or part.shape[1] < 8:
        return False
    gray = rgb.reshape(-1, 3)[::7].astype(np.int16)
    light = gray.sum(axis=1)
    paper = np.median(gray[light >= np.percentile(light, 80)], axis=0)
    ink = np.abs(part - paper).max(axis=2) > 18
    m = max(2, round(0.03 * min(part.shape[:2])))
    rim = [ink[m:2 * m].mean(), ink[-2 * m:-m].mean(), ink[:, m:2 * m].mean(), ink[:, -2 * m:-m].mean()]
    return float(ink.mean()) > 0.72 and min(rim) > 0.6


DOC_MIN_AREA = 0.025           # Phase 73: a document on the sheet covers 2.5 – 85 % of it …
DOC_MAX_AREA = 0.85
DOC_MIN_SOLID = 0.6            # … and its own tint fills at least 60 % of its box (text paragraphs don't)


def _find_documents(rgb) -> list[tuple[int, int, int, int]]:
    """Rectangles whose colour differs from the paper all over (pixels): a card, a coloured form, a receipt on a
    white sheet. The paper colour is the lightest common colour; a box counts when its tint is solid and it is
    nearly rectangular – lines of text, however close, are mostly paper between the letters."""
    np, cv2 = _np(), _cv2()
    H, W = rgb.shape[:2]
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    L = lab[:, :, 0]
    light = lab[L >= np.percentile(L, 70)]
    if not len(light):
        return []
    paper = np.median(light.reshape(-1, 3), axis=0)
    dist = np.sqrt(((lab - paper) ** 2).sum(axis=2))
    tint = (dist > 14).astype(np.uint8)
    k = max(5, int(0.02 * max(H, W)))
    closed = cv2.morphologyEx(tint, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    closed = cv2.morphologyEx(closed, cv2.MORPH_OPEN, np.ones((k // 2 + 1, k // 2 + 1), np.uint8))
    contours, _h = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w * h < DOC_MIN_AREA * W * H or w * h > DOC_MAX_AREA * W * H or w < 0.08 * W or h < 0.05 * H:
            continue
        (_cx, _cy), (rw, rh), _a = cv2.minAreaRect(c)
        if cv2.contourArea(c) < 0.82 * max(1.0, rw * rh):
            continue                                    # not a rectangle (a blob of drawings, a torn edge)
        if tint[y:y + h, x:x + w].mean() < DOC_MIN_SOLID:
            continue                                    # text on paper: the gaps between letters are paper
        out.append((x, y, x + w, y + h))
    return out


def _overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _ocr_boxes(doc, pno, z) -> list:
    from . import scan_edit
    try:
        lines = scan_edit.load(doc, pno)
    except Exception:  # noqa: BLE001
        return []
    return [tuple(v * z for v in ln["rect"]) for ln in lines if not ln.get("path")]     # (a curved text is part of its seal)


def _disp(page: fitz.Page, rect) -> fitz.Rect:
    d = fitz.Rect(rect) * page.rotation_matrix
    d.normalize()
    return d


def _paper_around(rgb, x0, y0, x1, y1):
    """The paper colour around an area of a picture: the light pixels of a ring just outside it."""
    np = _np()
    H, W = rgb.shape[:2]
    ring = max(3, int(0.01 * max(H, W)))
    a0, b0, a1, b1 = max(0, x0 - ring), max(0, y0 - ring), min(W, x1 + ring), min(H, y1 + ring)
    box = rgb[b0:b1, a0:a1].reshape(-1, rgb.shape[2] if rgb.ndim == 3 else 1).astype(np.float32)
    keep = np.ones((b1 - b0, a1 - a0), bool)
    keep[y0 - b0:y1 - b0, x0 - a0:x1 - a0] = False
    px = box[keep.reshape(-1)]
    if not len(px):
        return np.array([255] * (rgb.shape[2] if rgb.ndim == 3 else 1), np.float32)
    lum = px.mean(axis=1)
    light = px[lum >= np.percentile(lum, 55)]
    return np.median(light, axis=0)


def change_pixels(doc: fitz.Document, pno: int, disp, fn, how: dict | None = None, under: bool = False) -> str:
    """Phase 133A: the pixels of a scan changed by `fn(img, to_px, width, height) -> img or None` (`to_px`: display
    coordinates → the pixels of `img`). In the scan's own picture when it can be changed in place – nothing of the old
    pixels stays in the file –, else a copy of the area is changed and only the pixels that differ are laid over it
    (see-through everywhere else, so its edge never shows). Returns "changed" / "covered" / "" (nothing to do).
    `how` (Phase 140b): told which of the two ways it is, and where. `under` (31 Dec 2026): what is meant lies in the scan itself –
    pictures over it (parts lifted before) don't matter."""
    global last_route
    np = _np()
    from . import scan_edit
    page = doc[pno]
    disp = fitz.Rect(disp) & _disp(page, page.rect)
    if disp.is_empty:
        return ""
    got = scan_edit._scan_picture(page, disp, under=under)
    if got is not None:
        xref, pix, to_px = got
        if how is not None:
            how.update(xref=xref, jpeg=scan_edit.jpeg_facts(doc, xref) if scan_edit.is_jpeg(doc, xref) else None)
        new = fn(scan_edit._pixels_now(xref, pix), to_px)
        if new is None:
            return ""
        scan_edit._keep_or_store(doc, xref, new)
        last_route = "changed"
        return last_route
    scan_edit.settle(doc)
    z = max(1.0, min(scan_edit.picture_zoom(page, disp * page.derotation_matrix), 6.0))
    ring = max(24.0, 0.6 * max(disp.width, disp.height))
    outer = (disp + (-ring, -ring, ring, ring)) & _disp(page, page.rect)
    around = np.ascontiguousarray(scan_edit._render(page, outer, z)[:, :, :3])
    ox, oy = math.floor(outer.x0 * z) / z, math.floor(outer.y0 * z) / z          # (where MuPDF's pixels start)
    if how is not None:
        how.update(at=(ox, oy, z))
    new = fn(around.copy(), fitz.Matrix(z, 0, 0, z, -ox * z, -oy * z))
    if new is None:
        return ""
    patch = _patch(around, new, (ox, oy, z))
    if patch is None:
        return ""
    scan_edit._put_picture(page, *patch)
    last_route = "covered"
    return last_route


def _patch(around, new, at):
    """What differs between two pictures of an area, to be laid over the page: (where, pixels, see-through layer), None when
    nothing does (any thread). Phase 140b: only the part that changed is looked at closely, not the whole area."""
    np, cv2 = _np(), _cv2()
    ox, oy, z = at
    H, W = around.shape[:2]
    raw = cv2.absdiff(np.ascontiguousarray(new), around)
    rows = np.flatnonzero(raw.reshape(H, -1).any(axis=1))
    if not len(rows):
        return None
    a, b = max(0, int(rows[0]) - 16), min(H, int(rows[-1]) + 17)
    cols = np.flatnonzero(raw[a:b].any(axis=(0, 2)))
    c, d = max(0, int(cols[0]) - 16), min(W, int(cols[-1]) + 17)
    diff = raw[a:b, c:d].any(axis=2)
    # (one solid piece with a little of the unchanged page round it – not single pixels: its edge can't show)
    disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    diff = cv2.dilate(cv2.morphologyEx(diff.astype(np.uint8), cv2.MORPH_CLOSE, disk), disk) > 0
    ys, xs = np.nonzero(diff)
    y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
    where = fitz.Rect(ox + (c + x0) / z, oy + (a + y0) / z, ox + (c + x1) / z, oy + (a + y1) / z)
    return (where, np.ascontiguousarray(new[a + y0:a + y1, c + x0:c + x1]),
            np.ascontiguousarray(diff[y0:y1, x0:x1].astype(np.uint8) * 255))


def _area_pixels(to_px, W: int, H: int, disp=None, stroke=None, width: float = 0.0):
    """The pixels of an area: a box (display coordinates), or everything a round brush `width` points wide went over."""
    np = _np()
    from . import scan_edit
    if stroke is None:
        return scan_edit._px(disp, to_px, W, H)
    m = np.zeros((H, W), np.uint8)
    pts = np.array([[(p[0] * to_px.a + to_px.e) * 16, (p[1] * to_px.d + to_px.f) * 16] for p in stroke], np.int32)
    t = max(1, int(round(width * abs(to_px.a))))
    cv2 = _cv2()
    if len(pts) == 1:
        cv2.circle(m, tuple(int(v) for v in pts[0]), t * 8, 1, -1, cv2.LINE_8, 4)
    else:
        cv2.polylines(m, [pts], False, 1, t, cv2.LINE_8, 4)
    return m


def _fits(done, img) -> bool:
    return done is not None and done.shape == img.shape


def erase_job(doc: fitz.Document, pno: int, rect, stroke=None, width: float = 0.0):
    """Phase 133A: the slow part of erasing, on its own – (pixels, area) for scan_fill.erase(), so the window can work it out
    in the background and hand the result to erase_area(done=…). None: nothing slow there (only text, or drawings)."""
    page = doc[pno]
    r = fitz.Rect(rect) & page.rect
    if r.is_empty or _cv2() is None or not (_mostly_scan(doc, pno, r) or _in_one_picture(page, r)):
        return None
    disp = _disp(page, r) & _disp(page, page.rect)
    got: list = []

    def look(img, to_px):
        H, W = img.shape[:2]
        area = _area_pixels(to_px, W, H, disp, stroke, width)
        got.append((img, tuple(int(v) for v in area) if stroke is None else area))
        return None
    change_pixels(doc, pno, disp, look)
    return got[0] if got else None


def rebuild_job(doc: fitz.Document, pno: int, rect, strokes):
    """(pixels, mask) for scan_fill.rebuild(): what the strokes [(points in display coordinates, width)] went over. None: that
    spot is no scan and no picture – there are no pixels to go by."""
    page = doc[pno]
    r = fitz.Rect(rect) & page.rect
    if r.is_empty or _cv2() is None or not (_mostly_scan(doc, pno, r) or _in_one_picture(page, r)):
        return None
    disp = _disp(page, r) & _disp(page, page.rect)
    got: list = []

    def look(img, to_px):
        H, W = img.shape[:2]
        m = np.zeros((H, W), np.uint8)
        for stroke, width in strokes:
            m |= _area_pixels(to_px, W, H, disp, stroke, width)
        got.append((img, m))
        return None
    np = _np()
    change_pixels(doc, pno, disp, look)
    return got[0] if got else None


def put_rebuilt(doc: fitz.Document, pno: int, rect, done) -> None:
    """The pixels scan_fill.rebuild() made, into the page. Its texts stay: the mark lay over them."""
    page = doc[pno]
    disp = _disp(page, fitz.Rect(rect) & page.rect) & _disp(page, page.rect)
    change_pixels(doc, pno, disp, lambda img, _to_px: done if _fits(done, img) else None)
    forget(doc)


def fill_area(doc: fitz.Document, pno: int, rect, stroke=None, width: float = 0.0, done=None) -> None:
    """Take what lies in an area of a scanned page out of the scan – in its own pixels when they can be changed in place
    (nothing of it stays in the file), else covered. Phase 133A: only the ink / object goes, not the whole rectangle
    (scan_fill.erase); with `stroke` (points in display coordinates) and `width` only what a brush went over. Text
    written over the area (and the recognised lines inside it) goes too."""
    from . import scan_edit, scan_fill
    page = doc[pno]
    disp = _disp(page, rect) & _disp(page, page.rect)
    if disp.is_empty:
        return
    old_way = _cv2() is None

    def work(img, to_px):
        H, W = img.shape[:2]
        if old_way:
            return scan_fill.fill(img, scan_edit._px(disp, to_px, W, H))
        return done if _fits(done, img) else scan_fill.erase(img, _area_pixels(to_px, W, H, disp, stroke, width))
    change_pixels(doc, pno, disp, work)
    _texts_gone(doc, pno, rect, stroke, width)
    forget(doc)


def _texts_gone(doc: fitz.Document, pno: int, rect, stroke=None, width: float = 0.0) -> None:
    """What was written over an area of a scan, and what was recognised in it, goes with it."""
    page = doc[pno]
    unrot = fitz.Rect(rect)
    if stroke is not None:
        _brush_text(doc, pno, stroke, width)
    elif page.get_text("text", clip=unrot).strip():        # text written over it earlier (also invisible OCR)
        page.add_redact_annot(unrot, fill=False)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
    _forget_words(doc, pno, _disp(page, rect) & _disp(page, page.rect), stroke, width)


def _touched(stroke, width: float, x: float, y: float) -> bool:
    """Whether a brush stroke went over a point (display coordinates)."""
    r2 = (width / 2) ** 2
    if len(stroke) == 1:
        return (stroke[0][0] - x) ** 2 + (stroke[0][1] - y) ** 2 <= r2
    for (ax, ay), (bx, by) in zip(stroke, stroke[1:]):
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / max(1e-9, dx * dx + dy * dy)))
        if (ax + t * dx - x) ** 2 + (ay + t * dy - y) ** 2 <= r2:
            return True
    return False


def _brush_text(doc, pno: int, stroke, width: float) -> None:
    """The letters whose middle a brush went over, taken out (a tiny mark in each – no letter beside them goes)."""
    from .pdf_edit import TEXT_ONLY
    page = doc[pno]
    marks = []
    for blk in page.get_text("rawdict", flags=TEXT_ONLY).get("blocks", []):
        for ln in blk.get("lines", []):
            for sp in ln.get("spans", []):
                for ch in sp.get("chars", []):
                    b = fitz.Rect(ch["bbox"])
                    if b.is_empty or b.is_infinite:
                        continue
                    c = (b.tl + b.br) / 2
                    d = c * page.rotation_matrix
                    if _touched(stroke, width, d.x, d.y):
                        k = max(0.12, 0.06 * min(b.width, b.height))
                        marks.append(fitz.Rect(c.x - k, c.y - k, c.x + k, c.y + k))
    for m in marks:
        page.add_redact_annot(m, fill=False)
    if marks:
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                              text=fitz.PDF_REDACT_TEXT_REMOVE)


def _forget_words(doc, pno: int, disp, stroke=None, width: float = 0.0) -> None:
    """The recognised words that were erased, taken out of the list of lines (a word goes when its middle does)."""
    from . import scan_edit
    try:
        lines = scan_edit.load(doc, pno)
        out, changed = [], False
        for ln in lines:
            y = (ln["top"] + ln["base"]) / 2
            keep = []
            for w in ln["words"]:
                x = (w["x"][0] + w["x"][1]) / 2
                if ln.get("path"):
                    r = fitz.Rect(ln["rect"])
                    gone = disp.contains(r) if stroke is None else False
                else:
                    gone = disp.contains(fitz.Point(x, y)) if stroke is None else _touched(stroke, width, x, y)
                if not gone:
                    keep.append(w)
            if len(keep) != len(ln["words"]):
                changed = True
                if not keep:
                    continue
                ln = dict(ln, words=keep)
                if not ln.get("path"):
                    ln["rect"] = [keep[0]["x"][0], ln["rect"][1], max(w["x"][1] for w in keep), ln["rect"][3]]
            out.append(ln)
        if changed:
            scan_edit.save_lines(doc, pno, out)
    except Exception:  # noqa: BLE001
        pass


def clean_stains(doc: fitz.Document, pno: int, rect=None) -> str:
    """Phase 104 (the owner: "spill / stain restoration"): stains, spills, damp marks and shadows taken out of a
    scanned page's paper – in `rect`, or the whole page – the writing kept (scan_fill.clean_stains). In the scan's own
    pixels when it can be changed in place, else as a patch over it. Returns "changed" / "covered" / ""."""
    global last_route
    np = _np()
    from . import scan_edit, scan_fill
    page = doc[pno]
    whole = rect is None
    base = scan_base(doc, pno) if whole else None      # (the whole page: the scan's own box – a scan fitted to the
    area = (fitz.Rect(base[1]) if base is not None else page.rect) if whole else fitz.Rect(rect) & page.rect
    area = area & page.rect                             #  page keeping its shape is a hair smaller than the page)
    disp = _disp(page, area) & _disp(page, page.rect)
    if disp.is_empty:
        return ""
    got = scan_edit._scan_picture(page, disp)
    if got is not None:
        xref, pix, to_px = got
        W, H, n = pix.width, pix.height, pix.n
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(H, W, n)
        img = img[:, :, 0].copy() if n == 1 else img[:, :, :3].copy()
        box = None if whole else scan_edit._px(disp, to_px, W, H)
        scan_edit._store_picture(doc, xref, scan_fill.clean_stains(img, box))
        last_route = "changed"
    else:
        z = max(1.0, min(scan_edit.picture_zoom(page, area), 4.0))
        rgb = scan_edit._render(page, disp, z)
        scan_edit._put_picture(page, disp, scan_fill.clean_stains(np.ascontiguousarray(rgb[:, :, :3])), jpeg=True)
        last_route = "covered"
    forget(doc)
    return last_route


def _cut_out(page: fitz.Page, rect):
    """The pixels of an area as it looks now, at the scan's own resolution."""
    from . import scan_edit
    disp = _disp(page, rect) & _disp(page, page.rect)
    z = max(1.0, min(scan_edit.picture_zoom(page, fitz.Rect(rect)), 6.0))
    return scan_edit._render(page, disp, z), disp


def _exact(item) -> bool:
    """31 Dec 2026: a part of a scan that scan_parts found: its mask is its own pixels, one by one."""
    return isinstance(item, ScanPicture) and item.thing is not None and item.thing.exact


def _lift_exact(img, to_px, item: ScanPicture, heal: bool, out=()):
    """As _lift_pixels(), for a part whose exact pixels are known. `out`: the parts that were taken out before it."""
    from . import scan_parts
    t = item.thing
    k = to_px.a / item.scale                                # (the thing's own pixels → those of the scan)
    frame = scan_parts.Frame(k, to_px.e - t.at[0] * k, to_px.f - t.at[1] * k)
    got = scan_parts.lift(img, frame, t, [o.thing for o in out if _exact(o)], heal)
    if got is None:
        return None
    (own, alpha, (x, y)), done, area = got
    back = ~to_px
    where = fitz.Rect(fitz.Point(x, y) * back, fitz.Point(x + own.shape[1], y + own.shape[0]) * back)
    return (own, alpha, where), done, area


def lying_on(doc: fitz.Document, items: list) -> list:
    """31 Dec 2026: the parts of the scan that lie on these and aren't among them. A border that is moved leaves the scan, and what is
    left in the scan would lie under it: so the seal on it becomes a picture of its own, too – at its place, above it."""
    mine = [i for i in items if _exact(i)]
    if not mine:
        return []
    here = {i.page for i in mine}
    if len(here) != 1:
        return []
    got, todo = {}, list(mine)
    have = {id(i.thing) for i in mine}
    pool = None
    while todo:
        for q in todo.pop().thing.above:
            if id(q) in have:
                continue
            have.add(id(q))
            pool = {id(o.thing): o for o in scan_pictures(doc, mine[0].page) if _exact(o)} if pool is None else pool
            o = pool.get(id(q))
            if o is not None:                               # (one that was lifted or deleted before is no part of the scan any more)
                got[id(q)] = o
                todo.append(o)
    return list(got.values())


def _lift_pixels(img, to_px, item: ScanPicture, disp, turned: bool, heal: bool, above=(), out=()):
    """The work of _lift() on the scan's pixels: ((its pixels, its see-through mask, where it lies), the healed pixels of the
    piece round it, that piece's place in `img`) – None when there is nothing but a photo. `above` (30 Dec): what lay on it
    and was taken out of `img` before it, as (see-through mask, where) – there it is empty, unless it hides what is behind it."""
    if _exact(item) and not turned:
        return _lift_exact(img, to_px, item, heal, out)
    np = _np()
    from . import scan_edit, scan_objects
    cv2 = _cv2()
    H, W = img.shape[:2]
    x0, y0, x1, y1 = scan_edit._px(disp, to_px, W, H)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None
    pad = max(24, int(0.25 * max(x1 - x0, y1 - y0)))
    X0, Y0, X1, Y1 = max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad)
    crop = img[Y0:Y1, X0:X1]
    crop = np.repeat(crop[:, :, None], 3, axis=2) if img.ndim == 2 else np.ascontiguousarray(crop[:, :, :3])
    solid = False
    if item.thing is not None and not turned:
        mask, body, paper = scan_objects.full_mask(crop, item.thing, item.scale / to_px.a, X0 - to_px.e, Y0 - to_px.f)
        solid = item.thing.kind == "solid" or item.thing.kind == "framed" and scan_objects.filled_out(mask, body)
    else:
        here = np.zeros(crop.shape[:2], bool)
        here[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0] = True
        mask, _ink, paper = scan_objects.area_mask(crop, here)
        if not mask.any() or mask[here].mean() > 0.75:
            return None                                     # (a photo, or a part of one)
        body = scan_objects.solid_parts(mask)
    if not mask.any():
        return None
    gone = np.zeros(mask.shape, bool)                       # where something lay on it that is out already
    for a_, where_ in above:
        q = where_ * to_px
        m = np.float32([[1, 0, round(q.x0) - X0], [0, 1, round(q.y0) - Y0]])
        gone |= cv2.warpAffine((a_ > 40).astype(np.uint8), m, (mask.shape[1], mask.shape[0]), flags=cv2.INTER_NEAREST) > 0
    if gone.any():
        ink = scan_objects._look(crop, paper, False)[0]     # (what is drawn there still: its own lines, drawn on through the hole)
        mask &= ~gone | ink
        body = None if body is None else body & ~cv2.dilate(gone.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
        if not mask.any():
            return None
    hides = None if is_part(item) or turned else scan_objects.hidden_behind(crop, mask | gone, paper)
    own, alpha = scan_objects.cut(crop, mask, body, paper)
    if hides is not None:                                   # (30 Dec: it lies ON a border – nothing shows through it)
        own, alpha = scan_objects.whole(crop, own, alpha, mask | gone, paper, hides)
    ys, xs = np.nonzero(alpha > 8)
    if not len(ys):
        return None
    a, b, c, d = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    back = ~to_px
    where = fitz.Rect(fitz.Point(X0 + a, Y0 + b) * back, fitz.Point(X0 + c, Y0 + d) * back)
    own_, alpha_ = own[b:d, a:c], alpha[b:d, a:c]
    if is_part(item) and item.thing.name == "Line":
        own_, alpha_ = scan_objects.bridge(own_, alpha_)
    thing = (np.ascontiguousarray(own_), np.ascontiguousarray(alpha_), where)
    if not heal:
        return thing, None, (X0, Y0, X1, Y1)
    kept = item.thing.kept if is_part(item) and not turned else \
        cv2.dilate(scan_objects.neighbours(crop, mask, scan_objects._look(crop, paper, False)[0]).astype(np.uint8),
                   np.ones((5, 5), np.uint8)) \
        .astype(bool) & (alpha < 200) if solid else None
    done = scan_objects.heal(crop, mask | (alpha > 0), paper, solid=solid, kept=kept,
                             join=not (is_part(item) and item.thing.name == "Border"))
    if hides is not None:
        done = scan_objects.draw_on(done, crop, hides)
    return thing, done, (X0, Y0, X1, Y1)


def read_ahead(doc: fitz.Document, pno: int) -> bool:
    """Phase 140b: the page's scan is unpacked and kept (scan_edit._decoded), so the first click on a thing in it is quick."""
    from . import scan_edit
    if scan_base(doc, pno) is None:
        return False
    page = doc[pno]
    middle = _disp(page, page.rect)
    c = (middle.tl + middle.br) / 2
    return scan_edit._scan_picture(page, fitz.Rect(c.x - 1, c.y - 1, c.x + 1, c.y + 1)) is not None


class Lifted(tuple):
    """The result of _lift_pixels(), and (Phase 140b) all that a move writes into the PDF, worked out with it: `plan`. `apart` (31 Dec):
    others lie on it and leave the scan with it."""
    plan: dict | None = None
    apart = None


def _healed(img, res):
    """The scan's pixels without the thing."""
    _thing, done, (x0, y0, x1, y1) = res
    out = img.copy()
    if img.ndim == 2:
        out[y0:y1, x0:x1] = _cv2().cvtColor(done, _cv2().COLOR_RGB2GRAY)
    else:
        out[y0:y1, x0:x1, :3] = done
    return out


def _plan(img, res, how: dict, key) -> dict | None:
    """The slow half of a move ahead of time (any thread): the changed scan packed as JPEG, or the patch over it, and the
    thing's own pictures. It holds as long as the page is the one it was made for (`key`)."""
    from . import scan_edit
    if res is None or res[1] is None:
        return None
    new = _healed(img, res)
    plan = {"key": key, "thing": scan_edit.picture_pngs(res[0][0], res[0][1])}
    if "xref" in how:
        data = scan_edit.jpeg_bytes(new, *how["jpeg"]) if how["jpeg"] else None
        if how["jpeg"] and data is None:
            return None
        plan.update(xref=how["xref"], img=new, data=data)
    else:
        patch = _patch(img, new, how["at"])
        plan["patch"] = patch and (*patch, scan_edit.picture_pngs(patch[1], patch[2]))
    return plan


def _follow(doc: fitz.Document, item: ScanPicture, ready) -> bool:
    """The thing leaves the scan as _plan() worked it out. False: the page is another one now (the ordinary way then)."""
    global last_route
    from . import scan_edit
    plan = getattr(ready, "plan", None)
    if not plan or scan_edit._held is not None or plan["key"] != _page_key(doc[item.page]):
        return False
    if "xref" in plan:
        scan_edit._store_picture(doc, plan["xref"], plan["img"], plan["data"])
        last_route = "changed"
    elif plan["patch"]:
        where, rgb, alpha, pngs = plan["patch"]
        scan_edit._put_picture(doc[item.page], where, rgb, alpha, pngs=pngs)
        last_route = "covered"
    return True


def lift_job(doc: fitz.Document, item: ScanPicture):
    """What a thing in a scan looks like on its own, and the paper it leaves: (work(), to_px) – work() is slow and touches no
    document, so the window runs it in the background as soon as the thing is selected; its result goes to
    move_scan_picture(ready=…) and shows under the pointer while it is dragged. None: a photo (its box is the thing)."""
    if _cv2() is None:
        return None
    if lying_on(doc, [item]):
        return _lift_job_under(doc, item)
    page = doc[item.page]
    disp = _disp(page, item.rect) & _disp(page, page.rect)
    got: list = []

    def look(img, to_px):
        got.append((img, to_px))
        return None
    how: dict = {}
    change_pixels(doc, item.page, disp, look, how, _exact(item))
    if not got:
        return None
    img, to_px = got[0]
    turned, key = bool(page.rotation), _page_key(page)

    def work():
        res = _lift_pixels(img, to_px, item, disp, turned, True)
        if res is None:
            return None
        res = Lifted(res)
        try:
            res.plan = _plan(img, res, how, key)
        except Exception:  # noqa: BLE001 – (then it is worked out when it is needed, as before)
            res.plan = None
        return res
    return work, to_px


def _lift_job_under(doc: fitz.Document, item: ScanPicture):
    """lift_job() for a thing that others lie on: they are taken out with it and stay where they are."""
    job = lift_group_job(doc, [item])
    if job is None:
        return None
    apart_work, to_px = job

    def work():
        apart = apart_work()
        mine = next((g for i, g in apart.things if i is item), None)
        if mine is None:
            return None
        rest = apart.now.copy()                             # (the page without it: the others lie there as before)
        for i, g in apart.things:
            if i is not item:
                _lay_on(rest, g, to_px)
        r = mine[2] * to_px
        for f in item.thing.fills:
            pass
        H, W = rest.shape[:2]
        pad = 40
        x0, y0, x1, y1 = max(0, int(r.x0) - pad), max(0, int(r.y0) - pad), min(W, int(r.x1) + pad), min(H, int(r.y1) + pad)
        piece = rest[y0:y1, x0:x1]
        piece = _np().repeat(piece[:, :, None], 3, axis=2) if piece.ndim == 2 else piece[:, :, :3]
        res = Lifted((mine, piece, (x0, y0, x1, y1)))
        res.apart = apart
        return res
    return work, to_px


def _lay_on(img, got, to_px) -> None:
    """A lifted thing laid on pixels where it was (in place)."""
    np = _np()
    own, alpha, where = got
    q = where * to_px
    x, y = round(q.x0), round(q.y0)
    h, w = own.shape[:2]
    s = np.s_[max(0, y):y + h, max(0, x):x + w]
    a = np.ones((h, w), np.float32) if alpha is None else alpha.astype(np.float32) / 255
    if img.ndim == 2:
        own = _cv2().cvtColor(own, _cv2().COLOR_RGB2GRAY)
        img[s] = (img[s] * (1 - a) + own * a + 0.5).astype(np.uint8)
    else:
        img[s] = (img[s] * (1 - a[:, :, None]) + own * a[:, :, None] + 0.5).astype(np.uint8)


def _lift(doc: fitz.Document, item: ScanPicture, heal: bool, ready=None, above=()):
    """Phase 133A: one thing taken out of a scan by its own outline. Returns (its pixels, its see-through mask, where it lies
    in display coordinates) – and, with `heal`, leaves clean paper in the scan. None: nothing to take there but a photo or
    an area full of picture (then the whole box is taken, as before)."""
    cv2 = _cv2()
    if cv2 is None:
        return None
    if heal and ready is not None and _follow(doc, item, ready):
        return ready[0]
    page = doc[item.page]
    disp = _disp(page, item.rect) & _disp(page, page.rect)
    turned = bool(page.rotation)
    got: list = []

    def work(img, to_px):
        res = ready if ready is not None else _lift_pixels(img, to_px, item, disp, turned, heal, above)
        if res is None:
            return None
        got.append(res[0])
        return _healed(img, res) if heal and res[1] is not None else None
    change_pixels(doc, item.page, disp, work, None, _exact(item))
    return got[0] if got else None


def _carry_lines(doc, pno: int, old, new, copy: bool = False, lifted: bool = True, part: bool = False) -> None:
    """Recognised lines that belong to a thing (the curved text of a seal) go along when it is moved or resized; `new` None:
    they go. (Rectangles in display coordinates.)"""
    from . import scan_edit
    if part:                                                 # (a border has the page's texts inside, but they aren't on it)
        return
    try:
        lines = scan_edit.load(doc, pno)
        old = fitz.Rect(old)
        grown = old + (-2, -2, 2, 2)
        out, changed = [], False
        for ln in lines:
            if not ln.get("path") or not grown.contains(fitz.Rect(ln["rect"])) or (not lifted and not ln.get("pic")):
                out.append(ln)
                continue
            if copy:
                out.append(ln)
                continue
            changed = True
            if new is None:
                continue
            n = fitz.Rect(new)
            out.append(scan_edit.moved_line(ln, old, n))
        if changed:
            scan_edit.save_lines(doc, pno, out)
    except Exception:  # noqa: BLE001 – (the picture is right; its text can be read again)
        pass


def move_scan_picture(doc: fitz.Document, item: ScanPicture, new_rect, copy: bool = False, ready=None) -> None:
    """Take a thing out of the scan and place it as a picture of its own (in `new_rect`); the paper stays behind (not for
    a copy). Phase 133A: by its own outline, see-through round it – no rectangle of paper goes along."""
    if copy and _exact(item) and lying_on(doc, [item]):      # (a copy of the whole thing: what lies on it hides nothing of the copy)
        _put_down(doc, item, new_rect, next((g for i, g in lift_together(doc, [item], heal=False) if i is item), None), copy)
        return
    if not copy and (getattr(ready, "apart", None) is not None or lying_on(doc, [item])):
        _move_apart(doc, [item], lambda it: tuple(new_rect), ready=getattr(ready, "apart", None))
        return
    got = _lift(doc, item, heal=not copy, ready=ready)
    plan = getattr(ready, "plan", None)
    _put_down(doc, item, new_rect, got, copy, pngs=plan["thing"] if plan and got is ready[0] else None)


def lift_here(doc: fitz.Document, items: list, ready=None) -> list:
    """These parts of a scan as pictures of their own, where they lie. Returns those pictures (and the things that are none
    of a scan), in the order they were given."""
    from . import pdf_edit as pe
    mine = [i for i in items if isinstance(i, ScanPicture)]
    if mine:
        move_together(doc, mine, (0.0, 0.0), ready=ready)
    now = {i.part: i for i in pe.images(doc, items[0].page)} if items else {}
    return [now.get(i.thing.uid) if _exact(i) else i for i in items]


def _put_down(doc: fitz.Document, item: ScanPicture, new_rect, got, copy: bool = False, pngs=None, fresh: list | None = None) -> None:
    """The second half of a move: what _lift() took out of the scan is placed on the page. `fresh`: the pictures put down with it
    (they are added there)."""
    from . import pdf_edit as pe
    from . import scan_edit
    page = doc[item.page]
    old = fitz.Rect(item.rect)
    new = fitz.Rect(new_rect)
    if got is not None:
        own, alpha, where = got
        d_old, d_new = _disp(page, old), _disp(page, new)
        kx, ky = d_new.width / max(1e-6, d_old.width), d_new.height / max(1e-6, d_old.height)
        r = fitz.Rect(d_new.x0 + (where.x0 - d_old.x0) * kx, d_new.y0 + (where.y0 - d_old.y0) * ky,
                      d_new.x0 + (where.x1 - d_old.x0) * kx, d_new.y0 + (where.y1 - d_old.y0) * ky)
        xref = scan_edit._put_picture(page, r, own, alpha, pngs=pngs)
        pe.name_picture(doc, xref, lifted_name(item))
        _keep_place(doc, item, xref, copy)
        if not copy and _exact(item):
            _under_its(doc, item, xref, old, fresh if fresh is not None else [])
        if not copy and _exact(item) and item.thing.what == "box" and item.thing.solid is not None and \
                not _close_rect(old, new, 0.5):
            _forget_words(doc, item.page, d_old)            # (its writing is part of it, and went along)
        if not copy:
            if item.auto:
                _carry_lines(doc, item.page, d_old, d_new, part=is_part(item))
            else:
                _forget_words(doc, item.page, d_old)
    else:
        rgb, _disp_old = _cut_out(page, item.rect)
        if not copy:
            fill_area(doc, item.page, item.rect)
        pe.name_picture(doc, scan_edit._put_picture(page, _disp(page, new), rgb, jpeg=True), lifted_name(item))
    forget(doc)


def _under_its(doc: fitz.Document, item: ScanPicture, xref: int, was: fitz.Rect, fresh: list) -> None:
    """31 Dec 2026: a part that leaves the scan keeps its place in the pile: it lay under every picture there was over it (the border
    comes to lie under the seal that was turned a while ago, not over it)."""
    from . import pdf_edit as pe
    fresh.append(xref)
    base = scan_base(doc, item.page)
    pile = [i for i in pe.images(doc, item.page, True) if i.xref]
    if base is None or not any(i.xref == base[0].get("xref") for i in pile):
        return
    low = next(k for k, i in enumerate(pile) if i.xref == base[0].get("xref"))
    n = next((k for k in range(low + 1, len(pile)) if pile[k].xref not in fresh and fitz.Rect(pile[k].rect).intersects(was)), None)
    if n is not None:
        pe.lift_over(doc, item.page, pile[n - 1].xref, xref)


# ------------------------------------------------------------------ all objects
def objects(doc: fitz.Document, pno: int) -> list:
    """Everything selectable on the page except text, from the bottom up: page backgrounds, the scan's own
    picture, pictures, photos inside the scan, drawings. (Phase 128: kept until the page changes.)"""
    from .pdf_edit import memo
    if _soft and searching(doc, pno):                   # (Phase 140: not kept – the scan's things are still to come)
        return _find_objects(doc, pno)
    return list(memo(doc, "objects", pno, lambda: _find_objects(doc, pno)))


def _find_objects(doc: fitz.Document, pno: int) -> list:
    from . import page_table
    from . import pdf_edit as pe
    shp = shapes(doc, pno)
    base = scan_base(doc, pno)
    paper = [ScanPaper(pno, tuple(fitz.Rect(base[0]["bbox"])))] if base is not None else []   # (2.43.1)
    return paper + [s for s in shp if s.kind == "background"] + [s for s in shp if s.kind == "shadow"] + \
        pe.images(doc, pno) + scan_pictures(doc, pno) + page_table.tables(doc, pno) + [s for s in shp if s.kind == "drawing"] + \
        [s for s in shp if s.kind == "line"] + annotations(doc, pno)          # (Phase 103: they lie on top)


def is_part(item) -> bool:
    """Phase 133A: a border, frame, line or ornament of a scan – clicked by its ink, not by its box (a border's box is the page)."""
    return isinstance(item, ScanPicture) and item.thing is not None and item.thing.kind == "part"


def on_part(doc: fitz.Document, item: ScanPicture, x: float, y: float, slack: float = 5.0) -> bool:
    """Whether a point lies on the ink of such a thing, or within `slack` points of it."""
    from . import scan_objects
    p = fitz.Point(x, y) * doc[item.page].rotation_matrix
    a, b = item.thing.at
    return scan_objects.touches(item.thing, p.x * item.scale + a, p.y * item.scale + b, slack * item.scale)


def ImageItem_():
    from .pdf_edit import ImageItem
    return ImageItem


def _is_there(doc, o, x: float, y: float) -> bool:
    """Whether a point is on a thing: a line, a border or an ornament by its ink, a part of a scan by its outline, the rest by its box."""
    if is_part(o) and o.thing.solid is None:
        return on_part(doc, o, x, y)
    if _exact(o):
        return _in_room(o, *_thing_px(doc, o, x, y))
    if not fitz.Rect(o.rect).contains(fitz.Point(x, y)):
        return is_part(o) and on_part(doc, o, x, y)
    if is_part(o):
        return on_part(doc, o, x, y)
    return not (isinstance(o, ImageItem_()) and o.part) or _see(doc, o, x, y, room=True)


def _thing_px(doc, o, x: float, y: float) -> tuple:
    p = fitz.Point(x, y) * doc[o.page].rotation_matrix
    return p.x * o.scale + o.thing.at[0] - o.thing.box[0], p.y * o.scale + o.thing.at[1] - o.thing.box[1]


def room_of(thing):
    """The outline of a part, filled: where a click means it."""
    r = getattr(thing, "_room", None)
    if r is None:
        from . import scan_objects
        np, cv2 = _np(), _cv2()
        m = thing.mask if thing.solid is None else thing.mask | thing.solid
        if thing.what in ("stamp", "box", "ring", "ribbon", "picture", "frame"):
            pad = cv2.copyMakeBorder(m.astype(np.uint8), 8, 8, 8, 8, cv2.BORDER_CONSTANT)
            m = scan_objects._filled(cv2.morphologyEx(pad, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)) > 0)[8:-8, 8:-8]
        thing._room = r = m
    return r


def _in_room(o, a: float, b: float) -> bool:
    if is_part(o):
        from . import scan_objects
        return scan_objects.touches(o.thing, a + o.thing.box[0], b + o.thing.box[1], 5.0 * o.scale)
    r = room_of(o.thing)
    s = max(1, int(1.5 * o.scale))
    a, b = int(a), int(b)
    return bool(r[max(0, b - s):max(0, b + s + 1), max(0, a - s):max(0, a + s + 1)].any())


def _see(doc, o, x: float, y: float, room: bool = False) -> bool:
    """Whether a picture lifted out of a scan has something at a point (its see-through part is no part of it). `room`: also inside
    its outline."""
    np, cv2 = _np(), _cv2()
    cache = _cache(doc)
    key = ("alpha", o.xref)
    if key not in cache:
        try:
            m = fitz.Pixmap(doc, int(doc.xref_get_key(o.xref, "SMask")[1].split()[0]))
            a = np.frombuffer(m.samples, np.uint8).reshape(m.height, m.stride)[:, :m.width] > 40
            f = max(1, max(a.shape) // 900)
            a = cv2.dilate(a.astype(np.uint8), np.ones((f, f), np.uint8))[::f, ::f] if f > 1 else a.astype(np.uint8)
            from . import scan_objects
            whole = a > 0
            if o.part.split(" ")[0] in ("stamp", "box", "ring", "ribbon", "picture", "frame"):
                pad = cv2.copyMakeBorder(a, 6, 6, 6, 6, cv2.BORDER_CONSTANT)
                whole = scan_objects._filled(cv2.morphologyEx(pad, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)) > 0)[6:-6, 6:-6]
            cache[key] = a > 0, whole
        except Exception:  # noqa: BLE001 – (no see-through layer: its box)
            cache[key] = None
    got = cache[key]
    if got is None:
        return True
    m = got[1 if room else 0]
    r = fitz.Rect(o.rect)
    kx, ky = m.shape[1] / max(0.1, r.width), m.shape[0] / max(0.1, r.height)
    a, b, s = int((x - r.x0) * kx), int((y - r.y0) * ky), max(1, int(3.0 * kx))
    return bool(m[max(0, b - s):max(0, b + s + 1), max(0, a - s):max(0, a + s + 1)].any())


def _on_ink(doc, o, x: float, y: float) -> bool:
    """Whether a thing's own pixels are right at a point – or it is solid there."""
    if not _exact(o):
        return _see(doc, o, x, y)
    a, b = (int(v) for v in _thing_px(doc, o, x, y))
    t = o.thing
    s = max(1, int(1.2 * o.scale))
    box = _np().s_[max(0, b - s):max(0, b + s + 1), max(0, a - s):max(0, a + s + 1)]
    return bool(t.mask[box].any() or t.solid is not None and t.solid[box].any() and t.what != "ring")


def hit(doc: fitz.Document, pno: int, x: float, y: float):
    """The object under a point: the smallest one there (a logo on a coloured box, a photo inside a scan) –
    the page's background and the scan's own picture only when nothing else is there."""
    objs = objects(doc, pno)
    from . import page_tree
    known = page_tree.notes(doc, pno)                   # 31 Dec 2026: a locked thing lets the click through
    objs = [o for o in objs if not (page_tree.can(o) and page_tree.locked(doc, o, known))]
    lines = [o for o in objs if isinstance(o, ShapeItem) and o.kind == "line" and near_line(o, x, y)]
    if lines:                                           # Phase 94: right on a line – the line (the thinnest one)
        return min(lines, key=lambda o: min(min(fitz.Rect(p).width, fitz.Rect(p).height) for p in o.parts or (o.rect,)))
    found = [o for o in objs if not (isinstance(o, ShapeItem) and o.kind == "line") and _is_there(doc, o, x, y)]
    if not found:
        return None
    # 31 Dec 2026: of the parts of a scan the one whose own pixels are there, else the top one whose room it is
    parts = [o for o in found if _exact(o) or isinstance(o, ImageItem_()) and o.part]
    if len(parts) > 1:
        k = {id(o): n for n, o in enumerate(objs)}
        best = max(parts, key=lambda o: (_on_ink(doc, o, x, y), isinstance(o, ImageItem_()), o.thing.z if _exact(o) else k[id(o)],
                                         -abs(fitz.Rect(o.rect))))
        found = [o for o in found if o is best or not any(o is q for q in parts)]
    base = scan_base(doc, pno)
    big = [o for o in found if (isinstance(o, ShapeItem) and o.kind in ("background", "shadow")) or
           isinstance(o, ScanPaper) or
           (base is not None and getattr(o, "xref", None) == base[0].get("xref") and
            getattr(o, "inline", -1) < 0 and fitz.Rect(o.rect) == fitz.Rect(base[0]["bbox"]))]
    small = [o for o in found if o not in big]
    pick = small or [o for o in big if not (isinstance(o, ShapeItem) and o.kind == "shadow")] or big
    best = min(abs(fitz.Rect(o.rect)) for o in pick)
    return [o for o in pick if abs(fitz.Rect(o.rect)) <= best * 1.001][-1]     # (equal size: the top one)


def inside(doc: fitz.Document, pno: int, rect, with_text: bool = True) -> list:
    """Everything lying completely inside a dragged box (backgrounds and the scan's own picture never)."""
    from . import pdf_edit as pe
    box = fitz.Rect(rect) + (-0.5, -0.5, 0.5, 0.5)
    base = scan_base(doc, pno)
    out = []
    if with_text:
        out += [b for b in pe.text_blocks(doc, pno) if box.contains(fitz.Rect(b.rect)) and not b.curve]   # (with its stamp)
    for o in objects(doc, pno):
        if (isinstance(o, ShapeItem) and o.kind == "background") or isinstance(o, ScanPaper):
            continue
        if base is not None and isinstance(o, pe.ImageItem) and o.inline < 0 and o.xref == base[0].get("xref"):
            continue
        if box.contains(fitz.Rect(o.rect)):
            out.append(o)
    return out


def clear_area(doc: fitz.Document, pno: int, rect, pictures: bool = True, drawings: bool = True) -> None:
    """Phase 94 (the owner: "the user has selected the portion to delete – by hook or by crook let them delete it
    without hampering the rest"): when a picture or drawing sits inside a group of commands it can't be taken
    out of on its own, the picture's pixels inside its box are blanked and the drawings lying completely inside
    it are removed – the text there, and everything outside the box, stays as it was."""
    page = doc[pno]
    r = fitz.Rect(rect) + (-0.5, -0.5, 0.5, 0.5)
    page.add_redact_annot(r, fill=False)
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS if pictures else fitz.PDF_REDACT_IMAGE_NONE,
                          graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED if drawings
                          else fitz.PDF_REDACT_LINE_ART_NONE,
                          text=fitz.PDF_REDACT_TEXT_NONE)


def remove(doc: fitz.Document, item) -> None:
    from . import pdf_edit as pe
    global last_route
    last_route = "changed"
    if isinstance(item, pe.ImageItem):
        try:
            pe.delete_image(doc, item)
        except ValueError:                              # (inside a group: only its own box is cleared)
            clear_area(doc, item.page, item.rect, pictures=True, drawings=False)
            last_route = "cleared"
        _carry_lines(doc, item.page, _disp(doc[item.page], item.rect), None, lifted=False)
    elif isinstance(item, ShapeItem):
        try:
            remove_shape(doc, item)
        except ValueError:
            for part in (item.parts or (item.rect,)) + tuple(item.forms):
                clear_area(doc, item.page, part, pictures=False, drawings=True)
            last_route = "cleared"
    elif isinstance(item, ScanPicture):
        if item.thing is not None and _lift(doc, item, heal=True) is not None:      # (Phase 133A: by its outline)
            _carry_lines(doc, item.page, _disp(doc[item.page], item.rect), None, part=is_part(item))
        else:
            fill_area(doc, item.page, item.rect)
    elif isinstance(item, ScanPaper):
        from . import page_clean
        page_clean.clean(doc, item.page, 1.0, keep_photos=True)
    elif isinstance(item, AnnotItem):
        page = doc[item.page]
        a = _annot(page, item)
        if a is None:
            raise ValueError("This comment isn't there any more")
        if item.kind == "field":
            page.delete_widget(a)
        else:
            page.delete_annot(a)
    elif isinstance(item, TableItem):
        from . import page_table
        page_table.remove(doc, item)
    forget(doc)


def in_pile(doc: fitz.Document, items: list) -> list:
    """30 Dec 2026: these things from the bottom up, as they lie on the page – whatever order they were clicked in. A group
    keeps its look only when each of its things keeps its place in the pile (the lion lies on its seal)."""
    if len(items) < 2:
        return list(items)

    def key(it):
        return type(it).__name__, getattr(it, "xref", 0), tuple(round(v, 1) for v in it.rect)
    pages = {it.page for it in items if hasattr(it, "page")}
    at = {}
    for pno in pages:
        for n, o in enumerate(objects(doc, pno)):
            at.setdefault((pno, *key(o)), n)
    top = len(at) + len(items)
    # (an area drawn by hand isn't on the list: above what it was drawn over)
    return [it for _n, _i, it in sorted(((at.get((it.page, *key(it)), top), i, it) for i, it in enumerate(items)),
                                        key=lambda t: t[:2])]


def _take_apart(img, to_px, things, turned: bool, stop=None):
    """30 Dec 2026: several things taken out of the pixels of one scan (any thread). `things`: [(item, its box)] from the top
    down. Returns ([(item, (pixels, see-through mask or None, where))] from the bottom up, the scan without them). The top one
    goes first; the ones below are cut from what is left and are empty where it lay. Laid on each other again at the same
    place they give the very same picture: what got lost where two of them touch is put back into the upper one."""
    np = _np()
    from . import scan_edit, scan_fill
    H, W = img.shape[:2]
    now, out, above = img, [], []
    for item, disp in things:
        if stop is not None and stop():                            # (other things are selected now)
            raise InterruptedError
        res = _lift_pixels(now, to_px, item, disp, turned, True, tuple(a for a in above if a[1].intersects(disp)),
                           [i for i, _g in out])
        if res is None:                                            # (a photo: its whole box is the thing)
            x0, y0, x1, y1 = scan_edit._px(disp, to_px, W, H)
            if x1 - x0 < 1 or y1 - y0 < 1:
                continue
            own = now[y0:y1, x0:x1]
            own = np.repeat(own[:, :, None], 3, axis=2) if own.ndim == 2 else own[:, :, :3].copy()
            where = fitz.Rect(x0, y0, x1, y1) * ~to_px
            now = scan_fill.erase(now, (x0, y0, x1, y1))
            got = (np.ascontiguousarray(own), None, where)
            above.append((np.full(own.shape[:2], 255, np.uint8), where))
        else:
            now, got = _healed(now, res), res[0]
            above.append((got[1], got[2]))
        out.append((item, got))
    _touching_pixels(img, now, to_px, out)
    return out[::-1], now


def _touching_pixels(img, now, to_px, lifted) -> None:
    """Where two lifted things touch or lie on each other: pixels that would look different now are given to the upper one."""
    np, cv2 = _np(), _cv2()
    if len(lifted) < 2:
        return
    spots = []
    for _it, (own, alpha, where) in lifted:                         # (from the top down)
        q = where * to_px
        x, y = round(q.x0), round(q.y0)
        spots.append((x, y, own, alpha))
    X0, Y0 = max(0, min(s[0] for s in spots) - 2), max(0, min(s[1] for s in spots) - 2)
    X1 = min(img.shape[1], max(s[0] + s[2].shape[1] for s in spots) + 2)
    Y1 = min(img.shape[0], max(s[1] + s[2].shape[0] for s in spots) + 2)

    def rgb(a):
        a = a[Y0:Y1, X0:X1]
        return (np.repeat(a[:, :, None], 3, axis=2) if a.ndim == 2 else a[:, :, :3]).astype(np.float32)
    seen, was = rgb(now), rgb(img)
    full = []
    for x, y, own, alpha in reversed(spots):
        h, w = own.shape[:2]
        a = np.ones((h, w), np.float32) if alpha is None else alpha.astype(np.float32) / 255
        box = np.s_[y - Y0:y - Y0 + h, x - X0:x - X0 + w]
        seen[box] = seen[box] * (1 - a[:, :, None]) + own.astype(np.float32) * a[:, :, None]
        m = np.zeros(seen.shape[:2], np.uint8)
        m[box] = a > 0.03
        full.append(m)
    full = full[::-1]                                              # (from the top down again)
    from . import scan_objects, scan_parts
    # (31 Dec 2026: exact parts have their own soft edges – only ink that would be missing counts, not the noise of the scan)
    off = np.abs(seen - was).max(axis=2) > (60 if all(_exact(i) for i, _g in lifted) else 8)
    # (where a border ended at a seal its old cut is drawn over: those pixels are the border's. Given to the seal, they stayed beside it
    # as dark dots when the border was moved away)
    for n, (it, _g) in enumerate(lifted):
        if not _exact(it) or it.thing.what != "border":
            continue
        ends = cv2.dilate(full[n], np.ones((3, 3), np.uint8)) > 0
        for (up, _g2), (x, y, _own, alpha) in zip(lifted[:n], spots[:n]):
            if alpha is None or getattr(up.thing, "clear", None) is None:
                continue
            h, w = alpha.shape
            near = np.zeros(off.shape, np.uint8)                   # (its light ring, and four pixels round it)
            near[y - Y0:y - Y0 + h, x - X0:x - X0 + w] = (alpha > 0) & (alpha <= scan_parts.CLEAR)
            off &= ~(ends & (cv2.dilate(near, np.ones((9, 9), np.uint8)) > 0))
    for i, (x, y, own, alpha) in enumerate(spots[:-1]):
        if alpha is None:
            continue
        below = np.zeros(off.shape, bool)
        for m in full[i + 1:]:
            if (cv2.dilate(m, np.ones((3, 3), np.uint8)) & full[i]).any():
                below |= scan_objects._filled(m)
        spot = off & below & (cv2.dilate(full[i], np.ones((7, 7), np.uint8)) > 0)
        h, w = own.shape[:2]
        here = spot[y - Y0:y - Y0 + h, x - X0:x - X0 + w]
        own[here] = was[y - Y0:y - Y0 + h, x - X0:x - X0 + w][here].astype(np.uint8)
        alpha[here] = 255
        off[y - Y0:y - Y0 + h, x - X0:x - X0 + w] &= ~here


def with_lying_on(doc: fitz.Document, items: list, alone: bool = False) -> list:
    """These things and what lies on them, from the bottom up (`alone`: only these – they go for good)."""
    more = [] if _alone or alone else lying_on(doc, items)
    return in_pile(doc, list(items) + more) if more else in_pile(doc, items)


def _group_area(doc: fitz.Document, items: list) -> tuple:
    """([(thing, its box in display coordinates)] from the top down, the box round them all) on the page of `items`."""
    page = doc[items[0].page]
    whole = _disp(page, page.rect)
    things = [(it, _disp(page, it.rect) & whole) for it in reversed(items)]
    area = fitz.Rect(things[0][1])
    for it, d in things:
        area |= d
        if _exact(it):                                             # (what shows again of the parts under it)
            t = it.thing
            for _low, f in t.under:
                a = [(v - o) / it.scale for v, o in zip(f.box, (*t.at, *t.at))]
                area |= fitz.Rect(*a) & whole
    return things, area


def _move_apart(doc: fitz.Document, items: list, to, ready=None) -> None:
    """Things others lie on: all of them leave the scan, the others are put down where they were."""
    global last_route
    lifted, pngs = None, {}
    if ready is not None and ready.follow(doc, items):
        lifted, pngs = ready.things, ready.pngs
        route = last_route
    else:
        lifted = lift_together(doc, items)
        route = last_route
    mine = {id(i) for i in items}
    fresh: list = []
    for it, got in lifted:
        there = to(it) if id(it) in mine else tuple(it.rect)
        _put_down(doc, it, there, got, pngs=pngs.get(id(it)), fresh=fresh)
    last_route = route
    forget(doc)


def lift_together(doc: fitz.Document, items: list, heal: bool = True) -> list:
    """These things of one page's scan (from the bottom up) taken out of it: [(thing, (pixels, see-through mask, where))]."""
    if not items:
        return []
    items = with_lying_on(doc, items)
    if _cv2() is None:                                             # (without OpenCV: each as its box, as before)
        out = []
        for it in items:
            rgb, d = _cut_out(doc[it.page], it.rect)
            if heal:
                fill_area(doc, it.page, it.rect)
            out.append((it, (rgb, None, d)))
        return out
    things, area = _group_area(doc, items)
    got: list = []

    def work(img, to_px):
        lifted, now = _take_apart(img, to_px, things, bool(doc[items[0].page].rotation))
        got.append(lifted)
        return now if heal else None
    change_pixels(doc, items[0].page, area, work, None, all(_exact(i) for i in items))
    return got[0] if got else []


def _lift_only(doc: fitz.Document, items: list) -> list:
    """lift_together() for things that go for good: what lies on them stays in the scan."""
    global _alone
    _alone = True
    try:
        return lift_together(doc, items)
    finally:
        _alone = False


_alone = False


class Apart:
    """The work of lift_group_job(): `things` (from the bottom up) as _take_apart() gives them, their pictures packed, the
    scan without them, and all a move writes into the PDF."""

    def __init__(self, things, now, plan, key):
        self.things, self.now, self.plan, self.key = things, now, plan, key
        self.pngs: dict = {}
        self.was = self.to_px = None              # (the scan as it was, for the picture under the pointer)
        self.alone = False                        # (worked out for deleting: what lies on them stays in the scan)

    def follow(self, doc, items, texts=None) -> bool:
        """The things leave the scan as worked out ahead, then `texts()` changes it, too (it is saved once). False: the page is
        another one now, or other things are meant."""
        global last_route
        from . import scan_edit
        mine = with_lying_on(doc, [i for i in items if isinstance(i, ScanPicture)], self.alone)
        if self.plan is None or scan_edit._held is not None or not mine or self.key != _page_key(doc[mine[0].page]) or \
                {id(i) for i in mine} != {id(i) for i, _g in self.things}:
            return False
        if "xref" in self.plan and texts is not None:
            with scan_edit.together(doc):
                scan_edit._held[self.plan["xref"]] = self.plan["img"].copy()
                texts()
            last_route = "covered" if scan_edit.last_route == "covered" else "changed"
            return True
        if "xref" in self.plan:
            scan_edit._store_picture(doc, self.plan["xref"], self.plan["img"], self.plan["data"])
            last_route = "changed"
        elif self.plan["patch"]:
            where, rgb, alpha, pngs = self.plan["patch"]
            scan_edit._put_picture(doc[mine[0].page], where, rgb, alpha, pngs=pngs)
            last_route = "covered"
        if texts is not None:
            texts()
        return True


def lift_group_job(doc: fitz.Document, items: list, stop=None, alone: bool = False):
    """Several things selected together: everything a move of them needs, worked out in the background (work() touches no
    document) – as lift_job() does for one thing. Returns (work, to_px), None when none of them lies in a scan."""
    mine = with_lying_on(doc, [i for i in items if isinstance(i, ScanPicture)], alone)
    if not mine or _cv2() is None:
        return None
    from . import scan_edit
    things, area = _group_area(doc, mine)
    got: list = []
    how: dict = {}

    def look(img, to_px):
        got.append((img, to_px))
        return None
    change_pixels(doc, mine[0].page, area, look, how, all(_exact(i) for i in mine))
    if not got:
        return None
    img, to_px = got[0]
    page = doc[mine[0].page]
    turned, key = bool(page.rotation), _page_key(page)

    def work():
        lifted, now = _take_apart(img, to_px, things, turned, stop)
        plan = None
        if "xref" in how:
            data = scan_edit.jpeg_bytes(now, *how["jpeg"]) if how["jpeg"] else None
            if not how["jpeg"] or data is not None:
                plan = {"xref": how["xref"], "img": now, "data": data}
        else:
            patch = _patch(img, now, how["at"])
            plan = {"patch": patch and (*patch, scan_edit.picture_pngs(patch[1], patch[2]))}
        res = Apart(lifted, now, plan, key)
        res.was, res.to_px, res.alone = img, to_px, alone
        res.pngs = {id(it): scan_edit.picture_pngs(g[0], g[1]) for it, g in lifted if g[1] is not None}
        return res
    return work, to_px


def remove_together(doc: fitz.Document, items: list, ready=None) -> None:
    """Several things deleted as one change: those in the scan are taken out together (a seal deleted before the lion on it
    left bits of both), the others one by one, the top one first. `ready`: the work of lift_group_job(alone=True)."""
    global last_route
    page = doc[items[0].page] if items else None
    route = "changed"
    if ready is not None and ready.alone and ready.follow(doc, items):
        lifted = ready.things
    else:
        lifted = _lift_only(doc, [i for i in in_pile(doc, items) if isinstance(i, ScanPicture)])
    for it, got in lifted:
        route = "covered" if last_route == "covered" else route
        if got[1] is None:
            _texts_gone(doc, it.page, it.rect)
        else:
            _carry_lines(doc, it.page, _disp(page, it.rect), None, part=is_part(it))
    for it in reversed(items):
        if not isinstance(it, ScanPicture):
            remove(doc, it)
    one = next((i for i in items if _exact(i)), None)
    if one is not None:
        from . import page_tree
        page_tree.keep_names(doc, one.page, one.thing.kin)
    last_route = route
    forget(doc)


def move_together(doc: fitz.Document, items: list, by: tuple, texts=None, ready=None) -> None:
    """Phase 133A: several things moved by the same way (dx, dy) as one change. All that lies in the scan is taken out
    first, then `texts()` writes the texts at their new places, and what was taken out is put down last: nothing lands
    where another thing still has to be taken from, and no picture lies in the way of a text. 30 Dec 2026: each keeps its place
    in the pile. `ready`: the work of lift_group_job(), done while the things were only selected."""
    from . import pdf_edit as pe
    from . import scan_edit
    global last_route
    dx, dy = by
    moved = (dx, dy, dx, dy)
    items = in_pile(doc, items)
    stay = {id(i) for i in lying_on(doc, items)}                   # (31 Dec: they become pictures of their own, at their place)
    route = "changed"
    pngs: dict = {}
    if ready is not None and ready.follow(doc, items, texts):
        lifted, pngs = ready.things, ready.pngs
        route = last_route
    else:
        with scan_edit.together(doc):
            lifted = lift_together(doc, [i for i in items if isinstance(i, ScanPicture)])
            route = last_route if lifted else route
            if texts is not None:
                texts()
                route = "covered" if scan_edit.last_route == "covered" else route
    if stay:
        at = {id(i): n for n, (i, _g) in enumerate(lifted)}
        items = sorted(items + [i for i, _g in lifted if id(i) in stay], key=lambda i: at.get(id(i), len(at)))
    fresh: list = []
    for it in items:
        to = tuple(it.rect) if id(it) in stay else tuple(fitz.Rect(it.rect) + moved)
        got = next((g for i, g in lifted if i is it), None)
        if got is None:
            move(doc, it, to)
        elif got[1] is not None:
            _put_down(doc, it, to, got, pngs=pngs.get(id(it)), fresh=fresh)
        else:                                                      # (a photo: its box)
            _texts_gone(doc, it.page, it.rect)
            xref = scan_edit._put_picture(doc[it.page], _disp(doc[it.page], to), got[0], jpeg=True)
            pe.name_picture(doc, xref, lifted_name(it))
    last_route = route
    forget(doc)


def move(doc: fitz.Document, item, new_rect) -> None:
    from . import pdf_edit as pe
    if isinstance(item, pe.ImageItem):
        pe.move_image(doc, item, tuple(new_rect))
        page = doc[item.page]
        _carry_lines(doc, item.page, _disp(page, item.rect), _disp(page, new_rect), lifted=False)
    elif isinstance(item, ShapeItem):
        if item.kind == "background":
            raise ValueError("The page background stays where it is (it can be deleted)")
        move_shape(doc, item, new_rect)
    elif isinstance(item, ScanPicture):
        move_scan_picture(doc, item, new_rect)
    elif isinstance(item, ScanPaper):
        raise ValueError("The paper stays where it is (Delete makes it white)")
    elif isinstance(item, AnnotItem):
        page = doc[item.page]
        a = _annot(page, item)
        if a is None:
            raise ValueError("This comment isn't there any more")
        if item.kind == "field":
            a.rect = fitz.Rect(new_rect)
            a.update()
        else:
            a.set_rect(fitz.Rect(new_rect))
            a.update()
    elif isinstance(item, TableItem):
        from . import page_table
        page_table.move(doc, item, new_rect)
    forget(doc)


def duplicate(doc: fitz.Document, item, new_rect) -> None:
    from . import pdf_edit as pe
    if isinstance(item, pe.ImageItem):
        xref = doc[item.page].insert_image(fitz.Rect(new_rect), stream=pe.image_bytes(doc, item), keep_proportion=False)
        pe.name_picture(doc, xref, item.name)
    elif isinstance(item, ShapeItem):
        if item.kind == "background":
            raise ValueError("The page background can't be copied")
        copy_shape(doc, item, new_rect)
    elif isinstance(item, ScanPicture):
        move_scan_picture(doc, item, new_rect, copy=True)
    elif isinstance(item, AnnotItem):
        raise ValueError("Comments and form fields can't be copied here")
    forget(doc)


def replace(doc: fitz.Document, item, path: str, keep_aspect: bool = True) -> None:
    """Swap the object for a picture file (in its place)."""
    from . import pdf_edit as pe
    if isinstance(item, AnnotItem):
        raise ValueError("A comment or form field can't be swapped for a picture")
    if isinstance(item, pe.ImageItem):
        pe.replace_image(doc, item, path, keep_aspect)
    else:
        remove(doc, item)
        doc[item.page].insert_image(fitz.Rect(item.rect), filename=path, keep_proportion=keep_aspect)
    forget(doc)


def erase_area(doc: fitz.Document, pno: int, rect, stroke=None, width: float = 0.0, done=None) -> str:
    """Whiteout for real: on a scan the area is painted with the paper around it (fill_area); on any other page
    everything in it is removed – text and the pictures' pixels there – and the area is filled with the colour
    of the page around it. Returns what was done (for the message)."""
    page = doc[pno]
    r = fitz.Rect(rect) & page.rect
    if r.is_empty:
        return ""
    if _mostly_scan(doc, pno, r):                        # a scan: its own pixels there become paper
        fill_area(doc, pno, r, stroke, width, done)
        return "scan"
    if stroke is not None:                               # Phase 133A: the brush on any other page
        _brush_text(doc, pno, stroke, width)
        if not _bare(page, r):
            _erase_look(doc, pno, r, stroke, width, done)
        forget(doc)
        return "page"
    col = _page_colour_around(page, r)
    # Phase 109.5 (the owner: "this is more area than the user have selected"): MuPDF takes out every letter whose
    # box only touches the area – and a letter's box is the font's full height, so a tight box around one line
    # also took the lines above and below it ("Government of West Bengal" went with a word of the line under it).
    # The letters are taken out first, only those whose middle lies in the area (a tiny mark at each one's
    # middle, never touching a letter that stays); then the area itself becomes paper – pictures' pixels and the
    # drawings it covers – with the text left alone.
    marks = _erase_marks(page, r)
    if marks:
        for m in marks:
            page.add_redact_annot(m, fill=False)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                              text=fitz.PDF_REDACT_TEXT_REMOVE)
    if _bare(page, r):                                   # Phase 133A: only text was there – no coloured box needed
        forget(doc)
        return "page"
    if _cv2() is not None and _in_one_picture(page, r):  # … or a part of one picture: its own pixels, no box either
        _erase_look(doc, pno, r, done=done)
        forget(doc)
        return "page"
    page.add_redact_annot(r, fill=col)
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS, graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                          text=fitz.PDF_REDACT_TEXT_NONE)
    forget(doc)
    return "page"


def _bare(page: fitz.Page, r: fitz.Rect) -> bool:
    """Whether an area shows one even colour (nothing but the page's own background is there)."""
    np = _np()
    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=_disp(page, r), alpha=False, colorspace=fitz.csRGB, annots=False)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n).reshape(-1, pix.n)
    return a.size == 0 or int((a.max(axis=0).astype(int) - a.min(axis=0)).max()) <= 3


def _in_one_picture(page: fitz.Page, r: fitz.Rect) -> bool:
    from . import scan_edit
    try:
        return not any(fitz.Rect(d["rect"]).intersects(r) for d in page.get_drawings()) and \
            scan_edit._scan_picture(page, _disp(page, r)) is not None
    except Exception:  # noqa: BLE001
        return False


def _erase_look(doc, pno: int, r, stroke=None, width: float = 0.0, done=None) -> None:
    """What an area shows, erased as on a scan (scan_fill.erase) – in the picture there, else laid over it."""
    from . import scan_fill
    disp = _disp(doc[pno], r)

    def work(img, to_px):
        H, W = img.shape[:2]
        return done if _fits(done, img) else scan_fill.erase(img, _area_pixels(to_px, W, H, disp, stroke, width))
    change_pixels(doc, pno, disp, work)


def _erase_marks(page: fitz.Page, r: fitz.Rect) -> list:
    """Phase 109.5: a tiny mark at the middle of every letter whose middle lies in `r` – placed where no letter
    that stays reaches (a letter's box is the font's whole height, so the lines above and below overlap it)."""
    from .pdf_edit import TEXT_ONLY
    inside, outside = [], []
    near = r + (-40, -40, 40, 40)
    for blk in page.get_text("rawdict", clip=near, flags=TEXT_ONLY).get("blocks", []):
        for ln in blk.get("lines", []):
            for sp in ln.get("spans", []):
                for ch in sp.get("chars", []):
                    b = fitz.Rect(ch["bbox"])
                    if b.is_empty or b.is_infinite:
                        continue
                    if not ch["c"].strip():
                        if r.contains((b.tl + b.br) / 2):
                            inside.append(b)                     # (a space: taken with its words)
                        continue
                    (inside if r.contains((b.tl + b.br) / 2) else outside).append(b)
    marks = []
    for b in inside:
        cx, cy = (b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2
        d = max(0.15, min(b.width, b.height) * 0.08)
        for fx, fy in ((0.5, 0.5), (0.5, 0.42), (0.5, 0.58), (0.42, 0.5), (0.58, 0.5), (0.5, 0.35), (0.5, 0.65)):
            px, py = b.x0 + fx * b.width, b.y0 + fy * b.height
            m = fitz.Rect(px - d, py - d, px + d, py + d)
            if not any(m.intersects(o) for o in outside):
                marks.append(m)
                break
        else:                                                    # (no free spot: only its very middle)
            marks.append(fitz.Rect(cx - 0.1, cy - 0.1, cx + 0.1, cy + 0.1))
    return marks


def _mostly_scan(doc, pno, r) -> bool:
    base = scan_base(doc, pno)
    return base is not None and fitz.Rect(base[1]).contains(r)


def _page_colour_around(page: fitz.Page, r: fitz.Rect) -> tuple:
    np = _np()
    ring = 4.0
    outer = (r + (-ring, -ring, ring, ring)) & page.rect
    pix = page.get_pixmap(matrix=fitz.Matrix(1, 1), clip=outer, alpha=False, colorspace=fitz.csRGB)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    edge = np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]]).astype(np.float32)
    lum = edge.mean(axis=1)
    light = edge[lum >= np.percentile(lum, 50)]
    c = np.median(light, axis=0) / 255.0 if len(light) else np.array([1.0, 1.0, 1.0])
    return tuple(float(v) for v in c)


# ------------------------------------------------------------------ copy & paste (also to another page)
def make_clip(doc: fitz.Document, items) -> dict:
    """What Ctrl+C keeps: each thing on its own (pixels, the drawing's commands, the text with its font), so
    it can be pasted after undo, on another page, or after the page changed."""
    from . import page_tree
    from . import pdf_edit as pe
    out = []
    pno = None
    items = in_pile(doc, [i for i in items if not isinstance(i, pe.TextBlock)]) + [i for i in items if isinstance(i, pe.TextBlock)]
    mine = {id(i) for i in items}
    scans = {id(i): got for i, got in lift_together(doc, [i for i in items if isinstance(i, ScanPicture)], heal=False) if id(i) in mine}
    for it in items:
        pno = it.page if pno is None else pno
        r = tuple(it.box) if isinstance(it, pe.TextBlock) else tuple(it.rect)
        if isinstance(it, pe.ImageItem):
            out.append({"kind": "picture", "png": pe.image_bytes(doc, it), "rect": r, "name": it.name, "path": it.path,
                        "what": it.part.split(" ")[0]})
        elif isinstance(it, ShapeItem):
            if it.kind == "background":
                continue
            tmp = _shape_pdf(doc, it)
            try:
                out.append({"kind": "drawing", "pdf": tmp.tobytes(), "rect": r})
            finally:
                tmp.close()
        elif isinstance(it, ScanPicture):
            if id(it) not in scans:                          # (next to nothing there: its box)
                rgb, box = _cut_out(doc[it.page], it.rect)
                scans[id(it)] = rgb, None, box
            own, alpha, where = scans[id(it)]
            w = fitz.Rect(where) * doc[it.page].derotation_matrix
            w.normalize()                                    # (Phase 133A: a copied stamp brings no paper along)
            out.append({"kind": "scan", "rgb": own, "alpha": alpha, "rect": tuple(w), "name": lifted_name(it)})
            if _exact(it):
                out[-1].update(name=page_tree.name_of(doc, it), path=page_tree.path_of(doc, it), what=it.thing.what)
        elif isinstance(it, TableItem):
            from . import page_table
            out.append({"kind": "table", "model": page_table.model(doc, it), "rect": r})
        elif isinstance(it, pe.TextBlock):
            choice = pe.font_for(doc, it, it.text, it.bold, it.italic)
            out.append({"kind": "text", "block": it, "choice": choice, "rect": r})
    return {"doc": id(doc), "page": pno, "items": out}


def paste_clip(doc: fitz.Document, pno: int, clip: dict, offset=0.0) -> list:
    """Put what was copied on page `pno` (moved by `offset` points down and right – or (dx, dy): Phase 72's
    Ctrl / Alt + drag). Returns the new boxes."""
    import dataclasses

    from . import pdf_edit as pe
    from . import scan_edit
    page = doc[pno]
    placed = []
    dx, dy = (float(offset[0]), float(offset[1])) if isinstance(offset, (tuple, list)) else (offset, offset)
    from . import page_tree
    root = page_tree.copied_group(doc, pno, [e.get("path") or () for e in clip.get("items", [])]) if clip.get("group") else None

    def mark(xref, e) -> None:
        """(31 Dec 2026: the copy of a group is a group of its own in the tree, its parts keep their names)"""
        pe.name_picture(doc, xref, e.get("name", ""))
        if e.get("what"):
            doc.xref_set_key(xref, "RangvoPart", fitz.get_pdf_str(e["what"]))
        if root is not None:
            page_tree.set_path(doc, xref, (root[0], *e["path"][root[1]:]))
    for e in clip.get("items", []):
        r = fitz.Rect(e["rect"]) + (dx, dy, dx, dy)
        if e["kind"] == "picture":
            mark(page.insert_image(r, stream=e["png"], keep_proportion=False), e)
        elif e["kind"] == "drawing":
            tmp = fitz.open("pdf", e["pdf"])
            try:
                _show_shape(doc, pno, tmp, e["rect"], r)
            finally:
                tmp.close()
        elif e["kind"] == "scan":
            xref = scan_edit._put_picture(page, _disp(page, r), e["rgb"], e.get("alpha"), jpeg=e.get("alpha") is None)
            mark(xref, e)
        elif e["kind"] == "table":
            from . import page_table
            page_table.paste(doc, pno, e["model"], r)
        elif e["kind"] == "text":
            b = e["block"]
            moved = dataclasses.replace(b, page=pno)
            base = (b.baseline + dy) if b.baseline is not None and b.angle == 0 else None
            pe._write(page, r, b.text, e["choice"], b.size, b.color, b.bold, b.italic, b.align, baseline=base,
                      angle=b.angle, line_height=b.line_height, single=moved.single)
        placed.append(tuple(r))
    forget(doc)
    return placed


# ------------------------------------------------------------------ pictures: crop, turn, flip
def _picture_pil(doc, item):
    from io import BytesIO

    from PIL import Image

    from . import pdf_edit as pe
    return Image.open(BytesIO(pe.image_bytes(doc, item))).convert("RGBA")


def _put_back(doc, item, img, rect) -> None:
    from . import pdf_edit as pe
    pe._Spot(doc, item).fill(lambda: pe.insert_see_through(doc[item.page], rect, img))
    forget(doc)


def crop_picture(doc: fitz.Document, item, keep_rect) -> None:
    """Keep only the part of a picture inside `keep_rect` (page coordinates)."""
    from . import pdf_edit as pe
    if not isinstance(item, pe.ImageItem):
        raise ValueError("Only pictures can be cropped")
    r = fitz.Rect(item.rect)
    k = fitz.Rect(keep_rect) & r
    if k.is_empty or k.width < 2 or k.height < 2:
        raise ValueError("Drag the crop box over the picture")

    img = _picture_pil(doc, item)                         # (as it is seen: turned / mirrored like on the page)
    W, H = img.size
    fx0, fx1 = (k.x0 - r.x0) / r.width, (k.x1 - r.x0) / r.width
    fy0, fy1 = (k.y0 - r.y0) / r.height, (k.y1 - r.y0) / r.height
    box = (int(round(fx0 * W)), int(round(fy0 * H)), max(int(round(fx0 * W)) + 1, int(round(fx1 * W))),
           max(int(round(fy0 * H)) + 1, int(round(fy1 * H))))
    _put_back(doc, item, img.crop(box), k)


def turn_picture(doc: fitz.Document, item, quarter_turns: int = 1) -> None:
    """Turn a picture by 90° steps clockwise; it stays centred where it was."""
    from PIL import Image
    img = _picture_pil(doc, item)
    for _ in range(quarter_turns % 4):
        img = img.transpose(Image.Transpose.ROTATE_270)
    r = fitz.Rect(item.rect)
    _turn_lines(doc, item.page, r, (r.tl + r.br) / 2, 90.0 * (quarter_turns % 4))
    if quarter_turns % 2:
        c = (r.tl + r.br) / 2
        r = fitz.Rect(c.x - r.height / 2, c.y - r.width / 2, c.x + r.height / 2, c.y + r.width / 2)
    _put_back(doc, item, img, r)


def _pil_of(doc: fitz.Document, xref: int):
    """A picture in the file with its see-through part, as a PIL picture."""
    from PIL import Image
    pix = fitz.Pixmap(doc, xref)
    if pix.colorspace is None or pix.n - pix.alpha != 3:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    mask = doc.xref_get_key(xref, "SMask")
    if mask[0] == "xref":
        m = fitz.Pixmap(doc, int(mask[1].split()[0]))
        # (30 Dec 2026: joined by MuPDF the colours of half see-through pixels came out darkened, a bit more at every turn)
        img = Image.frombytes("RGB", (pix.width, pix.height), fitz.Pixmap(pix, 0).samples if pix.alpha else pix.samples)
        a = Image.frombytes("L", (m.width, m.height), m.samples)
        img.putalpha(a if a.size == img.size else a.resize(img.size))
        return img
    return Image.frombytes("RGBA" if pix.alpha else "RGB", (pix.width, pix.height), pix.samples)


def _turned_from(doc: fitz.Document, item) -> tuple:
    """(the picture this one was turned from – its xref, or 0; by how much; its size then) – see rotate_picture()."""
    try:
        kind, v = doc.xref_get_key(item.xref, "RangvoFrom")
        if item.xref and kind == "xref":
            deg, w, h, bw, bh = (float(x) for x in doc.xref_get_key(item.xref, "RangvoTurn")[1].strip("[]").split())
            r = fitz.Rect(item.rect)                         # (made larger or smaller since: the first one too)
            k = ((r.width / max(0.1, bw)) * (r.height / max(0.1, bh))) ** 0.5
            return int(v.split()[0]), deg, w * k, h * k
    except Exception:  # noqa: BLE001
        pass
    r = fitz.Rect(item.rect)
    return 0, 0.0, r.width, r.height


def _same_look(a, b) -> bool:
    np = _np()
    a, b = (np.asarray(x.convert("RGBA").resize((48, 48)), dtype=np.int16) for x in (a, b))
    return float(np.abs(a - b).mean()) < 6


def picture_angle(doc: fitz.Document, item) -> float:
    """How far a picture was turned with rotate_picture() (degrees clockwise)."""
    return _turned_from(doc, item)[1]


def _turn_lines(doc, pno: int, box, centre, degrees: float) -> None:
    """The texts on a lifted thing turn with it (they stay editable)."""
    from . import scan_edit
    page = doc[pno]
    box = _disp(page, box) + (-3, -3, 3, 3)
    c = fitz.Point(centre) * page.rotation_matrix
    t = math.radians(degrees)
    lines, changed = scan_edit.load(doc, pno), False
    for ln in lines:
        if ln.get("path") and ln.get("pic") and box.contains(fitz.Rect(ln["rect"])):
            ln["path"] = dict(ln["path"], pts=[
                [round(c.x + (x - c.x) * math.cos(t) - (y - c.y) * math.sin(t), 2),
                 round(c.y + (x - c.x) * math.sin(t) + (y - c.y) * math.cos(t), 2)] for x, y in ln["path"]["pts"]])
            scan_edit.place_curve(ln)
            changed = True
    if changed:
        scan_edit.save_lines(doc, pno, lines)


def rotate_picture(doc: fitz.Document, item, degrees: float) -> fitz.Rect:
    """Phase 133A: turn a picture (a lifted stamp, a seal, any other) by any angle, clockwise, round its middle. Always worked
    out from the picture as it was first – turning it ten times doesn't blur it. Returns where it lies now."""
    from PIL import Image
    from . import pdf_edit as pe
    first, had, w, h = _turned_from(doc, item)
    deg = ((had + float(degrees)) + 180) % 360 - 180
    img = _pil_of(doc, first) if first else _picture_pil(doc, item)
    r = fitz.Rect(item.rect)
    c = (r.tl + r.br) / 2
    page = doc[item.page]
    if not first and item.inline < 0 and item.xref and not page.rotation:
        raw = _pil_of(doc, item.xref)                        # (only when it lies upright: else its pixels aren't what is seen)
        if raw.size == img.size and _same_look(raw, img):
            first = item.xref
    out = img.convert("RGBA")
    if abs(deg) > 0.01:
        kx, ky = out.width / max(0.1, w), out.height / max(0.1, h)       # pixels per point, both ways the same first
        k = max(kx, ky)
        if abs(kx - ky) > 0.01 * k:
            out = out.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
        out = out.rotate(-deg, resample=Image.BICUBIC, expand=True)
        new = fitz.Rect(0, 0, out.width / k, out.height / k)
    else:
        new = fitz.Rect(0, 0, w, h)
    new = new + (c.x - new.width / 2, c.y - new.height / 2, c.x - new.width / 2, c.y - new.height / 2)
    xref = pe._Spot(doc, item).fill(lambda: pe.insert_see_through(doc[item.page], new, out))
    _turn_lines(doc, item.page, r, c, float(degrees))
    if first and abs(deg) > 0.01:
        doc.xref_set_key(xref, "RangvoFrom", f"{first} 0 R")
        doc.xref_set_key(xref, "RangvoTurn", f"[{deg:.3f} {w:.3f} {h:.3f} {new.width:.3f} {new.height:.3f}]")
    forget(doc)
    return new


def layer(doc: fitz.Document, item, front: bool) -> None:
    """Phase 72: Bring to front / Send to back – the object is placed again in the same box, above everything else
    on the page or under everything (pictures keep their pixels, drawings their own commands)."""
    from . import pdf_edit as pe
    if isinstance(item, pe.ImageItem):
        data = pe.image_bytes(doc, item)
        base = scan_base(doc, item.page)
        marks = pe.marks_of(doc, item.xref)
        pe._remove_one(doc, item)
        xref = doc[item.page].insert_image(fitz.Rect(item.rect), stream=data, keep_proportion=False, overlay=front)
        pe.name_picture(doc, xref, item.name)
        pe.put_marks(doc, xref, marks)
        if not front and base is not None:                 # (30 Dec: right above the scan – under it, it was simply gone)
            pe.lift_over(doc, item.page, base[0].get("xref"), xref)
    elif isinstance(item, ShapeItem):
        if item.kind == "background":
            raise ValueError("The page background is always at the back")
        move_shape(doc, item, item.rect, overlay=front)
    elif isinstance(item, ScanPicture):
        if not front:
            raise ValueError("A photo inside a scan can't go under the scan itself – bring it to the front, or "
                             "move it first")
        move_scan_picture(doc, item, item.rect)
    elif isinstance(item, TableItem):
        from . import page_table
        page_table.layer(doc, item, front)
    else:
        raise ValueError("Text stays where it is in the order – move or copy it instead")
    forget(doc)


def flip(doc: fitz.Document, item, horizontal: bool = True) -> None:
    """Phase 72: mirror a picture (its pixels) or a drawing (its commands) in its own box."""
    from . import pdf_edit as pe
    if isinstance(item, pe.ImageItem):
        flip_picture(doc, item, horizontal)
    elif isinstance(item, ShapeItem) and item.kind != "background":
        move_shape(doc, item, item.rect, flip="h" if horizontal else "v")
    elif isinstance(item, ScanPicture):
        move_scan_picture(doc, item, item.rect)          # (cut out first – it becomes a picture of its own)
        found = [o for o in pe.images(doc, item.page) if _close_rect(o.rect, item.rect)]
        if not found:
            raise ValueError("This part of the scan couldn't be mirrored")
        flip_picture(doc, found[-1], horizontal)
    else:
        raise ValueError("Only pictures and drawings can be mirrored")
    forget(doc)


def _close_rect(a, b, tol: float = 1.5) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(fitz.Rect(a), fitz.Rect(b)))


def cut_picture(doc: fitz.Document, item, corners, perspective: bool = True) -> fitz.Rect:
    """Phase 72: keep the part of a picture inside four corners (page coordinates, any order). Perspective: the
    four corners become a straight rectangle (a crooked document photographed at an angle) – placed in the box
    around the corners, its own proportions kept; else the rectangle around them (as crop_picture). Returns where
    the result is."""
    from . import docscan as ds
    from . import pdf_edit as pe
    if not isinstance(item, pe.ImageItem):
        raise ValueError("Only pictures can be cut")
    pts = [fitz.Point(*p) for p in corners]
    box = fitz.Rect(min(p.x for p in pts), min(p.y for p in pts), max(p.x for p in pts), max(p.y for p in pts))
    box &= fitz.Rect(item.rect)
    if box.is_empty or box.width < 2 or box.height < 2:
        raise ValueError("Put the corners over the picture")
    if not perspective:
        crop_picture(doc, item, tuple(box))
        return box
    np = _np()
    img = _picture_pil(doc, item)
    W, H = img.size
    r = fitz.Rect(item.rect)
    quad = [[min(1.0, max(0.0, (p.x - r.x0) / r.width)), min(1.0, max(0.0, (p.y - r.y0) / r.height))] for p in pts]
    arr = np.array(img)                                  # RGBA
    out = ds.warp(arr, quad)
    from PIL import Image
    res = Image.fromarray(out)
    oh, ow = out.shape[:2]
    k = min(box.width / max(1, ow), box.height / max(1, oh))       # its own proportions, inside the corners' box
    w, h = ow * k, oh * k
    c = (box.tl + box.br) / 2
    place = fitz.Rect(c.x - w / 2, c.y - h / 2, c.x + w / 2, c.y + h / 2)
    _put_back(doc, item, res, place)
    return place


def flip_picture(doc: fitz.Document, item, horizontal: bool = True) -> None:
    from PIL import Image
    img = _picture_pil(doc, item)
    img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT if horizontal else Image.Transpose.FLIP_TOP_BOTTOM)
    _carry_lines(doc, item.page, _disp(doc[item.page], item.rect), None, lifted=False)     # (mirrored letters: a picture only)
    _put_back(doc, item, img, item.rect)
