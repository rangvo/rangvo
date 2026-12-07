"""Phase 110 – Reader comfort: the parts that need no window.

* `ink_darken(pix)` – faded scans: the writing is made darker and the paper cleaner. Applied to the page picture only
  (never to the file), before the reading theme's colours are put on – so every theme works with it.
* `collect_notes(doc)` / `notes_markdown(...)` / `export_notes(...)` – the highlights, underlines and notes of a PDF,
  written to a Markdown or a Word (.docx) file.
* `speed_text(v)` / `speed_value(text)` – the voice speed as people say it ("1.0×") for the spin box whose stored value
  stays −1 … +1 (the PC's own voice takes it as it is; the natural voice maps it to 0.5 … 1.5 ×).
"""
from __future__ import annotations

import html
import os
import re

import pymupdf

# ------------------------------------------------------------------ ink darken
GAMMA = 1.5            # > 1 darkens the middle greys: faded ink turns dark without the paper getting a grey cast
MIN_PAPER = 90         # a page whose "paper" is this dark already is a dark page – left as it is


def _levels(gray, gamma: float):
    """The look-up table (256 bytes) for a page: its darkest 1 % become black, its paper (the bright 90th percentile)
    white, with `gamma` on the way. None when the page needs nothing (a dark page, or no range to stretch)."""
    import numpy as np
    sample = gray[::3, ::3]
    paper = float(np.percentile(sample, 90))
    ink = float(np.percentile(sample, 1))
    if paper < MIN_PAPER or paper - ink < 25:
        return None
    ink = min(ink, paper - 25)
    x = np.arange(256, dtype=np.float32)
    lut = 255.0 * np.clip((x - ink) / (paper - ink), 0.0, 1.0) ** gamma
    return lut.astype(np.uint8)


def ink_darken(pix: pymupdf.Pixmap, gamma: float = GAMMA) -> pymupdf.Pixmap:
    """A darker-ink copy of the page picture (the same size); `pix` itself when there is nothing to do."""
    try:
        import numpy as np
    except ImportError:                                   # (OpenCV brings numpy; without it the page stays as it is)
        return pix
    if pix.width < 2 or pix.height < 2:
        return pix
    src = pix if pix.n == 3 and not pix.alpha else pymupdf.Pixmap(pymupdf.csRGB, pix)
    w, h = src.width, src.height
    buf = np.frombuffer(src.samples, dtype=np.uint8).reshape(h, src.stride)[:, :w * 3].reshape(h, w, 3)
    gray = buf.max(axis=2)                                 # (the brightest channel: coloured ink counts as ink)
    lut = _levels(gray, gamma)
    if lut is None:
        return pix
    out = np.ascontiguousarray(lut[buf])
    return pymupdf.Pixmap(pymupdf.csRGB, w, h, out.tobytes(), False)


# ------------------------------------------------------------------ notes and highlights
KIND_NAMES = {"Highlight": "Highlight", "Underline": "Underline", "StrikeOut": "Strike-out", "Squiggly": "Squiggly",
              "Text": "Note", "FreeText": "Note", "Ink": "Drawing"}


def collect_notes(doc: pymupdf.Document) -> list[dict]:
    """Every mark of a PDF in page order: {page (1-based), kind, text (what is marked), note (what you wrote)}."""
    out: list[dict] = []
    if doc is None or not getattr(doc, "is_pdf", False):
        return out
    for pno in range(doc.page_count):
        page = doc[pno]
        for a in page.annots() or []:
            kind = a.type[1]
            if kind not in KIND_NAMES:
                continue
            note = (a.info.get("content") or "").strip()
            marked = ""
            if kind in ("Highlight", "Underline", "StrikeOut", "Squiggly"):
                rect = a.rect
                marked = " ".join(page.get_text("text", clip=rect).split())
            if kind == "Ink" and not note:
                note = "(a freehand drawing)"
            out.append({"page": pno + 1, "kind": KIND_NAMES[kind], "text": marked, "note": note,
                        "y": round(a.rect.y0, 1)})
    out.sort(key=lambda n: (n["page"], n["y"]))
    return out


def _md(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]<>#|])", r"\\\1", text)


def notes_markdown(title: str, notes: list[dict]) -> str:
    """The notes as Markdown: one heading per page, a quote for the marked words, the note below it."""
    lines = [f"# {_md(title)}", "", f"{len(notes)} highlight(s) and note(s)", ""]
    page = None
    for n in notes:
        if n["page"] != page:
            page = n["page"]
            lines += [f"## Page {page}", ""]
        label = f"**{n['kind']}**"
        if n["text"]:
            lines.append(f"> {_md(n['text'])}")
            lines.append("")
            lines.append(label + (f" – {_md(n['note'])}" if n["note"] else ""))
        else:
            lines.append(label + (f": {_md(n['note'])}" if n["note"] else ""))
        lines.append("")
    if not notes:
        lines.append("_Nothing is highlighted or noted in this book._")
    return "\n".join(lines).rstrip() + "\n"


def notes_docx(title: str, notes: list[dict], out: str) -> None:
    import docx
    d = docx.Document()
    d.add_heading(title, level=1)
    d.add_paragraph(f"{len(notes)} highlight(s) and note(s)")
    page = None
    for n in notes:
        if n["page"] != page:
            page = n["page"]
            d.add_heading(f"Page {page}", level=2)
        if n["text"]:
            try:
                q = d.add_paragraph(n["text"], style="Quote")
            except KeyError:                               # (a template without the "Quote" style)
                q = d.add_paragraph(n["text"])
                q.paragraph_format.left_indent = docx.shared.Cm(1)
            q.runs[0].italic = True
        p = d.add_paragraph()
        p.add_run(n["kind"]).bold = True
        if n["note"]:
            p.add_run(" – " + n["note"])
    if not notes:
        d.add_paragraph("Nothing is highlighted or noted in this book.")
    d.save(out)


def export_notes(doc: pymupdf.Document, out: str, title: str = "") -> str:
    """Write the notes of `doc` to `out` (.md or .docx – by the name). Returns the path written."""
    notes = collect_notes(doc)
    title = title or os.path.splitext(os.path.basename(getattr(doc, "name", "") or "Notes"))[0] or "Notes"
    ext = os.path.splitext(out)[1].lower()
    if ext == ".docx":
        notes_docx(title, notes, out)
    else:
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(notes_markdown(title, notes))
    return out


# ------------------------------------------------------------------ voice speed as people say it
def speed_of(v: float) -> float:
    """−1 … +1 → 0.5 … 1.5 ×."""
    return round(1.0 + 0.5 * float(v), 2)


def speed_text(v: float) -> str:
    return f"{speed_of(v):.1f}×"


def speed_value(text: str) -> float | None:
    """"1.2×" / "1.2x" / "1.2" → the stored value (−1 … +1), None when it isn't a number."""
    m = re.search(r"\d+(?:[.,]\d+)?", text or "")
    if not m:
        return None
    x = float(m.group(0).replace(",", "."))
    return max(-1.0, min(1.0, (x - 1.0) / 0.5))


# ------------------------------------------------------------------ the look-up window's text
def lookup_text(offline: list[str] | None, online: list[str] | None, error: str = "", looking: bool = False,
                have_offline: bool = False) -> str:
    """The word window's text (rich text). The offline dictionary (WordNet) answers at once; the online one is added
    when it arrives – or its failure is told in one line, without hiding what the offline one found."""
    parts: list[str] = []
    if offline:
        parts.append("<b>Offline dictionary</b><br>" + "<br>".join("• " + html.escape(d) for d in offline))
    if online:
        parts.append("<b>Online</b><br>" + "<br>".join("• " + html.escape(d) for d in online))
    if parts:
        if error and not online:
            parts.append("<i>The online dictionary needs internet.</i>")
        return "<br><br>".join(parts)
    if looking:
        return "Looking up…"
    if error:
        return ("No offline answer, and the online dictionary needs internet." if have_offline
                else "The online dictionary needs internet – or get the offline dictionary below.")
    return "No English definition found."
