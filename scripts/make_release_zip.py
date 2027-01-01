"""9 Dec 2026: the zip to attach to a GitHub release – the whole built program folder (build_exe.bat runs this).

    python scripts/make_release_zip.py dist/Rangvo dist/Rangvo-0.9-preview-windows.zip

Rangvo.exe alone does not run (it needs the _internal, bin … folders next to it), so a release carries the whole
dist\\Rangvo folder as one zip, with a "Rangvo" folder inside. Before zipping it checks that this is a public build:
no ddgs / primp packages (only the personal-use sources use them) and a source zip without the private files.
31 Dec 2026: writes files.json into the folder first – the list of the version's own files with their SHA-256, which "Update Rangvo"
(udp/self_update.py) needs – and a copy of it as rangvo-files.json next to the zip.
Writes <zip>.sha256.txt next to it (the SHA-256 to paste into the release notes). Exit code 1 = not made."""
from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

PRIVATE_IN_SOURCE = ("private_words.txt", "finder_personal.py", "PHASES.md", "ARCHITECTURE.md", "MODULES.md",
                     "PROMPTS.md", "HANDOFF.md", "init_git.bat")


def check(folder: Path) -> list[str]:
    problems = []
    if not (folder / "Rangvo.exe").is_file():
        problems.append(f"no Rangvo.exe in {folder}")
    for pkg in ("ddgs", "primp"):
        if (folder / "_internal" / pkg).exists():
            problems.append(f"_internal\\{pkg} is inside - this is a personal build (build_exe.bat personal)")
    mine = Path(__file__).resolve().parents[1] / "private_modules.txt"          # (31 Dec 2026: pages that stay private)
    names = [m.strip() for m in mine.read_text(encoding="utf-8").splitlines() if m.strip() and m[0] != "#"] if mine.is_file() else []
    exe = (folder / "Rangvo.exe").read_bytes() if (folder / "Rangvo.exe").is_file() else b""
    problems += [f"a private page is inside the program: {m}" for m in names if m.encode() in exe]
    zips = list((folder / "source").glob("Rangvo-*-source.zip"))
    if len(zips) != 1:
        problems.append("source\\ must hold exactly one Rangvo-<version>-source.zip")
    else:
        with zipfile.ZipFile(zips[0]) as z:
            bad = [n for n in z.namelist() if n.rsplit("/", 1)[-1] in PRIVATE_IN_SOURCE]
        problems += [f"private file in the source zip: {n}" for n in bad]
    return problems


def list_files(folder: Path) -> bytes:
    """{"files": {path: {"s": size, "h": SHA-256}}} of everything in the folder, except the list itself."""
    got = {}
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder).as_posix()
        if not p.is_file() or rel == "files.json" or rel.startswith("_update/"):
            continue
        h = hashlib.sha256()
        with open(p, "rb") as f:
            while part := f.read(1 << 20):
                h.update(part)
        got[rel] = {"s": p.stat().st_size, "h": h.hexdigest()}
    return json.dumps({"v": 1, "files": got}, separators=(",", ":"), sort_keys=True).encode("utf-8")


def make(folder: Path, out: Path) -> str:
    tmp = out.with_suffix(".part")
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as z:
        for i, p in enumerate(files, 1):
            z.write(p, (Path(folder.name) / p.relative_to(folder)).as_posix())
            if i % 500 == 0:
                print(f"  {i} of {len(files)} files")
    tmp.replace(out)
    h = hashlib.sha256()
    with open(out, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    digest = h.hexdigest().upper()
    Path(str(out) + ".sha256.txt").write_text(f"{digest}  {out.name}\n", encoding="ascii")
    return digest


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 1
    folder, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    problems = check(folder)
    if problems:
        print("Release zip NOT made:\n  " + "\n  ".join(problems))
        return 1
    data = list_files(folder)
    (folder / "files.json").write_bytes(data)
    (out.parent / "rangvo-files.json").write_bytes(data)
    digest = make(folder, out)
    print(f"Release zip: {out}  ({out.stat().st_size / 1048576:.0f} MB)")
    print(f"SHA-256: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
