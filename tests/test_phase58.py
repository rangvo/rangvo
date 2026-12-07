"""Phase 58: speed for the video editor – proxy clips (made once, used by the monitor, never by the export), the
render cache (heavy parts painted once into files named by what is in them), graphics-card decoding (tried, else the
processor) and optical-flow slow motion – the model, the compositor, the export and the screen."""
import os
import subprocess
import time

import numpy as np
import pytest

from udp import vcache
from udp import vcomp
from udp import vedit as ve
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


def _ff(*args):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m58")
    _ff("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=4", "-f", "lavfi", "-i", "sine=f=440:d=4",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "big.mp4"))
    _ff("-display_rotation", "90", "-i", str(d / "big.mp4"), "-c", "copy", str(d / "phone.mp4"))
    # a white square moving 10 px a frame (10 frames a second) on black
    _ff("-f", "lavfi", "-i", "color=c=black:s=320x180:r=10:d=3", "-f", "lavfi", "-i", "color=c=white:s=40x40:r=10:d=3",
        "-filter_complex", "[0][1]overlay=x='20+t*100':y=70", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "1",
        str(d / "mover.mp4"))
    return {k: str(d / f"{k}.mp4") for k in ("big", "phone", "mover")} | {"dir": str(d)}


@pytest.fixture(autouse=True)
def base(tmp_path):
    old = vcache.BASE, vcache.HW
    vcache.BASE = str(tmp_path / "vbase")
    vcache._have.clear()
    yield vcache.BASE
    vcache.BASE, vcache.HW = old
    vcache._have.clear()


def _arr(img):
    return vcache.qimage_array(img)[..., :3].astype(int)


def _proj(path, **kw):
    p = ve.Project.new()
    m = p.add_media(path)
    c = p.place(m.id, p.tracks_of("video")[-1].id, 0, **kw)[0]
    return p, m, c


# ------------------------------------------------------------------ proxies
def test_proxies_are_made_once_used_by_the_monitor_and_never_by_the_export(qapp_light, media):
    p, m, c = _proj(media["big"])
    assert vcache.needs_proxy(m, 540) and not vcache.needs_proxy(m, 720)
    assert vcache.proxy_target(m, 540) == (960, 540)
    seen = []
    path = vcache.make_proxy(m, 540, seen.append)
    assert os.path.exists(path) and vcache.have_proxy(m.path, 540) == path and seen and seen[-1] > 0.9
    assert vcache.make_proxy(m, 540) == path                         # (made once)
    import av
    with av.open(path) as c2:
        s = c2.streams.video[0]
        assert (s.width, s.height) == (960, 540) and not c2.streams.audio
        assert abs(float(s.duration * s.time_base) - 4.0) < 0.2 if s.duration else True
    mon, exp = vcomp.Compositor(preview=True), vcomp.Compositor()
    a, b = mon.render(p, 1.5, 640, 360), exp.render(p, 1.5, 640, 360)
    assert [k[0] for k in mon.sources] == [path]                      # (the monitor read the proxy)
    assert [k[0] for k in exp.sources] == [m.path]                    # (the export the original)
    assert np.abs(_arr(a) - _arr(b)).mean() < 12                      # (the same picture, a little softer)
    p.proxy_on = False
    mon2 = vcomp.Compositor(preview=True)
    mon2.render(p, 1.5, 640, 360)
    assert [k[0] for k in mon2.sources] == [m.path]
    # a phone video: the proxy keeps the file's stored picture and the editor turns it, as the original
    q, pm, _pc = _proj(media["phone"])
    q.width, q.height = 720, 1280
    assert pm.rotate and vcache.proxy_target(pm, 360) == (640, 360)
    vcache.make_proxy(pm, 360)
    q.proxy_height = 360
    a, b = vcomp.Compositor(preview=True).render(q, 1.0, 180, 320), vcomp.Compositor().render(q, 1.0, 180, 320)
    assert np.abs(_arr(a) - _arr(b)).mean() < 14
    # a changed file needs a new proxy; deleting
    assert vcache.delete_proxy(m.path) == 1 and vcache.have_proxy(m.path, 540) is None
    stop = __import__("threading").Event()
    stop.set()
    with pytest.raises(vcache.Stopped):
        vcache.make_proxy(m, 360, None, stop)
    assert not any(f.endswith(".part.mp4") for f in os.listdir(vcache.proxy_dir()))


# ------------------------------------------------------------------ the render cache
def test_render_cache_parts_their_fingerprints_and_the_monitor(qapp_light, media):
    p, m, c = _proj(media["big"])
    p.width, p.height = 1280, 720
    assert not vcache.heavy(p, 0)                                     # (one plain clip: nothing to render)
    p.set_grade([c], {"saturation": 0.0})
    assert vcache.segments(p) == [0, 1] and vcache.heavy(p, 0) and vcache.heavy(p, 1)
    k0 = vcache.seg_key(p, 0)
    q = p.copy()
    q.set_gain([c], -6.0)                                             # (sound only: the same picture)
    snd = next(x for x in q.clips if x.id != c)
    q.set_afx([snd.id], [{"type": "gain", "db": 3}])
    assert vcache.seg_key(q, 0) == k0
    q.set_grade([c], {"saturation": 0.5})
    assert vcache.seg_key(q, 0) != k0 and vcache.seg_key(q, 1) != vcache.seg_key(p, 1)
    q2 = p.copy()
    q2.move({c}, 2.0)                                                 # (a moved clip: part 0 shows something else)
    assert vcache.seg_key(q2, 0) != k0
    seen = []
    assert vcache.render_segments(p, vcache.segments(p), progress=lambda d, t: seen.append((d, t))) == 2
    assert seen[-1] == (2.0, 2) and vcache.cached(p, 0) and vcache.cached(p, 1)
    assert vcache.render_segments(p, vcache.segments(p)) == 0       # (already there)
    import av
    with av.open(vcache.cached(p, 0)) as f:
        s = f.streams.video[0]
        assert (s.width, s.height) == vcache.cache_size(p) == (1280, 720) and s.frames in (0, 50)
    mon = vcomp.Compositor(preview=True)
    live = vcomp.Compositor()
    for t in (0.3, 1.97, 2.5, 3.9):
        a, b = mon.render(p, t, 640, 360), live.render(p, t, 640, 360)
        assert np.abs(_arr(a) - _arr(b)).mean() < 8, t
    assert mon.cache_hits == 4
    p.render_cache = False
    mon.render(p, 1.0, 640, 360)
    assert mon.cache_hits == 4
    # parts and frames at 29.97 fps; the last part is cut at the timeline's end
    r = ve.Project.new()
    r.fps = 30000 / 1001
    assert vcache.seg_frames(r.fps) == 60 and vcache.seg_of(r, 2.0) == 0 and vcache.seg_of(r, 2.03) == 1
    assert vcache.seg_span(p, 1)[3] == 50 and vcache.seg_span(p, 2)[3] == 0
    # the cache keeps itself under its limit (the oldest first)
    files = sorted(os.listdir(vcache.render_dir()))
    old = os.path.join(vcache.render_dir(), files[0])
    os.utime(old, (1, 1))
    keep = os.path.getsize(os.path.join(vcache.render_dir(), files[1]))
    assert vcache.trim_cache(keep + 10) > 0 and not os.path.exists(old)
    assert vcache.clear_folder(vcache.render_dir()) > 0 and not vcache.cached(p, 1)


def test_stopping_a_render_leaves_nothing_half_made(qapp_light, media):
    import threading
    p, m, c = _proj(media["big"])
    p.set_grade([c], {"exposure": 0.5})
    stop = threading.Event()

    def prog(done, _total):
        if done > 0.3:
            stop.set()
    with pytest.raises(vcache.Stopped):
        vcache.render_segments(p, [0, 1], stop, prog)
    left = os.listdir(vcache.render_dir())
    assert not any(f.endswith(".part.mp4") for f in left) and not vcache.cached(p, 0)


# ------------------------------------------------------------------ optical flow
def _square_cols(img, level=128):
    x = _arr(img).mean(axis=2)
    cols = np.where(x.max(axis=0) > level)[0]
    return int(cols.min()), int(cols.max())


def test_optical_flow_makes_new_frames(qapp_light, media, tmp_path):
    if not vcache.flow_available():
        pytest.skip("needs OpenCV")
    p, m, c = _proj(media["mover"])
    p.width, p.height, p.fps = 320, 180, 25
    p.set_speed([c], speed=0.25)
    assert p.clip(c).dur == pytest.approx(12.0)
    comp = vcomp.Compositor()
    # file time 0.04 – 0.4 of the way from the frame at 0.0 (square at x 20) to the one at 0.1 (x 30)
    rep = _square_cols(comp.render(p, 0.16, 320, 180, best=True))
    assert rep == (20, 59)                                            # (repeat: the earlier frame)
    p.set_speed([c], blend=True)
    lo, hi = _square_cols(vcomp.Compositor().render(p, 0.16, 320, 180, best=True), 60)
    assert (lo, hi) == (20, 69)                                       # (blend: two faint squares)
    p.set_speed([c], blend=False, flow=True)
    assert p.clip(c).flow and p.needs_layering()
    lo, hi = _square_cols(vcomp.Compositor().render(p, 0.16, 320, 180, best=True))
    assert abs(lo - 24) <= 2 and abs(hi - 63) <= 2                    # (flow: one square, 0.4 of the way)
    # the export paints the same frames
    out = str(tmp_path / "flow.mp4")
    ve.export(p, out, preset="mp4_h264", quality="high", zone=(0.0, 1.0))
    import av
    with av.open(out) as f:
        frames = [fr.to_ndarray(format="rgb24") for fr in f.decode(video=0)]
    x = frames[4].mean(axis=2)                                        # (frame 4 of 25 fps = 0.16 s)
    cols = np.where(x.max(axis=0) > 128)[0]
    assert abs(cols.min() - 24) <= 3 and abs(cols.max() - 63) <= 3
    # flow is only for pictures; the clip's sound keeps nothing of it
    snd = [x for x in p.clips if x.id != c]
    assert all(not x.flow for x in snd)


# ------------------------------------------------------------------ graphics card
def test_graphics_card_decoding_is_tried_and_falls_back(qapp_light, media):
    types = vcache.hw_types()
    assert all(t in vcache.HW_PREFERRED for t in types)
    found = vcache.hw_probe()
    assert found == "" or found in types
    for hw in (types[:1] or ["cuda"]) + ["no-such-device"]:
        vcache.HW = hw                                               # (whatever happens, the picture is decoded)
        v = vcomp._Video(media["big"])
        try:
            assert v.image(1.0, 160, 90, 0, False) is not None
        finally:
            v.close()
    vcache.HW = ""


def test_projects_keep_the_speed_settings(media, tmp_path):
    p, m, c = _proj(media["mover"])
    p.proxy_on, p.proxy_height, p.proxy_auto, p.render_cache = False, 360, True, False
    p.set_speed([c], speed=0.5, flow=True)
    path = ve.save(p, str(tmp_path / "s.udpvideo"))
    q = ve.load(path)
    assert q.to_dict() == p.to_dict() and q.to_dict()["version"] >= 6 and q.clip(c).flow
    d = p.to_dict()
    for k in ("proxy_on", "proxy_height", "proxy_auto", "render_cache"):
        d.pop(k)
    d["clips"][0].pop("flow")
    old = ve.Project.from_dict(d)
    assert old.proxy_on and old.proxy_height == 540 and not old.proxy_auto and old.render_cache
    d["proxy_height"] = 999
    assert ve.Project.from_dict(d).proxy_height == 540
    q.split(1.0, [c])
    assert all(x.flow for x in q.clips if q.track(x.track).kind == "video")
    assert any(ch["metadata"]["udp"].get("flow") for tr in ve.to_otio(p)["tracks"]["children"]
               for ch in tr["children"] if ch["OTIO_SCHEMA"] == "Clip.2")


# ------------------------------------------------------------------ the screen
@pytest.fixture(scope="module")
def qapp_light():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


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


@pytest.fixture()
def editor(qapp_light, settings, media):
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1400, 900)
    ed.show()
    _pump(qapp_light, 0.2)
    yield ed
    ed._auto_timer.stop()
    ed.stop_render()
    ed._proxy_stop.set()
    ed._autosave_timer.stop()
    ed._preview_timer.stop()
    ed._clear_autosave()
    ed.dirty = False
    ed.monitor.shutdown()
    ed.close()
    ed.deleteLater()


def test_the_screen(qapp_light, editor, media):
    from udp.gui.video_editor import cache_dir
    ed = editor
    app = qapp_light
    assert vcache.BASE == cache_dir()
    ed.import_files([media["big"]])
    assert _until(app, lambda: ed.project.media)
    m = next(iter(ed.project.media.values()))
    ed.place_media([m.id], None, 0.0)
    v = next(c for c in ed.project.clips if ed.project.track(c.track).kind == "video")
    # the project panel's Smooth playback box
    ed.timeline.set_selection(set())
    _pump(app, 0.1)
    assert ed.props.currentIndex() == 0 and ed.pb_proxy.isChecked() and ed.pb_cache.isChecked()
    assert "1 big videos" in ed.pb_proxy_l.text() or "of 1" in ed.pb_proxy_l.text()
    ed.pb_size.setCurrentIndex(ed.pb_size.findData(360))
    ed.pb_size.activated.emit(ed.pb_size.currentIndex())
    assert ed.project.proxy_height == 360
    ed.pb_auto.setChecked(True)
    assert ed.project.proxy_auto
    # a proxy from the bin
    assert ed.make_proxies([m.id], force=True) == 1
    assert _until(app, lambda: not ed._proxy_now and not ed._proxy_q and "proxy ✓" in ed.bin.item(0).text(), 60), \
        ed.bin.item(0).text()
    assert vcache.have_proxy(m.path, 360) and "1 of 1" in ed.pb_proxy_l.text()
    ed.delete_proxy([m.id])
    assert "proxy ✓" not in ed.bin.item(0).text()
    # optical flow from the Speed box
    ed.timeline.set_selection({v.id})
    _pump(app, 0.1)
    ed.s_speed.setValue(50)
    ed.s_frames.setCurrentIndex(ed.s_frames.findData("flow"))
    ed.s_frames.activated.emit(ed.s_frames.currentIndex())
    assert ed.project.clip(v.id).flow and ed.project.clip(v.id).speed == 0.5
    # render the zone: the heavy parts go into the cache, the ruler turns green
    ed.apply(lambda p: setattr(p, "zone", [0.0, 2.0]), "zone")
    p = ed.project
    assert vcache.heavy(p, 0) and not vcache.cached(p, 0)
    ed.timeline.viewport().repaint()
    assert ed.timeline._seg_state.get(0) == "todo"
    ed.render_parts("zone")
    assert ed._render_job is not None
    assert _until(app, lambda: ed._render_job is None, 120)
    assert vcache.cached(ed.project, 0) and not vcache.cached(ed.project, 1)
    ed.timeline.viewport().repaint()
    assert ed.timeline._seg_state.get(0) == "done"
    assert "Rendered 1 part" in ed.status.text()
    d = os.environ.get("UDP_SHOTS")
    if d:
        os.makedirs(d, exist_ok=True)
        ed.timeline.set_selection(set())
        _pump(app, 0.2)
        ed.grab().save(os.path.join(d, "58_editor.png"))
    ed.render_parts("zone")
    assert ed._render_job is None and "Nothing here needs rendering" in ed.status.text()
    ed.clear_render_cache()
    assert not vcache.cached(ed.project, 0) and "cleared" in ed.status.text()
    # stopping a render
    ed.render_parts("all")
    ed.stop_render()
    assert ed._render_job is None
    # rendering by itself while idle
    ed.pb_autorender.setChecked(True)
    assert ed.s.editor_auto_render and ed._auto_timer.isActive()
    ed._auto_render()
    assert _until(app, lambda: ed._render_job is None and vcache.cached(ed.project, 0), 120)
    ed.pb_autorender.setChecked(False)
    # the graphics card (none in the test workspace: the processor decodes, and says so)
    ed.pb_gpu.setChecked(True)
    assert _until(app, lambda: "Trying" not in ed.pb_gpu_l.text(), 30)
    assert "Graphics card decoding" in ed.pb_gpu_l.text() and ed.s.editor_gpu_decode
    ed.pb_gpu.setChecked(False)
    assert vcache.HW == "" and not ed.s.editor_gpu_decode
