"""Phase 56: smart editing – quiet parts and "no voice" cut out (loudness; Silero voice detection), speech to
subtitles and "um" removal (Whisper – the model itself can't be downloaded in the test workspace, so its answers are
stood in for; the download, the timing rules and everything after are real), scene changes, auto reframe."""
import os
import subprocess
import time

import pytest

from udp import vcomp
from udp import vedit as ve
from udp import vsmart
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


def _ff(*args):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m56")
    # speech (FFmpeg's built-in voice) with silences: 1.5 s quiet, words, 2 s quiet, words, 1.5 s quiet
    from .envskips import FLITE_REASON, ffmpeg_has_filter
    if not ffmpeg_has_filter("flite"):
        pytest.skip(FLITE_REASON)
    _ff("-f", "lavfi", "-i", "flite=text='One two three.':voice=slt", "-f", "lavfi",
        "-i", "flite=text='Four five six seven.':voice=slt", "-filter_complex",
        "[0:a]aresample=16000,apad=pad_dur=2[a];[1:a]aresample=16000,apad=pad_dur=1.5[b];"
        "anullsrc=r=16000:cl=mono:d=1.5[z];[z][a][b]concat=n=3:v=0:a=1[o]", "-map", "[o]", str(d / "talk.wav"))
    _ff("-f", "lavfi", "-i", "color=c=gray:s=320x180:r=25:d=10", "-i", str(d / "talk.wav"), "-shortest",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(d / "talk.mp4"))
    # music-like tone with a quiet gap (no voice anywhere)
    _ff("-f", "lavfi", "-i", "sine=frequency=330:duration=6", "-af", "volume='if(between(t,2,4),0,1)':eval=frame",
        str(d / "tone.wav"))
    # three shots
    _ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=2", "-f", "lavfi", "-i", "mandelbrot=s=320x180:r=25",
        "-f", "lavfi", "-i", "color=c=orange:s=320x180:r=25:d=2", "-filter_complex",
        "[1:v]trim=duration=2,setpts=PTS-STARTPTS[m];[0:v][m][2:v]concat=n=3:v=1:a=0", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", str(d / "scenes.mp4"))
    # a white box moving left to right on black (landscape)
    _ff("-f", "lavfi", "-i", "color=c=black:s=640x360:r=25:d=6", "-f", "lavfi", "-i", "color=c=white:s=60x80:r=25:d=6",
        "-filter_complex", "[0][1]overlay=x='min(560,40+t*100)':y=140", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(d / "mover.mp4"))
    return {k: str(d / f) for k, f in (("talk", "talk.mp4"), ("tone", "tone.wav"), ("scenes", "scenes.mp4"),
                                       ("mover", "mover.mp4"))} | {"dir": str(d)}


def _place(media, key):
    p = ve.Project.new()
    m = p.add_media(media[key])
    tr = p.tracks_of("audio")[0] if m.kind == "audio" else p.tracks_of("video")[-1]
    c = p.place(m.id, tr.id, 0)[0]
    return p, c


# ------------------------------------------------------------------ finding
def test_quiet_parts_and_voice_detection(media):
    p, c = _place(media, "talk")
    cl = p.clip(c)
    audio = vsmart.read_sound(p.media_of(cl).path, cl.inp, cl.dur)
    q, thr = vsmart.quiet_ranges(audio, None, 0.5, 0.15)
    assert len(q) == 3 and q[0][0] == 0.0 and q[-1][1] == pytest.approx(cl.dur, abs=0.05)
    assert 2.6 < q[1][0] < 3.2 and 4.5 < q[1][1] < 5.0                     # (the 2 s pause, air kept round it)
    nv = vsmart.no_voice_ranges(audio, 0.5, 0.15)
    assert len(nv) == 3 and abs(nv[1][0] - q[1][0]) < 0.3
    tone = vsmart.read_sound(media["tone"], 0, 6)
    assert vsmart.speech_spans(tone) == []                                 # (a tone isn't speech)
    q2, _t = vsmart.quiet_ranges(tone, -40.0, 0.5, 0.1)
    assert len(q2) == 1 and 1.9 < q2[0][0] < 2.3
    # cutting them out closes the gaps, picture and sound together
    whole = cl.dur
    removed = p.remove_ranges(c, [(cl.start + a, cl.start + b) for a, b in q])
    assert removed > 4 and abs(p.duration() - (whole - removed)) < 0.05
    vids = sorted(x.start for x in p.clips if p.track(x.track).kind == "video")
    auds = sorted(x.start for x in p.clips if p.track(x.track).kind == "audio")
    assert vids == auds and len(vids) == 2 and vids[0] == 0.0
    with pytest.raises(ve.EditError):
        q_ = p.copy()
        q_.set_speed([q_.clips[0].id], speed=2.0)
        q_.remove_ranges(q_.clips[0].id, [(0.1, 0.5)])


def test_subtitle_cues_srt_and_fillers():
    segs = [{"start": 0.0, "end": 3.0, "text": "Um hello there, this is a fairly long sentence that goes on and on.",
             "words": [(0.0, 0.3, " Um"), (0.35, 0.6, " hello"), (0.6, 0.9, " there,"), (0.9, 1.1, " this"),
                       (1.1, 1.2, " is"), (1.2, 1.3, " a"), (1.3, 1.6, " fairly"), (1.6, 1.8, " long"),
                       (1.8, 2.2, " sentence"), (2.2, 2.4, " that"), (2.4, 2.6, " goes"), (2.6, 2.7, " on"),
                       (2.7, 2.8, " and"), (2.8, 3.0, " on.")]},
            {"start": 5.0, "end": 6.0, "text": "Uh, okay.", "words": [(5.0, 5.3, " Uh,"), (5.4, 6.0, " okay.")]}]
    cl = vsmart.cues(segs)
    assert len(cl) == 2 and cl[0][0] == 0.0 and cl[1][0] == 5.0
    assert all(len(line) <= 42 for _a, _b, t in cl for line in t.split("\n")) and "\n" in cl[0][2]
    text = vsmart.srt(cl)
    assert text.startswith("1\n00:00:00,000 --> 00:00:03,000\n") and "\n2\n00:00:05,000 --> " in text
    f = vsmart.filler_ranges(segs)
    assert len(f) == 2 and f[0][0] == 0.0 and abs(f[1][0] - 4.96) < 1e-6
    long = [{"start": 0, "end": 20, "text": "x", "words": [(i * 0.5, i * 0.5 + 0.4, f" w{i}") for i in range(40)]}]
    assert all(b - a <= 6.01 for a, b, _t in vsmart.cues(long))           # (no cue longer than 6 s)


def test_the_speech_model_download(media, monkeypatch, tmp_path):
    from udp import vlm
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    got = []

    def fake_download(url, dest, progress=None, stop=None, label="", sha256=""):
        got.append((url, sha256))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(b"x" * 1000)
        if progress:
            progress(1000, 1000)
    monkeypatch.setattr(vlm, "_download", fake_download)
    monkeypatch.setattr(vlm, "_expected", lambda url: ("a" * 64, 1000))
    assert not vsmart.have_model("tiny")
    seen = []
    d = vsmart.get_model("tiny", lambda a, b: seen.append((a, b)))
    assert vsmart.have_model("tiny") and os.path.basename(d) == "tiny" and seen
    assert [u.rsplit("/", 1)[1] for u, _s in got] == list(vsmart.WHISPER_FILES)
    assert all("huggingface.co/Systran/faster-whisper-tiny/resolve/main/" in u for u, _s in got)
    assert [s for u, s in got if u.endswith("model.bin")] == ["a" * 64]   # (the big file is checked)
    with pytest.raises(vsmart.SmartError):
        vsmart.transcribe(vsmart.read_sound(media["tone"], 0, 1), "base")   # (not downloaded)
    assert vsmart.available()


def test_scene_changes_and_reframing(media):
    p, c = _place(media, "scenes")
    cl = p.clip(c)
    cuts = vsmart.scene_cuts(p.media_of(cl).path, cl.inp, cl.dur)
    assert len(cuts) == 2 and abs(cuts[0] - 2.0) < 0.1 and abs(cuts[1] - 4.0) < 0.1
    new = p.split_at(c, [cl.start + t for t in cuts])
    assert len(new) == 2 and len([x for x in p.clips if p.track(x.track).kind == "video"]) == 3
    q, v = _place(media, "mover")
    vc = q.clip(v)
    tr, how = vsmart.subject_track(q.media_of(vc).path, vc.inp, vc.dur)
    assert how == "movement" and tr[-1][1] > tr[len(tr) // 4][1] + 0.3     # (it follows the box to the right)
    kf = vsmart.keyframes(tr)
    assert 3 <= len(kf) < len(tr)
    q.set_aspect(9, 16)
    assert (q.width, q.height) == (1080, 1920)
    q.apply_reframe(v, kf)
    vc = q.clip(v)
    assert vc.fit == "fill" and len(vc.keys["x"]) == len(kf)
    xs = [k[1] for k in vc.keys["x"]]
    assert xs[0] > xs[-1]                                                  # (box goes right: picture moves left)
    room = (640 * 1920 / 360 - 1080) / 2 / 1080
    assert all(abs(x) <= room + 1e-9 for x in xs)
    comp = vcomp.Compositor()
    img = comp.render(q, 5.0, 108, 192)                                    # (late: the box is near the centre)
    from PySide6.QtGui import QColor
    whites = [x for x in range(108) if QColor(img.pixel(x, 96)).red() > 200]
    assert whites and 20 < sum(whites) / len(whites) < 88
    q.set_aspect(1, 1)
    assert (q.width, q.height) == (1080, 1080)


def test_subtitles_track_and_srt(media, tmp_path):
    p, c = _place(media, "talk")
    tid = p.add_subtitles([(1.6, 2.8, "One two three."), (4.9, 6.5, "Four five\nsix seven.")])
    tr = p.track(tid)
    assert tr.role == "subtitles" and tr.name == "Subtitles" and p.tracks_of("video")[0].id == tid
    subs = p.on_track(tid)
    assert [s.gen["text"] for s in subs] == ["One two three.", "Four five\nsix seven."]
    assert all(p.media_of(s).kind == "title" and s.gen["anchor"] == "bc" for s in subs)
    p.add_subtitles([(1.0, 3.0, "Replaced.")])                              # (again: the cues there are replaced)
    assert [s.gen["text"] for s in p.on_track(tid)] == ["Replaced.", "Four five\nsix seven."]
    got = p.subtitle_cues()                                                # (on the frame grid)
    assert [t for _a, _b, t in got] == ["Replaced.", "Four five\nsix seven."]
    assert all(abs(a - x) < 0.03 and abs(b - y) < 0.03 for (a, b, _t), (x, y) in zip(got, [(1.0, 3.0), (4.9, 6.5)]))
    with pytest.raises(ve.EditError):
        p.add_subtitles([])
    q = ve.Project.from_dict(p.to_dict())
    assert q.subtitles_track().id == tid


# ------------------------------------------------------------------ the screen
def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _until(app, cond, secs=30):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        _pump(app, 0.05)
    return cond()


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


@pytest.fixture()
def editor(qapp, settings, media):
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1400, 860)
    ed.show()
    _pump(qapp, 0.2)
    yield ed
    if getattr(ed, "_smart_dialog", None) is not None:
        ed._smart_dialog.stop.set()
    ed._autosave_timer.stop()
    ed._preview_timer.stop()
    ed._clear_autosave()
    ed.dirty = False
    ed.monitor.shutdown()
    ed.close()
    ed.deleteLater()


def _load(qapp, ed, path):
    ed.import_files([path])
    assert _until(qapp, lambda: any(m.path == path for m in ed.project.media.values()))
    m = next(m for m in ed.project.media.values() if m.path == path)
    ed.place_media([m.id], None, ed.project.duration())             # (after what is there)
    return next(c for c in ed.project.clips if c.media == m.id and ed.project.track(c.track).kind == "video")


def _run(qapp, dlg):
    dlg.find_b.click()
    assert _until(qapp, lambda: dlg.find_b.isEnabled() and dlg.result is not None, 60), dlg.status.text()
    return dlg


def test_smart_menu_quiet_parts_and_scenes(qapp, editor, media):
    ed = editor
    names = [a.text() for a in ed.smart_b.menu().actions() if a.text()]
    assert "Remove quiet parts…" in names and "Subtitles from speech…" in names
    assert ed.smart("quiet") is None and "color" in ed.status.styleSheet()   # (nothing selected)
    c = _load(qapp, ed, media["talk"])
    ed.timeline.set_selection({c.id})
    n = len(ed.undo_stack)
    dlg = _run(qapp, ed.smart("quiet"))
    assert "Found 3 parts" in dlg.status.text() and dlg.apply_b.isEnabled()
    dlg.apply_b.click()
    assert len(ed.undo_stack) == n + 1 and ed.project.duration() < 5
    ed.undo()
    assert ed.project.duration() > 7.5
    ed.timeline.set_selection({c.id})
    dlg = _run(qapp, ed.smart("novoice"))
    assert "no voice" in dlg.status.text()
    dlg.close_b.click()
    s = _load(qapp, ed, media["scenes"])
    ed.timeline.set_selection({s.id})
    dlg = _run(qapp, ed.smart("scenes"))
    assert "Found 2 scene changes" in dlg.status.text()
    dlg.apply_b.click()
    assert len([x for x in ed.project.clips if x.media == s.media]) == 3


def test_subtitles_and_fillers_with_the_speech_model_stood_in(qapp, editor, media, monkeypatch, tmp_path):
    ed = editor
    c = _load(qapp, ed, media["talk"])
    ed.timeline.set_selection({c.id})
    calls = []

    def fake(audio, key="base", language="", translate=False, progress=None, stop=None):
        calls.append((len(audio), key, language, translate))
        if progress:
            progress(1.0)
        return ([{"start": 1.5, "end": 2.9, "text": "Um one two three.",
                  "words": [(1.5, 1.7, " Um"), (1.8, 2.1, " one"), (2.1, 2.4, " two"), (2.4, 2.9, " three.")]},
                 {"start": 4.9, "end": 6.6, "text": "Four five six seven.",
                  "words": [(4.9, 5.3, " Four"), (5.3, 5.7, " five"), (5.7, 6.1, " six"), (6.1, 6.6, " seven.")]}],
                "en")
    monkeypatch.setattr(vsmart, "have_model", lambda key: True)
    monkeypatch.setattr(vsmart, "transcribe", fake)
    dlg = ed.smart("subtitles")
    dlg.lang.setCurrentIndex(dlg.lang.findData("bn"))
    dlg.translate.setChecked(True)
    _run(qapp, dlg)
    assert calls[-1][1:] == ("base", "bn", True) and abs(calls[-1][0] / 16000 - 8.08) < 0.1
    assert "2 subtitles from English speech" in dlg.status.text()
    dlg.apply_b.click()
    tr = ed.project.subtitles_track()
    assert tr is not None and [x.gen["text"] for x in ed.project.on_track(tr.id)] == ["Um one two three.",
                                                                                     "Four five six seven."]
    out = ed.save_srt(str(tmp_path / "subs.srt"))
    assert open(out, encoding="utf-8").read().startswith("1\n00:00:01,520 --> ")      # (on the frame grid)
    dlg = _run(qapp, ed.smart("fillers"))
    assert "Found 1 “um”" in dlg.status.text()
    before = ed.project.clip(c.id).dur
    dlg.apply_b.click()
    assert ed.project.duration() < before                                  # (the "um" is gone)


def test_auto_reframe_from_the_menu(qapp, editor, media):
    ed = editor
    c = _load(qapp, ed, media["mover"])
    ed.timeline.set_selection({c.id})
    dlg = ed.smart("reframe")
    dlg.shape.setCurrentIndex(0)
    _run(qapp, dlg)
    assert "movement" in dlg.status.text()
    dlg.apply_b.click()
    p = ed.project
    assert (p.width, p.height) == (1080, 1920) and p.clip(c.id).fit == "fill" and p.clip(c.id).keys.get("x")
    ed.undo()
    assert (ed.project.width, ed.project.height) == (640, 360)
    d = os.environ.get("UDP_SHOTS")
    if d:
        ed.redo()
        ed.set_playhead(4.0)
        _pump(qapp, 0.5)
        ed.monitor.wait_idle()
        _pump(qapp, 0.3)
        ed.grab().save(os.path.join(d, "56_editor.png"))
