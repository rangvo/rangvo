"""Phase 57: the video editor's sound studio – clip effects (equalizer, compressor, noise reduction …), balance and
channels, volume keyframes, the mixer (track faders, balance, solo, track and master effects, meters), loudness
(measuring, making clips equally loud, the export's loudness target), music turned down under speech, lining clips
up by their sound, voice-over recording – the model, the export, the preview and the screen."""
import os
import subprocess
import time
import wave

import numpy as np
import pytest

from udp import vaudio
from udp import vcomp
from udp import vedit as ve
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]
SR = 48000


def _ff(*args):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *args], check=True)


def _write_wav(path, x, rate=SR):
    x = np.asarray(x, np.float32)
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m57")
    t = np.arange(6 * SR) / SR
    _write_wav(d / "a440.wav", 0.25 * np.sin(2 * np.pi * 440 * t))                 # −12 dBFS peak, −15 RMS
    _write_wav(d / "b1k.wav", 0.25 * np.sin(2 * np.pi * 1000 * t))
    # claps: short noise bursts at uneven times (12 s) – and the same heard by another microphone 1.37 s later
    rng = np.random.default_rng(7)
    claps = np.zeros(12 * SR, np.float32)
    pos = 0.3
    while pos < 11.5:
        i = int(pos * SR)
        n = int(0.02 * SR)
        claps[i:i + n] += rng.normal(0, 0.5, n).astype(np.float32) * np.exp(-np.arange(n) / (0.004 * SR))
        pos += rng.uniform(0.25, 1.1)
    _write_wav(d / "cam.wav", claps)
    late = np.concatenate([np.zeros(int(1.37 * SR), np.float32), claps])[: 12 * SR]
    late = 0.6 * late + rng.normal(0, 0.003, len(late)).astype(np.float32)          # (quieter, a little hiss)
    _write_wav(d / "rec.wav", late)
    # speech with pauses (FFmpeg's built-in voice) and music under it
    from .envskips import FLITE_REASON, ffmpeg_has_filter
    if not ffmpeg_has_filter("flite"):
        pytest.skip(FLITE_REASON)
    _ff("-f", "lavfi", "-i", "flite=text='One two three.':voice=slt", "-f", "lavfi",
        "-i", "flite=text='Four five six seven.':voice=slt", "-filter_complex",
        "[0:a]aresample=48000,apad=pad_dur=2.5[a];[1:a]aresample=48000,apad=pad_dur=1.5[b];"
        "anullsrc=r=48000:cl=mono:d=1.5[z];[z][a][b]concat=n=3:v=0:a=1,aformat=channel_layouts=stereo[o]",
        "-map", "[o]", str(d / "talk.wav"))
    _ff("-f", "lavfi", "-i", "sine=frequency=220:duration=10:sample_rate=48000", "-af",
        "volume=0.5,aformat=channel_layouts=stereo", str(d / "music.wav"))
    return {k: str(d / f"{k}.wav") for k in ("a440", "b1k", "cam", "rec", "talk", "music")} | {"dir": str(d)}


def _decode(path):
    r = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", path, "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"],
                       capture_output=True, check=True)
    return np.frombuffer(r.stdout, np.float32).reshape(-1, 2)


def _rms(x):
    return 20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-12)


def _win(a, t0, t1, ch=None):
    s = a[int(t0 * SR):int(t1 * SR)]
    return s if ch is None else s[:, ch]


def _proj(media, *keys):
    """A project with each file on its own audio track, all from 0."""
    p = ve.Project.new()
    while len(p.tracks_of("audio")) < len(keys):
        p.add_track("audio")
    ids = []
    for k, tr in zip(keys, p.tracks_of("audio")):
        m = p.add_media(media[k])
        ids.append(p.place(m.id, tr.id, 0)[0])
    return p, ids


def _export(p, tmp_path, name="mix.wav", **kw):
    out = str(tmp_path / name)
    ve.export(p, out, preset="wav", **kw)
    return _decode(out)


# ------------------------------------------------------------------ effects
def test_every_effect_and_ready_made_chain_renders_and_is_kept_in_range():
    src = "sine=f=440:d=0.5:sample_rate=48000"

    def runs(af):
        r = subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", src, "-af",
                            "aformat=channel_layouts=stereo," + (af or "anull"), "-f", "null", "-"],
                           capture_output=True, text=True)
        return r.returncode == 0, r.stderr[-200:]
    for kind in vaudio.EFFECTS:
        e = vaudio.default(kind)
        for prm in vaudio.params(kind):                       # (every setting pushed to its far end)
            if prm[2] != "choice":
                e[prm[0]] = prm[3]
        for one in (vaudio.default(kind), vaudio.clean_effect(e)):
            ok, err = runs(vaudio.effect_filter(one))
            assert ok, (kind, err)
    for key in vaudio.PRESETS:
        ok, err = runs(vaudio.chain(vaudio.preset(key)))
        assert ok, (key, err)
    for mode in vaudio.CHANNELS:
        assert runs(vaudio.channels_filter(mode))[0]
    # cleaning: unknown kinds dropped, settings clamped, choices kept to theirs, off = no filter
    fx = vaudio.clean_fx([{"type": "comp", "ratio": 500, "threshold": "x"}, {"type": "nope"},
                          {"type": "reverb", "room": "cave"}, {"type": "eq", "on": False, "m1_g": 6}])
    assert [e["type"] for e in fx] == ["comp", "reverb", "eq"]
    assert fx[0]["ratio"] == 20 and fx[0]["threshold"] == -20 and fx[1]["room"] == "room"
    assert vaudio.effect_filter(fx[2]) == "" and vaudio.describe(fx) == "Compressor, Reverb"
    assert vaudio.chain([vaudio.default("eq")]) == ""                # (an equalizer left flat changes nothing)


def test_the_equalizer_curve_is_what_ffmpeg_does(tmp_path):
    e = vaudio.default("eq") | {"m1_g": 9.0, "m1_f": 1000.0, "m1_q": 1.4, "hp": 400.0, "high_g": -6.0}
    for f in (100.0, 1000.0, 3000.0, 12000.0):
        out = tmp_path / f"t{int(f)}.wav"
        _ff("-f", "lavfi", "-i", f"sine=f={f}:d=1:sample_rate=48000", "-af",
            "aformat=channel_layouts=stereo," + vaudio.effect_filter(e), str(out))
        _ff("-f", "lavfi", "-i", f"sine=f={f}:d=1:sample_rate=48000", "-af", "aformat=channel_layouts=stereo",
            str(tmp_path / "ref.wav"))
        got = _rms(_win(_decode(str(out)), 0.3, 0.9)) - _rms(_win(_decode(str(tmp_path / "ref.wav")), 0.3, 0.9))
        want = vaudio.eq_response(e, [f])[0]
        assert abs(got - want) < 1.0, (f, got, want)
    assert vaudio.eq_response(vaudio.default("eq"), [50, 1000, 15000]) == [0.0, 0.0, 0.0]


# ------------------------------------------------------------------ the clip's sound in the export
def test_clip_balance_channels_effects_and_volume_keyframes(media, tmp_path):
    p, (c,) = _proj(media, "a440")
    base = _export(p, tmp_path, "base.wav")
    ref = _rms(_win(base, 1, 2))
    p.set_sound([c], pan=-1.0)
    a = _export(p, tmp_path, "left.wav")
    assert abs(_rms(_win(a, 1, 2, 0)) - ref) < 0.3 and _rms(_win(a, 1, 2, 1)) < -80        # (only the left side)
    p.set_sound([c], pan=0.0, channels="right")
    assert abs(_rms(_win(_export(p, tmp_path, "right.wav"), 1, 2)) - ref) < 0.3
    p.set_sound([c], channels="stereo")
    p.set_afx([c], [{"type": "gain", "db": -6}, {"type": "eq", "m1_g": -12, "m1_f": 440, "m1_q": 2}])
    assert abs(_rms(_win(_export(p, tmp_path, "fx.wav"), 1, 2)) - (ref - 18)) < 0.7
    p.set_afx([c], [])
    # volume keyframes: 0 dB at 2 s, −20 dB at 3 s – held before and after, a straight line (in dB) between
    i0 = p.set_vol_key(c, 2.0, 0.0)
    i1 = p.set_vol_key(c, 3.0, -20.0)
    assert (i0, i1) == (0, 1) and p.clip(c).vol_db(2.5) == pytest.approx(-10.0)
    p.set_vol_key(c, 3.5, None, index=1)                               # (moved later, keeps its value)
    assert p.clip(c).vol_keys == [[2.0, 0.0], [3.5, -20.0]]
    out = _export(p, tmp_path, "keys.wav")
    assert abs(_rms(_win(out, 0.5, 1.5)) - ref) < 0.3
    assert abs(_rms(_win(out, 4.0, 5.0)) - (ref - 20)) < 0.4
    assert abs(_rms(_win(out, 2.7, 2.8)) - (ref - 10)) < 1.0
    # the keyframes live in the file's time: a cut keeps both halves right, a clip at half speed stretches them
    q = p.copy()
    q.split(3.0, [c])
    assert all(x.vol_keys == [[2.0, 0.0], [3.5, -20.0]] for x in q.clips)
    q2 = p.copy()
    q2.set_speed([c], speed=0.5)
    assert q2.clip(c).vol_points() == [(4.0, 0.0), (7.0, -20.0)]
    p.remove_vol_key(c, 0)
    assert len(p.clip(c).vol_keys) == 1
    p.clear_vol_keys([c])
    assert p.clip(c).vol_keys == []


def test_tracks_master_solo_and_mute(media, tmp_path):
    p, (a, b) = _proj(media, "a440", "b1k")
    t1, t2 = p.tracks_of("audio")[:2]
    ref = _rms(_win(_export(p, tmp_path, "both.wav"), 1, 2, 1))
    p.set_track_sound(t2.id, volume_db=-60.0)
    only_a = _rms(_win(_export(p, tmp_path, "a.wav"), 1, 2, 1))
    assert ref - only_a > 2.0                                         # (the 1 kHz track as good as gone)
    p.set_track_sound(t2.id, volume_db=0.0, pan=1.0, fx=[{"type": "gain", "db": -6}])
    p.set_track_sound(t1.id, muted=True)
    out = _export(p, tmp_path, "b.wav")
    assert _rms(_win(out, 1, 2, 0)) < -80                             # (t2 panned right, t1 muted)
    assert abs(_rms(_win(out, 1, 2, 1)) - (-15 - 6)) < 0.5
    p.set_master(volume_db=-4.0, fx=[{"type": "limiter", "ceiling": -24}])
    out = _export(p, tmp_path, "m.wav")
    assert np.abs(out).max() <= 10 ** (-24 / 20) * 1.05               # (the master's limiter holds the peaks)
    # solo: only for listening – the preview plays the solo tracks, the export still has them all
    p.set_track_sound(t1.id, muted=False)
    p.set_track_sound(t2.id, solo=True)
    assert [t.id for t, _c in p.audio_plan(listen=True)] == [t2.id]
    assert len(p.audio_plan()) == len(p.tracks_of("audio"))
    with pytest.raises(ve.EditError):
        p.set_track_sound(p.tracks_of("video")[0].id, volume_db=-3)


def test_the_preview_mixes_like_the_export(media, tmp_path):
    from udp import mpv_setup
    mpv = mpv_setup.load()
    if mpv is None:
        pytest.skip("needs mpv")
    p, (a, b) = _proj(media, "a440", "b1k")
    t2 = p.tracks_of("audio")[1]
    p.set_afx([a], [{"type": "gain", "db": -6}])
    p.set_vol_key(b, 0.5, -6.0)
    p.set_track_sound(t2.id, volume_db=-3.0, fx=[{"type": "comp", "threshold": -40, "ratio": 2}])
    p.set_master(volume_db=-2.0)
    cache = str(tmp_path / "cache")
    prev = ve.build_preview(p, cache, picture=False)
    assert prev.pending and prev.master == "volume=-2.00dB"            # (the clip's effects: made in the background)
    for args in prev.pending:
        ve.audio_proxy(*args)
    prev = ve.build_preview(p, cache, picture=False)
    assert not prev.pending
    again = ve.build_preview(p, cache, picture=False)
    assert again.sig == prev.sig                                       # (same cut lists: only a remix is needed)
    q = p.copy()
    q.set_gain([b], -3.0)
    q.set_track_sound(t2.id, pan=0.5)
    other = str(tmp_path / "cache2")                                   # (not over the cut lists mpv will open)
    assert ve.build_preview(q, other, picture=False).sig == ve.build_preview(p, other, picture=False).sig
    q.move({b}, 1.0)
    assert ve.build_preview(q, other, picture=False).sig != prev.sig
    want = _rms(_win(_export(p, tmp_path, "mix.wav"), 2, 4))
    pl = mpv.MPV(vo="null", ao="null", config=False, idle="yes", keep_open="yes", vid="no")
    try:
        pl.af = vaudio.METER_AF
        pl.audio_files = [x[0] for x in prev.audio]
        pl.loadfile(prev.main, start="2")
        end = time.time() + 10
        ids = {}
        while time.time() < end and len(ids) < len(prev.audio):
            time.sleep(0.1)
            ids = {t.get("external-filename"): t["id"] for t in (pl.track_list or [])
                   if t.get("type") == "audio" and t.get("external")}
        pl.lavfi_complex = ve.mix_filter(prev, ids, 1920, 1080, 30)
        pl.pause = False
        got = []
        end = time.time() + 6
        while time.time() < end and len(got) < 12:
            time.sleep(0.1)
            pos = pl.time_pos or 0
            meta = pl._get_property("af-metadata/udpmeter") or {}
            if 2.3 < pos < 3.9 and meta:
                lv = vaudio.meter_levels(meta)
                got.append(10 * np.log10(np.mean([10 ** (v / 10) for v in lv["rms"]])))
        assert got, "the meter said nothing"
        assert abs(np.median(got) - want) < 1.5, (got, want)
    finally:
        pl.terminate()


# ------------------------------------------------------------------ loudness
def test_loudness_measured_and_the_export_target(media, tmp_path):
    p, (c,) = _proj(media, "talk")
    m = ve.measure_mix(p)
    assert -40 < m["input_i"] < -5 and m["input_tp"] < 0
    out = str(tmp_path / "loud.wav")
    ve.export(p, out, preset="wav", loudness=-16.0)
    after = vaudio.measure_file(out)
    assert abs(after["input_i"] - (-16.0)) < 0.6 and after["input_tp"] <= vaudio.TRUE_PEAK + 0.3
    g, tp = vaudio.gain_to(m, -16.0)
    assert g == pytest.approx(-16.0 - m["input_i"])
    with pytest.raises(vaudio.SoundError):
        vaudio.gain_to({"input_i": -99.0, "input_tp": -99.0}, -14)
    assert vaudio.parse_loudnorm('x {"input_i" : "-20.10", "input_tp" : "-3.0", "input_lra" : "4.0", '
                                 '"input_thresh" : "-30.5", "target_offset" : "0.2"} y')["input_i"] == -20.1


# ------------------------------------------------------------------ ducking and sync
def test_ducking_points():
    pts = vaudio.duck_points([(2.0, 4.0), (4.5, 5.0), (9.0, 10.0)], 0.0, 12.0, -12.0, 0.3, 0.6)
    assert pts[0] == (0.0, 0.0) and pts[-1] == (12.0, 0.0)
    val = dict(pts)
    assert val[2.0] == -12.0 and val[1.7] == 0.0                          # (down over 0.3 s before the voice)
    assert vaudio.vol_value([[t, v] for t, v in pts], 4.7) == -12.0       # (two parts close together: one dip)
    assert vaudio.vol_value([[t, v] for t, v in pts], 7.0) == 0.0
    # a clip that starts in the middle of speech starts turned down
    mid = vaudio.duck_points([(2.0, 6.0)], 3.0, 8.0, -10.0)
    assert mid[0] == (3.0, -10.0) and mid[-1] == (8.0, 0.0)
    assert vaudio.duck_points([(2.0, 3.0)], 5.0, 8.0) == []
    # the expression FFmpeg gets says the same as the model
    expr = vaudio.vol_expr(pts)
    import math as _m
    for t in (0.5, 1.85, 3.0, 5.4, 7.0, 9.5, 11.0):
        e = expr.replace("pow(10,", "_pow(10,").replace("if(", "_if(").replace("lt(", "_lt(").replace("gte(", "_gte(")
        got = eval(e, {"t": t, "_pow": _m.pow, "_if": lambda c, a, b: a if c else b, "_lt": lambda a, b: a < b,
                       "_gte": lambda a, b: a >= b})
        assert 20 * _m.log10(got) == pytest.approx(vaudio.vol_value([[x, v] for x, v in pts], t), abs=1e-3)


def test_music_turned_down_under_speech_and_clips_lined_up_by_sound(media, tmp_path):
    from udp.gui.sound_studio import sound_find
    import threading
    p, (voice, music) = _proj(media, "talk", "music")
    vt = p.tracks_of("audio")[0]
    res = sound_find("duck", p, [], {"voice": vt.id, "depth": -12.0, "how": "level", "which": "others"},
                     lambda *_a: None, threading.Event())
    assert res["ok"], res["summary"]
    res["edit"](p)
    mc = p.clip(music)
    assert mc.vol_keys and min(k[1] for k in mc.vol_keys) == -12.0
    assert mc.vol_db(0.5) == 0.0                                         # (before the first words)
    words = [t for t in np.arange(1.6, 3.0, 0.05) if mc.vol_db(t) == -12.0]
    assert words, mc.vol_keys                                            # (down while "one two three" is said)
    assert vt.id not in {p.clip(i).track for i in [music]}
    # sync: the recorder's clip is 1.37 s late against the camera – after lining up, its claps are where the camera's are
    p, (cam, rec) = _proj(media, "cam", "rec")
    p.move({rec}, 3.0)                                                   # (placed roughly)
    res = sound_find("sync", p, [cam, rec], {}, lambda *_a: None, threading.Event())
    assert res["ok"], res["summary"]
    res["edit"](p)
    # the recorder's file has the claps 1.37 s in, so it must start 1.37 s before the camera – the camera moves later
    cam_c, rec_c = p.clip(cam), p.clip(rec)
    assert abs((cam_c.start - rec_c.start) - 1.37) <= 0.5 / p.fps + 1e-6, (cam_c.start, rec_c.start)
    off, sure = vaudio.sync_offset(vaudio_read(media["cam"]), vaudio_read(media["rec"]), 16000)
    assert abs(off + 1.37) < 0.002 and sure > 0.3


def vaudio_read(path):
    from udp import vsmart
    return vsmart.read_sound(path, 0, 12)


def test_saved_projects_and_otio_keep_the_sound(media, tmp_path):
    p, (a, b) = _proj(media, "a440", "b1k")
    t2 = p.tracks_of("audio")[1]
    p.set_afx([a], vaudio.preset("podcast"))
    p.set_sound([a], pan=0.4, channels="mono")
    p.set_vol_key(a, 1.0, -3.0)
    p.set_track_sound(t2.id, volume_db=-2, pan=-0.5, solo=True, fx=vaudio.preset("under"))
    p.set_master(volume_db=-1, fx=vaudio.preset("master"))
    path = ve.save(p, str(tmp_path / "s.udpvideo"))
    q = ve.load(path)
    assert q.to_dict() == p.to_dict() and q.to_dict()["version"] >= 5
    d = p.to_dict()
    for c in d["clips"]:                                                 # (a project from before: no sound fields)
        for k in ("pan", "channels", "afx", "vol_keys"):
            c.pop(k)
    for t in d["tracks"]:
        for k in ("pan", "solo", "fx"):
            t.pop(k)
    d.pop("master_db")
    d.pop("master_fx")
    old = ve.Project.from_dict(d)
    assert old.clip(a).afx == [] and old.clip(a).channels == "stereo" and old.master_fx == []
    bad = p.to_dict()
    bad["clips"][0]["afx"] = [{"type": "eq", "m1_g": 99}, "junk"]
    bad["clips"][0]["vol_keys"] = [[1, 500], ["x"]]
    bad["clips"][0]["channels"] = "surround"
    r = ve.Project.from_dict(bad)
    c0 = r.clip(bad["clips"][0]["id"])
    assert c0.afx[0]["m1_g"] == 24 and c0.vol_keys == [[1.0, 12.0]] and c0.channels == "stereo"
    o = ve.to_otio(p)
    clip_meta = [ch for tr in o["tracks"]["children"] for ch in tr["children"] if ch["OTIO_SCHEMA"] == "Clip.2"]
    assert any(x["metadata"]["udp"]["afx"] for x in clip_meta)
    assert o["metadata"]["udp"]["master_fx"] and any(tr["metadata"].get("udp", {}).get("fx")
                                                     for tr in o["tracks"]["children"])


def test_the_voice_over_file(tmp_path):
    w = vaudio.WavWriter(str(tmp_path / "vo" / "take.wav"), 48000, 1)
    x = (0.5 * np.sin(2 * np.pi * 300 * np.arange(48000) / 48000) * 32767).astype("<i2")
    for k in range(0, len(x), 4800):
        w.write(x[k:k + 4800].tobytes())
    assert abs(w.level - 20 * np.log10(0.5)) < 0.2 and not w.clipped
    w.write(np.full(100, 32767, "<i2").tobytes())
    assert w.clipped and w.seconds == pytest.approx(1 + 100 / 48000)
    path = w.close()
    with wave.open(path) as r:
        assert r.getnframes() == 48100 and r.getframerate() == 48000 and r.getnchannels() == 1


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
    ed.resize(1400, 900)
    ed.show()
    _pump(qapp, 0.2)
    yield ed
    for name in ("_smart_dialog", "_voice_dialog"):
        dlg = getattr(ed, name, None)
        if dlg is not None:
            getattr(dlg, "stop", None) and dlg.stop.set()
            dlg.close()
    for dlg in ed._fx_dialogs.values():
        dlg._timer.stop()
        dlg.close()
    ed._afx_timer.stop()
    ed._autosave_timer.stop()
    ed._preview_timer.stop()
    ed._clear_autosave()
    ed.dirty = False
    ed.monitor.shutdown()
    ed.close()
    ed.deleteLater()


def _load(qapp, ed, key, media, t=None):
    path = media[key]
    ed.import_files([path])
    assert _until(qapp, lambda: any(m.path == path for m in ed.project.media.values()))
    m = next(m for m in ed.project.media.values() if m.path == path)
    ed.place_media([m.id], None, ed.project.duration() if t is None else t)
    return next(c for c in ed.project.clips if c.media == m.id)


def _shot(ed, name):
    d = os.environ.get("UDP_SHOTS")
    if d:
        os.makedirs(d, exist_ok=True)
        ed.grab().save(os.path.join(d, name))


def test_the_mixer(qapp, editor, media):
    ed = editor
    c = _load(qapp, ed, "music", media, 0.0)
    a1, a2 = ed.project.tracks_of("audio")[:2]
    assert c.track == a1.id
    ed.show_workspace("audio")                                           # (Phase 89: the Audio workspace)
    _pump(qapp, 0.1)
    assert set(ed.mixer.strips) == {a1.id, a2.id}
    s1 = ed.mixer.strips[a1.id]
    n = len(ed.undo_stack)
    s1.db.setValue(-6.0)                                                 # (typed: one Undo step)
    assert ed.project.track(a1.id).volume_db == -6.0 and len(ed.undo_stack) == n + 1
    s1.dial.setValue(-40)
    assert ed.project.track(a1.id).pan == -0.4
    s1.solo_b.click()
    assert ed.project.track(a1.id).solo and ed.mixer.strips[a1.id].solo_b.isChecked()
    ed.toggle_track(a1.id, "solo")
    assert not ed.project.track(a1.id).solo
    s1.mute_b.click()
    assert ed.project.track(a1.id).muted
    s1.mute_b.click()
    ed.mixer.master.db.setValue(-2.5)
    assert ed.project.master_db == -2.5
    # a track's effects: changed live, kept after a short pause as one Undo step
    dlg = ed.track_effects(a1.id)
    dlg.rack.add("comp")
    assert _until(qapp, lambda: [e["type"] for e in ed.project.track(a1.id).fx] == ["comp"], 5)
    assert "fx (1)" in ed.mixer.strips[a1.id].fx_b.text()
    mdlg = ed.track_effects("")
    mdlg.rack.add_preset("master")
    assert _until(qapp, lambda: [e["type"] for e in ed.project.master_fx] == ["limiter"], 5)
    ed.undo()
    assert ed.project.master_fx == [] and not mdlg._timer.isActive()
    assert mdlg.rack.fx == []                                            # (the open window follows Undo)
    # dragging a fader changes only what is heard (nothing in the project) until it is let go
    before = ed.project.track(a1.id).volume_db
    ed.mixer_volume(a1.id, -20.0, False)
    assert ed.project.track(a1.id).volume_db == before
    ed.mixer_volume(a1.id, -20.0, True)
    assert ed.project.track(a1.id).volume_db == -20.0
    # meters while it plays (the master's measured by the player)
    if ed.monitor.p is not None or ed.monitor._engine() is not None:
        assert _until(qapp, lambda: ed.monitor._ready, 15)
        ed.set_playhead(1.0)
        ed.toggle_play()
        got = _until(qapp, lambda: ed.monitor.meter() is not None and ed.monitor.meter()["peak"][0] > -60, 10)
        _pump(qapp, 0.3)
        tracks = [ed.mixer.strips[a1.id].meter.levels[0]]
        ed.toggle_play()
        assert got and tracks[0] > -60
        # a fader moved while playing: the mix changes without opening the cut lists again
        sig = ed.monitor._prev.sig
        ed.apply(lambda p: p.set_track_sound(a1.id, volume_db=-10), "x")
        ed._preview_timer.stop()
        ed._rebuild_preview()
        assert _until(qapp, lambda: ed.monitor._prev is not None and "volume=-10.00dB" in
                      ed.monitor._prev.tracks.get(a1.id, ""), 10)
        assert ed.monitor._prev.sig == sig and ed.monitor._ready
    _shot(ed, "57_mixer.png")


def test_the_clip_sound_panel_and_the_volume_line(qapp, editor, media):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    ed = editor
    c = _load(qapp, ed, "talk", media, 0.0)
    ed.timeline.set_selection({c.id})
    ed.open_section("sound")                                         # (Phase 89: the section folds – open it)
    _pump(qapp, 0.1)
    assert ed.sound_box.isVisible()
    ed.a_pan.setValue(30)
    assert ed.project.clip(c.id).pan == 0.3
    ed.a_chan.setCurrentIndex(ed.a_chan.findData("mono"))
    ed.a_chan.activated.emit(ed.a_chan.currentIndex())
    assert ed.project.clip(c.id).channels == "mono"
    n = len(ed.undo_stack)
    ed.a_rack.add_preset("clean")
    ed.a_rack.list.setCurrentRow(0)
    ed.a_rack.widgets["amount"].setValue(20)
    assert _until(qapp, lambda: ed.project.clip(c.id).afx and ed.project.clip(c.id).afx[0]["amount"] == 20, 5)
    assert len(ed.undo_stack) == n + 1                                   # (the edits in a row: one step)
    # the clip's effects are made in the background, then the preview plays them
    from udp.gui.video_editor import cache_dir
    pdir = os.path.join(cache_dir(), "preview")
    assert _until(qapp, lambda: ed.monitor._prev is not None and not ed._fx_making and os.path.isdir(pdir) and any(
        f.startswith("fx_") and f.endswith(".flac") for f in os.listdir(pdir)), 20)
    # measuring the noise for the noise reduction
    ed.a_rack.list.setCurrentRow(0)
    ed._measure_noise(ed.a_rack)
    assert _until(qapp, lambda: "Noise level" in ed.status.text(), 15), ed.status.text()
    # the volume line: Ctrl+click adds a keyframe, a drag moves it, Alt+click removes it
    ed.timeline.set_zoom(120)
    ed.timeline.horizontalScrollBar().setValue(0)
    _pump(qapp, 0.1)
    tl = ed.timeline
    cl = ed.project.clip(c.id)
    r = tl.clip_rect(cl).adjusted(1, 1, -1, -1)
    x = int(tl.x(2.0))
    y = int(tl._vol_y(r, cl.vol_db(2.0)))
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.ControlModifier, QPoint(x, y))
    cl = ed.project.clip(c.id)
    assert len(cl.vol_keys) == 1 and abs(cl.vol_keys[0][1]) < 2.5 and abs(cl.vol_keys[0][0] - 2.0) < 0.05
    ky = int(tl._vol_y(r, cl.gain_db + cl.vol_keys[0][1]))
    QTest.mousePress(tl.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(x, ky))
    for i in range(1, 6):
        QTest.mouseMove(tl.viewport(), QPoint(x + 4 * i, ky + 6 * i))
    QTest.mouseRelease(tl.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(x + 20, ky + 30))
    cl = ed.project.clip(c.id)
    assert len(cl.vol_keys) == 1 and cl.vol_keys[0][1] < -8 and cl.vol_keys[0][0] > 2.1
    _shot(ed, "57_sound.png")
    kx, ky = int(tl.x(cl.tl_time(cl.vol_keys[0][0]))), int(tl._vol_y(r, cl.gain_db + cl.vol_keys[0][1]))
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.AltModifier, QPoint(kx, ky))
    assert ed.project.clip(c.id).vol_keys == []
    # the panel's own keyframe buttons
    ed.set_playhead(1.0)
    ed._vol_key_here()
    ed.set_playhead(3.0)
    ed._vol_key_here()
    assert len(ed.project.clip(c.id).vol_keys) == 2
    ed._vol_key_remove()
    assert len(ed.project.clip(c.id).vol_keys) == 1
    # dragging the line of a clip without keyframes changes the whole clip's volume
    ed.apply(lambda p: p.clear_vol_keys([c.id]), "x")
    cl = ed.project.clip(c.id)
    y = int(tl._vol_y(r, cl.vol_db(4.0)))
    QTest.mousePress(tl.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(int(tl.x(4.0)), y))
    for i in range(1, 5):
        QTest.mouseMove(tl.viewport(), QPoint(int(tl.x(4.0)), y + 5 * i))
    QTest.mouseRelease(tl.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(int(tl.x(4.0)), y + 20))
    assert ed.project.clip(c.id).gain_db < -5 and ed.project.clip(c.id).start == 0.0     # (not moved)


def test_the_sound_menu(qapp, editor, media, tmp_path):
    ed = editor
    names = [a.text() for a in ed.sound_b.menu().actions() if a.text()]
    assert "Record a voice-over…" in names and "Turn the music down under speech…" in names
    v = _load(qapp, ed, "talk", media, 0.0)
    a1, a2 = ed.project.tracks_of("audio")[:2]
    path = media["music"]
    ed.import_files([path])
    assert _until(qapp, lambda: any(m.path == path for m in ed.project.media.values()))
    mm = next(m for m in ed.project.media.values() if m.path == path)
    ed.apply(lambda p: p.place(mm.id, a2.id, 0.0), "music")
    music = next(c for c in ed.project.clips if c.media == mm.id)
    # music down under speech
    dlg = ed.sound_tool("duck")
    assert dlg.d_voice.currentData() == a1.id
    dlg.d_how.setCurrentIndex(dlg.d_how.findData("level"))
    dlg.find_b.click()
    assert _until(qapp, lambda: dlg.find_b.isEnabled() and dlg.result is not None, 60), dlg.status.text()
    assert dlg.apply_b.isEnabled(), dlg.status.text()
    dlg.apply_b.click()
    assert ed.project.clip(music.id).vol_keys
    ed.undo()
    assert not ed.project.clip(music.id).vol_keys
    # equally loud: the talk and the music clip at −16 LUFS
    ed.timeline.set_selection({v.id, music.id})
    dlg = ed.sound_tool("normalize")
    dlg.find_b.click()
    assert _until(qapp, lambda: dlg.find_b.isEnabled() and dlg.result is not None, 60), dlg.status.text()
    dlg.apply_b.click()
    gains = [ed.project.clip(i).gain_db for i in (v.id, music.id)]
    assert all(abs(g) > 0.1 for g in gains)
    for cid in (v.id, music.id):
        c = ed.project.clip(cid)
        m = vaudio.measure_file(ed.project.media_of(c).path, c.inp, c.dur, f"volume={c.gain_db}dB")
        assert abs(m["input_i"] + 16) < 0.7
    # the loudness of the timeline (only measured)
    dlg = ed.sound_tool("loudness")
    dlg.find_b.click()
    assert _until(qapp, lambda: dlg.find_b.isEnabled() and dlg.result is not None, 60), dlg.status.text()
    assert "LUFS" in dlg.status.text() and not dlg.apply_b.isEnabled()
    dlg.close()
    # a voice-over: a recording put on a free track at the playhead, or on a new track
    wav = tmp_path / "take.wav"
    _write_wav(wav, 0.2 * np.sin(2 * np.pi * 200 * np.arange(SR * 2) / SR))
    n_tracks = len(ed.project.tracks_of("audio"))
    assert ed.place_recording(str(wav), 20.0, a1.id)
    vo = next(c for c in ed.project.clips if ed.project.media_of(c).path == str(wav))
    assert vo.track == a1.id and vo.start == 20.0
    assert ed.place_recording(str(wav), 0.5, a1.id)                       # (A1 is busy there: a new track)
    assert len(ed.project.tracks_of("audio")) == n_tracks + 1
    vd = ed.voice_over()
    assert vd.track.count() == len(ed.project.tracks_of("audio")) + 1
    assert vd.folder().endswith("voice-overs")
    # the recorder's file writing, fed as a microphone would (no microphone in the test workspace)
    vd.writer = vaudio.WavWriter(os.path.join(str(tmp_path), "fed.wav"), 48000, 1)
    vd.t0 = 30.0
    vd.feed((0.3 * np.sin(np.arange(48000) / 8) * 32767).astype("<i2").tobytes())
    vd.track.setCurrentIndex(vd.track.findData(a1.id))
    vd.finish()
    fed = next(c for c in ed.project.clips if ed.project.media_of(c).path.endswith("fed.wav"))
    assert fed.start == 30.0 and fed.track == a1.id and abs(fed.dur - 1.0) < 0.05
    # the export window offers the loudness
    from udp.gui.video_editor import ExportDialog
    ex = ExportDialog(ed)
    ex.loud.setCurrentIndex(ex.loud.findData(-14.0))
    assert ex.options()["loudness"] == -14.0
    ex.close()


def test_lining_up_from_the_menu(qapp, editor, media):
    ed = editor
    cam = _load(qapp, ed, "cam", media, 0.0)
    a2 = ed.project.tracks_of("audio")[1]
    path = media["rec"]
    ed.import_files([path])
    assert _until(qapp, lambda: any(m.path == path for m in ed.project.media.values()))
    mm = next(m for m in ed.project.media.values() if m.path == path)
    ed.apply(lambda p: p.place(mm.id, a2.id, 4.0), "rec")
    rec = next(c for c in ed.project.clips if c.media == mm.id)
    ed.timeline.set_selection({cam.id, rec.id})
    dlg = ed.sound_tool("sync")
    dlg.find_b.click()
    assert _until(qapp, lambda: dlg.find_b.isEnabled() and dlg.result is not None, 60), dlg.status.text()
    dlg.apply_b.click()
    c1, c2 = ed.project.clip(cam.id), ed.project.clip(rec.id)
    assert abs((c1.start - c2.start) - 1.37) <= 0.5 / ed.project.fps + 1e-6
