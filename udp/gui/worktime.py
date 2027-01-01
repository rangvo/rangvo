"""A line of text and a bar for one long work: what is being done, how far it is, how long it still takes
(udp/timeleft.py). The time is worked out again every second, also when the work itself says nothing."""
from __future__ import annotations

from PySide6.QtCore import QObject, QTimer

from ..timeleft import TimeLeft


class WorkTime(QObject):
    def __init__(self, parent, show, bar=None):
        """show(text) puts the line up; bar: a QProgressBar (its own range is used)."""
        super().__init__(parent)
        self.show, self.bar = show, bar
        self.left = TimeLeft()
        self.what = ""
        self.on = False
        self.tick = QTimer(self)
        self.tick.setInterval(1000)
        self.tick.timeout.connect(self._draw)

    def begin(self, what: str) -> None:
        self.what, self.on = what, True
        self.left.begin()
        if self.bar is not None:
            self.bar.setValue(self.bar.minimum())
        self.show(what)
        self.tick.start()

    def tell(self, what: str | None = None, frac: float | None = None) -> None:
        if not self.on:                                  # (a last word of a work that was stopped)
            return
        new = bool(what) and what != self.what
        if what:
            self.what = what
        if frac is not None:
            self.left.feed(frac)
            if self.bar is not None:
                lo, hi = self.bar.minimum(), self.bar.maximum()
                self.bar.setValue(lo + int(self.left.frac * (hi - lo)))
        if new:
            self._draw()

    def end(self) -> None:
        self.on = False
        self.tick.stop()

    def _draw(self) -> None:
        t = self.left.text()
        self.show(f"{self.what}  {t}" if t else self.what)
