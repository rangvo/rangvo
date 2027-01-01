"""30 Dec 2026, his word: "check every button". What the buttons of PDF Tools did without saying it: a file was "redacted" with
nothing removed, or "protected" without a password; and buttons that work on something chosen did nothing at all."""
from __future__ import annotations

import io
import os
import time

import pymupdf as fitz
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton

from tests.test_phase85 import qapp_85  # noqa: F401
from tests.test_phase99 import win  # noqa: F401
from udp import ocr
from udp import pdf_tools as pt
from udp.gui import ready


def _wait(app, ok, s=40):
    end = time.monotonic() + s
    while not ok() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return ok()


def _letter(path, scan=False):
    d = fitz.open()
    p = d.new_page()
    p.insert_text((60, 100), "Dear Ravi Sharma,", fontsize=18)
    p.insert_text((60, 140), "please pay the bill of the garden until Monday.", fontsize=18)
    if scan:
        png = p.get_pixmap(dpi=200).tobytes("png")
        d = fitz.open()
        d.new_page().insert_image(fitz.Rect(0, 0, 595, 842), stream=png)
    d.save(str(path))
    return str(path)


def _tool(app, w, path, key):
    w.show_page("pdf")
    page = w.page_widgets["pdf"]
    page.open_path(path)
    page.show_tool(key)
    t = page.tool(key)
    assert _wait(app, lambda: t.file.path == path)
    ready.refresh()
    return t


def _button(t, words):
    return next(b for b in t.findChildren(QAbstractButton) if b.text().replace("&&", "&") == words and b.isVisible())


def _press(app, b):
    ready.refresh()
    QTest.mouseClick(b, Qt.LeftButton)
    app.processEvents()


def test_words_typed_are_removed_with_one_click(qapp_85, win, tmp_path):  # noqa: F811
    t = _tool(qapp_85, win, _letter(tmp_path / "a.pdf"), "redact")
    t.terms.setPlainText("Ravi\nMeena")
    _press(qapp_85, _button(t, "Redact & save"))                    # (Find was never pressed)
    out = str(tmp_path / "a_redacted.pdf")
    assert _wait(qapp_85, lambda: "Saved" in t.result.msg.text()), t.result.msg.text()
    said = t.result.msg.text()
    assert "1 place removed" in said and "Not in this PDF: “Meena”" in said
    text = fitz.open(out)[0].get_text()
    assert "Ravi" not in text and "Sharma" in text and "garden" in text


def test_nothing_is_saved_as_redacted_when_nothing_was_found(qapp_85, win, tmp_path):  # noqa: F811
    t = _tool(qapp_85, win, _letter(tmp_path / "a.pdf"), "redact")
    t.terms.setPlainText("Meena")
    _press(qapp_85, _button(t, "Redact & save"))
    assert _wait(qapp_85, lambda: "Nothing was saved" in t.result.msg.text()), t.result.msg.text()
    assert "“Meena”" in t.result.msg.text() and not os.path.exists(tmp_path / "a_redacted.pdf")


def test_a_mark_that_is_unticked_stays(qapp_85, win, tmp_path):  # noqa: F811
    t = _tool(qapp_85, win, _letter(tmp_path / "a.pdf"), "redact")
    t.terms.setPlainText("Ravi\ngarden")
    _press(qapp_85, _button(t, "Find"))
    assert t.list.count() == 2
    t.list.item(0).setCheckState(Qt.Unchecked)
    _press(qapp_85, _button(t, "Redact & save"))
    assert _wait(qapp_85, lambda: "1 place removed" in t.result.msg.text()), t.result.msg.text()
    text = fitz.open(str(tmp_path / "a_redacted.pdf"))[0].get_text()
    assert "Ravi" in text and "garden" not in text


@pytest.mark.skipif("eng" not in ocr.installed_languages(), reason="needs the English reading file")
def test_words_in_a_scan_are_found_and_their_pixels_go(tmp_path):
    src = _letter(tmp_path / "s.pdf", scan=True)
    got = pt.find_everywhere(src, ["Ravi", "Meena"])
    assert got["read"] == [0] and not got["unread"] and [m.text for m in got["marks"]] == ["Ravi"]
    out = pt.redact(src, str(tmp_path / "o.pdf"), got["marks"], terms=["Ravi"])
    r = fitz.Rect(got["marks"][0].rect)
    from PIL import Image
    pix = fitz.open(out)[0].get_pixmap(clip=r + (2, 2, -2, -2), dpi=100)
    im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
    assert max(im.getdata()) < 40                                   # black all over: nothing of the name is left
    again = pt.find_everywhere(out, ["Ravi", "garden"])
    assert "Ravi" not in {m.text for m in again["marks"]} and "garden" in {m.text for m in again["marks"]}


def test_a_lock_needs_a_password(qapp_85, win, tmp_path):  # noqa: F811
    t = _tool(qapp_85, win, _letter(tmp_path / "a.pdf"), "protect")
    out = str(tmp_path / "a_protected.pdf")
    _press(qapp_85, _button(t, "Lock (AES-256)"))
    assert "Type the password first" in t.result.msg.text() and not os.path.exists(out)
    t.open_pw.setText("river")
    t.open_pw2.setText("river")
    _press(qapp_85, _button(t, "Lock (AES-256)"))
    assert _wait(qapp_85, lambda: "Saved" in t.result.msg.text()), t.result.msg.text()
    assert "without a password" not in t.result.msg.text()
    d = fitz.open(out)
    assert d.needs_pass and d.authenticate("river")


def test_only_a_permissions_password_is_said_plainly(qapp_85, win, tmp_path):  # noqa: F811
    t = _tool(qapp_85, win, _letter(tmp_path / "a.pdf"), "protect")
    t.owner_pw.setText("boss")
    _press(qapp_85, _button(t, "Lock (AES-256)"))
    assert _wait(qapp_85, lambda: "Saved" in t.result.msg.text()), t.result.msg.text()
    assert "opens without a password" in t.result.msg.text()


@pytest.mark.parametrize("key, words, why", [
    ("review", "Edit…", "comment"), ("review", "Done", "comment"), ("review", "Delete", "comment"), ("review", "Reply…", "comment"),
    ("review", "Summary…", "comments"), ("fillsign", "Change text…", "text"), ("fillsign", "Remove", "added"),
    ("fillsign", "Save signed copy", "Add something"), ("forms", "Clear answers", "no boxes"), ("redact", "Clear marks", "marked")])
def test_a_button_says_what_it_waits_for(qapp_85, win, tmp_path, key, words, why):  # noqa: F811
    t = _tool(qapp_85, win, _letter(tmp_path / "a.pdf"), key)
    b = _button(t, words)
    ready.refresh()
    assert ready.waiting(b) and why in b.toolTip(), b.toolTip()


def test_it_works_once_something_is_chosen(qapp_85, win, tmp_path):  # noqa: F811
    p = _letter(tmp_path / "a.pdf")
    d = fitz.open(p)
    d[0].add_text_annot((100, 300), "look here")
    d.saveIncr()
    t = _tool(qapp_85, win, p, "review")
    assert t.tree.topLevelItemCount() == 1
    t.tree.setCurrentItem(t.tree.topLevelItem(0))
    b = _button(t, "Delete")
    ready.refresh()
    assert not ready.waiting(b)
    _press(qapp_85, b)
    assert t.tree.topLevelItemCount() == 0
    ready.refresh()
    assert ready.waiting(b)
    t.dirty = False


def test_merge_and_its_list(qapp_85, win, tmp_path):  # noqa: F811
    t = _tool_merge(qapp_85, win, tmp_path)
    b = _button(t, "Remove")
    t.table.clearSelection()
    ready.refresh()
    assert ready.waiting(b) and "Choose a file" in b.toolTip()
    t.table.selectRow(0)
    ready.refresh()
    assert not ready.waiting(b)


def _tool_merge(app, w, tmp_path):
    w.show_page("pdf")
    page = w.page_widgets["pdf"]
    page.open_path(_letter(tmp_path / "a.pdf"))
    page.show_tool("merge")
    t = page.tool("merge")
    assert _wait(app, lambda: t.table.rowCount() == 1)
    return t


def test_sync_asks_for_the_folder_and_goes_on(qapp_85, win, tmp_path, monkeypatch):  # noqa: F811
    """Before: a message that sent the user to Settings → Library."""
    from udp.gui import library_page as lp
    win.show_page("library")
    page = win.page_widgets["library"]
    d = tmp_path / "cloud"
    d.mkdir()
    page.s.library_sync_folder = page.s.webdav_url = ""
    boxes = []
    monkeypatch.setattr(lp.QMessageBox, "information", lambda *a, **k: boxes.append(a[2]))
    monkeypatch.setattr(lp.QFileDialog, "getExistingDirectory", lambda *a, **k: str(d))
    _press(qapp_85, page.sync_b)
    assert _wait(qapp_85, lambda: "Synced" in win.statusBar().currentMessage())
    assert page.s.library_sync_folder == str(d) and not boxes and any(d.iterdir())
    monkeypatch.setattr(lp.QFileDialog, "getExistingDirectory", lambda *a, **k: "")
    page.s.library_sync_folder = ""
    _press(qapp_85, page.sync_b)                                     # (Cancel: nothing happens, nothing is said)
    assert not boxes and page.sync_b.isEnabled() and page.s.library_sync_folder == ""


def test_sign_without_a_certificate_opens_the_window_that_makes_one(qapp_85, win, tmp_path, monkeypatch):  # noqa: F811
    from udp.gui import pdf_extras as px
    monkeypatch.setattr(px.ps, "my_certificates", lambda: [])
    opened, boxes = [], []
    monkeypatch.setattr(px.CertDialog, "exec", lambda self: opened.append(1) or 0)
    monkeypatch.setattr(px.QMessageBox, "information", lambda *a, **k: boxes.append(a[2]))
    t = _tool(qapp_85, win, _letter(tmp_path / "a.pdf"), "sign")
    t.picker.s.sign_with = ""
    t.picker.reload()
    assert t.picker.spec() is None
    assert opened == [1] and not boxes


def test_save_with_nothing_changed_asks_nothing(qapp_85, win, tmp_path, monkeypatch):  # noqa: F811
    from udp.gui import pdf_page as pp
    p = _letter(tmp_path / "a.pdf")
    t = _tool(qapp_85, win, p, "edit")
    before = os.path.getmtime(p)
    monkeypatch.setattr(pp.QMessageBox, "question", lambda *a, **k: pytest.fail("asked"))
    t._save()
    assert "nothing has changed" in t.result.msg.text() and os.path.getmtime(p) == before


def test_the_pages_stand_beside_a_form_and_show_the_result(qapp_85, win, tmp_path, monkeypatch):  # noqa: F811
    """Before: Crop, headers, Split … beside an empty half of the window; the result was nowhere to be seen."""
    from udp.gui import pdf_page as pp
    monkeypatch.setattr(pp.QMessageBox, "question", lambda *a, **k: pp.QMessageBox.Discard)
    p = _letter(tmp_path / "a.pdf")
    win.resize(1600, 900)
    t = _tool(qapp_85, win, p, "pagesetup")
    from udp.gui.pages_beside import PagesBeside
    side = t.parentWidget()
    assert isinstance(side, PagesBeside)
    assert _wait(qapp_85, lambda: side.view is not None and side.view.isVisible() and side.view.doc is not None, 5)
    before = tuple(side.view.doc[0].rect)
    _press(qapp_85, next(b for b in t.findChildren(QAbstractButton) if b.text() == "Crop" and b.isVisible() and
                         b.objectName() == "primary"))
    assert _wait(qapp_85, lambda: "Cropped" in t.result.msg.text()), t.result.msg.text()
    assert _wait(qapp_85, lambda: side.view.doc is not None and tuple(side.view.doc[0].rect) != before, 5)
    ed = win.page_widgets["pdf"].tool("edit")
    assert side.view.doc is ed.session.doc                          # (what is open, not saved yet)
    win.page_widgets["pdf"].show_tool("redact")
    assert _wait(qapp_85, lambda: side.view.doc is None, 5)         # (nothing is held while it isn't shown)
    win.resize(1000, 700)
    win.page_widgets["pdf"].show_tool("split")
    s2 = win.page_widgets["pdf"].tool("split").parentWidget()
    assert _wait(qapp_85, lambda: s2.isVisible(), 5)
    _wait(qapp_85, lambda: False, 0.4)
    assert s2.view is None or not s2.view.isVisible()               # (no room: the form alone)
    ed.session.dirty = False


def test_the_languages_show_their_boxes(qapp_85):  # noqa: F811
    from udp.gui import theme
    qss = theme.build_qss()                                          # (dark: a box that isn't ticked could not be seen)
    assert "QListView::indicator" in qss and "QTreeView::indicator:checked" in qss
