"""Phase 65: fillable PDF forms – fill in, make, find the blanks, fill many from a spreadsheet.

* **Fill in** a form someone sent: `fields()` lists every box (text, several lines, tick box, option buttons,
  drop-down, list), `fill()` writes the answers into a new copy – optionally *flattened* (the answers become part
  of the page, nothing can be changed).
* **Make a form** from any PDF: `add_field()` puts a text box, tick box, drop-down, option buttons (a real radio
  group – one choice of several) or a place to sign on a page; `find_blanks()` proposes boxes where the page has
  "Name: ________", a drawn line to write on, or a small square / ☐ to tick, named from the words before them.
* **Fill many** (`fill_from_table`): one filled copy per row of a CSV or Excel sheet – columns are matched to the
  fields by name (case, spaces and punctuation don't matter).

Everything goes through PyMuPDF; radio groups are joined at the PDF-object level, because PyMuPDF makes each
option button a field of its own.
"""
from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass, field

import pymupdf as fitz

from .pdf_edit import TEXT_ONLY
from .pdf_tools import PdfError, open_pdf, save

KINDS = {  # kind: (PyMuPDF type, label)
    "text": (fitz.PDF_WIDGET_TYPE_TEXT, "Text box"),
    "multiline": (fitz.PDF_WIDGET_TYPE_TEXT, "Several lines of text"),
    "check": (fitz.PDF_WIDGET_TYPE_CHECKBOX, "Tick box"),
    "radio": (fitz.PDF_WIDGET_TYPE_RADIOBUTTON, "Option buttons (one of several)"),
    "combo": (fitz.PDF_WIDGET_TYPE_COMBOBOX, "Drop-down list"),
    "list": (fitz.PDF_WIDGET_TYPE_LISTBOX, "List"),
    "signature": (fitz.PDF_WIDGET_TYPE_SIGNATURE, "Place to sign"),
}
TRUE_WORDS = {"1", "true", "yes", "y", "x", "✓", "✔", "on", "checked", "ticked", "হ্যাঁ", "हाँ", "हां"}
MULTILINE = 4096                       # /Ff bit 13
REQUIRED = 2
READ_ONLY = 1


@dataclass
class Field:
    name: str
    kind: str                          # see KINDS (or "button" – a push button, not filled)
    page: int
    rect: tuple                        # the first box (as seen on the page)
    value: object = ""                 # str, or bool for a tick box
    choices: list = field(default_factory=list)   # drop-down / list items, or the option buttons' names
    required: bool = False
    read_only: bool = False
    label: str = ""                    # the form's own description (tooltip), if any
    boxes: list = field(default_factory=list)     # option buttons: [(page, rect, choice)]


def _kind(w) -> str:
    t = w.field_type
    if t == fitz.PDF_WIDGET_TYPE_TEXT:
        return "multiline" if w.field_flags & MULTILINE else "text"
    return {fitz.PDF_WIDGET_TYPE_CHECKBOX: "check", fitz.PDF_WIDGET_TYPE_RADIOBUTTON: "radio",
            fitz.PDF_WIDGET_TYPE_COMBOBOX: "combo", fitz.PDF_WIDGET_TYPE_LISTBOX: "list",
            fitz.PDF_WIDGET_TYPE_SIGNATURE: "signature"}.get(t, "button")


def _on(w) -> str:
    try:
        return str(w.on_state() or "Yes")
    except Exception:  # noqa: BLE001
        return "Yes"


def _checked(w) -> bool:
    v = w.field_value
    return v is True or (isinstance(v, str) and v not in ("", "Off", "false", "False"))


def fields(doc: fitz.Document) -> list[Field]:
    """Every field once, in page order (option buttons as one field with their choices)."""
    out: dict[str, Field] = {}
    for page in doc:
        for w in page.widgets():
            name = w.field_name or f"field{w.xref}"
            kind = _kind(w)
            r = tuple(round(v, 1) for v in w.rect)
            f = out.get(name)
            if kind == "radio":
                on = _on(w)
                if f is None:
                    f = out[name] = Field(name, kind, page.number, r, "", [], label=w.field_label or "")
                f.choices.append(on)
                f.boxes.append((page.number, r, on))
                if w.field_value is True or w.field_value == on:
                    f.value = on
            elif f is None:
                val = _checked(w) if kind == "check" else ("" if w.field_value in (None, "Off") and kind != "text"
                                                          else (w.field_value or ""))
                out[name] = f = Field(name, kind, page.number, r, val, list(w.choice_values or []),
                                      label=w.field_label or "")
            flags = w.field_flags or 0
            f.required = f.required or bool(flags & REQUIRED)
            f.read_only = f.read_only or bool(flags & READ_ONLY)
    return list(out.values())


def is_form(path: str, password: str = "") -> bool:
    doc = open_pdf(path, password)
    try:
        return any(True for p in doc for _w in p.widgets())
    finally:
        doc.close()


def _truth(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in TRUE_WORDS


_DR_FONTS = {"Helv": "<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>",
             "ZaDb": "<</Type/Font/Subtype/Type1/BaseFont/ZapfDingbats>>"}


def ensure_fonts(doc: fitz.Document) -> None:
    """The form's default fonts (/DR) – MuPDF writes forms without them, and a reader (MuPDF too, after the file is
    opened again) then draws typed text in a fallback font and a tick as the letter "3"."""
    if not doc.is_pdf:
        return
    cat = doc.pdf_catalog()
    kind, _v = doc.xref_get_key(cat, "AcroForm")
    if kind == "null":
        return
    for name, obj in _DR_FONTS.items():
        k, _val = doc.xref_get_key(cat, f"AcroForm/DR/Font/{name}")
        if k == "null":
            x = doc.get_new_xref()
            doc.update_object(x, obj)
            doc.xref_set_key(cat, f"AcroForm/DR/Font/{name}", f"{x} 0 R")
    if doc.xref_get_key(cat, "AcroForm/DA")[0] == "null":
        doc.xref_set_key(cat, "AcroForm/DA", "(/Helv 0 Tf 0 g)")


def set_values(doc: fitz.Document, values: dict) -> int:
    """Write the answers into the document (in memory). Unknown names are ignored; read-only fields are left
    alone. Returns how many fields were changed."""
    want = {k: v for k, v in values.items() if v is not None}
    changed: set[str] = set()
    looks = []
    if want:
        ensure_fonts(doc)
    for page in doc:
        for w in page.widgets():
            name = w.field_name
            if name not in want or (w.field_flags or 0) & READ_ONLY:
                continue
            v, kind = want[name], _kind(w)
            if kind == "check":
                new = _on(w) if _truth(v) else "Off"
                w.field_value = new != "Off"
            elif kind == "radio":
                want_on = str(v).strip()
                on = _on(w)
                w.field_value = want_on.lower() == on.lower() or _pdf_name(want_on, 0).lower() == on.lower()
            elif kind in ("combo", "list"):
                w.field_value = str(v)
            elif kind in ("text", "multiline"):
                w.field_value = "" if v is None else str(v)
            else:
                continue
            w.update()
            if kind in ("text", "multiline", "combo") and any(ord(c) > 255 for c in str(v)):
                looks.append((w.xref, fitz.Rect(w.rect), w.text_fontsize, str(v), kind == "multiline",
                              w.border_color, w.fill_color))
            changed.add(name)
    for look in looks:                                   # (after the loop: it adds and removes a page)
        _unicode_look(doc, *look)
    return len(changed)


def _unicode_look(doc: fitz.Document, xref: int, r: fitz.Rect, font_size: float, text: str, multiline: bool,
                  border=None, fill=None) -> None:
    """PDF form fields draw their text with the 14 standard fonts – Latin letters only, so Bengali, Hindi and other
    scripts would show as empty boxes. For such answers the field gets an appearance laid out by MuPDF's HTML engine
    (shaped, with fonts that have the script); a PDF reader that redraws the field uses its own fonts."""
    if r.is_empty:
        return
    size = font_size or (10 if multiline else max(6.0, min(12.0, r.height * 0.62)))
    scratch = fitz.open()
    sp = scratch.new_page(width=r.width, height=r.height)
    if border or fill:                                   # (the field's own frame and background)
        sp.draw_rect(sp.rect + (0.4, 0.4, -0.4, -0.4), color=border or None, fill=fill or None, width=0.8)
    import html as _html
    body = _html.escape(text).replace("\n", "<br>")
    css = (f"font-family:sans-serif;font-size:{size}px;line-height:1.2;margin:0;padding:1px 2px;"
           + ("" if multiline else "white-space:nowrap;"))
    box = sp.rect if multiline else fitz.Rect(0, max(0, (r.height - size * 1.35) / 2), r.width, r.height)
    sp.insert_htmlbox(box, f"<div style='{css}'>{body}</div>", scale_low=0 if not multiline else 0.5)
    _set_look(doc, xref, scratch)


def _set_look(doc: fitz.Document, xref: int, scratch: fitz.Document) -> None:
    """The first page of `scratch` becomes the widget's normal appearance."""
    r = scratch[0].rect
    tmp = doc.new_page(width=r.width, height=r.height)   # (a page of our own, only to make the drawing object)
    try:
        xo = tmp.show_pdf_page(tmp.rect, scratch, 0)
        doc.xref_set_key(xref, "AP", f"<</N {xo} 0 R>>")
    finally:
        doc.delete_page(tmp.number)
        scratch.close()


def _sign_place_look(doc: fitz.Document, xref: int, r: fitz.Rect) -> None:
    """An empty place to sign: a light box with "Sign here" (MuPDF draws nothing useful there)."""
    scratch = fitz.open()
    sp = scratch.new_page(width=max(1, r.width), height=max(1, r.height))
    sp.draw_rect(sp.rect + (0.4, 0.4, -0.4, -0.4), color=(0.45, 0.55, 0.75), fill=(0.97, 0.97, 1.0), width=0.8,
                 dashes="[3 2] 0")
    size = max(5.0, min(10.0, r.height * 0.4))
    sp.insert_htmlbox(fitz.Rect(3, max(0, (r.height - size * 1.4) / 2), r.width - 3, r.height),
                      f"<div style='font-family:sans-serif;font-size:{size}px;color:#7a86a8'>✍ Sign here</div>",
                      scale_low=0)
    _set_look(doc, xref, scratch)


def fill(path: str, out: str, values: dict, flatten: bool = False, password: str = "") -> tuple[str, int]:
    """A filled copy of the form. Returns (file, fields filled). A protected form that allows filling in is filled
    with its open password alone (and stays protected)."""
    doc = open_pdf(path, password, need="forms")
    try:
        n = set_values(doc, values)
        if flatten:
            doc.bake(annots=False, widgets=True)
        save(doc, out)
        return out, n
    finally:
        doc.close()


def missing_required(doc: fitz.Document, values: dict | None = None) -> list[str]:
    """Required fields that are still empty."""
    vals = values or {}
    out = []
    for f in fields(doc):
        if not f.required:
            continue
        v = vals.get(f.name, f.value)
        if v in ("", None, False, "Off"):
            out.append(f.name)
    return out


# ---------------------------------------------------------------------------------------------- making a form
def _unique(doc: fitz.Document, name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").strip())[:60] or "Field"
    have = {w.field_name for p in doc for w in p.widgets()}
    if name not in have:
        return name
    n = 2
    while f"{name} {n}" in have:
        n += 1
    return f"{name} {n}"


def _page_rect(page: fitz.Page, rect) -> fitz.Rect:
    """A box drawn on the page as seen → the page's own coordinates (rotated pages)."""
    r = fitz.Rect(rect)
    return (r * page.derotation_matrix).normalize() if page.rotation else r


def _pdf_name(text: str, i: int) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", (text or "").strip())[:40].strip("_")
    return s or f"Choice{i + 1}"


def add_field(doc: fitz.Document, pno: int, rect, kind: str, name: str = "", choices: list | None = None,
              required: bool = False, value="", font_size: float = 0, boxes: list | None = None) -> str:
    """Put a field on a page. For option buttons, `boxes` are the rects of the buttons (one per choice, default:
    a row of small squares inside `rect`). Returns the field's name (made unique)."""
    if kind not in KINDS:
        raise PdfError(f"unknown field kind {kind}")
    page = doc[pno]
    name = _unique(doc, name or KINDS[kind][1])
    choices = [str(c).strip() for c in (choices or []) if str(c).strip()]
    if kind in ("combo", "list", "radio") and not choices:
        raise PdfError("Type the choices, one per line")
    if kind == "radio":
        return _add_radio(doc, pno, rect, name, choices, required, value, boxes)
    w = fitz.Widget()
    w.field_type = KINDS[kind][0]
    w.field_name = name
    w.rect = _page_rect(page, rect)
    if kind in ("text", "combo", "list"):              # (0 = "fill the box", too big for a tall box)
        w.text_fontsize = font_size or round(max(7.0, min(11.0, (fitz.Rect(rect).height or 14) * 0.6)), 1)
    else:
        w.text_fontsize = font_size or (10 if kind == "multiline" else 0)
    w.border_color = (0.45, 0.55, 0.75)
    w.border_width = 0.8
    w.fill_color = (0.93, 0.95, 1.0)
    flags = REQUIRED if required else 0
    if kind == "multiline":
        flags |= MULTILINE
    if kind == "check":
        w.field_value = _truth(value)
        w.text_font = "ZaDb"
    elif kind in ("combo", "list"):
        w.choice_values = choices
        w.field_value = value if value in choices else (choices[0] if kind == "combo" else "")
    elif kind in ("text", "multiline"):
        w.field_value = str(value or "")
    w.field_flags = flags
    made = page.add_widget(w)
    ensure_fonts(doc)
    if kind == "signature":
        _sign_place_look(doc, made.xref, fitz.Rect(made.rect))
    return name


def _add_radio(doc, pno, rect, name, choices, required, value, boxes) -> str:
    page = doc[pno]
    r = fitz.Rect(rect)
    if not boxes:                                        # a row (or column) of small round buttons
        size = max(8.0, min(14.0, min(r.height, r.width / max(1, len(choices)) - 4)))
        boxes = []
        if r.width >= r.height:
            step = r.width / len(choices)
            boxes = [fitz.Rect(r.x0 + i * step, r.y0, r.x0 + i * step + size, r.y0 + size)
                     for i in range(len(choices))]
        else:
            step = r.height / len(choices)
            boxes = [fitz.Rect(r.x0, r.y0 + i * step, r.x0 + size, r.y0 + i * step + size)
                     for i in range(len(choices))]
    xrefs, states = [], []
    for i, (c, b) in enumerate(zip(choices, boxes)):
        w = fitz.Widget()
        w.field_type = fitz.PDF_WIDGET_TYPE_RADIOBUTTON
        w.field_name = f"__udp_radio_{i}"
        w.rect = _page_rect(page, b)
        w.border_color = (0.45, 0.55, 0.75)
        w.fill_color = (0.93, 0.95, 1.0)
        w.field_value = False
        xrefs.append(page.add_widget(w).xref)
        states.append(_pdf_name(c, i))
    group_radios(doc, xrefs, name, states, required)
    ensure_fonts(doc)
    if value:
        set_values(doc, {name: _pdf_name(str(value), choices.index(value) if value in choices else 0)})
    return name


def group_radios(doc: fitz.Document, xrefs: list[int], name: str, states: list[str], required: bool = False) -> int:
    """Join separate option buttons into one radio field: a parent with /Kids, each kid with its own "on" state
    name (instead of PyMuPDF's /Yes for all). Returns the parent's xref."""
    parent = doc.get_new_xref()
    kids = " ".join(f"{x} 0 R" for x in xrefs)
    ff = 49152 | (REQUIRED if required else 0)           # radio + no toggle to off
    title = fitz.get_pdf_str(name)
    doc.update_object(parent, f"<</FT/Btn/Ff {ff}/T{title}/V/Off/Kids[{kids}]>>")
    for x, st in zip(xrefs, states):
        k_on, on = doc.xref_get_key(x, "AP/N/Yes")
        k_off, off = doc.xref_get_key(x, "AP/N/Off")
        for key in ("T", "FT", "Ff", "V"):               # (null = not there, for PDF readers)
            doc.xref_set_key(x, key, "null")
        doc.xref_set_key(x, "Parent", f"{parent} 0 R")
        doc.xref_set_key(x, "AS", "/Off")
        if k_on == "xref":                               # the appearances again, with this button's own name
            n = f"/{st} {on}" + (f"/Off {off}" if k_off == "xref" else "")
            doc.xref_set_key(x, "AP/N", f"<<{n}>>")
    cat = doc.pdf_catalog()
    kind, arr = doc.xref_get_key(cat, "AcroForm/Fields")
    refs = re.findall(r"(\d+) 0 R", arr or "")
    keep = [r for r in refs if int(r) not in xrefs] + [str(parent)]
    doc.xref_set_key(cat, "AcroForm/Fields", "[" + " ".join(f"{r} 0 R" for r in keep) + "]")
    return parent


def remove_field(doc: fitz.Document, name: str) -> int:
    n = 0
    for page in doc:
        for w in list(page.widgets()):
            if w.field_name == name:
                page.delete_widget(w)
                n += 1
    return n


# ------------------------------------------------------------------------------------------ finding the blanks
_UNDERSCORES = re.compile(r"_{4,}|\.{8,}|…{3,}")
_TICKS = {"☐", "□", "▢", "❏", "❑", "◻", "⬜"}
_SIGN_WORDS = re.compile(r"signature|signed|sign here|স্বাক্ষর|সই|हस्ताक्षर|दस्तखत", re.I)


def _label_left(words, r: fitz.Rect) -> str:
    """The words just before a blank on the same line ("Name:", "Date of birth")."""
    same = [w for w in words if abs((w[1] + w[3]) / 2 - (r.y0 + r.y1) / 2) < max(6, r.height) and w[0] < r.x0 - 1
            and r.x0 - w[2] < 220 and w[4] not in _TICKS]
    same.sort(key=lambda w: w[0])
    text = " ".join(_UNDERSCORES.sub("", w[4]) for w in same[-5:])
    text = re.sub(r"[_:.…\s]+$", "", text).strip()
    return text[:50]


def _label_right(words, r: fitz.Rect) -> str:
    """The words just after a tick box on the same line ("☐ I agree to the terms"), up to a wide gap."""
    same = sorted((w for w in words if abs((w[1] + w[3]) / 2 - (r.y0 + r.y1) / 2) < max(6, r.height)
                   and w[0] >= r.x1 - 2 and w[4] not in _TICKS), key=lambda w: w[0])
    out, x = [], r.x1
    for w in same:
        if w[0] - x > (30 if not out else 14) or len(out) >= 8:
            break
        out.append(w[4])
        x = w[2]
    return " ".join(out).strip(" :")[:50]


def find_blanks(doc: fitz.Document, pages: list[int] | None = None) -> list[Field]:
    """Proposed fields: "Name: ______" (underscores or dots), a drawn line with nothing written on it, small empty
    squares or ☐ to tick. Places that already have a field are skipped."""
    out: list[Field] = []
    for pno in (pages if pages is not None else range(doc.page_count)):
        page = doc[pno]
        taken = [fitz.Rect(w.rect) for w in page.widgets()]
        words = page.get_text("words")
        found: list[tuple[str, fitz.Rect, str]] = []

        def free(r: fitz.Rect) -> bool:
            return not any(r.intersects(t) for t in taken) and not any(r.intersects(f[1]) for f in found)

        # 1. underscores / dot leaders typed as text, and ☐ – by the characters' own boxes
        for block in page.get_text("rawdict", flags=TEXT_ONLY)["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    chars = span.get("chars", [])
                    text = "".join(c["c"] for c in chars)
                    for m in _UNDERSCORES.finditer(text):
                        a, b = fitz.Rect(chars[m.start()]["bbox"]), fitz.Rect(chars[m.end() - 1]["bbox"])
                        h = a.height
                        r = fitz.Rect(a.x0, a.y0 - h * 0.3, b.x1, a.y1)
                        if r.width >= 24 and free(r):
                            found.append(("text", r, _label_left(words, r)))
                    for i, ch in enumerate(text):
                        if ch in _TICKS:
                            r = fitz.Rect(chars[i]["bbox"])
                            side = min(r.width, r.height)
                            r = fitz.Rect(r.x0, (r.y0 + r.y1 - side) / 2, r.x0 + side, (r.y0 + r.y1 + side) / 2)
                            if free(r):
                                found.append(("check", r, _label_right(words, r) or _label_left(words, r)))
        # 2. drawn lines and small squares
        try:
            drawings = page.get_drawings()
        except Exception:  # noqa: BLE001
            drawings = []
        segs, squares = [], []
        for d in drawings:
            for it in d.get("items", []):
                if it[0] == "l":
                    a, b = it[1], it[2]
                    if abs(a.y - b.y) < 0.8 and abs(a.x - b.x) >= 40:
                        segs.append((min(a.x, b.x), max(a.x, b.x), (a.y + b.y) / 2))
                elif it[0] == "re":
                    r = fitz.Rect(it[1])
                    if 6 <= r.width <= 20 and 6 <= r.height <= 20 and abs(r.width - r.height) < 2.5 \
                            and not d.get("fill"):
                        squares.append(r)
                    elif r.height < 1.5 and r.width >= 40:            # a line drawn as a thin rectangle
                        segs.append((r.x0, r.x1, (r.y0 + r.y1) / 2))
        verticals = [d for d in drawings for it in d.get("items", []) if it[0] == "l" and abs(it[1].x - it[2].x) < 0.8
                     and abs(it[1].y - it[2].y) > 8]
        if len(verticals) < 4:                               # (lines in a table are its grid, not blanks)
            for x0, x1, y in segs:
                r = fitz.Rect(x0, y - 16, x1, y - 0.5)
                if any(fitz.Rect(w[:4]).intersects(r) for w in words):
                    continue
                if free(r):
                    found.append(("text", r, _label_left(words, r)))
        for r in squares:
            if any(fitz.Rect(w[:4]).intersects(r + (2, 2, -2, -2)) for w in words):
                continue
            if free(r):
                found.append(("check", r, _label_right(words, r) or _label_left(words, r)))
        found.sort(key=lambda f: (round(f[1].y0 / 4), f[1].x0))
        found = [("signature" if k == "text" and _SIGN_WORDS.search(lab or "") else k, r, lab)
                 for k, r, lab in found]
        for kind, r, label in found:
            vis = r * page.rotation_matrix if page.rotation else r
            out.append(Field(label or ("Tick" if kind == "check" else "Text"), kind, pno,
                             tuple(round(v, 1) for v in fitz.Rect(vis).normalize())))
    return out


def add_found(doc: fitz.Document, found: list[Field]) -> list[str]:
    return [add_field(doc, f.page, f.rect, f.kind, f.name) for f in found]


# ---------------------------------------------------------------------------------------- fill many from a table
def _key(s: str) -> str:
    return re.sub(r"[\W_]+", "", str(s or "").casefold())


def read_table(path: str, limit: int = 100000) -> tuple[list[str], list[dict]]:
    """Header row and rows of a CSV (any common separator, UTF-8 or Windows encoding) or Excel sheet (first
    sheet)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
        except Exception as e:  # noqa: BLE001
            raise PdfError(f"Can't read {os.path.basename(path)}: {e}") from None
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        head = [str(h).strip() if h is not None else "" for h in next(it, [])]
        rows = []
        for vals in it:
            if len(rows) >= limit:
                break
            if vals is None or all(v in (None, "") for v in vals):
                continue
            rows.append({h: ("" if v is None else _cell(v)) for h, v in zip(head, vals) if h})
        wb.close()
        return [h for h in head if h], rows
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rd = csv.reader(text.splitlines(), dialect)
    head = [h.strip() for h in next(rd, [])]
    rows = []
    for vals in rd:
        if len(rows) >= limit:
            break
        if not any(v.strip() for v in vals):
            continue
        rows.append({h: v.strip() for h, v in zip(head, vals) if h})
    return [h for h in head if h], rows


def _cell(v) -> str:
    import datetime
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, datetime.datetime):
        return v.strftime("%d/%m/%Y") if not (v.hour or v.minute) else v.strftime("%d/%m/%Y %H:%M")
    if isinstance(v, datetime.date):
        return v.strftime("%d/%m/%Y")
    return str(v)


def match_columns(field_names: list[str], columns: list[str]) -> dict[str, str]:
    """{field: column} – the same name, ignoring case, spaces and punctuation."""
    cols = {_key(c): c for c in columns}
    return {f: cols[_key(f)] for f in field_names if _key(f) in cols}


def _safe(name: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name).strip(" .")
    return re.sub(r"\s+", " ", s)[:80] or "form"


def fill_from_table(path: str, table: str, out_dir: str, name_column: str = "", flatten: bool = False,
                    password: str = "", progress=None, stop=None) -> dict:
    """One filled copy of the form per row. Returns {"files": [...], "matched": {field: column}, "rows": n}."""
    head, rows = read_table(table)
    if not rows:
        raise PdfError("The table has no rows under its header")
    doc = open_pdf(path, password, need="modify")
    try:
        names = [f.name for f in fields(doc)]
    finally:
        doc.close()
    if not names:
        raise PdfError("This PDF has no form fields – make them first (Make a form)")
    matched = match_columns(names, head)
    if not matched:
        raise PdfError("No column has the name of a field. Name the columns like the fields: "
                       + ", ".join(names[:8]) + ("…" if len(names) > 8 else ""))
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    files = []
    from .pdf_tools import out_path
    for i, row in enumerate(rows):
        if stop is not None and stop.is_set():
            break
        label = _safe(row.get(name_column, "")) if name_column else ""
        out = out_path(os.path.join(out_dir, f"{base} – {label or i + 1}.pdf"), "", folder=out_dir)
        fill(path, out, {f: row.get(c, "") for f, c in matched.items()}, flatten, password)
        files.append(out)
        if progress:
            progress((i + 1) / len(rows))
    return {"files": files, "matched": matched, "rows": len(rows)}
