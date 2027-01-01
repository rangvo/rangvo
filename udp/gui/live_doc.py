"""The other PDF tools work on what is open in Edit (30 Dec 2026): with the changes that aren't saved yet, and on a photo opened
alone too – nobody has to save first, or to open the file a second time. The document as it is goes to the PDF helper
process as a copy in a temporary folder; `on_open` brings the result back into the open document as one Undo step."""
from __future__ import annotations

import os
import shutil
import tempfile

from .. import pdf_jobs
from .bridge import run_in_thread

# tools whose work goes through `Tool.job` with a "path": they get the open document as it is
FROM_OPEN = {"pagesetup", "stamps", "standards", "compress", "from", "ocr", "protect", "split"}


def is_newer(session) -> bool:
    """What is open differs from the file on disk (or the file isn't a PDF at all)."""
    return session is not None and (session.dirty or not session.is_pdf)


class Copy:
    """The open document as a file for one job: made on the window's thread, written and removed by the job's."""

    def __init__(self, session):
        self.data = session.recovery_copy()
        self.name = os.path.splitext(os.path.basename(session.path))[0] + ".pdf"       # ("{file}" in a header …)

    def run(self, name: str, progress=None, stop=None, take_back: bool = False, **kw):
        """(result, the new document's bytes or None)"""
        folder = tempfile.mkdtemp(prefix="udp_open_")
        try:
            src = os.path.join(folder, self.name)
            with open(src, "wb") as f:
                f.write(self.data)
            if "paths" in kw:
                kw["paths"] = [src, *kw["paths"][1:]]
            else:
                kw["path"] = src
            out = ""
            if take_back:
                back = os.path.join(folder, "back")
                os.mkdir(back)
                if "paths" in kw:
                    kw["out_dir"] = back
                else:
                    kw["out"] = out = os.path.join(back, self.name)
            res = pdf_jobs.run(name, progress=progress, stop=stop, **kw)
            if not take_back:
                return res, None
            if not os.path.isfile(out):
                out = next(os.path.join(back, n) for n in os.listdir(back))
            with open(out, "rb") as f:
                return res, f.read()
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def on_open(ed, session, name: str, kw: dict, done, failed, progress=None, after=None) -> None:
    """A page job on the open document: one Undo step in the editor `ed`. done(result) when it is in."""
    if session is ed.session and ed._pending():
        ed._apply_text()
    copy, version = Copy(session), session.version

    def ok(got):
        res, data = got
        if not any(d["session"] is session for d in ed.docs):
            failed("The PDF was closed meanwhile.")
            return
        if session.version != version:
            failed("The PDF was changed meanwhile – nothing was done. Try again.")
            return
        if session is not ed.session:
            ed.switch_to(next(i for i, d in enumerate(ed.docs) if d["session"] is session))
        if ed.page_change("Changed", lambda: session.change_pages(lambda: session.take(data)),
                          (lambda _o: after()) if after else None):
            done(res)
        else:
            failed("The result couldn't be shown.")
    run_in_thread(lambda: copy.run(name, progress=progress, take_back=True, **kw), ok, failed)
