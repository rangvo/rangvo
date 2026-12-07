"""Phase 26 – security & robustness upgrade (the audit of 7 Oct 2026)."""
from __future__ import annotations

import datetime as dt
import json
import os
import socket
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from udp.db import Database
from udp.manager import DownloadManager
from udp.models import DownloadItem, Status

MB = 1024 * 1024


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ============================================================ two "websites": A redirects to B
class _Rec(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: list = []
    body = os.urandom(3 * MB)
    etag = '"v1"'

    def log_message(self, *a):
        pass

    def do_GET(self):
        host = self.server.server_address[0]
        _Rec.seen.append((host, self.path, self.headers.get("Cookie"), self.headers.get("Referer"),
                          self.headers.get("X-Custom")))
        if self.path.startswith("/to-b"):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.2:{_B_PORT[0]}/file.bin")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/same"):
            self.send_response(302)
            self.send_header("Location", "/file.bin")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = _Rec.body
        rng = self.headers.get("Range")
        if rng and (not self.headers.get("If-Range") or self.headers.get("If-Range") == _Rec.etag):
            a, b = rng.split("=")[1].split("-")
            a, b = int(a), int(b) if b else len(data) - 1
            chunk = data[a:b + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
        else:
            chunk = data
            self.send_response(200)
        self.send_header("ETag", _Rec.etag)
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)


_B_PORT = [0]


@pytest.fixture(scope="module")
def two_sites():
    a = ThreadingHTTPServer(("127.0.0.1", 0), _Rec)
    b = ThreadingHTTPServer(("127.0.0.2", 0), _Rec)
    _B_PORT[0] = b.server_address[1]
    for s in (a, b):
        s.daemon_threads = True
        s.handle_error = lambda *x: None
        threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{a.server_address[1]}"
    a.shutdown()
    b.shutdown()


def _run(item, settings):
    from udp.engine.http_engine import HttpDownloader
    return HttpDownloader(item, settings).run()


def test_cookies_never_reach_another_website_after_a_redirect(two_sites, settings):
    _Rec.seen.clear()
    item = DownloadItem(url=f"{two_sites}/to-b", cookies="session=SITE_A", referer=f"{two_sites}/page?token=x",
                        headers={"X-Custom": "1"})
    path = _run(item, settings)
    assert open(path, "rb").read() == _Rec.body
    on_b = [s for s in _Rec.seen if s[0] == "127.0.0.2"]
    assert on_b and all(c is None for _h, _p, c, _r, _x in on_b)              # no cookie for site B
    assert all(x is None for *_a, x in on_b)                                   # nor the item's own headers
    assert all(r is None or r == f"{two_sites}/" for *_a, r, _x in on_b)       # Referer: origin only
    on_a = [s for s in _Rec.seen if s[0] == "127.0.0.1"]
    assert on_a[0][2] == "session=SITE_A"


def test_cookies_survive_a_redirect_on_the_same_website(two_sites, settings):
    _Rec.seen.clear()
    item = DownloadItem(url=f"{two_sites}/same", cookies="session=SITE_A")
    _run(item, settings)
    assert [c for h, p, c, *_r in _Rec.seen if p == "/file.bin"] and \
        all(c == "session=SITE_A" for h, p, c, *_r in _Rec.seen)              # before: lost after the redirect


def test_resume_restarts_when_the_file_changed_on_the_server(two_sites, settings):
    from udp.engine.http_engine import HttpDownloader
    item = DownloadItem(url=f"{two_sites}/file.bin")
    d = HttpDownloader(item, settings)
    d.client = __import__("udp.engine.http_engine", fromlist=["x"]).build_client(settings, item)
    d._prepare(4)
    assert item.etag == '"v1"' and item.resumable
    item.segments[0]["pos"] += 1000                                            # "half done"
    _Rec.etag = '"v2"'
    try:
        d2 = HttpDownloader(item, settings)
        d2.client = d.client
        d2._prepare(4)
        assert item.etag == '"v2"' and item.downloaded == 0                    # started again
    finally:
        _Rec.etag = '"v1"'
        d.client.close()


def test_site_key_keeps_logins_inside_one_website():
    from udp.utils import same_site, site_key
    assert site_key("https://www.irctc.co.in/x") == "irctc.co.in"
    assert site_key("cdn.example.com") == "example.com"
    assert site_key("127.0.0.1") == "127.0.0.1"
    assert not same_site("https://a.gov.in/", "https://b.gov.in/")
    assert same_site("https://www.example.com/", "https://dl.example.com/")


def test_ytdlp_cookie_file_is_not_scoped_to_a_public_suffix():
    from udp.engine.media_engine import _cookie_file
    p = _cookie_file("sid=1", "https://www.irctc.co.in/video")
    try:
        assert open(p).read().splitlines()[1].startswith(".irctc.co.in\t")
    finally:
        os.remove(p)


def test_link_grabber_page_login_is_not_sent_to_other_websites():
    it = DownloadItem(url="https://other.net/file.zip", cookies="sid=1", cookie_url="https://forum.example.com/t/1")
    assert it.cookies_for("https://other.net/file.zip") == ""
    assert it.cookies_for("https://files.example.com/a.zip") == "sid=1"


def test_api_add_remembers_whose_cookies_they_are():
    from udp.server import LocalServer
    r = LocalServer.clean_add({"urls": ["https://a.com/1", "https://b.com/2"], "cookies": "x=1"})
    assert r["cookie_url"] == "https://a.com/1"
    r = LocalServer.clean_add({"url": "https://a.com/1", "cookies": "x=1", "cookie_url": "https://page.org/"})
    assert r["cookie_url"] == "https://page.org/"


# ============================================================ manager
class _Slow:
    def __init__(self, item, settings, lim, stop):
        self.stop = stop

    def run(self):
        from udp.engine.http_engine import DownloadStopped
        while not self.stop.is_set():
            time.sleep(0.02)
        raise DownloadStopped()


def test_pausing_never_shuts_the_pc_down(settings, tmp_path, monkeypatch):
    from udp import system
    calls = []
    monkeypatch.setattr(system, "shutdown_pc", lambda *a: calls.append("shutdown"))
    settings.scheduler.enabled, settings.scheduler.after_queue_done = True, "shutdown"
    m = DownloadManager(settings, Database(tmp_path / "t.db"))
    try:
        m.engines["http"] = _Slow
        m.kind_detector = lambda u: "http"
        it = m.add("http://example.invalid/big.iso")
        assert wait_for(lambda: it.status == Status.DOWNLOADING.value)
        m.pause(it.id)
        assert wait_for(lambda: it.status == Status.PAUSED.value)
        time.sleep(1.5)
        assert calls == []                                    # (Phase 25 and earlier: "shutdown")
    finally:
        m.shutdown()


def test_finishing_the_queue_still_shuts_down(server, settings, tmp_path, monkeypatch):
    from udp import system
    calls = []
    monkeypatch.setattr(system, "shutdown_pc", lambda *a: calls.append("shutdown"))
    settings.scheduler.enabled, settings.scheduler.after_queue_done = True, "shutdown"
    m = DownloadManager(settings, Database(tmp_path / "t.db"))
    try:
        it = m.add(f"{server}/q/done.bin?size={MB}")
        assert wait_for(lambda: it.status == Status.COMPLETED.value)
        assert wait_for(lambda: calls == ["shutdown"], 5)
        assert it.cookies == ""
    finally:
        m.shutdown()


def test_phone_links_never_borrow_browser_logins(settings, tmp_path):
    m = DownloadManager(settings, Database(tmp_path / "t.db"), autostart_loop=False)
    asked = []
    m.cookie_source = lambda url: (asked.append(url), ("sid=1", "UA"))[1]
    it = DownloadItem(url="https://bank.example.com/statement.pdf", source="remote")
    m._browser_login(it)
    assert asked == [] and it.session_cookies == ""
    it2 = DownloadItem(url="https://bank.example.com/statement.pdf")
    m._browser_login(it2)
    assert asked and it2.session_cookies == "sid=1"


def test_scheduler_catches_up_after_sleep(settings, tmp_path):
    m = DownloadManager(settings, Database(tmp_path / "t.db"), autostart_loop=False)
    now = dt.datetime(2026, 10, 7, 2, 40)
    m._sched_last = dt.datetime(2026, 10, 7, 1, 30)                 # asleep from 01:30 to 02:40
    assert m._due("02:00", now) == "2026-10-07"
    m._sched_last = dt.datetime(2026, 10, 6, 22, 0)                 # asleep far too long: no late surprise
    assert m._due("02:00", dt.datetime(2026, 10, 7, 9, 0)) is None


def test_checksum_mismatch_fails_and_quarantines(server, settings, tmp_path):
    from udp.postprocess import PostProcessor
    m = DownloadManager(settings, Database(tmp_path / "t.db"))
    m.postprocessors.append(PostProcessor())
    try:
        it = m.add(f"{server}/q/c.exe?size={MB}", expected_checksum="sha256:" + "0" * 64)
        assert wait_for(lambda: it.status == Status.FAILED.value)
        assert it.filename.endswith(".checksum-failed") and os.path.exists(it.path)
    finally:
        m.shutdown()


# ============================================================ FTP
def test_ftp_download_and_resume(settings, tmp_path):
    pytest.importorskip("pyftpdlib")
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.servers import FTPServer
    root = tmp_path / "ftp"
    root.mkdir()
    data = os.urandom(2 * MB)
    (root / "big.bin").write_bytes(data)
    auth = DummyAuthorizer()
    auth.add_user("me", "p@ss", str(root), perm="elr")
    handler = type("H", (FTPHandler,), {"authorizer": auth})
    srv = FTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, kwargs={"timeout": 0.2}, daemon=True).start()
    try:
        from udp.engine.ftp_engine import FtpDownloader
        url = f"ftp://me:p%40ss@127.0.0.1:{srv.address[1]}/big.bin"
        item = DownloadItem(url=url)
        # pretend a first try stopped after 700 KB: the rest is fetched with REST
        os.makedirs(settings.download_dir, exist_ok=True)
        part = os.path.join(settings.download_dir, "big.bin.udpart")
        open(part, "wb").write(data[:700_000])
        item.save_dir, item.filename, item.part_path = settings.download_dir, "big.bin", part
        path = FtpDownloader(item, settings).run()
        assert open(path, "rb").read() == data
    finally:
        srv.close_all()


def test_unknown_link_kind_fails_fast(settings):
    from udp.engine.http_engine import DownloadError, HttpDownloader
    t = time.time()
    with pytest.raises(DownloadError):
        HttpDownloader(DownloadItem(url="gopher://example.com/x"), settings).run()
    assert time.time() - t < 5                                          # (before: ~3 minutes of retries)


# ============================================================ network doors
def test_dlna_refuses_dns_rebinding_and_has_no_cors(tmp_path):
    import http.client
    from udp.dlna import MediaServer, _object_id
    (tmp_path / "v.mp4").write_bytes(b"x" * 100)
    srv = MediaServer(str(tmp_path), port=0)
    assert srv.start()
    try:
        def get(host):
            c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            c.request("GET", f"/media/{_object_id('v.mp4')}/v.mp4", headers={"Host": host})
            r = c.getresponse()
            r.read()
            return r.status, r.getheader("Access-Control-Allow-Origin")
        assert get(f"127.0.0.1:{srv.port}") == (200, None)
        assert get(f"evil.example.com:{srv.port}")[0] == 403
    finally:
        srv.stop()


def test_remote_pin_rules(settings):
    from udp import remote
    settings.remote_pin = "12"
    rs = remote.RemoteServer(manager=None, settings=settings)
    assert settings.remote_pin.isdigit() and len(settings.remote_pin) == 6       # weak PIN replaced
    for n in range(remote.MAX_FAILS_ALL):
        rs.check_pin("000000" if settings.remote_pin != "000000" else "111111", f"10.0.0.{n}")
    ok, msg = rs.check_pin(settings.remote_pin, "10.0.1.1")
    assert not ok and "wait" in msg                                           # many addresses → all locked


# ============================================================ files
def test_mark_of_the_web_text():
    from udp import system
    z = system.zone_identifier("https://u:pw@dl.example.com/a.exe", "https://example.com/page")
    assert "ZoneId=3" in z and "u:pw" not in z and "HostUrl=https://dl.example.com/a.exe" in z


def test_zip_bomb_and_sibling_path_are_refused(tmp_path):
    from pathlib import Path

    from udp import postprocess
    with pytest.raises(ValueError):
        postprocess._safe_target(Path(tmp_path / "dest"), "../dest2/evil.exe")
    bomb = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.bin", b"\0" * (5 * MB))
    old = postprocess.BOMB_MIN
    postprocess.BOMB_MIN = 1 * MB                                     # (a 5 MB "bomb" is enough for the test)
    try:
        with pytest.raises(postprocess.ArchiveTooBig):
            postprocess.extract_archive(str(bomb))
    finally:
        postprocess.BOMB_MIN = old
    assert not (tmp_path / "bomb").exists()                           # nothing half-extracted left


def test_settings_survive_bad_values_and_a_damaged_file(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path))
    from udp import config, paths
    config.reset_cache()
    s = config.Settings.from_dict({"max_parallel": "4", "verify_ssl": "false", "timeout": [1], "queues": "x"})
    assert (s.max_parallel, s.verify_ssl, s.timeout, s.queues) == (4, False, 30, [])
    s.max_parallel = 7
    config.save(s)
    config.save(s)                                                    # (the second save makes the backup)
    paths.settings_file().write_text("{ broken")
    config.reset_cache()
    assert config.load().max_parallel == 7                            # restored from settings.json.bak
    assert list(tmp_path.glob("settings.damaged-*.json"))
    config.reset_cache()


def test_iptv_cache_has_no_password(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path))
    from udp import iptv
    src = {"kind": "xtream", "url": "http://tv.example", "user": "me", "password": "s3cr#t"}
    text = json.dumps({"channels": [{"url": "http://tv.example/live/me/s3cr%23t/1.ts"}]})
    hidden = iptv._hide_password(text, src)
    assert "s3cr" not in hidden and iptv._show_password(hidden, src) == text


def test_webdav_refuses_a_password_over_plain_http_to_the_internet(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path))
    from udp.library import Library
    lib = Library(tmp_path / "lib.db")
    with pytest.raises(ValueError):
        lib.sync_webdav("http://dav.example.com/books", "me", "pw")


def test_torrents_use_the_proxy():
    from udp.engine.torrent_engine import proxy_settings
    p = proxy_settings("socks5://u:p@10.0.0.2:1080")
    assert p["proxy_hostname"] == "10.0.0.2" and p["proxy_peer_connections"] and not p["enable_upnp"]
    assert proxy_settings("") == {}


def test_updated_ytdlp_is_loaded_from_its_zip(tmp_path, monkeypatch):
    import hashlib
    import sys
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("UDP_YTDLP_OVERRIDE_TEST", "1")
    from udp.engine import media_engine as me
    folder = me.ytdlp_override_dir()
    z = folder / "yt-dlp.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("yt_dlp/__init__.py", "FROM_ZIP = True\n")
        f.writestr("yt_dlp/version.py", "__version__ = '2099.01.01'\n")
    (folder / "state.json").write_text(json.dumps({"version": "2099.01.01", "exe": me._exe_stamp(),
                                                   "sha256": hashlib.sha256(z.read_bytes()).hexdigest()}))
    saved = {k: v for k, v in sys.modules.items() if k == "yt_dlp" or k.startswith("yt_dlp.")}
    for k in saved:
        del sys.modules[k]
    before = list(sys.meta_path)
    try:
        assert me.use_updated_ytdlp() == "2099.01.01"
        import yt_dlp
        import yt_dlp.version
        assert getattr(yt_dlp, "FROM_ZIP", False) and yt_dlp.version.__version__ == "2099.01.01"
    finally:
        sys.meta_path[:] = before
        for k in [k for k in sys.modules if k == "yt_dlp" or k.startswith("yt_dlp.")]:
            del sys.modules[k]
        sys.modules.update(saved)


def test_single_instance_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path))
    import subprocess
    import sys
    from udp import system
    assert system.claim_single_instance("UdpTest")
    code = ("import sys; sys.path.insert(0, %r); from udp import system; "
            "print(system.claim_single_instance('UdpTest'))" % os.getcwd())
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={**os.environ, "UDP_DATA_DIR": str(tmp_path)}).stdout.strip()
    assert out == "False"
