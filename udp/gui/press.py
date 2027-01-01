"""Phase 141: one press movement for every button – it shrinks to 0.97 at once and comes back (looked up 27 Dec 2026:
Emil Kowalski's standards, 100–160 ms; numbers only). The skin's pressed colour comes from `theme.py`; that alone shows
when Windows's animations are off.

A picture of the button is drawn smaller, nothing is moved or laid out again: it costs one small repaint. A button that is
faded as "not available yet" (`ready.py`) doesn't move. The button is looked at while it is down, so one that opens a menu
or loses the mouse comes back too."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QObject, QPoint, QTimer, Qt, QVariantAnimation
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QGraphicsEffect, QPushButton, QToolButton
from shiboken6 import isValid

from . import motion

SCALE, DOWN_MS, UP_MS = 0.97, 100, 160


class _Smaller(QGraphicsEffect):
    k = 1.0

    def draw(self, p: QPainter) -> None:
        off = QPoint()
        pm = self.sourcePixmap(Qt.LogicalCoordinates, off, QGraphicsEffect.NoPad)
        if pm.isNull():
            return
        s = pm.deviceIndependentSize()
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.translate(off.x() + s.width() / 2, off.y() + s.height() / 2)
        p.scale(self.k, self.k)
        p.drawPixmap(QPoint(round(-s.width() / 2), round(-s.height() / 2)), pm)
        p.restore()


class Press(QObject):
    """The app-wide watcher (installed once by theme.apply): only mouse presses reach it."""

    def eventFilter(self, o, e):
        if isinstance(o, (QPushButton, QToolButton)) and e.button() == Qt.LeftButton and o.isEnabled() and \
                motion.allowed() and o.graphicsEffect() is None:
            self.go(o)
        return False

    def go(self, b) -> None:
        fx = _Smaller(b)
        b.setGraphicsEffect(fx)
        self._move(b, fx, 1.0, SCALE, DOWN_MS, lambda: self._wait(b, fx))

    def _move(self, b, fx, start, end, ms, then) -> None:
        a = QVariantAnimation(fx)
        a.setDuration(ms)
        a.setStartValue(start)
        a.setEndValue(end)
        a.setEasingCurve(QEasingCurve.OutQuint)              # (cubic-bezier(.23, 1, .32, 1))

        def step(v):
            fx.k = float(v)
            fx.update()
        a.valueChanged.connect(step)
        a.finished.connect(then)
        a.start(QVariantAnimation.DeleteWhenStopped)

    def _wait(self, b, fx) -> None:
        if not (isValid(b) and isValid(fx)):
            return
        menu = b.menu() is not None
        if b.isDown() and not menu:
            QTimer.singleShot(30, fx, lambda: self._wait(b, fx))
            return
        self._move(b, fx, SCALE, 1.0, UP_MS, lambda: self._end(b, fx))

    @staticmethod
    def _end(b, fx) -> None:
        if isValid(b) and isValid(fx) and b.graphicsEffect() is fx:
            b.setGraphicsEffect(None)
