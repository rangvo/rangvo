"""Phase 77 – the three winget manifest files for a release (Windows' own "winget install Tanmoy.Rangvo").

    python scripts/make_winget_manifest.py [installer.exe]

Reads the version from udp/__init__.py, takes dist/Rangvo-Setup-<version>.exe (or the file given), computes its
SHA-256 and writes dist/winget/<version>/Tanmoy.Rangvo{,.installer,.locale.en-US}.yaml (manifest schema 1.6).

winget needs the installer at a public, permanent https address: set RANGVO_RELEASE_URL to it (for example a GitHub
release asset) before running this; without it the manifests carry a placeholder and are only a draft. Publishing
them is a pull request to github.com/microsoft/winget-pkgs (`wingetcreate submit dist/winget/<version>`), done by
hand – nothing here uploads anything.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
ID = "Tanmoy.Rangvo"
SCHEMA = "1.6.0"
PLACEHOLDER = "https://example.invalid/Rangvo-Setup-{version}.exe"


def version() -> str:
    text = (APP / "udp" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__\s*=\s*"([^"]+)"', text).group(1)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def manifests(ver: str, digest: str, url: str) -> dict[str, str]:
    head = "# Created by desktop_app/scripts/make_winget_manifest.py (Phase 77)\n"
    common = f"PackageIdentifier: {ID}\nPackageVersion: {ver}\n"
    return {
        f"{ID}.yaml": head + f"# yaml-language-server: $schema=https://aka.ms/winget-manifest.version.{SCHEMA}.schema.json\n"
        + common + f"DefaultLocale: en-US\nManifestType: version\nManifestVersion: {SCHEMA}\n",
        f"{ID}.installer.yaml": head
        + f"# yaml-language-server: $schema=https://aka.ms/winget-manifest.installer.{SCHEMA}.schema.json\n"
        + common
        + "InstallerType: inno\nScope: user\nInstallModes:\n- interactive\n- silent\n- silentWithProgress\n"
        "UpgradeBehavior: install\nProductCode: '{6B8E2A41-3C55-4E8B-9D3A-0F5C2B7D9E11}_is1'\n"
        "Installers:\n- Architecture: x64\n"
        f"  InstallerUrl: {url}\n  InstallerSha256: {digest}\n"
        f"ManifestType: installer\nManifestVersion: {SCHEMA}\n",
        f"{ID}.locale.en-US.yaml": head
        + f"# yaml-language-server: $schema=https://aka.ms/winget-manifest.defaultLocale.{SCHEMA}.schema.json\n"
        + common
        + "PackageLocale: en-US\nPublisher: Tanmoy\nPackageName: Rangvo\nLicense: AGPL-3.0-or-later\n"
        "ShortDescription: Downloads, media, reader and PDF tools in one free desktop app.\n"
        "Description: Rangvo (formerly Universal Downloader Pro) is a free desktop app – download manager, link "
        "grabber, torrents, player, converter, video editor, screen recorder, e-book reader and library, and PDF "
        "tools with OCR and signing. Everything runs on your PC; no account, no telemetry.\n"
        "Moniker: rangvo\nTags:\n- download-manager\n- pdf\n- ocr\n- ebook-reader\n- video-player\n- converter\n"
        f"ManifestType: defaultLocale\nManifestVersion: {SCHEMA}\n",
    }


def main(argv: list[str]) -> int:
    ver = version()
    exe = Path(argv[1]) if len(argv) > 1 else APP / "dist" / f"Rangvo-Setup-{ver}.exe"
    if not exe.is_file():
        print(f"[i] winget: no installer at {exe} – nothing written")
        return 1
    url = os.environ.get("RANGVO_RELEASE_URL", "").strip() or PLACEHOLDER.format(version=ver)
    out = APP / "dist" / "winget" / ver
    out.mkdir(parents=True, exist_ok=True)
    for name, text in manifests(ver, sha256(exe), url).items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")
    print(f"winget manifests: {out}")
    if url.startswith("https://example.invalid/"):
        print("[i] a draft: set RANGVO_RELEASE_URL to the installer's public address and run this again")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
