"""PDF conversions.

PDF -> Word (pdf2docx: paragraphs, tables, pictures), Excel (tables found on the pages), PowerPoint
(one slide per page: exact pictures, or editable text boxes over the page background).
Images / web pages / HTML / Word, Excel, PowerPoint -> PDF.
Web pages are printed by Microsoft Edge or Google Chrome (installed on the PC) in headless mode;
Office files by Microsoft Office or the free LibreOffice.
"""
from __future__ import annotations

import io
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile

import pymupdf as fitz

from .pdf_edit import TEXT_ONLY
from .pdf_tools import PdfError, open_pdf, parse_ranges, save

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


# ============================================================ PDF -> Office
def pdf_to_docx(path: str, out: str, pages: str = "", password: str = "", languages: list[str] | None = None,
                progress=None, read_scans: bool = True, layout: str = "auto") -> str:
    """Editable Word document (text flows in paragraphs, tables stay tables, pictures kept).
    Phase 96 (the owner: a scan "exported to Word … only one single non editable image"): scanned pages – also
    searchable ones, whose text is invisible behind the picture – are read into real paragraphs, lists and
    headings (ocr.ocr_to_docx) instead of becoming one picture each.
    Phase 101 (the owner: "Run OCR automatically on scanned pages"): page by page – a PDF that mixes typed and
    scanned pages has its typed runs converted and its scanned runs read, joined in order (docx_join);
    `read_scans=False` converts every page as it is. `progress(fraction, "page 3 of 17")`.
    Phase 133 (the owner: pages with a background picture and a table or columns "are getting overlapped"): `layout` –
    "exact" (every page looks like the PDF, its text in text boxes), "flow" (text that moves on as you type) or "auto":
    exact for the pages the flowing way can't do, page by page (docx_layout.way); the others exactly as before."""
    from . import docx_layout
    from .ocr import tell
    from .scan_edit import is_scanned_page
    if layout not in docx_layout.MODES:
        raise ValueError(f"layout {layout!r}")
    from .ocr import _as_pdf, _cleanup
    path, made = _as_pdf(path)                                   # (a photo or a scan saved as a picture)
    if made:
        try:
            return pdf_to_docx(path, out, pages, password, languages, progress, read_scans, layout)
        finally:
            _cleanup(made)
    doc = open_pdf(path, password, need="copy")
    sel = parse_ranges(pages, doc.page_count)
    scanned = {i for i in sel if is_scanned_page(doc, i)} if read_scans else set()
    has_text = any(doc[i].get_text().strip() for i in sel[:20])
    ways = {}
    for i in sel:
        try:
            ways[i] = docx_layout.way(doc, i, i in scanned, layout)
        except Exception:  # noqa: BLE001 – a page that can't be judged goes the way it always went
            logging.getLogger(__name__).exception("page %d: which way to Word", i + 1)
            ways[i] = ""
    doc.close()

    def langs():
        from . import config
        return languages or list(getattr(config.load(), "ocr_languages", None) or ["eng"])

    if any(ways.values()):
        return _by_layout(path, out, sel, scanned, ways, password, langs(), progress)
    if sel and len(scanned) * 2 > len(sel):                     # (mostly scans: the whole PDF read, as before)
        from . import ocr
        return ocr.ocr_to_docx(path, out, langs(), pages=pages, password=password, progress=progress)
    if scanned:                                                  # typed and scanned pages: in runs, joined
        from . import docx_join, ocr
        runs: list[tuple[bool, list[int]]] = []
        for i in sel:
            if runs and runs[-1][0] == (i in scanned):
                runs[-1][1].append(i)
            else:
                runs.append((i in scanned, [i]))
        tmpdir = tempfile.mkdtemp(prefix="udp-word-")
        try:
            parts, done = [], 0
            for k, (is_scan, nums) in enumerate(runs):
                part = os.path.join(tmpdir, f"part{k:03d}.docx")

                def step(frac, label="", _done=done, _n=len(nums)):
                    page = _done + min(_n, max(1, int(frac * _n + 0.999)))
                    tell(progress, (_done + frac * _n) / len(sel), f"page {page} of {len(sel)}")
                if is_scan:
                    ocr.ocr_to_docx(path, part, langs(), pages=",".join(str(i + 1) for i in nums),
                                    password=password, progress=step)
                else:
                    _pdf2docx(path, part, nums, password, step)
                parts.append(part)
                done += len(nums)
            docx_join.join(parts, out)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        return out
    _pdf2docx(path, out, sel, password, lambda f, label="": tell(progress, f, label))
    if not has_text:
        raise PdfError("The pages are scanned pictures without text, so Word would only get pictures. "
                       "Use OCR → “Editable Word” instead.")
    return out


def _by_layout(path: str, out: str, sel: list[int], scanned: set, ways: dict, password: str, langs: list[str],
               progress=None) -> str:
    """Phase 133: the pages of `ways` through docx_layout, the others as before, joined in order. A page that turns out not
    to suit the new way (nothing readable on it, no order to flow in) goes the old way too."""
    from . import docx_join, docx_layout, ocr
    n = len(sel)

    def step(done, many=1):
        def tell(frac, label=""):
            page = done + min(many, max(1, int(frac * many + 0.999)))
            ocr.tell(progress, (done + min(1.0, frac) * many) / n, f"page {page} of {n}")
        return tell

    def written(writer, i, tell) -> bool:
        try:
            if i in scanned:
                sheet = docx_layout.scan_sheet(doc, i, langs, lambda f, _label="": tell(0.95 * f))
            else:
                sheet = docx_layout.typed_sheet(doc, i)
            if sheet is None:
                return False
            if ways[i] == "flow":
                return writer.flow(sheet)
            writer.exact(sheet)
            return True
        except InterruptedError:
            raise
        except Exception:  # noqa: BLE001 – the page still comes out, as it did before
            logging.getLogger(__name__).exception("page %d: laid out for Word", i + 1)
            return False

    tmpdir = tempfile.mkdtemp(prefix="udp-word-")
    doc = open_pdf(path, password, need="copy")
    try:
        runs: list = []                                          # [writer, or "scan" / "typed" with its pages]
        for k, i in enumerate(sel):
            kind = "scan" if i in scanned else "typed"
            if ways[i]:
                new = not (runs and isinstance(runs[-1][0], docx_layout.Writer))
                writer = docx_layout.Writer() if new else runs[-1][0]
                if written(writer, i, step(k)):
                    if new:
                        runs.append([writer, []])
                    step(k)(1.0)
                    continue
            if runs and runs[-1][0] == kind:
                runs[-1][1].append((k, i))
            else:
                runs.append([kind, [(k, i)]])
        parts = []
        for m, (what, nums) in enumerate(runs):
            part = os.path.join(tmpdir, f"part{m:03d}.docx")
            if isinstance(what, docx_layout.Writer):
                what.save(part)
            elif what == "scan":
                ocr.ocr_to_docx(path, part, langs, pages=",".join(str(i + 1) for _k, i in nums), password=password)
            else:
                _pdf2docx(path, part, [i for _k, i in nums], password)
            parts.append(part)
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        docx_join.join(parts, out, sections=True)
        ocr.tell(progress, 1.0, f"page {n} of {n}")
    finally:
        doc.close()
        shutil.rmtree(tmpdir, ignore_errors=True)
    return out


def scan_to_docx(path: str, out: str, languages: list[str] | None = None, pages: str = "", password: str = "",
                 engine: str = "auto", progress=None) -> str:
    """OCR's "Editable Word". Phase 133: a scan with a border, an emblem or stamps keeps them (docx_layout) – unless a reader
    was chosen by hand; every other file goes to ocr.ocr_to_docx, as before."""
    from . import docx_layout, ocr
    from .scan_edit import is_scanned_page
    if engine == "auto":
        pdf, made = ocr._as_pdf(path)
        try:
            doc = open_pdf(pdf, password, need="copy")
            try:
                sel = parse_ranges(pages, doc.page_count)
                fancy = any(is_scanned_page(doc, i) and docx_layout.decorated(doc, i) for i in sel)
            finally:
                doc.close()
            if fancy:
                return pdf_to_docx(pdf, out, pages, password, languages, progress)
        finally:
            ocr._cleanup(made)
    return ocr.ocr_to_docx(path, out, languages, pages=pages, password=password, engine=engine, progress=progress)


def _pdf2docx(path: str, out: str, sel: list[int], password: str, progress=None) -> str:
    """pdf2docx on these pages – shadows taken out first (Phase 94); pdf2docx's own page log turned into
    progress ("page 3 of 17"): it parses every page, then writes every page."""
    import logging
    import re

    from pdf2docx import Converter

    from . import docx_flow
    docx_flow.install()                                          # (Phase 96: no Enter after every line)
    doc = open_pdf(path, password, need="copy")
    src, tmp = path, None
    try:
        # Phase 94 (the owner: a court order saved from a web page came out of Word with black blocks behind the
        # text): the page's shadows are see-through boxes; Word's converter paints them solid black. They are
        # taken out of a copy first – nothing else on the page changes.
        from .pdf_stream import hide_see_through
        if hide_see_through(doc, sel):
            fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix="udp-word-")
            os.close(fd)
            doc.save(tmp, garbage=1, encryption=fitz.PDF_ENCRYPT_NONE)
            src = tmp
    finally:
        doc.close()

    class _Pages(logging.Handler):
        step = 0                                             # 0: parsing, 1: writing

        def emit(self, rec):
            try:
                msg = rec.getMessage()
            except Exception:  # noqa: BLE001
                return
            if "[4/4]" in msg:
                self.step = 1
            m = re.match(r"\((\d+)/(\d+)\)", msg)
            if m and progress:
                i, n = int(m.group(1)), max(1, int(m.group(2)))
                progress((self.step + i / n) / 2, f"page {i} of {n}")

    root = logging.getLogger()
    hook, level = _Pages(), root.level
    if progress:
        root.addHandler(hook)
        root.setLevel(min(level, logging.INFO) if level else logging.INFO)
    cv = Converter(src, password=(password or None) if src == path else None)
    try:
        cv.convert(out, pages=sel)
    finally:
        cv.close()
        if progress:
            root.removeHandler(hook)
            root.setLevel(level)
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return out


def _number(s: str):
    t = (s or "").strip()
    if not t:
        return None
    clean = re.sub(r"[₹$€£,\s]", "", t)
    if re.fullmatch(r"-?\d+", clean) and not (clean.startswith("0") and len(clean) > 1):
        if len(clean.lstrip("-")) > 15:          # account / card numbers: Excel would round them
            return t
        return int(clean)
    if re.fullmatch(r"-?\d*\.\d+", clean):
        return float(clean)
    if re.fullmatch(r"-?\d+(\.\d+)?%", clean):
        return float(clean[:-1]) / 100
    return t


def pdf_to_xlsx(path: str, out: str, pages: str = "", password: str = "") -> tuple[str, int]:
    """Every table on the chosen pages becomes a worksheet (numbers become real numbers).
    Pages without a detectable table go to a 'Text' sheet, one line per row, columns split at wide gaps.
    Returns (file, number of tables)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    doc = open_pdf(path, password, need="copy")
    wb = Workbook()
    wb.remove(wb.active)
    tables = 0
    text_rows = []
    for i in parse_ranges(pages, doc.page_count):
        page = doc[i]
        found = page.find_tables()
        if found.tables:
            for t_no, tab in enumerate(found.tables, 1):
                rows = tab.extract()
                if not rows:
                    continue
                tables += 1
                ws = wb.create_sheet(f"Page {i + 1}" + (f" ({t_no})" if len(found.tables) > 1 else ""))
                for r, row in enumerate(rows, 1):
                    for c, val in enumerate(row, 1):
                        cell = _put(ws, r, c, _number((val or "").replace("\n", " ")))
                        if r == 1:
                            cell.font = Font(bold=True)
                _autosize(ws, get_column_letter)
        else:
            for line in page.get_text("text").splitlines():
                if line.strip():
                    text_rows.append([i + 1] + [_number(x) for x in re.split(r"\s{2,}|\t", line.strip())])
    if text_rows or not tables:
        ws = wb.create_sheet("Text")
        ws.append(["Page", "Text"])
        ws["A1"].font = ws["B1"].font = Font(bold=True)
        for r, row in enumerate(text_rows, 2):
            for c, val in enumerate(row, 1):
                _put(ws, r, c, val)
        _autosize(ws, get_column_letter)
    doc.close()
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    wb.save(out)
    return out, tables


def _put(ws, r, c, val):
    """Write a cell; text that starts like a formula stays text (a PDF can't run code in Excel)."""
    cell = ws.cell(r, c)
    cell.value = val
    if isinstance(val, str) and val[:1] in ("=", "+", "-", "@") and not re.fullmatch(r"[-+]?\d+(\.\d+)?", val):
        cell.data_type = "s"
    return cell


def _autosize(ws, letter):
    widths: dict[int, int] = {}
    for row in ws.iter_rows():
        for c in row:
            if c.value is not None:
                widths[c.column] = max(widths.get(c.column, 0), min(60, len(str(c.value))))
    for col, w in widths.items():
        ws.column_dimensions[letter(col)].width = max(8, w + 2)


def pdf_to_pptx(path: str, out: str, editable: bool = True, pages: str = "", password: str = "",
                dpi: int = 150) -> str:
    """One slide per page. editable=True: the page's pictures and drawings as the slide background and
    its text as real, editable text boxes. editable=False: an exact picture of each page."""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Emu, Pt
    doc = open_pdf(path, password, need="copy")
    sel = parse_ranges(pages, doc.page_count)
    prs = Presentation()
    first = doc[sel[0]].rect
    prs.slide_width, prs.slide_height = Emu(int(first.width * 12700)), Emu(int(first.height * 12700))
    blank = prs.slide_layouts[6]
    for i in sel:
        page = doc[i]
        sx = prs.slide_width / (page.rect.width * 12700)
        sy = prs.slide_height / (page.rect.height * 12700)
        slide = prs.slides.add_slide(blank)
        if editable:
            spans = []
            for b in page.get_text("dict", flags=TEXT_ONLY)["blocks"]:
                for line in b.get("lines", []):
                    if abs(line["dir"][1]) > 0.01 and not page.rotation:   # sideways text stays in the picture
                        continue
                    for sp in line["spans"]:
                        if sp["text"].strip():
                            spans.append(sp)
            tmp = fitz.open()
            tmp.insert_pdf(doc, from_page=i, to_page=i)
            tp = tmp[0]
            for sp in spans:
                tp.add_redact_annot(fitz.Rect(sp["bbox"]))
            tp.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
            bg = tp.get_pixmap(dpi=dpi).tobytes("png")
            tmp.close()
        else:
            spans = []
            bg = page.get_pixmap(dpi=dpi).tobytes("png")
        slide.shapes.add_picture(io.BytesIO(bg), 0, 0, prs.slide_width, prs.slide_height)
        for sp in spans:
            x0, y0, x1, y1 = fitz.Rect(sp["bbox"]) * page.rotation_matrix
            box = slide.shapes.add_textbox(Emu(int(x0 * 12700 * sx)), Emu(int(y0 * 12700 * sy)),
                                           Emu(int(max(4, x1 - x0) * 12700 * sx * 1.08)),
                                           Emu(int(max(4, y1 - y0) * 12700 * sy)))
            tf = box.text_frame
            tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
            tf.word_wrap = False
            run = tf.paragraphs[0].add_run()
            run.text = sp["text"]
            f = run.font
            f.size = Pt(max(1.0, sp["size"] * min(sx, sy)))
            f.bold = bool(sp["flags"] & 16)
            f.italic = bool(sp["flags"] & 2)
            name = re.sub(r"^[A-Z]{6}\+", "", sp["font"]).split("-")[0].split(",")[0]
            if name:
                f.name = name
            c = sp["color"]
            f.color.rgb = RGBColor((c >> 16) & 255, (c >> 8) & 255, c & 255)
    doc.close()
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    prs.save(out)
    return out


def pdf_to_images(path: str, out_dir: str, fmt: str = "png", dpi: int = 150, pages: str = "",
                  password: str = "") -> list[str]:
    """Every page as a picture (PNG or JPG)."""
    doc = open_pdf(path, password, need="copy")
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    outs = []
    for i in parse_ranges(pages, doc.page_count):
        pix = doc[i].get_pixmap(dpi=dpi, alpha=False)
        target = os.path.join(out_dir, f"{base} - page {i + 1}.{'jpg' if fmt == 'jpg' else 'png'}")
        if fmt == "jpg":
            pix.save(target, jpg_quality=90)
        else:
            pix.save(target)
        outs.append(target)
    doc.close()
    return outs


def pdf_to_text(path: str, out: str, pages: str = "", password: str = "") -> str:
    doc = open_pdf(path, password, need="copy")
    parts = [f"--- Page {i + 1} ---\n" + doc[i].get_text("text", sort=True) for i in parse_ranges(pages, doc.page_count)]
    doc.close()
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))
    return out


# ============================================================ -> PDF
PAGE_SIZES = {"fit": None, "a4": fitz.paper_size("a4"), "letter": fitz.paper_size("letter"),
              "legal": fitz.paper_size("legal"), "a3": fitz.paper_size("a3")}


def images_to_pdf(paths: list[str], out: str | None = None, page_size: str = "fit", margin: float = 0,
                  quality: int = 90) -> str:
    """Photos / scans -> one PDF, one image per page (turned upright using the camera's EXIF)."""
    from PIL import Image
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception:  # noqa: BLE001
        pass
    if not paths:
        raise PdfError("No images chosen")
    out = out or os.path.join(tempfile.mkdtemp(prefix="udp_img2pdf_"), "images.pdf")
    doc = fitz.open()
    for p in paths:
        with Image.open(p) as src:
            n = getattr(src, "n_frames", 1) if p.lower().endswith((".tif", ".tiff")) else 1
            for k in range(n):                          # every page of a multi-page TIFF scan, one at a time
                src.seek(k)
                _add_image_page(doc, src, page_size, margin, quality)
    save(doc, out)
    doc.close()
    return out


def _add_image_page(doc: fitz.Document, frame, page_size: str, margin: float, quality: int) -> None:
    from PIL import Image, ImageOps
    dpi_info = frame.info.get("dpi")
    im = ImageOps.exif_transpose(frame)
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", im.size, "white")
        bg.paste(rgba, mask=rgba.split()[-1])
        im = bg
    elif im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    w, h = im.size
    dpi = (dpi_info or (96, 96))[0] or 96
    if PAGE_SIZES.get(page_size):
        pw, ph = PAGE_SIZES[page_size]
        if w > h:
            pw, ph = ph, pw
    else:
        pw, ph = w * 72 / dpi + 2 * margin, h * 72 / dpi + 2 * margin
    page = doc.new_page(width=pw, height=ph)
    page.insert_image(fitz.Rect(margin, margin, pw - margin, ph - margin), stream=buf.getvalue(),
                      keep_proportion=True)


def browser_exe() -> str | None:
    """Microsoft Edge (every Windows 10/11 PC has it) or Google Chrome / Chromium."""
    env = os.environ.get("UDP_BROWSER")                     # (tests – checked first, Phase 99)
    if env and os.path.exists(env):
        return env
    cands = []
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            cands += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                      os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    for c in cands:
        if c and os.path.exists(c):
            return c
    for n in ("msedge", "google-chrome", "chrome", "chromium", "chromium-browser"):
        p = shutil.which(n)
        if p:
            return p
    return None


def web_to_pdf(url_or_file: str, out: str, timeout: int = 90) -> str:
    """A web page (https://…) or an HTML file -> PDF, printed by Edge/Chrome exactly as it looks when
    printed from the browser (JavaScript runs, links stay clickable)."""
    exe = browser_exe()
    target = url_or_file
    if os.path.exists(url_or_file):
        from pathlib import Path
        target = Path(url_or_file).resolve().as_uri()
    if not exe:
        if target.startswith("file:"):
            return _html_story_to_pdf(open(url_or_file, encoding="utf-8", errors="replace").read(), out,
                                      os.path.dirname(url_or_file))
        raise PdfError("Web pages are printed with Microsoft Edge or Google Chrome – neither was found.")
    profile = tempfile.mkdtemp(prefix="udp_browser_")        # separate profile: works while the browser is open
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    cmd = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
           f"--user-data-dir={profile}", "--no-pdf-header-footer", "--print-to-pdf-no-header",
           f"--print-to-pdf={os.path.abspath(out)}", "--virtual-time-budget=8000", "--run-all-compositor-stages-before-draw"]
    if hasattr(os, "geteuid") and os.geteuid() == 0:        # Linux root (tests); never on Windows
        cmd.append("--no-sandbox")
    cmd.append(target)
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                       timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        if not (os.path.exists(out) and os.path.getsize(out) > 500):
            raise PdfError("The page took too long to load") from None
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    if not os.path.exists(out) or os.path.getsize(out) < 500:
        raise PdfError("The browser couldn't print this page (it may need a login or block printing)")
    return out


def _html_story_to_pdf(html: str, out: str, base_dir: str = "") -> str:
    story = fitz.Story(html=html, archive=fitz.Archive(base_dir) if base_dir else None)
    writer = fitz.DocumentWriter(out)
    mediabox = fitz.paper_rect("a4")
    where = mediabox + (36, 36, -36, -36)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    return out


def html_file_to_pdf(path: str, out: str | None = None) -> str:
    out = out or os.path.join(tempfile.mkdtemp(prefix="udp_html_"), os.path.splitext(os.path.basename(path))[0] + ".pdf")
    return web_to_pdf(path, out)


def office_app() -> str:
    """Which program converts Word/Excel/PowerPoint files here: 'Microsoft Office', 'LibreOffice' or ''."""
    if sys.platform == "win32" and office_has("word") | office_has("excel") | office_has("powerpoint"):
        return "Microsoft Office"
    return "LibreOffice" if soffice_exe() else ""


def office_has(kind: str) -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    prog = {"word": "Word.Application", "excel": "Excel.Application", "powerpoint": "PowerPoint.Application"}[kind]
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + "\\CLSID"))
        return True
    except OSError:
        return False


def soffice_exe() -> str | None:
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        p = os.path.join(base, "LibreOffice", "program", "soffice.exe")
        if os.path.exists(p):
            return p
    return shutil.which("soffice") or shutil.which("libreoffice")


# Office runs with macros disabled (AutomationSecurity 3). Word and Excel get a dummy password, so a
# password-protected file fails at once instead of waiting on a hidden dialog.
_PS = {
    "word": "$a=New-Object -ComObject Word.Application;$a.Visible=$false;$a.DisplayAlerts=0;"
            "$a.AutomationSecurity=3;"
            "try{$d=$a.Documents.Open($env:UDP_IN,$false,$true,$false,'udp-none','udp-none');"
            "$d.ExportAsFixedFormat($env:UDP_OUT,17);$d.Close(0)}finally{$a.Quit()}",
    "excel": "$a=New-Object -ComObject Excel.Application;$a.Visible=$false;$a.DisplayAlerts=$false;"
             "$a.AutomationSecurity=3;"
             "try{$w=$a.Workbooks.Open($env:UDP_IN,0,$true,5,'udp-none');$w.ExportAsFixedFormat(0,$env:UDP_OUT);"
             "$w.Close($false)}finally{$a.Quit()}",
    "powerpoint": "$a=New-Object -ComObject PowerPoint.Application;$a.AutomationSecurity=3;"
                  "try{$p=$a.Presentations.Open($env:UDP_IN,$true,$false,$false);"
                  "$p.SaveAs($env:UDP_OUT,32);$p.Close()}finally{$a.Quit()}",
}
_KIND = {".doc": "word", ".docx": "word", ".odt": "word", ".rtf": "word", ".xls": "excel", ".xlsx": "excel",
         ".ods": "excel", ".csv": "excel", ".ppt": "powerpoint", ".pptx": "powerpoint", ".odp": "powerpoint"}


def office_to_pdf(path: str, out: str | None = None, timeout: int = 180) -> str:
    """Word / Excel / PowerPoint (and OpenDocument) -> PDF with Microsoft Office, else LibreOffice."""
    ext = os.path.splitext(path)[1].lower()
    out = out or os.path.join(tempfile.mkdtemp(prefix="udp_office_"), os.path.splitext(os.path.basename(path))[0] + ".pdf")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    errors = []
    from . import wincom
    if ext in _KIND and office_has(_KIND[ext]) and wincom.available():
        try:                                       # Phase 96: Office's COM directly – no PowerShell started
            wincom.office_to_pdf(_KIND[ext], os.path.abspath(path), os.path.abspath(out), timeout)
            if os.path.exists(out) and os.path.getsize(out) > 0:
                return out
            errors.append("Microsoft Office didn't make the PDF")
        except Exception as e:  # noqa: BLE001
            errors.append(f"Microsoft Office: {str(e)[:200]}")
    elif ext in _KIND and office_has(_KIND[ext]):
        env = dict(os.environ, UDP_IN=os.path.abspath(path), UDP_OUT=os.path.abspath(out))
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS[_KIND[ext]]],
                               capture_output=True, text=True, errors="replace", timeout=timeout, env=env,
                               creationflags=NO_WINDOW)
            if os.path.exists(out) and os.path.getsize(out) > 0:
                return out
            errors.append("Microsoft Office: " + (r.stderr or r.stdout).strip()[-200:])
        except Exception as e:  # noqa: BLE001
            errors.append(f"Microsoft Office: {e}")
    so = soffice_exe()
    if so:
        tmp = tempfile.mkdtemp(prefix="udp_lo_")
        profile = tempfile.mkdtemp(prefix="udp_lo_profile_")
        from pathlib import Path
        try:
            subprocess.run([so, f"-env:UserInstallation={Path(profile).as_uri()}", "--headless", "--norestore",
                            "--convert-to", "pdf", "--outdir", tmp, os.path.abspath(path)],
                           capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
            made = os.path.join(tmp, os.path.splitext(os.path.basename(path))[0] + ".pdf")
            if os.path.exists(made):
                shutil.move(made, out)
                return out
            errors.append("LibreOffice couldn't convert the file")
        except subprocess.TimeoutExpired:
            errors.append("LibreOffice took too long")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(profile, ignore_errors=True)
    if not errors:
        raise PdfError("Word, Excel and PowerPoint files need Microsoft Office or the free LibreOffice "
                       "(libreoffice.org) to become PDFs.")
    raise PdfError("; ".join(errors))


def any_to_pdf(paths: list[str], out: str, page_size: str = "fit") -> str:
    """Convert and join files of any supported kind (images are grouped onto pages)."""
    from .pdf_tools import merge
    imgs = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".avif", ".bmp", ".gif", ".tif", ".tiff"}
    items = []
    batch: list[str] = []
    tmpdir = tempfile.mkdtemp(prefix="udp_any2pdf_")

    def flush():
        if batch:
            items.append(images_to_pdf(list(batch), os.path.join(tmpdir, f"img{len(items)}.pdf"), page_size))
            batch.clear()
    for p in paths:
        if p.lower().startswith(("http://", "https://")):
            flush()
            items.append(web_to_pdf(p, os.path.join(tmpdir, f"web{len(items)}.pdf")))
        elif os.path.splitext(p)[1].lower() in imgs:
            batch.append(p)
        else:
            flush()
            items.append(p)
    flush()
    try:
        if len(items) == 1 and items[0].startswith(tmpdir):
            shutil.move(items[0], out)
            return out
        return merge(items, out, bookmarks=len(items) > 1)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
