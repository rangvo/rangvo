"""Phase 46 – the Library's new home (offline half): book details read from real files, the reading history and real
reading time, "what to read next", the Paper skin, the home page, the details page and the reader's changes.
Real EPUB / FB2 / MOBI / CBZ / PDF files are built here and read back; the GUI is driven like a user would."""
import datetime as dt
import json
import random
import struct
import time
import zipfile

import pymupdf
import pytest

from udp import book_meta as bm
from udp.library import Library
from udp.reading_log import IDLE_S, MAX_GAP_S, ReadingClock, minutes_text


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


# ------------------------------------------------------------------ real book files
def make_epub(path, title="The Final Empire", author="Brandon Sanderson", series="Mistborn", idx="1",
              epub3=False, extra=""):
    if epub3:
        meta = (f'<meta property="belongs-to-collection" id="c1">{series}</meta>'
                f'<meta refines="#c1" property="group-position">{idx}</meta>') if series else ""
    else:
        meta = (f'<meta name="calibre:series" content="{series}"/><meta name="calibre:series_index" content="{idx}"/>'
                if series else "")
    opf = (f'<?xml version="1.0"?>{extra}<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">'
           f'<dc:title>{title}</dc:title><dc:creator>{author}</dc:creator><dc:language>en-GB</dc:language>'
           '<dc:description>&lt;p&gt;For a thousand years the ash fell &amp;amp; no flowers bloomed.&lt;/p&gt;'
           '&lt;script&gt;alert(1)&lt;/script&gt;&lt;p&gt;Second part.&lt;/p&gt;</dc:description>'
           '<dc:publisher>Tor</dc:publisher><dc:date>2006-07-17</dc:date>'
           '<dc:identifier opf:scheme="ISBN">978-0-7653-1178-8</dc:identifier><dc:subject>Fantasy</dc:subject>'
           f'{meta}</metadata><manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
           '</manifest><spine><itemref idref="c1"/></spine></package>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                                             '<rootfiles><rootfile full-path="OEBPS/c.opf"/></rootfiles></container>')
        z.writestr("OEBPS/c.opf", opf)
        z.writestr("OEBPS/c1.xhtml", f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>{title}</title>'
                                     f'</head><body><h1>One</h1><p>{"Words. " * 300}</p></body></html>')
    return str(path)


def make_pdf(path, title="A Short History of Light", author="Daniel Okafor", pages=12):
    d = pymupdf.open()
    for i in range(pages):
        d.new_page().insert_text((72, 72), f"{title} page {i + 1}")
    d.set_metadata({"title": title, "author": author, "keywords": "light; colour; painting",
                    "subject": "A study of light and colour across centuries of painting and pigment.",
                    "creationDate": "D:20190304"})
    d.save(str(path))
    return str(path)


def make_mobi(path):
    exth_recs = [(100, "Ursula K. Le Guin"), (101, "Parnassus"), (103, "<p>A wizard's <b>first</b> journey.</p>"),
                 (104, "978-0-553-38304-1"), (105, "Fantasy"), (106, "1968-01-01"), (503, "A Wizard of Earthsea"),
                 (524, "en")]
    body = b"".join(struct.pack(">II", t, 8 + len(v.encode())) + v.encode() for t, v in exth_recs)
    exth = b"EXTH" + struct.pack(">II", 12 + len(body), len(exth_recs)) + body
    mobi_len = 0xE8
    mobi = bytearray(b"MOBI" + struct.pack(">I", mobi_len) + b"\0" * (mobi_len - 8))
    struct.pack_into(">I", mobi, 0x80 - 16, 0x40)                   # EXTH flag (offset 0x80 in record 0)
    rec0 = b"\0" * 16 + bytes(mobi) + exth + b"\0" * 64
    header = bytearray(78 + 16 + 2)
    header[0:6] = b"wizard"
    header[60:68] = b"BOOKMOBI"
    struct.pack_into(">H", header, 76, 2)
    first = len(header)
    struct.pack_into(">I", header, 78, first)
    struct.pack_into(">I", header, 86, first + len(rec0))
    with open(path, "wb") as f:
        f.write(bytes(header) + rec0 + b"text" * 10)
    return str(path)


def test_epub_details_calibre_and_epub3(tmp_path):
    m = bm.extract(make_epub(tmp_path / "a.epub"))
    assert m["title"] == "The Final Empire" and m["author"] == "Brandon Sanderson"
    assert m["series"] == "Mistborn" and m["series_index"] == 1.0
    assert m["language"] == "English" and m["publisher"] == "Tor" and m["year"] == "2006"
    assert m["isbn"] == "9780765311788" and m["subjects"] == ["Fantasy"]
    assert m["description"].startswith("For a thousand years the ash fell & no flowers")
    assert "alert" not in m["description"] and "<" not in m["description"]      # scripts and tags dropped
    m3 = bm.extract(make_epub(tmp_path / "b.epub", series="Earthsea", idx="2", epub3=True))
    assert m3["series"] == "Earthsea" and m3["series_index"] == 2.0


def test_epub_entities_are_never_expanded(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    evil = f'<!DOCTYPE package [<!ENTITY x SYSTEM "file://{secret.as_posix()}">]>'
    p = make_epub(tmp_path / "evil.epub", title="&x;", extra=evil)
    m = bm.extract(p)
    assert "TOP-SECRET" not in json.dumps(m)


def test_fb2_mobi_cbz_pdf_details(tmp_path):
    fb2 = tmp_path / "b.fb2"
    fb2.write_text('<?xml version="1.0" encoding="utf-8"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
                   '<description><title-info><genre>sf_fantasy</genre><author><first-name>Sergei</first-name>'
                   '<last-name>Lukyanenko</last-name></author><book-title>Night Watch</book-title><annotation>'
                   '<p>The Others walk among us.</p></annotation><lang>ru</lang><sequence name="Watch" number="1"/>'
                   '</title-info><publish-info><publisher>AST</publisher><year>1998</year><isbn>5-237-01523-4</isbn>'
                   '</publish-info></description><body><p>Text</p></body></FictionBook>', encoding="utf-8")
    m = bm.extract(str(fb2))
    assert (m["title"], m["author"], m["series"], m["series_index"]) == ("Night Watch", "Sergei Lukyanenko", "Watch", 1.0)
    assert m["language"] == "Russian" and m["year"] == "1998" and m["isbn"] == "523701523" + "4"
    assert m["subjects"] == ["sf fantasy"] and "Others walk" in m["description"]
    mo = bm.extract(make_mobi(tmp_path / "w.mobi"))
    assert mo["title"] == "A Wizard of Earthsea" and mo["author"] == "Ursula K. Le Guin"
    assert mo["description"] == "A wizard's first journey." and mo["isbn"] == "9780553383041"
    assert mo["year"] == "1968" and mo["language"] == "English" and mo["publisher"] == "Parnassus"
    cbz = tmp_path / "c.cbz"
    with zipfile.ZipFile(cbz, "w") as z:
        z.writestr("ComicInfo.xml", "<ComicInfo><Title>Issue One</Title><Series>Saga</Series><Number>1</Number>"
                                    "<Summary>Two soldiers.</Summary><Writer>B. K. Vaughan</Writer><Year>2012</Year>"
                                    "<Genre>Space, Drama</Genre></ComicInfo>")
        z.writestr("001.jpg", b"x")
    c = bm.extract(str(cbz))
    assert (c["series"], c["series_index"], c["author"], c["subjects"]) == ("Saga", 1.0, "B. K. Vaughan",
                                                                           ["Space", "Drama"])
    pd = bm.extract(make_pdf(tmp_path / "l.pdf"))
    assert pd["year"] == "2019" and pd["subjects"] == ["light", "colour", "painting"]
    assert pd["description"].startswith("A study of light")


def test_damaged_files_give_no_details_and_never_raise(tmp_path):
    for name, data in (("x.epub", b"not a zip"), ("x.mobi", b"\0" * 50), ("x.fb2", b"<FictionBook"),
                       ("x.pdf", b"%PDF-broken"), ("x.cbz", b"PK\x03\x04junk")):
        p = tmp_path / name
        p.write_bytes(data)
        assert bm.extract(str(p)) == {}


def test_series_guessed_from_titles():
    assert bm.guess_series("The Way of Kings (The Stormlight Archive #1)") == ("The Stormlight Archive", 1.0)
    assert bm.guess_series("Harry Potter Book 2") == ("Harry Potter", 2.0)
    assert bm.guess_series("Physics for Everyone") == ("", 0.0)


# ------------------------------------------------------------------ library: details, history, suggestions
@pytest.fixture()
def lib(tmp_path):
    lb = Library(tmp_path / "lib.db")
    yield lb
    lb.close()


def test_add_fills_details_and_backfill_keeps_your_edits(lib, tmp_path):
    b = lib.add(make_epub(tmp_path / "a.epub"))
    from udp.library import META_V
    assert b.series == "Mistborn" and b.language == "English" and b.meta_v == META_V and b.description
    # a book from before Phase 46: no details yet, and a title the user changed
    old = lib.add(make_pdf(tmp_path / "l.pdf"))
    old.meta_v, old.description, old.year, old.title = 0, "", "", "My own title"
    lib.update(old)
    assert lib.backfill_meta() == 1
    again = lib.get(old.id)
    assert again.year == "2019" and again.description and again.title == "My own title"
    assert lib.backfill_meta() == 0


def test_reading_history_streak_and_days(lib, tmp_path):
    b = lib.add(make_pdf(tmp_path / "l.pdf"))
    today = dt.date.today()

    def at(days_back, hour=20):
        return time.mktime((today - dt.timedelta(days=days_back)).timetuple()) + hour * 3600
    for back in (1, 2, 3, 5):
        lib.add_session(b, at(back), 600, 3, 9)
    lib.add_session(b, at(4), 30, 1, 1)                    # 30 seconds: not a reading day
    assert lib.streak(today) == 3                          # today not read yet: yesterday's streak still counts
    lib.add_session(b, at(0, 1), 120, 9, 11)
    assert lib.streak(today) == 4
    by_day = lib.reading_by_day((today - dt.timedelta(days=6)).isoformat(), today.isoformat())
    assert by_day[today.isoformat()] == 120 and len(by_day) == 6
    detail = lib.day_detail((today - dt.timedelta(days=1)).isoformat())
    assert detail == [{"book_id": b.id, "title": b.title, "seconds": 600.0, "page_from": 3, "page_to": 9,
                       "exists": True}]
    assert lib.book_seconds(b.id) == 600 * 4 + 30 + 120
    lib.add_session(b, at(0), 0.4, 1, 1)                   # less than a second: ignored
    lib.remove(b.id)                                       # the history stays, with the book's title
    gone = lib.day_detail(today.isoformat())[0]
    assert gone["title"] == "A Short History of Light" and gone["exists"] is False


def test_suggestions_series_order_newest_short(lib, tmp_path):
    one = lib.add(make_epub(tmp_path / "1.epub", title="The Final Empire", idx="1"))
    two = lib.add(make_epub(tmp_path / "2.epub", title="The Well of Ascension", idx="2"))
    three = lib.add(make_epub(tmp_path / "3.epub", title="The Hero of Ages", idx="3"))
    short = lib.add(make_pdf(tmp_path / "s.pdf", title="Tiny Poems", pages=3))
    newest = lib.add(make_pdf(tmp_path / "n.pdf", title="Brand New", pages=200))
    for i, b in enumerate((one, two, three, short, newest)):
        b.added = 1000 + i
        b.pages = {short.id: 3, newest.id: 200}.get(b.id, 400)       # the novels are long
        lib.update(b)
    picks = lib.suggestions()
    titles = [b.title for _r, b in picks]
    assert three.title not in titles                       # never volume 3 before volume 2
    assert titles[0] == "Brand New" and "Tiny Poems" in titles
    one = lib.get(one.id)
    one.progress, one.finished, one.last_opened = 100, time.time(), time.time()
    lib.update(one)
    picks = lib.suggestions()
    assert picks[0][1].title == "The Well of Ascension" and picks[0][0].startswith("Next in Mistborn")
    assert len(picks) == 3 and len({b.id for _r, b in picks}) == 3
    s = lib.surprise(random.Random(1))
    assert s and s.id != three.id and not s.done
    assert lib.series() == [("Mistborn", 3)]
    assert [b.series_index for b in lib.query("series:Mistborn")] == [1.0, 2.0, 3.0]
    assert dict(lib.formats()) == {"EPUB": 3, "PDF": 2}


def test_current_book_and_finished_syncs(lib, tmp_path):
    a = lib.add(make_pdf(tmp_path / "a.pdf", title="A"))
    b = lib.add(make_pdf(tmp_path / "b.pdf", title="B"))
    a.last_opened, a.progress = time.time() - 100, 40
    b.last_opened, b.progress, b.finished = time.time(), 100, time.time()
    lib.update(a)
    lib.update(b)
    assert lib.current().id == a.id                        # a finished book isn't "continue reading"
    folder = tmp_path / "sync"
    lib.sync_folder(str(folder))
    data = json.loads((folder / "UniversalDownloaderPro-library.json").read_text())
    assert any(v.get("finished") for v in data["books"].values())


# ------------------------------------------------------------------ real reading time
def test_clock_counts_only_real_reading():
    c = ReadingClock(page=10, now=1000.0)
    for t in range(1005, 1065, 5):                          # one minute, window in front, turning pages
        c.poke(page=10 + (t - 1000) // 20, now=t - 1)
        c.tick(True, now=t)
    assert 55 <= c.seconds <= 60
    c.tick(False, now=1095)                                 # another window in front: nothing counts
    assert c.seconds <= 60
    s0 = c.seconds
    for t in range(1100, 1100 + int(IDLE_S) + 200, 5):      # in front but nobody touches it: stops after IDLE_S
        c.tick(True, now=t)
    assert c.seconds - s0 <= IDLE_S - 25 + MAX_GAP_S
    s1 = c.seconds
    c.poke(page=15, now=5000)
    c.tick(True, now=5600)                                  # PC slept 10 minutes: counts only MAX_GAP_S
    assert c.seconds - s1 <= MAX_GAP_S
    sess = c.flush(now=5600)
    assert sess.page_from == 10 and sess.page_to == 15 and sess.seconds == round(c.seconds or sess.seconds, 1)
    assert c.seconds == 0 and c.flush(now=5601) is None
    assert minutes_text(45 * 60) == "45 min" and minutes_text(75 * 60) == "1 h 15 min"


def test_clock_splits_at_midnight():
    late = time.mktime(dt.date(2026, 10, 26).timetuple()) + 24 * 3600 - 20      # 23:59:40
    c = ReadingClock(page=1, now=late)
    c.poke(page=1, now=late)
    c.tick(True, now=late + 10)
    done = c.tick(True, now=late + 25)                      # 00:00:05 the next day
    # 10 s up to the tick at 23:59:50 + 10 s more until midnight → yesterday; 5 s after midnight → today
    assert done and dt.date.fromtimestamp(done.start) == dt.date(2026, 10, 26) and done.seconds == 20
    assert c.seconds == 5 and dt.date.fromtimestamp(c.start) == dt.date(2026, 10, 27)


# ------------------------------------------------------------------ skin
def test_paper_skin_tokens_and_contrast(app):
    from udp.gui import theme

    def lum(h):
        c = [int(h.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    def ratio(a, b):
        la, lb = lum(a), lum(b)
        return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)
    theme.apply(app, "Paper")
    assert theme.NAV_BG == "#2c2f33" and "Georgia" in theme.TITLE_FONT
    for fg, bg in ((theme.TEXT, theme.BG), (theme.MUTED, theme.PANEL), ("#ffffff", theme.ACCENT),
                   (theme.NAV_TEXT, theme.NAV_BG), (theme.NAV_MUTED, theme.NAV_BG), (theme.SEL_TEXT, theme.SELECT)):
        assert ratio(fg, bg) >= 4.5, (fg, bg)
    theme.apply(app, "Dark")
    assert "Segoe" in theme.TITLE_FONT                                   # other skins keep their fonts
    assert ratio(theme.NAV_TEXT, theme.NAV_BG) >= 4.5                    # (Phase 88: Dark has its own side bar)
    theme.apply(app, "Paper")


# ------------------------------------------------------------------ the home page and the details page
@pytest.fixture()
def page(app, settings, tmp_path):
    from udp.gui.library_page import LibraryPage
    lb = Library(tmp_path / "plib.db")
    books = {}
    for i, (name, kw) in enumerate((("1.epub", dict(title="The Final Empire", idx="1")),
                                    ("2.epub", dict(title="The Well of Ascension", idx="2")),
                                    ("q.epub", dict(title="The Quiet Sea", author="Ivan Petrov", series="")))):
        b = lb.add(make_epub(tmp_path / name, **kw))
        b.added = 1000 + i
        lb.update(b)
        books[b.title] = b
    light = lb.add(make_pdf(tmp_path / "light.pdf", pages=30))
    light.page, light.progress, light.last_opened, light.pages = 14, 50.0, time.time(), 30
    lb.update(light)
    books[light.title] = light
    lb.add_session(light, time.time() - 60, 1500, 3, 14)
    settings.display_name, settings.name_asked, settings.reading_goal_min = "Tanmoy", True, 20
    settings.library_popular = settings.library_news = settings.library_stories = False   # offline (Phase 47)
    settings.library_details_online = False                                                # (and Phase 48)
    p = LibraryPage(settings, lb)
    p.resize(1400, 900)
    p.show()
    app.processEvents()
    yield p, lb, books
    p.reader.close_book()
    p.close()
    lb.close()


def test_home_shows_greeting_continue_shelf_and_calendar(app, page):
    p, lb, books = page
    h = p.home
    assert p.views.currentWidget() is h and p.shelf == "home"
    assert "Tanmoy" in h.hello.text() and not h.ask.isVisible()
    assert h.streak_big.text() == "1-day" and h.today_big.text() == "25 min"
    assert h.today_bar.isVisible() and h.today_bar.value() == 1000          # 25 of 20 minutes: goal reached
    assert h.cur_title.text() == "A Short History of Light" and h.cur_pct.text() == "50%"
    assert h.cur_pages.text() == "Page 15 of 30"
    opened = []
    h.open_book.connect(opened.append)
    h.resume_b.click()
    assert opened == [books["A Short History of Light"].id]
    labels = [h.row.item(i).text() for i in range(h.row.count())]
    assert any(t.startswith("Mistborn\n2 books") for t in labels)            # a series is one stack
    stack = next(h.row.item(i) for i in range(h.row.count()) if h.row.item(i).text().startswith("Mistborn"))
    h._row_clicked(stack)
    assert p.shelf == "series:Mistborn" and p.views.currentIndex() == 1 and p.grid.count() == 2
    assert p.grid.item(0).text().split("\n")[1].startswith("Book 1")
    assert "Today" in h.day_title.text() and "A Short History of Light" in h.day_list.text()
    assert "p. 4–15" in h.day_list.text()


def test_name_is_asked_once_and_saved(app, page, settings):
    from udp import config
    p, _lb, _b = page
    settings.display_name, settings.name_asked = "", False
    p.home.refresh()
    assert p.home.ask.isVisible() and "add your name" not in p.home.hello.text()
    p.home.name_edit.setText("   Tanmoy    Khatua  ")
    p.home._save_asked_name()
    assert settings.display_name == "Tanmoy Khatua" and settings.name_asked and not p.home.ask.isVisible()
    config.reset_cache()
    assert config.load().display_name == "Tanmoy Khatua"                    # kept in settings.json on this PC
    settings.display_name = ""
    p.home.refresh()
    assert "add your name" in p.home.hello.text() and not p.home.ask.isVisible()


def test_search_side_groups_and_details(app, page):
    p, lb, books = page
    p.search.setText("quiet")
    assert p.views.currentIndex() == 1 and p.grid.count() == 1
    p.search.clear()
    assert p.views.currentWidget() is p.home
    labels = [p.shelves.item(i).text() for i in range(p.shelves.count())]
    assert labels[:4] == ["Home", "All books", "Recently read", "Favourites"]
    assert any(t.startswith("AUTHORS") for t in labels) and "Mistborn  (2)" in labels and "EPUB  (3)" in labels
    head = next(p.shelves.item(i) for i in range(p.shelves.count()) if p.shelves.item(i).text().startswith("AUTHORS"))
    p.shelves.setCurrentItem(head)                                          # fold the authors away
    assert wait_for(lambda: "AUTHORS" in p.collapsed and not any(
        p.shelves.item(i).text().startswith("Ivan Petrov") for i in range(p.shelves.count())), app)
    assert p.shelf == "home"
    q = books["The Quiet Sea"]
    p.show_details(q.id)
    d = p.details
    assert p.stack.currentWidget() is d and d.title_l.text() == "The Quiet Sea"
    assert d.read_b.text().startswith("Start reading") and "Not started" in d.prog_text.text()
    facts = [d.facts.itemAt(i).widget().text() for i in range(d.facts.count())]
    assert "Language" in facts and "English" in facts and "Tor" in facts and "9780765311788" in facts
    d._fav()
    assert lb.get(q.id).favorite
    d.read_b.click()
    assert p.stack.currentWidget() is p.reader and p.reader.book.id == q.id
    p.reader.info_b.click()
    assert p.stack.currentWidget() is d
    d.back.emit()
    assert p.stack.currentWidget() is p.reader                              # back to where you came from


def test_reader_records_reading_time_and_finishing(app, page):
    p, lb, books = page
    light = books["A Short History of Light"]
    before = lb.book_seconds(light.id)
    p.open_book(light.id)
    r = p.reader
    assert r.clock and r.tick_timer.isActive() and "A Short History of Light" in r.title.text()
    assert r.book_bar.value() == 500
    r.clock.seconds = 95                                                    # as if read for 95 s
    r.go(29)                                                                # to the last page
    r._store_position()
    assert lb.get(light.id).finished > 0
    r._back()
    assert lb.book_seconds(light.id) == pytest.approx(before + 95, abs=1)
    detail = lb.day_detail(dt.date.today().isoformat())
    assert any(x["page_to"] == 29 for x in detail)
    assert p.home.cur_title.text() != "A Short History of Light"             # finished: no longer "continue"


def test_start_reading_picker_and_timed_session(app, page, monkeypatch):
    from udp.gui.library_home import StartPicker
    p, lb, books = page
    dlg = StartPicker(lb, p.s, p._cover_file, p)
    assert dlg.timed.isVisibleTo(dlg) and "20-minute" in dlg.timed.text()
    names = [b.title for _r, b in lb.suggestions()]
    assert "The Well of Ascension" not in names                              # book 2 before book 1 is finished
    dlg.timed.setChecked(True)
    dlg._choose(books["The Quiet Sea"].id)
    assert dlg.chosen == books["The Quiet Sea"].id and dlg.minutes == 20
    p.start_session(dlg.chosen, dlg.minutes)
    r = p.reader
    assert r.timer_goal_s == 1200 and "20:00 left" in r.timer_l.text()
    before = r.clock.seconds
    r.clock.poke(0)
    monkeypatch.setattr(r, "_active", lambda: True)
    r.clock.last_tick -= 5
    r._tick()
    assert r.clock.seconds > before and "19:5" in r.timer_l.text()
    r.timer_done_s = 1200
    r._show_timer()
    assert "20 minutes read" in r.timer_l.text()
    r._back()
    assert not r.timer_l.isVisibleTo(r)


def test_settings_name_and_goal(app, settings):
    from udp.gui.settings_dialog import SettingsDialog
    dlg = SettingsDialog(settings)
    dlg.your_name.setText("  Rina   Das ")
    dlg.goal.setValue(25)
    dlg._save()
    assert dlg.s.display_name == "Rina Das" and dlg.s.name_asked and dlg.s.reading_goal_min == 25
    from udp.gui import theme
    assert dlg.skin.findData("Paper") >= 0 and "Paper" in theme.SKINS
