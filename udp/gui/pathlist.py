"""File lists that show the file NAME first (Phase 31).

A list of full paths such as  C:/Users/…/Desktop/Sabiston Textbook of Surgery_ The Biological Basis of Mo…
cuts every row off at the same place, so 2,800 rows all look the same. These lists keep the full path as the
item's text (so the code and the tests still read paths), but draw   name  ·  folder   – the name in normal
text and the folder dimmed, cut in the middle when it is too long – with the full path as the tooltip, and the
item's icon (a status tick, for example) on the left."""
from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QStyle, QStyledItemDelegate

from . import theme


class PathDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        self.initStyleOption(option, index)
        path = option.text
        option.text = ""
        style = option.widget.style() if option.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, option, painter, option.widget)   # background, selection, icon
        r = style.subElementRect(QStyle.SE_ItemViewItemText, option, option.widget).adjusted(4, 0, -4, 0)
        name = os.path.basename(path.rstrip("/\\")) or path
        folder = os.path.dirname(path)
        selected = bool(option.state & QStyle.State_Selected)
        fm = option.fontMetrics
        painter.save()
        painter.setPen(QPen(QColor(theme.SEL_TEXT if selected else theme.TEXT)))
        full = fm.horizontalAdvance(name) + 2
        name_w = full if full <= r.width() * 0.75 else r.width()     # a long name gets the whole row
        painter.drawText(r.adjusted(0, 0, -(r.width() - name_w), 0), Qt.AlignVCenter | Qt.AlignLeft,
                         fm.elidedText(name, Qt.ElideMiddle, name_w))
        rest = r.adjusted(name_w + 12, 0, 0, 0)
        if folder and rest.width() > 40:
            painter.setPen(QPen(QColor(theme.MUTED)))
            painter.drawText(rest, Qt.AlignVCenter | Qt.AlignLeft,
                             fm.elidedText(folder, Qt.ElideMiddle, rest.width()))
        painter.restore()

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)          # (narrow: the row is cut to fit – no sideways scrolling)
        return QSize(120, max(s.height(), option.fontMetrics.height() + 10))


def make_item(path: str) -> QListWidgetItem:
    it = QListWidgetItem(path)
    it.setToolTip(path)
    return it


def setup(lst: QListWidget) -> None:
    """Give a list of paths the name-first look (the list keeps full paths as item text)."""
    lst.setItemDelegate(PathDelegate(lst))
    lst.setUniformItemSizes(True)          # (fast with thousands of files)
    lst.setTextElideMode(Qt.ElideMiddle)


class ListUndo:
    """Phase 95 (the owner: "every visible change should be reversible with a keyboard shortcut"): a list of files
    remembers what it held – Ctrl+Z brings back files taken off it (Delete, Remove, Clear) or takes off the ones
    just added; Ctrl+Y (or Ctrl+Shift+Z) does it again. Any change counts, from a key or a button."""
    STEPS = 50

    def undo_init(self) -> None:
        from PySide6.QtCore import QTimer
        self._u_now = self._u_files()
        self._u_back: list[list[str]] = []
        self._u_fwd: list[list[str]] = []
        self._u_quiet = False
        self._u_timer = QTimer(self, singleShot=True, interval=0)
        self._u_timer.timeout.connect(self._u_changed)
        m = self.model()
        m.rowsInserted.connect(lambda *_a: self._u_timer.start())
        m.rowsRemoved.connect(lambda *_a: self._u_timer.start())

    def _u_files(self) -> list[str]:
        return [self.item(i).text() for i in range(self.count())]

    def _u_changed(self) -> None:
        now = self._u_files()
        if self._u_quiet or now == self._u_now:
            return
        self._u_back.append(self._u_now)
        del self._u_back[:-self.STEPS]
        self._u_fwd.clear()
        self._u_now = now

    def _u_set(self, files: list[str]) -> None:
        self._u_quiet = True
        try:
            self.clear()
            for p in files:
                self.addItem(make_item(p))
        finally:
            self._u_quiet = False
        self._u_timer.stop()
        self._u_now = list(files)

    def undo_list(self) -> bool:
        if getattr(self, "locked", False) or not self._u_back:
            return False
        self._u_fwd.append(self._u_now)
        self._u_set(self._u_back.pop())
        return True

    def redo_list(self) -> bool:
        if getattr(self, "locked", False) or not self._u_fwd:
            return False
        self._u_back.append(self._u_now)
        self._u_set(self._u_fwd.pop())
        return True

    def undo_key(self, e) -> bool:
        """Call from keyPressEvent: True when the key was Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z (and handled)."""
        ctrl = bool(e.modifiers() & Qt.ControlModifier)
        if ctrl and e.key() == Qt.Key_Z and not e.modifiers() & Qt.ShiftModifier:
            self.undo_list()
            return True
        if ctrl and (e.key() == Qt.Key_Y or (e.key() == Qt.Key_Z and e.modifiers() & Qt.ShiftModifier)):
            self.redo_list()
            return True
        return False
