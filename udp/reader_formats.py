"""Phase 64: books the Reader opens through a conversion, made once and kept in <data>/reader_cache/.

* **Word (.docx)** – built in (python-docx): headings, paragraphs (bold, italic, underline, alignment), lists,
  tables and pictures become one HTML page with the pictures inside it, which the Reader shows *reflowable* (the
  font size buttons work). (MuPDF can open .docx itself, but leaves the pictures out.)
* **.doc, .odt, .rtf** – through Microsoft Office or the free LibreOffice, when one is installed (as Convert to PDF
  does), into a PDF.
* **DjVu (.djvu, .djv)** – through the free DjVuLibre (GPL; `ddjvu`, `djvutxt`, `djvused`), when installed: the
  pages become a PDF, a few pages at a time (it can be stopped), and the book's own text layer (`djvutxt`) is laid
  invisibly over each page, so searching, selecting and read-aloud work as in a PDF.

The original file is never changed; a new or changed file (size / time) gets a new conversion.
"""
from __future__ import annotations

import base64
import hashlib
import html
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile

from . import paths

log = logging.getLogger(__name__)

DJVU_EXTS = {".djvu", ".djv"}
WORD_EXTS = {".docx"}
OFFICE_EXTS = {".doc", ".odt", ".rtf"}
CONVERTED_EXTS = DJVU_EXTS | WORD_EXTS | OFFICE_EXTS
DJVU_CHUNK = 20                      # pages converted at a time (progress, Stop)
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
DJVULIBRE_URL = "https://djvu.sourceforge.net/"
DJVULIBRE_WINGET = "DjVuLibre.DjView"


class NeedsProgram(Exception):
    """A free program has to be installed first (the Reader offers it)."""

    def __init__(self, message: str, program: str, url: str, winget: str = ""):
        super().__init__(message)
        self.program, self.url, self.winget = program, url, winget


class ConvertError(Exception):
    pass


def converted(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in CONVERTED_EXTS


def cache_dir():
    d = paths.data_dir() / "reader_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _key(path: str) -> str:
    st = os.stat(path)
    raw = f"{os.path.normcase(os.path.abspath(path))}|{st.st_size}|{int(st.st_mtime_ns)}"
    return hashlib.sha1(raw.encode("utf-8", "surrogatepass")).hexdigest()[:20]


def target(path: str) -> str:
    """Where the readable copy of this file is (made or not)."""
    ext = os.path.splitext(path)[1].lower()
    return str(cache_dir() / (_key(path) + (".html" if ext in WORD_EXTS else ".pdf")))


def cached(path: str) -> str:
    """The readable copy if it is made already, else ""."""
    try:
        t = target(path)
    except OSError:
        return ""
    return t if os.path.isfile(t) and os.path.getsize(t) > 0 else ""


def readable_path(path: str) -> str:
    """What MuPDF can open for this file now: the made copy, or the file itself."""
    return (cached(path) or path) if converted(path) else path


def prepare(path: str, progress=None, stop=None) -> str:
    """The readable copy, made now if needed (can take a while for a big DjVu book – run it in a thread).
    progress(done, total) is called as pages are made; stop is a threading.Event."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in CONVERTED_EXTS:
        return path
    have = cached(path)
    if have:
        return have
    out = target(path)
    part = out + ".part"
    try:
        if ext in WORD_EXTS:
            docx_to_html(path, part)
        elif ext in DJVU_EXTS:
            djvu_to_pdf(path, part, progress, stop)
        else:
            office_to_pdf(path, part)
        os.replace(part, out)
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
    _trim_cache()
    return out


def _trim_cache(keep_bytes: int = 2_000_000_000):
    """Oldest conversions go when the cache grows past ~2 GB (they are made again when needed)."""
    try:
        files = sorted((p for p in cache_dir().iterdir() if p.is_file() and not p.name.endswith(".part")),
                       key=lambda p: p.stat().st_atime, reverse=True)
        total = 0
        for p in files:
            total += p.stat().st_size
            if total > keep_bytes:
                p.unlink(missing_ok=True)
    except OSError:
        pass


def metadata(path: str) -> dict:
    """Title / author / pages for the Library, before anything is converted."""
    ext = os.path.splitext(path)[1].lower()
    out = {"title": "", "author": "", "pages": 0}
    try:
        if ext in WORD_EXTS:
            import docx
            cp = docx.Document(path).core_properties
            out["title"], out["author"] = (cp.title or "").strip(), (cp.author or "").strip()
            if out["author"].lower() in ("python-docx", "docx4j", "apache poi", "unknown"):
                out["author"] = ""                       # (the program that wrote the file, not a person)
        elif ext in DJVU_EXTS and djvulibre("djvused"):
            out["pages"] = djvu_pages(path)
    except Exception:  # noqa: BLE001  (a damaged file: added by its name, the Reader says what's wrong)
        log.debug("no metadata for %s", path, exc_info=True)
    return out


# ------------------------------------------------------------------ Word (.docx) – built in
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_IMG_TYPES = {"image/png", "image/jpeg", "image/gif", "image/bmp", "image/tiff", "image/webp"}
MAX_PICTURE = 15 * 1024 * 1024


def docx_to_html(path: str, out: str) -> str:
    """One HTML page for the Reader: the document's text, lists, tables and pictures (inside the page)."""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    try:
        d = docx.Document(path)
    except Exception as e:  # noqa: BLE001
        raise ConvertError(f"this Word file can't be read ({e.__class__.__name__}) – it may be damaged, or a "
                           "different format with a .docx name") from e
    parts = d.part

    def pictures(run_el) -> str:
        out_ = []
        for blip in run_el.iter(_A_BLIP):
            rid = blip.get(_R_EMBED)
            part = parts.related_parts.get(rid) if rid else None
            ctype = getattr(part, "content_type", "")
            blob = getattr(part, "blob", b"")
            if ctype in _IMG_TYPES and 0 < len(blob) <= MAX_PICTURE:
                out_.append(f'<img src="data:{ctype};base64,{base64.b64encode(blob).decode("ascii")}" '
                            'style="max-width:100%"/>')
        return "".join(out_)

    def runs(p: Paragraph) -> str:
        out_ = []
        for r in p.runs:
            t = html.escape(r.text or "").replace("\t", "&emsp;").replace("\n", "<br/>")
            if t:
                if r.bold:
                    t = f"<b>{t}</b>"
                if r.italic:
                    t = f"<i>{t}</i>"
                if r.underline:
                    t = f"<u>{t}</u>"
            out_.append(t + pictures(r._element))
        return "".join(out_)

    def para(p: Paragraph) -> str:
        style = (p.style.name if p.style is not None else "") or ""
        body = runs(p)
        if not body.strip():
            return "<p>&nbsp;</p>" if not p.text else ""
        align = {1: "center", 2: "right", 3: "justify"}.get(int(p.alignment) if p.alignment is not None else 0, "")
        css = f' style="text-align:{align}"' if align else ""
        m = re.match(r"Heading (\d)", style)
        if style == "Title":
            return f"<h1{css}>{body}</h1>"
        if m:
            n = max(1, min(6, int(m.group(1))))
            return f"<h{n}{css}>{body}</h{n}>"
        is_list = style.startswith("List") or p._element.find(f"{_W}pPr/{_W}numPr") is not None
        if is_list:
            return f"<li{css}>{body}</li>"
        if style in ("Quote", "Intense Quote"):
            return f"<blockquote{css}>{body}</blockquote>"
        return f"<p{css}>{body}</p>"

    def table(t: Table) -> str:
        rows = []
        for row in t.rows:
            cells = []
            for c in row.cells:
                inner = "".join(para(p) for p in c.paragraphs)
                cells.append(f"<td>{inner or '&nbsp;'}</td>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        return "<table>" + "".join(rows) + "</table>"

    body: list[str] = []
    in_list = False
    for el in d.element.body.iterchildren():
        tag = el.tag
        if tag == f"{_W}p":
            h = para(Paragraph(el, d))
            if h.startswith("<li"):
                if not in_list:
                    body.append("<ul>")
                    in_list = True
            elif in_list:
                body.append("</ul>")
                in_list = False
            body.append(h)
        elif tag == f"{_W}tbl":
            if in_list:
                body.append("</ul>")
                in_list = False
            body.append(table(Table(el, d)))
    if in_list:
        body.append("</ul>")
    title = html.escape((d.core_properties.title or os.path.splitext(os.path.basename(path))[0]).strip())
    page = ("<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>" + title + "</title><style>"
            "table{border-collapse:collapse;margin:0.5em 0} td{border:1px solid #999;padding:2px 6px;"
            "vertical-align:top} blockquote{margin-left:1.5em;font-style:italic} img{max-width:100%}"
            "</style></head><body>" + "".join(body) + "</body></html>")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    return out


# ------------------------------------------------------------------ .doc / .odt / .rtf – Office or LibreOffice
def office_to_pdf(path: str, out: str) -> str:
    from . import pdf_convert as pcv
    if not pcv.office_app():
        ext = os.path.splitext(path)[1].lower()
        raise NeedsProgram(f"{ext} files are opened through Microsoft Office or the free LibreOffice – neither is "
                           "installed. (Word .docx files open without them.)", "LibreOffice",
                           "https://www.libreoffice.org/download/download/", "TheDocumentFoundation.LibreOffice")
    tmp = tempfile.mkdtemp(prefix="udp_office_")
    try:
        made = pcv.office_to_pdf(path, os.path.join(tmp, "book.pdf"))
        shutil.move(made, out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


# ------------------------------------------------------------------ DjVu – DjVuLibre
def djvulibre(tool: str = "ddjvu") -> str:
    """A DjVuLibre program: UDP_DJVULIBRE, the usual install folders, or PATH ("" when not installed)."""
    exe = tool + (".exe" if sys.platform == "win32" else "")
    places = [os.environ.get("UDP_DJVULIBRE", "")]
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", ""),
                     os.environ.get("LOCALAPPDATA", "")):
            if base:
                places += [os.path.join(base, "DjVuLibre"), os.path.join(base, "Programs", "DjVuLibre")]
    for p in places:
        if p and os.path.isfile(os.path.join(p, exe)):
            return os.path.join(p, exe)
    return shutil.which(tool) or ""


def _need_djvulibre():
    raise NeedsProgram("DjVu books are opened with the free DjVuLibre (GPL, from its authors) – it isn't installed "
                       "on this PC yet.", "DjVuLibre", DJVULIBRE_URL, DJVULIBRE_WINGET)


def _run(args: list[str], timeout: float = 600) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NO_WINDOW,
                          stdin=subprocess.DEVNULL)


def djvu_pages(path: str) -> int:
    tool = djvulibre("djvused")
    if not tool:
        return 0
    try:
        r = _run([tool, "-e", "n", path], timeout=60)
        return int((r.stdout or b"0").decode("ascii", "replace").strip() or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def _djvu_part(ddjvu: str, path: str, a: int, b: int, folder: str):
    """Pages a..b as a PyMuPDF document (DjVuLibre's PDF, or its TIFF when that build has no PDF output)."""
    import pymupdf
    pdf = os.path.join(folder, f"p{a}.pdf")
    r = _run([ddjvu, "-format=pdf", "-quality=85", f"-page={a}-{b}", path, pdf])
    if r.returncode == 0 and os.path.isfile(pdf) and os.path.getsize(pdf) > 0:
        return pymupdf.open(pdf)
    tif = os.path.join(folder, f"p{a}.tif")
    r2 = _run([ddjvu, "-format=tiff", "-quality=85", f"-page={a}-{b}", path, tif])
    if r2.returncode == 0 and os.path.isfile(tif):
        img = pymupdf.open(tif)
        return pymupdf.open("pdf", img.convert_to_pdf())
    msg = (r2.stderr or r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
    raise ConvertError("DjVuLibre couldn't draw these pages" + (f": {msg[-1][:160]}" if msg else ""))


_PAGE = re.compile(r"\(page\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)")
_WORD = re.compile(r'\(word\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+"((?:[^"\\]|\\.)*)"')


def _unescape(s: str) -> str:
    """djvutxt writes text as UTF-8, older versions as octal escapes of the UTF-8 bytes (\\303\\251)."""
    if "\\" not in s:
        return s
    try:
        raw = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)
        raw = raw.replace('\\"', '"').replace("\\\\", "\\")
        return raw.encode("latin-1").decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return s.replace('\\"', '"')


def djvu_text(path: str) -> list[tuple[int, int, list]]:
    """The book's own text layer: per page (width, height, [(x0, y0, x1, y1, word)]) in DjVu units (y upwards).
    [] when the book has none (a scan without OCR) or djvutxt isn't there."""
    tool = djvulibre("djvutxt")
    if not tool:
        return []
    try:
        r = _run([tool, "-detail=word", path], timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return []
    text = (r.stdout or b"").decode("utf-8", "replace")
    pages = []
    starts = [m for m in _PAGE.finditer(text)]
    for i, m in enumerate(starts):
        chunk = text[m.end(): starts[i + 1].start() if i + 1 < len(starts) else len(text)]
        w, h = int(m.group(3)), int(m.group(4))
        words = [(int(a), int(b), int(c), int(d), _unescape(t)) for a, b, c, d, t in _WORD.findall(chunk)]
        pages.append((w, h, words))
    return pages


def _lay_text(page, w: int, h: int, words: list) -> int:
    """The words, invisible, where they stand on the page picture (search, select, read aloud)."""
    import pymupdf
    if not words or w <= 0 or h <= 0:
        return 0
    sx, sy = page.rect.width / w, page.rect.height / h
    font = pymupdf.Font("helv")             # (invisible: the words keep their letters – Bengali, Hindi … too)
    tw = pymupdf.TextWriter(page.rect)
    n = 0
    for x0, y0, x1, y1, word in words:
        if not word.strip():
            continue
        size = max(2.0, (y1 - y0) * sy * 0.85)
        try:
            tw.append(pymupdf.Point(x0 * sx, (h - y0) * sy - (y1 - y0) * sy * 0.15), word, font=font, fontsize=size)
            n += 1
        except Exception:  # noqa: BLE001
            continue
    if n:
        tw.write_text(page, render_mode=3)
    return n


def djvu_to_pdf(path: str, out: str, progress=None, stop=None) -> str:
    import pymupdf
    ddjvu = djvulibre("ddjvu")
    if not ddjvu:
        _need_djvulibre()
    total = djvu_pages(path) or 0
    folder = tempfile.mkdtemp(prefix="udp_djvu_")
    doc = pymupdf.open()
    try:
        if total <= 0:                                    # (no djvused: the whole book in one go)
            part = _djvu_part(ddjvu, path, 1, 999999, folder)
            doc.insert_pdf(part)
            total = doc.page_count
        else:
            for a in range(1, total + 1, DJVU_CHUNK):
                if stop is not None and stop.is_set():
                    raise InterruptedError("Stopped")
                b = min(total, a + DJVU_CHUNK - 1)
                part = _djvu_part(ddjvu, path, a, b, folder)
                doc.insert_pdf(part)
                part.close()
                if progress:
                    progress(b, total)
        if doc.page_count == 0:
            raise ConvertError("the DjVu file has no pages DjVuLibre could draw")
        layers = djvu_text(path)
        for i, (w, h, words) in enumerate(layers[:doc.page_count]):
            _lay_text(doc[i], w, h, words)
        doc.set_metadata({"title": os.path.splitext(os.path.basename(path))[0],
                          "producer": "Rangvo (DjVuLibre)"})
        doc.save(out, garbage=3, deflate=True)
    finally:
        doc.close()
        shutil.rmtree(folder, ignore_errors=True)
    return out


def install_command(package: str = DJVULIBRE_WINGET) -> list[str]:
    """The Windows package manager's command for a free program – run in a window of its own when you press the
    button, where Windows shows the package and its licence for you to accept (the app accepts nothing for you)."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{1,80}", package or ""):
        raise ValueError("package id")
    return ["winget", "install", "--id", package, "--exact"]


def start_install(package: str = DJVULIBRE_WINGET) -> bool:
    """Open the install in a new console window (Windows only). False when winget isn't there."""
    if sys.platform != "win32" or not shutil.which("winget"):
        return False
    try:
        subprocess.Popen(install_command(package), creationflags=0x00000010)   # (CREATE_NEW_CONSOLE)
        return True
    except (OSError, ValueError):
        return False
