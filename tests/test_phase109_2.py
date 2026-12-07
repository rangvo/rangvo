"""Card 109.2 – the Player's Blur effect crashed the whole app on pictures 450 pixels wide.

Found on the owner's PC (6 Dec 2026): FFmpeg's gblur inside the shipped libmpv ended the process with an access
violation every time it ran on a 450-pixel-wide picture (the Trim 3 + 4:3 crop of a 640 x 360 video is 450 x 338;
448 and 640 were fine, every other effect was fine). Blur is now FFmpeg's boxblur.
Every effect is played in a player of its own, in a process of its own, with each step printed first – a crash
fails this test and names the effect, instead of ending the test run."""
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from udp import player_core as pc
from udp.mpv_setup import load
from udp.tools import ffmpeg_exe

ROOT = Path(__file__).resolve().parents[1]
needs = pytest.mark.skipif(load() is None or not ffmpeg_exe(), reason="needs libmpv and FFmpeg")


def test_blur_is_boxblur_not_gblur():
    assert pc.EFFECTS["blur"].startswith("boxblur=") and "gblur" not in pc.EFFECTS["blur"]
    assert "boxblur=" in pc.video_filter(pc.VideoFx(effects={"blur"}, trim=3, crop="4/3"))


@pytest.fixture(scope="module")
def wide450(tmp_path_factory):
    out = tmp_path_factory.mktemp("m1092") / "w450.mp4"
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=450x338:rate=25", "-t", "20",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)], check=True)
    return str(out)


def _play_every_effect(video: str, trim: int, crop: str) -> subprocess.CompletedProcess:
    chains = {k: pc.video_filter(pc.VideoFx(effects={k}, trim=trim, crop=crop)) for k in pc.EFFECTS}
    code = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(ROOT)!r})
        from udp.mpv_setup import load
        p = load().MPV(vo="null", ao="null", keep_open="yes")
        p.play({video!r})
        p.wait_until_playing(timeout=10)
        for key, vf in {chains!r}.items():
            print("effect", key, flush=True)
            p.vf = vf
            time.sleep(0.6)
        moving = (p.time_pos or 0) > 1.0
        p.terminate()
        print("all played" if moving else "stuck", flush=True)
    """)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)


@needs
def test_every_effect_plays_on_a_450_wide_picture(wide450):
    r = _play_every_effect(wide450, 0, "")
    assert r.returncode == 0 and "all played" in r.stdout, (r.returncode, r.stdout[-600:], r.stderr[-600:])


@needs
def test_every_effect_plays_after_trim_and_the_4_3_crop(sample_video):
    r = _play_every_effect(str(sample_video), 3, "4/3")
    assert r.returncode == 0 and "all played" in r.stdout, (r.returncode, r.stdout[-600:], r.stderr[-600:])
