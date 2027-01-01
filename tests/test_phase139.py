"""Phase 139 – what a second look at the running app found (26 Dec 2026): Downloads couldn't be sorted and had the
newest at the bottom, the Link Grabber ticked a page's menu links as "galleries", Find Files showed what can't be
downloaded first, missing books were only red, the Player's last tabs were cut off."""
from __future__ import annotations

import os
import time

import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)
from .test_phase99 import win  # noqa: F401  (the main window)


def _wait(qapp, ok, s=3.0):
    end = time.time() + s
    while time.time() < end and not ok():
        qapp.processEvents()
        time.sleep(0.005)
    return ok()


@pytest.fixture()
def dl(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    """The Downloads page with four finished files, one a day; the names are in another order."""
    from udp import config
    from udp.db import Database
    from udp.gui import downloads_view as dv
    from udp.manager import DownloadManager
    from udp.models import DownloadItem
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    dv._EXISTS.clear()
    m = DownloadManager(settings, Database(tmp_path / "d.db"))
    day = 86400
    for n, (name, size) in enumerate((("beta.mp4", 300), ("delta.mp4", 100), ("alpha.mp4", 400), ("gamma.mp4", 200))):
        (tmp_path / name).write_bytes(b"x" * size)
        it = DownloadItem(url=f"http://x/{name}", filename=name, save_dir=str(tmp_path), status="completed", size=size,
                          downloaded=size, category="Video")
        it.created_at, it.position = 1_700_000_000 + n * day, n + 1
        m.items[it.id] = it
    v = dv.DownloadsView(m)
    v.resize(1300, 600)
    v.show()
    qapp_85.processEvents()
    yield v
    v.close()
    m.shutdown()


def _names(v):
    return [v.model.data(v.model.index(r, 0)) for r in range(v.model.rowCount())]


def _head(qapp, v, col):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    h = v.table.horizontalHeader()
    x = h.sectionViewportPosition(col) + h.sectionSize(col) // 2
    QTest.mouseClick(h.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(x, h.height() // 2))
    qapp.processEvents()


# ------------------------------------------------------------------ 1. Downloads
def test_the_newest_download_is_on_top(dl):
    assert _names(dl) == ["gamma.mp4", "alpha.mp4", "delta.mp4", "beta.mp4"]


def test_a_click_on_a_heading_sorts_and_a_second_one_turns_it_round(qapp_85, dl):  # noqa: F811
    from PySide6.QtCore import Qt
    from udp.gui.downloads_view import C_NAME, C_SIZE
    _head(qapp_85, dl, C_NAME)
    assert _names(dl) == ["alpha.mp4", "beta.mp4", "delta.mp4", "gamma.mp4"]
    h = dl.table.horizontalHeader()
    assert h.isSortIndicatorShown() and h.sortIndicatorSection() == C_NAME and h.sortIndicatorOrder() == Qt.AscendingOrder
    _head(qapp_85, dl, C_NAME)
    assert _names(dl) == ["gamma.mp4", "delta.mp4", "beta.mp4", "alpha.mp4"]
    _head(qapp_85, dl, C_SIZE)                                       # (sizes and dates: the largest / newest first)
    assert _names(dl) == ["alpha.mp4", "beta.mp4", "gamma.mp4", "delta.mp4"]
    assert dl.m.settings.downloads_sort == [C_SIZE, True]             # remembered


def test_the_selection_stays_on_its_file_when_the_order_changes(qapp_85, dl):  # noqa: F811
    from udp.gui.downloads_view import C_NAME
    dl.table.selectRow(0)
    was = dl.selected()[0].filename
    _head(qapp_85, dl, C_NAME)
    assert [i.filename for i in dl.selected()] == [was]


def test_waiting_downloads_are_in_the_order_they_will_run(dl):
    for it in dl.m.items.values():
        it.status = "queued"
    dl._set_status("queued")
    assert _names(dl) == ["beta.mp4", "delta.mp4", "alpha.mp4", "gamma.mp4"]


def test_finished_lists_have_no_empty_columns(qapp_85, dl):  # noqa: F811
    from udp.gui.downloads_view import C_ETA, C_NAME, C_PROG, C_SPEED
    t = dl.table
    assert all(t.isColumnHidden(c) for c in (C_PROG, C_SPEED, C_ETA))
    wide = t.columnWidth(C_NAME)
    it = next(iter(dl.m.items.values()))
    it.status, it.downloaded = "downloading", 10
    dl.tick()
    # (Phase 142, the owner's yes of 27 Dec 2026: speed and time left stand under the status, never in columns of their own)
    assert not t.isColumnHidden(C_PROG) and t.columnWidth(C_NAME) < wide
    assert t.isColumnHidden(C_SPEED) and t.isColumnHidden(C_ETA)
    it.status = "failed"
    dl.tick()
    assert not t.isColumnHidden(C_PROG) and t.isColumnHidden(C_SPEED) and t.isColumnHidden(C_ETA)


def test_a_finished_bar_is_a_thin_line_without_a_number(qapp_85, dl):  # noqa: F811
    from .test_phase99 import _bar_pixel
    it = next(iter(dl.m.items.values()))
    _d, _o, _c, img = _bar_pixel(qapp_85, it)
    # (Phase 142: the green is a step darker – what makes it green is asked, not how bright it is)
    green = [y for y in range(30) if img.pixelColor(20, y).green() > img.pixelColor(20, y).red() + 40]
    assert 2 <= len(green) <= 6
    assert len({img.pixel(x, 15) for x in range(20, 120)}) <= 2          # (no "100.0%" written over it)


def test_the_list_shows_names_without_the_counts_of_the_site(qapp_85, dl):  # noqa: F811
    it = next(i for i in dl.m.items.values() if i.filename == "beta.mp4")
    it.filename = "36K views · 12K reactions ｜ Wait for end ｜ Dustu Doli.mp4"
    dl.rebuild()
    shown = _names(dl)[-1]
    assert shown == "Wait for end.mp4"
    from PySide6.QtCore import Qt
    assert "36K views" in dl.model.data(dl.model.index(3, 0), Qt.ToolTipRole)      # (the file's real name: on hover)
    assert it.filename.startswith("36K views")                                        # the file isn't touched


def test_an_empty_list_says_why(qapp_85, dl):  # noqa: F811
    assert dl.empty_text() == ""
    dl._set_status("failed")
    qapp_85.processEvents()
    assert dl.empty_l.isVisible() and "Nothing has failed" in dl.empty_l.text()
    dl._set_status("all")
    dl.search.setText("zzz")
    qapp_85.processEvents()
    assert dl.empty_l.isVisible() and "zzz" in dl.empty_l.text()
    dl.search.clear()
    qapp_85.processEvents()
    assert not dl.empty_l.isVisible()
    dl.m.items.clear()
    dl.rebuild()
    qapp_85.processEvents()
    # (Phase 141: one line and one button – the key stands in the button's tooltip)
    assert "No downloads yet" in dl.empty_l.text() and "Ctrl+N" in dl.empty_note.button.toolTip()


def _menu(dl, monkeypatch):
    from udp.gui import downloads_view as dv
    got = {}

    class M(dv.QMenu):
        def exec(self, *_a):
            got.update({a.text(): a for a in self.actions() if a.text()})
            got["_keep"] = self
    monkeypatch.setattr(dv, "QMenu", M)
    dl._context_menu(dl.table.viewport().rect().center())
    return got


def test_the_right_click_menu_offers_only_what_can_work(qapp_85, dl, monkeypatch):  # noqa: F811
    dl.table.selectRow(0)
    acts = _menu(dl, monkeypatch)
    assert not acts["Start / Resume"].isEnabled() and not acts["Pause"].isEnabled()      # (it is finished)
    assert not acts["Move up"].isEnabled() and not acts["Move down"].isEnabled()
    assert acts["Rename…"].isEnabled() and acts["Re-download"].isEnabled()
    dl.selected()[0].status = "downloading"
    acts = _menu(dl, monkeypatch)
    assert acts["Pause"].isEnabled() and not acts["Rename…"].isEnabled()


def test_rename_changes_the_file_and_every_row_of_it(qapp_85, dl, tmp_path, monkeypatch):  # noqa: F811
    from udp.models import DownloadItem
    it = next(i for i in dl.m.items.values() if i.filename == "beta.mp4")
    twin = DownloadItem(url="http://y/beta.mp4", filename="beta.mp4", save_dir=str(tmp_path), status="completed")
    dl.m.items[twin.id] = twin
    told = []
    dl.renamed.connect(lambda a, b: told.append((os.path.basename(a), os.path.basename(b))))
    assert dl.rename(it, "শুভ রাত্রি: 1") == ""
    assert it.filename == twin.filename == "শুভ রাত্রি_ 1.mp4"
    assert (tmp_path / it.filename).read_bytes() == b"x" * 300 and not (tmp_path / "beta.mp4").exists()
    assert told == [("beta.mp4", it.filename)]
    assert "already" in dl.rename(it, "alpha")                            # never over another file
    assert (tmp_path / "alpha.mp4").stat().st_size == 400
    assert dl.rename(it, "   ") != "" and dl.rename(it, it.filename) == ""


def test_a_renamed_book_stays_on_the_shelf(qapp_85, win, tmp_path):  # noqa: F811
    p = tmp_path / "old.txt"
    p.write_text("words", encoding="utf-8")
    lib = win.library()
    b = lib.add(str(p))
    new = tmp_path / "new.txt"
    p.rename(new)
    win.downloads.renamed.emit(str(p), str(new))
    assert lib.get(b.id).path == str(new)


# ------------------------------------------------------------------ 2. the Link Grabber
WIKI = "https://commons.wikimedia.org/wiki/"


@pytest.fixture()
def galleries(monkeypatch):
    """As gallery-dl sees it: every page of the wiki is a "gallery"."""
    from udp import grabber
    monkeypatch.setattr(grabber, "is_gallery_url", lambda u: "commons.wikimedia.org/w" in u or "imgur.com/a/" in u)


def test_a_wikis_menu_links_are_not_downloads(galleries):
    from udp.grabber import links_from_list
    page = WIKI + "Category:Featured_pictures_of_birds"
    got = links_from_list([WIKI + x for x in ("Main_Page", "Special:RecentChanges", "Commons:Welcome", "Help:Contents",
                                              "Category_talk:Birds", "File:Kingfisher_(2019).jpg", "Category:Owls")]
                          + ["https://commons.wikimedia.org/w/index.php?title=X&action=edit"], page)
    assert [g.url for g in got] == [page, WIKI + "File:Kingfisher_(2019).jpg", WIKI + "Category:Owls"]
    assert [g.checked for g in got] == [True, False, False]                # the page itself; the rest is your choice
    assert got[0].name == "All pictures on this page"
    assert got[1].name == "Kingfisher (2019).jpg" and got[2].name == "Owls"


def test_an_album_linked_from_another_site_is_still_ticked(galleries):
    from udp.grabber import links_from_html
    got = links_from_html('<a href="https://imgur.com/a/abc">Our trip</a>', "https://blog.example/post")
    assert [(g.name, g.checked) for g in got] == [("Our trip", True)]


def test_a_refused_page_is_asked_again_under_rangvos_own_name(monkeypatch, settings):
    """Some sites (Wikipedia's) refuse programs that call themselves a browser, and welcome ones that say who they are."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from udp.grabber import grab_page
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            ua = self.headers.get("User-Agent", "")
            seen.append(ua)
            ok = ua.startswith("Rangvo/")
            body = b'<a href="/f.pdf">Report</a>' if ok else b"no"
            self.send_response(200 if ok else 403)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        got = grab_page(f"http://127.0.0.1:{srv.server_port}/", settings)
    finally:
        srv.shutdown()
    assert [g.name for g in got if g.kind == "http"] == ["f.pdf"]
    assert len(seen) == 2 and "Mozilla" in seen[0] and "github.com/rangvo" in seen[1]


class _Link:
    def __init__(self, links=("https://site.example/report.pdf",)):
        self.asked, self.links = [], links

    def browsers(self):
        return ["Edge"]

    def read_page(self, url):
        self.asked.append(url)
        return {"links": list(self.links), "url": url, "title": "", "cookies": ""} if self.links is not None else None


def _refuse(monkeypatch, kind="refused"):
    from udp import grabber
    from udp.gui import grabber_tab as gt

    def no(*_a, **_k):
        e = grabber.GrabError("site.example refused the request (HTTP 403). yt-dlp could not read it either: …")
        e.kind = kind
        raise e
    monkeypatch.setattr(gt, "grab_page", no)
    said = []
    monkeypatch.setattr(gt.QMessageBox, "exec", lambda self: said.append(self.text()) or 0)
    monkeypatch.setattr(gt.QMessageBox, "warning", lambda *a, **k: said.append(a[2]))
    return said


def test_a_refused_page_is_read_through_the_browser_by_itself(qapp_85, win, monkeypatch):  # noqa: F811
    said = _refuse(monkeypatch)
    g = win.grabber
    g.browser_link = _Link()
    g.set_input("https://site.example/page", auto=True)
    assert _wait(qapp_85, lambda: g.links)
    assert g.browser_link.asked == ["https://site.example/page"] and not said
    assert g.links[0].name == "report.pdf" and "Edge" in g.status.text()


def test_without_a_browser_the_message_is_short_and_plain(qapp_85, win, monkeypatch):  # noqa: F811
    said = _refuse(monkeypatch)
    g = win.grabber
    g.browser_link = None
    g.set_input("https://site.example/page", auto=True)
    assert _wait(qapp_85, lambda: said)
    assert "HTTP" not in said[0] and "yt-dlp" not in said[0] and "site.example" in said[0] and len(said[0]) < 260
    assert "HTTP 403" in g.status.toolTip()                                 # (the technical words: on hover)


def test_a_person_check_is_never_sent_to_the_browser_by_itself(qapp_85, win, monkeypatch):  # noqa: F811
    said = _refuse(monkeypatch, kind="")
    g = win.grabber
    g.browser_link = _Link()
    g.set_input("https://site.example/page", auto=True)
    assert _wait(qapp_85, lambda: said)
    assert g.browser_link.asked == []


def test_the_download_buttons_rest_while_nothing_is_ticked(qapp_85, win):  # noqa: F811
    from udp.gui import ready
    from udp.grabber import links_from_text
    w = win
    w.show_page("grabber")
    g = w.grabber
    ready.refresh()
    assert ready.waiting(g.now) and ready.waiting(g.later)
    g.add_links(links_from_text("https://site.example/a.pdf"))
    qapp_85.processEvents()
    ready.refresh()
    assert not ready.waiting(g.now) and not ready.waiting(g.later)
    g._check_all(False)
    ready.refresh()
    assert ready.waiting(g.now)


# ------------------------------------------------------------------ 3. Find Files
def test_what_cannot_be_downloaded_sinks_to_the_bottom(qapp_85, win):  # noqa: F811
    from udp import finder as fd
    w = win
    w.show_page("search")
    p = w.page_widgets["search"]
    p.s.finder_check_visible = False
    files = [fd.Found(title=f"Solar {n}", url=f"https://h{n}.example/{n}.pdf", name=f"{n}.pdf", ext=".pdf", source="X", match=0.9,
                      cover=1.0) for n in range(5)]
    for n in (0, 1, 3):
        p._peeked[files[n].url] = ("unreachable", "403", None, {})
    p.res = fd.SearchResult(files=files)
    p._fill()
    want = ["Solar 2", "Solar 4", "Solar 0", "Solar 1", "Solar 3"]
    assert [f.title for f in p.files] == want and p.table.item(0, 1).text() == "Solar 2"
    # one more turns out bad after the list is complete: it sinks too – but not once you work in the list
    p._peeked[files[2].url] = ("unreachable", "403", None, {})
    p._peeked_one(files[2].url)
    p._sink()
    assert [f.title for f in p.files][0] == "Solar 4"
    p._touched = True
    p._peeked[files[4].url] = ("unreachable", "403", None, {})
    p._peeked_one(files[4].url)
    p._sink()
    assert [f.title for f in p.files][0] == "Solar 4"


# ------------------------------------------------------------------ 4. Library
def test_missing_books_say_so_and_can_be_found_again_together(qapp_85, win, tmp_path):  # noqa: F811
    w = win
    old, new = tmp_path / "old", tmp_path / "moved" / "deep"
    old.mkdir()
    new.mkdir(parents=True)
    lib = w.library()
    for n in range(3):
        (old / f"book{n}.txt").write_text(f"story number {n} " * 50, encoding="utf-8")
        lib.add(str(old / f"book{n}.txt"))
    w.show_page("library")
    p = w.page_widgets["library"]
    p.select_shelf("all")
    qapp_85.processEvents()
    assert not p.lost_bar.isVisible()
    for n in range(3):
        (old / f"book{n}.txt").rename(new / f"book{n}.txt")
    p.refresh_books()
    qapp_85.processEvents()
    assert p.lost_bar.isVisible() and "3 books" in p.lost_l.text()
    assert all("file missing" in p.grid.item(i).text() for i in range(p.grid.count()))
    p.find_lost(str(tmp_path / "moved"))
    assert _wait(qapp_85, lambda: not p.lost_bar.isVisible())
    assert all(os.path.exists(b.path) for b in lib.all())


def test_headlines_have_no_codes_in_them():
    from udp.book_world import plain
    assert plain("A Crime Scene &amp;amp; More") == "A Crime Scene & More"
    assert plain("Tom &amp; Jerry") == "Tom & Jerry" and plain("5 &lt; 7") == "5 < 7"


# ------------------------------------------------------------------ 5. the Player
def test_every_tab_of_the_players_panel_can_be_reached(qapp_85, win):  # noqa: F811
    w = win
    w.show_page("player")
    p = w.page_widgets["player"]
    w.resize(1366, 768)
    qapp_85.processEvents()
    bar = p.side.tabBar()
    for i in range(p.side.count()):
        p.side.setCurrentIndex(i)
        qapp_85.processEvents()
        for k in range(p.side.count()):
            assert bar.tabRect(k).right() <= p.side.width(), (i, k)
        assert p.side.tabText(i)                                          # the open one in words
    names = [p.side.tabToolTip(i) or p.side.tabText(i) for i in range(p.side.count())]
    assert names[-1].startswith("TV") and names[4].startswith("Marks")


def test_the_engines_version_is_not_on_the_page(qapp_85, win):  # noqa: F811
    w = win
    w.show_page("player")
    p = w.page_widgets["player"]
    p.engine.full, p.engine.version = True, "v0.41.0-1087-ge470f8986"
    p._update_engine_ui()
    qapp_85.processEvents()
    assert not p.engine_label.isVisible()                                 # (it is the last line of Tools)
    assert "v0.41.0" in p.engine_a.text() and p.engine_a.isVisible()


def test_no_help_line_speaks_of_settings_fields():
    from udp import app_keys as ak
    assert not [t for tips in ak.TIPS.values() for t in tips if "Settings field" in t]


def test_the_disk_is_not_asked_at_every_tick(qapp_85, dl, monkeypatch):  # noqa: F811
    """37 finished files on a USB disk, twice a second: a sleeping disk would hold the window up."""
    from udp.gui import downloads_view as dv
    dl.hide()                                                             # (no painting: only what tick itself does)
    asked = []
    monkeypatch.setattr(dv, "file_exists", lambda p: asked.append(p) or True)
    for _ in range(5):
        dl.tick()
    assert asked == []
