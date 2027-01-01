"""30 Dec 2026, seen in the real window: marking words in the Reader and in Comment & mark up. A straight drag marked nothing;
over several lines a square was cut out of the text; in a page with two columns both were marked."""
from __future__ import annotations

import time

import pymupdf as fitz
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from tests.test_phase85 import qapp_85  # noqa: F401
from tests.test_phase99 import win  # noqa: F401
from udp import reader_core as rc

LEFT = "Left column words go on and on here so that the lines wrap many times. " * 6
RIGHT = "RIGHT COLUMN TEXT STANDS ALONE AND MUST NOT BE MARKED AT ALL. " * 6


def _pump(app, s=0.1):
    end = time.monotonic() + s
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def _wait(app, ok, s=20):
    end = time.monotonic() + s
    while not ok() and time.monotonic() < end:
        _pump(app, 0.02)
    return ok()


def _two(path, table=True):
    d = fitz.open()
    p = d.new_page()
    p.insert_text((50, 40), "A title that goes over both of the columns of this page and further", fontsize=14)
    p.insert_textbox((50, 60, 280, 400), LEFT, fontsize=11)
    p.insert_textbox((310, 63, 540, 400), RIGHT, fontsize=11)
    for r in range(5 if table else 0):
        for c in range(3):
            p.insert_text((60 + c * 150, 500 + r * 20), f"cell {r}{c}")
    d.save(str(path))
    return str(path)


def test_a_column_is_read_to_its_end_and_a_table_row_by_row(tmp_path):
    d = fitz.open(_two(tmp_path / "a.pdf"))
    text = " ".join(w[4] for w in rc.in_reading_order(d[0].get_text("words")))
    assert text.startswith("A title that goes over both of the columns of this page and further Left column words go on")
    assert text.index("RIGHT") > text.rindex("wrap many times.") and text.index("cell 00") > text.rindex("AT ALL.")
    assert "cell 00 cell 01 cell 02 cell 10 cell 11" in text
    assert len(rc.in_reading_order(d[0].get_text("words"))) == len(d[0].get_text("words"))


def test_a_drag_marks_along_the_lines_and_only_there(tmp_path):
    d = fitz.open(_two(tmp_path / "a.pdf"))
    words = rc.in_reading_order(d[0].get_text("words"))
    lines = [w for w in words if w[4] == "Left"]
    y1, y3 = (lines[0][1] + lines[0][3]) / 2, (lines[0][1] + lines[0][3]) / 2 + 30
    got = " ".join(w[4] for w in rc.words_between(words, (150, y1), (120, y3)))
    assert "RIGHT" not in got and len(got.split()) > 12
    flat = rc.words_between(words, (60, y1), (150, y1))                 # (a perfectly straight drag)
    assert flat and flat[0][4] == "Left"
    assert not rc.words_between(words, (60, 700), (200, 720))            # (empty paper)
    assert [w[4] for w in rc.words_between(words, (60, y1), (60, y1))] == ["Left"]      # (a click: the word under it)


@pytest.mark.parametrize("kind", ["highlight", "underline"])
def test_the_reader_marks_with_a_straight_quick_drag_and_undo(qapp_85, win, tmp_path, kind):  # noqa: F811
    win.show_page("library")
    lib = win.page_widgets["library"]
    lib.open_path(_two(tmp_path / "a.pdf"))
    r = lib.reader
    assert _wait(qapp_85, lambda: r.doc is not None and r.doc.page_count == 1)
    _pump(qapp_85, 0.5)
    c = r.canvas
    c.tool = kind
    a, b = (c.to_widget(0, fitz.Rect(x, 70, x + 1, 71)).topLeft() for x in (60, 200))
    b = QPoint(b.x(), a.y())
    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, a)
    QTest.mouseMove(c, b)
    c.grab()                                                             # (the words show while dragging)
    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, b)
    pg = r.doc.doc[0]
    assert [m.type[1].lower() for m in pg.annots()] == [kind]
    assert r.undo_mark()
    pg = r.doc.doc[0]
    assert not list(pg.annots())
    r.dirty = False


def test_comment_and_mark_up_follows_the_lines(qapp_85, win, tmp_path):  # noqa: F811
    win.show_page("pdf")
    page = win.page_widgets["pdf"]
    path = _two(tmp_path / "a.pdf")
    page.open_path(path)
    page.show_tool("review")
    t = page.tool("review")
    assert _wait(qapp_85, lambda: t.doc is not None)
    _pump(qapp_85, 0.3)
    t.set_mode("highlight")
    c = t.view.canvas

    def at(x, y):
        q = c.disp(fitz.Rect(x, y, x + 0.1, y + 0.1))
        return QPoint(round(q.x()), round(q.y()))
    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, at(150, 70))
    QTest.mouseMove(c, at(120, 100))
    assert c._flow
    c.grab()
    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, at(120, 100))
    pg = t.doc[0]                                                        # (kept: a mark dies with its page)
    [m] = list(pg.annots())
    assert m.rect.x1 < 300 and len(m.vertices) == 12                     # three lines, all in the left column
    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, at(100, 700))
    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, at(200, 720))
    pg = t.doc[0]
    assert len(list(pg.annots())) == 1 and "Drag along the words" in t.result.msg.text()
    t.dirty = False
