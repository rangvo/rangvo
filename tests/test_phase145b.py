"""Phase 145b, part 1 – the Player's seek bar: a click goes there, dragging shows the film, the pictures over the bar, chapters,
and the engine made beside the window."""
from __future__ import annotations

import subprocess
import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from udp import film_peek as fp
from udp.tools import ffmpeg_exe

from .test_phase85 import qapp_85  # noqa: F401
from .test_phase140 import _wait

CHAPTERS = ";FFMETADATA1\n" + "".join(f"[CHAPTER]\nTIMEBASE=1/1\nSTART={a}\nEND={b}\ntitle={n}\n"
                                      for a, b, n in ((0, 20, "Intro"), (20, 60, "The market"), (60, 100, "Home")))


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    exe = ffmpeg_exe()
    if not exe:
        pytest.skip("needs FFmpeg")
    d = tmp_path_factory.mktemp("film")
    (d / "c.txt").write_text(CHAPTERS, encoding="utf-8")
    out = d / "film.mkv"
    subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=100", "-f", "lavfi", "-i",
                    "sine=d=100", "-i", str(d / "c.txt"), "-map", "0:v", "-map", "1:a", "-map_metadata", "2", "-c:v", "mpeg4",
                    "-g", "20", "-c:a", "aac", str(out)], check=True, timeout=120)
    return str(out)


@pytest.fixture()
def page(qapp_85, settings):  # noqa: F811
    from udp.gui.player_page import PlayerPage
    p = PlayerPage(settings)
    if not p.engine.full:
        p.shutdown()
        pytest.skip("needs the player's library (libmpv)")
    p.resize(1000, 600)
    p.show()
    yield p
    p.shutdown()
    p.hide()


def test_a_click_on_the_bar_goes_there(qapp_85, page, film):  # noqa: F811
    page.add([film])
    assert _wait(qapp_85, lambda: page.seek_s.maximum() > 900, 15)
    for bar in (page.seek_s, page.fs_bar.seek):
        bar.resize(800, 22)
        bar.setRange(0, page.seek_s.maximum())
        QTest.mouseClick(bar, Qt.LeftButton, pos=QPoint(bar.x_of(700), 10))
        assert _wait(qapp_85, lambda: 68 < page.engine.state()["pos"] < 74, 5)
        page.engine.seek(5)
        assert _wait(qapp_85, lambda: page.engine.state()["pos"] < 10, 5)
    QTest.mouseClick(page.vol, Qt.LeftButton, pos=QPoint(page.vol.x_of(30), 10))
    assert abs(page.vol.value() - 30) <= 2


def test_dragging_shows_the_film_on_the_way(qapp_85, page, film):  # noqa: F811
    page.add([film])
    assert _wait(qapp_85, lambda: page.seek_s.maximum() > 900, 15)
    bar, seen = page.seek_s, []
    QTest.mousePress(bar, Qt.LeftButton, pos=QPoint(bar.x_of(300), 10))
    for v in range(320, 620, 20):
        QTest.mouseMove(bar, QPoint(bar.x_of(v), 10))
        _wait(qapp_85, lambda: False, 0.05)
        seen.append(page.engine.state()["pos"])
    assert len({round(x) for x in seen}) > 4 and max(seen) > 50                  # (it moved before the knob was let go)
    QTest.mouseRelease(bar, Qt.LeftButton, pos=QPoint(bar.x_of(600), 10))
    assert _wait(qapp_85, lambda: 58 < page.engine.state()["pos"] < 64, 5)


def test_chapters_in_the_list_on_the_bar_and_by_key(qapp_85, page, film):  # noqa: F811
    page.add([film])
    assert _wait(qapp_85, lambda: len(page._chapters) == 3, 15)
    assert page.chapters_list.count() == 3 and page.seek_s.chapter_at(30) == "The market"
    page.engine.pause()
    page.do_action("chapter_next")
    assert _wait(qapp_85, lambda: 19.5 < page.engine.state()["pos"] < 21, 5)
    page.do_action("chapter_next")
    assert _wait(qapp_85, lambda: 59.5 < page.engine.state()["pos"] < 61, 5)
    page.do_action("chapter_prev")
    assert _wait(qapp_85, lambda: 19.5 < page.engine.state()["pos"] < 21, 5)
    page.stop()
    page._poll()
    assert not page._chapters and page.chapters_list.isHidden()


def test_small_pictures_come_from_the_right_place(film, tmp_path):
    got = []
    p = fp.Peek(lambda t, img: got.append((t, img)))
    p.open(film)
    p.length(100)
    assert p.want(50) is None
    end = time.monotonic() + 10
    while not got and time.monotonic() < end:
        time.sleep(0.01)
    assert got[0][0] == 50 and got[0][1].shape[1] == 240 and p.want(50) is not None
    assert (got[0][1] != fp.one(film, 10)).any()
    p.let_go()
    assert not p._busy and p.want(50) is None                                     # (the file is free: it can be deleted)
    p.stop()
    (tmp_path / "x.mp4").write_bytes(b"nothing")
    assert fp.one(str(tmp_path / "x.mp4"), 1) is None


def test_the_engine_is_made_beside_the_window(qapp_85, settings, film, monkeypatch):  # noqa: F811
    """What is set and opened while it starts is not lost, and closing in that moment is safe."""
    from udp import mpv_setup
    from udp.gui.player_page import MpvEngine
    mod = mpv_setup.load()
    if mod is None:
        pytest.skip("needs the player's library (libmpv)")

    class Slow:
        lazy_decoder = mod.lazy_decoder

        @staticmethod
        def MPV(**k):  # noqa: N802
            time.sleep(0.4)
            k.pop("wid", None)
            return mod.MPV(**{**k, "vo": "null", "ao": "null", "force_window": "no"})
    monkeypatch.setattr(MpvEngine, "ensure", lambda self: self.p, raising=True)       # (not made at once, as without a screen)
    e = MpvEngine(Slow, settings)
    monkeypatch.undo()
    e.headless = False
    t = time.perf_counter()
    e.load(film, start=30)
    e.set_volume(33)
    assert time.perf_counter() - t < 0.15 and e.p is None
    assert _wait(qapp_85, lambda: e.state()["pos"] >= 29, 15) and e.state()["volume"] == 33
    e.terminate()
    assert e.closed and e.p is None


@pytest.mark.parametrize("size", ["480x854", "360x360", "854x480"])
def test_a_picture_of_any_shape_can_be_shown(tmp_path, size):
    """29 Dec, his PC: upright films had no picture on "Continue watching" (the rows came with gaps)."""
    from PySide6.QtGui import QImage
    f = tmp_path / "a.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=25:d=2", "-g", "25",
                    "-pix_fmt", "yuv420p", str(f)], check=True)
    for width in (240, 448):
        img = fp.one(str(f), 1.0, width)
        h, w, _c = img.shape
        assert not QImage(img.data, w, h, w * 3, QImage.Format_RGB888).copy().isNull()
