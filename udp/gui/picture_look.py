"""Phase 94 – a picture's look in PDF Tools: brightness, contrast, black & white, opacity and a frame, with a live
preview (made from a small copy of the picture, so it follows the sliders at once). The picture itself keeps its
full size; the change is made by `pdf_edit.adjust_picture` as one undo step."""
from __future__ import annotations

from io import BytesIO

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
                               QLabel, QPushButton, QSlider, QVBoxLayout)

PREVIEW = 300


def _slider(lo: int, hi: int, val: int) -> QSlider:
    s = QSlider(Qt.Horizontal)
    s.setRange(lo, hi)
    s.setValue(val)
    s.setMinimumWidth(200)
    return s


class PictureLookDialog(QDialog):
    def __init__(self, raw: bytes, parent=None):
        super().__init__(parent)
        from PIL import Image
        self.setWindowTitle("Adjust the picture")
        im = Image.open(BytesIO(raw))
        im.draft("RGB", (PREVIEW * 2, PREVIEW * 2)) if im.format == "JPEG" else None
        im.load()
        self._alpha = im.convert("RGBA").getchannel("A") if im.mode in ("RGBA", "LA", "P") else None
        im = im.convert("RGB")
        im.thumbnail((PREVIEW, PREVIEW))
        if self._alpha is not None:
            self._alpha = self._alpha.resize(im.size)
        self._small = im
        lay = QVBoxLayout(self)
        self.view = QLabel(alignment=Qt.AlignCenter)
        self.view.setMinimumSize(PREVIEW, PREVIEW)
        lay.addWidget(self.view)
        f = QFormLayout()
        self.bright = _slider(20, 200, 100)
        self.contrast = _slider(20, 200, 100)
        self.opacity = _slider(5, 100, 100)
        self.gray = QCheckBox("Black && white")
        self.border = QDoubleSpinBox(minimum=0, maximum=20, decimals=1, suffix=" pt", singleStep=0.5)
        self.labels = {}
        for name, s in (("Brightness", self.bright), ("Contrast", self.contrast), ("Opacity", self.opacity)):
            row = QHBoxLayout()
            row.addWidget(s, 1)
            val = QLabel("", minimumWidth=44)
            row.addWidget(val)
            self.labels[s] = val
            f.addRow(name, row)
        f.addRow("", self.gray)
        f.addRow("Frame", self.border)
        lay.addLayout(f)
        bottom = QHBoxLayout()
        reset = QPushButton("Reset")
        reset.clicked.connect(self.reset)
        bottom.addWidget(reset)
        bottom.addStretch(1)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("Apply")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        bottom.addWidget(box)
        lay.addLayout(bottom)
        self._timer = QTimer(self, singleShot=True, interval=40)
        self._timer.timeout.connect(self._preview)
        for s in (self.bright, self.contrast, self.opacity):
            s.valueChanged.connect(self._timer.start)
        self.gray.toggled.connect(self._timer.start)
        self._preview()

    def reset(self):
        for s in (self.bright, self.contrast, self.opacity):
            s.setValue(100)
        self.gray.setChecked(False)
        self.border.setValue(0)

    def values(self) -> dict:
        return {"brightness": self.bright.value() / 100, "contrast": self.contrast.value() / 100,
                "gray": self.gray.isChecked(), "opacity": self.opacity.value() / 100,
                "border": float(self.border.value())}

    def changed(self) -> bool:
        v = self.values()
        return v != {"brightness": 1.0, "contrast": 1.0, "gray": False, "opacity": 1.0, "border": 0.0}

    def _preview(self):
        from PIL import Image, ImageEnhance, ImageOps
        v = self.values()
        for s in (self.bright, self.contrast, self.opacity):
            self.labels[s].setText(f"{s.value()} %")
        im = self._small
        if v["brightness"] != 1:
            im = ImageEnhance.Brightness(im).enhance(v["brightness"])
        if v["contrast"] != 1:
            im = ImageEnhance.Contrast(im).enhance(v["contrast"])
        if v["gray"]:
            im = ImageOps.grayscale(im).convert("RGB")
        a = self._alpha
        if v["opacity"] < 1:
            a = (a or Image.new("L", im.size, 255)).point(lambda x: round(x * v["opacity"]))
        if a is not None:                      # (seen over a checkerboard, like every picture editor)
            board = Image.new("RGB", im.size, (255, 255, 255))
            dark = Image.new("RGB", (8, 8), (220, 220, 220))
            for y in range(0, im.size[1], 16):
                for x in range(0, im.size[0], 16):
                    board.paste(dark, (x, y))
                    board.paste(dark, (x + 8, y + 8))
            board.paste(im, (0, 0), a)
            im = board
        data = im.tobytes("raw", "RGB")
        q = QImage(data, im.width, im.height, im.width * 3, QImage.Format_RGB888).copy()
        self.view.setPixmap(QPixmap.fromImage(q))
