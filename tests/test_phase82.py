"""Phase 82 – never lose your work: unsaved PDF changes (Edit text & pictures, Comment & mark up, Forms) are copied to
the recovery folder every few seconds; saved / closed / discarded ones are removed; after a crash or a power cut the
next start offers them back (Restore opens them in Edit, unsaved, Save writes to their own files)."""
import json
import os
import time

import pymupdf as fitz
import pytest
from PySide6.QtWidgets import QMessageBox

from udp import recovery
from udp.gui import pdf_page as gp

from .test_phase34 import app, pump  # noqa: F401  (app: the shared Qt fixture)


def _pdf(path, pages=2, text="Page"):
    d = fitz.open()
    for i in range(pages):
        d.new_page().insert_text((72, 72), f"{text} {i + 1}", fontsize=14)
    d.save(str(path))
    return str(path)


@pytest.fixture(autouse=True)
def clean():
    for m in recovery.entries():
        recovery.remove(m["key"])
    yield
    for m in recovery.entries():
        recovery.remove(m["key"])


@pytest.fixture
def page(app, monkeypatch):  # noqa: F811
    from udp import config
    monkeypatch.setattr(gp, "_PASSWORDS", {})
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Discard))
    pg = gp.PdfToolsPage(config.Settings())
    pg.resize(1366, 768)
    pg.show()
    pump(app, 0.1)
    yield pg
    ed = pg.tools.get("edit")
    for d in (ed.docs if ed else []):
        d["session"].dirty = False
    pg.close()


def _change(ed, text="CHANGED"):
    s = ed.session
    s.checkpoint()
    s.doc[0].insert_text((72, 300), text, fontsize=12)


def test_unsaved_edits_are_copied_and_removed_once_saved(app, page, tmp_path):  # noqa: F811
    a = _pdf(tmp_path / "a.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    assert page.autosave() == 0 and not recovery.entries()          # (nothing changed: nothing copied)
    _change(ed)
    assert page.autosave() == 1
    [m] = recovery.mine()
    assert m["target"] == a and m["tool"] == "edit" and m["name"] == "a.pdf"
    assert "CHANGED" in fitz.open(m["pdf"])[0].get_text()
    assert page.autosave() == 0                                      # (no new change: not written again)
    _change(ed, "MORE")
    assert page.autosave() == 1 and "MORE" in fitz.open(recovery.mine()[0]["pdf"])[0].get_text()
    ed._confirmed_overwrite = True
    assert ed._write(a)                                              # (Save)
    page.autosave()
    assert not recovery.entries()                                    # (saved: the copy goes)


def test_a_closed_pdf_and_a_clean_exit_leave_nothing(app, page, tmp_path):  # noqa: F811
    a, b = _pdf(tmp_path / "a.pdf"), _pdf(tmp_path / "b.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    _change(ed)
    ed.open_path(b)
    _change(ed)
    page.autosave()
    assert len(recovery.mine()) == 2
    ed.session.dirty = False                                         # (b: "Discard")
    page.autosave()
    assert [m["name"] for m in recovery.mine()] == ["a.pdf"]
    assert page.shutdown()                                           # (asked about a – Discard – and closing)
    assert not recovery.entries()


def test_after_a_crash_the_changes_come_back(app, page, tmp_path, monkeypatch):  # noqa: F811
    a = _pdf(tmp_path / "deed.pdf")
    ed = page.show_tool("edit")
    ed.open_path(a)
    _change(ed, "KEPT AFTER THE CRASH")
    page.autosave()
    ed.session.dirty = False
    monkeypatch.setattr(recovery, "RUN", "next-start")              # (the app starts again)
    [m] = recovery.pending()
    assert m["name"] == "deed.pdf" and not recovery.changed_since(m)
    ed.close_file()
    assert page.restore([m]) == 1
    s = ed.session
    assert s.path == a and s.dirty and "KEPT AFTER THE CRASH" in s.doc[0].get_text()
    assert "Restored deed.pdf" in ed.result.msg.text()
    assert not recovery.pending() and len(recovery.mine()) == 1     # (now this start's autosave keeps it)
    assert "KEPT AFTER THE CRASH" not in fitz.open(a)[0].get_text()  # (the file itself untouched until Save)
    ed._confirmed_overwrite = True
    assert ed._write(a)
    assert "KEPT AFTER THE CRASH" in fitz.open(a)[0].get_text()


def test_a_protected_pdf_stays_protected_in_the_recovery_folder(app, page, tmp_path, monkeypatch):  # noqa: F811
    d = fitz.open()
    d.new_page().insert_text((72, 72), "Secret")
    p = str(tmp_path / "locked.pdf")
    d.save(p, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="pw1", owner_pw="own1")
    monkeypatch.setattr(gp, "ask_password", lambda *_a: "own1")
    monkeypatch.setattr(gp.QInputDialog, "getText", staticmethod(lambda *a, **k: ("own1", True)))
    ed = page.show_tool("edit")
    ed.open_path(p)
    _change(ed, "CONFIDENTIAL")
    page.autosave()
    [m] = recovery.mine()
    copy = fitz.open(m["pdf"])
    assert copy.needs_pass                                           # (no password, no reading)
    assert copy.authenticate("own1") and "CONFIDENTIAL" in copy[0].get_text()


def test_comments_not_saved_are_kept_too(app, page, tmp_path):  # noqa: F811
    a = _pdf(tmp_path / "a.pdf")
    rv = page.show_tool("review")
    rv.open_path(a)
    rv.doc[0].add_text_annot((100, 100), "A comment")
    rv.dirty = True
    assert page.autosave() == 1
    [m] = recovery.mine()
    assert m["tool"] == "review" and m["target"] == a
    assert any(an.info.get("content") == "A comment" for an in fitz.open(m["pdf"])[0].annots())
    assert page.autosave() == 0                                      # (unchanged: not written again)
    rv.dirty = False


def test_old_and_broken_copies_are_cleared(tmp_path, monkeypatch):
    target = str(tmp_path / "x.pdf")
    k = recovery.save("edit", target, b"%PDF-1.4 broken", 1)
    meta = json.loads((recovery.folder() / f"{k}.json").read_text(encoding="utf-8"))
    meta["saved_at"] = time.time() - (recovery.KEEP_DAYS + 1) * 86400
    (recovery.folder() / f"{k}.json").write_text(json.dumps(meta), encoding="utf-8")
    (recovery.folder() / "bad.json").write_text("{not json", encoding="utf-8")
    assert recovery.entries() == []
    assert not list(recovery.folder().glob("*"))


def _window(settings, tmp_path):
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    db = Database(tmp_path / "w.db")
    m = DownloadManager(settings, db)
    return MainWindow(m, ConverterQueue(settings, db), Bridge())


@pytest.mark.parametrize("answer", ["Restore", "Not now", "Discard"])
def test_the_start_offers_them_back(app, settings, tmp_path, monkeypatch, answer):  # noqa: F811
    a = _pdf(tmp_path / "report.pdf")
    d = fitz.open(a)
    d[0].insert_text((72, 300), "UNSAVED WORK")
    recovery.save("edit", a, d.tobytes(), d.page_count)
    monkeypatch.setattr(recovery, "RUN", "next-start")
    shown = []

    def run(box):
        shown.append(box.text() + box.informativeText())
        next(b for b in box.buttons() if b.text().rstrip("…") == answer).click()
        return 0
    monkeypatch.setattr(QMessageBox, "exec", run)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Discard))
    w = _window(settings, tmp_path)
    try:
        w.offer_recovery()
        assert shown and "report.pdf" in shown[0] and "Restore" in shown[0]
        if answer == "Restore":
            ed = w.page("pdf").tools["edit"]
            assert ed.session.path == a and "UNSAVED WORK" in ed.session.doc[0].get_text()
            ed.session.dirty = False
        elif answer == "Not now":
            assert [m["name"] for m in recovery.pending()] == ["report.pdf"]   # (asked again next start)
        else:
            assert not recovery.entries()
    finally:
        w.close()


def test_nothing_to_offer_asks_nothing(app, settings, tmp_path, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(1))
    w = _window(settings, tmp_path)
    try:
        assert w.offer_recovery() is None and not asked
    finally:
        w.close()
    assert os.path.isdir(recovery.folder())


def test_the_report_for_the_developer_never_holds_these_copies(tmp_path):
    import zipfile
    from udp import crash
    recovery.save("edit", str(tmp_path / "private.pdf"), b"%PDF-1.4 private", 1)
    out = crash.tester_report(str(tmp_path / "out"))
    names = zipfile.ZipFile(out).namelist()
    assert not any("recovery" in n or n.endswith(".pdf") for n in names), names
