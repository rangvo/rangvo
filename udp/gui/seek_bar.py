"""Phase 145b: the Player's seek bar. A click goes there (it moved one second until now), dragging shows the film as you go,
resting on it shows the time, the chapter and a small picture – as YouTube, PotPlayer and mpv's uosc do it."""
from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QFrame, QLabel, QSlider, QStyle, QStyleOptionSlider, QVBoxLayout

from . import theme


def clock(secs: float | None) -> str:
    s = int(max(0, secs or 0))
    h, r = divmod(s, 3600)
    return f"{h}:{r // 60:02d}:{r % 60:02d}" if h else f"{r // 60}:{r % 60:02d}"


class JumpSlider(QSlider):
    """A slider whose knob goes where you press (Qt moves it by a step)."""

    def _knob(self) -> int:
        o = QStyleOptionSlider()
        self.initStyleOption(o)
        return self.style().subControlRect(QStyle.CC_Slider, o, QStyle.SC_SliderHandle, self).width()

    def value_at(self, x: float) -> int:
        k = self._knob()
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), int(x - k / 2), max(1, self.width() - k))

    def x_of(self, value: float) -> int:
        k = self._knob()
        return k // 2 + QStyle.sliderPositionFromValue(self.minimum(), self.maximum(), int(value), max(1, self.width() - k))

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self.orientation() != Qt.Horizontal or not self.isEnabled():
            return super().mousePressEvent(e)
        e.accept()
        self.setSliderDown(True)
        self._go(e.position().x())

    def mouseMoveEvent(self, e):
        if self.isSliderDown() and self.orientation() == Qt.Horizontal:
            e.accept()
            self._go(e.position().x())
        else:
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.isSliderDown() and e.button() == Qt.LeftButton and self.orientation() == Qt.Horizontal:
            e.accept()
            self.setSliderDown(False)                     # (says sliderReleased)
        else:
            super().mouseReleaseEvent(e)

    def _go(self, x: float) -> None:
        v = self.value_at(x)
        if v != self.value():
            self.setValue(v)
        self.sliderMoved.emit(v)


class Bubble(QFrame):
    """What is at that place of the film. A window of its own: the picture of the film is drawn by the player's engine, a part
    of the page would lie under it."""

    def __init__(self):
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setObjectName("card")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.pic = QLabel(alignment=Qt.AlignCenter)
        self.name = QLabel(alignment=Qt.AlignCenter)
        self.when = QLabel(alignment=Qt.AlignCenter, objectName="hint")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(3)
        for w in (self.pic, self.name, self.when):
            lay.addWidget(w)

    def say(self, img, name: str, when: str) -> None:
        if img is not None:
            h, w, _c = img.shape
            self.pic.setPixmap(QPixmap.fromImage(QImage(img.data, w, h, w * 3, QImage.Format_RGB888).copy()))
        self.pic.setVisible(img is not None)
        self.name.setText(self.name.fontMetrics().elidedText(name, Qt.ElideRight, 230))
        self.name.setVisible(bool(name))
        self.when.setText(when)
        self.adjustSize()


class SeekBar(JumpSlider):
    """Tenths of a second. `scrub(secs)`: while the knob is dragged, a few times a second."""
    scrub = Signal(float)
    seen = Signal(float, object)                      # (from the pictures' thread)

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setRange(0, 0)
        self.setMouseTracking(True)
        self.chapters: list[tuple[float, str]] = []
        self.marks: list[float] = []
        self.loop: tuple = (None, None)
        self.peek = None
        self.from_live = False                        # (live TV: the time is told as "2:10 behind")
        self._bubble: Bubble | None = None
        self._over: float | None = None
        self._last_scrub = 0.0
        self._scrub_t: float | None = None
        self._later = QTimer(self, singleShot=True, interval=90)
        self._later.timeout.connect(self._scrub_now)
        self.sliderMoved.connect(self._dragged)
        self.sliderReleased.connect(self._dropped)
        self.seen.connect(self._picture)

    # ------------------------------------------------------------------ what it shows
    def show_film(self, chapters=(), marks=(), loop=(None, None)) -> None:
        new = (list(chapters), list(marks), tuple(loop))
        if new != (self.chapters, self.marks, self.loop):
            self.chapters, self.marks, self.loop = new
            self.update()

    def chapter_at(self, t: float) -> str:
        name = ""
        for start, title in self.chapters:
            if start <= t + 0.05:
                name = title
        return name

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.maximum() <= 0 or not (self.chapters or self.marks or self.loop[0] is not None):
            return
        p = QPainter(self)
        mid = self.height() // 2
        knob = self.x_of(self.value())
        gap = self.palette().window().color()
        for start, _name in self.chapters:
            x = self.x_of(start * 10)
            if start > 0.5 and abs(x - knob) > 9:                         # a gap in the bar where a chapter begins
                p.fillRect(QRect(x - 1, mid - 3, 2, 6), gap)
        a, b = self.loop
        if a is not None:
            xa = self.x_of(a * 10)
            xb = self.x_of(b * 10) if b is not None else xa + 2
            p.fillRect(QRect(xa, mid + 6, max(2, xb - xa), 2), QColor(theme.ACCENT))
        for t in self.marks:                                              # your bookmarks: a small stroke above the bar
            p.fillRect(QRect(self.x_of(t * 10) - 1, mid - 9, 2, 5), QColor(theme.ACCENT))
        p.end()

    # ------------------------------------------------------------------ under the pointer
    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        self._look(e.position().x())

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        self._look(e.position().x())

    def leaveEvent(self, e):
        super().leaveEvent(e)
        if not self.isSliderDown():
            self.hide_bubble()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.hide_bubble()

    def hide_bubble(self) -> None:
        self._over = None
        if self._bubble is not None:
            self._bubble.hide()

    def _look(self, x: float) -> None:
        if self.maximum() <= 0:
            return self.hide_bubble()
        t = self.value_at(x) / 10
        self._over = t
        self._say(t, self.peek.want(t) if self.peek is not None else None)

    def _say(self, t: float, img) -> None:
        if self._bubble is None:
            self._bubble = Bubble()
        b = self._bubble
        behind = self.maximum() / 10 - t
        when = (f"−{clock(behind)}" if behind > 3 else "Live") if self.from_live else clock(t)
        if img is None and b.isVisible() and b.pic.isVisible():           # (the last picture stays until the next one is here)
            b.name.setText(b.name.fontMetrics().elidedText(self.chapter_at(t), Qt.ElideRight, 230))
            b.when.setText(when)
        else:
            b.say(img, self.chapter_at(t), when)
        at = self.mapToGlobal(QPoint(self.x_of(t * 10), 0))
        scr = (QGuiApplication.screenAt(at) or self.screen()).availableGeometry()
        size = b.sizeHint()
        b.move(max(scr.left() + 4, min(scr.right() - size.width() - 4, at.x() - size.width() // 2)), at.y() - size.height() - 6)
        if not b.isVisible():
            b.show()

    def _picture(self, t: float, img) -> None:
        if self._over is not None and self._bubble is not None and self._bubble.isVisible() and \
                self.peek is not None and abs(t - self._over) <= max(12.0, self.maximum() / 10 * 0.02):
            self._say(self._over, img)

    # ------------------------------------------------------------------ dragging
    def _dragged(self, v: int) -> None:
        self._scrub_t = v / 10
        if time.monotonic() - self._last_scrub > 0.09:
            self._scrub_now()
        elif not self._later.isActive():
            self._later.start()

    def _scrub_now(self) -> None:
        if self._scrub_t is not None and self.isSliderDown():
            t, self._scrub_t = self._scrub_t, None
            self._last_scrub = time.monotonic()
            self.scrub.emit(t)

    def _dropped(self) -> None:
        self._scrub_t = None
        self._later.stop()
        if not self.underMouse():
            self.hide_bubble()

    def close_all(self) -> None:
        self.hide_bubble()
        if self._bubble is not None:
            self._bubble.deleteLater()
            self._bubble = None
