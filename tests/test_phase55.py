"""Phase 55: the video editor's speed (any speed, backwards, speed ramps, smooth slow motion, the sound kept in
tune) and colour (exposure, white balance, lift / gamma / gain wheels, contrast, saturation, curves, looks, .cube
LUTs) and the scopes – the model, the compositor, the export and the screen."""
import os
import subprocess
import time

import pytest

from udp import vcomp
from udp import vedit as ve
from udp import vgrade
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m55")
    ff = ffmpeg_exe()
    # 2 s: red for the first second, blue for the second; a 440 Hz tone then an 880 Hz tone
    two = d / "redblue.mp4"
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x180:r=25:d=1",
                    "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=25:d=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-f", "lavfi",
                    "-i", "sine=frequency=880:duration=1", "-filter_complex",
                    "[0:v][1:v]concat=n=2:v=1:a=0[v];[2:a][3:a]concat=n=2:v=0:a=1[a]", "-map", "[v]", "-map", "[a]",
                    "-c:v", "libx264", "-g", "10", "-pix_fmt", "yuv420p", "-c:a", "aac", str(two)], check=True)
    grey = d / "grey.mp4"
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x808080:s=320x180:r=25:d=4",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(grey)], check=True)
    green = d / "green.mp4"
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=green:s=320x180:r=25:d=4",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(green)], check=True)
    return {"two": str(two), "grey": str(grey), "green": str(green), "dir": str(d)}


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def _px(img, x, y):
    from PySide6.QtGui import QColor
    c = QColor(img.pixel(int(x), int(y)))
    return c.red(), c.green(), c.blue()


def _is(rgb, want, tol=45):
    return all(abs(a - b) <= tol for a, b in zip(rgb, want))


def _proj(media, key="two", **kw):
    p = ve.Project.new()
    m = p.add_media(media[key])
    v1 = p.tracks_of("video")[-1]
    ids = p.place(m.id, v1.id, 0, **kw)
    return p, ids[0], v1


# ------------------------------------------------------------------ speed: the model
def test_speed_keeps_the_content_and_moves_what_comes_after(media):
    p, c, v1 = _proj(media)
    g = p.add_media(media["green"])
    after = p.place(g.id, v1.id, 2.0, dur=1.0)[0]
    snd = next(x for x in p.clips if x.link == p.clip(c).link and x.id != c)
    p.set_speed([c], speed=0.5)
    cl = p.clip(c)
    assert cl.dur == 4.0 and abs(cl.span() - 2.0) < 1e-9 and p.clip(snd.id).speed == 0.5   # (its sound too)
    assert p.clip(after).start == 4.0                                       # (moved along)
    assert cl.src(1.0) == 0.5 and cl.src(3.0) == 1.5
    with pytest.raises(ve.EditError):
        p.copy().set_speed([c], speed=0.25, ripple=False)                   # (no room, not moving others)
    p.set_speed([c], speed=2.0)
    assert p.clip(c).dur == 1.0 and p.clip(after).start == 1.0 and p.clip(c).src(0.5) == 1.0
    p.set_speed([c], reverse=True)
    cl = p.clip(c)
    assert cl.src(0.0) == 2.0 and abs(cl.src(0.75) - 0.5) < 1e-9 and cl.retimed()
    # keyframes stay with the picture (file time)
    p.set_speed([c], reverse=False, speed=1.0)
    p.animate([c], "opacity", True, 0.0)
    p.set_props([c], {"opacity": 0.0}, at=1.0)
    before = p.clip(c).value("opacity", 0.5)
    p.set_speed([c], speed=0.5)
    assert abs(p.clip(c).value("opacity", 1.0) - before) < 1e-9


def test_reverse_trim_and_cut_stay_continuous(media):
    p, c, v1 = _proj(media, inp=0.4, dur=1.2)
    p.set_speed([c], reverse=True, speed=0.5)
    cl = p.clip(c)
    assert cl.dur == 2.4 and abs(cl.src(0) - 1.6) < 1e-9 and abs(cl.src(2.4) - 0.4) < 1e-9
    p.trim(c, "out", 5.0)                                    # (backwards: more of the file's start, down to 0)
    cl = p.clip(c)
    assert abs(cl.inp) < 1e-6 and abs(cl.dur - 3.2) < 1e-6
    p.trim(c, "in", -5.0)                                    # (… and of its end, up to the file's 2 s)
    cl = p.clip(c)
    assert cl.start == 0.0 and abs(cl.src(cl.start) - 1.6) < 1e-6          # (start can't go before 0)
    at = 1.2
    right = [i for i in p.split(at, [c]) if p.track(p.clip(i).track).kind == "video"][0]
    left, rgt = p.clip(c), p.clip(right)
    assert abs(left.src(at - 1e-9) - rgt.src(at)) < 1e-5 and rgt.reverse and rgt.speed == 0.5


def test_ramps_keep_the_content_and_split_cleanly(media):
    p, c, v1 = _proj(media)
    p.set_ramp([c], "slow_middle")
    cl = p.clip(c)
    snd = next(x for x in p.clips if x.link == cl.link and x.id != c)
    assert abs(cl.span() - 2.0) < 0.05 and cl.rate() < 1 and abs(snd.speed - cl.rate()) < 1e-9
    assert abs(snd.dur - cl.dur) < 0.05
    ts = [i * cl.dur / 50 for i in range(51)]
    srcs = [cl.src(t) for t in ts]
    assert all(b >= a - 1e-9 for a, b in zip(srcs, srcs[1:]))              # (always forwards)
    assert abs(cl.speed_at(cl.dur * 0.5) - 0.3) < 1e-9 and cl.speed_at(0) == 1.0
    at = p.q(cl.dur * 0.5)
    right = [i for i in p.split(at, [c]) if p.track(p.clip(i).track).kind == "video"][0]
    left, rgt = p.clip(c), p.clip(right)
    assert abs(left.src(at - 1e-9) - rgt.src(at)) < 1e-3
    assert abs(left.speed_at(left.dur) - rgt.speed_at(0)) < 0.05
    with pytest.raises(ve.EditError):
        p.set_ramp([snd.id], "speed_up")                                   # (sound: no ramps)
    assert ve.clean_ramp([[0.5, 2], [0.2, 99]]) == [[0.0, 20.0], [1.0, 2.0]] and ve.clean_ramp([[0, 1]]) == []
    d = p.to_dict()
    d["clips"][0].update(speed="fast", ramp=[["x"]], grade="red")
    q = ve.Project.from_dict(d)
    assert q.clips[0].speed == 1.0 and q.clips[0].ramp == [] and q.clips[0].grade == {}
    p.set_ramp([c], None)
    assert not p.clip(c).ramp


# ------------------------------------------------------------------ speed: picture and sound
def test_compositor_plays_fast_backwards_and_blends_slow_motion(media, qapp):
    p, c, v1 = _proj(media)
    comp = vcomp.Compositor()
    p.set_speed([c], speed=2.0)                              # (1 s: red then blue, twice as fast)
    assert _is(_px(comp.render(p, 0.25, 64, 36), 32, 18), (255, 0, 0))
    assert _is(_px(comp.render(p, 0.75, 64, 36), 32, 18), (0, 0, 255))
    p.set_speed([c], speed=1.0, reverse=True)                # (backwards: blue first)
    assert _is(_px(comp.render(p, 0.3, 64, 36), 32, 18), (0, 0, 255))
    assert _is(_px(comp.render(p, 1.7, 64, 36), 32, 18), (255, 0, 0))
    t0 = time.time()
    for i in range(50, 0, -1):                               # (playing backwards: one seek per stretch)
        comp.render(p, i / 25, 64, 36)
    assert time.time() - t0 < 10
    p.set_speed([c], speed=0.1, reverse=False, blend=True)   # (each frame 0.4 s; between red and blue: mixed)
    mid = _px(comp.render(p, 9.8, 64, 36), 32, 18)
    assert 70 < mid[0] < 190 and 70 < mid[2] < 190, mid
    p.set_speed([c], blend=False)
    plain = _px(comp.render(p, 9.8, 64, 36), 32, 18)
    assert _is(plain, (255, 0, 0)) or _is(plain, (0, 0, 255))
    comp.close()


def _freq(path, t0, t1):
    import numpy as np
    raw = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", path, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.int16).astype(float)[int(t0 * 8000):int(t1 * 8000)]
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spec) * 8000 / len(x)), len(np.frombuffer(raw, np.int16)) / 8000


def test_sound_at_another_speed_keeps_its_pitch_and_plays_backwards(media, tmp_path):
    assert ve._tempo(0.25, False, True) == "atempo=0.5,atempo=0.500000"
    assert ve._tempo(2.0, True, True) == "areverse,atempo=2.000000"
    assert ve._tempo(2.0, False, False).startswith("asetrate=96000")
    p, c, v1 = _proj(media)
    p.set_speed([c], speed=2.0, reverse=True)
    snd = next(x for x in p.clips if p.track(x.track).kind == "audio")
    sp = p.audio_spans(snd.track)[0]
    assert sp["rate"] == 2.0 and sp["reverse"] and sp["fspan"] == 2.0 and sp["e"] - sp["s"] == 1.0
    out = ve.export(p, str(tmp_path / "rev.wav"), preset="wav")
    f1, total = _freq(out, 0.05, 0.45)
    f2, _ = _freq(out, 0.55, 0.95)
    assert abs(total - 1.0) < 0.06                           # (twice as fast: half as long)
    assert abs(f1 - 880) < 30 and abs(f2 - 440) < 30          # (backwards, pitch kept)
    p.set_speed([c], speed=0.5, reverse=False, keep_pitch=False)
    out = ve.export(p, str(tmp_path / "slow.wav"), preset="wav")
    f1, total = _freq(out, 0.2, 1.6)
    assert abs(total - 4.0) < 0.1 and abs(f1 - 220) < 20      # (half speed, an octave down: like a record)
    prev = ve.build_preview(p, str(tmp_path / "pv"), picture=False)
    lines = open(prev.audio[0][0], encoding="utf-8").read()
    assert "speed_" in lines
    proxy = next(n for n in os.listdir(tmp_path / "pv") if n.startswith("speed_") and n.endswith(".flac"))
    _f, plen = _freq(str(tmp_path / "pv" / proxy), 0.2, 1.0)
    assert abs(plen - 4.0) < 0.1


# ------------------------------------------------------------------ colour
def _grey(qapp, v=128, w=64, h=32):
    from PySide6.QtGui import QColor, QImage
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(QColor(v, v, v))
    return img


def test_grades_change_the_picture_as_expected(qapp, tmp_path):
    from PySide6.QtGui import QColor, QImage
    g = _grey(qapp)
    assert vgrade.table({}) is None and vgrade.apply(g, {}) is g
    assert _px(vgrade.apply(g, {"exposure": 1.0}), 5, 5)[0] >= 225     # (Phase 90: rolled off, not burnt to 255)
    warm = _px(vgrade.apply(g, {"temperature": 1.0}), 5, 5)
    assert warm[0] > 140 and warm[2] < 115
    assert _px(vgrade.apply(_grey(qapp, 0), {"lift": [0.2, 0, 0, 0]}), 5, 5)[0] > 40
    assert _px(vgrade.apply(_grey(qapp, 255), {"gain": [-0.5, 0, 0, 0]}), 5, 5)[0] < 140
    assert _px(vgrade.apply(g, {"gamma": [0.5, 0, 0, 0]}), 5, 5)[0] > 150     # (brighter mids)
    teal = _px(vgrade.apply(_grey(qapp, 0), {"lift": [0, *vgrade.push_from(180, 0.2)]}), 5, 5)
    assert teal[1] > teal[0] and teal[2] > teal[0]
    inv = _px(vgrade.apply(_grey(qapp, 200), {"curves": {"m": [[0, 1], [1, 0]]}}), 5, 5)
    assert 45 < inv[0] < 65
    col = QImage(8, 8, QImage.Format_RGB32)
    col.fill(QColor(200, 60, 40))
    bw = _px(vgrade.apply(col, {"saturation": 0.0}), 2, 2)
    assert max(bw) - min(bw) <= 3
    assert len(set(_px(vgrade.apply(col, {"look": "bw"}), 2, 2))) == 1
    ang, st = vgrade.angle_strength(vgrade.push_from(123, 0.3))
    assert abs(ang - 123) < 0.05 and abs(st - 0.3) < 1e-3
    import numpy as np
    ys = vgrade._pchip([[0, 0], [0.5, 0.8], [1, 1]], np.linspace(0, 1, 11))
    assert abs(ys[5] - 0.8) < 1e-9 and all(b >= a for a, b in zip(ys, ys[1:]))
    # .cube LUTs: identity, red and blue swapped, half strength, a broken one
    n = 5

    def cube(path, fn):
        with open(path, "w") as f:
            f.write(f'TITLE "test"\nLUT_3D_SIZE {n}\n')
            for b in range(n):
                for gg in range(n):
                    for r in range(n):
                        f.write("%f %f %f\n" % fn(r / (n - 1), gg / (n - 1), b / (n - 1)))
        return str(path)
    ident = cube(tmp_path / "id.cube", lambda r, gg, b: (r, gg, b))
    swap = cube(tmp_path / "swap.cube", lambda r, gg, b: (b, gg, r))
    assert vgrade.lut_ok(ident) == ""
    assert _is(_px(vgrade.apply(col, {"lut": ident}), 2, 2), (200, 60, 40), 3)
    assert _is(_px(vgrade.apply(col, {"lut": swap}), 2, 2), (40, 60, 200), 3)
    assert _is(_px(vgrade.apply(col, {"lut": swap, "lut_mix": 0.5}), 2, 2), (120, 60, 120), 4)
    bad = tmp_path / "bad.cube"
    bad.write_text("LUT_3D_SIZE 4\n0 0 0\n")
    assert "not a 3D" in vgrade.lut_ok(str(bad))
    assert vgrade.apply(col, {"lut": str(bad)}).pixel(2, 2) == col.pixel(2, 2)   # (unusable: no change)
    # transparency kept (a PNG logo)
    t = QImage(4, 4, QImage.Format_ARGB32)
    t.fill(QColor(255, 0, 0, 0))
    assert (vgrade.apply(t, {"exposure": 1}).pixel(1, 1) >> 24) == 0


def test_scopes(qapp):
    from PySide6.QtGui import QColor, QImage
    img = QImage(160, 90, QImage.Format_RGB32)
    img.fill(QColor(0, 0, 0))
    for kind in ("waveform", "parade", "vectorscope", "histogram"):
        sc = vgrade.scopes(img, kind, 200, 100)
        assert (sc.width(), sc.height()) == (200, 100)
    wf = vgrade.scopes(img, "waveform", 200, 100)
    assert max(_px(wf, 100, 99)) > 60 and max(_px(wf, 100, 50)) < 80          # (black: at the bottom)


def test_export_with_speed_and_colour_matches_the_preview(media, tmp_path, qapp):
    import av
    import numpy as np
    from PySide6.QtGui import QImage
    p, c, v1 = _proj(media)
    p.set_speed([c], speed=0.5)
    p.set_grade([c], {"look": "warm", "saturation": 1.3, "exposure": 0.3})
    assert p.needs_layering()
    out = ve.export(p, str(tmp_path / "sc.mp4"), preset="mp4_h264", quality="high")
    comp = vcomp.Compositor()
    with av.open(out) as cont:
        frames = {round(f.time * 25): f.to_ndarray(format="rgb24") for f in cont.decode(cont.streams.video[0])}
        assert abs(float(cont.duration) / 1e6 - 4.0) < 0.15
    for k in (10, 45, 55, 90):
        ref = comp.render(p, k / 25, 320, 180, best=True).convertToFormat(QImage.Format_RGB888)
        arr = np.frombuffer(ref.constBits(), np.uint8).reshape(180, ref.bytesPerLine())[:, :960].reshape(180, 320, 3)
        diff = np.abs(arr.astype(int) - frames[k].astype(int)).mean()
        assert diff < 6, (k, diff)


# ------------------------------------------------------------------ the screen
def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _until(app, cond, secs=20):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        _pump(app, 0.05)
    return cond()


@pytest.fixture()
def editor(qapp, settings, media):
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1500, 950)
    ed.show()
    _pump(qapp, 0.2)
    ed.import_files([media["two"], media["green"]])
    assert _until(qapp, lambda: ed.bin.count() == 2)
    p = ed.project
    two = next(m for m in p.media.values() if m.path == media["two"])
    green = next(m for m in p.media.values() if m.path == media["green"])
    v1 = p.tracks_of("video")[-1]
    ed.place_media([two.id], v1.id, 0)
    ed.place_media([green.id], v1.id, 2)
    ed.timeline.fit()
    yield ed
    ed._autosave_timer.stop()
    ed._preview_timer.stop()
    ed._clear_autosave()
    ed.dirty = False
    ed.monitor.shutdown()
    ed.close()
    ed.deleteLater()


def _vid(ed, end):
    return next(c for c in ed.project.clips if ed.project.track(c.track).kind == "video" and
                ed.project.media_of(c).path.endswith(end))


def test_speed_box(qapp, editor):
    ed = editor
    c = _vid(ed, "redblue.mp4")
    g = _vid(ed, "green.mp4")
    ed.timeline.set_selection({c.id})
    ed.open_section("speed")                                         # (Phase 89: the section folds – open it)
    assert ed.speed_box.isVisible() and ed.s_speed.value() == 100
    n = len(ed.undo_stack)
    ed.s_speed.setValue(50)
    assert ed.project.clip(c.id).dur == 4.0 and ed.project.clip(g.id).start == 4.0 and len(ed.undo_stack) == n + 1
    assert "shows 2.00 s" in ed.s_note.text()
    ed.s_rev.setChecked(True)
    assert ed.project.clip(c.id).reverse
    i = ed.s_ramp.findData("speed_up")
    ed.s_ramp.setCurrentIndex(i)
    ed.s_ramp.activated.emit(i)
    cl = ed.project.clip(c.id)
    assert cl.ramp and not ed.s_speed.isEnabled() and ed.project.clip(g.id).start == cl.end
    ed.s_ramp.setCurrentIndex(0)
    ed.s_ramp.activated.emit(0)
    assert not ed.project.clip(c.id).ramp
    ed.s_ripple.setChecked(False)
    before = ed.project.clip(c.id).dur
    ed.s_speed.setValue(10)                                  # (no room and not moving others: refused)
    assert ed.project.clip(c.id).dur == before and "color" in ed.status.styleSheet()
    assert ed.s_speed.value() == pytest.approx(ed.project.clip(c.id).rate() * 100)
    for _ in range(4):                                       # (four changes: speed, backwards, ramp, no ramp)
        ed.undo()
    assert not ed.project.clip(c.id).retimed() and ed.project.clip(g.id).start == 2.0
    ed.timeline.viewport().grab()


def test_colour_box_wheels_curves_lut_and_scopes(qapp, editor, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    ed = editor
    c = _vid(ed, "green.mp4")
    ed.timeline.set_selection({c.id})
    ed.open_section("colour")                                         # (Phase 89: the section folds – open it)
    assert ed.colour_box.isVisible()
    i = ed.g_look.findData("teal_orange")
    ed.g_look.setCurrentIndex(i)
    ed.g_look.activated.emit(i)
    assert ed.project.clip(c.id).grade["look"] == "teal_orange"
    n = len(ed.undo_stack)
    ed.g_spins["exposure"].setValue(0.5)
    ed.g_spins["saturation"].setValue(150)
    assert ed.monitor.override is not None
    assert _until(qapp, lambda: len(ed.undo_stack) == n + 1, 3)          # (one Undo step for both)
    g = ed.project.clip(c.id).grade
    assert g["exposure"] == 0.5 and g["saturation"] == 1.5
    ed.g_wheels["lift"].done.emit([0.05, -0.02, -0.03])
    assert ed.project.clip(c.id).grade["lift"][1:] == [0.05, -0.02, -0.03]
    ed.g_masters["gain"].setValue(20)
    ed.g_masters["gain"].sliderReleased.emit()
    assert abs(ed.project.clip(c.id).grade["gain"][0] - 0.2) < 1e-9
    ed.g_curve.done.emit([[0, 0], [0.5, 0.7], [1, 1]])
    assert ed.project.clip(c.id).grade["curves"]["m"] == [[0, 0], [0.5, 0.7], [1, 1]]
    n = 3
    cube = tmp_path / "x.cube"
    with open(cube, "w") as f:
        f.write(f"LUT_3D_SIZE {n}\n")
        for b in range(n):
            for gg in range(n):
                for r in range(n):
                    f.write(f"{r / 2} {gg / 2} {b / 2}\n")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(cube), ""))
    ed._load_lut()
    assert ed.project.clip(c.id).grade["lut"] == str(cube) and ed.g_lut.text() == "x.cube"
    # the scopes follow the monitor
    ed.scopes_b.click()
    assert ed.scopes.isVisible()
    ed.set_playhead(3.0)
    assert _until(qapp, lambda: ed.scopes.drawn > 0, 5)
    # copy the grade onto the other clip; reset
    ed.copy_clips()
    other = _vid(ed, "redblue.mp4")
    ed.apply(lambda p: (p.set_grade([other.id], None), p.set_grade([other.id], ed.project.clip(c.id).grade)), "x")
    assert ed.project.clip(other.id).grade == ed.project.clip(c.id).grade
    next(w for w in ed.colour_box.findChildren(type(ed.export_b)) if w.text() == "Reset colour").click()
    assert ed.project.clip(c.id).grade == {}
    d = os.environ.get("UDP_SHOTS")
    if d:
        ed.grab().save(os.path.join(d, "55_editor.png"))
