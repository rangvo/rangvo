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

from dataclasses import dataclass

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
    return isinstance(item, (ImageItem, ShapeItem, ScanPicture, ScanPaper, AnnotItem))


def label(item) -> str:
    """Its name in the "Objects on this page" list."""
    from .pdf_edit import ImageItem, TextBlock
    if isinstance(item, TextBlock):
        t = " ".join(item.text.split())
        return f"Text: {t[:38]}{'…' if len(t) > 38 else ''}"
    if isinstance(item, ImageItem):
        return f"Picture {item.width} × {item.height}" + (" (inline)" if item.inline >= 0 else "")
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
        return "Photo in the scan" if item.auto else "Area of the scan"
    if isinstance(item, ScanPaper):
        return "Paper – the scan's background"
    if isinstance(item, AnnotItem):
        return item.what + (f": {item.text}" if item.text else "")
    return "?"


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
    out = _find_shapes(doc, pno)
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
        for i, d in enumerate(page.get_drawings()):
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
            for j in members[k + 1:]:
                if root(i) != root(j) and touch(i, j):
                    parent[root(i)] = root(j)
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
    page = doc[pno]
    key = ("scan", pno, _page_key(page))
    cache = _cache(doc)
    if key in cache:
        return cache[key]
    try:
        out = _find_scan_pictures(doc, pno)
    except Exception:  # noqa: BLE001
        out = []
    cache[key] = out
    return out


def _find_scan_pictures(doc: fitz.Document, pno: int) -> list[ScanPicture]:
    np, cv2 = _np(), _cv2()
    if cv2 is None:
        return []
    base = scan_base(doc, pno)
    if base is None:
        return []
    page = doc[pno]
    disp_page = page.rect * page.rotation_matrix
    disp_page.normalize()
    z = min(3.0, 1100.0 / max(1.0, max(disp_page.width, disp_page.height)))
    pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False, colorspace=fitz.csRGB)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    H, W = gray.shape
    paper = float(np.percentile(gray, 90))
    ink = float(np.percentile(gray, 3))
    if paper - ink < 40:
        return []                                       # an even picture all over (a photo page): no parts
    dark = gray < paper - 38
    colour = (hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 40)
    mask = (dark | colour).astype(np.uint8)
    k = max(3, int(0.012 * W))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    closed = cv2.morphologyEx(closed, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, _c = cv2.connectedComponentsWithStats(closed, connectivity=8)
    text_boxes = _ocr_boxes(doc, pno, z)
    own = []                                            # the other pictures, in the same pixels
    from .pdf_edit import image_infos
    for info in image_infos(doc, pno):
        r = fitz.Rect(info.get("bbox") or (0, 0, 0, 0))
        if r.is_empty or (info.get("xref") and info["xref"] == base[0].get("xref") and r == fitz.Rect(base[0]["bbox"])):
            continue
        dr = r * page.rotation_matrix * fitz.Matrix(z, z)
        dr.normalize()
        own.append(tuple(dr))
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
        unrot = disp * page.derotation_matrix
        unrot.normalize()
        out.append(ScanPicture(pno, tuple(unrot), True))
    # Phase 73: documents lying on the scanned sheet (ID cards, a ration card, receipts) – mostly printed text on a
    # tinted card, so the photo test above doesn't take them
    for (x0, y0, x1, y1) in _find_documents(rgb):
        if any(_overlap((x0, y0, x1, y1), o) > 0.5 * (x1 - x0) * (y1 - y0) for o in own):
            continue
        d = fitz.Rect(x0 / z, y0 / z, x1 / z, y1 / z) & disp_page
        unrot = d * page.derotation_matrix
        unrot.normalize()
        if any(_overlap(tuple(unrot), o.rect) > 0.5 * abs(unrot) for o in out):
            continue
        out.append(ScanPicture(pno, tuple(unrot), True))
    return out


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
    return [tuple(v * z for v in ln["rect"]) for ln in lines]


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


def fill_area(doc: fitz.Document, pno: int, rect) -> None:
    """Paint an area of a scanned page with the paper around it – in the scan's own pixels when it can be
    changed in place (nothing of the old area stays in the file), else with a patch of paper over it. Text
    written over the area (and the recognised lines inside it) goes too."""
    global last_route
    np = _np()
    from . import scan_edit
    page = doc[pno]
    disp = _disp(page, rect) & _disp(page, page.rect)
    if disp.is_empty:
        return
    got = scan_edit._scan_picture(page, disp)
    if got is not None:
        xref, pix, to_px = got
        W, H, n = pix.width, pix.height, pix.n
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(H, W, n)
        img = img[:, :, 0].copy() if n == 1 else img.copy()
        x0, y0, x1, y1 = scan_edit._px(disp, to_px, W, H)
        if x1 > x0 and y1 > y0:
            from . import scan_fill                          # Phase 104: LaMa, else the paper's light and grain
            img = scan_fill.fill(img, (x0, y0, x1, y1))
            scan_edit._store_picture(doc, xref, img)
        last_route = "changed"
    else:
        z = max(1.0, min(scan_edit.picture_zoom(page, fitz.Rect(rect)), 6.0))
        ring = max(3.0, 0.01 * max(page.rect.width, page.rect.height))
        outer = (disp + (-ring, -ring, ring, ring)) & _disp(page, page.rect)
        around = scan_edit._render(page, outer, z)
        ix0, iy0 = int((disp.x0 - outer.x0) * z), int((disp.y0 - outer.y0) * z)
        ix1 = max(ix0 + 1, int((disp.x1 - outer.x0) * z))
        iy1 = max(iy0 + 1, int((disp.y1 - outer.y0) * z))
        from . import scan_fill
        w, h = max(1, int(round(disp.width * z))), max(1, int(round(disp.height * z)))
        done = scan_fill.fill(np.ascontiguousarray(around[:, :, :3]), (ix0, iy0, ix0 + w, iy0 + h))
        patch = np.ascontiguousarray(done[iy0:iy0 + h, ix0:ix0 + w, :3])
        if patch.shape[0] != h or patch.shape[1] != w:              # (at the picture's edge: the old flat colour)
            col = _paper_around(around, ix0, iy0, ix1, iy1)
            patch = np.empty((h, w, 3), np.uint8)
            patch[:] = col[:3].astype(np.uint8)
        scan_edit._put_picture(page, disp, patch, jpeg=False)
        last_route = "covered"
    unrot = fitz.Rect(rect)
    if page.get_text("text", clip=unrot).strip():          # text written over it earlier (also invisible OCR)
        page.add_redact_annot(unrot, fill=False)
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
    try:
        lines = scan_edit.load(doc, pno)
        keep = [ln for ln in lines if not disp.contains(fitz.Rect(ln["rect"]))]
        if len(keep) != len(lines):
            scan_edit.save_lines(doc, pno, keep)
    except Exception:  # noqa: BLE001
        pass
    forget(doc)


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


def move_scan_picture(doc: fitz.Document, item: ScanPicture, new_rect, copy: bool = False) -> None:
    """Cut the area out of the scan and place it as a picture of its own (in `new_rect`); the paper stays
    behind (not for a copy)."""
    from . import scan_edit
    page = doc[item.page]
    rgb, _disp_old = _cut_out(page, item.rect)
    if not copy:
        fill_area(doc, item.page, item.rect)
    scan_edit._put_picture(page, _disp(page, new_rect), rgb, jpeg=True)
    forget(doc)


# ------------------------------------------------------------------ all objects
def objects(doc: fitz.Document, pno: int) -> list:
    """Everything selectable on the page except text, from the bottom up: page backgrounds, the scan's own
    picture, pictures, photos inside the scan, drawings."""
    from . import pdf_edit as pe
    shp = shapes(doc, pno)
    base = scan_base(doc, pno)
    paper = [ScanPaper(pno, tuple(fitz.Rect(base[0]["bbox"])))] if base is not None else []   # (2.43.1)
    return paper + [s for s in shp if s.kind == "background"] + [s for s in shp if s.kind == "shadow"] + \
        pe.images(doc, pno) + scan_pictures(doc, pno) + [s for s in shp if s.kind == "drawing"] + \
        [s for s in shp if s.kind == "line"] + annotations(doc, pno)          # (Phase 103: they lie on top)


def hit(doc: fitz.Document, pno: int, x: float, y: float):
    """The object under a point: the smallest one there (a logo on a coloured box, a photo inside a scan) –
    the page's background and the scan's own picture only when nothing else is there."""
    pt = fitz.Point(x, y)
    objs = objects(doc, pno)
    lines = [o for o in objs if isinstance(o, ShapeItem) and o.kind == "line" and near_line(o, x, y)]
    if lines:                                           # Phase 94: right on a line – the line (the thinnest one)
        return min(lines, key=lambda o: min(min(fitz.Rect(p).width, fitz.Rect(p).height) for p in o.parts or (o.rect,)))
    found = [o for o in objs if not (isinstance(o, ShapeItem) and o.kind == "line") and fitz.Rect(o.rect).contains(pt)]
    if not found:
        return None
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
        out += [b for b in pe.text_blocks(doc, pno) if box.contains(fitz.Rect(b.rect))]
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
    elif isinstance(item, ShapeItem):
        try:
            remove_shape(doc, item)
        except ValueError:
            for part in (item.parts or (item.rect,)) + tuple(item.forms):
                clear_area(doc, item.page, part, pictures=False, drawings=True)
            last_route = "cleared"
    elif isinstance(item, ScanPicture):
        fill_area(doc, item.page, item.rect)
    elif isinstance(item, ScanPaper):
        from . import page_clean
        if not page_clean.clean(doc, item.page, 1.0, keep_photos=True):
            raise RuntimeError("This scan's paper can't be changed in place (its picture is used twice, turned or "
                               "transparent).")
    elif isinstance(item, AnnotItem):
        page = doc[item.page]
        a = _annot(page, item)
        if a is None:
            raise ValueError("This comment isn't there any more")
        if item.kind == "field":
            page.delete_widget(a)
        else:
            page.delete_annot(a)
    forget(doc)


def move(doc: fitz.Document, item, new_rect) -> None:
    from . import pdf_edit as pe
    if isinstance(item, pe.ImageItem):
        pe.move_image(doc, item, tuple(new_rect))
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
    forget(doc)


def duplicate(doc: fitz.Document, item, new_rect) -> None:
    from . import pdf_edit as pe
    if isinstance(item, pe.ImageItem):
        doc[item.page].insert_image(fitz.Rect(new_rect), stream=pe.image_bytes(doc, item), keep_proportion=False)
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


def erase_area(doc: fitz.Document, pno: int, rect) -> str:
    """Whiteout for real: on a scan the area is painted with the paper around it (fill_area); on any other page
    everything in it is removed – text and the pictures' pixels there – and the area is filled with the colour
    of the page around it. Returns what was done (for the message)."""
    page = doc[pno]
    r = fitz.Rect(rect) & page.rect
    if r.is_empty:
        return ""
    if _mostly_scan(doc, pno, r):                        # a scan: its own pixels there become paper
        fill_area(doc, pno, r)
        return "scan"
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
    page.add_redact_annot(r, fill=col)
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS, graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                          text=fitz.PDF_REDACT_TEXT_NONE)
    forget(doc)
    return "page"


def _erase_marks(page: fitz.Page, r: fitz.Rect) -> list:
    """Phase 109.5: a tiny mark at the middle of every letter whose middle lies in `r` – placed where no letter
    that stays reaches (a letter's box is the font's whole height, so the lines above and below overlap it)."""
    inside, outside = [], []
    near = r + (-40, -40, 40, 40)
    for blk in page.get_text("rawdict", clip=near).get("blocks", []):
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
    from . import pdf_edit as pe
    out = []
    pno = None
    for it in items:
        pno = it.page if pno is None else pno
        r = tuple(it.box) if isinstance(it, pe.TextBlock) else tuple(it.rect)
        if isinstance(it, pe.ImageItem):
            out.append({"kind": "picture", "png": pe.image_bytes(doc, it), "rect": r})
        elif isinstance(it, ShapeItem):
            if it.kind == "background":
                continue
            tmp = _shape_pdf(doc, it)
            try:
                out.append({"kind": "drawing", "pdf": tmp.tobytes(), "rect": r})
            finally:
                tmp.close()
        elif isinstance(it, ScanPicture):
            rgb, _d = _cut_out(doc[it.page], it.rect)
            out.append({"kind": "scan", "rgb": rgb, "rect": r})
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
    for e in clip.get("items", []):
        r = fitz.Rect(e["rect"]) + (dx, dy, dx, dy)
        if e["kind"] == "picture":
            page.insert_image(r, stream=e["png"], keep_proportion=False)
        elif e["kind"] == "drawing":
            tmp = fitz.open("pdf", e["pdf"])
            try:
                _show_shape(doc, pno, tmp, e["rect"], r)
            finally:
                tmp.close()
        elif e["kind"] == "scan":
            scan_edit._put_picture(page, _disp(page, r), e["rgb"], jpeg=True)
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
    from io import BytesIO

    from . import pdf_edit as pe
    buf = BytesIO()
    img.save(buf, "PNG")
    pe._remove_one(doc, item)
    doc[item.page].insert_image(fitz.Rect(rect), stream=buf.getvalue(), keep_proportion=False)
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
    if quarter_turns % 2:
        c = (r.tl + r.br) / 2
        r = fitz.Rect(c.x - r.height / 2, c.y - r.width / 2, c.x + r.height / 2, c.y + r.width / 2)
    _put_back(doc, item, img, r)


def layer(doc: fitz.Document, item, front: bool) -> None:
    """Phase 72: Bring to front / Send to back – the object is placed again in the same box, above everything else
    on the page or under everything (pictures keep their pixels, drawings their own commands)."""
    from . import pdf_edit as pe
    if isinstance(item, pe.ImageItem):
        data = pe.image_bytes(doc, item)
        pe._remove_one(doc, item)
        doc[item.page].insert_image(fitz.Rect(item.rect), stream=data, keep_proportion=False, overlay=front)
    elif isinstance(item, ShapeItem):
        if item.kind == "background":
            raise ValueError("The page background is always at the back")
        move_shape(doc, item, item.rect, overlay=front)
    elif isinstance(item, ScanPicture):
        if not front:
            raise ValueError("A photo inside a scan can't go under the scan itself – bring it to the front, or "
                             "move it first")
        move_scan_picture(doc, item, item.rect)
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
    _put_back(doc, item, img, item.rect)
