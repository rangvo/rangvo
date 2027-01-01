"""The video editor's sound studio on screen (Phase 57): the mixer (a strip per audio track and the master, with
meters, faders, balance, mute / solo and effects), the effects rack with the equalizer's curve, the voice-over
recorder, and the finding behind the Sound menu (ducking, sync by sound, loudness). The sound itself is made by
udp/vaudio.py and udp/vedit.py; udp/gui/video_editor.py places these on the editor."""
from __future__ import annotations

import copy
import math
import os
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDial, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QScrollArea, QSizePolicy, QSlider, QToolButton, QVBoxLayout, QWidget)

from .. import vaudio
from .. import vedit as ve
from .. import vsmart
from . import theme

METER_LO, METER_HI = -60.0, 6.0


NO_MIC = "No microphone was found – plug one in, it is seen at once."

# ====================================================================== meters
class Meter(QWidget):
    """A level meter: one bar per side (dBFS), green / yellow / red, with a peak that holds for a moment."""

    def __init__(self, sides: int = 2, parent=None):
        super().__init__(parent)
        self.sides = sides
        self.levels = [-120.0] * sides
        self.holds = [(-120.0, 0.0)] * sides
        self.setMinimumSize(10 * sides + 4, 90)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)

    def set_levels(self, levels) -> None:
        now = time.monotonic()
        out = []
        for i in range(self.sides):
            v = float(levels[min(i, len(levels) - 1)]) if levels else -120.0
            prev = self.levels[i]
            out.append(v if v >= prev else max(v, prev - 1.5))      # (falls back gently)
            h, at = self.holds[i]
            if v >= h or now - at > 1.2:
                self.holds[i] = (v, now)
        self.levels = out
        self.update()

    def _y(self, db: float, top: float, h: float) -> float:
        u = (max(METER_LO, min(METER_HI, db)) - METER_LO) / (METER_HI - METER_LO)
        return top + (1 - u) * h

    def paintEvent(self, _e):
        p = QPainter(self)
        r = self.rect().adjusted(1, 1, -1, -1)
        p.fillRect(r, QColor(12, 14, 18))
        w = (r.width() - (self.sides - 1) * 2) / self.sides
        for i in range(self.sides):
            x = r.left() + i * (w + 2)
            for lo, hi, col in ((METER_LO, -18, QColor(60, 200, 110)), (-18, -6, QColor(230, 200, 60)),
                                (-6, METER_HI, QColor(235, 70, 70))):
                v = self.levels[i]
                if v <= lo:
                    continue
                y0, y1 = self._y(min(v, hi), r.top(), r.height()), self._y(lo, r.top(), r.height())
                p.fillRect(QRectF(x, y0, w, y1 - y0), col)
            h = self.holds[i][0]
            if h > METER_LO:
                y = self._y(h, r.top(), r.height())
                p.fillRect(QRectF(x, y - 1, w, 2), QColor(235, 70, 70) if h > -0.1 else QColor(230, 230, 230))
        p.setPen(QColor(255, 255, 255, 40))
        for db in (0, -6, -18, -36):
            y = self._y(db, r.top(), r.height())
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        p.end()


def _db_text(v: float) -> str:
    return "−∞" if v <= -119 else f"{v:+.1f}".replace("-", "−")


def pan_text(v: float) -> str:
    v = round(v * 100)
    return "C" if v == 0 else (f"L{-v}" if v < 0 else f"R{v}")


# ====================================================================== the mixer
class ChannelStrip(QFrame):
    """One audio track (or the master): its name, effects, balance, meter, fader, mute and solo."""
    volume = Signal(str, float, bool)            # track id ("" = master), dB, final (False while dragging)
    pan = Signal(str, float, bool)
    toggled = Signal(str, str)                   # track id, "mute" | "solo"
    fx = Signal(str)

    def __init__(self, tid: str, name: str, master: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.tid, self.master = tid, master
        self.setFixedWidth(76 if not master else 84)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(3)
        self.name = QLabel(f"<b>{name}</b>", alignment=Qt.AlignCenter)
        lay.addWidget(self.name)
        self.fx_b = QPushButton("fx")
        self.fx_b.setToolTip("Track effects" if not master else
                             "Master effects")
        self.fx_b.setFocusPolicy(Qt.NoFocus)
        self.fx_b.clicked.connect(lambda: self.fx.emit(self.tid))
        lay.addWidget(self.fx_b)
        self.dial = None
        if not master:
            self.dial = QDial()
            self.dial.setRange(-100, 100)
            self.dial.setNotchesVisible(True)
            self.dial.setFixedSize(44, 44)
            self.dial.setToolTip("Balance (double-click: centre)")
            self.dial.sliderMoved.connect(lambda v: self._pan(v, False))
            self.dial.sliderReleased.connect(lambda: self._pan(self.dial.value(), True))
            self.dial.valueChanged.connect(self._pan_key)
            self.dial.mouseDoubleClickEvent = lambda _e: (self.dial.setValue(0), self._pan(0, True))
            self.pan_l = QLabel("C", alignment=Qt.AlignCenter, objectName="hint")
            row = QHBoxLayout()
            row.addStretch()
            row.addWidget(self.dial)
            row.addStretch()
            lay.addLayout(row)
            lay.addWidget(self.pan_l)
        mid = QHBoxLayout()
        mid.setSpacing(2)
        self.meter = Meter(2)
        self.fader = QSlider(Qt.Vertical)
        self.fader.setRange(int(vaudio.DB_MIN * 10), int(vaudio.DB_MAX * 10))
        self.fader.setToolTip("Volume (dB) – 0 = as it is")
        self.fader.setMinimumHeight(110)
        self.fader.sliderMoved.connect(lambda v: self._vol(v / 10, False))
        self.fader.sliderReleased.connect(lambda: self._vol(self.fader.value() / 10, True))
        self.fader.valueChanged.connect(self._vol_key)
        mid.addStretch()
        mid.addWidget(self.meter)
        mid.addWidget(self.fader)
        mid.addStretch()
        lay.addLayout(mid, 1)
        self.db = QDoubleSpinBox(minimum=vaudio.DB_MIN, maximum=vaudio.DB_MAX, decimals=1, singleStep=0.5)
        self.db.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.db.setAlignment(Qt.AlignCenter)
        self.db.setKeyboardTracking(False)
        self.db.valueChanged.connect(lambda v: self._typed(v))
        lay.addWidget(self.db)
        self.mute_b = self.solo_b = None
        if not master:
            row = QHBoxLayout()
            row.setSpacing(2)
            self.mute_b = QToolButton(text="M", checkable=True)
            self.mute_b.setToolTip("Mute")
            self.solo_b = QToolButton(text="S", checkable=True)
            self.solo_b.setToolTip("Solo")
            for b, what in ((self.mute_b, "mute"), (self.solo_b, "solo")):
                b.setFocusPolicy(Qt.NoFocus)
                b.clicked.connect(lambda _c=False, w=what: self.toggled.emit(self.tid, w))
                row.addWidget(b)
            lay.addLayout(row)
        self.read = QLabel("", alignment=Qt.AlignCenter, objectName="hint", wordWrap=True)
        lay.addWidget(self.read)
        self._filling = False

    def set_values(self, volume: float, pan: float = 0.0, muted: bool = False, solo: bool = False, nfx: int = 0):
        self._filling = True
        try:
            if not self.fader.isSliderDown():
                self.fader.setValue(int(round(volume * 10)))
            self.db.setValue(volume)
            if self.dial is not None and not self.dial.isSliderDown():
                self.dial.setValue(int(round(pan * 100)))
                self.pan_l.setText(pan_text(pan))
            if self.mute_b is not None:
                self.mute_b.setChecked(muted)
                self.mute_b.setStyleSheet(f"color:{theme.WARN};" if muted else "")
                self.solo_b.setChecked(solo)
                self.solo_b.setStyleSheet("color:#ffd84a;" if solo else "")
            self.fx_b.setText(f"fx ({nfx})" if nfx else "fx")
            self.fx_b.setStyleSheet(f"color:{theme.ACCENT};" if nfx else "")
        finally:
            self._filling = False

    def _vol(self, db: float, final: bool):
        if self._filling:
            return
        self.db.blockSignals(True)
        self.db.setValue(db)
        self.db.blockSignals(False)
        self.volume.emit(self.tid, db, final)

    def _vol_key(self, v):
        if not self._filling and not self.fader.isSliderDown():
            self._vol(v / 10, True)

    def _typed(self, v: float):
        if self._filling:
            return
        self._filling = True
        self.fader.setValue(int(round(v * 10)))
        self._filling = False
        self.volume.emit(self.tid, v, True)

    def _pan(self, v: int, final: bool):
        if self._filling:
            return
        self.pan_l.setText(pan_text(v / 100))
        self.pan.emit(self.tid, v / 100, final)

    def _pan_key(self, v):
        if not self._filling and not self.dial.isSliderDown():
            self._pan(v, True)


class MixerPanel(QWidget):
    """Every audio track as a channel strip, and the master."""

    def __init__(self, editor, parent=None):
        super().__init__(parent)
        self.ed = editor
        self.strips: dict[str, ChannelStrip] = {}
        self.row = QHBoxLayout()
        self.row.setSpacing(4)
        self.row.setContentsMargins(4, 4, 4, 4)
        inner = QWidget()
        inner.setLayout(self.row)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setWidget(inner)
        self.master = ChannelStrip("", "Master", master=True)
        top = QHBoxLayout()                                     # (the master always in view, the tracks scroll)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        top.addWidget(sc, 1)
        top.addWidget(self.master)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.addLayout(top, 1)
        self.hint = QLabel("Faders and balance change the whole track (after its clips). Meters show while it plays; "
                           "the master meter is measured from what you hear (with every effect), the track meters "
                           "from the clips' sound.", objectName="hint", wordWrap=True)
        lay.addWidget(self.hint)
        self.hint.hide()                    # (Phase 63: moved to Settings → Help & tips → the editor)
        self._wire(self.master)
        self._order: list[str] = []

    def _wire(self, s: ChannelStrip):
        s.volume.connect(self.ed.mixer_volume)
        s.pan.connect(self.ed.mixer_pan)
        s.toggled.connect(self.ed.mixer_toggle)
        s.fx.connect(self.ed.track_effects)

    def sync(self, p: ve.Project):
        order = [(t.id, t.name) for t in p.tracks_of("audio")]
        if order != self._order:
            for s in self.strips.values():
                self.row.removeWidget(s)
                s.deleteLater()
            self.strips = {}
            while self.row.count():
                self.row.takeAt(0)
            for tid, name in order:
                s = ChannelStrip(tid, name)
                self._wire(s)
                self.strips[tid] = s
                self.row.addWidget(s)
            self.row.addStretch()
            self._order = order
        for t in p.tracks_of("audio"):
            self.strips[t.id].set_values(t.volume_db, t.pan, t.muted, t.solo, len(t.fx))
        self.master.set_values(p.master_db, nfx=len(p.master_fx))

    def show_levels(self, tracks: dict, master: dict | None):
        for tid, s in self.strips.items():
            v = tracks.get(tid, -120.0)
            s.meter.set_levels([v, v])
        if master:
            self.master.meter.set_levels(master["peak"])
            m = master.get("momentary", -120)
            self.master.read.setText(f"{m:.0f} LUFS" if m > -70 else "")
        else:
            self.master.meter.set_levels([-120.0, -120.0])
            self.master.read.setText("")


# ====================================================================== the equalizer's curve
class EqCurve(QWidget):
    """The equalizer's response from 20 Hz to 20 kHz; its bass, mid and treble points can be dragged (left / right:
    frequency, up / down: gain)."""
    edited = Signal(dict)
    POINTS = (("low_f", "low_g"), ("m1_f", "m1_g"), ("m2_f", "m2_g"), ("high_f", "high_g"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.e = vaudio.default("eq")
        self.setMinimumHeight(120)
        self.drag = None

    def set_effect(self, e: dict):
        self.e = dict(e)
        self.update()

    def _box(self) -> QRectF:
        return QRectF(self.rect()).adjusted(4, 4, -4, -4)

    def _x(self, f: float) -> float:
        b = self._box()
        return b.left() + (math.log10(max(20.0, f)) - math.log10(20)) / 3 * b.width()

    def _f(self, x: float) -> float:
        b = self._box()
        return 10 ** (math.log10(20) + 3 * max(0.0, min(1.0, (x - b.left()) / b.width())))

    def _y(self, g: float) -> float:
        b = self._box()
        return b.center().y() - max(-24.0, min(24.0, g)) / 24 * b.height() / 2

    def _g(self, y: float) -> float:
        b = self._box()
        return max(-24.0, min(24.0, (b.center().y() - y) / (b.height() / 2) * 24))

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        b = self._box()
        p.fillRect(b, QColor(16, 18, 24))
        p.setPen(QColor(255, 255, 255, 30))
        for f in (50, 100, 200, 500, 1000, 2000, 5000, 10000):
            p.drawLine(QPointF(self._x(f), b.top()), QPointF(self._x(f), b.bottom()))
        for g in (-12, 0, 12):
            p.drawLine(QPointF(b.left(), self._y(g)), QPointF(b.right(), self._y(g)))
        f = QFont(self.font())
        f.setPointSizeF(max(6.5, f.pointSizeF() - 2))
        p.setFont(f)
        p.setPen(QColor(255, 255, 255, 90))
        for fr, t in ((100, "100"), (1000, "1k"), (10000, "10k")):
            p.drawText(QPointF(self._x(fr) + 2, b.bottom() - 2), t)
        freqs = [10 ** (math.log10(20) + 3 * i / 200) for i in range(201)]
        resp = vaudio.eq_response(self.e, freqs)
        path = QPainterPath()
        for i, (fr, g) in enumerate(zip(freqs, resp)):
            pt = QPointF(self._x(fr), self._y(g))
            path.moveTo(pt) if i == 0 else path.lineTo(pt)
        p.setPen(QPen(QColor(theme.ACCENT), 2))
        p.drawPath(path)
        for fk, gk in self.POINTS:
            pt = QPointF(self._x(self.e[fk]), self._y(self.e[gk]))
            p.setPen(QPen(QColor(0, 0, 0), 1))
            p.setBrush(QColor(255, 225, 120) if abs(self.e[gk]) > 0.01 else QColor(150, 150, 150))
            p.drawEllipse(pt, 4.5, 4.5)
        p.end()

    def mousePressEvent(self, e):
        pos = e.position()
        best = None
        for fk, gk in self.POINTS:
            d = math.hypot(pos.x() - self._x(self.e[fk]), pos.y() - self._y(self.e[gk]))
            if d < 12 and (best is None or d < best[0]):
                best = (d, fk, gk)
        self.drag = best[1:] if best else None

    def mouseMoveEvent(self, e):
        if not self.drag:
            return
        fk, gk = self.drag
        lo, hi = next((pp[2], pp[3]) for pp in vaudio.params("eq") if pp[0] == fk)
        self.e[fk] = round(max(lo, min(hi, self._f(e.position().x()))), 0)
        self.e[gk] = round(self._g(e.position().y()) * 2) / 2
        self.update()
        self.edited.emit(dict(self.e))

    def mouseReleaseEvent(self, _e):
        self.drag = None

    def mouseDoubleClickEvent(self, e):
        """Double-click a point: back to 0 dB."""
        self.mousePressEvent(e)
        if self.drag:
            self.e[self.drag[1]] = 0.0
            self.drag = None
            self.update()
            self.edited.emit(dict(self.e))


# ====================================================================== the effects rack
class FxRack(QWidget):
    """A chain of effects: tick to switch one on / off, add (or a ready-made chain), remove, move up / down; the
    selected one's settings below. `changed` gives the whole new chain after every edit."""
    changed = Signal(list)

    def __init__(self, measure=None, save=None, parent=None):
        super().__init__(parent)
        self.fx: list = []
        self.measure = measure                   # fn(rack) for the noise reduction's "Measure" (or None)
        self.save = save                         # fn(rack) that saves the chain as one of your presets (Phase 59)
        self.list = QListWidget()
        self.list.setMaximumHeight(110)
        self.list.currentRowChanged.connect(lambda _r: self._show())
        self.list.itemChanged.connect(self._ticked)
        add = QToolButton()
        add.setIcon(theme.icon("plus"))
        add.setText("Add")
        add.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        add.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(self)
        for k, spec in vaudio.EFFECTS.items():
            m.addAction(theme.icon(spec["icon"]), spec["label"], lambda kk=k: self.add(kk))
        pm = m.addMenu(theme.icon("star-outline"), "Ready-made")
        for k, (label, _ch) in vaudio.PRESETS.items():
            pm.addAction(label, lambda kk=k: self.add_preset(kk))
        self.mine = m.addMenu(theme.icon("star"), "Mine")          # (Phase 59: your saved chains)
        self.mine.aboutToShow.connect(self._fill_mine)
        self._fill_mine()
        add.setMenu(m)
        self.add_b = add
        bar = QHBoxLayout()
        bar.setSpacing(2)
        bar.addWidget(add)
        for icon, tip, fn in (("arrow-up", "Earlier in the chain", lambda: self._move(-1)),
                              ("arrow-down", "Later in the chain", lambda: self._move(1)),
                              ("delete-outline", "Remove this effect", self._remove)):
            b = QToolButton()
            b.setIcon(theme.icon(icon))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch()
        self.params = QWidget()
        self.form = QFormLayout(self.params)
        self.form.setContentsMargins(0, 2, 0, 0)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(bar)
        lay.addWidget(self.list)
        lay.addWidget(self.params)
        self._filling = False
        self.curve: EqCurve | None = None

    # ---- the chain
    def set_chain(self, fx) -> None:
        fx = vaudio.clean_fx(copy.deepcopy(fx))
        if fx == self.fx and self.list.count() == len(fx):
            return
        row = self.list.currentRow()
        self.fx = fx
        self._fill(row)

    def _fill(self, row: int = -1):
        self._filling = True
        try:
            self.list.clear()
            for e in self.fx:
                spec = vaudio.EFFECTS[e["type"]]
                it = QListWidgetItem(theme.icon(spec["icon"]), spec["label"])
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Checked if e.get("on", True) else Qt.Unchecked)
                it.setToolTip(spec["hint"])
                self.list.addItem(it)
            if self.fx:
                self.list.setCurrentRow(max(0, min(row, len(self.fx) - 1)) if row >= 0 else 0)
        finally:
            self._filling = False
        self._show()

    def _emit(self):
        self.changed.emit(copy.deepcopy(self.fx))

    def add(self, kind: str):
        self.fx.append(vaudio.default(kind))
        self._fill(len(self.fx) - 1)
        self._emit()

    def _fill_mine(self):
        from .. import vtemplates
        self.mine.clear()
        items = vtemplates.load_presets()["sound"]
        for name, chain in items.items():
            self.mine.addAction(name, lambda c=chain: self.add_chain(c))
        if not items:
            self.mine.addAction("(none saved yet)").setEnabled(False)
        self.mine.addSeparator()
        sv = self.mine.addAction(theme.icon("content-save-outline"), "Save this chain…",
                                 lambda: self.save(self) if self.save else None)
        sv.setEnabled(self.save is not None)
        if items:
            dm = self.mine.addMenu("Delete")
            for name in items:
                dm.addAction(name, lambda n=name: vtemplates.delete_preset("sound", n))

    def add_chain(self, chain: list):
        self.fx += vaudio.clean_fx(copy.deepcopy(chain))
        self._fill(len(self.fx) - 1)
        self._emit()

    def add_preset(self, key: str):
        self.fx += vaudio.preset(key)
        self._fill(len(self.fx) - 1)
        self._emit()

    def _remove(self):
        r = self.list.currentRow()
        if 0 <= r < len(self.fx):
            self.fx.pop(r)
            self._fill(r)
            self._emit()

    def _move(self, d: int):
        r = self.list.currentRow()
        j = r + d
        if 0 <= r < len(self.fx) and 0 <= j < len(self.fx):
            self.fx[r], self.fx[j] = self.fx[j], self.fx[r]
            self._fill(j)
            self._emit()

    def _ticked(self, it):
        if self._filling:
            return
        r = self.list.row(it)
        if 0 <= r < len(self.fx):
            self.fx[r]["on"] = it.checkState() == Qt.Checked
            self._emit()

    # ---- the selected effect's settings
    def current(self) -> dict | None:
        r = self.list.currentRow()
        return self.fx[r] if 0 <= r < len(self.fx) else None

    def _show(self):
        while self.form.rowCount():
            self.form.removeRow(0)
        self.curve = None
        e = self.current()
        if e is None:
            if not self.fx:
                self.form.addRow(QLabel("No effects – Add one (or a ready-made chain).", objectName="hint",
                                        wordWrap=True))
            return
        spec = vaudio.EFFECTS[e["type"]]
        self.form.addRow(QLabel(spec["hint"], objectName="hint", wordWrap=True))
        if e["type"] == "eq":
            self.curve = EqCurve()
            self.curve.set_effect(e)
            self.curve.edited.connect(self._curve_edited)
            self.form.addRow(self.curve)
        self.widgets = {}
        for prm in spec["params"]:
            name, label = prm[0], prm[1]
            if prm[2] == "choice":
                w = QComboBox()
                w.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                w.setMinimumContentsLength(8)
                for v, text in prm[3].items():
                    w.addItem(text, v)
                w.setCurrentIndex(max(0, w.findData(e[name])))
                w.activated.connect(lambda _i, n=name, ww=w: self._set(n, ww.currentData()))
            else:
                lo, hi, step, unit = prm[2], prm[3], prm[5], prm[6]
                w = QDoubleSpinBox(minimum=lo, maximum=hi, singleStep=step, decimals=1 if step < 1 else 0,
                                   suffix=unit)
                w.setKeyboardTracking(False)
                if name in ("hp", "lp"):
                    w.setSpecialValueText("Off")
                w.setValue(float(e[name]))
                w.valueChanged.connect(lambda v, n=name: self._set(n, v))
            self.widgets[name] = w
            self.form.addRow(label, w)
        if e["type"] == "denoise" and self.measure is not None:
            b = QPushButton(theme.icon("ear-hearing"), "Measure the noise level")
            b.setToolTip("Learn noise")
            b.clicked.connect(lambda: self.measure(self))
            self.form.addRow(b)

    def _set(self, name: str, v):
        e = self.current()
        if e is None or self._filling:
            return
        e[name] = v
        if self.curve is not None:
            self.curve.set_effect(e)
        self._emit()

    def _curve_edited(self, vals: dict):
        e = self.current()
        if e is None:
            return
        e.update({k: vals[k] for k in ("low_f", "low_g", "m1_f", "m1_g", "m2_f", "m2_g", "high_f", "high_g")})
        self._filling = True
        try:
            for k in ("low_f", "low_g", "m1_f", "m1_g", "m2_f", "m2_g", "high_f", "high_g"):
                w = self.widgets.get(k)
                if w is not None:
                    w.blockSignals(True)
                    w.setValue(float(e[k]))
                    w.blockSignals(False)
        finally:
            self._filling = False
        self._emit()

    def set_param(self, name: str, v) -> None:
        """(the noise measurement) – a setting of the selected effect from outside."""
        e = self.current()
        if e is None:
            return
        w = self.widgets.get(name)
        if w is not None:
            w.setValue(float(v))                  # (emits through _set)
        else:
            self._set(name, v)


class FxDialog(QDialog):
    """A track's (or the master's) effects, changed live – each change is one Undo step after a short pause."""

    def __init__(self, editor, tid: str, parent=None):
        super().__init__(parent or editor)
        self.ed, self.tid = editor, tid
        p = editor.project
        self.setWindowTitle(f"Effects – {p.track(tid).name}" if tid else "Effects – Master")
        self.resize(380, 520)
        self.rack = FxRack(save=editor.save_sound_preset)
        self.rack.set_chain(self._chain(p))
        self.rack.changed.connect(lambda _fx: self._timer.start())
        self._timer = QTimer(self, singleShot=True, interval=350)
        self._timer.timeout.connect(self.commit)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("These work on the whole track after its clips are mixed (a clip's own effects are in "
                             "the clip panel → Sound)." if tid else "The last step before the file – after every "
                             "track is mixed.", objectName="hint", wordWrap=True))
        lay.addWidget(self.rack, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _chain(self, p):
        if not self.tid:
            return p.master_fx
        try:
            return p.track(self.tid).fx
        except ve.EditError:
            return []

    def commit(self):
        fx = copy.deepcopy(self.rack.fx)
        if fx == self._chain(self.ed.project):
            return
        if self.tid:
            tid = self.tid
            self.ed.apply(lambda q: q.set_track_sound(tid, fx=fx), "Track effects changed")
        else:
            self.ed.apply(lambda q: q.set_master(fx=fx), "Master effects changed")

    def sync(self):
        if not self._timer.isActive():
            self.rack.set_chain(self._chain(self.ed.project))

    def reject(self):
        if self._timer.isActive():
            self._timer.stop()
            self.commit()
        super().reject()


# ====================================================================== finding (the Sound menu)
def _sound_clip(p: ve.Project, cid: str) -> ve.Clip | None:
    snd = p.sounds([cid])
    return snd[0] if snd else None


def _read(c: ve.Clip, p: ve.Project, longest: float | None = None):
    m = p.media_of(c)
    span = c.span() if c.retimed() else c.dur
    return vsmart.read_sound(m.path, c.inp, min(span, longest) if longest else span)


def sound_find(mode: str, p: ve.Project, clip_ids: list, o: dict, say, stop) -> dict:
    """The finding behind the Sound menu (any thread): {"ok", "summary", "edit", "done"} as smart_find."""
    if mode == "loudness":
        say("Measuring the whole mix…", 0.1)
        m = ve.measure_mix(p, tuple(p.zone) if p.zone else None, stop)
        i, tp, lra = m["input_i"], m["input_tp"], m["input_lra"]
        if i <= -70:
            return {"ok": False, "summary": "The timeline is silent."}
        lines = [f"Loudness {i:.1f} LUFS · true peak {tp:.1f} dBTP · range {lra:.1f} LU"
                 + (" (the zone)" if p.zone else "") + "."]
        for key in ("stream", "podcast", "broadcast"):
            label, target = vaudio.LOUDNESS[key]
            lines.append(f"For {label.split(' – ')[0]} ({target:.0f} LUFS): {target - i:+.1f} dB.")
        lines.append("Export → Loudness brings the whole mix there (true peak kept under −1 dBTP).")
        return {"ok": False, "summary": "\n".join(lines)}
    if mode == "normalize":
        if not clip_ids:
            raise ve.EditError("Select the clips on the timeline first")
        target = float(o.get("target") or -16.0)
        cs = p.sounds(clip_ids)
        if not cs:
            raise ve.EditError("Select a sound clip (or a video clip with its sound) first")
        gains, notes = {}, []
        for k, c in enumerate(cs):
            if stop.is_set():
                raise vsmart.Stopped()
            say(f"Measuring clip {k + 1} of {len(cs)}…", k / len(cs))
            af = ",".join(x for x in (f"aresample={ve.SAMPLE_RATE},aformat=channel_layouts=stereo",
                                      ve._tempo(c.rate(), c.reverse, c.keep_pitch) if c.retimed() else "",
                                      c.sound_chain()) if x)
            try:
                m = vaudio.measure_file(p.media_of(c).path, c.inp, c.span() if c.retimed() else c.dur, af, stop)
                g, tp = vaudio.gain_to(m, target)
            except vaudio.SoundError as e:
                notes.append(f"{p.media_of(c).label}: {e}")
                continue
            except InterruptedError:
                raise vsmart.Stopped() from None
            g = max(-60.0, min(24.0, g))
            gains[c.id] = round(g, 1)
            notes.append(f"{p.media_of(c).label}: {m['input_i']:.1f} LUFS → gain {g:+.1f} dB" +
                         (f" (peaks would reach {tp:+.1f} dBTP – add a Limiter)" if tp > vaudio.TRUE_PEAK else ""))

        def edit(q):
            for cid, g in gains.items():
                q.set_gain([cid], g)
        return {"ok": bool(gains), "edit": edit, "done": f"{len(gains)} clip(s) at {target:.0f} LUFS",
                "summary": "\n".join(notes) or "Nothing to measure."}
    if mode == "duck":
        voice = o.get("voice")
        depth = float(o.get("depth") or -12.0)
        try:
            vt = p.track(voice)
        except ve.EditError:
            raise ve.EditError("Choose the track with the voice") from None
        vclips = p.on_track(vt.id)
        if not vclips:
            raise ve.EditError(f"{vt.name} has no clips")
        spans = []
        for k, c in enumerate(vclips):
            if stop.is_set():
                raise vsmart.Stopped()
            say(f"Listening to {vt.name}… clip {k + 1} of {len(vclips)}", 0.8 * k / len(vclips))
            audio = _read(c, p)
            for a, b in vaudio.voice_spans(audio, vsmart.RATE, o.get("how") or "voice"):
                ta, tb = sorted((c.tl_time(c.inp + a), c.tl_time(c.inp + b)))
                ta, tb = max(c.start, ta), min(c.end, tb)
                if tb - ta > 0.05:
                    spans.append((ta, tb))
        spans = vaudio.merge_spans(spans, 0.05)
        if o.get("which") == "selected":
            targets = [c for c in p.sounds(clip_ids) if c.track != vt.id]
        else:
            targets = [c for t, cs in p.audio_plan() if t.id != vt.id for c in cs]
        plan = {}
        for c in targets:
            pts = vaudio.duck_points(spans, c.start, c.end, depth, float(o.get("attack", 0.3)),
                                     float(o.get("release", 0.6)))
            if pts:
                plan[c.id] = pts
        total = sum(b - a for a, b in spans)

        def edit(q):
            for cid, pts in plan.items():
                q.set_vol_points(cid, pts)
        if not spans:
            return {"ok": False, "summary": f"No speech was found on {vt.name}."}
        return {"ok": bool(plan), "edit": edit, "done": f"{len(plan)} clip(s) turned down under the voice",
                "summary": (f"{len(spans)} spoken parts on {vt.name} ({total:.0f} s). Apply turns {len(plan)} "
                            f"clip(s) down by {-depth:.0f} dB under them – as volume keyframes you can still move "
                            f"(their own volume keyframes are replaced)." if plan else
                            "There is nothing on the other tracks under the speech.")}
    if mode == "sync":
        if not clip_ids:
            raise ve.EditError("Select the clips on the timeline first")
        groups, seen = [], set()
        for cid in clip_ids:
            if cid in seen:
                continue
            g = p.linked([cid])
            seen |= g
            groups.append(g)
        if len(groups) < 2:
            raise ve.EditError("Select two clips (or more) that recorded the same moment – the camera's clip and "
                               "the sound recorder's, for example")
        has_video = [any(p.track(p.clip(i).track).kind == "video" for i in g) for g in groups]
        ref_i = has_video.index(True) if any(has_video) else min(
            range(len(groups)), key=lambda k: min(p.clip(i).start for i in groups[k]))
        ref = _sound_clip(p, next(iter(groups[ref_i])))
        if ref is None:
            raise ve.EditError("The first clip has no sound to line up with")
        if ref.retimed():
            raise ve.EditError("This works on clips at normal speed")
        say("Reading the sound…", 0.05)
        ra = _read(ref, p, 600.0)
        moves, notes = [], []
        others = [g for k, g in enumerate(groups) if k != ref_i]
        for k, g in enumerate(others):
            if stop.is_set():
                raise vsmart.Stopped()
            oc = _sound_clip(p, next(iter(g)))
            if oc is None or oc.retimed():
                notes.append("A clip without sound (or at another speed) was left as it is.")
                continue
            say(f"Comparing clip {k + 1} of {len(others)}…", 0.2 + 0.8 * k / len(others))
            oa = _read(oc, p, 600.0)
            d, sure = vaudio.sync_offset(ra, oa, vsmart.RATE)
            shift = (ref.start + d) - oc.start
            label = p.media_of(oc).label
            if abs(shift) < 0.5 / p.fps:
                notes.append(f"{label} is already in step.")
                continue
            if oc.start + shift < 0:                  # (it would start before 0: the reference moves later instead)
                moves.append((set(groups[ref_i]), -shift, ref.id))
            else:
                moves.append((set(g), shift, oc.id))
            notes.append(f"{label}: {'+' if shift >= 0 else '−'}{abs(shift):.3f} s"
                         + ("" if sure > 0.25 else " (not sure – check it by ear)"))

        def edit(q):
            for ids, dt, anchor in moves:
                q.move(ids, dt, 0, anchor)
        return {"ok": bool(moves), "edit": edit, "done": f"Lined up {len(moves)} clip(s) by their sound",
                "summary": ("\n".join(notes) + ("\nApply moves them (to the nearest frame)." if moves else ""))
                or "Nothing to line up."}
    raise ValueError(mode)


def noise_floor(p: ve.Project, cid: str) -> float:
    """The noise level (dB) of a clip's quietest parts – for the noise reduction."""
    import numpy as np
    c = _sound_clip(p, cid)
    if c is None:
        raise ve.EditError("This clip has no sound")
    lv = vsmart.levels(_read(c, p, 300.0), 0.05)
    if not len(lv):
        raise ve.EditError("The clip is too short")
    return max(-80.0, min(-20.0, round(float(np.percentile(lv, 8)) + 3, 0)))


# ====================================================================== voice-over
class VoiceOverDialog(QDialog):
    """Record from a microphone onto an audio track at the playhead – optionally with a count-in and the timeline
    playing (use headphones). The recording is a WAV file in the project's "Voice-overs" folder."""

    def __init__(self, editor, parent=None):
        super().__init__(parent or editor)
        self.ed = editor
        self.setWindowTitle("Record a voice-over")
        self.resize(420, 300)
        self.writer: vaudio.WavWriter | None = None
        self.src = self.io = None
        self.t0 = 0.0
        self.float_in = False
        self._count = 0
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Records at the playhead onto the chosen track. With the timeline playing, wear "
                             "headphones – otherwise the microphone hears the speakers too.", wordWrap=True))
        f = QFormLayout()
        self.dev = QComboBox()
        self._mics()
        from . import sound_out
        out = sound_out.follow()
        if out is not None:                                    # (30 Dec 2026: one plugged in now is in the list at once)
            out.mics.connect(self._mics)
        self.track = QComboBox()
        for t in editor.project.tracks_of("audio"):
            self.track.addItem(t.name, t.id)
        self.track.addItem("A new audio track", "")
        self.count = QCheckBox("Count in 3 seconds")
        self.count.setChecked(True)
        self.play = QCheckBox("Play the timeline while recording")
        self.play.setChecked(True)
        f.addRow("Microphone", self.dev)
        f.addRow("Onto", self.track)
        f.addRow("", self.count)
        f.addRow("", self.play)
        lay.addLayout(f)
        row = QHBoxLayout()
        self.meter = Meter(1)
        self.meter.setMinimumHeight(60)
        self.time_l = QLabel("00:00", alignment=Qt.AlignCenter)
        self.time_l.setStyleSheet("font-size: 20pt; font-family: Consolas, monospace;")
        row.addWidget(self.meter)
        row.addWidget(self.time_l, 1)
        lay.addLayout(row)
        self.status = QLabel("" if self.dev.count() else NO_MIC,
                             wordWrap=True, objectName="hint")
        lay.addWidget(self.status)
        bb = QDialogButtonBox()
        self.rec_b = bb.addButton("● Record", QDialogButtonBox.ActionRole)
        self.rec_b.setObjectName("primary")
        self.rec_b.setEnabled(bool(self.dev.count()))
        self.rec_b.clicked.connect(self.toggle)
        close = bb.addButton("Close", QDialogButtonBox.RejectRole)
        close.clicked.connect(self.reject)
        lay.addWidget(bb)
        self._tick = QTimer(self, interval=100)
        self._tick.timeout.connect(self._update)
        self._counter = QTimer(self, interval=1000)
        self._counter.timeout.connect(self._counted)

    def folder(self) -> str:
        p = self.ed.project
        if p.path:
            return os.path.join(os.path.dirname(os.path.abspath(p.path)), "Voice-overs")
        from .video_editor import cache_dir
        return os.path.join(cache_dir(), "voice-overs")

    def toggle(self):
        if self.writer is not None or self._counter.isActive():
            self.finish()
            return
        self.t0 = self.ed.playhead
        if self.count.isChecked():
            self._count = 3
            self.time_l.setText("3")
            self.rec_b.setText("■ Stop")
            self._counter.start()
        else:
            self.begin()

    def _counted(self):
        self._count -= 1
        if self._count > 0:
            self.time_l.setText(str(self._count))
            return
        self._counter.stop()
        self.begin()

    def _mics(self) -> None:
        """The microphones there are now; the chosen one stays chosen, a first one is chosen by itself."""
        try:
            from PySide6.QtMultimedia import QMediaDevices
            devs = QMediaDevices.audioInputs()
            default = QMediaDevices.defaultAudioInput()
        except Exception:  # noqa: BLE001
            devs, default = [], None
        old = self.dev.currentData()
        want = [d.id() for d in (old, default) if d is not None]
        self.dev.clear()
        for d in devs:
            self.dev.addItem(d.description(), d)
        for w in want:
            k = next((i for i, d in enumerate(devs) if d.id() == w), None)
            if k is not None:
                self.dev.setCurrentIndex(k)
                break
        if hasattr(self, "rec_b") and self.writer is None:
            self.rec_b.setEnabled(bool(devs))
            if (self.status.text() == NO_MIC) != (not devs):
                self.status.setText("" if devs else NO_MIC)

    def begin(self, device=None):
        """Start recording (device: a QAudioDevice – default the chosen one)."""
        from PySide6.QtMultimedia import QAudioFormat, QAudioSource
        dev = device or self.dev.currentData()
        fmt = QAudioFormat()
        fmt.setSampleRate(48000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.Int16)
        if not dev.isFormatSupported(fmt):
            fmt = dev.preferredFormat()
        self.float_in = fmt.sampleFormat() == QAudioFormat.Float
        if fmt.sampleFormat() not in (QAudioFormat.Int16, QAudioFormat.Float):
            fmt.setSampleFormat(QAudioFormat.Int16)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.writer = vaudio.WavWriter(os.path.join(self.folder(), f"voice_{stamp}.wav"), fmt.sampleRate(),
                                       fmt.channelCount())
        self.src = QAudioSource(dev, fmt, self)
        self.io = self.src.start()
        if self.io is None:
            self.status.setText("The microphone couldn't be opened.")
            self.writer.close()
            self.writer = None
            return
        self.io.readyRead.connect(self._read)
        self.rec_b.setText("■ Stop")
        self.status.setText("Recording…")
        self._tick.start()
        if self.play.isChecked() and self.ed.project.clips:
            self.ed.set_playhead(self.t0)
            self.ed.monitor.play(True)

    def feed(self, data: bytes):
        """What the microphone gave (raw samples) – written to the file."""
        if self.writer is None:
            return
        if self.float_in:
            import numpy as np
            x = np.frombuffer(data[: len(data) - len(data) % 4], np.float32)
            data = (np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes()
        self.writer.write(data)

    def _read(self):
        if self.io is not None:
            self.feed(bytes(self.io.readAll().data()))

    def _update(self):
        if self.writer is None:
            return
        s = self.writer.seconds
        self.time_l.setText(f"{int(s // 60):02d}:{int(s % 60):02d}")
        self.meter.set_levels([self.writer.level])
        if self.writer.clipped:
            self.status.setText("Recording… too loud at moments (it clipped) – speak further from the microphone.")

    def finish(self):
        self._counter.stop()
        self._tick.stop()
        if self.src is not None:
            self._read()
            self.src.stop()
            self.src = self.io = None
        self.ed.monitor.play(False)
        self.rec_b.setText("● Record")
        w, self.writer = self.writer, None
        if w is None:
            self.time_l.setText("00:00")
            return
        path = w.close()
        if w.seconds < 0.2:
            self.status.setText("Too short – nothing was added.")
            return
        if self.ed.place_recording(path, self.t0, self.track.currentData() or None):
            self.status.setText(f"Added {os.path.basename(path)} ({w.seconds:.1f} s). Record again for another "
                                f"take.")
            self.track.clear()
            for t in self.ed.project.tracks_of("audio"):
                self.track.addItem(t.name, t.id)
            self.track.addItem("A new audio track", "")

    def reject(self):
        if self.writer is not None:
            self.finish()
        super().reject()


