"""Phase 106 – shell comfort: the status bar follows the page (the Reader: page and %; PDF Tools: page, paper size,
zoom and the things on the page; the download speed only while something downloads; the Limit box only on Downloads
and the Link Grabber); Ctrl+K opens Find anything (Find Files: Ctrl+9); typing on the side menu or its Find anything box
goes straight into Find anything; Downloads' three drop-downs fold into one Filters menu when the row is narrow; only
the page on screen sets the window's smallest width (after PDF Tools the window needed 1,502 px)."""
import os
import time

import pymupdf as fitz
import pytest

from .test_phase87 import qapp, win  # noqa: F401  (the shared main-window fixture)


def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _pdf(path, pages=3, w=595, h=842):
    d = fitz.open()
    for i in range(pages):
        p = d.new_page(width=w, height=h)
        p.insert_text((72, 90), f"Page {i + 1} heading", fontsize=18)
        p.insert_text((72, 130), "A line of text.", fontsize=11)
    d.save(path)
    return str(path)


# ================================================================== keys
def test_ctrl_k_is_find_anything_and_find_files_has_a_number():
    from udp import app_keys as ak
    m = ak.keymap({})
    assert m["app.global_search"] == ["Ctrl+K", "Ctrl+Shift+F"] and m["app.find_files"] == ["Ctrl+3"]   # (Phase 141: in order)
    seen = {}
    for a, area, *_r in ak.ACTIONS:
        for k in m.get(a, []):
            if area == "app":
                assert k not in seen, (k, a, seen.get(k))
                seen[k] = a
    assert ak.clash(m, "editor.save", "Ctrl+3") == "app.find_files"


def test_paper_names():
    from udp.gui.pdf_page import paper_name
    assert paper_name(fitz.Rect(0, 0, 595, 842)) == "A4 (210 × 297 mm)"
    assert paper_name(fitz.Rect(0, 0, 842, 595)) == "A4 landscape (297 × 210 mm)"
    assert paper_name(fitz.Rect(0, 0, 612, 792)).startswith("Letter (")
    assert paper_name(fitz.Rect(0, 0, 500, 500)) == "176 × 176 mm"


# ================================================================== the window
def test_the_status_bar_follows_the_page(qapp, win, tmp_path, monkeypatch):  # noqa: F811
    w = win
    monkeypatch.setattr(w.m, "active_count", lambda: 0)          # (nothing downloading)
    w.show_page("downloads")
    w._tick()
    assert w.limit_combo.isVisibleTo(w) and w.speed_label.isVisibleTo(w) and w.page_label.text() == ""
    w.show_page("grabber")
    w._tick()
    assert w.limit_combo.isVisibleTo(w)
    # PDF Tools: where you are on the page – no download speed (nothing downloads), no Limit box
    pdf = _pdf(tmp_path / "Report.pdf")
    w.show_page("pdf")
    w.page("pdf").open_path(pdf, "edit")
    _pump(qapp, 0.8)
    w._tick()
    text = w.page_label.text()
    assert text.startswith("Page 1 of 3") and "A4 (210 × 297 mm)" in text and " %" in text, text
    assert "things on this page" in text or "thing on this page" in text
    assert not w.limit_combo.isVisibleTo(w) and not w.speed_label.isVisibleTo(w)
    # something downloading: its speed shows on every page (the Limit box still only where downloads are)
    monkeypatch.setattr(w.m, "active_count", lambda: 1)
    w._tick()
    assert w.speed_label.isVisibleTo(w) and w.active_label.isVisibleTo(w) and not w.limit_combo.isVisibleTo(w)
    # the Reader: the book, the page and how far
    lib = w.library()
    b = lib.add(pdf)
    w.show_page("library")
    lp = w.page("library")
    lp.open_book(b.id)
    _pump(qapp, 0.8)
    lp.reader.go(1)
    _pump(qapp, 0.3)
    w._tick()
    assert w.page_label.text().endswith("page 2 of 3  ·  67 %"), w.page_label.text()
    # a page with nothing to say: an empty line (and a page whose line fails never breaks the bar)
    lp.status_text = lambda: 1 / 0
    w._tick()
    assert w.page_label.text() == ""


def test_the_window_fits_1366_after_pdf_tools(qapp, win, tmp_path):  # noqa: F811
    w = win
    w.show_page("pdf")
    w.page("pdf").open_path(_pdf(tmp_path / "x.pdf"), "edit")
    _pump(qapp, 0.6)
    for key in ("pdf", "library", "downloads", "grabber", "search"):
        w.show_page(key)
        _pump(qapp, 0.2)
        assert w.minimumSizeHint().width() <= 1366, (key, w.minimumSizeHint().width())


def test_typing_on_the_side_menu_goes_into_find_anything(qapp, win, monkeypatch):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    w = win
    got = []
    monkeypatch.setattr(w, "find_anything", lambda text="": got.append(text))
    w.side_find.setFocus()
    QTest.keyClicks(w.side_find, "s")
    QTest.keyClick(w.side_find, Qt.Key_Return)
    w.nav.setFocus()
    QTest.keyClicks(w.nav, "c")
    QTest.keyClick(w.nav, Qt.Key_Down)                 # (the arrows still move in the menu)
    QTest.keyClick(w.nav, Qt.Key_K, Qt.ControlModifier)   # (Ctrl+K: Find anything, empty)
    assert got == ["s", "", "c", ""]
    assert w.side_find.focusPolicy() == Qt.StrongFocus and "Ctrl+K" in w.side_find.toolTip()


def test_find_anything_keeps_the_first_letter_unselected(qapp, win):  # noqa: F811
    from udp.gui.find_anything import FindAnything
    dlg = FindAnything(win, "c")
    dlg.show()
    _pump(qapp, 0.2)
    assert dlg.box.text() == "c" and not dlg.box.hasSelectedText() and dlg.box.cursorPosition() == 1
    dlg.close()


def test_downloads_filters_fold_into_one_menu(qapp, win, monkeypatch):  # noqa: F811
    w = win
    w.show_page("downloads")
    _pump(qapp, 0.2)
    dv = w.downloads
    assert dv.width() < dv._row_needs()                  # (1366 px: the row hasn't room for all three)
    dv.fit_filters()
    assert dv.filters_b.isVisibleTo(dv) and not dv.category.isVisibleTo(dv) and dv.filters_b.text() == "Filters"
    dv._fill_filters_menu()
    subs = [a.menu() for a in dv.filters_menu.actions()]
    assert [s.title().split(":")[0] for s in subs] == ["File type", "Website", "Queue"]
    docs = next(a for a in subs[0].actions() if a.text() == "Documents")
    docs.trigger()
    assert dv.model.category == "Documents" and dv.filters_b.text() == "Filters · 1"
    dv._fill_filters_menu()
    assert next(a for a in dv.filters_menu.actions()[0].menu().actions() if a.text() == "Documents").isChecked()
    dv.filters_menu.actions()[0].menu().actions()[0].trigger()           # All types again
    assert dv.model.category == "" and dv.filters_b.text() == "Filters"
    # a wide window: the three drop-downs themselves
    monkeypatch.setattr(dv, "_row_needs", lambda: 600)
    dv.fit_filters()
    assert not dv.filters_b.isVisibleTo(dv) and dv.category.isVisibleTo(dv) and dv.queue_box.isVisibleTo(dv)


@pytest.mark.parametrize("ext", [".pdf"])
def test_the_status_line_skips_a_closed_document(qapp, win, tmp_path, ext):  # noqa: F811
    w = win
    w.show_page("pdf")
    pg = w.page("pdf")
    assert pg.status_text() == ""                                         # nothing open
    pg.open_path(_pdf(tmp_path / f"y{ext}", pages=1, w=842, h=595), "edit")
    _pump(qapp, 0.6)
    assert "A4 landscape" in pg.status_text() and os.path.exists(tmp_path / f"y{ext}")
