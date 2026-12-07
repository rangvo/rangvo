"""Locate external tools (FFmpeg, 7-Zip). Bundled copies win over system ones."""
from __future__ import annotations

import functools
import os
import shutil
import sys
from pathlib import Path


def app_root() -> Path:
    if getattr(sys, "frozen", False):          # PyInstaller exe
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_path(rel: str) -> Path:
    """Bundled read-only files (assets). In the PyInstaller build they live in _internal/."""
    base = getattr(sys, "_MEIPASS", None)
    if base and (Path(base) / rel).exists():
        return Path(base) / rel
    return app_root() / rel


def popen(cmd, **kw):
    """subprocess.Popen, safe with a `preexec_fn` (Linux / macOS only – Windows never runs one): the garbage
    collector is off while the child is forked, so the Python code that runs in the child before the program
    starts can't tidy up objects that wait for threads the child doesn't have (a video decoder, Phase 53) – which
    would hang the child for ever."""
    import gc
    import subprocess
    was = gc.isenabled()
    if kw.get("preexec_fn") is not None:
        gc.disable()
    try:
        return subprocess.Popen(cmd, **kw)
    finally:
        if was:
            gc.enable()


def _exe(name: str) -> str:
    return name + ".exe" if sys.platform == "win32" else name


@functools.lru_cache(maxsize=None)
def ffmpeg_exe() -> str | None:
    """Best FFmpeg available: the app's bin\\ copy (full build + ffprobe, from setup.bat),
    then one installed on the PC, then the minimal copy from the imageio-ffmpeg package
    (last resort: it has no ffprobe and some builds are unstable). Phase 74: the version chosen in the engine store
    (Settings → Features & engines – updates and roll backs) comes first."""
    try:
        from .engines import engine_file
        chosen = engine_file("ffmpeg", _exe("ffmpeg"))
        if chosen is not None:
            return str(chosen)
    except Exception:  # noqa: BLE001  (a damaged store never leaves the app without FFmpeg)
        pass
    local = app_root() / "bin" / _exe("ffmpeg")
    if local.exists():
        return str(local)
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and os.path.exists(p):
            return p
    except Exception:  # noqa: BLE001
        pass
    return None


@functools.lru_cache(maxsize=None)
def ffprobe_exe() -> str | None:
    ff = ffmpeg_exe()
    if ff:
        cand = os.path.join(os.path.dirname(ff), _exe("ffprobe"))
        if os.path.exists(cand):
            return cand
    return shutil.which("ffprobe")


def ffmpeg_location_for_ytdlp() -> str | None:
    """yt-dlp wants the folder when ffmpeg+ffprobe sit together, else the ffmpeg file."""
    ff = ffmpeg_exe()
    if not ff:
        return None
    probe = ffprobe_exe()
    if probe and os.path.dirname(probe) == os.path.dirname(ff) and \
            os.path.basename(ff).lower() in ("ffmpeg", "ffmpeg.exe"):
        return os.path.dirname(ff)
    return ff


def winrar_dir() -> str | None:
    """WinRAR's folder (it has WinRAR.exe for 7z/zip/rar and UnRAR.exe for rar)."""
    if sys.platform != "win32":
        return None
    for d in (r"C:\Program Files\WinRAR", r"C:\Program Files (x86)\WinRAR"):
        if os.path.exists(os.path.join(d, "WinRAR.exe")):
            return d
    try:
        import winreg
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WinRAR", 0,
                                    winreg.KEY_READ | view) as k:
                    for name in ("exe64", "exe32"):
                        try:
                            exe = winreg.QueryValueEx(k, name)[0]
                            if exe and os.path.exists(exe):
                                return os.path.dirname(exe)
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    return None


@functools.lru_cache(maxsize=None)
def sevenzip_exe() -> str | None:
    """7-Zip or WinRAR's UnRAR - optional: needed only for .rar and rare 7z files (zip and most 7z work
    without it)."""
    local = app_root() / "bin" / _exe("7z")
    if local.exists():
        return str(local)
    for candidate in (r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
        if os.path.exists(candidate):
            return candidate
    wr = winrar_dir()
    if wr and os.path.exists(os.path.join(wr, "UnRAR.exe")):
        return os.path.join(wr, "UnRAR.exe")
    return shutil.which("7z") or shutil.which("7za") or shutil.which("unrar")


def extract_command(exe: str, archive: str, dest: str, password: str = "") -> list[str]:
    """Command line to unpack everything, for 7-Zip (7z/7za/7zr) or WinRAR (UnRAR.exe / WinRAR.exe)."""
    name = os.path.basename(exe).lower()
    if name.startswith(("unrar", "winrar", "rar")):
        cmd = [exe, "x", "-y", "-o+", f"-p{password or '-'}"]
        if name.startswith("winrar"):
            cmd.append("-ibck")                      # no window
        return cmd + [archive, dest.rstrip("\\/") + os.sep]
    return [exe, "x", "-y", f"-o{dest}", f"-p{password}", archive]
