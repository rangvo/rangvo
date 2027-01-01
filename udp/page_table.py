"""Phase 143 (the register part): a real, editable table on a PDF page.

A PDF has no tables, only lines and letters. This one is drawn as such – real text and real lines, so every other
program shows, prints, searches and copies it – inside a group (a form XObject) that also carries what the table is: its
columns, rows and cells (the key UDPTable, compressed JSON). So Rangvo can open a cell again after the PDF was saved and
closed, add a row or save the table as Excel or Word. Other programs ignore the key.

The photo a table was made from is NOT kept in the PDF (it would be hidden there, and a person who sends the file
wouldn't know). The editor remembers it while the file is open, for the little pictures beside doubtful cells.

Doubtful cells ("q": 1) are orange on the screen only – see gui/table_cells.py; nothing orange is written to the page.
"""
from __future__ import annotations

import base64
import copy
import json
import os
import re
import uuid
import zlib
from dataclasses import dataclass

import pymupdf as fitz

KEY = "UDPTable"
FONT = "Arial"
LINE = 1.24                  # line spacing / size
PAD_X, PAD_Y = 0.38, 0.30    # room inside a cell / size
MOST, LEAST = 11.0, 4.5      # points


@dataclass
class TableItem:
    page: int
    rect: tuple
    xref: int
    rows: int = 0
    cols: int = 0
    doubts: int = 0


# ================================================================== finding and reading
def tables(doc: fitz.Document, pno: int) -> list[TableItem]:
    """The tables on a page, from the bottom up."""
    from .pdf_edit import memo
    return list(memo(doc, "tables", pno, lambda: _find(doc, pno)))


def _find(doc, pno: int) -> list[TableItem]:
    out = []
    seen = set()
    for x in doc[pno].get_xobjects():
        if x[0] in seen:
            continue
        seen.add(x[0])
        m = _load(doc, x[0])
        if m is not None:
            out.append(TableItem(pno, tuple(m["rect"]), x[0], len(m["rows"]), len(m["cols"]), doubts(m)))
    return out


def _load(doc, xref: int) -> dict | None:
    try:
        typ, val = doc.xref_get_key(xref, KEY)
        if typ != "string" or not val:
            return None
        m = json.loads(zlib.decompress(base64.b64decode(val)).decode("utf-8"))
        return m if m.get("v") == 1 and m.get("rows") and m.get("cols") else None
    except Exception:  # noqa: BLE001  (a damaged key: then it is simply a drawing)
        return None


def model(doc, item: TableItem) -> dict:
    m = _load(doc, item.xref)
    if m is None:
        raise ValueError("This table isn't there any more")
    return m


def table_at(doc, pno: int, x: float, y: float) -> TableItem | None:
    p = fitz.Point(x, y)
    return next((t for t in reversed(tables(doc, pno)) if fitz.Rect(t.rect).contains(p)), None)


def over(doc, pno: int, rect) -> bool:
    """Whether something lies in one of the page's tables (its letters and lines belong to it)."""
    ts = tables(doc, pno)
    if not ts:
        return False
    r = fitz.Rect(rect)
    c = fitz.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
    return any((fitz.Rect(t.rect) + (-1.5, -1.5, 1.5, 1.5)).contains(c) for t in ts)


def doubts(m: dict) -> int:
    return sum(1 for r in m["rows"] for c in r["cells"] if c.get("q")) + \
        sum(1 for k in ("above", "below") for ln in m.get(k, []) if ln.get("q"))


# ================================================================== where everything goes
_FONTS: dict = {}


def _font(bold: bool) -> tuple:
    from . import pdf_edit as pe
    if bold not in _FONTS:
        ch = pe.match_font(FONT, bold=bold, family=FONT)
        _FONTS[bold] = (ch, ch.font(bold))
    return _FONTS[bold]


def _width(text: str, size: float, bold: bool) -> float:
    return _font(bold)[1].text_length(text, fontsize=size)


def _wrap(text: str, room: float, size: float, bold: bool) -> list[str]:
    out = []
    for para in str(text).split("\n"):
        line = ""
        for w in para.split(" "):
            t = f"{line} {w}" if line else w
            if not line or _width(t, size, bold) <= room:
                line = t
            else:
                out.append(line)
                line = w
        out.append(line)
    return out


def _span_width(ws, c: int, cell: dict) -> float:
    return sum(ws[c:c + max(1, int(cell.get("span", 1)))])


def _columns(m: dict, w: float, size: float) -> list[float]:
    """The columns' widths: as in the picture – but none narrower than its longest word, taken from those with room."""
    ws = [c * w for c in m["cols"]]
    need = []
    for c in range(len(ws)):
        longest = 0.0
        for r in m["rows"]:
            cell = r["cells"][c]
            if cell.get("skip") or cell.get("span", 1) > 1:
                continue
            for word in str(cell.get("t", "")).split():
                longest = max(longest, _width(word, size, bool(r.get("head"))))
        need.append(longest + 2 * PAD_X * size + 0.5)
    lack = sum(max(0.0, n - x) for n, x in zip(need, ws))
    room = sum(max(0.0, x - n) for n, x in zip(need, ws))
    if lack > 0 and room > 0:
        k = min(1.0, lack / room)
        ws = [x + (n - x) * (min(1.0, room / lack)) if n > x else x - (x - n) * k for n, x in zip(need, ws)]
    return ws


def _full(m: dict, ws, size: float) -> int:
    """How many cells need more than one line."""
    n = 0
    for r in m["rows"]:
        for c, cell in enumerate(r["cells"]):
            if cell.get("t") and not cell.get("skip") and not r.get("head"):
                n += _width(cell["t"], size, False) > _span_width(ws, c, cell) - 2 * PAD_X * size
    return n


def layout(m: dict) -> dict:
    """Sizes of everything, in points from the table's top left corner: {"size", "xs", "ys", "h", "above": [(y, size)],
    "below": …, "wrapped": [[lines]]}."""
    x0, y0, x1, y1 = m["rect"]
    turned = m.get("rot", 0) % 180 == 90
    w = float(m.get("w") or ((y1 - y0) if turned else (x1 - x0)))
    size = float(m.get("size") or 0) or _best_size(m, w, float(m.get("room") or 1e9))
    ws = _columns(m, w, size)
    xs = [0.0]
    for x in ws:
        xs.append(xs[-1] + x)
    y = 0.0
    above, below, wrapped, ys = [], [], [], []
    for ln in m.get("above", []):
        s = _line_size(ln, size, w)
        above.append((y, s))
        y += s * LINE
    if above:
        y += size * 0.7
    ys.append(y)
    for r in m["rows"]:
        lines, most = [], 1
        for c, cell in enumerate(r["cells"]):
            got = [] if cell.get("skip") else _wrap(cell.get("t", ""), _span_width(ws, c, cell) - 2 * PAD_X * size, size,
                                                    bool(r.get("head")))
            lines.append(got)
            most = max(most, len(got))
        wrapped.append(lines)
        y += most * size * LINE + 2 * PAD_Y * size
        ys.append(y)
    if m.get("below"):
        y += size * 0.7
    for ln in m.get("below", []):
        s = _line_size(ln, size, w)
        below.append((y, s))
        y += s * LINE
    return {"size": size, "xs": xs, "ys": ys, "h": y, "w": w, "above": above, "below": below, "wrapped": wrapped}


def _line_size(ln: dict, size: float, w: float) -> float:
    s = size * min(1.7, max(0.85, float(ln.get("k", 1.0))))
    wide = _width(ln.get("t", "") or " ", s, bool(ln.get("b")))
    return max(3.5, s * min(1.0, w / wide)) if wide > 0 else s


def _best_size(m: dict, w: float, room: float) -> float:
    cells = sum(1 for r in m["rows"] for c in r["cells"] if c.get("t")) or 1
    best = LEAST
    s = float(m.get("most") or MOST)
    fits = None
    while s >= LEAST - 0.01:
        h = layout(dict(m, size=s, w=w))["h"]
        if h <= room:
            fits = fits or s
            if _full(m, _columns(m, w, s), s) <= 0.08 * cells:
                return s
        s -= 0.5
    if fits:
        best = max(LEAST, min(fits, 8.0 * float(m.get("most") or MOST) / MOST))
    return best


# ================================================================== drawing
def _rgb(c: str) -> tuple:
    return tuple(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))


def _plain_letters(text: str, font) -> bool:
    return all(ch in "\n\u00a0 " or (ord(ch) < 0x0900 or 0x2000 <= ord(ch) < 0x2c00) and font.has_glyph(ord(ch)) for ch in text)


def _picture_of(m: dict, lay: dict) -> fitz.Document:
    """The table drawn on a page of its own size."""
    from . import pdf_edit as pe
    out = fitz.open()
    # (room beside and under it: Bengali and Hindi are laid out in a box that must be larger than the text; cut off below)
    page = out.new_page(width=max(1.0, lay["w"]) + 401, height=max(1.0, lay["h"]) + 81)
    size, xs, ys = lay["size"], lay["xs"], lay["ys"]
    lined = m.get("lined", True)
    sh = page.new_shape()
    for r, row in enumerate(m["rows"]):
        for c, cell in enumerate(row["cells"]):
            if cell.get("skip"):
                continue
            x1 = xs[min(len(xs) - 1, c + max(1, int(cell.get("span", 1))))]
            box = fitz.Rect(xs[c], ys[r], x1, ys[r + 1]) + (0.5, 0.5, 0.5, 0.5)
            if cell.get("bg"):
                sh.draw_rect(box)
                sh.finish(fill=_rgb(cell["bg"]), color=None, width=0)
    for r, row in enumerate(m["rows"]):
        for c, cell in enumerate(row["cells"]):
            if cell.get("skip"):
                continue
            x1 = xs[min(len(xs) - 1, c + max(1, int(cell.get("span", 1))))]
            box = fitz.Rect(xs[c], ys[r], x1, ys[r + 1]) + (0.5, 0.5, 0.5, 0.5)
            if lined:
                sh.draw_rect(box)
                sh.finish(color=(0.15, 0.15, 0.15), width=max(0.4, size * 0.06))
            elif row.get("head") or r + 1 == len(m["rows"]):
                sh.draw_line(box.bl, box.br)
                sh.finish(color=(0.15, 0.15, 0.15), width=max(0.4, size * 0.06))
    sh.commit()
    writer = fitz.TextWriter(page.rect)
    odd = []

    def put(x, base, text, s, bold):
        choice, font = _font(bold)
        if _plain_letters(text, font):
            if text.strip():
                writer.append((x, base), text, font=font, fontsize=s)
        else:
            odd.append((x, base, text, s, bold, choice))
    for key in ("above", "below"):
        for ln, (y, s) in zip(m.get(key, []), lay[key]):
            wide = _width(ln.get("t", ""), s, bool(ln.get("b")))
            x = (lay["w"] - wide) / 2 if ln.get("al") == "center" else 0.0
            put(max(0.0, x) + 0.5, y + s * 0.95 + 0.5, ln.get("t", ""), s, bool(ln.get("b")))
    for r, row in enumerate(m["rows"]):
        bold = bool(row.get("head"))
        for c, cell in enumerate(row["cells"]):
            lines = lay["wrapped"][r][c]
            if cell.get("skip") or not cell.get("t"):
                continue
            x0 = xs[c] + PAD_X * size
            x1 = xs[min(len(xs) - 1, c + max(1, int(cell.get("span", 1))))] - PAD_X * size
            tall = len(lines) * size * LINE
            y = ys[r] + (ys[r + 1] - ys[r] - tall) / 2
            for i, t in enumerate(lines):
                wide = _width(t, size, bold)
                al = cell.get("al", "left")
                x = x0 if al == "left" else x1 - wide if al == "right" else (x0 + x1 - wide) / 2
                put(max(x0, x) + 0.5, y + i * size * LINE + size * 0.97 + 0.5, t, size, bold)
    writer.write_text(page, color=(0, 0, 0))
    for x, base, text, s, bold, choice in odd:               # (Bengali, Hindi …: their letters join, HTML does it)
        pe._write(page, fitz.Rect(x, base - s, page.rect.x1, base + s), text, choice, s, "#000000", bold, False, "left",
                  baseline=base, single=True)
    try:
        out.subset_fonts()
    except Exception:  # noqa: BLE001
        pass
    pe.plain_text_layer(out)          # (Windows' Arial: the hyphens of the dates and the spaces were found as other signs)
    return out


def _resources(doc, page) -> tuple[int, str]:
    """Where the page's list of groups is kept: (xref, path of keys in it)."""
    typ, val = doc.xref_get_key(page.xref, "Resources")
    x, path = (int(val.split()[0]), "") if typ == "xref" else (page.xref, "Resources/")
    typ, val = doc.xref_get_key(x, path + "XObject")
    return (int(val.split()[0]), "") if typ == "xref" else (x, path + "XObject/")


def _draw_on(doc, pno: int, m: dict, put_down: bool) -> int:
    """The table as a group on page `pno`. put_down: also shown there (a new table) – else the caller swaps it in."""
    page = doc[pno]
    lay = layout(m)
    m["size"], m["w"] = lay["size"], lay["w"]
    x0, y0, x1, y1 = m["rect"]
    rot = m.get("rot", 0) % 360
    h = lay["h"]
    if rot == 0:
        r = (x0, y0, x0 + lay["w"], y0 + h)
    elif rot == 90:
        r = (x0, y1 - lay["w"], x0 + h, y1)
    elif rot == 180:
        r = (x1 - lay["w"], y1 - h, x1, y1)
    else:
        r = (x1 - h, y0, x1, y0 + lay["w"])
    m["rect"] = [round(v, 3) for v in r]
    if put_down and not page.is_wrapped:
        page.wrap_contents()
    before = page.get_contents()
    pic = _picture_of(m, lay)
    try:
        page.show_pdf_page(fitz.Rect(r), pic, 0, keep_proportion=False, rotate=rot,
                           clip=fitz.Rect(0, 0, lay["w"] + 1, h + 1))
    finally:
        pic.close()
    page = doc[pno]
    new = [c for c in page.get_contents() if c not in before]
    how = b"\n".join(doc.xref_stream(c) or b"" for c in new).decode("latin-1")
    name = re.findall(r"/([^\s/]+)\s+Do", how)[-1]
    rx, path = _resources(doc, page)
    inner = doc.xref_get_key(rx, path + name)[1]
    x = doc.get_new_xref()
    mb = page.mediabox
    doc.update_object(x, "<</Type/XObject/Subtype/Form/FormType 1/BBox[%g %g %g %g]/Resources<</XObject<</%s %s>>>>>>" % (
        mb.x0 - 2000, mb.y0 - 2000, mb.x1 + 2000, mb.y1 + 2000, name, inner))
    doc.update_stream(x, how.encode("latin-1"))
    _keep(doc, x, m)
    if put_down:
        doc.xref_set_key(rx, path + name, f"{x} 0 R")
        doc.update_stream(new[-1], f"\nq\n/{name} Do\nQ\n".encode())
        for c in new[:-1]:
            doc.update_stream(c, b" ")
    else:
        doc.xref_set_key(rx, path + name, "null")
        doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{c} 0 R" for c in before) + "]")
    return x


def _keep(doc, xref: int, m: dict) -> None:
    raw = zlib.compress(json.dumps(m, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9)
    doc.xref_set_key(xref, KEY, "(" + base64.b64encode(raw).decode() + ")")


def _changed(doc) -> None:
    from . import page_objects, pdf_edit
    pdf_edit.bump(doc)
    page_objects.forget(doc)


def put(doc: fitz.Document, pno: int, rect, m: dict) -> TableItem:
    """A new table where `rect` is (unturned page coordinates); it grows down as far as it must."""
    m = copy.deepcopy(m)
    rot = doc[pno].rotation % 360
    r = fitz.Rect(rect)
    m["rot"] = rot
    m["rect"] = list(r)
    m["w"], m["room"] = (r.height, r.width) if rot % 180 == 90 else (r.width, r.height)
    m["id"] = m.get("id") or uuid.uuid4().hex[:12]
    m.pop("size", None)
    # (a photo opened on its own makes a page of twice or three times A4: the letters grow with the sheet)
    m["most"] = round(MOST * max(1.0, min(doc[pno].rect.width, doc[pno].rect.height) / 612), 1)
    for k in ("boxes", "area", "left_out", "digital", "tall"):
        m.pop(k, None)
    for ln in m.get("above", []):
        if ln.get("k", 1) >= 1.25:
            ln["b"], ln["al"] = 1, "center"
    x = _draw_on(doc, pno, m, True)
    _changed(doc)
    return next(t for t in tables(doc, pno) if t.xref == x)


def update(doc: fitz.Document, item: TableItem, m: dict) -> TableItem:
    """The table drawn again with what changed, in its place in the page's order."""
    x = _draw_on(doc, item.page, m, False)
    kind, stands = doc.xref_get_key(item.xref, "Matrix")      # (30 Dec: on a page made another size – page_crop.carry)
    doc.update_object(item.xref, doc.xref_object(x, compressed=True))
    if kind == "array":
        doc.xref_set_key(item.xref, "Matrix", stands)
    doc.update_stream(item.xref, doc.xref_stream(x))
    _keep(doc, item.xref, m)
    doc.update_object(x, "<<>>")
    _changed(doc)
    got = next((t for t in tables(doc, item.page) if t.xref == item.xref), None)
    if got is None:
        raise ValueError("The table couldn't be changed")
    return got


def remove(doc: fitz.Document, item: TableItem) -> None:
    model(doc, item)
    page = doc[item.page]
    rx, path = _resources(doc, page)
    for x in page.get_xobjects():
        if x[0] == item.xref:
            name = x[1]
            for c in page.get_contents():
                raw = doc.xref_stream(c) or b""
                new = re.sub(rb"/" + re.escape(name.encode()) + rb"\s+Do\b", b"", raw)
                if new != raw:
                    doc.update_stream(c, new)
            doc.xref_set_key(rx, path + name, "null")
    doc.update_object(item.xref, "<<>>")
    _changed(doc)


def move(doc: fitz.Document, item: TableItem, new_rect) -> TableItem:
    """To another place. A box of another width gives the columns that width (the letters keep their size unless they
    no longer fit)."""
    m = model(doc, item)
    old, new = fitz.Rect(item.rect), fitz.Rect(new_rect)
    turned = m.get("rot", 0) % 180 == 90
    wide = new.height if turned else new.width
    if abs(new.width - old.width) > 0.6 or abs(new.height - old.height) > 0.6:
        m["w"] = max(24.0, wide)
        k = m["w"] / max(1.0, old.height if turned else old.width)
        m["size"] = min(24.0 * float(m.get("most") or MOST) / MOST, max(LEAST, float(m.get("size", 9)) * k))
    m["rect"] = list(new)
    return update(doc, item, m)


def layer(doc: fitz.Document, item: TableItem, front: bool) -> None:
    """Above everything else on the page, or under it."""
    m = model(doc, item)
    remove(doc, item)
    before = doc[item.page].get_contents()
    paste(doc, item.page, m, item.rect)
    if not front:
        page = doc[item.page]
        new = [c for c in page.get_contents() if c not in before]
        doc.xref_set_key(page.xref, "Contents", "[" + " ".join(f"{c} 0 R" for c in new + before) + "]")
        _changed(doc)


def duplicate(doc: fitz.Document, item: TableItem, pno: int, new_rect) -> TableItem:
    m = model(doc, item)
    return paste(doc, pno, m, new_rect)


def paste(doc: fitz.Document, pno: int, m: dict, rect) -> TableItem:
    m = copy.deepcopy(m)
    m["id"] = uuid.uuid4().hex[:12]
    m["rect"] = list(fitz.Rect(rect))
    x = _draw_on(doc, pno, m, True)
    _changed(doc)
    return next(t for t in tables(doc, pno) if t.xref == x)


# ================================================================== cells
def _to_page(m: dict, u0, v0, u1, v1) -> fitz.Rect:
    """A box measured from the table's top left corner, in page coordinates."""
    x0, y0, x1, y1 = m["rect"]
    rot = m.get("rot", 0) % 360
    if rot == 0:
        r = fitz.Rect(x0 + u0, y0 + v0, x0 + u1, y0 + v1)
    elif rot == 90:
        r = fitz.Rect(x0 + v0, y1 - u1, x0 + v1, y1 - u0)
    elif rot == 180:
        r = fitz.Rect(x1 - u1, y1 - v1, x1 - u0, y1 - v0)
    else:
        r = fitz.Rect(x1 - v1, y0 + u0, x1 - v0, y0 + u1)
    return r


def places(m: dict) -> list[tuple]:
    """Every place that can be typed in: [(row, column, box on the page)] – row "above" / "below" for the lines of text
    round the table (column = which of them)."""
    lay = layout(m)
    xs, ys = lay["xs"], lay["ys"]
    out = [("above", i, _to_page(m, 0, y, lay["w"], y + s * LINE)) for i, (y, s) in enumerate(lay["above"])]
    for r, row in enumerate(m["rows"]):
        for c, cell in enumerate(row["cells"]):
            if not cell.get("skip"):
                x1 = xs[min(len(xs) - 1, c + max(1, int(cell.get("span", 1))))]
                out.append((r, c, _to_page(m, xs[c], ys[r], x1, ys[r + 1])))
    return out + [("below", i, _to_page(m, 0, y, lay["w"], y + s * LINE)) for i, (y, s) in enumerate(lay["below"])]


def cell_of(m: dict, r, c) -> dict:
    return m[r][c] if isinstance(r, str) else m["rows"][r]["cells"][c]


def set_text(m: dict, r, c, text: str) -> None:
    cell = cell_of(m, r, c)
    cell["t"] = " ".join(text.split("\n")).strip() if not isinstance(r, str) else text.strip()
    cell.pop("q", None)


def add_row(m: dict, at: int) -> None:
    like = m["rows"][min(max(0, at - 1), len(m["rows"]) - 1)]
    m["rows"].insert(at, {"head": False, "cells": [{"t": "", "al": c.get("al", "left")} for c in like["cells"]]})


def delete_row(m: dict, at: int) -> None:
    if len(m["rows"]) < 2:
        raise ValueError("This is the only row – delete the table instead")
    m["rows"].pop(at)


def replace_words(m: dict, find: str, new: str, match_case: bool = True, whole: bool = False) -> int:
    pat = re.escape(find)
    rx = re.compile(rf"(?<!\w){pat}(?!\w)" if whole else pat, 0 if match_case else re.I)
    n = 0
    for part in [c for r in m["rows"] for c in r["cells"]] + m.get("above", []) + m.get("below", []):
        t, k = rx.subn(lambda _m: new, part.get("t", ""))
        if k:
            part["t"] = t
            n += k
    return n


# ================================================================== Excel and Word
_DATE = re.compile(r"^(\d{1,2})([-./])(\d{1,2})\2(\d{4}|\d{2})$")
_THOUSANDS = re.compile(r"^-?(\d{1,3}(,\d{2,3})+|\d+)(\.\d+)?$")


def _dates(texts: list[str]) -> str:
    """"dmy" | "mdy" | "" – how a column writes its dates; day first when nothing says otherwise (India)."""
    ms = [_DATE.match(t) for t in texts]
    ms = [x for x in ms if x]
    if not ms:
        return ""
    if any(int(x[1]) > 12 for x in ms) and any(int(x[3]) > 12 for x in ms):
        return ""
    return "mdy" if any(int(x[3]) > 12 for x in ms) else "dmy"


def _value(t: str, dates: str):
    """(what goes into the cell, its number format or "") – a date or a number only when it really is one."""
    import datetime
    s = t.strip()
    d = _DATE.match(s) if dates else None
    if d:
        a, b, y = int(d[1]), int(d[3]), int(d[4])
        y += 2000 if y < 50 else 1900 if y < 100 else 0
        try:
            when = datetime.date(y, b, a) if dates == "dmy" else datetime.date(y, a, b)
        except ValueError:
            return s, ""
        one, two = ("dd" if len(d[1]) == 2 else "d"), ("mm" if len(d[3]) == 2 else "m")
        sep = d[2].replace(".", "\\.")
        parts = (one, two) if dates == "dmy" else (two.replace("m", "m"), one)
        return when, sep.join(parts) + sep + ("yyyy" if len(d[4]) == 4 else "yy")
    if _THOUSANDS.match(s) and not re.match(r"^-?0\d", s) and len(re.sub(r"\D", "", s)) <= 15:
        v = s.replace(",", "")
        dec = len(v.split(".")[1]) if "." in v else 0
        return (float(v) if dec else int(v)), ("#,##0" if "," in s else "0") + ("." + "0" * dec if dec else "")
    return s, ""


def to_xlsx(m: dict, out: str) -> str:
    """The table as an Excel file: numbers and dates are real ones, the last row's total is a working sum when it adds
    up, and cells nobody has checked are orange with a note."""
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = "Table"
    thin = Side(style="thin", color="999999")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    nc = len(m["cols"])
    at = 1

    def write(cell, v, fmt=""):
        cell.value = v
        if isinstance(v, str):                       # (text that starts like a formula stays text)
            cell.data_type = "s"
            cell.number_format = "@" if re.match(r"^[-+=@0]", v) else "General"
        elif fmt:
            cell.number_format = fmt

    def unsure(cell):
        cell.fill = PatternFill("solid", fgColor="FFD9A0")
        cell.comment = Comment("Rangvo wasn't sure here. Compare with the picture.", "Rangvo")
    for ln in m.get("above", []):
        c = ws.cell(at, 1)
        write(c, ln.get("t", ""))
        c.font = Font(bold=bool(ln.get("b")), size=14 if ln.get("b") else 11)
        if ln.get("q"):
            unsure(c)
        at += 1
    if m.get("above"):
        at += 1
    first = at
    body = [r for r in m["rows"] if not r.get("head")]
    how = [_dates([r["cells"][c].get("t", "") for r in body if r["cells"][c].get("t")]) for c in range(nc)]
    wide = [6] * nc
    values: dict = {}
    for r, row in enumerate(m["rows"]):
        for c, cell in enumerate(row["cells"]):
            x = ws.cell(first + r, c + 1)
            x.border = box
            if cell.get("skip"):
                continue
            t = cell.get("t", "")
            v, fmt = (t, "") if row.get("head") else _value(t, how[c])
            if t:
                write(x, v, fmt)
                values[(r, c)] = v
            x.alignment = Alignment(horizontal=cell.get("al", "left"), vertical="center",
                                    wrap_text=bool(row.get("head")) or len(t) > 40)
            if row.get("head"):
                x.font = Font(bold=True)
            if cell.get("bg"):
                x.fill = PatternFill("solid", fgColor=cell["bg"][1:].upper())
            if cell.get("q"):
                unsure(x)
            if cell.get("span", 1) > 1:
                ws.merge_cells(start_row=first + r, end_row=first + r, start_column=c + 1, end_column=c + cell["span"])
            else:
                wide[c] = max(wide[c], min(40, max((len(p) for p in t.split()), default=0) if row.get("head") else len(t)))
    _totals(ws, m, values, first, get_column_letter)
    for c, w in enumerate(wide):
        ws.column_dimensions[get_column_letter(c + 1)].width = w + 3
    heads = 0
    while heads < len(m["rows"]) and m["rows"][heads].get("head"):
        heads += 1
    if heads:
        ws.freeze_panes = ws.cell(first + heads, 1)
    at = first + len(m["rows"]) + 1
    for ln in m.get("below", []):
        c = ws.cell(at, 1)
        write(c, ln.get("t", ""))
        if ln.get("q"):
            unsure(c)
        at += 1
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    wb.save(out)
    return out


def _totals(ws, m, values, first: int, letter) -> None:
    """A last row that says Total and is the sum of the numbers above it becomes a formula – only when it adds up."""
    last = len(m["rows"]) - 1
    if last < 2 or not any(re.search(r"\b(grand\s+)?total\b|মোট|योग|कुल", c.get("t", ""), re.I) for c in m["rows"][last]["cells"]):
        return
    start = next((i for i, r in enumerate(m["rows"]) if not r.get("head")), 0)
    for c in range(len(m["cols"])):
        t = values.get((last, c))
        nums = [values.get((r, c)) for r in range(start, last)]
        nums = [v for v in nums if isinstance(v, (int, float))]
        if isinstance(t, (int, float)) and len(nums) >= 2 and abs(sum(nums) - t) < 0.005:
            x = ws.cell(first + last, c + 1)
            fmt = x.number_format
            col = letter(c + 1)
            x.value = f"=SUM({col}{first + start}:{col}{first + last - 1})"
            x.number_format = fmt


def to_docx(m: dict, out: str) -> str:
    """The table as a Word file (a real Word table); cells nobody has checked are orange."""
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH as AL
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt
    d = Document()
    sec = d.sections[0]
    sec.page_width, sec.page_height = Pt(595.3), Pt(841.9)
    if len(m["cols"]) > 7:
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = sec.page_height, sec.page_width
    sec.left_margin = sec.right_margin = Pt(42)
    sec.top_margin = sec.bottom_margin = Pt(42)
    room = (sec.page_width - sec.left_margin - sec.right_margin) / 12700
    size = 11 if len(m["cols"]) <= 5 else 10 if len(m["cols"]) <= 7 else 9
    al = {"left": AL.LEFT, "center": AL.CENTER, "right": AL.RIGHT}

    def shade(tc, colour):
        pr = tc.get_or_add_tcPr()
        el = OxmlElement("w:shd")
        for k, v in (("val", "clear"), ("color", "auto"), ("fill", colour)):
            el.set(qn("w:" + k), v)
        pr.append(el)

    def line(ln):
        p = d.add_paragraph()
        p.alignment = al.get(ln.get("al", "left"), AL.LEFT)
        run = p.add_run(ln.get("t", ""))
        run.bold = bool(ln.get("b"))
        run.font.name = "Arial"
        run.font.size = Pt(16 if ln.get("b") else size)
    for ln in m.get("above", []):
        line(ln)
    t = d.add_table(rows=len(m["rows"]), cols=len(m["cols"]))
    t.style = "Table Grid"
    t.autofit = False
    ws = _columns(m, room, size)
    k = room / max(1.0, sum(ws))
    for r, row in enumerate(m["rows"]):
        cells = t.rows[r].cells
        if row.get("head"):
            pr = t.rows[r]._tr.get_or_add_trPr()
            el = OxmlElement("w:tblHeader")
            el.set(qn("w:val"), "true")
            pr.append(el)
        for c, cell in enumerate(row["cells"]):
            cells[c].width = Pt(ws[c] * k)
            if cell.get("skip"):
                continue
            to = cells[c].merge(cells[c + cell["span"] - 1]) if cell.get("span", 1) > 1 else cells[c]
            p = to.paragraphs[0]
            p.alignment = al.get(cell.get("al", "left"), AL.LEFT)
            p.paragraph_format.space_after = Pt(0)
            run = p.add_run(cell.get("t", ""))
            run.bold = bool(row.get("head"))
            run.font.name = "Arial"
            run.font.size = Pt(size)
            if cell.get("q"):
                shade(to._tc, "FFD9A0")
            elif cell.get("bg"):
                shade(to._tc, cell["bg"][1:].upper())
    if m.get("below"):
        d.add_paragraph()
    for ln in m.get("below", []):
        line(ln)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    d.save(out)
    return out
