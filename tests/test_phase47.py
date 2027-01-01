"""Phase 47 – the Library's online half: Popular Now (Open Library trending), a world book's details, covers, Book
World news (RSS / Atom), the stories behind your books (Wikipedia), Want to read, and the screens.

The network is replaced by a stand-in that answers with data shaped exactly like the live services (checked against
openlibrary.org and theguardian.com on 27 Oct 2026), so the tests are repeatable offline. One test checks that the
real client still refuses a local address."""
import json
import time

import pytest

from udp import book_world as bw
from udp.library import Library

TRENDING = {"query": "/trending/daily", "days": 1, "hours": 0, "works": [
    {"key": "/works/OL17930368W", "title": "Atomic Habits", "author_name": ["James Clear"],
     "author_key": ["OL7422948A"], "cover_i": 12539702, "edition_count": 42, "first_publish_year": 2016,
     "ebook_access": "printdisabled", "has_fulltext": True, "language": ["ind", "spa", "eng"]},
    {"key": "/works/OL66554W", "title": "Pride and Prejudice", "author_name": ["Jane Austen"], "cover_i": 14348537,
     "edition_count": 3000, "first_publish_year": 1813, "ebook_access": "public", "language": ["eng"]},
    {"key": "/works/OL1W", "title": "<b>Clean</b> &amp; tidy", "author_name": ["A. Writer"], "cover_i": 0,
     "ebook_access": "weird-value"},
    {"key": "javascript:alert(1)", "title": "bad key"},
    {"key": "/works/OL2W", "title": ""}]}
WORK = {"description": {"type": "/type/text", "value": "No matter your goals, <b>Atomic Habits</b> offers a proven "
                                                        "framework.\r\n\r\n----------\r\nSee also ([source][1])"},
        "subjects": ["Habit", "Habit breaking", 7, "Business"], "key": "/works/OL17930368W", "title": "Atomic Habits"}
RATINGS = {"summary": {"average": 3.968005445881552, "count": 1469}, "counts": {"1": 243, "5": 877}}
SHELVES = {"counts": {"want_to_read": 58053, "currently_reading": 5052, "already_read": 1744}}
EDITIONS = {"size": 42, "entries": [{"number_of_pages": 320, "publishers": ["Random House Business"],
                                     "isbn_10": ["1847941834"]},
                                    {"number_of_pages": 290, "isbn_13": ["978-0-7352-1129-2"]},
                                    {"number_of_pages": 99999}, {"number_of_pages": 306}]}
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 2000
RSS = ("""<?xml version="1.0"?><rss xmlns:media="http://search.yahoo.com/mrss/" version="2.0"><channel>
<title>Books | The Guardian</title>
<item><title>Music Against the Night by Yiyun Li review – a virtuosic interrogation</title>
<link>https://www.theguardian.com/books/2026/oct/26/music-against-the-night</link>
<description>&lt;p&gt;What does it cost, to live your life in the hope of immortality? Li examines the gulf between
talent and genius through the marriage of two real-life musicians that goes on and on and on and on and on and on
and on and on and on and on and on and on and on and on and on and on and on and on.&lt;/p&gt;&lt;p&gt;In his recently
published book the whole review continues for many paragraphs.&lt;/p&gt;</description>
<pubDate>Mon, 26 Oct 2026 06:30:00 GMT</pubDate></item>
<item><title>Plain http item</title><link>http://insecure.example.org/a</link></item>
<item><title>Same story twice</title><link>https://lithub.com/same</link><pubDate>Sun, 25 Oct 2026 10:00:00 GMT</pubDate>
</item></channel></rss>""").encode()
ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Lit</title>
<entry><title>An essay on rereading</title><link rel="alternate" href="https://lithub.com/essay"/>
<updated>2026-10-27T01:00:00Z</updated><summary>Why we go back.</summary></entry>
<entry><title>Same story twice</title><link href="https://lithub.com/same"/><updated>2026-10-25T10:00:00Z</updated></entry>
</feed>"""


class FakeNet:
    """Answers like the live services; records every address asked for."""
    calls: list = []
    routes: dict = {}

    def __init__(self, *a, **k):
        pass

    def get(self, url, params=None, limit=0):
        FakeNet.calls.append((url, dict(params or {})))
        for prefix, answer in FakeNet.routes.items():
            if url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                if callable(answer):
                    answer = answer(url, params or {})
                return answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        raise RuntimeError("answered 404")

    def close(self):
        pass


@pytest.fixture()
def net(monkeypatch, settings):
    FakeNet.calls = []
    FakeNet.routes = {
        f"{bw.OL}/trending/": TRENDING,
        f"{bw.OL}/works/OL17930368W.json": WORK,
        f"{bw.OL}/works/OL17930368W/ratings.json": RATINGS,
        f"{bw.OL}/works/OL17930368W/bookshelves.json": SHELVES,
        f"{bw.OL}/works/OL17930368W/editions.json": EDITIONS,
        f"{bw.COVERS}/b/id/": JPEG,
    }
    monkeypatch.setattr(bw, "_net", lambda *a, **k: FakeNet())
    return FakeNet


# ------------------------------------------------------------------ Popular Now
def test_trending_parsed_cached_and_offline_fallback(net, settings):
    books, fresh = bw.trending("daily", settings)
    assert fresh and [b.title for b in books] == ["Atomic Habits", "Pride and Prejudice", "Clean & tidy"]
    a = books[0]
    assert (a.key, a.author, a.year, a.cover_id, a.editions, a.access) == (
        "/works/OL17930368W", "James Clear", 2016, 12539702, 42, "printdisabled")
    assert a.url == "https://openlibrary.org/works/OL17930368W" and books[2].access == ""   # unknown value dropped
    assert net.calls[0] == (f"{bw.OL}/trending/daily.json", {"limit": 24})
    bw.trending("daily", settings)
    assert len(net.calls) == 1                                     # second time: from the cache
    net.routes[f"{bw.OL}/trending/"] = RuntimeError("offline")
    books2, fresh2 = bw.trending("daily", settings, force=True)
    assert not fresh2 and len(books2) == 3                          # offline: the last list
    with pytest.raises(bw.WorldError, match="Open Library couldn't be reached"):
        bw.trending("weekly", settings)                             # nothing cached for this period
    assert bw.trending("nonsense", settings)[0][0].title == "Atomic Habits"   # unknown period → daily


def test_world_details_parsed_and_cached(net, settings):
    book = bw.parse_trending(TRENDING)[0]
    d = bw.details(book, settings)
    assert d.description == "No matter your goals, Atomic Habits offers a proven framework."
    assert d.subjects == ["Habit", "Habit breaking", "Business"]
    assert (d.rating, d.rating_count, d.want_to_read, d.reading, d.have_read) == (3.97, 1469, 58053, 5052, 1744)
    assert d.pages == 306 and d.isbn == "1847941834" and d.publisher == "Random House Business"
    n = len(net.calls)
    bw.details(book, settings)
    assert len(net.calls) == n                                     # a week in the cache
    with pytest.raises(bw.WorldError):
        bw.details(bw.WorldBook(key="/works/../../etc", title="x"), settings)


def test_covers_checked_cached_and_pruned(net, settings, monkeypatch):
    p = bw.cover_file(12539702, "M", settings)
    assert p.endswith("12539702-M.jpg") and open(p, "rb").read() == JPEG
    n = len(net.calls)
    assert bw.cover_file(12539702, "M", settings) == p and len(net.calls) == n
    assert net.calls[0] == (f"{bw.COVERS}/b/id/12539702-M.jpg", {"default": "false"})
    net.routes[f"{bw.COVERS}/b/id/"] = b"<html>not a picture</html>" * 50
    assert bw.cover_file(5, "M", settings) == ""
    net.routes[f"{bw.COVERS}/b/id/"] = b"\xff\xd8\xff" + b"\x00" * 100          # Open Library's 1×1 "no cover"
    assert bw.cover_file(6, "M", settings) == ""
    assert bw.cover_file(0, "M", settings) == "" and bw.cover_file(7, "XXL", settings) == ""
    net.routes[f"{bw.COVERS}/b/id/"] = JPEG
    monkeypatch.setattr(bw, "MAX_COVERS", 3)
    for i in range(10, 16):
        bw.cover_file(i, "S", settings)
        time.sleep(0.01)
    assert len(list((bw._dir() / "covers").glob("*.jpg"))) == 3
    files = bw.covers(bw.parse_trending(TRENDING), settings)
    assert set(files) == {"/works/OL17930368W", "/works/OL66554W"}           # (no cover id → none asked)


def test_owned_matches_your_copy(tmp_path, settings):
    import pymupdf
    lib = Library(tmp_path / "l.db")
    p = tmp_path / "habits.pdf"
    d = pymupdf.open()
    d.new_page()
    d.set_metadata({"title": "Atomic Habits: An Easy & Proven Way", "author": "James Clear"})
    d.save(str(p))
    mine = lib.add(str(p))
    books = bw.parse_trending(TRENDING)
    assert bw.owned(lib, books[0]).id == mine.id
    assert bw.owned(lib, books[1]) is None
    assert bw.free_copy_query(books[1]) == "pride and prejudice Jane Austen"
    lib.add_wish(books[1].key, {"key": books[1].key, "title": books[1].title})
    lib.add_wish(books[0].key, {"key": books[0].key, "title": books[0].title})
    assert lib.is_wished(books[1].key) and [w["title"] for w in lib.wishes()][0] in ("Atomic Habits",
                                                                                     "Pride and Prejudice")
    lib.remove_wish(books[1].key)
    assert not lib.is_wished(books[1].key) and len(lib.wishes()) == 1
    lib.close()


# ------------------------------------------------------------------ news
def test_news_merged_sorted_deduplicated_and_short(net, settings):
    feeds = [("The Guardian", "https://g.example/rss"), ("Literary Hub", "https://l.example/feed"),
             ("Down", "https://down.example/feed")]
    net.routes["https://g.example/rss"] = RSS
    net.routes["https://l.example/feed"] = ATOM
    net.routes["https://down.example/feed"] = RuntimeError("answered 503")
    items, problems = bw.news(settings, feeds=feeds)
    assert [i.title for i in items] == ["An essay on rereading",
                                        "Music Against the Night by Yiyun Li review – a virtuosic interrogation",
                                        "Same story twice"]
    assert all(i.link.startswith("https://") for i in items)                   # the http item was dropped
    g = items[1]
    assert g.source == "The Guardian" and len(g.summary) <= 221 and g.summary.endswith("…")
    assert "whole review" not in g.summary                                    # a teaser, never the article
    assert problems == ["Down: answered 503"]
    n = len(net.calls)
    assert bw.news(settings, feeds=feeds)[0][0].title == "An essay on rereading" and len(net.calls) == n


def test_feeds_never_expand_entities(tmp_path):
    secret = tmp_path / "s.txt"
    secret.write_text("TOP-SECRET")
    evil = (f'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file://{secret.as_posix()}">]>'
            '<rss><channel><item><title>&x; hi</title><link>https://e.org/a</link></item></channel></rss>').encode()
    items = bw.parse_feed(evil, "X")
    assert all("TOP-SECRET" not in i.title for i in items)


def test_article_view_is_cleaned_and_links_checked(net, settings):
    out = bw.reader_html('<p onclick="x()" style="color:red">Hello <img src="https://t.example/p.jpg">'
                         '<a href="javascript:alert(1)">bad</a> <a href="https://ok.example/">ok</a></p>'
                         '<iframe src="https://e/"></iframe><script>steal()</script><form><input></form>')
    assert "img" not in out and "script" not in out and "iframe" not in out and "onclick" not in out
    assert "javascript" not in out and 'href="https://ok.example/"' in out and "style" not in out
    from udp.article import ArticleError
    for bad in ("http://example.org/a", "https://127.0.0.1/x", "https://localhost/a", "file:///etc/passwd"):
        with pytest.raises(ArticleError):
            bw.news_article(bad, settings)


def test_real_client_refuses_local_addresses(settings):
    from udp.finder import Net, Refused
    n = Net(settings)
    try:
        with pytest.raises((Refused, Exception)) as e:
            n.get("https://127.0.0.1:9/trending/daily.json")
        assert "refused" in str(e.value).lower()
    finally:
        n.close()


# ------------------------------------------------------------------ the stories behind your books
class _B:
    def __init__(self, title, author="", id_="b1"):
        self.title, self.author, self.id = title, author, id_


def test_stories_match_wikipedia_carefully(net, settings):
    def search(url, params):
        if params.get("list") == "search":
            q = params["srsearch"]
            if "pride" in q:
                return {"query": {"search": [{"title": "Pride and Prejudice"}, {"title": "Jane Austen"}]}}
            return {"query": {"search": [{"title": "Habit (psychology)"}]}}
        if params.get("exintro"):
            return {"query": {"pages": [{"title": "Pride and Prejudice",
                                         "extract": "Pride and Prejudice is the second novel by English author Jane "
                                                    "Austen, published in 1813. A novel of manners, it follows ..."}]}}
        return {"query": {"pages": [{"title": "Pride and Prejudice",
                                     "extract": "Intro paragraph.\n== Background ==\nWritten in 1796.\n\n"}]}}
    net.routes[bw.WIKI_API] = search
    s = bw.story_for(_B("Pride and Prejudice", "Jane Austen"), settings)
    assert s.wiki_title == "Pride and Prejudice" and s.extract.startswith("Pride and Prejudice is the second")
    assert s.url == "https://en.wikipedia.org/wiki/Pride_and_Prejudice"
    assert net.calls[0][1]["srsearch"] == "pride and prejudice austen book"
    assert bw.story_for(_B("My Physics Notes", id_="b2"), settings) is None      # no clear match → nothing
    n = len(net.calls)
    assert bw.story_for(_B("My Physics Notes", id_="b2"), settings) is None and len(net.calls) == n   # remembered
    assert bw.story_for(_B("ab"), settings) is None                             # too short to search
    text, url = bw.wiki_article("Pride and Prejudice", settings)
    assert "== Background ==" in text and url.endswith("Pride_and_Prejudice")
    out = bw.stories([_B("Pride and Prejudice", "Jane Austen"), _B("My Physics Notes", id_="b2")], settings)
    assert [x.wiki_title for x in out] == ["Pride and Prejudice"]


# ------------------------------------------------------------------ the screens
@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a, "Paper")
    yield a
    theme.apply(a, "Dark")


def wait_for(cond, app, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture()
def page(app, net, settings, tmp_path):
    from udp.gui.library_page import LibraryPage
    net.routes["https://g.example/rss"] = RSS
    import udp.book_world as m
    m.FEEDS = [("The Guardian", "https://g.example/rss")]
    lib = Library(tmp_path / "p.db")
    settings.display_name, settings.name_asked = "Tanmoy", True
    p = LibraryPage(settings, lib)
    p.resize(1400, 1000)
    p.show()
    app.processEvents()
    yield p, lib
    p.close()
    lib.close()


def test_note_popular_details_find_and_want_to_read(app, page, settings):
    from udp import config
    p, lib = page
    h = p.home
    assert h.note.isVisible()                                   # the one-time note
    assert wait_for(lambda: h.popular.row.count() == 3, app)
    texts = {h.popular.row.item(i).text().split("\n")[0]: h.popular.row.item(i).text() for i in range(3)}
    assert texts["Pride and Prejudice"].endswith("Free to read") and "Borrow free" not in texts["Atomic Habits"]
    h.note._ok()
    assert not h.note.isVisible() and settings.library_online_noted
    config.reset_cache()
    assert config.load().library_online_noted
    asked = []
    p.find_files.connect(asked.append)
    h.popular._clicked(next(h.popular.row.item(i) for i in range(3)           # (Phase 107: a new order every day)
                            if h.popular.row.item(i).text().startswith("Atomic Habits")))
    w = p.world_details
    assert p.stack.currentWidget() is w and w.title_l.text() == "Atomic Habits"
    assert wait_for(lambda: "1,469 ratings" in w.rating_l.text(), app)
    assert "58,053 want to read" in w.rating_l.text() and "proven framework" in w.desc.text()
    facts = [w.facts.itemAt(i).widget().text() for i in range(w.facts.count())]
    assert "306 pages" in facts and "2016" in facts and "Habit, Habit breaking, Business" in facts
    assert w.main_b.text() == "Find a free copy" and w.ol_b.text() == "See on Open Library"
    w.main_b.click()
    assert asked == ["atomic habits James Clear"]
    w._wish()
    assert lib.is_wished("/works/OL17930368W")
    assert any(p.shelves.item(i).text() == "Want to read  (1)" for i in range(p.shelves.count()))
    p.select_shelf("wish")
    assert p.views.currentWidget() is p.wish_view and p.wish_view.grid.count() == 1
    w.back.emit()
    assert p.stack.currentIndex() == 0


def test_world_book_you_own_opens_your_copy(app, page, tmp_path):
    import pymupdf
    p, lib = page
    f = tmp_path / "pp.pdf"
    d = pymupdf.open()
    d.new_page().insert_text((72, 72), "It is a truth universally acknowledged")
    d.set_metadata({"title": "Pride and Prejudice", "author": "Jane Austen"})
    d.save(str(f))
    lib.add(str(f))
    p.show_world(bw.parse_trending(TRENDING)[1])
    w = p.world_details
    assert w.main_b.text().startswith("Read your copy") and w.ol_b.text() == "Read free on Open Library"
    w.main_b.click()
    assert p.stack.currentWidget() is p.reader and p.reader.book.title == "Pride and Prejudice"
    p.reader._back()


def test_book_world_news_reading_view_and_stories(app, page, monkeypatch):
    from udp import article
    from udp.gui.library_world import ReadingView
    p, lib = page
    card = p.home.world
    assert wait_for(lambda: card.state["news"] == "done" and card.list.count() >= 2, app)
    shown = []
    monkeypatch.setattr(ReadingView, "show", lambda self: shown.append(self))
    monkeypatch.setattr(bw, "news_article", lambda url, s=None: article.Article(
        url=url, title="Music Against the Night review", byline="A Critic", site="The Guardian",
        html='<p>Full text here.</p><img src="https://x/y.jpg"><script>x()</script>'))
    card.open_news(card.items[0])
    v = shown[-1]
    assert wait_for(lambda: "Full text here" in v.body.toHtml(), app)
    assert "y.jpg" not in v.body.toHtml() and "A Critic" in v.meta.text() and "The Guardian" in v.credit.text()
    monkeypatch.setattr(bw, "news_article", lambda url, s=None: (_ for _ in ()).throw(
        article.ArticleError("This article is for the site's subscribers.")))
    # (30 Dec 2026, corrected: before, the window said "couldn't be shown, use Open original" – a second click for the
    # user. Now the article's own website opens in the browser by itself, and the empty window is closed.)
    from udp.gui import library_world as lw
    opened = []
    monkeypatch.setattr(lw.QDesktopServices, "openUrl", lambda u: opened.append(u.toString()) or True)
    link = card.items[0].link
    card.open_news(card.items[0])
    assert wait_for(lambda: opened == [link], app)
    assert "opened in your browser" in card.status.text()
    monkeypatch.setattr(bw, "stories", lambda books, s=None: [bw.Story("b", "Pride and Prejudice",
                                                                       "Pride and Prejudice", "A novel of manners.",
                                                                       "https://en.wikipedia.org/wiki/P")])
    card.story_b.setChecked(True)
    card.show_tab()
    assert wait_for(lambda: card.state["stories"] == "done" and card.list.count() == 1, app)
    assert card.credit.text() == "From Wikipedia"


def test_switches_hide_the_online_parts(app, page, settings):
    from udp.gui.library_world import OnlineChoices
    p, _lib = page
    dlg = OnlineChoices(settings)
    dlg.pop.setChecked(False)
    dlg.news.setChecked(False)
    dlg.st.setChecked(False)
    dlg._save()
    p.home.refresh()
    assert not p.home.popular.isVisibleTo(p.home) and not p.home.world.isVisibleTo(p.home)
    assert not p.home.note.isVisibleTo(p.home)
    from udp.gui.settings_dialog import SettingsDialog
    sd = SettingsDialog(settings)
    assert not sd.lib_pop.isChecked() and not sd.lib_news.isChecked() and not sd.lib_stories.isChecked()
    sd.lib_news.setChecked(True)
    sd._save()
    assert sd.s.library_news and not sd.s.library_popular


def test_find_free_copy_fills_find_files():
    from udp.gui.main_window import MainWindow

    class FakeFinder:
        def __init__(self):
            from PySide6.QtWidgets import QComboBox
            self.kind = QComboBox()
            for k in ("any", "ebooks", "papers"):
                self.kind.addItem(k, k)
            self.searched = None

        def search(self, words):
            self.searched = words

    class Win:
        def __init__(self):
            self.shown, self.fp = None, FakeFinder()

        def show_page(self, k):
            self.shown = k

        def page(self, k):
            return self.fp
    w = Win()
    MainWindow.find_free_copy(w, "pride and prejudice Jane Austen")
    assert w.shown == "search" and w.fp.kind.currentData() == "ebooks"
    assert w.fp.searched == "pride and prejudice Jane Austen"

