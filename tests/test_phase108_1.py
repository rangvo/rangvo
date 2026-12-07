"""Phase 108.1 – Quick edit's "Fix colour & light" uses the enhancement engine: Log and HDR clips come out finished,
grainy clips cleaned, ordinary clean clips exactly as before (udp/vquick.py, build: the enhance step)."""
import os
import threading

import pytest

from udp import vcomp, venhance, vquick

from .test_phase108 import needs_ffmpeg, write_clip

pytestmark = [needs_ffmpeg, pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


@pytest.fixture(autouse=True)
def _own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "data"))
    venhance._SEEN.clear()


def _video(r):
    p = r["project"]
    return p, next(c for c in p.clips if p.track(c.track).kind == "video")


def test_log_footage_is_enhanced_and_keeps_no_extra_grade(tmp_path):
    src = write_clip(str(tmp_path / "a.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    r = vquick.build([src], "look", {"colour": True})
    p, c = _video(r)
    m = p.media_of(c)
    assert m.name.endswith("(enhanced)") and os.path.exists(m.path)
    assert "Log → Rec.709 (Sony S-Log3)" in r["report"]
    assert not c.grade and c.fixes["colour"] is True
    assert os.path.samefile(p.media[c.fixes["enhance_orig"]].path, src)


def test_the_owner_picks_the_camera(tmp_path):
    src = write_clip(str(tmp_path / "a.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    r = vquick.build([src], "look", {"colour": {"source": "vlog", "noise": "off", "best": False}})
    assert "Log → Rec.709 (Panasonic V-Log)" in r["report"]
    assert not any(line.startswith("Noise cleaned") for line in r["report"])


def test_an_ordinary_clip_gets_the_natural_correction_as_an_editable_grade(tmp_path):
    """(Phase 108, second round – changed on purpose: an ordinary clip now gets the natural correction as its grade, a
    LUT the Editor shows, and a sharpened copy; before, the gentle auto grade only.)"""
    src = write_clip(str(tmp_path / "c.mp4"), "rec709", noise=0.0, bits=8)
    r = vquick.build([src], "look", {"colour": True})
    p, c = _video(r)
    assert p.media_of(c).name.endswith("(enhanced)") and p.media_of(c).path.endswith("c.mp4")
    assert c.grade.get("lut", "").endswith(".cube") and os.path.exists(c.grade["lut"])
    assert "Colour and light evened out" in r["report"] and "Sharpened – crisper detail" in r["report"]
    assert not any("Log" in line for line in r["report"])


def test_a_noisy_ordinary_clip_is_cleaned_and_gets_its_editable_grade(tmp_path):
    src = write_clip(str(tmp_path / "n.mp4"), "rec709", noise=7.0, bits=8)
    r = vquick.build([src], "look", {"colour": True})
    p, c = _video(r)
    assert p.media_of(c).name.endswith("(enhanced)")
    assert any(line.startswith("Noise cleaned") for line in r["report"])
    assert "Colour and light evened out" in r["report"] and c.grade.get("lut")   # (its grade, editable)
    assert "enhance" in c.fixes and c.fixes["colour"] is True


def test_enhanced_first_then_steadied(tmp_path):
    src = write_clip(str(tmp_path / "a.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    r = vquick.build([src], "look", {"colour": True, "steady": "Remove tremble"})
    p, c = _video(r)
    assert "Log → Rec.709 (Sony S-Log3)" in r["report"]
    name = p.media_of(c).name
    assert name.endswith(("(enhanced)", "(steady)"))


def test_stop_leaves_no_half_file(tmp_path):
    src = write_clip(str(tmp_path / "a.mkv"), "slog3", extra=["-metadata", "make=Sony"])
    stop = threading.Event()
    stop.set()
    with pytest.raises(vquick.Stopped):
        vquick.build([src], "look", {"colour": True}, stop=stop)
    d = os.path.join(os.environ["UDP_DATA_DIR"], "enhance")
    assert not os.path.isdir(d) or not [f for f in os.listdir(d) if f.endswith(".part.mp4")]


def test_the_step_value_becomes_engine_choices():
    assert vquick.enhance_opts(True) == {}
    assert vquick.enhance_opts(True, "Cinematic warm") == {"look": "warm"}
    assert vquick.enhance_opts(True, "Natural") == {}
    assert vquick.enhance_opts({"source": "applelog", "noise": "strong", "best": True}) == \
        {"profile": "applelog", "noise": "strong", "mode": "best"}
    assert vquick.enhance_opts({"source": "nonsense", "noise": "x"}) == \
        {"profile": "auto", "noise": "auto", "mode": "fast"}
