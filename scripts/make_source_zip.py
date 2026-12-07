"""Phase 37: the app's complete source code as one zip, put next to the built app (build_exe.bat runs this).

    python scripts/make_source_zip.py <folder>     (default: dist/Rangvo/source)

The AGPL-3.0 asks that whoever gets the program can get its source too. The zip holds exactly the files of the
rebuild set (scripts/make_rebuild_docs.py → collect(): code, tests, scripts, extension, assets – never the private
signing key, personal handwriting pictures, environments or build output) plus the project documents (*.md).
Nothing outside desktop_app\\ (the Reference folder, keys\\) is ever included."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]


def make(target: Path) -> Path:
    sys.path.insert(0, str(APP / "scripts"))
    sys.path.insert(0, str(APP))
    import make_rebuild_docs as mrd
    from udp import __version__
    files = list(mrd.collect())
    docs = sorted(p for p in list(APP.glob("*.md")) + list((APP / "docs").glob("*.md")) if p.is_file())
    target.mkdir(parents=True, exist_ok=True)
    out = target / f"Rangvo-{__version__}-source.zip"
    tmp = out.with_suffix(".tmp")
    root = APP.parent
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(set(files + docs), key=lambda q: q.relative_to(root).as_posix()):
            rel = p.relative_to(root).as_posix()
            if rel.startswith(("keys/", "Reference/")) or p.suffix.lower() in (".pem", ".key"):
                continue                                   # (belt and braces – collect() never gives them)
            z.write(p, rel)
    tmp.replace(out)
    return out


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else APP / "dist" / "Rangvo" / "source"
    print(f"Source code: {make(dest)}")
