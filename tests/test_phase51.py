"""Phase 51 – the Downloads list says where each download came from; torrents let you choose their files (the
owner, 1 Nov 2026: "so that the user can understand from which site it has downloaded, and check whether this app
can select torrent files – the user chooses which torrent files to download"). Before: no site shown; every file of
a torrent was always downloaded."""
import os
import time
from pathlib import Path

import pytest

from udp import sources
from udp.db import Database
from udp.manager import DownloadManager
from udp.models import DownloadItem, Status

from .conftest import data_for


# ------------------------------------------------------------------ where it came from
@pytest.mark.parametrize("fields, name, site", [
    ({"url": "https://rr3---sn-x.googlevideo.com/videoplayback?id=1", "page_url": "https://www.youtube.com/watch?v=a"},
     "YouTube", "youtube.com"),
    ({"url": "https://m.youtube.com/watch?v=b"}, "YouTube", "youtube.com"),
    ({"url": "https://ia800.us.archive.org/1/items/x/x.pdf", "page_url": "https://archive.org/details/x"},
     "Internet Archive", "archive.org"),
    ({"url": "https://cdn.example-files.net/a.zip", "referer": "https://downloads.example.com/page"},
     "example.com", "example.com"),
    ({"url": "https://www.bbc.co.uk/sounds/x.mp3"}, "BBC", "bbc.co.uk"),
    ({"url": "https://news.someplace.co.in/a.pdf"}, "someplace.co.in", "someplace.co.in"),
    ({"url": "https://scontent.fbcdn.net/v/x.mp4"}, "Facebook", "facebook.com"),
    ({"url": "https://drive.google.com/uc?id=1"}, "Google Drive", "drive.google.com"),
    ({"url": "magnet:?xt=urn:btih:abc", "kind": "torrent"}, "Magnet link", ""),
    ({"url": "file:///C:/Users/me/Ubuntu.torrent", "kind": "torrent"}, "Torrent file", ""),
    ({"url": "http://192.168.1.5/share/a.iso"}, "192.168.1.5", "192.168.1.5"),
])
def test_origin(fields, name, site):
    o = sources.origin(DownloadItem(**fields))
    assert (o.name, o.site) == (name, site)


def test_origin_details():
    it = DownloadItem(url="https://rr3.googlevideo.com/videoplayback", page_url="https://www.youtube.com/watch?v=a",
                      source="remote")
    o = sources.origin(it)
    assert o.via == "rr3.googlevideo.com" and o.how == "phone" and o.url == "https://www.youtube.com/watch?v=a"
    assert sources.origin(DownloadItem(url="javascript:alert(1)")).url == ""         # never a page to open
    assert sources.badge_color("youtube.com") == sources.badge_color("youtube.com")
    assert sources.badge_letter("X (Twitter)") == "X" and sources.badge_letter("") == "?"


def test_downloads_list_shows_and_filters_the_site(app_settings_manager):
    from PySide6.QtCore import Qt
    from udp.gui.downloads_view import C_FROM, DownloadsView
    m = app_settings_manager
    m.add("https://www.youtube.com/watch?v=abc", start_now=False, kind="media")
    m.add("https://archive.org/download/x/x.pdf", start_now=False, kind="http")
    m.add("https://archive.org/download/y/y.pdf", start_now=False, kind="http")
    v = DownloadsView(m)
    v.tick()
    froms = sorted(v.model.data(v.model.index(r, C_FROM)) for r in range(v.model.rowCount()))
    assert froms == ["Internet Archive", "Internet Archive", "YouTube"]
    assert v.model.data(v.model.index(0, C_FROM), Qt.DecorationRole) is not None
    tip = v.model.data(v.model.index(0, C_FROM), Qt.ToolTipRole)
    assert tip.startswith("From: ")
    labels = [v.site_box.itemText(i) for i in range(v.site_box.count())]
    assert labels[0] == "All websites" and labels[1] == "Internet Archive  (2)" and labels[2] == "YouTube  (1)"
    v.site_box.setCurrentIndex(2)
    v._site_chosen(2)
    assert v.model.rowCount() == 1
    v._site_chosen(0)
    v.search.setText("archive")                                  # search knows the site too
    assert v.model.rowCount() == 2


@pytest.fixture()
def app_settings_manager(settings, tmp_path):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    m = DownloadManager(settings, Database(tmp_path / "s.db"))
    yield m
    m.shutdown()


# ------------------------------------------------------------------ choosing a torrent's files
lt = pytest.importorskip("libtorrent")
from .test_gallery_torrent import _seeder, make_torrent, wait  # noqa: E402


@pytest.fixture()
def tsettings(settings):
    from udp.engine.torrent_engine import TorrentSession
    TorrentSession.reset()
    settings._torrent_test_mode = True
    settings.torrent_choose_files = True
    yield settings
    TorrentSession.reset()


def _wait(cond, timeout=40):
    end = time.time() + timeout
    while time.time() < end and not cond():
        time.sleep(0.1)
    return cond()


def test_torrent_waits_for_the_choice_then_fetches_only_those(tsettings, tmp_path):
    files = {"Show/S01E01.mkv": data_for(700_000), "Show/S01E02.mkv": data_for(650_000),
             "Show/Subs/S01E01.srt": data_for(3_000), "Show/info.nfo": data_for(500)}
    tor = make_torrent(tmp_path / "seed", "Show", {k.split("/", 1)[1]: v for k, v in files.items()})
    ses, h, port, ti = _seeder(tmp_path / "seed", tor)
    magnet = lt.make_magnet_uri(ti) + f"&x.pe=127.0.0.1:{port}"
    m = DownloadManager(tsettings, Database(tmp_path / "c.db"))
    it = m.add(magnet)
    assert it.choose_files
    assert _wait(lambda: it.files_pending), it.note                       # the list is known – it asks
    assert sorted(f["path"].replace("\\", "/") for f in it.torrent_files if not f.get("pad")) == sorted(files)
    assert "Choose the files" in it.note
    time.sleep(1.0)
    assert it.downloaded == 0 and it.status == Status.DOWNLOADING.value   # nothing fetched while you choose
    order = [f["path"].replace("\\", "/") for f in it.torrent_files]
    want = [p in ("Show/S01E01.mkv", "Show/Subs/S01E01.srt") for p in order]
    m.choose_files(it.id, want)
    wait([it], 60)
    assert it.status == Status.COMPLETED.value, it.error
    assert Path(it.save_dir, "Show/S01E01.mkv").read_bytes() == files["Show/S01E01.mkv"]
    assert Path(it.save_dir, "Show/Subs/S01E01.srt").read_bytes() == files["Show/Subs/S01E01.srt"]
    e2 = Path(it.save_dir, "Show/S01E02.mkv")
    assert not e2.exists() or e2.read_bytes() != files["Show/S01E02.mkv"]   # not downloaded
    assert it.size < 800_000
    # more files later: the finished torrent carries on with them
    m.choose_files(it.id, [True] * len(order))
    assert it.status in (Status.QUEUED.value, Status.DOWNLOADING.value)
    wait([it], 60)
    assert it.status == Status.COMPLETED.value and e2.read_bytes() == files["Show/S01E02.mkv"]
    m.shutdown()
    del ses


def test_one_chosen_file_is_the_download(tsettings, tmp_path):
    files = {"Pack/big.mp4": data_for(500_000), "Pack/readme.txt": data_for(800)}
    tor = make_torrent(tmp_path / "seed", "Pack", {k.split("/", 1)[1]: v for k, v in files.items()})
    ses, h, port, ti = _seeder(tmp_path / "seed", tor)
    m = DownloadManager(tsettings, Database(tmp_path / "o.db"))
    it = m.add(lt.make_magnet_uri(ti) + f"&x.pe=127.0.0.1:{port}")
    assert _wait(lambda: it.files_pending)
    m.choose_files(it.id, [f["path"].endswith("big.mp4") for f in it.torrent_files])      # (padding: never)
    wait([it], 60)
    assert it.status == Status.COMPLETED.value, it.error
    assert it.path.replace("\\", "/").endswith("Pack/big.mp4") and os.path.isfile(it.path)
    m.shutdown()
    del ses


def test_bad_choices_are_ignored(tsettings, tmp_path):
    m = DownloadManager(tsettings, Database(tmp_path / "x.db"))
    it = m.add("magnet:?xt=urn:btih:" + "a" * 40, start_now=False)
    it.torrent_files = [{"path": "a", "size": 1}, {"path": "b", "size": 2}]
    m.choose_files(it.id, [False, False])                             # nothing: refused
    m.choose_files(it.id, [True])                                     # wrong length: refused
    assert it.file_wanted == []
    m.choose_files(it.id, [True, False])
    assert it.file_wanted == [True, False] and not it.files_pending
    http = m.add("https://example.com/a.zip", start_now=False)
    m.choose_files(http.id, [True])                                   # not a torrent: nothing happens
    assert http.file_wanted == []
    m.shutdown()


def test_the_choose_files_dialog(settings, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from udp.gui.torrent_files_dialog import TorrentFilesDialog
    it = DownloadItem(url="magnet:?xt=urn:btih:x", kind="torrent", filename="Show", save_dir=str(tmp_path))
    it.torrent_files = [{"path": "Show/S01E01.mkv", "size": 700}, {"path": "Show/S01E02.mkv", "size": 650},
                        {"path": "Show/Subs/S01E01.srt", "size": 3}, {"path": "Show/info.nfo", "size": 1}]
    d = TorrentFilesDialog(it)
    assert d.tree.topLevelItemCount() == 4 - 1 + 1                   # 3 files + the Subs folder ("Show" not repeated)
    assert d.wanted() == [True] * 4 and d.ok.isEnabled()
    d.select_none()
    assert d.wanted() == [False] * 4 and not d.ok.isEnabled()
    d.select_media()
    assert d.wanted() == [True, True, False, False]
    d.select_biggest()
    assert d.wanted() == [True, False, False, False]
    subs = [d.tree.topLevelItem(i) for i in range(d.tree.topLevelItemCount())
            if d.tree.topLevelItem(i).text(0) == "Subs"][0]
    subs.setCheckState(0, Qt.Checked)                                 # a folder ticks everything in it
    assert d.wanted() == [True, False, True, False]
    assert "2 of 4 files" in d.summary.text() and "free on the drive" in d.summary.text()
    d._filter("e02")
    visible = [d.tree.topLevelItem(i).text(0) for i in range(d.tree.topLevelItemCount())
               if not d.tree.topLevelItem(i).isHidden()]
    assert visible == ["S01E02.mkv"]
    got = []
    d.chosen.connect(got.append)
    d._accept()
    assert got == [[True, False, True, False]]


def test_new_torrents_follow_the_setting(settings, tmp_path):
    m = DownloadManager(settings, Database(tmp_path / "n.db"))
    assert m.add("magnet:?xt=urn:btih:" + "b" * 40, start_now=False).choose_files is True
    settings.torrent_choose_files = False
    assert m.add("magnet:?xt=urn:btih:" + "c" * 40, start_now=False).choose_files is False
    m.shutdown()
