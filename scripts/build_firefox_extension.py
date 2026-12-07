"""Make the Firefox version of the browser extension from browser_extension/.

    python scripts/build_firefox_extension.py

Creates browser_extension_firefox/ (load it in Firefox: about:debugging → This Firefox →
Load Temporary Add-on → manifest.json) and browser_extension_firefox.zip (upload it to
addons.mozilla.org as an *unlisted* add-on to get it signed for free, then it installs permanently).
"""
import json
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "browser_extension"
DST = ROOT / "browser_extension_firefox"


def build() -> Path:
    if DST.exists():
        shutil.rmtree(DST)
    shutil.copytree(SRC, DST)
    m = json.loads((SRC / "manifest.json").read_text())
    m["background"] = {"scripts": ["background.js"]}          # Firefox: event page, not service worker
    m.pop("key", None)                                         # (Chrome's fixed-ID key – Firefox uses the id below)
    m["browser_specific_settings"] = {"gecko": {"id": "udp@universal-downloader-pro.app",
                                                "strict_min_version": "128.0"}}
    (DST / "manifest.json").write_text(json.dumps(m, indent=2))
    zpath = ROOT / "browser_extension_firefox.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(DST.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(DST).as_posix())
    return DST


if __name__ == "__main__":
    print("Firefox extension written to", build())
