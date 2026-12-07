"""Phase 99: the .exe's file details (PyInstaller's --version-file), written from udp/__init__.py.

    python scripts/make_version_info.py build/version_info.txt

Windows shows these in notifications, Task Manager and the file's Properties: the product is "Rangvo"; the file
name is Rangvo.exe (7 Dec 2026; until then UniversalDownloaderPro.exe). Standard library only."""
from __future__ import annotations

import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(name: str) -> str:
    with open(os.path.join(HERE, "udp", "__init__.py"), encoding="utf-8") as f:
        m = re.search(rf'^{name}\s*=\s*"([^"]*)"', f.read(), re.M)
    return m.group(1) if m else ""


def text(version: str, name: str) -> str:
    nums = [int(x) for x in re.findall(r"\d+", version)[:4]]
    nums += [0] * (4 - len(nums))
    t = tuple(nums)
    dotted = ".".join(str(x) for x in t)

    def s(key, val):
        return f"          StringStruct('{key}', '{val}'),\n"
    return ("# UTF-8 – made by scripts/make_version_info.py (Phase 99)\n"
            "VSVersionInfo(\n"
            f"  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004,\n"
            "                    fileType=0x1, subtype=0x0, date=(0, 0)),\n"
            "  kids=[\n"
            "    StringFileInfo([\n"
            "      StringTable('040904B0', [\n"
            + s("CompanyName", name)
            + s("FileDescription", name)
            + s("FileVersion", dotted)
            + s("InternalName", name)
            + s("LegalCopyright", "AGPL-3.0")
            + s("OriginalFilename", "Rangvo.exe")
            + s("ProductName", name)
            + s("ProductVersion", version)
            + "      ])\n"
            "    ]),\n"
            "    VarFileInfo([VarStruct('Translation', [1033, 1200])])\n"
            "  ]\n"
            ")\n")


def main(argv: list[str]) -> int:
    out = argv[1] if len(argv) > 1 else os.path.join("build", "version_info.txt")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text(_read("__version__") or "0.0.0", _read("APP_NAME") or "Rangvo"))
    print("file details written to", out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
