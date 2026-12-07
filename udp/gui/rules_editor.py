"""Settings → Rules: folder rules and convert rules for finished downloads (Phase 24, udp/rules.py)."""
from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPushButton, QTableWidget, QVBoxLayout, QWidget)

from .. import rules
from ..utils import CATEGORY_NAMES
from . import theme


def convert_targets() -> list[tuple[str, str]]:
    from ..converter import PRESETS
    out = [(k, f"Picture – {k.upper()}") for k in rules.IMAGE_TARGETS]
    out += [(k, v[0]) for k, v in PRESETS.items() if v[2] in ("video", "audio", "remux")]
    out.append(("docx", "Word document (PDF → Word – slow)"))
    return out


class _Table(QTableWidget):
    def __init__(self, headers: list[str]):
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.verticalHeader().setVisible(False)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        self.setMinimumHeight(150)

    @staticmethod
    def _centered(w):
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setAlignment(Qt.AlignCenter)
        lay.addWidget(w)
        holder.inner = w
        return holder

    def cell(self, row, col):
        w = self.cellWidget(row, col)
        return getattr(w, "inner", w)


class RulesEditor(QWidget):
    FOLDER_COLS = ["On", "Name", "Category", "File types", "Website", "Min MB", "Max MB", "Folder", "Rename to"]
    CONVERT_COLS = ["On", "File types", "Convert to", "Delete the original"]

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("<b>Folder rules</b> – where finished downloads go. The first matching rule wins; empty "
                             "conditions match anything."))
        lay.addWidget(QLabel("Folder and name may use {name} {ext} {site} {category} {date}, e.g. "
                             "<code>D:\\Videos\\{site}</code> or <code>{date} {name}</code>. A folder without a drive "
                             "is inside the download folder. Applies to direct downloads and video sites (not image "
                             "galleries or torrents).", objectName="hint", wordWrap=True))
        self.folders = _Table(self.FOLDER_COLS)
        lay.addWidget(self.folders)
        lay.addLayout(self._buttons(self.folders, self._add_folder,
                                    {"enabled": True, "name": "New rule", "folder": "{category}\\{site}"}))
        lay.addSpacing(10)
        lay.addWidget(QLabel("<b>Convert after download</b> – queued in the Converter, one at a time, so downloads "
                             "don't slow down. A conversion chosen in the Add dialog wins."))
        self.converts = _Table(self.CONVERT_COLS)
        lay.addWidget(self.converts)
        lay.addLayout(self._buttons(self.converts, self._add_convert,
                                    {"enabled": True, "exts": "", "to": "mp4_h264", "delete_source": False}))
        for r in self.s.folder_rules or []:
            self._add_folder(r)
        for r in self.s.convert_rules or copy.deepcopy(rules.DEFAULT_CONVERT_RULES):
            self._add_convert(r)

    def _buttons(self, table, add, blank):
        row = QHBoxLayout()
        a = QPushButton(theme.icon("plus"), "Add")
        a.clicked.connect(lambda: add(dict(blank)))
        rm = QPushButton(theme.icon("close"), "Remove")
        rm.clicked.connect(lambda: [table.removeRow(r) for r in sorted({i.row() for i in table.selectedIndexes()},
                                                                       reverse=True)])
        up = QPushButton(theme.icon("arrow-up"), "")
        up.setToolTip("Move up (earlier rules win)")
        up.clicked.connect(lambda: self._move(table, -1))
        row.addWidget(a)
        row.addWidget(rm)
        row.addWidget(up)
        row.addStretch(1)
        return row

    def _move(self, table, delta):
        r = table.currentRow()
        if r < 0 or not (0 <= r + delta < table.rowCount()):
            return
        rows = self._folder_rows() if table is self.folders else self._convert_rows()
        rows.insert(r + delta, rows.pop(r))
        table.setRowCount(0)
        for x in rows:
            (self._add_folder if table is self.folders else self._add_convert)(x)
        table.selectRow(r + delta)

    # ------------------------------------------------------------------ rows
    def _add_folder(self, r: dict):
        t = self.folders
        row = t.rowCount()
        t.insertRow(row)
        on = QCheckBox()
        on.setChecked(r.get("enabled", True))
        t.setCellWidget(row, 0, t._centered(on))
        t.setCellWidget(row, 1, QLineEdit(r.get("name", "")))
        cat = QComboBox()
        cat.addItem("Any", "")
        for c in CATEGORY_NAMES:
            cat.addItem(c, c)
        cat.setCurrentIndex(max(0, cat.findData(r.get("category", ""))))
        t.setCellWidget(row, 2, cat)
        t.setCellWidget(row, 3, QLineEdit(r.get("exts", ""), placeholderText="any, e.g. mp4 mkv"))
        t.setCellWidget(row, 4, QLineEdit(r.get("site", ""), placeholderText="any, e.g. youtube.com"))
        for col, key in ((5, "min_mb"), (6, "max_mb")):
            sp = QDoubleSpinBox(minimum=0, maximum=10_000_000, decimals=0, specialValueText="–")
            sp.setValue(float(r.get(key) or 0))
            t.setCellWidget(row, col, sp)
        t.setCellWidget(row, 7, QLineEdit(r.get("folder", ""), placeholderText="keep the folder"))
        t.setCellWidget(row, 8, QLineEdit(r.get("rename", ""), placeholderText="keep the name"))

    def _add_convert(self, r: dict):
        t = self.converts
        row = t.rowCount()
        t.insertRow(row)
        on = QCheckBox()
        on.setChecked(bool(r.get("enabled")))
        t.setCellWidget(row, 0, t._centered(on))
        t.setCellWidget(row, 1, QLineEdit(r.get("exts", ""), placeholderText="e.g. heic heif"))
        to = QComboBox()
        for key, label in convert_targets():
            to.addItem(label, key)
        to.setCurrentIndex(max(0, to.findData(r.get("to", "mp4_h264"))))
        t.setCellWidget(row, 2, to)
        dl = QCheckBox()
        dl.setChecked(bool(r.get("delete_source")))
        dl.setToolTip("Delete the original")
        t.setCellWidget(row, 3, t._centered(dl))

    def _folder_rows(self) -> list[dict]:
        t = self.folders
        out = []
        for r in range(t.rowCount()):
            out.append({"enabled": t.cell(r, 0).isChecked(), "name": t.cell(r, 1).text().strip(),
                        "category": t.cell(r, 2).currentData(), "exts": t.cell(r, 3).text().strip(),
                        "site": t.cell(r, 4).text().strip(), "min_mb": t.cell(r, 5).value(),
                        "max_mb": t.cell(r, 6).value(), "folder": t.cell(r, 7).text().strip(),
                        "rename": t.cell(r, 8).text().strip()})
        return out

    def _convert_rows(self) -> list[dict]:
        t = self.converts
        return [{"enabled": t.cell(r, 0).isChecked(), "exts": t.cell(r, 1).text().strip(),
                 "to": t.cell(r, 2).currentData(), "delete_source": t.cell(r, 3).isChecked()}
                for r in range(t.rowCount())]

    def save_into(self, s) -> None:
        s.folder_rules = [r for r in self._folder_rows() if r["folder"] or r["rename"]]
        s.convert_rules = [r for r in self._convert_rows() if r["exts"]]
