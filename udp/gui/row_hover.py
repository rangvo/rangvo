"""Phase 141: the row under the pointer is lit, in every column (IBM's Carbon: row hover is always on, it helps the eye
follow a line). A thin sheet of the text's colour lies over the row – the table itself isn't drawn differently."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QCursor, QPainter
from PySide6.QtWidgets import QTableView, QWidget
from shiboken6 import isValid

from . import theme

ALPHA = 15                              # of 255: the words under it lose no contrast one could measure as less than AA


class RowHover(QWidget):
    def __init__(self, table: QTableView):
        super().__init__(table.viewport())
        self.table, self.row = table, -1
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        table.setMouseTracking(True)
        table.viewport().setMouseTracking(True)
        table.viewport().installEventFilter(self)
        for bar in (table.verticalScrollBar(), table.horizontalScrollBar()):
            bar.valueChanged.connect(lambda _v: self._under_pointer())
        table.model().rowsRemoved.connect(lambda *_a: self.light(-1))
        table.model().modelReset.connect(lambda: self.light(-1))
        self.hide()

    def _under_pointer(self) -> None:
        if not isValid(self) or self.row < 0:
            return
        vp = self.table.viewport()
        at: QPoint = vp.mapFromGlobal(QCursor.pos())
        self.light(self.table.rowAt(at.y()) if vp.rect().contains(at) else -1)

    def light(self, row: int) -> None:
        if not isValid(self):                      # (the window closes: the list empties itself after this sheet is gone)
            return
        quiet = getattr(self.table, "quiet_row", None)              # (Phase 142: opened details aren't a row to click)
        if row >= 0 and quiet is not None and quiet(row):
            row = -1
        self.row = row
        if row < 0:
            self.hide()
            return
        self.setGeometry(QRect(0, self.table.rowViewportPosition(row), self.table.viewport().width(),
                               self.table.rowHeight(row)))
        self.show()
        self.raise_()

    def eventFilter(self, o, e):
        t = e.type()
        if t == QEvent.MouseMove:
            row = self.table.rowAt(int(e.position().y()))
            if row != self.row:
                self.light(row)
        elif t in (QEvent.Leave, QEvent.Hide):
            self.light(-1)
        elif t == QEvent.Resize and self.row >= 0:
            self.light(self.row)
        return False

    def paintEvent(self, _e) -> None:
        c = QColor(theme.TEXT)
        c.setAlpha(ALPHA)
        QPainter(self).fillRect(self.rect(), c)
