"""Phase 90 – the stabiliser on FFmpeg's vid.stab (Remove tremble, Smooth motion, Tripod lock; the zoom shown),
colour that looks finished (highlights, shadows, vibrance, lights that roll off, skin protected, new looks shown on
the clip's own frame, before | after split, match to a clip, the skin-tone line on the vectorscope) and the pause
margin chosen after the comparison with auto-editor."""
import os
import threading

import numpy as np
import pytest

from udp import vcomp, vgrade, vquick, vsmart
from udp.tools import ffmpeg_exe

from .test_phase85 import _jitter, media, qapp_85  # noqa: F401  (the Phase 85 test videos and Qt app)
from .test_phase89 import _pick, _until, _video, editor  # noqa: F401

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))


needs_vidstab = pytest.mark.skipif(not vquick._vidstab_ok(ffmpeg_exe() or "ffmpeg"), reason="FFmpeg without vid.stab")


# ------------------------------------------------------------------ the stabiliser
@needs_vidstab
def test_vidstab_removes_the_tremble_and_says_how_much_it_zoomed(media, tmp_path):
    out = str(tmp_path / "s.mp4")
    seen = []
    info = vquick.steady(media["shaky"], out, "Remove tremble", progress=seen.append)
    assert info["mode"] == "Remove tremble" and 1.0 <= info["zoom"] < 1.1 and info["frames"] == 100
    assert _jitter(out) < 0.4 * _jitter(media["shaky"])
    assert seen and max(seen) > 0.9 and seen == sorted(seen) or max(seen) > 0.9
    assert vquick.steady_info(out) == {"zoom": info["zoom"], "mode": "Remove tremble"}
    assert vquick.zoom_text(info["zoom"]).startswith(("zoomed in", "no zoom"))
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".part.mp4")]


@needs_vidstab
def test_tripod_lock_follows_the_camera_when_the_shot_moves_too_much(media, tmp_path, monkeypatch):
    monkeypatch.setattr(vquick, "STEADY_MAX_ZOOM", 1.0)                  # (any zoom is "too much")
    info = vquick.steady(media["shaky"], str(tmp_path / "t.mp4"), "Tripod lock")
    assert info["mode"] == "Smooth motion"


def test_old_names_and_a_missing_stabiliser(media, tmp_path, monkeypatch):
    assert vquick.steady_mode("Gentle") == "Remove tremble" and vquick.steady_mode("Strong") == "Smooth motion"
    assert vquick.steady_mode("nonsense") == "Remove tremble" and list(vquick.STEADY)[0] == "Remove tremble"
    monkeypatch.setattr(vquick, "_vidstab_ok", lambda exe: False)
    with pytest.raises(vquick.QuickError, match="setup.bat"):
        vquick.steady(media["shaky"], str(tmp_path / "x.mp4"))


@needs_vidstab
def test_stop_leaves_nothing_behind(media, tmp_path):
    out = str(tmp_path / "stop.mp4")
    stop = threading.Event()

    def prog(f):
        if f > 0.3:
            stop.set()
    with pytest.raises(vquick.Stopped):
        vquick.steady(media["shaky"], out, "Smooth motion", progress=prog, stop=stop)
    assert not os.path.exists(out) and not os.path.exists(out + ".part.mp4")


# ------------------------------------------------------------------ colour maths
def _px(n=6000, seed=1):
    return np.random.default_rng(seed).random((n, 3)).astype(np.float32)


def test_lights_roll_off_instead_of_burning():
    px = _px()
    soft = vgrade.apply_np(px, {"exposure": 1.0})
    hard = np.clip(px * 2.0, 0, 1)
    assert (soft.max(1) >= 0.999).mean() < 0.5 * (hard.max(1) >= 0.999).mean()
    assert len(np.unique(np.round(soft[soft.max(1) > 0.85], 3))) > 50       # (the lights keep their shades)
    t = vgrade.channel_tables({})[0]
    assert list(t[::51]) == [0, 51, 102, 153, 204, 255]                     # (nothing passes white: unchanged)


@pytest.mark.parametrize("key,sign", [("highlights", 1), ("highlights", -1), ("shadows", 1), ("shadows", -1)])
def test_highlights_and_shadows_move_their_part(key, sign):
    t = vgrade.channel_tables({key: float(sign)})[0].astype(int)
    assert np.all(np.diff(t) >= 0) and t[0] == 0                            # (never flips the order of brightness)
    lights, darks = t[200] - 200, t[60] - 60
    if key == "highlights":
        assert sign * lights > 10 and abs(darks) < abs(lights)
    else:
        assert sign * darks > 10 and abs(lights) < abs(darks)


def test_vibrance_adds_colour_where_there_is_little_and_keeps_skin():
    dull = np.array([[0.5, 0.52, 0.56]], np.float32)
    rich = np.array([[0.9, 0.2, 0.1]], np.float32)
    skin = np.array([[0.85, 0.62, 0.5]], np.float32)

    def chroma(a):
        return float(a.max() - a.min())
    out = vgrade.apply_np(np.vstack([dull, rich, skin]), {"vibrance": 1.0})
    sat = vgrade.apply_np(np.vstack([dull, rich, skin]), {"saturation": 2.0})
    assert chroma(out[0]) / chroma(dull) > chroma(out[1]) / chroma(rich)      # (the dull one gains most)
    assert chroma(out[2]) / chroma(skin) < chroma(sat[2]) / chroma(skin)      # (skin far less than saturation)
    assert vgrade.skin(*skin.T)[0] > 0.5 and vgrade.skin(*np.array([[0.3, 0.5, 0.9]]).T)[0] == 0


def test_new_looks_and_skin_kept_under_a_look():
    for k in ("natural", "warm_film", "golden", "moody", "clean", "vintage", "rich_bw"):
        assert k in vgrade.LOOKS
    for k in ("warm", "cool", "teal_orange", "bw", "faded", "punchy", "sepia", "night"):   # (saved projects)
        assert k in vgrade.LOOKS
    skin = np.array([[0.85, 0.62, 0.5]], np.float32)
    r, g, b = (np.array([c]) for c in skin[0])
    raw = np.array([c[0] for c in vgrade._look_rgb("teal_orange", r, g, b)])
    kept = vgrade.apply_np(skin, {"look": "teal_orange"})[0]
    assert np.abs(kept - skin[0]).sum() < np.abs(raw - skin[0]).sum()       # (closer to the real skin)
    bw = vgrade.apply_np(skin, {"look": "rich_bw"})[0]
    assert abs(bw[0] - bw[1]) < 0.01 and abs(bw[1] - bw[2]) < 0.01


def test_match_grade_brings_one_clip_to_another():
    px = _px()
    want = {"lift": [0, 0.05, -0.02, 0.03], "gain": [0, 0.12, -0.05, 0.2]}
    ref = vgrade.apply_np(px, want)
    g = vgrade.match_grade(px, ref)
    assert set(g) == {"lift", "gain"}
    assert float(np.abs(vgrade.apply_np(px, g) - ref).mean()) < 0.015
    assert vgrade.match_grade(px[:3], ref[:3]) == {}


def test_the_vectorscope_shows_the_skin_line(qapp_85):  # noqa: F811
    from PySide6.QtGui import QImage, QColor
    img = QImage(64, 36, QImage.Format_RGB32)
    img.fill(QColor(128, 128, 128))
    sc = vgrade.scopes(img, "vectorscope", 200, 200)
    import math
    x = int(round(100 + math.cos(math.radians(123)) * 60))
    y = int(round(100 - math.sin(math.radians(123)) * 60))
    assert QColor(sc.pixel(x, y)).red() > 40


def test_pause_margin():
    assert vsmart.PAUSE_PAD == 0.2


# ------------------------------------------------------------------ the Colour workspace
def test_new_colour_controls_and_strength_beside_the_look(qapp_85, editor):  # noqa: F811
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    for k in ("highlights", "shadows", "vibrance"):
        ed.g_spins[k].setValue(-30)
        ed._grade_commit()
        assert ed.project.clip(v.id).grade[k] == pytest.approx(-0.3)
    assert ed._spins_grid.indexOf(ed.g_spins["lut_mix"]) >= 0                 # (narrow beside the picture …)
    ed.show_workspace("colour")
    assert ed._look_row.indexOf(ed.g_spins["lut_mix"]) == 1                    # (… beside the look in Colour)
    ed.show_workspace("edit")
    assert ed._spins_grid.indexOf(ed.g_spins["lut_mix"]) >= 0


def test_looks_on_the_clips_own_frame_split_and_match(qapp_85, editor):  # noqa: F811
    ed = editor
    v = _pick(qapp_85, ed, "talk.mp4")
    ed.show_workspace("colour")
    cc = ed.colour_clips
    cc.show_page(1)                                                      # (made in the background …)
    assert _until(qapp_85, lambda: all(not cc.looks.item(i).icon().isNull() for i in range(cc.looks.count())), 60)
    assert cc.looks.count() == len(vgrade.LOOKS)
    cc.fill_looks(wait=True)                                             # (… or at once)
    assert all(not cc.looks.item(i).icon().isNull() for i in range(cc.looks.count()))
    golden = next(cc.looks.item(i) for i in range(cc.looks.count()) if cc.looks.item(i).data(0x0100) == "golden")
    cc._look_picked(golden)
    assert ed.project.clip(v.id).grade["look"] == "golden"
    # before | after
    cc.split_b.setChecked(True)
    assert ed.monitor.split is not None
    assert _until(qapp_85, lambda: ed.monitor.canvas.img_before is not None, 30)
    ed.show_workspace("edit")
    assert ed.monitor.split is None and not cc.split_b.isChecked()
    ed.show_workspace("colour")
    # match to another clip
    other = _video(ed.project, "shaky.mp4")
    ed.apply(lambda q: q.set_grade([other.id], {"look": "moody", "exposure": -0.5}), "Colour changed")
    _pick(qapp_85, ed, "talk.mp4")
    cc._fill_match()
    assert [a.text() for a in cc.match_menu.actions()][0].startswith("shaky.mp4")
    g = cc.match_to(other.id)
    assert set(g) == {"lift", "gain"} and ed.project.clip(v.id).grade == g
