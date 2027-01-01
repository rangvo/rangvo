"""Phase 37: the app's complete source code as one zip, put next to the built app (build_exe.bat runs this).

    python scripts/make_source_zip.py <folder>     (default: dist/Rangvo/source)

The AGPL-3.0 asks that whoever gets the program can get its source too.

9 Dec 2026: the zip now holds exactly what GitHub has – the file list comes from publish/make_public_copy.py
(public_files()), so the owner's private files never go out with a release: tests/private_words.txt,
udp/finder_personal.py, tests/data/handwriting, the development notes (PHASES, ARCHITECTURE, MODULES, PROMPTS, the
private README …) and anything outside desktop_app\\ (init_git.bat, keys\\, Reference\\). Until then it held the rebuild
set plus every *.md, which included all of these. A build made from a copy of the GitHub repository (no publish\\
folder next to it) zips that copy's own files. The private words are checked once more before the zip is kept:
a hit stops it (exit code 1, build_exe.bat then says "do not share this build")."""
from __future__ import annotations

import fnmatch
import os
import sys
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
PUBLISH = APP.parent / "publish"

# for a build from a copy of the GitHub repository (no publish\ folder): build output and environments stay out
SKIP_DIRS = {".venv", "venv", "dist", "build", "bin", "engines", "models", "rebuild", "__pycache__", ".pytest_cache",
             ".ruff_cache", ".git", ".idea", ".vscode", "node_modules"}
NEVER = ["*.pyc", "*.pyo", "*.log", "*.tmp", "*.pem", "*.pfx", "*.p12", "*.key", ".env", "*.env", "*.onnx", "*.zip",
         "*.spec", "private_words.txt", "finder_personal.py", "Thumbs.db", "desktop.ini"]
TEXT_EXT = {".py", ".md", ".txt", ".bat", ".json", ".js", ".html", ".css", ".iss", ".ps1", ".yaml", ".yml", ".toml",
            ".ini", ".cfg", ".svg", ".xml", ""}


def _from_clone() -> list[tuple[Path, str]]:
    out = []
    for dp, dirs, fs in os.walk(APP):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for f in sorted(fs):
            if any(fnmatch.fnmatch(f, pat) for pat in NEVER):
                continue
            p = Path(dp) / f
            out.append((p, p.relative_to(APP).as_posix()))
    return out


def file_list() -> tuple[list[tuple[Path, str]], list[str]]:
    """((source path, name in the zip) for every file, the private words to check for)."""
    if (PUBLISH / "make_public_copy.py").is_file():
        sys.path.insert(0, str(PUBLISH))
        import make_public_copy as mpc
        return mpc.public_files()[0], mpc._private_words()
    return _from_clone(), []


def make(target: Path) -> Path:
    sys.path.insert(0, str(APP))
    from udp import __version__
    files, words = file_list()
    problems = []
    for p, rel in files:
        if p.suffix.lower() in TEXT_EXT and words:
            t = p.read_text(encoding="utf-8", errors="ignore").lower()
            problems += [f"private word '{w[:3]}…' inside: {rel}" for w in words if w.lower() in t]
    if problems:
        raise SystemExit("Source zip NOT made:\n  " + "\n  ".join(problems))
    target.mkdir(parents=True, exist_ok=True)
    for old in target.glob("Rangvo-*-source.zip"):           # (an older zip with private files must not stay)
        old.unlink()
    out = target / f"Rangvo-{__version__}-source.zip"
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p, rel in sorted(files, key=lambda x: x[1]):
            z.write(p, f"desktop_app/{rel}")                 # (the same folder name as before)
    tmp.replace(out)
    return out


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else APP / "dist" / "Rangvo" / "source"
    print(f"Source code: {make(dest)}")
