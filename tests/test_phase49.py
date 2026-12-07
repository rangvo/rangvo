"""Phase 49 – the owner's review of 2.12: a real page curl (dragged by hand or played, single and two pages, the
turn effect as its own choice), the complete book overview (subtitle, author photo and life, other books, genres,
series neighbours, words and reading time, both ISBNs, edition, rating, audience) and the small things in the owner's
screenshot (a copyright notice used as the description, "Unknown" author, a "--" file name, Behind your books).
Network answers are stand-ins shaped like Open Library's / Wikipedia's (checked live on 27 Oct 2026)."""
import json
import math
import time
import zipfile

import pymupdf
import pytest

from udp import book_meta as bm
from udp import book_world as bw
from udp.library import Library

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 3000


def make_pdf(path, title="", author="", pages=8, text=None):
    d = pymupdf.open()
    for i in range(pages):
        pg = d.new_page(width=420, height=640)
        body = text[i] if text and i < len(text) else f"Page {i + 1}. " + "Words of the book go on here. " * 40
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
        for prefix in sorted(FakeNet.routes, key=len, reverse=True):
            if url.startswith(prefix):
                answer = FakeNet.routes[prefix]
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


# ------------------------------------------------------------------ the curl's geometry
def test_the_held_point_lands_under_the_pointer():
    from PySide6.QtCore import QPointF
    from udp.gui.page_curl import constrain, geometry
    g, d = QPointF(600, 500), QPointF(380, 430)
    (ex, ey), a, r, dist = geometry(g, d, 400, 50)
    assert math.isclose(math.hypot(ex, ey), 1) and math.isclose(dist, math.hypot(220, 70))
    # in the frame, G is at x = 0 and lies on the flat back: projected to 2a + πR − 0 = −dist, i.e. exactly at D
    assert math.isclose(2 * a + math.pi * r, -dist)
    _e, _a, r_small, _d = geometry(g, QPointF(595, 500), 400, 50)
    assert math.isclose(r_small, 5 / math.pi)                  # a small pull makes a tight curl
    far = constrain(QPointF(-3000, 500), g, QPointF(200, 0), QPointF(200, 640))
    assert math.hypot(far.x() - 200, far.y() - 640) <= math.hypot(600 - 200, 500 - 640) + 1e-6   # no tearing


# ------------------------------------------------------------------ the curl in the reader
@pytest.fixture()
def reader(app, lib, tmp_path, settings):
    from udp.gui.library_page import ReaderView
    b = lib.add(make_pdf(tmp_path / "b.pdf", "A Book", pages=12))
    settings.reader_page_effect = "curl"
    r = ReaderView(lib, settings)
    r.resize(1300, 860)
    r.show()
    assert r.open_book(lib.get(b.id))
    app.processEvents()
    yield r
    r.close_book()


def test_single_page_curl_by_hand_and_falling_back(app, reader):
    from PySide6.QtCore import QPointF
    r = reader
    assert r.mode == "single" and r.page_effect() == "curl" and not r.booklike()
    before = r.grab().toImage()
    c = r.begin_curl(1)
    assert c.front == 0 and c.under == 1 and c.back is None and r.canvas.turning is c
    c.move_to(QPointF(c.g.x() - c.rect.width() * 0.55, c.g.y() - 40))
    after = r.grab().toImage()
    diff = sum(before.pixel(x, y) != after.pixel(x, y) for x in range(0, after.width(), 9)
               for y in range(0, after.height(), 9))
    assert diff > 300                                            # the paper really bends on screen
    r.release_curl(c, clicked=False, velocity=0.0)
    assert wait_for(lambda: r.canvas.turning is None, app) and r.page == 1
    c2 = r.begin_curl(1)
    c2.move_to(QPointF(c2.g.x() - 30, c2.g.y()))
    r.release_curl(c2, clicked=False, velocity=0.0)            # hardly pulled: it falls back
    assert wait_for(lambda: r.canvas.turning is None, app) and r.page == 1
    c3 = r.begin_curl(-1)                                       # back: the previous sheet, lying turned over
    assert c3.front == 0 and c3.under == 1 and c3.progress() == 1.0
    c3.move_to(QPointF(c3.d.x() + c3.rect.width() * 0.6, c3.d.y()))
    r.release_curl(c3, clicked=False, velocity=0.0)
    assert wait_for(lambda: r.canvas.turning is None, app) and r.page == 0


def test_dragging_with_the_mouse(app, reader):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    r = reader
    rect = r.canvas.slots[0][1]
    y = min(rect.bottom() - 20, r.area.viewport().height() - 30)
    start, end = QPointF(rect.right() - 10, y), QPointF(rect.left() + rect.width() * 0.2, y - 60)
    assert r.canvas._turn_zone(start) == 1
    r.canvas.event(QMouseEvent(QMouseEvent.MouseButtonPress, start, start, Qt.LeftButton, Qt.LeftButton,
                               Qt.NoModifier))
    for i in range(1, 9):
        p = QPointF(start.x() + (end.x() - start.x()) * i / 8, start.y() + (end.y() - start.y()) * i / 8)
        r.canvas.event(QMouseEvent(QMouseEvent.MouseMove, p, p, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    assert r.canvas.turning is not None and r.canvas.turning.progress() > 0.3
    r.canvas.event(QMouseEvent(QMouseEvent.MouseButtonRelease, end, end, Qt.LeftButton, Qt.NoButton,
                               Qt.NoModifier))
    assert wait_for(lambda: r.canvas.turning is None, app) and r.page == 1


def test_two_pages_open_like_a_book_and_turn(app, reader, settings):
    r = reader
    r.mode_box.setCurrentIndex(r.mode_box.findData("dual"))
    assert r.booklike() and r.fit == "page" and r.canvas.book_geo and settings.reader_mode == "dual"
    r.turn(1)                                                    # played by itself (key / button)
    c = r.canvas.turning
    assert c is not None and (c.front, c.back, c.under, c.left) == (0, 1, 2, None)
    r.canvas.repaint()
    assert wait_for(lambda: r.canvas.turning is None, app) and r.page == 1
    assert (r.canvas.book_geo["left"], r.canvas.book_geo["right"]) == (1, 2)
    r.turn(1)
    r.turn(1)                                                    # a second turn finishes the first at once
    assert wait_for(lambda: r.canvas.turning is None, app) and r.page == 5
    c = r.begin_curl(-1)
    assert (c.front, c.back, c.under, c.left) == (4, 5, 6, 3)    # back: the sheet 4|5 comes back over
    r.release_curl(c, clicked=True, velocity=0)
    from udp.gui.book_view import spread
    assert wait_for(lambda: r.canvas.turning is None, app) and spread(r.page, r.doc.page_count) == (3, 4)


def test_effect_is_its_own_choice(app, reader, settings):
    r = reader
    r.effect_box.setCurrentIndex(r.effect_box.findData("slide"))
    assert settings.reader_page_effect == "slide" and not r.booklike()
    r.turn(1)
    assert r.page == 1 and getattr(r.canvas.turning, "kind", "") == "slide"
    assert wait_for(lambda: r.canvas.turning is None, app)
    r.effect_box.setCurrentIndex(r.effect_box.findData("none"))
    r.turn(1)
    assert r.page == 2 and r.canvas.turning is None and settings.reader_page_turn is False
    r.mode_box.setCurrentIndex(r.mode_box.findData("dual"))
    assert not r.booklike() and r.canvas.book_geo is None      # two pages side by side, no curl


def test_old_book_mode_setting_becomes_two_pages_with_curl(app, lib, tmp_path, settings):
    from udp.gui.library_page import ReaderView
    settings.reader_mode, settings.reader_page_effect = "book", "curl"
    r = ReaderView(lib, settings)
    assert r.mode == "dual" and r.booklike() and r.fit == "page"


# ------------------------------------------------------------------ the complete overview
def test_lookup_brings_subtitle_isbns_rating_cover_edition(net, lib, tmp_path, settings):
    net.routes[f"{bw.OL}/search.json"] = lambda u, p: {"docs": [{
        "key": "/works/OL17930368W", "title": "Atomic Habits", "subtitle": "An Easy & Proven Way",
        "author_name": ["James Clear"], "author_key": ["OL7422948A"], "isbn": ["1847941834", "9781847941831"],
        "ratings_average": 3.968, "ratings_count": 1469, "cover_i": 12539702, "first_publish_year": 2016}]}
    net.routes[f"{bw.OL}/works/OL17930368W.json"] = {"description": "Tiny changes."}
    net.routes[f"{bw.OL}/works/OL17930368W/editions.json"] = {"entries": [{"edition_name": "1st edition"}]}
    b = lib.add(make_pdf(tmp_path / "a.pdf", "Atomic Habits", "James Clear"))
    bw.apply_details(lib, b, bw.lookup_book(b, settings))
    g = lib.get(b.id)
    assert (g.subtitle, g.isbn, g.isbn10, g.rating, g.rating_count, g.author_key, g.online_cover, g.edition) == (
        "An Easy & Proven Way", "9781847941831", "1847941834", 3.97, 1469, "OL7422948A", 12539702, "1st edition")


def test_author_photo_life_and_other_books(net, settings):
    net.routes[f"{bw.OL}/search/authors.json"] = {"docs": [
        {"key": "OL1A", "name": "James Clear", "work_count": 40}, {"key": "OL2A", "name": "James Cleary"}]}
    net.routes[f"{bw.OL}/authors/OL1A.json"] = {"name": "James Clear", "bio": {"type": "/type/text",
                                                "value": "James Clear writes about habits."},
                                                "birth_date": "22 January 1986", "photos": [-1, 14377396]}
    net.routes[f"{bw.COVERS}/a/id/14377396-M.jpg"] = JPEG
    net.routes[f"{bw.OL}/search.json"] = {"docs": [
        {"key": "/works/OL10W", "title": "Atomic Habits", "cover_i": 5, "first_publish_year": 2016},
        {"key": "/works/OL11W", "title": "ATOMIC HABITS"},                       # the same book again
        {"key": "/works/OL12W", "title": "The Habits Journal", "first_publish_year": 2020},
        {"key": "javascript:x", "title": "bad"}]}
    a = bw.author_info("James Clear", "", settings)
    assert a["key"] == "OL1A" and a["bio"] == "James Clear writes about habits." and a["born"] == "22 January 1986"
    assert a["photo"].endswith("ol14377396.jpg") and open(a["photo"], "rb").read() == JPEG
    assert [w["title"] for w in a["works"]] == ["Atomic Habits", "The Habits Journal"] and a["source"] == "openlibrary"
    # no Open Library record: Wikipedia's life story and picture
    net.routes[f"{bw.OL}/search/authors.json"] = {"docs": []}

    def wiki(url, params):
        if params.get("list") == "search":
            return {"query": {"search": [{"title": "Zinovia Dushkova"}]}}
        return {"query": {"pages": [{"title": "Zinovia Dushkova", "extract": "Zinovia Dushkova is a Russian writer "
                                     "and poet, known for books on ancient wisdom, translated into many languages.",
                                     "thumbnail": {"source": "https://upload.wikimedia.org/x/Dushkova.jpg"}}]}}
    net.routes[bw.WIKI_API] = wiki
    net.routes["https://upload.wikimedia.org/"] = JPEG
    z = bw.author_info("Zinovia Dushkova", "", settings)
    assert z["source"] == "wikipedia" and z["bio"].startswith("Zinovia Dushkova is") and z["photo"].endswith(".jpg")
    assert z["wiki_url"].endswith("Zinovia_Dushkova")
    assert bw.author_info("Administrator", "", settings) == {}                   # a computer account isn't searched


def test_words_reading_time_cover_and_pace(lib, tmp_path):
    p = make_pdf(tmp_path / "w.pdf", "W", pages=10)
    words = bm.count_words(p)
    assert 2000 <= words <= 4500
    assert bm.reading_time(72000, 300) == "about 5 h" and bm.reading_time(0, 20) == "about 30 min"
    ep = tmp_path / "c.epub"
    with zipfile.ZipFile(ep, "w") as z:
        z.writestr("c.opf", '<package><manifest><item id="c" href="c.jpg" properties="cover-image"/></manifest>'
                            '</package>')
    ep2 = tmp_path / "n.epub"
    with zipfile.ZipFile(ep2, "w") as z:
        z.writestr("c.opf", "<package><manifest/></package>")
    assert bm.has_cover(str(ep)) == 1 and bm.has_cover(str(ep2)) == 0 and bm.has_cover(p) == 1
    b = lib.add(p)
    assert b.words == words and b.own_cover == 1
    assert lib.pace() == 0.0
    lib.add_session(b, time.time() - 3600, 1800, 0, 30)                      # 30 pages in 30 minutes
    assert math.isclose(lib.pace(), 1.0)


def test_legal_notice_is_not_a_description_and_dash_names(tmp_path):
    notice = ("ANY REPRODUCTION, MARKETING, RE-SALE, AND CLAIMING “THE BOOK OF WISDOM” WITHOUT CONSENT WILL "
              "RESULT IN VIOLATING THE LEGAL PROTECTION RIGHT, WHICH CAN RESULT IN LEGAL ACTION TOWARDS THE INDIVIDUAL.")
    text = ["Cover", notice, "The first stanza tells of the Choice that every soul must make at the edge of the "
            "Spheres of Fire, and of those who were able to drop their burden into the life-giving Flame and walk on."]
    p = make_pdf(tmp_path / "x.pdf", pages=3, text=text)
    t = bm.opening_text(p)
    assert t.startswith("The first stanza") and "LEGAL" not in t
    assert bm.filename_title_author("Book of Wisdom Remastered -- Revival Of Wisdom.pdf") == (
        "Book of Wisdom Remastered", "Revival Of Wisdom")


def test_details_page_shows_the_whole_overview(app, lib, tmp_path, settings):
    from udp.gui.library_home import BookDetails
    settings.library_details_online = False
    one = lib.add(make_pdf(tmp_path / "1.pdf", "The Final Empire", "Brandon Sanderson"))
    two = lib.add(make_pdf(tmp_path / "2.pdf", "The Well of Ascension", "Brandon Sanderson"))
    for b, i in ((one, 1.0), (two, 2.0)):
        b.series, b.series_index = "Mistborn", i
        lib.update(b)
    b = lib.get(two.id)
    b.subtitle, b.isbn, b.isbn10, b.edition, b.maturity = "Mistborn Book Two", "9780765356130", "0765356139", \
        "Mass market", "General audience"
    b.rating, b.rating_count, b.subjects = 4.4, 120, ["Fantasy", "Magic", "Epic"]
    lib.update(b)
    photo = tmp_path / "p.jpg"
    from PySide6.QtGui import QColor, QImage
    img = QImage(60, 60, QImage.Format_RGB32)
    img.fill(QColor("tan"))
    img.save(str(photo))
    lib.set_author("Brandon Sanderson", {"name": "Brandon Sanderson", "bio": "An American author. " * 40,
                                         "born": "19 December 1975", "photo": str(photo), "checked": time.time(),
                                         "source": "openlibrary", "works": [
                                             {"key": "/works/OL1W", "title": "The Final Empire"},
                                             {"key": "/works/OL2W", "title": "Elantris", "year": 2005}]})
    d = BookDetails(lib, lambda _b: "")
    d.s = settings
    d.show()
    d.show_book(b.id)
    assert d.subtitle_l.text() == "Mistborn Book Two" and "4.40" in d.rating_l.text()
    assert "pages" in d.length_l.text() and "to read" in d.length_l.text()
    chips = [d.chips.itemAt(i).widget().text() for i in range(d.chips.count()) if d.chips.itemAt(i).widget()]
    assert chips == ["Fantasy", "Magic", "Epic"]
    facts = [d.facts.itemAt(i).widget().text() for i in range(d.facts.count())]
    for want in ("ISBN-13", "9780765356130", "ISBN-10", "0765356139", "Edition", "Mass market", "Audience", "Words"):
        assert want in facts, want
    assert "Before:" in d.series_box.text() and one.id in d.series_box.text()
    assert d.author_name.text() == "Brandon Sanderson" and d.author_life.text() == "Born 19 December 1975"
    assert "Read more" in d.author_bio.text()
    d._bio_link("more")
    assert "Show less" in d.author_bio.text()
    assert d.more_row.count() == 1 and d.more_row.item(0).text().startswith("Elantris")     # yours is left out
    seen = []
    d.open_world.connect(seen.append)
    d._more_clicked(d.more_row.item(0))
    assert seen and seen[0].key == "/works/OL2W"


def test_side_list_photos_and_author_not_known(app, lib, tmp_path, settings):
    from PySide6.QtCore import Qt

    from udp.gui.library_page import LibraryPage
    settings.library_popular = settings.library_news = settings.library_stories = False
    settings.library_details_online = False
    lib.add(make_pdf(tmp_path / "a.pdf", "A Book", "Brandon Sanderson"))
    lib.add(make_pdf(tmp_path / "n.pdf", "No Author Here"))
    photo = tmp_path / "p.jpg"
    from PySide6.QtGui import QColor, QImage
    img = QImage(40, 40, QImage.Format_RGB32)
    img.fill(QColor("tan"))
    img.save(str(photo))
    lib.set_author("Brandon Sanderson", {"photo": str(photo), "checked": time.time()})
    p = LibraryPage(settings, lib)
    labels = [p.shelves.item(i).text() for i in range(p.shelves.count())]
    i_auth = labels.index("Brandon Sanderson  (1)")
    sep = p.shelves.item(i_auth + 1).data(Qt.AccessibleDescriptionRole)     # (Phase 102: a thin line between)
    assert sep == "separator" and labels[i_auth + 2].startswith("Author not known")
    assert lib.author_photo("Brandon Sanderson") == str(photo)
    p.close()


def test_stories_say_when_wikipedia_cannot_be_reached(net, settings):
    class B:
        def __init__(self, t):
            self.title, self.author, self.id = t, "", t
    net.routes[bw.WIKI_API] = RuntimeError("can't connect")
    assert bw.stories([B("The Hobbit"), B("Dune Messiah")], settings) == []
    assert bw.LAST_STORY_FAILURES == [2, 2]


def test_resizing_or_closing_during_a_turn_is_safe(app, reader):
    from PySide6.QtCore import QPointF
    r = reader
    c = r.begin_curl(1)                                          # held by hand, then the window changes size
    c.move_to(QPointF(c.g.x() - 200, c.g.y()))
    r._relayout()
    assert r.canvas.turning is None and r.canvas._curl_drag is None and r.page == 0
    r.turn(1)                                                    # playing, then the window changes size: it lands
    assert r.canvas.turning is not None
    r._relayout()
    assert r.canvas.turning is None and wait_for(lambda: r.page == 1, app)
    r.begin_curl(1)
    r.close_book()                                               # closed mid-turn: painting doesn't fail
    r.canvas.repaint()
    assert r.canvas.turning is None


def test_a_drawing_error_never_takes_the_reader_down(app, reader, monkeypatch):
    from udp.gui import page_curl
    r = reader
    c = r.begin_curl(1)

    def boom(*a, **k):
        raise ValueError("bad page picture")
    monkeypatch.setattr(page_curl.Curl, "paint", boom)
    r.canvas.repaint()
    assert r.canvas.turning is None and c is not None


# ------------------------------------------------------------------ Phases 49b/49c: the owner's reviews of the curl
@pytest.fixture()
def blank_book(app, lib, tmp_path, settings):
    from udp.gui.library_page import ReaderView
    b = lib.add(make_pdf(tmp_path / "blank.pdf", "Blank", pages=12, text=[" "] * 12))
    settings.reader_page_effect, settings.reader_mode = "curl", "dual"
    r = ReaderView(lib, settings)
    r.resize(1300, 860)
    r.show()
    assert r.open_book(lib.get(b.id))
    r.go(3, force=True)
    app.processEvents()
    yield r
    r.close_book()


def _inside(pt, poly):
    from PySide6.QtGui import QPolygonF
    from PySide6.QtCore import Qt
    return QPolygonF(poly).containsPoint(pt, Qt.OddEvenFill)


def _spikes(img, curl):
    """One-pixel lines across the paper near the curl: a pixel brighter or darker than BOTH neighbours by a clear
    step (a seam, a doubled shade, a line drawn across the sheet) – a real edge is a step, never a spike."""
    from PySide6.QtCore import QPointF
    from udp.gui import page_curl
    e, a, r, _d = curl.geom()
    inv = page_curl.frame(curl.g, e).inverted()[0]
    found = 0
    for y in range(int(curl.rect.top() + 30), int(curl.rect.bottom() - 30), 9):
        for x in range(2, img.width() - 2):
            if abs(x - curl.spine) <= 1.5:              # the book's own spine line, where the sheet doesn't cover it
                continue
            if not (a - 30 <= inv.map(QPointF(x, y)).x() <= a + r - 3):
                continue
            v, lft, rgt = (img.pixelColor(x + k, y).lightness() for k in (0, -1, 1))
            if abs(2 * v - lft - rgt) > 7 and abs(v - lft) > 3 and abs(v - rgt) > 3 and (v - lft) * (v - rgt) > 0:
                found += 1
    return found


@pytest.mark.parametrize("mode", ["dual", "single"])
def test_no_lines_on_the_turning_sheet(app, lib, tmp_path, settings, mode):
    """Owner (1 Nov 2026): "while the page is turning over that page there will be no line". Blank pages, a turn
    held at many places: no one-pixel line anywhere across the paper around the bend (2.13.0 had stripes from its
    per-strip shades, 2.13.1 a light seam where the flat back met the curl and the spine line across the sheet)."""
    from PySide6.QtCore import QPointF
    from udp.gui.library_page import ReaderView
    b = lib.add(make_pdf(tmp_path / f"blank{mode}.pdf", "Blank", pages=12, text=[" "] * 12))
    settings.reader_page_effect, settings.reader_mode = "curl", mode
    settings.reader_paper = "white"     # (Phase 50: the other papers have a grain on purpose – specks, not lines)
    r = ReaderView(lib, settings)
    r.resize(1300, 820)
    r.show()
    assert r.open_book(lib.get(b.id))
    r.go(3, force=True)
    app.processEvents()
    total = 0
    for gy in (0.4, 0.6):
        for prog in (0.35, 0.5, 0.7):
            for rise in (0.0, 0.2):
                c = r.begin_curl(1, None)
                c = r.begin_curl(1, c.rect.top() + c.rect.height() * gy)
                c.move_to(QPointF(c.g.x() + (c.end.x() - c.g.x()) * prog, c.g.y() - c.rect.height() * rise))
                total += _spikes(r.canvas.grab().toImage(), c)
                r.canvas.turning = None
    r.close_book()
    assert total <= 6, total            # (a stray pixel where a curved edge crosses the page's own edge is fine)


def test_the_page_swings_from_the_spine(app, blank_book):
    """Owner: "the page was hinged at the original place … now it is getting slipped". Pulling up or down tilts the
    sheet freely (2.13.1's tilt limit flattened it into a sliding card); the paper never leaves the spine."""
    from PySide6.QtCore import QPointF
    r = blank_book
    c = r.begin_curl(1, r.canvas.book_geo["top"] + r.canvas.book_geo["ph"] * 0.8)
    want = QPointF(c.g.x() - c.rect.width() * 0.9, c.g.y() - c.rect.height() * 0.3)
    c.move_to(want)
    assert abs(c.d.x() - want.x()) < 0.5 and abs(c.d.y() - want.y()) < 0.5       # the paper follows the hand
    c.move_to(QPointF(c.g.x() - 5000, c.g.y()))                                  # pulled far beyond the book
    top, bottom = QPointF(c.spine, c.rect.top()), QPointF(c.spine, c.rect.bottom())
    for corner in (top, bottom):                                                 # it stays within the paper's reach
        reach = math.hypot(c.g.x() - corner.x(), c.g.y() - corner.y())
        assert math.hypot(c.d.x() - corner.x(), c.d.y() - corner.y()) <= reach + 0.5


def test_the_spine_curve_is_part_of_the_turning_page(app, blank_book):
    """The paper's curve into the spine is painted into the turning page's own picture, so it moves with the paper
    and is never drawn across it."""
    from udp.gui import book_view
    r = blank_book
    pm = r.canvas.pixmap(4, r.zoom)
    deco = book_view.decorated(pm, "left")
    img, src = deco.toImage(), pm.toImage()
    w = img.width()
    assert img.pixelColor(w - 2, img.height() // 2).lightness() < src.pixelColor(w - 2, img.height() // 2).lightness()
    assert abs(img.pixelColor(w // 3, img.height() // 2).lightness()
               - src.pixelColor(w // 3, img.height() // 2).lightness()) <= 6


def test_single_page_back_is_plain_paper(app, reader):
    from PySide6.QtCore import QPointF
    r = reader
    c = r.begin_curl(1)
    front = r.canvas.pixmap(c.front, r.zoom)
    back = c._paper_back(front, "#ffffff")
    assert not back.hasAlphaChannel() or back.toImage().pixelColor(5, 5).alpha() == 255   # opaque: strips can overlap
    assert c._paper_back(front, "#ffffff") is back                                       # made once per turn
    c.move_to(QPointF(c.g.x() - c.rect.width() * 0.8, c.g.y()))
    r.canvas.repaint()
    assert r.canvas.turning is c


def test_the_page_lands_exactly_on_its_place(app, blank_book):
    """Owner (1 Nov 2026, screenshots): near the end of a turn the page lay shifted / tilted, with a strip of the old
    page showing at the spine. The curl may never lift the bound edge, so as the page comes down it lands exactly
    on the opposite page – at every stage the sheet stays on the spine."""
    from PySide6.QtCore import QPointF
    r = blank_book
    geo = r.canvas.book_geo
    for gy, slant in ((0.6, 0.0), (0.8, 0.12), (0.3, -0.1)):
        c = r.begin_curl(1, geo["top"] + geo["ph"] * gy)
        for f in (0.5, 0.8, 0.9, 0.97, 1.0):
            c.move_to(QPointF(c.g.x() + (c.end.x() - c.g.x()) * f, c.g.y() - geo["ph"] * slant * (1 - f)))
            e, a, rad, dist = c.geom()
            for corner in c.anchors():                    # the bound edge is never lifted
                cx = (corner.x() - c.g.x()) * e[0] + (corner.y() - c.g.y()) * e[1]
                assert cx <= a + 1e-6, (gy, f)
        c.move_to(QPointF(c.end))                          # down in its place: exactly the left page, no curl left
        e, a, rad, dist = c.geom()
        assert rad < 1e-6
        box = c.back_outline().boundingRect()
        assert abs(box.left() - (geo["spine"] - c.rect.width())) < 1.0 and abs(box.right() - geo["spine"]) < 1.0
        assert abs(box.top() - c.rect.top()) < 1.0 and abs(box.bottom() - c.rect.bottom()) < 1.0
        r.canvas.turning = None
