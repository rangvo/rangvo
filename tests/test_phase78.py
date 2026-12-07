"""Phase 78: auto edit – the beat of the music (numpy only), cut on the beat, a music montage, word-by-word captions
(the title lights up the spoken word), and the recipes (talking video → Short, clean up a talk). Whisper can't be
downloaded in the test workspace, so its answers are stood in for; everything after it is real."""
import os
import subprocess
import time
import wave

import numpy as np
import pytest

from udp import vauto, vcomp
from udp import vedit as ve
from udp import vsmart
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]

R = 16000


def _ff(*args):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *args], check=True)


def _music(bpm, secs=30.0, start=0.37, seed=0, rate=R):
    """A drum loop: a loud low kick on each bar's one, a snare-like hit on the other beats, a quiet hi-hat between."""
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 0.03, int(rate * secs)).astype(np.float32)
    per, t, ts = 60.0 / bpm, start, []
    n = int(0.06 * rate)
    env = np.exp(-np.arange(n) / (0.012 * rate))
    while t < secs - 0.1:
        i = int(t * rate)
        if len(ts) % 4 == 0:
            hit = 0.9 * env * np.sin(2 * np.pi * 70 * np.arange(n) / rate) + 0.3 * env * rng.normal(0, 1, n)
        else:
            hit = 0.45 * env * rng.normal(0, 1, n)
        x[i:i + n] += hit[: len(x) - i]
        j = int((t + per / 2) * rate)
        if j + n < len(x):
            x[j:j + n] += 0.12 * env * rng.normal(0, 1, n)
        ts.append(t)
        t += per
    return np.clip(x, -1, 1), ts


def _wav(path, x, rate=R):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((x * 32000).astype(np.int16).tobytes())


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m78")
    x, ts = _music(120.0, 16.0, start=0.5, rate=44100)
    _wav(d / "music.wav", x, 44100)
    _ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(d / "a.mp4"))
    _ff("-f", "lavfi", "-i", "color=c=orange:s=320x180:r=25:d=5", "-f", "lavfi", "-i",
        "sine=frequency=500:duration=5", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        str(d / "b.mp4"))
    _ff("-f", "lavfi", "-i", "color=c=blue:s=320x180:d=1", "-frames:v", "1", str(d / "pic.png"))
    # a talk: 1.5 s quiet, words, 2 s quiet, words, 1.5 s quiet; a white box (the "speaker") moving on black
    from .envskips import FLITE_REASON, ffmpeg_has_filter
    if not ffmpeg_has_filter("flite"):
        pytest.skip(FLITE_REASON)
    _ff("-f", "lavfi", "-i", "flite=text='One two three.':voice=slt", "-f", "lavfi",
        "-i", "flite=text='Four five six seven.':voice=slt", "-filter_complex",
        "[0:a]aresample=16000,apad=pad_dur=2[a];[1:a]aresample=16000,apad=pad_dur=1.5[b];"
        "anullsrc=r=16000:cl=mono:d=1.5[z];[z][a][b]concat=n=3:v=0:a=1[o]", "-map", "[o]", str(d / "talk.wav"))
    _ff("-f", "lavfi", "-i", "color=c=black:s=640x360:r=25:d=10", "-f", "lavfi", "-i",
        "color=c=white:s=60x80:r=25:d=10", "-i", str(d / "talk.wav"), "-filter_complex",
        "[0][1]overlay=x='min(560,40+t*60)':y=140[v]", "-map", "[v]", "-map", "2:a", "-shortest",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(d / "talk.mp4"))
    return {"dir": str(d), "music": str(d / "music.wav"), "beats": ts, "a": str(d / "a.mp4"),
            "b": str(d / "b.mp4"), "pic": str(d / "pic.png"), "talk": str(d / "talk.mp4")}


# ------------------------------------------------------------------ the beat
@pytest.mark.parametrize("bpm", [90.0, 120.0, 140.0, 170.0])
def test_the_beat_of_a_drum_loop(bpm):
    x, ts = _music(bpm, 30.0)
    t0 = time.time()
    got, times, strength = vauto.beats(x)
    assert time.time() - t0 < 5
    assert abs(got - bpm) / bpm < 0.02
    err = [min(abs(t - u) for u in ts) for t in times]
    assert max(err) < 0.04 and len(times) >= len(ts) - 3          # (every beat, within 40 ms)
    bars = vauto.every_n(times, strength, 4)
    assert max(min(abs(t - u) for u in ts[::4]) for t in bars) < 0.04       # (the kick: each bar's one)
    assert vauto.every_n(times, strength, 1) == times


def test_no_beat_is_said_plainly():
    with pytest.raises(vauto.AutoError):
        vauto.beats(np.zeros(R * 10, dtype=np.float32))
    with pytest.raises(vauto.AutoError):
        vauto.beats(_music(120, 2.0)[0])                          # (too short)
    assert vauto.snap(1.02, [0.5, 1.0, 1.5], 0.05) == 1.0 and vauto.snap(1.2, [0.5, 1.0, 1.5], 0.05) == 1.2


def test_the_beat_of_a_real_file(media):
    audio = vsmart.read_sound(media["music"], 0.0, 16.0)          # (44.1 kHz file read through FFmpeg at 16 kHz)
    bpm, times, _s = vauto.beats(audio)
    assert abs(bpm - 120) < 2.5
    assert max(min(abs(t - u) for u in media["beats"]) for t in times) < 0.04


# ------------------------------------------------------------------ captions
SEGS = [{"start": 1.5, "end": 2.9, "text": "Um one two three.",
         "words": [(1.5, 1.7, " Um"), (1.8, 2.1, " one"), (2.1, 2.4, " two"), (2.4, 2.9, " three.")]},
        {"start": 4.9, "end": 6.6, "text": "Four five six seven eight nine.",
         "words": [(4.9, 5.2, " Four"), (5.2, 5.5, " five"), (5.5, 5.8, " six"), (5.8, 6.1, " seven"),
                   (6.1, 6.3, " eight"), (6.3, 6.6, " nine.")]}]


def test_short_captions_carry_each_words_time():
    ch = vauto.caption_chunks(SEGS, max_words=4)
    assert [c[2] for c in ch] == ["Um one two three.", "Four five six seven", "eight nine."]
    a, b, text, ws = ch[1]
    assert (a, ws[0], ws[-1]) == (4.9, [0.0, 0.3, "Four"], [0.9, 1.2, "seven"])
    assert all(ch[i][1] <= ch[i + 1][0] for i in range(len(ch) - 1))          # (no overlaps)
    tall = vauto.caption_chunks(SEGS, max_words=4, line_chars=12)
    assert tall[1][2] == "Four five\nsix seven"                                 # (two lines in a tall frame)
    # a pause of more than 0.6 s starts a new caption
    gap = [{"start": 0, "end": 3, "text": "", "words": [(0, 0.3, "a"), (0.3, 0.6, "b"), (1.6, 1.9, "c")]}]
    assert [c[2] for c in vauto.caption_chunks(gap)] == ["a b", "c"]


def test_captions_follow_the_cuts():
    ch = [(10.0, 12.0, "one two three", [[0.0, 0.5, "one"], [0.6, 1.0, "two"], [1.5, 2.0, "three"]])]
    # file 10.0–10.55 kept at timeline 0, 10.55–11.4 cut out, 11.4–13 kept at timeline 0.55
    pieces = [(0.0, 10.0, 0.55), (0.55, 11.4, 1.6)]
    got = vauto.map_to_pieces(ch, pieces)
    assert len(got) == 1
    a, b, text, ws = got[0]
    assert text == "one three" and a == 0.0 and abs(ws[1][0] - (0.55 + 0.1)) < 1e-6
    assert vauto.map_to_pieces(ch, [(0.0, 20.0, 1.0)]) == []                # (all its words cut out: gone)
    assert vauto.merge_ranges([(0, 1), (3, 4)], [(0.9, 1.5)]) == [(0, 1.5), (3, 4)]


def _lit(img, colour):
    from PySide6.QtGui import QColor
    c = QColor(colour)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, : img.width() * 4]
    px = a.reshape(img.height(), img.width(), 4)
    m = (abs(px[..., 2].astype(int) - c.red()) < 8) & (abs(px[..., 1].astype(int) - c.green()) < 8) & \
        (abs(px[..., 0].astype(int) - c.blue()) < 8) & (px[..., 3] > 250)
    return m


def test_titles_light_up_the_spoken_word(qapp):
    from udp import vtitles
    g = dict(vauto.CAPTION_LOOKS["bold"][1], text="one two three",
             words=[[0.0, 0.5, "one"], [0.5, 1.0, "two"], [1.0, 1.5, "three"]])
    assert vtitles.word_times(g, 2.0)[2] == (1.0, 1.5) and vtitles.active_word(g, 0.7, 2.0) == 1
    assert vtitles.active_word(dict(g, words=[[0.3, 0.5, "x"]] * 3), 0.1, 2.0) == -1
    assert vtitles.anim_key("title", g, 0.2, 2.0, 25) == ("word", 0)
    assert vtitles.anim_key("title", g, 0.7, 2.0, 25) == ("word", 1)
    assert vtitles.anim_key("title", {"text": "plain", "in": "none", "out": "none"}, 1.0, 2.0, 25) is None
    cols = []
    for t in (0.2, 0.7, 1.2):
        m = _lit(vtitles.render("title", g, 640, 360, t, 2.0), "#ffd400")
        xs = np.nonzero(m.any(axis=0))[0]
        cols.append(xs.mean())
    assert cols[0] < cols[1] < cols[2]                                       # (the lit word moves along)
    kara = dict(g, word_style="karaoke", hl_color="#38bdf8")
    lit = [_lit(vtitles.render("title", kara, 640, 360, t, 2.0), "#38bdf8").sum() for t in (0.2, 0.7, 1.2)]
    assert lit[0] < lit[1] < lit[2]                                          # (karaoke: fills as it is said)
    one = dict(g, word_style="one", hl_color="#ffffff")
    w1 = np.nonzero(_lit(vtitles.render("title", one, 640, 360, 0.2, 2.0), "#ffffff").any(axis=0))[0]
    w3 = np.nonzero(_lit(vtitles.render("title", g, 640, 360, 0.2, 2.0), "#ffffff").any(axis=0))[0]
    assert len(w1) and (w1.max() - w1.min()) < (w3.max() - w3.min()) * 0.6    # (one word only)
    boxed = dict(g, word_style="box", hl_color="#7c3aed")
    assert _lit(vtitles.render("title", boxed, 640, 360, 0.7, 2.0), "#7c3aed").sum() > 500
    # no word times: the words take turns over the clip; a too-long caption shrinks to fit
    even = dict(g, words=[])
    assert vtitles.word_times(even, 3.0) == [(0.0, 1.0), (1.0, 2.0), (2.0, 3.0)]
    long = dict(g, text="a very very long caption that would never fit", size=0.2)
    img = vtitles.render("title", long, 360, 640, 0.1, 2.0)
    xs = np.nonzero(_lit(img, "#ffffff").any(axis=0) | _lit(img, "#ffd400").any(axis=0))[0]
    assert xs.min() > 5 and xs.max() < 355


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


# ------------------------------------------------------------------ montage
def test_a_montage_plan():
    src = [{"key": "a", "still": False, "lo": 0.0, "hi": 6.0}, {"key": "b", "still": False, "lo": 1.0, "hi": 2.0},
           {"key": "p", "still": True, "lo": 0, "hi": 0}]
    cuts = [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
    plan, end = vauto.plan_montage(src, cuts, "middle")
    assert [x["key"] for x in plan] == ["a", "p", "a", "p", "a"] and end == 10.0          # (b is too short)
    a_parts = sorted((x["inp"], x["inp"] + x["dur"]) for x in plan if x["key"] == "a")
    assert all(a_parts[i][1] <= a_parts[i + 1][0] + 1e-9 for i in range(len(a_parts) - 1))  # (never twice)
    plan, end = vauto.plan_montage(src[:1], cuts, "start")
    assert [x["inp"] for x in plan] == [0.0, 2.0, 4.0] and end == 6.0              # (ran out: ends early)
    curve = [(t / 4, 10.0 if 4.0 <= t / 4 < 6.0 else 0.0) for t in range(24)]
    plan, _e = vauto.plan_montage(src[:1], [0.0, 2.0], "lively", {"a": curve})
    assert plan[0]["inp"] == pytest.approx(4.0, abs=0.5)
    with pytest.raises(vauto.AutoError):
        vauto.plan_montage([], cuts)
    with pytest.raises(vauto.AutoError):
        vauto.plan_montage(src[1:2], [0.0, 5.0])


def _project(media, keys, music=True):
    p = ve.Project.new()
    ids = {}
    t = 0.0
    for k in keys:
        m = p.add_media(media[k])
        got = p.place(m.id, p.tracks_of("video")[-1].id, t)
        ids[k] = got[0]
        t = p.clip(got[0]).end
    if music:
        m = p.add_media(media["music"])
        free = next(a for a in p.tracks_of("audio") if p._free(a.id, 0, 16)) if any(
            p._free(a.id, 0, 16) for a in p.tracks_of("audio")) else p.add_track("audio")
        ids["music"] = p.place(m.id, free.id, 0.0)[0]
    return p, ids


def _say(*_a):
    pass


def test_cut_on_the_beat(media):
    p, ids = _project(media, ["a"])
    res = vauto.find("beats", p, [ids["a"], ids["music"]], {"every": 2}, _say, None)
    assert res["ok"] and "120 BPM" in res["summary"]
    q = p.copy()
    res["edit"](q)
    pieces = sorted((c for c in q.clips if c.media == p.clip(ids["a"]).media), key=lambda c: c.start)
    cuts = [c.start for c in pieces][1:]
    grid = media["beats"]
    assert len(cuts) >= 5 and all(min(abs(t - g) for g in grid) < 0.06 for t in cuts)
    assert all(abs((b - a) - 1.0) < 0.06 for a, b in zip(cuts, cuts[1:]))           # (2 beats at 120 BPM: 1 s)
    with pytest.raises(vauto.AutoError):
        vauto.find("beats", p, [ids["music"]], {}, _say, None)                      # (no picture chosen)


def test_a_music_montage_replaces_the_clips(media):
    p, ids = _project(media, ["a", "b", "pic"])
    sel = [ids["a"], ids["b"], ids["pic"], ids["music"]]
    res = vauto.find("montage", p, sel, {"every": 4, "pick": "lively"}, _say, None)
    assert res["ok"] and "BPM" in res["summary"]
    q = p.copy()
    res["edit"](q)
    for k in ("a", "b", "pic"):
        assert not any(c.id == ids[k] for c in q.clips)                               # (the originals went)
    pics = sorted((c for c in q.clips if q.track(c.track).kind == "video"), key=lambda c: c.start)
    assert len(pics) >= 3
    assert all(abs(pics[i].end - pics[i + 1].start) < 1e-6 for i in range(len(pics) - 1))  # (no gaps)
    grid = media["beats"]
    assert all(min(abs(c.start - g) for g in grid) < 0.06 for c in pics[1:])           # (cuts on beats)
    music = q.clip(ids["music"])
    assert music.fade_out > 0 and abs(music.end - pics[-1].end) < 0.05
    still = [c for c in pics if q.media_of(c).kind == "image"]
    assert still and all("scale" in c.keys for c in still)                            # (pictures zoom slowly)
    assert not any(q.track(c.track).kind == "audio" and c.media in (p.clip(ids["a"]).media,
                                                                       p.clip(ids["b"]).media) for c in q.clips)


# ------------------------------------------------------------------ recipes
TALK = [{"start": 1.5, "end": 2.9, "text": "Um one two three.",
         "words": [(1.5, 1.7, " Um"), (1.8, 2.1, " one"), (2.1, 2.4, " two"), (2.4, 2.9, " three.")]},
        {"start": 4.9, "end": 6.6, "text": "Four five six seven.",
         "words": [(4.9, 5.3, " Four"), (5.3, 5.7, " five"), (5.7, 6.1, " six"), (6.1, 6.6, " seven.")]}]


@pytest.fixture
def speech(monkeypatch):
    calls = []

    def fake(audio, key="base", language="", translate=False, progress=None, stop=None):
        calls.append((len(audio), key, language, translate))
        if progress:
            progress(1.0)
        return [dict(s, words=list(s["words"])) for s in TALK], "en"
    monkeypatch.setattr(vsmart, "have_model", lambda key: True)
    monkeypatch.setattr(vsmart, "transcribe", fake)
    return calls


def test_talking_video_to_a_short(media, speech):
    p, ids = _project(media, ["talk"], music=False)
    v = p.clip(ids["talk"])
    res = vauto.find("short", p, [v.id], {"look": "pop", "words": 3}, _say, None)
    assert res["ok"] and "9:16" in res["summary"] and "captions" in res["summary"]
    q = p.copy()
    res["edit"](q)
    assert (q.width, q.height) == (1080, 1920)
    assert q.duration() < 6.5                                       # (≈ 10 s – the quiet parts and the "Um")
    tr = q.subtitles_track()
    caps = q.on_track(tr.id)
    texts = [c.gen["text"] for c in caps]
    assert "Um" not in " ".join(texts) and texts[0].startswith("one")
    assert all(c.gen["word_style"] == "pop" and c.gen["words"] for c in caps)
    assert all(len(c.gen["words"]) <= 3 for c in caps)
    # each caption's words fall inside the caption and on the picture that says them
    for c in caps:
        assert all(0 <= w[0] < c.dur + 0.05 for w in c.gen["words"])
    vids = [c for c in q.clips if q.track(c.track).kind == "video" and q.media_of(c).kind == "video"]
    assert len(vids) >= 2 and all(c.fit == "fill" and c.keys.get("x") for c in vids)   # (the speaker followed)
    # Clean up: the same cuts, the frame kept, no reframe
    res2 = vauto.find("clean", p, [v.id], {"quiet": True, "fillers": False}, _say, None)
    q2 = p.copy()
    res2["edit"](q2)
    assert (q2.width, q2.height) == (p.width, p.height)
    assert "Um" in " ".join(c.gen["text"] for c in q2.on_track(q2.subtitles_track().id))
    assert not any(c.keys.get("x") for c in q2.clips)


def test_word_captions_alone_and_saved(media, speech, tmp_path):
    p, ids = _project(media, ["talk"], music=False)
    res = vauto.find("captions", p, [ids["talk"]], {"look": "karaoke"}, _say, None)
    q = p.copy()
    res["edit"](q)
    assert q.duration() == pytest.approx(p.duration())                  # (nothing cut)
    caps = q.on_track(q.subtitles_track().id)
    assert caps[0].gen["words"][0][2] == "Um" and caps[0].start == pytest.approx(1.5, abs=0.04)
    path = ve.save(q, str(tmp_path / "w.udpvideo"))
    back = ve.load(path)
    assert back.on_track(back.subtitles_track().id)[0].gen["words"] == caps[0].gen["words"]
    assert [x[2] for x in back.subtitle_cues()] == [x[2] for x in q.subtitle_cues()]       # (.srt still works)


def test_the_compositor_lights_the_word_on_the_timeline(qapp, media, speech):
    p, ids = _project(media, ["talk"], music=False)
    res = vauto.find("captions", p, [ids["talk"]], {"look": "bold"}, _say, None)
    res["edit"](p)
    cap = p.on_track(p.subtitles_track().id)[0]
    w0, w1 = cap.gen["words"][0], cap.gen["words"][1]
    comp = vcomp.Compositor()
    try:
        a = comp.render(p, cap.start + (w0[0] + w0[1]) / 2, 640, 360, best=True)
        b = comp.render(p, cap.start + (w1[0] + w1[1]) / 2, 640, 360, best=True)
    finally:
        comp.close()
    xa = np.nonzero(_lit(a.convertToFormat(a.Format.Format_ARGB32), "#ffd400").any(axis=0))[0]
    xb = np.nonzero(_lit(b.convertToFormat(b.Format.Format_ARGB32), "#ffd400").any(axis=0))[0]
    assert len(xa) and len(xb) and xa.mean() < xb.mean()


# ------------------------------------------------------------------ the editor
def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _until(app, cond, secs=60):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        _pump(app, 0.05)
    return cond()


@pytest.fixture()
def editor(qapp, settings):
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


def test_the_auto_edit_menu_and_dialogs(qapp, editor, media, speech):
    ed = editor
    menu = ed.smart_b.menu()
    names = [a.text() for a in menu.actions() if a.text()]
    assert {"Auto edit", "Word-by-word captions…", "Cut on the beat…"} <= set(names)
    auto = next(a.menu() for a in menu.actions() if a.text() == "Auto edit")
    assert [a.text() for a in auto.actions()] == ["Talking video → Short…", "Clean up a talk…", "Music montage…"]
    p, ids = _project(media, ["talk"], music=False)
    ed.project = p
    ed.timeline.set_selection({ids["talk"]})
    dlg = ed.smart("short")
    assert dlg.a_quiet.isChecked() and dlg.a_fillers.isChecked() and dlg.a_reframe.isChecked()
    assert dlg.a_look.count() == len(vauto.CAPTION_LOOKS) and dlg.a_words.value() == 4
    dlg.a_look.setCurrentIndex(dlg.a_look.findData("boxed"))
    n = len(ed.undo_stack)
    dlg.find_b.click()
    assert _until(qapp, lambda: dlg.find_b.isEnabled() and dlg.result is not None), dlg.status.text()
    assert dlg.apply_b.isEnabled(), dlg.status.text()
    dlg.apply_b.click()
    assert len(ed.undo_stack) == n + 1 and ed.project.height == 1920
    caps = ed.project.on_track(ed.project.subtitles_track().id)
    assert caps and caps[0].gen["word_style"] == "box"
    ed.undo()
    assert ed.project.height != 1920 and ed.project.subtitles_track() is None
    # the title panel can change the word effect of any title
    ed.redo()
    ed.timeline.set_selection({caps[0].id})
    _pump(qapp, 0.3)
    w = ed.gen_widgets["title"]
    assert "word_style" in w and "hl_color" in w
    dlg = ed.smart("montage")
    assert dlg.a_every.currentData() == 2 and dlg.a_pick.currentData() == "middle"
    dlg.close_b.click()
