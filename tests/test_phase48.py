"""Phase 48 – the owner's report on real books: titles that were really "Untitled (1080 × 1920 px) (21 × 29.7 cm)",
renamed files not followed, descriptions to come from the internet by themselves, an empty "Behind your books",
and a two-page view "with no soul" → the Book view with real page turns.

Network answers are stand-ins shaped exactly like the live services (Open Library search / work, Wikipedia, Google
Books' "quota 0" refusal – all seen live on 27 Oct 2026)."""
import json
import os
import time

import pymupdf
import pytest

from udp import book_meta as bm
from udp import book_world as bw
from udp.library import Library
from udp.reading_log import minutes_text

CANVA = "Untitled (1080 × 1920 px) (21 × 29.7 cm)"


def make_pdf(path, title="", author="", pages=6, text=None):
    d = pymupdf.open()
    for i in range(pages):
        pg = d.new_page(width=420, height=640)
        body = text[i] if text and i < len(text) else f"Page {i + 1}. " + "Words of the book go on here. " * 30
        pg.insert_textbox(pymupdf.Rect(40, 40, 380, 600), body, fontsize=10)
    d.set_metadata({"title": title, "author": author})
    d.save(str(path))
    return str(path)


class FakeNet:
    calls: list = []
    routes: dict = {}

    def __init__(self, *a, **k):
        pass

    def get(self, url, params=None, limit=0):
        FakeNet.calls.append((url, dict(params or {})))
        for prefix, answer in FakeNet.routes.items():
            if url.startswith(prefix):
                if callable(answer):
                    answer = answer(url, params or {})
                if isinstance(answer, Exception):
                    raise answer
                return answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        raise RuntimeError("answered 404")

    def close(self):
        pass


@pytest.fixture()
def net(monkeypatch, settings):
    FakeNet.calls, FakeNet.routes = [], {}
    monkeypatch.setattr(bw, "_net", lambda *a, **k: FakeNet())
    return FakeNet


@pytest.fixture()
def lib(tmp_path, settings):
    lb = Library(tmp_path / "lib.db")
    yield lb
    lb.close()


# ------------------------------------------------------------------ titles
def test_junk_titles_and_file_names():
    for t in (CANVA, "Untitled design", "Document1", "IMG_2041", "scan-003", "Artboard 1", "A4 - 1", "", "pdf",
              "Presentation1", "3f9a2c7e1b5d4f60a8e2c3b4d5e6f708"):
        assert bm.is_junk_title(t), t
    for t in ("The Book of Secret Wisdom", "Pride and Prejudice", "Physics", "গীতাঞ্জলি", "1984 (novel)"):
        assert not bm.is_junk_title(t), t
    assert bm.clean_meta_title("Microsoft Word - Thesis final.docx") == "Thesis final"
    assert bm.title_from_filename("the_book-of-wisdom (z-lib.org) (1).pdf") == "The Book of Wisdom"
    assert bm.title_from_filename("BOOK OF WISDOM REMASTERED.pdf") == "Book of Wisdom Remastered"
    assert bm.filename_title_author("The Book of Wisdom - John Smith.epub") == ("The Book of Wisdom", "John Smith")
    assert bm.filename_title_author("Atomic Habits - James Clear.epub")[1] == ""      # ambiguous: looked up later
    assert bm.filename_title_author("Linear Algebra - 2nd edition.pdf") == ("Linear Algebra – 2nd edition", "")
    assert bm.is_junk_author("Administrator") and not bm.is_junk_author("revival wisdom")


def test_canva_title_replaced_by_the_file_name(lib, tmp_path):
    b = lib.add(make_pdf(tmp_path / "Book of Wisdom Remastered.pdf", CANVA, "Administrator"))
    assert (b.title, b.title_from, b.author) == ("Book of Wisdom Remastered", "file", "")
    good = lib.add(make_pdf(tmp_path / "x.pdf", "The Book of Secret Wisdom", "Zinovia Dushkova"))
    assert (good.title, good.title_from) == ("The Book of Secret Wisdom", "meta")
    assert b.fp.startswith(str(os.path.getsize(b.path)) + ":")


def test_existing_books_fixed_once(lib, tmp_path):
    from udp.library import META_V
    p = make_pdf(tmp_path / "Secret Wisdom.pdf", CANVA)
    b = lib.add(p)
    b.title, b.title_from, b.meta_v, b.fp = CANVA, "", 1, ""            # as stored by Phase 46
    lib.update(b)
    p2 = make_pdf(tmp_path / "old_name_book.pdf", "")
    b2 = lib.add(p2)
    b2.title, b2.title_from, b2.meta_v = "old name book", "", 1          # Phase 46's file-name title
    lib.update(b2)
    assert lib.backfill_meta() == 2
    assert lib.get(b.id).title == "Secret Wisdom" and lib.get(b.id).meta_v == META_V and lib.get(b.id).fp
    assert lib.get(b2.id).title_from == "file"


def test_renamed_and_moved_files_are_followed(lib, tmp_path):
    p = make_pdf(tmp_path / "Draft Title.pdf", CANVA)
    b = lib.add(p)
    b.page, b.progress = 3, 50.0
    lib.update(b)
    new = tmp_path / "The Real Title.pdf"
    os.rename(p, new)
    dup = lib.add(str(new))                                   # the renamed file was added again by the user
    assert dup.id != b.id
    assert lib.relink_missing() == 1
    again = lib.get(b.id)
    assert again.path == str(new) and again.title == "The Real Title" and again.progress == 50.0
    assert lib.get(dup.id) is None                              # the duplicate went, the reading data stayed
    mine = lib.get(b.id)
    mine.title, mine.title_from = "My Own Name", "user"
    lib.update(mine)
    elsewhere = tmp_path / "moved"
    elsewhere.mkdir()
    os.rename(new, elsewhere / "Something Else.pdf")
    assert lib.relink_missing([str(elsewhere)]) == 1
    assert lib.get(b.id).title == "My Own Name"                 # your own title is never replaced


def test_opening_text_skips_cover_contents_and_copyright(tmp_path):
    pages = ["BOOK OF WISDOM", "Contents\n1. Fire ........ 3\n2. Light ........ 9",
             "Copyright © 2020. All rights reserved. ISBN 978-1-2345-6789-7",
             "In the beginning there was only the Flame, and those who watched it learned to speak in the language "
             "of light. This book records what they said, page by page, for the ones who come after.\n\n"
             "The first stanza tells of the Choice that every soul must make at the edge of the Spheres of Fire."]
    p = make_pdf(tmp_path / "w.pdf", pages=4, text=pages)
    t = bm.opening_text(p)
    assert t.startswith("In the beginning there was only the Flame") and "Copyright" not in t and "....." not in t


def test_minutes_text_short_looks():
    assert minutes_text(20) == "under a minute" and minutes_text(0) == "0 min" and minutes_text(90) == "2 min"


# ------------------------------------------------------------------ descriptions from the internet
WORK = {"description": "When the world's greatest library burns, one reader remembers every page.",
        "subjects": ["Fiction", "Libraries"]}


def ol_search(docs):
    return lambda url, params: {"numFound": len(docs), "docs": docs}


def test_lookup_fills_details_and_respects_yours(net, lib, tmp_path, settings):
    net.routes[f"{bw.OL}/search.json"] = ol_search([
        {"key": "/works/OL1W", "title": "The Last Library", "author_name": ["Somebody Else"]},
        {"key": "/works/OL2W", "title": "The Last Library", "author_name": ["Mira Hale"], "first_publish_year": 2019,
         "isbn": ["9780000000002"], "publisher": ["Harbour"], "subject": ["Fiction"], "language": ["eng"]}])
    net.routes[f"{bw.OL}/works/OL2W.json"] = WORK
    b = lib.add(make_pdf(tmp_path / "x.pdf", "The Last Library", "Mira Hale"))
    info = bw.lookup_book(b, settings)
    assert info["key"] == "/works/OL2W" and info["desc_source"] == "openlibrary"         # the right author
    assert net.calls[0][1]["title"] == "the last library" and net.calls[0][1]["author"] == "hale"
    assert bw.apply_details(lib, b, info)
    got = lib.get(b.id)
    assert got.description.startswith("When the world's greatest library") and got.desc_source == "openlibrary"
    assert (got.year, got.publisher, got.isbn, got.language, got.subjects) == (
        "2019", "Harbour", "9780000000002", "English", ["Fiction", "Libraries"])
    got.description, got.desc_source = "My own words.", "user"
    bw.apply_details(lib, got, dict(info, description="Something else"))
    assert lib.get(b.id).description == "My own words."


def test_wrong_author_is_never_matched(net, lib, tmp_path, settings):
    net.routes[f"{bw.OL}/search.json"] = ol_search([{"key": "/works/OL9W", "title": "Book of Wisdom",
                                                     "author_name": ["Another Writer"]}])
    b = lib.add(make_pdf(tmp_path / "x.pdf", "Book of Wisdom", "revival wisdom"))
    assert bw.lookup_book(b, settings) == {}


def test_title_and_author_from_a_file_name(net, lib, tmp_path, settings):
    def search(url, params):
        if "q" in params:
            return {"docs": [{"key": "/works/OL17930368W", "title": "Atomic Habits", "author_name": ["James Clear"]}]}
        return {"docs": []}
    net.routes[f"{bw.OL}/search.json"] = search
    net.routes[f"{bw.OL}/works/OL17930368W.json"] = {"description": "Tiny changes, remarkable results."}
    b = lib.add(make_pdf(tmp_path / "Atomic Habits - James Clear.pdf", CANVA))
    assert b.title == "Atomic Habits – James Clear" and b.title_from == "file"
    bw.apply_details(lib, b, bw.lookup_book(b, settings))
    got = lib.get(b.id)
    assert (got.title, got.author, got.title_from) == ("Atomic Habits", "James Clear", "online")
    assert got.description == "Tiny changes, remarkable results."


def test_fallbacks_wikipedia_google_and_the_books_own_pages(net, lib, tmp_path, settings, monkeypatch):
    net.routes[f"{bw.OL}/search.json"] = ol_search([{"key": "/works/OL5W", "title": "The Book of Secret Wisdom",
                                                     "author_name": ["Zinovia Dushkova"], "first_publish_year": 2015,
                                                     "publisher": ["Radiant Books"], "subject": ["Theosophy"]}])
    net.routes[f"{bw.OL}/works/OL5W.json"] = {"title": "The Book of Secret Wisdom", "subjects": ["Theosophy"]}

    def wiki(url, params):
        if params.get("list") == "search":
            return {"query": {"search": [{"title": "Zinovia Dushkova"}]}}
        return {"query": {"pages": [{"title": "Zinovia Dushkova", "extract": "Zinovia Dushkova is a Russian writer "
                                     "and poet, born in 1961, known for The Book of Secret Wisdom and other books."}]}}
    net.routes[bw.WIKI_API] = wiki
    net.routes[bw.GBOOKS] = RuntimeError("answered 429")                       # Google: "quota 0" without a key
    texts = ["Cover", "In the beginning there was only the Flame, and those who watched it learned to speak in the "
             "language of light, and they wrote down all that they saw for the ones who would come after them."]
    b = lib.add(make_pdf(tmp_path / "s.pdf", "The Book of Secret Wisdom", "Zinovia Dushkova", pages=2, text=texts))
    info = bw.lookup_book(b, settings)
    assert "description" not in info and info["publisher"] == "Radiant Books" and info["year"] == "2015"
    assert any(c[0] == bw.GBOOKS for c in net.calls)
    bw.apply_details(lib, b, info)
    got = lib.get(b.id)
    assert got.desc_source == "opening" and got.description.startswith("In the beginning there was only the Flame")
    assert got.publisher == "Radiant Books" and got.subjects == ["Theosophy"]
    n = sum(1 for c in net.calls if c[0] == bw.GBOOKS)
    bw.lookup_book(b, settings)
    assert sum(1 for c in net.calls if c[0] == bw.GBOOKS) == n                  # refused once: not asked for a day
    # with your own key Google Books is asked, and its description replaces the first pages
    settings.google_books_key = "KEY123"
    net.routes[bw.GBOOKS] = lambda url, params: {"items": [{"volumeInfo": {
        "title": "The Book of Secret Wisdom", "authors": ["Zinovia Dushkova"],
        "description": "<p>An ancient manuscript <b>revealed</b>.</p>", "publishedDate": "2015-06-01"}}]}
    info2 = bw.lookup_book(b, settings)
    assert info2["desc_source"] == "googlebooks" and info2["description"] == "An ancient manuscript revealed."
    assert next(c for c in reversed(net.calls) if c[0] == bw.GBOOKS)[1]["key"] == "KEY123"
    bw.apply_details(lib, lib.get(b.id), info2)
    assert lib.get(b.id).desc_source == "googlebooks"


def test_fill_details_switch_off_means_no_requests(net, lib, tmp_path, settings):
    b = lib.add(make_pdf(tmp_path / "s.pdf", "Some Book", "A Writer"))
    settings.library_details_online = False
    bw.fill_details(lib, settings, pause=0)
    assert net.calls == []
    got = lib.get(b.id)
    assert got.desc_source == "opening" and got.online_checked == 0               # (looked up once switched on)
    settings.library_details_online = True
    assert bw.needs_details(got)
    bw.fill_details(lib, settings, pause=0)
    assert net.calls and not bw.needs_details(lib.get(b.id))                     # asked; not again for 2 weeks


def test_behind_your_books_falls_back_to_the_author(net, settings):
    class B:
        def __init__(self, title, author, id_="b"):
            self.title, self.author, self.id = title, author, id_

    def wiki(url, params):
        if params.get("list") == "search":
            if "dushkova" in params["srsearch"].lower() and "wisdom" not in params["srsearch"].lower():
                return {"query": {"search": [{"title": "Zinovia Dushkova"}]}}
            return {"query": {"search": [{"title": "Wisdom literature"}]}}
        return {"query": {"pages": [{"title": "Zinovia Dushkova", "extract": "Zinovia Dushkova is a Russian writer and "
                                     "poet known for her books on ancient wisdom and the Himalayas, translated widely."}]}}
    net.routes[bw.WIKI_API] = wiki
    s = bw.story_for(B("The Book of Secret Wisdom", "Zinovia Dushkova"), settings)
    assert s.kind == "author" and s.wiki_title == "Zinovia Dushkova"
    assert bw.story_for(B(CANVA, "x"), settings) is None                           # a junk title isn't searched
    two = bw.stories([B("The Book of Secret Wisdom", "Zinovia Dushkova", "1"),
                      B("Parables of the Flame", "Zinovia Dushkova", "2")], settings)
    assert len(two) == 1                                                           # the author's article once


# ------------------------------------------------------------------ the Book view
def test_book_spreads_like_a_printed_book():
    from udp.gui.book_view import spread, turn_target
    assert spread(0, 10) == (None, 0) and spread(1, 10) == (1, 2) and spread(2, 10) == (1, 2)
    # (Phase 52: an odd last page gets an empty page beside it; one more turn closes the book at the back)
    assert spread(9, 10) == (9, "blank") and spread(8, 10) == (7, 8) and spread(10, 10) == ("back", None)
    assert turn_target(0, 10, 1) == 1 and turn_target(1, 10, 1) == 3 and turn_target(2, 10, -1) == 0
    assert turn_target(9, 10, 1) == 10 and turn_target(10, 10, 1) is None and turn_target(10, 10, -1) == 9
    assert turn_target(0, 10, -1) is None


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a, "Paper")
    yield a
    theme.apply(a, "Dark")


def wait_for(cond, app, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


# (Phase 48's 3-D flip test was replaced by the page-curl tests of tests/test_phase49.py)


def test_details_page_looks_up_by_itself(app, net, lib, tmp_path, settings):
    from udp.gui.library_home import BookDetails
    net.routes[f"{bw.OL}/search.json"] = ol_search([{"key": "/works/OL2W", "title": "The Last Library",
                                                     "author_name": ["Mira Hale"]}])
    net.routes[f"{bw.OL}/works/OL2W.json"] = WORK
    b = lib.add(make_pdf(tmp_path / "x.pdf", "The Last Library", "Mira Hale"))
    d = BookDetails(lib, lambda _b: "")
    d.s = settings
    d.show_book(b.id)
    assert wait_for(lambda: "Open Library" in d.src_l.text(), app)
    assert "greatest library" in d.desc.text()
