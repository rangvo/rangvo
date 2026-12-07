"""Recreate the project from its rebuild set (Phase 27) – and check it, byte for byte.

    python restore_from_rebuild.py <folder with the rebuild .md files> <new project folder>
    python restore_from_rebuild.py --check <existing project folder> [<folder with MANIFEST.md>]

The first form reads rebuild/SOURCE-*.md and rebuild/ASSETS-*.md, writes every file into <new project folder>
(paths like desktop_app/udp/manager.py), and verifies each one against its SHA-256 and against
rebuild/MANIFEST.md. It never overwrites an existing file (add --force to allow it). Exit code 0 = an exact copy.
Copy the project documents (desktop_app/*.md, desktop_app/docs/*.md) next to it yourself – they are the
Markdown files you already have.

The second form compares an existing project with the manifest and prints its set fingerprint.

Standard library only (Python 3.10+). This file is printed in full in REBUILD.md, so it can be recreated from
there when nothing else is left.
"""
from __future__ import annotations

import base64
import hashlib
import re
import sys
from pathlib import Path

MARK = re.compile(r'^<!-- UDP-FILE path="([^"]+)" bytes=(\d+) sha256=([0-9a-f]{64}) encoding=(utf-8|base64)'
                  r'(?: newline_at_end=(yes|no))?(?: crlf=(yes|no))? -->$')
ROW = re.compile(r"^\| `([^`]+)` \| (\d+) \| (text|binary) \| `([0-9a-f]{64})` \|")


def parse_parts(folder: Path) -> dict[str, tuple[bytes, str]]:
    files: dict[str, tuple[bytes, str]] = {}
    parts = sorted(folder.glob("SOURCE-*.md")) + sorted(folder.glob("ASSETS-*.md"))
    if not parts:
        sys.exit(f"No SOURCE-*.md / ASSETS-*.md files in {folder}")
    for part in parts:
        lines = part.read_text(encoding="utf-8").split("\n")
        i = 0
        while i < len(lines):
            m = MARK.match(lines[i])
            if not m:
                i += 1
                continue
            path, size, digest, enc, eol, crlf = m.groups()
            fence = re.match(r"^(`{4,})", lines[i + 1]).group(1)
            j = i + 2
            body = []
            while lines[j] != fence:
                body.append(lines[j])
                j += 1
            if enc == "base64":
                data = base64.b64decode("".join(body))
            else:
                text = "\n".join(body) + "\n"
                if eol == "no":
                    text = text[:-1]
                if crlf == "yes" and "\r\n" not in text:
                    text = text.replace("\n", "\r\n")
                data = text.encode("utf-8")
            if len(data) != int(size) or hashlib.sha256(data).hexdigest() != digest:
                sys.exit(f"{part.name}: {path} doesn't match its SHA-256 – the part file was changed or damaged")
            if path in files:
                sys.exit(f"{path} appears twice in the rebuild set")
            files[path] = (data, digest)
            i = j + 1
    return files


def read_manifest(folder: Path) -> dict[str, str]:
    m = folder / "MANIFEST.md"
    if not m.exists():
        sys.exit(f"{m} is missing")
    rows = {}
    for line in m.read_text(encoding="utf-8").splitlines():
        r = ROW.match(line)
        if r:
            rows[r.group(1)] = r.group(4)
    return rows


def fingerprint(rows: dict[str, str]) -> str:
    return hashlib.sha256("\n".join(f"{p} {h}" for p, h in sorted(rows.items())).encode()).hexdigest()


def restore(src: Path, dest: Path, force: bool) -> int:
    files = parse_parts(src)
    manifest = read_manifest(src)
    missing = sorted(set(manifest) - set(files))
    extra = sorted(set(files) - set(manifest))
    if missing or extra:
        sys.exit(f"The parts and MANIFEST.md disagree. Missing: {missing[:10]} Extra: {extra[:10]}")
    for path, (data, digest) in sorted(files.items()):
        if manifest[path] != digest:
            sys.exit(f"{path}: SHA-256 differs from MANIFEST.md")
        target = dest / path
        if target.exists() and not force:
            sys.exit(f"{target} exists – restore into an empty folder, or add --force")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    # read everything back from disk – the copy is only "exact" if the disk agrees
    bad = [p for p, (_d, h) in files.items() if hashlib.sha256((dest / p).read_bytes()).hexdigest() != h]
    if bad:
        sys.exit(f"Written but different on disk: {bad[:10]}")
    print(f"Restored {len(files)} files into {dest}")
    print(f"Set fingerprint {fingerprint(manifest)} (compare with rebuild/MANIFEST.md)")
    return 0


def check(project: Path, manifest_dir: Path) -> int:
    manifest = read_manifest(manifest_dir)
    bad = []
    for path, digest in sorted(manifest.items()):
        f = project / path
        if not f.exists():
            bad.append(f"missing   {path}")
        elif hashlib.sha256(f.read_bytes()).hexdigest() != digest:
            bad.append(f"different {path}")
    print("\n".join(bad) or f"All {len(manifest)} files match the manifest.")
    print(f"Manifest set fingerprint {fingerprint(manifest)}")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    force = "--force" in argv
    args = [a for a in argv if a != "--force"]
    if len(args) >= 2 and args[0] == "--check":
        project = Path(args[1])
        mdir = Path(args[2]) if len(args) > 2 else project / "desktop_app" / "rebuild"
        return check(project, mdir)
    if len(args) != 2:
        print(__doc__)
        return 2
    return restore(Path(args[0]), Path(args[1]), force)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
