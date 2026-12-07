"""Phase 85 – Quick edit, the one-click front door of Video & Audio: the engines checked on pictures and sounds made
for the test (auto colour mends a cast and a dim picture and leaves a good one alone, the stabiliser takes the shake
out and leaves a tripod shot alone, the handheld sway, the clear-voice chain lowers the noise between words), the
whole quick edit, and the screen driven like a user (Make my video, the preview, Save, Fine-tune in the Editor)."""
import math
import os
import subprocess
import time

import pytest

from udp import vcomp, vquick, vsmart
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")


# ------------------------------------------------------------------ test pictures and videos
def _scene(w=960, h=540, seed=3):
    """A made-up but photo-like scene: sky gradient, a grey wall, a white sheet, skin, leaves, shadows, texture."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.zeros((h, w, 3), np.float32)
    img[:] = np.stack([0.45 + 0.2 * y / h, 0.6 + 0.15 * y / h, 0.85 - 0.1 * y / h], -1)          # sky
    ground = y > h * 0.45
    img[ground] = [0.42, 0.40, 0.38]                                                                 # grey wall
    img[(y > h * 0.55) & (x > w * 0.1) & (x < w * 0.3)] = [0.93, 0.93, 0.92]                         # white sheet
    img[(y > h * 0.5) & (x > w * 0.45) & (x < w * 0.6)] = [0.78, 0.56, 0.45]                         # skin
    img[(y > h * 0.6) & (x > w * 0.7)] = [0.18, 0.42, 0.16]                                         # leaves
    img[(y > h * 0.85)] *= 0.35                                                                      # shadow
    tex = cv2.GaussianBlur(rng.normal(0, 1, (h, w)).astype(np.float32), (0, 0), 2.0)
    img *= (1 + 0.08 * tex)[..., None]
    for _i in range(60):                                                                             # details
        cx, cy, r = rng.integers(0, w), rng.integers(0, h), rng.integers(4, 18)
        cv2.circle(img, (int(cx), int(cy)), int(r), tuple(float(v) for v in rng.uniform(0.1, 0.9, 3)), -1)
    return (np.clip(img, 0, 1) * 255).astype(np.uint8)


def _cast(img, kind):
    x = img.astype(np.float32) / 255
    if kind == "warm_dull":
        x = 0.08 + x * np.array([1.0, 0.9, 0.7]) * 0.72
    elif kind == "dark_cool":
        x = x * np.array([0.78, 0.92, 1.0]) * 0.55
    return (np.clip(x, 0, 1) * 255).astype(np.uint8)


def _write(path, frames, fps=25, audio=None):
    h, w = frames[0].shape[:2]
    cmd = [ffmpeg_exe(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
           "-i", "-"]
    if audio:
        cmd += ["-f", "lavfi", "-i", audio, "-shortest", "-c:a", "aac"]
    cmd += ["-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(path)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for f in frames:
        p.stdin.write(np.ascontiguousarray(f).tobytes())
    p.stdin.close()
    assert p.wait() == 0
    return str(path)


SPEECH = ("aevalsrc='if(lt(mod(t,2.5),1.6), 0.35*sin(2*PI*180*t)*(0.6+0.4*sin(2*PI*4*t)), 0)"
          "+0.03*(random(0)-0.5)':s=48000:d={d}")


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m85")
    big = _scene(800, 450)
    shake, still = [], []
    for i in range(100):                                   # 4 s at 25 fps: a hand's shake on a slow pan
        t = i / 25
        dx = 40 + 20 * math.sin(2 * math.pi * 0.15 * t) + 5 * math.sin(2 * math.pi * 7.3 * t) + \
            4 * math.sin(2 * math.pi * 4.1 * t + 1)
        dy = 25 + 4 * math.sin(2 * math.pi * 6.7 * t) + 3 * math.sin(2 * math.pi * 3.9 * t + 2)
        shake.append(big[int(round(dy)):int(round(dy)) + 360, int(round(dx)):int(round(dx)) + 640])
        f = big[25:385, 40:680].copy()                       # a tripod shot with something moving in it
        cv2.rectangle(f, (20 + i * 5, 150), (90 + i * 5, 220), (220, 40, 40), -1)
        still.append(f)
    talk = [_cast(big[25:385, 40:680], "warm_dull")] * 125
    return {"shaky": _write(d / "shaky.mp4", shake), "still": _write(d / "still.mp4", still),
            "talk": _write(d / "talk.mp4", talk, audio=SPEECH.format(d=5)),
            "music": _tone(d / "music.wav"), "dir": str(d)}


def _tone(path):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=12",
                    str(path)], check=True)
    return str(path)


def _jitter(path):
    """How much the picture shakes (phase correlation against the first frame, second differences)."""
    ref, pos = None, []
    for _t, img in vsmart._frames(path, 0, 100, 320, "gray"):
        f = img.astype(np.float32)
        ref = f if ref is None else ref
        (dx, dy), _r = cv2.phaseCorrelate(ref, f)
        pos.append((dx, dy))
    a = np.array(pos)
    return float(np.mean(np.hypot(*np.diff(a, 2, axis=0).T)))


# ------------------------------------------------------------------ auto colour
def _err(a, b):
    return float(np.abs(a.astype(float) - b.astype(float)).mean())


def _graded(img, grade):
    px = img.reshape(-1, 3).astype(np.float32) / 255
    return (vquick._apply_np(px, grade).reshape(img.shape) * 255).astype(np.uint8)


@pytest.mark.parametrize("kind", ["warm_dull", "dark_cool"])
def test_auto_colour_mends_a_cast_and_a_dim_picture(kind):
    good = _scene()
    bad = _cast(good, kind)
    g = vquick.grade_for([bad])
    fixed = _graded(bad, g)
    assert _err(fixed, good) < 0.7 * _err(bad, good), (g, _err(bad, good), _err(fixed, good))
    rep = vquick.colour_report([bad], g)
    assert rep["clip_after"] <= rep["clip_before"] + 0.011


def test_auto_colour_leaves_a_good_picture_alone():
    good = _scene()
    g = vquick.grade_for([good])
    assert _err(_graded(good, g), good) < 4.0, g


def test_the_grade_is_an_ordinary_editable_grade():
    from udp import vgrade
    g = vquick.grade_for([_cast(_scene(), "warm_dull")])
    assert g and set(g) <= set(vgrade.DEFAULTS)                  # (the Colour panel shows every value)


# ------------------------------------------------------------------ steady
def test_the_stabiliser_takes_the_shake_out(media, tmp_path):
    out = str(tmp_path / "steady.mp4")
    info = vquick.steady(media["shaky"], out, "Gentle")               # (Phase 90: vid.stab; old names still work)
    assert not info.get("skipped") and info["frames"] == 100 and info["mode"] == "Remove tremble"
    assert 1.0 <= info["zoom"] < 1.12 and vquick.steady_info(out)["zoom"] == info["zoom"]
    before, after = _jitter(media["shaky"]), _jitter(out)
    assert after < 0.35 * before, (before, after)


def test_a_tripod_shot_is_left_as_it_is(media, tmp_path):
    out = str(tmp_path / "still_steady.mp4")
    info = vquick.steady(media["still"], out, "Smooth motion")
    assert info["skipped"] and not os.path.exists(out)


# ------------------------------------------------------------------ handheld feel and clear voice
@pytest.mark.parametrize("style", list(vquick.HANDHELD))
def test_handheld_sway_stays_gentle(style):
    k = vquick.handheld_keys(2.0, 6.0, style, seed=5)
    spec = vquick.HANDHELD[style]
    for name in ("x", "y", "rotation"):
        vals = [v for _t, v, _e in k[name]]
        lim = spec["turn"] if name == "rotation" else spec["move"]
        assert max(abs(v) for v in vals) <= lim + 1e-9 and np.std(vals) > lim * 0.15
        assert k[name][0][0] == pytest.approx(2.0) and k[name][-1][0] == pytest.approx(8.0)
    assert 1.0 < k["scale"] < 1.12
    assert "x" not in vquick.handheld_keys(0, 3, style, x=False)


def test_clear_voice_lowers_the_noise_between_words(media):
    from udp import vaudio
    audio = vsmart.read_sound(media["talk"], 0, 5)
    fx = vquick.voice_fx(audio)
    assert any(e["type"] == "gate" for e in fx)
    chain = vaudio.chain(vaudio.clean_fx(fx), 48000)

    def levels(af):
        raw = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", media["talk"], "-vn", "-ac", "1", "-ar", "48000"]
                             + (["-af", af] if af else []) + ["-f", "f32le", "-"], capture_output=True).stdout
        a = np.frombuffer(raw, np.float32)
        t = np.arange(len(a)) / 48000
        gap = (np.mod(t, 2.5) > 1.7) & (np.mod(t, 2.5) < 2.45)
        talk = (np.mod(t, 2.5) > 0.2) & (np.mod(t, 2.5) < 1.4)

        def db(x):
            return 20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)
        return db(a[talk]), db(a[gap])
    s0, n0 = levels("")
    s1, n1 = levels(chain)
    assert (s1 - n1) > (s0 - n0) + 3                 # (the words stand further above the noise …)
    assert n1 < n0 - 6                               # (… and the pauses are clearly quieter)


# ------------------------------------------------------------------ the whole quick edit
def test_a_youtube_quick_edit(media):
    r = vquick.build([media["talk"], media["shaky"]], "youtube",
                     {"colour": True, "steady": "Gentle", "voice": True, "loud": True, "cut": True})
    p = r["project"]
    vids = [c for c in p.clips if p.track(c.track).kind == "video"]
    snds = [c for c in p.clips if p.track(c.track).kind == "audio"]
    assert any(p.media_of(c).name.endswith("(steady)") for c in vids)          # (the shaky one, steadied)
    assert all(c.grade for c in vids) and all(c.afx for c in snds)
    assert r["loudness"] == -14.0 and (p.width, p.height) == (640, 360)
    assert any(x.startswith("Pauses cut") for x in r["report"])
    assert p.duration() < 9.0                                                   # (the pauses are gone)


def test_a_short_with_music_and_handheld_feel(media, monkeypatch):
    def no_model(*_a, **_k):
        raise vsmart.SmartError("Couldn't download the speech model: no connection")
    monkeypatch.setattr(vsmart, "have_model", lambda *_a: False)
    monkeypatch.setattr(vsmart, "get_model", no_model)
    r = vquick.build([media["talk"]], "short",
                     {"colour": True, "voice": True, "cut": True, "captions": "Bengali", "tall": True,
                      "music": True, "handheld": "Breathing"}, {"music": media["music"]})
    p = r["project"]
    assert (p.width, p.height) == (1080, 1920)
    assert any("Captions couldn't be made" in n for n in r["notes"])            # (said – and the rest still done)
    assert "A 9:16 frame following the speaker" in r["report"]
    music = [c for c in p.clips if p.media_of(c).path == media["music"]]
    assert music and all(c.gain_db == -6.0 for c in music) and any(c.vol_keys for c in music)
    assert abs(sum(c.dur for c in music) - p.duration()) < 0.1                 # (to the very end, no further)
    v = next(c for c in p.clips if p.track(c.track).kind == "video")
    assert {"x", "y", "rotation"} <= set(v.keys) and v.props.get("scale", 1) > 1.0


def test_no_video_is_said_plainly(media):
    with pytest.raises(vquick.QuickError):
        vquick.build([media["music"]], "youtube", {"colour": True})


# ------------------------------------------------------------------ the screen
@pytest.fixture()
def quick(qapp_85, settings):
    from udp.gui.quick_edit import QuickEditTab
    q = QuickEditTab(settings)
    q.resize(1300, 850)
    q.show()
    yield q
    q.close()


@pytest.fixture(scope="module")
def qapp_85():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def _until(app, cond, secs=120):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.03)
    return cond()


def test_the_purpose_ticks_the_right_steps(qapp_85, quick):
    q = quick
    q.choose_purpose("short")
    assert set(q.steps()) == {"colour", "steady", "voice", "loud", "cut", "captions", "tall"}
    q.choose_purpose("look")
    assert set(q.steps()) == {"colour", "steady", "voice", "loud"}
    q.rows["handheld"].tick.setChecked(True)
    q.rows["handheld"].choice.setCurrentText("Action")
    assert q.steps()["handheld"] == "Action" and not q.make_b.isEnabled()      # (no video yet)


def test_make_save_and_fine_tune(qapp_85, quick, media, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    q = quick
    q.add_files([media["talk"]])
    q.choose_purpose("youtube")
    q.rows["steady"].tick.setChecked(False)
    assert q.make_b.isEnabled()
    q.make_b.click()
    assert _until(qapp_85, lambda: q.result is not None and not q._busy)
    assert "Colour and light evened out" in q.done_list.text() and q.save_b.isEnabled()
    assert _until(qapp_85, lambda: q.compare.after is not None and q.compare.before is not None, 30)
    assert not q.compare.side_by_side()
    out = str(tmp_path / "result.mp4")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (out, "")))
    q.save_b.click()
    assert _until(qapp_85, lambda: not q._busy and os.path.exists(out), 240)
    assert q.status.text().startswith("✓ Saved") and q.open_b.isVisible()
    got = []
    q.fine_tune.connect(got.append)
    q.edit_b.click()
    from udp import vedit as ve
    assert got and isinstance(got[0][0], ve.Project) and got[0][0].clips
    q.rows["cut"].tick.setChecked(False)                                     # (a change: the result is out of date)
    assert q.result is None and not q.save_b.isEnabled()


def test_saving_over_the_original_is_refused(qapp_85, quick, media, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    q = quick
    q.add_files([media["talk"]])
    q.choose_purpose("look")
    for k in ("steady", "voice", "loud"):
        q.rows[k].tick.setChecked(False)
    q.make_b.click()
    assert _until(qapp_85, lambda: q.result is not None and not q._busy)
    said = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (media["talk"], "")))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: said.append(a[2]) or 0))
    q.save_b.click()
    assert said and "write over your original" in said[0] and not q._busy


def test_the_video_page_opens_the_result_in_the_editor(qapp_85, settings, media, monkeypatch):
    from udp import vedit as ve
    from udp.gui.video_editor import VideoPage
    from PySide6.QtWidgets import QWidget
    page = VideoPage(QWidget(), settings)
    try:
        assert page.tabs.tabText(0) == "Quick edit" and page.tabs.currentWidget() is page.quick
        r = vquick.build([media["talk"]], "look", {"colour": True})
        page.open_in_editor([r["project"].copy()])
        ed = page.editor
        assert page.editor_shown() and ed.project.clips and ed.dirty
        assert all(c.grade for c in ed.project.clips if ed.project.track(c.track).kind == "video")
        ed.dirty = False
        assert isinstance(ed.project, ve.Project)
    finally:
        page.editor.dirty = False
        page.editor._clear_autosave()
        page.editor.monitor.shutdown()
        page.close()
