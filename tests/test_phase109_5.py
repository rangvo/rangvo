"""Phase 109.5 – the PDF editor (the owner's screen recording of 6 Dec 2026, PHASE109_5_CARD.md):
Copy look works the Word way (select the look you want → Copy look → click the texts that should get it), the font note
names the PDF's real font, "← Back to the Reader" (the same book, the same page, read again after Save), tabs only
(no "N open ▾" button; with two PDFs or more the file field and Close hide), and the typing box wraps its lines where
the page does."""
import os

import pymupdf as fitz
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QTabBar

from udp import pdf_edit as pe

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)
from .test_phase80 import _pdf, page  # noqa: F401  (page: PDF Tools showing, 1366 × 768)


def _blocks(doc, pno=0):
    return {b.text.split()[0]: b for b in pe.text_blocks(doc, pno)}


def _centre(b):
    r = fitz.Rect(b.rect)
    return (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2


def _looks_pdf(path):
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 100), "Heading of the slip", fontsize=20, fontname="hebo", color=(0.6, 0, 0))
    p.insert_text((72, 200), "first cell text", fontsize=11, fontname="helv")
    p.insert_text((72, 300), "second cell text", fontsize=11, fontname="helv")
    p.insert_text((72, 400), "left alone here", fontsize=11, fontname="helv")
    d.save(str(path))
    return str(path)


# ------------------------------------------------------------------ Copy look, the Word way
def test_copy_look_goes_from_the_selected_text_to_each_text_clicked(app, page, tmp_path):  # noqa: F811
    ed = page.show_tool("edit")
    ed.open_path(_looks_pdf(tmp_path / "slip.pdf"))
    pump(app, 0.1)
    bl = _blocks(ed.session.doc)
    head = bl["Heading"]
    ed._clicked(*_centre(head))                                      # the text whose look is wanted …
    assert isinstance(ed.sel, pe.TextBlock) and ed.sel.text.startswith("Heading")
    ed.t_match.click()                                               # … Copy look
    assert ed._picking and ed.t_match.isChecked()
    assert ed.view.canvas.cursor().shape() == Qt.BitmapCursor        # (the brush) …
    QTest.mouseMove(ed.view.canvas, QPoint(40, 40))
    QTest.mouseMove(ed.view.canvas, QPoint(60, 70))
    assert ed.view.canvas.cursor().shape() == Qt.BitmapCursor        # … also while the mouse moves
    assert ed.t_paint_note.text() == ("Copying the look of “Heading of the slip” – click the text to give it to. "
                                      "Esc stops.")
    n = len(ed.session._undo)
    ed._clicked(*_centre(bl["first"]))                               # each text clicked takes it at once
    ed._clicked(*_centre(bl["second"]))
    got = _blocks(ed.session.doc)
    for k in ("first", "second"):
        assert abs(got[k].size - 20) < 0.3 and got[k].bold and got[k].color == "#990000", got[k]
        assert abs(got[k].rect[0] - bl[k].rect[0]) < 0.6                                  # its place stays
        assert got[k].text == bl[k].text                                                    # its words stay
    h = got["Heading"]                                               # the heading itself is unchanged
    assert h.text == head.text and abs(h.size - 20) < 0.3 and h.bold and fitz.Rect(h.rect) == fitz.Rect(head.rect)
    assert len(ed.session._undo) == n + 2                            # one Undo step each
    assert ed._picking and not ed.view.canvas.movable                # (still copying: more texts can be clicked)
    QTest.keyClick(ed.view.canvas, Qt.Key_Escape)                    # Esc stops
    assert not ed._picking and not ed.t_match.isChecked() and not ed.t_paint_note.isVisible()
    assert ed.view.canvas.cursor().shape() == Qt.ArrowCursor
    ed._clicked(*_centre(got["left"]))                               # a click selects again – nothing given
    assert ed.sel.text.startswith("left") and abs(_blocks(ed.session.doc)["left"].size - 11) < 0.3
    ed._select(None, apply=False)
    ed._undo()                                                       # Ctrl+Z: the second one goes back …
    got = _blocks(ed.session.doc)
    assert abs(got["second"].size - 11) < 0.3 and abs(got["first"].size - 20) < 0.3
    ed._undo()                                                       # … then the first
    got = _blocks(ed.session.doc)
    assert abs(got["first"].size - 11) < 0.3 and not got["first"].bold and abs(got["Heading"].size - 20) < 0.3
    ed.session.dirty = False


def test_copy_look_needs_text_and_stops_when_pressed_again(app, page, tmp_path):  # noqa: F811
    ed = page.show_tool("edit")
    ed.open_path(_looks_pdf(tmp_path / "slip.pdf"))
    ed.t_match.click()                                               # nothing selected: nothing to copy
    assert not ed._picking and not ed.t_match.isChecked() and "Select the text" in ed.result.msg.text()
    bl = _blocks(ed.session.doc)
    ed._clicked(*_centre(bl["Heading"]))
    ed.copy_look()                                                   # Ctrl+Shift+C does the same …
    assert ed._picking and ed.t_match.isChecked() and "Look copied" in ed.result.msg.text()
    ed._clicked(*_centre(bl["Heading"]))                             # (the text the look comes from: nothing)
    assert "the look comes from" in ed.result.msg.text()
    ed.copy_look()                                                   # … and pressed again, stops
    assert not ed._picking and not ed.t_match.isChecked()
    ed._clicked(*_centre(bl["first"]))
    ed.t_match.click()
    ed.t_match.click()                                               # the button again: stops
    assert not ed._picking
    assert abs(_blocks(ed.session.doc)["second"].size - 11) < 0.3     # nothing was given meanwhile
    # the look stays for Paste look (Ctrl+Shift+V, Phase 109.4)
    ed._select(_blocks(ed.session.doc)["second"], apply=False)
    ed.paste_look()
    assert abs(_blocks(ed.session.doc)["second"].size - 11) < 0.3     # (the first's own look: 11 pt)
    assert len(ed.t_match.toolTip()) <= 45 and ed.t_match.text() == "Copy look"
    ed.session.dirty = False


def test_the_font_note_names_the_pdfs_real_font(app, page, tmp_path):  # noqa: F811
    """The owner's recording: "✓ Same font as in the PDF: Arial" while the PDF's font is Helvetica-Bold."""
    ed = page.show_tool("edit")
    ed.open_path(_looks_pdf(tmp_path / "slip.pdf"))
    bl = _blocks(ed.session.doc)
    ed._select(bl["first"], apply=False)
    ed._copy_look(bl["Heading"])                                      # the heading's look in the panel (Paste look)
    ed._font_info()
    note = ed.t_info.text().splitlines()[0]                          # (the short line; the details open below)
    near = pe.match_font("Helvetica", True, False).name
    assert note == f"Helvetica → {near} Bold (closest)", note
    assert "Same font as in the PDF" not in note
    ed._select(bl["Heading"], apply=False)                           # its own look: nothing claimed it isn't
    ed._font_info()
    assert "Helvetica-Bold" in ed.t_info.text() and "→" not in ed.t_info.text().splitlines()[0]


# ------------------------------------------------------------------ tabs only
def test_tabs_from_the_first_pdf_no_close_and_nothing_jumps(app, page, tmp_path):  # noqa: F811
    """The owner (23:17, WPS Office as the example): the tabs right above Select & edit from the first PDF on, no Close
    button, the top bar showing where the PDF is, Browse… never moving."""
    a, b = _pdf(tmp_path / "a.pdf", 2, "Alpha"), _pdf(tmp_path / "b.pdf", 2, "Beta")
    ed = page.show_tool("edit")
    assert not hasattr(ed, "docs_b")                                  # (Phase 80's "N open ▾" button is gone)
    pump(app, 0.05)
    browse_at = ed.file.browse_b.mapTo(page, ed.file.browse_b.rect().topLeft())
    assert not ed.tabs_row.isVisible() and not ed.file.close_b.isVisible()          # nothing open
    ed.open_path(a)
    pump(app, 0.05)
    assert ed.tabs_row.isVisible() and ed.doc_tabs.count() == 1 and not ed.file.close_b.isVisible()
    assert ed.file.edit.text() == os.path.normpath(a)                 # the whole path of the PDF showing
    assert ed.view.layout().indexOf(ed.tabs_row) == 0                 # right above the editing tools
    assert ed.view.layout().indexOf(ed.view.bar) == 1
    close = ed.doc_tabs.tabButton(0, QTabBar.RightSide)
    assert close is not None and close.property("udp_close") and close.toolTip() == "Close this PDF (Ctrl+W)"
    ed.open_path(b)
    pump(app, 0.05)
    assert ed.doc_tabs.count() == 2 and ed.file.edit.text() == os.path.normpath(b) and not ed.file.close_b.isVisible()
    assert ed.file.browse_b.mapTo(page, ed.file.browse_b.rect().topLeft()) == browse_at          # never moves
    assert not ed.tabs_more.isVisible()                              # (two short names fit)
    ed.doc_tabs.tabButton(1, QTabBar.RightSide).click()          # the tab's own ✕
    pump(app, 0.05)
    assert [d["session"].path for d in ed.docs] == [a] and ed.file.edit.text() == os.path.normpath(a)
    assert ed.file.browse_b.mapTo(page, ed.file.browse_b.rect().topLeft()) == browse_at
    ed.doc_tabs.tabButton(0, QTabBar.RightSide).click()
    pump(app, 0.05)
    assert ed.session is None and not ed.tabs_row.isVisible() and ed.file.edit.text() == ""


def test_the_empty_panel_hint_is_centred(app, page):  # noqa: F811
    ed = page.show_tool("edit")
    hint = ed.props.widget(0)
    assert hint.text() == "Select text or a picture on the page." and hint.alignment() & Qt.AlignHCenter


def test_erase_area_takes_only_what_is_inside_the_box(tmp_path):
    """The owner's recording: a box around a few words of "Directorate of Registration & Stamp Revenue" also took
    "Government of West Bengal" above it (MuPDF counts a letter in when its font-high box only touches the area)."""
    from udp import page_objects as po
    d = fitz.open()
    p = d.new_page()
    y = 276.0
    for t in ("Government of West Bengal", "Directorate of Registration & Stamp Revenue", "e-Assessment Slip"):
        p.insert_text(((595 - fitz.get_text_length(t, "hebo", 12)) / 2, y), t, fontsize=12, fontname="hebo")
        y += 13.8                                                     # (lines as close as on the slip)
    before = p.get_pixmap(alpha=False)
    box = fitz.Rect(250, 277.8, 375, 293.3)                           # around the middle of the second line only
    po.erase_area(d, 0, box)
    lines = [ln for ln in p.get_text().splitlines() if ln.strip()]
    assert lines[0] == "Government of West Bengal" and lines[-1] == "e-Assessment Slip"
    assert "Registration" not in p.get_text() and "Directorate" in p.get_text() and "Revenue" in p.get_text()
    after = p.get_pixmap(alpha=False)                                 # outside the box the page is as it was
    for yy in list(range(276)) + list(range(295, int(p.rect.height))):
        assert before.samples[yy * before.stride:(yy + 1) * before.stride] == \
            after.samples[yy * after.stride:(yy + 1) * after.stride], yy


def test_a_small_arrow_lists_the_tabs_when_they_dont_fit(app, page, tmp_path):  # noqa: F811
    ed = page.show_tool("edit")
    paths = [_pdf(tmp_path / f"a rather long file name for the tabs number {i}.pdf", 1, f"P{i}") for i in range(9)]
    for p in paths:
        ed.open_path(p)
    pump(app, 0.1)
    ed._tabs_fit()
    assert ed.tabs_overflow() and ed.tabs_more.isVisible()
    ed._fill_docs_menu()
    names = [x.text() for x in ed.docs_m.actions() if x.text()]
    assert [n for n in names if n.endswith(".pdf")] == [os.path.basename(p) for p in paths]
    assert "Open another PDF…" in names
    for _ in range(8):
        ed.doc_tabs.tabCloseRequested.emit(0)
        pump(app, 0.02)
    pump(app, 0.1)
    ed._tabs_fit()
    assert len(ed.docs) == 1 and not ed.tabs_more.isVisible()


# ------------------------------------------------------------------ the typing box wraps as the page does
_TEXT = ("Deed can be registered at any of the offices mentioned on Note: 11 after the payment of the fees "
         "shown in this slip within the time allowed by the rules of the department")


def _cell_pdf(path, width, size=10.0):
    """A table cell whose paragraph was wrapped line by line (as a form generator does), 2 pt inside its rules."""
    lines, cur = [], ""
    for w in _TEXT.split():
        t = (cur + " " + w).strip()
        if fitz.get_text_length(t, "helv", size) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    d = fitz.open()
    p = d.new_page()
    cell = fitz.Rect(70, 98, 74 + width, 98 + 6 + 1.2 * size * len(lines))
    p.draw_rect(cell, color=(0, 0, 0), width=0.6)
    p.draw_rect(fitz.Rect(cell.x1, cell.y0, cell.x1 + 110, cell.y1), color=(0, 0, 0), width=0.6)
    p.insert_text((cell.x1 + 5, cell.y0 + 12), "Other", fontsize=size)
    y = cell.y0 + 3 + size
    for ln in lines:
        p.insert_text((72, y), ln, fontsize=size, fontname="helv")
        y += 1.2 * size
    d.save(str(path))
    return str(path), lines


def _typing_box_lines(ed):
    out, blk = [], ed.inline.document().begin()
    while blk.isValid():
        lay, t = blk.layout(), blk.text()
        for i in range(lay.lineCount()):
            ln = lay.lineAt(i)
            out.append(t[ln.textStart():ln.textStart() + ln.textLength()].strip())
        blk = blk.next()
    return out


@pytest.mark.parametrize("dpi", [96, 90, 102])     # (90 / 102: letters on screen a little wider / narrower – as
def test_the_typing_box_wraps_where_the_page_does(app, page, tmp_path, dpi):  # noqa: F811   # hinting does)
    ed = page.show_tool("edit")
    ed.inline.logicalDpiY = lambda: dpi
    wrong = []
    for width in (150, 168, 186, 204, 222, 240, 258):
        for zoom in (1.0, 1.5):
            path, lines = _cell_pdf(tmp_path / f"cell{width}.pdf", width)
            ed.open_path(path)
            ed.view.set_zoom(zoom)
            pump(app, 0.02)
            blk = next(b for b in pe.text_blocks(ed.session.doc, 0) if b.text.startswith("Deed"))
            ed._select(blk, apply=False)
            ed.inline.set_box_mode(False)                            # typing in it (double-click)
            ed._box_mode_changed(False)
            ed._style_inline()
            pump(app, 0.02)
            if _typing_box_lines(ed) != lines:
                wrong.append((width, zoom, _typing_box_lines(ed)))
            ed.session.dirty = False
            ed.close_file()
    assert not wrong, wrong


# ------------------------------------------------------------------ back to the Reader
def _book(path, pages=6):
    d = fitz.open()
    for i in range(pages):
        d.new_page().insert_text((72, 100), f"Page {i + 1} old words", fontsize=14, fontname="helv")
    d[2].add_highlight_annot(fitz.Rect(70, 85, 200, 105))            # a highlight made in the Reader earlier
    d.save(str(path))
    return str(path)


def test_back_to_the_reader_same_book_same_page_after_saving(app, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp import reader_core as rc
    from udp.gui import pdf_page as gp

    from .test_phase95 import _close, _window
    monkeypatch.setattr(gp, "_PASSWORDS", {})
    w = _window(app, settings, tmp_path)
    try:
        path = _book(tmp_path / "My Book.pdf")
        w.show_page("library")
        lp = w.page("library")
        lp.open_path(path)
        r = lp.reader
        assert r.doc is not None
        r.go(3, force=True)
        pump(app, 0.1)
        assert r.page == 3
        r._to_pdf_tools("edit")                                       # Reader → PDF Tools ▾ → Edit text & pictures
        pump(app, 0.1)
        pdf = w.page("pdf")
        ed = pdf.tools["edit"]
        assert w.current_page() == "pdf" and ed.session.path == path
        assert r.doc is None and r.parked is not None                # (the Reader let go of the file: Windows
        assert pdf.back_b.isVisible()                                #  can't save over a file held open)
        assert pdf.back_b.text() == "Back to the Reader · My Book" and len(pdf.back_b.toolTip()) <= 45
        assert ed.top_row.indexOf(pdf.back_b) == 0                    # (in the tool's top bar)
        blk = next(b for b in pe.text_blocks(ed.session.doc, 3) if b.text.startswith("Page 4"))
        ed.view.go(3)
        ed._select(blk, apply=False)
        ed.t_text.setPlainText("Page 4 NEW words")
        assert ed._apply_text()
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)   # (Overwrite? Yes)
        ed._save()
        assert not ed.session.dirty and "NEW" in fitz.open(path)[3].get_text()
        # another change, not saved: going back asks first – Cancel stays here
        ed._select(next(b for b in pe.text_blocks(ed.session.doc, 3) if b.text.startswith("Page 4")), apply=False)
        ed.t_text.setPlainText("Page 4 UNSAVED words")
        assert ed._apply_text()
        asked = []
        monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(box.text()) or QMessageBox.Cancel)
        pdf.back_b.click()
        pump(app, 0.1)
        assert asked and "aren't saved yet" in asked[0] and w.current_page() == "pdf" and pdf.back_b.isVisible()
        # Don't save: back to the book – the same page, the saved file read again, the highlight still there
        monkeypatch.setattr(QMessageBox, "exec", lambda box: QMessageBox.Discard)
        pdf.back_b.click()
        pump(app, 0.2)
        assert w.current_page() == "library" and lp.stack.currentWidget() is r
        assert r.doc is not None and r.book.path == path and r.page == 3 and r.parked is None
        text = r.doc.doc[3].get_text()
        assert "NEW" in text and "UNSAVED" not in text
        assert [k for _x, k, _c in rc.list_annotations(r.doc, 2)] == ["Highlight"]
        assert not pdf.back_b.isVisible()                            # (used: gone until the next book comes)
        assert ed.session.dirty                                      # (Don't save: the change waits in PDF Tools)
        ed.session.dirty = False
    finally:
        _close(w)


def test_the_library_brings_a_parked_book_back_from_the_menu_too(app, settings, tmp_path):  # noqa: F811
    from .test_phase95 import _close, _window
    w = _window(app, settings, tmp_path)
    try:
        path = _book(tmp_path / "Other.pdf")
        w.show_page("library")
        lp = w.page("library")
        lp.open_path(path)
        lp.reader.go(2, force=True)
        lp.reader._to_pdf_tools("compress")
        pump(app, 0.1)
        pdf = w.page("pdf")
        assert w.current_page() == "pdf" and pdf.current_tool() == "compress" and pdf.back_b.isVisible()
        assert pdf.tools["compress"].head_row.indexOf(pdf.back_b) == 0
        w.show_page("library")                                        # (not the button: the Library in the menu)
        pump(app, 0.2)
        assert lp.reader.doc is not None and lp.reader.page == 2 and lp.stack.currentWidget() is lp.reader
    finally:
        _close(w)


def test_the_back_button_follows_the_tool_shown(app, page, tmp_path, capfd):  # noqa: F811
    a = _pdf(tmp_path / "Some book.pdf", 2, "Alpha")
    page.show_tool("edit").open_path(a)
    page.set_return(a, "Some book")
    ed = page.tools["edit"]
    assert page.back_b.isVisible() and ed.top_row.indexOf(page.back_b) == 0
    comp = page.show_tool("compress")
    assert page.back_b.isVisible() and comp.head_row.indexOf(page.back_b) == 0 and ed.top_row.indexOf(page.back_b) < 0
    page.show_tool("merge")                                           # (a tool without a top bar: not there)
    assert not page.back_b.isVisible()
    page.show_tool("edit")
    assert page.back_b.isVisible() and ed.top_row.indexOf(page.back_b) == 0
    assert "already in a layout" not in capfd.readouterr().err
    page.clear_return()
    assert not page.back_b.isVisible()
