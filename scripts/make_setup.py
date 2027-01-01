"""1 Jan 2027: the setup file (Rangvo-<release>-setup.exe), made with the free Inno Setup 6 (build_exe.bat runs this, after the zip).

    python scripts/make_setup.py

It packs dist\\Rangvo only if that folder holds exactly the files of the zip (dist\\rangvo-files.json: size and SHA-256 of each),
so the setup file and the zip always install the same program. Writes <setup>.sha256.txt next to it. Exit code 1 = not made,
2 = Inno Setup is not installed."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
DIST = APP / "dist"
ISS = APP / "installer" / "UniversalDownloaderPro.iss"


def name(release: str) -> str:
    return f"Rangvo-{release.lower().replace(' ', '-')}-setup.exe"


def compiler() -> Path | None:
    """Inno Setup for this user, or for everybody on this PC."""
    for var, sub in (("LOCALAPPDATA", "Programs"), ("ProgramFiles(x86)", ""), ("ProgramFiles", "")):
        if os.environ.get(var) and (p := Path(os.environ[var]) / sub / "Inno Setup 6" / "ISCC.exe").is_file():
            return p
    return None


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while part := f.read(1 << 20):
            h.update(part)
    return h.hexdigest()


def differences(folder: Path, listed: Path) -> list[str]:
    """What is not as in the zip: changed, missing or extra files."""
    want = json.loads(listed.read_text(encoding="utf-8"))["files"]
    have = {p.relative_to(folder).as_posix(): p for p in folder.rglob("*") if p.is_file()}
    have.pop("files.json", None)
    out = [f"missing: {r}" for r in want if r not in have] + [f"not in the zip: {r}" for r in have if r not in want]
    return out + [f"changed: {r}" for r, w in want.items() if r in have and (have[r].stat().st_size != w["s"] or sha(have[r]) != w["h"])]


def main() -> int:
    sys.path.insert(0, str(APP))
    from udp import RELEASE, __version__
    if f'#define AppVersion "{__version__}"' not in ISS.read_text(encoding="utf-8"):
        print(f"Setup file NOT made: the installer script has another version than {__version__}.")
        return 1
    iscc = compiler()
    if iscc is None:
        print("[i] No setup file: the free Inno Setup 6 is not installed (https://jrsoftware.org/isdl.php).")
        return 2
    print("Comparing the program folder with the zip ...", flush=True)
    bad = differences(DIST / "Rangvo", DIST / "rangvo-files.json")
    if bad:
        print("Setup file NOT made, dist\\Rangvo is not what is in the zip:\n  " + "\n  ".join(bad[:20]))
        return 1
    out = DIST / name(RELEASE)
    print(f"Packing {out.name}, this takes several minutes ...", flush=True)
    r = subprocess.run([str(iscc), "/Qp", f"/O{DIST}", f"/F{out.stem}", str(ISS)])
    if r.returncode or not out.is_file():
        print("Setup file NOT made: Inno Setup stopped.")
        return 1
    digest = sha(out).upper()
    Path(str(out) + ".sha256.txt").write_text(f"{digest}  {out.name}\n", encoding="ascii")
    print(f"Setup file: {out}  ({out.stat().st_size / 1e6:.0f} MB)\nSHA-256: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
