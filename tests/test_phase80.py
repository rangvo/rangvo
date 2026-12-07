"""Phase 80 (the owner's review of PDF Tools): the PDF you are working on follows you from tool to tool, several PDFs
open at once in Edit text & pictures (each with its own unsaved changes and Undo), a new PDF a tool made opens in
the app ("Open here") without losing the one open, unsaved changes are offered to be saved before another tool reads
the file, a file saved by one tool is read again by the others, and a password is asked once."""
import os

import pymupdf as fitz
import pytest
from PySide6.QtWidgets import QMessageBox

from udp.gui import pdf_page as gp

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)


def _pdf(path, pages=3, text="Page"):
    d = fitz.open()
    for i in range(pages):
        d.new_page().insert_text((72, 72), f"{text} {i + 1}", fontsize=14)
    d.save(str(path))
    return str(path)


@pytest.fixture
def page(app, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    monkeypatch.setattr(gp, "_PASSWORDS", {})
    pg = gp.PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    pump(app, 0.2)
    yield pg
    ed = pg.tools.get("edit")
    if ed:
        for d in ed.docs:
            d["session"].dirty = False
    pg.close()


def _answer(monkeypatch, *answers):
    """QMessageBox.question answers these in turn (and records the questions)."""
    asked = []
    seq = list(answers)

    def q(_parent, title, text, *a, **k):
        asked.append(text)
        return seq.pop(0) if seq else QMessageBox.Discard
    monkeypatch.setattr(QMessageBox, "question", staticmethod(q))
    return asked


def _dirty(ed, text="changed"):
    s = ed.session
    s.checkpoint()
    s.doc[0].insert_text((72, 300), text, fontsize=12)


def test_several_pdfs_open_in_edit_each_with_its_changes(app, page, tmp_path):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf", 3, "Alpha"), _pdf(tmp_path / "b.pdf", 2, "Beta")
    ed = page.show_tool("edit")
    ed.open_path(a)
    _dirty(ed, "edited in A")
    assert ed.tabs_row.isVisible() and ed.doc_tabs.count() == 1     # (Phase 109.5: a tab from the first PDF)
    ed.open_path(b)                                         # (A stays open, unsaved, no question)
    assert len(ed.docs) == 2 and ed.session.path == b and ed.tabs_row.isVisible()
    # (Phase 109.5: the tabs show it – the "2 open · 1 unsaved" button is gone)
    assert [ed.doc_tabs.tabText(i) for i in range(2)] == ["a.pdf •", "b.pdf"] and ed.file.accepted == b
    assert ed.view.doc.page_count == 2 and not ed.undo_b.isEnabled()
    ed.view.go(1)
    ed.switch_to(0)
    assert ed.session.path == a and "edited in A" in ed.session.doc[0].get_text() and ed.undo_b.isEnabled()
    ed.next_doc(1)
    assert ed.session.path == b and ed.view.pno == 1          # (where you were in B)
    ed.open_path(a)                                         # (open already: switched to, not opened twice)
    assert len(ed.docs) == 2 and ed.session.path == a
    ed._fill_docs_menu()
    texts = [x.text() for x in ed.docs_m.actions() if x.text()]
    assert texts[0] == "a.pdf  •  not saved" and texts[1] == "b.pdf" and "Open another PDF…" in texts
    ed.session.undo()
    ed.session.dirty = False
    ed.file.closed.emit()                                   # (✕: A closes, B shows)
    pump(app, 0.1)
    assert [d["session"].path for d in ed.docs] == [b] and ed.session.path == b and page.current_pdf == b
    ed.file.closed.emit()
    pump(app, 0.1)
    assert ed.session is None and not ed.docs and page.current_pdf == ""


def test_the_open_pdf_follows_you_to_every_tool(app, page, tmp_path):  # noqa: F811
    a = _pdf(tmp_path / "a.pdf")
    page.show_tool("edit").open_path(a)
    for key in sorted(gp.SHARED_TOOLS - {"edit"}):
        t = page.show_tool(key)
        pump(app, 0.05)
        assert os.path.samefile(t.loaded_path() or t.file.path, a), key
    assert page.show_tool("merge").table.rowCount() == 1        # (merge: it comes first)
    assert page.show_tool("compare").new.path == a              # (2.42.2: the PDF you worked on is "your version")
    assert page.show_tool("to").list.count() == 0               # (Convert to PDF: not needed – it is a PDF)
    # a PDF opened in another tool becomes the one you work on – Edit opens it next to the others
    b = _pdf(tmp_path / "b.pdf", 2)
    page.show_tool("compress").open_path(b)
    assert page.current_pdf == b
    ed = page.show_tool("edit")
    assert [os.path.basename(d["session"].path) for d in ed.docs] == ["a.pdf", "b.pdf"] and ed.session.path == b
    # from the menu: the tool you pick shows the PDF at once
    page.nav.setCurrentRow([k for k, *_ in gp.TOOLS].index("docinfo"))
    pump(app, 0.1)
    assert page.tools["docinfo"].path == b


def test_unsaved_edits_are_offered_before_another_tool_reads_the_file(app, page, tmp_path, monkeypatch):  # noqa: F811
    a = _pdf(tmp_path / "a.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    _dirty(ed, "NEWTEXT")
    asked = _answer(monkeypatch, QMessageBox.Cancel)
    assert page.show_tool("docinfo") is ed and page.current_tool() == "edit"          # (Cancel: you stay)
    assert "aren't saved yet" in asked[0]
    _answer(monkeypatch, QMessageBox.No)                      # (Not now: unsaved, the tool reads the saved file)
    di = page.show_tool("docinfo")
    assert ed.session.dirty and "NEWTEXT" not in di.doc[0].get_text()
    _answer(monkeypatch, QMessageBox.Save)
    page.show_tool("edit")
    di = page.show_tool("docinfo")                            # (Save: written into the file, the tool reads it)
    assert not ed.session.dirty and "NEWTEXT" in fitz.open(a)[0].get_text()
    assert "NEWTEXT" in di.doc[0].get_text()
    # nothing unsaved: no question
    asked = _answer(monkeypatch)
    page.show_tool("compress")
    assert not asked


def test_a_file_saved_by_another_tool_is_read_again(app, page, tmp_path, monkeypatch):  # noqa: F811
    a = _pdf(tmp_path / "a.pdf", 3)
    ed = page.show_tool("edit")
    ed.open_path(a)
    di = page.show_tool("docinfo")
    di.toc = [[1, "Chapter one", 1]]
    di.dirty = True
    assert di.save()
    ed = page.show_tool("edit")                               # (Edit had nothing unsaved: it reads the new file)
    assert ed.session.doc.get_toc() == [[1, "Chapter one", 1]]
    # with unsaved edits in Edit, the file changed elsewhere: Edit says so instead of losing either
    _dirty(ed)
    _answer(monkeypatch, QMessageBox.No)
    di = page.show_tool("docinfo")
    di.toc = [[1, "Another", 1]]
    di.dirty = True
    di.save()
    ed = page.show_tool("edit")
    assert ed.session.dirty and "changed by another tool" in ed.result.msg.text()


def test_a_tool_with_unsaved_changes_to_another_pdf_keeps_them(app, page, tmp_path, monkeypatch):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf"), _pdf(tmp_path / "b.pdf")
    rv = page.show_tool("review")
    rv.open_path(b)
    rv.dirty = True                                           # (comments on B, not saved)
    asked = _answer(monkeypatch, QMessageBox.No)              # (leaving: "save first?" – not now)
    page.show_tool("edit").open_path(a)
    assert asked and "b.pdf has changes" in asked[0]
    rv = page.show_tool("review")
    assert rv.path == b and "unsaved changes to b.pdf" in rv.result.msg.text()
    rv.dirty = False


def test_open_here_keeps_the_pdf_you_had_open(app, page, tmp_path, monkeypatch):  # noqa: F811
    a = _pdf(tmp_path / "a.pdf", 4)
    ed = page.show_tool("edit")
    ed.open_path(a)
    _dirty(ed)
    _answer(monkeypatch, QMessageBox.No)
    c = page.show_tool("compress")
    asked = _answer(monkeypatch)
    c.result.done("Done", [str(tmp_path / "nothing.pdf")])
    assert not c.result.here_b.isVisible()                    # (no such file)
    out = _pdf(tmp_path / "a_compressed.pdf", 4)
    c.result.done("Done", [out])
    assert c.result.here_b.isVisible() and c.result.here_b.text() == "Open here"
    c.result.here_b.click()
    ed = page.tools["edit"]
    assert page.current_tool() == "edit" and len(ed.docs) == 2 and ed.session.path == out
    assert ed.docs[0]["session"].dirty                        # (the first PDF and its changes are still there)
    assert not asked
    c.result.done("Saved as Word", [str(tmp_path / "x.docx")])
    assert not c.result.here_b.isVisible()                    # (only PDFs open here)
    assert ed.result.open_here is None


def test_closing_the_app_asks_about_every_unsaved_pdf(app, page, tmp_path, monkeypatch):  # noqa: F811
    a, b, c = _pdf(tmp_path / "a.pdf"), _pdf(tmp_path / "b.pdf"), _pdf(tmp_path / "c.pdf")
    ed = page.show_tool("edit")
    for p in (a, b, c):
        ed.open_path(p)
        if p != b:
            _dirty(ed)
    asked = _answer(monkeypatch, QMessageBox.Discard, QMessageBox.Cancel)
    assert not page.shutdown()                                # (the second one: Cancel)
    assert [os.path.basename(x.split("Save the changes to ")[1].rstrip("?")) for x in asked] == ["a.pdf", "c.pdf"]
    asked = _answer(monkeypatch, QMessageBox.Discard, QMessageBox.Discard)
    assert page.shutdown()


def test_a_password_is_asked_once(app, page, tmp_path, monkeypatch):  # noqa: F811
    d = fitz.open()
    d.new_page().insert_text((72, 72), "Secret")
    p = str(tmp_path / "locked.pdf")
    d.save(p, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="pw1", owner_pw="own1")
    asks = []

    def ask(_parent, _path):
        asks.append(1)
        return "own1"
    monkeypatch.setattr(gp, "ask_password", ask)
    monkeypatch.setattr(gp.QInputDialog, "getText", staticmethod(lambda *a, **k: ("own1", True)))
    page.show_tool("edit").open_path(p)
    for key in ("docinfo", "review", "pagesetup", "compress"):
        page.show_tool(key)
    c = page.tools["compress"]
    assert gp.password_for(c, p, "modify") == "own1"
    assert len(asks) <= 1                                     # (asked when Edit opened it – then remembered)


def test_save_as_onto_another_open_pdf_is_refused(app, page, tmp_path, monkeypatch):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf"), _pdf(tmp_path / "b.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    ed.open_path(b)
    told = []
    monkeypatch.setattr(gp.QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (a_path, "")))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: told.append(a[2])))
    a_path = a
    ed._save_as()
    assert told and "open here as another PDF" in told[0]
    assert fitz.open(a)[0].get_text().startswith("Page 1")
