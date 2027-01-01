"""Phase 145b, part 3 – TV: the guide by the hour, reminders and recordings, pause and rewind live TV, catch-up, films and series
of a login, radio. A pretend provider on this PC sends a real, endless stream; the player and FFmpeg are the real ones."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from udp import iptv, iptv_more, tv_plan
from udp.tools import ffmpeg_exe

from .test_phase85 import qapp_85  # noqa: F401
from .test_phase140 import _wait

NOW = time.time()
LONG = 120


class Provider(BaseHTTPRequestHandler):
    film = b""
    ts = b""
    asked: list = []
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):
        pass

    def _json(self, x):
        data = json.dumps(x).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlsplit(self.path)
        Provider.asked.append(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/player_api.php":
            a = q.get("action", "")
            return self._json({
                "": {"user_info": {"auth": 1, "status": "Active", "max_connections": "1", "allowed_output_formats": ["ts"]},
                     "server_info": {"timestamp_now": int(time.time()),
                                     "time_now": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 3600))}},
                "get_live_categories": [{"category_id": "1", "category_name": "News"}],
                "get_live_streams": [{"stream_id": 7, "name": "News 24", "category_id": "1", "epg_channel_id": "news", "tv_archive": 1,
                                      "tv_archive_duration": "2"}, {"stream_id": 8, "name": "Sport", "category_id": "1"}],
                "get_vod_categories": [{"category_id": "5", "category_name": "Old films"}],
                "get_vod_streams": [{"stream_id": 70, "name": "The Film", "category_id": "5", "container_extension": "mkv"}],
                "get_series_categories": [], "get_series": [{"series_id": 3, "name": "The Show", "category_id": "9"}],
                "get_series_info": {"episodes": {"1": [{"id": "31", "episode_num": 1, "season": 1, "title": "Start", "container_extension": "mkv"},
                                                       {"id": "32", "episode_num": "2", "season": 1, "title": "", "container_extension": "mkv"}]}},
            }.get(a, []))
        if u.path == "/xmltv.php":
            data = _guide()
            self.send_response(200)
            self.end_headers()
            return self.wfile.write(data)
        if u.path.startswith(("/movie/", "/series/", "/timeshift/")):
            data, a = Provider.film, 0
            rng = self.headers.get("Range")
            if rng:
                a = int(rng.split("=")[1].split("-")[0])
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{len(data) - 1}/{len(data)}")
            else:
                self.send_response(200)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(data) - a))
            self.end_headers()
            try:
                self.wfile.write(data[a:])
            except OSError:
                pass
            return None
        if u.path.startswith("/live/"):                                  # as fast as it is watched, twenty times a second
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.end_headers()
            rate, sent, t0 = len(Provider.ts) / LONG, 0, time.monotonic() - 3
            try:
                while sent < len(Provider.ts):
                    due = int((time.monotonic() - t0) * rate) // 188 * 188
                    if due > sent:
                        self.wfile.write(Provider.ts[sent:due])
                        self.wfile.flush()
                        sent = due
                    time.sleep(0.05)
            except OSError:
                pass
            return None
        self.send_error(404)
        return None


def _guide() -> bytes:
    f = lambda t: time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(t))      # noqa: E731
    rows = [(NOW - 30 * 3600, NOW - 29 * 3600, "Yesterday's talk"), (NOW - 7200, NOW - 1800, "Morning"), (NOW - 1800, NOW + 1800, "On now"),
            (NOW + 1800, NOW + 5400, "Cricket final"), (NOW + 5400, NOW + 9000, "Late film")]
    return ("<tv><channel id='news'><display-name>News 24</display-name></channel>" +
            "".join(f"<programme channel='news' start='{f(a)}' stop='{f(b)}'><title>{t}</title><desc>About it</desc></programme>"
                    for a, b, t in rows) + "</tv>").encode()


@pytest.fixture(scope="module")
def provider(tmp_path_factory):
    exe = ffmpeg_exe()
    if not exe:
        pytest.skip("needs FFmpeg")
    d = tmp_path_factory.mktemp("tv")
    for name, extra in (("a.ts", ["-c:v", "mpeg2video", "-g", "10", "-c:a", "mp2"]), ("b.mkv", ["-c:v", "mpeg4", "-g", "10", "-c:a", "aac"])):
        subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=25:d={LONG}", "-f", "lavfi", "-i",
                        f"sine=d={LONG}", "-b:v", "500k", *extra, str(d / name)], check=True, timeout=120)
    Provider.ts, Provider.film = (d / "a.ts").read_bytes(), (d / "b.mkv").read_bytes()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"name": "Mine", "kind": "xtream", "url": f"http://127.0.0.1:{srv.server_address[1]}", "user": "me", "password": "s3cr3t", "epg": ""}
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def page(qapp_85, settings, provider, tmp_path, monkeypatch):  # noqa: F811
    from udp import paths, player_memory
    from udp.gui.player_page import PlayerPage
    conf = paths.data_dir() / "mpv" / "mpv.conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text("ao=null\n" + ("" if sys.platform == "win32" else "vo=x11\nhwdec=no\n"), encoding="utf-8")
    (paths.data_dir() / "tv_plan.json").unlink(missing_ok=True)
    mem = player_memory.PlayerMemory(tmp_path / "memory.json")
    monkeypatch.setattr(player_memory, "shared", lambda path=None: mem)
    settings.iptv_sources = [dict(provider)]
    settings.iptv_record_dir = str(tmp_path / "rec")
    settings.iptv_favorites, settings.iptv_recent = [], []
    settings.player_next_episode = True
    p = PlayerPage(settings)
    if not p.engine.full:
        p.shutdown()
        pytest.skip("needs the player's library (libmpv)")
    p.resize(1200, 700)
    p.show()
    assert _wait(qapp_85, lambda: len(p.tv.channels) == 2 and p.tv.guide, 15), p.tv.status.text()
    yield p
    p.shutdown()
    p.hide()


# ------------------------------------------------------------------ pause and rewind
def test_live_tv_is_paused_rewound_and_brought_back(qapp_85, page):  # noqa: F811
    page.tv.play_row(0)
    assert _wait(qapp_85, lambda: page._live_now is not None and page._dur > 6, 20), (page.engine.state(), page.engine.errors)
    assert page.live_b.isVisible() and page.time.text() == "Live" and page.seek_s.from_live
    page.do_action("play_pause")
    assert _wait(qapp_85, lambda: page.engine.state()["paused"], 3)
    _wait(qapp_85, lambda: False, 6)
    page.do_action("play_pause")
    assert _wait(qapp_85, lambda: page.time.text().startswith("−") and page.live_b.isEnabled(), 5), page.time.text()
    assert not page.engine.state()["paused"]
    at = page._pos()
    page.do_action("jump_short_back")
    assert _wait(qapp_85, lambda: page._pos() < at - 3, 5), (at, page._pos(), page._live_now)
    bar = page.seek_s
    QTest.mouseClick(bar, Qt.LeftButton, pos=QPoint(bar.x_of(0), 10))
    assert _wait(qapp_85, lambda: page._pos() < page._live_now[0] + 2.5, 5)
    QTest.mouseClick(page.live_b, Qt.LeftButton)
    assert _wait(qapp_85, lambda: page.time.text() == "Live", 6), page.time.text()
    big = str(page.engine._get("options/demuxer-max-back-bytes", 0))
    page.stop()
    f = page.memory.path.replace("memory.json", "x.mkv")
    open(f, "wb").write(Provider.film)
    page.add([f])
    assert _wait(qapp_85, lambda: page._film_ready, 10)
    assert str(page.engine._get("options/demuxer-max-back-bytes", 0)) != big and not page.live_b.isVisible()     # (a film: as before)


def test_the_last_channel_key(qapp_85, page):  # noqa: F811
    page.tv.play_row(0)
    page.tv.play_row(1)
    page.do_action("channel_last")
    assert page.tv.playing_channel().name == "News 24"
    page.do_action("channel_last")
    assert page.tv.playing_channel().name == "Sport"


# ------------------------------------------------------------------ the guide
def test_the_guide_by_the_hour_and_what_can_be_done_from_it(qapp_85, page):  # noqa: F811
    page.do_action("tv_guide")
    g = page.tv._guide_win
    assert g.isVisible() and [c.name for c in g.grid.rows] == ["News 24", "Sport"]
    assert [p.title for p in g.grid.programmes(0)[0]] == ["Yesterday's talk", "Morning", "On now", "Cricket final", "Late film"]
    pr = g.grid.programmes(0)[0][3]
    QTest.mouseClick(g.grid.viewport(), Qt.LeftButton, pos=g.grid.rect_of(0, pr).topLeft() + QPoint(20, 20))
    assert "Cricket final" in g.title.text() and g.remind_b.isEnabled() and not g.again_b.isVisible()
    QTest.mouseClick(g.remind_b, Qt.LeftButton)
    pl = page.tv.planner.plans
    assert pl.all[0].kind == "remind" and g.remind_b.text() == "Reminder off"
    QTest.mouseClick(g.remind_b, Qt.LeftButton)
    assert not pl.all
    g.search.setText("late")
    QTest.keyClick(g.search, Qt.Key_Return)
    assert g.prog.title == "Late film"
    # what was on: from its beginning, by the server's own clock (an hour ahead of ours)
    g.search.setText("")
    past = g.grid.programmes(0)[0][1]
    g.grid.choose(0, past, True)
    assert g.again_b.isVisible()
    Provider.asked.clear()
    QTest.mouseClick(g.again_b, Qt.LeftButton)
    assert _wait(qapp_85, lambda: page._film_ready, 15), page.engine.errors
    want = time.strftime("%Y-%m-%d:%H-%M", time.gmtime(past.start + 3600))
    assert any(p == f"/timeshift/me/s3cr3t/90/{want}/7.ts" for p in Provider.asked), Provider.asked
    page.engine.seek(40)
    _wait(qapp_85, lambda: page._pos() > 39, 5)
    page._remember_now()
    assert not page.memory.data                                                           # (nothing of an archive link is kept)
    g.close()


def test_two_thousand_channels_scroll_smoothly(qapp_85, page):  # noqa: F811
    n0 = NOW // 1800 * 1800
    page.tv.channels = [iptv.Channel(f"Channel {i}", f"http://x/{i}", tvg_id=f"c{i}", source="Mine") for i in range(2000)]
    page.tv.guide = {f"c{i}": [iptv.Programme(n0 + k * 1800, n0 + k * 1800 + 1800, f"Programme {k} of {i}") for k in range(-6, 96)]
                     for i in range(2000)}
    page.tv.show_guide()
    g = page.tv._guide_win
    t0 = time.perf_counter()
    g.fill()
    filled = time.perf_counter() - t0
    worst = 0.0
    for y in range(0, g.grid.verticalScrollBar().maximum(), 7000):
        t0 = time.perf_counter()
        g.grid.verticalScrollBar().setValue(y)
        assert not g.grid.viewport().grab().isNull()
        worst = max(worst, time.perf_counter() - t0)
    g.search.setText("of 1999")
    t0 = time.perf_counter()
    assert g.find_next()
    found = time.perf_counter() - t0
    print(f"guide: filled {filled * 1000:.0f} ms, a view {worst * 1000:.0f} ms at most, found {found * 1000:.0f} ms")
    assert filled < 0.25 and worst < 0.15 and found < 0.5
    g.close()


# ------------------------------------------------------------------ reminders and recordings
def test_a_reminder_comes_and_watches(qapp_85, page):  # noqa: F811
    pl = page.tv.planner
    ch = page.tv.channels[0]
    pl.remind(ch, "Cricket final", time.time() + 30, time.time() + 3600)
    pl.tick()
    assert len(pl.cards) == 1 and pl.cards[0].isVisible()
    QTest.mouseClick(pl.cards[0].watch_b, Qt.LeftButton)
    assert page.tv.playing_channel() is ch and pl.plans.all[0].state == "done"


def test_a_recording_beside_a_film(qapp_85, page, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tv_plan, "AFTER", 0.0)
    f = tmp_path / "own.mkv"
    f.write_bytes(Provider.film)
    page.add([str(f)])
    assert _wait(qapp_85, lambda: page._film_ready, 10)
    pl = page.tv.planner
    p = pl.record(page.tv.channels[0], "On now", time.time() - 5, time.time() + 7)
    assert "one connection" in page.now.text() and "PC on" in page.now.text()
    assert _wait(qapp_85, lambda: p.state == "on" and pl.recording(), 5)
    assert _wait(qapp_85, lambda: p.state == "done", 25), (p.state, p.note)
    assert page.current == str(f) and not page.engine.state()["idle"]                       # (the film went on)
    from udp.converter import probe_media
    assert len(p.files) == 1 and probe_media(p.files[0]).duration > 4 and "News 24 - On now" in p.files[0]
    text = open(pl.plans.path, encoding="utf-8").read()
    assert "s3cr3t" not in text and "On now" in text
    from udp.gui.tv_plans import PlansDialog
    d = PlansDialog(pl)
    d.list.setCurrentRow(0)
    assert d.list.count() == 1 and "finished" in d.list.item(0).text() and d.play_b.isEnabled()
    d.close()


def test_the_only_connection_is_given_to_the_recording(qapp_85, page):  # noqa: F811
    page.tv.play_row(1)
    assert page.tv.playing_channel() is not None
    p = page.tv.planner.record(page.tv.channels[0], "On now", time.time() - 5, time.time() + 600)
    assert page.tv.playing_channel() is None and "one connection" in page.now.text()
    assert _wait(qapp_85, lambda: p.files and os.path.exists(p.files[0]) and os.path.getsize(p.files[0]) > 60_000, 25)
    page.tv.planner.drop(p)
    assert _wait(qapp_85, lambda: p.state == "done", 12) and os.path.getsize(p.files[0]) > 10_000


def test_plans_live_on_and_missed_ones_say_so(tmp_path):
    f = tmp_path / "p.json"
    a = tv_plan.Plans(f)
    late = a.add(tv_plan.Plan("record", "S|A", "A", "Gone", NOW - 9000, NOW - 5000))
    on = a.add(tv_plan.Plan("record", "S|A", "A", "Half", NOW - 100, NOW + 5000))
    on.state = "on"
    assert a.add(tv_plan.Plan("record", "S|A", "A", "Half", NOW - 100, NOW + 5000)) is on             # (not twice)
    a.save()
    b = tv_plan.Plans(f)
    assert [p.title for p in b.due(NOW)] == ["Half"]                                                  # (goes on after a restart)
    assert next(p for p in b.all if p.id == late.id).state == "missed"
    c = tv_plan.command("ffmpeg", "http://u:p@x/1.ts", {"User-Agent": "Box", "Referer": "http://r", "Bad": "a\r\nb"}, "o.mkv")
    assert c[c.index("-user_agent") + 1] == "Box" and c[c.index("-headers") + 1] == "Referer: http://r\r\n"
    r = tv_plan.Recorder(on, "http://x/live/me/s3cr3t/7.ts", {}, str(tmp_path))
    assert "s3cr3t" not in r._clean("http://x/live/me/s3cr3t/7.ts: Server returned 403")


# ------------------------------------------------------------------ catch-up links
def test_catch_up_links():
    a, b, now = 1_700_000_000, 1_700_003_600, 1_700_010_000
    mk = lambda **k: iptv.Channel("X", k.pop("url", "http://h/ch/index.m3u8"), **k)      # noqa: E731
    u = lambda c: iptv_more.catchup_url(c, a, b, now)                                    # noqa: E731
    assert u(mk(catchup="shift")) == f"http://h/ch/index.m3u8?utc={a}&lutc={now}"
    assert u(mk(catchup="append", catchup_source="?s={utc}&d={duration:60}&o=${offset:60}")) == f"http://h/ch/index.m3u8?s={a}&d=60&o=166"
    assert u(mk(catchup="default", catchup_source="http://a/{Y}-{m}-{d}T{H}:{M}:{S}/${end:Ymd}/{lutc}")) == \
        f"http://a/2023-11-14T22:13:20/20231114/{now}"
    assert u(mk(catchup="flussonic", url="http://h/ch/index.m3u8?token=1")) == f"http://h/ch/index-{a}-3600.m3u8?token=1"
    assert u(mk(catchup="flussonic", url="http://h/ch/mpegts")) == f"http://h/ch/timeshift_abs-{a}.ts"
    assert u(mk(catchup="xc", url="http://h:80/live/me/pw/9.ts", catchup_shift=3600)) == "http://h:80/timeshift/me/pw/60/2023-11-14:23-13/9.ts"
    chans, _h = iptv.parse_m3u('#EXTM3U catchup="append" catchup-days="5" catchup-source="?a={utc}"\n#EXTINF:-1,A\nhttp://x/1\n'
                               '#EXTINF:-1 catchup="shift" catchup-days="2" catchup-correction="-1.5",B\nhttp://x/2\n')
    assert (chans[0].catchup, chans[0].catchup_days) == ("append", 5) and (chans[1].catchup, chans[1].catchup_shift) == ("shift", -5400)
    p = iptv.Programme(now - 3 * 86400, now - 3 * 86400 + 60, "x")
    assert iptv_more.can_catch_up(chans[0], p, now) and not iptv_more.can_catch_up(chans[1], p, now)


# ------------------------------------------------------------------ films, series, radio
def test_films_and_series_of_the_login(qapp_85, page, monkeypatch):  # noqa: F811
    from udp.gui import player_film
    monkeypatch.setattr(player_film, "WAIT", 1)
    tv = page.tv
    tv.kind.setCurrentIndex(1)
    assert _wait(qapp_85, lambda: [c.name for c in tv.shown] == ["The Film"], 10), tv.status.text()
    assert tv.shown[0].group == "Old films"
    tv.play_row(0)
    assert _wait(qapp_85, lambda: page._film_ready and page._dur > 100, 15), page.engine.errors
    page.engine.seek(60)
    assert _wait(qapp_85, lambda: page._pos() > 59, 5)
    page.stop()
    from udp.gui.player_home import ITEM
    assert _wait(qapp_85, lambda: page.home.list.count() == 1, 5) and page.home.list.item(0).data(ITEM)["name"] == "The Film"
    page.home.chosen.emit(page.home.list.item(0).data(ITEM)["src"])
    assert _wait(qapp_85, lambda: page._film_ready and page._pos() > 58, 15)
    tv.kind.setCurrentIndex(2)
    assert _wait(qapp_85, lambda: [c.name for c in tv.shown] == ["The Show"], 10)
    tv.play_row(0)
    assert _wait(qapp_85, lambda: len(tv.shown) == 3, 10)
    assert [c.name for c in tv.shown] == ["‹ All series", "The Show S01E01 – Start", "The Show S01E02"]
    tv.play_row(1)
    assert _wait(qapp_85, lambda: page._film_ready and page._dur > 100, 15)
    page.engine.seek(LONG - 1.5)
    assert _wait(qapp_85, lambda: page.current_title == "The Show S01E02" and page._film_ready, 20)
    tv.play_row(0)
    assert [c.name for c in tv.shown] == ["The Show"]
    page.shutdown()
    from udp import paths
    for root, _d, files in os.walk(paths.data_dir()):                                       # the password is in no file but the settings
        for n in files:
            if n.endswith(".json") and n != "settings.json":
                assert "s3cr3t" not in open(os.path.join(root, n), encoding="utf-8", errors="replace").read(), n
    assert "s3cr3t" not in open(page.memory.path, encoding="utf-8").read()


def test_radio_is_found_played_and_kept(qapp_85, page, provider, monkeypatch):  # noqa: F811
    asked = []

    def pretend(_client, path):
        asked.append(path)
        if "countries" in path:
            return [{"name": "India", "iso_3166_1": "IN"}, {"name": "Bangladesh", "iso_3166_1": "BD"}]
        return [{"name": " Akash  FM ", "url_resolved": provider["url"] + "/live/radio", "country": "India", "language": "bengali",
                 "bitrate": 64, "stationuuid": "u1"}, {"name": "bad", "url": "file:///c:/x"}]
    monkeypatch.setattr(iptv_more, "_radio", pretend)
    tv = page.tv
    tv.kind.setCurrentIndex(3)
    assert _wait(qapp_85, lambda: [c.name for c in tv.shown] == ["Akash FM"], 5), tv.status.text()
    tv.group.setCurrentIndex(tv.group.findData("land:BD"))
    assert _wait(qapp_85, lambda: "countrycode=BD" in asked[-1], 5)
    tv.search.setText("akash")
    assert _wait(qapp_85, lambda: "name=akash" in asked[-1], 5) and _wait(qapp_85, lambda: len(tv.shown) == 1, 5)
    tv.toggle_favorite(tv.shown[0])
    tv.play_row(0)
    assert _wait(qapp_85, lambda: page.engine.state()["pos"] > 0.3, 15) and tv.playing_channel().kind == "radio"
    tv.group.setCurrentIndex(tv.group.findData("__favs__"))
    assert [c.name for c in tv.shown] == ["Akash FM"]
    tv.kind.setCurrentIndex(0)
    assert [c.name for c in tv.shown] == ["News 24", "Sport"]
