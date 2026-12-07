"""Phase 12: video editor, AV1 / 10-bit, preview frame."""
import io
import subprocess

import pytest
from PIL import Image

from udp.converter import ConvertJob, ffmpeg_encoders, preview_frame, probe_media, run_job
from udp.tools import ffmpeg_exe


def edit(settings, src, **opts):
    settings.use_gpu = False
    return run_job(ConvertJob([str(src)], "edit", "", opts), settings)


def test_crop_rotate_speed_text(settings, sample_video):
    out = edit(settings, sample_video, crop="1:1")
    p = probe_media(out)
    assert p.width == p.height == 360
    p = probe_media(edit(settings, sample_video, rotate=90))
    assert (p.width, p.height) == (360, 640)
    p = probe_media(edit(settings, sample_video, speed=2.0, wm_text="Tanmoy's clip: 50% off!",
                         wm_pos="top-left", sepia=True, vignette=True))
    assert 1.3 < p.duration < 1.8 and p.has_audio
    p = probe_media(edit(settings, sample_video, pad_aspect="9:16", flip_h=True, grayscale=True,
                         brightness=0.1, contrast=1.2, saturation=1.3, sharpen=True))
    assert abs(p.width / p.height - 9 / 16) < 0.02


def test_image_watermark_and_preview(settings, sample_video, tmp_path):
    logo = tmp_path / "logo.png"
    Image.new("RGBA", (200, 100), (255, 0, 0, 255)).save(logo)
    out = edit(settings, sample_video, wm_image=str(logo), wm_scale=0.25, wm_pos="top-left", wm_opacity=1.0)
    assert 2.5 < probe_media(out).duration < 3.6
    png = preview_frame(str(sample_video), {"wm_image": str(logo), "wm_scale": 0.25, "wm_pos": "top-left",
                                            "wm_opacity": 1.0}, at=1.0)
    im = Image.open(io.BytesIO(png)).convert("RGB")
    assert im.size == (640, 360)
    r, g, b = im.getpixel((40, 40))                 # inside the red logo at the top-left
    assert r > 200 and g < 60 and b < 60
    gray = Image.open(io.BytesIO(preview_frame(str(sample_video), {"grayscale": True}))).convert("RGB")
    px = gray.getpixel((100, 100))
    assert max(px) - min(px) < 12                   # no colour left


def test_av1_and_ten_bit_hevc(settings, tmp_path):
    settings.use_gpu = False
    src10 = tmp_path / "hdr10.mkv"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24", "-t", "2",
                    "-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-x265-params", "log-level=error", str(src10)],
                   check=True)
    assert probe_media(str(src10)).ten_bit
    out = run_job(ConvertJob([str(src10)], "convert", "mp4_h265"), settings)
    p = probe_media(out)
    assert p.vcodec == "hevc" and "10" in p.pix_fmt
    if not ({"libsvtav1", "libaom-av1"} & ffmpeg_encoders()):
        pytest.skip("no AV1 encoder in this FFmpeg")
    out = run_job(ConvertJob([str(src10)], "convert", "mp4_av1"), settings)
    p = probe_media(out)
    assert p.vcodec == "av1" and "10" in p.pix_fmt


# ------------------------------------------------------------------ screen recorder
def test_recorder_start_stop_makes_mp4(settings, tmp_path):
    import time as _t
    from udp.recorder import RecordOptions, Recorder, build_command
    settings.use_gpu = False
    o = RecordOptions(output_dir=str(tmp_path), fps=30,
                      test_source=["-re", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30"])
    rec = Recorder(o, settings)
    rec.start()
    _t.sleep(2.5)
    out = rec.stop()
    assert out.endswith(".mp4") and "Screen recording" in out
    p = probe_media(out)
    assert 1.5 < p.duration < 4.0 and (p.width, p.height) == (1280, 720)
    assert not any(n.endswith(".mkv") for n in __import__("os").listdir(tmp_path))


def test_recorder_windows_command_line(settings):
    import udp.recorder as r
    r.IS_WIN = True
    try:
        o = r.RecordOptions(area="region", region=(100, 50, 801, 601), fps=60, mic="Microphone (USB)",
                            system_audio="Stereo Mix (Realtek)", webcam="HD Webcam")
        cmd = " ".join(r.build_command(o, "out.mkv", settings))
        assert "-f gdigrab -framerate 60" in cmd and "-offset_x 100 -offset_y 50 -video_size 800x600" in cmd
        assert "audio=Microphone (USB)" in cmd and "audio=Stereo Mix (Realtek)" in cmd and "amix=inputs=2" in cmd
        assert "video=HD Webcam" in cmd and "overlay=W-w-24:H-h-24" in cmd
        cmd = r.build_command(r.RecordOptions(area="window", window_title="Notepad"), "o.mkv", settings)
        assert "title=Notepad" in cmd
    finally:
        r.IS_WIN = __import__("sys").platform == "win32"
