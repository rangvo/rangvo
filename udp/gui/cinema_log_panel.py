"""Phase 109/110 – compact Cinema Log panel (Video Denoiser)."""

from __future__ import annotations

import os
import threading

try:
    import shiboken6
except Exception:
    shiboken6 = None

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import vcinema_log as vcl


class CinemaLogWorker(QThread):
    progress = Signal(float, str)
    finished = Signal(str)
    error = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        src,
        out,
        mode,
        profile,
        container,
        detail_grain,
        clean_audio_hiss=False,
        output_look="natural_cinema",
        telemetry=None,
        cube_path=None,
    ):
        super().__init__()
        self.src = src
        self.out = out
        self.mode = mode
        self.profile = profile
        self.container = container
        self.detail_grain = detail_grain
        self.clean_audio_hiss = clean_audio_hiss
        self.output_look = output_look
        self.telemetry = telemetry
        self.cube_path = cube_path
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            vcl.run_pipeline(
                self.src,
                self.out,
                self.mode,
                self.profile,
                self.container,
                self.detail_grain,
                progress_cb=lambda f, m: self.progress.emit(f, m),
                cancel_event=self._cancel,
                clean_audio_hiss=self.clean_audio_hiss,
                telemetry=self.telemetry,
                cube_path=self.cube_path,
                output_look=self.output_look,
            )
            if self._cancel.is_set():
                self.cancelled.emit()
            else:
                self.finished.emit(self.out)
        except Exception as e:
            if self._cancel.is_set():
                self.cancelled.emit()
            else:
                self.error.emit(str(e))


class AnalyzeWorker(QThread):
    finished = Signal(dict, str)  # telemetry, cube_path
    error = Signal(str)

    def __init__(self, src):
        super().__init__()
        self.src = src

    def run(self):
        try:
            tel = vcl.analyze_clip(self.src)
            cube_dir = os.path.join(vcl._data_dir(), "cinema_luts")
            os.makedirs(cube_dir, exist_ok=True)
            cube_path = os.path.join(cube_dir, "scene.cube")
            vcl.build_scene_lut(tel, cube_path)
            self.finished.emit(tel, cube_path)
        except Exception as e:
            self.error.emit(str(e))


class PreviewWorker(QThread):
    finished = Signal(bytes)

    def __init__(self, src, mode, profile, cube_path, t, output_look, size=320):
        super().__init__()
        self.src = src
        self.mode = mode
        self.profile = profile
        self.cube_path = cube_path
        self.t = t
        self.output_look = output_look
        self.size = size

    def run(self):
        data = vcl.roi_preview(
            self.src,
            0,
            0,
            self.size,
            self.mode,
            self.profile,
            cube_path=self.cube_path,
            t=self.t,
            output_look=self.output_look,
        )
        self.finished.emit(data)


class RoiPreviewDialog(QDialog):
    def __init__(self, src, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Cinema Log – ROI preview")
        self.src = src
        self.mode = "Fast Cinema Log"
        self.profile = "Rangvo Log"
        self.cube_path = None
        self.t = 1.0
        self.output_look = "natural_cinema"
        self.lut_on = True
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.before = QLabel("Before")
        self.after = QLabel("After")
        for w in (self.before, self.after):
            w.setFixedSize(320, 320)
            w.setAlignment(Qt.AlignCenter)
        row.addWidget(self.before)
        row.addWidget(self.after)
        lay.addLayout(row)
        ctrl = QHBoxLayout()
        self.mode_cb = QComboBox()
        self.mode_cb.addItems(list(vcl.MODES))
        self.mode_cb.currentTextChanged.connect(self._set_mode)
        self.prof_cb = QComboBox()
        self.prof_cb.addItems(list(vcl.LOG_PROFILES))
        self.prof_cb.currentTextChanged.connect(self._set_prof)
        self.lut_btn = QPushButton("Scene LUT: On")
        self.lut_btn.setCheckable(True)
        self.lut_btn.setChecked(True)
        self.lut_btn.toggled.connect(self._toggle_lut)
        ctrl.addWidget(self.mode_cb)
        ctrl.addWidget(self.prof_cb)
        ctrl.addWidget(self.lut_btn)
        lay.addLayout(ctrl)
        self.refresh()

    def _set_mode(self, m):
        self.mode = m
        self.refresh()

    def _set_prof(self, p):
        self.profile = p
        self.refresh()

    def _toggle_lut(self, on):
        self.lut_on = on
        self.lut_btn.setText("Scene LUT: " + ("On" if on else "Off"))
        self.refresh()

    def refresh(self):
        cp = self.cube_path if self.lut_on else None
        data = vcl.roi_preview(
            self.src,
            0,
            0,
            320,
            self.mode,
            self.profile,
            cube_path=cp,
            t=self.t,
            output_look=self.output_look,
        )
        if data:
            img = QImage.fromData(data)
            pm = QPixmap.fromImage(img).scaled(
                320, 320, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            self.after.setPixmap(pm)
        # before
        exe = None
        try:
            from ..tools import ffmpeg_exe

            exe = ffmpeg_exe()
        except Exception:
            exe = "ffmpeg"
        import subprocess

        cmd = [
            exe,
            "-hide_banner",
            "-v",
            "error",
            "-ss",
            f"{self.t:.3f}",
            "-i",
            self.src,
            "-vf",
            "scale=320:320:force_original_aspect_ratio=increase,crop=320:320",
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "-",
        ]
        r = subprocess.run(
            cmd,
            capture_output=True,
            creationflags=0x08000000 if os.name == "nt" else 0,
            timeout=60,
            check=False,
        )
        if r.returncode == 0 and r.stdout:
            img = QImage.fromData(r.stdout)
            pm = QPixmap.fromImage(img).scaled(
                320, 320, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            self.before.setPixmap(pm)


class CinemaLogPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.src = ""
        self.worker = None
        self.analyze_worker = None
        self.preview_worker = None
        self._auto_params = {}
        self._cube_path = None
        self._auto_active = False
        self._status_text = ""

        top = QHBoxLayout()
        self.auto_btn = QPushButton("1-Click Auto Cinema Enhance")
        self.auto_btn.setObjectName("primary")
        self.reset_btn = QPushButton("Reset to Auto")
        top.addWidget(self.auto_btn)
        top.addWidget(self.reset_btn)
        self.output_look_cb = QComboBox()
        self.output_look_cb.addItems(["Natural Cinema Master", "Raw 10-Bit Log"])
        top.addWidget(QLabel("Output Look"))
        top.addWidget(self.output_look_cb)
        top.addStretch()

        # fine-tune sliders
        box = QGroupBox("Fine-tune (after 1-click)")
        form = QFormLayout(box)
        self.wb = QSlider(Qt.Horizontal)
        self.wb.setRange(0, 200)
        self.wb.setValue(100)
        self.shadow = QSlider(Qt.Horizontal)
        self.shadow.setRange(0, 100)
        self.shadow.setValue(35)
        self.highlight = QSlider(Qt.Horizontal)
        self.highlight.setRange(0, 100)
        self.highlight.setValue(40)
        self.detail = QSlider(Qt.Horizontal)
        self.detail.setRange(0, 100)
        self.detail.setValue(50)
        self.grain = QSlider(Qt.Horizontal)
        self.grain.setRange(0, 100)
        self.grain.setValue(25)
        self.hiss = QSlider(Qt.Horizontal)
        self.hiss.setRange(0, 100)
        self.hiss.setValue(0)
        form.addRow("White Balance", self.wb)
        form.addRow("Shadow Lift", self.shadow)
        form.addRow("Highlight Roll-Off", self.highlight)
        form.addRow("Micro-Detail", self.detail)
        form.addRow("Organic Grain", self.grain)
        form.addRow("Audio Hiss Cleanup", self.hiss)

        # advanced
        adv = QGroupBox("Cinema Log Reconstructor (Phase 109)")
        f2 = QFormLayout(adv)
        self.mode_cb = QComboBox()
        self.mode_cb.addItems(list(vcl.MODES))
        self.mode_cb.setCurrentText(vcl.recommend_mode())
        self.prof_cb = QComboBox()
        self.prof_cb.addItems(list(vcl.LOG_PROFILES))
        f2.addRow("Mode", self.mode_cb)
        f2.addRow("Log profile", self.prof_cb)
        btns = QHBoxLayout()
        self.preview_btn = QPushButton("Preview ROI…")
        self.run_btn = QPushButton("Run")
        self.cancel_btn = QPushButton("Cancel")
        self.handoff_btn = QPushButton("Send to Editor Colour")
        for b in (self.preview_btn, self.run_btn, self.cancel_btn, self.handoff_btn):
            btns.addWidget(b)
        f2.addRow(btns)
        self.progress = QProgressBar()
        self.status = QLabel("")
        f2.addRow(self.progress)
        f2.addRow(self.status)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(box)
        lay.addWidget(adv)

        # before/after
        self.before_lbl = QLabel("Before")
        self.after_lbl = QLabel("After")
        for w in (self.before_lbl, self.after_lbl):
            w.setFixedSize(160, 120)
            w.setAlignment(Qt.AlignCenter)
        brow = QHBoxLayout()
        brow.addWidget(self.before_lbl)
        brow.addWidget(self.after_lbl)
        lay.addLayout(brow)

        self.preview_btn.clicked.connect(self._preview)
        self.run_btn.clicked.connect(self._run)
        self.cancel_btn.clicked.connect(self._cancel)
        self.handoff_btn.clicked.connect(self._handoff)
        self.auto_btn.clicked.connect(self._auto_enhance)
        self.reset_btn.clicked.connect(self._auto_enhance)

    def set_source(self, path):
        self.src = path

    def _valid(self, w):
        if shiboken6 is None:
            return True
        try:
            return shiboken6.isValid(w)
        except Exception:
            return True

    def _auto_enhance(self):
        if not self.src:
            self.status.setText("No source video.")
            return
        self.auto_btn.setEnabled(False)
        self.reset_btn.setEnabled(False)
        self.status.setText("Analyzing scene lighting & texture…")
        self.analyze_worker = AnalyzeWorker(self.src)
        self._cinema_worker = self.analyze_worker
        self.analyze_worker.finished.connect(self._on_analyze_done)
        self.analyze_worker.error.connect(self._on_analyze_error)
        self.analyze_worker.finished.connect(self.analyze_worker.deleteLater)
        self.analyze_worker.start()

    def _on_analyze_done(self, params, cube_path):
        if not self._valid(self):
            return
        self._auto_params = dict(params or {})
        self._cube_path = cube_path
        self._auto_active = True
        try:
            self.mode_cb.blockSignals(True)
            self.prof_cb.blockSignals(True)
            self.detail.blockSignals(True)
            self.shadow.blockSignals(True)
            self.highlight.blockSignals(True)
            self.wb.blockSignals(True)
            self.grain.blockSignals(True)
            self.hiss.blockSignals(True)
            if params.get("mode") in vcl.MODES:
                self.mode_cb.setCurrentText(params["mode"])
            if params.get("log_profile") in vcl.LOG_PROFILES:
                self.prof_cb.setCurrentText(params["log_profile"])
            self.detail.setValue(
                int(params.get("detail_strength", self.detail.value()))
            )
            self.shadow.setValue(int(params.get("shadow_lift", self.shadow.value())))
            self.highlight.setValue(
                int(params.get("highlight_rolloff", self.highlight.value()))
            )
            self.grain.setValue(int(params.get("organic_grain", self.grain.value())))
            self.wb.setValue(
                int(params.get("white_balance", [1.0])[0] * 100)
                if isinstance(params.get("white_balance"), list)
                else 100
            )
            self.hiss.setValue(int(100 if params.get("clean_audio_hiss") else 0))
        finally:
            self.mode_cb.blockSignals(False)
            self.prof_cb.blockSignals(False)
            self.detail.blockSignals(False)
            self.shadow.blockSignals(False)
            self.highlight.blockSignals(False)
            self.wb.blockSignals(False)
            self.grain.blockSignals(False)
            self.hiss.blockSignals(False)
        self.auto_btn.setEnabled(True)
        self.reset_btn.setEnabled(True)
        self.status.setText("Auto-tuned. Fine-tune any slider afterward.")
        self._render_preview(1.0)

    def _on_analyze_error(self, msg):
        if not self._valid(self):
            return
        self.auto_btn.setEnabled(True)
        self.reset_btn.setEnabled(True)
        self.status.setText("Analyze failed: " + msg)

    def _output_look(self):
        return (
            "natural_cinema"
            if self.output_look_cb.currentText().startswith("Natural")
            else "raw_log"
        )

    def _render_preview(self, t):
        if not self.src or not self._auto_active:
            return
        if self.preview_worker is not None and self.preview_worker.isRunning():
            self.preview_worker.wait(100)
        self.preview_worker = PreviewWorker(
            self.src,
            self.mode_cb.currentText(),
            self.prof_cb.currentText(),
            self._cube_path,
            t,
            self._output_look(),
        )
        self.preview_worker.finished.connect(self._on_preview_done)
        self.preview_worker.start()

    def _on_preview_done(self, data):
        if not self._valid(self):
            return
        if data:
            img = QImage.fromData(data)
            pm = QPixmap.fromImage(img).scaled(
                160, 120, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            self.after_lbl.setPixmap(pm)

    def _preview(self):
        if not self.src:
            self.status.setText("No source video.")
            return
        dlg = RoiPreviewDialog(self.src, self)
        dlg.mode_cb.setCurrentText(self.mode_cb.currentText())
        dlg.prof_cb.setCurrentText(self.prof_cb.currentText())
        dlg.cube_path = self._cube_path
        dlg.output_look = self._output_look()
        dlg.exec()

    def _run(self):
        if not self.src:
            self.status.setText("No source video.")
            return
        out = os.path.splitext(self.src)[0] + "_cinemalog.mkv"
        container = ".mkv"
        self.worker = CinemaLogWorker(
            self.src,
            out,
            self.mode_cb.currentText(),
            self.prof_cb.currentText(),
            container,
            self.detail.value(),
            clean_audio_hiss=bool(self._auto_params.get("clean_audio_hiss", False)),
            output_look=self._output_look(),
            telemetry=self._auto_params,
            cube_path=self._cube_path,
        )
        self.worker.progress.connect(
            lambda f, m: (self.progress.setValue(int(f * 100)), self.status.setText(m))
        )
        self.worker.finished.connect(
            lambda p: (self.status.setText("Done: " + p), self.progress.setValue(100))
        )
        self.worker.error.connect(lambda e: self.status.setText("Error: " + e))
        self.worker.cancelled.connect(lambda: self.status.setText("Cancelled"))
        self.worker.start()

    def _cancel(self):
        if self.worker is not None:
            self.worker.cancel()

    def _handoff(self):
        if not self.src:
            return
        sidecar = vcl.write_handoff(
            self.src,
            self.mode_cb.currentText(),
            self.prof_cb.currentText(),
            self.detail.value(),
            params=self._auto_params,
        )
        self.status.setText("Handoff written: " + sidecar)
