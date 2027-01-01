"""PDF Tools – the parts that don't need a window (unit-tested).

pages (add / delete / rotate / reorder / extract), merge (any mix of formats), split, compress,
password protection (AES-256 + permissions), redaction (words, patterns, areas + hidden data),
compare two versions (report of added / deleted / changed text + pages that look different).
Built on PyMuPDF.
"""
from __future__ import annotations

import difflib
import os
import re
import unicodedata
from dataclasses import dataclass, field

import pymupdf as fitz


class PdfError(Exception):
    pass


PDF_OPENABLE = {".pdf", ".xps", ".oxps", ".epub", ".mobi", ".fb2", ".cbz", ".svg", ".txt",
                ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".pnm", ".pgm", ".pbm", ".ppm",
                ".jxr", ".jpx", ".jp2", ".psd", ".webp"}
OFFICE_EXTS = {".doc", ".docx", ".odt", ".rtf", ".xls", ".xlsx", ".ods", ".csv", ".ppt", ".pptx", ".odp"}
HTML_EXTS = {".html", ".htm", ".xhtml", ".mht", ".mhtml"}


def out_path(src: str, suffix: str, ext: str = ".pdf", folder: str = "") -> str:
    """'report.pdf' -> 'report_compressed.pdf' next to it (never overwrites)."""
    base = os.path.splitext(os.path.basename(src))[0]
    folder = folder or os.path.dirname(os.path.abspath(src))
    p = os.path.join(folder, f"{base}{suffix}{ext}")
    n = 2
    while os.path.exists(p):
        p = os.path.join(folder, f"{base}{suffix} ({n}){ext}")
        n += 1
    return p


RESTRICTED = ("The author of {name} doesn't allow {what}. Enter its permissions (owner) password to go on – "
              "the app never bypasses these restrictions.")
_NEEDS = {"modify": (fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ASSEMBLE, "changing it"),
          "copy": (fitz.PDF_PERM_COPY, "copying its contents"),
          "forms": (fitz.PDF_PERM_FORM, "filling in its form")}         # (Phase 65)


def open_pdf(path: str, password: str = "", need: str | None = None) -> fitz.Document:
    """Open any supported document as a PDF, from memory (so Windows never keeps the file locked).

    need='modify' / 'copy': refuse when the author restricted that and the owner password wasn't given.
    The document remembers its protection so saving keeps it (see save())."""
    name = os.path.basename(path)
    ext = os.path.splitext(path)[1].lower().lstrip(".") or "pdf"
    made = _kept_pdf(path) if ext != "pdf" else None
    if made is None and "." + ext in MADE_FIRST and os.path.isfile(path):      # (30 Dec 2026: MuPDF can't read these)
        try:
            made = _keep_pdf(path, _made_first(path))
        except Exception as e:  # noqa: BLE001
            raise PdfError(f"Can't open {name} – it is damaged or isn't really a {ext.upper()} file ({e})") from None
    if made is not None:
        doc = fitz.open("pdf", made)
        doc._udp_protection = None
        return doc
    try:
        with open(path, "rb") as f:
            data = f.read()
        doc = fitz.open(stream=data, filetype=ext if ext in _STREAM_TYPES else "pdf")
    except OSError as e:
        raise PdfError(f"Can't read {name}: {e.strerror or e}") from None
    except Exception as e:  # noqa: BLE001
        raise PdfError(f"Can't open {name} – it is damaged or isn't really a {ext.upper()} file ({e})") from None
    rc = 1
    needs_pass = bool(doc.needs_pass)                # read BEFORE authenticate (see _is_encrypted)
    orig_perms = _declared_permissions(doc)          # as the author set them (owner login shows "all")
    if needs_pass:
        rc = doc.authenticate(password or "")
        if not rc:
            doc.close()
            raise PdfError(f"{name} is password-protected – enter its password")
    elif password:
        rc = doc.authenticate(password) or 1          # an owner password for a file that opens freely
    prot = None
    if doc.is_pdf and _is_encrypted(doc):
        owner = bool(rc & 4)
        # open password: the one typed; if only the owner password was typed for a file that needs one,
        # that password keeps opening the copies (they must never end up without a password)
        prot = {"keep": True, "owner": owner, "needs_pass": needs_pass,
                "permissions": orig_perms if orig_perms is not None else doc.permissions,
                "user_pw": password if needs_pass else "", "owner_pw": password if owner else ""}
        if need and not owner:
            bits, what = _NEEDS[need]
            if (doc.permissions & bits) != bits:
                doc.close()
                raise PdfError(RESTRICTED.format(name=name, what=what))
    if not doc.is_pdf:
        pdf = fitz.open("pdf", _kept_pdf(path) or _keep_pdf(path, doc.convert_to_pdf()))
        doc.close()
        doc = pdf
    doc._udp_protection = prot
    return doc


# ---- Phase 140 (freezes.log: 1.4 and 1.9 s "in open_pdf"; measured: a 300-dpi PNG took 2 s, and twice, for the check of the
# password and for the editor): a file that isn't a PDF is made one once, and away from the window (`prepare`).
_kept: tuple | None = None                      # (the file as it was, its PDF) – the last one opened


def _stamp(path: str) -> tuple | None:
    try:
        st = os.stat(path)
        return os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns
    except OSError:
        return None


def _kept_pdf(path: str) -> bytes | None:
    kept = _kept
    return kept[1] if kept is not None and kept[0] == _stamp(path) else None


def _keep_pdf(path: str, data: bytes) -> bytes:
    global _kept
    _kept = (_stamp(path), data)
    return data


def needs_preparing(path: str) -> bool:
    """A file that isn't a PDF and would take a while to become one (a JPEG goes into a PDF as it is: at once)."""
    return os.path.splitext(path)[1].lower() not in (".pdf", ".jpg", ".jpeg", ".txt") and _kept_pdf(path) is None


def prepare(path: str) -> None:
    """Make the PDF of such a file ready for open_pdf() – to be called in a thread; the window goes on answering."""
    data = picture_pdf(path)
    if data is None:
        import tempfile

        from . import pdf_jobs
        with tempfile.TemporaryDirectory(prefix="udp_open_") as tmp:
            out = os.path.join(tmp, "a.pdf")
            pdf_jobs.run("as_pdf", path=path, out=out)
            with open(out, "rb") as f:
                data = f.read()
    _keep_pdf(path, data)


# pictures of phones and browsers that go through Pillow (a .webp opened on its own was refused, and .heic)
MADE_FIRST = {".webp", ".heic", ".heif", ".avif", ".jfif", ".jpe"}


def _made_first(path: str) -> bytes:
    doc = to_pdf(path)
    try:
        return doc.tobytes()
    finally:
        doc.close()


def as_pdf(path: str, out: str) -> str:
    """(The helper process: MuPDF would hold the window's thread while it converts.)"""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if "." + ext in MADE_FIRST | OFFICE_EXTS | HTML_EXTS:
        with open(out, "wb") as f:
            f.write(_made_first(path))
        return out
    with open(path, "rb") as f:
        doc = fitz.open(stream=f.read(), filetype=ext if ext in _STREAM_TYPES else "pdf")
    with open(out, "wb") as f:
        f.write(doc.convert_to_pdf())
    doc.close()
    return out


def picture_pdf(path: str) -> bytes | None:
    """A PNG, TIFF or BMP as a one-page PDF: the very pixels at MuPDF's own page size, several times quicker. None: not a
    plain picture (see-through, several pages, 16 bits, turned by a tag …) – MuPDF makes that one."""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext not in ("png", "tif", "tiff", "bmp"):
        return None
    try:
        from PIL import Image

        from .scan_edit import PLAIN_MAX, deflate, pad_bytes
        with open(path, "rb") as f:
            data = f.read()
        src = fitz.open(stream=data, filetype=ext)
        pages, box = src.page_count, fitz.Rect(src[0].rect) if src.page_count == 1 else None
        src.close()
        if pages != 1:
            return None
        import io
        with Image.open(io.BytesIO(data)) as im:
            if im.mode not in ("1", "L", "P", "RGB") or "transparency" in im.info or im.getexif().get(274, 1) != 1:
                return None
            icc = im.info.get("icc_profile")
            if im.mode == "P" and im.palette.mode != "RGB":
                return None
            pic = im.convert("RGB" if im.mode in ("P", "RGB") else "L")
        gray = pic.mode == "L"
        if icc and gray != (icc[16:20] == b"GRAY"):
            return None
        packed = pic.tobytes()                           # Phase 140b: left unpacked – each drawing unpacked it again, 0.2 s
        plain = len(packed) <= PLAIN_MAX                 # (save() packs it; a picture of a giant scan is packed here)
        packed = packed + pad_bytes() if plain else deflate(packed)
        doc = fitz.open()
        page = doc.new_page(width=box.width, height=box.height)
        xref = page.insert_image(page.rect, pixmap=fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 1, 1), False),
                                 keep_proportion=False)
        space = "/DeviceGray" if gray else "/DeviceRGB"
        if icc:                                          # (its own colour profile goes along)
            n = doc.get_new_xref()
            doc.update_object(n, f"<</N {1 if gray else 3}/Alternate {space}>>")
            doc.update_stream(n, icc)
            space = f"[/ICCBased {n} 0 R]"
        doc.update_object(xref, f"<</Type/XObject/Subtype/Image/Width {pic.width}/Height {pic.height}/ColorSpace {space}"
                                "/BitsPerComponent 8>>")
        doc.update_stream(xref, packed, compress=False)
        if not plain:
            doc.xref_set_key(xref, "Filter", "/FlateDecode")
        out = doc.tobytes()
        doc.close()
        return out
    except Exception:  # noqa: BLE001 – (an odd file: the ordinary way, which also says what is wrong)
        return None


def _declared_permissions(doc: fitz.Document) -> int | None:
    """The /P permissions written in the file's encryption dictionary."""
    try:
        kind, val = doc.xref_get_key(-1, "Encrypt")
        if kind == "xref":
            kind, val = doc.xref_get_key(int(val.split()[0]), "P")
            return int(val) if kind == "int" else None
        m = re.search(r"/P\s*(-?\d+)", val or "")
        return int(m.group(1)) if m else None
    except Exception:  # noqa: BLE001
        return None


_STREAM_TYPES = {"pdf", "xps", "oxps", "epub", "mobi", "fb2", "cbz", "svg", "txt", "png", "jpg", "jpeg", "bmp",
                 "gif", "tif", "tiff", "pnm", "pgm", "pbm", "ppm", "jxr", "jpx", "jp2", "psd", "webp"}


def inherit_protection(new: fitz.Document, *sources: fitz.Document) -> fitz.Document:
    """A document built from protected pages gets the same password and permissions."""
    for src in sources:
        prot = getattr(src, "_udp_protection", None)
        if prot:
            new._udp_protection = dict(prot, keep=False)
            return new
    new._udp_protection = None
    return new


MANY_OBJECTS = 1200               # above this MuPDF's own search for duplicates (garbage 3 / 4) takes too long
_REF = re.compile(r"(\d+) 0 R")


def merge_same_streams(doc: fitz.Document) -> int:
    """Phase 128: the same picture, font or other stream stored many times is kept once – what save(garbage=4) does, but
    by fingerprint. MuPDF compares every object with every other one: a 400-page, 66 MB PDF took 78 s to save (the
    window stood still meanwhile); this takes well under a second. Streams are the same only when their bytes and
    their whole description (sizes, colours, soft mask …) are. Returns how many copies were dropped – the
    objects themselves go when the file is saved with garbage=2."""
    import hashlib

    from pymupdf import mupdf
    pdf = fitz._as_pdf_document(doc)
    n = doc.xref_length()
    text = {x: doc.xref_object(x, compressed=True) for x in range(1, n)}
    raw = {}
    for x in range(1, n):
        if doc.xref_is_stream(x) and not re.search(r"/Type\s*/(?:XRef|ObjStm|Metadata)\b", text[x]):
            data = doc.xref_stream_raw(x)
            if data and len(data) >= 256:                         # (tiny ones aren't worth it)
                raw[x] = hashlib.blake2b(data, digest_size=16).digest()
        elif re.match(r"\[\s*/|<<.*/Type\s*/(?:Font|FontDescriptor|ExtGState)\b", text[x], re.S):
            raw[x] = b""                                          # (a colour space, a font: what streams point to)
    same: dict[int, int] = {}                                     # a copy -> the one that is kept

    def kept(x: int) -> int:
        while x in same:
            x = same[x]
        return x
    for _round in range(8):                                       # (then what points to them: mask → picture …)
        first: dict[tuple, int] = {}
        found = 0
        for x, digest in raw.items():
            if x in same:
                continue
            key = (digest, _REF.sub(lambda m: f"{kept(int(m[1]))} 0 R", text[x]))
            if key in first:
                same[x] = first[key]
                found += 1
            else:
                first[key] = x
        if not found:
            break
    if not same:
        return 0

    def point(obj) -> None:
        """Every reference to a copy inside this object now names the one that is kept."""
        if mupdf.pdf_is_dict(obj):
            for i in range(mupdf.pdf_dict_len(obj)):
                k, v = mupdf.pdf_dict_get_key(obj, i), mupdf.pdf_dict_get_val(obj, i)
                if mupdf.pdf_is_indirect(v):
                    if mupdf.pdf_to_num(v) in same:
                        mupdf.pdf_dict_put(obj, k, mupdf.pdf_new_indirect(pdf, kept(mupdf.pdf_to_num(v)), 0))
                else:
                    point(v)
        elif mupdf.pdf_is_array(obj):
            for i in range(mupdf.pdf_array_len(obj)):
                v = mupdf.pdf_array_get(obj, i)
                if mupdf.pdf_is_indirect(v):
                    if mupdf.pdf_to_num(v) in same:
                        mupdf.pdf_array_put(obj, i, mupdf.pdf_new_indirect(pdf, kept(mupdf.pdf_to_num(v)), 0))
                else:
                    point(v)
    for x, t in text.items():
        if x not in same and any(int(r) in same for r in _REF.findall(t)):
            point(mupdf.pdf_load_object(pdf, x))
    return len(same)


def save(doc: fitz.Document, path: str, **kw) -> str:
    """Save; a document that was protected stays protected (same password and permissions). (Phase 128: a PDF with many
    objects has its duplicates found by fingerprint – merge_same_streams – not by MuPDF's slow search.)"""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    opts = dict(garbage=3, deflate=True)
    prot = getattr(doc, "_udp_protection", None)
    if prot and "encryption" not in kw:
        # KEEP only while the document still carries its encryption (doc.tobytes() strips it in place)
        if prot.get("keep") and (doc.metadata or {}).get("encryption"):
            opts["encryption"] = fitz.PDF_ENCRYPT_KEEP
        else:
            import secrets
            opts.update(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=prot["user_pw"],
                        owner_pw=prot["owner_pw"] or secrets.token_urlsafe(24), permissions=prot["permissions"])
    opts.update(kw)
    if opts["deflate"] and doc.is_pdf and not getattr(doc, "_udp_live", False):
        from .scan_edit import pack_plain
        pack_plain(doc)                                  # (Phase 140b)
    if opts["garbage"] >= 3 and doc.is_pdf and doc.xref_length() > MANY_OBJECTS:
        if opts["garbage"] == 4 and not (doc.metadata or {}).get("encryption"):
            merge_same_streams(doc)
        opts["garbage"] = 2
    doc.save(path, **opts)
    return path


def parse_ranges(text: str, page_count: int) -> list[int]:
    """'1-3, 5, 8-' -> 0-based page numbers (in the given order, no duplicates). 'all' / '' = every page."""
    text = (text or "").strip().lower()
    if text in ("", "all", "*"):
        return list(range(page_count))
    out: list[int] = []
    for part in re.split(r"[,;\s]+", text):
        if not part:
            continue
        m = re.fullmatch(r"(\d*)\s*-\s*(\d*)", part)
        if m:
            a = int(m.group(1)) if m.group(1) else 1
            b = int(m.group(2)) if m.group(2) else page_count
            step = 1 if b >= a else -1
            nums = range(a, b + step, step)
        elif part.isdigit():
            nums = [int(part)]
        elif part in ("odd", "even"):
            nums = range(1 if part == "odd" else 2, page_count + 1, 2)
        else:
            raise PdfError(f"Can't understand the page range “{part}” (example: 1-3, 5, 8-)")
        for n in nums:
            if not 1 <= n <= page_count:
                raise PdfError(f"Page {n} doesn't exist (the file has {page_count} pages)")
            if n - 1 not in out:
                out.append(n - 1)
    return out


# ------------------------------------------------------------------ pages
def rotate_pages(doc: fitz.Document, pages: list[int], angle: int) -> None:
    for i in pages:
        p = doc[i]
        p.set_rotation((p.rotation + angle) % 360)


def delete_pages(doc: fitz.Document, pages: list[int]) -> None:
    if len(set(pages)) >= doc.page_count:
        raise PdfError("A PDF needs at least one page")
    doc.delete_pages(sorted(set(pages)))


def reorder(doc: fitz.Document, order: list[int]) -> None:
    """New page order, e.g. [2, 0, 1]. Pages left out are removed."""
    if not order:
        raise PdfError("A PDF needs at least one page")
    doc.select(order)


def insert_blank(doc: fitz.Document, at: int, like: int | None = None) -> None:
    ref = doc[min(max(0, like if like is not None else at - 1), doc.page_count - 1)] if doc.page_count else None
    w, h = (ref.rect.width, ref.rect.height) if ref else fitz.paper_size("a4")
    doc.new_page(at, width=w, height=h)


def insert_file(doc: fitz.Document, path: str, at: int, password: str = "") -> int:
    src = to_pdf(path, password, need="modify")
    n = src.page_count
    doc.insert_pdf(src, start_at=at)
    src.close()
    return n


def extract_pages(path: str, pages: list[int], out: str, password: str = "") -> str:
    src = open_pdf(path, password, need="modify")
    new = inherit_protection(fitz.open(), src)
    for i in pages:
        new.insert_pdf(src, from_page=i, to_page=i)
    save(new, out)
    new.close()
    src.close()
    return out


# ------------------------------------------------------------------ merge
def to_pdf(path: str, password: str = "", need: str | None = None) -> fitz.Document:
    """Any supported file as a PDF document: PDF, images, XPS, EPUB/MOBI/FB2, CBZ, TXT, SVG,
    Word/Excel/PowerPoint (with Office or LibreOffice), HTML. Temporary files are removed."""
    import shutil
    import tempfile
    ext = os.path.splitext(path)[1].lower()
    tmp = None
    try:
        if ext in OFFICE_EXTS:
            from .pdf_convert import office_to_pdf
            tmp = tempfile.mkdtemp(prefix="udp_office_")
            return open_pdf(office_to_pdf(path, os.path.join(tmp, "doc.pdf")))
        if ext in HTML_EXTS:
            from .pdf_convert import web_to_pdf
            tmp = tempfile.mkdtemp(prefix="udp_html_")
            return open_pdf(web_to_pdf(path, os.path.join(tmp, "page.pdf")))
        if ext in MADE_FIRST or ext in (".tif", ".tiff"):
            from .pdf_convert import images_to_pdf
            tmp = tempfile.mkdtemp(prefix="udp_img_")
            return open_pdf(images_to_pdf([path], os.path.join(tmp, "img.pdf")))
        return open_pdf(path, password, need)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def merge(items: list, out: str, bookmarks: bool = True, progress=None) -> str:
    """items: paths or (path, "page ranges", password) tuples, any supported formats."""
    new = fitz.open()
    new._udp_protection = None
    toc = []
    for n, it in enumerate(items):
        path, ranges, pw = (it, "", "") if isinstance(it, str) else (list(it) + ["", ""])[:3]
        src = to_pdf(path, pw, need="modify")
        if new._udp_protection is None:
            inherit_protection(new, src)          # the result keeps the first protected file's password
        pages = parse_ranges(ranges, src.page_count)
        start = new.page_count
        for i in pages:
            new.insert_pdf(src, from_page=i, to_page=i)
        if bookmarks and pages:
            toc.append([1, os.path.splitext(os.path.basename(path))[0], start + 1])
            for lvl, title, page, *_ in src.get_toc():         # keep each file's own bookmarks
                if page - 1 in pages:
                    toc.append([lvl + 1, title, start + pages.index(page - 1) + 1])
        src.close()
        if progress:
            progress((n + 1) / len(items))
    if not new.page_count:
        raise PdfError("Nothing to merge")
    if bookmarks:
        try:
            new.set_toc(toc)
        except Exception:  # noqa: BLE001   (inconsistent source bookmarks)
            new.set_toc([t for t in toc if t[0] == 1])
    save(new, out)
    new.close()
    return out


# ------------------------------------------------------------------ split
def split(path: str, out_dir: str, mode: str, value: str = "", password: str = "") -> list[str]:
    """mode: 'ranges' ("1-3, 4-10, 11-"), 'every' (N pages each), 'single' (one file per page),
    'size' (≈ MB per file), 'bookmarks' (one file per top-level bookmark)."""
    doc = open_pdf(path, password, need="modify")
    n = doc.page_count
    base = os.path.splitext(os.path.basename(path))[0]
    os.makedirs(out_dir, exist_ok=True)
    groups: list[tuple[str, list[int]]] = []
    if mode == "ranges":
        for part in [p.strip() for p in (value or "").split(",") if p.strip()]:
            groups.append((part.replace(" ", ""), parse_ranges(part, n)))
    elif mode in ("every", "single"):
        k = 1 if mode == "single" else max(1, int(value or 1))
        for s in range(0, n, k):
            pages = list(range(s, min(n, s + k)))
            groups.append((f"{pages[0] + 1}" if k == 1 else f"{pages[0] + 1}-{pages[-1] + 1}", pages))
    elif mode == "bookmarks":
        tops = [(t[1], t[2] - 1) for t in doc.get_toc() if t[0] == 1 and t[2] >= 1]
        if not tops:
            raise PdfError("This PDF has no bookmarks to split by")
        tops.sort(key=lambda t: t[1])
        if tops[0][1] > 0:
            tops.insert(0, ("Start", 0))
        for i, (title, start) in enumerate(tops):
            end = tops[i + 1][1] if i + 1 < len(tops) else n
            if end > start:
                clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", title).strip(" .")[:60] or f"part {i + 1}"
                groups.append((clean, list(range(start, end))))
    elif mode == "size":
        limit = float(value or 5) * 1024 * 1024
        sizes = []                                   # each page's size on its own (shared fonts counted per page,
        for i in range(n):                          # so the parts come out a little under the limit)
            one = fitz.open()
            one.insert_pdf(doc, from_page=i, to_page=i)
            sizes.append(len(one.tobytes(garbage=3, deflate=True)))
            one.close()
        cur: list[int] = []
        total = 0
        for i, size in enumerate(sizes):
            if cur and total + size > limit:
                groups.append((f"{cur[0] + 1}-{cur[-1] + 1}", cur))
                cur, total = [], 0
            cur.append(i)
            total += size
        if cur:
            groups.append((f"{cur[0] + 1}-{cur[-1] + 1}", cur))
    else:
        raise PdfError(f"unknown split mode {mode}")
    outs = []
    for label, pages in groups:
        if not pages:
            continue
        new = inherit_protection(fitz.open(), doc)
        for i in pages:
            new.insert_pdf(doc, from_page=i, to_page=i)
        target = os.path.join(out_dir, f"{base} ({label}).pdf")
        k = 2
        while os.path.exists(target) or target in outs:          # never overwrite
            target = os.path.join(out_dir, f"{base} ({label}) {k}.pdf")
            k += 1
        save(new, target)
        new.close()
        outs.append(target)
    doc.close()
    return outs


# ------------------------------------------------------------------ compress
COMPRESS_LEVELS = {  # label, image dpi target, JPEG quality
    "strong": ("Smallest (screen, 72 dpi)", 72, 45),
    "balanced": ("Balanced (eBook, 120 dpi)", 120, 65),
    "light": ("High quality (print, 200 dpi)", 200, 82),
    "lossless": ("Lossless (only clean-up)", 0, 0),
}


def compress(path: str, out: str, level: str = "balanced", grayscale: bool = False,
             password: str = "") -> tuple[int, int]:
    """Shrinks images above the target resolution, subsets fonts, removes unused objects.
    Returns (size before, size after). If the result isn't smaller, the original is copied."""
    before = os.path.getsize(path)
    doc = open_pdf(path, password, need="modify")
    _label, dpi, quality = COMPRESS_LEVELS[level]
    if dpi:
        doc.rewrite_images(dpi_threshold=int(dpi * 1.3), dpi_target=dpi, quality=quality,
                           set_to_gray=grayscale)
    elif grayscale:
        doc.rewrite_images(dpi_threshold=100000, dpi_target=0, quality=90, set_to_gray=True)
    try:
        doc.subset_fonts()
    except Exception:  # noqa: BLE001
        pass
    save(doc, out, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True,
         use_objstms=1)
    doc.close()
    after = os.path.getsize(out)
    if after >= before and not grayscale:
        import shutil
        shutil.copyfile(path, out)
        after = before
    return before, after


# ------------------------------------------------------------------ security
def protect(path: str, out: str, open_password: str = "", owner_password: str = "",
            allow_print: bool = True, allow_copy: bool = False, allow_edit: bool = False,
            allow_annotate: bool = True, allow_forms: bool = True, password: str = "") -> str:
    """AES-256 encryption. open_password: needed to open. owner_password: needed to change the
    restrictions (a random one is used when empty, so nobody can lift them)."""
    if not open_password and not owner_password and allow_print and allow_copy and allow_edit:
        raise PdfError("Set a password or switch off at least one permission")
    import secrets
    doc = open_pdf(path, password, need="modify")
    perm = 0
    if allow_print:
        perm |= fitz.PDF_PERM_PRINT | fitz.PDF_PERM_PRINT_HQ
    if allow_copy:
        perm |= fitz.PDF_PERM_COPY | fitz.PDF_PERM_ACCESSIBILITY
    else:
        perm |= fitz.PDF_PERM_ACCESSIBILITY                     # screen readers still work
    if allow_edit:
        perm |= fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ASSEMBLE
    if allow_annotate:
        perm |= fitz.PDF_PERM_ANNOTATE
    if allow_forms:
        perm |= fitz.PDF_PERM_FORM
    save(doc, out, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=open_password,
         owner_pw=owner_password or secrets.token_urlsafe(24), permissions=perm)
    doc.close()
    return out


def unprotect(path: str, out: str, password: str) -> str:
    """Save without encryption. Needs the open password, and – when the author restricted copying,
    editing or printing – the owner (permissions) password; restrictions are never bypassed."""
    doc = fitz.open(path)
    if not _is_encrypted(doc):
        doc.close()
        raise PdfError("This PDF isn't protected")
    rc = doc.authenticate(password or "")
    if not rc:
        doc.close()
        raise PdfError("Wrong password")
    full = (fitz.PDF_PERM_PRINT | fitz.PDF_PERM_COPY | fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ANNOTATE |
            fitz.PDF_PERM_FORM | fitz.PDF_PERM_ASSEMBLE)
    if not rc & 4 and (doc.permissions & full) != full:
        doc.close()
        raise PdfError("This PDF restricts copying, editing or printing. Removing that needs the owner "
                       "(permissions) password, not just the open password.")
    save(doc, out, encryption=fitz.PDF_ENCRYPT_NONE)
    doc.close()
    return out


def permissions(path: str, password: str = "") -> dict:
    doc = fitz.open(path)
    info = {"encrypted": _is_encrypted(doc), "needs_password": bool(doc.needs_pass)}
    if doc.needs_pass:
        doc.authenticate(password or "")
    p = doc.permissions
    info.update(print=bool(p & fitz.PDF_PERM_PRINT), copy=bool(p & fitz.PDF_PERM_COPY),
                edit=bool(p & fitz.PDF_PERM_MODIFY), annotate=bool(p & fitz.PDF_PERM_ANNOTATE))
    doc.close()
    return info


# ------------------------------------------------------------------ redaction
REDACT_PATTERNS = {
    "Email addresses": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    "Phone numbers": r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,5}\)?[\s.-]?)?\d{3,5}[\s.-]?\d{4,5}(?!\d)",
    "Aadhaar numbers": r"(?<!\d)[2-9]\d{3}[\s-]?\d{4}[\s-]?\d{4}(?!\d)",
    "PAN numbers": r"\b[A-Z]{5}\d{4}[A-Z]\b",
    "Card numbers": r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)",
    "Bank IFSC codes": r"\b[A-Z]{4}0[A-Z0-9]{6}\b",
    "Web links": r"https?://\S+|www\.\S+",
    "Dates": r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b",
}


MIN_DIGITS = {"Phone numbers": 8, "Card numbers": 13, "Aadhaar numbers": 12}


def _is_encrypted(doc: fitz.Document) -> bool:
    # PyMuPDF reports is_encrypted=False once an empty open password was accepted, and reading
    # doc.needs_pass after authenticate() breaks decryption (PyMuPDF 1.28) – so only these two are used
    return bool(doc.is_encrypted or (doc.metadata or {}).get("encryption"))


@dataclass
class Mark:
    page: int
    rect: tuple            # x0, y0, x1, y1 in PDF points
    text: str = ""


_PUNCT = ".,;:!?\"'()[]{}<>«»“”‘’"


def _term_hits(page: fitz.Page, term: str, match_case: bool) -> list[fitz.Rect]:
    """Where a word or phrase appears – also when the phrase wraps onto the next line or the spacing
    differs. Parts of words match too (the whole word is then marked, erring on the safe side)."""
    tokens = term.split()
    if not tokens:
        return []
    words = page.get_text("words")          # extraction order: columns stay together (sort would interleave)
    norm = (lambda x: x) if match_case else str.casefold
    toks = [norm(t.strip(_PUNCT)) or norm(t) for t in tokens]
    hits: list[fitz.Rect] = []
    if len(toks) == 1:
        t = toks[0]
        for w in words:
            wt = norm(w[4])
            if t and t in wt:
                if norm(w[4].strip(_PUNCT)) == t:
                    hits.append(fitz.Rect(w[:4]))
                else:                                   # inside a longer word: mark just that part if we can
                    part = [r for r in page.search_for(tokens[0], clip=fitz.Rect(w[:4]) + (-1, -1, 1, 1))]
                    hits += part or [fitz.Rect(w[:4])]
    else:
        wn = [norm(w[4].strip(_PUNCT)) or norm(w[4]) for w in words]
        k = len(toks)
        for i in range(len(words) - k + 1):
            if all(toks[j] == wn[i + j] or (j == 0 and wn[i].endswith(toks[0])) or
                   (j == k - 1 and wn[i + j].startswith(toks[-1])) for j in range(k)):
                hits += [fitz.Rect(words[i + j][:4]) for j in range(k)]
    if not match_case:                                  # exact substring search catches odd spacing/hyphens
        hits += page.search_for(term)
    uniq: list[fitz.Rect] = []
    for r in hits:
        if not any(abs(r.x0 - u.x0) < 0.5 and abs(r.y0 - u.y0) < 0.5 and abs(r.x1 - u.x1) < 0.5 for u in uniq):
            uniq.append(r)
    return uniq


def find_marks(doc: fitz.Document, terms: list[str] | None = None, patterns: list[str] | None = None,
               match_case: bool = False) -> list[Mark]:
    """Every place a word/phrase or pattern appears, as rectangles to black out."""
    marks: list[Mark] = []
    regexes = [(re.compile(REDACT_PATTERNS.get(p, p)), MIN_DIGITS.get(p, 0)) for p in (patterns or [])]
    for pno in range(doc.page_count):
        page = doc[pno]
        wanted: dict[str, bool] = {t.strip(): match_case for t in (terms or []) if t.strip()}
        if regexes:
            text = page.get_text("text")
            flat = re.sub(r"\s*\n\s*", " ", text)            # patterns that wrap onto the next line
            for rx, min_digits in regexes:
                for src in (text, flat):
                    for m in rx.finditer(src):
                        found = m.group(0).strip()
                        if len(found) >= 3 and sum(ch.isdigit() for ch in found) >= min_digits:
                            wanted.setdefault(found, False)
        for t in sorted(wanted, key=len, reverse=True):
            for r in _term_hits(page, t, wanted[t]):
                marks.append(Mark(pno, tuple(r), t))
    marks.sort(key=lambda m: (m.page, round(m.rect[1]), m.rect[0]))          # (in reading order)
    return marks


def find_everywhere(path: str, terms: list[str] | None = None, patterns: list[str] | None = None,
                    match_case: bool = False, password: str = "", languages: list[str] | None = None,
                    progress=None) -> dict:
    """30 Dec 2026: `find_marks`, on scanned pages too: their words are read first (into a copy that is thrown away).
    {marks, read: pages that are pictures and were read, unread: pages that are pictures and gave no words}"""
    import tempfile

    from . import ocr
    doc = open_pdf(path, password)
    blind = [p.number for p in doc if ocr.page_needs_ocr(p)]
    marks = find_marks(doc, terms, patterns, match_case)
    doc.close()
    read, unread = [], list(blind)
    if blind:
        with tempfile.TemporaryDirectory(prefix="udp_read_") as folder:
            tmp = os.path.join(folder, "read.pdf")
            try:
                ocr.ocr_pdf(path, tmp, languages, pages=",".join(str(n + 1) for n in blind), password=password, engine="auto",
                            progress=progress)
                d = fitz.open(tmp)
                read = [n for n in blind if len(d[n].get_text().split()) >= 1]
                unread = [n for n in blind if n not in read]
                marks = [m for m in marks if m.page not in read] + \
                    [m for m in find_marks(d, terms, patterns, match_case) if m.page in read]
                d.close()
            except (PdfError, OSError, RuntimeError):         # (no language file and no internet: said, not hidden)
                read, unread = [], list(blind)
    marks.sort(key=lambda m: m.page)
    return {"marks": marks, "read": read, "unread": unread}


def redact(path: str, out: str, marks: list[Mark], remove_hidden: bool = True, fill=(0, 0, 0),
           label: str = "", password: str = "", terms: list[str] | None = None,
           patterns: list[str] | None = None) -> str:
    """Permanently removes the text, pictures and drawings under each mark (not just a black box on
    top). Comments and form fields under a mark or containing a removed text are deleted (other form
    fields stay fillable); bookmarks, links and document properties containing it are cleaned too.
    Optionally all hidden data goes: metadata, all comments, attachments, scripts, thumbnails."""
    doc = open_pdf(path, password, need="modify")
    secrets_ = {m.text.casefold() for m in marks if m.text and len(m.text) >= 2}
    secrets_ |= {t.strip().casefold() for t in (terms or []) if len(t.strip()) >= 2}
    rxs = [re.compile(REDACT_PATTERNS.get(p, p), re.I) for p in (patterns or [])]

    squashed = {re.sub(r"[\W_]+", "", sx) for sx in secrets_}
    squashed.discard("")

    def secret_in(text: str) -> bool:
        low = (text or "").casefold()
        flat = re.sub(r"[\W_]+", "", low)           # "john smith" also finds "mailto:john.smith@…"
        return any(sx in low for sx in secrets_) or any(sx in flat for sx in squashed) or \
            any(rx.search(text or "") for rx in rxs)
    by_page: dict[int, list] = {}
    for m in marks:
        by_page.setdefault(m.page, []).append(fitz.Rect(m.rect))
    for page in doc:            # comments and form fields: their text isn't page content, so they go
        hits = by_page.get(page.number, [])        # before redacting (all comments with "hidden data")
        for annot in list(page.annots()):
            info = annot.info or {}
            if remove_hidden or any(annot.rect.intersects(r) for r in hits) or \
                    secret_in(" ".join(str(v) for v in info.values())):
                page.delete_annot(annot)
        for w in list(page.widgets()):
            if any(w.rect.intersects(r) for r in hits) or secret_in(f"{w.field_value or ''} {w.field_label or ''}"):
                page.delete_widget(w)
    for m in marks:
        doc[m.page].add_redact_annot(fitz.Rect(m.rect), text=label or None, fill=fill,
                                     text_color=(1, 1, 1) if fill == (0, 0, 0) else (0, 0, 0))
    for page in doc:
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS,
                              graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED)
        for link in page.get_links():               # links under a mark or pointing at removed text
            uri = (link.get("uri") or "").casefold()
            if any(fitz.Rect(link["from"]).intersects(r) for r in by_page.get(page.number, [])) or \
                    secret_in(uri):
                page.delete_link(link)

    def clean(text: str) -> str:
        for sx in secrets_:
            text = re.sub(re.escape(sx), "[removed]", text, flags=re.I)
        for rx in rxs:
            text = rx.sub("[removed]", text)
        return text
    toc = doc.get_toc(simple=False)
    if toc and (secrets_ or rxs):
        doc.set_toc([[t[0], clean(t[1]), t[2], *t[3:]] for t in toc])
    meta = doc.metadata or {}
    if remove_hidden:
        doc.scrub(attached_files=True, clean_pages=True, embedded_files=True, hidden_text=False,
                  javascript=True, metadata=True, redactions=True, remove_links=False, reset_fields=False,
                  reset_responses=True, thumbnails=True, xml_metadata=True)
        doc.set_metadata({})
        for page in doc:                            # comments and review markup (not form fields)
            for annot in list(page.annots()):
                page.delete_annot(annot)
    elif secrets_ or rxs:
        doc.set_metadata({k: clean(v) for k, v in meta.items() if isinstance(v, str) and k in
                          ("title", "author", "subject", "keywords", "creator", "producer")})
        if doc.xref_xml_metadata():
            doc.del_xml_metadata()
    save(doc, out, garbage=4, deflate=True, clean=True)
    doc.close()
    return out


# ------------------------------------------------------------------ compare
@dataclass
class Change:
    kind: str                         # added | deleted | changed
    old_text: str = ""
    new_text: str = ""
    old_marks: list = field(default_factory=list)   # [(page, rect)]
    new_marks: list = field(default_factory=list)

    @property
    def page_new(self) -> int:
        return self.new_marks[0][0] if self.new_marks else (-1)

    @property
    def page_old(self) -> int:
        return self.old_marks[0][0] if self.old_marks else (-1)


@dataclass
class Comparison:
    old: str
    new: str
    changes: list = field(default_factory=list)
    visual_pages: list = field(default_factory=list)   # page numbers that look different
    old_pages: int = 0
    new_pages: int = 0

    def counts(self) -> dict:
        c = {"added": 0, "deleted": 0, "changed": 0}
        for ch in self.changes:
            c[ch.kind] += 1
        return c

    def summary(self) -> str:
        c = self.counts()
        if not self.changes and not self.visual_pages and self.old_pages == self.new_pages:
            return "No differences found."
        s = f"{c['added']} added, {c['deleted']} removed, {c['changed']} changed"
        if self.old_pages != self.new_pages:
            s += f" · pages: {self.old_pages} → {self.new_pages}"
        if self.visual_pages:
            s += " · look different: page " + ", ".join(str(p + 1) for p in self.visual_pages[:20])
        return s


_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))       # (zero-width characters)
_INVISIBLE.update({ord(c): " " for c in "\u00a0\u2007\u202f"})               # (non-breaking spaces)
# (hyphen look-alikes – and a soft hyphen in the text layer was drawn, so it shows as a hyphen: some fonts store
# a typed "-" that way; see pdf_edit.plain_text_layer)
_INVISIBLE.update({ord(c): "-" for c in "\u00ad\u2010\u2011"})


def plain_words(word: str) -> list[str]:
    """A word as Compare reads it (2.42.2): what you see, not how the PDF stores it – a soft hyphen that shows as
    a hyphen, a non-breaking space, a ligature (ﬁ) or a hyphen look-alike doesn't count as a change."""
    return unicodedata.normalize("NFKC", word).translate(_INVISIBLE).split()


def _lines(doc: fitz.Document) -> list[tuple[str, list]]:
    """Text lines in reading order: (line text, [(word, page, rect), …])."""
    out = []
    for pno in range(doc.page_count):
        cur_key, cur = None, []
        for w in doc[pno].get_text("words", sort=True):
            key = (w[5], w[6])                          # block, line
            if key != cur_key and cur:
                out.append((" ".join(x[0] for x in cur), cur))
                cur = []
            cur_key = key
            for word in plain_words(w[4]):
                cur.append((word, pno, tuple(w[:4])))
        if cur:
            out.append((" ".join(x[0] for x in cur), cur))
    return out


def compare(old_path: str, new_path: str, visual: bool = True, old_password: str = "",
            new_password: str = "") -> Comparison:
    """Two steps, so even long documents are fast: matching lines first, then the words inside the lines
    that differ."""
    a, b = open_pdf(old_path, old_password), open_pdf(new_path, new_password)
    la, lb = _lines(a), _lines(b)
    res = Comparison(old_path, new_path, old_pages=a.page_count, new_pages=b.page_count)

    def word_diff(wa, wb):
        sm = difflib.SequenceMatcher(None, [w[0] for w in wa], [w[0] for w in wb], autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                continue
            kind = {"insert": "added", "delete": "deleted", "replace": "changed"}[op]
            res.changes.append(Change(kind, " ".join(w[0] for w in wa[i1:i2]), " ".join(w[0] for w in wb[j1:j2]),
                                      [(w[1], w[2]) for w in wa[i1:i2]], [(w[1], w[2]) for w in wb[j1:j2]]))
    sm = difflib.SequenceMatcher(None, [t for t, _ in la], [t for t, _ in lb], autojunk=len(la) > 20000)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        wa = [w for _t, ws in la[i1:i2] for w in ws]
        wb = [w for _t, ws in lb[j1:j2] for w in ws]
        if len(wa) * len(wb) > 4_000_000:            # a huge rewritten block: report it as one change
            res.changes.append(Change("changed" if wa and wb else "added" if wb else "deleted",
                                      " ".join(w[0] for w in wa)[:2000], " ".join(w[0] for w in wb)[:2000],
                                      [(w[1], w[2]) for w in wa], [(w[1], w[2]) for w in wb]))
        else:
            word_diff(wa, wb)
    if visual:
        for p in range(min(a.page_count, b.page_count)):
            pa = a[p].get_pixmap(dpi=50, colorspace=fitz.csGRAY)
            pb = b[p].get_pixmap(dpi=50, colorspace=fitz.csGRAY)
            if (pa.width, pa.height) != (pb.width, pb.height):
                res.visual_pages.append(p)
                continue
            sa, sb = pa.samples, pb.samples
            diff = sum(1 for x, y in zip(sa, sb) if abs(x - y) > 40)
            if diff > max(12, len(sa) * 0.0003):
                res.visual_pages.append(p)
    a.close()
    b.close()
    return res


COLORS = {"added": (0.2, 0.75, 0.35), "deleted": (0.95, 0.3, 0.3), "changed": (1.0, 0.7, 0.1)}


def compare_report(res: Comparison, out: str, old_password: str = "", new_password: str = "") -> str:
    """PDF report: a summary list, then every page side by side (original | your version) with the changes marked:
    green = added, red = removed, orange = changed."""
    a, b = open_pdf(res.old, old_password, need="copy"), open_pdf(res.new, new_password, need="copy")
    rep = inherit_protection(fitz.open(), a, b)
    # summary pages
    lines = [f"<h2>Comparison report</h2><p><b>Original:</b> {_esc(os.path.basename(res.old))} ({res.old_pages} pages)<br>"
             f"<b>Your version:</b> {_esc(os.path.basename(res.new))} ({res.new_pages} pages)</p>"
             f"<p><b>{_esc(res.summary())}</b></p>"
             "<p><span style='background:#4c4'>&nbsp;added&nbsp;</span> "
             "<span style='background:#f66'>&nbsp;removed&nbsp;</span> "
             "<span style='background:#fb3'>&nbsp;changed&nbsp;</span></p><ol>"]
    for ch in res.changes[:2000]:
        where = f"p. {ch.page_new + 1}" if ch.page_new >= 0 else f"original p. {ch.page_old + 1}"
        if ch.kind == "added":
            t = f"<b style='color:#1a7f37'>Added</b> ({where}): {_esc(ch.new_text[:300])}"
        elif ch.kind == "deleted":
            t = f"<b style='color:#c62828'>Removed</b> ({where}): <s>{_esc(ch.old_text[:300])}</s>"
        else:
            t = (f"<b style='color:#b26a00'>Changed</b> ({where}): <s>{_esc(ch.old_text[:200])}</s> → "
                 f"{_esc(ch.new_text[:200])}")
        lines.append(f"<li>{t}</li>")
    lines.append("</ol>")
    html = "".join(lines)
    story = fitz.Story(html=html, user_css="body{font-family:sans-serif;font-size:10pt} li{margin-bottom:4pt}")
    import io
    buf = io.BytesIO()
    writer = fitz.DocumentWriter(buf)
    mediabox = fitz.paper_rect("a4")
    where = mediabox + (40, 40, -40, -40)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _filled = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    summary = fitz.open("pdf", buf.getvalue())
    rep.insert_pdf(summary)
    summary.close()
    # side-by-side pages
    n = max(a.page_count, b.page_count)
    old_by_page: dict[int, list] = {}
    new_by_page: dict[int, list] = {}
    for ch in res.changes:
        for p, r in ch.old_marks:
            old_by_page.setdefault(p, []).append((r, ch.kind))
        for p, r in ch.new_marks:
            new_by_page.setdefault(p, []).append((r, ch.kind))
    for p in range(n):
        ra = a[p].rect if p < a.page_count else fitz.Rect(0, 0, 0, 0)
        rb = b[p].rect if p < b.page_count else fitz.Rect(0, 0, 0, 0)
        w = max(ra.width, 1) + max(rb.width, 1) + 30
        h = max(ra.height, rb.height) + 30
        page = rep.new_page(width=w, height=h)
        page.insert_text((10, 18), f"Old – page {p + 1}" if p < a.page_count else "Old – (no page)", fontsize=10)
        page.insert_text((ra.width + 30, 18), f"New – page {p + 1}" if p < b.page_count else "New – (no page)",
                         fontsize=10)
        if p < a.page_count:
            left = fitz.Rect(10, 25, 10 + ra.width, 25 + ra.height)
            page.show_pdf_page(left, a, p)
            for r, kind in old_by_page.get(p, []):
                _mark(page, fitz.Rect(r) * a[p].rotation_matrix, left, ra, kind)
        if p < b.page_count:
            right = fitz.Rect(ra.width + 20, 25, ra.width + 20 + rb.width, 25 + rb.height)
            page.show_pdf_page(right, b, p)
            for r, kind in new_by_page.get(p, []):
                _mark(page, fitz.Rect(r) * b[p].rotation_matrix, right, rb, kind)
            if p in res.visual_pages:
                page.draw_rect(right, color=(1, 0.5, 0), width=2)
    save(rep, out)
    rep.close()
    a.close()
    b.close()
    return out


def _mark(page, r: fitz.Rect, target: fitz.Rect, src_rect: fitz.Rect, kind: str):
    sx = target.width / max(1, src_rect.width)
    sy = target.height / max(1, src_rect.height)
    rr = fitz.Rect(target.x0 + r.x0 * sx, target.y0 + r.y0 * sy, target.x0 + r.x1 * sx, target.y0 + r.y1 * sy)
    annot = page.add_highlight_annot(rr)
    annot.set_colors(stroke=COLORS[kind])
    annot.set_opacity(0.45)
    annot.update()


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ------------------------------------------------------------------ Phase 65: booklets, page numbers, stamps
def booklet_sides(pages: list[int], sheets_per_booklet: int = 0) -> list[list[int | None]]:
    """The sides of a booklet, in printing order: [[left, right], …] – front of sheet 1, back of sheet 1, front of
    sheet 2 … – with None for the blank pages that make the count a multiple of 4. Folded in the middle and stacked,
    the pages read in order. sheets_per_booklet > 0 makes several smaller booklets (each folded on its own and
    sewn or stapled together – for thick documents)."""
    pages = list(pages)
    size = sheets_per_booklet * 4 if sheets_per_booklet > 0 else 0
    groups = [pages[i:i + size] for i in range(0, len(pages), size)] if size else [pages]
    out: list[list[int | None]] = []
    for grp in groups:
        n = -(-len(grp) // 4) * 4
        g = grp + [None] * (n - len(grp))
        for s in range(n // 4):
            out.append([g[n - 1 - 2 * s], g[2 * s]])            # front: last … first
            out.append([g[2 * s + 1], g[n - 2 - 2 * s]])        # back: second … second-last
    return out


BOOKLET_PAPER = {"same": "Same as the pages (two side by side)", "a4": "A4", "letter": "Letter", "a3": "A3",
                 "legal": "Legal"}


def make_booklet(path: str, out: str, paper: str = "same", sheets_per_booklet: int = 0, pages: str = "",
                 password: str = "") -> tuple[str, int]:
    """A PDF to print double-sided (flip on the short edge) and fold: two pages on each side of a landscape sheet.
    Returns (file, sheets)."""
    src = open_pdf(path, password)
    try:
        chosen = parse_ranges(pages, src.page_count)
        sides = booklet_sides(chosen, sheets_per_booklet)
        first = src[chosen[0]].rect
        if paper in ("", "same"):
            w, h = first.width * 2, first.height
        else:
            pw, ph = fitz.paper_size(paper)
            w, h = max(pw, ph), min(pw, ph)
        new = fitz.open()
        for left, right in sides:
            page = new.new_page(width=w, height=h)
            for pno, half in ((left, fitz.Rect(0, 0, w / 2, h)), (right, fitz.Rect(w / 2, 0, w, h))):
                if pno is not None:
                    page.show_pdf_page(half, src, pno, keep_proportion=True)
        inherit_protection(new, src)
        save(new, out, garbage=4, deflate=True)
        new.close()
        return out, len(sides) // 2
    finally:
        src.close()


NUMBER_SPOTS = {"bottom-center": "Bottom, centre", "bottom-right": "Bottom, right", "bottom-left": "Bottom, left",
                "top-center": "Top, centre", "top-right": "Top, right", "top-left": "Top, left",
                "outside": "Bottom, outer corner (books: right on odd pages, left on even)"}
NUMBER_FORMATS = {"{n}": "1", "{n} / {total}": "1 / 10", "Page {n}": "Page 1", "Page {n} of {total}": "Page 1 of 10",
                  "- {n} -": "- 1 -"}


def _html_text(text: str, size: float, color: str, align: str, bold: bool = False) -> str:
    return (f"<div style='font-family:sans-serif;font-size:{size}px;color:{color};text-align:{align};"
            f"font-weight:{'bold' if bold else 'normal'};line-height:1.15'>{_esc(text)}</div>")


def _visual_box(page: fitz.Page, r: fitz.Rect) -> tuple[fitz.Rect, int]:
    """A box given as seen on screen (rotated page) → the page's own coordinates and the turn for the text."""
    if not page.rotation:
        return r, 0
    rr = fitz.Rect(r) * page.derotation_matrix
    return rr.normalize(), page.rotation


def add_page_numbers(path: str, out: str, where: str = "bottom-center", fmt: str = "{n}", start: int = 1,
                     size: float = 10, skip_first: bool = False, pages: str = "", password: str = "") -> tuple[str, int]:
    """Numbers on the pages (any script – the text is laid out by MuPDF's HTML engine). Returns (file, pages
    numbered)."""
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = parse_ranges(pages, doc.page_count)
        if skip_first and chosen and chosen[0] == 0:
            chosen = chosen[1:]
        total = len(chosen) + start - 1
        for i, pno in enumerate(chosen):
            page = doc[pno]
            vis = page.rect                               # as seen (rotation applied)
            m = max(18.0, min(vis.width, vis.height) * 0.04)
            h = size * 2.2
            spot = where
            if where == "outside":
                spot = "bottom-right" if (pno + 1) % 2 else "bottom-left"
            top = spot.startswith("top")
            y0 = m - h / 2 if top else vis.height - m - h / 2
            box = fitz.Rect(m, y0, vis.width - m, y0 + h)
            align = "center" if spot.endswith("center") else ("right" if spot.endswith("right") else "left")
            text = fmt.replace("{n}", str(start + i)).replace("{total}", str(total))
            rect, rot = _visual_box(page, box)
            page.insert_htmlbox(rect, _html_text(text, size, "#000000", align), rotate=rot)
        save(doc, out)
        return out, len(chosen)
    finally:
        doc.close()


def add_watermark(path: str, out: str, text: str, size: float = 60, color: str = "#c0392b", opacity: float = 0.25,
                  angle: float = 45, pages: str = "", behind: bool = False, password: str = "") -> tuple[str, int]:
    """A text stamp across each page ("DRAFT", "COPY", "গোপনীয়"…), at any angle. Returns (file, pages)."""
    text = (text or "").strip()
    if not text:
        raise PdfError("Type the watermark text")
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = parse_ranges(pages, doc.page_count)
        stamp = fitz.open()                              # the text once, laid out and shaped, as a page to place
        sw = max(100.0, size * 0.75 * len(text) + size)
        sp = stamp.new_page(width=sw, height=size * 1.6)
        spare = sp.insert_htmlbox(sp.rect, _html_text(text, size, color, "center", bold=True), opacity=opacity,
                                  scale_low=0)
        if isinstance(spare, tuple) and spare[0] < 0:
            raise PdfError("The watermark text doesn't fit – make it shorter or smaller")
        tight = None
        for b in sp.get_text("blocks"):
            tight = fitz.Rect(b[:4]) if tight is None else tight | fitz.Rect(b[:4])
        if tight:
            sp.set_cropbox((tight + (-4, -4, 4, 4)) & sp.rect)
        sw_, sh_ = sp.rect.width, sp.rect.height
        import math
        a = math.radians(angle % 180)
        bw = abs(sw_ * math.cos(a)) + abs(sh_ * math.sin(a))      # the turned stamp's outline
        bh = abs(sw_ * math.sin(a)) + abs(sh_ * math.cos(a))
        for pno in chosen:
            page = doc[pno]
            vis = page.rect
            k = min(1.0, vis.width * 0.9 / bw, vis.height * 0.9 / bh)
            c = fitz.Point(vis.width / 2, vis.height / 2)
            r = fitz.Rect(c.x - bw * k / 2, c.y - bh * k / 2, c.x + bw * k / 2, c.y + bh * k / 2)
            rect, rot = _visual_box(page, r)
            page.show_pdf_page(rect, stamp, 0, rotate=angle + rot, overlay=not behind)   # (turned with the page)
        stamp.close()
        save(doc, out)
        return out, len(chosen)
    finally:
        doc.close()


def flatten_forms(path: str, out: str, password: str = "") -> tuple[str, int]:
    """Form fields (and comments) become part of the page: what was typed stays, nothing can be changed.
    Returns (file, fields)."""
    doc = open_pdf(path, password, need="modify")
    try:
        n = sum(1 for p in doc for _w in p.widgets())
        doc.bake(annots=True, widgets=True)
        save(doc, out)
        return out, n
    finally:
        doc.close()


def rotate_file(path: str, out: str, angle: int = 90, pages: str = "", password: str = "") -> tuple[str, int]:
    doc = open_pdf(path, password, need="modify")
    try:
        chosen = parse_ranges(pages, doc.page_count)
        rotate_pages(doc, chosen, angle)
        save(doc, out)
        return out, len(chosen)
    finally:
        doc.close()
