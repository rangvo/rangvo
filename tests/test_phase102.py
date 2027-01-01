"""Phase 102 – one suite: hover icons and a double-click that opens finished downloads in Rangvo; a PDF from outside
asks once "Read or Edit?"; video names without counts, page names and hashtag rows (English, Bengali, Hindi); the
Grabber's video details and its filters in one row; the × on Continue reading; Popular now with arrows, a fade and
stand-ins while it loads; "Author not known" and its look-alikes last, under a thin line."""
from __future__ import annotations

import os
import time

import pytest

from .test_phase85 import qapp_85  # noqa: F401  (the Qt app)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _pump(app, t=0.2):
    end = time.time() + t
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


# ------------------------------------------------------------------ 1. Downloads
def test_where_a_finished_file_opens_in_rangvo():
    from udp.gui.downloads_view import rangvo_pages
    assert [k for k, _i, _t in rangvo_pages("C:/a/order.pdf")] == ["library", "pdf:edit"]
    assert [k for k, _i, _t in rangvo_pages("C:/a/song.mp3")] == ["player"]
    assert [k for k, _i, _t in rangvo_pages("C:/a/clip.mp4")] == ["player"]
    assert [k for k, _i, _t in rangvo_pages("C:/a/book.epub")] == ["library"]
    assert [k for k, _i, _t in rangvo_pages("C:/a/photo.jpg")] == ["images"]
    assert rangvo_pages("C:/a/setup.exe") == []
    for _k, _i, tip in rangvo_pages("x.pdf") + rangvo_pages("x.mp4") + rangvo_pages("x.jpg"):
        assert len(tip) <= 45


def test_hover_icons_and_double_click_open_in_rangvo(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp.db import Database
    from udp.gui import downloads_view as dv
    from udp.manager import DownloadManager
    from udp.models import DownloadItem
    (tmp_path / "order.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "setup.exe").write_bytes(b"MZ")
    m = DownloadManager(settings, Database(tmp_path / "d.db"), autostart_loop=False)
    try:
        v = dv.DownloadsView(m)
        pdf = DownloadItem(url="http://x/o.pdf", filename="order.pdf", save_dir=str(tmp_path), status="completed")
        exe = DownloadItem(url="http://x/s.exe", filename="setup.exe", save_dir=str(tmp_path), status="completed")
        busy = DownloadItem(url="http://x/b.pdf", filename="b.pdf", save_dir=str(tmp_path), status="downloading")
        for i, it in enumerate((pdf, exe, busy)):
            it.position = i
            m.items[it.id] = it
        v.rebuild()
        acts = [k for k, _i, _t in v.row_actions.actions(pdf)]
        assert acts == ["folder", "library", "pdf:edit"]
        assert [k for k, _i, _t in v.row_actions.actions(exe)] == ["folder"]
        assert v.row_actions.actions(busy) == []                      # (only finished files that are there)
        opened, sys_opened = [], []
        v.open_requested.connect(lambda p, w: opened.append((os.path.basename(p), w)))
        monkeypatch.setattr(dv.system, "open_path", lambda p: sys_opened.append(os.path.basename(p)))
        v.row_actions.action.emit(pdf, "pdf:edit")
        assert opened == [("order.pdf", "pdf:edit")]
        row = {r.id: n for n, r in enumerate(v.model.rows)}
        v._double_clicked(v.model.index(row[pdf.id], 0))
        assert opened[-1] == ("order.pdf", "")                         # in Rangvo (Read / Edit asked there)
        v._double_clicked(v.model.index(row[exe.id], 0))
        assert sys_opened == ["setup.exe"]                             # nothing in Rangvo for it: Windows
        settings.open_finished_in = "windows"
        v._double_clicked(v.model.index(row[pdf.id], 0))
        assert sys_opened == ["setup.exe", "order.pdf"]
    finally:
        m.shutdown()


def test_a_pdf_from_outside_asks_once_read_or_edit(qapp_85, settings, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QMessageBox

    from udp import config
    from udp.gui.main_window import MainWindow
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    asked = []

    def fake_exec(box):
        asked.append(box.text())
        box._clicked = next(b for b in box.buttons() if b.text() == "Edit it")
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box._clicked)
    from PySide6.QtWidgets import QWidget
    settings.pdf_open_as = ""
    parent = QWidget()                                       # (stands in for the window: a widget with settings)
    parent.s = settings
    assert MainWindow.pdf_where(parent) == "pdf:edit" and settings.pdf_open_as == "edit"
    assert MainWindow.pdf_where(parent) == "pdf:edit" and len(asked) == 1          # remembered: asked once
    settings.pdf_open_as = "read"
    assert MainWindow.pdf_where(parent) == "library" and len(asked) == 1


# ------------------------------------------------------------------ 2. names
@pytest.mark.parametrize("raw, tidy", [
    ("1.2M views · 3K reactions | Durga Puja 2026 in Kolkata | Kolkata Live", "Durga Puja 2026 in Kolkata"),
    ("36K views · 12K reactions | Morning raga #music #raga #india", "Morning raga"),
    ("৩৬ হাজার ভিউ · ১২ হাজার প্রতিক্রিয়া | সন্ধ্যার গান | পাতা", "সন্ধ্যার গান"),
    ("36 हज़ार व्यूज़ · 12 हज़ार प्रतिक्रियाएं | शाम का गीत | पेज", "शाम का गीत"),
    ("#trending #viral #shorts", "#trending #viral #shorts"),             # (only hashtags: kept)
    ("Funny cat #shorts", "Funny cat #shorts"),                            # (one tag: kept)
    ("Song name | Artist", "Song name | Artist"),                          # (no counts: the "|" stays)
])
def test_video_names_are_tidied(raw, tidy):
    from udp.utils import tidy_title
    assert tidy_title(raw) == tidy


def test_the_size_of_the_best_quality_is_estimated():
    from udp.engine.media_engine import estimated_size
    assert estimated_size({"filesize": 1000}) == 1000
    assert estimated_size({"formats": [{"vcodec": "avc1", "acodec": "none", "filesize": 900},
                                       {"vcodec": "none", "acodec": "mp4a", "filesize": 100},
                                       {"vcodec": "avc1", "acodec": "mp4a", "filesize": 600}]}) == 1000
    assert estimated_size({"formats": [{"vcodec": "avc1"}]}) is None


# ------------------------------------------------------------------ 3. Grabber
@pytest.fixture()
def grabber(qapp_85, settings, tmp_path):  # noqa: F811
    from udp.db import Database
    from udp.gui.grabber_tab import GrabberTab
    from udp.manager import DownloadManager
    m = DownloadManager(settings, Database(tmp_path / "g.db"), autostart_loop=False)
    g = GrabberTab(m, settings)
    g.resize(1108, 700)
    g.show()
    qapp_85.processEvents()
    yield g
    g.close()
    m.shutdown()


def test_grabber_filters_sit_in_one_row_with_a_picture_size_button(qapp_85, grabber):  # noqa: F811
    g = grabber
    row = g.filter.parentWidget().layout()
    bar = next(row.itemAt(i).layout() for i in range(row.count())
               if row.itemAt(i).layout() is not None and row.itemAt(i).layout().indexOf(g.filter) >= 0)
    for w in (g.filter, g.text, g.max_mb, g.images, g.pic_b, g.filters_b, g.check_btn, g.preview_btn):
        assert bar.indexOf(w) >= 0, w
    assert g.minimumSizeHint().width() <= 1366 - 210 - 48             # (fits 1366 × 768 beside the side menu)
    assert not g.pic_b.isEnabled() and g.pic_b.text() == "Picture size"
    g.images.setChecked(True)
    assert g.pic_b.isEnabled()
    g.min_w.setValue(800)
    assert g.pic_b.text() == "≥ 800 px wide"
    g.min_h.setValue(600)
    g.img_fmt.setCurrentIndex(g.img_fmt.findText("PNG"))
    assert g.pic_b.text() == "≥ 800×600 px · PNG" and len(g.pic_b.toolTip()) <= 45


def test_grabber_shows_a_videos_details_once_and_keeps_them(qapp_85, grabber, monkeypatch):  # noqa: F811
    from udp.engine import media_engine as me
    from udp.grabber import GrabbedLink
    from udp.gui import grabber_tab as gt
    calls = []

    def info(url, s):
        calls.append(url)
        return me.MediaInfo(url=url, title="1.2M views · 3K reactions | Durga Puja 2026 in Kolkata | Kolkata Live",
                            duration=754, thumbnail="http://x/t.jpg", uploader="Kolkata Live", heights=[1080],
                            size=212_000_000)
    monkeypatch.setattr(me, "get_info", info)
    monkeypatch.setattr(gt, "fetch_preview", lambda *a, **k: b"not a picture")
    g = grabber
    g.preview_btn.setChecked(True)
    g.add_links([GrabbedLink("https://video.example/watch?v=1", "watch", "Video", "media", "video"),
                 GrabbedLink("https://example.org/notice.pdf", "notice.pdf", "Documents", "http", "a", 1000)])
    g.table.selectRow(0)
    for _ in range(100):
        _pump(qapp_85, 0.05)
        if "12:34" in g.preview_info.text():
            break
    text = g.preview_info.text()
    assert text.startswith("Durga Puja 2026 in Kolkata\n12:34\nabout ") and "up to 1080p" in text
    g.table.selectRow(1)
    _pump(qapp_85, 0.1)
    g.table.selectRow(0)
    _pump(qapp_85, 0.3)
    assert calls == ["https://video.example/watch?v=1"]                # asked once, kept for next time


# ------------------------------------------------------------------ 4. Library
def _pdf(path, title, author, pages=10) -> str:
    import pymupdf
    d = pymupdf.open()
    for i in range(pages):
        d.new_page().insert_text((72, 72), f"{title} {i + 1}")
    d.set_metadata({"title": title, "author": author})
    d.save(str(path))
    return str(path)


def test_author_look_alikes_are_known():
    from udp.library import unknown_author
    for name in ("", "Unknown", "unknown author", "Anonymous", "N/A", "Microsoft Office User", "admin", "User1",
                 "—", "?", "অজ্ঞাত", "लेखक अज्ञात"):
        assert unknown_author(name), name
    for name in ("Rabindranath Tagore", "রবীন্দ্রনাথ ঠাকুর", "प्रेमचंद", "Hp Lovecraft", "Anon Smith"):
        assert not unknown_author(name), name


@pytest.fixture()
def library(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp import config
    from udp.gui.library_page import LibraryPage
    from udp.library import Library
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    settings.display_name, settings.name_asked = "Tanmoy", True
    settings.library_popular = settings.library_news = settings.library_stories = False
    settings.library_details_online = False
    lib = Library(tmp_path / "l.db")
    now = time.time()
    books = {}
    for n, (title, author) in enumerate((("Gitanjali", "Rabindranath Tagore"), ("Devdas", "Sarat Chandra"),
                                        ("Notes", ""), ("Letters", "Anonymous"), ("Zebra", "Zadie Smith"))):
        b = lib.add(_pdf(tmp_path / f"{n}.pdf", title, author))
        books[title] = b
    for title, ago in (("Gitanjali", 3600), ("Devdas", 0)):
        b = books[title]
        b.page, b.pages, b.progress, b.last_opened = 3, 10, 40.0, now - ago
        lib.update(b)
    p = LibraryPage(settings, lib)
    p.resize(1108, 700)
    p.show()
    qapp_85.processEvents()
    yield p, lib, books
    p.close()
    lib.close()


def test_continue_reading_x_hides_the_book_until_it_is_opened_again(qapp_85, library, settings):  # noqa: F811
    p, lib, books = library
    h = p.home
    h.refresh()
    assert h.cur_title.text() == "Devdas" and h.hide_b.isVisibleTo(h)
    assert h.hide_b.toolTip() == "Remove from Continue reading"
    h.hide_current()
    assert h.cur_title.text() == "Gitanjali" and books["Devdas"].id in settings.continue_hidden
    assert lib.get(books["Devdas"].id).page == 3                       # (its page is kept)
    h.hide_current()
    assert h.cur_title.text() == "Nothing in progress" and not h.hide_b.isVisibleTo(h)
    b = lib.get(books["Devdas"].id)
    b.last_opened = time.time() + 1                                    # opened again: back on the card
    lib.update(b)
    h.refresh()
    assert h.cur_title.text() == "Devdas"


def test_author_not_known_and_look_alikes_come_last_under_a_line(qapp_85, library):  # noqa: F811
    from PySide6.QtCore import Qt
    p, lib, _books = library
    p.refresh_shelves()
    rows = [(p.shelves.item(i).text(), p.shelves.item(i).data(Qt.UserRole),
             p.shelves.item(i).data(Qt.AccessibleDescriptionRole)) for i in range(p.shelves.count())]
    keys = [k for _t, k, _d in rows]
    first_alike = keys.index("author:Unknown")
    assert rows[first_alike - 1][2] == "separator"
    assert rows[first_alike][0].startswith("Author not known")
    assert keys.index("author:Anonymous") == first_alike + 1
    assert keys.index("author:Zadie Smith") < first_alike                # (Z before the line, not after it)
    assert all(not (k or "").startswith("author:") or k in ("author:Unknown", "author:Anonymous")
               for k in keys[first_alike:])


def test_popular_now_has_stand_ins_arrows_and_a_fade(qapp_85, settings, monkeypatch):  # noqa: F811
    import threading

    import udp.book_world as bw
    from udp import config
    from udp.gui.library_world import PopularCard
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    gate = threading.Event()

    def trending(period="daily", s=None, limit=24, force=False):
        gate.wait(10)
        return [bw.WorldBook(f"/works/OL{i}W", f"Book {i}", [f"Author {i}"]) for i in range(12)], True
    monkeypatch.setattr(bw, "trending", trending)
    monkeypatch.setattr(bw, "gutenberg_popular", lambda s=None: [])     # (Phase 132: never the real internet)
    monkeypatch.setattr(bw, "covers", lambda books, s=None, size="M": {})
    c = PopularCard(settings)
    c.resize(460, 420)
    c.show()
    _pump(qapp_85, 0.1)
    h0 = c.sizeHint().height()
    c.load()
    _pump(qapp_85, 0.1)
    assert c.row.count() == c.SKELETONS and c.row.item(0).flags() == Qt_NoItemFlags()
    assert not c.arrows.next_b.isVisible()                             # (nothing to slide while loading)
    gate.set()
    for _ in range(100):
        _pump(qapp_85, 0.05)
        if not c.loading:
            break
    assert c.row.count() == 12 and any(c.row.item(i).text().startswith("Book 0") for i in range(12))
    assert abs(c.sizeHint().height() - h0) <= 2                        # (nothing jumps when the books arrive)
    c.arrows.place()
    assert c.arrows.next_b.isVisible() and c.arrows.fade_r.isVisible() and not c.arrows.back_b.isVisible()
    c.arrows.step(1)
    _pump(qapp_85, 0.5)
    assert c.row.horizontalScrollBar().value() > 0 and c.arrows.back_b.isVisible()
    assert c.row.horizontalScrollBar().isHidden() or not c.row.horizontalScrollBar().isVisible()
    c.close()


def Qt_NoItemFlags():
    from PySide6.QtCore import Qt
    return Qt.NoItemFlags


def test_the_library_home_fits_1366_by_768(qapp_85, library):  # noqa: F811
    from PySide6.QtWidgets import QWidget
    p, _lib, _books = library
    body = p.home.findChild(QWidget, "homeBody")
    page_w = 1366 - 210 - 48                                           # the window less the side menu and margins
    assert body.minimumSizeHint().width() <= page_w - p.shelves.width() - 30


def test_new_settings_have_calm_defaults():
    from udp.config import Settings
    s = Settings()
    assert s.open_finished_in == "rangvo" and s.pdf_open_as == "" and s.tidy_names is True
    assert s.continue_hidden == {}
