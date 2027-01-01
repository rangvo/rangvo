"""Phase 134 (26 Dec 2026): the self-healing downloader, steps 4 and 5 of PHASE126_SELF_HEALING_CARD.md, and what IDM /
JDownloader still did better.

1. A server that allows fewer connections than we open never fails the download (IDM: set by hand per server).
2. The same file on several hosts: the next address takes over and continues, after a look that it IS the same file.
3. "Get the new link from the page": the browser's next download of that file continues the expired one.
4. yt-dlp repairs itself: a newer build in a process of its own, one retry, kept only when it helped.
5. The stream the browser saw, with the headers the player used."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from udp.db import Database
from udp.engine import http_engine as he
from udp.engine import media_engine as me
from udp.engine.http_engine import DownloadError, HttpDownloader
from udp.manager import DownloadManager
from udp.models import DownloadItem, Kind

ROOT = Path(__file__).resolve().parents[1]
MB = 1024 * 1024


def _sha(b) -> str:
    return hashlib.sha256(b).hexdigest()


# ------------------------------------------------------------------ a server with the habits of real file hosts
class _Host:
    """One file host: a limit on simultaneous connections, links that expire, headers it insists on."""

    def __init__(self, files: dict[str, bytes]):
        self.files, self.limit, self.code = files, 99, 403
        self.live = self.most = self.refused = 0
        self.dead: set[str] = set()               # links that have expired (403)
        self.need: dict[str, dict] = {}           # path -> headers it insists on
        self.seen: list[tuple[str, dict]] = []
        self.pace, self.expire_after = 0.004, {}  # path -> bytes, then the link is dead
        self.lock = threading.Lock()
        host = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _no(self, code):
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                path = self.path.split("?")[0]
                with host.lock:
                    host.seen.append((path, {k.lower(): v for k, v in self.headers.items()}))
                    host.live += 1
                    host.most = max(host.most, host.live)
                    over = host.live > host.limit
                    host.refused += over
                try:
                    if over:
                        return self._no(host.code)
                    if path in host.dead or any(self.headers.get(k) != v
                                                for k, v in host.need.get(path, {}).items()):
                        return self._no(403)
                    if path not in host.files:
                        return self._no(404)
                    data = host.files[path]
                    a, b, rng = 0, len(data) - 1, self.headers.get("Range")
                    if rng:
                        x, y = rng.split("=")[1].split("-")
                        a, b = int(x), min(int(y) if y else b, b)
                        if a >= len(data):
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{len(data)}")
                            self.send_header("Content-Length", "0")
                            return self.end_headers()
                    self.send_response(206 if rng else 200)
                    if rng:
                        self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
                    ext = path.rsplit(".", 1)[-1]
                    self.send_header("Content-Type", {"m3u8": "application/vnd.apple.mpegurl", "ts": "video/mp2t",
                                                      "mp4": "video/mp4", "html": "text/html"}.get(
                                                          ext, "text/html" if data[:6] == b"<html>" else
                                                          "application/octet-stream"))
                    self.send_header("Content-Length", str(b - a + 1))
                    self.end_headers()
                    for i in range(a, b + 1, 65536):
                        if path in host.dead:
                            self.close_connection = True
                            return
                        piece = data[i:min(i + 65536, b + 1)]
                        self.wfile.write(piece)
                        if path in host.expire_after:
                            with host.lock:
                                host.expire_after[path] -= len(piece)
                                if host.expire_after[path] <= 0:
                                    host.dead.add(path)
                        time.sleep(host.pace)
                except OSError:
                    self.close_connection = True
                finally:
                    with host.lock:
                        host.live -= 1

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.httpd.handle_error = lambda *a: None
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()


@pytest.fixture()
def host():
    made = []

    def make(files):
        made.append(_Host(files))
        return made[-1]
    he.HOST_LIMITS.clear()
    yield make
    he.HOST_LIMITS.clear()
    for h in made:
        h.close()


@pytest.fixture()
def manager(settings, tmp_path):
    settings.connections, settings.max_retries = 4, 1
    m = DownloadManager(settings, Database(tmp_path / "t.db"))
    yield m
    m.shutdown()


def _until(cond, seconds=30.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _settled(m, item, seconds=40.0):
    assert _until(lambda: item.status in ("completed", "failed", "paused") and item.id not in m.jobs, seconds), \
        f"still {item.status}: {item.error}"
    return item


# ================================================================== 1. servers that limit connections
@pytest.mark.parametrize("code", [403, 429, 503, 509])
def test_a_server_that_allows_two_connections_never_fails_the_download(host, settings, code):
    data = os.urandom(12 * MB)
    h = host({"/film.bin": data})
    h.limit, h.code = 2, code
    settings.connections, settings.max_retries = 8, 2
    item = DownloadItem(url=h.base + "/film.bin")
    path = HttpDownloader(item, settings).run()
    assert _sha(Path(path).read_bytes()) == _sha(data)
    assert h.refused >= 1                                     # (it really refused some)


def test_the_limit_is_remembered_for_the_next_file_of_that_server(host, settings):
    data = os.urandom(12 * MB)
    h = host({"/a.bin": data, "/b.bin": data})
    h.limit = 2
    settings.connections = 8
    HttpDownloader(DownloadItem(url=h.base + "/a.bin"), settings).run()
    time.sleep(0.3)
    h.refused = h.most = 0
    HttpDownloader(DownloadItem(url=h.base + "/b.bin"), settings).run()
    assert h.refused == 0 and h.most <= 2


def test_connections_chosen_by_hand_are_still_tried(host, settings):
    h = host({"/a.bin": os.urandom(12 * MB)})
    he.HOST_LIMITS[h.base.split("//")[1]] = (1, time.monotonic())
    settings.connections = 8
    HttpDownloader(DownloadItem(url=h.base + "/a.bin", connections=4), settings).run()
    assert h.most > 1


def test_an_expired_link_still_says_so_quickly_and_keeps_what_arrived(host, settings):
    h = host({"/film.bin": os.urandom(12 * MB)})
    h.expire_after["/film.bin"] = 5 * MB
    settings.connections, settings.max_retries = 4, 2
    item = DownloadItem(url=h.base + "/film.bin")
    t = time.monotonic()
    with pytest.raises(DownloadError, match="403"):
        HttpDownloader(item, settings).run()
    assert time.monotonic() - t < 15
    assert item.downloaded >= 4 * MB and os.path.exists(item.part_path) and item.segments
    assert not he.HOST_LIMITS                                 # (an expired link teaches nothing about the server)


# ================================================================== 2. the same file on several hosts
def _part_way(host_, name, settings, after=5 * MB):
    """A download stopped by an expired link: (item, bytes that arrived)."""
    host_.expire_after[name] = after
    item = DownloadItem(url=host_.base + name)
    with pytest.raises(DownloadError):
        HttpDownloader(item, settings).run()
    return item


def test_the_next_mirror_takes_over_and_continues(host, manager):
    data = os.urandom(12 * MB)
    one, two = host({"/film.bin": data}), host({"/other/film.bin": data})
    one.expire_after["/film.bin"] = 5 * MB
    it = manager.add(one.base + "/film.bin", mirrors=[two.base + "/other/film.bin"])
    _settled(manager, it)
    assert it.status == "completed", it.error
    assert _sha(Path(it.path).read_bytes()) == _sha(data)
    sent = sum(int(x[1]["range"].split("=")[1].split("-")[1]) - int(x[1]["range"].split("=")[1].split("-")[0]) + 1
               for x in two.seen if "range" in x[1])
    assert sent < len(data)                                    # (continued – not from the beginning)


def test_a_mirror_with_another_file_is_never_mixed_in(host, manager):
    """Same size, other bytes: joined together it would be a broken file that looks finished."""
    data, other = os.urandom(12 * MB), os.urandom(12 * MB)
    one, bad, good = host({"/f.bin": data}), host({"/f.bin": other}), host({"/f.bin": data})
    one.expire_after["/f.bin"] = 5 * MB
    it = manager.add(one.base + "/f.bin", mirrors=[bad.base + "/f.bin", good.base + "/f.bin"])
    _settled(manager, it)
    assert it.status == "completed", it.error
    assert _sha(Path(it.path).read_bytes()) == _sha(data)


def test_when_every_mirror_fails_the_first_error_is_kept(host, manager):
    one, two = host({}), host({})
    it = manager.add(one.base + "/f.bin", mirrors=[two.base + "/f.bin"])
    _settled(manager, it)
    assert it.status == "failed" and "404" in it.error and "1 other address" in it.error
    assert it.url == one.base + "/f.bin"                       # (the address you gave stays)


def test_mirrors_survive_a_restart_and_old_entries_have_none(tmp_path):
    db = Database(tmp_path / "x.db")
    db.save(DownloadItem(url="https://a.example/f.zip", mirrors=["https://b.example/f.zip"]))
    assert db.load_all()[0].mirrors == ["https://b.example/f.zip"]
    assert DownloadItem.from_dict({"url": "https://a.example/f.zip"}).mirrors == []


# ================================================================== 3. the new link from the page
def test_the_browsers_next_download_continues_the_expired_one(host, manager):
    data = os.urandom(12 * MB)
    h = host({"/old/film.bin": data, "/new/film.bin": data})
    h.expire_after["/old/film.bin"] = 5 * MB
    it = manager.add(h.base + "/old/film.bin", referer=h.base + "/page.html")
    _settled(manager, it)
    assert it.status == "failed"
    had = it.downloaded
    assert manager.wait_for_link(it.id) == h.base + "/page.html"     # (the page to open)
    assert it.waiting_link and it.status == "paused"
    back = []
    assert manager.offer_link({"urls": [h.base + "/new/film.bin"], "referer": h.base + "/page.html",
                               "cookies": "a=1", "cookie_url": h.base + "/new/film.bin"}, back.append)
    assert _until(lambda: it.status == "completed"), it.error
    assert _sha(Path(it.path).read_bytes()) == _sha(data) and had >= 4 * MB
    assert not back and not it.waiting_link


def test_another_file_downloaded_meanwhile_is_not_swallowed(host, manager):
    data = os.urandom(12 * MB)
    h = host({"/film.bin": data, "/invoice.pdf": os.urandom(30_000)})
    h.expire_after["/film.bin"] = 5 * MB
    it = manager.add(h.base + "/film.bin", referer=h.base + "/page.html")
    _settled(manager, it)
    manager.wait_for_link(it.id)
    segs, back = [dict(s) for s in it.segments], []
    req = {"urls": [h.base + "/invoice.pdf"], "referer": h.base + "/page.html"}
    assert manager.offer_link(req, back.append)
    assert _until(lambda: back)
    assert back == [req]                                       # (goes on to the usual "Add download")
    assert it.waiting_link and it.segments == segs             # (still waiting, nothing lost)


def test_nothing_is_taken_when_nobody_waits_and_waiting_ends_by_itself(host, manager):
    h = host({"/f.bin": b"x" * 1000})
    assert not manager.offer_link({"urls": [h.base + "/f.bin"]}, lambda r: None)
    it = manager.add(h.base + "/f.bin", start_now=False)
    manager.wait_for_link(it.id)
    manager.WAIT_LINK_S = -1
    manager.wait_for_link(it.id)
    assert not manager.offer_link({"urls": [h.base + "/f.bin"]}, lambda r: None)
    assert not it.waiting_link


def test_starting_or_removing_the_download_stops_the_waiting(host, manager):
    h = host({"/f.bin": b"x" * 1000})
    it = manager.add(h.base + "/f.bin", start_now=False)
    manager.wait_for_link(it.id)
    manager.start(it.id)
    _settled(manager, it)
    assert it.status == "completed" and not it.waiting_link
    assert not manager.offer_link({"urls": [h.base + "/f.bin"]}, lambda r: None)


def test_a_file_hosts_waiting_page_is_left_to_the_person(host, manager):
    """A page with a countdown or an "are you a person?" check: Rangvo doesn't answer it. The person does, in their own
    browser; the file that then starts there is taken over."""
    data = os.urandom(300_000)
    page = ("<html><head><title>Just a moment...</title></head><body>Verify you are human<div class='cf-turnstile'>"
            "</div></body></html>").encode()
    h = host({"/file/abc": page, "/dl/token/film.bin": data})
    it = manager.add(h.base + "/file/abc", kind=Kind.HTTP.value)
    _settled(manager, it)
    assert it.status == "failed" and "person" in it.error      # (no browser linked here: it can only say so)
    assert manager.wait_for_link(it.id) == h.base + "/file/abc"
    assert manager.offer_link({"urls": [h.base + "/dl/token/film.bin"], "filename": "film.bin",
                               "referer": h.base + "/file/abc"}, lambda r: None)
    assert _until(lambda: it.status == "completed"), it.error
    assert _sha(Path(it.path).read_bytes()) == _sha(data) and it.filename == "film.bin"


def test_a_running_download_can_wait_for_a_new_link_too(host, manager):
    data = os.urandom(12 * MB)
    h = host({"/slow.bin": data, "/fast.bin": data})
    h.pace = 0.05
    it = manager.add(h.base + "/slow.bin")
    assert _until(lambda: it.downloaded > 3 * MB)
    manager.wait_for_link(it.id)
    _settled(manager, it)
    assert it.status == "paused" and it.waiting_link
    h.pace = 0
    assert manager.offer_link({"urls": [h.base + "/fast.bin"]}, lambda r: None)
    assert _until(lambda: it.status == "completed"), it.error
    assert _sha(Path(it.path).read_bytes()) == _sha(data)


def test_a_download_from_another_site_is_not_taken_for_a_waiting_page(manager):
    it = manager.add("https://files.example/file/abc", start_now=False)
    manager.wait_for_link(it.id)
    assert not manager.offer_link({"urls": ["https://bank.example/statement.pdf"],
                                   "referer": "https://bank.example/"}, lambda r: None)
    assert it.waiting_link


def test_the_browser_message_reaches_the_waiting_download_not_the_add_window(host, manager, settings):
    from udp.server import LocalServer
    data = os.urandom(12 * MB)
    h = host({"/old.bin": data, "/new.bin": data})
    h.expire_after["/old.bin"] = 5 * MB
    it = manager.add(h.base + "/old.bin", referer=h.base + "/p.html")
    _settled(manager, it)
    asked = []
    srv = LocalServer(0, manager=manager, on_add=asked.append, settings=settings)
    manager.wait_for_link(it.id)
    msg = {"cmd": "add", "url": h.base + "/new.bin", "referer": h.base + "/p.html", "ask": True}
    assert srv.handle(msg)["ok"]
    assert _until(lambda: it.status == "completed"), it.error
    assert not asked
    assert srv.handle(msg)["ok"] and len(asked) == 1           # (nobody waits any more: the usual way)


# ================================================================== 4. yt-dlp repairs itself
from udp import doctor, heal  # noqa: E402

BROKEN = "ERROR: [facebook] 123: Cannot parse data; please report this issue on  https://github.com/yt-dlp/yt-dlp/issues"
_ZIP: dict = {}


def _newer_ytdlp(version="2099.01.01", spoil="") -> bytes:
    """The installed yt-dlp as a release file with a newer version number (the real program, run for real)."""
    key = (version, spoil)
    if key not in _ZIP:
        import yt_dlp
        root = Path(yt_dlp.__file__).parent
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in root.rglob("*.py"):
                name = "yt_dlp/" + f.relative_to(root).as_posix()
                text = f.read_text(encoding="utf-8")
                if name == "yt_dlp/version.py":
                    text = text.replace(f"__version__ = '{yt_dlp.version.__version__}'", f"__version__ = '{version}'")
                    assert version in text
                if name == "yt_dlp/YoutubeDL.py" and spoil:
                    text = text.replace("    def extract_info(self, url,", f"    def extract_info(self, *a, **k):\n"
                                        f"        raise Exception({spoil!r})\n\n    def _old_extract(self, url,", 1)
                    assert spoil in text
                z.writestr(name, text)
        _ZIP[key] = buf.getvalue()
    return _ZIP[key]


@pytest.fixture()
def repair(server, sample_video, settings, monkeypatch):
    """A video page whose reader inside the app is broken, and a place that publishes a newer yt-dlp."""
    from .conftest import Handler
    Handler.static["/media/p134.mp4"] = (sample_video.read_bytes(), "video/mp4")
    Handler.pages["/page/p134"] = ('<html><head><title>Repair Clip</title></head><body><video controls>'
                                   '<source src="/media/p134.mp4" type="video/mp4"></video></body></html>')

    class R:
        url, asked, error = f"{server}/page/p134", [], BROKEN

        def publish(self, data: bytes, sums: str | None = None):
            self.files = {"yt-dlp": data, "SHA2-256SUMS": (sums or f"{_sha(data)}  yt-dlp\n").encode()}

        def get(self, name):
            self.asked.append(name)
            if self.files is None:
                raise OSError("offline")
            return self.files[name]
    r = R()
    r.asked, r.files = [], None
    monkeypatch.setattr(heal, "_get", r.get)
    monkeypatch.setattr(me, "_dedicated", lambda u: True)

    def broken(self, opts, url):
        raise Exception(r.error)
    monkeypatch.setattr(me.MediaDownloader, "_attempt", broken)
    return r


def _media(url, settings, **k):
    item = DownloadItem(url=url, kind=Kind.MEDIA.value, **k)
    return item, me.MediaDownloader(item, settings)


def test_a_changed_site_is_repaired_and_the_download_completes(repair, settings):
    repair.publish(_newer_ytdlp())
    item, dl = _media(repair.url, settings)
    path = dl.run()
    assert os.path.getsize(path) > 10_000 and Path(path).name == "Repair Clip.mp4"
    assert item.size == item.downloaded == os.path.getsize(path) and item.media_title == "Repair Clip"
    st = heal.state()
    assert st["version"] == "2099.01.01" and st["sites"] == ["127.0.0.1"]
    import yt_dlp
    assert yt_dlp.version.__version__ != "2099.01.01"          # (the app's own copy was not touched – no restart)


def test_the_next_video_of_that_site_uses_the_repaired_reader_at_once(repair, settings):
    repair.publish(_newer_ytdlp())
    _media(repair.url, settings)[1].run()
    repair.asked.clear()
    seen = []

    def count(self, opts, url):
        seen.append(url)
        raise Exception(BROKEN)
    me.MediaDownloader._attempt = count                        # (monkeypatch puts the real one back)
    item, dl = _media(repair.url, settings, filename="Again.mp4", filename_locked=True)
    assert Path(dl.run()).name == "Again.mp4"
    assert repair.asked == [] and seen == []


def test_a_repair_that_does_not_help_is_rolled_back_and_not_tried_again_for_12_hours(repair, settings):
    repair.publish(_newer_ytdlp(spoil="Unable to extract video data"))
    item, dl = _media(repair.url, settings)
    with pytest.raises(DownloadError) as e:
        dl.run()
    line = str(e.value)
    assert "newest yt-dlp" in line and "\n" not in line and len(line) <= doctor.MAX_LINE
    assert not heal.zip_path().exists() and not heal.state().get("sites")
    repair.asked.clear()
    with pytest.raises(DownloadError):
        _media(repair.url, settings)[1].run()
    assert repair.asked == []                                  # (at most one look per 12 hours)
    st = heal.state()
    st["tried"] -= heal.EVERY_S + 1
    heal._write(st)
    with pytest.raises(DownloadError):
        _media(repair.url, settings)[1].run()
    assert repair.asked


def test_a_download_that_does_not_match_its_checksum_is_never_run(repair, settings):
    repair.publish(_newer_ytdlp(), sums="0" * 64 + "  yt-dlp\n")
    ran = []
    real, heal_popen = heal.subprocess.Popen, heal.subprocess
    try:
        heal_popen.Popen = lambda *a, **k: ran.append(a) or real(*a, **k)
        with pytest.raises(DownloadError):
            _media(repair.url, settings)[1].run()
    finally:
        heal_popen.Popen = real
    assert not ran and not heal.zip_path().exists()


def test_a_copy_changed_on_disk_is_not_run(repair, settings):
    repair.publish(_newer_ytdlp())
    _media(repair.url, settings)[1].run()
    with open(heal.zip_path(), "ab") as f:
        f.write(b"changed")
    assert not heal.ready() and not heal.knows(repair.url)


def test_an_older_or_the_same_build_is_not_a_repair(repair, settings):
    repair.publish(_newer_ytdlp(version="2020.01.01"))
    with pytest.raises(DownloadError):
        _media(repair.url, settings)[1].run()
    assert not heal.zip_path().exists()


def test_offline_is_not_counted_as_the_try_of_the_day(repair, settings):
    with pytest.raises(DownloadError):
        _media(repair.url, settings)[1].run()
    assert repair.asked and not heal.state().get("tried")


@pytest.mark.parametrize("error", ["Private video. Sign in if you've been granted access",
                                   "This video is DRM protected", "HTTP Error 404: Not Found",
                                   "HTTP Error 429: Too Many Requests"])
def test_only_a_changed_site_starts_a_repair(repair, settings, error):
    repair.publish(_newer_ytdlp())
    repair.error = error
    with pytest.raises(DownloadError):
        _media(repair.url, settings)[1].run()
    assert repair.asked == []


def test_only_when_i_ask_means_no_repair_and_unknown_sites_get_none(repair, settings, monkeypatch):
    repair.publish(_newer_ytdlp())
    settings.engine_updates = "manual"
    with pytest.raises(DownloadError):
        _media(repair.url, settings)[1].run()
    settings.engine_updates = "notify"
    monkeypatch.setattr(me, "_dedicated", lambda u: False)
    with pytest.raises(DownloadError):
        _media(repair.url, settings)[1].run()
    assert repair.asked == []


def test_pause_stops_the_repaired_reader(repair, settings):
    from udp.engine.http_engine import DownloadStopped
    repair.publish(_newer_ytdlp())
    settings.speed_limit_kbps = 0
    item, dl = _media(repair.url, settings, speed_limit_kbps=4)
    threading.Thread(target=lambda: (_until(lambda: item.downloaded > 0, 60), dl.stop_event.set()), daemon=True).start()
    t = time.monotonic()
    with pytest.raises(DownloadStopped):
        dl.run()
    assert time.monotonic() - t < 45 and heal._RUNNING == 0


def test_logins_reach_the_repaired_reader_but_not_its_job_file(repair, settings, monkeypatch):
    from .conftest import Handler
    repair.publish(_newer_ytdlp())
    jobs = []
    real = heal._write_job
    monkeypatch.setattr(heal, "_write_job", lambda job: jobs.append(json.dumps(job)) or real(job))
    Handler.requests.clear()
    settings.gemini_api_key = "secret-key"
    _media(repair.url, settings, cookies="sid=mine", cookie_url=repair.url)[1].run()
    assert any("sid=mine" in (r["cookie"] or "") for r in Handler.requests if r["path"] == "/page/p134")
    assert jobs and all("sid=mine" not in j and "secret-key" not in j for j in jobs)


def test_the_link_grabber_is_repaired_too(repair, settings, monkeypatch):
    import yt_dlp
    repair.publish(_newer_ytdlp())
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", lambda *a, **k: (_ for _ in ()).throw(Exception(BROKEN)))
    info = me.get_info(repair.url, settings)
    assert info.title.startswith("Repair Clip") and heal.state()["sites"] == ["127.0.0.1"]


def test_the_features_page_says_which_sites_use_the_repair(repair, settings):
    from udp import engines
    repair.publish(_newer_ytdlp())
    _media(repair.url, settings)[1].run()
    assert "2099.01.01" in engines.status("ytdlp").note and "127.0.0.1" in engines.status("ytdlp").note


def test_a_repaired_reader_that_breaks_later_is_replaced_by_the_next_build(repair, settings):
    repair.publish(_newer_ytdlp())
    _media(repair.url, settings)[1].run()
    heal.zip_path().write_bytes(_newer_ytdlp(version="2099.02.02", spoil="Unable to extract video data"))
    st = heal.state()                                          # (the site changed again: this build can't read it now)
    heal._write({**st, "version": "2099.02.02", "sha256": _sha(heal.zip_path().read_bytes()), "tried": 0})
    repair.publish(_newer_ytdlp(version="2099.03.03"))
    item, dl = _media(repair.url, settings, filename="Later.mp4", filename_locked=True)
    assert Path(dl.run()).name == "Later.mp4"
    assert heal.state()["version"] == "2099.03.03" and heal.state()["sites"] == ["127.0.0.1"]


# ================================================================== 5. the stream the browser's player loaded
from udp import streams  # noqa: E402


@pytest.fixture(scope="session")
def hls(sample_video, tmp_path_factory):
    """A real HLS video: {file name: bytes} – a master playlist, one quality, its pieces."""
    import subprocess
    from udp.tools import ffmpeg_exe
    d = tmp_path_factory.mktemp("hls")
    subprocess.run([ffmpeg_exe(), "-v", "error", "-i", str(sample_video), "-c", "copy", "-hls_time", "1",
                    "-hls_playlist_type", "vod", str(d / "v360.m3u8")], check=True)
    files = {f.name: f.read_bytes() for f in d.iterdir()}
    files["master.m3u8"] = (b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\nv360.m3u8\n")
    return files


@pytest.fixture()
def player(host, hls, monkeypatch):
    """A page yt-dlp can't read; its player (an embedded frame) loads a stream that only answers the player."""
    page = b"<html><head><title>x</title></head><body><script src='player.js'></script></body></html>"
    h = host({"/watch/1": page, **{f"/cdn/{k}": v for k, v in hls.items()}})
    h.sent = {"Referer": "https://embed.example/e/1", "Origin": "https://embed.example"}
    for k in hls:
        h.need[f"/cdn/{k}"] = h.sent

    def seen(name="master.m3u8", **k):
        return {"url": f"{h.base}/cdn/{name}", "type": "HLS stream", "size": 0, "referer": h.sent["Referer"],
                "origin": h.sent["Origin"], "title": "My film: part 1", **k}
    h.stream = seen
    return h


def test_the_stream_the_browser_saw_is_used_when_the_page_cannot_be_read(player, manager):
    it = manager.add(player.base + "/watch/1", kind=Kind.MEDIA.value,
                     streams=[player.stream("v360.m3u8"), player.stream()])     # (master + its own quality = one video)
    _settled(manager, it)
    assert it.status == "completed", it.error
    assert it.filename == "My film_ part 1.mp4" or it.filename.startswith("My film")
    assert os.path.getsize(it.path) > 10_000
    assert it.page_url == player.base + "/watch/1"
    assert it.streams == []                                      # (finished: the short-lived links aren't kept)


def test_without_the_players_headers_the_same_stream_is_refused(player, manager):
    it = manager.add(player.base + "/cdn/master.m3u8", kind=Kind.MEDIA.value)
    _settled(manager, it)
    assert it.status == "failed"


def test_the_browser_is_asked_when_the_link_came_without_streams(player, manager):
    asked = []
    manager.stream_source = lambda url: asked.append(url) or [player.stream()]
    it = manager.add(player.base + "/watch/1", kind=Kind.MEDIA.value)
    _settled(manager, it)
    assert it.status == "completed", it.error
    assert asked == [player.base + "/watch/1"]


def test_a_page_added_as_a_plain_link_gets_the_stream_too_after_all_other_ways(player, manager):
    manager.stream_source = lambda url: [player.stream()]
    it = manager.add(player.base + "/watch/1", kind=Kind.HTTP.value)
    _settled(manager, it)
    assert it.status == "completed", it.error


def test_several_videos_on_the_page_are_a_question_not_a_guess(player, manager):
    other = {**player.stream(), "url": player.base + "/ad/preroll.mp4", "type": "video/mp4", "size": 900_000}
    it = manager.add(player.base + "/watch/1", kind=Kind.MEDIA.value, streams=[player.stream(), other])
    _settled(manager, it)
    assert it.status == "failed" and "2 videos" in it.error and "right-click" in it.error.lower()
    assert it.url == player.base + "/watch/1" and len(it.streams) == 2
    manager.use_stream(it.id, next(s for s in it.streams if "master" in s["url"]))
    _settled(manager, it)
    assert it.status == "completed", it.error


def test_a_plain_video_file_the_player_loaded_comes_through_the_fast_engine(host, manager, sample_video):
    data = sample_video.read_bytes()
    h = host({"/watch/2": b"<html><body>player</body></html>", "/cdn/clip.mp4": data})
    h.need["/cdn/clip.mp4"] = {"Referer": "https://embed.example/e/2"}
    it = manager.add(h.base + "/watch/2", kind=Kind.MEDIA.value, streams=[
        {"url": h.base + "/cdn/clip.mp4", "type": "video/mp4", "size": len(data), "title": "Clip two",
         "referer": "https://embed.example/e/2"}])
    _settled(manager, it)
    assert it.status == "completed", it.error
    assert it.filename == "Clip two.mp4" and Path(it.path).read_bytes() == data and it.kind == Kind.HTTP.value


def test_protected_video_is_never_taken_from_the_browser(player, manager, monkeypatch):
    def drm(self, opts, url):
        raise Exception("This video is DRM protected")
    monkeypatch.setattr(me.MediaDownloader, "_attempt", drm)
    asked = []
    manager.stream_source = lambda url: asked.append(url) or [player.stream()]
    it = manager.add(player.base + "/watch/1", kind=Kind.MEDIA.value, streams=[player.stream()])
    _settled(manager, it)
    assert it.status == "failed" and "DRM" in it.error and not asked
    assert not [p for p, _h in player.seen if p.startswith("/cdn/")]


def test_an_encrypted_drm_stream_is_refused_by_its_own_playlist(player, manager):
    player.files["/cdn/master.m3u8"] = (b'#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x",'
                                        b'KEYFORMAT="com.apple.streamingkeydelivery",KEYFORMATVERSIONS="1"\n'
                                        b'#EXTINF:1,\nv3600.ts\n#EXT-X-ENDLIST\n')
    it = manager.add(player.base + "/watch/1", kind=Kind.MEDIA.value, streams=[player.stream()])
    _settled(manager, it)
    assert it.status == "failed"
    assert not [p for p, _h in player.seen if p.endswith(".ts")]


def test_a_link_from_the_phone_never_asks_the_browser(player, manager):
    asked = []
    manager.stream_source = lambda url: asked.append(url) or [player.stream()]
    it = manager.add(player.base + "/watch/1", kind=Kind.MEDIA.value, source="remote")
    _settled(manager, it)
    assert it.status == "failed" and not asked


def test_the_players_headers_go_only_to_the_streams_own_site():
    it = DownloadItem(url="https://cdn.example/a.mp4", stream_headers={"Referer": "https://embed.example/e/1",
                                                                      "Origin": "https://embed.example"})
    assert he.request_headers(it, "https://cdn.example/a.mp4")["Referer"] == "https://embed.example/e/1"
    assert "Origin" not in he.request_headers(it, "https://elsewhere.example/a.mp4")


def test_a_stream_sent_from_the_popup_keeps_its_headers_and_name(player, manager, settings):
    """The popup's own Download button: before, an HLS stream came without the player's headers."""
    from udp.server import LocalServer
    got = []
    srv = LocalServer(0, manager=manager, on_add=got.append, settings=settings)
    srv.handle({"cmd": "add", "url": player.stream()["url"], "kind": "media", "streams": [player.stream()],
                "referer": player.base + "/watch/1"})
    req = got[0]
    it = manager.add(req["urls"][0], kind=req["kind"], streams=req["streams"], referer=req["referer"])
    _settled(manager, it)
    assert it.status == "completed", it.error
    assert it.filename.startswith("My film")


def test_only_clean_stream_entries_are_taken_from_the_browser():
    good = {"url": "https://a.example/x.m3u8", "type": "HLS stream", "size": "12", "referer": "https://b.example/",
            "origin": "https://b.example", "title": "T" * 900, "evil": 1}
    got = streams.clean([good, {"url": "file:///c:/x"}, {"url": "javascript:1"}, "x", None,
                         {"url": "https://a.example/y.mp4", "referer": "x\r\nCookie: a", "origin": 5}, good])
    assert [s["url"] for s in got] == ["https://a.example/x.m3u8", "https://a.example/y.mp4"]
    assert len(got[0]["title"]) <= 300 and "evil" not in got[0]
    assert got[1]["referer"] == "" and got[1]["origin"] == ""
    assert streams.clean("nonsense") == []


def test_the_app_asks_the_extension_through_its_open_line():
    """browser_link -> native host -> extension, with the real host process in between."""
    from udp.browser_link import BrowserLinks

    class Conn:
        def send_bytes(self, b):
            self.req = json.loads(b)

        def poll(self, _t):
            return True

        def recv_bytes(self, _n):
            return json.dumps({"id": self.req["id"], "user_agent": "UA/1", "streams": [
                {"url": "https://a.example/x.m3u8", "type": "HLS stream"}]}).encode()

        def close(self):
            pass
    links, conn = BrowserLinks(), Conn()
    assert links.streams_for("https://p.example/watch") == []
    links.attach(conn, {"browser": "Brave"})
    got = links.streams_for("https://p.example/watch")
    assert conn.req["cmd"] == "streams" and got[0]["url"] == "https://a.example/x.m3u8" and got[0]["user_agent"] == "UA/1"
    src = (ROOT / "udp" / "native_host.py").read_text(encoding="utf-8")
    assert '"streams"' in src


def test_a_finished_or_expired_stream_goes_back_to_its_page(player, manager):
    """Its own link lives for minutes: "Re-download" and a later try read the page again."""
    it = manager.add(player.base + "/watch/1", kind=Kind.MEDIA.value, streams=[player.stream()])
    _settled(manager, it)
    assert it.browser_stream and "/cdn/" in it.url
    manager.stream_source = lambda url: [player.stream()]
    manager.redownload(it.id)
    _settled(manager, it)
    assert it.status == "completed", it.error
    player.dead.add("/cdn/master.m3u8")
    it2 = manager.add(player.base + "/watch/1", kind=Kind.MEDIA.value, streams=[player.stream()], start_now=False)
    manager.use_stream(it2.id, player.stream())
    _settled(manager, it2)
    assert it2.status == "failed" and it2.url == player.base + "/watch/1" and not it2.browser_stream


# ================================================================== the extension in a real browser
class _Site(BaseHTTPRequestHandler):
    """127.0.0.1 = the page; localhost = the embedded player on another site, whose stream answers only that player."""
    protocol_version = "HTTP/1.1"
    log: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        port = self.server.server_address[1]
        me_, code = f"http://localhost:{port}", 200
        if self.path == "/watch":
            body, ctype = (f'<html><head><title>Embedded film</title></head><body><iframe id="p" src="{me_}/embed/7" '
                           f'width="640" height="360"></iframe></body></html>').encode(), "text/html"
        elif self.path == "/embed/7":
            body, ctype = (b'<html><body style="margin:0"><video style="width:640px;height:360px"></video><script>'
                           b'fetch("http://127.0.0.1:' + str(port).encode() + b'/cdn/master.m3u8");'
                           b'</script></body></html>'), "text/html"
        elif self.path == "/cdn/master.m3u8":
            _Site.log.append((self.headers.get("Referer"), self.headers.get("Origin")))
            ok = self.headers.get("Origin") == me_
            body, ctype, code = b"#EXTM3U\n", "application/vnd.apple.mpegurl", 200 if ok else 403
        else:
            body, ctype, code = b"", "text/plain", 404
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_the_extension_notes_the_players_headers_and_works_on_embedded_players(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    from udp.server import LocalServer
    got = []
    api = LocalServer(47123, on_add=got.append, on_grab=got.append)
    if not api.start():
        pytest.skip("port 47123 busy")
    site = ThreadingHTTPServer(("0.0.0.0", 0), _Site)
    site.daemon_threads = True
    threading.Thread(target=site.serve_forever, daemon=True).start()
    port, ext = site.server_address[1], str(ROOT / "browser_extension")
    page_url, embed = f"http://127.0.0.1:{port}/watch", f"http://localhost:{port}/embed/7"
    try:
        with pw.sync_playwright() as p:
            try:
                ctx = p.chromium.launch_persistent_context(
                    str(tmp_path / "profile"), headless=True, channel="chromium",
                    args=[f"--disable-extensions-except={ext}", f"--load-extension={ext}", "--no-proxy-server"])
            except Exception as e:  # noqa: BLE001
                pytest.skip(f"chromium not available: {e}")
            sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
            # (right after it is installed the extension still registers its button: a page opened before that has none)
            assert _until(lambda: sw.evaluate("async () => typeof api === 'function' && "
                                              "(await chrome.scripting.getRegisteredContentScripts()).length"), 15)
            page = ctx.new_page()
            entry = None
            for _ in range(4):                                 # (the first request can race the worker's start)
                page.goto(page_url)
                end = time.time() + 4
                while time.time() < end and not entry:
                    store = sw.evaluate("() => chrome.storage.session.get(null)")
                    entry = next((m for v in store.values() for m in v if m["url"].endswith("master.m3u8")), None)
                    time.sleep(0.2)
                if entry:
                    break
            assert entry, "the stream was not noted"
            assert entry["origin"] == f"http://localhost:{port}" and entry["referer"].startswith(f"http://localhost:{port}")
            assert (entry["referer"], entry["origin"]) == _Site.log[-1]      # (exactly what the player sent)
            assert entry["frameId"] > 0
            # the app's question for that page
            ans = sw.evaluate("u => streamsForPage(u)", page_url)
            assert ans[0]["url"] == entry["url"] and ans[0]["title"] == "Embedded film" and ans[0]["origin"]
            assert sw.evaluate("u => streamsForPage(u)", "http://127.0.0.1:1/other") == []
            # the Download button inside the embedded player
            box = page.locator("#p").bounding_box()
            page.mouse.move(box["x"] + 300, box["y"] + 200)
            page.wait_for_timeout(400)
            inner = next(f for f in page.frames if "/embed/7" in f.url)
            pos = inner.evaluate("() => { const h = document.getElementById('udp-video-button-host');"
                                 " if (!h || h.style.display === 'none') return null;"
                                 " const r = h.getBoundingClientRect(); return [r.left + 25, r.top + 12]; }")
            assert pos, "no button on the embedded player"
            page.mouse.move(box["x"] + pos[0], box["y"] + pos[1])
            page.mouse.click(box["x"] + pos[0], box["y"] + pos[1])
            assert _until(lambda: got, 8)
            req = got[0]
            assert req["urls"] == [embed] and req["referer"] == page_url and req["kind"] == "media"
            assert req["streams"][0]["url"].endswith("/cdn/master.m3u8") and req["streams"][0]["origin"] == entry["origin"]
            ctx.close()
    finally:
        api.stop()
        site.shutdown()


@pytest.mark.skipif(sys.platform == "win32", reason="the test browser's link to the app is set up for Linux")
def test_the_whole_way_a_pasted_link_the_open_page_and_its_embedded_player(host, hls, settings, tmp_path, monkeypatch):
    """Nothing is pretended here: the page is open in Chromium with the extension, its link is pasted into Rangvo,
    yt-dlp finds nothing, Rangvo asks the browser over the native host and downloads what the player loaded."""
    pw = pytest.importorskip("playwright.sync_api")
    from udp import native_host
    from udp.server import LocalServer
    h = host({f"/cdn/{k}": v for k, v in hls.items()})
    port = h.base.rsplit(":", 1)[1]
    inner = f"http://localhost:{port}"
    h.files["/watch"] = (f"<html><head><title>Film of the day</title></head><body><iframe id=p src='{inner}/embed' "
                         f"width=640 height=360></iframe></body></html>").encode()
    h.files["/embed"] = (b"<html><body><video></video><script>fetch('" + inner.encode() + b"/cdn/master.m3u8',"
                         b"{method: 'GET', mode: 'cors'}).then(r => r.text()).then(() => fetch('/cdn/v360.m3u8'))"
                         b"</script></body></html>")
    for k in hls:
        h.need[f"/cdn/{k}"] = {"Referer": inner + "/embed"}
    data_dir = tmp_path / "appdata"
    m = DownloadManager(settings, Database(tmp_path / "w.db"))
    srv = LocalServer(0, manager=m, on_add=lambda r: None, settings=settings)
    assert srv.start_ipc()
    m.cookie_source, m.stream_source = srv.browsers.cookies_for, srv.browsers.streams_for
    files = native_host.manifests(data_dir / "native")
    profile, ext = tmp_path / "profile", ROOT / "browser_extension"
    for d in (profile / "NativeMessagingHosts", Path.home() / ".config/chromium/NativeMessagingHosts"):
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy(files["chrome"], d / "com.udp.desktop.json")
    try:
        with pw.sync_playwright() as p:
            try:
                ctx = p.chromium.launch_persistent_context(
                    str(profile), headless=False, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                    args=["--headless=new", f"--disable-extensions-except={ext}", f"--load-extension={ext}",
                          "--no-proxy-server"])
            except Exception as e:  # noqa: BLE001
                pytest.skip(f"chromium not available: {e}")
            assert _until(lambda: srv.browsers.browsers() == ["Chrome"], 30)
            page, url = ctx.new_page(), h.base + "/watch"
            for _ in range(4):
                page.goto(url)
                page.wait_for_timeout(1500)
                if srv.browsers.streams_for(url):
                    break
            it = m.add(url)
            assert _until(lambda: page.wait_for_timeout(100) or it.status in ("completed", "failed"), 60)
            assert it.status == "completed", it.error
            assert it.filename == "Film of the day.mp4" and os.path.getsize(it.path) > 10_000
            ctx.close()
    finally:
        m.shutdown()
        srv.stop()


def test_the_firefox_copy_is_the_same_program():
    for f in ("background.js", "content.js", "popup.js", "popup.html", "popup.css"):
        assert (ROOT / "browser_extension" / f).read_bytes() == (ROOT / "browser_extension_firefox" / f).read_bytes(), f
    with zipfile.ZipFile(ROOT / "browser_extension_firefox.zip") as z:
        assert z.read("background.js") == (ROOT / "browser_extension" / "background.js").read_bytes()


# ================================================================== the windows
@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def view(app, settings, tmp_path):
    from udp.gui.downloads_view import DownloadsView
    m = DownloadManager(settings, Database(tmp_path / "v.db"))
    v = DownloadsView(m)
    yield v
    m.shutdown()


def _row(m, url="https://files.example/old/film.iso", status="failed", error="HTTP 403: access denied", **k):
    it = DownloadItem(url=url, filename="film.iso", **k)
    m.add_item(it, start_now=False)
    it.status, it.error = status, error
    return it


def _menu(v, it) -> list[str]:
    """The right-click menu of one row, really opened."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMenu
    v.model.rebuild()
    v.table.selectRow(v.model.rows.index(it))
    labels = []

    def look():
        menu = QApplication.activePopupWidget() or next(
            (w for w in QApplication.topLevelWidgets() if isinstance(w, QMenu) and w.isVisible()), None)
        if menu is None:
            QTimer.singleShot(20, look)
            return
        labels.extend(a.text() for a in menu.actions())
        menu.close()
    QTimer.singleShot(20, look)
    v._context_menu(v.table.visualRect(v.model.index(v.model.rows.index(it), 0)).center())
    return labels


def _press(monkeypatch, text):
    """Presses the button that starts with `text` in the next question; returns the questions seen."""
    from PySide6.QtWidgets import QMessageBox
    seen = []

    def run(box):
        seen.append([b.text() for b in box.buttons()])
        b = next(b for b in box.buttons() if b.text().startswith(text))
        monkeypatch.setattr(box, "clickedButton", lambda: b, raising=False)
        return 0
    monkeypatch.setattr(QMessageBox, "exec", run)
    return seen


def test_refresh_link_offers_the_page_first_and_waits(view, monkeypatch):
    from udp.gui.downloads_view import status_text
    it = _row(view.m, referer="https://files.example/film")
    opened = []
    monkeypatch.setattr(view, "_open_page", opened.append)
    seen = _press(monkeypatch, "Get it from the page")
    view._refresh_link(it)
    assert seen and any(b.startswith("Paste a link") for b in seen[0])
    assert opened == ["https://files.example/film"] and it.waiting_link
    assert status_text(it) == "Waiting for the new link"
    assert "Stop waiting for the new link" in _menu(view, it)
    view.m.stop_waiting(it.id)
    assert status_text(it) == "Paused" and "Stop waiting for the new link" not in _menu(view, it)


def test_pasting_a_link_still_works(view, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    it = _row(view.m, referer="https://files.example/film")
    _press(monkeypatch, "Paste a link")
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("https://files.example/new.iso", True)))
    got = []
    monkeypatch.setattr(view.m, "refresh_link", lambda i, u: got.append((i, u)))
    view._refresh_link(it)
    assert got == [(it.id, "https://files.example/new.iso")]


def test_a_waiting_page_says_that_you_answer_it_and_rangvo_takes_the_file(view):
    from udp import explain
    h = explain.explain("This link opens a web page, not a file, and no video or document was found on it. "
                        "(video check: Unsupported URL: https://files.example/file/abc)", kind="http")
    assert h.key == "web_page" and h.actions[0][0] == "refresh_link" and "you" in h.text.lower() and "browser" in h.text.lower()


def test_another_address_can_be_added_by_right_click(view, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    it = _row(view.m)
    assert "Add another address (mirror)…" in _menu(view, it)
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: (" https://b.example/film.iso ", True)))
    view._add_mirror(it)
    view._add_mirror(it)                                       # (the same one twice is one)
    assert it.mirrors == ["https://b.example/film.iso"]
    assert view.m.db.load_all()[0].mirrors == it.mirrors
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("not a link", True)))
    view._add_mirror(it)
    assert len(it.mirrors) == 1


def test_the_video_is_chosen_from_a_list(view, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    two = streams.clean([{"url": "https://c.example/a/master.m3u8", "type": "HLS stream"},
                         {"url": "https://ads.example/ad.mp4", "type": "video/mp4", "size": 900_000}])
    it = _row(view.m, "https://p.example/watch", kind="media", streams=two,
              error="Your browser plays 2 videos on this page")
    assert "Choose the video…" in _menu(view, it)
    shown, used = [], []
    monkeypatch.setattr(QInputDialog, "getItem", staticmethod(
        lambda _p, _t, _l, items, *a, **k: shown.extend(items) or (items[0], True)))
    monkeypatch.setattr(view.m, "use_stream", lambda i, s: used.append(s["url"]))
    view._choose_stream(it)
    assert len(shown) == 2 and len(set(shown)) == 2 and used == ["https://c.example/a/master.m3u8"]


def test_the_add_window_takes_mirrors_and_the_streams_of_a_page(app, settings, tmp_path):
    from udp.gui.add_dialog import AddDialog
    m = DownloadManager(settings, Database(tmp_path / "a.db"), autostart_loop=False)
    try:
        d = AddDialog(m, settings, "https://a.example/film.iso\nhttps://b.example/x/film.iso")
        assert not d.mirror_box.isHidden() and d.mirror_box.isChecked()        # (same name, two places)
        d._accept(False)
        assert [(i.url, i.mirrors) for i in m.list_items()] == [("https://a.example/film.iso",
                                                                 ["https://b.example/x/film.iso"])]
        d = AddDialog(m, settings, "https://a.example/one.zip\nhttps://a.example/two.zip")
        assert not d.mirror_box.isChecked()
        d.urls.setPlainText("https://a.example/one.zip")
        d._detect()
        assert d.mirror_box.isHidden()
        page, st = "https://p.example/watch", streams.clean([{"url": "https://c.example/a.m3u8", "type": "HLS stream"}])
        d = AddDialog(m, settings, page, {"urls": [page], "kind": "media", "streams": st, "referer": page})
        assert d.quality_row.isEnabled()                                     # (a video: its quality can be chosen)
        d._accept(False)
        it = m.find_by_url(page)
        assert it.kind == "media" and it.streams == st
    finally:
        m.shutdown()


def test_the_main_window_passes_the_streams_on(app, monkeypatch):
    from udp.gui.main_window import MainWindow
    got = []

    class W:
        def open_add_dialog(self, text, extra):
            got.append(extra)
    MainWindow.handle_add_request(W(), {"urls": ["https://p.example/w"], "kind": "media", "streams": [{"url": "x"}]})
    assert got[0]["streams"] == [{"url": "x"}] and got[0]["kind"] == "media" and got[0]["urls"] == ["https://p.example/w"]


def test_new_menu_words_fit_the_tooltip_rule_and_help_names_them():
    from udp import help_text
    text = json.dumps(help_text.__dict__.get("TIPS") or {k: v for k, v in vars(help_text).items()
                                                        if isinstance(v, (dict, list))}, default=str, ensure_ascii=False)
    for word in ("Refresh link", "mirror", "Choose the video"):
        assert word in text, word


# ================================================================== the last message tells the truth (26 Dec, his report)
from udp.manager import run_message  # noqa: E402


def _tray(monkeypatch, m, **settings_):
    """The main window's event code with the tray replaced by a list."""
    from udp.gui.main_window import MainWindow
    said, opened = [], []

    class Win:
        s, downloads = m.settings, type("D", (), {"model": type("M", (), {"filter_key": "all"})(),
                                                  "rebuild": lambda self: None})()
        next_bar = type("N", (), {"offer": lambda self, p: None})()

        def __init__(self):
            self.m = m

        def _auto_library(self, item):
            pass

        def tray_message(self, title, text, *a, **k):
            said.append((title, text))

        def _open_check_page(self, url):
            opened.append(url)
        def _rebuild_downloads(self):                      # (Phase 140: the list is drawn again through this)
            self.downloads.rebuild()
        _next_check_page = MainWindow._next_check_page
        on = MainWindow._on_download_event
    w = Win()
    monkeypatch.setattr(m, "_emit", lambda ev, it=None: w.on(ev, it))
    monkeypatch.setattr(m, "_check_busy", lambda: None)        # (1 Jan 2027: what fills the PC's screen just now is no part of these tests)
    m.busy = ""
    return said, opened


def _idle(m, seconds=30):
    assert _until(lambda: not m.jobs and not m._queue_had_work and
                  not any(i.status in ("queued", "downloading") for i in m.list_items()), seconds)
    time.sleep(0.3)                                            # (the last message follows a moment later)


def test_a_failed_download_is_never_called_all_finished(host, manager, monkeypatch):
    h = host({"/a.bin": b"a" * 1000, "/b.bin": b"b" * 1000})
    said, _ = _tray(monkeypatch, manager)
    for n in ("a.bin", "b.bin", "gone.bin"):
        manager.add(f"{h.base}/{n}")
    _idle(manager)
    assert not [t for t, _x in said if "All downloads finished" in t]
    title, text = said[-1]
    assert title == "2 of 3 downloads finished" and "gone.bin" in text and "Gone from the website" in text


def test_all_finished_is_said_when_it_is_true(host, manager, monkeypatch):
    h = host({"/a.bin": b"a" * 1000, "/b.bin": b"b" * 1000})
    said, _ = _tray(monkeypatch, manager)
    manager.add(h.base + "/a.bin")
    manager.add(h.base + "/b.bin")
    _idle(manager)
    assert said[-1] == ("All downloads finished", "2 files are ready.")


def test_the_summary_waits_for_the_last_downloads_own_message(host, manager, monkeypatch):
    """Phase 142: the queue is looked at while the last download is being written down – "All downloads finished" used to come before it."""
    h = host({"/a.bin": b"a" * 1000, "/b.bin": b"b" * 1000})
    said, _ = _tray(monkeypatch, manager)
    keep = manager._persist
    monkeypatch.setattr(manager, "_persist", lambda it: (manager._check_queue_done(), keep(it)))
    with manager.lock:
        manager.add(h.base + "/a.bin")
        manager.add(h.base + "/b.bin")
    assert _until(lambda: len(said) >= 3, 20)
    assert [t for t, _x in said] == ["Download complete", "Download complete", "All downloads finished"]


@pytest.mark.parametrize("name", ["a.bin", "gone.bin"])
def test_one_download_alone_has_said_it_already(host, manager, monkeypatch, name):
    h = host({"/a.bin": b"a" * 1000})
    said, _ = _tray(monkeypatch, manager)
    manager.add(f"{h.base}/{name}")
    _idle(manager)
    assert len(said) == 1 and said[0][0].startswith("Download complete" if name == "a.bin" else "Download failed")


def test_the_words_for_every_mix():
    f = [("film.iso", "Link expired")]
    assert run_message([], [], [], []) is None
    assert run_message(["a"], [], [], ["p"])[0] == "1 download finished" and "1 is paused" in run_message(["a"], [], [], ["p"])[1]
    assert run_message([], [], [], ["p", "q"]) is None                 # (you paused them yourself)
    title, text = run_message(["a"], f * 5, ["c.zip"], [])
    assert title == "1 of 7 downloads finished" and "Waiting for you: c.zip" in text and "2 more" in text
    assert run_message([], f * 2, [], [])[0] == "2 downloads didn't finish"


def test_a_download_that_failed_and_was_repaired_in_the_same_run_counts_as_finished(host, manager, monkeypatch):
    h = host({"/slow.bin": os.urandom(3 * MB), "/b.bin": b"b" * 1000})
    h.pace = 0.1
    said, _ = _tray(monkeypatch, manager)
    manager.add(h.base + "/slow.bin")
    bad = manager.add(h.base + "/late.bin")
    assert _until(lambda: bad.status == "failed")
    h.files["/late.bin"] = b"c" * 1000
    manager.start(bad.id)
    _idle(manager)
    assert said[-1][0] == "All downloads finished"


# ------------------------------------------------------------------ a short problem is tried again, not called a failure
def test_a_short_outage_is_tried_again_by_itself(host, manager, monkeypatch):
    h = host({"/a.bin": b"a" * 1000, "/b.bin": b"b" * 1000})
    h.limit, h.code = 0, 503                                    # (the server is down)
    said, _ = _tray(monkeypatch, manager)
    monkeypatch.setattr(manager, "RETRY_AFTER", (1.5, 1.5, 1.5))
    manager.settings.max_retries = 0
    from udp.gui.downloads_view import status_text
    it = manager.add(h.base + "/a.bin")
    assert _until(lambda: it.retry_at)
    assert it.status == "queued" and "Trying again" in status_text(it) and said == []
    h.limit = 99
    _settled(manager, it)
    _idle(manager)
    assert it.status == "completed", it.error
    assert [t for t, _x in said] == ["Download complete"] and not it.retry_at


def test_after_the_last_try_it_says_so(host, manager, monkeypatch):
    h = host({"/a.bin": b"a" * 1000})
    h.limit, h.code = 0, 503
    said, _ = _tray(monkeypatch, manager)
    monkeypatch.setattr(manager, "RETRY_AFTER", (0.3, 0.3))
    manager.settings.max_retries = 0
    it = manager.add(h.base + "/a.bin")
    _until(lambda: it.status == "failed")
    _idle(manager)
    assert it.status == "failed" and h.refused == 3 and len(said) == 1


@pytest.mark.parametrize("path,error", [("/gone.bin", "404"), ("/dead.bin", "403")])
def test_what_waiting_cannot_cure_is_not_tried_again(host, manager, path, error):
    h = host({"/dead.bin": b"x" * 1000})
    h.dead.add("/dead.bin")
    it = manager.add(h.base + path)
    _settled(manager, it)
    assert it.status == "failed" and error in it.error and not it.retry_at


def test_pause_and_start_end_the_waiting_for_the_next_try(host, manager):
    h = host({"/a.bin": b"a" * 1000})
    h.limit, h.code = 0, 503
    manager.settings.max_retries = 0
    it = manager.add(h.base + "/a.bin")
    assert _until(lambda: it.retry_at)
    manager.pause(it.id)
    assert it.status == "paused" and not it.retry_at
    h.limit = 99
    manager.start(it.id)
    _settled(manager, it)
    assert it.status == "completed"


def test_the_pc_is_not_shut_down_over_a_missing_file(host, manager, monkeypatch):
    from udp import system
    downs = []
    monkeypatch.setattr(system, "shutdown_pc", lambda *a: downs.append(1))
    manager.settings.scheduler.enabled, manager.settings.scheduler.after_queue_done = True, "shutdown"
    manager.settings.max_retries = 0
    monkeypatch.setattr(manager, "RETRY_AFTER", (2.0,))
    h = host({"/a.bin": b"a" * 1000, "/b.bin": b"b" * 1000})
    h.limit, h.code = 0, 503
    it = manager.add(h.base + "/a.bin")
    assert _until(lambda: it.retry_at)
    time.sleep(1.0)
    assert not downs                                            # (one is still to be tried again)


# ------------------------------------------------------------------ a page that wants a person: your turn, not a failure
CHECK = b"<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>"
COUNT = (b"<html><head><title>film.bin</title></head><body>Free download. Please wait <b id=t></b> 30 seconds"
         b" before the download starts.</body></html>")


@pytest.fixture()
def linked(manager):
    manager.browser_linked = lambda: True
    return manager


@pytest.mark.parametrize("page", [CHECK, COUNT])
def test_a_check_page_opens_by_itself_and_the_file_is_taken(host, linked, monkeypatch, page):
    from udp.gui.downloads_view import status_text
    m, data = linked, os.urandom(200_000)
    h = host({"/file/abc": page, "/dl/x/film.bin": data})
    said, opened = _tray(monkeypatch, m)
    it = m.add(h.base + "/file/abc")
    assert _until(lambda: it.waiting_link)
    assert it.status == "paused" and status_text(it).startswith("Your turn")
    assert opened == [h.base + "/file/abc"]
    assert said[-1][0].startswith("Your turn") and not [t for t, _x in said if "failed" in t.lower()]
    assert m.offer_link({"urls": [h.base + "/dl/x/film.bin"], "filename": "film.bin", "referer": h.base + "/"},
                        lambda r: None)
    assert _until(lambda: it.status == "completed"), it.error
    assert Path(it.path).read_bytes() == data


def test_several_check_pages_open_one_after_another_and_each_file_goes_to_its_own(host, linked, monkeypatch):
    m = linked
    h = host({"/file/1": CHECK, "/file/2": CHECK, "/dl/one.bin": b"1" * 1000, "/dl/two.bin": b"2" * 1000})
    said, opened = _tray(monkeypatch, m)
    a, b = m.add(h.base + "/file/1"), None
    assert _until(lambda: a.waiting_link)
    b = m.add(h.base + "/file/2")
    assert _until(lambda: b.waiting_link)
    assert opened == [h.base + "/file/1"]                       # (never a pile of tabs)
    assert m.offer_link({"urls": [h.base + "/dl/one.bin"], "filename": "one.bin", "referer": h.base + "/"}, lambda r: None)
    assert _until(lambda: a.status == "completed")
    assert _until(lambda: opened == [h.base + "/file/1", h.base + "/file/2"])
    assert m.offer_link({"urls": [h.base + "/dl/two.bin"], "filename": "two.bin", "referer": h.base + "/file/2"},
                        lambda r: None)
    assert _until(lambda: b.status == "completed")
    assert Path(a.path).read_bytes()[:1] == b"1" and Path(b.path).read_bytes()[:1] == b"2"


def test_when_it_is_not_clear_whose_file_it_is_nobody_takes_it(host, linked):
    m = linked
    h = host({"/file/1": CHECK, "/file/2": CHECK})
    a, b = m.add(h.base + "/file/1"), m.add(h.base + "/file/2")
    assert _until(lambda: a.waiting_link and b.waiting_link)
    assert not m.offer_link({"urls": [h.base + "/dl/x.bin"], "referer": h.base + "/"}, lambda r: None)
    assert m.offer_link({"urls": [h.base + "/dl/x.bin"], "referer": h.base + "/file/2"}, lambda r: None)


def test_a_challenge_answer_to_a_file_link_is_seen_too(linked, monkeypatch):
    import httpx
    m = linked

    def answer(client, url, headers_for, extra):
        return httpx.Response(403, headers={"cf-mitigated": "challenge", "Content-Type": "text/html"},
                              request=httpx.Request("GET", url), content=b"x")
    monkeypatch.setattr(he, "_stream_following", answer)
    it = m.add("https://files.example/film.zip")
    assert _until(lambda: it.waiting_link)
    assert it.needs_person


def test_without_a_linked_browser_or_from_the_phone_no_page_opens(host, manager, monkeypatch):
    h = host({"/file/abc": CHECK})
    said, opened = _tray(monkeypatch, manager)
    it = manager.add(h.base + "/file/abc")
    _settled(manager, it)
    assert it.status == "failed" and "person" in it.error
    manager.browser_linked = lambda: True
    it = manager.add(h.base + "/file/abc?2", source="remote")
    _settled(manager, it)
    assert it.status == "failed" and not opened


def test_no_page_opens_over_a_game_and_the_switch_turns_it_off(host, linked, monkeypatch):
    m = linked
    h = host({"/file/abc": CHECK, "/file/d": CHECK})
    said, opened = _tray(monkeypatch, m)
    monkeypatch.setattr(m, "_check_busy", lambda: None)
    m.busy = "full screen"
    it = m.add(h.base + "/file/abc")
    assert _until(lambda: it.waiting_link)
    assert not opened
    m.busy = ""
    m.settings.open_check_pages = False
    _idle(m)
    before = len(said)
    it2 = m.add(h.base + "/file/d")
    assert _until(lambda: it2.waiting_link and any("Your turn" in t[0] for t in said[before:]))    # (the summary may follow at once)
    assert not opened


def test_the_summary_names_what_waits_for_you(host, linked, monkeypatch):
    h = host({"/a.bin": b"a" * 1000, "/file/abc": CHECK})
    said, _ = _tray(monkeypatch, linked)
    linked.add(h.base + "/a.bin")
    linked.add(h.base + "/file/abc", filename="film.bin")
    _idle(linked)
    assert said[-1][0] == "1 of 2 downloads finished" and "Waiting for you: film.bin" in said[-1][1]


def test_an_answer_of_the_website_is_not_called_a_lost_connection():
    d = doctor.diagnose("ERROR: [generic] Unable to download webpage: HTTP Error 403: Forbidden (caused by ...)",
                        "https://files.example/v")
    assert d.kind == "other" and "HTTP 403" in d.line and "connection" not in d.line
    assert doctor.diagnose("ERROR: Unable to download webpage: <urlopen error timed out>", "https://a.example").kind == "network"
    from udp import explain
    assert explain.explain(d.line, kind="media").key == "link_expired"


# ================================================================== no video is lost (his report, 26 Dec 22:47)
@pytest.fixture()
def twins(host, tmp_path_factory):
    """Two DIFFERENT videos whose pages have the same title – Facebook calls many of them just "Facebook"."""
    import subprocess
    from udp.tools import ffmpeg_exe
    d, files = tmp_path_factory.mktemp("twins"), {}
    for n, c in (("one", "red"), ("two", "blue"), ("three", "green")):
        subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", f"color={c}:size=320x180:rate=25", "-t", "2",
                        "-pix_fmt", "yuv420p", str(d / f"{n}.mp4")], check=True)
        files[f"/{n}.mp4"] = (d / f"{n}.mp4").read_bytes()
        files[f"/w/{n}"] = f'<html><head><title>Same name</title></head><body><video src="/{n}.mp4"></video></body></html>'.encode()
    h = host(files)
    h.right = lambda it, n: Path(it.path).read_bytes() == files[f"/{n}.mp4"]
    return h


def test_two_videos_with_the_same_title_are_both_kept(twins, manager):
    a = _settled(manager, manager.add(twins.base + "/w/one", kind="media"))
    b = _settled(manager, manager.add(twins.base + "/w/two", kind="media"))
    assert a.filename == "Same name.mp4" and b.filename == "Same name (1).mp4"
    assert twins.right(a, "one") and twins.right(b, "two")


def test_the_same_at_the_same_moment(twins, manager):
    manager.settings.max_parallel = 3
    items = [manager.add(f"{twins.base}/w/{n}", kind="media") for n in ("one", "two", "three")]
    for it in items:
        _settled(manager, it)
        assert it.status == "completed", it.error
    assert len({i.path for i in items}) == 3
    assert all(twins.right(i, n) for i, n in zip(items, ("one", "two", "three")))
    assert not me._NAMES                                       # (no name stays taken)


def test_a_file_of_yours_with_that_name_is_not_taken_for_the_video(twins, manager):
    mine = Path(manager.settings.download_dir) / "Video" / "same name.MP4"      # (Windows: the same name)
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"my own film")
    it = _settled(manager, manager.add(twins.base + "/w/one", kind="media"))
    assert twins.right(it, "one") and mine.read_bytes() == b"my own film" and it.path != str(mine)


def test_a_name_you_chose_twice_does_not_replace_the_first(twins, manager):
    a = _settled(manager, manager.add(twins.base + "/w/one", kind="media", filename="Mine.mp4"))
    b = _settled(manager, manager.add(twins.base + "/w/two", kind="media", filename="Mine.mp4"))
    assert twins.right(a, "one") and twins.right(b, "two") and a.path != b.path


def test_a_paused_video_goes_on_in_its_own_file(twins, manager, monkeypatch):
    twins.files["/one.mp4"] = twins.files["/one.mp4"] + b"\0" * (40 * MB)
    twins.pace = 0.03
    it = manager.add(twins.base + "/w/one", kind="media")
    assert _until(lambda: it.downloaded > MB)
    manager.pause(it.id)
    _settled(manager, it)
    part = it.part_path
    twins.pace, twins.seen[:] = 0, []
    manager.start(it.id)
    _settled(manager, it)
    assert it.status == "completed" and it.path == part and it.filename == "Same name.mp4"
    assert any(p == "/one.mp4" and not h.get("range", "bytes=0-").startswith("bytes=0-") for p, h in twins.seen)
    assert [f for f in os.listdir(it.save_dir)] == ["Same name.mp4"]


def test_deleting_one_row_never_deletes_the_file_of_another(manager, tmp_path):
    """Rows of older versions can share one file."""
    f = tmp_path / "Facebook.mp4"
    f.write_bytes(b"film")
    manager.stop_queue()
    rows = [DownloadItem(url=f"https://a.example/{n}", kind="media", filename=f.name, save_dir=str(tmp_path)) for n in (1, 2)]
    for r in rows:
        manager.add_item(r, start_now=False)
        r.status = "completed"
    manager.remove(rows[1].id, delete_file=True)
    assert f.exists() and rows[1].id not in manager.items
    manager.remove(rows[0].id, delete_file=True)
    assert not f.exists()


@pytest.mark.parametrize("a,b,same", [
    ("https://www.facebook.com/reel/1326978842953998?rdid=XKX&share_url=y", "https://www.facebook.com/reel/1326978842953998", True),
    ("https://www.facebook.com/watch/?v=1326978842953998", "https://m.facebook.com/reel/1326978842953998/", True),
    ("https://youtu.be/dQw4w9WgXcQ?t=3", "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RD1", True),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/watch?v=aaaaaaaaaaa", False),
    ("https://example.com/a", "https://example.com/a", False)])
def test_two_links_to_one_video(a, b, same):
    assert (me.video_key(a) == me.video_key(b) != "") is same


@pytest.fixture()
def reel(twins, monkeypatch):
    """/w/one under a share link and under its direct link (his case)."""
    share, direct = twins.base + "/w/one?share=1", twins.base + "/w/one"
    monkeypatch.setattr(me, "video_key", lambda u: "x:one" if "/w/one" in u else "")
    monkeypatch.setattr("udp.manager.video_key", lambda u: "x:one" if "/w/one" in u else "")
    return share, direct


def test_the_same_video_by_another_link_is_not_downloaded_again(twins, manager, reel, monkeypatch):
    a = _settled(manager, manager.add(reel[0], kind="media"))
    said = []
    manager.subscribe(lambda ev, it: said.append((ev, it and it.id)))
    b = manager.add(reel[1], kind="media")
    assert _until(lambda: b.id not in manager.items and b.id not in manager.jobs)
    assert ("already_here", a.id) in said and os.listdir(a.save_dir) == ["Same name.mp4"]
    assert twins.right(a, "one")


def test_it_is_downloaded_again_when_you_want_it_or_when_it_is_gone_or_in_another_quality(twins, manager, reel):
    a = _settled(manager, manager.add(reel[0], kind="media"))
    b = _settled(manager, manager.add(reel[1], kind="media", again=True))
    assert b.status == "completed" and b.path != a.path and twins.right(b, "one")
    c = _settled(manager, manager.add(reel[1], kind="media", media_format="360"))
    assert c.status == "completed" and len({a.path, b.path, c.path}) == 3
    for i in (a, b, c):
        os.remove(i.path)
    d = _settled(manager, manager.add(reel[1], kind="media"))
    assert d.status == "completed" and twins.right(d, "one")


def test_two_links_to_one_video_at_the_same_moment_give_one_file(twins, manager, reel):
    manager.settings.max_parallel = 3
    a, b = manager.add(reel[0], kind="media"), manager.add(reel[1], kind="media")
    assert _until(lambda: not manager.jobs and all(i.status == "completed" for i in manager.list_items()))
    assert [i.id for i in manager.list_items()] == [a.id] and b.id not in manager.items


def test_the_add_window_asks_before_it_downloads_a_video_again(app, twins, manager, reel, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from udp.gui.add_dialog import AddDialog
    _settled(manager, manager.add(reel[0], kind="media"))
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: asked.append(a[2]) or QMessageBox.No))
    d = AddDialog(manager, manager.settings, reel[1])
    d._accept(False)
    assert asked and len(manager.list_items()) == 1
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    d = AddDialog(manager, manager.settings, reel[1])
    d._accept(False)
    assert len(manager.list_items()) == 2 and manager.list_items()[-1].again


@pytest.mark.parametrize("info,name", [
    ({"title": "Facebook", "description": "Cat steals the fish 😂 #cat #funny #reels\nmore", "id": "13"}, "Cat steals the fish 😂"),
    ({"title": "Facebook", "description": "", "uploader": "Dustu Doli", "id": "13"}, "Dustu Doli – 13"),
    ({"title": "Facebook", "id": "1326978842953998", "extractor_key": "Facebook"}, "Facebook video 1326978842953998"),
    ({"title": "Video by someone", "description": "Hello"}, "Video by someone"),
    ({"title": "Selling a Laptop", "description": "x"}, "Selling a Laptop")])
def test_a_video_that_is_only_called_facebook_gets_a_real_name(info, name):
    assert me.good_title(info) == name


def test_a_video_paused_in_its_last_moment_can_be_finished(twins, manager):
    """The unfinished file is already whole: the server says "nothing left" (416) and yt-dlp gave up for ever."""
    it = manager.add(twins.base + "/w/one", kind="media", start_now=False)
    manager.pause(it.id)
    folder = Path(manager.settings.download_dir) / "Video"
    folder.mkdir(parents=True)
    (folder / "Same name.mp4.part").write_bytes(twins.files["/one.mp4"])
    it.save_dir, it.part_path = str(folder), str(folder / "Same name.mp4")
    manager.start(it.id)
    _settled(manager, it)
    assert it.status == "completed", it.error
    assert twins.right(it, "one") and os.listdir(folder) == ["Same name.mp4"]
