"""Phase 108 – automatic professional enhancement: Log, HDR and ordinary footage corrected and cleaned in one click
(udp/vlog.py – the colour maths; udp/venhance.py – the engine). The test clips are made here from a known scene
(a grey card, a white card, colour patches, a soft gradient) written through each camera's own Log or HDR curve,
so the result can be checked against what the scene really was."""
import os
import subprocess
import threading

import numpy as np
import pytest

from udp import venhance, vgrade, vlog
from udp.tools import ffmpeg_exe, ffprobe_exe

needs_ffmpeg = pytest.mark.skipif(not (ffmpeg_exe() and ffprobe_exe()), reason="needs FFmpeg and FFprobe")
W, H, FPS, SECONDS = 480, 272, 25, 1.2
PATCHES = {                                      # name: (x, y, linear Rec.709 scene colour)
    "grey": (40, 150, (0.18, 0.18, 0.18)), "white": (130, 150, (0.85, 0.85, 0.85)),
    "black": (220, 150, (0.004, 0.004, 0.004)), "red": (310, 150, (0.35, 0.04, 0.03)),
    "skin": (400, 150, (0.42, 0.27, 0.19)), "green": (40, 215, (0.06, 0.25, 0.05)),
    "blue": (130, 215, (0.03, 0.06, 0.30)), "sky": (220, 215, (1.6, 1.8, 2.4)),
}
SIZE = 44


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))


def scene() -> np.ndarray:
    """The scene in linear Rec.709 light (H×W×3): a soft gradient from deep shadow to 4 stops over white above,
    patches below on a mid-grey wall."""
    img = np.full((H, W, 3), 0.12)
    ramp = 0.003 * 2 ** (np.linspace(0, 1, W) * 11)          # (0.003 … 6.1: 11 stops)
    img[:110] = ramp[None, :, None]
    for x, y, c in PATCHES.values():
        img[y:y + SIZE, x:x + SIZE] = c
    return img


def write_clip(path: str, key: str, noise: float = 0.0, extra=(), bits: int = 10, seed: int = 3):
    """The scene through `key`'s curve (rec709: the ordinary screen curve) into a video file; noise: σ in 8-bit
    steps added to each frame's code values (camera noise)."""
    lin = scene()
    if key == "rec709":
        code = vlog.tone(lin) ** (1 / 2.4)
        tags = "colorspace=bt709:color_primaries=bt709:color_trc=bt709"
        matrix = "bt709"
    else:
        cam = lin @ np.linalg.inv(vlog.gamut_matrix(vlog.PROFILES[key][1])).T
        code = vlog.signal_from_code(key, vlog.encode(key, np.maximum(cam, 0)))      # (as the camera stores it)
        if key in ("hlg", "pq"):
            tags = "colorspace=bt2020nc:color_primaries=bt2020:color_trc=" + \
                ("arib-std-b67" if key == "hlg" else "smpte2084")
            matrix = "bt2020"
        else:
            tags = "colorspace=bt709:color_primaries=bt709:color_trc=bt709"
            matrix = "bt709"
    rng = np.random.default_rng(seed)
    frames = []
    for _i in range(int(FPS * SECONDS)):
        f = code + (rng.normal(0, noise / 255.0, code.shape) if noise else 0)
        frames.append((np.clip(f, 0, 1) * 65535).astype("<u2").tobytes())
    pix = "yuv422p10le" if bits >= 10 else "yuv420p"
    cmd = [ffmpeg_exe(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb48le", "-s", f"{W}x{H}",
           "-r", str(FPS), "-i", "-", "-vf",
           f"scale=out_color_matrix={matrix}:out_range=tv,format={pix},setparams=range=tv:{tags}",
           "-c:v", "libx264", "-crf", "6", "-preset", "veryfast", *extra, path]   # (tags on the frames: FFmpeg 9)
    subprocess.run(cmd, input=b"".join(frames), check=True, timeout=120)
    return path


def frame_of(path: str, t: float = 0.5) -> np.ndarray:
    """A frame of a finished file as a screen shows it (RGB 0–1), read with its own matrix."""
    r = subprocess.run([ffmpeg_exe(), "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1", "-vf",
                        "scale=in_color_matrix=bt709:in_range=tv,format=rgb48le", "-f", "rawvideo", "-"],
                       capture_output=True, check=True, timeout=60)
    return np.frombuffer(r.stdout, dtype="<u2").reshape(H, W, 3).astype(np.float64) / 65535


def patch(img, name: str) -> np.ndarray:
    x, y, _c = PATCHES[name]
    return img[y + 8:y + SIZE - 8, x + 8:x + SIZE - 8].reshape(-1, 3).mean(0)


def grain(img) -> float:
    """How grainy the grey card is (σ of its pixels)."""
    x, y, _c = PATCHES["grey"]
    return float(img[y + 6:y + SIZE - 6, x + 6:x + SIZE - 6].std())


def hue(rgb) -> float:
    r, g, b = rgb
    return float(np.degrees(np.arctan2(np.sqrt(3) * (g - b), 2 * r - g - b)) % 360)


# ============================================================================================== the maths
def test_each_log_curve_puts_grey_where_its_maker_says_and_reads_back_exactly():
    published = {"slog3": 0.411, "vlog": 0.423, "clog3": 0.343, "flog": 0.459, "flog2": 0.391, "nlog": 0.364,
                 "applelog": 0.488, "hlg": 0.38, "pq": 0.38}
    for key, grey in published.items():
        assert abs(vlog.grey_code(key) - grey) < 0.004, key
        xs = np.array([0.0, 0.002, 0.02, 0.18, 0.9, 3.0])
        assert np.allclose(vlog.decode(key, vlog.encode(key, xs)), xs, atol=1e-6), key
        codes = vlog.encode(key, np.linspace(0, 3, 50))
        assert np.all(np.diff(codes) >= 0), key                       # (brighter light, never a lower code)


def test_sony_codes_are_read_as_stored_and_canon_as_video_levels():
    # S-Log3 black is stored as code 95 (3.5 % video level), grey as 420; Canon's formula is in video levels
    assert abs(vlog.signal_from_code("slog3", 95 / 1023) - (95 - 64) / 876) < 1e-9
    assert abs(vlog.code_from_signal("slog3", (420 - 64) / 876) - 420 / 1023) < 1e-9
    assert vlog.code_from_signal("clog3", 0.343) == pytest.approx(0.343)
    assert vlog.code_from_signal("slog3", 420 / 1023, full_range=True) == pytest.approx(420 / 1023)


def test_colour_spaces_go_to_rec709_with_white_kept_and_the_known_bt2020_numbers():
    m = vlog.gamut_matrix("rec2020")
    assert np.allclose(m[0], [1.6605, -0.5876, -0.0728], atol=2e-4)
    for name in vlog.PRIMARIES:
        assert np.allclose(vlog.gamut_matrix(name).sum(1), 1.0, atol=1e-6), name   # (grey stays grey)


def test_colours_a_screen_cant_show_are_pulled_in_without_changing_hue():
    rgb = np.array([[1.2, -0.15, 0.1], [0.3, 0.2, -0.05]])
    out = vlog.into_gamut(rgb)
    assert out.min() >= 0
    for a, b in zip(rgb, out, strict=True):
        assert abs(hue(np.maximum(a, 0)) - hue(b)) < 12
        assert abs(vlog._luma(a) - vlog._luma(b)) < 1e-9                     # (brightness kept)


def test_the_film_curve_keeps_grey_mid_screen_and_rolls_the_lights_off():
    grey, white, sky = (float(vlog.tone(x) ** (1 / 2.4)) for x in (0.18, 0.9, 6.0))
    assert 0.40 < grey < 0.48 and 0.78 < white < 0.88 and sky > white and sky <= 1.0
    xs = np.linspace(0, 20, 400)
    assert np.all(np.diff(vlog.tone(xs)) >= 0)


def test_a_cube_file_is_read_by_the_editor_and_agrees_with_the_maths(tmp_path):
    p = {"profile": "slog3", "profile_name": "Sony S-Log3", "exposure": 0.0, "generic": None, "grade": {},
         "strength": 1.0, "colour": True}
    path = tmp_path / "t.cube"
    path.write_text(venhance.build_cube(p), encoding="utf-8")
    assert vgrade.lut_ok(str(path)) == ""
    g = float(vlog.signal_from_code("slog3", vlog.grey_code("slog3")))
    via_editor = vgrade.apply_np(np.array([[g, g, g]], dtype=np.float32), {"lut": str(path)}, keep=False)[0]
    assert np.allclose(via_editor, vlog.to_display(np.array([[g, g, g]]), "slog3")[0], atol=3 / 255)


def test_noise_is_measured_close_to_what_was_added():
    rng = np.random.default_rng(5)
    base = np.tile(np.linspace(40, 200, 256), (256, 1))
    base[60:120, 60:200] += 30                                          # (some edges, as in a real picture)
    for sigma in (0.0, 2.0, 5.0):
        pair = np.stack([np.stack([base + rng.normal(0, sigma, base.shape)] * 3) for _ in range(2)])
        got = venhance.noise_of([pair])["luma"]
        assert abs(got - sigma) < 0.25 + sigma * 0.2, (sigma, got)


def test_the_kind_comes_from_the_tags_first_then_from_the_picture():
    flat = {"p02": 0.10, "p05": 0.11, "p50": 0.40, "p995": 0.78, "sat": 0.12}
    normal = {"p02": 0.0, "p05": 0.01, "p50": 0.42, "p995": 0.97, "sat": 0.35}
    assert venhance.classify({"transfer": "arib-std-b67"}, normal)["profile"] == "hlg"
    assert venhance.classify({"transfer": "smpte2084"}, normal)["kind"] == "hdr"
    c = venhance.classify({"bits": 10, "make": "sony"}, flat)
    assert c["kind"] == "log" and c["profile"] == "slog3"
    assert venhance.classify({"bits": 10, "make": "dji"}, flat)["profile"] == "generic"
    assert venhance.classify({"bits": 8}, normal)["kind"] == "sdr"
    dark_normal = {**normal, "p50": 0.15, "p995": 0.6}                  # (a night shot isn't Log)
    assert venhance.classify({"bits": 10}, dark_normal)["kind"] == "sdr"
    # a washed-out 8-bit clip from an ordinary phone or camera is not Log (it gets the gentle auto colour) …
    assert venhance.classify({"bits": 8}, flat)["kind"] == "sdr"
    assert venhance.classify({"bits": 8, "make": "xiaomi"}, flat)["kind"] == "sdr"
    assert venhance.classify({"bits": 8, "make": "redmi"}, flat)["kind"] == "sdr"      # (not RED, the cinema maker)
    # … but 8-bit Log from a maker whose cameras record it is
    assert venhance.classify({"bits": 8, "make": "sony"}, flat)["profile"] == "slog3"


def test_noise_filters_grow_with_the_noise_and_the_level():
    assert venhance.noise_filter("off", "fast", 5, 5) == ""
    a = venhance.noise_filter("light", "fast", 2, 3)
    b = venhance.noise_filter("strong", "fast", 4, 6)
    assert a.startswith("hqdn3d=") and b.startswith("hqdn3d=")
    assert float(a.split("=")[1].split(":")[0]) < float(b.split("=")[1].split(":")[0])
    assert float(a.split(":")[1]) > float(a.split("=")[1].split(":")[0])     # (colour noise cleaned harder)
    assert venhance.noise_filter("medium", "best", 3, 3).startswith("fftdnoiz=sigma=")


# ============================================================================================== real clips
@needs_ffmpeg
@pytest.mark.parametrize("key,make", [("slog3", "Sony"), ("vlog", "Panasonic"), ("applelog", "Apple")])
def test_log_footage_comes_out_finished_grey_neutral_and_colours_true(tmp_path, key, make):
    src = write_clip(str(tmp_path / f"{key}.mkv"), key, noise=1.0, extra=["-metadata", f"make={make}"])
    an = venhance.analyse(src)
    assert an["meta"]["bits"] == 10 and an["class"]["kind"] == "log" and an["class"]["profile"] == key
    before = frame_of(src)
    res = venhance.enhance(src, str(tmp_path / "out.mp4"), venhance.plan(an))
    assert not res["skipped"] and res["done"][0].startswith("Log → Rec.709")
    after = frame_of(res["out"])
    grey = patch(after, "grey")
    assert 0.36 < grey.mean() < 0.54 and np.ptp(grey) < 0.03                  # (mid-screen, no cast)
    assert patch(after, "white").mean() > 0.72 and patch(after, "black").mean() < 0.08

    def contrast(img):
        return patch(img, "white").mean() - patch(img, "black").mean()
    assert contrast(after) > contrast(before) * 1.25
    for name in ("red", "green", "blue", "skin"):
        want = vlog.tone(np.array(PATCHES[name][2])) ** (1 / 2.4)
        assert abs((hue(patch(after, name)) - hue(want) + 180) % 360 - 180) < 14, name

    def sat(c):
        return (c.max() - c.min()) / max(c.max(), 1e-3)
    assert sat(patch(after, "red")) > sat(patch(before, "red")) + 0.15         # (Log's dull colour restored)


@needs_ffmpeg
def test_iphone_style_hlg_hdr_becomes_normal_sdr(tmp_path):
    src = write_clip(str(tmp_path / "hlg.mov"), "hlg", extra=["-metadata", "make=Apple"])
    an = venhance.analyse(src)
    assert an["class"]["kind"] == "hdr" and an["class"]["profile"] == "hlg"
    p = venhance.plan(an)
    assert "in_color_matrix=bt2020" in venhance.filter_chain(an["meta"], p)
    res = venhance.enhance(src, str(tmp_path / "out.mp4"), p)
    after = frame_of(res["out"])
    assert 0.36 < patch(after, "grey").mean() < 0.54 and np.ptp(patch(after, "grey")) < 0.03
    assert patch(after, "sky").mean() <= 1.0 and patch(after, "sky").mean() > patch(after, "white").mean()
    probe = venhance.probe(res["out"])
    assert probe["transfer"] == "bt709" and probe["primaries"] == "bt709"    # (tagged as what it now is)


@needs_ffmpeg
def test_noisy_phone_clip_is_cleaned_and_a_clean_one_left_alone(tmp_path):
    noisy = write_clip(str(tmp_path / "noisy.mp4"), "rec709", noise=7.0, bits=8, extra=["-metadata", "make=Samsung"])
    clean = write_clip(str(tmp_path / "clean.mp4"), "rec709", noise=0.0, bits=8)
    an_n, an_c = venhance.analyse(noisy), venhance.analyse(clean)
    assert an_n["class"]["kind"] == "sdr" and an_c["class"]["kind"] == "sdr"
    assert an_n["noise"]["luma"] > 3.0 and an_c["noise"]["luma"] < 1.0
    pn, pc = venhance.plan(an_n), venhance.plan(an_c)
    assert pn["noise"]["level"] in ("medium", "strong") and pc["noise"]["level"] == "off"
    for mode in ("fast", "best"):
        out = str(tmp_path / f"n_{mode}.mp4")
        venhance.enhance(noisy, out, venhance.plan(an_n, {"mode": mode}))
        a, b = frame_of(noisy), frame_of(out)
        assert grain(b) < grain(a) * 0.6, mode                                      # (the grey card's grain cut)


@needs_ffmpeg
def test_the_owner_can_override_every_choice(tmp_path):
    src = write_clip(str(tmp_path / "s.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    an = venhance.analyse(src)
    p = venhance.plan(an, {"profile": "vlog", "noise": "strong", "mode": "best", "exposure": 1.0,
                           "max_height": 136})
    assert p["profile"] == "vlog" and p["noise"]["filter"].startswith("fftdnoiz") and p["exposure"] == 1.0
    assert p["height"] == 136 and "scale=-2:136" in venhance.filter_chain(an["meta"], p)
    off = venhance.plan(an, {"colour": False, "noise": "off", "sharpen": "off"})
    r = venhance.enhance(src, str(tmp_path / "x.mp4"), off)
    assert r["skipped"] and not os.path.exists(tmp_path / "x.mp4")
    with pytest.raises(venhance.EnhanceError):
        venhance.plan(an, {"profile": "nonsense"})


@needs_ffmpeg
def test_preview_shows_before_and_after_and_the_editor_gets_the_lut(tmp_path):
    src = write_clip(str(tmp_path / "s.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    p = venhance.plan(venhance.analyse(src))
    before, after = venhance.preview(src, 0.4, p, width=240)
    assert before.shape == after.shape and before.shape[1] == 240
    assert after.std() > before.std() * 1.2                                  # (the flat Log made contrasty)
    g = venhance.editor_grade(src, p)
    assert g["lut"].endswith(".cube") and os.path.exists(g["lut"]) and vgrade.lut_ok(g["lut"]) == ""
    assert venhance.editor_grade(src, p)["lut"] == g["lut"]                  # (one file per clip and plan)
    copy = venhance.enhanced_copy(src, p)
    assert os.path.exists(copy) and copy.endswith(" s.mkv") and venhance.probe(copy)["transfer"] == "bt709"
    made = os.path.getmtime(copy)
    assert venhance.enhanced_copy(src, p) == copy and os.path.getmtime(copy) >= made   # (reused, not made again)
    other = venhance.plan(venhance.analyse(src), {"noise": "strong"})
    assert venhance.copy_name(src, other) != copy


@needs_ffmpeg
def test_stop_leaves_nothing_and_the_original_is_never_written_over(tmp_path):
    src = write_clip(str(tmp_path / "s.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    p = venhance.plan(venhance.analyse(src))
    with pytest.raises(venhance.EnhanceError):
        venhance.enhance(src, src, p)
    stop = threading.Event()
    stop.set()
    with pytest.raises(Exception) as e:
        venhance.enhance(src, str(tmp_path / "o.mp4"), p, stop=stop)
    assert type(e.value).__name__ == "Stopped"
    assert not [f for f in os.listdir(tmp_path) if f.startswith("o.mp4")]


@needs_ffmpeg
def test_progress_goes_to_the_end_and_sound_is_kept(tmp_path):
    src = str(tmp_path / "sound.mp4")
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={W}x{H}:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1.5", "-vf", "noise=alls=25:allf=t",
                    "-c:v", "libx264", "-crf", "8", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", src],
                   check=True, timeout=60)
    seen = []
    r = venhance.enhance(src, str(tmp_path / "o.mp4"), opts={"noise": "light"}, progress=seen.append)
    assert seen and max(seen) == 1.0
    assert venhance.probe(r["out"])["audio"] == ["aac"]
