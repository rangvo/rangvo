"""Phase 112: the screen for one-click sequences (the "Action Wizard") – make, change, copy and delete the saved
sequences; the Batch tool (`pdf_extras.BatchTool`) runs the one chosen here. The rules and the saved list are in
`udp/pdf_sequence.py` – nothing here decides what a sequence may contain."""
from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPushButton, QToolButton, QVBoxLayout,
                               QWidget)

from .. import pdf_sequence as sq
from . import theme


def _combo_pick(box: QComboBox, value) -> None:
    i = box.findData(value)
    if i >= 0:
        box.setCurrentIndex(i)


def read_options(action: str, c: dict) -> dict:
    """The options in a step's form (the widgets in `c`) as a step's saved options."""
    o: dict = {}
    if action == "compress":
        o = {"level": c["level"].currentData(), "grayscale": c["grayscale"].isChecked()}
    elif action == "protect":
        o = {"allow_copy": not c["no_copy"].isChecked(), "allow_edit": not c["no_copy"].isChecked(),
             "allow_print": not c["no_print"].isChecked()}
    elif action == "numbers":
        o = {"where": c["where"].currentData(), "fmt": c["fmt"].currentData(), "start": c["start"].value(),
             "size": c["size"].value(), "skip_first": c["skip_first"].isChecked()}
    elif action == "watermark":
        o = {"text": c["text"].text().strip() or "DRAFT", "angle": c["angle"].currentData(),
             "opacity": c["opacity"].value() / 100, "size": c["size"].value(), "color": c["color"].currentData()}
    elif action == "rotate":
        o = {"angle": c["angle"].currentData()}
    elif action == "booklet":
        o = {"paper": c["paper"].currentData(), "sheets_per_booklet": c["sheets_per_booklet"].value()}
    elif action == "ocr":
        o = {"languages": c["languages"].text()}
    elif action == "to_images":
        o = {"dpi": c["dpi"].value()}
    return sq.clean_options(action, o)


def write_options(action: str, c: dict, options: dict) -> None:
    """Put a step's saved options into its form."""
    o = sq.clean_options(action, options)
    if action == "compress":
        _combo_pick(c["level"], o["level"])
        c["grayscale"].setChecked(o["grayscale"])
    elif action == "protect":
        c["no_copy"].setChecked(not o["allow_copy"])
        c["no_print"].setChecked(not o["allow_print"])
    elif action == "numbers":
        _combo_pick(c["where"], o["where"])
        _combo_pick(c["fmt"], o["fmt"])
        c["start"].setValue(o["start"])
        c["size"].setValue(int(o["size"]))
        c["skip_first"].setChecked(o["skip_first"])
    elif action == "watermark":
        c["text"].setText(o["text"])
        _combo_pick(c["angle"], int(o["angle"]))
        c["opacity"].setValue(int(round(o["opacity"] * 100)))
        c["size"].setValue(int(o["size"]))
        _combo_pick(c["color"], o["color"])
    elif action == "rotate":
        _combo_pick(c["angle"], o["angle"])
    elif action == "booklet":
        _combo_pick(c["paper"], o["paper"])
        c["sheets_per_booklet"].setValue(o["sheets_per_booklet"])
    elif action == "ocr":
        c["languages"].setText(", ".join(o["languages"]))
    elif action == "to_images":
        c["dpi"].setValue(o["dpi"])


def _protect_form() -> QWidget:
    w = QWidget()
    f = QFormLayout(w)
    f.setContentsMargins(0, 0, 0, 0)
    c = w.c = {}
    c["no_copy"] = QCheckBox("Stop copying and editing")
    c["no_copy"].setChecked(True)
    c["no_print"] = QCheckBox("Stop printing")
    f.addRow("", c["no_copy"])
    f.addRow("", c["no_print"])
    f.addRow(QLabel("The password is asked when the sequence runs – it is never saved.", objectName="hint",
                    wordWrap=True))
    return w


class SequenceDialog(QDialog):
    """Make, change, copy and delete sequences. `chosen` (a sequence) is set when "Use this sequence" is pressed."""

    def __init__(self, parent, settings, current: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Sequences – several actions in one click")
        self.resize(860, 520)
        self.s = settings
        self.chosen: dict | None = None
        self.steps: list[dict] = []
        self._form: QWidget | None = None
        self._loading = False
        self.seq_list = QListWidget()
        self.seq_list.setMinimumWidth(220)
        self.seq_list.currentRowChanged.connect(self._pick)
        self.new_b = QPushButton(theme.icon("plus"), "New")
        self.new_b.clicked.connect(self._new)
        self.copy_b = QPushButton("Save a copy")
        self.copy_b.setToolTip("Keep a copy under another name")
        self.copy_b.clicked.connect(self._copy)
        self.del_b = QPushButton(theme.icon("trash-can-outline"), "Delete")
        self.del_b.clicked.connect(self._delete)
        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Your sequences</b>"))
        left.addWidget(self.seq_list, 1)
        row = QHBoxLayout()
        for b in (self.new_b, self.copy_b, self.del_b):
            row.addWidget(b)
        left.addLayout(row)
        self.name = QLineEdit()
        self.name.setPlaceholderText("A name, e.g. Scan → searchable and smaller")
        self.name.setToolTip("Name of the sequence")
        self.step_list = QListWidget()
        self.step_list.currentRowChanged.connect(self._show_step)
        self.step_list.setMinimumHeight(120)
        self.add_b = QToolButton()
        self.add_b.setText("Add a step")
        self.add_b.setIcon(theme.icon("plus"))
        self.add_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.add_b.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(self.add_b)
        for k in sq.STEP_ACTIONS:
            m.addAction(sq.label(k), lambda k=k: self._add(k))
        self.add_b.setMenu(m)
        self.up_b = QToolButton(icon=theme.icon("arrow-up"))
        self.up_b.setToolTip("Move this step earlier")
        self.up_b.clicked.connect(lambda: self._move(-1))
        self.down_b = QToolButton(icon=theme.icon("arrow-down"))
        self.down_b.setToolTip("Move this step later")
        self.down_b.clicked.connect(lambda: self._move(1))
        self.rm_b = QToolButton(icon=theme.icon("close"))
        self.rm_b.setToolTip("Remove this step")
        self.rm_b.clicked.connect(self._remove)
        srow = QHBoxLayout()
        for w in (self.add_b, self.up_b, self.down_b, self.rm_b):
            srow.addWidget(w)
        srow.addStretch(1)
        self.form_box = QVBoxLayout()
        self.note = QLabel("", objectName="hint", wordWrap=True)
        self.save_b = QPushButton(theme.icon("content-save-outline", "ON_ACCENT"), "Save", objectName="primary")
        self.save_b.clicked.connect(self._save)
        self.use_b = QPushButton(theme.icon("play"), "Use this sequence")
        self.use_b.clicked.connect(self._use)
        self.close_b = QPushButton("Close")
        self.close_b.clicked.connect(self.reject)
        brow = QHBoxLayout()
        brow.addStretch(1)
        for b in (self.close_b, self.use_b, self.save_b):
            brow.addWidget(b)
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Name</b>"))
        right.addWidget(self.name)
        right.addWidget(QLabel("<b>Steps, one after the other</b>"))
        right.addWidget(self.step_list)
        right.addLayout(srow)
        right.addLayout(self.form_box)
        right.addWidget(self.note)
        right.addStretch(1)
        right.addLayout(brow)
        top = QHBoxLayout(self)
        top.addLayout(left, 0)
        top.addLayout(right, 1)
        self._fill_list(current)

    # ---------------------------------------------------------------- the list
    def _fill_list(self, select: str = ""):
        self._loading = True
        self.seq_list.clear()
        self._all = sq.all_sequences()
        for s in self._all:
            it = QListWidgetItem(s["name"] + ("   (starter)" if s.get("builtin") else ""))
            it.setToolTip(sq.describe(s["steps"]))
            self.seq_list.addItem(it)
        self._loading = False
        row = next((i for i, s in enumerate(self._all) if s["name"].lower() == select.lower()), 0 if self._all else -1)
        self.seq_list.setCurrentRow(row)
        if row < 0:
            self._pick(-1)

    def _pick(self, row: int):
        if self._loading:
            return
        s = self._all[row] if 0 <= row < len(self._all) else None
        self.name.setText(s["name"] if s else "")
        self.steps = [sq.step(x["action"], **x["options"]) for x in s["steps"]] if s else []
        self._refresh_steps(0 if self.steps else -1)
        builtin = bool(s and s.get("builtin"))
        self.name.setReadOnly(builtin)
        for b in (self.add_b, self.up_b, self.down_b, self.rm_b, self.save_b):
            b.setEnabled(not builtin)
        self.del_b.setEnabled(bool(s) and not builtin)
        self.copy_b.setEnabled(bool(s))
        self.use_b.setEnabled(bool(s))

    def _refresh_steps(self, select: int = -1):
        self.step_list.blockSignals(True)
        self.step_list.clear()
        for i, s in enumerate(self.steps):
            self.step_list.addItem(f"{i + 1}.  {sq.label(s['action'])}")
        self.step_list.blockSignals(False)
        if self.steps:
            self.step_list.setCurrentRow(max(0, min(select, len(self.steps) - 1)))
        self._show_step(self.step_list.currentRow())
        errs = sq.validate(self.steps)
        self.note.setText(errs[0] if errs and self.steps else "")

    # ---------------------------------------------------------------- the steps
    def _show_step(self, i: int):
        if self._form is not None:
            self.form_box.removeWidget(self._form)
            self._form.deleteLater()
            self._form = None
        if not 0 <= i < len(self.steps):
            return
        s = self.steps[i]
        a = s["action"]
        if a == "protect":
            w = _protect_form()
        else:
            from .pdf_extras import BatchTool
            w = BatchTool._options(SimpleNamespace(s=self.s), a)
        self._loading = True
        write_options(a, w.c, s["options"])
        self._loading = False
        for widget in w.c.values():
            for sig in ("currentIndexChanged", "valueChanged", "toggled", "textChanged"):
                if hasattr(widget, sig):
                    getattr(widget, sig).connect(self._edited)
        self._form = w
        w.setEnabled(not self.name.isReadOnly())
        self.form_box.addWidget(w)

    def _edited(self, *_a):
        i = self.step_list.currentRow()
        if self._loading or self._form is None or not 0 <= i < len(self.steps):
            return
        a = self.steps[i]["action"]
        self.steps[i]["options"] = read_options(a, self._form.c)

    def _add(self, action: str):
        at = self.step_list.currentRow() + 1 if self.steps else 0
        self.steps.insert(at, sq.step(action))
        self._refresh_steps(at)

    def _move(self, d: int):
        i = self.step_list.currentRow()
        j = i + d
        if 0 <= i < len(self.steps) and 0 <= j < len(self.steps):
            self.steps[i], self.steps[j] = self.steps[j], self.steps[i]
            self._refresh_steps(j)

    def _remove(self):
        i = self.step_list.currentRow()
        if 0 <= i < len(self.steps):
            self.steps.pop(i)
            self._refresh_steps(i)

    # ---------------------------------------------------------------- the sequences
    def _new(self):
        self.seq_list.blockSignals(True)
        self.seq_list.clearSelection()
        self.seq_list.setCurrentRow(-1)
        self.seq_list.blockSignals(False)
        self.name.setText("")
        self.name.setReadOnly(False)
        self.steps = []
        self._refresh_steps(-1)
        for b in (self.add_b, self.up_b, self.down_b, self.rm_b, self.save_b):
            b.setEnabled(True)
        self.del_b.setEnabled(False)
        self.copy_b.setEnabled(False)
        self.use_b.setEnabled(False)
        self.name.setFocus()

    def _save(self) -> bool:
        try:
            e = sq.upsert(self.name.text(), self.steps)
        except Exception as ex:  # noqa: BLE001
            QMessageBox.warning(self, "Sequences", str(ex))
            return False
        self._fill_list(e["name"])
        return True

    def _copy(self):
        base = self.name.text().strip() or "Sequence"
        names = {s["name"].lower() for s in sq.all_sequences()}
        n, name = 2, f"{base} (copy)"
        while name.lower() in names:
            name = f"{base} (copy {n})"
            n += 1
        try:
            e = sq.upsert(name, self.steps)
        except Exception as ex:  # noqa: BLE001
            QMessageBox.warning(self, "Sequences", str(ex))
            return
        self._fill_list(e["name"])

    def _delete(self):
        name = self.name.text().strip()
        if name and QMessageBox.question(self, "Sequences", f"Delete the sequence “{name}”?") == QMessageBox.Yes:
            sq.delete(name)
            self._fill_list()

    def _use(self):
        errs = sq.validate(self.steps)
        if errs:
            QMessageBox.warning(self, "Sequences", errs[0])
            return
        name = self.name.text().strip()
        mine = sq.find(name)
        same = bool(mine) and [sq.step(x["action"], **x["options"]) for x in mine["steps"]] == self.steps
        if not same and not self._save():                          # (new or changed: kept first, then used)
            return
        self.chosen = {"name": name, "steps": [sq.step(s["action"], **s["options"]) for s in self.steps]}
        self.accept()
