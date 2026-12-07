"""Phase 62: Scan & enhance – when the last page is taken out, nothing of it stays (the Look pictures showed the
deleted page, the adjustments kept its settings); Downloads – a torrent's bare info hash is a download (it becomes
its magnet link; whole lines only, so a checksum or a commit id isn't taken for one), and the DHT has the usual
entry points, since a bare hash is found through it alone."""
import time
from pathlib import Path

import pytest

from .test_phase34 import _scan_tool, app, pump, wait  # noqa: F401  (app: the shared Qt fixture)

HASH = "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c"


# ================================================================== Scan & enhance: no ghost of a deleted page
def test_taking_the_last_page_out_leaves_nothing_of_it(app, settings, tmp_path):  # noqa: F811
    page, t = _scan_tool(app, settings, tmp_path, 1)
    t.list.setCurrentRow(0)
    t._refresh()
    assert wait(app, lambda: t.canvas.pix is not None, 30)                 # the page is shown
    t.looks.item(2).setSelected(True)                                     # (Phase 70: the looks have no pictures)
    pg = t.pages[0]
    t.neutral.setChecked(True)
    t.black.setValue(40)
    t.white.setValue(200)
    assert pg.neutral and pg.black == 40
    t.erase_b.setChecked(True)
    t.list.setCurrentRow(0)
    t._delete()
    pump(app, 0.5)
    assert not t.pages and t.result.msg.text() == "All pages taken out."
    assert all(t.looks.item(i).icon().isNull() for i in range(t.looks.count()))
    assert not t.looks.selectedItems()
    assert not t.neutral.isChecked() and t.black.value() == 0 and t.white.value() == 255 and t.mid.value() == 100
    assert not t.erase_b.isChecked() and not t.canvas.picking and t.canvas.pix is None
    assert t.canvas.message == "Scan a page, or add pictures or a PDF"            # the hint is shown
    assert not t.save_b.isEnabled() and not any(w.isEnabled() for w in t._page_only)
    pump(app, 1.0)                                       # a preview still being made for it doesn't come back
    assert all(t.looks.item(i).icon().isNull() for i in range(t.looks.count()))
    page.close()


def test_take_all_out_button_also_leaves_nothing(app, settings, tmp_path, monkeypatch):  # noqa: F811
    page, t = _scan_tool(app, settings, tmp_path, 2)
    t._refresh()
    assert wait(app, lambda: t.canvas.pix is not None, 30)
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.question", lambda *a, **k: 16384)   # Yes
    t._clear()
    pump(app, 0.5)
    assert not t.pages and all(t.looks.item(i).icon().isNull() for i in range(t.looks.count()))
    page.close()


# ================================================================== Downloads: a bare info hash
def test_info_hashes_become_magnet_links():
    from udp.utils import extract_urls, magnet_from_hash
    assert extract_urls(HASH) == [f"magnet:?xt=urn:btih:{HASH}"]
    assert extract_urls(HASH.upper()) == [f"magnet:?xt=urn:btih:{HASH}"]
    assert extract_urls(f"btih: {HASH}\nhttps://a.org/x.pdf") == [f"magnet:?xt=urn:btih:{HASH}", "https://a.org/x.pdf"]
    assert extract_urls(f"https://a.org/x.pdf\ninfo hash: {HASH}")[1] == f"magnet:?xt=urn:btih:{HASH}"
    assert extract_urls("urn:btih:3RCVMPUHIT5WF4A4DPV2R4F3QRVZ6NO6") == \
        ["magnet:?xt=urn:btih:3RCVMPUHIT5WF4A4DPV2R4F3QRVZ6NO6"]                     # base32
    assert magnet_from_hash("ab" * 32) == "magnet:?xt=urn:btmh:1220" + "ab" * 32         # BitTorrent v2
    # not info hashes: an MD5 checksum, a hash inside a sentence, too short / long, other letters
    assert extract_urls("d41d8cd98f00b204e9800998ecf8427e") == []
    assert extract_urls(f"commit {HASH} fixed it") == []
    assert extract_urls(HASH[:-1]) == [] and extract_urls(HASH + "a") == [] and extract_urls("z" * 40) == []
    assert extract_urls(HASH, hashes=False) == []                                         # (the clipboard watcher)
    assert extract_urls(f"{HASH}\n{HASH}") == [f"magnet:?xt=urn:btih:{HASH}"]              # once


def test_the_add_window_takes_an_info_hash(app, settings, tmp_path):  # noqa: F811
    from udp.db import Database
    from udp.gui.add_dialog import AddDialog
    from udp.manager import DownloadManager
    m = DownloadManager(settings, Database(str(tmp_path / "a.db")), autostart_loop=False)
    dlg = AddDialog(m, settings, text=HASH)
    dlg._detect()
    assert dlg.url_list() == [f"magnet:?xt=urn:btih:{HASH}"] and "1 torrent" in dlg.detect_label.text()
    dlg._accept(start_now=False)
    items = list(m.items.values())
    assert len(items) == 1 and items[0].kind == "torrent" and items[0].url == f"magnet:?xt=urn:btih:{HASH}"
    assert items[0].category == "Torrents"
    m.shutdown()


def test_switched_off_main_buttons_look_switched_off(app):  # noqa: F811
    from PySide6.QtWidgets import QApplication
    sheet = QApplication.instance().styleSheet()
    assert "QPushButton#primary:disabled" in sheet


def test_the_clipboard_watcher_ignores_a_bare_hash(app, settings):  # noqa: F811
    src = open(Path(__file__).parents[1] / "udp" / "gui" / "main_window.py", encoding="utf-8").read()
    assert "extract_urls(text, hashes=False)" in src


lt = pytest.importorskip("libtorrent")


@pytest.fixture()
def tsettings(settings):
    from udp.engine.torrent_engine import TorrentSession
    TorrentSession.reset()
    settings._torrent_test_mode = True
    settings.torrent_choose_files = False
    yield settings
    TorrentSession.reset()


def test_a_magnet_made_from_a_hash_downloads(tsettings, tmp_path):
    """Only the hash (and, here, the address of the one computer sharing it – on the internet the DHT finds
    them): the name, the files and the data all come from the peer."""
    from udp.db import Database
    from udp.manager import DownloadManager
    from udp.models import Status
    from udp.utils import magnet_from_hash

    from .test_gallery_torrent import _seeder, make_torrent
    data = bytes(range(256)) * 3000
    tor = make_torrent(tmp_path / "seed", "notes.pdf", {"notes.pdf": data})
    ses, h, port, ti = _seeder(tmp_path / "seed", tor)
    link = magnet_from_hash(str(ti.info_hashes().v1))
    assert link.startswith("magnet:?xt=urn:btih:") and "&" not in link
    m = DownloadManager(tsettings, Database(tmp_path / "m.db"))
    it = m.add(link + f"&x.pe=127.0.0.1:{port}")
    end = time.time() + 60
    while time.time() < end and it.status not in (Status.COMPLETED.value, Status.FAILED.value):
        time.sleep(0.2)
    assert it.status == Status.COMPLETED.value, it.error
    assert it.filename == "notes.pdf" and Path(it.path).read_bytes() == data
    m.shutdown()
    del ses


def test_a_hash_nobody_shares_says_why(tsettings, tmp_path, monkeypatch):
    from udp.db import Database
    from udp.engine import torrent_engine
    from udp.manager import DownloadManager
    from udp.models import Status
    monkeypatch.setattr(torrent_engine.TorrentDownloader, "METADATA_TIMEOUT", 1)
    m = DownloadManager(tsettings, Database(tmp_path / "n.db"))
    it = m.add(f"magnet:?xt=urn:btih:{HASH}")
    end = time.time() + 30
    while time.time() < end and it.status != Status.FAILED.value:
        time.sleep(0.2)
    assert it.status == Status.FAILED.value
    assert "DHT" in it.error and "info hash" in it.error, it.error
    m.shutdown()


def test_the_dht_has_the_usual_entry_points():
    from udp.engine import torrent_engine
    nodes = torrent_engine.DHT_ROUTERS.split(",")
    assert "dht.libtorrent.org:25401" in nodes and "router.bittorrent.com:6881" in nodes and len(nodes) >= 4
    s = lt.session({"dht_bootstrap_nodes": torrent_engine.DHT_ROUTERS, "enable_dht": False,
                    "listen_interfaces": "127.0.0.1:0"})
    assert s.get_settings()["dht_bootstrap_nodes"] == torrent_engine.DHT_ROUTERS
