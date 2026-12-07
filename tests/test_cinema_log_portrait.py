"""Cinema Log portrait/landscape frame handling tests."""

import os
import subprocess

import numpy as np
import pytest

from udp import vcinema_log as vcl


@pytest.mark.parametrize("shape", [(456, 256, 3), (144, 256, 3)])
def test_blockiness_no_broadcast_error(shape):
    rng = np.random.default_rng(42)
    frame = (rng.random(shape) * 255.0).astype("float32")
    val = vcl._blockiness(frame)
    assert isinstance(val, float)
    assert val >= 0.0


@pytest.mark.parametrize("shape", [(456, 256, 3), (144, 256, 3)])
def test_analyze_clip_portrait_landscape(monkeypatch, tmp_path, shape):
    def fake_probe(video_path, t, w=256):
        rng = np.random.default_rng(7)
        return (rng.random(shape) * 255.0).astype("float32")

    monkeypatch.setattr(vcl, "_probe_rgb_frame", fake_probe)
    monkeypatch.setattr(
        vcl,
        "_ffprobe_metadata",
        lambda p: {
            "width": 1080 if shape[0] > shape[1] else 1920,
            "height": 1920 if shape[0] > shape[1] else 1080,
            "fps": 30.0,
            "bitrate": 5_000_000,
            "duration": 10.0,
            "has_audio": True,
        },
    )
    tel = vcl.analyze_clip(str(tmp_path / "dummy.mp4"))
    assert isinstance(tel, dict)
    assert "blockiness" in tel
    assert "luma_percentiles" in tel


@pytest.mark.parametrize("shape", [(456, 256, 3), (144, 256, 3)])
def test_build_scene_lut_from_telemetry(monkeypatch, tmp_path, shape):
    rng = np.random.default_rng(1)
    frame = (rng.random(shape) * 255.0).astype("float32")

    def fake_probe(video_path, t, w=256):
        return frame

    monkeypatch.setattr(vcl, "_probe_rgb_frame", fake_probe)
    monkeypatch.setattr(
        vcl,
        "_ffprobe_metadata",
        lambda p: {
            "width": 1080,
            "height": 1920,
            "fps": 30.0,
            "bitrate": 5_000_000,
            "duration": 10.0,
            "has_audio": True,
        },
    )
    tel = vcl.analyze_clip(str(tmp_path / "dummy.mp4"))
    cube_path = str(tmp_path / "scene.cube")
    out = vcl.build_scene_lut(tel, cube_path)
    assert os.path.isfile(out)


@pytest.mark.parametrize("shape", [(456, 256, 3), (144, 256, 3)])
def test_roi_preview_returns_bytes(monkeypatch, shape):
    class R:
        returncode = 0
        stdout = b"\x89PNG\r\n\x1a\nfake"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    data = vcl.roi_preview("in.mp4")
    assert data.startswith(b"\x89PNG")
