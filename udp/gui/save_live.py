"""Phase 131 – saving a big PDF without holding the window.

The PDF is handed to the helper process (MuPDF is not thread-safe and keeps Python's lock), which writes it next to the
target and only then replaces the target – Cancel or a failure leaves the file as it was. A small PDF, and a protected
one (no unprotected copy of it is ever written to disk), is saved here as before."""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import QApplication, QProgressDialog

from .. import pdf_edit, pdf_jobs
from ..pdf_tools import PdfError
from . import print_job

HEAVY_BYTES = 8_000_000        # from this size, or …
HEAVY_PAGES = 80               # … this many pages, the helper writes the file


def writer(parent, name: str = "PDF"):
    """For EditSession.save_as / pdf_review.save: f(doc, target, subset, garbage) -> True when it wrote the file,
    False when it is small or protected (the caller writes it)."""

    def write(doc, target: str, subset: bool, garbage: int) -> bool:
        if not print_job.may_use_helper(doc):
            return False
        data = pdf_edit.file_bytes(doc)
        if len(data) < HEAVY_BYTES and doc.page_count < HEAVY_PAGES:
            return False
        _write_live(parent, name, data, target, subset, garbage)
        return True
    return write


def _write_live(parent, name: str, data: bytes, target: str, subset: bool, garbage: int) -> None:
    folder = tempfile.mkdtemp(prefix="udp_save_")
    part = target + ".udp.part"
    stop = threading.Event()
    failed: list[BaseException] = []
    dlg = None
    try:
        source = os.path.join(folder, "source.pdf")
        with open(source, "wb") as f:
            f.write(data)

        def work():
            try:
                pdf_jobs.run("save_pdf", stop=stop, source=source, out=part, subset=subset, garbage=garbage)
            except BaseException as e:  # noqa: BLE001 – (raised below, in the window's thread)
                failed.append(e)
        thread = threading.Thread(target=work, name="save-pdf", daemon=True)
        thread.start()
        start = time.monotonic()
        while thread.is_alive():
            if dlg is None and time.monotonic() - start > 0.3:
                dlg = QProgressDialog(f"Saving {name}…", "Cancel", 0, 0,
                                      QApplication.activeModalWidget() or parent)
                dlg.setWindowTitle("Save")
                dlg.setWindowModality(Qt.WindowModal)
                dlg.setMinimumDuration(0)
                dlg.setMinimumWidth(320)
                dlg.show()
            # (nothing may be edited while it is being written: clicks and keys wait until the dialog is up)
            QApplication.processEvents(QEventLoop.AllEvents if dlg is not None else
                                       QEventLoop.ExcludeUserInputEvents, 30)
            if dlg is not None and dlg.wasCanceled():
                stop.set()
            time.sleep(0.01)
        if failed:
            if isinstance(failed[0], InterruptedError):
                raise PdfError("you cancelled it – the file is as it was")
            raise failed[0]
        os.replace(part, target)
    finally:
        stop.set()
        if dlg is not None:
            dlg.hide()
            dlg.deleteLater()
        shutil.rmtree(folder, ignore_errors=True)
        try:
            os.remove(part)
        except OSError:
            pass
