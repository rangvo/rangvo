"""Phase 131 – printing and very large PDFs: the window stays live."""
from __future__ import annotations

import threading
import time

import pymupdf as fitz
import pytest
from PySide6.QtCore import QPoint, QRectF, QTimer
from PySide6.QtGui import QImage, QPageSize, QPainter
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import QApplication

from udp import print_render
from udp.gui import print_job, printing, qt_release

from .test_phase34 import app, pump, wait  # noqa: F401


def _doc(n=4, size=(595, 842), password=None):
    d = fitz.open()
    for i in range(n):
        p = d.new_page(width=size[0], height=size[1])
        p.draw_rect(fitz.Rect(20, 20, 120, 80), color=(0, 0, 0), fill=(0, 0, 0))   # a black mark top left
        p.insert_text((200, 300), f"Page {i + 1}", fontsize=40)
    if password:
        data = d.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw="o" + password)
        d = fitz.open("pdf", data)
        d.authenticate(password)
    return d


def _printer(path, page=QPageSize.A4) -> QPrinter:
    p = QPrinter(QPrinter.HighResolution)
    p.setOutputFormat(QPrinter.PdfFormat)
    p.setOutputFileName(str(path))
    p.setPageSize(QPageSize(page))
    return p


def _send(printer, doc, pages, colour="colour", **kw):
    items, sheet_of, sides, how = printing.layout(printer, pages, "fit", colour, **kw)
    return print_job.send(None, printer, doc, items, how, sides, sheet_of)


def _finish(app):  # noqa: F811
    assert wait(app, lambda: not print_job.busy(), 60)
    print_job._tidy()


def _dark(page: fitz.Page, where: fitz.Rect) -> bool:
    px = page.get_pixmap(clip=where, colorspace=fitz.csGRAY)
    return sum(px.samples) / len(px.samples) < 100


# ------------------------------------------------------------------ the window stays live
def test_the_four_printer_calls_are_found(app):  # noqa: F811
    assert qt_release.available()                 # (on his PC: the names in his Qt6Gui.dll / Qt6PrintSupport.dll)


def test_window_stays_live_while_qt_draws(app, tmp_path):  # noqa: F811
    """A picture that takes the PDF engine a while: the main thread must keep running meanwhile."""
    import os
    side = 7000
    noise = os.urandom(side * side * 3)                        # (noise: slow to compress)
    image = QImage(noise, side, side, side * 3, QImage.Format_RGB888).copy()
    printer = _printer(tmp_path / "live.pdf")
    painter = QPainter()
    assert qt_release.begin(painter, printer)
    took = []

    def work():
        t = time.monotonic()
        qt_release.draw_image(painter, QRectF(0, 0, 2000, 2000), image)
        assert qt_release.new_page(printer)
        took.append(time.monotonic() - t)
    th = threading.Thread(target=work)
    th.start()
    worst, last = 0.0, time.monotonic()
    while th.is_alive():
        time.sleep(0.01)
        now = time.monotonic()
        worst, last = max(worst, now - last), now
    th.join()
    assert qt_release.end(painter) and not painter.isActive()
    assert took and took[0] > 0.4, "the test picture was drawn too quickly to prove anything"
    assert worst < 0.25, f"the window would have stood still for {worst:.2f} s"
    out = fitz.open(tmp_path / "live.pdf")
    assert out.page_count == 2 and out[0].get_images()


def test_a_slow_driver_at_the_end_does_not_hold_print(app, tmp_path, monkeypatch):  # noqa: F811
    """The last step is the slow one (21 Dec: 28 s): print returns, the driver finishes behind."""
    real = print_job.qt_release.end
    monkeypatch.setattr(print_job.qt_release, "end", lambda painter: time.sleep(4) or real(painter))
    t = time.monotonic()
    assert _send(_printer(tmp_path / "o.pdf"), _doc(3), [0, 1, 2]) == 3
    assert time.monotonic() - t < 3.5, "print should return while the driver is still finishing"
    assert print_job.busy()
    print_job.wait_all(30)                                       # (what closing Rangvo does)
    assert not print_job.busy()
    print_job._tidy()
    assert fitz.open(tmp_path / "o.pdf").page_count == 3


# ------------------------------------------------------------------ what comes out
def test_send_prints_every_page_in_order(app, tmp_path):  # noqa: F811
    out = tmp_path / "o.pdf"
    d = _doc(5)
    assert _send(_printer(out), d, [4, 2, 0]) == 3
    d.close()                                                   # (the caller closes its document at once)
    _finish(app)
    got = fitz.open(out)
    assert got.page_count == 3
    for page in got:
        assert page.get_images()
        r = page.rect
        assert _dark(page, fitz.Rect(30, 30, 80, 60) & r)       # the mark is where it was: top left
        assert not _dark(page, fitz.Rect(r.x1 - 90, 30, r.x1 - 40, 60))


def test_two_per_sheet_and_booklet_blank_sides(app, tmp_path):  # noqa: F811
    out = tmp_path / "o.pdf"
    p = _printer(out)
    printing.booklet_printer(p, "both")
    assert _send(p, _doc(5), list(range(5)), per_sheet="booklet") == 5
    _finish(app)
    assert fitz.open(out).page_count == 4                       # 5 pages → 2 sheets → 4 sides


def test_ebook_or_locked_pdf_is_drawn_here_and_nothing_is_written(app, tmp_path, monkeypatch):  # noqa: F811
    d = _doc(3, password="pw")
    assert not print_job.may_use_helper(d)

    def never(*a, **k):
        raise AssertionError("a protected PDF must not be copied for the helper")
    monkeypatch.setattr(print_job, "Helper", never)
    out = tmp_path / "o.pdf"
    assert _send(_printer(out), d, [0, 1, 2]) == 3
    _finish(app)
    assert fitz.open(out).page_count == 3 and d.metadata.get("encryption")      # and the PDF stays protected


def test_stop(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QProgressDialog
    seen = []
    monkeypatch.setattr(QProgressDialog, "wasCanceled", lambda self: seen.append(1) or len(seen) > 3)
    n = _send(_printer(tmp_path / "o.pdf"), _doc(60), list(range(60)))
    assert n < 60
    _finish(app)


def test_a_printer_that_will_not_start_says_so(app, tmp_path, monkeypatch):  # noqa: F811
    said = []
    monkeypatch.setattr(print_job.QMessageBox, "warning", lambda *a: said.append(a[-1]))
    monkeypatch.setattr(print_job.qt_release, "begin", lambda painter, printer: False)
    assert _send(_printer(tmp_path / "o.pdf"), _doc(2), [0, 1]) == 0
    _finish(app)
    assert said and "Nothing was printed" in said[0] and len(said) == 1


def test_print_window_uses_the_live_way_for_a_printer(app, tmp_path, monkeypatch):  # noqa: F811
    """Ctrl+P → the preview → Print: a real printer goes through print_job.send."""
    got = []
    monkeypatch.setattr(print_job, "send", lambda parent, p, doc, items, how, sides, sheet_of:
                        got.append(([i[1] for i in items], how["gray"])) or len(items))
    monkeypatch.setattr(printing, "black_only", lambda p: True)
    printer = _printer(tmp_path / "o.pdf")
    monkeypatch.setattr(QPrinter, "outputFormat", lambda self: QPrinter.NativeFormat)

    class Preview:
        def __init__(self, paint):
            self.paint = paint

        def exec(self):
            self.paint(printer)
    monkeypatch.setattr(printing, "make_preview", lambda parent, p, title, state, paint, *a: Preview(paint))
    assert printing.print_document(None, _doc(3), 0, "t", printer=printer) == 3
    assert got == [([0, 1, 2], True)]                            # a black-only printer gets grey pictures


# ------------------------------------------------------------------ very large pages
def test_a_huge_page_on_a4_is_drawn_at_the_papers_size(app):  # noqa: F811
    d = _doc(1, size=(2384, 3370))                               # A0
    sheet = (2480, 3508)                                         # A4 at 300 dpi
    got = list(print_render.tiles(d[0], (0, 0, *sheet), sheet, 300, "fit", 1, 1.0, False))
    assert len(got) == 1 and got[0]["pw"] <= 2481 and got[0]["ph"] <= 3509


def test_a_plotter_sheet_is_drawn_in_strips_without_gaps(app, monkeypatch):  # noqa: F811
    d = _doc(1)
    sheet = (2000, 2800)
    one = list(print_render.tiles(d[0], (0, 0, *sheet), sheet, 300, "fit", 1, 1.0, True))
    monkeypatch.setattr(print_render, "BAND_PIXELS", 600_000)
    many = list(print_render.tiles(d[0], (0, 0, *sheet), sheet, 300, "fit", 1, 1.0, True))
    assert len(one) == 1 and len(many) > 5 and all(t["pw"] * (t["ph"] - 3) <= 600_000 for t in many)

    def paste(tiles):
        img = QImage(*sheet, QImage.Format_Grayscale8)
        img.fill(255)
        q = QPainter(img)
        for t in tiles:
            q.drawImage(QRectF(t["x"], t["y"], t["w"], t["h"]), print_job.image_of(t))
        q.end()
        return img
    a, b = paste(one), paste(many)
    differ = sum(abs(a.pixelColor(x, y).red() - b.pixelColor(x, y).red()) > 40
                 for x in range(0, sheet[0], 7) for y in range(0, sheet[1], 7))
    assert differ < 30, differ


def test_actual_size_draws_only_what_fits_the_paper(app):  # noqa: F811
    d = _doc(1, size=(2384, 3370))
    sheet = (2480, 3508)
    got = list(print_render.tiles(d[0], (0, 0, *sheet), sheet, 300, "actual", 1, 1.0, False))
    assert sum(t["pw"] * t["ph"] for t in got) < sheet[0] * sheet[1] * 1.02


def test_a_landscape_page_is_turned_clockwise_on_tall_paper(app):  # noqa: F811
    d = _doc(1, size=(842, 595))
    sheet = (595, 842)
    t = next(print_render.tiles(d[0], (0, 0, *sheet), sheet, 72, "fit", 1, 1.0, True))
    img = print_job.image_of(t)
    assert (t["pw"], t["ph"]) == (595, 842)
    assert img.pixelColor(t["pw"] - 50, 70).red() < 60          # the top-left mark is now at the top right
    assert img.pixelColor(50, 70).red() > 200


# ------------------------------------------------------------------ the helper and the preview
def test_the_helper_draws_the_same_pictures(app, tmp_path):  # noqa: F811
    d = _doc(4)
    items, _on, _sides, how = printing.layout(_printer(tmp_path / "o.pdf"), [0, 1, 2, 3], dpi=100)

    def all_of(source):
        out, end = [], time.monotonic() + 60
        while time.monotonic() < end:
            got = source.next()
            if got is print_job.END:
                break
            if got is print_job.WAIT:
                time.sleep(0.02)
                continue
            out.append((got[0], got[2:6], got[6]))
        source.close()
        return out
    helper = print_job.Helper(d, items, how)
    folder = helper.folder
    there, here = all_of(helper), all_of(print_job.Local(d, items, how))
    import os
    assert len(there) == 4 and not os.path.exists(folder)
    assert [(i, box) for i, box, _ in there] == [(i, box) for i, box, _ in here]
    assert all(a[2] == b[2] for a, b in zip(there, here))


def test_a_slow_preview_goes_to_the_helper_and_is_complete(app, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(print_job, "SLOW_PREVIEW_S", 0.0)
    used = []
    real = print_job.Helper
    monkeypatch.setattr(print_job, "Helper", lambda *a: used.append(len(a[1])) or real(*a))
    items, _on, _sides, how = printing.layout(_printer(tmp_path / "o.pdf"), [0, 1, 2, 3], dpi=80)
    ready = print_job.prepare(None, _doc(4), items, how)
    got = []
    while (item := ready.next()) is not print_job.END:
        got.append(item[0])
    assert got == [0, 1, 2, 3] and used == [3]
    QApplication.processEvents()


# ------------------------------------------------------------------ zoomed far into a big page
def test_zoomed_in_only_the_part_in_view_is_drawn(app):  # noqa: F811
    from udp.gui.pdf_page import PdfView
    d = _doc(1, size=(2384, 3370))
    d[0].draw_rect(fitz.Rect(2264, 3290, 2364, 3350), color=(0, 0, 0), fill=(0, 0, 0))   # a mark bottom right
    v = PdfView()
    v.resize(900, 700)
    v.set_doc(d, 0)
    v.show()
    pump(app, 0.3)
    t = time.monotonic()
    v.set_zoom(4.0)
    took = time.monotonic() - t
    pump(app, 0.3)
    c = v.canvas
    assert (c.width(), c.height()) == (9536, 13480)              # the page has its full size (scroll bars right)
    assert c.pix.width() * c.pix.height() <= c.FULL_PX and took < 0.5
    v.area.horizontalScrollBar().setValue(v.area.horizontalScrollBar().maximum())
    v.area.verticalScrollBar().setValue(v.area.verticalScrollBar().maximum())
    pump(app, 0.3)
    x, y = 2314 * 4, 3320 * 4                                    # the mark, on the canvas
    shot = v.area.viewport().grab().toImage()
    at = c.mapTo(v.area.viewport(), QPoint(x, y))
    k = shot.devicePixelRatio()                                  # (Windows display scaling)
    assert shot.pixelColor(int(at.x() * k), int(at.y() * k)).red() < 60    # and it is drawn there
    c.selected = fitz.Rect(2264, 3290, 2364, 3350)
    c._grab_ghost()                                              # (a drag shows the thing's own pixels)
    assert c._ghost.toImage().pixelColor(200, 100).red() < 60
    v.set_zoom(0)                                                # fit width again: the whole page, as before
    pump(app, 0.3)
    assert c.pix.size() == c.size()
    v.close()


def test_the_font_list_is_read_ahead(app, monkeypatch):  # noqa: F811
    from udp import pdf_edit
    from udp.gui import idle_work
    monkeypatch.setattr(pdf_edit, "_index", None)
    w = idle_work.WarmFiles([], modules={"pdf": ("pymupdf",)})
    w.start()
    assert wait(app, lambda: pdf_edit._index is not None, 30)


# ------------------------------------------------------------------ saving a big PDF
def test_a_big_pdf_is_saved_by_the_helper_and_the_window_runs_on(app, tmp_path, monkeypatch):  # noqa: F811
    from udp import pdf_edit, pdf_jobs
    from udp.gui import save_live
    monkeypatch.setattr(save_live, "HEAVY_PAGES", 3)
    jobs = []
    real = pdf_jobs.run
    monkeypatch.setattr(pdf_jobs, "run", lambda job, **kw: jobs.append(job) or real(job, **kw))
    src = tmp_path / "big.pdf"
    _doc(6).save(src)
    s = pdf_edit.EditSession(str(src))
    s.doc[0].insert_text((100, 500), "added by the edit", fontsize=20)
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start(20)
    s.save_as(str(src), writer=save_live.writer(None, "big.pdf"))
    timer.stop()
    assert jobs == ["save_pdf"] and len(ticks) > 3 and not s.dirty
    assert "added by the edit" in fitz.open(src)[0].get_text()
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix != ".json") == ["big.pdf"]


def test_cancelled_save_leaves_the_file_as_it_was(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QProgressDialog

    from udp import pdf_edit, pdf_jobs, pdf_tools
    from udp.gui import save_live
    monkeypatch.setattr(save_live, "HEAVY_PAGES", 3)

    def slow(job, stop=None, **kw):
        assert stop.wait(20)
        raise InterruptedError("Stopped")
    monkeypatch.setattr(pdf_jobs, "run", slow)
    monkeypatch.setattr(QProgressDialog, "wasCanceled", lambda self: True)
    src = tmp_path / "big.pdf"
    _doc(6).save(src)
    before = src.read_bytes()
    s = pdf_edit.EditSession(str(src))
    s.doc[0].insert_text((100, 500), "added", fontsize=20)
    s.dirty = True
    with pytest.raises(pdf_tools.PdfError, match="cancelled"):
        s.save_as(str(src), writer=save_live.writer(None, "big.pdf"))
    assert src.read_bytes() == before and s.dirty
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix != ".json") == ["big.pdf"]


def test_review_save_and_protected_pdf(app, tmp_path, monkeypatch):  # noqa: F811
    from udp import pdf_review
    from udp.gui import save_live
    monkeypatch.setattr(save_live, "HEAVY_PAGES", 3)
    out = tmp_path / "copy.pdf"
    d = _doc(6)
    pdf_review.save(d, str(tmp_path / "x.pdf"), str(out), writer=save_live.writer(None))
    assert fitz.open(out).page_count == 6
    locked = _doc(6, password="pw")
    assert save_live.writer(None)(locked, str(tmp_path / "no.pdf"), False, 3) is False
