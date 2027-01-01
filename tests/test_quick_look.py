"""30 Dec 2026 – a dropped file is read by the video helper (0.03 s) and no longer by a new ffprobe.exe (0.6 to 13.5 s on his PC).
Both ways must say the same about every kind of file; what the helper can't read goes the old way, with the old words."""
import subprocess

import pytest
from PIL import Image

from udp import vedit as ve
from udp import vhelper
from udp.tools import ffmpeg_exe

VIDEO = ("-f", "lavfi", "-i", "testsrc2=s=322x182:r=30000/1001:d=1")
SOUND = ("-f", "lavfi", "-i", "sine=d=1")


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("kinds")

    def run(*a):
        subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *a], check=True)
    run(*VIDEO, *SOUND, "-pix_fmt", "yuv420p", "-shortest", str(d / "both.mp4"))
    for n in ("both.mkv", "both.mov", "both.avi"):
        run("-i", str(d / "both.mp4"), str(d / n))
    run("-display_rotation", "90", "-i", str(d / "both.mp4"), "-c", "copy", str(d / "turned.mp4"))
    run("-display_rotation", "-90", "-i", str(d / "both.mp4"), "-c", "copy", str(d / "turned.mov"))
    run(*VIDEO, "-pix_fmt", "yuv420p", str(d / "silent.mp4"))
    for n in ("s.wav", "s.m4a", "s.flac", "s.ogg"):
        run(*SOUND, str(d / n))
    im = Image.new("RGB", (120, 80), (200, 30, 40))
    ex = im.getexif()
    ex[274] = 6
    im.save(d / "photo.jpg")
    im.save(d / "photo turned.jpg", exif=ex)
    im.convert("RGBA").save(d / "p.png")
    im.save(d / "p.bmp")
    im.save(d / "p.webp")
    return d


@pytest.fixture(autouse=True)
def with_helper(monkeypatch):
    monkeypatch.delenv("UDP_NO_VIDEO_HELPER", raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    yield


def facts(m):
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in vars(m).items() if k != "id"}


def test_both_ways_say_the_same(files, monkeypatch):
    started, real = [], subprocess.run
    monkeypatch.setattr(ve.subprocess, "run", lambda a, **k: started.append(a[0]) or real(a, **k))
    quick = {f.name: facts(ve.probe(str(f))) for f in sorted(files.iterdir())}
    assert not started                                                   # (no program was started for any of them)
    monkeypatch.setattr(ve, "_quick_look", lambda _p: None)
    old = {f.name: facts(ve.probe(str(f))) for f in sorted(files.iterdir())}
    assert len(started) == len(old) == 16
    assert quick == old
    assert (quick["turned.mp4"]["width"], quick["turned.mp4"]["rotate"]) != (quick["both.mp4"]["width"], 0)
    assert quick["photo turned.jpg"]["width"] == 80


def test_a_broken_file_is_refused_with_the_same_words(files, tmp_path, monkeypatch):
    bad = tmp_path / "broken.mp4"
    bad.write_bytes((files / "both.mp4").read_bytes()[:900])
    with pytest.raises(ValueError) as new:
        ve.probe(str(bad))
    monkeypatch.setattr(ve, "_quick_look", lambda _p: None)
    with pytest.raises(ValueError) as old:
        ve.probe(str(bad))
    assert str(new.value) == str(old.value) and "broken.mp4" in str(new.value)


def test_without_the_helper_it_works_as_before(files, monkeypatch):
    def gone(*_a, **_k):
        raise RuntimeError("no helper")
    monkeypatch.setattr(vhelper, "run_job", gone)
    m = ve.probe(str(files / "both.mp4"))
    assert (m.kind, m.width, m.height, m.has_audio) == ("video", 322, 182, True)
