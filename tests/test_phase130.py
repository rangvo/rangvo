"""Phase 130 – Real playback in Quick edit: the added video and the result play at full speed with their sound, the
original and the result show the same moment (also behind cuts), the files stay open while it plays and are let go
after, and a PC without the player engine or a sound device still plays the picture."""
import os
import subprocess
import time

import pytest

from udp import mpv_setup, vcomp, vhelper, vquick
from udp import vedit as ve
from udp.tools import ffmpeg_exe

from .test_phase85 import SPEECH, _until, _write, qapp_85  # noqa: F401  (the Phase 85 Qt app and clip writer)

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]
np = pytest.importorskip("numpy")
FPS = 25


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    from udp.gui import quick_player                         # (the tests' mpv has a pretend device: no speakers needed)
    monkeypatch.setattr(quick_player, "sound_device", lambda: True)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    """count: every frame is one even grey that gets lighter with time (its brightness tells the moment), with
    speech-like sound; hd: a 1080p clip with sound; quiet: a clip without sound."""
    d = tmp_path_factory.mktemp("m130")
    frames = [np.full((180, 320, 3), 20 + i, np.uint8) for i in range(8 * FPS)]
    count = _write(d / "count.mp4", frames, FPS, SPEECH.format(d=8))
    quiet = _write(d / "quiet.mp4", frames[:3 * FPS], FPS)
    hd = str(d / "hd.mp4")
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30", "-f", "lavfi",
                    "-i", "sine=f=440:r=48000", "-t", "6", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt",
                    "yuv420p", "-c:a", "aac", hd], check=True)
    return {"count": count, "quiet": quiet, "hd": hd}


@pytest.fixture()
def quick(qapp_85, settings):  # noqa: F811
    from udp.gui.quick_edit import QuickEditTab
    q = QuickEditTab(settings)
    q.resize(1300, 850)
    q.show()
    yield q
    q.close()


def _open(app, q, f):
    q.add_files([f])
    assert _until(app, lambda: q.compare.before is not None and not q.player._preparing, 60)
    assert _until(app, lambda: q.player._ready and q.player.wait_idle(0.01), 20)


def _grey(img) -> float:
    return img.pixelColor(img.width() // 2, img.height() // 2).red()


def _mpv():
    return mpv_setup.load() is not None


# ------------------------------------------------------------------ at full speed, with the sound
@pytest.mark.skipif(not _mpv(), reason="needs the player engine (mpv)")
def test_the_added_video_plays_at_full_speed_with_sound_and_opens_the_file_once(qapp_85, quick, clips):  # noqa: F811
    q = quick
    here = vcomp.OPENED[0]
    _open(qapp_85, q, clips["hd"])
    pl = q.player
    assert pl.p is not None and pl._prev.audio                               # (its sound is really in the player)
    q._set_slider(0)
    seen = []
    pl.shown.connect(lambda _b, _a: seen.append(round(pl.frame_t, 3)))
    q.play_b.click()
    assert _until(qapp_85, lambda: pl.pos() > 0.2, 10) and pl.playing()
    assert pl.p.pause is False and pl.p.mute is False
    t0, p0 = time.monotonic(), pl.pos()
    del seen[:]
    _until(qapp_85, lambda: time.monotonic() - t0 > 3.0, 10)
    took = time.monotonic() - t0
    assert 0.9 < (pl.pos() - p0) / took < 1.1                                # (real time – it was 0.31 x)
    assert len(set(seen)) / took > 12                                        # (it was 2.6 pictures a second)
    # (opened once – it was once a picture; since Phase 132 the player's helper process opens it, never Rangvo itself)
    assert _until(qapp_85, lambda: pl.helper.asked > t0 + 3.0 and pl.helper.heard > pl.helper.asked, 5)
    assert pl.helper.opened == 1 and vcomp.OPENED[0] == here
    q.play_b.click()
    assert not pl.playing() and not q._playing and pl.p.pause is True


@pytest.mark.skipif(not _mpv(), reason="needs the player engine (mpv)")
def test_the_clock_between_the_players_answers_is_even_and_true(qapp_85, quick, clips):  # noqa: F811
    q = quick
    _open(qapp_85, q, clips["count"])
    pl = q.player
    q._set_slider(0)
    q.toggle_play()
    assert _until(qapp_85, lambda: pl.pos() > 0.3, 10)
    a, seen = time.monotonic(), []
    while time.monotonic() - a < 1.5:
        qapp_85.processEvents()
        seen.append((time.monotonic(), pl.pos()))
        time.sleep(0.005)
    steps = [y[1] - x[1] for x, y in zip(seen, seen[1:])]
    assert min(steps) > -0.05
    assert abs((seen[-1][1] - seen[0][1]) - (seen[-1][0] - seen[0][0])) < 0.15
    assert len({round(t, 2) for _w, t in seen}) > 60                         # (mpv alone answers ~11 times a second)


# ------------------------------------------------------------------ original and result: the same moment
def test_the_original_follows_the_cuts_and_both_show_the_same_moment(qapp_85, quick, clips):  # noqa: F811
    from udp.gui.quick_player import Scene
    q = quick
    r = vquick.build([clips["count"]], "talk", {"cut": True})
    p = r["project"]
    assert p.duration() < 7.5                                                # (pauses really were cut)
    vids = sorted((c for c in p.clips if p.track(c.track).kind == "video"), key=lambda c: c.start)
    assert len(vids) > 1
    sc = Scene.of_result(p)
    late = vids[-1]
    o, ft = sc.original_at(late.start + 0.2)
    assert ft == pytest.approx(late.inp + 0.2, abs=0.05) and ft > late.start + 0.5
    assert next(iter(o.media.values())).path == os.path.abspath(clips["count"])
    _open(qapp_85, q, clips["count"])
    q.result = r
    got = []
    q._preview_now()
    q.player.shown.connect(lambda b, a: got.append((q.player.frame_t, b, a)))
    assert _until(qapp_85, lambda: q.compare.after is not None, 30)
    q.when.setValue(int(1000 * (late.start + 0.2) / p.duration()))
    assert _until(qapp_85, lambda: got and got[-1][0] > late.start, 20)
    _t, b, a = got[-1]
    assert abs(_grey(b) - _grey(a)) <= 2                                     # (nothing but cuts: the same picture)
    q._set_slider(0)
    q.toggle_play()
    del got[:]
    _until(qapp_85, lambda: len(got) > 25, 20)
    q.toggle_play()
    assert all(b is not None and a is not None and abs(_grey(b) - _grey(a)) <= 2 for _t, b, a in got)


def test_the_original_is_the_file_before_enhancing_and_steadying(clips):
    from udp.gui.quick_player import Scene
    r = vquick.build([clips["quiet"]], "look", {})
    p = r["project"]
    c = next(c for c in p.clips)
    first = c.media
    for key, name in (("enhance_orig", "count.mp4 (enhanced)"), ("orig", "count.mp4 (steady)")):
        m = ve.probe(clips["quiet"])
        m.name = name
        p.media[m.id] = m
        c.fixes[key], c.media = c.media, m.id
    o, _ft = Scene.of_result(p).original_at(0.5)
    assert next(iter(o.media)) == first


def test_a_phones_upright_video_fills_its_frame():
    from udp.gui.quick_player import _whole
    m = ve.Media("m", "phone.mp4", duration=2.0, width=1080, height=1920, fps=30.0, has_video=True, rotate=90)
    q = _whole(m)
    assert (q.width, q.height) == (1080, 1920)                               # (it was turned a second time)


# ------------------------------------------------------------------ the slider, the end, Space, another page
def test_dragging_shows_pictures_and_the_paused_one_is_the_best(qapp_85, quick, clips):  # noqa: F811
    q = quick
    _open(qapp_85, q, clips["count"])
    asked = []
    real = q.player._pair.request
    q.player._pair.request = lambda *a: (asked.append(a), real(*a))[1]
    q.when.setSliderDown(True)
    before = _grey(q.compare.before)
    q.when.setValue(800)
    assert _until(qapp_85, lambda: _grey(q.compare.before) > before + 50, 10)   # (while it is still held)
    assert asked[-1][3] is False
    q.when.setSliderDown(False)
    assert _until(qapp_85, lambda: asked[-1][3] is True, 5)
    assert q.when.value() == 800


def test_it_stops_at_the_end_on_the_last_picture_and_starts_again(qapp_85, quick, clips):  # noqa: F811
    q = quick
    _open(qapp_85, q, clips["count"])
    q.when.setValue(930)
    q.toggle_play()
    assert _until(qapp_85, lambda: q._playing and q.player.playing(), 5)
    assert _until(qapp_85, lambda: not q._playing, 10)                       # (by itself: the button is Play again)
    assert q.when.value() >= 990
    assert _until(qapp_85, lambda: q.player.wait_idle(0.01), 5)
    qapp_85.processEvents()
    assert _grey(q.compare.before) > 200                                     # (not the black after the end)
    q.toggle_play()
    assert _until(qapp_85, lambda: q._playing and 0 < q.when.value() < 300, 5)
    q.toggle_play()


def test_space_plays_and_leaving_the_page_stops(qapp_85, quick, clips):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    q = quick
    _open(qapp_85, q, clips["count"])
    q.compare.setFocus()
    QTest.keyClick(q.compare, Qt.Key_Space)
    assert q._playing and _until(qapp_85, q.player.playing, 5)
    q.hide()
    assert not q._playing and not q.player.playing()
    q.show()


def test_a_taken_out_video_is_let_go(qapp_85, quick, clips, tmp_path):  # noqa: F811
    import shutil
    q = quick
    f = str(tmp_path / "mine.mp4")
    shutil.copyfile(clips["count"], f)
    _open(qapp_85, q, f)
    q.toggle_play()
    _until(qapp_85, lambda: q.when.value() > 320, 10)
    side = q.player._pair
    q.remove_file(f)
    assert q.compare.before is None and not q._playing and not q.when_box.isVisible()
    assert _until(qapp_85, side.idle, 5)

    def moved():
        try:
            os.replace(f, f + ".moved")
            return True
        except OSError:                                                      # (Windows: still open somewhere)
            return False
    assert _until(qapp_85, moved, 10)


# ------------------------------------------------------------------ PCs without sound
def test_without_the_player_engine_the_picture_plays_and_it_is_said(qapp_85, quick, clips, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mpv_setup, "load", lambda: None)
    q = quick
    q.add_files([clips["count"]])
    assert _until(qapp_85, lambda: q.compare.before is not None and not q.player._preparing, 60)
    assert "no sound" in q.compare.note.lower()
    q._set_slider(0)
    q.toggle_play()
    assert _until(qapp_85, lambda: q.when.value() > 100, 10) and q.player.playing()
    q.toggle_play()


@pytest.mark.skipif(not _mpv(), reason="needs the player engine (mpv)")
def test_a_sound_clock_that_never_moves_gives_way_to_the_silent_one(qapp_85, quick, clips, monkeypatch):  # noqa: F811
    from udp.gui import quick_player
    monkeypatch.setattr(quick_player, "STUCK", 0.5)
    q = quick
    _open(qapp_85, q, clips["count"])
    pl = q.player
    real = pl._get
    monkeypatch.setattr(pl, "_get", lambda n, d: 0.0 if n == "time-pos" else (False if n == "pause" else real(n, d)))
    q._set_slider(0)
    q.toggle_play()
    assert _until(qapp_85, lambda: pl.p is None and q.when.value() > 50, 10)
    assert "no sound" in q.compare.note.lower()
    q.toggle_play()


@pytest.mark.skipif(not _mpv(), reason="needs the player engine (mpv)")
def test_sound_that_cant_be_opened_never_freezes_the_picture(qapp_85, quick, clips, monkeypatch):  # noqa: F811
    def broken(self, *a, **k):                                               # (Phase 132: the player lives in the helper –
        self._order("call", "loadfile", (a[0], "no-such-way"), {})           #  there it refuses this order)
    monkeypatch.setattr(vhelper.Mpv, "loadfile", broken)
    q = quick
    q.add_files([clips["count"]])
    assert _until(qapp_85, lambda: q.compare.before is not None and not q.player._preparing, 60)
    q._set_slider(0)
    q.toggle_play()
    assert _until(qapp_85, lambda: q.when.value() > 50, 5) and "no sound" in q.compare.note.lower()
    q.toggle_play()


@pytest.mark.skipif(not _mpv(), reason="needs the player engine (mpv)")
def test_play_pressed_while_the_sound_is_still_opening_isnt_lost(qapp_85, quick, clips, monkeypatch):  # noqa: F811
    q = quick
    _open(qapp_85, q, clips["count"])
    pl = q.player
    p = pl.project
    pl.show_preview(pl._prev, 0.0, True, (p.width, p.height, p.fps))          # (the lists are being opened again)
    busy = [True]
    real = pl._pair.idle
    monkeypatch.setattr(pl._pair, "idle", lambda: not busy[0] and real())    # (and a picture is still being painted)
    q._set_slider(0)
    q.toggle_play()
    assert not pl._ready and q._playing
    assert _until(qapp_85, lambda: pl._ready, 8)
    busy[0] = False
    assert _until(qapp_85, lambda: pl.pos() > 0.3, 5) and pl.playing() and q._playing
    q.toggle_play()


def test_no_speakers_plays_at_once_and_the_sound_comes_when_they_are_plugged_in(qapp_85, quick, clips,  # noqa: F811
                                                                                 monkeypatch):
    from udp.gui import quick_player
    there = [False]
    monkeypatch.setattr(quick_player, "sound_device", lambda: there[0])
    q = quick
    q.add_files([clips["count"]])
    assert _until(qapp_85, lambda: q.compare.before is not None and not q.player._preparing, 60)
    pl = q.player
    assert pl.p is None and q.compare.note == quick_player.NO_DEVICE
    q._set_slider(0)
    t0 = time.monotonic()
    q.toggle_play()
    assert _until(qapp_85, lambda: pl.pos() > 0.1, 5) and time.monotonic() - t0 < 2.5   # (it was 9 s on his PC)
    q.toggle_play()
    if not _mpv():
        return
    there[0] = True
    q.toggle_play()
    assert _until(qapp_85, lambda: pl.p is not None and pl._ready and pl.playing(), 15)
    was = pl.pos()
    assert _until(qapp_85, lambda: pl.pos() > was + 0.3, 10) and not q.compare.note
    there[0] = False                                                         # (pulled out: goes on without)
    q.toggle_play()
    q.toggle_play()
    assert _until(qapp_85, lambda: pl.p is None and pl.playing(), 10) and q.compare.note == quick_player.NO_DEVICE
    q.toggle_play()


# ------------------------------------------------------------------ the cleaned voice, and the end of it all
@pytest.mark.skipif(not _mpv(), reason="needs the player engine (mpv)")
def test_the_result_is_heard_with_its_cleaned_voice(qapp_85, quick, clips):  # noqa: F811
    q = quick
    _open(qapp_85, q, clips["count"])
    q.choose_purpose("look")
    for k in ("steady", "colour", "loud"):
        q.rows[k].tick.setChecked(False)
    q.make_b.click()
    assert _until(qapp_85, lambda: q.result is not None and not q._busy, 120)
    pl = q.player
    assert _until(qapp_85, lambda: pl._prev is not None and not pl._prev.pending and pl._ready, 60)
    with open(pl._prev.audio[0][0], encoding="utf-8") as fh:
        assert "fx_" in fh.read()                                            # (the cleaned sound is what plays)
    assert _until(qapp_85, lambda: not q.compare.note, 5) and not q.compare_hint.isVisible()


@pytest.mark.skipif(not _mpv(), reason="needs the player engine (mpv)")
def test_closing_stops_the_engine_and_the_painters(qapp_85, settings, clips):  # noqa: F811
    from udp.gui.quick_edit import QuickEditTab
    q = QuickEditTab(settings)
    q.show()
    _open(qapp_85, q, clips["count"])
    p, sides = q.player.p, list(q.player._pair.sides.values())
    q.close()
    assert not mpv_setup.alive(p)
    for s in sides:
        s.join(5)
        assert not s.is_alive()
