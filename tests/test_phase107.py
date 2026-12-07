"""Phase 107 – Library brain: catalogue names split and cleaned; one name per person (identical ones merged by
themselves, near ones offered); short PDFs and printed web pages kept off the shelf; Popular now from a wider pool,
a new mix every day, books you have left out; Behind your books kept a week, with Google News stories that name
both the title and the author."""
from __future__ import annotations

import time

import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)

CAT = ("Kishore Sahitya Samagra -- Bandyopadhyaya, Bibhutibhushan -- 2016 -- Parul Prakashani -- isbn13 "
       "9789386186584 -- 9be78e131c9723e70a7e35015e531e3e -- www.example.org.epub")


# ================================================================== names
@pytest.mark.parametrize("name, title, author", [
    (CAT, "Kishore Sahitya Samagra", "Bibhutibhushan Bandyopadhyaya"),
    ("The Secret Teachings of All Ages_ An Encyclopedic Outline -- Manly P_ Hall, Mario Lampić.pdf",
     "The Secret Teachings of All Ages: An Encyclopedic Outline", "Manly P. Hall"),
    ("Feluda Samagra Vol_ I & II (Bengali Edition) -- Satyajit Ray; Sandip Ray -- Jan 01, 2014 -- imusti; Ananda "
     "Publishers -- isbn13 9788177564808 -- cfea05c.pdf", "Feluda Samagra Vol. I & II", "Satyajit Ray"),
    ("SAMARESH BASU RACHANABALI (10) -- Samaresh Basu; Samaresh Basu -- 3rd, PS, 2014 -- Ananda Publishers -- "
     "isbn13 9788172157609 -- 578591b05dfa1e.pdf", "Samaresh Basu Rachanabali (10)", "Samaresh Basu"),
    ("Samaresh Basu Rachanabali Vol_ VII (Bengali Edition) -- Author Unknown -- None -- Ananda -- isbn13 "
     "9788177562767 -- 32d84858226f9c3fbfc1883eaea902b0.pdf", "Samaresh Basu Rachanabali Vol. VII", ""),
    ("Kaktarua -- Sayak Aman -- null, null, 2024 -- Patra Bharati -- 10c8101c921c801b.epub", "Kaktarua", "Sayak Aman"),
    ("Gitanjali by Rabindranath Tagore (z-lib.org).pdf", "Gitanjali", "Rabindranath Tagore"),
    ("the_book-of-wisdom [PDF].pdf", "The Book of Wisdom", ""),
])
def test_file_names_are_read_field_by_field(name, title, author):
    from udp.book_names import parse_file_name
    got = parse_file_name(name)
    assert (got["title"], got["author"]) == (title, author), got


def test_the_other_fields_of_a_catalogue_name():
    from udp.book_names import parse_file_name
    got = parse_file_name(CAT)
    assert got["year"] == "2016" and got["publisher"] == "Parul Prakashani" and got["isbn"] == "9789386186584"
    got = parse_file_name("Feluda Samagra Vol_ I (Bengali Edition) -- Satyajit Ray -- 2014 -- imusti; Ananda "
                          "Publishers -- abcdef0123456789.pdf")
    assert got["language"] == "Bengali" and got["publisher"] == "Ananda Publishers"


@pytest.mark.parametrize("raw, clean", [
    ("Basu, Samareśa, 1924-1988", "Samareśa Basu"), ("SAMARESH BASU", "Samaresh Basu"),
    ("Tagore, Rabindranath, 1861-1941.", "Rabindranath Tagore"), ("Author Unknown", ""), ("None", ""),
    ("Satyajit Ray; Sandip Ray", "Satyajit Ray"), ("Rabindranath Tagore", "Rabindranath Tagore"),
    ("রবীন্দ্রনাথ ঠাকুর", "রবীন্দ্রনাথ ঠাকুর"),
])
def test_authors_as_people_write_them(raw, clean):
    from udp.book_names import clean_author
    assert clean_author(raw) == clean


def test_one_person_two_spellings():
    from udp.book_names import author_key, best_spelling, near_authors, same_person
    assert author_key("Basu, Samareśa, 1924-1988") == author_key("Samaresa Basu") == "samaresa basu"
    assert same_person("Samareśa Basu", "Samaresh Basu") and same_person("Manly P. Hall", "Manly Hall")
    assert not same_person("Satyajit Ray", "Sandip Ray") and not same_person("R. Tagore", "Rabindranath Tagore")
    assert best_spelling(["SAMARESH BASU", "Samaresh Basu", "Basu, Samaresh"]) == "Samaresh Basu"
    pairs = near_authors(["Samareśa Basu", "Samaresh Basu", "Satyajit Ray"])
    assert pairs == [("Samaresh Basu", "Samareśa Basu")]
    from udp.book_names import pair_id
    assert near_authors(["Samareśa Basu", "Samaresh Basu"], {pair_id("Samaresh Basu", "Samareśa Basu")}) == []


# ================================================================== the Library
def _pdf(path, title="", author="", pages=25, web=False) -> str:
    import pymupdf
    d = pymupdf.open()
    for i in range(pages):
        p = d.new_page()
        p.insert_text((72, 100), f"Page {i + 1} of the text.")
        if web:
            p.insert_text((20, 20), "11/28/26, 9:15 AM", fontsize=8)
            p.insert_text((20, p.rect.height - 14), f"https://example.org/judgment  {i + 1}/{pages}", fontsize=8)
    meta = {"title": title, "author": author}
    if web:
        meta["creator"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36"
        meta["producer"] = "Skia/PDF m131"
    d.set_metadata(meta)
    d.save(str(path))
    return str(path)


def test_the_library_cleans_names_and_merges_one_person(tmp_path):
    from udp.library import Library
    lib = Library(tmp_path / "l.db")
    try:
        a = lib.add(_pdf(tmp_path / "x1.pdf", "SAMARESH BASU RACHANABALI (10)", "SAMARESH BASU"))
        assert a.title == "Samaresh Basu Rachanabali (10)" and a.author == "Samaresh Basu"
        b = lib.add(_pdf(tmp_path / "x2.pdf", "Samaresh Basu Rachanabali Vol. VII (Bengali Edition)",
                         "Basu, Samaresh, 1924-1988"))
        assert b.title == "Samaresh Basu Rachanabali Vol. VII" and b.language == "Bengali"
        assert b.author == "Samaresh Basu"                         # (the same key: one name by itself)
        c = lib.add(_pdf(tmp_path / (CAT[:-5] + ".pdf")))           # (a catalogue file name, no inner details)
        assert (c.title, c.author, c.year, c.publisher) == ("Kishore Sahitya Samagra", "Bibhutibhushan Bandyopadhyaya",
                                                            "2016", "Parul Prakashani")
        d = lib.add(_pdf(tmp_path / "x4.pdf", "Shahar Theke Dure", "Samareśa Basu"))
        assert d.author == "Samareśa Basu"                          # (near, not the same: only offered)
        assert lib.near_authors() == [("Samaresh Basu", "Samareśa Basu")]
        assert lib.merge_authors(["Samareśa Basu"], "Samaresh Basu") == 1
        assert {x.author for x in lib.all() if "Basu" in x.author} == {"Samaresh Basu"}
        assert lib.near_authors() == []
        e = lib.add(_pdf(tmp_path / "x5.pdf", "Samaresh Basu Rachanabali Vol. V (Bengali Edition)", "Author Unknown"))
        assert e.author == "Samaresh Basu"                         # (collected works carry the name)
        f = lib.add(_pdf(tmp_path / "x6.pdf", "Basu Family Letters", ""))
        assert f.author == ""                                        # (a surname alone is too little)
    finally:
        lib.close()


def test_older_books_are_cleaned_once(tmp_path):
    from udp.library import META_V, Library
    lib = Library(tmp_path / "l.db")
    try:
        b = lib.add(_pdf(tmp_path / "y.pdf", "Kishore Sahitya Samagra", "Bandyopadhyaya, Bibhutibhushan"))
        b.author, b.meta_v = "Bandyopadhyaya, Bibhutibhushan", META_V - 1             # (as Phase 106 left it)
        lib.update(b, touch=False)
        assert lib.backfill_meta() == 1
        assert lib.get(b.id).author == "Bibhutibhushan Bandyopadhyaya"
    finally:
        lib.close()


def test_the_side_list_offers_a_merge_and_remembers_two_people(qapp_85, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    from udp.gui.library_page import LibraryPage
    from udp.library import Library
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    s = config.Settings()
    s.display_name, s.name_asked = "Tanmoy", True
    s.library_popular = s.library_news = s.library_stories = s.library_details_online = False
    lib = Library(tmp_path / "l.db")
    lib.add(_pdf(tmp_path / "a.pdf", "One", "Samaresh Basu"))
    lib.add(_pdf(tmp_path / "b.pdf", "Two", "Samareśa Basu"))
    lib.add(_pdf(tmp_path / "c.pdf", "Three", "Manly P. Hall"))
    lib.add(_pdf(tmp_path / "d.pdf", "Four", "Manly Hall"))
    p = LibraryPage(s, lib)
    try:
        keys = [p.shelves.item(i).data(0x0100) for i in range(p.shelves.count())]
        offers = [k for k in keys if str(k or "").startswith("merge:")]
        assert sorted(offers) == ["merge:Manly Hall\nManly P. Hall", "merge:Samaresh Basu\nSamareśa Basu"]
        assert p.offer_merge("Samaresh Basu", "Samareśa Basu", answer="a") == "a"
        assert {b.author for b in lib.all()} >= {"Samaresh Basu"} and "Samareśa Basu" not in {b.author for b in lib.all()}
        assert p.offer_merge("Manly Hall", "Manly P. Hall", answer="no") == "no"
        keys = [p.shelves.item(i).data(0x0100) for i in range(p.shelves.count())]
        assert not [k for k in keys if str(k or "").startswith("merge:")] and s.library_not_same
    finally:
        p.close()
        lib.close()


# ================================================================== downloads kept off the shelf
def test_short_pdfs_and_printed_web_pages_stay_off_the_shelf(tmp_path):
    from udp.gui.main_window import book_like_pdf
    assert book_like_pdf(_pdf(tmp_path / "book.pdf", pages=25))
    assert not book_like_pdf(_pdf(tmp_path / "judgment.pdf", pages=17))
    assert not book_like_pdf(_pdf(tmp_path / "page.pdf", pages=30, web=True))
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4 broken")
    assert book_like_pdf(str(tmp_path / "broken.pdf"))                  # (can't tell: the Library decides)


def test_the_auto_add_follows_the_setting(tmp_path):
    from types import SimpleNamespace as NS

    from udp.gui.main_window import MainWindow
    added = []
    lib = NS(add=lambda p: added.append(p) or None)
    w = NS(s=NS(add_downloads_to_library=True, library_skip_small=True), library=lambda: lib, page_widgets={})
    short = _pdf(tmp_path / "s.pdf", pages=5)
    long_ = _pdf(tmp_path / "l.pdf", pages=40)
    MainWindow._auto_library(w, NS(path=short, category="Documents"))
    MainWindow._auto_library(w, NS(path=long_, category="Documents"))
    assert added == [long_]
    w.s.library_skip_small = False
    MainWindow._auto_library(w, NS(path=short, category="Documents"))
    assert added == [long_, short]


# ================================================================== Popular now
def _wb(key, title, author="A Writer", source="Trending on Open Library · today", **kw):
    from udp import book_world as bw
    return bw.WorldBook(key=key, title=title, authors=[author], source=source, **kw)


def test_popular_now_mixes_three_sources_and_leaves_out_your_books(monkeypatch):
    from udp import book_world as bw
    trend = [_wb(f"/works/OL{i}W", f"Trending {i}") for i in range(1, 31)] + [_wb("/works/OL99W", "Gitanjali",
                                                                                  "Rabindranath Tagore")]
    gut = [_wb(f"gutenberg:{i}", f"Classic {i}", source="Most downloaded on Project Gutenberg") for i in range(1, 21)]
    subj = [_wb(f"/works/OL{i}00W", f"Mystery {i}", source="Because you read detective") for i in range(1, 11)]
    subj.append(_wb("/works/OL77W", "Trending 3"))                       # (the same book twice: once)
    monkeypatch.setattr(bw, "trending", lambda period, s=None, limit=24, force=False: ([*trend], True))
    monkeypatch.setattr(bw, "gutenberg_popular", lambda s=None: gut)
    monkeypatch.setattr(bw, "subject_books", lambda x, s=None: subj)

    class Mine:
        subjects = ["Detective and mystery stories"]
        title, author = "Gitanjali", "Rabindranath Tagore"
    pool, fresh = bw.popular("daily", None, [Mine()])
    assert fresh and len(pool) == 30 + 1 + 20 + 10                      # (one "Trending 3")

    class Lib:
        def all(self):
            return [Mine()]
    first, seen = bw.batch(pool, [], Lib(), day="2026-11-28")
    assert len(first) == bw.BATCH and "Gitanjali" not in [b.title for b in first]
    kinds = [b.source.split(" · ")[0] for b in first[:3]]
    assert len(set(kinds)) == 3                                          # (the sources take turns)
    second, seen = bw.batch(pool, seen, Lib(), day="2026-11-28")
    assert not {b.key for b in first} & {b.key for b in second}          # Refresh: the next unseen books
    again, _ = bw.batch(pool, [], Lib(), day="2026-11-28")
    other_day, _ = bw.batch(pool, [], Lib(), day="2026-11-29")
    assert [b.key for b in again] == [b.key for b in first] and [b.key for b in other_day] != [b.key for b in first]
    third, seen = bw.batch(pool, seen, Lib(), day="2026-11-28")
    fourth, seen = bw.batch(pool, seen, Lib(), day="2026-11-28")        # (all seen: from the start again)
    assert fourth and len({b.key for b in first + second + third}) == len(first + second + third)


def test_gutenberg_books_come_with_everything():
    from udp import book_world as bw
    data = {"results": [{"id": 1342, "title": "Pride and Prejudice", "authors": [{"name": "Austen, Jane"}],
                         "subjects": ["England -- Fiction", "Love stories"], "languages": ["en"],
                         "download_count": 54321}, {"id": "x", "title": "bad"}]}
    books = bw.parse_gutendex(data)
    assert len(books) == 1
    b = books[0]
    assert b.gutenberg and b.authors == ["Jane Austen"] and b.url == "https://www.gutenberg.org/ebooks/1342"
    assert b.cover_url.endswith("/cache/epub/1342/pg1342.cover.medium.jpg") and b.access == "public"
    d = bw.details(b)                                                    # (no internet needed)
    assert d.downloads == 54321 and "Love stories" in d.subjects
    w = bw.WorldBook.from_dict(bw.asdict(b))                             # (kept on Want to read)
    assert w.gutenberg and w.url == b.url
    assert bw.subject_slug("Detective and mystery stories -- Fiction") == "detective_and_mystery_stories"
    assert bw.shelf_subjects([type("B", (), {"subjects": ["Accessible book", "Bengali fiction", "Bengali fiction"]})()]) \
        == ["bengali fiction"]


def test_the_popular_card_shows_batches(qapp_85, tmp_path, monkeypatch):  # noqa: F811
    from udp import book_world as bw
    from udp import config
    from udp.gui import library_world as lw
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    pool = [_wb(f"/works/OL{i}W", f"Book {i}") for i in range(1, 41)] + \
        [_wb(f"gutenberg:{i}", f"Classic {i}", source="Most downloaded on Project Gutenberg", access="public")
         for i in range(1, 11)]
    monkeypatch.setattr(bw, "popular", lambda period, s=None, books=(), force=False: (pool, True))
    monkeypatch.setattr(bw, "covers", lambda books, s=None, size="M": {})
    monkeypatch.setattr(lw, "run_in_thread", lambda fn, done, fail: done(fn()))
    s = config.Settings()
    card = lw.PopularCard(s)
    card.load()
    first = [b.key for b in card.books]
    assert len(first) == bw.BATCH and card.row.count() == bw.BATCH
    assert any(card.row.item(i).text().endswith("Gutenberg · Free to read") for i in range(card.row.count()))
    assert card.status.text() == "Trending on Open Library, Project Gutenberg – ↻ shows the next books."
    card.next_batch()
    assert not set(first) & {b.key for b in card.books} and len(s.library_popular_seen) == 2 * bw.BATCH


# ================================================================== Behind your books
def test_stories_are_kept_a_week():
    from udp import book_world as bw
    assert bw.STORY_AGE == 7 * 86400


RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Satyajit Ray's Feluda Samagra gets a new edition - The Telegraph</title>
<link>https://news.google.com/rss/articles/abc</link><pubDate>Fri, 27 Nov 2026 10:00:00 GMT</pubDate>
<description>A new edition of Feluda Samagra by Satyajit Ray</description></item>
<item><title>Feluda returns to the screen - Some Paper</title><link>https://news.google.com/rss/articles/def</link>
<pubDate>Thu, 26 Nov 2026 10:00:00 GMT</pubDate><description>The detective, again</description></item>
</channel></rss>""".encode()


def test_google_news_only_when_title_and_author_are_named(monkeypatch, tmp_path):
    from udp import book_world as bw
    from udp import finder_personal as fpers
    monkeypatch.delenv("UDP_NO_WEB_SEARCH", raising=False)
    monkeypatch.setattr(bw, "_dir", lambda: tmp_path)
    asked = []

    class Net:
        def get(self, url, params=None, limit=0):
            asked.append((url, params))
            return RSS

        def close(self):
            pass
    monkeypatch.setattr(bw, "_net", lambda s=None, contact=True: Net())

    class B:
        title, author = "Feluda Samagra Vol. I & II", "Satyajit Ray"
    got = fpers.book_news([B()])
    assert len(got) == 1 and got[0][0] == "Feluda Samagra Vol. I & II"
    item = got[0][1]
    assert item.title == "Satyajit Ray's Feluda Samagra gets a new edition" and item.source.startswith("The Telegraph")
    assert asked[0][1]["q"] == '"Feluda Samagra" "Satyajit Ray"'
    fpers.book_news([B()])
    assert len(asked) == 1                                                # (kept a day)

    class NoAuthor:
        title, author = "Gitanjali", ""
    assert fpers.book_news([NoAuthor()]) == []
    assert fpers.core_title("Gitanjali: Song Offerings") == "Gitanjali"
    assert fpers.core_title("Samaresh Basu Rachanabali Vol. VII") == "Samaresh Basu Rachanabali"
    assert fpers.core_title("Samaresh Basu Rachanabali (10)") == "Samaresh Basu Rachanabali"


def test_the_settings_have_the_new_choices(qapp_85):  # noqa: F811
    from udp import config
    from udp.gui.settings_dialog import SettingsDialog
    s = config.Settings()
    assert s.library_skip_small and s.library_google_news and s.library_not_same == []
    d = SettingsDialog(s)
    assert d.lib_small.isChecked() and d.lib_gnews.isChecked()
    d.lib_add.setChecked(False)
    assert not d.lib_small.isEnabled()
    d.reject()
