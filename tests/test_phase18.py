"""Phase 18: editing PDF text on the page (same place, font and size), closing files, Open / Show in folder
for deleted files, the Player's playlist, and the other small interaction fixes found in the review."""
import os
import shutil
import time
from pathlib import Path

import pymupdf as fitz
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from udp import pdf_edit as pe  # noqa: E402
from udp.gui import theme  # noqa: E402

SERIF = "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf"
SHOTS = os.environ.get("UDP_SHOTS")
needs_serif = pytest.mark.skipif(not os.path.exists(SERIF), reason="Liberation Serif not installed")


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


def wait(app, cond, secs=10):
    end = time.time() + secs
    while time.time() < end and not cond():
        pump(app, 0.05)
    return cond()


def expenses_pdf(path):
    """Like the user's expense sheet: Times-style text at 7.1 pt, a table whose rows are one text block."""
    doc = fitz.open()
    p = doc.new_page(width=595, height=842)
    p.insert_font(fontname="TNR", fontfile=SERIF)

    def t(x, y, s, sz=7.1):
        p.insert_text((x, y), s, fontname="TNR", fontsize=sz)
    t(160, 160, "Name: TANMOY")
    t(200, 190, "SERVICE ENGINEER")
    t(160, 230, "LOCAL EXPENSES DETAILS", 12)
    for y in (300, 330, 360):
        p.draw_line((150, y), (560, y))
    for x in (150, 260, 470, 560):
        p.draw_line((x, 300), (x, 360))
    font = fitz.Font(fontfile=SERIF)
    for y, date, name, amount in ((320, "05 August 2026", "MAHANAM CHAKSHU PRASANNA", "340.00"),
                                  (350, "10 August 2026", "SIGHTX OPTICAL STORE", "320.00")):
        t(170, y, date)
        t(365 - font.text_length(name, 7.1) / 2, y, name)
        t(495, y, amount)
    doc.subset_fonts()
    doc.save(str(path))
    return str(path)


def by_text(doc, needle):
    return next(b for b in pe.text_blocks(doc, 0) if needle in b.text)


# ================================================================== PDF text editing
@needs_serif
def test_table_row_cells_are_separate_and_centred(tmp_path):
    doc = fitz.open(expenses_pdf(tmp_path / "aug.pdf"))
    texts = [b.text for b in pe.text_blocks(doc, 0)]
    assert "05 August 2026" in texts and "MAHANAM CHAKSHU PRASANNA" in texts and "340.00" in texts
    cell = by_text(doc, "MAHANAM")
    assert cell.align == "center" and abs(cell.box.x0 - 261.5) < 1 and abs(cell.box.x1 - 468.5) < 1
    assert pe.match_font(cell.font).exact                 # "Liberation Serif Regular" = the installed family
    # editing the middle cell leaves the date and the amount alone, and keeps it centred on its line
    r = pe.replace_text(doc, cell, "A MUCH LONGER NAME FOR THIS CLINIC")
    texts = [b.text for b in pe.text_blocks(doc, 0)]
    assert "05 August 2026" in texts and "340.00" in texts
    new = by_text(doc, "LONGER")
    assert abs((new.rect[0] + new.rect[2]) / 2 - 365) < 1.5 and abs(new.baseline - 320) < 0.2
    assert r.y1 < 330                                      # one line, inside its row


@needs_serif
def test_single_line_grows_sideways_same_size_and_baseline(tmp_path):
    doc = fitz.open(expenses_pdf(tmp_path / "aug.pdf"))
    name = by_text(doc, "Name")
    pe.replace_text(doc, name, "Name: TANMOY KHATUA, SERVICE ENGINEER")
    new = by_text(doc, "KHATUA")
    assert new.single and abs(new.baseline - 160) < 0.2 and new.size == 7.1   # not wrapped, not shrunk
    assert new.rect[0] == pytest.approx(160, abs=0.5)


@needs_serif
def test_edit_on_the_page(app, settings, tmp_path, monkeypatch):
    from udp.gui.pdf_page import PdfToolsPage
    src = expenses_pdf(tmp_path / "aug.pdf")
    page = PdfToolsPage(settings)
    page.resize(1400, 900)
    page.show()
    ed = page.show_tool("edit")
    ed.open_path(src)
    pump(app)
    # click the name: the editor sits on the page, in the PDF's font
    ed._clicked(165, 158)
    pump(app)
    assert ed.inline.isVisible() and ed.inline.toPlainText() == "Name: TANMOY"
    assert ed.inline.font().family() == "Liberation Serif" and "Same font as in the PDF" in ed.t_info.text()
    box = ed.view.canvas.disp(ed.sel.box)
    g = ed.inline.geometry()
    assert abs(g.x() - box.x()) <= 1 and abs(g.y() - box.y()) <= 1
    from PySide6.QtGui import QTextCursor
    ed.inline.set_box_mode(False)                                    # (Phase 97: a click selects; Enter types)
    ed.inline.moveCursor(QTextCursor.End)
    QTest.keyClicks(ed.inline, " KHATUA")
    assert ed.t_text.toPlainText() == "Name: TANMOY KHATUA"          # the side panel follows
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.grab().save(str(Path(SHOTS) / "p18_edit_on_page.png"))
    QTest.keyClick(ed.inline, Qt.Key_Return)                         # Enter applies
    pump(app)
    d = ed.session.doc
    new = by_text(d, "KHATUA")
    assert new.text == "Name: TANMOY KHATUA" and abs(new.baseline - 160) < 0.2 and ed.sel is None
    # a table cell made shorter keeps its box (the cell) – it doesn't shrink to the new word
    ed._clicked(365, 348)
    wide = fitz.Rect(ed.sel.box)
    ed.inline.set_box_mode(False)
    ed.inline.selectAll()
    QTest.keyClicks(ed.inline, "SIGHTX")
    ed._clicked(190, 318)                                            # clicking elsewhere applies it
    assert isinstance(ed.sel, pe.TextBlock) and ed.sel.text == "05 August 2026"
    assert "SIGHTX" in [b.text for b in pe.text_blocks(ed.session.doc, 0)]
    ed._clicked(365, 348)
    assert ed.sel.text == "SIGHTX" and fitz.Rect(ed.sel.box).width == pytest.approx(wide.width, abs=0.5)
    # Esc forgets what was typed
    ed.inline.set_box_mode(False)
    ed.inline.selectAll()
    QTest.keyClicks(ed.inline, "WRONG")
    QTest.keyClick(ed.inline, Qt.Key_Escape)
    assert ed.sel is None and "WRONG" not in ed.session.doc[0].get_text()
    # copy the look of the 12 pt heading onto the name (Phase 109.5: Word's way – the heading first, then the name,
    # which takes the look at once)
    ed._clicked(170, 228)
    ed.t_match.setChecked(True)
    ed._clicked(165, 158)
    assert by_text(ed.session.doc, "KHATUA").size == 12 and ed.sel.text.startswith("Name")
    ed.t_match.setChecked(False)                                     # (pressed again: copying the look stops)
    # drag a text box somewhere else
    ed._clicked(365, 348)
    ed._moved(fitz.Rect(300, 400, 420, 410))
    moved = by_text(ed.session.doc, "SIGHTX")
    assert moved.rect[1] > 395 and "SIGHTX" not in ed.session.doc[0].get_text(clip=fitz.Rect(261, 340, 469, 356))
    # a failed change leaves no half-done page and no stray redo step
    n_undo = len(ed.session._undo)
    monkeypatch.setattr(pe, "replace_text", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
    ed._clicked(190, 318)
    ed.inline.set_box_mode(False)
    ed.inline.selectAll()
    QTest.keyClicks(ed.inline, "X")
    ed._apply_text()
    assert len(ed.session._undo) == n_undo and not ed.session._redo and "boom" in ed.result.msg.text()
    assert "05 August 2026" in ed.session.doc[0].get_text()
    monkeypatch.undo()
    # Close: unsaved changes are asked about; Cancel keeps everything open
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Cancel)
    ed._cancel_text()
    ed.close_file()
    assert ed.session is not None
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Discard)
    ed.close_file()
    assert ed.session is None and ed.view.canvas.pix is None and ed.file.path == "" and not ed.save_b.isEnabled()
    page.close()


def test_pdf_font_list_and_font_info(app, settings, tmp_path):
    """The font list offers the PDF's own fonts; a font that can't be matched is explained."""
    from udp.gui.pdf_page import PdfToolsPage
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 72), "Hello World", fontname="helv", fontsize=11)
    d.save(str(tmp_path / "h.pdf"))
    page = PdfToolsPage(settings)
    ed = page.show_tool("edit")
    ed.open_path(str(tmp_path / "h.pdf"))
    labels = [ed.t_font.itemText(i) for i in range(ed.t_font.count())]
    assert labels[0] == "Same as the PDF" and "── Fonts on this PC ──" in labels
    ed._clicked(80, 68)
    assert "Font in the PDF: Helvetica" in ed.t_info.text()
    page.close()


# ================================================================== closing & stale state in PDF Tools
def _pdf(path, text="Page"):
    d = fitz.open()
    d.new_page().insert_text((72, 72), text)
    d.save(str(path))
    return str(path)


def test_result_bar_and_deleted_results(app, settings, tmp_path, monkeypatch):
    from udp.gui.pdf_page import ResultBar
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    out = _pdf(tmp_path / "out.pdf")
    bar = ResultBar()
    bar.show()
    bar.done("Saved out.pdf", [out])
    assert bar.open_b.isVisible() and bar.folder_b.isVisible()
    os.remove(out)                                           # deleted in Explorer
    bar._open()                                              # Open: says so instead of doing nothing
    assert shown and "no longer there" in shown[-1]
    assert not bar.open_b.isVisible() and not bar.folder_b.isVisible() and "moved or deleted" in bar.msg.text()
    bar.done("Saved", [_pdf(tmp_path / "o2.pdf")])
    bar.clear()
    assert bar.msg.text() == "" and not bar.open_b.isVisible()
    from udp import system
    assert system.open_path(str(tmp_path / "nope.pdf")) is False
    assert system.reveal_in_folder(str(tmp_path / "nope.pdf")) is False   # no folder opened "as if" it was there


def test_tools_close_forget_and_use_the_loaded_file(app, settings, tmp_path, monkeypatch):
    from udp.gui.pdf_page import PdfToolsPage
    a, b = _pdf(tmp_path / "a.pdf", "secret 123"), _pdf(tmp_path / "b.pdf", "other")
    page = PdfToolsPage(settings)
    # OCR (and every tool that reads the file when it runs): a new file forgets the last result
    oc = page.show_tool("ocr")
    oc.file.set(a)
    oc.result.done("Saved a_text.docx", [a])
    oc.file.set(b)
    assert oc.result.msg.text() == "" and not oc.result.paths and oc.file.accepted == b
    oc.file.closed.emit()
    assert oc.file.path == "" and oc.file.accepted == ""
    # Redact always works on the file the marks were found in
    rd = page.show_tool("redact")
    rd.open_path(a)
    rd.terms.setPlainText("secret")
    rd._find()
    rd.file.edit.setText(b)                                  # typed, but never loaded
    jobs = []
    monkeypatch.setattr(rd, "job", lambda name, *a_, **kw: jobs.append(kw))
    rd._run()
    assert jobs[0]["path"] == a
    rd.close_file()
    assert rd.doc is None and rd.list.count() == 0 and rd.file.path == ""
    # Organise pages (Phase 34: the Edit tool's page view): closing with unsaved page changes asks first
    pg = page.show_tool("pages")
    pg.open_path(a)
    assert pg.save_b.isEnabled()
    pg.pages.blank()
    monkeypatch.setattr(QMessageBox, "question", lambda *a_, **k: QMessageBox.Cancel)
    pg.close_file()
    assert pg.session and pg.pages.list.count() == 2
    monkeypatch.setattr(QMessageBox, "question", lambda *a_, **k: QMessageBox.Discard)
    pg.close_file()
    assert not pg.session and pg.pages.list.count() == 0 and not pg.save_b.isEnabled()
    pg.pages.blank()                                         # no file: page buttons do nothing
    assert pg.pages.list.count() == 0 and not pg.pages.delete_b.isEnabled()
    # a path that doesn't exist puts the loaded file's name back
    pg.open_path(a)
    pg.file.set(str(tmp_path / "missing.pdf"))
    assert pg.file.path == a
    # Merge: "Clear all", and the output name follows the new first file
    mg = page.show_tool("merge")
    mg.add_files([a])
    assert mg.out.path.endswith("a_merged.pdf")
    mg._clear_all()
    assert mg.table.rowCount() == 0 and mg.out.path == ""
    mg.add_files([b])
    assert mg.out.path.endswith("b_merged.pdf")
    # Compare: Clear starts again
    cm = page.show_tool("compare")
    cm.old.set(a)
    cm.new.set(b)
    cm.clear_all()
    assert cm.old.path == "" and cm.new.path == "" and not cm.report_b.isEnabled()
    page.close()


# ================================================================== Player
def test_removing_the_playing_item_stops_it(app, settings, sample_video, tmp_path):
    from udp.gui.player_page import PlayerPage
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    shutil.copyfile(sample_video, a)
    shutil.copyfile(sample_video, b)
    pl = PlayerPage(settings)
    pl.show()
    try:
        pl.add([str(a), str(b)])
        pump(app, 0.5)
        assert pl.current == str(a)
        pl.playlist.item(0).setSelected(True)
        pl._remove_selected()                                # the playing item leaves the list
        pump(app, 0.3)
        assert pl.current == "" and pl.engine.state()["idle"] and pl.playlist.count() == 1
        pl.toggle()                                          # Play: the next one (not the removed file)
        pump(app, 0.3)
        assert pl.current == str(b)
        pl._clear_playlist()
        pump(app, 0.3)
        assert pl.current == "" and pl.engine.state()["idle"]
        pl.toggle()
        assert "Nothing to play" in pl._osd_text
        assert pl.snapshot() == "" and "Nothing is playing" in pl._osd_text
        # a file deleted in Explorer: says so instead of silently failing
        pl.add([str(a)])
        pump(app, 0.3)
        pl.stop()
        os.remove(a)
        pl.play_item(0)
        assert "no longer exists" in pl.now.text() and pl.current == ""
        # the phone remote's row numbers are only used for the list it saw
        pl.add([str(b)])
        pump(app, 0.3)
        seen = pl._playlist_id()
        pl.playlist.takeItem(0)
        pl._remote_do("play_index", 0, seen)
        assert pl.current != str(b) or pl.playlist.count() == 1
    finally:
        pl.shutdown()


# ================================================================== Downloads & Library
def test_deleted_download_shows_and_downloads_again(app, settings, server, tmp_path):
    from udp.db import Database
    from udp.gui.downloads_view import status_text, _EXISTS
    from udp.manager import DownloadManager
    from udp.models import Status
    m = DownloadManager(settings, Database(tmp_path / "d.db"))
    try:
        it = m.add(f"{server}/p18/file.bin?size=200000")
        assert wait(app, lambda: m.items[it.id].status == Status.COMPLETED.value, 20)
        os.remove(m.items[it.id].path)
        _EXISTS.clear()
        assert status_text(m.items[it.id]) == "File deleted"
        m.redownload(it.id)                                  # used to do nothing for a finished download
        assert wait(app, lambda: m.items[it.id].status == Status.COMPLETED.value and
                    os.path.exists(m.items[it.id].path), 20)
    finally:
        m.shutdown()


def test_library_closes_a_deleted_book_and_forgets_removed_ones(app, settings, tmp_path, monkeypatch):
    from udp.gui.library_page import LibraryPage
    from udp.library import Library
    from .test_reader import make_pdf
    book = tmp_path / "book.pdf"
    make_pdf(book)
    lib = Library(tmp_path / "lib.db")
    page = LibraryPage(settings, lib)
    page.open_path(str(book))
    assert page.reader.doc is not None
    page.reader._set_tool("highlight", "marker")
    page.release_files([str(book)])                          # "Remove and delete file" in Downloads
    assert page.reader.doc is None
    b = lib.by_path(str(book))
    cover = page.covers_dir / f"{b.id}.png"
    cover.write_bytes(b"png")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    page._remove([b])
    assert lib.get(b.id) is None and not cover.exists()
    page.open_path(str(book))
    assert page.reader.canvas.tool == "select"               # a pen from before doesn't carry over
    page.close_reader()


# ================================================================== review findings
def test_heading_bullets_and_ruled_rows_stay_apart(tmp_path):
    d = fitz.open()
    p = d.new_page()
    p.insert_text((72, 100), "Service Report", fontsize=18, fontname="hebo")
    p.insert_text((72, 113.5), "The engineer checked the machine.", fontsize=11)
    for i, t in enumerate(["- first point", "- second point", "- third point"]):
        p.insert_text((72, 160 + i * 14), t, fontsize=11)
    for i in range(3):                                         # a table with horizontal rules only
        p.draw_line((70, 200 + i * 14 + 3), (300, 200 + i * 14 + 3))
        p.insert_text((72, 200 + i * 14), f"Row {i} item", fontsize=10)
    texts = [b.text for b in pe.text_blocks(d, 0)]
    assert "Service Report" in texts and "The engineer checked the machine." in texts
    assert "- first point\n- second point\n- third point" in texts
    assert "Row 0 item" in texts and "Row 1 item" in texts
    para = next(b for b in pe.text_blocks(d, 0) if b.text.startswith("The engineer"))
    pe.replace_text(d, para, para.text, color="#c00000")      # the heading just above is not touched
    assert "Service Report" in p.get_text()


@needs_serif
def test_apply_button_page_change_and_undo_with_typed_text(app, settings, tmp_path):
    from PySide6.QtTest import QTest
    from udp.gui.pdf_page import PdfToolsPage
    src = tmp_path / "two.pdf"
    doc = fitz.open(expenses_pdf(tmp_path / "one.pdf"))
    doc.new_page().insert_text((72, 72), "Second page")
    doc.save(str(src))
    page = PdfToolsPage(settings)
    page.resize(1300, 900)
    page.show()
    ed = page.show_tool("edit")
    ed.open_path(str(src))
    pump(app)
    ed._clicked(165, 158)
    ed.inline.set_box_mode(False)
    ed.inline.selectAll()
    QTest.keyClicks(ed.inline, "Name: SOMEONE")
    QTest.mouseClick(ed.t_apply, Qt.LeftButton)              # the Apply button itself
    assert "SOMEONE" in ed.session.doc[0].get_text() and "Couldn't" not in ed.result.msg.text()
    # typed, then the page changed: it's applied to the page it was typed on
    ed._clicked(210, 188)
    ed.inline.set_box_mode(False)
    ed.inline.selectAll()
    QTest.keyClicks(ed.inline, "FIELD ENGINEER")
    ed.view.go(1)
    assert "FIELD ENGINEER" in ed.session.doc[0].get_text() and "FIELD" not in ed.session.doc[1].get_text()
    # typed, then Undo: the typing is forgotten first, the document stays
    ed.view.go(0)
    ed._clicked(210, 188)
    ed.inline.set_box_mode(False)
    ed.inline.selectAll()
    QTest.keyClicks(ed.inline, "XYZ")
    before = ed.session.doc[0].get_text()
    ed._undo()
    assert ed.session.doc[0].get_text() == before and "XYZ" not in before and ed.sel is None
    page.close()


# ================================================================== exact-baseline line edits (the user's idea)
SERIF_B = "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf"


def _mixed_pdf(path):
    """'Name: ' in bold black, 'TANMOY' in regular blue – like a Word form – plus a paragraph."""
    doc = fitz.open()
    p = doc.new_page()
    p.insert_font(fontname="B", fontfile=SERIF_B)
    p.insert_font(fontname="R", fontfile=SERIF)
    p.insert_text((72, 100), "Name: ", fontname="B", fontsize=11)
    w = fitz.Font(fontfile=SERIF_B).text_length("Name: ", 11)
    p.insert_text((72 + w, 100), "TANMOY", fontname="R", fontsize=11, color=(0.2, 0.2, 0.8))
    para = ["The engineer checked the refraction unit and replaced the", "damaged cable. Total charge: 500 rupees.",
            "Next visit in six months."]
    for i, t in enumerate(para):
        p.insert_text((72, 160 + i * 14), t, fontname="R", fontsize=11)
    doc.subset_fonts()
    doc.save(str(path))
    return str(path)


def _runs(doc, needle):
    """All runs on the same baseline as the text containing `needle`, left to right."""
    spans = [s for bl in doc[0].get_text("dict")["blocks"] for ln in bl.get("lines", []) for s in ln["spans"]
             if s["text"].strip()]
    hit = next((s for s in spans if needle in s["text"]), None)
    if hit is None:
        return []
    return sorted((s for s in spans if abs(s["origin"][1] - hit["origin"][1]) < 2), key=lambda s: s["origin"][0])


@needs_serif
def test_line_edit_keeps_every_run_font_size_colour_and_width(tmp_path):
    doc = fitz.open(_mixed_pdf(tmp_path / "m.pdf"))
    b = pe.hit(doc, 0, 80, 96)
    pe.replace_text(doc, b, "Name: TANMOY KHATUA")
    runs = _runs(doc, "KHATUA")
    assert [(s["text"].strip(), "Bold" in s["font"], s["color"]) for s in runs] == \
        [("Name:", True, 0), ("TANMOY KHATUA", False, 0x3333CC)]                 # bold label stays bold, blue stays
    assert all(abs(s["size"] - 11) < 0.01 and abs(s["origin"][1] - 100) < 0.01 for s in runs)
    # nothing squeezed: rewriting the same words gives exactly the same width
    doc2 = fitz.open(str(tmp_path / "m.pdf"))
    b2 = pe.hit(doc2, 0, 80, 96)
    before = fitz.Rect(b2.rect)
    pe.replace_text(doc2, b2, "Name: TANMIY")
    pe.replace_text(doc2, pe.hit(doc2, 0, 80, 96), "Name: TANMOY")
    after = fitz.Rect(pe.hit(doc2, 0, 80, 96).rect)
    assert abs(after.x1 - before.x1) < 0.05 and abs(after.x0 - before.x0) < 0.05


@needs_serif
def test_paragraph_word_change_only_touches_its_line(tmp_path):
    doc = fitz.open(_mixed_pdf(tmp_path / "m.pdf"))
    para = next(b for b in pe.text_blocks(doc, 0) if b.text.startswith("The engineer"))
    others = [ln for ln in doc[0].get_text("dict")["blocks"]]
    pe.replace_text(doc, para, para.text.replace("500", "1,250"))
    text = doc[0].get_text()
    assert "Total charge: 1,250 rupees." in text and "refraction unit and replaced the" in text
    first = _runs(doc, "refraction")[0]
    assert abs(first["origin"][1] - 160) < 0.01 and abs(first["origin"][0] - 72) < 0.01    # untouched line
    assert others


@needs_serif
def test_find_and_replace_everywhere(app, settings, tmp_path, monkeypatch):
    doc = fitz.open(_mixed_pdf(tmp_path / "m.pdf"))
    n, problems = pe.find_replace(doc, "tanmoy", "TANMOY K.", match_case=False)
    assert n == 1 and not problems and "TANMOY K." in doc[0].get_text()
    assert ("TANMOY K.", False, 0x3333CC) in [(s["text"].strip(), "Bold" in s["font"], s["color"])
                                               for s in _runs(doc, "TANMOY K.")]
    assert pe.find_replace(doc, "nothing-like-this", "x") == (0, [])


def test_postscript_names_pick_the_exact_font_file():
    if not os.path.exists(SERIF_B):
        pytest.skip("Liberation fonts not installed")
    ch = pe.match_font("ABCDEF+LiberationSerif-Bold", bold=True)
    assert ch.exact and ch.path.endswith("LiberationSerif-Bold.ttf")


@needs_serif
def test_run_edits_review_cases(tmp_path):
    R, B = SERIF, SERIF_B
    doc = fitz.open()
    p = doc.new_page()
    p.insert_font(fontname="R", fontfile=R)
    p.insert_font(fontname="B", fontfile=B)
    fr, fb = fitz.Font(fontfile=R), fitz.Font(fontfile=B)
    x = 72
    for t, f, fo in (("Pay 500", "R", fr), (" Total ", "B", fb), ("500", "R", fr)):
        p.insert_text((x, 100), t, fontname=f, fontsize=11)
        x += fo.text_length(t, 11)
    p.insert_text((72, 140), "Area 5 m", fontname="R", fontsize=11)               # m² with a raised 2
    p.insert_text((72 + fr.text_length("Area 5 m", 11), 135), "2", fontname="R", fontsize=7)
    p.insert_text((72 + fr.text_length("Area 5 m", 11) + 5, 140), " costs 500", fontname="R", fontsize=11)
    p.insert_text((72, 300), "Keep this heading XYZ", fontname="R", fontsize=11)
    doc.subset_fonts()
    n, problems = pe.find_replace(doc, "500", "600")
    assert n == 3 and not problems
    runs = _runs(doc, "Total")
    assert [(s["text"].strip(), "Bold" in s["font"]) for s in runs if s["text"].strip()] == \
        [("Pay 600", False), ("Total", True), ("600", False)]                     # the bold word stays bold
    sup = [s for bl in doc[0].get_text("dict")["blocks"] for ln in bl.get("lines", []) for s in ln["spans"]
           if s["text"].strip() == "2"]
    assert sup and abs(sup[0]["origin"][1] - 135) < 0.1 and abs(sup[0]["size"] - 7) < 0.1   # still raised
    # replacing with the same text changes nothing
    before = doc[0].read_contents()
    assert pe.find_replace(doc, "600", "600") == (0, [])
    assert doc[0].read_contents() == before
    # the edited line stays one piece of text, edit after edit
    blk = pe.hit(doc, 0, 80, 96)
    assert blk.text == "Pay 600 Total 600"
    pe.replace_text(doc, blk, "Pay 700 Total 600")
    assert pe.hit(doc, 0, 80, 96).text == "Pay 700 Total 600"


def test_failed_change_leaves_the_page_untouched(tmp_path):
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((72, 100), "ABOVE", fontsize=11)
    p.insert_text((72, 109), "Total 500", fontsize=11)                         # very tight line spacing
    blk = next(b for b in pe.text_blocks(doc, 0) if "Total" in b.text)
    before = p.get_text()
    try:
        pe.replace_text(doc, blk, blk.text.replace("500", "600"), color="#ff0000")   # (full rewrite)
    except ValueError as e:
        assert "next to it" in str(e) and p.get_text() == before               # refused before anything changed
    else:
        assert "ABOVE" in p.get_text()


def test_builtin_font_never_writes_dots_for_rupee(tmp_path):
    doc = fitz.open()
    doc.new_page().insert_text((72, 100), "Price: 500", fontsize=11)            # Helvetica (not embedded)
    blk = pe.hit(doc, 0, 80, 96)
    pe.replace_text(doc, blk, "Price: ₹500 – “ok”")
    assert "₹500" in doc[0].get_text() and "·" not in doc[0].get_text()
