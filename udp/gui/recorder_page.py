"""Screen Recorder page + area picker + floating stop bar."""
from __future__ import annotations

import os

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton,
                               QToolButton, QVBoxLayout, QWidget)

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from .. import system
from ..config import Settings
from ..recorder import RecordOptions, Recorder, gpu_note, list_devices, list_windows
from . import theme
from .bridge import run_in_thread, ui
from .files import show_in_folder


class AreaPicker(QWidget):
    """Full-screen translucent overlay: drag to choose the area to record."""
    picked = Signal(QRect)

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)
        geo = QRect()
        for sc in QGuiApplication.screens():
            geo = geo.united(sc.geometry())
        self.setGeometry(geo)
        self.a = self.b = None

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 90))
        if self.a and self.b:
            r = QRect(self.a, self.b).normalized()
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(r, Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.drawRect(r)
            p.setPen(QColor("white"))
            p.drawText(r.topLeft() + QPoint(6, -6), f"{r.width()} × {r.height()}")
        else:
            p.setPen(QColor("white"))
            p.drawText(self.rect(), Qt.AlignCenter, "Drag to select the area to record  ·  Esc to cancel")

    def mousePressEvent(self, e):
        self.a = self.b = e.position().toPoint()

    def mouseMoveEvent(self, e):
        self.b = e.position().toPoint()
        self.update()

    def mouseReleaseEvent(self, e):
        r = QRect(self.a, e.position().toPoint()).normalized()
        self.close()
        if r.width() > 20 and r.height() > 20:
            self.picked.emit(r.translated(self.geometry().topLeft()))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()


def capture_hiding_works() -> bool:
    """Windows 10 version 2004 (build 19041) and later can keep a window out of screen captures."""
    if not system.IS_WIN:
        return False
    import sys as _sys
    try:
        return _sys.getwindowsversion().build >= 19041
    except Exception:  # noqa: BLE001
        return False


def hide_from_capture(widget, on: bool = True) -> bool:
    """Phase 99: keep this window out of the recording (it stays visible on the screen). A call into Windows'
    user32 – no program is started. Older Windows: nothing changes (never the black box WDA_MONITOR would leave)."""
    if not capture_hiding_works():
        return False
    try:
        import ctypes
        WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(int(widget.winId()),
                                                                 WDA_EXCLUDEFROMCAPTURE if on else WDA_NONE))
    except Exception:  # noqa: BLE001
        return False


class StopBar(QWidget):
    """Small always-on-top pill shown while recording. Phase 99: drag it anywhere (it is remembered); it starts at
    the bottom centre of the screen – outside the recorded area when only a part is recorded – so it never sits on
    other programs' Save / Search buttons; on Windows 10 2004 and later it is kept out of the video."""
    stop = Signal()
    MARGIN = 24

    def __init__(self, settings: Settings | None = None, region: QRect | None = None):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.s = settings
        # Phase 99: a real pill – the window itself is see-through, the rounded card inside it carries the colour
        # (the old style sheet also painted the Stop button white, so it showed blank)
        self.setAttribute(Qt.WA_TranslucentBackground)
        card = QFrame(objectName="recPill")
        card.setStyleSheet(f"QFrame#recPill {{ background: {theme.PANEL}; border: 1px solid {theme.BORDER}; "
                           f"border-radius: 17px; }}")
        self.label = QLabel("● REC 00:00")
        self.label.setStyleSheet(f"color:{theme.ERR};font-weight:700;border:none;background:transparent;")
        self.label.setCursor(Qt.SizeAllCursor)
        self.setToolTip("Drag to move")
        b = QPushButton(theme.icon("stop", "#ffffff"), "Stop", objectName="primary")
        b.setFixedHeight(26)
        b.setStyleSheet("border-radius: 13px; padding: 0 14px;")     # (a radius over half the height is ignored)
        b.clicked.connect(self.stop.emit)
        inner = QHBoxLayout(card)
        inner.setContentsMargins(14, 5, 5, 5)
        inner.setSpacing(12)
        inner.addWidget(self.label)
        inner.addWidget(b)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(card)
        self.adjustSize()
        self._drag = None
        self.move(self.start_pos(region))
        self.hidden_from_video = False

    def start_pos(self, region: QRect | None = None) -> QPoint:
        """Where you left it (if that is still on a screen), else the bottom centre – moved outside a recorded
        region when it would cover it."""
        size = self.sizeHint()
        saved = list(getattr(self.s, "rec_pill_pos", None) or [])
        if len(saved) == 2:
            p = QPoint(int(saved[0]), int(saved[1]))
            if any(sc.availableGeometry().contains(QRect(p, size)) for sc in QGuiApplication.screens()):
                return p
        sc = QGuiApplication.primaryScreen().availableGeometry()
        if region is not None and not region.isEmpty():
            scr = QGuiApplication.screenAt(region.center())
            sc = scr.availableGeometry() if scr is not None else sc
        x = sc.center().x() - size.width() // 2
        p = QPoint(x, sc.bottom() - size.height() - self.MARGIN)
        if region is not None and QRect(p, size).intersects(region):
            for cand in (QPoint(x, region.bottom() + self.MARGIN),
                         QPoint(x, region.top() - size.height() - self.MARGIN),
                         QPoint(sc.left() + self.MARGIN, sc.bottom() - size.height() - self.MARGIN),
                         QPoint(sc.right() - size.width() - self.MARGIN, sc.bottom() - size.height() - self.MARGIN)):
                if sc.contains(QRect(cand, size)) and not QRect(cand, size).intersects(region):
                    return cand
        return p

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self.s, "rec_pill_hidden", True):
            self.hidden_from_video = hide_from_capture(self)

    # drag it anywhere
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)
            e.accept()

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            if self.s is not None:
                self.s.rec_pill_pos = [self.x(), self.y()]
                try:
                    from ..config import save
                    save(self.s)
                except Exception:  # noqa: BLE001 – kept for this run anyway
                    pass
            e.accept()

    def set_time(self, secs: float):
        s = int(secs)
        self.label.setText(f"● REC {s // 60:02d}:{s % 60:02d}")


def _restore(win):
    """Bring the app back after recording – maximised again if it was maximised."""
    if hasattr(win, "bring_to_front"):
        win.bring_to_front()
    else:
        win.showNormal()


class RecorderPage(QWidget):
    recording_done = Signal(str)

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.rec: Recorder | None = None
        self.region: QRect | None = None
        self.bar: StopBar | None = None

        self.r_screen = QRadioButton("Full screen")
        self.r_area = QRadioButton("Select an area…")
        self.r_window = QRadioButton("One window")
        self.r_screen.setChecked(True)
        grp = QButtonGroup(self)
        for r in (self.r_screen, self.r_area, self.r_window):
            grp.addButton(r)
        self.r_area.clicked.connect(self._pick_area)
        self.r_screen.toggled.connect(lambda on: on and (self.area_label.hide(),
                                                         setattr(self, "_prev_choice", self.r_screen)))
        self.r_window.toggled.connect(lambda on: on and (self.area_label.hide(),
                                                         setattr(self, "_prev_choice", self.r_window)))
        self._prev_choice = self.r_screen
        self.area_label = QLabel("", objectName="hint")
        self.win_box = QComboBox()
        self.win_box.setMinimumWidth(320)
        refresh = QToolButton(icon=theme.icon("refresh"))
        refresh.setToolTip("Refresh windows and devices")
        refresh.clicked.connect(self._refresh)
        wrow = QHBoxLayout()
        wrow.addWidget(self.r_window)
        wrow.addWidget(self.win_box, 1)
        wrow.addWidget(refresh)
        self.fps = QComboBox()
        for v in (15, 24, 30, 60, 120):
            self.fps.addItem(f"{v} fps", v)
        self.fps.setCurrentIndex(2)
        self.quality = QComboBox()
        for label, v in (("High", "high"), ("Medium", "medium"), ("Small file", "small")):
            self.quality.addItem(label, v)
        self.mic = QComboBox()
        self.sysaudio = QComboBox()
        self.cam = QComboBox()
        self.cursor = QCheckBox("Show mouse pointer")
        self.cursor.setChecked(True)
        self.clicks = QCheckBox("Show mouse clicks (a ring where you click)")      # Phase 66
        self.clicks.setChecked(bool(getattr(settings, "record_clicks", False)))
        self.clicks.setToolTip("Show mouse clicks")
        self.out = QLineEdit(placeholderText=os.path.join(settings.download_dir, "Recordings"))
        ob = QToolButton(icon=theme.icon("folder-outline"))
        ob.setToolTip("Recordings folder")
        ob.clicked.connect(self._pick_out)
        orow = QHBoxLayout()
        orow.addWidget(self.out)
        orow.addWidget(ob)

        form = QFormLayout()
        form.addRow("Record", self.r_screen)
        form.addRow("", self.r_area)
        form.addRow("", self.area_label)
        self.area_label.hide()
        form.addRow("", wrow)
        form.addRow("Frame rate", self.fps)
        form.addRow("Quality", self.quality)
        form.addRow("Microphone", self.mic)
        form.addRow("System sound", self.sysaudio)
        form.addRow("", moved_to_help())
        form.addRow("Webcam overlay", self.cam)
        # Phase 99: the REC pill kept out of the video (Windows 10 2004 and later) – on the pointer's row
        self.pill_hidden = QCheckBox("Keep the REC pill out of the video")
        self.pill_hidden.setToolTip("The pill stays on screen, not in the video")
        self.pill_hidden.setChecked(bool(getattr(settings, "rec_pill_hidden", True)))
        self.pill_hidden.toggled.connect(self._pill_hidden_changed)
        self.pill_hidden.setVisible(capture_hiding_works())
        crow = QHBoxLayout()
        crow.setContentsMargins(0, 0, 0, 0)
        crow.addWidget(self.cursor)
        crow.addSpacing(16)
        crow.addWidget(self.pill_hidden)
        crow.addStretch()
        form.addRow("", crow)
        form.addRow("", self.clicks)
        form.addRow("Save to", orow)
        self.enc = QLabel("", objectName="hint")
        form.addRow("", self.enc)

        self.rec_btn = QPushButton(theme.icon("record-rec", "#ffffff"), "Start recording", objectName="primary")
        self.rec_btn.setMinimumHeight(40)
        self.rec_btn.clicked.connect(self._toggle)
        self.last = QLabel("", objectName="hint")
        self.last.setOpenExternalLinks(False)
        self.last.linkActivated.connect(lambda p: show_in_folder(self, p))

        card = QFrame(objectName="card")
        card.setMaximumWidth(980)
        cl = QVBoxLayout(card)
        cl.addLayout(form)
        cl.addWidget(self.rec_btn)
        cl.addWidget(self.last)
        note = moved_to_help()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(card)
        lay.addWidget(note)
        lay.addStretch()

        self.timer = QTimer(self, interval=500)
        self.timer.timeout.connect(self._tick)
        self._refresh()

    # ------------------------------------------------------------------
    def _refresh(self):
        def work():
            v, a = list_devices()
            return v, a, list_windows(), gpu_note()

        def done(res):
            v, a, wins, note = res
            for combo, items, none in ((self.mic, a, "No microphone"), (self.sysaudio, a, "No system sound"),
                                       (self.cam, v, "No webcam")):
                cur = combo.currentData()
                combo.clear()
                combo.addItem(none, "")
                for d in items:
                    combo.addItem(d, d)
                i = combo.findData(cur)
                combo.setCurrentIndex(max(0, i))
            stereo = self.sysaudio.findText("Stereo Mix", Qt.MatchContains)
            if stereo > 0 and not self.sysaudio.currentData():
                self.sysaudio.setCurrentIndex(stereo)
            self.win_box.clear()
            for t in wins:
                self.win_box.addItem(t)
            self.enc.setText(note if system.IS_WIN else "Screen recording works on Windows.")
        run_in_thread(work, done, lambda e: self.enc.setText(e))

    def _pick_area(self):
        self._got_area = False
        self._picker = AreaPicker()
        self._picker.picked.connect(self._area_picked)
        self._picker.destroyed.connect(lambda *_: self._area_cancelled())
        self._picker.setAttribute(Qt.WA_DeleteOnClose)
        self._picker.show()

    def _area_cancelled(self):
        """Esc or a click without dragging: go back to what was chosen before (not "full screen" in disguise)."""
        if not getattr(self, "_got_area", False) and not self.region:
            self._prev_choice.setChecked(True)
            self.area_label.hide()
        elif self.region:
            self.area_label.show()

    def _area_picked(self, r: QRect):
        ratio = QGuiApplication.primaryScreen().devicePixelRatio()      # Windows scaling -> real pixels
        self.region = QRect(int(r.x() * ratio), int(r.y() * ratio), int(r.width() * ratio),
                            int(r.height() * ratio))
        self.area_label.setText(f"Area: {self.region.width()} × {self.region.height()} at "
                                f"({self.region.x()}, {self.region.y()})")
        self.area_label.show()
        self._got_area = True
        self.r_area.setChecked(True)
        self._prev_choice = self.r_area

    def _pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Save recordings to")
        if d:
            self.out.setText(d)

    def _region_on_screen(self) -> QRect | None:
        """The recorded area in screen units (it is kept in real pixels for FFmpeg) – None for the whole screen."""
        if not (self.r_area.isChecked() and self.region):
            return None
        ratio = QGuiApplication.primaryScreen().devicePixelRatio() or 1.0
        r = self.region
        return QRect(int(r.x() / ratio), int(r.y() / ratio), int(r.width() / ratio), int(r.height() / ratio))

    def _pill_hidden_changed(self, on: bool) -> None:
        self.s.rec_pill_hidden = bool(on)
        try:
            from ..config import save
            save(self.s)
        except Exception:  # noqa: BLE001
            pass
        if self.bar is not None:
            self.bar.hidden_from_video = hide_from_capture(self.bar, on) and on

    def options(self) -> RecordOptions:
        area = "window" if self.r_window.isChecked() else ("region" if self.r_area.isChecked() and self.region else "screen")
        region = (self.region.x(), self.region.y(), self.region.width(), self.region.height()) if self.region else None
        return RecordOptions(area=area, region=region, window_title=self.win_box.currentText(),
                             fps=self.fps.currentData(), show_cursor=self.cursor.isChecked(),
                             mic=self.mic.currentData() or "", system_audio=self.sysaudio.currentData() or "",
                             webcam=self.cam.currentData() or "", quality=self.quality.currentData(),
                             output_dir=self.out.text().strip(), click_highlights=self.clicks.isChecked())

    def _toggle(self):
        if self.rec and getattr(self, "_counting", False):     # cancel the countdown
            self._counting = False
            self.rec = None
            self.rec_btn.setText("Start recording")
            return
        if self.rec:
            return self.stop()
        if self.r_window.isChecked() and not self.win_box.currentText():
            QMessageBox.information(self, "Screen Recorder", "Pick a window first (press ↻ to refresh the list).")
            return
        if self.r_window.isChecked():
            self._prev_choice = self.r_window
        elif self.r_screen.isChecked():
            self._prev_choice = self.r_screen
        self.rec = Recorder(self.options(), self.s)
        self._counting = True
        self.rec_btn.setText("Starting in 3… (click to cancel)")
        self._count = 3
        self._count_token = token = object()         # a cancelled countdown's timer must not run on
        QTimer.singleShot(1000, lambda: self._countdown(token))

    def _countdown(self, token=None):
        if token is not getattr(self, "_count_token", None) or not getattr(self, "_counting", False) or not self.rec:
            return                                   # cancelled
        self._count -= 1
        if self._count > 0:
            self.rec_btn.setText(f"Starting in {self._count}… (click to cancel)")
            QTimer.singleShot(1000, lambda: self._countdown(token))
            return
        self._counting = False
        win = self.window()
        win.showMinimized()
        try:
            self.rec.start()
        except Exception as e:  # noqa: BLE001
            self.rec = None
            _restore(win)
            self.rec_btn.setEnabled(True)
            self.rec_btn.setText("Start recording")
            QMessageBox.warning(self, "Screen Recorder", str(e))
            return
        self.bar = StopBar(self.s, self._region_on_screen())
        self.bar.stop.connect(self.stop)
        self.bar.show()
        self.rec_btn.setEnabled(True)
        self.rec_btn.setText("Stop recording")
        self.timer.start()

    def _tick(self):
        if self.rec and self.rec.proc is not None and self.rec.proc.poll() is not None:
            # FFmpeg stopped by itself (a microphone unplugged, the disk full…): say so instead of counting on
            self.timer.stop()
            self.stop()
            return
        if self.rec and self.bar:
            self.bar.set_time(self.rec.elapsed)

    def stop(self):
        if not self.rec:
            return
        rec, self.rec = self.rec, None
        self.timer.stop()
        if self.bar:
            self.bar.close()
            self.bar = None
        self.rec_btn.setEnabled(False)
        self.rec_btn.setText("Saving…")
        if self.s.record_clicks != self.clicks.isChecked():
            self.s.record_clicks = self.clicks.isChecked()
            try:
                from ..config import save
                save(self.s)
            except Exception:  # noqa: BLE001
                pass

        def step(f):
            ui(lambda: self.rec_btn.setText(f"Adding the click rings… {int(f * 100)}%"))

        def done(path):
            self.rec_btn.setEnabled(True)
            self.rec_btn.setText("Start recording")
            self.last.setText(f"Saved: <a href='{path}'>{os.path.basename(path)}</a>"
                              + (f"<br>{rec.note}" if rec.note else ""))
            _restore(self.window())
            self.recording_done.emit(path)

        def fail(e):
            self.rec_btn.setEnabled(True)
            self.rec_btn.setText("Start recording")
            _restore(self.window())
            QMessageBox.warning(self, "Screen Recorder", e)
        run_in_thread(lambda: rec.stop(step), done, fail)
