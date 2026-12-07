"""Phase 9: image galleries (gallery-dl) and torrents (libtorrent)."""
import hashlib
import os
import threading
import time
from pathlib import Path

import pytest

from udp.db import Database
from udp.engine.gallery_engine import GalleryDownloader, is_gallery_url
from udp.manager import DownloadManager
from udp.models import DownloadItem, Status

from .conftest import Handler, data_for


def png(n: int) -> bytes:
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes([n * 40 % 256, 80, 160]) * 4 for _ in range(4))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def wait(items, timeout=90):
    end = time.time() + timeout
    while time.time() < end and not all(i.status in ("completed", "failed") for i in items):
        time.sleep(0.1)


# ----------------------------------------------------------------------- gallery
def test_gallery_site_detection():
    assert is_gallery_url("https://www.deviantart.com/artist/art/name-123")
    assert is_gallery_url("https://www.pinterest.com/pin/123456789/")
    assert is_gallery_url("https://www.instagram.com/p/Cxyz123/")
    assert not is_gallery_url("https://example.com/page")
    assert not is_gallery_url("https://example.com/a.jpg")          # plain file -> normal engine


@pytest.fixture(scope="module")
def server80():
    """gallery-dl's generic module can't take a URL with a port -> serve on port 80."""
    from http.server import ThreadingHTTPServer
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", 80), Handler)
    except OSError:
        pytest.skip("port 80 not available for the gallery test server")
    httpd.daemon_threads = True
    httpd.handle_error = lambda *a: None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield "http://127.0.0.1"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture()
def gallery_page(server80):
    server = server80
    for i in range(1, 4):
        Handler.static[f"/gal/photo{i}.png"] = (png(i), "image/png")
    Handler.pages["/page/gallery"] = ("<html><head><title>Holiday Album</title></head><body>"
                                      + "".join(f'<img src="/gal/photo{i}.png">' for i in range(1, 4))
                                      + "</body></html>")
    # gallery-dl's generic module (opt-in with the "generic:" prefix) stands in for a real site module
    return f"generic:{server}/page/gallery"


def test_gallery_engine_downloads_all_images(settings, gallery_page):
    item = DownloadItem(url=gallery_page, kind="gallery")
    eng = GalleryDownloader(item, settings)
    folder = eng.run()
    files = sorted(os.listdir(folder))
    assert len(eng.files) == 3 and all(f.endswith(".png") for f in files)
    assert Path(folder).is_relative_to(Path(settings.download_dir) / "Images")
    assert item.note == "3 files" and item.downloaded == sum(len(png(i)) for i in range(1, 4))
    # run again = resume: nothing downloaded twice, still reports the files
    item2 = DownloadItem(url=gallery_page, kind="gallery")
    eng2 = GalleryDownloader(item2, settings)
    assert eng2.run() == folder and len(eng2.files) == 3


def test_gallery_through_manager_and_delete(settings, tmp_path, gallery_page):
    m = DownloadManager(settings, Database(tmp_path / "g.db"))
    it = m.add(gallery_page, kind="gallery")
    wait([it])
    assert it.status == Status.COMPLETED.value, it.error
    assert it.category == "Images" and len(it.output_files) == 3
    assert all(os.path.exists(f) for f in it.output_files)
    m.remove(it.id, delete_file=True)
    end = time.time() + 5
    while time.time() < end and m.get(it.id):
        time.sleep(0.05)
    assert not any(os.path.exists(f) for f in it.output_files)
    assert os.path.isdir(settings.download_dir)                    # never deletes the base folder
    assert os.path.isdir(os.path.join(settings.download_dir, "Images"))
    m.shutdown()


# ----------------------------------------------------------------------- torrents
lt = pytest.importorskip("libtorrent")


@pytest.fixture()
def tsettings(settings):
    from udp.engine.torrent_engine import TorrentSession
    TorrentSession.reset()
    settings._torrent_test_mode = True
    settings.torrent_choose_files = False     # (Phase 51: these tests fetch every file; test_phase51 asks)
    yield settings
    TorrentSession.reset()


def make_torrent(folder: Path, name: str, files: dict[str, bytes], web_seed: str | None = None) -> bytes:
    root = folder / name
    if len(files) == 1 and name in files:
        root.parent.mkdir(parents=True, exist_ok=True)
        root.write_bytes(files[name])
    else:
        for rel, data in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
    fs = lt.file_storage()
    lt.add_files(fs, str(root))
    ct = lt.create_torrent(fs, 256 * 1024)
    if web_seed:
        ct.add_url_seed(web_seed)
    lt.set_piece_hashes(ct, str(folder))
    return lt.bencode(ct.generate())


def test_torrent_file_link_with_web_seed(server, tsettings, tmp_path):
    data = data_for(3 * 1024 * 1024 + 77)
    Handler.static["/ws/ubuntu-mini.iso"] = (data, "application/octet-stream")
    tor = make_torrent(tmp_path / "src", "ubuntu-mini.iso", {"ubuntu-mini.iso": data}, f"{server}/ws/")
    Handler.static["/t/ubuntu-mini.iso.torrent"] = (tor, "application/x-bittorrent")
    m = DownloadManager(tsettings, Database(tmp_path / "t.db"))
    it = m.add(f"{server}/t/ubuntu-mini.iso.torrent")
    assert it.kind == "torrent" and it.category == "Torrents"
    wait([it])
    assert it.status == Status.COMPLETED.value, it.error
    assert it.filename == "ubuntu-mini.iso" and Path(it.save_dir).name == "Torrents"
    assert hashlib.sha256(Path(it.path).read_bytes()).digest() == hashlib.sha256(data).digest()
    m.shutdown()


def _seeder(folder: Path, tor: bytes):
    ses = lt.session({"listen_interfaces": "127.0.0.1:0", "enable_dht": False, "enable_lsd": False,
                      "enable_upnp": False, "enable_natpmp": False,
                      "allow_multiple_connections_per_ip": True})
    atp = lt.add_torrent_params()
    atp.ti = lt.torrent_info(lt.bdecode(tor))
    atp.save_path = str(folder)
    atp.flags |= lt.torrent_flags.seed_mode
    h = ses.add_torrent(atp)
    end = time.time() + 10
    while time.time() < end and not ses.listen_port():
        time.sleep(0.1)
    return ses, h, ses.listen_port(), atp.ti


def test_magnet_multi_file_pause_resume_and_delete(tsettings, tmp_path):
    files = {"Book/chapter1.pdf": data_for(1_500_000), "Book/chapter2.epub": data_for(900_000),
             "Book/cover.jpg": data_for(120_000)}
    tor = make_torrent(tmp_path / "seed", "Book", {k.split("/", 1)[1]: v for k, v in files.items()})
    ses, h, port, ti = _seeder(tmp_path / "seed", tor)
    magnet = lt.make_magnet_uri(ti) + f"&x.pe=127.0.0.1:{port}"
    m = DownloadManager(tsettings, Database(tmp_path / "m.db"))
    tsettings.speed_limit_kbps = 400                      # slow enough to pause half-way
    m.set_speed_limit(400)
    it = m.add(magnet)
    assert it.kind == "torrent"
    end = time.time() + 40
    while time.time() < end and it.downloaded < 400_000:
        time.sleep(0.1)
    assert it.downloaded >= 400_000, it.note
    m.pause(it.id)
    end = time.time() + 10
    while time.time() < end and it.status != Status.PAUSED.value:
        time.sleep(0.1)
    assert it.status == Status.PAUSED.value
    m.set_speed_limit(0)
    m.start(it.id)
    wait([it], 90)
    assert it.status == Status.COMPLETED.value, it.error
    assert it.filename == "Book" and os.path.isdir(it.path)
    for rel, data in files.items():
        assert Path(it.save_dir, rel).read_bytes() == data
    m.remove(it.id, delete_file=True)
    end = time.time() + 5
    while time.time() < end and os.path.exists(it.path):
        time.sleep(0.05)
    assert not os.path.exists(it.path) and os.path.isdir(it.save_dir)
    m.shutdown()
    del ses


def test_bad_torrent_link_fails_clearly(server, tsettings, tmp_path):
    Handler.pages["/page/fake.torrent"] = "<html>not a torrent</html>"
    m = DownloadManager(tsettings, Database(tmp_path / "b.db"))
    it = m.add(f"{server}/page/fake.torrent")
    wait([it])
    assert it.status == Status.FAILED.value and "valid .torrent" in it.error
    m.shutdown()


def test_torrent_play_while_downloading(tsettings, tmp_path):
    """'Play while downloading' switches the torrent to in-order pieces: the start of the video
    is on disk (and playable) long before the end."""
    movie = data_for(6 * 1024 * 1024)
    files = {"Film/Film.2024.1080p.mkv": movie, "Film/sample.txt": data_for(1000)}
    tor = make_torrent(tmp_path / "seed", "Film", {k.split("/", 1)[1]: v for k, v in files.items()})
    ses, h, port, ti = _seeder(tmp_path / "seed", tor)
    magnet = lt.make_magnet_uri(ti) + f"&x.pe=127.0.0.1:{port}"
    m = DownloadManager(tsettings, Database(tmp_path / "p.db"))
    m.set_speed_limit(600)
    it = m.add(magnet)
    end = time.time() + 30
    while time.time() < end and not it.preview_path:
        time.sleep(0.1)
    assert it.preview_path.endswith("Film.2024.1080p.mkv")
    h = m.jobs[it.id].engine.handle
    seq = lt.torrent_flags.sequential_download
    assert not h.flags() & seq                           # normal (rarest-first) until someone plays it
    m.playable_path(it.id)                               # the Player asks -> pieces in order
    assert it.stream
    end = time.time() + 10
    while time.time() < end and not h.flags() & seq:
        time.sleep(0.1)
    assert h.flags() & seq
    # pieces come in order (they may finish a moment apart and sit in memory briefly): the start of the
    # film is on disk – playable – while the rest is still downloading
    end = time.time() + 20
    part = b""
    while time.time() < end:
        part = Path(it.preview_path).read_bytes()[:1_000_000]
        if part == movie[:1_000_000]:
            break
        time.sleep(0.2)
    assert part == movie[:1_000_000]
    assert it.status != Status.COMPLETED.value           # …before the download has finished
    assert m.playable_path(it.id) == it.preview_path
    m.set_speed_limit(0)
    wait([it], 60)
    assert it.status == Status.COMPLETED.value and Path(it.preview_path).read_bytes() == movie
    m.shutdown()
    del ses


def test_playable_path_for_direct_downloads(server, settings, tmp_path):
    from udp.models import DownloadItem
    m = DownloadManager(settings, Database(tmp_path / "d.db"))
    it = m.add(f"{server}/pw/video.mp4?size=30000000&delay=0.05")
    end = time.time() + 20
    while time.time() < end and it.downloaded < 500_000:
        time.sleep(0.1)
    p = m.playable_path(it.id)
    assert p.endswith(".udpart") and os.path.getsize(p) > 0
    m.pause(it.id)
    media = DownloadItem(url="https://x.test/v", kind="media", part_path=str(tmp_path / "Clip.mp4"))
    (tmp_path / "Clip.f137.mp4.part").write_bytes(b"x" * 5000)
    (tmp_path / "Clip.f140.m4a.part").write_bytes(b"x" * 100)
    m.items[media.id] = media
    assert m.playable_path(media.id).endswith("Clip.f137.mp4.part")
    m.shutdown()
