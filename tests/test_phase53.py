"""Phase 53: the video editor's motion – position, scale, rotation, opacity and crop on every picture clip, with
keyframes; every video track layered (picture-in-picture); the compositor that paints it for the monitor and the
export (the same picture both ways); the handles on the monitor and the Motion inspector."""
import os
import subprocess
import time

import pytest

from udp import vcomp
from udp import vedit as ve
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


def _make(path, colour="red", seconds=4, size="320x180", rate=25, audio=False, extra=()):
    args = [ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={colour}:s={size}:r={rate}:d={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", *extra, str(path)]
    subprocess.run(args, check=True)
    return str(path)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m53")
    from PIL import Image
    logo = Image.new("RGBA", (200, 100), (0, 255, 0, 0))
    for x in range(100, 200):                                    # right half: solid green; left half: clear
        for y in range(100):
            logo.putpixel((x, y), (0, 255, 0, 255))
    logo.save(d / "logo.png")
    # a "phone video": left half red, right half blue, stored with a turn in its display matrix
    flat = d / "flat.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=160x180:r=25:d=2",
                    "-f", "lavfi", "-i", "color=c=blue:s=160x180:r=25:d=2", "-filter_complex", "hstack",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(flat)], check=True)
    turned = d / "turned.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-display_rotation", "90", "-i", str(flat), "-c", "copy",
                    str(turned)], check=True)
    return {"red": _make(d / "red.mp4", "red", 4, audio=True), "blue": _make(d / "blue.mp4", "blue", 4),
            "white": _make(d / "white.mp4", "white", 3), "logo": str(d / "logo.png"), "turned": str(turned),
            "dir": str(d)}


def _two(media):
    """red on V1 (0–4 s), blue on V2 (0–4 s)."""
    p = ve.Project.new()
    red = p.add_media(media["red"])
    blue = p.add_media(media["blue"])
    v2, v1 = p.tracks_of("video")
    r = p.place(red.id, v1.id, 0)[0]
    b = p.place(blue.id, v2.id, 0)[0]
    return p, r, b


def _px(img, x, y):
    from PySide6.QtGui import QColor
    c = QColor(img.pixel(int(x), int(y)))
    return c.red(), c.green(), c.blue()


def _is(rgb, want, tol=40):
    return all(abs(a - b) <= tol for a, b in zip(rgb, want))


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


# ------------------------------------------------------------------ the model
def test_motion_values_keyframes_and_eases(media):
    p, r, b = _two(media)
    c = p.clip(b)
    assert c.plain() and c.value("scale", 1) == 1.0 and c.value("opacity", 1) == 1.0
    assert p.needs_layering()                                    # (two pictures at once: layered)
    p.set_props([b], {"scale": 0.5, "x": 0.25})
    assert c.props == {"scale": 0.5, "x": 0.25} and not c.plain()
    p.set_props([b], {"scale": 1.0})                              # back to the default: not stored
    assert "scale" not in c.props
    with pytest.raises(ve.EditError):
        p.set_props([p.clips[1].id if p.clips[1].id != b else p.clips[0].id], {"x": 9})   # (red's sound clip)
    # animate x: a first keyframe at 1 s with the value there, a second at 3 s
    p.animate([b], "x", True, 1.0)
    assert c.keys["x"] == [[1.0, 0.25, "linear"]] and "x" not in c.props
    p.set_props([b], {"x": -0.25}, at=3.0)
    assert [k[0] for k in c.keys["x"]] == [1.0, 3.0]
    assert c.value("x", 0.5) == 0.25 and c.value("x", 3.5) == -0.25 and abs(c.value("x", 2.0)) < 1e-9
    assert c.key_times() == [1.0, 3.0]
    p.set_props([b], {"x": -0.3}, at=3.0)                       # (the keyframe there changes – no new one)
    assert len(c.keys["x"]) == 2 and c.keys["x"][1][1] == -0.3
    with pytest.raises(ve.EditError):
        p.set_props([b], {"x": 0.1}, at=6.0)                    # (an animated value needs the playhead on the clip)
    # eases: smooth is slower at the ends, hold jumps
    p.set_ease([b], "smooth")
    lin = 0.25 + (-0.3 - 0.25) * 0.25
    assert c.value("x", 1.5) > lin                               # (still near the start value)
    p.set_ease([b], "hold", at=1.0)
    assert c.value("x", 2.9) == 0.25 and c.value("x", 3.0) == -0.3
    # toggle a keyframe at 2 s (added for every animated property), then take it away again
    assert p.toggle_key([b], 2.0) is True and c.key_times() == [1.0, 2.0, 3.0]
    assert p.key_at(c, 2.0)
    assert p.toggle_key([b], 2.0) is False and c.key_times() == [1.0, 3.0]
    # animation off: the value at the playhead stays
    p.animate([b], "x", False, 3.0)
    assert not c.keys.get("x") and c.props["x"] == -0.3
    with pytest.raises(ve.EditError):
        p.toggle_key([b], 2.0)                                   # (nothing animated)


def test_keyframes_stay_with_the_picture_when_cut_trimmed_saved(media, tmp_path):
    p, r, b = _two(media)
    p.animate([b], "opacity", True, 0.0)
    p.set_props([b], {"opacity": 0.0}, at=4.0 - p.frame())
    before = {t: p.clip(b).value("opacity", t) for t in (0.5, 1.5, 2.5, 3.5)}
    right = [i for i in p.split(2.0, [b]) if p.track(p.clip(i).track).kind == "video"][0]
    for t, v in before.items():                                  # (cut: each half keeps the same values in time)
        c = p.clip(b) if t < 2.0 else p.clip(right)
        assert abs(c.value("opacity", t) - v) < 1e-9
    p.trim(right, "in", 2.6)                                     # (trimmed: the values stay with the picture)
    assert abs(p.clip(right).value("opacity", 3.5) - before[3.5]) < 1e-9
    p.move([right], 0.4)                                         # (moved: they go along)
    assert abs(p.clip(right).value("opacity", 3.9) - before[3.5]) < 1e-9
    p.set_fit([b], "fill")
    path = ve.save(p, str(tmp_path / "m.udpvideo"))
    q = ve.load(path)
    assert q.clip(b).keys == p.clip(b).keys and q.clip(b).fit == "fill" and q.clip(right).keys
    d = q.to_dict()
    assert d["version"] >= 2                                     # (3 since Phase 54)
    d["clips"][0].update(props={"x": 9, "bogus": 1}, keys={"scale": [[2, 50, "weird"], [1, 0.5]], "nope": [[0, 1]]},
                         fit="sideways")
    z = ve.Project.from_dict(d)                                   # (cleaned: known names, in range, sorted)
    c0 = z.clips[0]
    assert c0.props == {"x": 4.0} and list(c0.keys) == ["scale"] and c0.fit == "fit"
    assert c0.keys["scale"] == [[1.0, 0.5, "linear"], [2.0, 20.0, "linear"]]
    # an old (version 1) project opens with everything as placed
    old = q.to_dict()
    old["version"] = 1
    for c in old["clips"]:
        for k in ("fit", "props", "keys"):
            c.pop(k, None)
    assert all(c.plain() for c in ve.Project.from_dict(old).clips)


def test_layer_geometry_fit_fill_stretch_and_presets(media):
    p = ve.Project.new()
    p.width, p.height, p.profile_set = 1920, 1080, True
    sq = p.add_media(media["logo"])                              # 200 × 100 (2:1)
    v1 = p.tracks_of("video")[-1]
    c = p.place(sq.id, v1.id, 0)[0]
    L = p.layer(p.clip(c), 0)
    assert (L.w, L.h) == (200, 100) and abs(L.sx - 9.6) < 1e-9 and abs(L.cy - 540) < 1e-9     # fit: by width
    p.set_fit([c], "fill")
    assert abs(p.layer(p.clip(c), 0).sx - 10.8) < 1e-9
    p.set_fit([c], "stretch")
    L = p.layer(p.clip(c), 0)
    assert abs(L.sx - 9.6) < 1e-9 and abs(L.sy - 10.8) < 1e-9
    p.set_fit([c], "fit")
    p.set_props([c], {"rotation": 90})
    pts = p.layer(p.clip(c), 0).corners()
    assert abs(min(x for x, _ in pts) - (960 - 480)) < 1e-6         # (turned: as tall as it was wide)
    assert p.layer(p.clip(c), 0).contains(960, 100) and not p.layer(p.clip(c), 0).contains(100, 540)
    p.reset_motion([c])
    assert p.clip(c).plain()
    for name in ("pip_tl", "pip_tr", "pip_bl", "pip_br"):
        p.preset([c], name)
        xs, ys = zip(*p.layer(p.clip(c), 0).corners())
        assert min(xs) >= 0 and max(xs) <= 1920 and min(ys) >= 0 and max(ys) <= 1080
        assert abs((max(xs) - min(xs)) - 640) < 1e-6                 # (a third of the width)
        if name[-1] == "r":
            assert abs(max(xs) - (1920 - 0.04 * 1920)) < 1e-6
        if name[-2] == "t":
            assert abs(min(ys) - 0.04 * 1920) < 1e-6
    p.preset([c], "zoom_in")
    cc = p.clip(c)
    assert cc.value("scale", 0) == 1.0 and abs(cc.value("scale", cc.end) - 1.15) < 1e-9
    p.preset([c], "fade_in")
    p.preset([c], "fade_out")
    assert cc.value("opacity", 0) == 0.0 and cc.value("opacity", cc.dur / 2) == 1.0
    assert cc.value("opacity", cc.end) == 0.0 and len(cc.keys["opacity"]) == 4
    p.preset([c], "full")
    assert p.clip(c).plain()


def test_a_turned_phone_video_is_shown_upright(media, qapp):
    m = ve.probe(media["turned"])
    assert m.rotate in (90, 270) and (m.width, m.height) == (180, 320)      # (as shown: tall)
    p = ve.Project.new()
    mm = p.add_media(media["turned"])
    assert (p.width, p.height) == (180, 320)                    # (the project takes the upright size)
    p.place(mm.id, p.tracks_of("video")[-1].id, 0)
    img = vcomp.Compositor().render(p, 0.5, 180, 320, best=True)
    # FFmpeg turns it the same way
    raw = subprocess.run([ffmpeg_exe(), "-v", "error", "-ss", "0.5", "-i", media["turned"], "-frames:v", "1", "-f",
                          "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    assert len(raw) == 180 * 320 * 3

    def ff(x, y):
        i = (y * 180 + x) * 3
        return raw[i], raw[i + 1], raw[i + 2]
    for x, y in ((90, 40), (90, 280), (20, 160), (160, 160)):
        assert _is(_px(img, x, y), ff(x, y)), (x, y, _px(img, x, y), ff(x, y))
    assert _is(_px(img, 90, 40), (255, 0, 0)) != _is(_px(img, 90, 280), (255, 0, 0))   # (top and bottom differ)


# ------------------------------------------------------------------ the compositor
def test_compositor_layers_pip_opacity_crop_and_logo(media, qapp):
    p, r, b = _two(media)
    comp = vcomp.Compositor()
    img = comp.render(p, 1.0, 320, 180)
    assert _is(_px(img, 160, 90), (0, 0, 255))                  # (blue covers red)
    p.preset([b], "pip_tr")
    img = comp.render(p, 1.0, 320, 180)
    assert _is(_px(img, 270, 30), (0, 0, 255)) and _is(_px(img, 60, 140), (255, 0, 0))
    assert _is(_px(img, 160, 90), (255, 0, 0))
    p.set_props([b], {"opacity": 0.5})
    mix = _px(img2 := comp.render(p, 1.0, 320, 180), 270, 30)
    assert 90 < mix[0] < 170 and 90 < mix[2] < 170, mix          # (half see-through: red and blue mixed)
    p.reset_motion([b])
    p.set_props([b], {"crop_r": 0.5})
    img = comp.render(p, 1.0, 320, 180)
    assert _is(_px(img, 60, 90), (0, 0, 255)) and _is(_px(img, 260, 90), (255, 0, 0))   # (cropped: red shows)
    # a PNG with transparency on a third track
    logo = p.add_media(media["logo"])
    v3 = p.add_track("video")
    p.place(logo.id, v3.id, 0)
    img = comp.render(p, 1.0, 320, 180)
    assert _is(_px(img, 60, 90), (0, 0, 255))                    # (its clear half: blue below shows)
    assert _is(_px(img, 260, 90), (0, 255, 0))                   # (its solid half)
    # a hidden track isn't painted; a missing file is simply left out
    p.track(v3.id).muted = True
    assert _is(_px(comp.render(p, 1.0, 320, 180), 260, 90), (255, 0, 0))
    p.media[logo.id].path = os.path.join(media["dir"], "gone.png")
    p.track(v3.id).muted = False
    assert _is(_px(comp.render(p, 1.0, 320, 180), 260, 90), (255, 0, 0))
    # an export size of another shape: the frame fitted in, black round it
    wide = comp.render(p, 1.0, 400, 180)
    assert _is(_px(wide, 10, 90), (0, 0, 0)) and _is(_px(wide, 60, 90), (0, 0, 255))
    comp.close()
    assert img2.width() == 320


def test_keyframes_move_the_picture_over_time(media, qapp):
    p, r, b = _two(media)
    p.set_props([b], {"scale": 0.25})
    p.animate([b], "x", True, 0.0)
    p.set_props([b], {"x": -0.35}, at=0.0)
    p.set_props([b], {"x": 0.35}, at=3.0)
    comp = vcomp.Compositor()

    def blue_x(t):
        img = comp.render(p, t, 320, 180)
        xs = [x for x in range(0, 320, 2) if _is(_px(img, x, 90), (0, 0, 255))]
        return sum(xs) / len(xs)
    a, m, z = blue_x(0.0), blue_x(1.5), blue_x(3.0)
    assert abs(a - (160 - 0.35 * 320)) < 6 and abs(m - 160) < 6 and abs(z - (160 + 0.35 * 320)) < 6
    # sequential playback reads forward without seeking back each frame
    t0 = time.time()
    for i in range(50):
        comp.render(p, i / 25, 320, 180)
    assert time.time() - t0 < 20


def test_export_matches_the_preview(media, tmp_path, qapp):
    import av
    p, r, b = _two(media)
    p.preset([b], "pip_br")
    p.set_props([b], {"rotation": 10})
    p.animate([b], "opacity", True, 0.0)
    p.set_props([b], {"opacity": 0.2}, at=3.0)
    assert p.needs_layering()
    cmd, total = ve.export_plan(p, str(tmp_path / "x.mp4"), piped=True)
    assert "pipe:0" in cmd and "rawvideo" in cmd and abs(total - 4) < 1e-6
    seen = []
    out = ve.export(p, str(tmp_path / "pip.mp4"), progress=seen.append, preset="mp4_h264", quality="high")
    assert os.path.exists(out) and seen and seen[-1] == 1.0
    comp = vcomp.Compositor()
    with av.open(out) as c:
        s = c.streams.video[0]
        assert (s.codec_context.width, s.codec_context.height) == (320, 180)
        assert c.streams.audio, "the sound is mixed in as before"
        frames = {}
        for f in c.decode(s):
            frames[round(f.time * 25)] = f.to_ndarray(format="rgb24")
    import numpy as np
    for k in (5, 40, 75):
        ref = comp.render(p, k / 25, 320, 180, best=True)
        ref = ref.convertToFormat(ref.Format.Format_RGB888)
        arr = np.frombuffer(ref.constBits(), np.uint8).reshape(180, ref.bytesPerLine())[:, :960].reshape(180, 320, 3)
        diff = np.abs(arr.astype(int) - frames[k].astype(int)).mean()
        assert diff < 6, (k, diff)
    # a plain timeline still goes the quick way (cut and join, no compositor) – and looks the same
    q = ve.Project.new()
    red = q.add_media(media["red"])
    q.place(red.id, q.tracks_of("video")[-1].id, 0)
    assert not q.needs_layering()
    assert "pipe:0" not in ve.export_plan(q, str(tmp_path / "y.mp4"))[0]
    # the zone and another size work through the compositor too
    out2 = ve.export(p, str(tmp_path / "zone.mp4"), preset="mp4_h264", quality="small", zone=(1.0, 2.0),
                     size=(160, 90))
    with av.open(out2) as c:
        s = c.streams.video[0]
        assert (s.codec_context.width, s.codec_context.height) == (160, 90)
        assert abs(float(c.duration) / 1e6 - 1.0) < 0.15
    # stopping an export leaves nothing behind
    import threading
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        ve.export(p, str(tmp_path / "stopped.mp4"), stop=stop)
    assert not any(n.startswith("stopped") for n in os.listdir(tmp_path))


def test_preview_without_a_picture_cut_list(media, tmp_path):
    p, r, b = _two(media)
    prev = ve.build_preview(p, str(tmp_path / "pv"), picture=False)
    assert not prev.picture and prev.main.endswith("timeline_clock.edl")
    assert "silence" in open(prev.main, encoding="utf-8").read()
    assert not os.path.exists(str(tmp_path / "pv" / "timeline_video.edl"))
    f = ve.mix_filter(prev, {prev.audio[0][0]: 2}, 320, 180, 25)
    assert "[vo]" not in f and f.endswith("[ao]")
    assert ve.mix_filter(ve.Preview(prev.main, [], 4.0, False), {}, 320, 180, 25) == ""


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


def _settle(app, ed):
    for _ in range(3):
        _pump(app, 0.1)
        ed.monitor.wait_idle()
    _pump(app, 0.15)


@pytest.fixture()
def editor(qapp, settings, media):
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1400, 860)
    ed.show()
    _pump(qapp, 0.2)
    ed.import_files([media["red"], media["blue"]])
    assert _until(qapp, lambda: ed.bin.count() == 2)
    p = ed.project
    red = next(m for m in p.media.values() if m.path == media["red"])
    blue = next(m for m in p.media.values() if m.path == media["blue"])
    v2, v1 = p.tracks_of("video")
    ed.place_media([red.id], v1.id, 0)
    ed.place_media([blue.id], v2.id, 0)
    ed.timeline.fit()
    yield ed
    _done(ed)


def _done(ed):
    """Close an editor for good: no auto-save may land in another test's data folder later."""
    ed._autosave_timer.stop()
    ed._preview_timer.stop()
    ed._clear_autosave()
    ed.dirty = False
    ed.monitor.shutdown()
    ed.close()
    ed.deleteLater()


def _blue(ed):
    return next(c for c in ed.project.clips if ed.project.track(c.track).kind == "video" and
                ed.project.media_of(c).path.endswith("blue.mp4"))


def _red(ed):
    return next(c for c in ed.project.clips if ed.project.track(c.track).kind == "video" and
                ed.project.media_of(c).path.endswith("red.mp4"))


def test_monitor_shows_the_layers_and_the_handles_move_resize_turn(qapp, editor, tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    ed = editor
    mon = ed.monitor
    assert mon.comp and mon.stack.currentWidget() is mon.canvas
    b = _blue(ed)
    ed.timeline.set_selection({b.id})
    ed.apply(lambda p: p.preset([b.id], "pip_tr"), "pip")
    pip_x = ed.project.clip(b.id).value("x", 1.0)
    ed.set_playhead(1.0)
    _settle(qapp, ed)
    assert mon.selected == b.id and mon.canvas.img is not None
    cv = mon.canvas
    L = cv.current_layer()
    assert L is not None and L.clip.id == b.id
    img = cv.grab().toImage()
    c = cv.to_view(L.cx, L.cy)
    assert _is(_px(img, c.x() + 12, c.y() + 9), (0, 0, 255), 60)          # (beside the centre mark)
    far = cv.to_view(ed.project.width * 0.15, ed.project.height * 0.8)
    assert _is(_px(img, far.x(), far.y()), (255, 0, 0), 60)
    # drag it 40 screen pixels left and 20 down
    n = len(ed.undo_stack)
    start = QPoint(int(c.x()), int(c.y()))
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, start)
    for i in range(1, 6):
        QTest.mouseMove(cv, start + QPoint(-8 * i, 4 * i))
    _pump(qapp, 0.1)
    assert mon.override is not None                               # (shown while dragging, nothing changed yet)
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, start + QPoint(-40, 20))
    assert len(ed.undo_stack) == n + 1 and mon.override is None
    k = cv._k()
    nb = ed.project.clip(b.id)
    assert abs((nb.value("x", 1.0) - L.clip.value("x", 1.0)) * ed.project.width + 40 / k) < 2 / k + 1
    assert abs((nb.value("y", 1.0) - L.clip.value("y", 1.0)) * ed.project.height - 20 / k) < 2 / k + 1
    _settle(qapp, ed)
    # a corner outwards: bigger
    L = cv.current_layer()
    h = cv._handles(L)
    corner = h["corners"][2]
    centre = h["centre"]
    sc0 = L.clip.value("scale", 1.0)
    pt = QPoint(int(corner.x()), int(corner.y()))
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, pt)
    out = pt + QPoint(int((corner.x() - centre.x()) * 0.5), int((corner.y() - centre.y()) * 0.5))
    QTest.mouseMove(cv, out)
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.NoModifier, out)
    assert 1.35 < ed.project.clip(b.id).value("scale", 1.0) / sc0 < 1.65
    _settle(qapp, ed)
    # the knob: a quarter turn
    L = cv.current_layer()
    h = cv._handles(L)
    knob = QPoint(int(h["knob"].x()), int(h["knob"].y()))
    centre = h["centre"]
    r = ((knob.x() - centre.x()) ** 2 + (knob.y() - centre.y()) ** 2) ** 0.5
    QTest.mousePress(cv, Qt.LeftButton, Qt.NoModifier, knob)
    dest = QPoint(int(centre.x() + r), int(centre.y()))
    QTest.mouseMove(cv, dest)
    QTest.mouseRelease(cv, Qt.LeftButton, Qt.ShiftModifier, dest)
    assert 80 < ed.project.clip(b.id).value("rotation", 1.0) < 100
    # Undo takes the steps back one by one
    ed.undo()
    ed.undo()
    ed.undo()
    assert abs(ed.project.clip(b.id).value("x", 1.0) - pip_x) < 1e-9
    ed.undo()
    assert ed.project.clip(b.id).plain()
    _settle(qapp, ed)
    # clicking the red picture where blue isn't: red's clip is selected
    ed.redo()
    _settle(qapp, ed)
    spot = cv.to_view(ed.project.width * 0.15, ed.project.height * 0.8)
    QTest.mouseClick(cv, Qt.LeftButton, Qt.NoModifier, QPoint(int(spot.x()), int(spot.y())))
    _pump(qapp, 0.1)
    red = _red(ed)                                    # (Phase 88: a linked clip is picked with what it is linked to)
    assert ed.timeline.selected == ed.project.linked({red.id}) and mon.selected == red.id
    d = os.environ.get("UDP_SHOTS")
    if d:
        ed.timeline.set_selection({b.id})
        _settle(qapp, ed)
        ed.grab().save(os.path.join(d, "53_editor.png"))


def test_inspector_values_stopwatch_keyframes_and_presets(qapp, editor):
    ed = editor
    b = _blue(ed)
    ed.timeline.set_selection({b.id})
    ed.set_playhead(1.0)
    _settle(qapp, ed)
    assert ed.props.currentIndex() == 1 and ed.motion_box.isEnabled()
    assert ed.m_spin["scale"].value() == 100 and ed.m_spin["x"].value() == ed.project.width / 2
    n = len(ed.undo_stack)
    ed.m_spin["scale"].setValue(50)                               # (typed / stepped: kept after a pause)
    ed.m_spin["opacity"].setValue(80)
    assert _until(qapp, lambda: len(ed.undo_stack) == n + 1, 3)   # (one Undo step for both)
    c = ed.project.clip(b.id)
    assert c.value("scale", 1) == 0.5 and abs(c.value("opacity", 1) - 0.8) < 1e-9
    # the stopwatch on position: keyframes from now on
    ed.m_watch["position"].click()
    assert ed.project.clip(b.id).animated("x") and ed.project.clip(b.id).animated("y")
    assert ed.m_watch["position"].isChecked() and ed.k_toggle.isChecked()
    ed.set_playhead(3.0)
    assert not ed.k_toggle.isChecked()
    ed.m_spin["x"].setValue(ed.project.width * 0.8)
    assert _until(qapp, lambda: len(ed.project.clip(b.id).keys["x"]) == 2, 3)
    c = ed.project.clip(b.id)
    assert c.key_times() == [1.0, 3.0] and abs(c.value("x", 3.0) - 0.3) < 1e-6 and c.value("x", 1.0) == 0.0
    assert ed.k_toggle.isChecked() and ed.k_prev.isEnabled() and not ed.k_next.isEnabled()
    ed.k_prev.click()
    assert abs(ed.playhead - 1.0) < 1e-6 and abs(ed.m_spin["x"].value() - ed.project.width / 2) < 1
    ed.k_next.click()
    assert abs(ed.playhead - 3.0) < 1e-6
    ed.set_playhead(2.0)
    ed.k_toggle.click()                                           # (a keyframe at 2 s for x and y)
    assert ed.project.clip(b.id).key_times() == [1.0, 2.0, 3.0]
    ed.k_toggle.click()
    assert ed.project.clip(b.id).key_times() == [1.0, 3.0]
    i = ed.m_ease.findData("smooth")
    ed.m_ease.setCurrentIndex(i)
    ed.m_ease.activated.emit(i)
    assert all(k[2] == "smooth" for k in ed.project.clip(b.id).keys["x"])
    # quick motion from the menu; Reset; a sound clip selected: nothing to move
    act = next(a for a in ed._preset_menu().actions() if a.text().startswith("Picture in picture – bottom left"))
    act.trigger()
    c = ed.project.clip(b.id)
    assert not c.animated("x") and c.value("x", 2.0) < 0 and c.value("y", 2.0) > 0
    i = ed.m_fit.findData("stretch")
    ed.m_fit.setCurrentIndex(i)
    ed.m_fit.activated.emit(i)
    assert ed.project.clip(b.id).fit == "stretch"
    next(w for w in ed.motion_box.findChildren(type(ed.export_b)) if w.text() == "Reset").click()
    assert ed.project.clip(b.id).plain()
    snd = next(cl for cl in ed.project.clips if ed.project.track(cl.track).kind == "audio")
    ed.timeline.set_selection({snd.id})
    assert not ed.motion_box.isEnabled() and ed.monitor.selected == ""
    # the timeline marks the keyframes
    ed.timeline.set_selection({b.id})
    ed.apply(lambda p: p.preset([b.id], "zoom_in"), "zoom")
    assert ed.project.clip(b.id).key_times() == [0.0, 4.0]
    ed.timeline.viewport().grab()


def test_playing_paints_the_layers_and_without_pyav_mpv_shows_the_picture(qapp, editor, settings, monkeypatch):
    ed = editor
    ed.set_playhead(0.0)
    _settle(qapp, ed)
    before = ed.monitor.rendered
    ed.toggle_play()
    assert _until(qapp, lambda: ed.playhead > 0.5, 15)
    assert ed.monitor.rendered > before + 3
    ed.toggle_play()
    # the guides and the quality choice
    ed.guides_b.click()
    assert ed.monitor.canvas.guides
    ed.quality_c.setCurrentIndex(2)
    ed.quality_c.activated.emit(2)
    _settle(qapp, ed)
    assert ed.monitor.canvas.img.width() <= ed.monitor.canvas.frame_rect().width() * 0.3 + 2
    # without the compositor: the old way (mpv's own window, the top track)
    monkeypatch.setenv("UDP_NO_COMPOSITOR", "1")
    from udp.gui.video_editor import EditorTab
    ed2 = EditorTab(settings)
    try:
        assert not ed2.monitor.comp and not hasattr(ed2, "guides_b")
        ed2.import_files([ve.Project.from_dict(ed.project.to_dict()).media_of(_red(ed)).path])
        assert _until(qapp, lambda: ed2.bin.count() == 1)
        m = next(iter(ed2.project.media.values()))
        ed2.place_media([m.id], None, None)
        assert _until(qapp, lambda: ed2.monitor._prev is not None, 20)
        assert ed2.monitor._prev.picture and ed2.monitor.stack.currentWidget() is not ed2.monitor.canvas
    finally:
        _done(ed2)


def test_copied_clips_keep_their_motion_and_paste_motion(media, qapp, editor):
    ed = editor
    b = _blue(ed)
    r = _red(ed)
    ed.timeline.set_selection({b.id})
    ed.apply(lambda p: p.preset([b.id], "pip_bl"), "pip")
    ed.apply(lambda p: p.preset([b.id], "fade_in"), "fade")
    ed.copy_clips()
    motion = ed._clipboard_motion()
    assert motion is not None and motion["props"]["scale"] < 1
    ed.set_playhead(5.0)
    ed.paste_clips()
    pasted = ed.project.clip(next(iter(ed.timeline.selected)))
    assert pasted.props == ed.project.clip(b.id).props and pasted.keys == ed.project.clip(b.id).keys
    assert abs(pasted.value("opacity", pasted.start) - 0.0) < 1e-9
    # Paste motion onto red (which starts elsewhere in its file): the fade starts at red's own start
    ed.apply(lambda p: p.trim(r.id, "in", 1.0), "trim")
    ed.apply(lambda p: p.paste_motion([r.id], motion), "motion")
    rr = ed.project.clip(r.id)
    assert rr.props == ed.project.clip(b.id).props
    assert rr.value("opacity", rr.start) == 0.0 and abs(rr.value("opacity", rr.start + 1.0) - 1.0) < 1e-9
    otio = ve.to_otio(ed.project)
    metas = [ch["metadata"]["udp"] for tr in otio["tracks"]["children"] for ch in tr["children"]
             if ch["OTIO_SCHEMA"] == "Clip.2"]
    assert any(m.get("keys") for m in metas)
