"""Phase 142 step 2: the small picture, the length and the quality of a video in the Downloads list (no Qt in here).

The website's own picture while the video is on its way (its address comes with the video's details); for a finished video
without one, a frame out of the file. Kept as a small JPEG per download in <data>/row_pics, gone when its row is removed.
Everything here can be slow (the internet, a sleeping disk, FFmpeg): only ever called from a background thread."""
from __future__ import annotations

import io
import logging
import os
import re
import subprocess
from pathlib import Path

from . import paths

log = logging.getLogger(__name__)
SIDE = 480                               # the longest side kept: sharp at 240 px on a 200 % screen
FRAME_S = 60                             # FFmpeg gets this long for one frame


def picture_file(item_id: str) -> Path:
    return paths.data_dir() / "row_pics" / (re.sub(r"[^0-9A-Za-z_-]", "", item_id) + ".jpg")


def forget(item_id: str) -> None:
    try:
        picture_file(item_id).unlink(missing_ok=True)
    except OSError:
        log.debug("a row's picture stayed", exc_info=True)


def _keep(data: bytes, item_id: str) -> Path:
    """Any picture -> the row's JPEG. Decoded by Pillow only, with the size limit of `thumbs`."""
    from PIL import Image

    from .thumbs import image_png
    out = picture_file(item_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    with Image.open(io.BytesIO(image_png(data, SIDE))) as im:
        im.convert("RGB").save(tmp, "JPEG", quality=86)
    os.replace(tmp, out)
    return out


def _frame(path: str, seconds: float) -> bytes:
    from .converter import NO_WINDOW
    from .tools import ffmpeg_exe
    exe = ffmpeg_exe()
    if not exe:
        return b""
    at = min(60.0, seconds * 0.1) if seconds > 0 else 0.0
    # (behind whatever the person is doing: one thread, below normal priority on Windows)
    quiet = NO_WINDOW | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    r = subprocess.run([exe, "-v", "error", "-nostdin", "-threads", "1", "-ss", f"{at:.2f}", "-i", path, "-frames:v", "1", "-an", "-sn",
                        "-vf", f"scale={SIDE}:{SIDE}:force_original_aspect_ratio=decrease", "-f", "image2pipe", "-c:v", "png",
                        "-"], capture_output=True, timeout=FRAME_S, creationflags=quiet)
    return r.stdout


def facts_of_file(path: str) -> dict:
    """{"duration", "width", "height"} read from a finished file ({} when it can't be read)."""
    from .converter import probe_media
    try:
        p = probe_media(path)
    except (OSError, ValueError, RuntimeError):
        return {}
    return {"duration": p.duration, "width": p.width, "height": p.height} if p.duration or p.width else {}


def work(item, settings) -> tuple[str, dict]:
    """(the picture's file or "", facts still missing in the item). Never raises for a file or site that won't do."""
    done = item.status == "completed" and bool(item.filename) and os.path.isfile(item.path)
    facts = facts_of_file(item.path) if done and not (item.duration and item.height) else {}
    have = picture_file(item.id)
    if have.is_file():
        return str(have), facts
    ways = []
    if item.thumb_url.lower().startswith(("http://", "https://")) and not item.public_only:
        def site():
            from .grabber import fetch_preview
            return fetch_preview(item.thumb_url, settings, limit=6_000_000)
        ways.append(site)
    if done:
        ways.append(lambda: _frame(item.path, item.duration or facts.get("duration") or 0))
    for way in ways:
        try:
            data = way()
            if data:
                return str(_keep(data, item.id)), facts
        except Exception as e:  # noqa: BLE001 – no picture is no fault: the row shows its icon
            log.info("no picture for a download's row: %s", type(e).__name__)
    return "", facts


# ------------------------------------------------------------------ words
def length_text(seconds: float) -> str:
    s = int(seconds or 0)
    if s <= 0:
        return ""
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def length_words(seconds: float) -> str:
    s = int(seconds or 0)
    parts = [(s // 3600, "h"), (s % 3600 // 60, "min"), (s % 60, "s")]
    return " ".join(f"{n} {u}" for n, u in parts if n)


def quality_text(width: int, height: int) -> str:
    """"1080p" – of an upright video too (1080 × 1920)."""
    side = min(width, height) if width and height else height
    return f"{side}p" if side else ""
