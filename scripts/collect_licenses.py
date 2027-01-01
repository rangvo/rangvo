"""Phase 37: put every licence notice next to the built app (build_exe.bat runs this).

    python scripts/collect_licenses.py <folder>      (default: dist/Rangvo/licenses)

Writes into <folder>:
  THIRD-PARTY-NOTICES.txt – what is inside / next to the app, its licence, where its source is
  python/<package>-<version>/ – the licence files each installed Python package ships (copied as they are)
  programs/ – gallery-dl's licence files, FFmpeg's notes when bin\\ has them
  texts/ – the full GPL-2.0 / GPL-3.0 / LGPL-2.1 / LGPL-3.0 texts and libtorrent's licence (from legal/)
  sources/ – gallery-dl's own source package (GPL-2.0: its source goes with its program), when it can be downloaded
The app itself is under the AGPL-3.0 (LICENSE in the app folder; its source in source\\ – make_source_zip.py).
MIT / BSD / Apache / LGPL / GPL all require their notice to go with every copy – that is what this does."""
from __future__ import annotations

import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
# build tools and test tools: in the environment, but not part of the app
NOT_SHIPPED = {  # (names normalised: lower case, '-')
               "pip", "setuptools", "wheel", "pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "pefile",
               "pywin32-ctypes", "macholib", "pytest", "pluggy", "iniconfig", "pytest-timeout", "coverage",
               "pip-audit", "pyflakes", "ruff", "opentimelineio"}
LICENCE_NAMES = ("license", "licence", "copying", "notice", "authors", "copyright")
LEGAL = APP / "legal"
# packages whose wheel brings no licence file: the texts that apply, from legal/
EXTRA_TEXTS = {"pyside6": ("LGPL-3.0.txt", "GPL-3.0.txt"), "pyside6-addons": ("LGPL-3.0.txt", "GPL-3.0.txt"),
               "pyside6-essentials": ("LGPL-3.0.txt", "GPL-3.0.txt"), "shiboken6": ("LGPL-3.0.txt", "GPL-3.0.txt"),
               "libtorrent": ("libtorrent-LICENSE.txt",),
               # (Phase 56: the speech-to-text packages)
               "ctranslate2": ("ctranslate2-LICENSE.txt",), "onnxruntime": ("onnxruntime-LICENSE.txt",),
               "tokenizers": ("Apache-2.0.txt",), "flatbuffers": ("Apache-2.0.txt",),
               # (Phase 107: found on the owner's PC – five packages whose wheel ships no licence file)
               "primp": ("primp-LICENSE.txt",), "yt-dlp": ("yt-dlp-UNLICENSE.txt",),
               "antlr4-python3-runtime": ("antlr4-LICENSE.txt",), "rapidocr": ("Apache-2.0.txt",),
               "espeakng-loader": ("GPL-3.0.txt",)}   # (it states no licence of its own; it ships espeak-ng, GPL-3.0)


def norm(name: str) -> str:
    import re
    return re.sub(r"[-_.]+", "-", name).lower()

PROGRAMS = [
    ("gallery-dl (separate program gallery-dl\\gallery-dl.exe)", "GPL-2.0-only (texts\\GPL-2.0.txt)",
     "Runs as a program of its own; the app only starts it and reads what it prints, so its licence stays apart "
     "from the app's. Source: sources\\gallery_dl-<version>.tar.gz next to this file, and "
     "https://codeberg.org/mikf/gallery-dl (formerly https://github.com/mikf/gallery-dl). The small starter "
     "gallery_runner/gdl_main.py is GPL-2.0-or-later (in the app's source package)."),
    ("FFmpeg (bin\\ffmpeg.exe, bin\\ffprobe.exe) – the 'essentials' build by Gyan Doshi", "GPL-3.0-or-later (texts\\GPL-3.0.txt)",
     "A separate program. Build and its library list: https://www.gyan.dev/ffmpeg/builds/ and "
     "https://github.com/GyanD/codexffmpeg ; FFmpeg's source: https://ffmpeg.org/download.html "
     "(see bin\\FFmpeg-LICENSE.txt / bin\\FFmpeg-README.txt when present)."),
    ("libmpv (bin\\libmpv-2.dll) – the mpv player engine, build by shinchiro", "GPL-2.0-or-later, i.e. GPL-3.0 here (texts\\GPL-3.0.txt)",
     "Source: https://github.com/mpv-player/mpv ; how this build is made: "
     "https://github.com/shinchiro/mpv-winbuild-cmake . Used by the Player through python-mpv (GPL-2.0+ or "
     "LGPL-2.1+), which is compatible with the app's AGPL-3.0."),
    ("7-Zip console program (bin\\7zr.exe), when present", "LGPL-2.1-or-later (texts\\LGPL-2.1.txt)",
     "By Igor Pavlov – https://www.7-zip.org (source on the same site)."),
    ("Noto Sans Bengali / Devanagari fonts (assets\\fonts)", "SIL Open Font License 1.1",
     "Google Noto fonts – assets\\fonts\\OFL-NotoSans.txt."),
    ("Inter typeface (assets\\fonts\\Inter-*.ttf) – the app's text, Phase 67", "SIL Open Font License 1.1",
     "By Rasmus Andersson – https://rsms.me/inter ; assets\\fonts\\OFL-Inter.txt (only the Latin and symbol "
     "characters are kept, which the licence allows)."),
    ("Lucide icons (assets\\icons\\lucide.ttf) – the app's icons, Phase 67", "ISC (Feather's part: MIT)",
     "https://lucide.dev ; assets\\icons\\LICENSE-lucide.txt. Drawn through QtAwesome (MIT); the few icons Lucide "
     "has no picture for come from Material Design Icons (Apache-2.0, part of QtAwesome)."),
    ("PyInstaller boot loader (the .exe start-up code)", "GPL-2.0 with the PyInstaller exception",
     "The exception allows programs of any licence to be packed with it. https://pyinstaller.org"),
    ("PaddleOCR models (PP-OCR, inside the rapidocr package) – the PaddleOCR reader, Phases 20 and 75",
     "Apache-2.0", "By PaddlePaddle – https://github.com/PaddlePaddle/PaddleOCR ; packaged for ONNX Runtime by "
     "RapidAI – https://github.com/RapidAI/RapidOCR (its licence is in python\\rapidocr-<version>\\)."),
    ("Engine versions downloaded in the app (engines\\ffmpeg\\<version>, engines\\mpv\\<version>) – Phase 74",
     "as FFmpeg and libmpv above", "The same tested builds as bin\\, fetched by Settings → Features & engines."),
    ("Downloaded only when you ask for them (not shipped)", "their own licences",
     "Tesseract language files (Apache-2.0), llama.cpp (MIT), the AI handwriting models (their model licences, "
     "shown in Settings → AI reader), the speech models (Whisper, converted by SYSTRAN for faster-whisper – MIT), "
     "a newer yt-dlp / gallery-dl from 'Update …'."),
    ("The photo enhancer's models – downloaded once in Settings → Features & engines (Phase 113)",
     "BSD-3-Clause ; Apache-2.0 ; MIT",
     "Real-ESRGAN general-x4v3 / x4plus by Xintao Wang et al. – https://github.com/xinntao/Real-ESRGAN (BSD-3-Clause); "
     "GFPGAN v1.4 by TencentARC – https://github.com/TencentARC/GFPGAN (Apache-2.0); RetinaFace MobileNetV2 by "
     "yakhyo – https://github.com/yakhyo/retinaface-pytorch (MIT); the scratch finder of 'Bringing Old Photos Back "
     "to Life' by Microsoft – https://github.com/microsoft/Bringing-Old-Photos-Back-to-Life (MIT). Converted to "
     "ONNX unchanged by scripts\\export_photo_models.py; the licence texts are in MODEL-LICENSES.txt beside them."),
    ("The spelling word lists – downloaded when you ask for better suggestions (Phase 91)",
     "MIT (SymSpell) ; the counts: CC BY 3.0", "frequency_dictionary_en_82_765.txt and "
     "frequency_bigramdictionary_en_243_342.txt from SymSpell by Wolf Garbe – https://github.com/wolfgarbe/SymSpell "
     "(MIT). The word and word-pair counts come from the Google Books Ngram data "
     "(http://storage.googleapis.com/books/ngrams/books/datasetsv2.html), CC BY 3.0, checked against SCOWL "
     "(http://wordlist.aspell.net/, free to use). Kept unchanged in the app's data folder, spelling\\."),
]


def _licence_of(dist) -> str:
    md = dist.metadata
    expr = md.get("License-Expression") or ""
    if expr:
        return expr
    lic = (md.get("License") or "").strip()
    if lic and len(lic) < 80 and "\n" not in lic:
        return lic
    cls = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or [] if c.startswith("License ::")]
    return "; ".join(cls) or (lic.splitlines()[0][:80] if lic else "see the files")


def _licence_files(dist) -> list:
    out = []
    for f in dist.files or []:
        name = f.name.lower()
        parts = [p.lower() for p in f.parts]
        if any(p.endswith((".dist-info", ".egg-info")) for p in parts[:-1]) and (
                any(name.startswith(n) for n in LICENCE_NAMES) or "licenses" in parts or "licences" in parts):
            p = Path(dist.locate_file(f))
            if p.is_file():
                out.append(p)
    return out


def collect(target: Path) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    pydir = target / "python"
    if pydir.exists():
        shutil.rmtree(pydir)
    pydir.mkdir()
    (target / "programs").mkdir(exist_ok=True)
    rows = []
    for dist in sorted(metadata.distributions(), key=lambda d: (d.metadata["Name"] or "").lower()):
        name = dist.metadata["Name"] or "?"
        if norm(name) in NOT_SHIPPED:
            continue
        ver = dist.version
        lic = _licence_of(dist)
        files = _licence_files(dist) + [LEGAL / t for t in EXTRA_TEXTS.get(norm(name), ()) if (LEGAL / t).is_file()]
        folder = pydir / f"{name}-{ver}"
        if norm(name) == "gallery-dl":          # not inside the app: the separate gallery-dl program (below)
            folder = target / "programs" / f"gallery-dl-{ver}"
            folder.parent.mkdir(exist_ok=True)
        for p in files:
            folder.mkdir(exist_ok=True)
            dest = folder / p.name
            n = 2
            while dest.exists():
                dest = folder / f"{p.stem}-{n}{p.suffix}"
                n += 1
            shutil.copyfile(p, dest)
        home = dist.metadata.get("Home-page") or next(
            (u.split(",", 1)[1].strip() for u in dist.metadata.get_all("Project-URL") or [] if "," in u), "")
        if norm(name) != "gallery-dl":
            rows.append((name, ver, lic, home, len(files)))
    # programs and gallery-dl's source
    progdir = target / "programs"
    for src in (APP / "bin").glob("FFmpeg-*.txt") if (APP / "bin").is_dir() else []:
        shutil.copyfile(src, progdir / src.name)
    srcdir = target / "sources"
    srcdir.mkdir(exist_ok=True)
    gdl_note = ""
    try:
        gver = metadata.version("gallery-dl")
        r = subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps", "--no-binary", ":all:",
                            f"gallery-dl=={gver}", "-d", str(srcdir), "-q"], capture_output=True, text=True,
                           timeout=600)
        gdl_note = "" if r.returncode == 0 else f"(couldn't download gallery-dl's source here: {r.stderr[-200:]})"
    except Exception as e:  # noqa: BLE001
        gdl_note = f"(couldn't download gallery-dl's source here: {e})"
    from udp import APP_NAME, __version__
    lines = [f"{APP_NAME} {__version__} – third-party notices", "=" * 72, "",
             "The app itself: GNU Affero General Public License v3 (LICENSE in the app folder). Its complete source "
             "code is in the 'source' folder next to the app.", "",
             "PROGRAMS SHIPPED NEXT TO THE APP AND OTHER PARTS", "-" * 72]
    for title, lic, text in PROGRAMS:
        lines += [f"* {title}", f"  Licence: {lic}", f"  {text}", ""]
    if gdl_note:
        lines += [f"  Note: {gdl_note}", ""]
    lines += ["PYTHON PACKAGES INSIDE THE APP (licence files in python\\<package>-<version>\\)", "-" * 72]
    for name, ver, lic, home, n in rows:
        lines.append(f"* {name} {ver} – {lic}" + (f" – {home}" if home else "") + ("" if n else "  (no licence "
                     "file shipped by the package – see its home page)"))
    lines += ["", "PySide6 / Qt are used under the LGPL-3.0: the Qt libraries are separate DLL files in the app "
              "folder, so you may replace them with your own build. Qt's source: https://download.qt.io/ ; "
              "PySide6's: https://code.qt.io/cgit/pyside/pyside-setup.git/", ""]
    out = target / "THIRD-PARTY-NOTICES.txt"
    out.write_text("\n".join(lines), encoding="utf-8")
    texts = target / "texts"
    texts.mkdir(exist_ok=True)
    for t in LEGAL.glob("*.txt"):
        shutil.copyfile(t, texts / t.name)
    lic = APP / "LICENSE"
    if lic.exists():
        shutil.copyfile(lic, target / "LICENSE-app-AGPL-3.0.txt")
    return out


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else APP / "dist" / "Rangvo" / "licenses"
    sys.path.insert(0, str(APP))
    p = collect(dest)
    print(f"Licence notices written: {p}")
