"""Phase 52 – the book closes at both ends (the owner, 1 Nov 2026, with two screenshots: "the cover should be the
first page – the brown hard binding should not be there – the user can completely close the book from both sides;
you can add an additional last page suitable for the book"). Before: page 1 showed the cover beside a brown
"inside cover" inside a brown board, and after the last opening the book could not be closed."""
import time

import pymupdf
import pytest
from PySide6.QtCore import QPointF

from udp.gui import book_view
from udp.gui.book_view import BACK, BLANK, spread, turn_target
from udp.library import Library


def make_book(path, pages):
    d = pymupdf.open()
    for i in range(pages):
        pg = d.new_page(width=420, height=600)
        if i == 0:
            pg.draw_rect(pg.rect, color=(0.36, 0.1, 0.45), fill=(0.36, 0.1, 0.45))
        else:
            pg.insert_text((50, 80), f"Page {i + 1}", fontsize=14)
    d.set_metadata({"title": "The Book of Secret Wisdom", "author": "Zinovia Dushkova"})
    d.save(str(path))
    return str(path)


@pytest.fixture()
def lib(tmp_path, settings):
    lb = Library(tmp_path / "lib.db")
    yield lb
    lb.close()


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a, "Paper")
    yield a
    theme.apply(a, "Dark")


def wait_for(cond, app, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return cond()


@pytest.fixture()
def reader(app, lib, tmp_path, settings):
    from udp.gui.library_page import ReaderView
    settings.reader_mode, settings.reader_page_effect = "dual", "curl"
    b = lib.add(make_book(tmp_path / "b.pdf", 9))                # odd: the last page gets an empty page beside it
    bk = lib.get(b.id)
    bk.description, bk.desc_source = "The oldest book in the world, translated from the Senzar.", "openlibrary"
    lib.update(bk)
    r = ReaderView(lib, settings)
    r.resize(1400, 900)
    r.show()
    assert r.open_book(lib.get(b.id))
    r.go(0, force=True)
    app.processEvents()
    yield r
    r.close_book()


def test_the_book_closes_at_both_ends():
    assert spread(0, 9) == (None, 0)                             # closed: the cover alone
    assert spread(8, 9) == (7, 8) and spread(9, 9) == (BACK, None)
    assert spread(9, 10) == (9, BLANK) and spread(10, 10) == (BACK, None)
    assert turn_target(8, 9, 1) == 9 and turn_target(9, 9, 1) is None and turn_target(9, 9, -1) == 7
    assert turn_target(0, 9, -1) is None
    assert spread(0, 1) == (None, 0) and turn_target(0, 1, 1) == 1 and turn_target(1, 1, -1) == 0


def test_no_brown_board_and_the_cover_is_the_first_page(app, reader):
    r = reader
    geo = r.canvas.book_geo
    assert (geo["left"], geo["right"]) == (None, 0)
    img = r.canvas.grab().toImage()
    bg = img.pixelColor(3, 3)
    left_side = img.pixelColor(int(geo["spine"] - geo["pw"] * 0.5), int(geo["top"] + geo["ph"] * 0.5))
    assert abs(left_side.red() - bg.red()) + abs(left_side.green() - bg.green()) + abs(left_side.blue() - bg.blue()) < 12
    # (nothing on the left of a closed book – before, a brown inside cover and board were drawn there)
    assert [idx for idx, _rect in r.canvas.slots] == [0]


def test_turning_on_closes_and_back_opens(app, reader):
    r = reader
    r.go(8, force=True)
    app.processEvents()
    assert (r.canvas.book_geo["left"], r.canvas.book_geo["right"]) == (7, 8)
    r.turn(1)                                                    # the last page turns over: closed at the back
    assert wait_for(lambda: r.canvas.turning is None, app)
    assert r.closed_back and r.page == 8 and r.canvas.book_geo["left"] == BACK and r.canvas.book_geo["right"] is None
    assert r.canvas.slots == []                                   # (the back cover is the app's own: nothing to select)
    r.turn(1)
    assert r.closed_back                                          # nothing beyond the back cover
    r.turn(-1)                                                   # open again at the last opening
    assert wait_for(lambda: r.canvas.turning is None, app)
    assert not r.closed_back and (r.canvas.book_geo["left"], r.canvas.book_geo["right"]) == (7, 8)
    r.turn(1)
    assert wait_for(lambda: r.canvas.turning is None, app) and r.closed_back
    r.go(3, force=True)                                           # any page opens the book
    assert not r.closed_back and r.canvas.book_geo["left"] == 3


def test_closing_by_hand_and_the_instant_effect(app, reader, settings):
    r = reader
    r.go(8, force=True)
    app.processEvents()
    c = r.begin_curl(1)
    assert (c.front, c.back, c.under, c.left) == (8, BACK, None, 7)
    c.move_to(QPointF(c.g.x() - c.rect.width() * 1.5, c.g.y()))
    r.release_curl(c, clicked=False, velocity=0)
    assert wait_for(lambda: r.canvas.turning is None, app) and r.closed_back
    c = r.begin_curl(-1)                                         # take the back cover and open the book again
    assert c.started_at_end and (c.front, c.back, c.left) == (8, BACK, 7)
    r.release_curl(c, clicked=True, velocity=0)
    assert wait_for(lambda: r.canvas.turning is None, app) and not r.closed_back
    r.effect_box.setCurrentIndex(r.effect_box.findData("none"))
    assert not r.booklike()                                       # (two plain pages: no closed book there)
    r.turn(1)
    assert not r.closed_back


def test_the_made_pages(app, reader):
    r = reader
    back = r.canvas.pixmap(BACK, r.zoom).toImage()
    cover = r.canvas.pixmap(0, r.zoom).toImage()
    assert back.size() == cover.size()
    b, c = back.pixelColor(back.width() // 2, back.height() // 2), cover.pixelColor(10, 10)
    assert b.hue() == pytest.approx(c.hue(), abs=25) and b.value() < c.value()     # the cover's colour, deeper
    blank = r.canvas.pixmap(BLANK, r.zoom).toImage()
    assert blank.pixelColor(blank.width() // 2, blank.height() // 2).lightness() > 220    # paper
    img = book_view.back_cover(None, 200, 300, "T", "A", "")                         # no cover picture: still fine
    assert img.width() == 200


def test_odd_last_page_gets_an_empty_page(app, lib, tmp_path, settings):
    from udp.gui.library_page import ReaderView
    settings.reader_mode, settings.reader_page_effect = "dual", "curl"
    b = lib.add(make_book(tmp_path / "even.pdf", 10))            # last page index 9 is a left page
    r = ReaderView(lib, settings)
    r.resize(1400, 900)
    r.show()
    assert r.open_book(lib.get(b.id))
    r.go(9, force=True)
    app.processEvents()
    assert (r.canvas.book_geo["left"], r.canvas.book_geo["right"]) == (9, BLANK)
    c = r.begin_curl(1)
    assert c.front == BLANK and c.back == BACK
    r.canvas.repaint()
    r.canvas.turning = None
    r.close_book()
