"""31 Dec 2026: the small update file of a release – what "Update Rangvo" in the app reads first (udp/self_update.py).

    python scripts/make_update_file.py dist/Rangvo-0.9-preview-windows.zip notes.md
        checks that the zip is whole and holds exactly the files of rangvo-files.json (both made by make_release_zip.py), and
        writes rangvo-update.json next to it
    python scripts/make_update_file.py --sign <private-key.pem> dist/rangvo-update.json
        signs it (Ed25519, the same key as the Find Files list): rangvo-update.json.sig. The owner does this himself, with the .bat;
        the key stays in keys\\ and is only read here, never shown, copied or sent

Four files belong to a release: the zip, rangvo-files.json, rangvo-update.json, rangvo-update.json.sig."""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while part := f.read(1 << 20):
            h.update(part)
    return h.hexdigest()


def make(pack: Path, notes: str, version: str, release: str, day: str = "") -> Path:
    lst = pack.parent / "rangvo-files.json"
    files = json.loads(lst.read_text(encoding="utf-8"))["files"]
    with zipfile.ZipFile(pack) as z:
        inside = {i.filename: i.file_size for i in z.infolist() if not i.is_dir()}
    prefix = next(iter(inside)).split("/")[0] + "/"
    want = {prefix + p: f["s"] for p, f in files.items()}
    inside.pop(prefix + "files.json", None)
    if want != inside:
        raise SystemExit(f"The zip and rangvo-files.json don't belong together ({len(want)} and {len(inside)} files) – build again.")
    own = [n for n in {p.split("/")[0] for p in files} if not re.match(r"^[A-Za-z0-9][A-Za-z0-9 ._()\-]*$|^_internal$", n)]
    if own:
        raise SystemExit(f"File names Windows commands can't handle: {own}")
    data = {"v": 1, "what": "rangvo-update", "version": version, "release": release, "prefix": prefix, "notes": notes.strip(),
            "date": day or datetime.date.today().strftime("%d %b %Y").lstrip("0"),
            "zip": {"name": pack.name, "size": pack.stat().st_size, "sha256": _sha(pack)},
            "files": {"name": lst.name, "size": lst.stat().st_size, "sha256": _sha(lst), "count": len(files),
                      "bytes": sum(f["s"] for f in files.values())}}
    out = pack.parent / "rangvo-update.json"
    out.write_bytes(json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
    out.with_name(out.name + ".sig").unlink(missing_ok=True)      # (an old signature doesn't fit any more)
    return out


def sign(key: Path, what: Path) -> Path:
    from Cryptodome.PublicKey import ECC
    from Cryptodome.Signature import eddsa

    from udp import self_update
    data = what.read_bytes()
    sig = base64.b64encode(eddsa.new(ECC.import_key(key.read_text(encoding="ascii")), "rfc8032").sign(data))
    self_update._verify(data, sig)                                # (only a signature the app will accept is written)
    out = what.with_name(what.name + ".sig")
    out.write_bytes(sig + b"\n")
    return out


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "--sign":
        try:
            print("Signed:", sign(Path(argv[1]), Path(argv[2])))
        except Exception as e:  # noqa: BLE001 – (one line, and never anything of the key)
            print(f"NOT signed: {e.__class__.__name__}" + (f" – {e}" if e.__class__.__name__ == "UpdateError" else ""))
            return 1
        return 0
    if len(argv) != 2:
        print(__doc__)
        return 2
    from udp import RELEASE, __version__
    out = make(Path(argv[0]).resolve(), Path(argv[1]).read_text(encoding="utf-8"), __version__, RELEASE)
    print("Update file:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
