"""30 Dec 2026 – going through a film frame by frame beside the colours, and the picture on the whole screen (the owner: "colour
control … require a slider for better frame by frame analysis", "a keyboard shortcut user can use for full screen").

Looked up that day: DaVinci Resolve keeps a scrubber under the picture on its Colour page (for the clip, or the whole film) and
opens the picture on the whole screen with P or Ctrl+F, Esc goes back; Premiere with Ctrl+`; Final Cut with Shift+Cmd+F. Until
now Rangvo's Colour page had no timeline and no bar at all: the frame could not be changed where the colours are changed."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from .. import vedit as ve
from . import theme
from .seek_bar import JumpSlider


class FrameSlider(JumpSlider):
    """One step is one frame. The wheel over it goes one frame at a time."""
    stepped = Signal(int)

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setFocusPolicy(Qt.NoFocus)                       # (← → stay the editor's: one frame)
        self.cuts: list[int] = []

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if d:
            self.stepped.emit(-1 if d > 0 else 1)
        e.accept()

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.cuts:
            return
        p = QPainter(self)
        mid, knob, gap = self.height() // 2, self.x_of(self.value()), self.palette().window().color()
        for f in self.cuts:                                   # (where one clip ends and the next begins)
            x = self.x_of(f)
            if abs(x - knob) > 9:
                p.fillRect(QRect(x - 1, mid - 3, 2, 6), gap)
        p.end()


class FrameWalk(QWidget):
    """The slider with its frame number, under the picture: the picked clip, or the whole film when the colours are the film's."""

    def __init__(self, editor, whole: bool = False, parent=None):
        super().__init__(parent)
        self.ed, self.whole = editor, whole
        self.first, self.count = 0, 0
        self.slider = FrameSlider()
        self.slider.sliderMoved.connect(self._dragged)
        self.slider.sliderReleased.connect(self._dropped)
        self.slider.stepped.connect(editor.step)
        self.slider.setToolTip("Drag, or the wheel: one frame (← →)")
        self.where = QLabel(objectName="hint")
        self.where.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.where.setMinimumWidth(self.where.fontMetrics().horizontalAdvance("Frame 00000 of 00000"))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 0, 6, 0)
        lay.setSpacing(10)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.where)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def span(self) -> tuple[float, float]:
        """(from, to) in seconds of the film."""
        ed, p = self.ed, self.ed.project
        if not self.whole and getattr(ed, "colour_scope", "clip") != "film":
            ids = ed._grade_ids()
            clips = [p.clip(i) for i in ids]
            here = [c for c in clips if c.start - 1e-6 <= ed.playhead <= c.end + 1e-6] or clips
            if here:
                return here[0].start, here[0].end
        return 0.0, p.duration()

    def refresh(self) -> None:
        if not self.isVisible():
            return
        p = self.ed.project
        fr = p.frame()
        a, b = self.span()
        self.first, self.count = round(a / fr), max(0, round((b - a) / fr))
        s = self.slider
        s.setEnabled(self.count > 1)
        s.blockSignals(True)
        s.setRange(0, max(0, self.count - 1))
        s.setPageStep(max(1, round(1 / fr)))
        if not s.isSliderDown():
            s.setValue(round(self.ed.playhead / fr) - self.first)
        s.blockSignals(False)
        cuts = sorted({round(t / fr) - self.first for t in p.edit_points()}) if (a, b) == (0.0, p.duration()) else []
        cuts = [c for c in cuts if 0 < c < self.count]
        if cuts != s.cuts:
            s.cuts = cuts
            s.update()
        self._say()

    def _say(self) -> None:
        self.where.setText(f"Frame {self.slider.value() + 1} of {self.count}" if self.count else "")

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def _dragged(self, frame: int) -> None:
        ed = self.ed
        if ed.monitor.playing():
            ed.monitor.play(False)
            ed._follow_playback()
        ed.monitor.dragging = True                            # (Phase 137: the picture follows as quickly as it can)
        ed.set_playhead((self.first + frame) * ed.project.frame())
        self._say()

    def _dropped(self) -> None:
        ed = self.ed
        ed.monitor.dragging = False
        ed.set_playhead((self.first + self.slider.value()) * ed.project.frame())
        ed.monitor.setFocus()                                 # (← → go on from here)
        self.refresh()


class FullScreen(QWidget):
    """The picture alone on the screen. Move the mouse: play, the slider, the time. Esc, the same key or a double-click: back."""
    HIDE_MS = 2200

    def __init__(self, editor):
        super().__init__(editor.window(), Qt.Window | Qt.FramelessWindowHint)
        self.ed = editor
        self.setWindowTitle("Picture – Rangvo")
        self.setStyleSheet("FullScreen { background: #000; }")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.bar = QWidget(self, objectName="fullBar")
        self.bar.setAttribute(Qt.WA_StyledBackground, True)
        self.bar.setStyleSheet(f"#fullBar {{ background: {theme.PANEL}; border-radius: 10px; }}")
        bl = QHBoxLayout(self.bar)
        bl.setContentsMargins(12, 6, 12, 6)
        bl.setSpacing(8)

        def button(icon, tip, fn):
            b = QToolButton(objectName="tight")
            b.setIcon(theme.icon(icon))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            bl.addWidget(b)
            return b
        button("chevron-left", "One frame back (←)", lambda: editor.step(-1))
        self.play_b = button("play", "Play / pause (Space)", editor.toggle_play)
        button("chevron-right", "One frame on (→)", lambda: editor.step(1))
        self.walk = FrameWalk(editor, whole=True)
        bl.addWidget(self.walk, 1)
        self.tc = QLabel()
        bl.addWidget(self.tc)
        button("fullscreen-exit", "Back (Esc)", self.close)
        self._quiet = QTimer(self, singleShot=True, interval=self.HIDE_MS)
        self._quiet.timeout.connect(self._rest)
        self._at = QPoint(-1, -1)

    def take(self, monitor: QWidget) -> None:
        self.lay.addWidget(monitor)
        for w in (monitor, *monitor.findChildren(QWidget)):
            w.setMouseTracking(True)
            w.installEventFilter(self)
        self.monitor = monitor
        monitor.bare = True

    def give_back(self) -> None:
        self.monitor.bare = False
        for w in (self.monitor, *self.monitor.findChildren(QWidget)):
            w.removeEventFilter(self)
            w.unsetCursor() if w is self.monitor else None

    def refresh(self) -> None:
        p = self.ed.project
        self.tc.setText(f"{ve.timecode(self.ed.playhead, p.fps)} / {ve.timecode(p.duration(), p.fps)}")
        self.play_b.setIcon(theme.icon("pause" if self.ed.monitor.playing() else "play"))
        self.walk.refresh()

    def wake(self) -> None:
        self.bar.show()
        self.bar.raise_()
        self.refresh()
        self.monitor.unsetCursor()
        self._quiet.start()

    def _rest(self) -> None:
        if self.bar.underMouse() or self.walk.slider.isSliderDown():
            self._quiet.start()
            return
        self.bar.hide()
        self.monitor.setCursor(Qt.BlankCursor)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        h = self.bar.sizeHint().height()
        w = min(1100, self.width() - 48)
        self.bar.setGeometry((self.width() - w) // 2, self.height() - h - 24, w, h)

    def eventFilter(self, obj, e):
        t = e.type()
        if t == QEvent.MouseMove:
            at = e.globalPosition().toPoint()
            if (at - self._at).manhattanLength() > 2:         # (Windows tells of moves that were none)
                self._at = at
                self.wake()
        elif t == QEvent.MouseButtonDblClick:
            QTimer.singleShot(0, self.close)
            return True
        elif t in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            self.wake()                                       # (nothing is picked or moved by a click here)
            return True
        return False

    def closeEvent(self, e):
        self.ed._full_closed()
        super().closeEvent(e)
