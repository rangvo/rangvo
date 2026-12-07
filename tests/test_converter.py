import os
import shutil
import subprocess
import threading
import time

import pytest

from udp.converter import (ConverterQueue, ConvertJob, JobCanceled, PRESETS, parse_time,
                           probe_media, run_job)
from udp.db import Database
from udp.tools import ffmpeg_exe


@pytest.fixture()
def vid(sample_video, tmp_path):
    p = tmp_path / "in" / "clip.mp4"
    p.parent.mkdir()
    shutil.copy(sample_video, p)
    return str(p)


def conv(settings, src, op, preset="mp4_h264", **opts):
    settings.use_gpu = False
    return run_job(ConvertJob([src] if isinstance(src, str) else src, op, preset, opts), settings)


@pytest.mark.parametrize("preset", ["mp4_h264", "mp4_h265", "mp4_copy", "mkv_copy", "webm", "mov",
                                    "avi", "whatsapp", "mobile_1080", "youtube_1080"])
def test_video_presets(settings, vid, preset):
    out = conv(settings, vid, "convert", preset)
    assert out.endswith(PRESETS[preset][1])
    p = probe_media(out)
    assert p.has_video and p.has_audio and 2.5 < p.duration < 3.6


@pytest.mark.parametrize("preset", ["mp3", "m4a", "wav", "flac", "opus"])
def test_audio_presets(settings, vid, preset):
    out = conv(settings, vid, "convert", preset)
    p = probe_media(out)
    assert out.endswith(PRESETS[preset][1]) and p.has_audio and not p.has_video


def test_trim_fast_and_accurate(settings, vid):
    fast = conv(settings, vid, "trim", start="1", end="2.5")
    acc = conv(settings, vid, "trim", start="00:00:01", end=2.5, accurate=True)
    assert 1.0 <= probe_media(fast).duration <= 2.75   # keyframe cut may start earlier
    assert abs(probe_media(acc).duration - 1.5) < 0.15
    with pytest.raises(ValueError):
        conv(settings, vid, "trim", start=2, end=1)


def test_compress_to_target_size(settings, tmp_path):
    src = tmp_path / "hq.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=500", "-t", "8", "-c:v", "libx264", "-crf", "10",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src)],
                   check=True)
    before = os.path.getsize(src)
    out = conv(settings, str(src), "compress", target_mb=0.5)
    after = os.path.getsize(out)
    assert after < before
    assert 0.35 * 1024 * 1024 < after < 0.6 * 1024 * 1024, after
    q = conv(settings, str(src), "compress", quality="small", height=480)
    assert probe_media(q).height == 480 and os.path.getsize(q) < before


def test_merge_fast_and_reencode(settings, vid, tmp_path):
    other = tmp_path / "in" / "small.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15",
                    "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(other)], check=True)
    fast = conv(settings, [vid, vid], "merge", fast=True)
    assert 5.5 < probe_media(fast).duration < 6.6
    mixed = conv(settings, [vid, str(other)], "merge")          # different size, one without audio
    p = probe_media(mixed)
    assert 4.5 < p.duration < 5.6 and p.height == 360


def test_resize_gif_mute_extract(settings, vid):
    assert probe_media(conv(settings, vid, "resize", height=240)).height == 240
    g = conv(settings, vid, "gif", width=200, fps=8, start=0, end=1)
    assert g.endswith(".gif") and os.path.getsize(g) > 0
    m = probe_media(conv(settings, vid, "mute"))
    assert m.has_video and not m.has_audio
    a = conv(settings, vid, "extract_audio", audio_format="m4a")
    assert a.endswith(".m4a")


def test_image_conversion(settings, tmp_path):
    png = tmp_path / "pic.png"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240",
                    "-frames:v", "1", str(png)], check=True)
    for preset in ("jpg", "webp"):
        out = conv(settings, str(png), "convert", preset)
        assert out.endswith("." + preset) and os.path.getsize(out) > 0


def test_output_never_overwrites_source(settings, vid):
    a = conv(settings, vid, "convert", "mp4_copy")
    b = conv(settings, vid, "convert", "mp4_copy")
    assert a != b and os.path.exists(vid) and os.path.basename(a) == "clip_converted.mp4"


def test_cancel_removes_partial_output(settings, tmp_path):
    src = tmp_path / "long.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30",
                    "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src)],
                   check=True)
    stop = threading.Event()
    job = ConvertJob([str(src)], "convert", "webm")
    settings.use_gpu = False
    threading.Timer(1.5, stop.set).start()
    with pytest.raises(JobCanceled):
        run_job(job, settings, stop)
    assert not os.path.exists(job.output)


def test_queue_runs_batch_and_persists(settings, vid, tmp_path):
    settings.use_gpu = False
    db = Database(tmp_path / "c.db")
    q = ConverterQueue(settings, db)
    events = []
    q.subscribe(lambda e, j: events.append(e))
    jobs = q.add_batch([vid, vid], "extract_audio", options={"audio_format": "mp3"})
    bad = q.add(ConvertJob([str(tmp_path / "missing.mp4")], "convert"))
    assert q.wait_idle(120)
    assert all(j.status == "completed" and os.path.exists(j.output) for j in jobs)
    assert bad.status == "failed"
    assert events.count("completed") == 2
    q.shutdown()
    q2 = ConverterQueue(settings, db)
    assert len(q2.list_jobs()) == 3
    q2.shutdown()


def test_parse_time():
    assert parse_time("1:30") == 90 and parse_time("01:00:01.5") == 3601.5 and parse_time("") is None
