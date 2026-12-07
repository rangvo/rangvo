"""Phase 95 – every table in the app fits its window (the owner: "the options are not readable … grids are
irresponsive – I found this in several places in the app").

What was wrong (Settings → Rules, at 1366 × 768): the columns were sized to their contents, so the last ones
("Rename", "Delete the original") fell off the right edge behind a scroll bar, and the rows kept Qt's default
height – the boxes and lists inside them were cut through their text. One watcher fixes this for every table, when it
is shown and whenever it is resized:

* **rows** are as tall as the tallest box or list placed in them (nothing cut);
* **columns** that together are wider than the table are shrunk in proportion – never narrower than their heading
  (or a small minimum) – so everything is in view; a wide table that can't fit even then keeps its scroll bar, its
  first column wide enough to read;
* a table that is narrower than its window gives the room to its widest column.

A table that manages its own sizes on purpose sets the property `udp_nofit`."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableView, QTableWidget

MIN_COL = 56


def fit(t: QTableView) -> None:
    if t.property("udp_nofit") or not t.isVisible():
        return
    hh = t.horizontalHeader()
    if hh is None or hh.count() == 0:
        return
    _rows(t)
    _columns(t, hh)


def _rows(t: QTableView) -> None:
    if not isinstance(t, QTableWidget) or t.rowCount() == 0:
        return
    need = 0
    for r in range(min(t.rowCount(), 60)):
        for c in range(t.columnCount()):
            w = t.cellWidget(r, c)
            if w is not None:
                need = max(need, w.sizeHint().height() + 6)
    vh = t.verticalHeader()
    if need and need > vh.defaultSectionSize():
        vh.setDefaultSectionSize(need)
        for r in range(t.rowCount()):
            if t.rowHeight(r) < need:
                t.setRowHeight(r, need)


def _columns(t: QTableView, hh: QHeaderView) -> None:
    cols = [i for i in range(hh.count()) if not hh.isSectionHidden(i)]
    if not cols:
        return
    avail = t.viewport().width()
    if avail < 100:
        return
    modes = {i: hh.sectionResizeMode(i) for i in cols}
    if any(m == QHeaderView.Stretch for m in modes.values()) and hh.length() <= avail + 2:
        return                                          # (a stretching column already fills it exactly)
    sizes = {i: hh.sectionSize(i) for i in cols}
    total = sum(sizes.values())
    fm = hh.fontMetrics()
    model = t.model()

    def least(i):
        head = model.headerData(i, hh.orientation()) if model is not None else ""
        return max(MIN_COL, min(fm.horizontalAdvance(str(head or "")) + 26, 160))
    if total > avail + 2:
        floor = sum(least(i) for i in cols)
        for i in cols:
            if modes[i] != QHeaderView.Interactive and modes[i] != QHeaderView.Fixed:
                hh.setSectionResizeMode(i, QHeaderView.Interactive)
        if floor >= avail:                              # (too many columns even at their headings: readable + scroll)
            for i in cols:
                hh.resizeSection(i, least(i))
            return
        spare = avail - floor
        extra = sum(max(0, sizes[i] - least(i)) for i in cols) or 1
        for i in cols:
            hh.resizeSection(i, least(i) + int(max(0, sizes[i] - least(i)) * spare / extra))
        hh.setStretchLastSection(True)
    elif total < avail - 24 and not hh.stretchLastSection() and \
            not any(m == QHeaderView.Stretch for m in modes.values()):
        widest = max(cols, key=lambda i: sizes[i])
        if modes[widest] in (QHeaderView.Interactive, QHeaderView.Fixed):
            hh.resizeSection(widest, sizes[widest] + (avail - total))


class TableFit(QObject):
    """An app-wide watcher: tables fit when shown and when resized (a moment later, once, per burst)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending: set = set()

    def eventFilter(self, obj, e):
        t = e.type()
        if (t == QEvent.Show or t == QEvent.Resize) and isinstance(obj, QTableView):
            if id(obj) not in self._pending:
                self._pending.add(id(obj))

                def go(o=obj, k=id(obj)):
                    self._pending.discard(k)
                    try:
                        fit(o)
                    except RuntimeError:                # (the table is gone already)
                        pass
                QTimer.singleShot(0, go)
        return False


def opt_out(view: QAbstractItemView) -> None:
    """A table that sizes its own columns on purpose."""
    view.setProperty("udp_nofit", True)
