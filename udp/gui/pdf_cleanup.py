"""Phase 68 – Edit text & pictures' Clean background window (with a before / after preview); the work itself is in
page_clean.py. (Phase 70: the ID card window that was here is gone – Scan & enhance → Merge pages does it.)"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QSlider, QVBoxLayout, QWidget)

from . import theme


def _pixmap(rgb, side: int) -> QPixmap:
    h, w = rgb.shape[:2]
    img = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()
    return QPixmap.fromImage(img).scaled(side, side, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class CleanDialog(QDialog):
    """How strong, photos kept or not, this page or all – with the page before and after, side by side."""

    def __init__(self, parent, doc, pno: int):
        super().__init__(parent)
        from .. import page_clean as pc
        self.doc, self.pno, self.pc = doc, pno, pc
        self.setWindowTitle("Clean background")
        self.scan = pc.is_scan(doc, pno)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(
            "The grey or yellowish tone of the paper becomes white, so the text and pictures stand out – and are "
            "easier to edit and move. Photos on the page keep their colours." if self.scan else
            "This page isn't a scan: its tone is a background fill or picture under everything. It is removed – "
            "the text, drawings and pictures on it stay.", wordWrap=True, objectName="hint"))
        row = QHBoxLayout()
        self.before, self.after = QLabel(alignment=Qt.AlignCenter), QLabel(alignment=Qt.AlignCenter)
        for title, lab in (("Before", self.before), ("After", self.after)):
            col = QVBoxLayout()
            col.addWidget(QLabel(title, alignment=Qt.AlignCenter))
            lab.setMinimumSize(250, 330)
            lab.setStyleSheet(f"background: {theme.BORDER};")
            col.addWidget(lab, 1)
            row.addLayout(col)
        lay.addLayout(row, 1)
        form = QFormLayout()
        self.strength = QSlider(Qt.Horizontal, minimum=0, maximum=100, value=100)
        self.strength.setToolTip("Paper whiteness")
        self.strength_l = QLabel("100 %")
        sr = QHBoxLayout()
        sr.addWidget(self.strength, 1)
        sr.addWidget(self.strength_l)
        sw = QWidget()
        sw.setLayout(sr)
        self.photos = QCheckBox("Keep the photos on the page as they are")
        self.photos.setChecked(True)
        self.where = QComboBox()
        self.where.addItem("This page", "page")
        self.where.addItem("All pages", "all")
        if self.scan:
            form.addRow("Strength", sw)
            form.addRow("", self.photos)
        form.addRow("Clean", self.where)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Clean")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._timer = QTimer(self, singleShot=True, interval=180)
        self._timer.timeout.connect(self._preview)
        self.strength.valueChanged.connect(lambda v: (self.strength_l.setText(f"{v} %"), self._timer.start()))
        self.photos.toggled.connect(lambda _v: self._timer.start())
        self.resize(640, 640)
        self._preview()

    def values(self) -> tuple[float, bool, str]:
        return self.strength.value() / 100.0, self.photos.isChecked(), self.where.currentData()

    def _preview(self):
        try:
            b, a = self.pc.preview(self.doc, self.pno, self.strength.value() / 100.0, self.photos.isChecked())
        except Exception as e:  # noqa: BLE001
            self.after.setText(f"No preview: {e}")
            return
        self.before.setPixmap(_pixmap(b, 320))
        self.after.setPixmap(_pixmap(a, 320))
