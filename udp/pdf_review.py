"""Phase 76 – PDF review and signing (the Acrobat Pro gaps of the audit): comments and mark-up, stamps, the comments
list with replies and a summary; Fill & Sign (typed text, the date, ticks, a drawn / typed / picture signature and
initials – placed anywhere on any PDF); bookmarks, links, attachments, layers and the document's properties.

Everything here works on an open PyMuPDF document; the windows are in gui/pdf_review.py.

* Comments are real PDF annotations (Acrobat, Edge, Chrome and phones show them): text mark-up on the words inside a
  dragged box, sticky notes, text boxes, rectangles, ellipses, lines, arrows, the pen, stamps. Each carries its author
  (`title`), its kind (`subject`) and the date; a reply is a note "in reply to" (IRT) its comment; Done is said in the
  subject ("… – Done"), as viewers that know no review states still show it.
* Stamps are pictures (a framed, coloured word and the date) – the standard ones and any word you type; the PDF
  standard's own stamp names look different in every viewer.
* Fill & Sign items are written into the page itself ("flattened": they can't be moved or removed in other
  programs – what a signed form needs) or, when chosen, as annotations that stay movable.
* Saved signatures and initials are kept as transparent PNG files in the app's data folder (`signatures/`), on this
  PC only.
"""
from __future__ import annotations

import io
import os
import time
from dataclasses import dataclass, field

import pymupdf as fitz

COLORS = {"Yellow": (1.0, 0.86, 0.15), "Green": (0.25, 0.75, 0.35), "Blue": (0.2, 0.45, 0.95),
          "Pink": (0.95, 0.4, 0.7), "Red": (0.88, 0.15, 0.15), "Black": (0.1, 0.1, 0.1)}
KIND_NAMES = {"highlight": "Highlight", "underline": "Underline", "strikeout": "Strike-out", "squiggly": "Squiggly",
              "note": "Note", "textbox": "Text box", "rect": "Rectangle", "ellipse": "Ellipse", "line": "Line",
              "arrow": "Arrow", "ink": "Pen", "stamp": "Stamp", "reply": "Reply"}
STAMPS = ["Approved", "Not approved", "Reviewed", "Received", "Draft", "Final", "Confidential", "For comment",
          "Void"]
STAMP_COLORS = {"Approved": (0.13, 0.55, 0.25), "Reviewed": (0.13, 0.55, 0.25), "Received": (0.15, 0.35, 0.8),
                "Final": (0.15, 0.35, 0.8), "Draft": (0.15, 0.35, 0.8), "For comment": (0.15, 0.35, 0.8)}
DONE = " – Done"
_ANNOT_KIND = {"Highlight": "highlight", "Underline": "underline", "StrikeOut": "strikeout", "Squiggly": "squiggly",
               "Text": "note", "FreeText": "textbox", "Square": "rect", "Circle": "ellipse", "Line": "line",
               "Ink": "ink", "Stamp": "stamp"}


class ReviewError(Exception):
    pass


def now_pdf() -> str:
    return fitz.get_pdf_now()


def _tag(a, kind: str, author: str, text: str = "") -> None:
    info = {"title": author or "", "subject": KIND_NAMES.get(kind, kind), "modDate": now_pdf()}
    if text:
        info["content"] = text
    a.set_info(**info)
    try:
        a.set_info(creationDate=now_pdf())
    except Exception:  # noqa: BLE001  (older MuPDF: no creation date key – modDate stays)
        pass
    a.update()


# ------------------------------------------------------------------ comments
def add_markup(page: fitz.Page, rect, kind: str, color, author: str = "", text: str = "", words=None):
    """Highlight / underline / strike-out / squiggly the words inside rect – or exactly these `words` (30 Dec 2026).
    None when there are no words there (a scan without its text: make it searchable with OCR first)."""
    rect = fitz.Rect(rect) if rect is not None else None
    lines: dict = {}
    for w in page.get_text("words") if words is None else words:
        wr = fitz.Rect(w[:4])
        if words is not None or wr.intersects(rect) and (wr & rect).get_area() >= 0.3 * wr.get_area():
            key = (w[5], w[6])                       # (block, line): one band per line, not a box per word
            lines[key] = lines[key] | wr if key in lines else wr
    if not lines:
        return None
    fn = {"highlight": page.add_highlight_annot, "underline": page.add_underline_annot,
          "strikeout": page.add_strikeout_annot, "squiggly": page.add_squiggly_annot}[kind]
    a = fn([r.quad for r in sorted(lines.values(), key=lambda r: (r.y0, r.x0))])
    a.set_colors(stroke=color)
    _tag(a, kind, author, text)
    return a


def add_note(page: fitz.Page, point, text: str, color, author: str = ""):
    a = page.add_text_annot(fitz.Point(point), text, icon="Comment")
    a.set_colors(stroke=color)
    _tag(a, "note", author, text)
    return a


def add_textbox(page: fitz.Page, rect, text: str, color, author: str = "", fontsize: float = 11):
    """A text box written on the page (the words in black on a pale box with a coloured frame)."""
    a = page.add_freetext_annot(fitz.Rect(rect), text, fontsize=fontsize, text_color=(0, 0, 0),
                                fill_color=tuple(0.82 + 0.18 * c for c in color))   # (a pale tint of the colour)
    _tag(a, "textbox", author, text)
    return a


def add_shape(page: fitz.Page, rect, kind: str, color, author: str = "", width: float = 1.6, text: str = ""):
    fn = page.add_rect_annot if kind == "rect" else page.add_circle_annot
    a = fn(fitz.Rect(rect))
    a.set_colors(stroke=color)
    a.set_border(width=width)
    _tag(a, kind, author, text)
    return a


def add_line(page: fitz.Page, p0, p1, color, author: str = "", arrow: bool = False, width: float = 1.8,
             text: str = ""):
    a = page.add_line_annot(fitz.Point(p0), fitz.Point(p1))
    a.set_colors(stroke=color, fill=color)
    a.set_border(width=width)
    if arrow:
        a.set_line_ends(fitz.PDF_ANNOT_LE_NONE, fitz.PDF_ANNOT_LE_CLOSED_ARROW)
    _tag(a, "arrow" if arrow else "line", author, text)
    return a


def add_ink(page: fitz.Page, strokes, color, author: str = "", width: float = 2.0, text: str = ""):
    strokes = [[(float(x), float(y)) for x, y in s] for s in strokes if len(s) >= 2]
    if not strokes:
        return None
    a = page.add_ink_annot(strokes)
    a.set_colors(stroke=color)
    a.set_border(width=width)
    _tag(a, "ink", author, text)
    return a


def stamp_png(text: str, color=(0.8, 0.1, 0.1), date: str = "", scale: int = 4) -> bytes:
    """A stamp as a picture: the word in capitals in a rounded frame, the date (and who) under it; transparent."""
    from PIL import Image, ImageDraw, ImageFont

    from .tools import resource_path
    rgb = tuple(int(c * 255) for c in color)
    try:
        big = ImageFont.truetype(str(resource_path("assets/fonts/Inter-Bold.ttf")), 34 * scale // 2)
        small = ImageFont.truetype(str(resource_path("assets/fonts/Inter-SemiBold.ttf")), 13 * scale // 2)
    except OSError:
        big = small = ImageFont.load_default()
    word = text.upper()
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    bw = probe.textlength(word, font=big)
    sw = probe.textlength(date, font=small) if date else 0
    pad = 14 * scale // 2
    w = int(max(bw, sw) + 2 * pad)
    h = int(48 * scale // 2 + (20 * scale // 2 if date else 0) + pad)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lw = 3 * scale // 2
    d.rounded_rectangle((lw, lw, w - lw - 1, h - lw - 1), radius=8 * scale // 2, outline=rgb + (235,), width=lw)
    d.text(((w - bw) / 2, pad * 0.55), word, font=big, fill=rgb + (240,))
    if date:
        d.text(((w - sw) / 2, h - pad - 13 * scale // 2), date, font=small, fill=rgb + (230,))
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def add_stamp(page: fitz.Page, rect, text: str, author: str = "", with_date: bool = True, color=None):
    color = color or STAMP_COLORS.get(text, (0.8, 0.12, 0.12))
    date = time.strftime("%d %b %Y") + (f" · {author}" if author else "") if with_date else ""
    png = stamp_png(text, color, date)
    rect = fitz.Rect(rect)
    from PIL import Image
    iw, ih = Image.open(io.BytesIO(png)).size
    if rect.width < 20 or rect.height < 10:                  # (a click: the stamp's own proportions)
        rect = fitz.Rect(rect.x0, rect.y0, rect.x0 + 150, rect.y0 + 150 * ih / iw)
    else:                                                    # (a box: fitted inside it, kept in proportion)
        k = min(rect.width / iw, rect.height / ih)
        rect = fitz.Rect(rect.x0, rect.y0, rect.x0 + iw * k, rect.y0 + ih * k)
    a = page.add_stamp_annot(rect, stamp=png)
    _tag(a, "stamp", author, text)
    return a


@dataclass
class Comment:
    page: int
    xref: int
    kind: str
    author: str
    text: str
    date: str
    rect: tuple
    reply_to: int = 0
    done: bool = False
    replies: list = field(default_factory=list)


def _date(info: dict) -> str:
    raw = info.get("modDate") or info.get("creationDate") or ""
    raw = raw[2:] if raw.startswith("D:") else raw
    try:
        return time.strftime("%d %b %Y %H:%M", time.strptime(raw[:14], "%Y%m%d%H%M%S"))
    except ValueError:
        return ""


def comments(doc: fitz.Document) -> list[Comment]:
    """Every comment of the document (popups and form fields aside), replies under their comment."""
    out, by_xref = [], {}
    for pno in range(doc.page_count):
        for a in doc[pno].annots() or []:
            t = a.type[1]
            if t in ("Popup", "Widget", "Link", "Redact"):
                continue
            info = a.info
            kind = _ANNOT_KIND.get(t, t.lower())
            subj = info.get("subject", "")
            if kind == "line" and subj.startswith("Arrow"):
                kind = "arrow"
            irt = a.irt_xref or 0
            c = Comment(pno, a.xref, "reply" if irt else kind, info.get("title", ""), info.get("content", ""),
                        _date(info), tuple(a.rect), irt, subj.endswith(DONE))
            by_xref[a.xref] = c
            out.append(c)
    top = []
    for c in out:
        parent = by_xref.get(c.reply_to) if c.reply_to else None
        if parent is not None:
            parent.replies.append(c)
        else:
            top.append(c)
    return top


def _annot(doc: fitz.Document, pno: int, xref: int):
    """(page, annotation) – the page is returned too: an annotation only lives as long as its page object."""
    page = doc[pno]
    for a in page.annots() or []:
        if a.xref == xref:
            return page, a
    raise ReviewError("That comment isn't there any more")


def reply(doc: fitz.Document, pno: int, xref: int, text: str, author: str = ""):
    page, parent = _annot(doc, pno, xref)
    r = parent.rect
    a = page.add_text_annot(fitz.Point(r.x1, r.y0), text, icon="Comment")
    a.set_irt_xref(xref)
    a.set_flags(fitz.PDF_ANNOT_IS_HIDDEN)                    # (shown in the thread, not as a second icon)
    _tag(a, "reply", author, text)
    return a


def set_text(doc: fitz.Document, pno: int, xref: int, text: str) -> None:
    _page, a = _annot(doc, pno, xref)
    a.set_info(content=text, modDate=now_pdf())
    a.update()


def set_done(doc: fitz.Document, pno: int, xref: int, done: bool = True) -> None:
    _page, a = _annot(doc, pno, xref)
    subj = a.info.get("subject", "")
    base = subj[:-len(DONE)] if subj.endswith(DONE) else subj
    a.set_info(subject=base + (DONE if done else ""), modDate=now_pdf())
    a.update()


def move(doc: fitz.Document, pno: int, xref: int, rect) -> None:
    _page, a = _annot(doc, pno, xref)
    if a.type[1] in ("Highlight", "Underline", "StrikeOut", "Squiggly"):
        raise ReviewError("Mark-up stays on its words – delete it and mark the other words")
    a.set_rect(fitz.Rect(rect))
    a.update()


def delete(doc: fitz.Document, pno: int, xref: int) -> None:
    page, _a = _annot(doc, pno, xref)
    kids = [k.xref for k in page.annots() or [] if k.irt_xref == xref]
    for kx in kids:                                          # (its replies go with it)
        page.delete_annot(_annot_on(page, kx))
    page.delete_annot(_annot_on(page, xref))


def _annot_on(page: fitz.Page, xref: int):
    for a in page.annots() or []:
        if a.xref == xref:
            return a
    raise ReviewError("That comment isn't there any more")


def at(doc: fitz.Document, pno: int, x: float, y: float):
    """The comment at a point of a page (the last one drawn wins), or None."""
    hit = None
    for a in doc[pno].annots() or []:
        if a.type[1] in ("Popup", "Widget", "Link") or a.flags & fitz.PDF_ANNOT_IS_HIDDEN:
            continue
        r = fitz.Rect(a.rect) + (-3, -3, 3, 3)
        if fitz.Point(x, y) in r:
            hit = a.xref
    return hit


def summary(doc: fitz.Document, out: str, title: str = "") -> str:
    """The comments as a report – a PDF (by page: kind, who, when, the text, the replies) or a .txt."""
    items = comments(doc)
    lines = []
    for c in items:
        lines.append((c.page, c))
    if out.lower().endswith(".txt"):
        with open(out, "w", encoding="utf-8") as f:
            f.write(f"Comments – {title}\n\n")
            for pno, c in lines:
                f.write(f"Page {pno + 1} · {KIND_NAMES.get(c.kind, c.kind)} · {c.author or '—'} · {c.date}"
                        f"{' · done' if c.done else ''}\n")
                if c.text:
                    f.write(f"    {c.text}\n")
                for r in c.replies:
                    f.write(f"    ↳ {r.author or '—'} ({r.date}): {r.text}\n")
                f.write("\n")
        return out
    import html
    body = [f"<h1>Comments</h1><p class='t'>{html.escape(title)} · {len(items)} comment(s)</p>"]
    for pno, c in lines:
        body.append(f"<p class='h'>Page {pno + 1} · {html.escape(KIND_NAMES.get(c.kind, c.kind))} · "
                    f"{html.escape(c.author or '—')} · {html.escape(c.date)}{' · <b>done</b>' if c.done else ''}</p>")
        if c.text:
            body.append(f"<p>{html.escape(c.text)}</p>")
        for r in c.replies:
            body.append(f"<p class='r'>↳ {html.escape(r.author or '—')} ({html.escape(r.date)}): "
                        f"{html.escape(r.text)}</p>")
    css = ("body{font-family:sans-serif;font-size:10pt} h1{font-size:16pt} .t{color:#666} "
           ".h{font-weight:bold;margin-top:10px;color:#333} .r{margin-left:18px;color:#444}")
    story = fitz.Story(html="".join(body), user_css=css)
    writer = fitz.DocumentWriter(out)
    page_rect = fitz.paper_rect("a4")
    more = True
    while more:
        dev = writer.begin_page(page_rect)
        more, _ = story.place(page_rect + (50, 50, -50, -50))
        story.draw(dev)
        writer.end_page()
    writer.close()
    return out


# ------------------------------------------------------------------ Fill & Sign
FILL_KINDS = ("text", "date", "check", "cross", "dot", "signature", "initials")


@dataclass
class Item:
    page: int
    kind: str                     # text | date | check | cross | dot | signature | initials
    rect: tuple
    text: str = ""
    png: bytes = b""
    size: float = 12.0
    color: tuple = (0.05, 0.05, 0.2)


def default_rect(kind: str, x: float, y: float, size: float = 12.0, png: bytes = b"", text: str = "") -> tuple:
    """Where an item lands for a click at (x, y): text sits on the click (left, on its line), marks are centred."""
    if kind in ("check", "cross", "dot"):
        s = size * 1.1
        return (x - s / 2, y - s / 2, x + s / 2, y + s / 2)
    if kind in ("signature", "initials") and png:
        from PIL import Image
        iw, ih = Image.open(io.BytesIO(png)).size
        w = 150.0 if kind == "signature" else 60.0
        h = w * ih / max(1, iw)
        return (x, y - h / 2, x + w, y + h / 2)
    w = max(40.0, fitz.get_text_length(text or "Type here", fontsize=size) + size)
    return (x, y - size * 0.8, x + w, y + size * 0.5)


_SHAPED_CSS = ("@font-face {font-family: beng; src: url(NotoSansBengali.ttf);} "
               "@font-face {font-family: deva; src: url(NotoSansDevanagari.ttf);} "
               "* {font-family: sans-serif, deva, beng; margin: 0; padding: 0;}")


def _write_text(page: fitz.Page, it: Item) -> None:
    """Latin text as plain PDF text (clean to copy); any other script through MuPDF's HTML box, which shapes Hindi /
    Bengali properly (plain text would break the joined letters) with the bundled Noto fonts."""
    r = fitz.Rect(it.rect)
    rgb = "#%02x%02x%02x" % tuple(int(c * 255) for c in it.color)
    if not any(ord(c) > 255 for c in it.text):
        origin = fitz.Point(r.x0 + 1, r.y0 + it.size * 0.95)
        for i, line in enumerate(it.text.split("\n")):
            page.insert_text(origin + (0, i * it.size * 1.25), line, fontname="helv", fontsize=it.size,
                             color=it.color)
        return
    import html

    from .tools import resource_path
    n = it.text.count("\n") + 1
    box = fitz.Rect(r.x0, r.y0 - it.size * 0.2, max(r.x1, page.rect.x1 - 10), r.y0 + n * it.size * 1.7)
    body = "<br>".join(html.escape(x) for x in it.text.split("\n"))
    css = _SHAPED_CSS + f" * {{font-size: {it.size:.1f}px; color: {rgb};}}"
    page.insert_htmlbox(box, body, css=css, archive=fitz.Archive(str(resource_path("assets/fonts"))))


def _write_mark(page: fitz.Page, it: Item) -> None:
    r = fitz.Rect(it.rect)
    sh = page.new_shape()
    w = max(1.0, r.width / 9)
    if it.kind == "check":
        sh.draw_polyline([fitz.Point(r.x0 + r.width * 0.12, r.y0 + r.height * 0.55),
                          fitz.Point(r.x0 + r.width * 0.42, r.y0 + r.height * 0.85),
                          fitz.Point(r.x0 + r.width * 0.9, r.y0 + r.height * 0.15)])
        sh.finish(color=it.color, width=w, closePath=False, lineCap=1, lineJoin=1)
    elif it.kind == "cross":
        sh.draw_line(r.tl + (r.width * 0.15, r.height * 0.15), r.br - (r.width * 0.15, r.height * 0.15))
        sh.draw_line(fitz.Point(r.x1 - r.width * 0.15, r.y0 + r.height * 0.15),
                     fitz.Point(r.x0 + r.width * 0.15, r.y1 - r.height * 0.15))
        sh.finish(color=it.color, width=w, lineCap=1)
    else:
        c = (r.tl + r.br) / 2
        sh.draw_circle(c, min(r.width, r.height) * 0.28)
        sh.finish(color=it.color, fill=it.color, width=0)
    sh.commit()


def place(doc: fitz.Document, items: list[Item], flatten: bool = True, author: str = "") -> int:
    """Write the Fill & Sign items into their pages. flatten: as page content (can't be moved or removed later –
    for a signed form); else as annotations (still movable in PDF programs). Returns how many were written."""
    n = 0
    for it in items:
        if not 0 <= it.page < doc.page_count:
            continue
        page = doc[it.page]
        r = fitz.Rect(it.rect)
        if it.kind in ("signature", "initials"):
            if not it.png:
                continue
            if flatten:
                page.insert_image(r, stream=it.png, keep_proportion=True, overlay=True)
            else:
                a = page.add_stamp_annot(r, stamp=it.png)
                _tag(a, "stamp", author, "Signature" if it.kind == "signature" else "Initials")
        elif it.kind in ("text", "date"):
            if not it.text.strip():
                continue
            if flatten:
                _write_text(page, it)
            else:
                a = page.add_freetext_annot(r + (0, 0, 4, it.size * 0.4), it.text, fontsize=it.size,
                                            text_color=it.color)
                _tag(a, "textbox", author, it.text)
        else:
            if flatten:
                _write_mark(page, it)
            else:
                ch = {"check": "✓", "cross": "✗", "dot": "●"}[it.kind]
                a = page.add_freetext_annot(r, ch, fontsize=r.height * 0.8, fontname="cjk", text_color=it.color)
                _tag(a, "textbox", author, ch)
        n += 1
    return n


def preview_page(doc: fitz.Document, pno: int, items: list[Item]) -> fitz.Document:
    """A one-page copy of page pno with the items written on it (what the screen shows while you place them)."""
    tmp = fitz.open()
    tmp.insert_pdf(doc, from_page=pno, to_page=pno)
    place(tmp, [Item(0, it.kind, it.rect, it.text, it.png, it.size, it.color) for it in items if it.page == pno])
    return tmp


# ---- signatures kept on this PC
def sig_dir():
    from . import paths
    d = paths.data_dir() / "signatures"
    d.mkdir(parents=True, exist_ok=True)
    return d


def saved_signature(kind: str = "signature") -> bytes:
    f = sig_dir() / f"{kind}.png"
    try:
        return f.read_bytes()
    except OSError:
        return b""


def save_signature(png: bytes, kind: str = "signature") -> None:
    f = sig_dir() / f"{kind}.png"
    tmp = f.with_suffix(".tmp")
    tmp.write_bytes(png)
    os.replace(tmp, f)


def forget_signature(kind: str = "signature") -> None:
    try:
        (sig_dir() / f"{kind}.png").unlink()
    except OSError:
        pass


def clean_signature_picture(data: bytes, color=(10, 20, 90)) -> bytes:
    """A photo / scan of a signature on paper: the paper becomes transparent, the ink one even colour, cut to the
    ink. Raises ReviewError when no ink is found."""
    import numpy as np
    from PIL import Image
    img = Image.open(io.BytesIO(data)).convert("L")
    if max(img.size) > 1600:
        img.thumbnail((1600, 1600))
    g = np.asarray(img).astype(np.float32)
    paper = np.percentile(g, 90)
    ink = np.percentile(g, 2)
    if paper - ink < 40:
        raise ReviewError("No signature found in the picture – use a dark pen on white paper")
    a = np.clip((paper - g) / max(1.0, (paper - ink) * 0.7), 0, 1)
    a[a < 0.15] = 0
    ys, xs = np.nonzero(a)
    if len(xs) < 20:
        raise ReviewError("No signature found in the picture")
    pad = 6
    y0, y1 = max(0, ys.min() - pad), min(a.shape[0], ys.max() + pad)
    x0, x1 = max(0, xs.min() - pad), min(a.shape[1], xs.max() + pad)
    a = a[y0:y1, x0:x1]
    rgba = np.zeros(a.shape + (4,), np.uint8)
    rgba[..., 0], rgba[..., 1], rgba[..., 2] = color
    rgba[..., 3] = (a * 255).astype(np.uint8)
    b = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(b, "PNG")
    return b.getvalue()


# ------------------------------------------------------------------ bookmarks, links, attachments, layers, properties
def bookmarks(doc: fitz.Document) -> list[list]:
    """[[level, title, page (1-based)], …]"""
    return [list(t[:3]) for t in doc.get_toc(simple=True)]


def set_bookmarks(doc: fitz.Document, toc: list) -> None:
    """Fix the levels so the list is valid (the first is 1; each at most one deeper than the one before) and save
    it into the document."""
    fixed, prev = [], 0
    for lvl, title, page in toc:
        lvl = max(1, min(int(lvl), prev + 1))
        page = max(1, min(int(page), doc.page_count))
        fixed.append([lvl, str(title).strip() or "Untitled", page])
        prev = lvl
    doc.set_toc(fixed)


def _fresh(doc: fitz.Document, pno: int):
    """Page pno loaded again, so its new / removed links are listed (MuPDF keeps the links a page had when it was
    loaded). When someone still holds the page MuPDF refuses – then the page as it is (the window holds none)."""
    import gc
    gc.collect()                                     # (annotation objects no one uses any more still hold it)
    try:
        return doc.reload_page(doc[pno])
    except (AssertionError, RuntimeError, ValueError):
        return doc[pno]


def links(doc: fitz.Document, pno: int) -> list[dict]:
    """The page's links, read from the PDF's own objects (always current – MuPDF's own list is the one the page had
    when it was loaded): [{xref, rect (page coordinates), kind: web | page | other, uri, page (0-based or -1)}]."""
    import re
    page = doc[pno]
    pages = {doc.page_xref(i): i for i in range(doc.page_count)}
    out = []
    for xref, typ, _id in page.annot_xrefs():
        if typ != fitz.PDF_ANNOT_LINK:
            continue
        kind_r, raw = doc.xref_get_key(xref, "Rect")
        if kind_r != "array":
            continue
        nums = [float(v) for v in raw.strip("[]").split()[:4]]
        rect = fitz.Rect(*nums) * page.transformation_matrix
        rect.normalize()
        uri_t, uri = doc.xref_get_key(xref, "A/URI")
        dest = ""
        for key in ("A/D", "Dest"):
            t, v = doc.xref_get_key(xref, key)
            if t == "array":
                dest = v
                break
        target = -1
        m = re.match(r"\[\s*(\d+)\s+0\s+R", dest)
        if m:
            target = pages.get(int(m.group(1)), -1)
        kind = "web" if uri_t == "string" else "page" if target >= 0 else "other"
        out.append({"xref": xref, "rect": tuple(rect), "kind": kind, "uri": uri if uri_t == "string" else "",
                    "page": target})
    return out


def add_link(doc: fitz.Document, pno: int, rect, target: str) -> None:
    """target: a web address (http…, mailto:) or a page number ("12")."""
    target = target.strip()
    r = fitz.Rect(rect)
    if target.isdigit():
        n = int(target) - 1
        if not 0 <= n < doc.page_count:
            raise ReviewError(f"There is no page {target}")
        page = doc[pno]
        page.insert_link({"kind": fitz.LINK_GOTO, "from": r, "page": n, "to": fitz.Point(0, 0), "zoom": 0})
        del page
        _fresh(doc, pno)                             # (MuPDF lists a page's links as it loaded them)
        return
    low = target.lower()
    if low.startswith("www."):
        target = "https://" + target
    elif not low.startswith(("http://", "https://", "mailto:")):
        raise ReviewError("A link goes to a web address (https://…), an e-mail (mailto:…) or a page number")
    page = doc[pno]
    page.insert_link({"kind": fitz.LINK_URI, "from": r, "uri": target})
    del page
    _fresh(doc, pno)


def delete_link(doc: fitz.Document, pno: int, xref: int) -> None:
    page = doc[pno]
    page.delete_link({"xref": xref, "kind": fitz.LINK_NONE, "id": ""})
    del page
    _fresh(doc, pno)


def attachments(doc: fitz.Document) -> list[dict]:
    out = []
    for name in doc.embfile_names():
        info = doc.embfile_info(name)
        out.append({"name": name, "file": info.get("filename") or name, "size": info.get("size", 0),
                    "desc": info.get("description", "")})
    return out


def attach(doc: fitz.Document, path: str, desc: str = "") -> str:
    base = os.path.basename(path)
    name, n = base, 2
    while name in doc.embfile_names():
        stem, ext = os.path.splitext(base)
        name = f"{stem} ({n}){ext}"
        n += 1
    with open(path, "rb") as f:
        doc.embfile_add(name, f.read(), filename=base, desc=desc)
    return name


def save_attachment(doc: fitz.Document, name: str, out: str) -> str:
    with open(out, "wb") as f:
        f.write(doc.embfile_get(name))
    return out


def remove_attachment(doc: fitz.Document, name: str) -> None:
    doc.embfile_del(name)


def layers(doc: fitz.Document) -> list[dict]:
    """The document's layers (optional content): [{xref, name, on}]."""
    out = []
    try:
        ocgs = doc.get_ocgs() or {}
    except Exception:  # noqa: BLE001
        return out
    import re                                        # (the default view's ON / OFF lists, read from the PDF itself:
    cat = doc.pdf_catalog()                          #  MuPDF reports a change only after the file is opened again)

    def refs(key):
        t, v = doc.xref_get_key(cat, f"OCProperties/D/{key}")
        return {int(x) for x in re.findall(r"(\d+)\s+0\s+R", v)} if t == "array" else None
    off, on_list = refs("OFF") or set(), refs("ON")
    base_off = doc.xref_get_key(cat, "OCProperties/D/BaseState")[1] == "/OFF"
    for xref, o in ocgs.items():
        on = (xref in on_list) if base_off and on_list is not None else xref not in off
        out.append({"xref": xref, "name": o.get("name", f"Layer {xref}"), "on": on})
    return sorted(out, key=lambda d: d["name"].lower())


def set_layers(doc: fitz.Document, on: list[int], off: list[int]) -> None:
    """Which layers show when the document opens (and prints)."""
    doc.set_layer(-1, on=list(on), off=list(off))


PROPS = ("title", "author", "subject", "keywords", "creator", "producer")
LAYOUTS = {"SinglePage": "One page", "OneColumn": "Scrolling", "TwoPageLeft": "Two pages",
           "TwoPageRight": "Two pages, cover alone", "TwoColumnLeft": "Two pages, scrolling"}
MODES = {"UseNone": "Just the page", "UseOutlines": "Bookmarks panel", "UseThumbs": "Page thumbnails",
         "FullScreen": "Full screen"}


def properties(doc: fitz.Document) -> dict:
    meta = doc.metadata or {}
    out = {k: meta.get(k, "") or "" for k in PROPS}
    out.update(pages=doc.page_count, version=meta.get("format", ""), encrypted=bool(meta.get("encryption")),
               size=tuple(round(v) for v in doc[0].rect[2:]) if doc.page_count else (0, 0),
               layout=doc.pagelayout, mode=doc.pagemode, created=meta.get("creationDate", ""),
               modified=meta.get("modDate", ""))
    fonts = set()
    for pno in range(min(doc.page_count, 200)):
        for f in doc.get_page_fonts(pno):
            fonts.add((f[3].split("+")[-1], f[1] or "?", "embedded" if f[1] != "n/a" and f[0] else ""))
    out["fonts"] = sorted(fonts)
    return out


def set_properties(doc: fitz.Document, values: dict, layout: str = "", mode: str = "") -> None:
    meta = dict(doc.metadata or {})
    for k in PROPS:
        if k in values:
            meta[k] = str(values[k])
    meta["modDate"] = now_pdf()
    doc.set_metadata({k: v for k, v in meta.items() if k in (*PROPS, "creationDate", "modDate") and v is not None})
    if layout:
        doc.set_pagelayout(layout)
    if mode:
        doc.set_pagemode(mode)


def save(doc: fitz.Document, path: str, out: str | None = None, password: str = "", writer=None) -> fitz.Document:
    """Save into the same file: incrementally when the document was opened from that file (the original bytes stay,
    the changes are added – signatures made before stay valid); else a full save through a temporary file that
    replaces it (a document opened from memory – as PDF Tools open them – doesn't hold the file; one opened from the
    file is closed first and opened again, as Windows can't replace a file that is open). out: Save as (the
    document stays the one open). writer (Phase 131): writes a big PDF away from the window. Returns the document to
    go on with."""
    from .pdf_tools import save as write_here

    def full_save(d, to, **kw):
        if not (writer and writer(d, to, False, kw.get("garbage", 3))):
            write_here(d, to, **kw)
    target = out or path
    if target != path:
        full_save(doc, target, garbage=3, deflate=True)
        return doc
    same = bool(doc.name) and os.path.isfile(doc.name) and os.path.abspath(doc.name) == os.path.abspath(path)
    if same and doc.can_save_incrementally():
        doc.saveIncr()
        return doc
    tmp = path + ".udp.tmp"
    full_save(doc, tmp, garbage=3, deflate=True)
    if not same:                                     # (opened from memory – as PDF Tools do: the file isn't held)
        os.replace(tmp, path)
        return doc
    doc.close()
    os.replace(tmp, path)
    new = fitz.open(path)
    if new.needs_pass and password:
        new.authenticate(password)
    return new
