"""Phase 111 – PDF tabs: the PDFs open in Edit text & pictures show as tabs (from two PDFs on) – click to switch, ✕ or
a middle click to close, drag to reorder, a dot on a PDF with unsaved changes. Each PDF keeps its page, its unsaved
changes and its Undo (Phase 80). (Phase 109.5: the list button is gone – tabs only, with a ▾ when they don't all
fit; tests/test_phase109_5.py.)"""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from udp.gui import pdf_page as gp

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)
from .test_phase80 import _answer, _dirty, _pdf, page  # noqa: F401  (page: PDF Tools showing)


def names(ed):
    return [ed.doc_tabs.tabText(i) for i in range(ed.doc_tabs.count())]


def test_tabs_show_from_two_pdfs_on_and_name_each_pdf(app, page, tmp_path):  # noqa: F811
    a, b, c = (_pdf(tmp_path / f"{n}.pdf", 3, n) for n in ("a", "b", "c"))
    ed = page.show_tool("edit")
    assert not ed.tabs_row.isVisible()
    ed.open_path(a)
    assert ed.tabs_row.isVisible() and ed.doc_tabs.count() == 1              # (Phase 109.5: a tab from the first PDF)
    ed.open_path(b)
    ed.open_path(c)
    assert ed.tabs_row.isVisible() and names(ed) == ["a.pdf", "b.pdf", "c.pdf"]
    assert ed.doc_tabs.currentIndex() == 2 and ed.doc_tabs.tabToolTip(0) == a
    assert ed.doc_tabs.tabsClosable() and ed.doc_tabs.isMovable()
    assert not hasattr(ed, "docs_b")                                         # (Phase 109.5: tabs only)


def test_clicking_a_tab_switches_and_each_pdf_keeps_its_own_state(app, page, tmp_path):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf", 3, "Alpha"), _pdf(tmp_path / "b.pdf", 4, "Beta")
    ed = page.show_tool("edit")
    ed.open_path(a)
    ed.view.go(2)
    _dirty(ed, "edited in A")
    ed._update_buttons()
    ed.open_path(b)
    ed.view.go(3)
    assert names(ed) == ["a.pdf •", "b.pdf"]                                 # a dot: A has changes not saved yet
    ed.doc_tabs.setCurrentIndex(0)
    assert ed.session.path == a and ed.view.pno == 2 and ed.undo_b.isEnabled()
    assert "edited in A" in ed.session.doc[0].get_text()
    ed.doc_tabs.setCurrentIndex(1)
    assert ed.session.path == b and ed.view.pno == 3 and not ed.undo_b.isEnabled()
    ed.switch_to(0)                                                          # (other ways to switch move the tab too)
    assert ed.doc_tabs.currentIndex() == 0
    ed.next_doc(1)
    assert ed.doc_tabs.currentIndex() == 1


def test_the_dot_goes_when_the_changes_are_saved(app, page, tmp_path):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf"), _pdf(tmp_path / "b.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    ed.open_path(b)
    ed.switch_to(0)
    _dirty(ed)
    ed._update_buttons()
    assert names(ed)[0] == "a.pdf •"
    ed.session.undo()
    ed.session.dirty = False
    ed._update_buttons()
    assert names(ed) == ["a.pdf", "b.pdf"]


def test_the_x_on_a_tab_closes_that_pdf_and_asks_about_changes(app, page, tmp_path, monkeypatch):  # noqa: F811
    a, b, c = (_pdf(tmp_path / f"{n}.pdf", 2, n) for n in ("a", "b", "c"))
    ed = page.show_tool("edit")
    for p in (a, b, c):
        ed.open_path(p)
    ed.switch_to(0)
    ed.doc_tabs.tabCloseRequested.emit(1)                                    # B: not the one showing, nothing unsaved
    pump(app, 0.1)
    assert [d["session"].path for d in ed.docs] == [a, c] and names(ed) == ["a.pdf", "c.pdf"]
    assert ed.session.path == a and ed.doc_tabs.currentIndex() == 0          # (the PDF that was showing still is)
    ed.switch_to(1)
    _dirty(ed)
    asked = _answer(monkeypatch, QMessageBox.Cancel)
    ed.doc_tabs.tabCloseRequested.emit(1)
    assert asked and "c.pdf" in asked[0] and len(ed.docs) == 2 and ed.session.path == c     # Cancel: stays open
    _answer(monkeypatch, QMessageBox.Discard)
    ed.doc_tabs.tabCloseRequested.emit(1)
    pump(app, 0.1)
    assert [d["session"].path for d in ed.docs] == [a] and ed.doc_tabs.count() == 1        # one left: its tab
    assert ed.session.path == a


def test_a_middle_click_closes_a_tab(app, page, tmp_path):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf"), _pdf(tmp_path / "b.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    ed.open_path(b)
    r = ed.doc_tabs.tabRect(0)
    QTest.mouseClick(ed.doc_tabs, Qt.MiddleButton, Qt.NoModifier, QPoint(r.center().x(), r.center().y()))
    pump(app, 0.1)
    assert [d["session"].path for d in ed.docs] == [b]


def test_dragging_a_tab_reorders_the_pdfs(app, page, tmp_path):  # noqa: F811
    a, b, c = (_pdf(tmp_path / f"{n}.pdf", 2, n) for n in ("a", "b", "c"))
    ed = page.show_tool("edit")
    for p in (a, b, c):
        ed.open_path(p)
    ed.doc_tabs.moveTab(0, 2)                                                # (what a drag does)
    assert [d["session"].path for d in ed.docs] == [b, c, a] and names(ed) == ["b.pdf", "c.pdf", "a.pdf"]
    assert ed.session.path == c and ed.current_index() == 1 and ed.doc_tabs.currentIndex() == 1
    ed.next_doc(1)
    assert ed.session.path == a                                              # Ctrl+Tab follows the new order


def test_opening_an_open_pdf_again_adds_no_tab_and_the_plus_opens_another(app, page, tmp_path, monkeypatch):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf"), _pdf(tmp_path / "b.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    ed.open_path(b)
    ed.open_path(a)
    assert ed.doc_tabs.count() == 2 and ed.doc_tabs.currentIndex() == 0
    c = _pdf(tmp_path / "c.pdf")
    monkeypatch.setattr(gp.QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (c, "")))
    ed.tab_add.click()
    assert names(ed) == ["a.pdf", "b.pdf", "c.pdf"] and ed.session.path == c


def test_closing_the_last_tabs_leaves_an_empty_editor(app, page, tmp_path):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf"), _pdf(tmp_path / "b.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    ed.open_path(b)
    ed.doc_tabs.tabCloseRequested.emit(0)
    ed.doc_tabs.tabCloseRequested.emit(0) if ed.doc_tabs.count() else ed.file.closed.emit()
    pump(app, 0.1)
    assert ed.session is None and not ed.docs and not ed.tabs_row.isVisible()
    ed.open_path(a)                                                          # and it opens PDFs again as before
    assert ed.session.path == a and ed.doc_tabs.count() == 1
