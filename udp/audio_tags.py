"""Audio tags and cover art (Phase 44) – with the FFmpeg the app already ships; no new library.

Reads and writes title, artist, album, album artist, year, track, disc, genre, composer and comment, and the
embedded cover picture, for MP3, M4A / M4B, FLAC, OGG, Opus and WMA (WMA: tags only).

How it stays safe for your files:
  * FFmpeg only re-packs the file (`-c copy`) – the sound itself is never re-encoded, so nothing is lost;
  * the result is written to a temporary file next to the original, checked (it must still be audio, with the same
    length), and only then put in the original's place – a failure leaves the original untouched;
  * the original's "modified" date is kept, so players that sort by date added don't reshuffle your library;
  * an existing cover is carried over on every edit (FFmpeg would otherwise drop it).

Format details that matter (measured, Phase 44): Ogg / Opus keep their tags per stream, so tags are written both
globally and on the audio stream; their cover is stored the Ogg way, as a METADATA_BLOCK_PICTURE comment, while
MP3 / M4A / FLAC take it as an attached picture.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile

from .tools import ffmpeg_exe, ffprobe_exe

FIELDS = [("title", "Title"), ("artist", "Artist"), ("album", "Album"), ("album_artist", "Album artist"),
          ("date", "Year"), ("track", "Track"), ("disc", "Disc"), ("genre", "Genre"), ("composer", "Composer"),
          ("comment", "Comment")]
FIELD_KEYS = [k for k, _l in FIELDS]
TAG_EXTS = {".mp3", ".m4a", ".m4b", ".flac", ".ogg", ".oga", ".opus", ".wma"}
COVER_EXTS = {".mp3", ".m4a", ".m4b", ".flac", ".ogg", ".oga", ".opus"}
_OGG = {".ogg", ".oga", ".opus"}
_READ = {"album_artist": ("album_artist", "albumartist", "album artist"), "date": ("date", "year"),
         "track": ("track", "tracknumber"), "disc": ("disc", "discnumber"), "comment": ("comment", "description")}
MAX_COVER_SIDE = 1400            # bigger covers are scaled down (every copy of the song carries it)
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class TagError(Exception):
    pass


def can_tag(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in TAG_EXTS


def can_cover(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in COVER_EXTS


def _run(cmd: list[str], timeout: int = 180):
    """Run FFmpeg / ffprobe (bytes out). Kept tiny so tests can stand in for it."""
    return subprocess.run(cmd, capture_output=True, timeout=timeout,  # noqa: S603 (fixed programs, args only)
                          creationflags=NO_WINDOW)


def _last_line(raw: bytes) -> str:
    lines = [ln for ln in (raw or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
    return lines[-1][:200] if lines else ""


def _tool(exe: str | None, name: str) -> str:
    if not exe:
        raise TagError(f"{name} is missing – run setup.bat once to fetch it")
    return exe


# ------------------------------------------------------------------ reading
def read(path: str) -> dict:
    """{"tags": {field: value}, "has_cover": bool, "duration": seconds}."""
    exe = _tool(ffprobe_exe(), "ffprobe")
    r = _run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path], 60)
    if r.returncode != 0:
        raise TagError(f"Can't read {os.path.basename(path)}: {_last_line(r.stderr) or 'not an audio file'}")
    try:
        d = json.loads(r.stdout.decode("utf-8", "replace"))
    except ValueError as e:
        raise TagError(f"Can't read {os.path.basename(path)}") from e
    streams = d.get("streams") or []
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise TagError(f"{os.path.basename(path)} has no sound in it")
    raw: dict = {}
    for s in streams:
        if s.get("codec_type") == "audio":
            raw.update({str(k).lower(): v for k, v in (s.get("tags") or {}).items()})
    raw.update({str(k).lower(): v for k, v in ((d.get("format") or {}).get("tags") or {}).items()})
    tags = {}
    for key in FIELD_KEYS:
        for name in _READ.get(key, (key,)):
            if raw.get(name):
                tags[key] = str(raw[name])
                break
    has_cover = any(s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic")
                    for s in streams)
    try:
        duration = float((d.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return {"tags": tags, "has_cover": has_cover, "duration": duration}


def read_cover(path: str) -> bytes | None:
    """The embedded cover picture (JPEG/PNG bytes), or None."""
    exe = _tool(ffmpeg_exe(), "FFmpeg")
    r = _run([exe, "-v", "error", "-i", path, "-map", "0:v:0", "-c", "copy", "-f", "image2pipe", "-"], 60)
    data = r.stdout if r.returncode == 0 else b""
    return data if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" else None


# ------------------------------------------------------------------ the cover picture
def prepare_cover(data: bytes) -> tuple[bytes, str, int, int]:
    """Any picture → (JPEG or PNG bytes, mime, width, height); very large ones are scaled down."""
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception as e:  # noqa: BLE001
        raise TagError("That file isn't a picture the app can read") from e
    w, h = im.size
    is_jpeg, is_png = data[:3] == b"\xff\xd8\xff", data[:8] == b"\x89PNG\r\n\x1a\n"
    if (is_jpeg or is_png) and max(w, h) <= MAX_COVER_SIDE:
        return data, ("image/jpeg" if is_jpeg else "image/png"), w, h
    if max(w, h) > MAX_COVER_SIDE:
        im.thumbnail((MAX_COVER_SIDE, MAX_COVER_SIDE))
    out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=90)
    return out.getvalue(), "image/jpeg", im.size[0], im.size[1]


def _picture_block(data: bytes, mime: str, w: int, h: int) -> str:
    """The FLAC/Ogg METADATA_BLOCK_PICTURE (front cover), base64 – how Ogg and Opus files carry a cover."""
    m = mime.encode()
    block = (struct.pack(">I", 3) + struct.pack(">I", len(m)) + m + struct.pack(">I", 0)
             + struct.pack(">IIII", w, h, 24, 0) + struct.pack(">I", len(data)) + data)
    return base64.b64encode(block).decode()


def _clean(value) -> str:
    s = str(value if value is not None else "")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)          # no control characters (newlines are fine)
    return s.strip()[:1000]


# ------------------------------------------------------------------ writing
def write(path: str, changes: dict, cover: bytes | None = None, remove_cover: bool = False) -> None:
    """Change the given tags ("" clears one) and/or the cover; everything else stays as it was."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in TAG_EXTS:
        raise TagError(f"{ext or 'This file'} can't hold tags")
    unknown = set(changes) - set(FIELD_KEYS)
    if unknown:
        raise TagError(f"Unknown tag: {', '.join(sorted(unknown))}")
    if (cover is not None or remove_cover) and ext not in COVER_EXTS:
        raise TagError(f"{ext.lstrip('.').upper()} files can't hold a cover picture")
    if not changes and cover is None and not remove_cover:
        return
    before = read(path)
    exe = _tool(ffmpeg_exe(), "FFmpeg")
    keep = before["has_cover"] and cover is None and not remove_cover
    stem = os.path.splitext(path)[0]
    tmp_out = f"{stem}.udp-tags-tmp{ext}"
    cover_file = ""
    cmd = [exe, "-v", "error", "-y", "-i", path]
    try:
        if ext in _OGG:
            pic = cover if cover is not None else (read_cover(path) if keep else None)
            cmd += ["-map", "0:a", "-c", "copy"]
            if pic:
                cmd += ["-metadata", f"METADATA_BLOCK_PICTURE={_picture_block(*prepare_cover(pic))}"]
        elif cover is not None:
            data, mime, _w, _h = prepare_cover(cover)
            fd, cover_file = tempfile.mkstemp(suffix=".png" if mime == "image/png" else ".jpg", prefix="udp_cover_")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            cmd += ["-i", cover_file, "-map", "0:a", "-map", "1:0", "-c", "copy", "-disposition:v:0", "attached_pic"]
            if ext == ".mp3":
                cmd += ["-metadata:s:v:0", "title=Album cover", "-metadata:s:v:0", "comment=Cover (front)"]
        elif keep:
            cmd += ["-map", "0:a", "-map", "0:v:0", "-c", "copy", "-disposition:v:0", "attached_pic"]
        else:
            cmd += ["-map", "0:a", "-c", "copy"]
        if ext == ".mp3":
            cmd += ["-id3v2_version", "3"]                   # the version Windows Explorer and most players read
        for key, value in changes.items():
            v = _clean(value)
            cmd += ["-metadata", f"{key}={v}", "-metadata:s:a:0", f"{key}={v}"]   # Ogg keeps tags per stream
        cmd.append(tmp_out)
        r = _run(cmd, 600)
        if r.returncode != 0 or not os.path.isfile(tmp_out) or os.path.getsize(tmp_out) == 0:
            raise TagError(f"Couldn't save the tags: {_last_line(r.stderr) or 'FFmpeg failed'}")
        after = read(tmp_out)                              # the new file must still be the same sound
        if before["duration"] and after["duration"] and \
                abs(after["duration"] - before["duration"]) > max(1.0, before["duration"] * 0.02):
            raise TagError("The re-packed file came out a different length – nothing was changed")
        st = os.stat(path)
        try:
            os.replace(tmp_out, path)
        except PermissionError as e:
            raise TagError(f"{os.path.basename(path)} is open in another program (the Player?) – close it and "
                           "try again") from e
        try:
            os.utime(path, (st.st_atime, st.st_mtime))     # keep "date modified": libraries don't reshuffle
        except OSError:
            pass
    finally:
        for p in (tmp_out, cover_file):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


def write_many(paths: list[str], changes: dict, cover: bytes | None = None, remove_cover: bool = False,
               progress=None) -> list[tuple[str, str]]:
    """The same changes for several files (an album). Returns [(path, error or "")] – one bad file doesn't stop
    the others."""
    out = []
    for i, p in enumerate(paths):
        try:
            write(p, changes, cover if can_cover(p) else None, remove_cover and can_cover(p))
            out.append((p, ""))
        except (TagError, OSError, subprocess.SubprocessError) as e:
            out.append((p, str(e)))
        if progress is not None:
            progress((i + 1) / max(len(paths), 1))
    return out


def guess_from_name(path: str) -> dict:
    """"01 - Artist - Song Title [dQw4w9WgXcQ].mp3" → {"track": "1", "artist": "Artist", "title": "Song Title"}."""
    stem = os.path.splitext(os.path.basename(path or ""))[0]
    stem = re.sub(r"\s*\[[A-Za-z0-9_-]{11}\]\s*$", "", stem)                 # a YouTube id yt-dlp added
    stem = re.sub(r"\s*[(\[](official|lyric|lyrics|audio|video|hd|hq)[^)\]]*[)\]]", "", stem, flags=re.I)
    out = {}
    m = re.match(r"^\s*(\d{1,3})\s*[.\-_)]\s*(.+)$", stem)
    if m:
        out["track"] = str(int(m.group(1)))
        stem = m.group(2)
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", stem) if p.strip()]
    if len(parts) >= 2:
        out["artist"], out["title"] = parts[0], " - ".join(parts[1:])
    elif parts:
        out["title"] = parts[0]
    return out
