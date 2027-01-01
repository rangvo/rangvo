"""Phase 131 – the printer calls that can take many seconds, made without Python's lock.

PySide6 keeps that lock while Qt draws on a printer and while the driver ends the document (measured: the window stood
still even with the printing on a thread of its own). The same few Qt functions are called here directly through ctypes,
which lets the lock go – on the very same QPrinter, so every setting made in the Windows print window stays. When a name
isn't found (another Qt, another system) the ordinary PySide call is used: printing works, the window then waits as
before. Nothing is downloaded and no program is started; only the Qt files the app already uses are opened."""
from __future__ import annotations

import ctypes
import os
import sys

import PySide6
import shiboken6
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPainter

_VOID, _BOOL, _PTR, _INT = None, ctypes.c_bool, ctypes.c_void_p, ctypes.c_int
# key: (library, name in the file, result, arguments)
if sys.platform == "win32":
    _NAMES = {
        "begin": ("Gui", "?begin@QPainter@@QEAA_NPEAVQPaintDevice@@@Z", _BOOL, [_PTR, _PTR]),
        "end": ("Gui", "?end@QPainter@@QEAA_NXZ", _BOOL, [_PTR]),
        "draw": ("Gui", "?drawImage@QPainter@@QEAAXAEBVQRectF@@AEBVQImage@@0V?$QFlags@W4ImageConversionFlag@Qt@@@@@Z",
                 _VOID, [_PTR, _PTR, _PTR, _PTR, _INT]),
        "new_page": ("PrintSupport", "?newPage@QPrinter@@UEAA_NXZ", _BOOL, [_PTR]),
    }
else:
    _NAMES = {
        "begin": ("Gui", "_ZN8QPainter5beginEP12QPaintDevice", _BOOL, [_PTR, _PTR]),
        "end": ("Gui", "_ZN8QPainter3endEv", _BOOL, [_PTR]),
        "draw": ("Gui", "_ZN8QPainter9drawImageERK6QRectFRK6QImageS2_6QFlagsIN2Qt19ImageConversionFlagEE", _VOID,
                 [_PTR, _PTR, _PTR, _PTR, _INT]),
        "new_page": ("PrintSupport", "_ZN8QPrinter7newPageEv", _BOOL, [_PTR]),
    }
_found: dict | None = None


def _library(part: str) -> str:
    base = os.path.dirname(PySide6.__file__)
    if sys.platform == "win32":
        return os.path.join(base, f"Qt6{part}.dll")
    return os.path.join(base, "Qt", "lib", f"libQt6{part}.so.6")


def _functions() -> dict:
    global _found
    if _found is None:
        out = {}
        try:
            libs = {}
            for key, (part, name, result, args) in _NAMES.items():
                lib = libs.get(part) or libs.setdefault(part, ctypes.CDLL(_library(part)))
                fn = getattr(lib, name)
                fn.restype, fn.argtypes = result, args
                out[key] = fn
        except (OSError, AttributeError):
            out = {}                              # (all or none: never half one way, half the other)
        _found = out
    return _found


def available() -> bool:
    """True when the window can stay live while the printer's driver works."""
    return bool(_functions())


def _at(obj) -> int:
    return shiboken6.getCppPointer(obj)[0]


def begin(painter: QPainter, printer) -> bool:
    fn = _functions().get("begin")
    return bool(fn(_at(painter), _at(printer))) if fn else painter.begin(printer)


def end(painter: QPainter) -> bool:
    fn = _functions().get("end")
    return bool(fn(_at(painter))) if fn else painter.end()


def new_page(printer) -> bool:
    fn = _functions().get("new_page")
    return bool(fn(_at(printer))) if fn else printer.newPage()


def draw_image(painter: QPainter, target: QRectF, image: QImage) -> None:
    fn = _functions().get("draw")
    if not fn:
        painter.drawImage(target, image)
        return
    source = QRectF(image.rect())
    fn(_at(painter), _at(target), _at(image), _at(source), 0)           # (0 = Qt.AutoColor)
