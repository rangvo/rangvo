"""Phase 126 (20 Dec 2026): a self-healing downloader – steps 1–3 of PHASE126_SELF_HEALING_CARD.md.

1. The cookie ladder: the extension's cookies → the browser's database → no cookies. A locked database (Brave open:
   "Could not copy Chrome cookie database") never fails a download any more.
2. Deno for YouTube: a tested engine (SHA-256), yt-dlp pointed at it, yt-dlp-ejs installed with yt-dlp.
3. The failure doctor: every error sorted into a type, one plain line, an automatic fix where one exists."""
from __future__ import annotations

import hashlib
import io
import os
import re
import sys
import zipfile
from pathlib import Path

import pytest

from udp import doctor, engines, packs
from udp.config import Settings
from udp.engine import media_engine as me
from udp.engine.http_engine import DownloadError
from udp.models import DownloadItem, Kind

from .conftest import Handler

ROOT = Path(__file__).resolve().parents[1]
LOCKED = "Could not copy Chrome cookie database. See  https://github.com/yt-dlp/yt-dlp/issues/7271  for more info"


@pytest.fixture()
def video_page(server, sample_video):
    Handler.static["/media/p126.mp4"] = (sample_video.read_bytes(), "video/mp4")
    Handler.pages["/page/p126"] = ('<html><head><title>Ladder Clip</title></head><body>'
                                   '<video controls><source src="/media/p126.mp4" type="video/mp4">'
                                   '</video></body></html>')
    return f"{server}/page/p126"


@pytest.fixture(autouse=True)
def _no_cookie_cache():
    me._BROWSER_DB.clear()
    yield
    me._BROWSER_DB.clear()


def _page_requests():
    return [r for r in Handler.requests if r["path"] == "/page/p126"]


def _locked(*a, **k):
    from yt_dlp.utils import DownloadError as YErr
    raise YErr(LOCKED)


# ================================================================== 1. the cookie ladder
def test_a_locked_browser_database_never_fails_the_download(video_page, settings, monkeypatch):
    """The owner's case: cookies from Brave while Brave is open. A REAL yt-dlp download still completes, without
    cookies, and the item says why."""
    import yt_dlp.cookies
    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", _locked)
    settings.cookies_from_browser = "brave"
    Handler.requests.clear()
    item = DownloadItem(url=video_page, kind=Kind.MEDIA.value, media_format="best")
    path = me.MediaDownloader(item, settings).run()
    assert os.path.exists(path) and Path(path).name == "Ladder Clip.mp4"
    assert _page_requests() and all(not r["cookie"] for r in _page_requests())
    assert "brave" in item.note.lower() and "cookies" in item.note.lower()


def test_the_extensions_cookies_win_even_with_cookies_from_browser_on(video_page, settings, monkeypatch):
    import yt_dlp.cookies

    def never(*a, **k):
        raise AssertionError("the browser's database must not be read when the extension gave this site's login")
    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", never)
    settings.cookies_from_browser = "brave"
    Handler.requests.clear()
    item = DownloadItem(url=video_page, kind=Kind.MEDIA.value, cookies="sid=from-extension", cookie_url=video_page)
    path = me.MediaDownloader(item, settings).run()
    assert os.path.exists(path)
    assert any("sid=from-extension" in (r["cookie"] or "") for r in _page_requests())


def test_the_native_port_answer_is_used_too(video_page, settings):
    """manager._browser_login puts the extension's answer in session_cookies – the ladder's first rung."""
    item = DownloadItem(url=video_page, kind=Kind.MEDIA.value)
    item.session_cookies, item.session_cookie_url = "port=1", video_page
    choice = me.cookie_ladder(settings, video_page, item)
    try:
        assert choice.source == "extension" and "port\t1" in Path(choice.file).read_text().replace(" ", "\t")
    finally:
        choice.close()


def test_a_readable_database_gives_only_this_sites_cookies(settings, monkeypatch):
    import http.cookiejar
    import yt_dlp.cookies
    from yt_dlp.cookies import YoutubeDLCookieJar

    def jar(*a, **k):
        j = YoutubeDLCookieJar()
        for dom, name in ((".example.com", "mine"), ("www.example.com", "also"), (".other.org", "theirs")):
            j.set_cookie(http.cookiejar.Cookie(0, name, "v", None, False, dom, True, dom.startswith("."), "/", False,
                                               False, None, False, None, None, {}))
        return j
    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", jar)
    settings.cookies_from_browser = "edge"
    choice = me.cookie_ladder(settings, "https://www.example.com/watch/1")
    try:
        text = Path(choice.file).read_text()
        assert choice.source == "browser" and "mine" in text and "also" in text and "theirs" not in text
    finally:
        choice.close()
    assert not os.path.exists(choice.file)                        # (the temporary file is always removed)


def test_a_link_from_the_phone_never_borrows_the_browsers_logins(settings, monkeypatch):
    import yt_dlp.cookies
    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser",
                        lambda *a, **k: pytest.fail("the remote must not read the browser's cookies"))
    settings.cookies_from_browser = "edge"
    item = DownloadItem(url="https://www.example.com/v", kind=Kind.MEDIA.value, source="remote")
    assert me.cookie_ladder(settings, item.url, item).source == "none"


def test_no_cookies_at_all_is_fine(settings):
    choice = me.cookie_ladder(settings, "https://example.com/v")
    assert choice.source == "none" and choice.file is None and choice.note == ""


def test_base_options_never_pass_cookiesfrombrowser():
    s = Settings(cookies_from_browser="brave")
    assert "cookiesfrombrowser" not in me.base_options(s)


def test_the_link_grabber_survives_a_locked_database(video_page, settings, monkeypatch):
    import yt_dlp.cookies
    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", _locked)
    settings.cookies_from_browser = "brave"
    info = me.get_info(video_page, settings)
    assert info.title.startswith("Ladder Clip")                   # (yt-dlp numbers HTML5 videos: " (1)")


def test_galleries_use_the_ladder(settings, monkeypatch):
    import yt_dlp.cookies
    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", _locked)
    from udp.engine.gallery_engine import GalleryDownloader
    settings.cookies_from_browser = "brave"
    g = GalleryDownloader(DownloadItem(url="https://www.instagram.com/p/x/", kind=Kind.GALLERY.value), settings)
    args, cookie_file = g._args(str(settings.download_dir))
    assert "--cookies-from-browser" not in args and cookie_file is None


# ================================================================== 2. Deno for YouTube
def test_deno_is_a_tested_engine():
    info = engines.ENGINES["deno"]
    assert info.kind == "download" and info.main_file == ("deno.exe" if sys.platform == "win32" else "deno")
    b = engines.BUILDS["deno"][-1]
    assert b.platform == "win32" and b.kind == "zip" and re.fullmatch(r"[0-9a-f]{64}", b.sha256)
    assert b.url.startswith("https://github.com/denoland/deno/releases/download/v") and b.version in b.url
    assert b.sha256 == "efdeb5d780faba02b4af2dddaaae6b360c188f97f0e43774df56e0240b7aeade"   # the release's own
    dl = next(p for p in packs.PACKS if p.id == "downloader")
    assert "deno" in dl.optional_engines and "yt_dlp_ejs" in dl.optional_modules and "yt-dlp-ejs" in dl.optional_pip


def test_deno_installs_into_the_store_and_yt_dlp_is_pointed_at_it(tmp_path, monkeypatch):
    root = tmp_path / "app"
    root.mkdir()
    monkeypatch.setattr(engines, "app_root", lambda: root)
    monkeypatch.setenv("UDP_ENGINE_ANY_OS", "1")
    monkeypatch.setenv("PATH", str(tmp_path))                     # (no Deno of the PC's own in the way)
    exe = engines.ENGINES["deno"].main_file
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(exe, "#!/bin/sh\necho deno 9.9.9\n")
    data = b.getvalue()
    (tmp_path / "deno.zip").write_bytes(data)
    monkeypatch.setitem(engines.BUILDS, "deno", [engines.Build("9.9.9", (tmp_path / "deno.zip").as_uri(),
                                                               hashlib.sha256(data).hexdigest(), "zip",
                                                               ((exe, exe),), platform="any")])
    assert me.deno_path() == ""
    assert "9.9.9 installed" in engines.install("deno")
    want = root / "engines" / "deno" / "9.9.9" / exe
    assert me.deno_path() == str(want)
    opts = me.base_options(Settings())
    assert opts["js_runtimes"] == {"deno": {"path": str(want)}}
    assert "ejs:github" in opts["remote_components"]
    import yt_dlp
    with yt_dlp.YoutubeDL(opts) as ydl:                          # (a real yt-dlp accepts the options)
        assert ydl.params["js_runtimes"]["deno"]["path"] == str(want)


class _FakeYdl:
    """Stands in for yt_dlp.YoutubeDL where a real site can't be reached (YouTube from a test)."""
    seen: list = []
    fail: list = []

    def __init__(self, opts):
        self.opts = opts
        _FakeYdl.seen.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        if _FakeYdl.fail:
            raise Exception(_FakeYdl.fail.pop(0))
        return {"title": "Clip", "ext": "mp4", "id": "x", "extractor_key": "Youtube"}

    def prepare_filename(self, info):
        return os.path.join(self.opts["paths"]["home"], "Clip.mp4")

    def process_ie_result(self, info, download=True):
        p = self.prepare_filename(info)
        Path(p).write_bytes(b"x" * 10)
        return {**info, "requested_downloads": [{"filepath": p}]}


@pytest.fixture()
def fake_ydl(monkeypatch):
    import yt_dlp
    _FakeYdl.seen, _FakeYdl.fail = [], []
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYdl)
    return _FakeYdl


def test_youtube_without_deno_installs_it_once(settings, fake_ydl, monkeypatch):
    have = {"deno": ""}
    installed = []
    monkeypatch.setattr(me, "deno_path", lambda: have["deno"])

    def install(eid, version=None, progress=None):
        installed.append(eid)
        have["deno"] = "/x/deno"
        return "Deno 2.9.9 installed."
    monkeypatch.setattr(engines, "install", install)
    item = DownloadItem(url="https://www.youtube.com/watch?v=abcdefghijk", kind=Kind.MEDIA.value)
    path = me.MediaDownloader(item, settings).run()
    assert os.path.exists(path) and installed == ["deno"]
    assert fake_ydl.seen[-1]["js_runtimes"] == {"deno": {"path": "/x/deno"}}
    item2 = DownloadItem(url="https://www.youtube.com/watch?v=bcdefghijkl", kind=Kind.MEDIA.value)
    me.MediaDownloader(item2, settings).run()
    assert installed == ["deno"]                                  # (only once)


def test_the_manual_rule_does_not_install_and_the_line_names_deno(settings, fake_ydl, monkeypatch):
    monkeypatch.setattr(me, "deno_path", lambda: "")
    monkeypatch.setattr(engines, "install", lambda *a, **k: pytest.fail("must not install"))
    settings.engine_updates = "manual"
    fake_ydl.fail = ["ERROR: [youtube] abcdefghijk: Requested format is not available. "
                     "Use --list-formats for a list of available formats"]
    item = DownloadItem(url="https://www.youtube.com/watch?v=abcdefghijk", kind=Kind.MEDIA.value)
    with pytest.raises(DownloadError) as e:
        me.MediaDownloader(item, settings).run()
    assert "Deno" in str(e.value) and "\n" not in str(e.value)


def test_the_exe_loads_yt_dlp_ejs_from_the_updated_zip(tmp_path):
    z = tmp_path / "yt-dlp.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("yt_dlp_ejs/__init__.py", "version = '0.9.0'\n")
    finder = me._ZipFirst(str(z))
    assert finder.find_spec("yt_dlp_ejs") is not None
    assert finder.find_spec("yt_dlp_ejs_other") is None and finder.find_spec("requests") is None


def test_yt_dlp_ejs_comes_with_yt_dlp():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^yt-dlp-ejs\b", req, re.M) and re.search(r"^yt-dlp>=2025\.11\.12", req, re.M)
    assert '"yt-dlp[default]"' in (ROOT / "setup.bat").read_text(encoding="utf-8")
    assert "collect_all('yt_dlp_ejs')" in (ROOT / "Rangvo.spec").read_text(encoding="utf-8")


def test_update_ytdlp_also_updates_ejs(monkeypatch):
    from udp import system
    calls = []
    monkeypatch.setattr(system, "pip_upgrade", lambda d: calls.append(d) or (True, f"{d} updated to 1."))
    ok, _msg = me.update_ytdlp()
    assert ok and calls == ["yt-dlp", "yt-dlp-ejs"]


# ================================================================== 3. the failure doctor
REAL = [   # (error text from udp.log / yt-dlp's own source, address, kind, tool)
    ("ERROR: [facebook] 1234: Cannot parse data; please report this issue on  https://github.com/yt-dlp/yt-dlp/issues"
     "?q= , filling out the appropriate issue template.", "https://www.facebook.com/reel/1234", "site_changed", ""),
    (LOCKED, "https://www.youtube.com/watch?v=x", "cookies", ""),
    ("ERROR: Unsupported URL: https://example.com/news/story", "https://example.com/news/story", "not_media", ""),
    ("ERROR: [generic] Unable to download webpage: HTTP Error 429: Too Many Requests", "https://vimeo.com/1",
     "rate_limited", ""),
    ("ERROR: [youtube] x: Sign in to confirm you’re not a bot. Use --cookies-from-browser or --cookies for the "
     "authentication.", "https://www.youtube.com/watch?v=x", "login", ""),
    ("ERROR: [youtube] x: Private video. Sign in if you've been granted access to this video",
     "https://www.youtube.com/watch?v=x", "login", ""),
    ("ERROR: [instagram] x: This content may be inappropriate: It's unavailable for certain audiences. Log in",
     "https://www.instagram.com/reel/x/", "login", ""),
    ("ERROR: [Netflix] x: This video is DRM protected", "https://example.com/v", "drm", ""),
    ("ERROR: [youtube] x: This video is available to this channel's members on level: Fans", "https://youtu.be/x",
     "drm", ""),
    ("ERROR: [youtube] x: Video unavailable. This video has been removed by the uploader",
     "https://www.youtube.com/watch?v=x", "gone", ""),
    ("ERROR: Unable to download webpage: HTTP Error 404: Not Found", "https://example.com/x", "gone", ""),
    ("ERROR: You have requested merging of multiple formats but ffmpeg is not installed. Aborting due to errors.",
     "https://vimeo.com/1", "missing_tool", "ffmpeg"),
    ("ERROR: Postprocessing: ffprobe and ffmpeg not found. Please install or provide the path using "
     "--ffmpeg-location", "https://vimeo.com/1", "missing_tool", "ffmpeg"),
    ("ERROR: [vimeo] 1: Unable to extract info section; please report this issue", "https://vimeo.com/1",
     "site_changed", ""),
    ("ERROR: [youtube] x: No video formats found!", "https://www.youtube.com/watch?v=x", "site_changed", ""),
    ("ERROR: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo failed>", "https://vimeo.com/1",
     "network", ""),
    ("ERROR: [download] Got error: The read operation timed out", "https://vimeo.com/1", "network", ""),
    ("Something nobody has seen before", "https://vimeo.com/1", "other", ""),
]


@pytest.mark.parametrize("text,url,kind,tool", REAL)
def test_every_error_gets_a_type_and_one_plain_line(text, url, kind, tool):
    d = doctor.diagnose(text, url)
    assert d.kind == kind and d.tool == tool, (d, text)
    assert d.kind in doctor.KINDS
    assert d.line and "\n" not in d.line and len(d.line) <= 220
    assert "report this issue" not in d.line.lower() and "ERROR:" not in d.line


def test_warnings_count_a_missing_js_runtime_on_youtube():
    w = ["[youtube] No supported JavaScript runtime could be found. Only deno is enabled by default; to use another "
         "runtime add  --js-runtimes RUNTIME[:PATH]  to your command/config."]
    d = doctor.diagnose("ERROR: [youtube] x: Requested format is not available", "https://www.youtube.com/watch?v=x",
                        w)
    assert d.kind == "missing_tool" and d.tool == "deno" and d.fix == "install_tool" and "Deno" in d.line


def test_the_fixes():
    assert doctor.diagnose(LOCKED, "https://a.com/v").fix == "no_cookies"
    assert doctor.diagnose("ffmpeg is not installed", "https://a.com/v").fix == "install_tool"
    for text in ("This video is DRM protected", "Video unavailable", "HTTP Error 429", "Sign in to confirm"):
        assert doctor.diagnose(text, "https://a.com/v").fix == ""        # (nothing is ever forced past)


def test_clean_error_keeps_its_old_promises():
    """test_phase39's promises, through the doctor: Facebook points at the login, a 404 is still a 404."""
    class YErr(Exception):
        pass
    fb = me._clean_error(YErr("ERROR: [facebook] 123: Cannot parse data"), "https://www.facebook.com/share/r/C/")
    assert "Use cookies from browser" in fb and "Facebook" in fb and "\n" not in fb
    assert "404" in me._clean_error(YErr("HTTP Error 404: Not Found"), "https://example.com/x")


def test_missing_ffmpeg_is_installed_and_the_download_retried(video_page, settings, monkeypatch):
    """A REAL yt-dlp run that needs FFmpeg (MP3) with FFmpeg 'missing': the doctor installs the tool (here: puts the
    real one back) and retries once – the download completes."""
    from udp import tools
    real = tools.ffmpeg_location_for_ytdlp
    state = {"have": False}
    monkeypatch.setattr(me, "ffmpeg_location_for_ytdlp",
                        lambda: real() if state["have"] else "/nowhere/ffmpeg-missing")
    asked = []

    def install_tool(tool, s):
        asked.append(tool)
        state["have"] = True
        return True
    monkeypatch.setattr(doctor, "install_tool", install_tool)
    item = DownloadItem(url=video_page, kind=Kind.MEDIA.value, media_format="audio_mp3")
    path = me.MediaDownloader(item, settings).run()
    assert path.endswith(".mp3") and os.path.getsize(path) > 1000 and asked == ["ffmpeg"]


def test_install_tool_respects_the_engine_rule(monkeypatch):
    got = []
    monkeypatch.setattr(engines, "install", lambda eid, *a, **k: got.append(eid) or "ok")
    s = Settings()
    s.engine_updates = "manual"
    assert doctor.install_tool("deno", s) is False and got == []
    s.engine_updates = "notify"
    assert doctor.install_tool("deno", s) is True and got == ["deno"]

    def broken(eid, *a, **k):
        raise engines.EngineError("isn't downloaded for this system")
    monkeypatch.setattr(engines, "install", broken)
    assert doctor.install_tool("ffmpeg", s) is False                 # (a failed install is no crash)


def test_the_link_grabber_shows_the_doctors_line(settings, monkeypatch):
    from udp import grabber

    def boom(url, s):
        raise DownloadError(me._clean_error(Exception("ERROR: [youtube] x: Video unavailable. This video has been "
                                                      "removed by the uploader"), url))
    monkeypatch.setattr(grabber, "get_info", boom)
    with pytest.raises(grabber.GrabError) as e:
        grabber.grab_page("https://www.youtube.com/watch?v=abcdefghijk", settings)
    assert str(e.value) == doctor.diagnose("Video unavailable. This video has been removed by the uploader",
                                           "https://www.youtube.com/watch?v=abcdefghijk").line
