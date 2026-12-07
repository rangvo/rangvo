"""Phase 109 tests – Cinema Log Reconstructor backend."""

import os
import threading

from udp import vcinema_log as vcl


def test_recommend_mode_thresholds():
    assert vcl.recommend_mode(2) == "Fast Cinema Log"
    assert vcl.recommend_mode(4) == "Studio Detail Log"
    assert vcl.recommend_mode(8) == "IMAX Master Log"


def test_has_onnx_sr_false_without_model(monkeypatch, tmp_path):
    monkeypatch.setattr(vcl, "model_path", lambda: str(tmp_path / "nope.onnx"))
    assert vcl.has_onnx_sr() is False


def test_stage1_contains_expected():
    cmd = vcl.build_stage1("in.mp4", "out.mkv", "Fast Cinema Log")
    s = " ".join(cmd)
    assert "atadenoise" in s
    assert "zscale" in s
    assert "deblock" in s


def test_stage1_imax_uses_hqdn3d():
    cmd = vcl.build_stage1("in.mp4", "out.mkv", "IMAX Master Log")
    s = " ".join(cmd)
    assert "hqdn3d" in s


def test_log_encode_yuv422p10le():
    for prof in vcl.LOG_PROFILES:
        cmd = vcl.build_log_encode("in.mkv", "out.mkv", prof, ".mkv")
        s = " ".join(cmd)
        assert "yuv422p10le" in s
        assert "libx265" in s


def test_log_encode_prores_mov():
    cmd = vcl.build_log_encode("in.mkv", "out.mov", "S-Log3", ".mov")
    s = " ".join(cmd)
    assert "prores_ks" in s
    assert "yuv422p10le" in s


def test_stage2_fallback():
    # no model -> (None, False)
    import udp.vcinema_log as m

    orig = m.has_onnx_sr
    m.has_onnx_sr = lambda: False
    try:
        cmd, used = m.build_stage2_sr("in.mkv", "out.mkv", "Fast Cinema Log")
        assert cmd is None and used is False
    finally:
        m.has_onnx_sr = orig


def test_roi_preview_returns_bytes(monkeypatch):
    # monkeypatch subprocess to return fake png
    import subprocess

    class R:
        returncode = 0
        stdout = b"\x89PNG\r\n\x1a\nfake"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    data = vcl.roi_preview("in.mp4")
    assert data.startswith(b"\x89PNG")


def test_run_pipeline_cancel(monkeypatch, tmp_path):
    src = str(tmp_path / "in.mp4")
    out = str(tmp_path / "out.mkv")
    # create dummy src
    with open(src, "wb") as fh:
        fh.write(b"")
    ev = threading.Event()
    ev.set()
    # monkeypatch subprocess.run to no-op
    import subprocess

    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})()
    )
    import pytest

    with pytest.raises(RuntimeError):
        vcl.run_pipeline(
            src, out, "Fast Cinema Log", "Rangvo Log", ".mkv", 50.0, cancel_event=ev
        )
    # work file should be cleaned
    assert not os.path.exists(out + ".udp-part.mkv")
