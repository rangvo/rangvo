"""Checks for things a test needs from the PC it runs on, so a test can SKIP with a clear reason when the PC lacks
them (6 Dec 2026). A skip is only for a missing tool: a test that can run is never weakened."""
import functools
import subprocess


@functools.lru_cache(maxsize=None)
def ffmpeg_has_filter(name: str) -> bool:
    """True when the FFmpeg the app uses has the filter / source `name` (e.g. "flite", the built-in voice)."""
    from udp.tools import ffmpeg_exe
    exe = ffmpeg_exe()
    if not exe:
        return False
    try:
        out = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, text=True, errors="replace",
                             timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == name:
            return True
    return False


FLITE_REASON = "this FFmpeg has no 'flite' voice filter (the test makes its speech with it)"
