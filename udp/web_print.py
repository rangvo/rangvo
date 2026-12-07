"""Phase 97 – a web page printed to PDF, cleaned up (the owner's judgment from CaseMine, printed by Edge: every page
carries the browser's date / title / address / "2/17" lines, the site's title bar printed over the first line of
text with its white box, and faint shadows round the page card).

`is_web_print(doc)` – made by a browser's "Save as PDF" (Chrome / Edge / Firefox: Skia, Qt, cairo …) and its pages
carry such lines. `clean(doc)` takes out, by their own drawing commands (nothing else on a page moves or changes):

* the browser's own lines in the top and bottom margins – a date and time, the page's title, its address, "n/N";
* text repeated at the same place on most pages near the top (a site's fixed title bar), and the white box drawn
  under it;
* faint shadows (boxes painted at under 20 % strength).

The judgment's own text, its page numbers and pictures stay. Returns what was taken out, for the message."""
from __future__ import annotations

import re
from collections import Counter

import pymupdf as fitz

BROWSERS = ("chrome", "edg/", "firefox", "mozilla", "safari", "skia", "cairo", "qt ")
DATE = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4},?\s+\d{1,2}:\d{2}(\s*[AP]M)?$", re.I)
COUNTER = re.compile(r"^\d{1,4}\s*/\s*\d{1,4}$")
URL = re.compile(r"^(https?://|www\.)\S+$", re.I)


def is_web_print(doc: fitz.Document) -> bool:
    meta = " ".join(str(v or "") for v in (doc.metadata or {}).values()).lower()
    if not any(b in meta for b in BROWSERS) or doc.page_count == 0:
        return False
    return bool(_margin_lines(doc, 0))


def _lines(page: fitz.Page) -> list[tuple[fitz.Rect, str]]:
    out = []
    for b in page.get_text("dict").get("blocks", []):
        for ln in b.get("lines", []):
            t = "".join(sp["text"] for sp in ln["spans"]).strip()
            if t:
                out.append((fitz.Rect(ln["bbox"]), t))
    return out


def _margin_lines(doc: fitz.Document, pno: int) -> list[fitz.Rect]:
    """The browser's own lines on a page: in the top / bottom 36 points, a date, an address or "n/N"."""
    page = doc[pno]
    h = page.rect.height
    found = []
    for r, t in _lines(page):
        if r.y1 < 36 or r.y0 > h - 36:
            parts = [p for p in re.split(r"\s{2,}", t) if p]
            if any(DATE.match(p) or URL.match(p) or COUNTER.match(p) for p in parts) or DATE.match(t) or \
                    URL.match(t) or COUNTER.match(t):
                found.append(r)
    if found:                                          # the title printed beside the date: same top line
        for r, t in _lines(page):
            if (r.y1 < 36 or r.y0 > h - 36) and not any(abs(r.y0 - f.y0) > 3 for f in found[:1]) and \
                    r not in found:
                found.append(r)
    return found


def _repeated(doc: fitz.Document) -> dict[int, list[fitz.Rect]]:
    """Lines repeated at the same place (±2 pt) with the same text on most pages, in the top 15 % of the page."""
    spots: Counter = Counter()
    per: dict[int, list] = {}
    for pno in range(doc.page_count):
        page = doc[pno]
        lim = 0.15 * page.rect.height
        got = [(r, t) for r, t in _lines(page) if r.y0 < lim]
        per[pno] = got
        for key in {(round(r.x0 / 2), round(r.y0 / 2), t) for r, t in got}:
            spots[key] += 1                                # (once per page)
    need = max(2, int(0.6 * doc.page_count))
    common = {k for k, n in spots.items() if n >= need}
    out: dict[int, list] = {}
    for pno, got in per.items():
        out[pno] = [r for r, t in got if (round(r.x0 / 2), round(r.y0 / 2), t) in common]
    return out


def clean(doc: fitz.Document) -> dict:
    """See the module's text. {"lines": n, "boxes": n, "shadows": n}."""
    told: dict = {}
    for told in clean_steps(doc):
        pass
    return {k: told.get(k, 0) for k in ("lines", "boxes", "shadows")}


def clean_steps(doc: fitz.Document):
    """106.1: the same, a page at a time – after each page it yields {"page": n (done), "pages": total, "lines" …},
    so the window can say "Cleaning page 3 of 17…" and stay usable in between (the document stays in the window's
    own thread – PyMuPDF must not be used from two threads at once)."""
    from . import pdf_edit as pe
    from . import pdf_stream
    told = {"lines": 0, "boxes": 0, "shadows": 0, "page": 0, "pages": doc.page_count}
    rep = _repeated(doc) if doc.page_count >= 2 else {}
    for pno in range(doc.page_count):
        told["page"] = pno + 1
        yield dict(told)
        page = doc[pno]
        targets = _margin_lines(doc, pno) + rep.get(pno, [])
        if not targets:
            continue
        bar = fitz.Rect()
        for r in rep.get(pno, []):
            if r.y0 >= 36:                                 # (the site's own bar, not the browser's line)
                bar |= r
        for b in pe.text_blocks(doc, pno):
            br = fitz.Rect(b.rect)
            if any(abs((br & t).get_area()) >= 0.6 * abs(br.get_area()) for t in targets):
                try:
                    if pe._wipe_by_commands(page, b):
                        told["lines"] += 1
                except Exception:  # noqa: BLE001 – one that can't be taken out alone stays
                    pass
        content = pdf_stream.read(page, clean=True)
        if content is None:
            continue
        hide = []
        for p in content.paths:
            pr = fitz.Rect(p.rect)
            if p.alpha < 0.2 or p.soft:
                hide.append(p)                             # a faint shadow
                told["shadows"] += 1
            elif not bar.is_empty and pr.contains(bar + (1, 1, -1, -1)) and pr.height < 0.15 * page.rect.height and \
                    pr.width > 0.6 * page.rect.width:
                hide.append(p)                             # the white box under the title bar
                told["boxes"] += 1
        if hide:
            pdf_stream.change(page, content, hide=hide)
    pe_cache = getattr(doc, "_udp_rules", None)
    if isinstance(pe_cache, dict):
        pe_cache.clear()
    told["page"] = doc.page_count
    yield dict(told)
