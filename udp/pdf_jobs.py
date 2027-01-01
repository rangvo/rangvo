"""Runs heavy PDF work (OCR, compression, conversions, merging…) in a separate helper process.

PyMuPDF holds Python's global lock while it works, so a long call in a background *thread* would
freeze the window (one OCR page ≈ 3 s). A helper *process* keeps the app responsive, can be stopped
at once, and a crash there can't take the app down. The helper is this same program started with
`--pdf-job <file>` (or `python -m udp.pdf_jobs <file>` from source); progress and the result come
back through small files in a temporary folder.
"""
from __future__ import annotations

import dataclasses
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

JOBS = {
    "merge": "udp.pdf_tools:merge", "split": "udp.pdf_tools:split", "compress": "udp.pdf_tools:compress",
    "protect": "udp.pdf_tools:protect", "unprotect": "udp.pdf_tools:unprotect", "redact": "udp.pdf_tools:redact",
    "redact_find": "udp.pdf_tools:find_everywhere",   # 30 Dec 2026: scanned pages are read first
    "compare": "udp.pdf_tools:compare", "compare_report": "udp.pdf_tools:compare_report",
    "extract_pages": "udp.pdf_tools:extract_pages",
    "pdf_to_docx": "udp.pdf_convert:pdf_to_docx", "pdf_to_xlsx": "udp.pdf_convert:pdf_to_xlsx",
    "pdf_to_pptx": "udp.pdf_convert:pdf_to_pptx", "pdf_to_images": "udp.pdf_convert:pdf_to_images",
    "pdf_to_text": "udp.pdf_convert:pdf_to_text", "images_to_pdf": "udp.pdf_convert:images_to_pdf",
    "web_to_pdf": "udp.pdf_convert:web_to_pdf", "office_to_pdf": "udp.pdf_convert:office_to_pdf",
    "any_to_pdf": "udp.pdf_jobs:any_to_pdf_protected",
    "ocr_pdf": "udp.ocr:ocr_pdf", "ocr_to_docx": "udp.ocr:ocr_to_docx",
    "scan_to_docx": "udp.pdf_convert:scan_to_docx",   # Phase 133: … that keeps a decorated page's look
    "ocr_text": "udp.pdf_jobs:ocr_text_file",
    "selftest": "udp.pdf_jobs:selftest_job",
    "hw_read": "udp.handwriting:read", "hw_write": "udp.handwriting:write",
    "scan_read": "udp.scan_edit:recognise",
    "picture_read": "udp.pic_table:read_in_place",    # Phase 143: … of one picture (a screenshot's table: its lines left out)
    "picture_table": "udp.pic_table:read",            # Phase 143: a picture's table, cell by cell
    "scan_part": "udp.scan_edit:read_part",           # Phase 129: a part of a scanned page, next to the others
    "scan_curves": "udp.scan_edit:read_curves",       # Phase 133A: the texts on stamps, seals and ribbons, beside it
    "first_page": "udp.thumbs:first_page",            # Phase 31: the front page of a file found online
    "upright": "udp.docscan:upright_job",             # Phase 33: which way up a scanned page is (reads it)
    "ebook_convert": "udp.ebook_convert:convert",     # Phase 44: e-book format converter
    # Phase 65: PDF extras
    "batch_one": "udp.pdf_batch:process_one", "sequence_one": "udp.pdf_sequence:run_one",     # (Phase 112)
    "booklet": "udp.pdf_tools:make_booklet",
    "page_numbers": "udp.pdf_tools:add_page_numbers", "watermark": "udp.pdf_tools:add_watermark",
    "fill_form": "udp.pdf_forms:fill", "fill_table": "udp.pdf_forms:fill_from_table",
    "sign": "udp.pdf_sign:sign", "verify": "udp.pdf_sign:verify",
    # Phase 74: engines downloaded and unpacked, speech to text – away from the window
    "engine_install": "udp.engines:install_job", "transcribe": "udp.vsmart:transcribe_job",
    # Phase 79: page tools and standards
    "crop_pages": "udp.pdf_pages:crop_pages", "uncrop_pages": "udp.pdf_pages:uncrop_pages",
    "crop_open": "udp.page_crop:crop_file", "resize_pages": "udp.pdf_pages:resize_pages", "page_labels": "udp.pdf_pages:set_page_labels",
    "headers_footers": "udp.pdf_pages:headers_footers", "bates_files": "udp.pdf_pages:bates_files",
    "image_watermark": "udp.pdf_pages:image_watermark", "background": "udp.pdf_pages:background",
    "space_report": "udp.pdf_pages:space_report", "pdf_to_html": "udp.pdf_pages:pdf_to_html",
    "pdf_to_rtf": "udp.pdf_pages:pdf_to_rtf", "make_pdfa": "udp.pdf_pages:make_pdfa",
    "pdfa_check": "udp.pdf_pages:pdfa_check", "a11y_check": "udp.pdf_pages:a11y_check",
    "a11y_fix": "udp.pdf_pages:a11y_fix", "web_capture": "udp.pdf_pages:web_capture",
    "photo_enhance": "udp.photo_enhance:job",         # Phase 113: the photo enhancer's AI (once per photo)
    "print_pages": "udp.print_render:job",            # Phase 131: the pages' pictures while the printer is fed
    "save_pdf": "udp.pdf_jobs:save_copy",             # Phase 131: a big PDF written away from the window
    "as_pdf": "udp.pdf_tools:as_pdf",                 # Phase 140: an e-book, a picture … made a PDF for the editor
}
WITH_PROGRESS = {"merge", "crop_open", "ocr_pdf", "ocr_to_docx", "hw_read", "scan_read", "ebook_convert", "batch_one",
                 "fill_table", "engine_install", "transcribe", "bates_files", "web_capture",
                 "pdf_to_docx", "scan_to_docx", "ocr_text", "sequence_one", "photo_enhance", "redact_find"}   # (Phase 101: page by page)
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class JobError(Exception):
    pass


# ------------------------------------------------------------------ (de)serialising
def _enc(o):
    from .pdf_tools import Change, Comparison, Mark
    if isinstance(o, Comparison):
        return {"__cmp__": dataclasses.asdict(o)}
    if isinstance(o, Mark):
        return {"__mark__": [o.page, list(o.rect), o.text]}
    if isinstance(o, Change):
        return dataclasses.asdict(o)
    if dataclasses.is_dataclass(o) and o.__class__.__name__ == "SigCheck":        # (Phase 65)
        return {"__sig__": dataclasses.asdict(o)}
    if isinstance(o, dict):
        return {k: _enc(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_enc(v) for v in o]
    return o


def _dec(o):
    from .pdf_tools import Change, Comparison, Mark
    if isinstance(o, dict):
        if "__cmp__" in o:
            d = dict(o["__cmp__"])
            d["changes"] = [Change(**c) for c in d.get("changes", [])]
            return Comparison(**d)
        if "__mark__" in o:
            p, r, t = o["__mark__"]
            return Mark(p, tuple(r), t)
        if "__sig__" in o:
            from .pdf_sign import SigCheck
            return SigCheck(**o["__sig__"])
        return {k: _dec(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_dec(v) for v in o]
    return o


def save_copy(source: str, out: str, subset: bool = False, garbage: int = 3) -> str:
    """Phase 131: `source` (a copy of the PDF as it is now; removed once read) written to `out`, the way the app saves
    (duplicates kept once; subset: only the letters used of fonts that edits added)."""
    import pymupdf as fitz

    from .pdf_tools import save
    with open(source, "rb") as f:
        data = f.read()
    os.remove(source)
    doc = fitz.open("pdf", data)
    if subset:
        try:
            doc.subset_fonts()
        except Exception:  # noqa: BLE001 – (an odd font: saved with the whole font)
            doc = fitz.open("pdf", data)
    save(doc, out, garbage=garbage, deflate=True)
    return out


# ------------------------------------------------------------------ parent side
def helper_command(spec: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--pdf-job", spec]
    return [sys.executable, "-m", "udp.pdf_jobs", spec]


_KEY_ENV = "UDP_JOB_API_KEY"


def run(job: str, progress=None, stop=None, timeout: float | None = None, memory_mb: int = 0, **kwargs):
    """Run a job in the helper process and return its result. progress(fraction) is called while it
    works; setting the `stop` event ends it at once (InterruptedError). memory_mb > 0 caps the helper's memory
    (Phase 31: files from the internet), so a hostile file can't eat the PC's memory either."""
    from .pdf_tools import PdfError
    from .tools import app_root
    if job not in JOBS:
        raise JobError(f"unknown job {job}")
    secret = kwargs.pop("api_key", None)          # a key never goes into the job file – only to the child's env
    tmp = tempfile.mkdtemp(prefix="udp_job_")
    spec = os.path.join(tmp, "job.json")
    prog_file = os.path.join(tmp, "progress.txt")
    result_file = os.path.join(tmp, "result.json")
    with open(spec, "w", encoding="utf-8") as f:
        json.dump({"job": job, "kwargs": _enc(kwargs), "progress": prog_file, "result": result_file}, f)
    env = dict(os.environ)
    root = str(app_root())
    env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
    env.pop(_KEY_ENV, None)
    if secret:
        env[_KEY_ENV] = secret
    err_path = os.path.join(tmp, "errors.txt")
    started = time.monotonic()
    try:
        with open(err_path, "wb") as err:
            from .tools import popen
            proc = popen(helper_command(spec), cwd=root, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=err, creationflags=NO_WINDOW,
                         preexec_fn=_rlimit(memory_mb) if memory_mb and os.name != "nt" else None)
            tree = _KillTree(proc, memory_mb)
            pos = 0
            while True:
                if stop is not None and stop.is_set():
                    tree.kill(proc)
                    proc.wait()
                    tree.close()
                    raise InterruptedError("Stopped")
                if timeout and time.monotonic() - started > timeout:
                    tree.kill(proc)
                    proc.wait()
                    tree.close()
                    raise PdfError("This took too long and was stopped")
                done = proc.poll() is not None
                if progress and os.path.exists(prog_file):
                    with open(prog_file, "rb") as pf:
                        pf.seek(pos)
                        chunk = pf.read()
                        pos += len(chunk)
                    lines = [ln for ln in chunk.decode("utf-8", "replace").splitlines() if ln.strip()]
                    if lines:
                        frac, _bar, label = lines[-1].partition("|")
                        try:
                            value = float(frac)
                        except ValueError:
                            value = None
                        if value is not None:
                            if label:
                                try:
                                    progress(value, label)        # (Phase 101: "page 3 of 17")
                                except TypeError:
                                    progress(value)
                            else:
                                progress(value)
                if done:
                    tree.close()
                    break
                time.sleep(0.12)
        if not os.path.exists(result_file):
            detail = ""
            try:
                detail = open(err_path, encoding="utf-8", errors="replace").read().strip().splitlines()[-1]
            except (OSError, IndexError):
                pass
            raise PdfError("The PDF helper stopped unexpectedly" + (f": {detail}" if detail else ""))
        with open(result_file, encoding="utf-8") as f:
            res = json.load(f)
        if "error" in res:
            if res.get("type") == "InterruptedError":
                raise InterruptedError(res["error"])
            raise PdfError(res["error"])
        return _dec(res["ok"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class Started:
    """Phase 129: a job started without waiting – the parts of one page read at the same time. `result()` waits for it;
    `drop()` ends it. Used inside a helper process: stopping that one stops these too (`_KillTree`)."""

    def __init__(self, job: str, **kwargs):
        from .tools import app_root, popen
        self.tmp = tempfile.mkdtemp(prefix="udp_job_")
        self.proc = None
        try:
            spec = os.path.join(self.tmp, "job.json")
            with open(spec, "w", encoding="utf-8") as f:
                json.dump({"job": job, "kwargs": _enc(kwargs), "progress": "", "result": ""}, f)
            env = dict(os.environ)
            root = str(app_root())
            env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
            env.pop(_KEY_ENV, None)
            self.proc = popen(helper_command(spec), cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        except BaseException:
            self.drop()
            raise

    def result(self, stop=None, timeout: float = 120.0):
        end = time.monotonic() + timeout
        try:
            while self.proc.poll() is None:
                if stop is not None and stop.is_set():
                    raise InterruptedError("Stopped")
                if time.monotonic() > end:
                    raise JobError("a part of the page took too long")
                time.sleep(0.02)
            with open(os.path.join(self.tmp, "result.json"), encoding="utf-8") as f:
                res = json.load(f)
            if "error" in res:
                raise JobError(res["error"])
            return _dec(res["ok"])
        finally:
            self.drop()

    def drop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)


# ------------------------------------------------------------------ child side
def child(spec_path: str) -> int:
    result_path = os.path.join(os.path.dirname(os.path.abspath(spec_path)), "result.json")
    out: dict
    try:
        with open(spec_path, encoding="utf-8") as f:
            spec = json.load(f)
        os.remove(spec_path)                         # it may hold passwords / redaction terms: gone at once
        job = spec["job"]
        mod, name = JOBS[job].split(":")
        func = getattr(importlib.import_module(mod), name)
        kwargs = _dec(spec["kwargs"])
        if os.environ.get(_KEY_ENV):
            kwargs["api_key"] = os.environ.pop(_KEY_ENV)
        if job in WITH_PROGRESS:
            def report(frac, label: str = "", _path=spec["progress"]):
                # Phase 101: a fraction, and optionally what is being done ("page 3 of 17") after a "|"
                label = str(label or "").replace("\n", " ").replace("|", "/")[:80]
                with open(_path, "a", encoding="utf-8", newline="\n") as pf:
                    pf.write(f"{float(frac):.4f}" + (f"|{label}" if label else "") + "\n")
            kwargs["progress"] = report
        out = {"ok": _enc(func(**kwargs))}
    except FileNotFoundError as e:
        out = {"error": f"Can't find {os.path.basename(e.filename or '') or 'the file'}", "type": "PdfError"}
    except PermissionError as e:
        out = {"error": f"Can't write {os.path.basename(e.filename or '') or 'the file'} – is it open in another "
                        "program?", "type": "PdfError"}
    except BaseException as e:  # noqa: BLE001  (report everything to the app)
        out = {"error": str(e) or e.__class__.__name__, "type": e.__class__.__name__}
    write_result(result_path, out)
    return 0


def write_result(path: str, out: dict) -> None:
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f)
    os.replace(tmp, path)


def _rlimit(memory_mb: int):
    def limit():                                     # (Linux / macOS, where the tests run)
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (memory_mb * 2 ** 20, memory_mb * 2 ** 20))
    return limit


class _KillTree:
    """Windows: the helper and everything it starts (Edge, LibreOffice, Word…) sit in a job object that
    ends them all when stopped – or when the app itself closes or crashes. No orphans."""

    def __init__(self, proc: subprocess.Popen, memory_mb: int = 0):
        self.job = None
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE

            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class IO(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

            class EXTENDED(ctypes.Structure):
                _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]
            job = k32.CreateJobObjectW(None, None)
            info = EXTENDED()
            info.Basic.LimitFlags = 0x2000               # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if memory_mb:
                info.Basic.LimitFlags |= 0x100           # JOB_OBJECT_LIMIT_PROCESS_MEMORY
                info.ProcessMemoryLimit = memory_mb * 2 ** 20
            k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
            if k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(int(proc._handle))):
                self.job, self.k32 = job, k32
            else:
                k32.CloseHandle(wintypes.HANDLE(job))
        except Exception:  # noqa: BLE001
            self.job = None

    def kill(self, proc: subprocess.Popen) -> None:
        if self.job:
            from ctypes import wintypes
            self.k32.TerminateJobObject(wintypes.HANDLE(self.job), 1)
        else:
            proc.kill()

    def close(self) -> None:
        if self.job:
            from ctypes import wintypes
            self.k32.CloseHandle(wintypes.HANDLE(self.job))
            self.job = None


# ------------------------------------------------------------------ composite jobs
def any_to_pdf_protected(items: list[str], out: str, page_size: str = "fit", open_password: str = "",
                         lock: bool = False) -> str:
    from .pdf_convert import any_to_pdf
    from .pdf_tools import protect
    made = any_to_pdf(items, out, page_size)
    if open_password or lock:
        plain = made + ".plain.pdf"
        os.replace(made, plain)
        try:
            protect(plain, made, open_password=open_password, allow_copy=not lock, allow_edit=not lock)
        finally:
            os.remove(plain)
    return made


def ocr_text_file(path: str, out: str, languages: list[str], pages: str = "", password: str = "",
                  engine: str = "tesseract", progress=None) -> str:
    from .ocr import ocr_text
    text = ocr_text(path, languages, pages=pages, password=password, engine=engine, progress=progress)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    return out


def selftest_job(out: str) -> str:
    """Used by --selftest: proves the helper process starts and PyMuPDF works inside it."""
    import pymupdf
    d = pymupdf.open()
    d.new_page().insert_text((72, 72), "helper ok")
    d.save(out)
    return out


if __name__ == "__main__":
    sys.exit(child(sys.argv[1]))
