"""Phase 74 – the shared engines: the big parts several packs use, installed once, kept in versions, updated by a rule
(Automatic / Tell me / Only when I ask) and rolled back when a new version misbehaves.

Engines (ENGINES):
* **FFmpeg**, the **mpv player engine** and (Phase 126) **Deno** – yt-dlp's JavaScript runtime for YouTube –
  downloaded programs. Only *tested* builds are installed (the catalogue
  `BUILDS`: the address and the SHA-256 of each build – the Phase 26 rule: nothing unchecked is ever run). Each
  version lives in its own folder, `engines/<engine>/<version>/`, and `engines/<engine>/state.json` says which one is
  in use ("current") and which one was in use before ("previous" – what Roll back returns to). A copy that setup.bat
  put into `bin\\` (before Phase 74) counts as the version "bin": it stays usable and can be rolled back to.
* **yt-dlp** and **gallery-dl** – Python packages that change often. Updating them is what "Update yt-dlp" did
  before (media_engine / gallery_engine); now the version in use first is remembered, so Roll back can return to it
  (from source: pip installs that version again; the .exe: the copy built into the app is used again).
* **OCR languages**, the **PaddleOCR reader** (handwriting and – Phase 75 – photos of print; the ONNX runtime with its models) and **Speech models** (Whisper) –
  data and packages without versions of their own: they can be fetched and (the data) removed, not rolled back.

Downloads and unpacking run in the helper process (pdf_jobs: the job "engine_install") – a hang or a crash there
can't take the window down, and Stop ends it at once.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .tools import app_root
from . import __version__ as _V
_UA = f"Rangvo/{_V}"          # (106.1: the name the app gives servers – was the old name)

UA = {"User-Agent": _UA}
POLICIES = {"auto": "Automatically", "notify": "Tell me first", "manual": "Only when I ask"}
CHECK_EVERY_H = 24                 # online checks (yt-dlp, gallery-dl) at most once a day


class EngineError(Exception):
    pass


@dataclass(frozen=True)
class Build:
    version: str
    url: str
    sha256: str
    kind: str                      # "zip" | "7z"
    files: tuple                   # ((name inside the archive, name in the engine's folder), …)
    platform: str = "win32"


@dataclass(frozen=True)
class EngineInfo:
    id: str
    name: str
    what: str
    kind: str                      # "download" | "python" | "data"
    mb: int                        # about how much it downloads
    main_file: str = ""            # (download engines) the file that must be there


@dataclass
class EngineState:
    id: str
    name: str
    what: str
    kind: str
    present: bool
    version: str = ""
    where: str = ""
    size: int = 0
    newest: str = ""               # the newest tested build (download engines) / found online (python engines)
    can_update: bool = False
    can_roll_back: bool = False
    previous: str = ""
    note: str = ""
    used_by: list = field(default_factory=list)


def _exe(name: str) -> str:
    return name + ".exe" if sys.platform == "win32" else name


ENGINES: dict[str, EngineInfo] = {e.id: e for e in (
    EngineInfo("ffmpeg", "FFmpeg", "converting, merging video and sound, the editor's export, recordings",
               "download", 100, _exe("ffmpeg")),
    EngineInfo("mpv", "Player engine (mpv)", "the Player: equalizer, styled subtitles, DVD, filters",
               "download", 30, "libmpv-2.dll"),
    EngineInfo("deno", "JavaScript runtime (Deno)", "YouTube – yt-dlp solves YouTube's player challenges with it",
               "download", 45, _exe("deno")),                                  # Phase 126
    EngineInfo("ytdlp", "yt-dlp", "video sites – update it when a site stops working", "python", 3),
    EngineInfo("gallerydl", "gallery-dl", "photo galleries", "python", 1),
    EngineInfo("ocr", "OCR languages", "reading text in scans (Tesseract languages; English first)", "data", 4),
    EngineInfo("handwriting", "PaddleOCR reader", "handwriting, and photos of printed pages (OCR's Auto) "
               "– PP-OCR models with the ONNX runtime", "python", 80),
    EngineInfo("voice", "Speech models", "speech to text and subtitles in the video editor (Whisper base)",
               "data", 145),
    EngineInfo("reading_voice", "Natural reading voice", "the Reader's Read aloud – a voice that sounds like a "
               "person reading (Kokoro; English and Hindi)", "data", 354),
    EngineInfo("fill", "Better fill (LaMa)", "Erase area on scans – paper, lines and photos continue through the "
               "area (OpenCV Zoo's LaMa, on the processor)", "data", 93),        # Phase 104
    EngineInfo("photo", "Photo enhancer models", "Images → Enhance – detail and noise (Real-ESRGAN), faces "
               "(GFPGAN), face finder, old-photo damage finder; on the processor", "data", 586),   # Phase 113
)}

# The tested builds (oldest first; the last one is the newest). To move to a newer build: test it, then add a line
# here with its address and SHA-256 – the app offers it to everyone by their update rule.
BUILDS: dict[str, list[Build]] = {
    "ffmpeg": [Build("8.0.1",
                     "https://github.com/GyanD/codexffmpeg/releases/download/8.0.1/ffmpeg-8.0.1-essentials_build.zip",
                     "e2aaeaa0fdbc397d4794828086424d4aaa2102cef1fb6874f6ffd29c0b88b673", "zip",
                     (("ffmpeg.exe", "ffmpeg.exe"), ("ffprobe.exe", "ffprobe.exe"), ("LICENSE", "FFmpeg-LICENSE.txt"),
                      ("README.txt", "FFmpeg-README.txt")))],
    "mpv": [Build("20260921",
                  "https://github.com/shinchiro/mpv-winbuild-cmake/releases/download/20260921/"
                  "mpv-dev-x86_64-20260921-git-e76a35ec95.7z",
                  "361392d64a231830ac79d1c0f91ddb68c6a709accd282b2c87b13889d382fdec", "7z",
                  (("libmpv-2.dll", "libmpv-2.dll"),))],
    # Phase 126: Deno (MIT) – the official Windows build; SHA-256 = the release's own deno-…-msvc.zip.sha256sum
    "deno": [Build("2.9.9",
                   "https://github.com/denoland/deno/releases/download/v2.9.9/deno-x86_64-pc-windows-msvc.zip",
                   "efdeb5d780faba02b4af2dddaaae6b360c188f97f0e43774df56e0240b7aeade", "zip",
                   (("deno.exe", "deno.exe"),))],
}
# what a copy in bin\ (made by setup.bat, which installs only the tested build since Phase 26) is a version of
LEGACY_VERSION = {"mpv": "20260921"}
PY_DIST = {"ytdlp": "yt-dlp", "gallerydl": "gallery-dl"}


# ------------------------------------------------------------------ the versioned store
def store_dir() -> Path:
    return app_root() / "engines"


def bin_dir() -> Path:
    return app_root() / "bin"


def _state_file(eid: str) -> Path:
    return store_dir() / eid / "state.json"


def state(eid: str) -> dict:
    try:
        d = json.loads(_state_file(eid).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(eid: str, st: dict) -> None:
    f = _state_file(eid)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, f)


def _legacy_file(eid: str) -> Path | None:
    """The copy setup.bat put into bin\\ (before Phase 74)."""
    info = ENGINES[eid]
    names = (info.main_file,) if eid != "mpv" else ("libmpv-2.dll", "mpv-2.dll", "mpv-1.dll")
    for n in names:
        p = bin_dir() / n
        if p.is_file():
            return p
    return None


def _version_dir(eid: str, version: str) -> Path:
    return store_dir() / eid / version


def _has(eid: str, version: str) -> bool:
    if version == "bin":
        return _legacy_file(eid) is not None
    return bool(version) and (_version_dir(eid, version) / ENGINES[eid].main_file).is_file()


def current_version(eid: str) -> str:
    """The version in use: the store's current one, else the bin\\ copy ("bin"), else ""."""
    cur = state(eid).get("current", "")
    if cur and _has(eid, cur):
        return cur
    return "bin" if _legacy_file(eid) is not None else ""


def engine_file(eid: str, name: str) -> Path | None:
    """A file of the engine version in use – None when the store has none (the callers then look in bin\\, on the
    PC…, as before)."""
    cur = current_version(eid)
    if not cur:
        return None
    if cur == "bin":
        p = bin_dir() / name
        return p if p.is_file() else (_legacy_file(eid) if name == ENGINES[eid].main_file else None)
    p = _version_dir(eid, cur) / name
    return p if p.is_file() else None


def versions(eid: str) -> list[str]:
    out = []
    d = store_dir() / eid
    if d.is_dir():
        out = sorted(x.name for x in d.iterdir() if x.is_dir() and not x.name.startswith(".") and _has(eid, x.name))
    if _legacy_file(eid) is not None:
        out.append("bin")
    return out


def _shown(eid: str, v: str) -> str:
    if v == "bin":
        return LEGACY_VERSION.get(eid) or _ffmpeg_version_of(_legacy_file(eid)) or "the copy from setup"
    return v


_WINDOWS = sys.platform == "win32"


def _is_program(path) -> bool:
    """A real Windows program file (it says so itself: "MZ" … "PE"). Phase 132: Windows answers the start of a damaged
    or half-copied .exe with a message box, and Rangvo waited until somebody clicked it away."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if len(head) < 64 or head[:2] != b"MZ":
                return False
            f.seek(int.from_bytes(head[60:64], "little"))
            return f.read(4) == b"PE\0\0"
    except (OSError, ValueError):
        return False


def _ffmpeg_version_of(path) -> str:
    if not path or (_WINDOWS and not _is_program(path)):
        return ""
    import subprocess
    try:
        r = subprocess.run([str(path), "-version"], capture_output=True, text=True, timeout=20,   # noqa: S603
                           creationflags=0x08000000 if sys.platform == "win32" else 0)
        m = re.search(r"version (\d[\w.]*?)(?:-|\s)", r.stdout or "")
        return m.group(1) if m else ""
    except (OSError, ValueError, Exception):  # noqa: BLE001
        return ""


def newest_build(eid: str) -> Build | None:
    builds = [b for b in BUILDS.get(eid, []) if b.platform == sys.platform or os.environ.get("UDP_ENGINE_ANY_OS")]
    return builds[-1] if builds else None


def _build(eid: str, version: str | None) -> Build:
    builds = [b for b in BUILDS.get(eid, []) if b.platform == sys.platform or os.environ.get("UDP_ENGINE_ANY_OS")]
    if not builds:
        raise EngineError(f"{ENGINES[eid].name} isn't downloaded for this system – the one installed on the PC is "
                          "used")
    if version is None:
        return builds[-1]
    for b in builds:
        if b.version == version:
            return b
    raise EngineError(f"{ENGINES[eid].name} {version} isn't a tested build")


# ------------------------------------------------------------------ downloading (runs in the helper process)
def _fetch(url: str, dest: str, sha256: str, progress=None, timeout: float = 60) -> None:
    req = urllib.request.Request(url, headers=UA)
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:   # noqa: S310 (fixed addresses)
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if progress and total:
                progress(min(0.9, 0.9 * done / total))
    if h.hexdigest() != sha256.lower():
        raise EngineError("The download isn't the tested build (its SHA-256 differs) – nothing was installed.")


def _unpack(b: Build, archive: str, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if b.kind == "zip":
        with zipfile.ZipFile(archive) as z:
            names = z.namelist()
            for n_file, (inside, out) in enumerate(b.files):
                hit = next((n for n in names if n.rsplit("/", 1)[-1] == inside and "/doc/" not in n), None)
                if hit is None:
                    if n_file == 0 or out.lower().endswith((".exe", ".dll")):     # (the programs must be there)
                        raise EngineError(f"{inside} isn't in the download")
                    continue                                                   # (a licence / readme may not be)
                with z.open(hit) as src, open(dest / out, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    elif b.kind == "7z":
        from .mpv_setup import extract_dll
        extract_dll(archive, dest)
    else:
        raise EngineError(f"unknown archive kind {b.kind}")
    if os.name != "nt":
        for _inside, out in b.files:
            p = dest / out
            if p.is_file() and not out.endswith((".txt", ".dll")):
                p.chmod(0o755)


def install(engine: str, version: str | None = None, progress=None) -> str:
    """Download a tested build, check it, unpack it into its own version folder and make it the one in use (the one
    used before becomes "previous"). For data / Python engines: fetch them (see fetch_other)."""
    if ENGINES[engine].kind != "download":
        return fetch_other(engine, progress)
    b = _build(engine, version)
    cur = current_version(engine)
    final = _version_dir(engine, b.version)
    if _has(engine, b.version) and cur == b.version:
        return f"{ENGINES[engine].name} {b.version} is already in use."
    if not _has(engine, b.version):
        base = store_dir() / engine
        base.mkdir(parents=True, exist_ok=True)
        part = base / f".part-{b.version}"
        shutil.rmtree(part, ignore_errors=True)
        fd, tmp = tempfile.mkstemp(prefix="udp_engine_", suffix="." + b.kind)
        os.close(fd)
        try:
            _fetch(b.url, tmp, b.sha256, progress)
            _unpack(b, tmp, part)
            if not (part / ENGINES[engine].main_file).is_file():
                raise EngineError(f"{ENGINES[engine].main_file} isn't in the download")
            shutil.rmtree(final, ignore_errors=True)
            os.replace(part, final)
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    st = state(engine)
    st["previous"] = cur if cur and cur != b.version else st.get("previous", "")
    st["current"] = b.version
    st["changed"] = time.time()
    _write_state(engine, st)
    _prune(engine)
    if progress:
        progress(1.0)
    return f"{ENGINES[engine].name} {b.version} installed" + (" – restart the app to use it." if engine == "mpv"
                                                              else ".")


def _prune(eid: str) -> None:
    """Keep only the version in use and the one before it (what Roll back needs)."""
    st = state(eid)
    keep = {st.get("current", ""), st.get("previous", "")}
    d = store_dir() / eid
    for x in (d.iterdir() if d.is_dir() else []):
        if x.is_dir() and x.name not in keep:
            shutil.rmtree(x, ignore_errors=True)        # (a file still in use stays – removed next time)


def roll_back(engine: str) -> str:
    """Go back to the version used before the last update (and remember the newer one as "previous")."""
    info = ENGINES[engine]
    if info.kind == "python":
        return _py_roll_back(engine)
    st = state(engine)
    prev = st.get("previous", "")
    if not prev or not _has(engine, prev):
        raise EngineError(f"There's no earlier {info.name} to go back to.")
    cur = current_version(engine)
    st["current"], st["previous"] = prev, cur
    st["changed"] = time.time()
    _write_state(engine, st)
    refresh()
    return f"{info.name}: back to {_shown(engine, prev)}" + (" – restart the app to use it." if engine == "mpv"
                                                            else ".")


def remove(engine: str) -> tuple[int, list[str]]:
    """Free the space of an engine nobody uses (the GUI asks only for engines no chosen pack needs). Returns (bytes
    freed, problems)."""
    from .health import _size
    info = ENGINES[engine]
    targets: list[Path] = []
    if info.kind == "download":
        targets.append(store_dir() / engine)
        for b in BUILDS.get(engine, []):
            targets += [bin_dir() / out for _i, out in b.files]
        lf = _legacy_file(engine)
        if lf:
            targets.append(lf)
    elif engine == "voice":
        from .vlm import ai_dir
        targets.append(ai_dir() / "whisper")
    elif engine == "ocr":
        from . import paths
        targets.append(paths.data_dir() / "tessdata")
    elif engine == "reading_voice":
        from . import reading_voice
        targets.append(reading_voice.folder())
    elif engine == "fill":
        from . import scan_fill
        targets.append(Path(scan_fill.model_path()))
    elif engine == "photo":                                  # (only the app's own store – never models\photo)
        from . import photo_models
        targets += [photo_models.store() / n for n in photo_models.FILES]
    else:
        raise EngineError(f"{info.name} is a part of the app's Python packages – it isn't removed on its own.")
    freed, problems = 0, []
    for t in dict.fromkeys(targets):
        if not t.exists():
            continue
        size = _size(str(t))
        try:
            shutil.rmtree(t) if t.is_dir() else t.unlink()
            freed += size
        except OSError as e:
            problems.append(f"{t.name}: {e.strerror or e}")
    refresh()
    return freed, problems


def refresh() -> None:
    """After a change: the cached look-ups of the programs see the new version (the Player's engine is loaded once
    per run – it changes on the next start)."""
    from . import tools
    for fn in (tools.ffmpeg_exe, tools.ffprobe_exe):
        try:
            fn.cache_clear()
        except AttributeError:
            pass


# ------------------------------------------------------------------ the other engines
def _have_module(name: str) -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def fetch_other(engine: str, progress=None) -> str:
    """OCR languages (English), the Whisper base model; the handwriting reader and yt-dlp / gallery-dl come as
    Python packages (packs.install_python)."""
    if engine == "ocr":
        from . import ocr
        ocr.ensure_languages(["eng"], progress=(lambda d, t: progress(0.95 * d / t)) if progress else None)
        return "OCR: English is ready (more languages are fetched when you choose them)."
    if engine == "voice":
        from . import vsmart
        if not vsmart.available():
            raise EngineError("Speech models need the faster-whisper package – add the Video editor pack first.")
        vsmart.get_model("base", progress=(lambda d, t: progress(0.95 * d / max(1, t))) if progress else None)
        return "The speech model is ready."
    if engine == "reading_voice":
        from . import reading_voice
        if not reading_voice.have_engine():
            raise EngineError("The natural voice needs the kokoro-onnx package – run setup.bat once.")
        reading_voice.download(progress=progress)
        return "The natural reading voice is ready."
    if engine == "fill":
        from . import scan_fill
        if not scan_fill.have_runtime():
            raise EngineError("The better fill needs the onnxruntime package – run setup.bat once.")
        scan_fill.download(progress=progress)
        return "The better fill is ready."
    if engine == "photo":
        from . import photo_models
        if not photo_models.have_runtime():
            raise EngineError("The photo enhancer needs the onnxruntime and opencv packages – run setup.bat once.")
        try:
            photo_models.download(photo_models.BASE + photo_models.OLD, progress=progress)
        except photo_models.ModelError as e:
            raise EngineError(str(e)) from e
        return "The photo enhancer is ready."
    raise EngineError(f"{ENGINES[engine].name} comes as a Python package – it is fetched with its pack.")


def get_handwriting(on_line=None, stop=None) -> str:
    """The handwriting reader from source, as setup.bat does it: its requirements, then rapidocr without its own
    (it would bring a second OpenCV)."""
    from . import packs
    req = app_root() / "requirements-handwriting.txt"
    ok, last = packs.install_python(["-r", str(req)], on_line, stop)
    if ok:
        ok, last = packs.install_python(["--no-deps", "rapidocr>=3.4"], on_line, stop)
    if not ok:
        raise EngineError(f"The PaddleOCR reader wasn't installed: {last}")
    return "The PaddleOCR reader is installed – restart the app to use it."


def _py_version(engine: str) -> str:
    if engine == "ytdlp":
        from .engine.media_engine import ytdlp_version
        v = ytdlp_version()
        return "" if v in ("", "?") else v
    try:
        from importlib.metadata import version
        return version(PY_DIST[engine])
    except Exception:  # noqa: BLE001
        return ""


def py_update(engine: str) -> tuple[bool, str]:
    """Update yt-dlp / gallery-dl the way the Updates & health buttons always did – remembering the version in use
    first, so Roll back can return to it."""
    before = _py_version(engine)
    if engine == "ytdlp":
        from .engine.media_engine import update_ytdlp as fn
    elif engine == "gallerydl":
        from .engine.gallery_engine import update_gallery_dl as fn
    else:
        raise EngineError(f"{ENGINES[engine].name} has no updater of its own")
    ok, msg = fn()
    if ok and before:
        st = state(engine)
        if st.get("current") != before or not st.get("previous"):
            st["previous"] = before
        st["current"] = _py_version(engine) or "newer"
        st["changed"] = time.time()
        _write_state(engine, st)
    return ok, msg


def _py_roll_back(engine: str) -> str:
    import subprocess
    st = state(engine)
    prev = st.get("previous", "")
    name = ENGINES[engine].name
    if getattr(sys, "frozen", False):            # the .exe: drop the downloaded copy – the built-in one is used again
        if engine == "ytdlp":
            from .engine.media_engine import ytdlp_override_dir as od
        else:
            from .engine.gallery_engine import override_dir as od
        d = od()
        n = 0
        for x in d.iterdir():
            try:
                shutil.rmtree(x) if x.is_dir() else x.unlink()
                n += 1
            except OSError:
                pass
        if not n:
            raise EngineError(f"{name} is already the copy built into the app.")
        _write_state(engine, {"current": "built-in", "previous": "", "changed": time.time()})
        return f"{name}: back to the copy built into the app – restart the app to use it."
    if not prev or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", prev):
        raise EngineError(f"There's no earlier {name} to go back to.")
    from .system import NO_WINDOW
    r = subprocess.run([sys.executable, "-m", "pip", "install", f"{PY_DIST[engine]}=={prev}"],   # noqa: S603
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        tail = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
        raise EngineError(f"Couldn't go back to {name} {prev}: {tail[0]}")
    cur = st.get("current", "")
    _write_state(engine, {"current": prev, "previous": cur if cur != prev else "", "changed": time.time()})
    return f"{name}: back to {prev} – restart the app to use it."


def newest_online(engine: str, timeout: float = 15) -> str:
    """The newest yt-dlp / gallery-dl on PyPI (only the version number is read)."""
    url = f"https://pypi.org/pypi/{PY_DIST[engine]}/json"
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:     # noqa: S310 (fixed https address)
        v = str(json.load(r).get("info", {}).get("version", ""))
    return v if re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", v) else ""


def _newer(a: str, b: str) -> bool:
    """a newer than b (dotted numbers; yt-dlp's dates work the same way)."""
    def key(v):
        return [int(x) if x.isdigit() else -1 for x in re.split(r"[.+-]", v)]
    try:
        return key(a) > key(b)
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ what's there
def status(eid: str, online: dict | None = None) -> EngineState:
    """One engine's state (online: newest versions found online, {engine: version})."""
    from .health import _size
    info = ENGINES[eid]
    es = EngineState(eid, info.name, info.what, info.kind, False)
    if info.kind == "download":
        cur = current_version(eid)
        es.present = bool(cur)
        es.version = _shown(eid, cur) if cur else ""
        f = engine_file(eid, info.main_file)
        es.where = str(f.parent) if f else ""
        if not cur and eid == "ffmpeg":           # (a system FFmpeg, or the small one inside imageio-ffmpeg)
            from .tools import ffmpeg_exe
            other = ffmpeg_exe()
            if other:
                es.present, es.where = True, os.path.dirname(other)
                es.version = _ffmpeg_version_of(other) or "installed"
                es.note = "the PC's own / the built-in small copy"
        if not cur and eid == "mpv" and sys.platform != "win32":
            from .mpv_setup import dll_path
            import ctypes.util
            es.present = bool(dll_path() or ctypes.util.find_library("mpv"))
            es.version = "the system's" if es.present else ""
            es.note = "" if es.present else "install libmpv from your system's packages"
        es.size = sum(_size(str(_version_dir(eid, v))) for v in versions(eid) if v != "bin")
        lf = _legacy_file(eid)
        if lf:
            outs = [out for b in BUILDS.get(eid, []) for _i, out in b.files]
            es.size += sum(_size(str(bin_dir() / o)) for o in dict.fromkeys(outs) if (bin_dir() / o).is_file()) \
                or _size(str(lf))
        nb = newest_build(eid)
        es.newest = nb.version if nb else ""
        shown_cur = _shown(eid, cur) if cur else ""
        es.can_update = bool(nb) and (not cur or (shown_cur != nb.version and not shown_cur.startswith(nb.version)))
        if es.can_update and shown_cur[:1].isdigit() and nb.version[:1].isdigit():
            es.can_update = _newer(nb.version, shown_cur)      # (31 Dec 2026: FFmpeg 9.0.2 was there, "Newer versions: FFmpeg 8.0.1" was said)
        st = state(eid)
        prev = st.get("previous", "")
        es.can_roll_back = bool(prev) and _has(eid, prev) and prev != cur
        es.previous = _shown(eid, prev) if es.can_roll_back else ""
    elif info.kind == "python":
        if eid == "handwriting":
            from . import handwriting
            try:
                es.present = bool(handwriting.available())
            except Exception:  # noqa: BLE001
                es.present = _have_module("rapidocr") and _have_module("onnxruntime")
            es.version = _dist_version("onnxruntime") if es.present else ""
            es.note = "" if es.present else "comes with the PDF Tools pack (the handwriting part)"
        else:
            es.version = _py_version(eid)
            es.present = bool(es.version)
            new = (online or {}).get(eid, "")
            es.newest = new
            es.can_update = es.present and (bool(new) and _newer(new, es.version) or not online)
            st = state(eid)
            prev = st.get("previous", "")
            es.can_roll_back = (bool(prev) and prev != es.version) or (
                getattr(sys, "frozen", False) and st.get("current") not in ("", "built-in"))
            es.previous = prev if es.can_roll_back else ""
            if eid == "ytdlp":                         # (Phase 134: a newer build used only for sites that changed)
                from . import heal
                es.note = heal.note()
    elif eid == "ocr":
        from . import ocr, paths
        langs = sorted(ocr.installed_languages()) if (paths.data_dir() / "tessdata").exists() else []
        es.present = bool(langs)
        es.version = f"{len(langs)} language(s)" if langs else ""
        d = paths.data_dir() / "tessdata"
        es.where, es.size = str(d), _size(str(d)) if d.exists() else 0
        es.note = ", ".join(langs[:6]) + (" …" if len(langs) > 6 else "") if langs else \
            "fetched the first time you use OCR"
    elif eid == "voice":
        from . import vsmart
        from .vlm import ai_dir
        es.present = vsmart.have_model("base")
        es.version = "base" if es.present else ""
        d = ai_dir() / "whisper"
        es.where, es.size = str(d), _size(str(d)) if d.exists() else 0
        es.note = "" if vsmart.available() else "needs the Video editor pack"
    elif eid == "reading_voice":
        from . import reading_voice
        d = reading_voice.folder()
        es.present = reading_voice.have_model()
        es.version = "Kokoro v1.0" if es.present else ""
        es.where, es.size = str(d), _size(str(d)) if d.exists() else 0
        es.note = "" if reading_voice.have_engine() else "needs the kokoro-onnx package (setup.bat)"
    elif eid == "fill":
        from . import scan_fill
        es.present = scan_fill.have_model()
        es.version = "LaMa (2025 Jan)" if es.present else ""
        p = Path(scan_fill.model_path())
        es.where, es.size = str(p), (p.stat().st_size if p.exists() else 0)
        es.note = "" if scan_fill.have_runtime() else "needs the onnxruntime package (setup.bat)"
    elif eid == "photo":
        from . import photo_models
        es.present = photo_models.have_base()
        es.version = photo_models.VERSION if es.present else ""
        es.where = photo_models.where()
        es.size = sum((photo_models.find(n).stat().st_size for n in photo_models.FILES if photo_models.find(n)), 0)
        miss = photo_models.missing()
        es.note = ("needs the onnxruntime package (setup.bat)" if not photo_models.have_runtime()
                   else "old-photo repair model missing" if es.present and miss
                   else "" if es.present or photo_models.PUBLISHED else "not published for download yet")
    return es


def _dist_version(dist: str) -> str:
    try:
        from importlib.metadata import version
        return version(dist)
    except Exception:  # noqa: BLE001
        return ""


def present(eid: str) -> bool:
    """Cheap: is the engine there at all (for the packs' "ready" check – no programs started)."""
    info = ENGINES[eid]
    if info.kind == "download":
        if current_version(eid):
            return True
        if eid == "ffmpeg":
            from .tools import ffmpeg_exe
            return ffmpeg_exe() is not None
        if eid == "mpv":
            from .mpv_setup import dll_path
            if dll_path() is not None:
                return True
            import ctypes.util
            return sys.platform != "win32" and bool(ctypes.util.find_library("mpv"))
        return False
    if eid == "ytdlp":
        return _have_module("yt_dlp")
    if eid == "gallerydl":
        return _have_module("gallery_dl") or getattr(sys, "frozen", False)
    if eid == "handwriting":
        return _have_module("rapidocr") and _have_module("onnxruntime")
    if eid == "ocr":
        from . import paths
        d = paths.data_dir() / "tessdata"
        return d.is_dir() and any(x.suffix == ".traineddata" for x in d.iterdir())
    if eid == "voice":
        from . import vsmart
        return vsmart.have_model("base")
    if eid == "reading_voice":
        from . import reading_voice
        return reading_voice.have_model()
    if eid == "fill":
        from . import scan_fill
        return scan_fill.have_model()
    if eid == "photo":
        from . import photo_models
        return photo_models.have_base()
    return False


# ------------------------------------------------------------------ the update rule
def offline_updates() -> list[str]:
    """Download engines with a newer tested build than the one in use (no network needed: the catalogue is in the
    app)."""
    out = []
    for eid, info in ENGINES.items():
        if info.kind != "download" or not current_version(eid):
            continue
        st = status(eid)
        if st.can_update:
            out.append(eid)
    return out


def online_updates(timeout: float = 15) -> dict[str, str]:
    """{engine: newer version} for yt-dlp / gallery-dl (asks PyPI; nothing when offline)."""
    out = {}
    for eid in PY_DIST:
        try:
            have = _py_version(eid)
            new = newest_online(eid, timeout)
        except Exception:  # noqa: BLE001  (offline, blocked …: try again another day)
            continue
        if have and new and _newer(new, have):
            out[eid] = new
    return out


def due(settings, now: float | None = None, online: bool = True) -> dict[str, str]:
    """What the update rule should act on now: {engine: newest version}. "manual" → nothing. The online check runs
    at most once a day (settings.engine_checked_at)."""
    if getattr(settings, "engine_updates", "notify") == "manual":
        return {}
    now = now or time.time()
    out = {eid: newest_build(eid).version for eid in offline_updates() if newest_build(eid)}
    if online and now - float(getattr(settings, "engine_checked_at", 0) or 0) >= CHECK_EVERY_H * 3600:
        settings.engine_checked_at = now
        out.update(online_updates())
    return out


def apply_due(found: dict[str, str], progress=None) -> list[str]:
    """The "Automatically" rule: update what was found (one after another; a failure is reported, the rest go on)."""
    msgs = []
    for eid in found:
        try:
            if ENGINES[eid].kind == "download":
                msgs.append(install(eid))
            else:
                ok, m = py_update(eid)
                msgs.append(m)
        except Exception as e:  # noqa: BLE001
            msgs.append(f"{ENGINES[eid].name}: {e}")
    return msgs


# ------------------------------------------------------------------ helper-process job (pdf_jobs "engine_install")
def install_job(engine: str, version: str | None = None, progress=None) -> str:
    try:
        return install(engine, version, progress)
    except (OSError, zipfile.BadZipFile) as e:
        raise EngineError(f"Couldn't get {ENGINES[engine].name}: {e}") from None
