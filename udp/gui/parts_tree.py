"""31 Dec 2026 – "On this page" as a tree (the owner: "I cannot see what is what").

As the layers panels of Illustrator, Photoshop and Figma do it: a group opens and closes with its arrow, each row has a small
picture and a name, an eye (shown or hidden) and a lock. A double-click on a name (or F2) renames it, a row is dragged into
another group or out of its group, pointing at a row shows the thing on the page.

The widget only shows and asks: what changes is done by the editor (`renamed`, `eye`, `padlock`, `dropped`). Its rows can be asked
one after the other like a list's (`count()`, `item(n)`): opened or not, a row is a row.
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QLabel, QLineEdit, QProgressBar, QStyledItemDelegate, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from . import theme

NAME, EYE, LOCK = 0, 1, 2
ROLE_PATH = Qt.UserRole + 20             # a group's row: its path
ROLE_CAN = Qt.UserRole + 21              # it can be renamed, hidden, locked and dragged


class Row(QTreeWidgetItem):
    """A row that can be used like a list's item (one text, one picture)."""

    def __init__(self, *a):
        if len(a) == 2 and not isinstance(a[0], str):         # (icon, text) – as QListWidgetItem
            super().__init__([a[1]])
            QTreeWidgetItem.setIcon(self, NAME, a[0])
        else:
            super().__init__([a[0]] if a else [""])

    def text(self, col: int = NAME) -> str:
        return QTreeWidgetItem.text(self, col)

    def setText(self, *a) -> None:
        QTreeWidgetItem.setText(self, *((NAME, a[0]) if len(a) == 1 else a))

    def icon(self, col: int = NAME):
        return QTreeWidgetItem.icon(self, col)

    def setIcon(self, *a) -> None:
        QTreeWidgetItem.setIcon(self, *((NAME, a[0]) if len(a) == 1 else a))

    def data(self, *a):
        return QTreeWidgetItem.data(self, *((NAME, a[0]) if len(a) == 1 else a))

    def setData(self, *a) -> None:
        QTreeWidgetItem.setData(self, *((NAME, a[0], a[1]) if len(a) == 2 else a))

    def setForeground(self, *a) -> None:
        QTreeWidgetItem.setForeground(self, *((NAME, a[0]) if len(a) == 1 else a))

    def setToolTip(self, *a) -> None:
        QTreeWidgetItem.setToolTip(self, *((NAME, a[0]) if len(a) == 1 else a))

    def rows(self) -> list:
        """All rows in this one, on every level."""
        out = []
        for i in range(self.childCount()):
            out.append(self.child(i))
            out += self.child(i).rows()
        return out


class _Names(QStyledItemDelegate):
    """Renaming in place: the name alone (not the whole row) becomes a small box."""

    def createEditor(self, parent, option, index):
        if index.column() != NAME or not index.data(ROLE_CAN):
            return None
        e = QLineEdit(parent)
        e.setFrame(False)
        e.setMaxLength(80)
        return e

    def setEditorData(self, editor, index):
        editor.setText(index.data(Qt.DisplayRole))
        editor.selectAll()

    def setModelData(self, editor, model, index):
        name = " ".join(editor.text().split())
        if name and name != index.data(Qt.DisplayRole):
            self.parent().name_typed(index, name)

    def updateEditorGeometry(self, editor, option, index):
        r = QRect(option.rect)
        r.setLeft(r.left() + self.parent().iconSize().width() + 6)
        editor.setGeometry(r)


class PartsTree(QTreeWidget):
    renamed = Signal(object, str)        # a row, its new name
    eye = Signal(object)                 # the eye of a row was clicked
    padlock = Signal(object)             # … its lock
    dropped = Signal(object, object)     # [rows], the path of the group they go to (() : in none)
    itemEntered = Signal(object)         # (as a list's: only the row)
    itemClicked = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(3)
        self.setHeaderHidden(True)
        self.setIndentation(14)
        self.setUniformRowHeights(True)
        self.setExpandsOnDoubleClick(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.ElideRight)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setEditTriggers(QAbstractItemView.EditKeyPressed)
        self.setItemDelegate(_Names(self))
        h = self.header()
        h.setStretchLastSection(False)
        h.setMinimumSectionSize(20)
        h.setSectionResizeMode(NAME, QHeaderView.Stretch)
        for c in (EYE, LOCK):
            h.setSectionResizeMode(c, QHeaderView.Fixed)
            h.resizeSection(c, 22)
        self._over = None
        self.closed: set = {("Emblem", "Small ornaments"), ("Text",)}        # groups that are shut (kept while the program runs)
        self.itemExpanded.connect(lambda it: self._folded(it, False))
        self.itemCollapsed.connect(lambda it: self._folded(it, True))
        self.setMouseTracking(True)

    # ---- as a list
    def addItem(self, row) -> None:
        self.addTopLevelItem(row)

    def _all(self) -> list:
        out = []
        for i in range(self.topLevelItemCount()):
            out.append(self.topLevelItem(i))
            out += self.topLevelItem(i).rows()
        return out

    def count(self) -> int:
        return len(self._all())

    def item(self, n: int):
        rows = self._all()
        return rows[n] if 0 <= n < len(rows) else None

    def row(self, it) -> int:
        return next((n for n, r in enumerate(self._all()) if r is it), -1)

    def selectedIndexes(self) -> list:
        return [i for i in super().selectedIndexes() if i.column() == NAME]        # (one for each row)

    # ---- groups
    def _folded(self, it, shut: bool) -> None:
        p = it.data(ROLE_PATH) if isinstance(it, Row) else None
        if p:
            (self.closed.add if shut else self.closed.discard)(tuple(p))

    def fold_as_kept(self) -> None:
        was = self.blockSignals(True)
        for r in self._all():
            p = r.data(ROLE_PATH)
            if p:
                r.setExpanded(tuple(p) not in self.closed)
        self.blockSignals(was)

    def show_row(self, row) -> None:
        """A row in a shut group comes into sight."""
        p = row.parent()
        while p is not None:
            p.setExpanded(True)
            p = p.parent()
        self.scrollToItem(row, QAbstractItemView.EnsureVisible)

    # ---- the mouse
    def mouseMoveEvent(self, e):
        it = self.itemAt(e.position().toPoint())
        if it is not self._over:
            self._over = it
            if it is not None:
                self.itemEntered.emit(it)
            self.viewport().update()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        self._over = None
        self.viewport().update()
        super().leaveEvent(e)

    def _spot(self, pos):
        ix = self.indexAt(pos)
        return self.itemFromIndex(ix.siblingAtColumn(NAME)) if ix.isValid() else None, ix.column() if ix.isValid() else -1

    def mousePressEvent(self, e):
        it, col = self._spot(e.position().toPoint())
        if e.button() == Qt.LeftButton and it is not None and col in (EYE, LOCK) and it.data(ROLE_CAN):
            (self.eye if col == EYE else self.padlock).emit(it)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        it, col = self._spot(e.position().toPoint())
        super().mouseReleaseEvent(e)
        if e.button() == Qt.LeftButton and it is not None and col == NAME:
            self.itemClicked.emit(it)

    def mouseDoubleClickEvent(self, e):
        it, col = self._spot(e.position().toPoint())
        if it is not None and col == NAME and it.data(ROLE_CAN) and e.button() == Qt.LeftButton:
            self.editItem(it, NAME)
            e.accept()
            return
        if col in (EYE, LOCK):
            self.mousePressEvent(e)
            return
        super().mouseDoubleClickEvent(e)

    def edit_name(self, row) -> None:
        self.setCurrentItem(row)
        self.editItem(row, NAME)

    def name_typed(self, index, name: str) -> None:
        self.renamed.emit(self.itemFromIndex(index), name)

    # ---- dragging rows
    def startDrag(self, actions):
        if any(r.data(ROLE_CAN) for r in self.selectedItems()):
            super().startDrag(actions)

    def target_of(self, pos) -> tuple | None:
        """Where a row let go here belongs: the group under the pointer, the group of the row there, or none."""
        it = self.itemAt(pos)
        if it is None:
            return ()
        p = it.data(ROLE_PATH)
        r = self.visualItemRect(it)
        if p:                                                # (right at a group's upper edge: beside it, not in it)
            return tuple(p)[:-1] if pos.y() < r.top() + 5 else tuple(p)
        up = it.parent()
        return tuple(up.data(ROLE_PATH)) if up is not None and up.data(ROLE_PATH) else ()

    def dragMoveEvent(self, e):
        super().dragMoveEvent(e)
        if e.source() is self:
            e.accept()

    def dropEvent(self, e):
        rows = [r for r in self.selectedItems() if r.data(ROLE_CAN)]
        to = self.target_of(e.position().toPoint())
        e.setDropAction(Qt.IgnoreAction)                     # (the editor changes the page, then the rows are made anew)
        e.accept()
        self.setState(QAbstractItemView.NoState)
        self.viewport().update()
        if rows and to is not None:
            self.dropped.emit(rows, to)

    # ---- the eye and the lock: seen when they say something, and on the row under the pointer
    def drawRow(self, painter, option, index):
        super().drawRow(painter, option, index)
        it = self.itemFromIndex(index.siblingAtColumn(NAME))
        if it is None or not it.data(ROLE_CAN):
            return
        off, shut = bool(it.data(EYE, Qt.UserRole)), bool(it.data(LOCK, Qt.UserRole))
        here = it is self._over
        for col, on, name in ((EYE, off or here, "eye-off-outline" if off else "eye-outline"),
                              (LOCK, shut or here, "lock-outline" if shut else "lock-open-outline")):
            if not on:
                continue
            r = self.visualRect(index.siblingAtColumn(col))
            painter.save()
            painter.setOpacity(1.0 if off and col == EYE or shut and col == LOCK else 0.6)
            theme.icon(name).paint(painter, QRect(r.center().x() - 7, r.center().y() - 7, 15, 15))
            painter.restore()

    def sizeHintForRow(self, row):
        return max(super().sizeHintForRow(row), 26)


class Working(QWidget):
    """What is being done in the background, with a bar that moves and the time left (AGENTS.md: anything over 3 seconds). How
    long it takes is learned from the last time, for each kind of work."""
    pace: dict = {}                      # kind of work -> seconds for each million pixels

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 2)
        lay.setSpacing(3)
        self.label = QLabel("", objectName="hint")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.bar.setRange(0, 1000)
        lay.addWidget(self.label)
        lay.addWidget(self.bar)
        self.kind, self.since, self.size, self.still = "", 0.0, 1.0, None
        self._t = QTimer(self, interval=60)
        self._t.timeout.connect(self._tick)
        self.hide()

    def begin(self, kind: str, text: str, size: float, still) -> None:
        """`size`: million pixels to be worked through; `still()`: whether it goes on."""
        if self.kind == kind and self._t.isActive():
            return
        self.kind, self.text, self.size, self.still, self.since = kind, text, max(0.05, size), still, time.monotonic()
        self.need = self.pace.get(kind, 1.1) * self.size
        self._tick()
        self.show()
        self._t.start()

    def _tick(self) -> None:
        if self.still is not None and not self.still():
            self.end()
            return
        gone = time.monotonic() - self.since
        left = self.need - gone
        self.label.setText(self.text + (f" about {math.ceil(left)} s left" if left > 0.5 and self.need > 1.5 else ""))
        # (fast at first, never full before it is done)
        self.bar.setValue(int(1000 * (0.94 * gone / self.need if gone < self.need else 1 - 0.06 * self.need / gone)))

    def end(self) -> None:
        if self._t.isActive():
            took = (time.monotonic() - self.since) / self.size
            self.pace[self.kind] = 0.5 * (self.pace.get(self.kind, took) + took)
        self._t.stop()
        self.kind = ""
        self.hide()
