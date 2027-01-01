"""30 Dec 2026 – a job stays where it began: a free copy of a book is found, loaded and put on the shelf on the book's own page; a
part of Rangvo that isn't in the menu still does its work, and the menu never changes by itself."""
import time

import pymupdf
import pytest
from PySide6.QtWidgets import QMessageBox

from udp import book_world as bw
from udp import config, packs
from udp import finder as fd

from .test_phase34 import app, pump  # noqa: F401
from .test_phase74 import _window

BOOK = bw.WorldBook(key="/works/OL1W", title="Pride and Prejudice", authors=["Jane Austen"], access="public")


def until(cond, app, t=20):  # noqa: F811
    end = time.time() + t
    while not cond() and time.time() < end:
        pump(app, 0.05)
    return cond()


def found(title="Pride and Prejudice", ext=".epub", source="Project Gutenberg", author="Austen, Jane", url="", **k):
    return fd.Found(title=title, author=author, ext=ext, source=source, name="Pride and Prejudice" + ext,
                    url=url or f"https://example.org/{source}{title}{ext}".replace(" ", ""), **k)


@pytest.fixture
def book_pdf(tmp_path):
    d = pymupdf.open()
    for i in range(12):
        d.new_page().insert_text((72, 72), f"It is a truth universally acknowledged {i}")
    return d.tobytes()


@pytest.fixture
def win(app, tmp_path, monkeypatch):  # noqa: F811
    s = config.Settings()
    s.download_dir = str(tmp_path / "dl")
    s.packs = ["reader", "pdf"]
    s.remember_layout = False
    s.library_online_noted = True
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.No)
    monkeypatch.setattr(bw, "details", lambda b, _s: bw.WorldDetails())
    monkeypatch.setattr(bw, "book_cover", lambda *a, **k: None)
    w, db = _window(tmp_path, s)
    w.asked = asked
    w.show()
    w.show_page("library")
    pump(app, 0.3)
    yield w
    for b in w.library().all():                          # (the tests share one library)
        w.library().remove(b.id)
    w._quitting = True
    w.hide()
    w.m.shutdown() if hasattr(w.m, "shutdown") else None
    db.close()


def serve(tmp_path, data):
    import functools
    import http.server
    import threading
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "pp.pdf").write_bytes(data)

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path / "web")))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}/pp.pdf"


def near(monkeypatch, w, files, verdict="ok"):
    """The search finds these; the download may come from this PC."""
    def search(text, kind, sources, settings, stop=None, on_found=None, **_k):
        assert kind == "ebooks" and "pride and prejudice" in text.lower()
        on_found("Project Gutenberg", files)
        return fd.SearchResult(files=files, counts={"Project Gutenberg": len(files)})
    monkeypatch.setattr(fd, "search", search)
    monkeypatch.setattr(fd, "check", lambda f, _s: (verdict, "the website refused", 1000, f.url))
    add = w.m.add
    monkeypatch.setattr(w.m, "add", lambda url, **k: add(url, **{**k, "public_only": False}))


def test_found_loaded_and_read_without_leaving_the_book(app, win, tmp_path, book_pdf, monkeypatch):  # noqa: F811
    srv, url = serve(tmp_path, book_pdf)
    near(monkeypatch, win, [found(ext=".pdf", url=url, size=len(book_pdf))])
    lp = win.page("library")
    lp.show_world(BOOK)
    w = lp.world_details
    menu = {k: it.isHidden() for k, it in win.nav_items.items()}
    w.main_b.click()
    assert until(lambda: w.free.get_b.isVisible() and w.free._stop is None, app)
    assert "PDF" in w.free.pick.buttons()[0].text() and "Project Gutenberg" in w.free.pick.buttons()[0].text()
    assert not w.main_b.isVisible() and not w.free.more_b.isVisible()                                # (Find Files isn't one of the chosen parts)
    w.free.get_b.click()
    assert until(lambda: w.main_b.text().startswith("Read now"), app), w.free.say.text()
    assert "On your shelf" in w.free.say.text() and bw.owned(lp.lib, BOOK) is not None
    assert not win.next_bar.isVisible()
    assert win.current_page() == "library" and win.asked == []
    assert packs.chosen(win.s) == ["core", "reader", "pdf"] and menu == {k: it.isHidden() for k, it in win.nav_items.items()}
    w.main_b.click()
    pump(app, 0.3)
    assert lp.stack.currentWidget() is lp.reader and lp.reader.book.title == "Pride and Prejudice"
    lp.reader._back()
    srv.shutdown()


def test_a_copy_that_is_refused_says_so_and_another_can_be_taken(app, win, monkeypatch):  # noqa: F811
    near(monkeypatch, win, [found(), found(ext=".pdf", source="Internet Archive")], verdict="refused")
    lp = win.page("library")
    lp.show_world(BOOK)
    f = lp.world_details.free
    lp.world_details.main_b.click()
    assert until(lambda: f.get_b.isVisible() and f._stop is None, app)
    f.get_b.click()
    assert until(lambda: "can't be had" in f.say.text(), app) and "Take another one" in f.say.text()
    assert f.get_b.isEnabled() and f.get_b.text() == "Get it" and not win.m.items


def test_nothing_found_and_no_answer(app, win, monkeypatch):  # noqa: F811
    lp = win.page("library")
    lp.show_world(BOOK)
    f = lp.world_details.free
    monkeypatch.setattr(fd, "search", lambda *a, **k: fd.SearchResult(counts={"x": 0}, borrow=[("P", "u")]))
    f.look()
    assert until(lambda: "No free, legal copy" in f.say.text(), app) and "borrow" in f.say.text() and not f.get_b.isVisible()
    monkeypatch.setattr(fd, "search", lambda *a, **k: fd.SearchResult(problems={"x": "no answer"}))
    f.look()
    assert until(lambda: "is this PC online" in f.say.text(), app)
    win.s.packs = []
    f.look()
    assert until(lambda: f.more_b.isVisible(), app)                     # (Find Files is in the menu: more results there)


def test_only_the_book_itself_best_first():
    from udp.gui.free_copy import is_it, order
    good = found()
    assert is_it(BOOK, good) and is_it(BOOK, found(title="Pride and Prejudice: a novel"))
    assert not is_it(BOOK, found(title="Notes on Pride and Prejudice for students and teachers", author="Someone Else"))
    assert not is_it(BOOK, found(author="Seth Grahame"))
    assert not is_it(BOOK, found(ext=".zip"))
    fi = found(source="Wikisource", language="Finnish")
    pdf = found(ext=".pdf", source="Internet Archive", language="English")
    std = found(source="Standard Ebooks", language="English")
    assert order(BOOK, [fi, pdf, good, std, std]) == [std, pdf, good, fi]
    assert order(BOOK, [std, fi], "Finnish")[0] is fi


def test_a_book_left_while_it_loads_still_arrives(app, win, tmp_path, book_pdf, monkeypatch):  # noqa: F811
    srv, url = serve(tmp_path, book_pdf)
    near(monkeypatch, win, [found(ext=".pdf", url=url)])
    lp = win.page("library")
    lp.show_world(BOOK)
    w = lp.world_details
    w.main_b.click()
    assert until(lambda: w.free.get_b.isVisible() and w.free._stop is None, app)
    w.free.get_b.click()
    lp.show_world(bw.WorldBook(key="/works/OL2W", title="Another", authors=["A B"]))
    assert not w.free.isVisible()
    assert until(lambda: bw.owned(lp.lib, BOOK) is not None, app)
    assert w.main_b.text() == "Find a free copy"                         # (the other book's page didn't change)
    srv.shutdown()


def test_a_part_that_is_not_in_the_menu_still_works(app, win, tmp_path, monkeypatch):  # noqa: F811
    song = tmp_path / "a.mp3"
    song.write_bytes(b"ID3")
    got = []
    monkeypatch.setattr(win, "page", lambda k, _p=win.page: _p(k) if k != "player" else
                        type("P", (), {"add": lambda self, x: got.append(x)})())
    win.open_file_in_app(str(song))
    assert got == [[str(song)]] and win.asked == []
    assert win.nav_items["player"].isHidden() and packs.chosen(win.s) == ["core", "reader", "pdf"]
    win.show_page("library")
    assert win.current_page() == "library"
