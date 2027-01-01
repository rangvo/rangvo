"""Phase 24 – download workflows: logins from the browser, auto-convert and folder rules, auto-pause and queues,
DLNA, the automation API and the command line."""
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXT_ID = "lnbgbkjeadcheohbkmajdkikkpklblfg"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("UDP_DATA_DIR", str(d))
    from udp import config
    config.reset_cache()
    yield d
    config.reset_cache()


@pytest.fixture
def app(data_dir):
    from udp.server import LocalServer
    got = []
    srv = LocalServer(0, on_add=got.append)
    assert srv.start_ipc()
    srv.got = got
    yield srv
    srv.stop()


def _wait(cond, secs=15.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


# ====================================================================== 3.1 logins from the browser
def _frame(msg):
    data = json.dumps(msg).encode()
    return struct.pack("<I", len(data)) + data


def _read_frame(stream):
    n = struct.unpack("<I", stream.read(4))[0]
    return json.loads(stream.read(n))


def test_the_app_asks_the_browser_for_one_sites_login(app, data_dir):
    env = dict(os.environ, UDP_DATA_DIR=str(data_dir), PYTHONPATH=str(ROOT))
    host = subprocess.Popen([sys.executable, str(ROOT / "main.py"), f"chrome-extension://{EXT_ID}/"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
    try:
        host.stdin.write(_frame({"cmd": "link", "browser": "Chrome"}))
        host.stdin.flush()
        assert _wait(lambda: app.browsers.browsers() == ["Chrome"])
        asked = []

        def extension():                    # plays the browser extension: answers what the app asks
            while True:
                try:
                    m = _read_frame(host.stdout)
                except Exception:  # noqa: BLE001
                    return
                asked.append(m)
                host.stdin.write(_frame({"id": m["id"], "cookies": "sid=abc" if "example.com" in m["url"] else "",
                                         "user_agent": "BrowserUA"}))
                host.stdin.flush()
        threading.Thread(target=extension, daemon=True).start()
        assert app.browsers.cookies_for("https://example.com/files/a.zip") == ("sid=abc", "BrowserUA")
        assert asked[-1] == {"cmd": "cookies", "id": asked[-1]["id"], "url": "https://example.com/files/a.zip"}
        assert app.browsers.cookies_for("https://example.com/files/b.zip") == ("sid=abc", "BrowserUA")
        assert len(asked) == 1                                       # (same site: from memory)
        assert app.browsers.cookies_for("https://other.org/x.zip") == ("", "")
        assert app.browsers.cookies_for("ftp://example.com/x") == ("", "")   # only web links are asked about
        assert len(asked) == 2
    finally:
        host.stdin.close()
        host.wait(10)
    assert host.returncode == 0
    assert _wait(lambda: app.browsers.cookies_for("https://new.example.net/") == ("", "") and app.browsers.browsers() == [])


def test_link_host_ends_when_the_app_is_not_running(data_dir):
    env = dict(os.environ, UDP_DATA_DIR=str(data_dir), PYTHONPATH=str(ROOT))
    out = subprocess.run([sys.executable, str(ROOT / "main.py"), f"chrome-extension://{EXT_ID}/"],
                         input=_frame({"cmd": "link"}), capture_output=True, env=env, timeout=60)
    assert out.returncode == 0 and out.stdout == b""


def test_downloads_use_the_browser_login_without_saving_it(tmp_path, data_dir):
    from udp.config import Settings
    from udp.db import Database
    from udp.manager import DownloadManager
    seen = []

    class Engine:
        def __init__(self, item, settings, limiter, stop):
            self.item = item

        def run(self):
            seen.append((self.item.url, self.item.request_cookies, self.item.request_user_agent))
            p = tmp_path / "f.bin"
            p.write_bytes(b"x")
            return str(p)

    db = Database()
    m = DownloadManager(Settings(download_dir=str(tmp_path)), db)
    m.engines = {k: Engine for k in m.engines}
    m.cookie_source = lambda url: ("sid=1", "UA/1") if "site.test" in url else ("", "")
    a = m.add("https://site.test/a.bin", kind="http", resolved=True)
    b = m.add("https://site.test/b.bin", kind="http", resolved=True, cookies="mine=2")
    assert _wait(lambda: len(seen) == 2)
    assert ("https://site.test/a.bin", "sid=1", "UA/1") in seen
    assert ("https://site.test/b.bin", "mine=2", "") in seen          # its own cookies win
    m.settings.browser_logins = False
    c = m.add("https://site.test/c.bin", kind="http", resolved=True)
    assert _wait(lambda: len(seen) == 3) and seen[-1][1] == ""
    m.shutdown()
    raw = json.dumps([i.to_dict() for i in Database().load_all()])
    assert "sid=1" not in raw and "UA/1" not in raw                  # never saved
    assert {a.id, b.id, c.id} <= {i.id for i in Database().load_all()}


def _chromium():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return None
    for d in Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/pw-browsers")).glob("chromium-*"):
        return d
    return None


@pytest.mark.skipif(sys.platform == "win32" or _chromium() is None, reason="needs Playwright's Chromium (Linux)")
def test_real_chromium_shares_one_sites_login(app, data_dir, tmp_path):
    from playwright.sync_api import sync_playwright
    from udp import native_host
    files = native_host.manifests(data_dir / "native")
    profile = tmp_path / "profile"
    for d in (profile / "NativeMessagingHosts", Path.home() / ".config/chromium/NativeMessagingHosts"):
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy(files["chrome"], d / "com.udp.desktop.json")
    ext = ROOT / "browser_extension"
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), headless=False, env=env, args=[
            "--headless=new", f"--disable-extensions-except={ext}", f"--load-extension={ext}"])
        try:
            ctx.add_cookies([{"name": "sid", "value": "s3cret", "url": "https://files.example.com/"},
                             {"name": "other", "value": "no", "url": "https://elsewhere.example.org/"}])
            sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=30000)
            assert _wait(lambda: app.browsers.browsers() == ["Chrome"], 30)
            cookies, ua = app.browsers.cookies_for("https://files.example.com/report.pdf")
            assert cookies == "sid=s3cret" and "Chrome" in ua
            sw.evaluate("chrome.storage.local.set({shareLogins: false})")
            app.browsers._cache.clear()
            assert app.browsers.cookies_for("https://files.example.com/report.pdf") == ("", "")
        finally:
            ctx.close()


# ====================================================================== 3.2 / 3.3 rules after a download
class _Item:
    def __init__(self, url, kind="http", page_url="", referer=""):
        self.url, self.kind, self.page_url, self.referer = url, kind, page_url, referer
        self.id, self.finished_at, self.output_files = "item1", 1_700_000_000, []
        self.expected_checksum, self.auto_extract, self.convert_preset = "", False, ""
        self.save_dir = self.filename = ""


def test_folder_rules_pick_a_folder_and_a_name(tmp_path):
    from udp import rules
    f = tmp_path / "dl" / "Clip.MP4"
    f.parent.mkdir()
    f.write_bytes(b"x" * 2_000_000)
    item = _Item("https://cdn.example/v.mp4", page_url="https://www.youtube.com/watch?v=1")
    rs = [{"name": "docs", "category": "Documents", "folder": str(tmp_path / "docs")},
          {"name": "big", "min_mb": 50, "folder": str(tmp_path / "big")},
          {"name": "yt", "site": "youtube.com", "exts": "mp4, mkv", "folder": str(tmp_path / "{site}"),
           "rename": "{date} {name}"},
          {"name": "all", "folder": "Other"}]
    r = rules.match_folder(rs, item, str(f))
    assert r["name"] == "yt"
    import time as _time
    day = _time.strftime("%Y-%m-%d", _time.localtime(item.finished_at))     # (the app names by the PC's own date)
    assert rules.target_for(r, item, str(f), str(tmp_path)) == str(tmp_path / "youtube.com" / f"{day} Clip.MP4")
    (tmp_path / "youtube.com").mkdir()
    (tmp_path / "youtube.com" / f"{day} Clip.MP4").write_bytes(b"old")
    new = rules.apply_folder_rule(r, item, str(f), str(tmp_path))
    assert new == str(tmp_path / "youtube.com" / f"{day} Clip (1).MP4") and not f.exists()   # never overwrites
    other = _Item("https://example.org/a.mp4")
    g = tmp_path / "a.mp4"
    g.write_bytes(b"1")
    r = rules.match_folder(rs, other, str(g))
    assert r["name"] == "all" and rules.target_for(r, other, str(g), str(tmp_path / "D")) == str(tmp_path / "D" / "Other" / "a.mp4")
    assert rules.match_folder([{"enabled": False, "folder": "x"}, {"min_mb": "bad", "folder": "y"}], other, str(g)) is None
    # a {token} can't climb out of the folder
    evil = _Item("https://x.test/", page_url="https://x.test/")
    h = tmp_path / "..evil.txt"
    h.write_bytes(b"1")
    t = rules.target_for({"folder": str(tmp_path / "in" / "{name}")}, evil, str(h), str(tmp_path))
    assert os.path.dirname(os.path.dirname(t)) == str(tmp_path / "in")


def test_after_download_moves_then_queues_the_conversion(tmp_path):
    from udp.config import Settings
    from udp.postprocess import PostProcessor
    jobs = []

    class Conv:
        def add(self, job):
            jobs.append(job)
    s = Settings(download_dir=str(tmp_path))
    s.folder_rules = [{"exts": "heic", "folder": "Phone pictures"}]
    s.convert_rules = [{"enabled": True, "exts": "heic heif", "to": "jpg", "delete_source": True},
                       {"enabled": True, "exts": "webm", "to": "mp4_h264"},
                       {"enabled": True, "exts": "pdf", "to": "docx"}]
    f = tmp_path / "IMG_1.HEIC"
    f.write_bytes(b"x")
    item = _Item("https://p.example/IMG_1.HEIC")
    PostProcessor(Conv())(item, str(f), s)
    moved = tmp_path / "Phone pictures" / "IMG_1.HEIC"
    assert moved.exists() and item.save_dir == str(moved.parent) and item.filename == "IMG_1.HEIC"
    assert (jobs[-1].operation, jobs[-1].preset, jobs[-1].inputs, jobs[-1].options) == \
        ("image", "jpg", [str(moved)], {"delete_source": True})
    v = tmp_path / "talk.webm"
    v.write_bytes(b"x")
    PostProcessor(Conv())(_Item("https://v.example/talk.webm"), str(v), s)
    assert (jobs[-1].operation, jobs[-1].preset) == ("convert", "mp4_h264")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF")
    PostProcessor(Conv())(_Item("https://v.example/paper.pdf"), str(pdf), s)
    assert (jobs[-1].operation, jobs[-1].preset) == ("pdf_word", "docx")
    # a gallery: every picture is checked, nothing is moved
    pics = [tmp_path / f"g{i}.heic" for i in range(3)]
    for p in pics:
        p.write_bytes(b"x")
    g = _Item("https://gallery.example/", kind="gallery")
    g.output_files = [str(p) for p in pics]
    n = len(jobs)
    PostProcessor(Conv())(g, str(tmp_path), s)
    assert len(jobs) == n + 3 and all(p.exists() for p in pics)
    # the download's own conversion wins over the rules
    w = tmp_path / "x.webm"
    w.write_bytes(b"x")
    own = _Item("https://v.example/x.webm")
    own.convert_preset = "mp3"
    PostProcessor(Conv())(own, str(w), s)
    assert jobs[-1].preset == "mp3"


def test_picture_conversion_runs_and_can_delete_the_original(tmp_path, data_dir):
    from PIL import Image
    from udp.config import Settings
    from udp.converter import ConverterQueue, ConvertJob
    src = tmp_path / "pic.png"
    Image.new("RGB", (40, 30), "red").save(src)
    q = ConverterQueue(Settings())
    job = q.add(ConvertJob([str(src)], "image", "jpg", {"delete_source": True}))
    assert q.wait_idle(60)
    assert job.status == "completed", job.error
    assert job.output.endswith("pic.jpg") and os.path.exists(job.output) and not src.exists()
    assert job.title == "Convert picture: pic.png"
    q.shutdown()


def test_rules_editor_round_trip(data_dir):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from udp.config import Settings
    from udp.gui.rules_editor import RulesEditor
    s = Settings()
    ed = RulesEditor(s)
    assert ed.converts.rowCount() == 3 and ed.folders.rowCount() == 0     # (examples, switched off)
    ed._add_folder({"name": "Big", "min_mb": 500, "folder": "D:\\Big"})
    ed._add_folder({"name": "Empty"})                                       # (no folder, no name: dropped)
    ed.converts.cell(0, 0).setChecked(True)
    ed.save_into(s)
    assert s.folder_rules == [{"enabled": True, "name": "Big", "category": "", "exts": "", "site": "",
                               "min_mb": 500.0, "max_mb": 0.0, "folder": "D:\\Big", "rename": ""}]
    assert s.convert_rules[0] == {"enabled": True, "exts": "heic heif", "to": "jpg", "delete_source": False}
    assert RulesEditor(s).folders.rowCount() == 1


# ====================================================================== 3.4 busy PC, named queues
class _SlowEngine:
    """Downloads 'forever' until stopped (like a big file)."""
    runs = []

    def __init__(self, item, settings, limiter, stop):
        self.item, self.stop = item, stop

    def run(self):
        from udp.engine.http_engine import DownloadStopped
        _SlowEngine.runs.append(self.item.url)
        while not self.stop.is_set():
            time.sleep(0.02)
        raise DownloadStopped()


def _manager(tmp_path, **kw):
    from udp.config import Settings
    from udp.db import Database
    from udp.manager import DownloadManager
    m = DownloadManager(Settings(download_dir=str(tmp_path), **kw), Database())
    m.engines = {k: _SlowEngine for k in m.engines}
    _SlowEngine.runs = []
    return m


def test_busy_reason():
    from udp.busy import busy_reason, program_names
    from udp.config import Settings
    s = Settings(busy_enabled=True, busy_programs=program_names('"C:\\Games\\Valorant.exe", obs64'))
    assert s.busy_programs == ["valorant.exe", "obs64"]
    assert busy_reason(s, running={"explorer.exe"}, fullscreen=False) == ""
    assert busy_reason(s, running={"valorant.exe"}, fullscreen=False) == "valorant.exe is running"
    assert busy_reason(s, running={"obs64.exe"}, fullscreen=False) == "obs64 is running"
    assert busy_reason(s, running=set(), fullscreen=True) == "a full-screen program is running"
    s.busy_fullscreen = False
    assert busy_reason(s, running=set(), fullscreen=True) == ""
    s.busy_enabled = False
    assert busy_reason(s, running={"valorant.exe"}, fullscreen=True) == ""
    from udp import busy
    assert isinstance(busy.running_programs(), set) and busy.fullscreen_program() in (True, False)


def test_downloads_pause_while_a_game_runs_and_continue_afterwards(tmp_path, data_dir, monkeypatch):
    from udp import busy
    procs = {"explorer.exe"}
    monkeypatch.setattr(busy, "running_programs", lambda: procs)
    monkeypatch.setattr(busy, "fullscreen_program", lambda: False)      # (a film on the owner's own screen, 28 Dec 2026)
    m = _manager(tmp_path, busy_enabled=True, busy_programs=["game.exe"])
    a = m.add("https://x.test/a.bin", kind="http", resolved=True)
    assert _wait(lambda: a.status == "downloading")
    procs.add("game.exe")
    m._check_busy()
    assert m.busy == "game.exe is running"
    assert _wait(lambda: a.status == "queued" and not m.jobs)
    b = m.add("https://x.test/b.bin", kind="http", resolved=True, start_now=False)
    time.sleep(1.2)
    assert not m.jobs and b.status == "queued"                      # nothing new starts while busy
    m.start(b.id)                                                    # …unless the user starts it himself
    assert _wait(lambda: b.status == "downloading")
    procs.discard("game.exe")
    m._check_busy()
    assert m.busy == "" and _wait(lambda: a.status == "downloading")
    m.shutdown()


def test_slow_down_instead_of_pausing(tmp_path, data_dir, monkeypatch):
    from udp import busy
    monkeypatch.setattr(busy, "running_programs", lambda: {"game.exe"})
    m = _manager(tmp_path, busy_enabled=True, busy_programs=["game.exe"], busy_action="slow", busy_kbps=64,
                 speed_limit_kbps=500)
    a = m.add("https://x.test/a.bin", kind="http", resolved=True)
    assert _wait(lambda: a.status == "downloading")
    m._check_busy()
    m._apply_speed_rules()
    assert m.busy and m.effective_limit_kbps() == 64 and m.limiter.rate == 64 * 1024
    assert a.status == "downloading"                                  # (not paused)
    m.settings.speed_limit_kbps = 0
    assert m.effective_limit_kbps() == 64
    m.shutdown()


def test_named_queues_run_side_by_side(tmp_path, data_dir):
    import datetime as dt
    m = _manager(tmp_path, max_parallel=1)
    m.settings.queues = [{"name": "Night", "max_parallel": 2, "stopped": True, "start": "01:30", "stop": "06:00"}]
    main = [m.add(f"https://x.test/m{i}", kind="http", resolved=True, start_now=False) for i in range(2)]
    night = [m.add(f"https://x.test/n{i}", kind="http", resolved=True, start_now=False, queue="Night")
             for i in range(3)]
    assert _wait(lambda: main[0].status == "downloading")
    time.sleep(1.2)
    assert main[1].status == "queued" and all(i.status == "queued" for i in night)   # main: 1 at once; Night stopped
    m._run_queue_schedules(dt.datetime(2026, 10, 3, 1, 30))
    assert _wait(lambda: sum(i.status == "downloading" for i in night) == 2)
    time.sleep(1.0)
    assert sum(i.status == "downloading" for i in night) == 2 and main[1].status == "queued"
    m._run_queue_schedules(dt.datetime(2026, 10, 3, 6, 0))
    assert _wait(lambda: not any(i.status == "downloading" for i in night))
    assert all(i.status == "queued" for i in night) and main[0].status == "downloading"
    m.set_queue([night[2].id], "")
    assert night[2].queue == ""
    m.remove_queue("Night")
    assert m.queue_names() == [] and all(i.queue == "" for i in night)
    m.set_queue([main[1].id], "Nonexistent")
    assert main[1].queue == ""
    m.shutdown()


def test_queue_choice_in_the_downloads_list(tmp_path, data_dir, monkeypatch):
    from PySide6.QtWidgets import QApplication, QInputDialog
    QApplication.instance() or QApplication([])
    from udp.gui.downloads_view import DownloadsView
    from udp.gui.queues_dialog import QueuesDialog
    m = _manager(tmp_path)
    m.queue_running = False
    a = m.add("https://x.test/a", kind="http", resolved=True, start_now=False)
    b = m.add("https://x.test/b", kind="http", resolved=True, start_now=False)
    v = DownloadsView(m)
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("Weekend", True)))
    v._move_to_queue([b])                                           # "New queue…"
    assert m.queue_names() == ["Weekend"] and b.queue == "Weekend"
    v._queue_chosen(v.queue_box.findData("Weekend"))
    assert [i.id for i in v.model.rows] == [b.id]
    v._queue_chosen(v.queue_box.findData(""))
    assert [i.id for i in v.model.rows] == [a.id]
    d = QueuesDialog(m)
    d.table.cellWidget(0, 0).setText("Saturday")
    d.table.cellWidget(0, 1).setValue(3)
    d._save()
    assert m.settings.queues[0]["name"] == "Saturday" and m.settings.queues[0]["max_parallel"] == 3
    assert b.queue == "Saturday"                                   # (renamed with its downloads)
    v.refresh_queues()
    assert v.queue_box.findData("Saturday") > 0
    m.shutdown()


# ====================================================================== 3.5 DLNA
class _FakeTV:
    """A DLNA TV on this PC: device description + AVTransport / RenderingControl that record the calls."""

    def __init__(self, control_host="127.0.0.1"):
        import http.server
        import socketserver
        tv = self
        self.calls = []
        self.state = "STOPPED"

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = (f'<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device>'
                        f'<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>'
                        f'<friendlyName>Living room TV</friendlyName><modelName>UE55</modelName><serviceList>'
                        f'<service><serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>'
                        f'<controlURL>http://{control_host}:{tv.port}/avt</controlURL></service>'
                        f'<service><serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType>'
                        f'<controlURL>/rcs</controlURL></service></serviceList></device></root>').encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                import re as _re
                data = self.rfile.read(int(self.headers["Content-Length"])).decode()
                action = self.headers["SOAPAction"].strip('"').split("#")[1]
                tv.calls.append((self.path, action, data))
                out = ""
                if action == "Play":
                    tv.state = "PLAYING"
                elif action == "Pause":
                    tv.state = "PAUSED_PLAYBACK"
                elif action == "GetTransportInfo":
                    out = f"<CurrentTransportState>{tv.state}</CurrentTransportState>"
                elif action == "GetPositionInfo":
                    out = "<RelTime>0:01:05</RelTime><TrackDuration>01:30:00</TrackDuration>"
                body = (f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                        f'<u:{action}Response xmlns:u="x">{out}</u:{action}Response></s:Body></s:Envelope>').encode()
                assert _re.search(r"<InstanceID>0</InstanceID>", data)
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class S(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
        self.srv = S(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.location = f"http://127.0.0.1:{self.port}/desc.xml"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def test_casting_to_a_dlna_tv():
    from udp import dlna
    from udp.player_core import CastSession
    tv = _FakeTV()
    try:
        r = dlna.Renderer.from_description(tv.location, dlna._fetch(tv.location))
        assert r.cast_info.friendly_name == "Living room TV" and r.cast_info.model_name == "UE55 (DLNA)"
        assert r.rcs_url == f"http://127.0.0.1:{tv.port}/rcs"
        s = CastSession()
        s.connect(r)
        s.play("http://192.168.1.5:5000/tok/film & co.mkv", "video/x-matroska", "Film <1>")
        names = [c[1] for c in tv.calls]
        assert names[-3:] == ["Stop", "SetAVTransportURI", "Play"]
        set_uri = tv.calls[-2][2]
        assert "<CurrentURI>http://192.168.1.5:5000/tok/film &amp; co.mkv</CurrentURI>" in set_uri
        assert "video/x-matroska:DLNA.ORG_OP=01" in set_uri and "Film &amp;lt;1&amp;gt;" in set_uri
        assert s.position() == (65.0, 5400.0)
        s.toggle()
        assert tv.state == "PAUSED_PLAYBACK"
        s.seek(3725)
        assert "<Target>01:02:05</Target>" in tv.calls[-1][2]
        s.volume(0.4)
        assert tv.calls[-1][0] == "/rcs" and "<DesiredVolume>40</DesiredVolume>" in tv.calls[-1][2]
        s.stop()
        assert tv.calls[-1][1] == "Stop" and s.cast is None
    finally:
        tv.close()


def test_a_tv_description_cant_send_us_elsewhere():
    from udp import dlna
    tv = _FakeTV(control_host="10.9.9.9")                          # control address on another device
    try:
        assert dlna.Renderer.from_description(tv.location, dlna._fetch(tv.location)) is None
    finally:
        tv.close()
    with pytest.raises(ValueError):
        dlna._fetch("http://93.184.216.34/desc.xml")                # not a home-network address
    assert dlna.is_home_address("192.168.0.10") and dlna.is_home_address("fe80::1") and \
        not dlna.is_home_address("8.8.8.8")
    assert dlna.parse_ssdp(b"HTTP/1.1 200 OK\r\nLOCATION: http://192.168.0.9:1400/x.xml\r\nST: a\r\n\r\n")["location"] \
        == "http://192.168.0.9:1400/x.xml"


def _soap(url, action, args):
    import urllib.request
    body = "".join(f"<{k}>{v}</{k}>" for k, v in args.items())
    env = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
           f'<u:{action} xmlns:u="urn:schemas-upnp-org:service:ContentDirectory:1">{body}</u:{action}>'
           '</s:Body></s:Envelope>').encode()
    req = urllib.request.Request(url, data=env, headers={
        "Content-Type": "text/xml", "SOAPACTION": f'"urn:schemas-upnp-org:service:ContentDirectory:1#{action}"'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=5) as r:
        return r.read().decode()


def test_dlna_media_server_shows_only_media_in_the_folder(tmp_path):
    import html as _html
    import urllib.error
    import urllib.request
    from udp import dlna
    share = tmp_path / "Downloads"
    (share / "Video").mkdir(parents=True)
    (share / "Video" / "talk.mp4").write_bytes(b"0123456789" * 100)
    (share / "song.mp3").write_bytes(b"ID3" + b"x" * 50)
    (share / "notes.txt").write_text("private")
    (share / "half.mp4.udpart").write_bytes(b"x")
    (tmp_path / "secret.mp4").write_bytes(b"outside")
    srv = dlna.MediaServer(str(share), port=0, udn="1234")
    assert srv.start()
    srv.ip = "127.0.0.1"
    base = f"http://127.0.0.1:{srv.port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        desc = opener.open(base + "/description.xml", timeout=5).read().decode()
        assert "urn:schemas-upnp-org:device:MediaServer:1" in desc and "<UDN>uuid:1234</UDN>" in desc
        assert "<name>Browse</name>" in opener.open(base + "/ContentDirectory.xml", timeout=5).read().decode()
        root = _html.unescape(_soap(base + "/ctl/ContentDirectory", "Browse",
                                    {"ObjectID": "0", "BrowseFlag": "BrowseDirectChildren", "StartingIndex": 0,
                                     "RequestedCount": 0}))
        assert "<dc:title>Video</dc:title>" in root and "song.mp3" in root
        assert "notes.txt" not in root and "udpart" not in root and "<TotalMatches>2</TotalMatches>" in root
        vid_id = dlna._object_id("Video")
        sub = _html.unescape(_soap(base + "/ctl/ContentDirectory", "Browse",
                                   {"ObjectID": vid_id, "BrowseFlag": "BrowseDirectChildren"}))
        import re as _re
        url = _re.search(r'<res protocolInfo="http-get:\*:video/mp4:[^"]*" size="1000">([^<]+)</res>', sub).group(1)
        req = urllib.request.Request(url, headers={"Range": "bytes=10-19"})
        with opener.open(req, timeout=5) as r:
            assert r.status == 206 and r.read() == b"0123456789"
            assert r.headers["contentFeatures.dlna.org"].startswith("DLNA.ORG_OP=01")
        meta = _html.unescape(_soap(base + "/ctl/ContentDirectory", "Browse",
                                    {"ObjectID": "0", "BrowseFlag": "BrowseMetadata"}))
        assert "object.container.storageFolder" in meta and "<NumberReturned>1</NumberReturned>" in meta
        # nothing outside the folder, nothing that isn't media
        for rel in ("../secret.mp4", "notes.txt"):
            with pytest.raises(urllib.error.HTTPError) as e:
                opener.open(f"{base}/media/{dlna._object_id(rel)}/x", timeout=5)
            assert e.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as e:
            _soap(base + "/ctl/ContentDirectory", "Browse", {"ObjectID": dlna._object_id("../"),
                                                             "BrowseFlag": "BrowseDirectChildren"})
        assert e.value.code == 500
        # SSDP: answers searches for a media server, ignores the rest
        ans = srv.ssdp_answers(b'M-SEARCH * HTTP/1.1\r\nMAN: "ssdp:discover"\r\nST: '
                               b'urn:schemas-upnp-org:device:MediaServer:1\r\n\r\n')
        assert len(ans) == 1 and b"LOCATION: http://127.0.0.1:" in ans[0] and b"USN: uuid:1234::" in ans[0]
        assert len(srv.ssdp_answers(b'M-SEARCH * HTTP/1.1\r\nMAN: "ssdp:discover"\r\nST: ssdp:all\r\n\r\n')) == 5
        assert srv.ssdp_answers(b'M-SEARCH * HTTP/1.1\r\nMAN: "ssdp:discover"\r\nST: urn:x:printer\r\n\r\n') == []
        assert srv.ssdp_answers(b'NOTIFY * HTTP/1.1\r\nNTS: ssdp:alive\r\n\r\n') == []
    finally:
        srv.stop()


# ====================================================================== 3.6 automation API and command line
@pytest.fixture
def full_app(tmp_path, data_dir):
    """The app's doors with a real download manager (downloads never really start: _SlowEngine)."""
    from udp.server import LocalServer
    m = _manager(tmp_path, api_enabled=True, api_token="t" * 40, queues=[{"name": "Night", "max_parallel": 1}])
    m.queue_running = False
    srv = LocalServer(0, manager=m, settings=m.settings)
    assert srv.start_ipc() and srv.start()
    srv.m = m
    yield srv
    srv.stop()
    m.shutdown()


def _http(srv, method, path, body=None, token="t" * 40, headers=None):
    import urllib.error
    import urllib.request
    h = {"Content-Type": "application/json", **(headers or {})}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}{path}", method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_automation_api(full_app, tmp_path):
    srv, m = full_app, full_app.m
    assert _http(srv, "GET", "/api/v1/ping", token=None)[0] == 401
    assert _http(srv, "GET", "/api/v1/ping", token="wrong" * 8)[0] == 401
    assert _http(srv, "GET", "/api/v1/ping", headers={"Origin": "https://evil.example"})[0] == 403
    assert _http(srv, "GET", "/api/v1/ping", headers={"Origin": "chrome-extension://abc"})[0] == 403
    assert _http(srv, "GET", "/api/v1/ping") == (200, {"app": "UniversalDownloaderPro", "version": _version()})
    folder = str(tmp_path / "Films")
    code, r = _http(srv, "POST", "/api/v1/downloads", {"url": "https://x.test/film.mkv", "folder": folder,
                                                       "filename": "../Film.mkv", "start": False})
    assert code == 200 and r["count"] == 1
    item = m.items[r["ids"][0]]
    assert item.save_dir == folder and item.filename == "Film.mkv" and item.status == "queued"
    code, r2 = _http(srv, "POST", "/api/v1/downloads", {"urls": ["https://x.test/a.zip"], "queue": "Night"})
    night = m.items[r2["ids"][0]]
    assert night.queue == "Night"
    code, lst = _http(srv, "GET", "/api/v1/downloads")
    assert code == 200 and {d["id"] for d in lst["downloads"]} == {item.id, night.id}
    assert _http(srv, "GET", "/api/v1/downloads?status=paused")[1] == {"downloads": []}
    code, one = _http(srv, "GET", f"/api/v1/downloads/{item.id[:8]}")       # (a short id is enough)
    assert one["download"]["folder"] == folder and one["download"]["queue"] == "main"
    assert _http(srv, "POST", f"/api/v1/downloads/{item.id}/resume", {})[0] == 200
    assert _wait(lambda: item.status == "downloading")
    assert _http(srv, "POST", f"/api/v1/downloads/{item.id}/pause", {})[0] == 200
    assert _wait(lambda: item.status == "paused")
    assert _http(srv, "GET", "/api/v1/queues")[1]["queues"][1] == {"name": "Night", "running": True, "max_parallel": 1}
    assert _http(srv, "POST", "/api/v1/queues/Night/stop", {})[0] == 200 and not m.queue_running_for("Night")
    assert _http(srv, "POST", "/api/v1/queues/Nope/start", {})[0] == 404
    assert _http(srv, "DELETE", f"/api/v1/downloads/{night.id}")[0] == 200
    assert _wait(lambda: night.id not in m.items)
    assert _http(srv, "GET", "/api/v1/downloads/ffffffffff")[0] == 404
    assert _http(srv, "GET", "/api/v1/format-disk")[0] == 404
    # the old extension routes stay closed while their own switch is off
    assert _http(srv, "GET", "/ping", token=None, headers={"X-UDP": "1"})[0] == 404
    m.settings.api_enabled = False
    assert _http(srv, "GET", "/api/v1/ping")[0] == 404


def _version():
    from udp import __version__
    return __version__


def test_only_trusted_doors_manage_downloads_or_pick_folders(full_app, data_dir, tmp_path):
    from udp import ipc, native_host
    srv, m = full_app, full_app.m
    assert ipc.request({"cmd": "list"})["error"] == "forbidden"
    assert ipc.request({"cmd": "list", "_trusted": True})["downloads"] == []
    # the extension (native host) can't claim trust or choose a folder
    r = native_host.forward({"cmd": "add", "urls": ["https://x.test/e.exe"], "ask": False, "_trusted": True,
                             "folder": str(tmp_path / "Startup")})
    assert r == {"ok": True, "count": 1}
    item = next(iter(m.items.values()))
    assert item.save_dir == ""
    assert native_host.forward({"cmd": "list", "_trusted": True}) == {"error": "unknown request"}
    # the old HTTP route can't either
    srv.legacy = True
    code, r = _http(srv, "POST", "/add", {"urls": ["https://x.test/f.exe"], "ask": False, "_trusted": True,
                                          "folder": str(tmp_path)}, token=None, headers={"X-UDP": "1"})
    assert code == 200 and "ids" not in r
    assert all(i.save_dir == "" for i in m.items.values())
    assert _http(srv, "POST", "/api/v1/downloads", {"url": "https://x.test/g", "folder": "relative/dir"})[0] == 200
    assert all(i.save_dir == "" for i in m.items.values())                    # (only a full path is taken)


def test_command_line(full_app, data_dir, tmp_path, capsys, monkeypatch):
    from udp import cli
    m = full_app.m
    folder = tmp_path / "CLI"
    assert cli.main(["add", "https://x.test/one.iso", "https://x.test/two.iso", "--folder", str(folder),
                     "--later"]) == 0
    assert "Added 2 download(s): " in capsys.readouterr().out
    assert {i.save_dir for i in m.items.values()} == {str(folder)}
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "one.iso" in out and "two.iso" in out and "[main]" in out
    assert cli.main(["list", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    first = data[0]["id"]
    assert cli.main(["status", first[:8], "--json"]) == 0 and json.loads(capsys.readouterr().out)["id"] == first
    assert cli.main(["resume", first[:8]]) == 0
    assert _wait(lambda: m.items[first].status == "downloading")
    assert cli.main(["pause", "all"]) == 0
    assert _wait(lambda: m.items[first].status == "paused")
    assert cli.main(["queue", "stop", "Night"]) == 0 and not m.queue_running_for("Night")
    assert cli.main(["queues"]) == 0 and "Night" in capsys.readouterr().out
    assert cli.main(["remove", "nope1234"]) == 1
    assert cli.main(["remove", first]) == 0
    assert _wait(lambda: first not in m.items)
    with pytest.raises(SystemExit):
        cli.main(["frobnicate"])
    assert cli.main(["add", "https://x", "https://y", "--name", "x"]) == 1


def test_command_line_without_the_app(data_dir, monkeypatch, capsys):
    from udp import cli
    monkeypatch.setattr(cli, "_start_app", lambda: False)
    assert cli.main(["list"]) == 2
    assert "isn't running" in capsys.readouterr().err
    assert cli.main(["add", "https://x.test/a"]) == 2
    env = dict(os.environ, UDP_DATA_DIR=str(data_dir), PYTHONPATH=str(ROOT))
    out = subprocess.run([sys.executable, str(ROOT / "main.py"), "--cli", "list"], capture_output=True, text=True,
                         env=env, timeout=60)
    assert out.returncode == 2 and "isn't running" in out.stderr
