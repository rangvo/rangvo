"""Advanced colour tools for the video editor (Phase D): LUT import / strength and the look presets that come
from ``udp.vgrade`` (and the saved colour presets), in one compact dialog so the Colour workspace stays tidy.

Every control here drives the real editor grade (``EditorTab._grade_edit`` / ``_grade_apply``) – nothing is kept
as dialog-only state.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from .. import vgrade, vtemplates
from . import theme


class AdvancedColorDialog(QDialog):
    def __init__(self, editor, parent=None):
        super().__init__(parent)
        self.ed = editor
        self.setWindowTitle("Advanced colour tools")
        self.setModal(True)
        self.resize(420, 520)
        self.setMinimumWidth(360)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(10)

        # ---- Look
        v.addWidget(QLabel("Look", objectName="sectionTitle"))
        self.look_combo = QComboBox()
        for k, label in vgrade.LOOKS.items():
            self.look_combo.addItem(label, k)
        self.look_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.look_combo.setMinimumContentsLength(8)
        self.look_combo.activated.connect(self._on_look)
        v.addWidget(self.look_combo)

        # ---- LUT
        v.addWidget(QLabel("Colour LUT (.cube)", objectName="sectionTitle"))
        lut_row = QHBoxLayout()
        self.lut_label = QLabel("No LUT", objectName="hint")
        self.lut_label.setWordWrap(True)
        lut_row.addWidget(self.lut_label, 1)
        import_b = QPushButton(theme.icon("palette-swatch-outline"), "Import…")
        import_b.setToolTip("Import a .cube LUT")
        import_b.clicked.connect(self._import_lut)
        lut_row.addWidget(import_b)
        clear_b = QPushButton(theme.icon("close"), "Clear")
        clear_b.setToolTip("Remove the LUT")
        clear_b.clicked.connect(self._clear_lut)
        lut_row.addWidget(clear_b)
        v.addLayout(lut_row)

        # ---- Strength
        v.addWidget(QLabel("Strength", objectName="sectionTitle"))
        self.strength = QSpinBox()
        self.strength.setRange(0, 100)
        self.strength.setSuffix(" %")
        self.strength.setAccelerated(True)
        self.strength.valueChanged.connect(self._on_strength)
        v.addWidget(self.strength)

        # ---- Saved looks (presets)
        v.addWidget(QLabel("My looks", objectName="sectionTitle"))
        preset_row = QHBoxLayout()
        self.preset_btn = editor._my_button("Mine", "My saved colour looks",
                                           editor._presets_menu("colour", self._apply_preset, self._save_preset))
        preset_row.addWidget(self.preset_btn)
        preset_row.addStretch(1)
        v.addLayout(preset_row)

        # ---- Actions
        btns = QDialogButtonBox()
        reset_b = btns.addButton("Reset colour", QDialogButtonBox.ResetRole)
        reset_b.clicked.connect(self._reset)
        close_b = btns.addButton(QDialogButtonBox.Close)
        close_b.clicked.connect(self.accept)
        v.addWidget(btns)

        v.addStretch(1)
        scroll.setWidget(inner)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(scroll)

        self._filling = False
        self._refresh()

    # ---------------------------------------------------------------- helpers
    def _refresh(self):
        g = self.ed._current_grade()
        self._filling = True
        try:
            idx = self.look_combo.findData(g.get("look", ""))
            self.look_combo.setCurrentIndex(max(0, idx))
            path = g.get("lut") or ""
            self.lut_label.setText(__import__("os").path.basename(path) if path else "No LUT")
            self.lut_label.setToolTip(path)
            self.strength.blockSignals(True)
            self.strength.setValue(int(round(float(g.get("lut_mix", 1.0)) * 100)))
            self.strength.blockSignals(False)
        finally:
            self._filling = False

    def _on_look(self, _i):
        if self._filling:
            return
        key = self.look_combo.currentData()
        if key:
            self.ed._grade_edit("look", key, now=False)
            self.ed._grade_edit("lut", None, now=True)
        else:
            self.ed._grade_edit("look", "", now=True)
        self._refresh()

    def _import_lut(self):
        path, _f = QFileDialog.getOpenFileName(self, "Colour LUT", "", "Colour LUTs (*.cube);;All files (*)")
        if not path:
            return
        why = vgrade.lut_ok(path)
        if why:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Colour LUT", f"This file can't be used: {why}")
            return
        self.ed._grade_edit("lut", path, now=False)
        self.ed._grade_edit("look", "", now=True)
        self._refresh()

    def _clear_lut(self):
        self.ed._grade_edit("lut", None, now=True)
        self._refresh()

    def _on_strength(self, value):
        if self._filling:
            return
        self.ed._grade_edit("lut_mix", value / 100.0)
        # commit promptly so the spin box feels live
        self.ed._grade_commit()

    def _apply_preset(self, name, grade):
        self.ed.apply_colour_preset(name, grade)
        self._refresh()

    def _save_preset(self):
        self.ed.save_colour_preset()
        self._refresh()

    def _reset(self):
        self.ed._grade_apply(None, "Colour reset")
        self._refresh()
