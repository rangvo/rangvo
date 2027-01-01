"""31 Dec 2026, after the owner's recording: changing the text of a scan. What he saw: letters that kept their old size after zooming, a
line that jumped into another font as soon as he clicked it, a grey block over the next line, one printed line cut in two, and "it was
only covered" after the border had been moved. Each test does the real thing in the real page and looks at the pixels."""
import cv2
import numpy as np
import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication

from udp import pdf_edit as pe
from udp import scan_edit as se

from .test_phase34 import app, pump  # noqa: F401
from .test_phase80 import page  # noqa: F401
from .test_phase129 import needs_eng  # noqa: F401
from .test_phase133a import BODY, PAPER, _array, _at, _font, _open, _pdf, _read, letter  # noqa: F401


def _type_in(app, ed, start):  # noqa: F811
    b = next(x for x in pe.text_blocks(ed.session.doc, 0) if x.text.startswith(start))
    ed._select(b, apply=False)
    ed.inline.set_box_mode(False)
    pump(app, 0.1)
    return b, next(x for x in se.load(ed.session.doc, 0) if x["id"] == b.scan)


def _mark(ed, word):
    t, cur = ed.inline.toPlainText(), ed.inline.textCursor()
    cur.setPosition(t.index(word))
    cur.setPosition(t.index(word) + len(word), QTextCursor.KeepAnchor)
    ed.inline.setTextCursor(cur)


def _seen(ed, r):
    """What the window shows there."""
    c = ed.view.canvas
    return _array(c.grab(c.disp(r).toAlignedRect())).astype(int)


@needs_eng
@pytest.mark.parametrize("zoom", [1.0, 2.0])
def test_a_clicked_line_looks_exactly_as_it_is_printed(app, page, letter, zoom):  # noqa: F811
    ed = _open(app, page, letter[0], zoom)
    ln = next(x for x in se.load(ed.session.doc, 0) if x["words"][0]["t"] == "winter.")
    r = fitz.Rect(ln["rect"][0] + 4, ln["top"] - 1, ln["rect"][2] - 4, ln["bottom"] + 1)
    before = _seen(ed, r)
    ed.inline.setCursorWidth(0)
    _type_in(app, ed, "winter.")
    after = _seen(ed, r)
    away = np.abs(before - after).max(axis=2)
    away[:3], away[-3:] = 0, 0                                                     # (the dotted outline of the box)
    assert np.mean(away > 60) < 0.004, np.mean(away > 60)


@needs_eng
def test_zooming_while_typing_keeps_the_size_with_the_spelling_marks_on(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    _b, ln = _type_in(app, ed, "winter.")
    _mark(ed, "money")
    QTest.keyClicks(ed.inline, "Family")
    pump(app, 0.2)
    lay = ed.inline.document().firstBlock().layout()
    at = ed.inline.toPlainText().index("Family")

    def wide():
        line = lay.lineAt(0)
        return (line.cursorToX(at + 6)[0] - line.cursorToX(at)[0]) / ed.view.zoom_factor()
    one = wide()
    for z in (3.45, 0.75, 1.61):
        ed.view.set_zoom(z)
        pump(app, 0.4)
        lay = ed.inline.document().firstBlock().layout()
        assert abs(wide() - one) <= 0.04 * one, (z, wide(), one)
        spell = getattr(ed.inline, "_udp_spell", None)
        if spell is not None:                                                      # (the checker looks again a moment later: it must stay)
            spell.rehighlight()
            app.processEvents()
            assert abs(wide() - one) <= 0.04 * one, (z, wide(), one)
        y = ed.inline.y() + lay.position().y() + lay.lineAt(0).y() + lay.lineAt(0).ascent() - ed.inline.verticalScrollBar().value()
        assert abs(y - ln["base"] * ed.view.zoom_factor()) <= 3, z


@needs_eng
def test_marked_words_leave_the_next_line_free(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 2.0)
    _b, ln = _type_in(app, ed, "winter.")
    _mark(ed, "money")
    rows = ed.inline.marked()
    assert len(rows) == 1
    top, bottom = rows[0].top() + ed.inline.y(), rows[0].bottom() + ed.inline.y()
    z, size = ed.view.zoom_factor(), ln["size"]
    assert bottom <= (ln["base"] + 0.4 * size) * z and top >= (ln["base"] - 1.1 * size) * z
    assert bottom >= ln["base"] * z and top <= (ln["base"] - 0.7 * size) * z


@needs_eng
def test_words_that_move_keep_their_print_and_apply_gives_the_same_picture(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 2.0)
    ed.inline.setCursorWidth(0)
    _b, ln = _type_in(app, ed, "winter.")
    _mark(ed, "money")
    QTest.keyClicks(ed.inline, "cash")
    pump(app, 0.2)
    r = fitz.Rect(ln["rect"][0] + 4, ln["top"], ln["rect"][2] - 4, ln["bottom"])
    typing = _seen(ed, r)
    ed._apply_text()
    pump(app, 0.3)
    assert se.last_route == "in place", se.last_route
    ed._select(None, apply=False)
    pump(app, 0.2)
    done = _seen(ed, r)
    soft = [cv2.GaussianBlur(a.min(axis=2).astype(np.float32), (0, 0), 3) for a in (typing, done)]
    away = np.abs(soft[0] - soft[1])
    away[:4], away[-4:] = 0, 0
    assert away.max() < 60, away.max()                                             # (no word stands somewhere else after Apply)


def _w(x0, x1, t, y0=100, y1=140):
    return x0, y0, x1, y1, t, 1, 0


def test_a_straight_letter_and_a_printed_bar_dont_cut_a_line():
    """"… OFFICE MANAGEMENT" was cut at the M (its straight stroke taken for a table border), "Rule 1 | Room 2" at the bar."""
    g = np.full((260, 900), 245, np.uint8)
    g[104:136, 330:334] = 20                                                       # (a capital's stroke, as tall as the letters)
    row = [_w(100, 300, "OFFICE"), _w(340, 600, "MANAGEMENT")]
    assert [[w[4] for w in s] for s in se._segments(row, g)] == [["OFFICE", "MANAGEMENT"]]
    bar = [_w(100, 300, "Rule 1"), _w(326, 331, "|"), _w(356, 600, "Room 2")]
    g[:] = 245
    g[102:142, 326:331] = 20
    assert [[w[4] for w in s] for s in se._segments(bar, g)] == [["Rule 1", "|", "Room 2"]]
    g[20:240, 326:331] = 20                                                        # (a real border goes on above and below)
    assert len(se._segments(bar, g)) == 2
    assert len(se._segments([bar[0], bar[2]], g)) == 2


@needs_eng
def test_a_clear_picture_of_a_moved_border_doesnt_stop_the_change(tmp_path, letter):  # noqa: F811
    """After a border or a seal was moved, a page-size picture lies over the scan, clear where the text is: the scan itself is still what
    is changed – before, the words were covered and typed anew, darker than their line."""
    d = fitz.open(letter[0])
    p = d[0]
    a = np.zeros((850, 600, 4), np.uint8)
    a[:, :12] = a[:, -12:] = (32, 47, 66, 255)
    p.insert_image(p.rect, stream=cv2.imencode(".png", a)[1].tobytes(), overlay=True)
    b = next(x for x in pe.text_blocks(d, 0) if x.text.startswith("winter."))
    se.replace(d, b, b.text.replace("money", "cash"))
    assert se.last_route == "in place"


@needs_eng
def test_a_centred_line_grows_to_both_sides_whole_and_its_frame_with_it(app, page, tmp_path):  # noqa: F811
    """Seen in the real window: " TEAM" typed behind a centred line cut its first letter in two, and the frame stayed where it was."""
    img = Image.new("RGB", (1200, 900), PAPER)
    d = ImageDraw.Draw(img)
    for i, t in enumerate(["OFFICE OF THE OLD LIBRARY", "Department of Reading and Tea", "Open every day but Sunday"]):
        d.text((611, 200 + 62 * i), t, font=_font(32), fill=(24, 24, 26), anchor="ms")
    for i, t in enumerate(BODY):                                                    # (the margins of the page are known from these)
        d.text((130, 520 + 56 * i), t, font=_font(32), fill=(24, 24, 26))
    doc, _r = _read(_pdf(tmp_path / "c.pdf", img))
    doc.save(str(tmp_path / "c2.pdf"))
    ed = _open(app, page, str(tmp_path / "c2.pdf"), 2.0)
    c = ed.view.canvas
    b, ln = _type_in(app, ed, "Department")
    assert ln.get("align") == "center"
    was = c.sel_disp()
    ed.inline.setCursorWidth(0)
    cur = ed.inline.textCursor()
    cur.movePosition(QTextCursor.End)
    ed.inline.setTextCursor(cur)
    QTest.keyClicks(ed.inline, " for young and old people")
    pump(app, 0.2)
    now, box = c.sel_disp(), ed.inline.geometry()
    assert now.left() < was.left() - 60 and now.right() > was.right() + 60 and abs(now.center().x() - was.center().x()) < 3
    assert box.right() >= now.right() - 8
    r = fitz.Rect(40, ln["top"] - 2, 560, ln["bottom"] + 2)
    typing = _seen(ed, r).min(axis=2) < 110
    xs = np.nonzero(typing[4:-4].sum(axis=0) > 1)[0]
    assert abs(xs[0] + c.disp(r).left() - now.left()) < 9 and abs(xs[-1] + c.disp(r).left() - now.right()) < 9
    ed._apply_text()
    pump(app, 0.2)
    ed._select(None, apply=False)
    pump(app, 0.1)
    done = _seen(ed, r).min(axis=2) < 110
    x2 = np.nonzero(done[4:-4].sum(axis=0) > 1)[0]
    assert abs(xs[0] - x2[0]) <= 3 and abs(xs[-1] - x2[-1]) <= 3, (xs[0], x2[0], xs[-1], x2[-1])
    assert abs(typing[:, xs[0]:xs[0] + 200].sum() / done[:, x2[0]:x2[0] + 200].sum() - 1) < 0.08      # (the first word is whole)


@needs_eng
def test_zooming_keeps_the_line_being_typed_in_view(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    v, port = ed.view, ed.view.area.viewport()
    _type_in(app, ed, "year,")
    v.area.ensureVisible(300, 420)
    pump(app, 0.1)

    def caret():
        return port.mapFromGlobal(ed.inline.viewport().mapToGlobal(ed.inline.cursorRect().center()))
    first = caret()
    assert port.rect().contains(first)
    for _ in range(6):
        v.step_zoom(1)
        pump(app, 0.1)
    assert v.zoom_factor() > 2.5 and port.rect().contains(caret()) and abs(caret().y() - first.y()) < 12, (first, caret())
    for _ in range(6):
        v.step_zoom(-1)
        pump(app, 0.1)
    assert port.rect().contains(caret())
    ed._select(None, apply=False)
    v.area.verticalScrollBar().setValue(0)
    v.step_zoom(1)
    pump(app, 0.1)
    assert v.area.verticalScrollBar().value() == 0                                 # (from the top of a page: still its top)


@needs_eng
def test_after_apply_the_keys_work_on_the_page_again(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 2.0)
    ed.window().activateWindow()
    _type_in(app, ed, "year,")
    ed.inline.setFocus()
    _mark(ed, "share")
    ed.inline.insertPlainText("gift")
    b = next(x for x in ed.findChildren(QAbstractButton) if x.text() == "Apply" and x.isVisible())
    b.setFocus()
    QTest.mouseClick(b, Qt.LeftButton)
    pump(app, 0.3)
    assert ed.sel is None and any("your gift" in x.text for x in pe.text_blocks(ed.session.doc, 0))
    assert QApplication.focusWidget() is ed.view.canvas


@needs_eng
def test_a_double_click_marks_a_word_also_inside_marked_words_and_the_caret_is_as_tall_as_the_letters(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    _b, ln = _type_in(app, ed, "winter.")
    port, e = ed.inline.viewport(), ed.inline

    def at(word):
        cur = e.textCursor()
        cur.setPosition(e.toPlainText().index(word) + len(word) // 2)
        return e.cursorRect(cur).center()
    for word in ("money", "aside", "Kept" if "Kept" in e.toPlainText() else "kept"):
        for _ in range(2):                                                          # (the second time it is marked already)
            QTest.mouseClick(port, Qt.LeftButton, Qt.NoModifier, at(word))
            QTest.mouseDClick(port, Qt.LeftButton, Qt.NoModifier, at(word) + QPoint(3, 0))
            assert e.textCursor().selectedText() == word
    assert e.caret().height() < 1.35 * float(ln["size"]) < ed.inline.cursorRect().height() + 40
    assert abs(e.y() + e.caret().bottom() - (ln["base"] + 0.28 * float(ln["size"]))) <= 2


@needs_eng
def test_a_double_click_that_reaches_the_page_marks_that_word(app, page, letter):  # noqa: F811
    ed = _open(app, page, letter[0], 1.0)
    ln = next(x for x in se.load(ed.session.doc, 0) if x["words"][0]["t"] == "year,")
    w = next(x for x in ln["words"] if x["t"] == "share")
    ed._click_at = None
    at = _at(ed, sum(w["x"]) / 2, ln["base"] - 3)
    c = ed.view.canvas
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, at)
    pump(app, 0.05)
    c.double.emit()                                                                 # (what the canvas says when the second click lands on it)
    pump(app, 0.05)
    assert ed.inline.textCursor().selectedText() == "share"
    QTest.keyClicks(ed.inline, "gift")
    assert "send your gift to" in ed.inline.toPlainText()


@needs_eng
def test_the_space_after_a_full_stop_stays_as_the_page_has_it(app, page, letter):  # noqa: F811
    """Seen in the picture for the README: "bridge.Bring" stood close together where "river. Bring" had been."""
    ed = _open(app, page, letter[0], 2.0)
    b, ln = _type_in(app, ed, "winter.")
    want = ln["words"][1]["x"][0] - ln["words"][0]["x"][1]
    assert want > 1.15 * ln["gap"]                                                  # (wider than between two letters)
    _mark(ed, "winter")
    ed.inline.insertPlainText("autumn")
    pump(app, 0.1)
    r = fitz.Rect(ln["rect"][0] - 2, ln["top"], ln["rect"][2], ln["bottom"])
    typing = _seen(ed, r).min(axis=2) < 120
    ed._apply_text()
    pump(app, 0.2)
    ed._select(None, apply=False)
    done = _seen(ed, r).min(axis=2) < 120
    new = next(x for x in se.load(ed.session.doc, 0) if x["id"] == b.scan)
    assert abs(new["words"][1]["x"][0] - new["words"][0]["x"][1] - want) < 0.35
    at = int((new["words"][1]["x"][0] - r.x0) * 2)
    lefts = [at - 12 + np.nonzero(a[:, at - 12:at + 40].sum(axis=0))[0][0] for a in (typing, done)]
    assert abs(lefts[0] - lefts[1]) <= 2, lefts


@needs_eng
def test_typed_words_stand_as_far_apart_as_their_font_has_them(app, page, letter):  # noqa: F811
    """Seen on the owner's letter: behind two Bengali words, which stand close, "and helper" came out as "andhelper"."""
    ed = _open(app, page, letter[0], 2.0)
    b, ln = _type_in(app, ed, "year,")
    d = ed.session.doc
    lines = se.load(d, 0)
    for x in lines:
        if x["id"] == b.scan:
            x["gap"] = 0.15 * x["size"]                                             # (as such a line has it)
    se.save_lines(d, 0, lines)
    ed._line_kept = None
    ed._select(None, apply=False)
    b, ln = _type_in(app, ed, "year,")
    _mark(ed, "share")
    ed.inline.insertPlainText("old and helpful gift")
    pump(app, 0.1)
    r = fitz.Rect(ln["rect"][0] - 2, ln["top"], ln["rect"][2] + 120, ln["bottom"])
    typing = _seen(ed, r).min(axis=2) < 120
    ed._apply_text()
    pump(app, 0.2)
    ed._select(None, apply=False)
    done = _seen(ed, r).min(axis=2) < 120
    new = next(x for x in se.load(ed.session.doc, 0) if x["id"] == b.scan)
    w = {x["t"]: x["x"] for x in new["words"]}
    for p, q in (("old", "and"), ("and", "helpful"), ("helpful", "gift")):
        assert 0.22 * ln["size"] < w[q][0] - w[p][1] < 0.6 * ln["size"], (p, q, w[q][0] - w[p][1], ln["size"])
    ends = [np.nonzero(a.sum(axis=0))[0][-1] for a in (typing, done)]
    assert abs(ends[0] - ends[1]) <= 3, ends


@needs_eng
def test_a_double_click_on_a_line_that_was_not_selected_marks_the_word(app, page, letter):  # noqa: F811
    """The first click brings the typing box, so Qt gives the box the second one as an ordinary click."""
    ed = _open(app, page, letter[0], 1.0)
    ln = next(x for x in se.load(ed.session.doc, 0) if x["words"][0]["t"] == "year,")
    w = next(x for x in ln["words"] if x["t"] == "please")
    c, port = ed.view.canvas, ed.inline.viewport()
    at = _at(ed, sum(w["x"]) / 2, ln["base"] - 3)
    for later, want in ((120, "please"), (5000, "")):
        ed._select(None, apply=False)
        QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, at)
        pump(app, 0.05)
        assert ed.inline.isVisible() and ed.inline.box_mode
        q = port.mapFrom(c, at)
        for kind, held in ((QEvent.MouseButtonPress, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton)):
            e = QMouseEvent(kind, QPointF(q), QPointF(port.mapToGlobal(q)), Qt.LeftButton, held, Qt.NoModifier)
            e.setTimestamp(c.stamp[0] + later)
            QApplication.sendEvent(port, e)
        assert not ed.inline.box_mode and ed.inline.textCursor().selectedText() == want
