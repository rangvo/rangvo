"""Phase 137 – The Editor, solid: a crash of the picture or the sound never reaches Rangvo (udp/vhelper.py)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import pytest

pytest.importorskip("PySide6")
from udp import crash, mpv_setup, vcache, vcomp, vhelper, vkeep, vsmart
from udp import vedit as ve
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


# ------------------------------------------------------------------ helpers
@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a, "Clean")
    return a


def _ff(*args):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *args], check=True, timeout=300,
                   creationflags=0x08000000 if os.name == "nt" else 0)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("p137")
    out = {}
    for name, size, rate, dur in (("hd", "1920x1080", 30, 12), ("small", "640x360", 25, 8), ("other", "640x360", 25, 6)):
        f = str(d / f"{name}.mp4")
        _ff("-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}:d={dur}", "-f", "lavfi", "-i",
            f"sine=frequency={440 if name != 'other' else 660}:duration={dur}", "-c:v", "libx264", "-preset", "veryfast",
            "-g", "120", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", f)
        out[name] = f
    return out


@pytest.fixture(autouse=True)
def _own(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UDP_NO_DIALOGS", "1")
    old = vcache.BASE
    vhelper.forgive()
    yield
    vhelper.forgive()
    vcache.BASE = old
    vcache._have.clear()


def _until(app, cond, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.004)
    return False


def _pump(app, s):
    _until(app, lambda: False, s)


@pytest.fixture()
def editor(app):
    from udp.config import Settings
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(Settings())
    ed.resize(1366, 700)
    ed.show()
    _pump(app, 0.1)
    yield ed
    ed.dirty = False
    ed.shutdown()
    ed.close()
    ed.deleteLater()
    _pump(app, 0.05)


def _add(ed, *paths):
    def f(p):
        v = p.tracks_of("video")[-1].id
        t = 0.0
        for x in paths:
            t = p.clip(p.place(p.add_media(x).id, v, t)[0]).end
    assert ed.apply(f, "added")


def _ready(app, ed):
    m = ed.monitor
    assert _until(app, lambda: m.canvas.img is not None and m._rt.idle(), 40)
    assert m.helper is not None and m.helper.running()
    if mpv_setup.load() is not None:
        assert _until(app, lambda: m.p is not None and m._ready, 40), \
            f"no sound: player {m.p}, note {m.error!r}, lists {m._prev is not None}, status {ed.status.text()!r}"
    return m


def _kill(h):
    import psutil
    psutil.Process(h.pid()).kill()


def _notes():
    return [p.read_text(encoding="utf-8") for p in crash.helper_reports()]


# ------------------------------------------------------------------ Part 1: a crash can't reach Rangvo
def test_the_picture_is_the_same_as_painted_here(app, editor, clips):
    """(Without a title: Windows' pretend screen used by the tests has no fonts – the next test has the title.)"""
    ed = editor
    _add(ed, clips["small"])
    m = _ready(app, ed)
    ed.set_playhead(2.0)
    assert _until(app, lambda: m._rt.idle() and abs(m.frame_t - 2.0) < 1e-6)
    _pump(app, 0.05)
    here = vcomp.Compositor(preview=True).render(m.project, 2.0, m.canvas.img.width(), m.canvas.img.height())
    assert here == m.canvas.img                                       # (pixel for pixel)


def test_a_title_looks_the_same_as_painted_here(clips, tmp_path):
    """In a process with the real screen's fonts (on Windows), as Rangvo runs."""
    code = """
import sys, threading
sys.path.insert(0, '.')
from PySide6.QtWidgets import QApplication
from udp.gui import theme
a = QApplication([])
theme.apply(a, "Clean")
from udp import vcomp, vedit as ve, vhelper
p = ve.Project.new()
p.place(p.add_media(sys.argv[1]).id, p.tracks_of("video")[-1].id, 0.0)
p.add_generated("title", {"text": "Hello"}, None, 0.0, 4.0)
p.add_generated("title", {"text": "Name", "size": 40}, None, 0.0, 4.0)
got, done = [], threading.Event()
h = vhelper.Helper()
h.start()
t = h.painter(0, lambda img, req: (got.append(img), done.set()))
t.start()
t.request(p, 2.0, 1280, 720)
assert done.wait(60)
here = vcomp.Compositor(preview=True).render(p, 2.0, 1280, 720)
same = here == got[0]
if not same:
    here.save(sys.argv[2] + "/here.png"); got[0].save(sys.argv[2] + "/helper.png")
h.close()
print("SAME" if same else "DIFFERENT", a.platformName(), flush=True)
import os
os._exit(0)
"""
    env = {k: v for k, v in os.environ.items() if k not in ("QT_QPA_PLATFORM", "PYTEST_CURRENT_TEST")}
    if os.name != "nt":
        env["QT_QPA_PLATFORM"] = "offscreen"
    r = subprocess.run([sys.executable, "-c", code, clips["small"], str(tmp_path)], env=env, capture_output=True, text=True,
                       timeout=180, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       creationflags=0x08000000 if os.name == "nt" else 0)
    assert "SAME" in r.stdout, r.stdout + r.stderr[-1500:]


@pytest.mark.skipif(mpv_setup.load() is None, reason="needs the player engine (mpv)")
def test_killed_while_playing_it_plays_on_at_the_same_moment(app, editor, clips):
    ed = editor
    _add(ed, clips["hd"])
    m = _ready(app, ed)
    said = []
    m.told.connect(said.append)
    ed.set_playhead(1.0)
    ed.toggle_play()
    assert _until(app, lambda: m.pos() > 2.0)
    pid, at, t0 = m.helper.pid(), m.pos(), time.monotonic()
    _kill(m.helper)
    assert _until(app, lambda: m.helper.pid() not in (0, pid) and m._ready and m.playing() and m.p.time_pos is not None, 40)
    back = time.monotonic() - t0
    n = m.rendered
    assert at - 0.5 < m.pos() < at + back + 0.7                       # (the same moment)
    assert _until(app, lambda: m.rendered > n + 15 and m.pos() > at + 0.5, 15)     # (it plays on)
    assert m.playing() and ed.project.clips and said == ["The preview was restarted"]
    assert m.helper.restarts == 1 and any("Rangvo itself went on" in x for x in _notes())
    ed.toggle_play()
    assert not m.playing()


@pytest.mark.skipif(mpv_setup.load() is None, reason="needs the player engine (mpv)")
def test_play_pressed_before_the_sound_is_there_gets_the_sound(app, editor, clips):
    ed = editor
    _add(ed, clips["small"])
    m = ed.monitor
    assert m.p is None
    ed.toggle_play()                                                  # (its cut lists are still being written)
    assert m.playing()
    assert _until(app, lambda: m.p is not None and m._ready and m.p.time_pos, 40)
    assert m._clock is None and m.playing() and m.pos() > 0
    ed.toggle_play()
    assert not m.playing()


def test_killed_while_the_playhead_is_dragged_and_nothing_is_lost(app, editor, clips):
    ed = editor
    _add(ed, clips["hd"], clips["small"])
    m = _ready(app, ed)
    m.drag(True)
    for i in range(40):
        ed.set_playhead(0.2 * i, from_timeline=True)
        _pump(app, 0.015)
        if i == 20:
            _kill(m.helper)
    m.drag(False)
    ed.set_playhead(9.0)
    assert _until(app, lambda: m.helper.running() and m._rt.idle() and abs(m.frame_t - 9.0) < 1e-6, 40)
    assert len(ed.project.clips) == 4 and m.helper.restarts == 1
    assert ed.apply(lambda p: p.split(4.0), "cut") and len(ed.project.clips) == 6    # (and one works on)


def test_a_helper_that_stops_answering_is_ended_after_3_seconds(app, editor, clips):
    import psutil
    ed = editor
    _add(ed, clips["small"])
    m = _ready(app, ed)
    pid = m.helper.pid()
    for x in [psutil.Process(pid), *psutil.Process(pid).children(recursive=True)]:   # (a venv's python.exe on Windows only
        x.suspend()                                                                  #  starts the real one)
    t0 = time.monotonic()
    assert _until(app, lambda: m.helper.pid() not in (0, pid) and m.helper.ready, 40)
    assert time.monotonic() - t0 > 2.5 and not psutil.pid_exists(pid)
    assert "didn't answer for 3 s" in _notes()[0]
    ed.set_playhead(3.0)
    assert _until(app, lambda: abs(m.frame_t - 3.0) < 1e-6)


def test_a_file_that_crashes_the_fast_decoder_is_read_with_one_thread(app, clips, editor, monkeypatch):
    monkeypatch.setenv("UDP_TEST_CRASH_ON", "fast:small.mp4")
    ed = editor
    ed.monitor.helper.close()                                         # (one started without the pretend fault)
    ed.monitor.helper = None
    ed.monitor._rt = None
    _add(ed, clips["small"])
    m = ed.monitor
    assert _until(app, lambda: m.canvas.img is not None, 60)
    path = os.path.abspath(clips["small"])
    assert m.helper.restarts == 2 and path in vhelper.SAFE and path not in vhelper.UNREADABLE
    ed.set_playhead(5.0)
    assert _until(app, lambda: abs(m.frame_t - 5.0) < 1e-6) and m.helper.restarts == 2


def test_a_file_that_crashes_every_decoder_becomes_a_card_never_a_loop(app, clips, editor, monkeypatch):
    monkeypatch.setenv("UDP_TEST_CRASH_ON", "small.mp4")
    ed = editor
    ed.monitor.helper.close()
    ed.monitor.helper = None
    ed.monitor._rt = None
    said = []
    ed.monitor.told.connect(said.append)
    _add(ed, clips["small"], clips["other"])
    m = ed.monitor
    assert _until(app, lambda: m.canvas.img is not None, 60)
    n = m.helper.restarts
    assert n == 3 and os.path.abspath(clips["small"]) in vhelper.UNREADABLE and "small.mp4 can't be read" in said
    c = m.canvas.img.pixelColor(12, 12)
    assert c.red() > c.green() + 10                                   # (the card, not a black hole)
    ed.set_playhead(9.0)                                              # (the other clip shows as always)
    assert _until(app, lambda: abs(m.frame_t - 9.0) < 1e-6)
    _pump(app, 1.0)
    assert m.helper.restarts == n
    # the export says which file it is instead of leaving a hole in the film
    ed.project.set_props([ed.project.on_track(ed.project.tracks_of("video")[-1].id)[0].id], {"scale": 0.8})
    with pytest.raises(RuntimeError, match="small.mp4 can't be read"):
        ve.export(ed.project, os.path.join(os.environ["UDP_DATA_DIR"], "x.mp4"))


def test_too_many_crashes_in_a_minute_wait_for_the_user(app, editor, clips):
    ed = editor
    _add(ed, clips["small"])
    m = _ready(app, ed)
    said = []
    m.told.connect(said.append)
    for _ in range(vhelper.MAX_IN_MINUTE + 1):
        if m.helper.resting:
            break
        assert _until(app, lambda: m.helper.running() and m.helper.ready or m.helper.resting, 40)
        if m.helper.running():
            pid = m.helper.pid()
            _kill(m.helper)
            assert _until(app, lambda: m.helper.pid() != pid, 20)
    assert m.helper.resting and not m.helper.running()
    _pump(app, 0.2)
    assert "press Play" in said[-1] and len(ed.project.clips) == 2
    ed.toggle_play()                                                  # (one more try)
    assert _until(app, lambda: m.helper.running() and m.playing() and m.pos() > 0.3, 40)


@pytest.mark.parametrize("what", ["export", "render"])
def test_a_job_whose_process_is_killed_starts_again_and_finishes(app, clips, tmp_path, what):
    import psutil
    vcache.BASE = str(tmp_path / "v")
    p = ve.Project.new()
    m = p.add_media(clips["hd"])
    c = p.place(m.id, p.tracks_of("video")[-1].id, 0.0)[0]
    p.set_grade([c], {"saturation": 0.3})
    killed, seen = [], []

    def progress(*a):
        seen.append(a)
        if not killed and len(seen) > 3:
            for w in list(vhelper._busy):
                killed.append(w.pr.pid)
                psutil.Process(w.pr.pid).kill()
    if what == "export":
        out = ve.export(p, str(tmp_path / "out.mp4"), progress=progress, size=(640, 360))
        info = ve.probe(out)
        assert abs(info.duration - 12.0) < 0.15 and info.has_audio
        assert os.listdir(tmp_path).count("out.mp4") == 1 and not [f for f in os.listdir(tmp_path) if "rendering" in f]
    else:
        assert vcache.render_segments(p, [0, 1, 2], progress=progress) >= 1
        assert all(vcache.cached(p, i) for i in (0, 1, 2))
        # (what the killed process was writing stays, under its own name – at most that one)
        assert len([f for f in os.listdir(vcache.render_dir()) if f.endswith(".part.mp4")]) <= 1
    assert killed and any("during a job" in x for x in _notes())


def test_a_stopped_job_stops_at_once_and_the_next_one_uses_the_same_process(app, clips, tmp_path):
    vcache.BASE = str(tmp_path / "v")
    p = ve.Project.new()
    c = p.place(p.add_media(clips["hd"]).id, p.tracks_of("video")[-1].id, 0.0)[0]
    p.set_grade([c], {"saturation": 0.3})
    stop = threading.Event()
    threading.Timer(1.5, stop.set).start()
    t0 = time.monotonic()
    with pytest.raises(InterruptedError):
        ve.export(p, str(tmp_path / "o.mp4"), stop=stop)
    assert time.monotonic() - t0 < 5 and not (tmp_path / "o.mp4").exists()
    a = [t for t, _f in vsmart._frames(clips["small"], 0.0, 4.0, 160, "gray", 0.5)]
    pids = {w.pr.pid for w in vhelper._idle}
    g = vsmart._frames(clips["small"], 0.0, 8.0, 160, "rgb24")
    t, f = next(g)                                                    # (only the first: the process is kept all the same)
    g.close()
    assert len(a) == 8 and f.shape == (90, 160, 3) and {w.pr.pid for w in vhelper._idle} == pids


def test_no_decoder_and_no_player_in_rangvos_own_process(app, editor, clips):
    """The heart of Phase 137: with a clip open and playing, Rangvo's own process holds none of its files open and has no
    painter of its own."""
    import psutil
    ed = editor
    _add(ed, clips["hd"])
    m = _ready(app, ed)
    ed.toggle_play()
    assert _until(app, lambda: m.pos() > 0.5)
    mine = [f.path for f in psutil.Process().open_files()]
    assert os.path.abspath(clips["hd"]) not in mine
    assert not [t.name for t in threading.enumerate() if t.name == "udp-compositor"]
    ed.toggle_play()


def test_the_helper_leaves_with_rangvo(app, clips, tmp_path):
    import psutil
    code = ("import sys,time; sys.path.insert(0, '.')\n"
            "from udp import vhelper\n"
            "h = vhelper.Helper(); h.start()\n"
            "while not h.ready: time.sleep(0.02)\n"
            "print(h.pid(), flush=True); time.sleep(60)\n")
    pr = subprocess.Popen([sys.executable, "-c", code], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          stdout=subprocess.PIPE, text=True)
    pid = int(pr.stdout.readline())
    assert psutil.pid_exists(pid)
    pr.kill()                                                         # (a forced end of Rangvo)
    pr.wait()
    end = time.monotonic() + 10
    while psutil.pid_exists(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert not psutil.pid_exists(pid)


# ------------------------------------------------------------------ no work is lost
def test_autosave_comes_while_one_keeps_working_and_keeps_ten_versions(app, editor, clips, monkeypatch):
    ed = editor
    _add(ed, clips["small"])
    t0 = time.monotonic()
    while time.monotonic() - t0 < 6.5:                                # (a change every 0.2 s: never a pause)
        ed.apply(lambda p: p.set_zone if False else setattr(p, "zone", [0.0, 1.0 + (time.monotonic() - t0) / 10]), "z")
        _pump(app, 0.2)
    assert os.path.exists(ed.keeper.path)
    with open(ed.keeper.path, encoding="utf-8") as f:
        assert len(json.load(f)["clips"]) == 2
    monkeypatch.setattr(vkeep, "APART", 0.0)
    for i in range(13):
        ed.apply(lambda p, i=i: setattr(p, "zone", [0.0, 2.0 + i * 0.2]), "z")
        ed._autosave()
    vs = ed.keeper.versions()
    assert len(vs) == vkeep.KEEP
    now = ed.project.zone
    assert ed.open_version(vs[3][0]) and ed.project.zone == [0.0, pytest.approx(2.0 + 9 * 0.2, abs=0.05)]
    ed.undo()
    assert ed.project.zone == now
    ed._clear_autosave()
    assert not os.path.exists(ed.keeper.path) and len(ed.keeper.versions()) == vkeep.KEEP


def test_a_write_cut_off_in_the_middle_leaves_the_last_whole_one(tmp_path, monkeypatch):
    k = vkeep.Keeper(str(tmp_path))
    p = ve.Project.new()
    p.add_generated("title", {"text": "one"}, None, 0.0, 2.0)
    k.put(p, "")
    q = p.copy()
    q.clips[0].gen["text"] = "two"

    def dies(_fd):
        raise OSError("the power went")
    monkeypatch.setattr(os, "fsync", dies)
    k.put(q, "")
    with open(k.path, encoding="utf-8") as f:
        assert json.load(f)["clips"][0]["gen"]["text"] == "one"


# ------------------------------------------------------------------ Part 2: like butter
@pytest.mark.skipif(mpv_setup.load() is None, reason="needs the player engine (mpv)")
def test_the_monitor_plays_every_picture_with_the_sound(app, editor, clips):
    ed = editor
    _add(ed, clips["hd"])
    m = _ready(app, ed)
    ed.toggle_play()
    assert _until(app, lambda: m.pos() > 0.8)
    seen = []
    m.painted.connect(lambda _i: seen.append((m.frame_t, m.pos())))
    t0, p0 = time.monotonic(), m.pos()
    _pump(app, 3.0)
    took = time.monotonic() - t0
    ed.toggle_play()
    late = sorted(abs(b - a) for a, b in seen)
    assert 0.93 < (seen[-1][1] - p0) / took < 1.07
    assert len({round(a, 3) for a, _b in seen}) / took > 20                   # (it was 11; 30 on a free PC)
    assert late[int(len(late) * 0.9)] < 0.04                                  # (picture and sound)


def test_no_speakers_plays_at_once_and_a_plug_brings_the_sound(app, editor, clips, monkeypatch):
    there = [False]
    monkeypatch.setattr(mpv_setup, "sound_device", lambda: there[0])
    ed = editor
    m = ed.monitor
    _add(ed, clips["small"])
    m.headless = False
    assert _until(app, lambda: m._prev is not None and m.canvas.img is not None, 40)
    assert m.p is None and m._ready
    ed.toggle_play()
    t0 = time.monotonic()
    assert _until(app, lambda: m.pos() > 0.3, 2) and time.monotonic() - t0 < 0.6
    ed.toggle_play()
    if mpv_setup.load() is None:
        return
    there[0] = True
    m.headless = True                                                 # (the pretend device of the tests)
    ed.toggle_play()
    assert _until(app, lambda: m.p is not None and m._ready and m._clock is None and m.playing(), 20)


def _many(ed, clips, n=250):
    def f(p):
        a, b = p.add_media(clips["small"]), p.add_media(clips["other"])
        v = p.tracks_of("video")
        t = 0.0
        for i in range(n):
            new = p.place((a, b)[i % 2].id, v[i % 2].id, t, 0.4, 1.0 + (i % 4) * 0.4)
            t = max(p.clip(x).end for x in new)
            if i % 5 == 0:
                p.set_transition([new[0]], {"type": "dissolve", "dur": 0.4})
            if i % 7 == 0:
                p.set_grade([new[0]], {"saturation": 0.8})
    assert ed.apply(f, "many")


def test_500_clips_never_hold_the_window(app, editor, clips):
    ed = editor
    _many(ed, clips)
    assert len(ed.project.clips) == 500
    ed.timeline.fit()
    _pump(app, 2.0)
    vid = next(c for c in ed.project.clips if ed.project.track(c.track).kind == "video")

    def held(fn, s=0.8):
        a = time.perf_counter()
        fn()
        worst = time.perf_counter() - a
        end = time.monotonic() + s
        while time.monotonic() < end:
            a = time.perf_counter()
            app.processEvents()
            worst = max(worst, time.perf_counter() - a)
            time.sleep(0.002)
        return worst
    limit = 0.25                                                      # (a busy test PC; measured alone it is under 0.1)
    assert held(lambda: ed.apply(lambda p: p.trim(vid.id, "out", vid.end - 0.2), "t")) < limit    # (it was 0.7 s)
    assert held(ed.undo) < limit
    assert held(lambda: ed.timeline.set_selection({vid.id})) < limit
    app.processEvents()
    ed.timeline.viewport().repaint()
    n = [0]
    real = ed.timeline._paint_all
    ed.timeline._paint_all = lambda p: (n.__setitem__(0, n[0] + 1), real(p))
    for i in range(20):                                               # (the playhead alone: the clips aren't painted again)
        ed.playhead = i / 5
        ed.timeline.move_playhead()
        app.processEvents()
    assert n[0] <= 1


def test_a_quick_copy_is_a_whole_and_separate_copy(clips):
    p = ve.Project.new()
    m = p.add_media(clips["small"])
    c = p.clip(p.place(m.id, p.tracks_of("video")[-1].id, 0.0)[0])
    c.keys["scale"] = [[0.0, 1.0, "linear"]]
    c.grade["lift"] = [0.1, 0.0, 0.0]
    p.add_marker(1.0, "here")
    q = p.copy()
    assert q == p and q.to_dict() == p.to_dict() and ve.Project.from_dict(p.to_dict()).to_dict() == p.to_dict()
    q.clip(c.id).keys["scale"][0][1] = 2.0
    q.clip(c.id).grade["lift"][0] = 0.9
    q.markers[0]["name"] = "there"
    q.media[m.id].name = "x"
    q.tracks[0].muted = True
    assert c.keys["scale"][0][1] == 1.0 and c.grade["lift"][0] == 0.1 and p.markers[0]["name"] == "here"
    assert p.media[m.id].name == "small.mp4" and not p.tracks[0].muted


def test_dragging_the_playhead_shows_something_at_once_and_then_the_exact_picture(app, editor, clips):
    ed = editor
    _add(ed, clips["hd"])
    m = _ready(app, ed)
    ed.set_playhead(1.0)
    assert _until(app, lambda: m._rt.idle())
    got = []
    m.painted.connect(lambda i: got.append(i.copy()))
    m.drag(True)
    ed.set_playhead(3.5, from_timeline=True)
    assert _until(app, lambda: len(got) >= 2)
    m.drag(False)
    assert _until(app, lambda: m._rt.idle() and m.frame_t == 3.5)
    _pump(app, 0.1)
    here = vcomp.Compositor(preview=True).render(m.project, 3.5, got[-1].width(), got[-1].height())
    assert got[0] != here and m.canvas.img == here


@pytest.mark.skipif(os.name != "nt" and not os.path.isdir("/proc"), reason="needs /proc")
def test_files_in_the_monitor_can_be_moved_and_deleted(app, editor, clips, tmp_path):
    import shutil
    a = str(tmp_path / "mine.mp4")
    shutil.copyfile(clips["small"], a)
    ed = editor
    _add(ed, a)
    m = _ready(app, ed)
    os.rename(a, str(tmp_path / "moved.mp4"))                         # (Windows: refused while FFmpeg had it open)
    os.rename(str(tmp_path / "moved.mp4"), a)
    vcache.make_proxy(next(iter(ed.project.media.values())), 360)
    ed.project.proxy_height = 360
    ed.refresh()
    ed.set_playhead(2.0)
    assert _until(app, lambda: m._rt.idle() and m.frame_t == 2.0)
    assert vcache.delete_proxy(a) == 1


# ------------------------------------------------------------------ Part 3: J K L, markers, trims, adjustment, attributes
def _key(app, w, key, mod=None):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    QTest.keyClick(w, key, mod or Qt.NoModifier)
    app.processEvents()


def test_j_k_l(app, editor, clips):
    from PySide6.QtCore import Qt
    ed = editor
    _add(ed, clips["hd"])
    m = _ready(app, ed)
    ed.activateWindow()
    ed.timeline.setFocus()
    ed.set_playhead(3.0)

    def speed(s=0.8):
        _pump(app, 0.25)
        a, t = m.pos(), time.monotonic()
        _pump(app, s)
        return (m.pos() - a) / (time.monotonic() - t)
    _key(app, ed.timeline, Qt.Key_L)
    assert m.playing() and speed() == pytest.approx(1.0, abs=0.2)
    _key(app, ed.timeline, Qt.Key_L)
    assert m.rate == 2.0 and speed() == pytest.approx(2.0, abs=0.35)
    _key(app, ed.timeline, Qt.Key_J)
    assert m.rate == -1.0 and speed() == pytest.approx(-1.0, abs=0.2)
    _key(app, ed.timeline, Qt.Key_J)
    _key(app, ed.timeline, Qt.Key_J)
    assert m.rate == -4.0
    assert _until(app, lambda: not m.playing(), 6)                    # (it stops at the beginning)
    assert m.pos() == pytest.approx(0.0, abs=0.05)
    ed.set_playhead(2.0)
    _key(app, ed.timeline, Qt.Key_J)
    _pump(app, 0.4)
    _key(app, ed.timeline, Qt.Key_K)
    at = m.pos()
    _pump(app, 0.4)
    assert not m.playing() and m.pos() == pytest.approx(at, abs=0.02) and 1.2 < at < 1.95 and m.rate == 1.0
    ed.toggle_play()                                                  # (Space afterwards: as always, with the sound)
    assert speed() == pytest.approx(1.0, abs=0.2) and m._clock is None or mpv_setup.load() is None


def _line(clips, n=4, dur=2.0):
    p = ve.Project.new()
    m = p.add_media(clips["small"])                                   # (8 s at 25)
    v = p.tracks_of("video")[-1].id
    ids = []
    for i in range(n):
        ids.append(p.place(m.id, v, i * dur, 3.0, dur)[0])
    return p, ids


def _sane(p):
    f = p.frame()
    for t in p.tracks:
        cs = p.on_track(t.id)
        for a, b in zip(cs, cs[1:]):
            assert a.end <= b.start + 1e-6
        for c in cs:
            m = p.media_of(c)
            assert c.dur >= f - 1e-6 and c.start >= -1e-6 and c.inp >= -1e-6
            assert m.still or c.inp + c.span() <= m.duration + 1e-3
    for c in p.clips:
        for g in p.linked([c.id]):
            o = p.clip(g)
            assert (o.start, o.dur, round(o.inp, 4)) == (c.start, c.dur, round(c.inp, 4))


def test_ripple_roll_slip_slide(clips):
    p, (a, b, c, d) = _line(clips)
    assert p.ripple_trim(b, "out", 5.0) == pytest.approx(1.0)
    assert (p.clip(b).dur, p.clip(c).start, p.clip(d).start, p.duration()) == (3.0, 5.0, 7.0, 9.0)
    _sane(p)
    assert p.ripple_trim(b, "in", 2.4) == pytest.approx(-0.4)         # (its start stays, its beginning goes)
    assert (p.clip(b).start, p.clip(b).inp, p.clip(c).start) == (2.0, 3.4, pytest.approx(4.6))
    _sane(p)
    assert p.ripple_trim(b, "out", 99.0) == pytest.approx(8 - 3.4 - 2.6)     # (no further than the file)
    _sane(p)
    p, (a, b, c, d) = _line(clips)
    assert p.roll(a, 2.6) == pytest.approx(0.6)
    assert (p.clip(a).dur, p.clip(b).start, p.clip(b).inp, p.clip(b).dur) == (2.6, 2.6, 3.6, 1.4) and p.duration() == 8
    assert p.roll(a, 99) == pytest.approx(1.4 - p.frame())            # (the next clip keeps one picture)
    _sane(p)
    p, (a, b, c, d) = _line(clips)
    assert p.slip(b, 1.0) == 1.0 and (p.clip(b).start, p.clip(b).dur, p.clip(b).inp) == (2.0, 2.0, 4.0)
    assert p.slip(b, 99) == pytest.approx(2.0) and p.slip(b, -99) == pytest.approx(-6.0)
    _sane(p)
    p, (a, b, c, d) = _line(clips)
    assert p.slide(b, 0.8) == pytest.approx(0.8)
    assert (p.clip(a).end, p.clip(b).start, p.clip(b).inp, p.clip(c).start, p.clip(c).inp, p.clip(c).end) == (
        pytest.approx(2.8), pytest.approx(2.8), 3.0, pytest.approx(4.8), pytest.approx(3.8), 6.0)
    _sane(p)
    with pytest.raises(ve.EditError):
        p.roll(d, 7.0)
    p.track(p.clip(a).track).locked = True
    with pytest.raises(ve.EditError, match="locked"):
        p.roll(a, 2.2)


def test_a_thousand_random_trims_never_break_the_timeline(clips):
    import random
    rnd = random.Random(137)
    p, ids = _line(clips, 6, 1.6)
    p.set_speed([ids[2]], 2.0)
    p.set_speed([ids[3]], reverse=True)
    good = 0
    for _ in range(1000):
        q = p.copy()
        what, cid, x = rnd.choice(["ripple_in", "ripple_out", "roll", "slip", "slide"]), rnd.choice(ids), rnd.uniform(-2, 2)
        k = q.clip(cid)
        try:
            if what == "roll":
                q.roll(cid, k.end + x)
            elif what == "slip":
                q.slip(cid, x)
            elif what == "slide":
                q.slide(cid, x)
            else:
                q.ripple_trim(cid, what[7:], (k.end if what == "ripple_out" else k.start) + x)
        except ve.EditError:
            continue
        for t in q.tracks:
            cs = q.on_track(t.id)
            for a, b in zip(cs, cs[1:]):
                assert abs(a.end - b.start) < 1e-6, what              # (no gap, nothing covered)
            for c in cs:
                assert c.dur >= q.frame() - 1e-6 and c.inp >= -1e-6, what
                assert c.inp + c.span() <= q.media_of(c).duration + 2.1 * q.frame(), what
        p, good = q, good + 1
    assert good > 900


def test_the_trim_tool_by_hand_with_its_two_pictures(app, editor, clips):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    ed = editor

    def f(p):
        m = p.add_media(clips["small"])
        for i in range(3):
            p.place(m.id, p.tracks_of("video")[-1].id, i * 2.0, 3.0, 2.0)
    ed.apply(f, "x")
    m = _ready(app, ed)
    tl = ed.timeline
    tl.fit()
    tl.snap = False
    ed.trim_tool_b.click()
    assert tl.tool == "trim" and ed.trim_tool_b.isChecked()
    vt = ed.project.tracks_of("video")[-1]
    a, b, c = [x.id for x in ed.project.on_track(vt.id)]
    top, th = next((y, h) for t, y, h in tl.rows() if t.id == vt.id)

    def at(t, up=True, dx=0):
        return QPoint(int(tl.x(t)) + dx, int(top + (th * 0.3 if up else th * 0.8)))
    hits = [tl.trim_hit(at(2.0).toPointF() if hasattr(at(2.0), "toPointF") else at(2.0)), tl.trim_hit(at(2.0, dx=8)),
            tl.trim_hit(at(2.0, dx=-8)), tl.trim_hit(at(3.0)), tl.trim_hit(at(3.0, False))]
    assert hits == [("roll", a), ("ripple_in", b), ("ripple_out", a), ("slip", b), ("slide", b)]
    vp = tl.viewport()
    n = len(ed.undo_stack)
    QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, at(2.0))
    QTest.mouseMove(vp, at(2.3))
    QTest.mouseMove(vp, at(2.6))
    assert tl.trial is not None and m.canvas.pair is not None and ed.project.clip(a).dur == 2.0    # (only shown so far)
    assert _until(app, lambda: m.canvas.pair[0] is not None and m.canvas.pair[1] is not None)
    cut = tl.trial.clip(a).end
    w, h = m.canvas.pair[0].width(), m.canvas.pair[0].height()
    assert _until(app, lambda: all(r is None or r.idle() for r in m._pair_rt))
    _pump(app, 0.05)
    here = vcomp.Compositor(preview=True)
    assert m.canvas.pair[1] == here.render(tl.trial, cut, w, h)
    assert m.canvas.pair[0] == here.render(tl.trial, cut - tl.trial.frame() / 2, w, h)
    QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, at(2.6))
    assert tl.trial is None and m.canvas.pair is None and len(ed.undo_stack) == n + 1
    assert ed.project.clip(a).end == ed.project.clip(b).start == pytest.approx(2.6, abs=0.08)
    assert ed.project.duration() == 6.0
    ed.undo()
    assert ed.project.clip(a).dur == 2.0
    for op, spot, to in (("slip", at(3.0), at(2.5)), ("slide", at(3.0, False), at(3.4, False))):
        QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, spot)
        QTest.mouseMove(vp, to)
        QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, to)
        k = ed.project.clip(b)
        assert (k.inp > 3.3 and k.start == 2.0) if op == "slip" else k.start == pytest.approx(2.4, abs=0.08)
        ed.undo()
    ed.set_tool("select")


def test_markers(app, editor, clips, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QInputDialog
    ed = editor
    _add(ed, clips["small"])
    _ready(app, ed)
    ed.activateWindow()
    ed.timeline.setFocus()
    for t in (1.0, 5.0):
        ed.set_playhead(t)
        _key(app, ed.timeline, Qt.Key_M)
    assert [k["t"] for k in ed.project.markers] == [1.0, 5.0]
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Best take", True))
    _key(app, ed.timeline, Qt.Key_M)                                  # (again on the same place: its name)
    k = ed.project.markers[1]
    assert k["name"] == "Best take"
    menu = ed._marker_menu(k, 5.0)
    colours = next(a.menu() for a in menu.actions() if a.menu())
    next(a for a in colours.actions() if a.text() == "Red").trigger()
    assert ed.project.markers[1]["color"] == "red"
    ed.jump_marker(-1)
    assert ed.playhead == 1.0
    ed.jump_marker(1)
    assert ed.playhead == 5.0
    assert ed.timeline._targets().count(5.0) == 2                     # (clips snap to it; the other is the playhead)
    path = str(tmp_path / "m.udpvideo")
    ve.save(ed.project, path)
    assert ve.load(path).markers == ed.project.markers
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    tl = ed.timeline
    tl.snap = False
    x = int(tl.x(5.0))
    QTest.mousePress(tl.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(x, 18))
    QTest.mouseMove(tl.viewport(), QPoint(x + 30, 18))
    QTest.mouseMove(tl.viewport(), QPoint(x + 40, 18))
    QTest.mouseRelease(tl.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(x + 40, 18))
    assert ed.project.markers[1]["t"] == pytest.approx(5.0 + 40 / tl.pps, abs=0.05)
    ed.undo()
    next(a for a in ed._marker_menu(ed.project.markers[1], 5.0).actions() if a.text() == "Delete").trigger()
    assert len(ed.project.markers) == 1


def test_an_adjustment_clip_colours_what_is_under_it_in_the_monitor_and_the_export(app, clips, tmp_path):
    vcache.BASE = str(tmp_path / "v")
    np = pytest.importorskip("numpy")
    p = ve.Project.new()
    m = p.add_media(clips["small"])
    v = p.clip(p.place(m.id, p.tracks_of("video")[-1].id, 0.0)[0])
    adj = p.add_generated("adjust", {}, None, 2.0, 2.0)
    assert p.track(p.clip(adj).track).name == "V2" and p.needs_layering() and p.gradable(p.clip(adj))

    def look(q, t):
        return vcache.qimage_array(vcomp.Compositor(preview=True).render(q, t, 320, 180))[..., :3].astype(int)
    plain = look(p, 3.0)
    p.set_grade([adj], {"saturation": 0.0})
    grey = look(p, 3.0)
    assert np.ptp(grey, axis=2).max() <= 2 and np.ptp(plain, axis=2).max() > 60       # (all below is grey)
    q = p.copy()                                                      # (the same as the clip's own colour)
    q.delete([adj])
    q.set_grade([v.id], {"saturation": 0.0})
    assert np.abs(grey - look(q, 3.0)).mean() < 1.5
    assert np.ptp(look(p, 1.0), axis=2).max() > 60                    # (not before it, not after)
    p.set_props([adj], {"opacity": 0.5})
    half = look(p, 3.0)
    assert np.abs(half - (plain + grey) / 2).mean() < 1.5
    p.set_props([adj], {"opacity": 1.0, "crop_l": 0.5})
    part = look(p, 3.0)
    assert np.ptp(part[:, 170:], axis=2).max() <= 2 and np.abs(part[:, :150] - plain[:, :150]).max() <= 2
    p.set_props([adj], {"crop_l": 0.0})
    out = ve.export(p, str(tmp_path / "o.mp4"), size=(320, 180))
    film = [f.astype(int) for _t, f in vsmart._frames(out, 0.0, 8.0, 320, "rgb24", 0.96)]
    assert np.ptp(film[3], axis=2).mean() < 4 < 20 < np.ptp(film[1], axis=2).mean()
    assert ve.Project.from_dict(p.to_dict()).clip(adj).grade == {"saturation": 0.0}
    k = vcache.seg_key(p, 1)
    p.set_grade([adj], {"saturation": 0.3})
    assert vcache.seg_key(p, 1) != k                                  # (an old rendered part is never shown for it)


def test_an_adjustment_clip_on_the_screen(app, editor, clips):
    ed = editor
    _add(ed, clips["small"])
    m = _ready(app, ed)
    ed.set_playhead(1.0)
    ed.add_generator("adjust", None, None)
    adj = next(c for c in ed.project.clips if ed.project.media_of(c).kind == "adjust")
    assert ed.timeline.selected == {adj.id} and ed._grade_ids() == [adj.id] and not ed.gen_box.isVisible()
    ed.show_workspace("colour")
    _pump(app, 0.3)
    ed.apply(lambda p: p.set_grade([adj.id], {"saturation": 0.0}), "g")
    assert _until(app, lambda: m._rt.idle())
    ed.show_workspace("edit")
    ed.grab()
    c = m.canvas                                                      # (a click on the picture goes to the clip under it)
    L = ed.project.layer(ed.project.clip(adj.id), 1.5)
    assert not c._solid(L, 10, 10)


def test_paste_chosen_attributes(app, editor, clips):
    from udp.gui.video_editor import PasteDialog
    ed = editor
    _add(ed, clips["small"], clips["other"])
    vs = [c for c in ed.project.clips if ed.project.track(c.track).kind == "video"]
    a, b = vs
    snd = {c.link: c for c in ed.project.clips if ed.project.track(c.track).kind == "audio"}

    def f(p):
        p.set_grade([a.id], {"saturation": 0.4})
        p.set_props([a.id], {"scale": 0.5})
        p.set_gain([snd[a.link].id], -6.0)
        p.set_fades([snd[a.link].id], 0.5, 0.0)
    ed.apply(f, "x")
    ed.timeline.set_selection(ed.project.linked([a.id]))
    assert not ed.paste_attributes([]) and "Copy a clip" in ed.status.text()
    ed.copy_clips()
    ed.timeline.set_selection(ed.project.linked([b.id]))
    assert ed.attributes_to_paste() == ["colour", "motion", "volume", "fades"]
    dlg = PasteDialog(ed.attributes_to_paste(), ed)
    assert not dlg.boxes["speed"].isEnabled() and dlg.boxes["colour"].isChecked()
    dlg.boxes["motion"].setChecked(False)
    dlg.boxes["fades"].setChecked(False)
    assert ed.paste_attributes(dlg.chosen())
    k, s = ed.project.clip(b.id), ed.project.clip(snd[b.link].id)
    assert k.grade == {"saturation": 0.4} and not k.props and s.gain_db == -6.0 and s.fade_in == 0.0
    ed.undo()
    assert not ed.project.clip(b.id).grade and ed.project.clip(snd[b.link].id).gain_db == 0.0


def test_new_keys_and_tips_keep_the_rules(app, editor):
    from PySide6.QtWidgets import QAbstractButton

    from udp import app_keys
    mine = {"editor.shuttle_back", "editor.shuttle_stop", "editor.shuttle_fwd", "editor.marker", "editor.marker_prev",
            "editor.marker_next", "editor.tool_trim", "editor.paste_attributes"}
    acts = {a[0]: a for a in app_keys.ACTIONS}
    assert mine <= set(acts)
    keys = [k for a in app_keys.ACTIONS if a[1] == "editor" for k in a[3]]
    assert len(keys) == len(set(keys))                                # (no key twice)
    for b in editor.findChildren(QAbstractButton):
        if b.window() is editor and b.toolTip() and "\n" not in b.toolTip():
            assert len(b.toolTip()) <= 60, b.toolTip()
    assert len(editor.trim_tool_b.toolTip()) <= 45


# ------------------------------------------------------------------ part 4: what the torture run found
def test_open_files_stay_under_the_memory_limit(clips, monkeypatch):
    """Twelve readers and their frames kept for playing backwards had grown to 2.8 GB."""
    p = ve.Project.new()
    m = p.add_media(clips["hd"])
    for k in range(10):
        p.place(m.id, p.tracks_of("video")[-1].id, k * 1.0, 0.5, 1.0)
    comp = vcomp.Compositor(preview=True)
    try:
        one = 0
        for k in range(10):
            assert not comp.render(p, k + 0.5, 320, 180).isNull()
            one = one or comp.held
        assert len(comp.sources) == 10
        monkeypatch.setattr(vcomp, "OPEN_BYTES", int(one * 3.5))
        for k in range(10):
            assert not comp.render(p, k + 0.5, 320, 180).isNull()
            assert comp.held <= one * 3.5 and len(comp.sources) <= 3
        monkeypatch.setattr(vcomp, "OPEN_BYTES", 1)                # (never the one the picture itself needs)
        assert not comp.render(p, 0.6, 320, 180).isNull() and len(comp.sources) == 1
        src = next(iter(comp.sources.values()))
        for k in range(30):                                       # (backwards: frames kept – then forwards: let go)
            comp.render(p, 0.9 - k / 60, 320, 180)
        assert 0 < len(src.back) <= src.keep
        comp.rest()
        assert not src.back and len(comp.sources) == 1
    finally:
        comp.close()


def test_a_file_busy_for_a_moment_is_waited_for(tmp_path, monkeypatch):
    """Windows refuses to put a file in place while a virus scanner or the player has it open."""
    real, n = os.replace, []

    def busy(a, b):
        n.append(b)
        if len(n) < 4:
            raise PermissionError(13, "Access is denied")
        return real(a, b)
    monkeypatch.setattr(vkeep.os, "replace", busy)
    vkeep.put(str(tmp_path / "x.txt"), "words")
    assert (tmp_path / "x.txt").read_text() == "words" and len(n) == 4


def test_the_sound_comes_although_its_lists_failed_once(app, editor, clips, monkeypatch):
    real, n = ve.build_preview, []

    def once(*a, **k):
        n.append(1)
        if len(n) == 1:
            raise PermissionError(13, "Access is denied")
        return real(*a, **k)
    monkeypatch.setattr(ve, "build_preview", once)
    _add(editor, clips["small"])
    _ready(app, editor)
    assert len(n) >= 2


def test_a_job_that_gets_a_process_still_starting_waits_for_it(app, monkeypatch):
    """The one restart in the 2 hours on the owner's PC: the Colour page had a process started in advance, a render took it
    while Python was still being read from the disk – and it was ended as "didn't answer" after 6 s."""
    vhelper.close_all()
    monkeypatch.setattr(vhelper, "_closed", False)
    monkeypatch.setenv("UDP_TEST_SLOW_START", "8")
    vhelper.warm()
    end = time.monotonic() + 5
    while not vhelper._idle and time.monotonic() < end:
        time.sleep(0.01)
    assert vhelper._idle
    w = vhelper._idle[0]
    assert vhelper.run_job("nothing", {}) == "ok"
    assert not _notes() and w in vhelper._idle                    # (the very same process did it)


def test_the_size_list_doesnt_grow_with_every_change(app, editor, clips):
    """Found by the torture run: an hour of work made every undo slower and slower."""
    ed = editor
    _add(ed, clips["small"])
    n = ed.p_size.count()
    for _ in range(5):
        ed.refresh()
    assert ed.p_size.count() == n and ed.p_size.currentData() == (ed.project.width, ed.project.height)
    ed.apply(lambda p: (setattr(p, "width", 700), setattr(p, "height", 300)), "odd")
    ed.refresh()
    assert ed.p_size.count() == n + 1 and ed.p_size.currentData() == (700, 300)


def test_closing_files_doesnt_wait_for_a_heavy_picture_and_it_still_comes(clips):
    p = ve.Project.new()
    m = p.add_media(clips["hd"])
    for k in range(6):
        t = p.add_track("video") if k else p.tracks_of("video")[-1].id
        c = p.place(m.id, getattr(t, "id", t), 0.0, 1.0, 8.0)[0]
        p.set_props([c], {"opacity": 0.5})
    got = []
    th = vcomp.RenderThread(lambda img, req: got.append(req[1]))
    th.start()
    try:
        slow = []
        for k in range(5):
            th.request(p, 7.0 - k * 0.9, 1280, 720)                 # (each far from a keyframe: 6 × up to 4 s to decode)
            time.sleep(0.06)
            t0 = time.monotonic()
            th.let_go("somewhere else")
            slow.append(time.monotonic() - t0)
        assert max(slow) < 0.25, slow
        end = time.monotonic() + 60
        while (not got or abs(got[-1] - 3.4) > 1e-6) and time.monotonic() < end:
            time.sleep(0.02)
        assert got and abs(got[-1] - 3.4) < 1e-6                    # (the last one wanted is painted all the same)
    finally:
        th.stop()


def test_an_emptied_timeline_keeps_no_file_open_although_a_picture_was_on_its_way(clips, monkeypatch):
    """The second 2-hour run on the owner's PC: 240 MB at rest – or 600, when a heavy picture was just being painted."""
    monkeypatch.setattr(vcomp, "REST", 0.6)
    p = ve.Project.new()
    m = p.add_media(clips["hd"])
    for k in range(5):
        t = p.add_track("video") if k else p.tracks_of("video")[-1].id
        c = p.place(m.id, getattr(t, "id", t), 0.0, 1.0, 8.0)[0]
        p.set_props([c], {"opacity": 0.5})
    got = []
    th = vcomp.RenderThread(lambda img, req: got.append(req[1]))
    th.start()
    try:
        th.request(p, 7.0, 1280, 720)
        end = time.monotonic() + 20
        while (th.comp is None or not th.comp.sources) and time.monotonic() < end:
            time.sleep(0.005)
        th.let_go()
        end = time.monotonic() + 40
        while (not got or th.comp.sources) and time.monotonic() < end:
            time.sleep(0.05)
        assert got and not th.comp.sources
        th.request(p, 3.0, 640, 360)                                # (and without emptying, the last picture's files stay)
        end = time.monotonic() + 40
        while len(got) < 2 and time.monotonic() < end:
            time.sleep(0.02)
        time.sleep(1.5)
        assert th.comp.sources
    finally:
        th.stop()


@pytest.mark.parametrize("how", ["flood", "stop"])
def test_an_ffmpeg_that_never_ends_is_ended(clips, monkeypatch, how):
    """On the owner's PC FFmpeg 8 now and then lost the time of the sound's end: it wrote warnings for ever and the export
    hung (1 in 8). The filter is right now; this is the net under it – and Stop works while FFmpeg doesn't read."""
    monkeypatch.setenv("UDP_NO_VIDEO_HELPER", "1")
    p = ve.Project.new()
    p.place(p.add_media(clips["small"]).id, p.tracks_of("video")[-1].id, 0.0)
    flood = "import sys\nwhile True: sys.stderr.write('Non-monotonic DTS '*400)" if how == "flood" else "import time; time.sleep(600)"
    stop, t0 = threading.Event(), time.monotonic()
    if how == "stop":
        threading.Timer(2.0, stop.set).start()
    with pytest.raises(InterruptedError if how == "stop" else RuntimeError) as e:
        vcomp.render_to([sys.executable, "-c", flood], p, 0.0, 8.0, 640, 360, 25, stop, lambda f: None)
    assert time.monotonic() - t0 < 30 and (how == "stop" or "ran away" in str(e.value))


def test_the_silence_at_the_end_of_an_export_has_a_length(clips, tmp_path):
    p = ve.Project.new()
    v = p.tracks_of("video")[-1].id
    c = p.place(p.add_media(clips["small"]).id, v, 0.0)[0]
    p.place(p.add_media(clips["hd"]).id, p.tracks_of("video")[0].id, 6.0)          # (a picture longer than its sound's track)
    text = ve.export_plan(p, str(tmp_path / "x.mp4"), script_dir=str(tmp_path), piped=True)
    assert c and text
    graph = next(tmp_path.glob("udp_edit_*.txt")).read_text(encoding="utf-8")
    assert "apad=whole_dur=" in graph and "apad," not in graph
