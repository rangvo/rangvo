"""Phase 74 – feature packs: the app split by what a person wants to do, not by technology.

* **Packs** (PACKS): Core (always), Downloader, Player, Reader, PDF Tools, Converter, Video editor.
  Each names its pages (the sidebar items), the Python modules it needs (checked with importlib's find_spec – nothing
  is imported), the pip packages that bring them, and the shared engines it needs (engines.py: installed once, used
  by every pack that needs them).
* **Presets** (PRESETS): Reader & PDF, Media, Creator, Everything – or Custom ticks.
* `settings.packs` – the chosen packs (empty = everything: the app as it was before Phase 74, so nobody upgrading
  loses a page). Pages of packs not chosen leave the sidebar; a file that needs one ("Edit" on a video when the
  Video editor isn't chosen) asks to add it instead of failing.
* Adding a pack while working: its missing Python packages are installed by pip in a separate process (from source –
  the .exe has every pack's code inside already), its engines by the helper process (engines.install_job); the pack's
  page appears at once.
* The installer's choice (Inno Setup types → `packs.ini` next to the program) is read at the first start, so the
  first-run question is asked only when nobody chose yet.
"""
from __future__ import annotations

import configparser
import importlib.util
import os
import sys
from dataclasses import dataclass

from . import extra_tab
from .tools import app_root


@dataclass(frozen=True)
class Pack:
    id: str
    name: str
    what: str
    pages: tuple = ()
    modules: tuple = ()            # import names that must be there
    pip: tuple = ()                # what pip installs for them (requirements.txt names)
    engines: tuple = ()            # shared engines it needs
    optional_engines: tuple = ()   # shared engines it can use
    optional_modules: tuple = ()
    optional_pip: tuple = ()
    core: bool = False
    mb: int = 0                    # about how big it is with what it needs (shown in the choices)


PACKS: list[Pack] = [
    Pack("core", "Core", "The window, settings, the download list, search across the app, updates",
         modules=("PySide6", "httpx", "pymupdf", "PIL", "qtawesome", "qrcode"), core=True, mb=700),
    Pack("downloader", "Downloader", "Downloads, Link Grabber and Find Files – videos, galleries, torrents, "
         "archives", pages=("downloads", "grabber", "search"),
         modules=("yt_dlp", "py7zr", "pyzipper", "readability"), pip=("yt-dlp", "py7zr", "pyzipper",
                                                                      "readability-lxml", "gallery-dl"),
         engines=("ffmpeg", "ytdlp"), optional_engines=("gallerydl", "deno"),        # (Phase 126: Deno, ejs)
         optional_modules=("libtorrent", "yt_dlp_ejs"),
         optional_pip=('libtorrent; python_version < "3.14"', "yt-dlp-ejs"), mb=140),
    Pack("player", "Player", "Videos and music, playlists, TV channels, casting to a TV",
         pages=("player",), modules=("mpv", "pychromecast"), pip=("mpv", "pychromecast"),
         engines=("mpv",), optional_engines=("ffmpeg",), mb=45),
    Pack("reader", "Reader", "Your books, PDFs and comics – read, annotate, listen, sync",
         pages=("library",), modules=("lxml", "docx"), pip=("python-docx",), optional_engines=("ocr", "reading_voice"),
         optional_modules=("kokoro_onnx",), optional_pip=("kokoro-onnx",), mb=15),
    Pack("pdf", "PDF Tools", "Edit, organise, convert, OCR, sign, protect, redact, compare, scan",
         pages=("pdf",), modules=("pdf2docx", "docx", "pptx", "openpyxl", "fontTools", "cv2", "spellchecker",
                                  "pyhanko", "numpy"),
         pip=("pdf2docx", "python-docx", "python-pptx", "openpyxl", "fonttools", "opencv-python-headless",
              "pyspellchecker", "pyHanko", "tzdata"),
         optional_engines=("ocr", "handwriting", "fill"), optional_modules=("pkcs11",), optional_pip=("python-pkcs11",),
         mb=180),
    Pack("converter", "Converter", "Convert, compress and resize many videos, songs and images at once",
         pages=("video", "images"), modules=("pillow_heif", "rawpy", "numpy"),
         pip=("pillow-heif", "rawpy", "imageio-ffmpeg"), engines=("ffmpeg",), optional_engines=("photo",),
         mb=150),                                                       # (Phase 113: the photo enhancer's models)
    Pack("editor", "Video editor", "The multi-track video editor: cut, mix sound, titles, subtitles, colour, export",
         pages=("video",), modules=("av", "numpy", "cv2"), pip=("av", "opencv-python-headless"),
         engines=("ffmpeg",), optional_engines=("voice",), optional_modules=("faster_whisper",),
         optional_pip=("faster-whisper",), mb=260),
]
_TAB = extra_tab.tab()                                    # (31 Dec 2026: a page only some copies have)
if _TAB:
    PACKS.append(Pack(_TAB.PACK["id"], _TAB.PACK["name"], _TAB.PACK["about"], pages=_TAB.PACK["pages"], engines=_TAB.PACK["engines"],
                      mb=_TAB.PACK["mb"]))
BY_ID = {p.id: p for p in PACKS}
ALL = [p.id for p in PACKS]

PRESETS: dict[str, tuple[str, tuple]] = {
    "reader_pdf": ("Reader & PDF", ("core", "reader", "pdf")),
    "media": ("Media", ("core", "downloader", "player", "converter")),
    "creator": ("Creator", ("core", "downloader", "player", "converter", "editor", *([_TAB.PACK["id"]] if _TAB else []))),
    "everything": ("Everything", tuple(ALL)),
}

# where a file is opened (MainWindow.open_file_in_app's "where") → the pack it needs
WHERE_PACK = {"player": "player", "library": "reader", "pdf": "pdf", "images": "converter", "edit": "editor",
              "quick": "editor", "editor": "editor",                    # (Phase 93: the next-step bar)
              "convert": "converter", "tags": "converter", "ebook": "reader"}


# ------------------------------------------------------------------ choices
def chosen(settings) -> list[str]:
    """The chosen packs, in catalogue order (Core always; nothing chosen = everything)."""
    picked = [p for p in (getattr(settings, "packs", None) or []) if p in BY_ID]
    if not picked:
        return list(ALL)
    return [p for p in ALL if p == "core" or p in picked]


def normalise(ids) -> list[str]:
    ids = set(ids) | {"core"}
    return [p for p in ALL if p in ids]


def preset_of(ids) -> str:
    want = set(normalise(ids))
    for key, (_name, members) in PRESETS.items():
        if set(members) == want:
            return key
    return "custom"


def pack_of_page(key: str) -> list[str]:
    return [p.id for p in PACKS if key in p.pages]


def page_shown(settings, key: str) -> bool:
    owners = pack_of_page(key)
    return not owners or any(o in chosen(settings) for o in owners)


def pack_for(where: str) -> str:
    """The pack a file action needs ("" = none in particular)."""
    if where.startswith("pdf"):
        return "pdf"
    return WHERE_PACK.get(where.partition(":")[0], "")


def is_chosen(settings, pack: str) -> bool:
    return not pack or pack in chosen(settings)


# ------------------------------------------------------------------ what is there
def _have(mod: str) -> bool:
    if mod in sys.modules:
        return True
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


@dataclass
class Missing:
    modules: list
    engines: list
    optional_engines: list
    optional_modules: list

    @property
    def ready(self) -> bool:
        return not self.modules and not self.engines


def missing(pack_id: str) -> Missing:
    """What a pack still needs on this PC (cheap: no module is imported, no program started)."""
    from . import engines
    p = BY_ID[pack_id]
    mods = [m for m in p.modules if not _have(m)]
    eng = [e for e in p.engines if not engines.present(e)]
    opt_e = [e for e in p.optional_engines if not engines.present(e)]
    opt_m = [m for m in p.optional_modules if not _have(m)]
    return Missing(mods, eng, opt_e, opt_m)


def engine_users(settings=None) -> dict[str, list[str]]:
    """{engine: [packs that use it]} – among the chosen packs when settings are given."""
    ids = chosen(settings) if settings is not None else ALL
    out: dict[str, list[str]] = {}
    for pid in ids:
        p = BY_ID[pid]
        for e in (*p.engines, *p.optional_engines):
            out.setdefault(e, []).append(p.name)
    return out


def pip_for(pack_ids, optional: bool = True) -> list[str]:
    """The pip packages the given packs need that aren't installed yet (their modules are missing)."""
    want = []
    for pid in pack_ids:
        p = BY_ID[pid]
        mods_missing = [m for m in p.modules if not _have(m)]
        if mods_missing:
            want += list(p.pip)
        if optional and [m for m in p.optional_modules if not _have(m)]:
            want += list(p.optional_pip)
    return list(dict.fromkeys(want))


def can_pip() -> bool:
    """Packages can be added only to the app's own Python environment (from source). The .exe carries every pack's
    code already."""
    return not getattr(sys, "frozen", False)


def pip_command(reqs: list[str]) -> list[str]:
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
    cons = app_root() / "constraints.txt"
    if cons.is_file() and not os.environ.get("UDP_UPGRADE"):
        cmd += ["-c", str(cons)]
    return cmd + list(reqs)


FROZEN_NOTE = ("This copy of the app is the packaged program: its packs' parts are inside it already. A missing part "
               "means the installer left it out – run the installer again and choose it.")


def install_python(reqs: list[str], on_line=None, stop=None) -> tuple[bool, str]:
    """pip in its own process (it is one anyway): returns (ok, last line). on_line(text) gets pip's output."""
    import subprocess
    if not reqs:
        return True, "Nothing to install."
    if not can_pip():
        return False, FROZEN_NOTE
    from .tools import popen
    from .system import NO_WINDOW
    proc = popen(pip_command(reqs), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                 errors="replace", creationflags=NO_WINDOW, cwd=str(app_root()))
    last = ""
    for line in proc.stdout:            # (pip prints a line per package)
        line = line.rstrip()
        if line:
            last = line
            if on_line:
                on_line(line)
        if stop is not None and stop.is_set():
            proc.kill()
            proc.wait()
            return False, "Stopped."
    rc = proc.wait()
    importlib.invalidate_caches()
    return rc == 0, last or ("Done." if rc == 0 else f"pip stopped with code {rc}")


# ------------------------------------------------------------------ the installer's choice
def installer_file():
    return app_root() / "packs.ini"


def from_installer() -> list[str] | None:
    """The packs ticked in the installer (packs.ini: [packs] downloader=1 …) – None when there is no such file."""
    f = installer_file()
    if not f.is_file():
        return None
    cp = configparser.ConfigParser()
    try:
        cp.read(f, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return None
    if not cp.has_section("packs"):
        return None
    picked = [k for k, v in cp.items("packs") if k in BY_ID and str(v).strip() in ("1", "yes", "true")]
    return normalise(picked) if picked else None


def first_start(settings, settings_existed: bool) -> bool:
    """At start-up: True = ask which packs (a fresh install with no installer choice). A choice made in the installer
    (packs.ini, written by every run of the installer) is applied once and the file renamed packs.ini.applied – so
    running the installer again to change the packs works too. Someone upgrading without one (a settings file
    existed) keeps everything and is never asked."""
    picked = from_installer()
    if picked:
        settings.packs = [] if set(picked) == set(ALL) else picked
        settings.packs_asked = True
        try:
            os.replace(installer_file(), installer_file().with_suffix(".ini.applied"))
        except OSError:
            pass
        return False
    if getattr(settings, "packs_asked", False):
        return False
    if settings_existed:
        settings.packs_asked = True
        return False
    return True


# ------------------------------------------------------------------ disk use
def _dist_size(dist: str) -> int:
    from importlib import metadata
    try:
        d = metadata.distribution(dist)
    except Exception:  # noqa: BLE001
        return 0
    import time
    total, folder = 0, str(d.locate_file(""))
    for n, f in enumerate(d.files or []):
        if n % 25 == 24:
            time.sleep(0.001)                        # (Phase 140: tens of thousands of files – the window goes first)
        try:
            total += os.path.getsize(os.path.join(folder, *f.parts))
        except OSError:
            pass
    return total


_PROGRAM = "The program (every pack's code)"


def disk_names() -> list[tuple[str, str, None]]:
    """The rows of disk_use() before their sizes are known (at once: no file is looked at)."""
    from . import engines
    return [(n, "pack", None) for n in ([p.name for p in PACKS] if can_pip() else [_PROGRAM])] + \
        [(info.name, "engine", None) for info in engines.ENGINES.values()]


def disk_use(settings=None) -> list[tuple[str, str, int]]:
    """[(what, kind, bytes)]: each pack's own packages (from source; the .exe counts them in the program) and each
    engine, biggest first."""
    from . import engines
    rows = []
    if can_pip():
        seen: set[str] = set()                       # (a package two packs share is counted once – for the first)
        for p in PACKS:
            dists = ("PySide6", "PySide6_Addons", "PySide6_Essentials", "shiboken6", "PyMuPDF", "pillow", "httpx",
                     "QtAwesome") if p.core else tuple(d.split(";")[0].strip() for d in (*p.pip, *p.optional_pip))
            size = 0
            for d in dists:
                if d.lower() not in seen:
                    seen.add(d.lower())
                    size += _dist_size(d)
            rows.append((p.name, "pack", size))
    else:
        own = _folder(app_root()) - _folder(engines.store_dir()) - _folder(engines.bin_dir())
        rows.append((_PROGRAM, "pack", max(0, own)))
    for eid, info in engines.ENGINES.items():
        try:
            st = engines.status(eid)
            size = st.size
        except Exception:  # noqa: BLE001
            size = 0
        if info.kind == "python" and can_pip():
            size = sum(_dist_size(d) for d in ({"handwriting": ("rapidocr", "onnxruntime")}.get(eid)
                                              or (engines.PY_DIST.get(eid, ""),)))
        rows.append((info.name, "engine", size))
    return sorted(rows, key=lambda r: -r[2])


def _folder(path) -> int:
    from .health import _size
    return _size(str(path))
