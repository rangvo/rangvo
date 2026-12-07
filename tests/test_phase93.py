"""Phase 93 – first run and Find Files: new free, legal sources (Wikisource – Bengali and Hindi too –, LibriVox
audiobooks, NASA), Indian places (NCERT, NDLI, Shodhganga) and music / film places; the next step offered when a
download or a recording is ready; the first-run card; the one-time rights note; the privacy line."""
import os
import time

import pymupdf as fitz
import pytest

from udp import finder as fd


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


class FakeNet:
    def __init__(self, answers, language=""):
        self.answers = answers
        self.asked = []
        self.language = language

    def json(self, url, params=None):
        self.asked.append((url, dict(params or {})))
        for key, val in self.answers.items():
            if key in url:
                return val(params) if callable(val) else val
        raise RuntimeError("not found")


def test_wikisource_finds_whole_works_as_epub_in_the_language_of_the_search():
    net = FakeNet({"wikisource.org": {"query": {"search": [
        {"title": "গীতাঞ্জলি", "snippet": "<span>আমার মাথা নত</span> করে দাও"},
        {"title": "গীতাঞ্জলি/১", "snippet": "a chapter"}]}}}, language="Bengali")
    got = fd._wikisource(net, "গীতাঞ্জলি", "ebooks", fd.KIND_EXTS["ebooks"], 10)
    assert len(got) == 1                                                # (the work, not its chapters)
    f = got[0]
    assert net.asked[0][0] == "https://bn.wikisource.org/w/api.php"
    assert f.ext == ".epub" and f.url.startswith("https://ws-export.wmcloud.org/?format=epub&lang=bn&page=")
    assert f.language == "Bengali" and f.page.startswith("https://bn.wikisource.org/wiki/")
    assert "আমার মাথা নত" in f.about and "<span>" not in f.about
    net2 = FakeNet({"wikisource.org": {"query": {"search": [{"title": "Gitanjali"}]}}})
    pdf = fd._wikisource(net2, "Gitanjali", "documents", fd.KIND_EXTS["documents"], 10)
    assert pdf[0].ext == ".pdf" and "format=pdf-a4" in pdf[0].url and "en.wikisource" in net2.asked[0][0]
    hindi = FakeNet({"wikisource.org": {"query": {"search": []}}})
    fd._wikisource(hindi, "रामचरितमानस", "any", None, 5)
    assert "hi.wikisource" in hindi.asked[0][0]                          # (Devanagari words: Hindi Wikisource)
    assert fd._wikisource(hindi, "x", "images", None, 5) == []


def test_librivox_audiobooks():
    book = {"title": "Gitanjali", "url_zip_file": "https://www.archive.org/download/gitanjali_librivox/g_64kb_mp3.zip",
            "url_librivox": "https://librivox.org/gitanjali-by-rabindranath-tagore/", "language": "English",
            "authors": [{"first_name": "Rabindranath", "last_name": "Tagore"}], "totaltime": "1:12:05",
            "copyright_year": "1912", "description": "<p>Song offerings.</p>"}
    net = FakeNet({"librivox.org": lambda p: {"books": [book] if "title" in p else [book]}})
    got = fd._librivox(net, "gitanjali", "audio", fd.KIND_EXTS["audio"], 10)
    assert len(got) == 1                                                # (the same book found twice: once)
    f = got[0]
    assert f.ext == ".zip" and f.author == "Rabindranath Tagore" and f.licence == "Public domain"
    assert "1:12:05" in f.note and f.source == "LibriVox" and f.language == "English"
    assert fd._librivox(net, "gitanjali", "documents", None, 10) == []


def test_nasa_pictures_and_videos_with_their_best_file():
    item = {"href": "https://images-assets.nasa.gov/image/as11-40-5903/collection.json",
            "data": [{"nasa_id": "as11-40-5903", "title": "Buzz Aldrin on the Moon", "media_type": "image",
                      "date_created": "1969-07-20T00:00:00Z", "center": "JSC", "keywords": ["Apollo 11"]}],
            "links": [{"href": "https://images-assets.nasa.gov/image/as11-40-5903/as11-40-5903~thumb.jpg",
                       "rel": "preview"}]}
    files = ["http://images-assets.nasa.gov/image/as11-40-5903/as11-40-5903~orig.jpg",
             "http://images-assets.nasa.gov/image/as11-40-5903/as11-40-5903~large.jpg",
             "http://images-assets.nasa.gov/image/as11-40-5903/metadata.json"]
    net = FakeNet({"images-api.nasa.gov": {"collection": {"items": [item]}}, "collection.json": files})
    got = fd._nasa(net, "apollo 11", "images", fd.KIND_EXTS["images"], 10)
    assert len(got) == 1
    f = got[0]
    assert f.url == "https://images-assets.nasa.gov/image/as11-40-5903/as11-40-5903~orig.jpg"
    assert f.year == "1969" and "public domain" in f.licence.lower() and f.thumb.endswith("~thumb.jpg")
    assert net.asked[0][1]["media_type"] == "image"
    assert fd._nasa(net, "apollo", "ebooks", None, 10) == []


def test_the_new_sources_and_places_are_offered():
    assert {"wikisource", "librivox", "nasa"} <= set(fd.SOURCES) and "nasa" in fd.DEFAULT_SOURCES
    names = [n for n, _u, _w in fd.places_for("tagore", "any")]
    for want in ("NCERT textbooks", "National Digital Library of India", "Shodhganga – Indian theses",
                 "Free Music Archive", "Jamendo Music", "Internet Archive – feature films"):
        assert want in names
    assert "Jamendo Music" not in [n for n, _u, _w in fd.places_for("tagore", "papers")]


# ------------------------------------------------------------------ the next step
def test_the_next_steps_fit_the_file(tmp_path):
    from udp.gui.next_step import steps_for
    v = tmp_path / "trip.mp4"
    v.write_bytes(b"x")
    assert [w for _l, _i, w in steps_for(str(v))] == ["quick:short", "quick:look", "editor"]
    assert [w for _l, _i, w in steps_for(str(v), "recording")][0] == "quick:talk"
    scan = tmp_path / "scan.pdf"
    d = fitz.open()
    pg = d.new_page()
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 500), False)
    pix.set_rect(pix.irect, (230, 230, 230))
    pg.insert_image(pg.rect, pixmap=pix)
    d.save(str(scan))
    assert steps_for(str(scan))[0][2] == "pdf:ocr"
    text = tmp_path / "text.pdf"
    d = fitz.open()
    d.new_page().insert_text((72, 100), "Plenty of real text on this page, so it isn't a scan at all. " * 3)
    d.save(str(text))
    assert [w for _l, _i, w in steps_for(str(text))] == ["library", "pdf:edit"]
    assert steps_for(str(tmp_path / "x.unknownext")) == []


@pytest.fixture()
def window(qapp, settings, tmp_path):
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.manager import DownloadManager
    settings.download_dir = str(tmp_path / "dl")
    db = Database(tmp_path / "x.db")
    m = DownloadManager(settings, db, autostart_loop=False)
    m.stop_queue()
    w = MainWindow(m, ConverterQueue(settings, db), Bridge())
    w.resize(1366, 768)
    w.show()
    yield w
    w._quitting = True
    w.close()


def test_a_finished_download_offers_the_next_step_and_it_opens_quick_edit(qapp, window, tmp_path):
    from types import SimpleNamespace
    w = window
    v = tmp_path / "holiday.mp4"
    v.write_bytes(b"not really a video")
    item = SimpleNamespace(path=str(v), error="", filename="holiday.mp4", category="Video", kind="file", url="")
    w._on_download_event("completed", item)
    bar = w.next_bar
    assert bar.isVisible() and "holiday.mp4 downloaded" in bar.text.text()
    labels = [b.text() for b in bar.buttons if b.isVisible()]
    assert labels == ["Make a Short", "Make it look good", "Edit in the Editor"]
    opened = []
    w.open_file_in_app = lambda p, where: opened.append((p, where))
    bar.open_fn = w.open_file_in_app
    bar.buttons[0].click()
    assert opened == [(str(v), "quick:short")] and not bar.isVisible()
    w.s.next_steps = False
    w._on_download_event("completed", item)
    assert not bar.isVisible()                                          # (switched off: nothing offered)


def test_quick_edit_opens_with_the_file_and_the_purpose(qapp, window, tmp_path, monkeypatch):
    w = window
    v = tmp_path / "clip.mp4"
    v.write_bytes(b"x")
    w.show_page("video")
    vp = w.page("video")
    added = []
    monkeypatch.setattr(vp.quick, "add_files", lambda files: added.extend(files))
    w.open_file_in_app(str(v), "quick:short")
    assert vp.tabs.currentWidget() is vp.quick and added == [str(v)]
    assert vp.quick.steps()["tall"]                                     # (Reel / Short: 9:16 ticked)


# ------------------------------------------------------------------ first run
def test_the_first_run_card_is_shown_once_and_leads_somewhere(qapp, window, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from udp.gui import welcome
    w = window
    shown = []

    def exec_(dlg):
        shown.append([c[0] for c in dlg.cards])
        dlg.choice = "pdf"
        return QDialog.Accepted
    monkeypatch.setattr(welcome.WelcomeDialog, "exec", exec_)
    assert welcome.show_once(w) == "pdf" and w.current_page() == "pdf"
    assert shown == [["get", "quick", "pdf", "read"]] and w.s.welcome_shown
    assert welcome.show_once(w) == "" and len(shown) == 1               # (once)
    w.s.welcome_shown = False
    w.s.packs = ["core", "pdf", "reader"]                               # (only the parts chosen)
    welcome.show_once(w)
    assert shown[-1] == ["pdf", "read"]


def test_the_rights_note_is_shown_the_first_time_only(qapp, settings, tmp_path):
    from udp.db import Database
    from udp.gui.add_dialog import AddDialog
    from udp.manager import DownloadManager
    settings.download_dir = str(tmp_path / "dl")
    m = DownloadManager(settings, Database(tmp_path / "a.db"), autostart_loop=False)
    m.stop_queue()
    dlg = AddDialog(m, settings, "https://example.org/file.zip")
    assert dlg.rights.isVisibleTo(dlg) and "the right to" in dlg.rights.text()
    settings.rights_note_seen = True
    assert not AddDialog(m, settings, "").rights.isVisibleTo(dlg)
