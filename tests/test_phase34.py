"""Phase 34: pages inside "Edit text & pictures" – a page panel with every page change as an Undo step,
pages from files and from the scanner, and "Organise pages" as a full-window view of the same document."""
import os
import time

import pymupdf as fitz
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from udp import pdf_edit as pe  # noqa: E402
from udp.gui import theme  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait(app, cond, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end and not cond():
        pump(app, 0.05)
    return cond()


def make(path, n, prefix="Page"):
    d = fitz.open()
    for i in range(n):
        d.new_page().insert_text((72, 100), f"{prefix} {i + 1}", fontsize=30)
    d.set_toc([[1, "First", 1], [1, "Last", n]])
    d.save(str(path))
    return str(path)


def texts(doc):
    return [p.get_text().strip() or "_" for p in doc]


# ------------------------------------------------------------------ the session's page changes
def test_page_changes_are_undo_steps_and_report_the_new_order(tmp_path):
    s = pe.EditSession(make(tmp_path / "a.pdf", 5))
    assert s.move_pages([3, 4], 1) == [0, 3, 4, 1, 2]
    assert texts(s.doc) == ["Page 1", "Page 4", "Page 5", "Page 2", "Page 3"]
    assert s.move_pages([0], 0) is None and s.undo_steps() == 1          # nothing moved: no undo step
    assert s.duplicate_pages([1, 2]) == [0, 1, 2, -1, -1, 3, 4]          # real copies, as a block after them
    s.doc[3].insert_text((72, 200), "only the copy")
    assert "only the copy" not in s.doc[1].get_text()
    assert s.blank_page(0) == [-1, 0, 1, 2, 3, 4, 5, 6] and s.doc[0].get_text() == ""
    assert s.rotate_pages([0, 1], 90) == list(range(8)) and [p.rotation for p in s.doc][:3] == [90, 90, 0]
    src = fitz.open()
    src.new_page().insert_text((72, 100), "New")
    assert s.insert_doc(src, 2, replace=[0, 1]) == [-1, 2, 3, 4, 5, 6, 7]   # page 1–2 swapped for the new one
    assert texts(s.doc)[:2] == ["New", "Page 4"]
    assert s.delete_pages([0]) == [1, 2, 3, 4, 5, 6]
    with pytest.raises(ValueError):
        s.delete_pages(range(s.doc.page_count))                         # a PDF keeps at least one page
    while s.undo():
        pass
    assert texts(s.doc) == ["Page 1", "Page 2", "Page 3", "Page 4", "Page 5"]
    assert s.redo() and texts(s.doc)[1] == "Page 4"


def test_undo_memory_is_bounded_but_keeps_the_last_step(tmp_path, monkeypatch):
    s = pe.EditSession(make(tmp_path / "a.pdf", 3))
    size = len(s._snapshot())
    monkeypatch.setattr(pe.EditSession, "UNDO_BYTES", size * 3 + 10)
    for _ in range(8):
        s.rotate_pages([0], 90)
    assert 1 <= s.undo_steps() <= 3                     # old steps dropped by size, not 50 fixed copies
    monkeypatch.setattr(pe.EditSession, "UNDO_BYTES", 1)
    s.rotate_pages([0], 90)
    assert s.undo_steps() == 1                          # even a huge document keeps one step back


def test_protected_pdf_stays_protected_and_extract_keeps_bookmarks(tmp_path):
    src = str(tmp_path / "p.pdf")
    d = fitz.open()
    for i in range(3):
        d.new_page().insert_text((72, 72), f"Page {i + 1}")
    d.set_toc([[1, "Two", 2]])
    d.save(src, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o",
           permissions=int(fitz.PDF_PERM_PRINT | fitz.PDF_PERM_MODIFY | fitz.PDF_PERM_ASSEMBLE))
    s = pe.EditSession(src, "u")
    s.move_pages([2], 0)
    s.duplicate_pages([0])
    out = s.save_as(str(tmp_path / "o.pdf"))
    r = fitz.open(out)
    assert r.needs_pass and r.authenticate("u") and texts(r) == ["Page 3", "Page 3", "Page 1", "Page 2"]
    assert fitz.open(out).authenticate("o") == 4                         # the owner password still works
    s.extract([3], str(tmp_path / "x.pdf"))
    x = fitz.open(str(tmp_path / "x.pdf"))
    assert x.needs_pass and x.authenticate("u") and texts(x) == ["Page 2"] and x.get_toc()[0][1] == "Two"


# ------------------------------------------------------------------ the page panel
def _open(app, settings, path):
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(settings)
    page.resize(1300, 800)
    page.show()
    ed = page.show_tool("edit")
    ed.open_path(path)
    pump(app, 0.3)
    return page, ed


def test_panel_follows_the_document_and_redraws_only_changed_pages(app, settings, tmp_path, monkeypatch):
    from udp.gui import page_panel
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 6))
    panel, lst = ed.pages, ed.pages.list
    assert lst.count() == 6 and panel.count_l.text() == "6 pages" and ed.pages.isVisible()
    assert wait(app, lambda: not panel._draw.isActive())
    drawn = []
    real = page_panel.PagePanel._render
    monkeypatch.setattr(page_panel.PagePanel, "_render", staticmethod(lambda p, h: drawn.append(p.number) or
                                                                       real(p, h)))
    # clicking a thumbnail shows that page; the page shown is the current thumbnail
    panel._clicked(lst.item(3))
    assert ed.view.pno == 3
    ed.view.go(1)
    assert lst.currentRow() == 1
    # moving pages: nothing is drawn again, the view follows the moved page
    lst.clearSelection()
    lst.item(4).setSelected(True)
    lst.item(5).setSelected(True)
    panel.move_to([4, 5], 0)
    assert texts(ed.session.doc)[:3] == ["Page 5", "Page 6", "Page 1"] and panel.selected() == [0, 1]
    assert ed.view.pno == 0 and "Moved 2 pages" in ed.result.msg.text() and ed.undo_b.isEnabled()
    pump(app, 0.3)
    assert drawn == []
    # a text change on one page redraws that page only
    ed.session.checkpoint()
    ed.session.doc[2].insert_text((72, 300), "changed")
    ed._update_buttons()
    assert wait(app, lambda: drawn == [2])
    # Alt+↓ / Alt+↑ move the selection one place
    lst.clearSelection()
    lst.item(0).setSelected(True)
    panel.step(1)
    assert texts(ed.session.doc)[:2] == ["Page 6", "Page 5"] and panel.selected() == [1]
    panel.step(-1)
    assert texts(ed.session.doc)[:2] == ["Page 5", "Page 6"]
    # Undo brings the page order back and the panel with it
    for _ in range(4):
        ed._undo()
    pump(app, 0.2)
    assert texts(ed.session.doc) == [f"Page {i}" for i in range(1, 7)] and lst.count() == 6
    # the ⋯ menu and the right-click menu are built without errors
    from PySide6.QtWidgets import QMenu
    m = QMenu()
    panel._fill_menu(m, more=True)
    assert any("Duplicate" in a.text() for a in m.actions())
    panel._fill_menu(m)
    assert any("scanner" in a.text() for a in m.actions())


def test_drag_inside_the_panel_and_drop_files_onto_it(app, settings, tmp_path):
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 4))
    lst = ed.pages.list
    pump(app, 0.3)

    def drop(md, row, after):
        r = lst.visualItemRect(lst.item(row))
        pos = QPointF(r.center().x(), (r.bottom() - 3) if after else (r.top() + 3))
        ev = QDropEvent(pos, Qt.CopyAction | Qt.MoveAction, md, Qt.LeftButton, Qt.NoModifier)
        lst.dragMoveEvent(ev)
        assert lst.drop_at == row + (1 if after else 0)              # the blue line shows where they go
        lst.dropEvent(ev)

    lst.drag_rows = [0]                                              # (as startDrag sets it)
    drop(QMimeData(), 2, after=True)                                  # page 1 dragged below page 3
    lst.drag_rows = None                                             # (the drag is over)
    assert texts(ed.session.doc) == ["Page 2", "Page 3", "Page 1", "Page 4"] and lst.drop_at is None
    other = make(tmp_path / "other.pdf", 2, "Other")
    from PIL import Image
    Image.new("RGB", (400, 300), (200, 30, 30)).save(tmp_path / "photo.png")
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(other), QUrl.fromLocalFile(str(tmp_path / "photo.png"))])
    drop(md, 0, after=False)                                           # in front of page 1
    assert wait(app, lambda: ed.session.doc.page_count == 7), ed.result.msg.text()  # (the picture: converted first)
    assert texts(ed.session.doc)[:4] == ["Other 1", "Other 2", "_", "Page 2"]
    assert ed.session.doc.page_count == 7 and ed.pages.selected() == [0, 1, 2]
    assert "Inserted 3 pages as pages 1–3" in ed.result.msg.text()
    ed._undo()                                                         # both files were one step
    assert ed.session.doc.page_count == 4


def test_insert_replace_extract_from_the_panel(app, settings, tmp_path, monkeypatch):
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 3))
    panel, lst = ed.pages, ed.pages.list
    signed = make(tmp_path / "signed.pdf", 1, "Signed")
    lst.clearSelection()
    lst.item(1).setSelected(True)
    from PySide6.QtWidgets import QFileDialog
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *a, **k: ([signed], ""))
    panel.replace_file()
    assert texts(ed.session.doc) == ["Page 1", "Signed 1", "Page 3"]
    assert "Replaced page 2 with 1 page" in ed.result.msg.text()
    panel.blank()                                                      # after the selected (new) page
    assert texts(ed.session.doc) == ["Page 1", "Signed 1", "_", "Page 3"] and panel.selected() == [2]
    out = str(tmp_path / "part.pdf")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (out, ""))
    lst.clearSelection()
    lst.item(0).setSelected(True)
    lst.item(1).setSelected(True)
    panel.extract()
    assert texts(fitz.open(out)) == ["Page 1", "Signed 1"] and "a.pdf" not in ed.result.msg.text()
    assert ed.session.doc.page_count == 4                              # extracting leaves the document as it is
    # deleting every page is refused politely
    msgs = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: msgs.append(a[2]))
    lst.selectAll()
    panel.delete()
    assert msgs and ed.session.doc.page_count == 4
    # Save writes the page changes with the text changes
    ed._write(str(tmp_path / "saved.pdf"))
    assert texts(fitz.open(tmp_path / "saved.pdf")) == ["Page 1", "Signed 1", "_", "Page 3"]


def test_organise_pages_is_the_same_document_full_window(app, settings, tmp_path):
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 5))
    org = page.show_tool("pages")
    assert org is ed and ed.organising and page.current_tool() == "pages"
    assert not ed.view.isVisible() and ed.pages.isVisible() and ed.pages.list.isWrapping()
    assert "Organise pages" in ed._head[0].text()
    ed.pages.list.clearSelection()
    ed.pages.list.item(4).setSelected(True)
    ed.pages.delete()
    assert ed.session.doc.page_count == 4                                # the open document itself changed
    ed.pages._double_clicked(ed.pages.list.item(2))                      # double-click: edit that page
    assert not ed.organising and ed.view.isVisible() and ed.view.pno == 2 and page.current_tool() == "edit"
    assert "Edit text" in ed._head[0].text()
    page.show_tool("pages")
    ed.pages._zoom(1)
    assert ed.pages.grid_h > 150
    page.show_tool("edit")
    assert not ed.organising and not ed.pages.list.isWrapping()
    # hiding the panel is remembered
    ed.pages_b.setChecked(False)
    assert not ed.pages.isVisible() and settings.pdf_page_panel is False
    page.show_tool("pages")
    assert ed.pages.isVisible()                                          # Organise always shows the pages
    page.show_tool("edit")
    assert not ed.pages.isVisible()
    ed.pages_b.setChecked(True)
    # unsaved page changes are asked about like text changes (one place, one question)
    asked = []
    import udp.gui.pdf_page as pp
    orig = pp.QMessageBox.question
    pp.QMessageBox.question = lambda *a, **k: asked.append(a[2]) or QMessageBox.Cancel
    try:
        assert page.shutdown() is False and asked
    finally:
        pp.QMessageBox.question = orig


def test_insert_pages_from_the_scanner(app, settings, tmp_path):
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 3))
    ed.pages.list.clearSelection()
    ed.pages.list.item(0).setSelected(True)
    ed.scan_into()
    scan = page.tools["scan"]
    assert page.current_tool() == "scan" and scan.banner.isVisible() and "after page 1" in scan.banner_l.text()
    assert not scan.insert_b.isEnabled()
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (1240, 1754), "white")
    ImageDraw.Draw(im).rectangle((200, 300, 1000, 360), fill="black")
    im.save(tmp_path / "scan.png")
    scan.add_pictures([str(tmp_path / "scan.png")], preset="original", crop=False, scanned=True)
    assert wait(app, lambda: len(scan.pages) == 1)
    assert scan.insert_b.isEnabled() and "Insert 1 page" in scan.insert_b.text()
    scan._insert_now()
    assert wait(app, lambda: ed.session.doc.page_count == 4)
    assert page.current_tool() == "edit" and not scan.banner.isVisible() and scan.pages == []
    assert texts(ed.session.doc)[0] == "Page 1" and texts(ed.session.doc)[2] == "Page 2"
    assert ed.session.doc[1].get_images() and "1 scanned page" in ed.result.msg.text()
    ed._undo()
    assert ed.session.doc.page_count == 3
    # replace with a scan, from the Organise view – and Cancel goes back there without changes
    page.show_tool("pages")
    ed.pages.list.clearSelection()
    ed.pages.list.item(2).setSelected(True)
    ed.scan_into(replace=True)
    assert "replacing page 3" in scan.banner_l.text()
    scan._end_insert(None)
    assert page.current_tool() == "pages" and ed.session.doc.page_count == 3


# ------------------------------------------------------------------ after the owner's first try (16 Oct 2026)
def test_black_band_of_the_scanner_is_cut_off():
    """A sheet on the glass touches the picture's edges, so no four paper edges are seen; the black band where
    nothing covered the glass used to stay in the page."""
    import cv2
    import numpy as np
    from udp import docscan as ds
    page = np.full((1754, 1240, 3), 245, np.uint8)
    for y in range(200, 1600, 40):
        cv2.putText(page, "Form No. 1077 – a line of text", (150, y), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2)
    scan = page.copy()
    scan[:, :110] = 6                                                   # the band at the left
    q = ds.find_paper(scan)
    assert q and 0.08 < q[0][0] < 0.11 and q[1][0] == 1.0 and q[0][1] == 0.0
    out = ds.warp(scan, q)
    assert out[:, :4].mean() > 200                                      # no black left at the edge
    bw = page.copy()
    bw[:, -80:] = 0
    bw[::9, -80:] = 255                                                 # a black & white scan's band (with specks)
    assert ds.find_paper(bw)[1][0] < 0.95
    assert ds.find_paper(page) is None                                  # a clean page isn't touched
    assert ds.find_paper(np.full((800, 600, 3), 30, np.uint8)) is None  # a dark picture isn't eaten up
    noisy = np.full((800, 1000, 3), 200, np.uint8)
    noisy[:, :150] = np.random.default_rng(1).integers(0, 90, (800, 150, 1))
    assert ds.find_paper(noisy) is None                                 # a dark, textured part of a photo stays


def _scan_tool(app, settings, tmp_path, n=3):
    from PIL import Image, ImageDraw
    from udp.gui.pdf_page import PdfToolsPage
    page = PdfToolsPage(settings)
    page.resize(1300, 820)
    page.show()
    t = page.show_tool("scan")
    paths = []
    for i in range(n):
        im = Image.new("RGB", (1240, 1754), "white")
        ImageDraw.Draw(im).rectangle((200, 300 + 100 * i, 1000, 360 + 100 * i), fill="black")
        im.save(tmp_path / f"p{i}.png")
        paths.append(str(tmp_path / f"p{i}.png"))
    t.add_pictures(paths, preset="original", crop=False)
    assert wait(app, lambda: len(t.pages) == n)
    pump(app, 0.5)
    return page, t


def test_scan_pages_are_removed_with_delete_and_several_at_once(app, settings, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    page, t = _scan_tool(app, settings, tmp_path, 4)
    srcs = [p.src for p in t.pages]
    t.list.setFocus()
    t.list.setCurrentRow(1)
    QTest.keyClick(t.list, Qt.Key_Delete)                               # the Delete key
    pump(app, 0.2)
    assert [p.src for p in t.pages] == [srcs[0], srcs[2], srcs[3]] and t.list.count() == 3
    assert "Took 1 page" in t.result.msg.text()
    t.list.clearSelection()
    t.list.item(0).setSelected(True)
    t.list.item(2).setSelected(True)
    t._delete()                                                          # the Remove button: every selected page
    assert [p.src for p in t.pages] == [srcs[2]] and t.list.item(0).text() == "Page 1"
    from PySide6.QtWidgets import QMenu
    from udp.gui import scan_tool
    shown = []

    class Menu(QMenu):                                                   # (the right-click menu, not opened)
        def exec(self, *a):
            shown.append([x.text() for x in self.actions()])
    monkeypatch.setattr(scan_tool, "QMenu", Menu)
    t._page_menu(t.list.visualItemRect(t.list.item(0)).center())
    assert shown and shown[0][0].startswith("Remove this page")


def test_scan_preview_zooms_with_ctrl_and_the_wheel(app, settings, tmp_path):
    from PySide6.QtGui import QWheelEvent
    page, t = _scan_tool(app, settings, tmp_path, 2)
    c = t.canvas
    assert wait(app, lambda: c.pix is not None)
    r0 = c._rect()
    spot = QPointF(r0.x() + r0.width() * 0.3, r0.y() + r0.height() * 0.25)

    def wheel(dy, mods):
        ev = QWheelEvent(spot, c.mapToGlobal(spot), QPoint(0, 0), QPoint(0, dy), Qt.NoButton, mods,
                         Qt.NoScrollPhase, False)
        c.wheelEvent(ev)

    wheel(720, Qt.ControlModifier)                                        # six notches in
    assert c.zoom > 2.2
    r0 = c._rect()
    fx0, fy0 = (spot.x() - r0.x()) / r0.width(), (spot.y() - r0.y()) / r0.height()
    wheel(240, Qt.ControlModifier)                                        # two more
    r1 = c._rect()
    fx, fy = (spot.x() - r1.x()) / r1.width(), (spot.y() - r1.y()) / r1.height()
    assert abs(fx - fx0) < 0.01 and abs(fy - fy0) < 0.01                  # the spot under the pointer stays put
    y = c._rect().y()
    wheel(-120, Qt.NoModifier)                                            # zoomed: the wheel moves the page
    assert c._rect().y() < y
    for _ in range(6):
        wheel(240, Qt.ControlModifier)
    assert c.zoom == c.MAX_ZOOM
    t._sharpen.timeout.emit()                                             # deep zoom: drawn again with more detail
    assert t._side > 1500
    assert wait(app, lambda: max(c.pix.width(), c.pix.height()) > 1600)
    from PySide6.QtTest import QTest
    c.setFocus()
    QTest.keyClick(c, Qt.Key_0, Qt.ControlModifier)                       # Ctrl+0: the whole page
    assert c.zoom == 1.0
    wheel(120, Qt.ControlModifier)
    t.list.setCurrentRow(1)                                               # another page is shown whole
    assert c.zoom == 1.0


def test_ctrl_wheel_on_the_page_itself_zooms_edit_and_reader(app, settings, tmp_path):
    """The wheel lands on the page (the canvas), not on the scroll area's viewport behind it – Qt doesn't always
    hand it on, so Ctrl + wheel did nothing on the owner's PC."""
    from PySide6.QtGui import QWheelEvent
    page, ed = _open(app, settings, make(tmp_path / "a.pdf", 2))
    c = ed.view.canvas
    fit = ed.view.zoom_factor()
    pos = QPointF(150, 150)
    ev = QWheelEvent(pos, c.mapToGlobal(pos), QPoint(0, 0), QPoint(0, 240), Qt.NoButton, Qt.ControlModifier,
                     Qt.NoScrollPhase, False)
    QApplication.sendEvent(c, ev)
    assert wait(app, lambda: abs(ed.view.zoom_factor() - fit * 1.21) < 0.01, 3)


# ------------------------------------------------------------------ scan quality vs VueScan (18 Oct 2026)
def _bengali_strip(tmp_path, ink=40, blur=0.55):
    """Small Bengali print and hair-line table rules drawn sharp at 1200 dpi (the truth), then "scanned" at 300 dpi:
    optical blur, dull ink, grey paper with a pink cast, the lid beside the sheet with its shadow line, noise."""
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from udp.tools import resource_path
    font = str(resource_path("assets/fonts/NotoSansBengali.ttf"))
    dpi = 1200
    w, h = int(8.27 * dpi), int(2.4 * dpi)
    im = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(im)
    pt = lambda p: int(p * dpi / 72)                                  # noqa: E731
    small = ImageFont.truetype(font, pt(6.5))
    for r in range(6):
        y = pt(20) + r * pt(16)
        d.line((pt(60), y, pt(540), y), fill=0, width=5)
        for x in (60, 240, 420, 540):
            d.line((pt(x), y, pt(x), y + pt(16)), fill=0, width=5)
        d.text((pt(64), y + pt(3)), "জেলার নাম ও জে.এল নং ১২৩", font=small, fill=0)
        d.text((pt(244), y + pt(3)), "রাজস্ব প্রদান সম্পত্তির", font=small, fill=0)
    truth = np.array(im)
    s = cv2.GaussianBlur(truth.astype(np.float32), (0, 0), dpi / 300 * blur)
    g = cv2.resize(s, (w // 4, h // 4), interpolation=cv2.INTER_AREA)
    g = ink + g * (232 - ink) / 255.0
    scan = np.full((g.shape[0], g.shape[1] + 60, 3), (225, 222, 228), np.float32)
    scan[:, 60:] = np.dstack([g * 0.97, g * 0.90, g * 0.98])
    scan[:, 57:61] *= 0.55
    scan += np.random.default_rng(3).normal(0, 3.0, scan.shape)
    path = str(tmp_path / f"scan_{ink}.png")
    cv2.imwrite(path, np.clip(scan, 0, 255).astype(np.uint8))
    return path, truth


def _f1(bw, truth):
    import cv2
    h, w = truth.shape[0] // 2, truth.shape[1] // 2                     # compared at 600 dpi
    b = cv2.resize(bw if bw.ndim == 2 else cv2.cvtColor(bw, cv2.COLOR_BGR2GRAY), (w, h)) < 128
    t = cv2.resize(truth, (w, h), interpolation=cv2.INTER_AREA) < 128
    tp = (b & t).sum()
    p, r = tp / max(1, b.sum()), tp / max(1, t.sum())
    return 2 * p * r / max(1e-9, p + r)


def test_black_and_white_text_is_as_sharp_as_the_scan_allows(tmp_path):
    import cv2
    from udp import docscan as ds
    for ink in (40, 115):                                              # dark print, and faint print
        path, truth = _bengali_strip(tmp_path, ink)
        q = ds.find_paper(ds.original(path))
        assert q and 55 <= q[0][0] * 2541 <= 70                         # the lid strip and shadow line cut off
        info = {}
        page = ds.render(ds.Page(src=path, preset="bw", neutral=True), info=info)
        assert info["scale"] == 2 and set(cv2.cvtColor(page, cv2.COLOR_BGR2GRAY).ravel()[::97]) <= {0, 255}
        w = truth.shape[1] // 2
        on_sheet = lambda img: img[:, 120:120 + w]                     # noqa: E731  (the sheet, at 600 dpi)
        # (the old adaptive threshold scored ≈ 0.73 here – fat, blotchy strokes)
        assert _f1(on_sheet(page), truth) > 0.88, ink
        assert _f1(on_sheet(ds.render(ds.Page(src=path, preset="ocr"))), truth) > 0.88
        dusty = on_sheet(ds.render(ds.Page(src=path, preset="bw", dust=True)))
        assert _f1(dusty, truth) > 0.85                                 # dust removal leaves the writing alone


def test_scanner_colour_cast_is_removed_and_tables_are_not_taken_for_the_paper(tmp_path):
    import cv2
    import numpy as np
    from udp import docscan as ds
    path, _truth = _bengali_strip(tmp_path)
    img = ds.original(path)
    paper = img[5:40, 1500:1700].reshape(-1, 3).mean(axis=0)
    assert paper[1] < paper[2] - 10                                     # pink: less green
    fixed = ds.neutral_colours(img)[5:40, 1500:1700].reshape(-1, 3).mean(axis=0)
    assert fixed.max() - fixed.min() < 3 and fixed.mean() > paper.mean()
    page = np.full((3508, 2480), 245, np.uint8)                          # a page with a printed frame and table
    cv2.rectangle(page, (177, 177), (2303, 3331), 30, 4)
    cv2.rectangle(page, (300, 600), (2200, 1800), 30, 3)
    for y in range(400, 3000, 60):
        cv2.putText(page, "text line", (300, y), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 30, 3)
    assert ds.find_paper(cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)) is None
    photo = np.full((1500, 2000, 3), (60, 80, 100), np.uint8)            # a real sheet on a desk is still found
    cv2.fillConvexPoly(photo, np.array([[300, 150], [1700, 250], [1600, 1400], [250, 1300]]), (235, 235, 235))
    assert ds.find_paper(photo) is not None


def test_black_and_white_preview_shows_what_is_saved(tmp_path):
    import cv2
    import numpy as np
    from udp import docscan as ds
    path, _truth = _bengali_strip(tmp_path)
    page = ds.Page(src=path, preset="bw")
    full = ds.render(page)
    shown = ds.render(page, 900)
    same = cv2.resize(full, (shown.shape[1], shown.shape[0]), interpolation=cv2.INTER_AREA)
    assert np.abs(shown.astype(int) - same.astype(int)).mean() < 6       # (before: made black & white at ~130 dpi)


def test_black_and_white_scans_are_scanned_in_grey(app, settings, tmp_path, monkeypatch):
    from udp import scanner
    page, t = _scan_tool(app, settings, tmp_path, 1)
    asked = []
    monkeypatch.setattr(scanner, "scan", lambda out, mode, dpi, colour, **kw: asked.append((dpi, colour)) or
                        [t.pages[0].src])
    t.source.setCurrentIndex(t.source.findData(("wia", "flatbed"))) if t.source.findData(("wia", "flatbed")) >= 0 \
        else t.source.addItem("glass", ("wia", "flatbed"))
    t.source.setCurrentIndex(t.source.findData(("wia", "flatbed")))
    t.colour.setCurrentIndex(t.colour.findData("bw"))
    t.dpi.setCurrentIndex(t.dpi.findData(600))
    t.scan()
    assert wait(app, lambda: len(t.pages) == 2)
    assert asked == [(600, "gray")]                                     # the scanner sends grey …
    new = t.pages[1]
    assert new.preset == "bw" and new.dpi == 600                        # … and this app makes it black & white
    assert not new.neutral                                              # (Phase 71: Neutral colours off by default)
    t.list.setCurrentRow(1)
    pump(app, 0.3)
    assert not t.neutral.isChecked()

