"""Keeping the app healthy (Phase 45): leftovers after a crash, what's installed, where the space goes.

* `stale_temp()` – the app's own temporary folders and files (`udp_*` in the system temp folder). Each is normally
  removed when its job ends; a crash or power cut leaves them behind. One kind (`udp_cookies_*.txt`) can hold a
  website login, so leftovers are a privacy matter too. `startup_sweep()` removes the ones older than 2 hours each
  time the app starts (nothing of the current session is that old).
* `converter_fragments()` – unfinished converter outputs (`name.udp-part.mp4`, see converter.part_name) that a
  crash left behind.
* `remove()` – deletes a list of leftovers, re-checking every path against the rules first (it never deletes
  anything that isn't one of the app's own leftovers, and never follows a link).
* `components()` – what the app is built with and whether each part is there (the Updates & health panel).
* `storage()` – how much space the app's data folder uses, part by part.

Only the app's own leftovers are ever deleted: the download folder is not swept (unfinished downloads there are
kept for resuming, and other programs' files are never touched).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass

TEMP_PREFIX = "udp_"
STARTUP_MIN_AGE_H = 2.0
SESSION_START = time.time()     # imported at start-up (main.py's sweep); what's newer may still be in use
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


@dataclass
class Leftover:
    path: str
    size: int
    what: str            # "temp" | "converter"
    age_h: float = 0.0


@dataclass
class Component:
    name: str
    version: str
    ok: bool
    detail: str = ""
    optional: bool = False


# ------------------------------------------------------------------ sizes and ages
def _size(path: str) -> int:
    try:
        if os.path.islink(path):
            return 0
        if os.path.isfile(path):
            return os.path.getsize(path)
        total = 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def _age_h(path: str, now: float) -> float:
    """Hours since anything in it last changed (the folder itself or what's directly inside)."""
    try:
        newest = os.path.getmtime(path)
        if os.path.isdir(path):
            for n in os.listdir(path):
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(path, n)))
                except OSError:
                    pass
        return max(0.0, (now - newest) / 3600)
    except OSError:
        return 0.0


# ------------------------------------------------------------------ leftovers
def _is_temp_leftover(path: str, folder: str) -> bool:
    return (os.path.basename(path).startswith(TEMP_PREFIX) and not os.path.islink(path)
            and os.path.normcase(os.path.dirname(os.path.abspath(path))) == os.path.normcase(os.path.abspath(folder)))


def _is_fragment(path: str) -> bool:
    from .converter import PART_TAG
    name = os.path.basename(path)
    return PART_TAG + "." in name and os.path.isfile(path) and not os.path.islink(path)


def stale_temp(min_age_hours: float = STARTUP_MIN_AGE_H, folder: str | None = None,
               now: float | None = None) -> list[Leftover]:
    folder = folder or tempfile.gettempdir()
    now = now or time.time()
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        p = os.path.join(folder, name)
        if not _is_temp_leftover(p, folder):
            continue
        age = _age_h(p, now)
        if age >= min_age_hours:
            out.append(Leftover(p, _size(p), "temp", age))
    return out


def converter_fragments(jobs=(), folders=()) -> list[Leftover]:
    """Unfinished converter outputs: those of jobs that aren't running, and any found in the given folders."""
    from .converter import PART_TAG, part_name
    seen, out = set(), []

    def add(p):
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen and _is_fragment(p):
            seen.add(key)
            out.append(Leftover(p, _size(p), "converter", _age_h(p, time.time())))
    for j in jobs:
        if getattr(j, "status", "") != "running" and getattr(j, "output", ""):
            add(part_name(j.output))
    for f in folders:
        try:
            for n in os.listdir(f):
                if PART_TAG + "." in n:
                    add(os.path.join(f, n))
        except OSError:
            pass
    return out


def remove(leftovers: list[Leftover], temp_folder: str | None = None) -> tuple[int, int, list[str]]:
    """Delete them. Returns (how many, bytes freed, problems). Each path is checked again first."""
    temp_folder = temp_folder or tempfile.gettempdir()
    n = freed = 0
    problems = []
    for lo in leftovers:
        p = lo.path
        allowed = _is_temp_leftover(p, temp_folder) if lo.what == "temp" else (lo.what == "converter" and _is_fragment(p))
        if not allowed or not os.path.lexists(p):
            continue
        size = _size(p)
        try:
            if os.path.isdir(p):
                shutil.rmtree(p)
            else:
                os.remove(p)
            n += 1
            freed += size
        except OSError as e:
            problems.append(f"{os.path.basename(p)}: {e.strerror or e}")   # e.g. still open in another program
    return n, freed, problems


def session_age_h(now: float | None = None) -> float:
    return max(0.0, ((now or time.time()) - SESSION_START) / 3600)


def find_leftovers(jobs=(), folders=()) -> list[Leftover]:
    """For the Updates & health panel: temp leftovers from earlier sessions (nothing this session touched – a CD rip
    in the playlist or a comic being read stays) and unfinished converter outputs."""
    return stale_temp(max(STARTUP_MIN_AGE_H, session_age_h() + 0.01)) + converter_fragments(jobs, folders)


def startup_sweep() -> tuple[int, int]:
    """Called once at start-up (in the background): remove the app's own stale temp leftovers."""
    try:
        n, freed, _p = remove(stale_temp())
        return n, freed
    except Exception:  # noqa: BLE001 - housekeeping must never stop the app from starting
        return 0, 0


# ------------------------------------------------------------------ what's installed
def _ffmpeg_version() -> tuple[str, bool]:
    from .tools import ffmpeg_exe
    exe = ffmpeg_exe()
    if not exe:
        return "", False
    try:
        r = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=20,  # noqa: S603
                           creationflags=NO_WINDOW)
        m = re.search(r"ffmpeg version (\S+)", r.stdout or "")
        return (m.group(1) if m else "installed"), True
    except (OSError, subprocess.SubprocessError):
        return "", False


def components() -> list[Component]:
    """Each part the app relies on: its version, and whether it's there. Slow-ish (starts a few programs) – run it
    off the window thread."""
    from . import __version__
    out = [Component("Rangvo", __version__, True)]

    def safe(name, fn, optional=False):
        try:
            version, ok, detail = fn()
        except Exception as e:  # noqa: BLE001
            version, ok, detail = "", False, str(e)[:120]
        out.append(Component(name, version or ("–" if not ok else "installed"), ok, detail, optional))

    def ytdlp():
        from .engine.media_engine import ytdlp_version
        v = ytdlp_version()
        return v, v not in ("", "?"), "video sites – update it when a site stops working"

    def gallery():
        from .engine import gallery_engine as g
        if not g.available():
            return "", False, "photo galleries – missing; run setup.bat"
        return g.version(), True, "photo galleries"

    def ffmpeg():
        v, ok = _ffmpeg_version()
        return v, ok, "converting, merging video and audio, music tags" if ok else "missing – run setup.bat"

    def mpv():
        from .mpv_setup import dll_path
        p = dll_path()
        return ("installed" if p else ""), bool(p), "the Player engine" if p else "missing – the Player sets it up"

    def torrent():
        from .engine import torrent_engine as t
        if not t.available():
            return "", False, "torrents – missing; run setup.bat (needs Python 3.11–3.13)"
        import libtorrent as lt
        return str(getattr(lt, "__version__", "installed")), True, "torrents"

    def tess():
        from . import paths
        d = paths.data_dir() / "tessdata"
        langs = sorted(p.stem for p in d.glob("*.traineddata")) if d.is_dir() else []
        return (f"{len(langs)} language(s)" if langs else ""), True, (
            ", ".join(langs[:8]) + (" …" if len(langs) > 8 else "") if langs
            else "OCR languages are fetched the first time you use OCR")

    def calibre():
        from .ebook_convert import calibre_exe
        p = calibre_exe()
        return ("installed" if p else "not installed"), bool(p), (
            "Kindle AZW3 / MOBI output" if p else "optional – only for Kindle AZW3 / MOBI files (calibre-ebook.com)")

    def defender():
        from .safescan import available
        ok = available()
        return ("available" if ok else "not available"), ok, (
            "scans downloaded programs" if ok else "optional – another antivirus, or not Windows")

    safe("yt-dlp", ytdlp)
    safe("gallery-dl", gallery)
    safe("FFmpeg", ffmpeg)
    safe("mpv (Player)", mpv)
    safe("libtorrent", torrent)
    safe("Tesseract OCR", tess, optional=True)
    safe("Calibre", calibre, optional=True)
    safe("Windows Defender", defender, optional=True)
    return out


# ------------------------------------------------------------------ where the space goes
_AREAS = [("ai", "AI reading models"), ("tessdata", "OCR languages"), ("mpv", "Player engine"),
          ("gallery-dl", "gallery-dl"), ("covers", "Book covers"), ("subtitles", "Subtitles"),
          ("iptv", "TV guide and channel logos"), ("torrents", "Torrent resume data"),
          ("video_editor", "Video editor projects and auto-saves"), ("articles", "Saved-article work files"),
          ("cast", "Casting"), ("ui", "Window layout")]


def storage() -> list[tuple[str, str, int]]:
    """[(what, folder, bytes)] for the app's data folder, biggest first (only parts that exist)."""
    from . import paths
    base = paths.data_dir()
    out = []
    for sub, label in _AREAS:
        p = base / sub
        if p.exists():
            out.append((label, str(p), _size(str(p))))
    known = {sub for sub, _l in _AREAS}
    rest = 0
    try:
        for entry in base.iterdir():
            if entry.name not in known:
                rest += _size(str(entry))
    except OSError:
        pass
    out.append(("Settings, download list, library, logs", str(base), rest))
    return sorted(out, key=lambda t: -t[2])


def human(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"
