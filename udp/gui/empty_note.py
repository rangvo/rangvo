"""Phase 141: an empty page says one thing and offers one button (Shopify's and Atlassian's rule, looked up 27 Dec 2026)."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QAbstractItemView, QLabel, QPushButton, QVBoxLayout, QWidget
from shiboken6 import isValid

from . import theme


class EmptyNote(QWidget):
    """Lies over `host` (a list, a table, a view) while it is empty. `line` and `action` can change (`say`)."""

    def __init__(self, host: QWidget, icon: str, line: str, button: str = "", action=None, on=None):
        self.host = host
        self.over = host.viewport() if isinstance(host, QAbstractItemView) else host
        super().__init__(self.over, objectName="emptyNote")
        self._on, self._action = on, action
        self._icon, self._words, self._parts = icon, (line, button), None
        self.hide()
        self.over.installEventFilter(self)
        if isinstance(host, QAbstractItemView):
            m = host.model()
            for sig in (m.rowsInserted, m.rowsRemoved, m.modelReset):
                sig.connect(lambda *_a: self.look())
        self.look()

    # Its picture, line and button are made when it is first seen: a page made in the background doesn't wait for them.
    def _made(self) -> tuple:
        if self._parts is None:
            line, button = self._words
            pic = QLabel(alignment=Qt.AlignCenter)
            theme.icon_pixmap(pic, self._icon, theme.MUTED, size=30)
            ln = QLabel(line, alignment=Qt.AlignCenter, wordWrap=True)
            b = QPushButton(button)
            b.clicked.connect(lambda: self._action and self._action())
            lay = QVBoxLayout(self)
            lay.setSpacing(10)
            lay.addStretch(1)
            lay.addWidget(pic)
            lay.addWidget(ln)
            lay.addWidget(b, 0, Qt.AlignHCenter)
            lay.addStretch(1)
            b.setVisible(bool(button))
            self._parts = (ln, b)
        return self._parts

    @property
    def line(self) -> QLabel:
        return self._made()[0]

    @property
    def button(self) -> QPushButton:
        return self._made()[1]

    def say(self, line: str, button: str = "", action=None) -> None:
        self._words, self._action = (line, button), action
        if self._parts is not None:
            self.line.setText(line)
            self.button.setText(button)
            self.button.setVisible(bool(button))
        self.look()

    def look(self) -> None:
        if not (isValid(self) and isValid(self.host)):        # (Phase 142: the page was closed meanwhile)
            return
        empty = self._on() if self._on is not None else self.host.model().rowCount() == 0
        show = bool(empty) and bool(self._words[0])
        if show and self.over.isVisible():
            self._made()
        self.setGeometry(self.over.rect())
        self.setVisible(show)
        if show:
            self.raise_()

    def eventFilter(self, o, e):
        if o is self.over and e.type() in (QEvent.Resize, QEvent.Show):
            if e.type() == QEvent.Show and self._parts is None:
                self.look()
            self.setGeometry(self.over.rect())
        return False
