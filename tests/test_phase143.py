"""Phase 143, the speed part – long PDFs, long books: the list of pages, the Reader's search and its page turns must not hold
the window, and must show exactly what they showed before."""
from __future__ import annotations

import time

import pymupdf as fitz
import pytest

from udp import reader_core as rc

from .test_phase85 import qapp_85  # noqa: F401
from .test_phase99 import win as plain_win  # noqa: F401
from .test_phase140 import _wait, aside, clock, skin, win  # noqa: F401

PAGES = 400


@pytest.fixture(scope="module")
def long_pdf(tmp_path_factory):
    d = fitz.open()
    for i in range(PAGES):
        p = d.new_page(width=842 if i % 50 == 7 else 595, height=595 if i % 50 == 7 else 842)
        for k in range(45):
            p.insert_text((60, 60 + 16 * k), f"Page {i + 1}, line {k + 1}: plain words of an ordinary long book to read", fontsize=10)
        if i in (3, 200, 201, 390):
            p.insert_text((60, 800), "the Marigold stands here", fontsize=10)
    d[9].set_rotation(90)
    d.set_page_labels([{"startpage": 0, "prefix": "", "style": "r", "firstpagenum": 1},
                       {"startpage": 6, "prefix": "", "style": "D", "firstpagenum": 1}])
    out = tmp_path_factory.mktemp("long") / "long.pdf"
    d.save(out)
    return str(out)


# ================================================================== the list of pages beside the PDF
def _rows(pn):
    from PySide6.QtCore import Qt
    return [(pn.list.item(i).text(), pn.list.item(i).toolTip(), pn.list.item(i).data(Qt.UserRole)) for i in range(pn.list.count())]


def test_a_long_pdfs_page_list_comes_in_pieces_and_is_the_same(qapp_85, win, clock, long_pdf, monkeypatch):  # noqa: F811
    from udp.gui import page_panel
    win.show_page("pdf")
    ed = win.page("pdf").show_tool("edit")
    pn = ed.pages
    ed.open_path(long_pdf)
    assert _wait(qapp_85, lambda: ed.session is not None and pn.list.count() == PAGES and not pn._todo, 30)
    rows = _rows(pn)
    monkeypatch.setattr(page_panel, "AT_ONCE", 10_000)
    pn.refresh()
    assert _rows(pn) == rows and rows[8][0] == "9 · 3" and "turned 90°" in rows[9][1]
    monkeypatch.undo()

    # one page changed: its thumbnail alone is drawn again, and the window doesn't wait for all the others
    pn._draw_some()
    drawn = []
    real = pn._render
    monkeypatch.setattr(pn, "_render", lambda page, h: (drawn.append(page.number), real(page, h))[1])
    assert _wait(qapp_85, lambda: not pn._draw.isActive(), 60)
    drawn.clear()
    ed.view.go(300)
    ms = clock.during("a change in a 400-page PDF", lambda: ed._change(
        lambda: ed.session.doc[300].insert_text((72, 30), "Hello"), "x"), lambda: not pn._todo and not pn._draw.isActive() and drawn)
    assert set(drawn) == {300} and ms < 150
    ed.session.dirty = False


def test_pages_gone_while_the_list_is_being_made(qapp_85, win, long_pdf):  # noqa: F811
    win.show_page("pdf")
    ed = win.page("pdf").show_tool("edit")
    pn = ed.pages
    ed.open_path(long_pdf)
    assert _wait(qapp_85, lambda: ed.session is not None, 30)
    pn.refresh()
    assert pn._todo
    ed._change(lambda: ed.session.doc.delete_pages(range(100, 300)), "x")
    pn._rows_later()                                                     # (the old list's turn comes before the new one)
    pn.refresh()
    assert _wait(qapp_85, lambda: not pn._todo, 30)
    assert pn.list.count() == PAGES - 200 and all(pn._keys) and pn._keys == [ed.session.page_key(i) for i in range(PAGES - 200)]
    ed.session.dirty = False


# ================================================================== the Reader
@pytest.fixture()
def reader(qapp_85, win, long_pdf, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QMessageBox
    said = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text, *a: said.append(text))
    win.show_page("library")
    lp = win.page("library")
    lp.open_path(long_pdf)
    r = lp.reader
    assert _wait(qapp_85, lambda: r.doc is not None and r.doc.page_count == PAGES, 20)
    r.said = said
    yield r
    r.close_book()


def _enter(r, text=None):
    if text is not None:
        r.search_edit.setText(text)
    r._search()


def test_search_goes_to_the_first_match_and_counts_on(qapp_85, reader, clock):  # noqa: F811
    r = reader
    r.go(10)
    ms = clock.during("search in a 400-page book", lambda: _enter(r, "marigold"), lambda: r._found and not r._found["order"])
    assert ms < 150 and r.page == 200
    assert r.hits == rc.search(r.doc, "marigold") and [p for p, _ in r.hits] == [3, 200, 201, 390]
    assert "4 match(es) for" in r.title.text()
    seen = []
    for _ in range(4):
        _enter(r)
        seen.append(r.page)
    assert seen == [201, 390, 3, 200]                                   # (round again, as before)


def test_enter_does_not_search_again(qapp_85, reader, monkeypatch):  # noqa: F811
    r = reader
    _enter(r, "marigold")
    assert _wait(qapp_85, lambda: r._found and not r._found["order"], 20)
    asked = []
    real = rc.search_page
    monkeypatch.setattr(rc, "search_page", lambda *a: (asked.append(a[1]), real(*a))[1])
    _enter(r)
    assert not asked
    _enter(r, "plain words of")
    assert _wait(qapp_85, lambda: r._found and not r._found["order"], 20)
    assert asked and len(r.hits) >= 500                                 # (another word: searched)


def test_a_word_that_is_not_there_is_said_once(qapp_85, reader):  # noqa: F811
    r = reader
    _enter(r, "zzzqx")
    # (30 Dec 2026, corrected: said in the book's title line, no window to close any more)
    assert _wait(qapp_85, lambda: "is not in this book" in r.title.text(), 20)
    _wait(qapp_85, lambda: False, 0.3)
    assert "“zzzqx”" in r.title.text() and r.said == [] and r.hits == []


def test_another_word_or_a_closed_book_ends_the_search(qapp_85, reader):  # noqa: F811
    r = reader
    _enter(r, "zzzqx")
    assert r._found["order"]
    _enter(r, "marigold")
    assert _wait(qapp_85, lambda: r._found and not r._found["order"], 20)
    assert len(r.hits) == 4 and not r.said
    _enter(r, "zzzqx")
    r.close_book()
    _wait(qapp_85, lambda: False, 0.3)
    assert not r.said and r._found is None


@pytest.mark.parametrize("mode,effect", [("single", "none"), ("dual", "curl"), ("dual", "none"), ("scroll", "none")])
def test_the_next_page_is_drawn_before_you_turn(qapp_85, reader, mode, effect):  # noqa: F811
    r = reader
    r.effect_box.setCurrentIndex(r.effect_box.findData(effect))
    r.mode_box.setCurrentIndex(r.mode_box.findData(mode))
    r.go(20, force=True)
    want = {"single": [21], "dual": [21, 22] if effect == "curl" else [22, 23], "scroll": [21, 22]}[mode]
    assert _wait(qapp_85, lambda: all(r.canvas.drawn(p, r.zoom) for p in want), 5)
    a = r.canvas.pixmap(want[0], r.zoom).toImage()
    r.canvas.invalidate()
    assert r.canvas.pixmap(want[0], r.zoom).toImage() == a


def test_the_paper_is_the_same_wherever_it_is_made(qapp_85):  # noqa: F811
    from udp.gui import book_view as bv
    here = bv._texture("cream").copy()
    bv._TEXTURES.pop("cream")
    bv.warm("cream")
    end = time.monotonic() + 10
    while "cream" not in bv._TEXTURES and time.monotonic() < end:
        time.sleep(0.01)
    assert bv._TEXTURES["cream"] == here


# ================================================================== the Library with many books
NAMES = ["Samaresa Basu", "Samaresh Basu", "Basu, Samareśa, 1924-1988", "Manly P. Hall", "Manly Hall", "Manly Palmer Hall", "R. Tagore",
         "Rabindranath Tagore", "Rabindranath Thakur", "Unknown", "", "SAMARESH BASU", "Sunil Gangopadhyay", "Sunil Gangopadhyaya",
         "A B", "Ann Lee", "Anne Lee", "Anna Leigh", "Satyajit Ray", "Satyajit Roy", "শরৎচন্দ্র চট্টোপাধ্যায়", "শরৎ চট্টোপাধ্যায়"]


def test_the_same_pairs_of_authors_as_before():
    from udp import book_names as bn
    uniq = sorted({n for n in NAMES if n}, key=str.lower)
    for skip in (set(), {bn.pair_id("Manly P. Hall", "Manly Hall")}):
        want = [(a, b) for i, a in enumerate(uniq) for b in uniq[i + 1:]
                if bn.pair_id(a, b) not in skip and bn.same_person(a, b)]              # (the way it was done until now)
        assert want and bn.near_authors(NAMES, skip) == want


def test_all_books_are_read_once_and_never_shared(tmp_path):
    from udp.library import Book, Library
    lib = Library(tmp_path / "l.db")
    for i in range(3):
        lib.update(Book(path=str(tmp_path / f"{i}.pdf"), id=str(i), title=f"T{i}", tags=["a"], bookmarks=[{"page": 1, "label": "x"}]))
    one = lib.all()
    one[0].title = "changed, not saved"
    one[0].tags.append("b")
    one[0].bookmarks[0]["page"] = 9
    two = lib.all()
    assert (two[0].title, two[0].tags, two[0].bookmarks) == ("T0", ["a"], [{"page": 1, "label": "x"}])
    lib.update(one[0])
    assert lib.all()[0].tags == ["a", "b"] and lib.all()[0] == lib.get("0")
    other = Library(tmp_path / "l.db")                                    # (another connection writes)
    b = other.get("1")
    b.title = "from elsewhere"
    other.update(b)
    assert [x.title for x in lib.all()][1] == "from elsewhere"
    lib.remove("2")
    assert len(lib.all()) == 2 == len(other.all())


def test_a_library_of_600_books_opens_and_closes_a_book_at_once(qapp_85, win, clock, tmp_path):  # noqa: F811
    from udp.library import Book
    win.show_page("library")
    lp = win.page("library")
    d = fitz.open()
    d.new_page().insert_text((72, 72), "hello words")
    d.save(tmp_path / "real.pdf")
    with lp.lib._lock:
        lp.lib._c.execute("BEGIN")
        for i in range(600):
            lp.lib._save(Book(path=str(tmp_path / f"b{i}.pdf"), title=f"Book {i}", author=f"{'Abcdefghij'[i % 10]}nna{i % 97} Writer{i % 60}",
                              fmt="PDF"))
        lp.lib._c.execute("COMMIT")
    lp.refresh_shelves()
    _wait(qapp_85, lambda: False, 1.0)
    a = clock.during("a book opened, 600 books", lambda: lp.open_path(str(tmp_path / "real.pdf")), s=1.0)
    b = clock.during("back to 600 books", lambda: lp.reader._back(), s=1.0)
    assert max(a, b) < 150, (a, b, clock.where)


def _books(folder, n, bad=()):
    folder.mkdir(exist_ok=True)
    for i in range(n):
        d = fitz.open()
        p = d.new_page()
        p.draw_rect(fitz.Rect(0, 0, 595, 842), fill=((i * 37 % 255) / 255, 0.4, 0.6), color=None)
        p.insert_text((72, 200), f"Book {i}", fontsize=40)
        d.set_metadata({"title": f"Book {i:03d}", "author": f"Writer {i % 7}"})
        d.save(folder / f"b{i:03d}.pdf")
        d.close()
    for i in bad:
        (folder / f"bad{i}.pdf").write_bytes(b"%PDF-1.4 nothing useful")


def test_a_folder_of_books_is_added_beside_the_window(qapp_85, win, clock, tmp_path):  # noqa: F811
    _books(tmp_path / "many", 120)
    win.show_page("library")
    lp = win.page("library")
    lp.refresh_shelves()
    _wait(qapp_85, lambda: False, 0.5)
    had, got = len(lp.lib.all()), []
    ms = clock.during("a folder of 120 books added", lambda: lp.add_paths([str(tmp_path / "many")], done=got.append), lambda: got)
    assert got == [120] and len(lp.lib.all()) == had + 120
    assert ms < 150, clock.where


def test_all_books_shows_at_once_and_the_covers_follow(qapp_85, win, clock, tmp_path):  # noqa: F811
    from PySide6.QtGui import QIcon

    from udp.gui import library_home as lh
    from udp.gui.library_page import COVER_DUE
    _books(tmp_path / "many", 60, bad=(1,))
    win.show_page("library")
    lp = win.page("library")
    lp.lib.add_folder(str(tmp_path / "many"))
    lp.select_shelf("all")
    n = lp.grid.count()
    assert n >= 60 and lp.grid.item(0).data(COVER_DUE)
    ms = clock.during("covers of 60 books made", lambda: None, lambda: not lp._due_books and not lp._making_cover)
    assert ms < 150, clock.where
    for i in range(n):                                                    # each is the picture it was before
        it = lp.grid.item(i)
        b = lp.lib.get(it.data(0x0100))
        lh._COVERS.clear()
        want = QIcon(lh.cover_pixmap(b, lp._cover_file, 120, 170)).pixmap(120, 170).toImage()
        assert it.icon().pixmap(120, 170).toImage() == want, b.title
    # the second look: every cover is there with the list
    for i in range(n):
        lh.cover_pixmap(lp.lib.get(lp.grid.item(i).data(0x0100)), lp._cover_file, 120, 170)
    lp.refresh_books()
    due = [lp.grid.item(i).text() for i in range(n) if lp.grid.item(i).data(COVER_DUE)]
    assert len(due) <= 1                                                  # (the damaged one has none)


def test_home_draws_a_new_books_cover_a_moment_later(qapp_85, win, tmp_path):  # noqa: F811
    _books(tmp_path / "few", 3, bad=(1,))
    win.show_page("library")
    lp = win.page("library")
    lp.add_paths([str(p) for p in sorted((tmp_path / "few").iterdir())])
    lp.select_shelf("home")
    ids = [b.id for b in lp.lib.all() if b.title.startswith("Book ")]
    assert _wait(qapp_85, lambda: all((lp.covers_dir / f"{i}.png").exists() for i in ids) and not lp._making_cover, 20)
    _wait(qapp_85, lambda: False, 0.5)
    assert not lp._making_cover and not list(lp.covers_dir.glob("*.part"))    # (the damaged one isn't tried for ever)
