"""E-book format converter (Phase 44).

Turns any book the Reader can open – EPUB, MOBI / unprotected AZW3, FB2, CBZ / CBR comics, XPS, PDF, TXT,
Markdown, HTML – into:

  * EPUB  – an EPUB 3 book that adapts to any screen (Kindles take it through Amazon's "Send to Kindle");
  * PDF   – fixed pages (A5, A4, Letter or 6×9 in, with the font size you choose for re-flowing books);
  * TXT   – plain text;
  * AZW3 / MOBI – only when Calibre (free, calibre-ebook.com) is installed: the app then runs its
    `ebook-convert` program, like it runs FFmpeg. Without Calibre these two are simply not offered.

Everything else is done with MuPDF (PyMuPDF), already inside the app – no new library. Books from the internet are
untrusted files, so the work runs in the PDF helper process (`pdf_jobs`, job "ebook_convert"), with a memory cap,
and every output is written to a ".part" file first and moved into place only when complete.

How the EPUB is made: a re-flowing book is laid out on one very tall page per chapter (so no paragraph is cut at a
page edge), each chapter's text is taken as XHTML (headings, paragraphs, bold/italic, pictures) and the pictures are
stored as files in the book. A fixed-page book (PDF, comic, XPS) is grouped into chapters by its outline. A scanned
PDF has no text to reflow: its pages come out as pictures, and the result says so (run "Make searchable (OCR)"
first for real text). DRM-protected books can't be opened at all – that is said plainly too.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import html as htmllib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile

TARGETS = {   # key: (label, extension)
    "epub": ("EPUB e-book – adapts to any screen (Kindle: via Send to Kindle)", ".epub"),
    "pdf": ("PDF – fixed pages that look the same everywhere", ".pdf"),
    "txt": ("Plain text (.txt)", ".txt"),
    "azw3": ("Kindle AZW3 – newer Kindles (made by Calibre)", ".azw3"),
    "mobi": ("Kindle MOBI – older Kindles (made by Calibre)", ".mobi"),
}
CALIBRE_TARGETS = {"azw3", "mobi"}
PAGE_SIZES = {   # key: (label, width, height) in points
    "a5": ("A5 – e-reader / phone", 420, 595),
    "6x9": ("6 × 9 in – paperback", 432, 648),
    "a4": ("A4 – printing", 595, 842),
    "letter": ("US Letter – printing", 612, 792),
}
CONVERTIBLE = {".epub", ".mobi", ".azw", ".azw3", ".fb2", ".cbz", ".cbr", ".xps", ".oxps", ".pdf", ".txt", ".md",
               ".html", ".htm", ".xhtml"}
_OWN = {".epub": "epub", ".pdf": "pdf", ".txt": "txt", ".azw3": "azw3", ".mobi": "mobi"}
_TALL = 100000                           # points: one laid-out page per chapter for re-flowing books
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

CSS = ("body { margin: 0 4%; line-height: 1.45; }\n"
       "h1, h2, h3 { line-height: 1.2; page-break-after: avoid; }\n"
       "p { margin: 0.35em 0; text-align: justify; }\n"
       "img { max-width: 100%; height: auto; }\n")


class EbookError(Exception):
    pass


# ------------------------------------------------------------------ what can be made from what
def calibre_exe() -> str:
    """Calibre's converter, if Calibre is installed ("" if not)."""
    found = shutil.which("ebook-convert")
    if found:
        return found
    if sys.platform == "win32":
        for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            base = os.environ.get(env)
            if base:
                for sub in ("Calibre2", "Calibre"):
                    exe = os.path.join(base, sub, "ebook-convert.exe")
                    if os.path.isfile(exe):
                        return exe
    return ""


def can_convert(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in CONVERTIBLE


def is_own_format(path: str, fmt: str) -> bool:
    """Is the file already in that format (nothing to convert)?"""
    return _OWN.get(os.path.splitext(path or "")[1].lower()) == fmt


def targets_for(path: str) -> list[str]:
    """The formats this file can be turned into, best first (never its own format; Kindle formats only with
    Calibre installed)."""
    own = _OWN.get(os.path.splitext(path or "")[1].lower())
    out = [t for t in ("epub", "pdf", "txt") if t != own]
    if calibre_exe():
        out += [t for t in ("azw3", "mobi") if t != own]
    return out


def output_path(src: str, fmt: str, folder: str = "") -> str:
    """Where the converted book goes: next to the original (or in `folder`), never over an existing file."""
    from .utils import sanitize_filename, unique_path
    stem = sanitize_filename(os.path.splitext(os.path.basename(src))[0], "book")
    return str(unique_path(folder or os.path.dirname(os.path.abspath(src)), stem + TARGETS[fmt][1]))


# ------------------------------------------------------------------ the job (runs in the helper process)
def convert(src: str, out: str, fmt: str, page_size: str = "a5", font_size: float = 11.0, progress=None) -> dict:
    """Convert `src` to `fmt`, writing `out`. Returns {"out", "title", "parts", "notes"}."""
    if fmt not in TARGETS:
        raise EbookError(f"Unknown format: {fmt}")
    ext = os.path.splitext(src)[1].lower()
    if ext not in CONVERTIBLE:
        raise EbookError(f"{ext or 'This file'} can't be converted as a book")
    if not os.path.isfile(src):
        raise EbookError(f"Can't find {os.path.basename(src)}")
    if fmt in CALIBRE_TARGETS:
        return _calibre(src, out, fmt)
    from .reader_core import UnsupportedFormat, open_document
    try:
        d = open_document(src)
    except UnsupportedFormat as e:
        msg = str(e)
        if "drm" not in msg.lower() and "password" not in msg.lower():
            msg = (f"This {ext.lstrip('.').upper()} file can't be read – it may be damaged, not fully downloaded, "
                   "or DRM-protected (bought from a store).")
        raise EbookError(msg) from e
    notes: list[str] = []
    try:
        meta = _meta(d.doc, src)
        if fmt == "pdf":
            parts = _to_pdf(d, out, page_size, font_size, meta, progress)
        elif fmt == "epub":
            parts = _to_epub(d, out, meta, notes, progress)
        else:
            parts = _to_txt(d, out, progress)
    finally:
        d.close()
    return {"out": out, "title": meta["title"], "parts": parts, "notes": notes}


def _report(progress, frac: float) -> None:
    if progress is not None:
        progress(max(0.0, min(1.0, frac)))


def _meta(doc, src: str) -> dict:
    md = doc.metadata or {}
    title = re.sub(r"\s+", " ", str(md.get("title") or "")).strip()
    author = re.sub(r"\s+", " ", str(md.get("author") or "")).strip()
    if not author and src.lower().endswith(".fb2"):      # MuPDF doesn't report an FB2's author – it's plain XML
        try:
            with open(src, "rb") as f:
                head = f.read(256 * 1024).decode("utf-8", "replace")
            info = re.search(r"<title-info>(.*?)</title-info>", head, re.S)
            m = re.search(r"<author>(.*?)</author>", info.group(1) if info else "", re.S)
            if m:
                names = [re.sub(r"<[^>]+>", "", x).strip() for x in
                         re.findall(r"<(?:first-name|middle-name|last-name)>(.*?)</", m.group(1), re.S)]
                author = htmllib.unescape(" ".join(n for n in names if n))
        except OSError:
            pass
    return {"title": title[:300] or os.path.splitext(os.path.basename(src))[0], "author": author[:300]}


def _clean_toc(toc) -> list:
    """An outline PyMuPDF accepts: starts at level 1, never jumps more than one level down."""
    out, prev = [], 0
    for item in toc or []:
        try:
            lvl, title, page = int(item[0]), str(item[1]), int(item[2])
        except (TypeError, ValueError, IndexError):
            continue
        lvl = max(1, min(lvl, prev + 1))
        out.append([lvl, title[:300], max(1, page)])
        prev = lvl
    return out


def _atomic(out: str):
    """The temporary name an output is written to before it is moved into place."""
    return out + ".part"


# ---- PDF
def _to_pdf(d, out: str, page_size: str, font_size: float, meta: dict, progress) -> int:
    import pymupdf
    doc = d.doc
    if d.is_pdf:
        shutil.copyfile(d.path, out)                     # (the dialog never offers PDF → PDF)
        return doc.page_count
    if d.reflowable:
        _l, w, h = PAGE_SIZES.get(page_size, PAGE_SIZES["a5"])
        doc.layout(width=w, height=h, fontsize=max(6.0, min(float(font_size), 36.0)))
    n = doc.page_count
    pdf = pymupdf.open()
    step = 25
    for start in range(0, n, step):
        part = pymupdf.open("pdf", doc.convert_to_pdf(start, min(start + step, n) - 1))
        pdf.insert_pdf(part)
        part.close()
        _report(progress, min(start + step, n) / max(n, 1) * 0.95)
    try:
        toc = _clean_toc(doc.get_toc())
        if toc:
            pdf.set_toc([t for t in toc if t[2] <= pdf.page_count])
    except Exception:  # noqa: BLE001 - an odd outline must not lose the whole book
        pass
    pdf.set_metadata({"title": meta["title"], "author": meta["author"], "creator": "Rangvo",
                      "producer": "Rangvo (MuPDF)"})
    tmp = _atomic(out)
    pdf.save(tmp, garbage=3, deflate=True)
    pdf.close()
    os.replace(tmp, out)
    _report(progress, 1.0)
    return n


# ---- TXT
def _to_txt(d, out: str, progress) -> int:
    doc = d.doc
    if d.reflowable:
        doc.layout(width=500, height=_TALL, fontsize=11)
    n = doc.page_count
    parts = []
    for i in range(n):
        t = doc[i].get_text("text").strip()
        if t:
            parts.append(t)
        _report(progress, (i + 1) / max(n, 1))
    if not parts:
        raise EbookError("No text found – this looks like a scan. Use “Make searchable (OCR)” on it first.")
    tmp = _atomic(out)
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n\n".join(parts) + "\n")
    os.replace(tmp, out)
    return len(parts)


# ---- EPUB
_DATA_IMG = re.compile(r'src="data:image/([a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)"')
_IMG_EXT = {"png": "png", "jpeg": "jpg", "jpg": "jpg", "gif": "gif", "webp": "webp", "svg+xml": "svg"}
_IMG_MIME = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
             "svg": "image/svg+xml"}


def _page_xhtml(page) -> str:
    import pymupdf
    x = page.get_text("xhtml", flags=pymupdf.TEXTFLAGS_XHTML | pymupdf.TEXT_PRESERVE_IMAGES)
    x = re.sub(r'^\s*<div id="page\d+">', "", x)          # MuPDF wraps each page in its own <div>
    return re.sub(r"</div>\s*$", "", x)


def _well_formed(fragment: str) -> str:
    """An HTML fragment as well-formed XHTML (EPUB readers are strict)."""
    import lxml.etree as et
    import lxml.html
    root = lxml.html.fragment_fromstring(fragment or "<p></p>", create_parent="div")
    return "".join(et.tostring(c, method="xml", encoding="unicode") for c in root) or "<p></p>"


_HEAD = re.compile(r"<(h[1-3])\b[^>]*>(.*?)</\1>", re.S | re.I)


def _norm(s: str) -> str:
    return re.sub(r"\W+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", s or ""))).strip().lower()


def _split(body: str, wanted: set) -> list[tuple]:
    """Cut a chapter's XHTML at its headings: those whose text the outline names (`wanted`), or every <h1> when
    the book has no outline. Returns [(title or None, fragment)]; [(None, body)] when there's nothing to cut."""
    cuts = []
    for m in _HEAD.finditer(body):
        text = _norm(m.group(2))
        if (text in wanted) if wanted else m.group(1).lower() == "h1":
            cuts.append((m.start(), re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", m.group(2))))
                         .strip()[:120]))
    if not cuts:
        return [(None, body)]
    segs = []
    if re.sub(r"<[^>]+>", "", body[:cuts[0][0]]).strip() or "<img" in body[:cuts[0][0]]:
        segs.append((None, body[:cuts[0][0]]))           # front matter (title page, cover picture…)
    for i, (pos, title) in enumerate(cuts):
        segs.append((title or None, body[pos:cuts[i + 1][0] if i + 1 < len(cuts) else len(body)]))
    return segs


def _heading(body: str) -> str:
    m = re.search(r"<h[1-3][^>]*>(.*?)</h[1-3]>", body, re.S | re.I)
    if not m:
        return ""
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", m.group(1)))).strip()[:120]


def _lang(sample: str) -> str:
    if re.search(r"[ঀ-৿]", sample):
        return "bn"
    if re.search(r"[ऀ-ॿ]", sample):
        return "hi"
    return "en"


def _to_epub(d, out: str, meta: dict, notes: list, progress) -> int:
    import pymupdf
    doc = d.doc
    if os.path.splitext(d.path)[1].lower() == ".epub":
        shutil.copyfile(d.path, out)                     # (the dialog never offers EPUB → EPUB)
        return doc.chapter_count
    chapters: list[list] = []                            # [title or None, xhtml body]
    if d.reflowable:
        doc.layout(width=500, height=_TALL, fontsize=11)
        toc = _clean_toc(doc.get_toc())
        located: dict[int, str] = {}                     # chapter → the first outline title that points into it
        for _lvl, title, pg in toc:
            try:
                ch, _p = doc.location_from_page_number(pg - 1)
            except Exception:  # noqa: BLE001
                continue
            located.setdefault(ch, title)
        # MOBI / FB2 / TXT come out of MuPDF as ONE chapter: cut it again at the headings the outline names (or at
        # the <h1>s when the book has no outline), so the e-book gets real chapters and a usable contents list.
        wanted = {_norm(t) for lvl, t, _p in toc if lvl <= 2}
        total = max(doc.chapter_count, 1)
        for ch in range(doc.chapter_count):
            body = "".join(_page_xhtml(doc.load_page((ch, p))) for p in range(doc.chapter_page_count(ch)))
            segs = _split(body, wanted)
            if len(segs) == 1 and segs[0][0] is None:
                segs = [(located.get(ch), body)]
            chapters.extend([list(s) for s in segs])
            _report(progress, (ch + 1) / total * 0.8)
    else:
        n = doc.page_count
        toc1 = [(pg - 1, t) for lvl, t, pg in _clean_toc(doc.get_toc()) if lvl == 1 and 1 <= pg <= n]
        starts = sorted({p for p, _t in toc1} | {0})
        if len(starts) == 1 and n > 10:
            starts = list(range(0, n, 10))
        titles: dict = {}
        for p, t in toc1:
            titles.setdefault(p, t)
        bounds = starts + [n]
        textless = 0
        done = 0
        for a, b in zip(bounds, bounds[1:]):
            body = ""
            for i in range(a, b):
                page = doc[i]
                if not page.get_text("text").strip():
                    textless += 1
                body += _page_xhtml(page)
                done += 1
                _report(progress, done / max(n, 1) * 0.8)
            chapters.append([titles.get(a), body])
        if d.is_pdf and textless >= max(1, (n + 1) // 2):
            notes.append("Most pages of this PDF have no text (it's a scan), so the e-book shows them as pictures. "
                         "Use “Make searchable (OCR)” first to get real, resizable text.")

    # pictures: out of the text (data: addresses) into files of their own, each stored once
    images: dict[str, tuple[str, bytes]] = {}
    cover = ""

    def keep_image(m) -> str:
        nonlocal cover
        kind = m.group(1).lower()
        try:
            data = base64.b64decode(m.group(2))
        except (ValueError, TypeError):
            return 'src=""'
        ext = _IMG_EXT.get(kind)
        if ext is None:                                  # e.g. BMP: not allowed in EPUB – stored as PNG
            try:
                data, ext = pymupdf.Pixmap(data).tobytes("png"), "png"
            except Exception:  # noqa: BLE001
                return 'src=""'
        key = hashlib.sha1(data).hexdigest()
        if key not in images:
            images[key] = (f"img{len(images) + 1:04d}.{ext}", data)
        name = images[key][0]
        if not cover and current[0] == 0:
            cover = name                                 # the first picture of the first part: the cover
        return f'src="images/{name}"'

    current = [0]
    parts = []
    for i, (title, body) in enumerate(chapters):
        current[0] = i
        body = _DATA_IMG.sub(keep_image, body)
        body = _well_formed(body)
        parts.append((title or _heading(body) or f"Part {i + 1}", body))
    _report(progress, 0.9)
    _write_epub(out, meta, parts, images, cover)
    _report(progress, 1.0)
    return len(parts)


def _write_epub(out: str, meta: dict, parts: list, images: dict, cover: str) -> None:
    e = htmllib.escape
    sample = meta["title"] + " " + " ".join(b[:2000] for _t, b in parts[:3])
    lang = _lang(sample)
    uid = f"urn:uuid:{uuid.uuid4()}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def page(title: str, body: str) -> str:
        return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
                f'lang="{lang}" xml:lang="{lang}"><head><meta charset="utf-8"/><title>{e(title)}</title>'
                f'<link rel="stylesheet" type="text/css" href="style.css"/></head><body>{body}</body></html>')

    nav = ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
           '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
           f'<head><meta charset="utf-8"/><title>{e(meta["title"])}</title></head><body>'
           '<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>'
           + "".join(f'<li><a href="ch{i + 1:04d}.xhtml">{e(t)}</a></li>' for i, (t, _b) in enumerate(parts))
           + "</ol></nav></body></html>")
    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="css" href="style.css" media-type="text/css"/>']
    manifest += [f'<item id="ch{i + 1:04d}" href="ch{i + 1:04d}.xhtml" media-type="application/xhtml+xml"/>'
                 for i in range(len(parts))]
    for n, (name, _data) in enumerate(images.values()):
        props = ' properties="cover-image"' if name == cover else ""
        manifest.append(f'<item id="img{n + 1:04d}" href="images/{name}" '
                        f'media-type="{_IMG_MIME[name.rsplit(".", 1)[1]]}"{props}/>')
    spine = "".join(f'<itemref idref="ch{i + 1:04d}"/>' for i in range(len(parts)))
    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f'<dc:identifier id="uid">{uid}</dc:identifier><dc:title>{e(meta["title"])}</dc:title>'
           f'<dc:language>{lang}</dc:language>'
           + (f'<dc:creator>{e(meta["author"])}</dc:creator>' if meta.get("author") else "")
           + f'<meta property="dcterms:modified">{now}</meta></metadata>'
           f'<manifest>{"".join(manifest)}</manifest><spine>{spine}</spine></package>')
    container = ('<?xml version="1.0" encoding="utf-8"?>\n<container version="1.0" '
                 'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                 '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                 '</rootfiles></container>')
    tmp = _atomic(out)
    with zipfile.ZipFile(tmp, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", CSS, compress_type=zipfile.ZIP_DEFLATED)
        for i, (title, body) in enumerate(parts):
            z.writestr(f"OEBPS/ch{i + 1:04d}.xhtml", page(title, body), compress_type=zipfile.ZIP_DEFLATED)
        for name, data in images.values():
            z.writestr(f"OEBPS/images/{name}", data, compress_type=zipfile.ZIP_STORED)
    os.replace(tmp, out)


# ---- Kindle formats through Calibre (optional)
def _run(cmd: list[str], timeout: int):
    """Run Calibre's converter (kept tiny so tests can stand in for it)."""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,  # noqa: S603 (fixed program, args)
                          creationflags=NO_WINDOW)


def _calibre(src: str, out: str, fmt: str) -> dict:
    exe = calibre_exe()
    if not exe:
        raise EbookError("Kindle AZW3 / MOBI files are made by Calibre (free – calibre-ebook.com). Install it and "
                         "try again, or convert to EPUB: Kindles accept EPUB through Amazon's “Send to Kindle”.")
    tmpdir = tempfile.mkdtemp(prefix="udp_calibre_")
    tmp_out = os.path.join(tmpdir, "book" + TARGETS[fmt][1])
    try:
        try:
            r = _run([exe, os.path.abspath(src), tmp_out], 1800)
        except subprocess.TimeoutExpired as e:
            raise EbookError("Calibre took too long and was stopped") from e
        if r.returncode != 0 or not os.path.isfile(tmp_out):
            last = ((r.stderr or "") + "\n" + (r.stdout or "")).strip().splitlines()
            raise EbookError("Calibre couldn't convert it" + (f": {last[-1][:200]}" if last else ""))
        shutil.move(tmp_out, out)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return {"out": out, "title": os.path.splitext(os.path.basename(src))[0], "parts": 0,
            "notes": ["Made with Calibre's converter."]}
