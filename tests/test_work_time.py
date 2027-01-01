"""30 Dec 2026 – long work in the Editor (found by the owner with a film of 2 h 21 min): the bar moves inside one big file,
the time left is said and right, Stop stops at once and nothing is changed, and 720 cuts don't freeze the window."""
import os
import random
import subprocess
import threading
import time

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from tests.test_phase85 import media, qapp_85  # noqa: E402,F401
from tests.test_phase89 import _until, editor  # noqa: E402,F401
from udp import timeleft, vedit, vfix, vsmart  # noqa: E402


@pytest.fixture(scope="module")
def long_film(tmp_path_factory):
    """50 minutes, a sound with a pause of 1.5 s every 10 s."""
    from udp.converter import ffmpeg_exe
    f = str(tmp_path_factory.mktemp("film") / "film.mkv")
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=160x90:r=5:d=3000", "-f", "lavfi", "-i",
                    "aevalsrc='0.3*sin(2*PI*300*t)*lt(mod(t,10),8.5)+0.0005*random(0)':s=16000:d=3000", "-c:v", "libx264",
                    "-preset", "ultrafast", "-g", "50", "-c:a", "aac", "-b:a", "64k", "-shortest", f], check=True)
    return f


class _Clock:
    t = 0.0

    def __call__(self):
        return self.t


@pytest.mark.parametrize("total,every", [(40, 0.2), (600, 0.5), (7200, 1.0)])
def test_the_time_left_is_right_for_short_and_long_work(total, every):
    c = _Clock()
    left = timeleft.TimeLeft(c)
    assert left.seconds() is None and left.text() == ""
    while c.t < total * 0.98:
        c.t += every
        left.feed(c.t / total)
        s = left.seconds()
        if c.t > max(4, 0.01 * total):
            assert abs(s - (total - c.t)) <= max(3, 0.08 * (total - c.t))
    c2 = _Clock()                                            # (it stands still: the time grows, it never says "almost there")
    left = timeleft.TimeLeft(c2)
    for i in range(20):
        c2.t += 1
        left.feed(i / 40)
    was = left.seconds()
    c2.t += 60
    for _ in range(10):
        c2.t += 1
        now = left.seconds()
    assert now > 1.5 * was


def test_said_as_people_say_it():
    say = timeleft.say
    assert [say(s) for s in (3, 23, 59, 185, 3600, 5400)] == ["a few seconds", "about 25 s", "about 1 min", "about 3 min",
                                                             "about 1 h", "about 1 h 30 min"]


def test_a_long_sound_tells_how_far_it_is_and_stops_in_the_middle(long_film):
    seen = []
    ranges, _thr = vsmart.quiet_in(long_film, 0, 3000, 0.6, vsmart.PAUSE_PAD, None, seen.append)
    assert 280 <= len(ranges) <= 301 and len(seen) > 100 and seen == sorted(seen) and seen[-1] > 0.98
    same, _thr = vsmart.quiet_ranges(vsmart.read_sound(long_film, 0, 3000), None, 0.6, vsmart.PAUSE_PAD)
    assert ranges == same                                    # (only its levels kept: the same pauses)
    stop, got = threading.Event(), []

    def tell(f):
        got.append(f)
        if f > 0.1:
            stop.set()
    with pytest.raises(vsmart.Stopped):
        vsmart.quiet_in(long_film, 0, 3000, 0.6, vsmart.PAUSE_PAD, stop, tell)
    assert got[-1] < 0.2


def _track(p) -> str:
    if not p.tracks_of("video"):
        p.add_track("video")
    if not p.tracks_of("audio"):
        p.add_track("audio")
    return p.tracks_of("video")[0].id


def _with_film(app, ed, film):
    p = vedit.Project()
    m = p.add_media(film)
    p.place(m.id, _track(p), 0.0)
    ed.project = p
    ed.undo_stack.clear()
    ed.refresh()
    ed.timeline.set_selection({c.id for c in p.clips})
    ed.show_workspace("edit")
    ed.fixes.refresh()
    app.processEvents()


def test_stop_is_at_once_and_nothing_is_cut(qapp_85, editor, long_film, monkeypatch):  # noqa: F811
    ed = editor
    _with_film(qapp_85, ed, long_film)
    fx = ed.fixes
    real = vsmart._sound_blocks

    def slow(*a, **k):                                       # (a slow disk)
        for x in real(*a, **k):
            time.sleep(0.03)
            yield x
    monkeypatch.setattr(vsmart, "_sound_blocks", slow)
    n = len(ed.project.clips)
    QTest.mouseClick(fx.buttons["pauses"], Qt.LeftButton)
    assert fx.busy == "pauses"
    assert _until(qapp_85, lambda: fx.prog.value() >= 20, 30), "the bar stands still"
    assert _until(qapp_85, lambda: "left" in fx.note.text() and "%" in fx.note.text(), 15), fx.note.text()
    t = time.perf_counter()
    QTest.mouseClick(fx.stop_b, Qt.LeftButton)
    qapp_85.processEvents()
    assert time.perf_counter() - t < 0.5 and not fx.busy and not fx.prog_row.isVisible()
    assert "nothing was changed" in fx.note.text() and fx.buttons["pauses"].isEnabled()
    assert _until(qapp_85, lambda: fx._last.is_set(), 10), "the work goes on behind"
    for _ in range(30):
        qapp_85.processEvents()
        time.sleep(0.01)
    assert len(ed.project.clips) == n and not ed.undo_stack and "nothing was changed" in fx.note.text()


def test_stopped_in_the_very_last_moment_is_still_not_used(qapp_85, editor, long_film, monkeypatch):  # noqa: F811
    ed = editor
    _with_film(qapp_85, ed, long_film)
    go = threading.Event()

    def found(p, ids, stop=None, say=None):                  # (it does not hear Stop at all, as before)
        go.wait(10)
        c = next(c for c in p.clips if p.track(c.track).kind == "audio")
        return {"ranges": {c.id: [(1.0, 3.0)]}, "skipped": 0}
    monkeypatch.setattr(vfix, "find_pauses", found)
    n = len(ed.project.clips)
    QTest.mouseClick(ed.fixes.buttons["pauses"], Qt.LeftButton)
    QTest.mouseClick(ed.fixes.stop_b, Qt.LeftButton)
    go.set()
    for _ in range(40):
        qapp_85.processEvents()
        time.sleep(0.01)
    assert len(ed.project.clips) == n and not ed.undo_stack


def test_the_find_windows_stop_the_same_way(qapp_85, editor, long_film, monkeypatch):  # noqa: F811
    from udp.gui import video_editor as gve
    ed = editor
    _with_film(qapp_85, ed, long_film)
    go = threading.Event()

    def deaf(mode, p, ids, o, say, stop):
        say("Listening…", 0.4)
        go.wait(10)
        return {"ok": True, "summary": "found", "edit": lambda q: None, "done": ""}
    monkeypatch.setattr(gve, "smart_find", deaf)
    d = gve.SmartDialog(ed, "novoice", [c.id for c in ed.project.clips])
    d.show()
    QTest.mouseClick(d.find_b, Qt.LeftButton)
    assert _until(qapp_85, lambda: d.prog.value() == 400, 5)
    QTest.mouseClick(d.stop_b, Qt.LeftButton)
    assert d.find_b.isEnabled() and "Stopped" in d.status.text()
    go.set()
    for _ in range(30):
        qapp_85.processEvents()
        time.sleep(0.01)
    assert d.result is None and not d.apply_b.isEnabled() and "Stopped" in d.status.text()
    d.reject()


def test_an_export_tells_the_time_and_measures_with_a_bar(long_film, tmp_path):
    p = vedit.Project()
    p.place(p.add_media(long_film).id, _track(p), 0.0, 0.0, 600.0)
    steps, seen = [], {1: [], 2: []}
    out = str(tmp_path / "o.mp4")
    vedit.export(p, out, progress=lambda f: seen[steps[-1]].append(f), stop=threading.Event(), loudness=-14.0,
                 on_step=steps.append)
    assert steps == [1, 2] and os.path.getsize(out) > 1000
    for k in (1, 2):
        assert len(seen[k]) >= 2 and max(seen[k]) > 0.8, seen


def test_720_cuts_in_a_film_take_no_time():
    p = vedit.Project()
    p.fps = 24
    p.media["m1"] = vedit.Media(id="m1", path="/x.mkv", kind="video", duration=8505.0, width=1920, height=800, fps=24,
                                has_audio=True, has_video=True)
    p.place("m1", _track(p), 0.0)
    snd = next(c for c in p.clips if p.track(c.track).kind == "audio")
    rnd = random.Random(1)
    cuts = [(11.8 * i + 3, 11.8 * i + 3 + rnd.uniform(0.6, 2.1)) for i in range(720)]
    before, t = p.duration(), time.perf_counter()
    gone = p.remove_ranges(snd.id, cuts)
    assert time.perf_counter() - t < 1.5                     # (it was 21 s)
    assert p.duration() == pytest.approx(before - gone, abs=0.05) and len(p.clips) == 1442
    for tid in {c.track for c in p.clips}:
        cs = sorted((c for c in p.clips if c.track == tid), key=lambda c: c.start)
        assert all(abs(a.end - b.start) < 1e-3 for a, b in zip(cs, cs[1:]))           # (no gap, nothing over another)
