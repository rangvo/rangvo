"""Phase 108, second round (5 Dec 2026) – natural colour correction, the looks, sharpening, the wrong-source warning
(udp/vnatural.py; venhance's plan / filter chain). The owner, on his red-shirt phone clip: colour correction must
restore the real colours – white walls white, a red shirt red, skin skin – not boost colours or change hues."""
import numpy as np
import pytest

from udp import venhance, vlog, vnatural

from .test_phase108 import needs_ffmpeg, write_clip


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    venhance._SEEN.clear()


def room(cast=(1.0, 1.0, 1.0), h=240, w=320, seed=2):
    """A room lit by a coloured light: a white wall, a grey shelf, a red shirt, skin, dark hair – display RGB."""
    rng = np.random.default_rng(seed)
    lin = np.zeros((h, w, 3))
    lin[:] = (0.62, 0.62, 0.62)                              # white wall
    lin[150:, :] = (0.30, 0.012, 0.022)                      # red shirt
    lin[60:150, 110:210] = (0.40, 0.21, 0.13)                # face (skin)
    lin[30:60, 110:210] = (0.015, 0.012, 0.01)               # hair
    lin[60:150, 20:90] = (0.12, 0.12, 0.12)                  # grey shelf
    lin = lin * np.array(cast) + rng.normal(0, 0.004, lin.shape)
    return vnatural.to_disp(np.clip(lin, 0, 1))


def region(img, name):
    box = {"wall": (5, 25, 230, 315), "shirt": (170, 230, 10, 310), "skin": (80, 140, 130, 190),
           "grey": (70, 140, 30, 80)}[name]
    a, b, c, d = box
    return img[a:b, c:d].reshape(-1, 3).mean(0)


def hs(rgb):
    h, s = vnatural.hue_sat(np.asarray(rgb)[None])
    return float(h[0]), float(s[0])


def test_no_correction_leaves_the_picture_as_it_was():
    x = np.random.default_rng(1).random((20000, 3))
    err = np.abs(vnatural.correct(x, vnatural.NEUTRAL) - x)
    assert np.percentile(err, 99) < 0.002


def test_a_warm_room_gets_white_walls_a_red_shirt_and_skin_kept():
    img = room(cast=(1.25, 1.0, 0.62))                        # (a warm bulb, as in the owner's clip)
    p = vnatural.measure([img])
    assert p["wb_confidence"] > 0.5 and p["gains"][2] > 1.15 and p["gains"][0] < 0.95
    out = vnatural.correct(img.reshape(-1, 3), p).reshape(img.shape)
    _h, s_before = hs(region(img, "wall"))
    _h, s_after = hs(region(out, "wall"))
    assert s_after < s_before * 0.5 and s_after < 0.12        # (white, a little warmth kept)
    assert hs(region(out, "wall"))[0] < 70 or s_after < 0.03  # (still on the warm side, never blue)
    h0, _ = hs(region(img, "shirt"))
    h1, s1 = hs(region(out, "shirt"))
    assert abs((h1 - h0 + 180) % 360 - 180) < 8 and s1 > 0.75      # (red stays red – no pink, no orange)
    hk, sk = hs(region(out, "skin"))
    assert 5 <= hk <= 40 and 0.2 < sk < 0.7                   # (skin still skin)


def test_a_coloured_wall_is_not_taken_for_coloured_light():
    img = room(cast=(1.0, 1.0, 1.0))
    img[:150] = vnatural.to_disp(np.array([0.08, 0.35, 0.10]))        # (a green wall, nothing white)
    p = vnatural.measure([img])
    assert p["wb_confidence"] < 0.2 and max(abs(g - 1) for g in p["gains"]) < 0.06


def test_contrast_never_turns_a_colour_into_another():
    rng = np.random.default_rng(4)
    x = rng.random((5000, 3)) * 0.85 + 0.05
    p = {**vnatural.NEUTRAL, "contrast": 1.25, "black": 0.01, "scale": 1.05}
    y = vnatural.correct(x, p)
    h0, s0 = vnatural.hue_sat(x)
    h1, _ = vnatural.hue_sat(y)
    strong = s0 > 0.3
    d = np.abs((h1 - h0 + 180) % 360 - 180)[strong]
    assert np.percentile(d, 99) < 5


def test_log_highlights_fade_to_white_never_pink():
    # a bright red light and a clipped sensor highlight in S-Log3 (red channel at the top of the curve)
    bright_red = vlog.signal_from_code("slog3", vlog.encode("slog3", np.array([[6.0, 0.6, 0.5]])))
    clipped = vlog.signal_from_code("slog3", np.array([[0.94, 0.80, 0.86]]))
    for px in (bright_red, clipped):
        out = vlog.to_display(px, "slog3")[0]
        h, s = hs(out)
        assert s < 0.25 or h < 40 or h > 345, (h, s)          # (white-ish, or still red/orange – not magenta)


@pytest.mark.parametrize("name", ["warm", "teal_orange", "film", "moody"])
def test_every_look_keeps_skin_skin_and_natural_is_no_look(name):
    img = room()
    p = vnatural.measure([img])
    base = vnatural.correct(img.reshape(-1, 3), p).reshape(img.shape)
    styled = vnatural.look(base.reshape(-1, 3), name).reshape(img.shape)
    hk, sk = hs(region(styled, "skin"))
    assert 5 <= hk <= 40 and sk > 0.15
    assert np.abs(styled - base).mean() > 0.005                         # (it does something)
    assert np.allclose(vnatural.look(base.reshape(-1, 3), "natural"), base.reshape(-1, 3))
    assert np.allclose(vnatural.look(base.reshape(-1, 3), name, 0.0), base.reshape(-1, 3))


@needs_ffmpeg
def test_a_warm_phone_clip_end_to_end(tmp_path):
    """An ordinary 8-bit clip under a warm light: Auto keeps it ordinary video, whitens the wall, keeps the shirt
    red, sharpens it – and choosing a Log curve for it is warned about."""
    import subprocess

    from udp.tools import ffmpeg_exe
    img = room(cast=(1.25, 1.0, 0.62), h=272, w=480)
    src = str(tmp_path / "phone.mp4")
    frames = b"".join(((np.clip(img, 0, 1) * 255).astype(np.uint8)).tobytes() for _ in range(25))
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "480x272",
                    "-r", "25", "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
                    "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709",
                    "-c:v", "libx264", "-crf", "12", src], input=frames, check=True, timeout=60)
    an = venhance.analyse(src)
    p = venhance.plan(an)
    assert p["kind"] == "sdr" and p["sharpen"] > 0 and not p["warning"]
    lines = venhance.summary(p)
    assert any(x.startswith("White balance") for x in lines) and "Sharpened – crisper detail" in lines
    assert "cas=" in venhance.filter_chain(an["meta"], p)
    out = str(tmp_path / "out.mp4")
    venhance.enhance(src, out, p)
    r = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", out, "-frames:v", "1", "-vf",
                        "scale=in_color_matrix=bt709:in_range=tv,format=rgb24", "-f", "rawvideo", "-"],
                       capture_output=True, check=True)
    res = np.frombuffer(r.stdout, np.uint8).reshape(272, 480, 3) / 255
    assert hs(region(res, "wall"))[1] < hs(region(img, "wall"))[1] * 0.6
    h0, _ = hs(region(img, "shirt"))
    h1, _ = hs(region(res, "shirt"))
    assert abs((h1 - h0 + 180) % 360 - 180) < 10
    forced = venhance.plan(an, {"profile": "clog3"})
    assert forced["warning"].startswith("This clip looks like ordinary video")
    film = venhance.plan(an, {"look": "film"})
    chain = venhance.filter_chain(an["meta"], film)
    assert "blend=all_mode=screen" in chain and "noise=c0s=" in chain and "Look: Film" in venhance.summary(film)
    # the glow is worked in 32-bit float: at 16 bits FFmpeg wrapped bright skin round to green and purple
    fout = str(tmp_path / "film.mp4")
    venhance.enhance(src, fout, film)
    r = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", fout, "-frames:v", "1", "-vf",
                        "scale=in_color_matrix=bt709:in_range=tv,format=rgb24", "-f", "rawvideo", "-"],
                       capture_output=True, check=True)
    fres = np.frombuffer(r.stdout, np.uint8).reshape(272, 480, 3) / 255
    hk, _sk = hs(region(fres, "skin"))
    hw, sw = hs(region(fres, "wall"))
    assert 5 <= hk <= 40 and (sw < 0.12 or hw < 70)
    with pytest.raises(venhance.EnhanceError):
        venhance.plan(an, {"look": "nonsense"})


@needs_ffmpeg
def test_log_still_finished_and_not_warned(tmp_path):
    src = write_clip(str(tmp_path / "a.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    p = venhance.plan(venhance.analyse(src))
    assert p["kind"] == "log" and not p["warning"] and p["changes_colour"]
