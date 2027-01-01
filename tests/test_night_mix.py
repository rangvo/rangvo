"""30 Dec 2026 – the whole mix in one click: the voice is told from the music by listening, and the finished file is right."""
import subprocess
import threading
import wave

import numpy as np
import pytest

from udp import vedit as ve
from udp import vmix, vsmart
from udp.tools import ffmpeg_exe

from .test_night_crop import qapp, qtbot, until  # noqa: F401

R = 44100


def wav(path, a):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(R)
        w.writeframes((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())
    return str(path)


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    """12 s: someone "speaks" (a voice-like buzz in syllables, a little hiss) up to 5 s and from 9 s on; loud steady music."""
    d = tmp_path_factory.mktemp("mix")
    t = np.arange(12 * R) / R
    talk = ((t < 5) | (t > 9)) & ((t % 1.25) < 0.9)
    voice = sum(np.sin(2 * np.pi * 150 * k * t) / k for k in range(1, 9)) * 0.03 * talk * (0.6 + 0.4 * np.abs(np.sin(8 * np.pi * t)))
    v = wav(d / "v.wav", voice + np.random.default_rng(0).normal(0, 0.0008, t.size))
    m = wav(d / "music.wav", sum(np.sin(2 * np.pi * f * t) for f in (1320, 1660, 1980)) * 0.25)
    out = d / "talk.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=12", "-i", v, "-c:v",
                    "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)], check=True)
    p = ve.Project.new()
    a, b = ve.probe(str(out)), ve.probe(m)
    p.media[a.id], p.media[b.id] = a, b
    p.place(a.id, p.tracks_of("video")[-1].id, 0)
    p.place(b.id, p.add_track("audio").id, 0)
    return p, d


def band(path, lo, hi, a, b):
    x = np.asarray(vsmart.read_sound(path, a, b - a), dtype=float)
    f = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    hz = np.fft.rfftfreq(len(x), 1 / vsmart.RATE)
    return 20 * np.log10(np.sqrt((f[(hz > lo) & (hz < hi)] ** 2).sum()) / len(x) + 1e-12)


def test_voice_and_music_are_told_apart_and_mixed(film):
    p, _d = film
    res = vmix.find(p, [], {}, lambda *_a: None, threading.Event())
    assert res["ok"] and "1 voice clip cleaned" in res["summary"] and "1 music clip under the voice" in res["summary"]
    q = p.copy()
    res["edit"](q)
    voice = next(c for c in q.clips if q.media_of(c).label == "talk.mp4" and q.track(c.track).kind == "audio")
    music = next(c for c in q.clips if q.media_of(c).label == "music.wav")
    assert voice.afx and voice.gain_db > 3 and music.gain_db < -10
    assert music.vol_db(2.0) < music.vol_db(7.0) - 8                     # (down while someone speaks, up in the long pause)
    assert q.quick["loud"] == -14.0


def test_the_finished_file(film):
    p, d = film
    q = p.copy()
    vmix.find(p, [], {}, lambda *_a: None, threading.Event())["edit"](q)
    before = ve.export(p, str(d / "a.mp4"), preset="mp4_h264", quality="small", size=None, fps=None, gpu=False, zone=None)
    after = ve.export(q, str(d / "b.mp4"), preset="mp4_h264", quality="small", size=None, fps=None, gpu=False, zone=None,
                      loudness=q.quick["loud"])
    over = lambda f, a, b: band(f, 140, 1000, a, b) - band(f, 1250, 2100, a, b)      # noqa: E731 – voice over music
    assert over(before, 0.5, 4.5) < 0 < over(after, 0.5, 4.5) - 6


def test_a_voice_the_detector_only_hears_in_scraps(film, monkeypatch):
    """His PC, 30 Dec: 0.2 s of 6 heard as speech – the music stayed loud over the rest. And when the detector does hear it, its word counts."""
    p, _d = film
    for heard, there in (([(0.0, 0.18)], True), ([(0.0, 4.65)], False)):
        monkeypatch.setattr(vsmart, "speech_spans", lambda *_a, _h=heard, **_k: _h)
        q = p.copy()
        vmix.find(p, [], {}, lambda *_a: None, None)["edit"](q)
        music = next(c for c in q.clips if q.media_of(c).label == "music.wav")
        assert music.vol_db(2.0) < music.vol_db(7.0) - 8
        assert (music.vol_db(10.5) < music.vol_db(7.0) - 8) == there


def test_only_music_and_nothing(film):
    p, _d = film
    q = p.copy()
    q.delete([c.id for c in q.clips if q.media_of(c).label == "talk.mp4"])
    assert "good level" in vmix.find(q, [], {}, lambda *_a: None, None)["summary"]
    with pytest.raises(vsmart.SmartError):
        vmix.find(ve.Project.new(), [], {}, lambda *_a: None, None)


def test_one_click_in_the_editor(film, qapp, qtbot):  # noqa: F811
    from udp.config import Settings
    from udp.gui.video_editor import EditorTab

    ed = EditorTab(Settings())
    qtbot.addWidget(ed)
    ed.project = film[0].copy()
    ed.refresh()
    dlg = ed.sound_tool("mix")                                           # (it listens at once: nothing to choose)
    assert until(lambda: dlg.apply_b.isEnabled())
    dlg.apply_b.click()
    assert ed.project.quick["loud"] == -14.0 and len(ed.undo_stack) == 1
    assert not ed.quick_choices.isVisibleTo(ed)                          # (this film doesn't come from Quick edit)
    ed.undo()
    assert not ed.project.quick and all(c.gain_db == 0 for c in ed.project.clips)
    ed.dirty = False
