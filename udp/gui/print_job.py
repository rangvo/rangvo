"""Phase 131 – printing that leaves the window live.

* The pages are drawn by the PDF helper process (`Helper`) – MuPDF is not thread-safe and keeps Python's lock. eBooks
  and protected PDFs are drawn here, a page at a time (`Local`): no unprotected copy of them is ever written to disk.
* The printer is fed by a thread of its own (`_Job`), through `qt_release`, so a driver that takes half a minute
  doesn't hold the window (21 Dec: 28 s twice on a Canon LBP6030w).
* While pages are being sent a small window shows "page 3 of 12" with **Stop**. When the last page is with the driver it
  closes, and the driver finishes behind you. Closing Rangvo meanwhile waits for it (`wait_all`)."""
from __future__ import annotations

import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time

import pymupdf as fitz
from PySide6.QtCore import QEventLoop, QRectF, Qt, QTimer
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from .. import print_render
from . import qt_release

SLOW_PREVIEW_S = 1.5               # a preview that would take longer than this is drawn by the helper
WAIT = object()                    # the next picture isn't drawn yet
END = object()


def image_of(t: dict) -> QImage:
    fmt = QImage.Format_Grayscale8 if t["n"] == 1 else QImage.Format_RGB888
    return QImage(t["samples"], t["pw"], t["ph"], t["stride"], fmt).copy()


def may_use_helper(doc: fitz.Document) -> bool:
    """A PDF with no password: the helper may be given a copy of it."""
    try:
        return bool(doc.is_pdf) and not doc.needs_pass and not (doc.metadata or {}).get("encryption") \
            and not getattr(doc, "_udp_protection", None)
    except Exception:  # noqa: BLE001
        return False


class Local:
    """Pictures drawn here, one at a time. items: [index, page, ax, ay, aw, ah]; how: tiles()'s other arguments."""

    def __init__(self, doc, items, how):
        self.doc, self.items, self.how = doc, list(items), how
        self.done_pages = 0
        self._gen = self._make()

    def _make(self):
        for index, pno, *area in self.items:
            if getattr(self.doc, "is_closed", False):
                raise RuntimeError("the document was closed while it was printing")
            first = True
            for t in print_render.tiles(self.doc[pno], area, **self.how):
                yield index, first, t
                first = False
            self.done_pages += 1

    def next(self):
        got = next(self._gen, None)
        if got is None:
            return END
        index, first, t = got
        return index, first, t["x"], t["y"], t["w"], t["h"], image_of(t)

    def close(self):
        self._gen.close()


class Ready:
    """Pictures already drawn (the preview)."""

    def __init__(self, got: list):
        self.got = iter(got)

    def next(self):
        return next(self.got, END)


class Helper:
    """Pictures drawn by the helper process, handed over as files in a temporary folder."""

    def __init__(self, doc, items, how):
        from .. import pdf_edit, pdf_jobs
        self.folder = tempfile.mkdtemp(prefix="udp_print_")
        self.stop = threading.Event()
        self.failed: BaseException | None = None
        self.k = 0
        with open(os.path.join(self.folder, "source.pdf"), "wb") as f:
            f.write(pdf_edit.file_bytes(doc))

        def work():
            try:
                pdf_jobs.run("print_pages", stop=self.stop, folder=self.folder, items=[list(i) for i in items],
                             **dict(how, sheet=list(how["sheet"])))
            except InterruptedError:
                pass
            except BaseException as e:  # noqa: BLE001 – (said by next(), in the window's thread)
                self.failed = e
        self.thread = threading.Thread(target=work, name="print-pages", daemon=True)
        self.thread.start()

    def next(self):
        path = print_render.tile_path(self.folder, self.k)
        alive = self.thread.is_alive()           # (read first: the last file may appear just before it ends)
        try:
            with open(path, "rb") as f:
                head = json.loads(f.readline())
                samples = f.read()
        except FileNotFoundError:
            if self.failed is not None:
                raise RuntimeError(f"a page couldn't be drawn: {self.failed}") from None
            if not alive and not os.path.exists(path):
                raise RuntimeError("the page drawing stopped unexpectedly") from None
            return WAIT
        except PermissionError:                  # (Windows: an antivirus is looking at the new file)
            return WAIT
        try:
            os.remove(path)
        except PermissionError:
            return WAIT
        self.k += 1
        if head.get("end"):
            return END
        head["samples"] = samples
        return head["i"], head["first"], head["x"], head["y"], head["w"], head["h"], image_of(head)

    def close(self):
        self.stop.set()
        self.thread.join(15)
        shutil.rmtree(self.folder, ignore_errors=True)


class _Job:
    """The printer's thread. It takes (side, page number in order, x, y, w, h, QImage) from `inbox`."""

    def __init__(self, printer, sides: int):
        self.printer, self.sides = printer, sides
        self.painter = QPainter()
        self.inbox: queue.Queue = queue.Queue(maxsize=2)
        self.cancel = threading.Event()
        self.started = False
        self.sending = True                  # False once every page is with the driver (or it failed)
        self.drawn = 0
        self.error = ""
        self.source = None
        self.in_send = True                  # send() is still looking after it
        self.said = False                    # a failure was already told to the user
        self.thread = threading.Thread(target=self.run, name="printer", daemon=True)

    def run(self):
        ole = None
        if sys.platform == "win32":          # (some drivers need it on the thread that prints)
            import ctypes
            ole = ctypes.windll.ole32
            ole.CoInitialize(None)
        try:
            if not qt_release.begin(self.painter, self.printer):
                self.error = "the printer didn't start (cancelled, or it isn't ready)"
                return
            self.started = True
            self._feed()
        except Exception as e:  # noqa: BLE001 – (said in the window's thread)
            self.error = str(e) or e.__class__.__name__
        finally:
            try:
                if self.cancel.is_set() and self.started:
                    self.printer.abort()
                self.sending = False
                if self.painter.isActive() and not qt_release.end(self.painter) and not self.cancel.is_set():
                    self.error = self.error or "the printer reported a problem at the end of the job"
            finally:
                self.sending = False
                if ole is not None:
                    ole.CoUninitialize()

    def _turn_to(self, at: int, side: int) -> int:
        while at < side and not self.cancel.is_set():
            if not qt_release.new_page(self.printer):
                raise RuntimeError("the printer didn't take the next page")
            at += 1
        return at

    def _feed(self):
        at = 0
        while not self.cancel.is_set():
            try:
                item = self.inbox.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is END:
                self._turn_to(at, self.sides - 1)        # (trailing blank sides: a booklet's last back)
                return
            side, number, x, y, w, h, image = item
            at = self._turn_to(at, side)
            if self.cancel.is_set():
                return
            qt_release.draw_image(self.painter, QRectF(x, y, w, h), image)
            self.drawn = max(self.drawn, number)


_running: list[_Job] = []
_watch: QTimer | None = None


def busy() -> bool:
    return any(j.thread.is_alive() for j in _running)


def wait_all(seconds: float = 300.0) -> None:
    """Called when Rangvo closes: let the driver finish what it was given."""
    end = time.monotonic() + seconds
    for j in _running:
        j.thread.join(max(0.0, end - time.monotonic()))


def _tidy() -> None:
    for j in list(_running):
        if j.thread.is_alive() or j.in_send:
            continue
        _running.remove(j)
        if j.source is not None and not j.cancel.is_set():
            j.source.close()
        if j.error and not j.cancel.is_set() and not j.said:
            QMessageBox.warning(QApplication.activeWindow(), "Print", f"Printing didn't finish: {j.error}.")
    if not _running and _watch is not None:
        _watch.stop()


def prepare(parent, doc: fitz.Document, items: list, how: dict) -> Ready:
    """The preview's pictures, drawn before its painter starts (Qt's preview must not get events while it is being
    painted). A preview that takes a moment shows its progress with Stop; heavy PDF pages go to the helper."""
    got: list = []
    source = Local(doc, items, how)
    dlg = None
    start = time.monotonic()
    pos = 0
    try:
        while True:
            item = source.next()
            if item is END:
                break
            spent = time.monotonic() - start
            if item is WAIT:
                time.sleep(0.01)
            else:
                index, first = item[0], item[1]
                if first and index and isinstance(source, Local) and may_use_helper(doc) and \
                        spent / index * (len(items) - index) > SLOW_PREVIEW_S:
                    source.close()
                    source = Helper(doc, items[index:], how)
                    continue                          # (this page is drawn again, by the helper)
                got.append(item)
                pos = index
            if dlg is None and spent > 0.4 and len(items) > 1:
                dlg = QProgressDialog("Preparing the preview…", "Stop",
                                      0, len(items), QApplication.activeModalWidget() or parent)
                dlg.setWindowTitle("Print")
                dlg.setWindowModality(Qt.WindowModal)
                dlg.setAutoClose(False)
                dlg.setAutoReset(False)
                dlg.setMinimumDuration(0)
                dlg.show()
            if dlg is not None:
                dlg.setLabelText(f"Preparing the preview – page {min(len(items), pos + 1)} of {len(items)}…")
                dlg.setValue(pos)
                QApplication.processEvents(QEventLoop.AllEvents, 30)
                if dlg.wasCanceled():                 # (the rest stays blank here; printing still prints it)
                    break
    finally:
        if dlg is not None:
            dlg.hide()
            dlg.deleteLater()
        source.close()
    return Ready(got)


def send(parent, printer, doc: fitz.Document, items: list, how: dict, sides: int, sheet_of: list) -> int:
    """Print. items: [index, page, ax, ay, aw, ah] in printing order; sheet_of[index] = the printed side it is on;
    how: print_render.tiles()'s arguments. Returns how many pages were handed to the printer."""
    global _watch
    parent = QApplication.activeModalWidget() or parent        # (from the preview: above it, so Stop can be clicked)
    job = _Job(printer, sides)
    total = len(items)
    number = {it[0]: n for n, it in enumerate(items, 1)}
    name = printer.printerName() or "the printer"
    dlg = QProgressDialog(f"Starting {name}…", "Stop", 0, total, parent)
    dlg.setWindowTitle("Print")
    dlg.setWindowModality(Qt.WindowModal)
    dlg.setAutoClose(False)
    dlg.setAutoReset(False)
    dlg.setMinimumDuration(0)
    dlg.setMinimumWidth(360)
    dlg.setValue(0)
    dlg.show()
    source = None
    try:
        source = (Helper if may_use_helper(doc) else Local)(doc, items, how)
        job.source = source
        _running.append(job)
        if _watch is None:
            _watch = QTimer(QApplication.instance())
            _watch.setInterval(500)
            _watch.timeout.connect(_tidy)
        job.thread.start()
        _watch.start()
        pending, fed, shown = None, False, -1
        while job.sending and job.thread.is_alive():
            if pending is None and not fed and job.started:
                got = source.next()
                if got is END:
                    pending, fed = END, True
                elif got is not WAIT:
                    index, _first, x, y, w, h, image = got
                    pending = (sheet_of[index], number[index], x, y, w, h, image)
            if pending is not None:
                try:
                    job.inbox.put_nowait(pending)
                    pending = None
                except queue.Full:
                    pass
            if job.started and job.drawn != shown:
                shown = job.drawn
                dlg.setLabelText(f"Sending page {min(total, shown + 1)} of {total} to {name}…")
                dlg.setValue(shown)
            QApplication.processEvents(QEventLoop.AllEvents, 30)
            if dlg.wasCanceled():
                job.cancel.set()
                break
            time.sleep(0.005)
    except Exception as e:  # noqa: BLE001
        job.error = job.error or str(e) or e.__class__.__name__
        job.cancel.set()
    finally:
        dlg.hide()
        dlg.deleteLater()
    if job.cancel.is_set() and source is not None:
        source.close()                                  # (stop the drawing at once)
    job.said, job.in_send = bool(job.error), False      # (a failure after this is told by _tidy)
    if job.error:
        QMessageBox.warning(parent, "Print", f"Nothing more was printed: {job.error}." if job.drawn else
                            f"Nothing was printed: {job.error}.")
    return job.drawn
