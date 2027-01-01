"""30 Dec 2026 – "Behind your books": an article opened empty (the owner's screenshot: "The Secret Teachings of All Ages … For
Sale", Artsy). No shops in the list, a story that can only be read in the browser opens there with the one click, and no
technical sentence that sends the reader away."""
import types

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from udp import article, config
from udp import book_world as bw
from udp import finder_personal as fp
from udp.gui import library_world as lw

from .test_phase34 import app, pump  # noqa: F401

G = "https://news.google.com/rss/articles/CBMi"
FEED = [("The Secret Teachings of All Ages. Harcover Facsimile... (ca. 2022) by Manly Palmer Hall - For Sale - Artsy", "Artsy"),
        ("The Secret Teachings of All Ages by Manly P. Hall: buy online at the lowest price - Flipkart", "Flipkart"),
        ("Why Manly P. Hall's The Secret Teachings of All Ages still finds readers - The Guardian", "The Guardian"),
        ("The Secret Teachings of All Ages: An Encyclopedic Outline by Manly P. Hall - Publishers Weekly", "Publishers Weekly")]


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda u: urls.append(u.toString()) or True))
    return urls


def test_shops_are_no_stories_and_the_headline_stands_there_once(monkeypatch):
    kept = [{"title": t, "link": f"{G}{n}", "source": "Google News", "published": 100.0 - n,
             "summary": t.replace(" - ", "  ")} for n, (t, _p) in enumerate(FEED)]
    monkeypatch.delenv("UDP_NO_WEB_SEARCH", raising=False)
    monkeypatch.setattr(bw, "_read_cache", lambda name, age: kept)              # (also what was fetched before the repair)
    got = fp.book_news([types.SimpleNamespace(title="The Secret Teachings of All Ages", author="Manly P. Hall")])
    assert [it.source.split(" · ")[0] for _b, it in got] == ["The Guardian", "Publishers Weekly"]
    assert all(it.summary == "" for _b, it in got)
    for fine in ("Kamala Das: the price of freedom", "A novel about a sale of land", "Lot and his wife: a reading"):
        assert fp.is_story(fine, "The Hindu"), fine


def _card(app, monkeypatch, items=(), gnews=()):  # noqa: F811
    monkeypatch.setattr(bw, "news", lambda *a, **k: (list(items), []))
    s = config.Settings()
    card = lw.BookWorldCard(s, lambda: [])
    card.resize(700, 600)
    card.items, card.gnews, card.stories = list(items), list(gnews), []
    card.state = {"news": "done", "stories": "done"}
    bw.LAST_STORY_FAILURES[:] = [0, 0]
    card.show()
    card.show_tab()
    pump(app, 0.05)
    return card


def _rows(card):
    return [card.list.itemAt(i).widget() for i in range(card.list.count())]


def _click(app, row):  # noqa: F811
    QTest.mouseClick(row, Qt.LeftButton, Qt.NoModifier, QPoint(8, 8))
    pump(app, 0.1)


def test_a_google_news_story_opens_in_the_browser_with_one_click(app, monkeypatch, opened):  # noqa: F811
    it = bw.NewsItem("Why Hall still finds readers", G + "9", "The Guardian · via Google News", 0.0, "")
    card = _card(app, monkeypatch, gnews=[("The Secret Teachings", it)])
    card.story_b.click()
    pump(app, 0.05)
    row = _rows(card)[0]
    said = " ".join(x.text() for x in row.findChildren(QLabel))
    assert "opens in your browser" in said and said.count("Why Hall still finds readers") == 1
    monkeypatch.setattr(bw, "news_article", lambda *a: pytest.fail("Google's own page was read"))
    _click(app, row)
    assert opened == [G + "9"] and not card.findChildren(lw.ReadingView)


def test_a_page_without_text_goes_to_the_browser_by_itself(app, monkeypatch, opened):  # noqa: F811
    it = bw.NewsItem("A film about a poet", "https://example.org/film", "NPR", 0.0, "Watch it here.")
    card = _card(app, monkeypatch, items=[it])

    def none(*_a):
        raise article.ArticleError("No article text was found on this page (it may be a list of headlines).")
    monkeypatch.setattr(bw, "news_article", none)
    _click(app, _rows(card)[0])
    for _ in range(40):
        if opened:
            break
        pump(app, 0.05)
    pump(app, 0.1)
    assert opened == ["https://example.org/film"]
    assert not any(d.isVisible() for d in card.findChildren(lw.ReadingView))           # no empty window stays behind
    assert "opened in your browser" in card.status.text() and "headlines" not in card.status.text()
    assert "opens in your browser" in " ".join(x.text() for x in _rows(card)[0].findChildren(QLabel))
    _click(app, _rows(card)[0])
    assert len(opened) == 2 and not any(d.isVisible() for d in card.findChildren(lw.ReadingView))


def test_without_a_connection_the_article_comes_by_itself(app, monkeypatch, opened):  # noqa: F811
    monkeypatch.setattr(lw.ReadingView, "AGAIN_MS", 80)
    it = bw.NewsItem("A poet's letters", "https://example.org/letters", "The Guardian", 0.0, "Found in an attic.")
    card = _card(app, monkeypatch, items=[it])
    tries = []

    def page(url, settings=None, item=None, **_k):
        tries.append(url)
        if len(tries) < 3:
            raise OSError("getaddrinfo failed")
        words = " ".join(["The letters were found in an attic and are read again today."] * 20)
        return url, f"<html><head><title>A poet's letters</title></head><body><article><h1>A poet's letters</h1><p>{words}</p>" \
                    f"<p>{words}</p></article></body></html>", 200
    from udp import resolvers
    monkeypatch.setattr(resolvers, "fetch_page", page)
    _click(app, _rows(card)[0])
    dlg = card.findChildren(lw.ReadingView)[0]
    seen = set()
    for _ in range(100):
        seen.add(dlg.body.toPlainText())
        if "read again today" in dlg.body.toPlainText():
            break
        pump(app, 0.03)
    assert "read again today" in dlg.body.toPlainText() and len(tries) == 3 and not opened
    assert any("comes here by itself" in t for t in seen) and not any("getaddrinfo" in t or "try again" in t.lower() for t in seen)
    dlg.close()
