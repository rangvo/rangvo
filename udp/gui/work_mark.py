"""Phase 142: how work in progress is shown – one thin, still line and words, in the page's own place at the bottom.

The owner, 27 Dec, about the light that ran round the page (Phase 141): it "does not align properly with container
borders and feels too aggressive … Remove this animation immediately". It is gone from every page. What Apple, NN/g and
UX Tigers say (looked up 27 Dec 2026): show how far it is wherever that is known; a loop that runs for a long time tells
nobody anything. So: a line 4 px high as wide as the row it stands in, filled as far as the work really is (it glides to
the new place in 0.4 s); when that isn't known, the same line pale and still, and the words beside it count the seconds."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QProgressBar

from . import motion, theme

HEIGHT, GLIDE_MS = 4, 400


class CalmBar(QProgressBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextVisible(False)
        self.setFixedHeight(HEIGHT)
        self.shown = 0.0                                     # where the line's end is drawn, 0–1
        self._glide = QVariantAnimation(self)
        self._glide.setDuration(GLIDE_MS)
        self._glide.setEasingCurve(QEasingCurve.OutCubic)
        self._glide.valueChanged.connect(self._at)
        self.valueChanged.connect(self._go)

    @property
    def known(self) -> bool:
        return self.maximum() > self.minimum()

    def part(self) -> float:
        return (self.value() - self.minimum()) / (self.maximum() - self.minimum()) if self.known and self.value() >= 0 else 0.0

    def _at(self, v) -> None:
        self.shown = float(v)
        self.update()

    def _go(self, *_):
        end = max(0.0, min(1.0, self.part()))
        self._glide.stop()
        if end > self.shown and self.isVisible() and motion.allowed():
            self._glide.setStartValue(self.shown)
            self._glide.setEndValue(end)
            self._glide.start()
        else:                                                # (a new piece of work starts at the beginning at once)
            self._at(end)

    def hideEvent(self, e):
        self._glide.stop()
        self.shown = 0.0
        super().hideEvent(e)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        r = QRectF(self.rect())
        p.setBrush(QColor(theme.BORDER))
        p.drawRoundedRect(r, 2, 2)
        c = QColor(theme.ACCENT)
        if not self.known:
            c.setAlpha(110)
            p.setBrush(c)
            p.drawRoundedRect(r, 2, 2)
        elif self.shown > 0:
            p.setBrush(c)
            p.drawRoundedRect(QRectF(0, 0, max(r.height(), r.width() * self.shown), r.height()), 2, 2)
        p.end()
