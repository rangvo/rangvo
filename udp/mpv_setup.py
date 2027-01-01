"""Finds or downloads libmpv (the engine behind the mpv player) for the Player page.

Windows: the free shinchiro build (GitHub) is downloaded once into the app's bin\\ folder
(about 30 MB). It includes FFmpeg, libass (styled subtitles), libdvdnav, libbluray and LuaJIT.
Linux: the distro package (libmpv2). Without libmpv the Player falls back to Qt Multimedia."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import urllib.request
import weakref
from pathlib import Path

from .tools import app_root
from . import __version__ as _V
_UA = f"Rangvo/{_V}"          # (106.1: the name the app gives servers – was the old name)

RELEASES_API = "https://api.github.com/repos/shinchiro/mpv-winbuild-cmake/releases/latest"
# used when the GitHub API is rate-limited (60 requests/hour without login)
PINNED = ("https://github.com/shinchiro/mpv-winbuild-cmake/releases/download/20260921/"
          "mpv-dev-x86_64-20260921-git-e76a35ec95.7z")
# Phase 26: the tested build is what gets installed, and only if it is byte-for-byte that build (SHA-256 computed
# from the release file on 7 Oct 2026). A newer build is only used when this list is updated after testing it.
PINNED_SHA256 = "361392d64a231830ac79d1c0f91ddb68c6a709accd282b2c87b13889d382fdec"
DLL_NAMES = ("libmpv-2.dll", "mpv-2.dll", "mpv-1.dll")

_error: str = ""


def bin_dir() -> Path:
    return app_root() / "bin"


def dll_path() -> Path | None:
    try:                                          # Phase 74: the version chosen in the engine store comes first
        from .engines import engine_file
        chosen = engine_file("mpv", "libmpv-2.dll")
        if chosen is not None:
            return chosen
    except Exception:  # noqa: BLE001
        pass
    for n in DLL_NAMES:
        p = bin_dir() / n
        if p.exists():
            return p
    return None


def pick_asset(assets: list[dict]) -> str | None:
    """The generic x86-64 developer package (the -v3 one needs an AVX2 CPU)."""
    for a in assets:
        n = a.get("name", "")
        if n.startswith("mpv-dev-x86_64-") and not n.startswith("mpv-dev-x86_64-v3") and n.endswith(".7z"):
            return a.get("browser_download_url")
    return None


def latest_url(timeout: float = 20) -> str:
    try:
        req = urllib.request.Request(RELEASES_API, headers={"Accept": "application/vnd.github+json",
                                                            "User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            url = pick_asset(json.load(r).get("assets", []))
            if url:
                return url
    except Exception:  # noqa: BLE001
        pass
    return PINNED


# official stand-alone 7-Zip console program 26.03 (7z archives only, ~600 KB). Phase 26: it is run, so it must be
# exactly that file – any copy whose SHA-256 differs is refused (the 7-zip.org address is used only while it still
# serves the same version).
SEVENZIP_URLS = ("https://github.com/ip7z/7zip/releases/download/26.03/7zr.exe",
                 "https://www.7-zip.org/a/7zr.exe")
SEVENZIP_SHA256 = "ad4c82fadcbdf93c03b4fc440f300509c7d60c5c2f4d183e35d9d70d6957037d"


def _sha256_file(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def find_7zip() -> str | None:
    """A 7-Zip that can unpack the mpv archive (it uses the BCJ2 filter, which py7zr can't read)."""
    exe = ".exe" if sys.platform == "win32" else ""
    for name in ("7zr", "7z", "7za", "7zz"):
        p = bin_dir() / (name + exe)
        if p.exists():
            return str(p)
    for p in (r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
        if os.path.exists(p):
            return p
    for name in ("7z", "7za", "7zr", "7zz"):
        found = shutil.which(name)
        if found:
            return found
    return None


def get_7zr(timeout: float = 60) -> str | None:
    """Download 7zr.exe from 7-zip.org into bin\\ (Windows only)."""
    if sys.platform != "win32":
        return None
    target = bin_dir() / "7zr.exe"
    bin_dir().mkdir(parents=True, exist_ok=True)
    for url in SEVENZIP_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            import hashlib
            if data[:2] == b"MZ" and hashlib.sha256(data).hexdigest() == SEVENZIP_SHA256:
                target.write_bytes(data)
                return str(target)
        except Exception:  # noqa: BLE001
            continue
    return None


def _run_extractor(cmd: list[str]) -> None:
    import subprocess
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", creationflags=_NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or f"exit code {r.returncode}")


def extract_dll(archive: str, dest: Path, fetch_7zip: bool = True) -> Path:
    """Unpack libmpv-2.dll. The official build uses the BCJ2 filter, which py7zr can't read, so real
    extractors go first: 7-Zip installed on the PC, WinRAR, the stand-alone 7zr.exe (downloaded once
    into bin\\), Windows' own tar, and py7zr last."""
    from .tools import winrar_dir
    dest.mkdir(parents=True, exist_ok=True)
    errors = []
    with tempfile.TemporaryDirectory() as tmp:
        def seven_cmd(exe):
            return [exe, "e", "-y", f"-o{tmp}", archive, *DLL_NAMES, "-r"]

        wr = winrar_dir()
        tar = shutil.which("tar") if sys.platform == "win32" else None
        attempts = [  # (name, function returning the command, or None to skip)
            ("7-Zip", lambda: (lambda e: seven_cmd(e) if e else None)(find_7zip())),
            ("WinRAR", lambda: [os.path.join(wr, "WinRAR.exe"), "x", "-ibck", "-y", "-o+", archive,
                                tmp + os.sep] if wr else None),
            ("7zr.exe", lambda: (lambda e: seven_cmd(e) if e else None)(get_7zr() if fetch_7zip else None)),
            ("Windows tar", lambda: [tar, "-xf", archive, "-C", tmp] if tar else None),
        ]
        tried = set()
        for name, make in attempts:
            try:
                cmd = make()
                if not cmd or cmd[0] in tried:
                    continue
                tried.add(cmd[0])
                _run_extractor(cmd)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{name}: {e}")
                continue
            found = _find_dll(tmp, dest)
            if found:
                return found
            errors.append(f"{name}: libmpv-2.dll not found after unpacking")
        try:
            import py7zr
            with py7zr.SevenZipFile(archive) as z:
                names = [n for n in z.getnames() if os.path.basename(n).lower() in DLL_NAMES]
                z.extract(path=tmp, targets=names)
            found = _find_dll(tmp, dest)
            if found:
                return found
        except Exception as e:  # noqa: BLE001
            errors.append(f"py7zr: {str(e)[:160]}")
    raise RuntimeError("Couldn't unpack the player engine. Install 7-Zip (https://7-zip.org) and run setup.bat "
                       "again.\n" + "\n".join(errors))


def _find_dll(folder: str, dest: Path) -> Path | None:
    for root, _d, files in os.walk(folder):
        for f in files:
            if f.lower() in DLL_NAMES:
                target = dest / "libmpv-2.dll"
                shutil.copyfile(os.path.join(root, f), target)
                return target
    return None


def download(progress=None, url: str | None = None) -> Path:
    """Download and install libmpv-2.dll into bin\\. progress(done_bytes, total_bytes).
    Phase 26: the tested, pinned build by default, checked with its SHA-256 (before: whatever was newest)."""
    url = url or PINNED
    fd, tmp = tempfile.mkstemp(suffix=".7z")
    os.close(fd)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        if url == PINNED and _sha256_file(tmp) != PINNED_SHA256:
            raise RuntimeError("The downloaded player engine isn't the tested build (SHA-256 differs) – it was not "
                               "installed. Try again later.")
        return extract_dll(tmp, bin_dir())
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def load():
    """Import python-mpv with our bin\\ folder on the DLL search path. Returns the module or None."""
    global _error
    if sys.platform == "win32":
        p = dll_path()
        d = str(p.parent if p is not None else bin_dir())
        if d not in os.environ.get("PATH", ""):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
        try:
            os.add_dll_directory(d)
        except (OSError, AttributeError):
            pass
    try:
        import mpv  # noqa: WPS433
        return mpv
    except Exception as e:  # noqa: BLE001  (OSError: no libmpv, ImportError: no python-mpv)
        _error = str(e)
        return None


def sound_device() -> bool:
    """Something to hear it with is connected (Windows' own count, asked in no time – it changes with every plug).
    Phase 130; mpv would wait several seconds for a device that isn't there."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        return ctypes.windll.winmm.waveOutGetNumDevs() > 0
    except Exception:  # noqa: BLE001  (can't tell: try, the clock is watched anyway)
        return True


def load_error() -> str:
    return _error


# ------------------------------------------------------------------ players in use (Phase 109)
# python-mpv's commands (stop, seek, loadfile, keypress, show-text …) don't check that the player is still there:
# after terminate() its handle is empty, and a command then hands mpv an empty handle – Windows ends the whole app
# with an access violation (the "player shutdown" crash). Every mpv the app makes is known here, asked whether it
# is still alive before use, and stopped once – all of them before Qt goes away (the app's exit, a test run's end).
_LIVE: weakref.WeakSet = weakref.WeakSet()
_SILENT: weakref.WeakSet = weakref.WeakSet()       # (made to play without sound: tests, a window without a screen)
# 30 Dec 2026: no sound card when a film starts → it goes on without one and can get it later (gui/sound_out.py);
# without this mpv drops the film's sound for good.
KEEP_SOUND = {"audio_fallback_to_null": "yes"}


def track(p, silent: bool = False):
    """Remember a new mpv player (returns it)."""
    if p is not None:
        _LIVE.add(p)
        if silent:
            _SILENT.add(p)
        from . import crash
        crash.step("a player engine (mpv) started")
    return p


def sound_again(only_missing: bool = False) -> int:
    """Every player opens its sound again, the film goes on (never waited for: a Bluetooth speaker can take seconds).
    only_missing: only those that found no sound card. Returns how many were asked."""
    n = 0
    for p in list(_LIVE):
        if not alive(p) or p in _SILENT:
            continue
        try:
            if only_missing and p._get_property("current-ao") != "null":
                continue
            # (the class is asked: a player in the helper answers None for a name it doesn't know, and never waits anyway)
            (p.command_async if hasattr(type(p), "command_async") else p.command)("ao-reload")
            n += 1
        except Exception:  # noqa: BLE001 – (being made or stopped)
            continue
    return n


def alive(p) -> bool:
    """True while this mpv player can still be used: not stopped by us, not shut down by itself."""
    return p is not None and getattr(p, "handle", p) is not None and not getattr(p, "core_shutdown", False)


def stop(p) -> None:
    """Stop one mpv player for good (on the GUI thread). The caller drops its own reference first, so nothing on
    a timer can reach the player while it closes. A player already stopped is left alone."""
    if p is None:
        return
    _LIVE.discard(p)
    if getattr(p, "handle", None) is None:
        return
    with contextlib.suppress(Exception):
        p.terminate()


def stop_all() -> int:
    """Stop every mpv player still open (before Qt and Python close). Returns how many were stopped."""
    n = 0
    for p in list(_LIVE):
        if getattr(p, "handle", None) is not None:
            n += 1
        stop(p)
    return n


if __name__ == "__main__":
    print("Downloading the mpv player engine…")
    last = [-1]

    def show(done, total):
        pct = int(done * 100 / total) if total else 0
        if pct // 10 != last[0]:
            last[0] = pct // 10
            print(f"  {pct}%" + ("  – unpacking…" if pct >= 100 else ""))
    try:
        print("Installed:", download(show))
    except Exception as e:  # noqa: BLE001
        print("  [!]", e)
        sys.exit(1)
