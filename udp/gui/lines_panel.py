"""Phase 145b: what is said in the film (or sung), line by line: it follows the film, a click goes there, a word finds its place.
Under it, the subtitles made from the speech on this PC."""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton, QVBoxLayout,
                               QWidget)

from .. import spoken
from . import theme
from .seek_bar import clock

REST = 5.0                   # seconds the list stays where you scrolled it


class LinesPanel(QWidget):
    go = Signal(float)
    make = Signal(str, bool)                        # model, in English
    stop_making = Signal()
    wanted = Signal()                               # somebody wants to search: read the lines now

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cues: list[tuple[float, float, str]] = []
        self.shown: list[int] = []                  # row -> cue
        self.delay = 0.0
        self._now = self._hit = -1
        self._last = 0.0                            # where the film is
        self._touched = 0.0
        self._busy = False
        self.search = QLineEdit(placeholderText="Find what was said")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Find what was said (Ctrl+F)")
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self.next_hit)
        self.list = QListWidget()
        self.list.setMinimumHeight(140)
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(self._clicked)
        self.list.viewport().installEventFilter(self)
        self.note = QLabel("", objectName="hint")
        self.note.setWordWrap(True)
        self.make_b = QPushButton(theme.icon("account-voice"), "Subtitles from the speech")
        m = QMenu(self)
        m.addAction("As it is spoken – quicker", lambda: self.make.emit("base", False))
        m.addAction("As it is spoken – better, slower (use it for Bengali and Hindi)", lambda: self.make.emit("small", False))
        m.addSeparator()
        m.addAction("In English – quicker", lambda: self.make.emit("base", True))
        m.addAction("In English – better, slower", lambda: self.make.emit("small", True))
        self.make_b.setMenu(m)
        self.stop_b = QPushButton(theme.icon("stop"), "Stop")
        self.stop_b.clicked.connect(self.stop_making)
        self.stop_b.hide()
        row = QHBoxLayout()
        row.addWidget(self.make_b)
        row.addWidget(self.stop_b)
        row.addStretch()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.search)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.note)
        lay.addLayout(row)

    # ------------------------------------------------------------------ what is in it
    def show_lines(self, cues: list, note: str = "") -> None:
        self.cues, self._now, self._hit = list(cues), -1, -1
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self._filter()

    def show_words(self, words: list[str], note: str) -> None:
        """A text without times (a song's words): to read only."""
        self.show_lines([], note)
        for w in words:
            it = QListWidgetItem(w)
            it.setFlags(Qt.ItemIsEnabled)
            self.list.addItem(it)

    def say(self, note: str) -> None:
        self.note.setText(note)
        self.note.setVisible(bool(note))

    def working(self, on: bool) -> None:
        self._busy = on
        self.make_b.setVisible(not on)
        self.stop_b.setVisible(on)

    def _filter(self, *_a) -> None:
        words = self.search.text().strip()
        if words and not self.cues:
            self.wanted.emit()
        self.shown = spoken.find(self.cues, words) if words else list(range(len(self.cues)))
        self.list.setUpdatesEnabled(False)
        self.list.clear()
        for i in self.shown:
            t, _e, text = self.cues[i]
            it = QListWidgetItem(f"{clock(t + self.delay)}   {' '.join(text.split())}")
            it.setToolTip(text)
            self.list.addItem(it)
        self.list.setUpdatesEnabled(True)
        self._now = -1
        self._mark(self._last)

    # ------------------------------------------------------------------ with the film
    def follow(self, pos: float) -> None:
        """The line said now is marked, and in sight (unless you are looking through the list)."""
        self._last = pos
        if self.cues and self.isVisible():
            self._mark(pos)

    def _mark(self, pos: float) -> None:
        i = spoken.line_at(self.cues, pos - self.delay) if self.cues else -1
        if i == self._now:
            return
        self._now = i
        try:
            row = self.shown.index(i)
        except ValueError:
            row = -1
        self.list.setCurrentRow(row)
        if row >= 0 and time.monotonic() - self._touched > REST:
            self.list.scrollToItem(self.list.item(row), QListWidget.PositionAtCenter)

    def next_hit(self) -> bool:
        """Enter: the next place where it is said, after the last one gone to (then from the beginning again)."""
        if not self.search.text().strip():
            return False
        if not self.shown or not self.cues:
            if not self.cues:
                self.wanted.emit()
            return False
        after = [i for i in self.shown if self.cues[i][0] + self.delay > self._last + 0.2 and i != self._hit]
        self._goto((after or self.shown)[0])
        return True

    def _goto(self, i: int) -> None:
        self._hit, self._last = i, self.cues[i][0] + self.delay
        self.go.emit(max(0.0, self._last))

    def _clicked(self, it) -> None:
        r = self.list.row(it)
        if self.cues and 0 <= r < len(self.shown):
            self._goto(self.shown[r])

    def eventFilter(self, _o, e):
        if e.type() in (QEvent.Wheel, QEvent.MouseButtonPress):
            self._touched = time.monotonic()
        return False
