"""Sign the Find Files source list (Phase 30) – only a list signed with the owner's private key is used by the app.

    python scripts/sign_finder_catalog.py <private-key.pem> [assets/finder_catalog.json]
        writes <list>.sig next to the list (publish both files together, e.g. in your GitHub repository, and put
        the address of the .json in Settings → Find Files → "Source list address")
    python scripts/sign_finder_catalog.py --new-key <folder>
        makes a new key pair (private-key.pem stays with you – never in Git, never shared); paste the printed
        public key into CATALOG_KEY in udp/finder.py, then sign the list again

Keep the private key secret: whoever has it can add sources to every copy of the app. The app still checks every
source like one you add yourself (https only, no addresses on your network, searches never switched on by
themselves).
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    from Cryptodome.PublicKey import ECC
    from Cryptodome.Signature import eddsa
    if len(argv) == 2 and argv[0] == "--new-key":
        folder = Path(argv[1])
        folder.mkdir(parents=True, exist_ok=True)
        key = ECC.generate(curve="ed25519")
        (folder / "finder_catalog_private.pem").write_text(key.export_key(format="PEM"), encoding="ascii")
        pub = base64.b64encode(key.public_key().export_key(format="raw")).decode()
        (folder / "finder_catalog_public.txt").write_text(pub + "\n", encoding="ascii")
        print("public key (put it into CATALOG_KEY in udp/finder.py):", pub)
        return 0
    if not argv or len(argv) > 2:
        print(__doc__)
        return 2
    key = ECC.import_key(Path(argv[0]).read_text(encoding="ascii"))
    lst = Path(argv[1] if len(argv) > 1 else Path(__file__).resolve().parents[1] / "assets" / "finder_catalog.json")
    data = lst.read_bytes()
    cat = json.loads(data.decode("utf-8"))
    if cat.get("v") != 1 or not isinstance(cat.get("sources"), list):
        print("not a source list (needs {\"v\": 1, \"sources\": [...]})")
        return 1
    sig = base64.b64encode(eddsa.new(key, "rfc8032").sign(data)).decode()
    Path(str(lst) + ".sig").write_text(sig + "\n", encoding="ascii")
    print(f"signed {lst.name}: {len(cat['sources'])} sources")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
