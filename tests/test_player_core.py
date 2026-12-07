"""Player logic: filters are checked by a real mpv engine, OpenSubtitles against a fake API,
the cast server with real HTTP range requests."""
import http.server
import json
import os
import struct
import subprocess
import threading
import time
import urllib.request

import pytest

from udp import player_core as pc
from udp.mpv_setup import load

mpv = load()
needs_mpv = pytest.mark.skipif(mpv is None, reason="libmpv not installed")


# ------------------------------------------------------------------ audio / video filters
def test_audio_filter_strings():
    assert pc.audio_filter(pc.AudioFx()) == ""
    fx = pc.AudioFx(eq_on=True, gains=list(pc.EQ_PRESETS["Bass boost"]), preamp=-3, widen=0.5, room=0.3,
                    normalize=True)
    af = pc.audio_filter(fx)
    assert af.startswith("lavfi=[volume=-3dB,equalizer=f=31:")
    assert "f=16000" not in af                      # 0 dB bands are skipped
    assert "extrastereo" in af and "aecho" in af and "dynaudnorm" in af and af.endswith("alimiter=limit=0.97]")
    assert all(len(v) == 10 for v in pc.EQ_PRESETS.values())


def test_video_filter_strings():
    assert pc.video_filter(pc.VideoFx()) == ""
    vf = pc.video_filter(pc.VideoFx(trim=5, crop="16/9", effects={"mirror", "blur", "motion"}))
    assert vf.startswith("lavfi=[crop=") and "hflip" in vf and "boxblur" in vf and "tblend" in vf
    props = pc.video_properties(pc.VideoFx(brightness=20, aspect="4:3", rotate=450, zoom_fill=True))
    assert props["brightness"] == 20 and props["video-aspect-override"] == "4:3"
    assert props["video-rotate"] == 90 and props["panscan"] == 1.0


@needs_mpv
def test_filters_run_in_mpv(sample_video):
    """Every preset, effect and adjustment is accepted by mpv while a video plays."""
    errors = []

    def log(level, prefix, text):
        if level in ("error", "fatal"):
            errors.append(f"{prefix}: {text}")
    p = mpv.MPV(vo="null", ao="null", log_handler=log, loglevel="error", keep_open="yes")
    try:
        p.play(str(sample_video))
        p.wait_until_playing(timeout=10)
        for name, gains in pc.EQ_PRESETS.items():
            p.af = pc.audio_filter(pc.AudioFx(eq_on=True, gains=list(gains), preamp=2, widen=1, room=1,
                                                normalize=True))
        for key in pc.EFFECTS:
            p.vf = pc.video_filter(pc.VideoFx(effects={key}, trim=3, crop="4/3"))
            time.sleep(0.05)
        for k, v in pc.video_properties(pc.VideoFx(brightness=30, contrast=-20, saturation=50, hue=10,
                                                   gamma=5, aspect="16:9", rotate=90, deinterlace=True)).items():
            p._set_property(k, v)
        p.speed = 2.0
        time.sleep(0.6)
        assert p.audio_pitch_correction is True          # speed changes keep the pitch
        assert p.vf and p.af and p.time_pos > 0 and p.brightness == 30
    finally:
        p.terminate()
    assert not errors, errors


# ------------------------------------------------------------------ subtitles
def _reference_hash(path):
    size = os.path.getsize(path)
    h = size
    with open(path, "rb") as f:
        for off in (0, size - 65536):
            f.seek(off)
            data = f.read(65536)
            for i in range(0, 65536, 8):
                h = (h + struct.unpack("<Q", data[i:i + 8])[0]) % (1 << 64)
    return "%016x" % h


def test_opensubtitles_hash(tmp_path):
    f = tmp_path / "movie.mkv"
    f.write_bytes(os.urandom(300_000))
    assert pc.opensubtitles_hash(str(f)) == _reference_hash(str(f))
    small = tmp_path / "s.mkv"
    small.write_bytes(b"x" * 1000)
    with pytest.raises(ValueError):
        pc.opensubtitles_hash(str(small))


@pytest.mark.parametrize("name,query", [
    ("The.Matrix.1999.1080p.BluRay.x264-GRP.mkv", "The Matrix 1999"),
    ("Some_Show.S02E05.720p.WEB-DL.mkv", "Some Show S02E05"),
    ("Holiday Video 1080p x265.mp4", "Holiday Video"),
])
def test_title_query(name, query):
    assert pc.title_query(name) == query


class FakeOS(http.server.BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        FakeOS.calls.append(("GET", self.path, dict(self.headers)))
        if self.path.startswith("/api/v1/subtitles"):
            return self._json(200, {"data": [
                {"attributes": {"language": "en", "download_count": 50, "moviehash_match": False,
                                "release": "Other.Release", "files": [{"file_id": 1, "file_name": "a.srt"}]}},
                {"attributes": {"language": "en", "download_count": 5, "moviehash_match": True,
                                "release": "Exact.Release", "files": [{"file_id": 2, "file_name": "b.srt"}]}}]})
        if self.path == "/files/b.srt":
            body = b"1\n00:00:00,500 --> 00:00:02,000\nHello Tanmoy\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        self._json(404, {"message": "nope"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        FakeOS.calls.append(("POST", self.path, dict(self.headers), body))
        port = self.server.server_address[1]
        if self.path == "/api/v1/login":
            if body.get("password") != "pw":
                return self._json(401, {"message": "bad login"})
            return self._json(200, {"token": "TOKEN", "base_url": f"http://127.0.0.1:{port}"})
        if self.path == "/api/v1/download":
            if body.get("file_id") == 99:
                return self._json(406, {"message": "You have downloaded your allowed 5 subtitles for 24h"})
            return self._json(200, {"link": f"http://127.0.0.1:{port}/files/b.srt", "file_name": "b.srt",
                                    "remaining": 4})
        self._json(404, {})


@pytest.fixture()
def fake_os():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOS)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    FakeOS.calls.clear()
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/v1"
    srv.shutdown()


def test_opensubtitles_search_and_download(fake_os, tmp_path):
    video = tmp_path / "sample.mkv"
    video.write_bytes(os.urandom(200_000))
    with pytest.raises(pc.SubtitleError):
        pc.OpenSubtitles("")
    os_ = pc.OpenSubtitles("KEY", "tanmoy", "pw", base=fake_os)
    res = os_.search(str(video), languages="en")
    assert [r["file_id"] for r in res] == [2, 1]              # the exact (hash) match first
    get = [c for c in FakeOS.calls if c[0] == "GET"][0]
    assert "moviehash=" in get[1] and get[2]["Api-Key"] == "KEY" and get[2]["User-Agent"].startswith("Rangvo v")
    assert "query=sample" in get[1]
    out = os_.download(2, str(tmp_path), video_path=str(video))
    assert os.path.basename(out) == "sample.srt" and "Hello Tanmoy" in open(out).read()
    post = [c for c in FakeOS.calls if c[1] == "/api/v1/download"][0]
    assert post[2]["Authorization"] == "Bearer TOKEN"
    with pytest.raises(pc.SubtitleError, match="limit"):
        os_.download(99, str(tmp_path))
    with pytest.raises(pc.SubtitleError, match="rejected"):
        pc.OpenSubtitles("KEY", "tanmoy", "wrong", base=fake_os).download(2, str(tmp_path))


@needs_mpv
def test_mpv_loads_subtitles_and_delay(sample_video, tmp_path):
    srt = tmp_path / "sample.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:03,000\nHello\n")
    p = mpv.MPV(vo="null", ao="null", keep_open="yes")
    try:
        p.play(str(sample_video))
        p.wait_until_playing(timeout=10)
        p.sub_add(str(srt))
        time.sleep(0.3)
        subs = [t for t in p.track_list if t["type"] == "sub"]
        assert subs and subs[0].get("external")
        p.sub_delay = 1.5
        assert abs(p.sub_delay - 1.5) < 1e-6
        audio = [t for t in p.track_list if t["type"] == "audio"]
        assert len(audio) == 1
    finally:
        p.terminate()


# ------------------------------------------------------------------ discs
def test_classify_discs(tmp_path):
    dvd = tmp_path / "dvd"
    (dvd / "VIDEO_TS").mkdir(parents=True)
    bd = tmp_path / "bd"
    (bd / "BDMV").mkdir(parents=True)
    vcd = tmp_path / "vcd"
    (vcd / "MPEGAV").mkdir(parents=True)
    (vcd / "MPEGAV" / "AVSEQ01.DAT").write_bytes(b"x")
    cd = tmp_path / "cd"
    cd.mkdir()
    (cd / "Track01.cda").write_bytes(b"x")
    assert pc.classify_disc(str(dvd)) == "dvd"
    assert pc.classify_disc(str(dvd / "VIDEO_TS")) == "dvd"
    assert pc.classify_disc(str(bd)) == "bluray"
    assert pc.classify_disc(str(vcd)) == "vcd"
    assert pc.classify_disc(str(cd)) == "audiocd"
    assert pc.classify_disc(str(tmp_path)) == "data"
    assert pc.disc_source(pc.Disc("dvd", str(dvd / "VIDEO_TS"))) == ("dvd://", {"dvd-device": str(dvd)})
    assert pc.disc_source(pc.Disc("bluray", str(bd))) == ("bd://", {"bluray-device": str(bd)})
    assert pc.disc_source(pc.Disc("vcd", str(vcd)))[0].endswith("AVSEQ01.DAT")


def test_parse_toc():
    def entry(num, lba, control=0):
        lba += 150
        m, rest = divmod(lba, 75 * 60)
        s, f = divmod(rest, 75)
        return bytes([0, (1 << 4) | control, num, 0, 0, m, s, f])
    data = struct.pack(">H", 0) + bytes([1, 3]) + entry(1, 0) + entry(2, 15000) + entry(3, 30000, 4) + entry(0xAA, 40000)
    tracks = pc.parse_toc(data)
    assert [(t.number, t.start, t.length, t.audio) for t in tracks] == [
        (1, 0, 15000, True), (2, 15000, 15000, True), (3, 30000, 10000, False)]
    assert tracks[0].seconds == 200


# ------------------------------------------------------------------ casting
def test_cast_compatibility():
    assert pc.cast_compatibility("a.mp4", "h264", "aac")[0]
    ok, msg = pc.cast_compatibility("a.mkv", "hevc", "aac")
    assert ok and "Google TV" in msg
    ok, msg = pc.cast_compatibility("a.avi", "mpeg4", "ac3")
    assert not ok and "avi" in msg and "ac3" in msg


def test_cast_server_ranges(tmp_path):
    f = tmp_path / "movie file.mp4"
    data = os.urandom(100_000)
    f.write_bytes(data)
    srv = pc.CastServer(host="127.0.0.1")
    try:
        url = srv.share(str(f), host="127.0.0.1")
        assert "movie%20file.mp4" in url
        with urllib.request.urlopen(url) as r:
            assert r.read() == data and r.headers["Accept-Ranges"] == "bytes"
        req = urllib.request.Request(url, headers={"Range": "bytes=1000-1999"})
        with urllib.request.urlopen(req) as r:
            assert r.status == 206 and r.read() == data[1000:2000]
            assert r.headers["Content-Range"] == "bytes 1000-1999/100000"
        req = urllib.request.Request(url, headers={"Range": "bytes=-500"})
        with urllib.request.urlopen(req) as r:
            assert r.read() == data[-500:]
        bad = url.rsplit("/", 2)[0] + "/wrongtoken/x.mp4"
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(bad)
    finally:
        srv.stop()


# ------------------------------------------------------------------ mpv download helper
def test_mpv_setup_extracts_dll(tmp_path, monkeypatch):
    import py7zr
    from udp import mpv_setup
    monkeypatch.setattr(mpv_setup, "find_7zip", lambda: None)            # plain archive: py7zr is enough
    src = tmp_path / "pkg"
    (src / "include").mkdir(parents=True)
    (src / "libmpv-2.dll").write_bytes(b"MZ fake dll")
    (src / "include" / "client.h").write_text("x")
    arc = tmp_path / "mpv-dev.7z"
    with py7zr.SevenZipFile(arc, "w") as z:
        z.writeall(src, arcname="")
    out = mpv_setup.extract_dll(str(arc), tmp_path / "bin", fetch_7zip=False)
    assert out.read_bytes() == b"MZ fake dll"
    assert mpv_setup.pick_asset([{"name": "mpv-dev-x86_64-v3-2026.7z", "browser_download_url": "v3"},
                                 {"name": "mpv-x86_64-2026.7z", "browser_download_url": "player"},
                                 {"name": "mpv-dev-x86_64-2026.7z", "browser_download_url": "dev"}]) == "dev"


def test_mpv_setup_handles_bcj2_archives(tmp_path):
    """The real mpv build is packed with the BCJ2 filter, which py7zr can't read (this failed on the first
    real install). 7-Zip must be used."""
    import shutil as sh
    from udp import mpv_setup
    seven = sh.which("7z") or sh.which("7za") or sh.which("7zz")
    if not seven:
        pytest.skip("7-Zip not installed")
    dll = os.urandom(400_000)
    (tmp_path / "libmpv-2.dll").write_bytes(b"MZ" + dll)
    arc = tmp_path / "mpv-dev.7z"
    subprocess.run([seven, "a", "-mf=BCJ2", str(arc), str(tmp_path / "libmpv-2.dll")], check=True,
                   capture_output=True)
    listing = subprocess.run([seven, "l", "-slt", str(arc)], capture_output=True, text=True).stdout
    assert "BCJ2" in listing
    import py7zr
    with pytest.raises(Exception):                                     # the original bug
        with py7zr.SevenZipFile(arc) as z:
            z.extractall(tmp_path / "py7zr_try")
    out = mpv_setup.extract_dll(str(arc), tmp_path / "bin", fetch_7zip=False)
    assert out.read_bytes() == b"MZ" + dll


def test_dvd_main_title_and_audio_rip(tmp_path):
    from udp.tools import ffmpeg_exe
    vts = tmp_path / "MY_DVD" / "VIDEO_TS"
    vts.mkdir(parents=True)

    def vob(name, secs, freq):
        subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=352x288:rate=25",
                        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000", "-t", str(secs),
                        "-c:v", "mpeg2video", "-c:a", "mp2", "-f", "vob", str(vts / name)], check=True)
    vob("VTS_01_0.VOB", 1, 300)           # menu
    vob("VTS_01_1.VOB", 2, 440)           # main film, two parts
    vob("VTS_01_2.VOB", 2, 440)
    vob("VTS_02_1.VOB", 1, 600)           # an extra
    title = pc.dvd_main_title(str(tmp_path / "MY_DVD"))
    assert [os.path.basename(f) for f in title] == ["VTS_01_1.VOB", "VTS_01_2.VOB"]
    assert pc.classify_disc(str(tmp_path / "MY_DVD")) == "dvd"
    got = []
    out = pc.extract_audio(title, str(tmp_path / "out" / "MY_DVD.mp3"), "mp3", progress=got.append)
    from udp.converter import probe_media
    p = probe_media(out)
    assert p.has_audio and not p.has_video and 3.5 < p.duration < 4.6
    flac = pc.extract_audio(title[:1], str(tmp_path / "out" / "part.flac"), "flac")
    assert probe_media(flac).acodec == "flac"


def test_skins_build_complete_style_sheets():
    import re as _re
    from udp.gui import theme
    try:
        for name in theme.SKINS:
            assert theme.set_skin(name) == name
            qss = theme.build_qss()
            assert "{" in qss and theme.ACCENT in qss and theme.BG in qss
            assert not _re.search(r"\{[A-Z_]+\}", qss)            # every colour filled in
        assert theme.set_skin("No such skin") == "Clean"                 # (Phase 67: the default)
    finally:
        theme.set_skin("Dark")


def test_mpv_setup_uses_winrar_when_no_7zip(tmp_path, monkeypatch):
    """No 7-Zip, but WinRAR installed (the user's PC): WinRAR.exe x -ibck unpacks the engine."""
    import shutil as sh
    import stat
    from udp import mpv_setup, tools
    seven = sh.which("7z")
    if not seven or os.name == "nt":
        pytest.skip("needs 7z to build the archive and a POSIX shell for the fake WinRAR")
    (tmp_path / "libmpv-2.dll").write_bytes(b"MZ" + os.urandom(300_000))
    arc = tmp_path / "mpv-dev.7z"
    subprocess.run([seven, "a", "-mf=BCJ2", str(arc), str(tmp_path / "libmpv-2.dll")], check=True,
                   capture_output=True)
    wr = tmp_path / "WinRAR"
    wr.mkdir()
    log = tmp_path / "winrar_args.txt"
    fake = wr / "WinRAR.exe"                     # records its arguments, then unpacks like WinRAR would
    fake.write_text(f'#!/bin/sh\necho "$@" > "{log}"\nfor a; do last="$a"; done\n'
                    f'exec "{seven}" x -y -o"$last" "$5" >/dev/null\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(mpv_setup, "find_7zip", lambda: None)
    monkeypatch.setattr(tools, "winrar_dir", lambda: str(wr))
    out = mpv_setup.extract_dll(str(arc), tmp_path / "bin", fetch_7zip=False)
    assert out.read_bytes() == (tmp_path / "libmpv-2.dll").read_bytes()
    args = log.read_text().split()
    assert args[:5] == ["x", "-ibck", "-y", "-o+", str(arc)]


def test_extract_command_styles():
    from udp.tools import extract_command
    assert extract_command("C:/7-Zip/7z.exe", "a.rar", "out", "pw") == ["C:/7-Zip/7z.exe", "x", "-y", "-oout", "-ppw",
                                                                        "a.rar"]
    cmd = extract_command("C:/WinRAR/UnRAR.exe", "a.rar", "out")
    assert cmd[:5] == ["C:/WinRAR/UnRAR.exe", "x", "-y", "-o+", "-p-"] and cmd[-2] == "a.rar"
    assert cmd[-1] == "out" + os.sep
    assert "-ibck" in extract_command("C:/WinRAR/WinRAR.exe", "a.7z", "out")
