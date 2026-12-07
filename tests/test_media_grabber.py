import os
import subprocess
import time
from pathlib import Path

import pytest

from udp.db import Database
from udp.engine.media_engine import MediaDownloader, format_options
from udp.grabber import fill_sizes, grab_page, links_from_html, links_from_text
from udp.manager import DownloadManager
from udp.models import DownloadItem, Kind, Status
from udp.tools import ffmpeg_exe

from .conftest import Handler

PAGE = """<html><head><base href="/files/"></head><body>
<a href="setup.exe">Installer</a>
<a href="report.pdf?x=1">Report</a>
<a href="/page/other">Another page</a>
<a href="https://www.youtube.com/watch?v=dQw4w9WgXcQ">Watch</a>
<a href="data.bin" download="custom name.bin">dl</a>
<img src="pic.jpg"><video src="clip.mp4"></video>
<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ"></iframe>
<script>var u = "https://cdn.example.com/movie.m3u8?token=1";</script>
<a href="setup.exe#frag">Dup</a>
</body></html>"""


def duration_of(path):
    r = subprocess.run([ffmpeg_exe(), "-i", str(path)], capture_output=True, text=True)
    import re
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def test_links_from_html_finds_files_and_videos():
    links = links_from_html(PAGE, "http://site.test/page/index.html")
    by = {l.url: l for l in links}
    assert "http://site.test/files/setup.exe" in by
    assert by["http://site.test/files/setup.exe"].category == "Programs"
    assert "http://site.test/files/report.pdf?x=1" in by
    assert by["http://site.test/files/clip.mp4"].category == "Video"
    assert by["https://www.youtube.com/watch?v=dQw4w9WgXcQ"].kind == Kind.MEDIA.value
    assert by["https://cdn.example.com/movie.m3u8?token=1"].kind == Kind.MEDIA.value
    assert by["http://site.test/files/data.bin"].name == "custom name.bin"
    assert "http://site.test/files/pic.jpg" not in by          # images off by default
    assert all("other" not in u for u in by)                    # plain pages ignored
    assert len([u for u in by if "setup.exe" in u]) == 1        # #fragment de-duplicated
    with_img = links_from_html(PAGE, "http://site.test/page/index.html", include_images=True)
    assert any(l.url.endswith("pic.jpg") for l in with_img)


def test_links_from_text():
    links = links_from_text("get http://a.test/x.zip, and https://youtu.be/dQw4w9WgXcQ.\n"
                            "also https://b.test/download?id=3")
    assert [l.kind for l in links] == ["http", "media", "http"]
    assert links[0].name == "x.zip"


def test_grab_page_with_sizes(server, settings):
    Handler.pages["/page/grab"] = ('<a href="/g/a.zip?size=12345">A</a>'
                                   '<a href="/dl.php?size=999&cd=attachment%3B%20filename%3D%22real.pdf%22">'
                                   'get.pdf</a>'.replace("dl.php", "dl.pdf"))
    links = grab_page(f"{server}/page/grab", settings)
    http = [l for l in links if l.kind == "http"]
    assert len(http) == 2
    fill_sizes(links, settings)
    sizes = sorted(l.size for l in http)
    assert sizes == [999, 12345]
    assert any(l.name == "real.pdf" for l in http)            # name from Content-Disposition
    assert any(l.source == "page" and not l.checked for l in links)   # generic video fallback


@pytest.fixture()
def video_page(server, sample_video):
    Handler.static["/media/sample.mp4"] = (sample_video.read_bytes(), "video/mp4")
    Handler.pages["/page/video"] = ('<html><head><title>My Test Clip</title></head><body>'
                                   '<video controls><source src="/media/sample.mp4" type="video/mp4">'
                                   '</video></body></html>')
    return f"{server}/page/video"


def test_media_engine_downloads_video_from_page(video_page, settings):
    item = DownloadItem(url=video_page, kind=Kind.MEDIA.value, media_format="best")
    path = MediaDownloader(item, settings).run()
    assert os.path.exists(path) and Path(path).name == "My Test Clip.mp4"
    assert Path(path).parent.name == "Video"
    assert 2.5 < duration_of(path) < 3.5
    assert item.downloaded == item.size == os.path.getsize(path)


def test_media_engine_audio_mp3(video_page, settings):
    item = DownloadItem(url=video_page, kind=Kind.MEDIA.value, media_format="audio_mp3")
    path = MediaDownloader(item, settings).run()
    assert path.endswith(".mp3") and Path(path).parent.name == "Music"
    assert 2.5 < duration_of(path) < 3.6
    leftovers = [n for n in os.listdir(Path(path).parent) if n.endswith((".part", ".mp4"))]
    assert not leftovers


def test_media_through_manager_with_custom_name(video_page, settings, tmp_path):
    m = DownloadManager(settings, Database(tmp_path / "m.db"))
    it = m.add(video_page, kind=Kind.MEDIA.value, filename="Holiday clip.mp4")
    end = time.time() + 60
    while time.time() < end and it.status not in (Status.COMPLETED.value, Status.FAILED.value):
        time.sleep(0.1)
    assert it.status == Status.COMPLETED.value, it.error
    assert it.filename == "Holiday clip.mp4"
    m.shutdown()


def test_format_options():
    assert format_options("1080")["format_sort"][0] == "res:1080"
    assert format_options("audio_mp3")["postprocessors"][0]["preferredcodec"] == "mp3"
    assert format_options("best")["merge_output_format"] == "mp4"


def test_manager_auto_detects_kind(settings, tmp_path):
    m = DownloadManager(settings, Database(tmp_path / "k.db"), autostart_loop=False)
    m.stop_queue()
    a = m.add("https://www.youtube.com/watch?v=dQw4w9WgXcQ", start_now=False)
    b = m.add("https://example.com/file.zip", start_now=False)
    c = m.add("https://www.facebook.com/share/r/18qe31ZLxq/", start_now=False)
    assert a.kind == "media" and b.kind == "http" and c.kind == "media"
    assert c.category == "Video"


# ---------------------------------------------------------------- share links (Facebook etc.)
def test_share_links_are_video_links():
    from udp.engine.media_engine import is_media_url
    assert is_media_url("https://www.facebook.com/share/r/18qe31ZLxq/")
    assert is_media_url("https://www.facebook.com/share/v/18qe31ZLxq/")
    assert is_media_url("https://fb.watch/abc123/")
    assert is_media_url("https://www.instagram.com/share/reel/abc/")
    assert not is_media_url("https://example.com/share/r/abc/")


def test_share_link_resolved_through_redirects_and_login_page(server, settings):
    from urllib.parse import quote
    from udp.engine.media_engine import follow_to_media
    reel = "https://www.facebook.com/reel/1234567890/"
    login = "https://www.facebook.com/login/?next=" + quote(reel, safe="")
    # share link -> (local hop) -> facebook login page carrying the reel in ?next=
    hop2 = f"/redirect?to={quote(login, safe='')}"
    start = f"{server}/redirect?to={quote(hop2, safe='')}"
    assert follow_to_media(start, settings) == reel
    # page that only reveals the video in og:url
    Handler.pages["/page/og"] = f'<html><head><meta property="og:url" content="{reel}"></head></html>'
    assert follow_to_media(f"{server}/page/og", settings) == reel


def test_grabber_gives_readable_error_when_site_refuses(server, settings):
    from udp.grabber import GrabError
    with pytest.raises(GrabError, match=r"refused the request \(HTTP 400\)"):
        grab_page(f"{server}/status/400", settings)
