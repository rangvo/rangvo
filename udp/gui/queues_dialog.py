"""Named download queues (Phase 24, like IDM's queues): each has its own number of downloads at once, can be started
and stopped on its own, and may start / stop at a time of day. They run side by side with the main queue."""
from __future__ import annotations

from PySide6.QtCore import QTime
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTableWidget,
                               QTimeEdit, QVBoxLayout, QWidget)

from . import theme

COLS = ["Name", "Downloads at once", "Running", "Start at", "Stop at"]


def _time_cell(value: str):
    holder = QWidget()
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(2, 0, 2, 0)
    on = QCheckBox()
    t = QTimeEdit(QTime.fromString(value or "02:00", "HH:mm"))
    t.setDisplayFormat("HH:mm")
    on.setChecked(bool(value))
    t.setEnabled(bool(value))
    on.toggled.connect(t.setEnabled)
    lay.addWidget(on)
    lay.addWidget(t)
    holder.value = lambda: t.time().toString("HH:mm") if on.isChecked() else ""
    return holder


class QueuesDialog(QDialog):
    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.m = manager
        self.setWindowTitle("Download queues")
        self.setWindowIcon(theme.icon("tray-full"))
        self.resize(720, 360)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Queues besides the main one. Each runs on its own, side by side with the main queue. "
                             "Move downloads into a queue with right-click → <i>Move to queue</i>.", wordWrap=True))
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table)
        row = QHBoxLayout()
        add = QPushButton(theme.icon("plus"), "New queue…")
        add.clicked.connect(self._new)
        rm = QPushButton(theme.icon("close"), "Remove")
        rm.setToolTip("Its downloads go back to the main queue")
        rm.clicked.connect(self._remove)
        row.addWidget(add)
        row.addWidget(rm)
        row.addStretch(1)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.removed: list[str] = []
        for q in self.m.settings.queues or []:
            self._row(q)

    def _row(self, q: dict):
        t = self.table
        r = t.rowCount()
        t.insertRow(r)
        name = QLineEdit(q.get("name", ""))
        name.setProperty("original", q.get("name", ""))
        t.setCellWidget(r, 0, name)
        t.setCellWidget(r, 1, QSpinBox(minimum=1, maximum=32, value=int(q.get("max_parallel") or 1)))
        run = QCheckBox("running")
        run.setChecked(not q.get("stopped", False))
        t.setCellWidget(r, 2, run)
        t.setCellWidget(r, 3, _time_cell(q.get("start", "")))
        t.setCellWidget(r, 4, _time_cell(q.get("stop", "")))

    def _names(self) -> list[str]:
        return [self.table.cellWidget(r, 0).text().strip() for r in range(self.table.rowCount())]

    def _new(self):
        name, ok = QInputDialog.getText(self, "New queue", "Name of the queue:")
        name = name.strip()
        if ok and name:
            if name.lower() in [n.lower() for n in self._names()] + ["main", "main queue"]:
                QMessageBox.information(self, "New queue", "There is already a queue with this name.")
                return
            self._row({"name": name, "max_parallel": 1})

    def _remove(self):
        for r in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            orig = self.table.cellWidget(r, 0).property("original")
            if orig:
                self.removed.append(orig)
            self.table.removeRow(r)

    def queues(self) -> list[dict]:
        t = self.table
        out = []
        for r in range(t.rowCount()):
            name = t.cellWidget(r, 0).text().strip()
            if not name or name in [q["name"] for q in out]:
                continue
            out.append({"name": name, "max_parallel": t.cellWidget(r, 1).value(),
                        "stopped": not t.cellWidget(r, 2).isChecked(),
                        "start": t.cellWidget(r, 3).value(), "stop": t.cellWidget(r, 4).value()})
        return out

    def _save(self):
        from .. import config
        new = self.queues()
        renamed = {}
        for r in range(self.table.rowCount()):
            orig, now = self.table.cellWidget(r, 0).property("original"), self.table.cellWidget(r, 0).text().strip()
            if orig and now and orig != now:
                renamed[orig] = now
        old_items = {name: [i.id for i in self.m.list_items() if i.queue == name]
                     for name in list(renamed) + self.removed}
        self.m.settings.queues = new
        for orig, now in renamed.items():
            self.m.set_queue(old_items.get(orig, []), now)
        for name in self.removed:
            if name not in renamed.values() and name not in [q["name"] for q in new]:
                self.m.set_queue(old_items.get(name, []), "")
        config.save(self.m.settings)
        self.m._wake.set()
        self.m._emit("queue", None)
        self.accept()
