"""Every icon file of the app from assets/logo.svg (2.42.3) – the window, taskbar and tray icon (assets/icon.ico,
16–256 px), the side bar's picture (assets/icon.png) and the browser extensions' icons. Run it after changing the
logo:  python scripts/make_icons.py"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
EXT_SIZES = (16, 32, 48, 128)


def render(size: int, svg: Path) -> bytes:
    """The logo as a PNG of size × size pixels (drawn at that size, so small icons stay sharp)."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    QSvgRenderer(str(svg)).render(p, QRectF(0, 0, size, size))
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def ico(pngs: dict[int, bytes]) -> bytes:
    """A Windows .ico holding PNG images (Windows Vista and later)."""
    head = struct.pack("<HHH", 0, 1, len(pngs))
    entries, data = b"", b""
    offset = 6 + 16 * len(pngs)
    for size, png in sorted(pngs.items()):
        d = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", d, d, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    return head + entries + data


def main(app: Path = APP) -> list[Path]:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication        # (the full one: the app or a test may need widgets later)
    _qt = QApplication.instance() or QApplication(sys.argv[:1])  # noqa: F841
    svg = app / "assets" / "logo.svg"
    pngs = {s: render(s, svg) for s in ICO_SIZES}
    out = [app / "assets" / "icon.ico", app / "assets" / "icon.png"]
    out[0].write_bytes(ico(pngs))
    out[1].write_bytes(pngs[256])
    for ext in ("browser_extension", "browser_extension_firefox"):
        d = app / ext / "icons"
        if d.is_dir():
            for s in EXT_SIZES:
                p = d / f"icon{s}.png"
                p.write_bytes(pngs.get(s) or render(s, svg))
                out.append(p)
    return out


if __name__ == "__main__":
    for p in main():
        print(p.relative_to(APP))
