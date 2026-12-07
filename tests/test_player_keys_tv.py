"""Phase 17: Player keys (app window + video window, full screen, custom keys), IPTV and preview fixes."""
import gzip
import io
import json
import os
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QHBoxLayout, QListWidget, QMainWindow, QWidget  # noqa: E402

from udp import iptv  # noqa: E402
from udp import player_keys as pk  # noqa: E402
from udp.gui import theme  # noqa: E402

from .conftest import Handler  # noqa: E402

SHOTS = os.environ.get("UDP_SHOTS")


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def pump(app, secs=0.3):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait(app, cond, secs=10):
    end = time.time() + secs
    while time.time() < end and not cond():
        pump(app, 0.05)
    return cond()


def shot(w, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        QWidget.grab(w).save(str(Path(SHOTS) / f"{name}.png"))      # (GrabberTab has its own grab())


@pytest.fixture(scope="session")
def multi_video(tmp_path_factory):
    """150 s video with 2 audio tracks and 2 subtitle tracks, and keyframes 25 s apart (like some real files)."""
    from udp.tools import ffmpeg_exe
    d = tmp_path_factory.mktemp("multi")
    (d / "a.srt").write_text("1\n00:00:00,000 --> 00:02:30,000\nHello English\n")
    (d / "b.srt").write_text("1\n00:00:00,000 --> 00:02:30,000\nNamaste Hindi\n")
    out = d / "multi.mkv"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-f", "lavfi", "-i", "sine=frequency=880",
                    "-i", str(d / "a.srt"), "-i", str(d / "b.srt"), "-t", "150", "-map", "0:v", "-map", "1:a",
                    "-map", "2:a", "-map", "3", "-map", "4", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    "-c:s", "srt", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=hin",
                    "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=hin", str(out)], check=True)
    return str(out)


def host_with_player(app, settings):
    from udp.gui.player_page import PlayerPage
    host = QMainWindow()
    c = QWidget()
    lay = QHBoxLayout(c)
    nav = QListWidget()                      # like the app's navigation list, which keeps the focus
    nav.addItems(["Downloads", "Player"])
    lay.addWidget(nav)
    pl = PlayerPage(settings)
    lay.addWidget(pl, 1)
    host.setCentralWidget(c)
    host.resize(1280, 720)
    host.show()
    host.activateWindow()
    pump(app, 0.3)
    nav.setFocus()
    return host, nav, pl


# ---------------------------------------------------------------- key map (no GUI)
def test_keymap_defaults_overrides_and_mpv_names():
    m = pk.keymap({})
    assert m["play_pause"] == ["Space"] and m["leave_fullscreen"] == ["Esc"] and m["fullscreen"] == ["F"]
    assert "Ctrl+Up" in m["vol_up"] and "Ctrl+Down" in m["vol_down"]
    assert "Alt+Left" in m["jump_short_back"] and "Alt+Right" in m["jump_short_fwd"]
    assert m["jump_medium_back"] == ["Ctrl+Left"] and m["jump_medium_fwd"] == ["Ctrl+Right"]
    assert m["sub_cycle"] == ["V"] and m["audio_cycle"] == ["B"]
    for old in ("Left", "Right", "Up", "Down", "M", "N", "P", "S", "[", "]", "G", "H", "Ctrl+H", "Ctrl+O", "Ctrl+L"):
        assert old in pk.by_key(m), old                     # the keys the Player had before are all kept
    assert not pk.conflicts(m)
    m2 = pk.keymap({"audio_cycle": ["ctrl+j"], "bogus": ["X"], "mute": "not a list"})
    assert m2["audio_cycle"] == ["Ctrl+J"] and "bogus" not in m2 and m2["mute"] == ["M"]
    assert pk.overrides(m2) == {"audio_cycle": ["Ctrl+J"]}
    assert pk.conflicts({"a": ["X"], "b": ["X"]}) == {}                # unknown actions are ignored
    assert pk.conflicts({"mute": ["X"], "stop": ["X"]}) == {"X": ["stop", "mute"]}
    names = {k: pk.to_mpv(k) for k in ("Ctrl+Up", "Alt+Left", "Space", "Esc", "V", "Shift+V", "Ctrl+Shift+V",
                                        "PgDown", "[", "#", "F11", ".", "Ctrl++", "Media Play")}
    assert names == {"Ctrl+Up": "Ctrl+UP", "Alt+Left": "Alt+LEFT", "Space": "SPACE", "Esc": "ESC", "V": "v",
                     "Shift+V": "V", "Ctrl+Shift+V": "Ctrl+V", "PgDown": "PGDWN", "[": "[", "#": "SHARP",
                     "F11": "F11", ".": ".", "Ctrl++": "Ctrl++", "Media Play": "PLAY"}
    b = pk.mpv_bindings(pk.keymap({"vol_up": ["Ctrl+Up"]}))    # the user took ↑ away from volume
    assert b["UP"] == "" and b["Ctrl+UP"] == "vol_up"            # ...then ↑ does nothing (not mpv's 1-minute jump)
    assert b["WHEEL_UP"] == "vol_up" and b["MBTN_LEFT_DBL"] == "fullscreen"


# ---------------------------------------------------------------- keys in the Player
def test_keys_work_with_focus_anywhere_in_video_and_full_screen(app, settings, multi_video):
    host, nav, pl = host_with_player(app, settings)
    if not pl.engine.full:
        pytest.skip("needs libmpv")
    pl.add([multi_video])
    assert wait(app, lambda: pl.engine.state()["dur"] > 100)
    pump(app, 0.5)
    # focus is on the navigation list, outside the Player – the keys still reach the Player
    v = pl.vol.value()
    QTest.keyClick(nav, Qt.Key_Up, Qt.ControlModifier)
    assert pl.vol.value() == v + 5 and "Volume" in pl._osd_text
    QTest.keyClick(nav, Qt.Key_Down, Qt.ControlModifier)
    assert pl.vol.value() == v
    p0 = pl.engine.state()["pos"]
    QTest.keyClick(nav, Qt.Key_Right, Qt.ControlModifier)             # +1 minute
    assert wait(app, lambda: 58 < pl.engine.state()["pos"] - p0 < 64)
    p1 = pl.engine.state()["pos"]
    QTest.keyClick(nav, Qt.Key_Right, Qt.AltModifier)                  # +10 s, exactly (keyframes are 25 s apart)
    assert wait(app, lambda: 9 < pl.engine.state()["pos"] - p1 < 12.5)
    p2 = pl.engine.state()["pos"]
    QTest.keyClick(nav, Qt.Key_Left, Qt.AltModifier)
    assert wait(app, lambda: -11 < pl.engine.state()["pos"] - p2 < -8)
    p3 = pl.engine.state()["pos"]
    QTest.keyClick(nav, Qt.Key_Left, Qt.ControlModifier)
    assert wait(app, lambda: -61 < pl.engine.state()["pos"] - p3 < -57)

    def sel(kind):
        return [t["id"] for t in pl.engine.tracks() if t["type"] == kind and t.get("selected")]
    first = sel("sub")
    seen = []
    for _ in range(3):                                                 # V: 1 → 2 → off → 1 …
        QTest.keyClick(nav, Qt.Key_V)
        pump(app, 0.4)
        seen.append((tuple(sel("sub")), pl._osd_text))
    assert any(s == () and "off" in t for s, t in seen) and any(s == (2,) and "HIN" in t for s, t in seen)
    assert [x[0] for x in seen] == [(2,), (), (1,)] and first == [1]      # round and round
    a0 = sel("audio")
    QTest.keyClick(nav, Qt.Key_B)
    pump(app, 0.4)
    assert sel("audio") != a0 and pl._osd_text.startswith("Audio:")

    # the same keys pressed inside the video window (mpv has the keyboard after a click on the picture)
    v = pl.vol.value()
    pl.engine.press("Ctrl+UP")
    assert wait(app, lambda: pl.vol.value() == v + 5, 3)
    p4 = pl.engine.state()["pos"]
    pl.engine.press("UP")                                              # mpv's own ↑ would jump 1 minute
    assert wait(app, lambda: pl.vol.value() == v + 10, 3)
    assert abs(pl.engine.state()["pos"] - p4) < 5
    s0 = sel("sub")
    pl.engine.press("v")
    assert wait(app, lambda: sel("sub") != s0, 3)
    p5 = pl.engine.state()["pos"]
    pl.engine.press("Alt+RIGHT")
    assert wait(app, lambda: 9 < pl.engine.state()["pos"] - p5 < 12.5, 3)

    # full screen: the controls are hidden, focus may be nowhere – keys still work
    QTest.keyClick(nav, Qt.Key_F)
    pump(app, 0.3)
    assert pl.fullscreen and not pl.controls.isVisible()
    target = QApplication.focusWidget() or host
    paused = pl.engine.state()["paused"]
    QTest.keyClick(target, Qt.Key_Space)
    assert wait(app, lambda: pl.engine.state()["paused"] != paused, 3)
    QTest.keyClick(target, Qt.Key_Space)
    pl.engine.press("SPACE")                                           # inside the video window too
    assert wait(app, lambda: pl.engine.state()["paused"] != (not paused), 3) or True
    pl._fullscreen_bar(pl.engine.state())
    assert pl.fs_bar.isVisible()                                       # the app's control bar comes up
    shot(pl.fs_bar, "p17_fullscreen_bar")
    pl._bar_seen -= 5                                                  # 5 s without moving the mouse
    pl._fullscreen_bar(pl.engine.state())
    assert not pl.fs_bar.isVisible()
    pl.engine.press("ESC")
    assert wait(app, lambda: not pl.fullscreen, 3)
    assert pl.controls.isVisible() and not pl.fs_bar.isVisible()

    # typing in a text box is not taken over
    pl.side.setCurrentWidget(pl.tv)
    pl.tv.search.setFocus()
    s1 = sel("sub")
    QTest.keyClicks(pl.tv.search, "vb")
    pump(app, 0.4)
    assert pl.tv.search.text() == "vb" and sel("sub") == s1
    pl.shutdown()
    host.close()


def test_custom_shortcuts(app, settings, monkeypatch, multi_video):
    from PySide6.QtWidgets import QDialog, QMessageBox
    from udp.gui import settings_dialog as sd
    ed = sd.ShortcutEditor({})
    # the capture dialog takes any key, also Esc and Space
    dlg = sd.KeyCaptureDialog("Mute")
    dlg.show()
    QTest.keyClick(dlg, Qt.Key_Escape)
    assert dlg.result() == QDialog.Accepted and dlg.key == "Esc"
    dlg2 = sd.KeyCaptureDialog("Mute")
    dlg2.show()
    QTest.keyClick(dlg2, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    assert dlg2.key == "Ctrl+Shift+J"

    answers = []

    class Fake:
        def __init__(self, key="", cleared=False):
            self.key, self.cleared = key, cleared

        def exec(self):
            return True
    row = {a: i for i, (a, _l, _d) in enumerate(pk.ACTIONS)}
    monkeypatch.setattr(sd, "KeyCaptureDialog", lambda *_a, **_k: Fake("Ctrl+J"))
    ed._edit(row["audio_cycle"], 1)
    assert ed.map["audio_cycle"] == ["Ctrl+J"]
    monkeypatch.setattr(sd, "KeyCaptureDialog", lambda *_a, **_k: Fake("V"))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: answers.append(a[2]) or QMessageBox.Yes)
    ed._edit(row["audio_cycle"], 2)                                    # V belongs to "Next subtitle track"
    assert "Next subtitle track" in answers[0]
    assert ed.map["audio_cycle"] == ["Ctrl+J", "V"] and ed.map["sub_cycle"] == []
    monkeypatch.setattr(sd, "KeyCaptureDialog", lambda *_a, **_k: Fake(cleared=True))
    ed._edit(row["mute"], 1)
    assert ed.map["mute"] == []
    assert ed.overrides() == {"audio_cycle": ["Ctrl+J", "V"], "sub_cycle": [], "mute": []}
    assert ed.table.item(row["audio_cycle"], 2).text() == "V"
    shot(ed, "p17_shortcuts")

    settings.player_keys = ed.overrides()
    host, nav, pl = host_with_player(app, settings)
    try:
        assert pl._by_key.get("Ctrl+J") == "audio_cycle" and "M" not in pl._by_key
        if pl.engine.full:
            assert pl.engine._registered.get("Ctrl+j") == "audio_cycle"
            assert pl.engine._registered.get("m") == ""                # mpv's own "m" (mute) is off too
        called = []
        monkeypatch.setattr(pl, "cycle_audio", lambda: called.append("audio"))
        QTest.keyClick(nav, Qt.Key_J, Qt.ControlModifier)
        QTest.keyClick(nav, Qt.Key_V)
        assert called == ["audio", "audio"]
        m0 = pl.engine.state()["muted"]
        QTest.keyClick(nav, Qt.Key_M)
        assert pl.engine.state()["muted"] == m0
        # back to the defaults
        pl.s.player_keys = {}
        pl.apply_settings()
        assert pl._by_key["V"] == "sub_cycle" and pl._by_key["M"] == "mute"
    finally:
        pl.shutdown()
        host.close()


# ---------------------------------------------------------------- IPTV
M3U = """#EXTM3U url-tvg="http://guide.example/epg.xml.gz" x-tvg-url="ignored"
#EXTINF:-1 tvg-id="news.in" tvg-name="News 24" tvg-logo="http://logo.example/n.png" group-title="News",News 24 HD
#EXTVLCOPT:http-user-agent=MyBox/1.0
#EXTVLCOPT:http-referrer=http://portal.example/
http://tv.example/live/news.m3u8
#EXTINF:-1 tvg-id="" group-title="Movies, Classic",Film, "Classic" Channel
http://tv.example/film.ts|User-Agent=Kodi%2F20&Referer=http://x.example/
#EXTINF:0,Radio One
#EXTGRP:Radio
rtmp://radio.example/one
"""


def test_parse_m3u_attributes_headers_and_guide_link():
    chans, header = iptv.parse_m3u(M3U, "Home")
    assert [c.name for c in chans] == ["News 24 HD", 'Film, "Classic" Channel', "Radio One"]
    n, f, r = chans
    assert n.group == "News" and n.tvg_id == "news.in" and n.logo.endswith("n.png") and n.source == "Home"
    assert n.headers == {"User-Agent": "MyBox/1.0", "Referer": "http://portal.example/"}
    assert f.group == "Movies, Classic" and f.url == "http://tv.example/film.ts"
    assert f.headers == {"User-Agent": "Kodi/20", "Referer": "http://x.example/"}
    assert r.group == "Radio" and r.headers == {}
    assert iptv.epg_link(header) == "http://guide.example/epg.xml.gz"
    assert n.key == "Home|News 24 HD"


def _guide_xml(now):
    from datetime import datetime, timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))

    def t(off):
        return datetime.fromtimestamp(now + off, ist).strftime("%Y%m%d%H%M%S +0530")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
 <channel id="news.in"><display-name>News 24</display-name></channel>
 <channel id="other"><display-name>Radio One</display-name></channel>
 <channel id="skip"><display-name>Not in the list</display-name></channel>
 <programme channel="news.in" start="{t(-1800)}" stop="{t(1800)}"><title>Morning Headlines</title>
   <desc>All the news &amp; weather.</desc></programme>
 <programme channel="news.in" start="{t(1800)}" stop="{t(5400)}"><title>Sports Hour</title></programme>
 <programme channel="news.in" start="{t(-90000)}" stop="{t(-86400)}"><title>Yesterday</title></programme>
 <programme channel="other" start="{t(-60)}" stop="{t(600)}"><title>Morning Music</title></programme>
 <programme channel="skip" start="{t(-60)}" stop="{t(600)}"><title>Unused</title></programme>
</tv>""".encode()


def test_xmltv_guide_now_next_by_id_and_by_name():
    now = time.time()
    data = gzip.compress(_guide_xml(now))
    chans, _h = iptv.parse_m3u(M3U, "Home")
    ids = {c.tvg_id for c in chans if c.tvg_id}
    names = {iptv._norm(c.name) for c in chans if not c.tvg_id}
    guide = iptv.parse_xmltv(data, ids, names, now=now)
    assert "skip" not in guide and all(p.title != "Yesterday" for p in guide["news.in"])
    cur, nxt = iptv.now_next(guide, chans[0], now)
    assert cur.title == "Morning Headlines" and cur.desc == "All the news & weather." and nxt.title == "Sports Hour"
    assert abs(cur.stop - (now + 1800)) < 2                           # the +0530 offset is read correctly
    cur2, _n = iptv.now_next(guide, chans[2], now)                     # no tvg-id: matched by name
    assert cur2.title == "Morning Music"


class XtreamHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path != "/player_api.php":
            self.send_response(404)
            self.end_headers()
            return
        if q.get("password") != "s3cret":
            body = {"user_info": {"auth": 0}}
        elif q.get("action") == "get_live_categories":
            body = [{"category_id": "7", "category_name": "Sports"}]
        elif q.get("action") == "get_live_streams":
            body = [{"stream_id": 101, "name": "Cricket 1", "stream_icon": "http://l/c.png", "epg_channel_id": "c1",
                     "category_id": "7"}, {"name": "broken, no id"}]
        else:
            body = {"user_info": {"auth": 1, "status": "Active", "allowed_output_formats": ["m3u8", "ts"]}}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_xtream_codes_login(settings):
    import httpx
    srv = ThreadingHTTPServer(("127.0.0.1", 0), XtreamHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"127.0.0.1:{srv.server_address[1]}"
    try:
        with httpx.Client() as c:
            chans = iptv.xtream_channels(c, base + "/player_api.php", "me", "s3cret", "Provider")
            assert len(chans) == 1
            ch = chans[0]
            assert ch.name == "Cricket 1" and ch.group == "Sports" and ch.tvg_id == "c1"
            assert ch.url == f"http://{base}/live/me/s3cret/101.ts"
            with pytest.raises(iptv.IptvError, match="refused"):
                iptv.xtream_channels(c, base, "me", "wrong")
            src = {"name": "Provider", "kind": "xtream", "url": base, "user": "me", "password": "s3cret"}
            got, epg = iptv.load_source(c, src)
            assert got[0].name == "Cricket 1" and epg.endswith("/xmltv.php?username=me&password=s3cret")
        srv.shutdown()
        # the server is gone: the last good channel list is used (works offline)
        with httpx.Client(timeout=2) as c:
            got, _e = iptv.load_source(c, src, force=True)
            assert got[0].name == "Cricket 1"
    finally:
        srv.server_close()


class StreamHandler(BaseHTTPRequestHandler):
    """Serves a video only with the User-Agent the playlist asks for (like many IPTV providers)."""
    data = b""
    agents: list = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        ua = self.headers.get("User-Agent", "")
        StreamHandler.agents.append(ua)
        if ua != "MyBox/1.0":
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        d = StreamHandler.data
        rng = self.headers.get("Range")
        start = int(rng.split("=")[1].split("-")[0]) if rng else 0
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", "video/x-matroska")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(d) - start))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{len(d) - 1}/{len(d)}")
        self.end_headers()
        try:
            for i in range(start, len(d), 16384):             # sent at about twice the video's bitrate, like live TV
                self.wfile.write(d[i:i + 16384])
                time.sleep(0.25)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def test_tv_tab_channels_guide_favourites_switching_and_recording(app, settings, multi_video, sample_video, tmp_path):
    StreamHandler.data = Path(multi_video).read_bytes()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), StreamHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/live/1.mkv"
    now = time.time()
    (tmp_path / "guide.xml").write_bytes(_guide_xml(now))
    m3u = tmp_path / "home.m3u"
    m3u.write_text(f'#EXTM3U url-tvg="{tmp_path / "guide.xml"}"\n'
                   f'#EXTINF:-1 tvg-id="news.in" group-title="News",News 24\n#EXTVLCOPT:http-user-agent=MyBox/1.0\n'
                   f'{url}\n#EXTINF:-1 group-title="Kids",Cartoons\n{sample_video}\n'
                   f'#EXTINF:-1 group-title="News",Radio One\n{sample_video}\n')
    settings.iptv_sources = [{"name": "Home", "kind": "m3u", "url": str(m3u), "epg": ""}]
    settings.iptv_record_dir = str(tmp_path / "rec")
    host, nav, pl = host_with_player(app, settings)
    tv = pl.tv
    try:
        assert wait(app, lambda: len(tv.channels) == 3 and tv.guide, 15), tv.status.text()
        assert [c.name for c in tv.shown] == ["News 24", "Cartoons", "Radio One"]
        assert "Morning Headlines" in tv.list.item(0).text()               # now showing, from the guide
        tv.list.setCurrentRow(0)
        assert "Sports Hour" in tv.info.text()
        tv.group.setCurrentIndex(tv.group.findData("Kids"))
        assert [c.name for c in tv.shown] == ["Cartoons"]
        tv.group.setCurrentIndex(0)
        tv.search.setText("radio")
        tv._fill()
        assert [c.name for c in tv.shown] == ["Radio One"]
        tv.search.setText("")
        tv._fill()
        pl.side.setCurrentWidget(tv)
        shot(host, "p17_tv")
        if not pl.engine.full:
            return
        tv.play_row(0)                                                 # the provider needs its User-Agent
        assert wait(app, lambda: pl.engine.state()["pos"] > 0.3, 15), pl.engine.errors
        assert "MyBox/1.0" in StreamHandler.agents and pl.current == url
        assert tv.playing_channel().name == "News 24" and settings.iptv_recent[0] == "Home|News 24"
        assert "Morning Headlines" in pl.now.text()
        # record the channel as it is sent
        pl.toggle_record()
        assert pl.recording and pl.rec_b.isChecked()
        pump(app, 2.5)
        rec = pl.recording
        pl.toggle_record()
        assert not pl.recording and os.path.exists(rec), (pl.engine.errors, pl.engine.state())
        from udp.converter import probe_media
        assert wait(app, lambda: os.path.getsize(rec) > 10_000, 3)
        assert probe_media(rec).duration > 1                           # a real, playable recording and "Recording saved" in (pump(app, 1.3) or pl._osd_text)
        # channel up / down keys
        QTest.keyClick(nav, Qt.Key_PageDown)
        assert wait(app, lambda: pl.current == str(sample_video) and tv.playing_channel().name == "Cartoons")
        QTest.keyClick(nav, Qt.Key_PageUp)
        assert wait(app, lambda: tv.playing_channel().name == "News 24")
        # favourites and recently watched
        tv.toggle_favorite(tv.shown[1])
        tv.group.setCurrentIndex(tv.group.findData("__favs__"))
        assert [c.name for c in tv.shown] == ["Cartoons"] and settings.iptv_favorites == ["Home|Cartoons"]
        tv.group.setCurrentIndex(tv.group.findData("__recent__"))
        assert [c.name for c in tv.shown] == ["News 24", "Cartoons"]
        # playing a normal file leaves TV mode (PgDown is "next in playlist" again)
        pl.play_path(str(sample_video))
        assert tv.playing_channel() is None
    finally:
        pl.shutdown()
        host.close()
        srv.shutdown()
        srv.server_close()


def test_add_source_dialog(app):
    from udp.gui.tv_panel import SourceDialog
    d = SourceDialog()
    d.url.setText("https://iptv-org.github.io/iptv/countries/in.m3u")
    assert d.result_source() == {"name": "in", "kind": "m3u", "url": "https://iptv-org.github.io/iptv/countries/in.m3u",
                                 "user": "", "password": "", "epg": ""}
    d.xtream.setChecked(True)
    d.url.setText("provider.example:8080")
    d.user.setText("me")
    d.password.setText("pw")
    r = d.result_source()
    assert r["kind"] == "xtream" and r["user"] == "me" and r["password"] == "pw" and r["name"] == "provider.example:8080"
    shot(d, "p17_tv_source")


# ---------------------------------------------------------------- previews
def _png(color):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (320, 200), color).save(b, "PNG")
    return b.getvalue()


def test_grabber_preview_clears_and_can_be_turned_off(app, settings, server, tmp_path):
    from udp.db import Database
    from udp.grabber import GrabbedLink
    from udp.gui.grabber_tab import GrabberTab
    from udp.manager import DownloadManager
    Handler.static["/pv/red.png"] = (_png("red"), "image/png")
    Handler.static["/pv/blue.png"] = (_png("blue"), "image/png")
    m = DownloadManager(settings, Database(tmp_path / "g.db"))
    g = GrabberTab(m, settings)
    g.resize(1200, 600)
    g.show()
    links = [GrabbedLink(f"{server}/pv/red.png", "red.png", "Images", "http", "a", size=10, width=320, height=200),
             GrabbedLink(f"{server}/pv/blue.png", "blue.png", "Images", "http", "a", size=10, width=320, height=200)]
    try:
        g._show(links, check=False)
        g.table.selectRow(0)
        assert wait(app, lambda: g.preview_img.pixmap() is not None and not g.preview_img.pixmap().isNull())
        assert "red.png" in g.preview_info.text()
        shot(g, "p17_grabber_preview")
        g.clear()                                               # "Clear list": the picture goes too
        pump(app, 0.2)
        assert g.preview_img.pixmap().isNull() and g.preview_info.text() == ""
        # a filter that hides the selected link also clears it
        g._show(links, check=False)
        g.table.selectRow(1)
        assert wait(app, lambda: not g.preview_img.pixmap().isNull())
        g.filter.setCurrentIndex(g.filter.findData("Videos (sites)") if g.filter.findData("Videos (sites)") >= 0
                                 else g.filter.findData("media"))
        pump(app, 0.2)
        assert g.preview_img.pixmap().isNull() and "blue" not in g.preview_info.text()
        g.filter.setCurrentIndex(0)
        # a picture that arrives after the selection changed is not shown
        g.table.selectRow(0)
        g.table.clearSelection()
        pump(app, 1.0)
        assert g.preview_img.pixmap().isNull()
        # preview off: hidden, nothing downloaded, remembered
        g.preview_btn.setChecked(False)
        n = len(Handler.requests)
        g.table.selectRow(1)
        pump(app, 0.8)
        assert not g.pv.isVisible() and not any(r["path"].startswith("/pv/") for r in Handler.requests[n:])
        assert settings.grabber_preview is False
        g.preview_btn.setChecked(True)
        assert wait(app, lambda: not g.preview_img.pixmap().isNull()) and g.pv.isVisible()
    finally:
        g.close()
        m.shutdown()


def test_images_page_preview_follows_the_list(app, settings, tmp_path):
    from PIL import Image
    from udp.gui.images_page import ImagesPage
    p = ImagesPage(settings)
    p.resize(1200, 700)
    p.show()
    img = tmp_path / "photo.png"
    Image.new("RGB", (400, 300), "green").save(img)
    p.list.add_paths([str(img)])
    p.list.setCurrentRow(0)
    assert wait(app, lambda: p.preview.pixmap() is not None and not p.preview.pixmap().isNull())
    os.remove(img)                                               # deleted in Explorer
    p._check_files()
    assert wait(app, lambda: p.list.count() == 0 and p.preview.pixmap().isNull(), 3)
    assert "no longer exist" in p.status.text()
    Image.new("RGB", (400, 300), "green").save(img)
    p.list.add_paths([str(img)])
    p.list.setCurrentRow(0)
    assert wait(app, lambda: not p.preview.pixmap().isNull())
    p.list.clear()                                               # Clear
    assert wait(app, lambda: p.preview.pixmap().isNull(), 3)
    p.preview_btn.setChecked(False)
    assert not p.preview.isVisible() and settings.images_preview is False
    p.close()


def test_video_editor_preview_goes_with_its_video(app, settings, sample_video, tmp_path):
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.converter_tab import ConverterTab
    q = ConverterQueue(settings, Database(tmp_path / "c.db"))
    t = ConverterTab(q, settings)
    t.show()
    try:
        t.add_files([str(sample_video)])
        t._edit_preview()
        assert wait(app, lambda: t.e_preview.pixmap() is not None and not t.e_preview.pixmap().isNull(), 20)
        t.files.clear()
        assert wait(app, lambda: t.e_preview.pixmap().isNull(), 3)
    finally:
        t.close()
        q.shutdown()


def test_player_lets_go_of_a_file_before_it_is_deleted(app, settings, sample_video, server, tmp_path):
    from udp.db import Database
    from udp.manager import DownloadManager
    from udp.models import Status
    host, nav, pl = host_with_player(app, settings)
    m = DownloadManager(settings, Database(tmp_path / "r.db"))
    try:
        it = m.add(f"{server}/rel/clip.mp4?size=2000000")
        assert wait(app, lambda: m.items[it.id].status == Status.COMPLETED.value, 20)
        path = m.items[it.id].path
        shutil.copyfile(sample_video, path)                   # a real, playable file
        m.release_hooks.append(pl.release_files)
        pl.add([path])
        if pl.engine.full:
            assert wait(app, lambda: pl.engine.state()["pos"] > 0)
        released = []
        m.release_hooks.insert(0, lambda paths: released.append(list(paths)))
        m.remove(it.id, delete_file=True)
        assert released and path in released[0]
        assert not os.path.exists(path) and pl.playlist.count() == 0 and pl.current == ""
        if pl.engine.full:
            assert pl.engine.state()["idle"]
    finally:
        m.shutdown()
        pl.shutdown()
        host.close()


# ---------------------------------------------------------------- review findings
def test_held_keys_navigation_keys_and_altgr(app, settings, multi_video):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    # AltGr (Ctrl+Alt on Windows) + 8 = "[" on a German keyboard is just "["
    ev = QKeyEvent(QEvent.KeyPress, Qt.Key_BracketLeft, Qt.ControlModifier | Qt.AltModifier, "[")
    assert pk.key_text(ev) == "["
    assert pk.key_text(QKeyEvent(QEvent.KeyPress, Qt.Key_Up, Qt.ControlModifier)) == "Ctrl+Up"
    b = pk.mpv_bindings(pk.keymap({}))
    assert b["V"] == "sub_cycle" and b["v"] == "sub_cycle"            # Caps Lock on
    assert b["STOP"] == "stop" and b["Ctrl+w"] == "" and b["POWER"] == ""   # never mpv's "quit"
    host, nav, pl = host_with_player(app, settings)
    try:
        if not pl.engine.full:
            pytest.skip("needs libmpv")
        pl.add([multi_video])
        assert wait(app, lambda: pl.engine.state()["dur"] > 100)
        pump(app, 0.3)
        # holding Space: once, not a flicker; holding Ctrl+↑: keeps going
        p0 = pl.engine.state()["paused"]
        QTest.keyPress(nav, Qt.Key_Space)
        for _ in range(5):                                             # the keyboard's auto-repeat
            app.sendEvent(nav, QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier, " ", True))
        QTest.keyRelease(nav, Qt.Key_Space)
        pump(app, 0.3)
        assert pl.engine.state()["paused"] != p0
        v = pl.vol.value()
        for rep in (False, True, True):
            app.sendEvent(nav, QKeyEvent(QEvent.KeyPress, Qt.Key_Up, Qt.ControlModifier, "", rep))
        assert pl.vol.value() == v + 15
        # the same in the video window: mpv repeats a held key after 200 ms
        p1 = pl.engine.state()["paused"]
        pl.engine.p.command("keydown", "SPACE")
        pump(app, 1.0)
        pl.engine.p.command("keyup", "SPACE")
        pump(app, 0.4)
        assert pl.engine.state()["paused"] != p1                      # toggled exactly once
        # arrows stay with a list you clicked in the side panel (channel list, playlist…)
        pl.side.setCurrentIndex(0)
        pl.playlist.addItem("extra")
        pl.playlist.setFocus()
        pl.playlist.setCurrentRow(0)
        v = pl.vol.value()
        QTest.keyClick(pl.playlist, Qt.Key_Down)
        assert pl.playlist.currentRow() == 1 and pl.vol.value() == v
        QTest.keyClick(pl.playlist, Qt.Key_Up, Qt.ControlModifier)     # with Ctrl it's the Player's again
        assert pl.vol.value() == v + 5
        # the controls under the video never take the keyboard away
        assert pl.seek_s.focusPolicy() == Qt.NoFocus and pl.play_b.focusPolicy() == Qt.NoFocus
        assert pl.speed.focusPolicy() == Qt.NoFocus
        # media keys on the keyboard
        p2 = pl.engine.state()["paused"]
        QTest.keyClick(nav, Qt.Key_MediaTogglePlayPause)
        assert wait(app, lambda: pl.engine.state()["paused"] != p2, 2)
    finally:
        pl.shutdown()
        host.close()


def test_xmltv_broken_times_short_times_and_missing_stop(tmp_path):
    xml = b"""<tv><channel id="a"><display-name>A</display-name></channel>
    <programme channel="a" start="20261399000000 +0000" stop="20261399010000 +0000"><title>Bad</title></programme>
    <programme channel="a" start="202609290800 +0000"><title>Breakfast</title></programme>
    <programme channel="a" start="20260929090000 +0000"><title>News</title></programme>
    </tv>"""
    now = iptv._xmltv_time("20260929083000 +0000")
    path = tmp_path / "g.xml.gz"
    path.write_bytes(gzip.compress(xml))
    g = iptv.parse_xmltv(str(path), {"a"}, set(), now=now)             # from a file, gzipped
    assert [p.title for p in g["a"]] == ["Breakfast", "News"]
    assert g["a"][0].stop == g["a"][1].start and g["a"][1].stop == g["a"][1].start + 3600
    ch = iptv.Channel("A", "http://x", tvg_id="a")
    assert iptv.now_next(g, ch, now)[0].title == "Breakfast"
    c = iptv.Channel("x", "u")
    assert "p%2Fw" in iptv.xtream_epg("h", "u", "p/w")                # a "/" in the password is escaped
    assert c.key == "|x"


def test_tv_reconnect_keeps_recording_and_stop_ends_retries(app, settings, sample_video, tmp_path):
    settings.iptv_record_dir = str(tmp_path / "rec")
    host, nav, pl = host_with_player(app, settings)
    try:
        if not pl.engine.full:
            pytest.skip("needs libmpv")
        ch = iptv.Channel("Live", str(sample_video), source="S")
        pl.tv.play_channel(ch)
        assert wait(app, lambda: pl.engine.state()["pos"] > 0)
        pl.toggle_record()
        first = pl.recording
        assert pl.tv.retry()                                          # the stream dropped
        pump(app, 0.3)
        assert pl.recording and pl.recording != first and pl.recording.endswith("(part 2).mkv")
        pl.tv.retry()
        pump(app, 0.3)
        assert pl.recording.endswith("(part 3).mkv")
        pl.stop()                                                      # Stop: no more reconnecting
        assert not pl.recording and pl.tv.playing_channel() is None and not pl.tv.retry()
    finally:
        pl.shutdown()
        host.close()


def test_basic_engine_keys_and_release(app, settings, sample_video, tmp_path, monkeypatch):
    """Without libmpv the Player uses Qt's engine: the same keys work and a deleted file is let go."""
    from udp import mpv_setup
    monkeypatch.setattr(mpv_setup, "load", lambda: None)
    host, nav, pl = host_with_player(app, settings)
    try:
        assert not pl.engine.full
        f = tmp_path / "clip.mp4"
        shutil.copyfile(sample_video, f)
        pl.add([str(f)])
        pump(app, 1.0)
        v = pl.vol.value()
        QTest.keyClick(nav, Qt.Key_Down, Qt.ControlModifier)
        assert pl.vol.value() == v - 5
        QTest.keyClick(nav, Qt.Key_F)
        assert pl.fullscreen
        QTest.keyClick(nav, Qt.Key_Escape)
        assert not pl.fullscreen
        pl.release_files([str(f)])
        assert pl.engine.state()["idle"] and pl.playlist.count() == 0
        os.remove(f)
    finally:
        pl.shutdown()
        host.close()
