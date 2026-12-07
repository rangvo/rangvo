"""Small pictures of files for Find Files (Phase 31): a thumbnail, or the front page of a PDF / eBook.

Everything here comes from the internet, so it is handled carefully:

* pictures are decoded by Pillow (refused above 40 megapixels, so a "decompression bomb" can't eat the memory)
  and re-saved as a small PNG – the window only ever shows that PNG;
* the front page of a PDF / EPUB is drawn by `first_page`, which always runs in the helper process
  (udp/pdf_jobs.py, job "first_page"): a broken or hostile file can crash or hang only the helper, which is
  stopped after a time limit – never the app. Only page 1 is drawn, without annotations or forms, and nothing
  in the file (links, JavaScript, attachments) is ever run or opened.
"""
from __future__ import annotations

import io
import re

MAX_SIDE = 360                     # the longest side of a preview, in pixels
MAX_PIXELS = 40_000_000            # a picture bigger than this isn't decoded at all
DOC_TYPES = {".pdf": "pdf", ".epub": "epub", ".mobi": "mobi", ".fb2": "fb2", ".cbz": "cbz", ".xps": "xps",
             ".oxps": "xps"}


def image_png(data: bytes, max_side: int = MAX_SIDE) -> bytes:
    """Any picture (JPEG, PNG, GIF, WebP, TIFF, BMP…) → a small PNG."""
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        w, h = im.size
        if w <= 0 or h <= 0 or w * h > MAX_PIXELS:
            raise ValueError("the picture is too big to preview")
        im.draft("RGB", (max_side * 2, max_side * 2))          # JPEG: decode at a smaller size (fast)
        im.thumbnail((max_side, max_side))
        im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
        out = io.BytesIO()
        im.save(out, "PNG", optimize=False)
        return out.getvalue()


_CATALOG = re.compile(rb"(\d{1,9})\s+(\d{1,5})\s+obj\s*<<(?:(?!endobj).){0,400}?/Type\s*/Catalog", re.S)


def _open_partial_pdf(fitz, path: str):
    """Only the start of a PDF was fetched, so its table of contents at the end is missing. MuPDF can rebuild it
    from the objects it finds, but needs to know which one is the document's root: point it there."""
    with open(path, "rb") as fh:
        data = fh.read()
    m = _CATALOG.search(data)
    if not m:
        raise ValueError("page 1 isn't at the start of this PDF – no preview without the whole file")
    fixed = data + b"\ntrailer\n<</Root " + m.group(1) + b" " + m.group(2) + b" R>>\n%%EOF\n"
    return fitz.open(stream=fixed, filetype="pdf")


def first_page(path: str, out: str, kind: str = "pdf", max_side: int = MAX_SIDE) -> dict:
    """(helper process) Draw page 1 of a PDF / eBook – even of a PDF that is only partly downloaded."""
    import pymupdf as fitz
    fitz.TOOLS.mupdf_display_errors(False)
    if kind not in DOC_TYPES.values():
        raise ValueError("not a document type")
    try:
        doc = fitz.open(path, filetype=kind)
    except Exception:  # noqa: BLE001
        if kind != "pdf":
            raise
        doc = _open_partial_pdf(fitz, path)
    try:
        if doc.needs_pass:
            raise ValueError("the file is locked with a password")
        if doc.is_reflowable:
            doc.layout(width=400, height=600, fontsize=11)
        if doc.page_count < 1:
            raise ValueError("no pages")
        page = doc.load_page(0)
        r = page.rect
        if r.width <= 0 or r.height <= 0:
            raise ValueError("an empty page")
        zoom = min(2.0, max_side / max(r.width, r.height))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False, annots=False)
        pix.save(out)
        return {"out": out, "pages": doc.page_count, "complete": not doc.is_repaired}
    finally:
        doc.close()
