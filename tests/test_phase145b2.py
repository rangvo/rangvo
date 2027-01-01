"""Phase 145b, part 2 – "Continue watching", the next episode, tracks remembered, two subtitles, the lines that are said,
"What did they say?", the sleep timer, lyrics. With the real player; the speech engine is played by a stand-in."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from udp import episodes, lyrics, spoken, vsmart
from udp.tools import ffmpeg_exe

from .test_phase85 import qapp_85  # noqa: F401
from .test_phase140 import _wait


def _srt(words: str) -> str:
    return "".join(f"{i + 1}\n00:{t // 60:02d}:{t % 60:02d},000 --> 00:{(t + 4) // 60:02d}:{(t + 4) % 60:02d},000\n"
                   f"{words} {i + 1}\n\n" for i, t in enumerate(range(5, 95, 10)))


@pytest.fixture(scope="module")
def series(tmp_path_factory):
    """Show S01E01 / E02: two sounds, two subtitles; a film alone."""
    exe = ffmpeg_exe()
    if not exe:
        pytest.skip("needs FFmpeg")
    d = tmp_path_factory.mktemp("series")
    (d / "e.srt").write_text(_srt("market"), encoding="utf-8")
    (d / "b.srt").write_text(_srt("বাজার"), encoding="utf-8")
    one = d / "Show S01E01.mkv"
    subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=100", "-f", "lavfi", "-i", "sine=d=100",
                    "-i", str(d / "e.srt"), "-i", str(d / "b.srt"), "-map", "0", "-map", "1", "-map", "1", "-map", "2", "-map", "3",
                    "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=ben", "-metadata:s:s:0", "language=eng",
                    "-metadata:s:s:1", "language=ben", "-c:v", "mpeg4", "-g", "10", "-c:a", "aac", "-c:s", "srt",
                    "-disposition:s", "0", str(one)], check=True, timeout=120)
    shutil.copy(one, d / "Show S01E02.mkv")
    shutil.copy(one, d / "Alone.mkv")
    for n in "eb":
        (d / f"{n}.srt").unlink()
    return d


@pytest.fixture()
def page(qapp_85, settings, tmp_path, monkeypatch):  # noqa: F811
    from udp import paths, player_memory
    from udp.gui.player_page import PlayerPage
    conf = paths.data_dir() / "mpv" / "mpv.conf"                  # (no sound card needed, and no noise at night)
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text("ao=null\n" + ("" if sys.platform == "win32" else "vo=x11\nhwdec=no\n"), encoding="utf-8")
    mem = player_memory.PlayerMemory(tmp_path / "memory.json")
    monkeypatch.setattr(player_memory, "shared", lambda path=None: mem)
    settings.player_next_episode = True
    p = PlayerPage(settings)
    if not p.engine.full:
        p.shutdown()
        pytest.skip("needs the player's library (libmpv)")
    p.resize(1200, 700)
    p.show()
    yield p
    p.shutdown()
    p.hide()


def _open(app, page, path):
    page.add([str(path)])
    assert _wait(app, lambda: page._film_ready and page._dur > 90, 15), page.engine.errors


# ------------------------------------------------------------------ continue watching
def test_continue_watching_with_a_picture_and_one_click(qapp_85, page, series):  # noqa: F811
    assert page.stage.currentWidget() is page.home
    assert _wait(qapp_85, lambda: page.home.note.isVisible(), 3)
    _open(qapp_85, page, series / "Alone.mkv")
    assert page.stage.currentWidget() is page.engine.widget and page.engine.widget.isVisible()
    page.engine.seek(50)
    assert _wait(qapp_85, lambda: page._pos() > 49, 5)
    page.stop()
    home = page.home
    assert page.stage.currentWidget() is home
    from udp.gui.player_home import ITEM, SHOT
    assert _wait(qapp_85, lambda: home.list.count() == 1 and home.list.item(0).data(SHOT) is not None, 10)
    assert home.list.item(0).data(ITEM)["name"] == "Alone.mkv" and "left" in home.list.item(0).data(ITEM)["hint"]
    r = home.list.visualItemRect(home.list.item(0))
    QTest.mouseClick(home.list.viewport(), Qt.LeftButton, pos=r.center())
    assert _wait(qapp_85, lambda: page.current.endswith("Alone.mkv") and page._pos() > 48, 10)
    page.stop()
    home.removed.emit(home.list.item(0).data(ITEM)["src"])
    assert _wait(qapp_85, lambda: home.list.count() == 0 and home.note.isVisible(), 5)


def test_gone_files_are_not_offered_and_a_finished_episode_offers_the_next(page, series, tmp_path):
    from udp.gui.player_home import cards
    page.memory.remember(str(tmp_path / "gone.mkv"), 50, 100)
    page.memory.remember(str(series / "Show S01E01.mkv"), 100, 100)
    got = cards(page.memory.recent())
    assert [c["hint"] for c in got] == ["Next episode"] and got[0]["src"].endswith("Show S01E02.mkv")


def test_the_name_keeps_its_letters_and_a_deleted_film_is_let_go(qapp_85, page, series, tmp_path, monkeypatch):  # noqa: F811
    """His PC, 29 Dec: Windows compares names in small letters – the card then played "alone.mkv"."""
    from udp import film_peek, player_memory
    monkeypatch.setattr(player_memory, "key_for", lambda s: s if "://" in s else os.path.abspath(s).lower())
    f = tmp_path / "My Film.mkv"
    shutil.copy(series / "Alone.mkv", f)
    page.memory.remember(str(f), 50, 100, "My Film.mkv")
    assert page.memory.recent()[0]["src"] == str(f)
    asked = []

    def slow(path, t, width=0):
        asked.append(path)
        time.sleep(0.6)
        return None
    monkeypatch.setattr(film_peek, "one", slow)
    page.home.look()
    assert _wait(qapp_85, lambda: page.home._open == str(f), 5)
    page.release_files([str(tmp_path)])
    assert not page.home._open                                                       # (closed before it is deleted)
    os.remove(f)
    n = len(asked)
    _wait(qapp_85, lambda: False, 0.6)
    assert len(asked) == n and page.home.list.count() == 0


# ------------------------------------------------------------------ the next episode
def test_the_next_episode_waits_and_starts_with_the_same_languages(qapp_85, page, series, monkeypatch):  # noqa: F811
    from udp.gui import player_film
    monkeypatch.setattr(player_film, "WAIT", 2)
    _open(qapp_85, page, series / "Show S01E01.mkv")
    page.audio_box.setCurrentIndex(2)
    page.audio_box.activated.emit(2)
    page.sub_box.setCurrentIndex(2)
    page.sub_box.activated.emit(2)
    assert _wait(qapp_85, lambda: page.engine.track_id("sub") == 2 and page.engine.track_id("audio") == 2, 5)
    page.engine.seek(98)
    assert _wait(qapp_85, lambda: page.next_row.isVisible(), 10) and "S01E02" in page.next_l.text()
    QTest.mouseClick(page.next_no_b, Qt.LeftButton)
    assert not page.next_row.isVisible() and page.current.endswith("E01.mkv")
    _wait(qapp_85, lambda: False, 2.5)
    assert page.current.endswith("E01.mkv")                                          # (Cancel means no)
    page._next_offer(str(series / "Show S01E02.mkv"))
    assert _wait(qapp_85, lambda: page.current.endswith("E02.mkv") and page._film_ready, 15)
    assert _wait(qapp_85, lambda: page.engine.track_id("sub") == 2 and page.engine.track_id("audio") == 2, 5)


def test_escape_cancels_first_and_a_film_alone_just_ends(qapp_85, page, series):  # noqa: F811
    _open(qapp_85, page, series / "Alone.mkv")
    page._next_offer("x")
    page.do_action("leave_fullscreen")
    assert not page._next_path
    page.engine.seek(98)
    assert _wait(qapp_85, lambda: page._ended_handled, 10)
    _wait(qapp_85, lambda: False, 0.5)
    assert not page.next_row.isVisible() and page.current.endswith("Alone.mkv")


def test_names_of_episodes(tmp_path):
    for n in ("A S01E09.mkv", "A S01E10.mkv", "A S02E01.mkv", "B 1x03.avi", "Class 7.mp4", "Class 8.mp4", "Film 2019.mkv", "Film 2020.mkv"):
        (tmp_path / n).touch()
    ex = {".mkv", ".avi", ".mp4"}
    nxt = lambda n: os.path.basename(episodes.next_of(str(tmp_path / n), ex))      # noqa: E731
    assert nxt("A S01E09.mkv") == "A S01E10.mkv" and nxt("A S01E10.mkv") == "A S02E01.mkv" and nxt("Class 7.mp4") == "Class 8.mp4"
    assert nxt("B 1x03.avi") == "" and nxt("Film 2019.mkv") == ""


# ------------------------------------------------------------------ remembered for each film
def test_tracks_and_delays_belong_to_their_film(qapp_85, page, series, tmp_path):  # noqa: F811
    outside = tmp_path / "other words.srt"
    outside.write_text(_srt("outside"), encoding="utf-8")
    _open(qapp_85, page, series / "Alone.mkv")
    page.sub_delay.setValue(1.5)
    page.audio_delay.setValue(-0.2)
    page._add_sub_file(str(outside))
    page.engine.set_track("sub2", 2)
    assert _wait(qapp_85, lambda: page.engine.track_id("sub") == 3 and page.engine.track_id("sub2") == 2, 5)
    _open(qapp_85, page, series / "Show S01E01.mkv")
    assert page.sub_delay.value() == 0 and page.audio_delay.value() == 0             # (the fault: it stayed)
    assert page.engine._get("sub-delay", None) == 0 and page.engine._get("audio-delay", None) == 0
    assert page.engine.track_id("sub2") == 0
    _open(qapp_85, page, series / "Alone.mkv")
    assert page.sub_delay.value() == 1.5 and abs(page.engine._get("sub-delay", 0) - 1.5) < 0.01
    assert abs(page.engine._get("audio-delay", 0) + 0.2) < 0.01
    assert _wait(qapp_85, lambda: page.engine.track_id("sub2") == 2, 5)
    on = next(t for t in page.engine.tracks() if t.get("type") == "sub" and t["id"] == page.engine.track_id("sub"))
    assert on["external-filename"].endswith("other words.srt")
    assert page.sub2_box.currentData() == 2 and page.sub_box.currentData() == on["id"]


# ------------------------------------------------------------------ the lines
def test_a_word_is_found_and_the_film_goes_there(qapp_85, page, series):  # noqa: F811
    _open(qapp_85, page, series / "Alone.mkv")
    page.engine.pause()
    page.do_action("find_said")
    assert _wait(qapp_85, lambda: len(page.lines.cues) == 9, 10)
    page.lines.search.setText("market 6")
    assert page.lines.list.count() == 1
    QTest.keyClick(page.lines.search, Qt.Key_Return)
    assert _wait(qapp_85, lambda: abs(page._pos() - 55) < 0.3, 5)
    page.lines.search.setText("market")
    seen = []
    for _ in range(3):
        QTest.keyClick(page.lines.search, Qt.Key_Return)
        _wait(qapp_85, lambda: False, 0.5)
        seen.append(round(page._pos()))
    assert seen == [65, 75, 85]
    page.lines.search.clear()
    assert page.lines.list.count() == 9
    r = page.lines.list.visualItemRect(page.lines.list.item(1))
    page.lines.list.scrollToTop()
    r = page.lines.list.visualItemRect(page.lines.list.item(1))
    QTest.mouseClick(page.lines.list.viewport(), Qt.LeftButton, pos=QPoint(20, r.center().y()))
    assert _wait(qapp_85, lambda: abs(page._pos() - 15) < 0.3, 5)
    page.engine.seek(47)
    assert _wait(qapp_85, lambda: page.lines.list.currentRow() == 4, 5)                    # (the list follows the film)


def test_what_did_they_say_shows_them_only_for_that_part(qapp_85, page, series):  # noqa: F811
    _open(qapp_85, page, series / "Alone.mkv")
    page.engine.set_track("sub", None)
    page.engine.seek(40)
    assert _wait(qapp_85, lambda: page._pos() > 39.5 and page.engine.track_id("sub") == 0, 5)
    page.do_action("what_said")
    assert _wait(qapp_85, lambda: 29 < page._pos() < 33 and page.engine.track_id("sub") == 1, 5)
    page._keep_tracks()
    assert not page.memory.tracks(page.current).get("s")                                   # (not a choice to remember)
    page.engine.seek(39.8)
    assert _wait(qapp_85, lambda: page._pos() > 40.6 and page.engine.track_id("sub") == 0, 8)


class _Heard:
    """A stand-in for the speech engine: "word N" for each piece of ten seconds."""
    def __init__(self, monkeypatch, wait=0.0):
        self.n = 0
        monkeypatch.setattr(vsmart, "available", lambda: True)
        monkeypatch.setattr(vsmart, "have_model", lambda _k: True)

        def listen(audio, model, language, translate, progress, stop):
            time.sleep(wait)
            if stop.is_set():
                raise vsmart.Stopped()
            long = len(audio) / vsmart.RATE
            self.n += 1
            return [{"start": 1.0, "end": min(4.0, long), "text": f"heard {self.n}",
                     "words": [(1.0, 2.0, " heard"), (2.0, min(4.0, long), f" {self.n}")]}], "en"
        monkeypatch.setattr(vsmart, "transcribe", listen)


def test_subtitles_from_the_speech_are_shown_while_they_are_made(qapp_85, page, series, tmp_path, monkeypatch):  # noqa: F811
    film = tmp_path / "Talk.mkv"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-i", str(series / "Alone.mkv"), "-map", "0:v", "-map", "0:a:0", "-c", "copy",
                    str(film)], check=True)
    heard = _Heard(monkeypatch, 0.5)
    _open(qapp_85, page, film)
    page.engine.seek(50)
    _wait(qapp_85, lambda: page._pos() > 49, 5)
    page.lines.make.emit("base", False)
    out = tmp_path / "Talk.speech.srt"
    assert _wait(qapp_85, lambda: page.engine.track_id("sub") > 0 and len(page.lines.cues) >= 1, 10)
    assert page._speech is not None and page.memory.flag(str(film), "half")
    assert 45 < page.lines.cues[0][0] < 55                                                 # (where you are watching comes first)
    assert _wait(qapp_85, lambda: page._speech is None, 20) and out.exists() and heard.n >= 3
    assert not page.memory.flag(str(film), "half") and "Finished" in page.lines.note.text()
    assert len(spoken.cues_of(str(out))) == len(page.lines.cues) and page.engine.track_id("sub") > 0
    assert sum(1 for t in page.engine.tracks() if t.get("type") == "sub") == 1
    # opened again: it is there by itself; another film stops the listening
    _open(qapp_85, page, series / "Alone.mkv")
    _open(qapp_85, page, film)
    assert _wait(qapp_85, lambda: any(str(t.get("external-filename", "")).endswith("Talk.speech.srt") for t in page.engine.tracks()), 5)
    page.lines.make.emit("base", True)
    assert _wait(qapp_85, lambda: page._speech is not None and page.lines.stop_b.isVisibleTo(page.lines), 3)
    _open(qapp_85, page, series / "Alone.mkv")
    assert page._speech is None and page.lines.make_b.isVisibleTo(page.lines)


# ------------------------------------------------------------------ sleep, songs
def test_sleep_timer_pauses_and_gives_the_sound_back(qapp_85, page, series, monkeypatch):  # noqa: F811
    from udp.gui import player_film
    monkeypatch.setattr(player_film, "FADE", 1.0)
    _open(qapp_85, page, series / "Show S01E01.mkv")
    page.sleep_in(2 / 60)
    assert _wait(qapp_85, lambda: page.engine._get("volume", 100) < page.vol.value() - 5, 5)
    assert _wait(qapp_85, lambda: page.engine.state()["paused"], 5)
    assert _wait(qapp_85, lambda: round(page.engine._get("volume", 0)) == page.vol.value(), 3) and not page._sleep
    page.sleep_in("end")
    page.engine.play()
    page.engine.seek(98)
    assert _wait(qapp_85, lambda: page._ended_handled, 10)
    _wait(qapp_85, lambda: False, 0.5)
    assert not page.next_row.isVisible() and not page._sleep


def test_lyrics_follow_the_song(qapp_85, page, tmp_path):  # noqa: F811
    song = tmp_path / "Song.mp3"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=100", str(song)], check=True)
    (tmp_path / "Song.lrc").write_text("[ar:Me]\n[offset:0]\n[00:05.00][01:05.00]Again\n[00:20.50]<00:20.50>One <00:21.00>two\n[00:30.00]\n",
                                       encoding="utf-8")
    _open(qapp_85, page, song)
    assert _wait(qapp_85, lambda: [c[2] for c in page.lines.cues] == ["Again", "One two", "Again"], 5)
    assert page.lines.cues[1][:2] == (20.5, 30.0)
    page.lines.go.emit(20.5)
    assert _wait(qapp_85, lambda: page._pos() > 20, 5)
    assert _wait(qapp_85, lambda: "One two" in str(page.engine._get("sub-text", "")), 5), (page.engine.tracks(), page.engine.track_id("sub"), page._pos(), page.engine._get("sub-text", None), page.engine.errors)
    assert lyrics.parse("just words\nwithout times") == [] and lyrics.plain("just words\n\nmore") == ["just words", "more"]


def test_nothing_of_this_holds_the_window(qapp_85, page):  # noqa: F811
    """A thousand remembered films and three thousand lines."""
    for i in range(480):
        page.memory.remember(f"/nowhere/{i}.mkv", 60, 1000)
    cues = [(i * 2.0, i * 2.0 + 1.5, f"line {i} with some words") for i in range(3000)]
    page.lines.show_lines(cues)
    t0 = time.perf_counter()
    page.home.look()
    a = time.perf_counter()
    page.lines.search.setText("words")
    b = time.perf_counter()
    assert a - t0 < 0.15 and b - a < 0.3, (a - t0, b - a)
    assert np.isfinite(a)
