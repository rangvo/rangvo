"""Phase 138: motion – small, short, and never in the way.

What is new is always there at once (the page, the folded menu); only a picture of what was there before fades or
slides away on top of it, and clicks go straight through that picture. So a slow PC loses a picture, never time:

* Windows's own switch decides (Settings → Accessibility → Visual effects → Animation effects) – no second switch here;
* a page that takes longer than `SLOW_MS` to photograph isn't photographed again;
* a page with a window of its own inside (the Player's and the Editor's video) is left alone: such a window always
  lies on top, a picture over it can't be seen.
"""
from __future__ import annotations

import os
import sys
import time

from PySide6.QtCore import QEasingCurve, QPoint, QRect, Qt, QVariantAnimation
from PySide6.QtGui import QGuiApplication, QPainter
from PySide6.QtWidgets import QWidget

PAGE_MS, MENU_MS, MARK_MS = 150, 170, 190
SLOW_MS = 45
FORCE: bool | None = None            # (the tests of motion itself)
_slow: set[str] = set()


def _offscreen() -> bool:
    return QGuiApplication.platformName() in ("offscreen", "minimal", "")


def _windows_wants_it() -> bool:
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        on = ctypes.c_int(1)
        if not ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0):   # GETCLIENTAREAANIMATION
            return True
        return bool(on.value)
    except Exception:  # noqa: BLE001 – not known: as most PCs have it
        return True


def allowed() -> bool:
    if os.environ.get("UDP_NO_MOTION"):
        return False
    if FORCE is not None:
        return FORCE
    return not _offscreen() and _windows_wants_it()


def run(owner, ms: int, start, end, step, done=None) -> QVariantAnimation:
    """One movement, as a child of `owner` (it ends with it)."""
    a = QVariantAnimation(owner)
    a.setDuration(ms)
    a.setStartValue(start)
    a.setEndValue(end)
    a.setEasingCurve(QEasingCurve.OutCubic)
    a.valueChanged.connect(step)
    if done is not None:
        a.finished.connect(done)
    a.start(QVariantAnimation.DeleteWhenStopped)
    return a


def has_native(host: QWidget) -> bool:
    """A window of its own (a video) somewhere on what is shown now. Hidden pages aren't walked through."""
    for c in host.children():
        if isinstance(c, QWidget) and not c.isWindow() and c.isVisible() and \
                (c.testAttribute(Qt.WA_NativeWindow) or has_native(c)):
            return True
    return False


def _grab(host: QWidget, rect: QRect | None = None):
    return host.grab(rect) if rect is not None else host.grab()


class Picture(QWidget):
    """What was there before, on top of what is there now. `kind`: "fade", or "wipe" (its edge moves from `a` to
    `b`; `keep` says which side of the edge is still seen)."""

    def __init__(self, host: QWidget, pm, area: QRect, kind: str, ms: int, a: int = 0, b: int = 0, keep: str = "left"):
        super().__init__(host)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self._pm, self._area, self._kind, self._keep = pm, area, kind, keep
        self._opacity, self._over = 1.0, False
        stop(host)
        host._motion_picture = self
        self._place(a)
        self.show()
        self.raise_()
        if kind == "fade":
            self._anim = run(self, ms, 1.0, 0.0, self._fade, self.finish)
        else:
            self._anim = run(self, ms, a, b, self._place, self.finish)

    def _fade(self, v) -> None:
        self._opacity = float(v)
        self.update()

    def _place(self, edge) -> None:
        r = QRect(self._area)
        if self._kind == "wipe":
            if self._keep == "left":
                r.setRight(int(edge) - 1)
            else:
                r.setLeft(int(edge))
        self.setGeometry(r)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setOpacity(self._opacity)
        p.drawPixmap(self._area.topLeft() - self.pos(), self._pm)
        p.end()

    def finish(self) -> None:
        if self._over:
            return
        self._over = True
        host = self.parentWidget()
        if host is not None and getattr(host, "_motion_picture", None) is self:
            host._motion_picture = None
        self.hide()
        self.deleteLater()


def current(host: QWidget) -> Picture | None:
    return getattr(host, "_motion_picture", None)


def stop(host: QWidget) -> None:
    pic = current(host)
    if pic is not None:
        pic.finish()


def photo(host: QWidget, key: str = "", rect: QRect | None = None):
    """A picture of `host` as it looks now, or None (motion off, not on screen, or known to be slow)."""
    if not allowed() or not host.isVisible() or key in _slow or host.window().isMinimized():
        return None
    stop(host)
    if has_native(host):
        return None
    t = time.perf_counter()
    pm = _grab(host, rect) if rect is not None else _grab(host)
    if key and (time.perf_counter() - t) * 1000 > SLOW_MS:
        _slow.add(key)
    return None if pm.isNull() else pm


def fade(host: QWidget, pm, at: QPoint | None = None) -> None:
    """`at`: where the old page stood, seen from `host` now (the menu beside it may have folded meanwhile)."""
    if pm is not None and host.isVisible() and not has_native(host):
        area = QRect(at or QPoint(0, 0), pm.deviceIndependentSize().toSize())
        Picture(host, pm, area, "fade", PAGE_MS)
