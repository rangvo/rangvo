"""Phase 65: one PDF job on a whole folder (or a list of files).

`plan()` lists the files (subfolders optional) and where each result goes – the same folder structure inside the
output folder, never over an existing file; `process_one()` does one file (run in the PDF helper process by the
window, one file at a time, so Stop works at once and a damaged file can't stop the rest). Files that can't be done
are reported with the reason and the batch goes on.

Signed PDFs are skipped by the jobs that change a PDF (the change would break the signature) unless asked.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field

from .pdf_tools import OFFICE_EXTS, PDF_OPENABLE, HTML_EXTS, PdfError

# key: (label, input kind, output kind, changes the PDF)   input: pdf | any   output: pdf | docx | txt | images
ACTIONS = {
    "compress": ("Compress (smaller files)", "pdf", "pdf", True),
    "protect": ("Password protect", "pdf", "pdf", True),
    "unprotect": ("Remove the password", "pdf", "pdf", True),
    "numbers": ("Add page numbers", "pdf", "pdf", True),
    "watermark": ("Add a watermark (DRAFT, COPY…)", "pdf", "pdf", True),
    "rotate": ("Rotate pages", "pdf", "pdf", True),
    "flatten": ("Flatten forms (fixed answers)", "pdf", "pdf", True),
    "booklet": ("Make a booklet to print and fold", "pdf", "pdf", False),
    "sign": ("Sign digitally", "pdf", "pdf", False),
    "ocr": ("Make searchable (OCR)", "pdf", "pdf", True),
    "to_word": ("PDF → Word", "pdf", "docx", False),
    "to_text": ("PDF → plain text", "pdf", "txt", False),
    "to_images": ("PDF → pictures (PNG)", "pdf", "images", False),
    "to_pdf": ("Pictures, Word, Excel, web pages… → PDF", "any", "pdf", False),
}
SUFFIX = {"compress": "", "protect": "", "unprotect": "", "numbers": "", "watermark": "", "rotate": "",
          "flatten": "", "booklet": " (booklet)", "sign": " (signed)", "ocr": "", "to_word": "", "to_text": "",
          "to_images": "", "to_pdf": ""}
EXT = {"pdf": ".pdf", "docx": ".docx", "txt": ".txt", "images": ""}
ANY_EXTS = (PDF_OPENABLE | OFFICE_EXTS | HTML_EXTS | {".heic", ".heif", ".avif"}) - {".pdf"}


@dataclass
class Item:
    src: str
    out: str
    rel: str                                   # shown name (path inside the folder)
    status: str = "waiting"                    # waiting | done | skipped | failed | stopped
    message: str = ""
    before: int = 0
    after: int = 0
    outputs: list = field(default_factory=list)


def wanted(path: str, action: str) -> bool:
    ext = os.path.splitext(path)[1].lower()
    kind = ACTIONS[action][1]
    if kind == "any":
        return ext in ANY_EXTS
    return ext == ".pdf"


def default_out_dir(folder: str, action: str) -> str:
    name = {"compress": "Compressed", "protect": "Protected", "unprotect": "Unlocked", "numbers": "Numbered",
            "watermark": "Watermarked", "rotate": "Rotated", "flatten": "Flattened", "booklet": "Booklets",
            "sign": "Signed", "ocr": "Searchable", "to_word": "Word", "to_text": "Text", "to_images": "Pictures",
            "to_pdf": "PDF"}[action]
    base = os.path.abspath(folder).rstrip("\\/")          # next to the folder: "Invoices – Compressed"
    parent, leaf = os.path.split(base)
    return os.path.join(parent, f"{leaf} – {name}") if leaf else os.path.join(base, name)


MARKER = ".udp-batch"                      # in every output folder: a later batch never takes its results as input


def mark_output(out_dir: str) -> None:
    try:
        os.makedirs(out_dir, exist_ok=True)
        p = os.path.join(out_dir, MARKER)
        if not os.path.exists(p):
            with open(p, "w", encoding="utf-8") as f:
                f.write("Made by Rangvo – PDF Tools → Batch. Safe to delete.\n")
            if os.name == "nt":
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(p, 2)          # hidden
    except OSError:
        pass


def plan(sources: list[str], action: str, out_dir: str, subfolders: bool = True, skip_done: bool = True) -> list[Item]:
    """Every file to do. `sources`: one folder, or files (and folders). Results inside out_dir keep the
    subfolders; the output folder itself is never searched."""
    if action not in ACTIONS:
        raise PdfError(f"unknown job {action}")
    out_dir = os.path.abspath(out_dir)
    found: list[tuple[str, str]] = []                     # (file, path inside its folder)
    for s in sources:
        s = os.path.abspath(s)
        if os.path.isdir(s):
            for root, dirs, files in os.walk(s):
                dirs[:] = sorted(d for d in dirs if os.path.abspath(os.path.join(root, d)) != out_dir
                                 and not d.startswith(".") and not d.endswith(".part")
                                 and not os.path.exists(os.path.join(root, d, MARKER)))
                for f in sorted(files, key=str.lower):
                    p = os.path.join(root, f)
                    if wanted(p, action) and not f.startswith("~$"):
                        found.append((p, os.path.relpath(p, s)))
                if not subfolders:
                    break
        elif os.path.isfile(s) and wanted(s, action):
            found.append((s, os.path.basename(s)))
    items = []
    taken: set[str] = set()
    ext = EXT[ACTIONS[action][2]]
    for src, rel in found:
        stem = os.path.splitext(rel)[0] + SUFFIX[action]
        out = os.path.join(out_dir, stem + ext)
        n = 2
        while out.lower() in taken:                      # (report.docx and report.xlsx → report (2).pdf)
            out = os.path.join(out_dir, f"{stem} ({n}){ext}")
            n += 1
        taken.add(out.lower())
        it = Item(src, out, rel)
        if os.path.abspath(out) == os.path.abspath(src):
            it.status, it.message = "skipped", "the result would replace the file itself – choose another folder"
        elif skip_done and os.path.exists(out):
            it.status, it.message = "skipped", "already done (the result is there)"
        items.append(it)
    return items


def _signed(path: str) -> bool:
    try:
        import pymupdf as fitz
        d = fitz.open(path)
        try:
            return (d.get_sigflags() or -1) > 0 if not d.needs_pass else False
        finally:
            d.close()
    except Exception:  # noqa: BLE001
        return False


STAMP_PLACES = {"last": "Bottom right of the last page", "first": "Bottom right of the first page",
                "none": "No visible stamp"}


def stamp_place(path: str, where: str, password: str = "") -> tuple[int, tuple | None]:
    """Where a batch signature's stamp goes: a 200 × 60 box at the bottom right (as the page is seen)."""
    if where == "none":
        return 0, None
    import pymupdf as fitz
    d = fitz.open(path)
    try:
        if d.needs_pass:
            d.authenticate(password)
        pno = d.page_count - 1 if where == "last" else 0
        r = d[pno].rect
        w, h = min(200, r.width * 0.45), min(60, r.height * 0.12)
        m = min(36, r.width * 0.05)
        return pno, (r.x1 - m - w, r.y1 - m - h, r.x1 - m, r.y1 - m)
    finally:
        d.close()


def process_one(action: str, src: str, out: str, options: dict | None = None, progress=None) -> dict:
    """Do one file. Writes `<out>.part` first and renames it at the end, so a stopped job never leaves a half file
    under the real name. Returns {"outputs": [...], "before": bytes, "after": bytes, "note": str}."""
    o = dict(options or {})
    pw = o.pop("password", "") or ""
    if ACTIONS[action][3] and not o.get("allow_signed") and _signed(src):
        raise PdfError("it is digitally signed – changing it would break the signature (tick “Signed files too”)")
    o.pop("allow_signed", None)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    if options and options.get("out_root"):
        mark_output(options["out_root"])
    o.pop("out_root", None)
    before = os.path.getsize(src)
    note = ""
    if ACTIONS[action][2] == "images":
        tmp_dir = out + ".part"
        shutil.rmtree(tmp_dir, ignore_errors=True)
        from .pdf_convert import pdf_to_images
        files = pdf_to_images(src, tmp_dir, fmt="png", dpi=int(o.get("dpi", 150)), password=pw)
        if os.path.exists(out):
            raise PdfError(f"{os.path.basename(out)} is already there")
        os.replace(tmp_dir, out)
        outs = [os.path.join(out, os.path.basename(f)) for f in files]
        return {"outputs": outs, "before": before, "after": sum(os.path.getsize(f) for f in outs),
                "note": f"{len(outs)} pictures"}
    part = out + ".part" + EXT[ACTIONS[action][2]]           # (keeps the extension: some writers need it)
    try:
        from . import pdf_tools as pt
        if action == "compress":
            pt.compress(src, part, o.get("level", "balanced"), bool(o.get("grayscale")), password=pw)
        elif action == "protect":
            pt.protect(src, part, open_password=o.get("open_password", ""), owner_password=o.get("owner_password", ""),
                       allow_print=o.get("allow_print", True), allow_copy=o.get("allow_copy", False),
                       allow_edit=o.get("allow_edit", False), password=pw)
        elif action == "unprotect":
            pt.unprotect(src, part, pw)
        elif action == "numbers":
            pt.add_page_numbers(src, part, o.get("where", "bottom-center"), o.get("fmt", "{n}"),
                                int(o.get("start", 1)), float(o.get("size", 10)), bool(o.get("skip_first")),
                                password=pw)
        elif action == "watermark":
            pt.add_watermark(src, part, o.get("text", ""), float(o.get("size", 60)), o.get("color", "#c0392b"),
                             float(o.get("opacity", 0.25)), float(o.get("angle", 45)), password=pw)
        elif action == "rotate":
            pt.rotate_file(src, part, int(o.get("angle", 90)), password=pw)
        elif action == "flatten":
            _f, n = pt.flatten_forms(src, part, password=pw)
            note = f"{n} field{'s' if n != 1 else ''}" if n else "no form fields – copied as it is"
        elif action == "booklet":
            _f, sheets = pt.make_booklet(src, part, o.get("paper", "same"), int(o.get("sheets_per_booklet", 0)),
                                         password=pw)
            note = f"{sheets} sheet{'s' if sheets != 1 else ''}"
        elif action == "sign":
            from .pdf_sign import sign
            page, rect = stamp_place(src, o.get("stamp", "last"), pw)
            r = sign(src, part, o["signer"], page=page, rect=rect, reason=o.get("reason", ""),
                     location=o.get("location", ""), picture=o.get("picture", ""), visible=rect is not None,
                     password=pw)
            if r.get("protection_removed"):
                note = "signed copy without the password (a protected PDF can't stay protected when signed)"
        elif action == "ocr":
            from .ocr import ocr_pdf
            _f, n = ocr_pdf(src, part, o.get("languages") or ["eng"], password=pw,
                            progress=progress, engine=o.get("engine") or "auto")      # (Phase 75)
            note = f"{n} page{'s' if n != 1 else ''} read" if n else "already searchable – copied as it is"
        elif action == "to_word":
            from .pdf_convert import pdf_to_docx
            pdf_to_docx(src, part, password=pw)
        elif action == "to_text":
            from .pdf_convert import pdf_to_text
            pdf_to_text(src, part, password=pw)
        elif action == "to_pdf":
            doc = pt.to_pdf(src)
            try:
                pt.save(doc, part, garbage=3, deflate=True)
            finally:
                doc.close()
        else:
            raise PdfError(f"unknown job {action}")
        if not os.path.exists(part):
            raise PdfError("nothing was made")
        if os.path.exists(out):
            raise PdfError(f"{os.path.basename(out)} is already there")
        os.replace(part, out)
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
    return {"outputs": [out], "before": before, "after": os.path.getsize(out), "note": note}


def leftovers(out_dir: str) -> int:
    """Remove half-made results a stopped batch left (".part" files and folders). Returns how many."""
    n = 0
    for root, dirs, files in os.walk(out_dir):
        for d in list(dirs):
            if d.endswith(".part"):
                shutil.rmtree(os.path.join(root, d), ignore_errors=True)
                dirs.remove(d)
                n += 1
        for f in files:
            if ".part." in f or f.endswith(".part"):
                try:
                    os.remove(os.path.join(root, f))
                    n += 1
                except OSError:
                    pass
    return n


def report_csv(items: list[Item], path: str) -> str:
    import csv
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["File", "Result", "Message", "Size before", "Size after", "Made"])
        for it in items:
            w.writerow([it.rel, it.status, it.message, it.before or "", it.after or "", "; ".join(it.outputs)])
    return path
