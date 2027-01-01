"""Phase 85 – Quick edit: the one-click front door of Video & Audio.

1. Your video – drop it (or several), or choose them.
2. What is it for? – Reel / Short, YouTube video, Talk / tutorial, Just make it look better. The choice ticks the
   steps that suit it; any tick can be changed.
3. What should it do? – fix colour & light, steady the shake, clear voice, even loudness, cut pauses and "um"s,
   captions, fit to 9:16 following the speaker, music under speech, handheld feel.
Make my video → a before / after preview → Save video, or Fine-tune in the Editor (everything it did is ordinary
clips and settings there).

The work runs in a background thread (udp/vquick.py builds an ordinary Editor timeline); the preview is painted by
the Editor's compositor, so what is shown is what is saved. Phase 130: it plays at full speed with the sound, before
and after Make my video (gui/quick_player.py)."""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
                               QSlider, QToolButton, QVBoxLayout, QWidget)

from shiboken6 import isValid

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from .steps import Stepwise
from .. import vedit as ve
from .. import vlog, vnatural, vquick
from . import theme
from .bridge import init_ui_relay, run_in_thread, ui

VIDEO_FILTER = "Videos (*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.3gp *.mts *.wmv);;All files (*)"

PURPOSES = {          # key: (title, line, icon, the steps it ticks)
    "short": ("Reel / Short", "Tall 9:16 for Instagram, YouTube Shorts", "smartphone",
              {"colour", "steady", "voice", "loud", "cut", "captions", "tall"}),
    "youtube": ("YouTube video", "Wide 16:9, clean and even", "monitor-play",
                {"colour", "steady", "voice", "loud", "cut"}),
    "talk": ("Talk / tutorial", "Speech first: clear, no pauses, captions", "presentation",
             {"colour", "voice", "loud", "cut", "captions"}),
    "look": ("Just make it look better", "Colour, steadiness and sound – no cuts", "sparkles",
             {"colour", "steady", "voice", "loud"}),
}


def purpose_of(width: int, height: int) -> str:
    """The purpose a clip of this shape starts with."""
    if not width or not height:
        return "youtube"
    k = width / height
    return "youtube" if k > 1.15 else "look" if k > 0.87 else "short"


# Phase 108: the colour step's two menus – the source (Auto finds Log / HDR itself) and the noise cleaning
SOURCES = {"Auto": "auto", "Standard (Rec.709)": "rec709",
           **{vlog.PROFILES[k][0]: k for k in ("slog3", "vlog", "clog3", "flog", "flog2", "nlog", "applelog", "hlg",
                                               "pq", "generic")}}
NOISE = {"Auto": ("auto", False), "Off": ("off", False), "Light": ("light", False), "Medium": ("medium", False),
         "Strong": ("strong", False), "Best": ("auto", True)}

STEPS = [             # key, icon, title, what it does, the extra choice beside it (label, options) or None
    ("colour", "sun-medium", "Fix colour & light",
     "True whites and colours, crisper detail", ("", list(SOURCES))),
    ("style", "palette", "Look",
     "A cinematic style on top of the natural colours", ("", [n for k, n in vnatural.LOOKS.items() if k != "natural"])),
    ("steady", "move", "Steady the shake",
     "Smooths a shaky hand (the edges are cropped a little)", ("", ["Remove tremble", "Smooth motion", "Tripod lock"])),
    ("voice", "mic", "Clear voice",
     "Takes out hiss, hum and room noise", None),
    ("loud", "volume-2", "Even loudness",
     "As loud as YouTube and Instagram expect", None),
    ("cut", "scissors", "Cut pauses and “um”s",
     "Removes silences and fillers between the words", None),
    ("captions", "captions", "Captions",
     "The words on screen, timed to the speech (the speech model, 145 MB, is downloaded the first time)",
     ("", ["Find the language", "Bengali", "Hindi", "English"])),
    ("tall", "rectangle-vertical", "Fit to 9:16",
     "A tall frame that keeps the speaker in it", None),
    ("music", "music", "Music under speech",
     "Your music, quieter while someone talks", ("Choose music…", None)),
    ("handheld", "hand", "Handheld feel",
     "A gentle camera sway, as if filmed by hand", ("", ["Breathing", "Walking", "Action"])),
]


class DropZone(QFrame):
    """The dashed box: drop videos here, or Choose videos…"""
    dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent, objectName="quickDrop")
        self.setAcceptDrops(True)
        self.setMinimumHeight(118)
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        icon = QLabel(alignment=Qt.AlignCenter)
        theme.icon_pixmap(icon, "file-video", theme.MUTED, size=30)
        self.label = QLabel("Drop your video here", alignment=Qt.AlignCenter)
        f = self.label.font()
        f.setPointSizeF(f.pointSizeF() + 1.5)
        f.setBold(True)
        self.label.setFont(f)
        self.choose_b = QPushButton(theme.icon("plus"), "Choose videos…")
        self.choose_b.setObjectName("link")
        self.choose_b.clicked.connect(self._choose)
        lay.addWidget(icon)
        lay.addWidget(self.label)
        lay.addWidget(self.choose_b, 0, Qt.AlignCenter)
        self.setStyleSheet(f"#quickDrop {{ border: 2px dashed {theme.BORDER}; border-radius: 12px; "
                           f"background: {theme.PANEL_2}; }}")

    def _choose(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Choose videos", "", VIDEO_FILTER)
        if files:
            self.dropped.emit(files)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if files:
            self.dropped.emit(files)


class PurposeCard(QAbstractButton):
    """One of the four "What is it for?" choices: an icon, a title and a line under it."""

    def __init__(self, key: str, parent=None):
        super().__init__(parent)
        self.key = key
        self.title, self.line, self.icon_name, _steps = PURPOSES[key]
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(64)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(220, 64)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        on = self.isChecked()
        p.setPen(QPen(QColor(theme.ACCENT if on else theme.BORDER), 2 if on else 1))
        bg = QColor(theme.ACCENT)
        bg.setAlpha(22)
        p.setBrush(bg if on else QColor(theme.PANEL))
        p.drawRoundedRect(r, 10, 10)
        ic = theme.icon(self.icon_name, theme.ACCENT if on else theme.TEXT).pixmap(22, 22)
        p.drawPixmap(14, int(r.center().y() - 11), ic)
        f = QFont(self.font())
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        tr = QRectF(48, r.top() + 10, r.width() - 56, 20)
        p.drawText(tr, Qt.AlignLeft | Qt.AlignVCenter, self.title)
        f.setBold(False)
        f.setPointSizeF(max(7.5, f.pointSizeF() - 1))
        p.setFont(f)
        p.setPen(QColor(theme.MUTED))
        p.drawText(QRectF(48, r.top() + 31, r.width() - 56, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.line, Qt.ElideRight, int(r.width() - 56)))
        if on:
            p.drawPixmap(int(r.right() - 24), int(r.top() + 8), theme.icon("circle-check", theme.ACCENT)
                         .pixmap(16, 16))


class StepRow(QWidget):
    """A tick, the step's icon, what it is and what it does – and its own choice at the right (if any)."""

    def __init__(self, key, icon, title, line, extra, parent=None, extra2=None):
        super().__init__(parent)
        self.key = key
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)
        self.tick = QCheckBox()
        ic = QLabel()
        theme.icon_pixmap(ic, icon, theme.TEXT, size=18)
        words = QVBoxLayout()
        words.setSpacing(0)
        t = QLabel(title)
        f = t.font()
        f.setBold(True)
        t.setFont(f)
        d = QLabel(line, objectName="hint", wordWrap=True)
        words.addWidget(t)
        words.addWidget(d)
        lay.addWidget(self.tick)
        lay.addWidget(ic)
        lay.addLayout(words, 1)
        self.choice = None
        if extra:
            label, options = extra
            if options:
                self.choice = QComboBox()
                self.choice.addItems(options)
                self.choice.setMinimumWidth(150)
            else:
                self.choice = QPushButton(theme.icon("music"), label)
            lay.addWidget(self.choice)
        self.choice2 = None                                 # (Phase 108: a second menu – the colour row's Noise)
        if extra2:
            tip, options = extra2
            self.choice2 = QComboBox()
            self.choice2.addItems(options)
            self.choice2.setMinimumWidth(110)
            self.choice2.setToolTip(tip)
            lay.addWidget(self.choice2)
        self.tick.toggled.connect(self._enable)
        self._enable(False)
        for w in (t, d, ic):
            w.mousePressEvent = lambda _e: self.tick.toggle()

    def _enable(self, on):
        for c in (self.choice, self.choice2):
            if c is not None:
                c.setEnabled(bool(on))


class Compare(QWidget):
    """Before / after: the original on the left of the line, the result on the right; drag the line."""
    resized = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.before: QImage | None = None
        self.after: QImage | None = None
        self.split = 0.5
        self.note = ""                                      # (Phase 130: said on the picture – nothing moves for it)
        self.setMinimumSize(360, 220)
        self.setCursor(Qt.SplitHCursor)
        self.setFocusPolicy(Qt.ClickFocus)                  # (a click here, then Space plays – Phase 130)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resized.emit()

    def sizes_for(self, before: float, after: float | None) -> tuple[tuple[int, int], tuple[int, int]]:
        """Phase 130: the pixels each picture is painted at, from their width / height ratios – as big as it is drawn
        (see paintEvent), so nothing is scaled twice. after None: only the original."""
        w, h = float(self.width()), float(self.height())
        if after is not None and abs(before - after) > 0.05:             # (side by side)
            w, h = (w - 26) / 2, h - 16
        dpr = self.devicePixelRatioF() or 1.0

        def fit(r):
            fw = max(64.0, min(w, h * r) * dpr)
            fw = min(fw, 1280.0)
            return round(fw), max(2, round(fw / max(0.05, r)))
        return fit(before), fit(before if after is None else after)

    def set_note(self, text: str):
        if text != self.note:
            self.note = text
            self.update()

    def set_images(self, before: QImage | None, after: QImage | None):
        self.before, self.after = before, after
        self.update()

    def _frame(self) -> QRectF:
        img = self.before or self.after
        r = QRectF(self.rect()).adjusted(0, 0, -1, -1)
        if img is None or img.isNull():
            return r
        k = min(r.width() / img.width(), r.height() / img.height())
        w, h = img.width() * k, img.height() * k
        return QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h)

    def side_by_side(self) -> bool:
        """A tall result next to a wide original can't share one frame: they are shown side by side."""
        a, b = self.before, self.after
        if a is None or b is None or a.isNull() or b.isNull():
            return False
        return abs(a.width() / max(1, a.height()) - b.width() / max(1, b.height())) > 0.05

    def mousePressEvent(self, e):
        if self.after is None:
            return
        self.mouseMoveEvent(e)

    def mouseMoveEvent(self, e):
        if self.side_by_side():
            return
        fr = self._frame()
        if fr.width() > 0:
            self.split = max(0.0, min(1.0, (e.position().x() - fr.left()) / fr.width()))
            self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 10, 10)
        p.setClipPath(path)
        if self.before is None and self.after is None:
            p.fillRect(self.rect(), QColor(theme.MEDIA_BG))
            ic = theme.icon("monitor-play", theme.MUTED).pixmap(40, 40)
            c = self.rect().center()
            p.drawPixmap(c.x() - 20, c.y() - 44, ic)
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRectF(0, c.y() + 6, self.width(), 24), Qt.AlignCenter,
                       "Your video shows here – before and after")
            return
        p.fillRect(self.rect(), QColor("#0d0d0d"))
        if self.side_by_side():
            half = QRectF(self.rect()).adjusted(8, 8, -8, -8)
            w = (half.width() - 10) / 2
            for k, (img, text) in enumerate(((self.before, "Before"), (self.after, "After"))):
                box = QRectF(half.left() + k * (w + 10), half.top(), w, half.height())
                sc = min(box.width() / img.width(), box.height() / img.height())
                r = QRectF(box.center().x() - img.width() * sc / 2, box.center().y() - img.height() * sc / 2,
                           img.width() * sc, img.height() * sc)
                p.drawImage(r, img)
                self._tag(p, text, r, True)
            self._paint_note(p)
            return
        fr = self._frame()
        if self.after is None and self.before is not None:      # (only the original yet – Phase 88)
            p.drawImage(fr, self.before)
            self._tag(p, "Original", fr, True)
            self._paint_note(p)
            return
        x = fr.left() + fr.width() * self.split
        if self.before is not None:
            p.save()
            p.setClipRect(QRectF(fr.left(), fr.top(), x - fr.left(), fr.height()))
            p.drawImage(fr, self.before)
            p.restore()
        if self.after is not None:
            p.save()
            p.setClipRect(QRectF(x, fr.top(), fr.right() - x, fr.height()))
            p.drawImage(fr, self.after)
            p.restore()
        p.setPen(QPen(QColor("#ffffff"), 2))
        p.drawLine(QPointF(x, fr.top()), QPointF(x, fr.bottom()))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(x, fr.center().y()), 9, 9)
        p.setPen(QPen(QColor("#111827"), 1.6))
        cy = fr.center().y()
        p.drawLine(QPointF(x - 4, cy), QPointF(x - 1, cy - 3))
        p.drawLine(QPointF(x - 4, cy), QPointF(x - 1, cy + 3))
        p.drawLine(QPointF(x + 4, cy), QPointF(x + 1, cy - 3))
        p.drawLine(QPointF(x + 4, cy), QPointF(x + 1, cy + 3))
        self._tag(p, "Before", fr, True)
        self._tag(p, "After", fr, False)
        self._paint_note(p)

    def _paint_note(self, p):
        """The player's line, along the bottom of the picture."""
        if not self.note:
            return
        r = QRectF(self.rect())
        text = p.fontMetrics().elidedText(self.note, Qt.ElideRight, int(r.width() - 48))
        w = p.fontMetrics().horizontalAdvance(text) + 20
        box = QRectF(r.center().x() - w / 2, r.bottom() - 34, w, 24)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawRoundedRect(box, 12, 12)
        p.setPen(QColor("#ffffff"))
        p.drawText(box, Qt.AlignCenter, text)

    def _tag(self, p, text, fr, left):
        f = QFont(self.font())
        f.setBold(True)
        p.setFont(f)
        w = p.fontMetrics().horizontalAdvance(text) + 16
        r = QRectF(fr.left() + 10 if left else fr.right() - 10 - w, fr.top() + 10, w, 22)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 140))
        p.drawRoundedRect(r, 11, 11)
        p.setPen(QColor("#ffffff"))
        p.drawText(r, Qt.AlignCenter, text)


def _card(title: str, number: int | None = None) -> tuple[QFrame, QVBoxLayout]:
    box = QFrame(objectName="card")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(10)
    head = QHBoxLayout()
    if number is not None:
        n = QLabel(str(number), alignment=Qt.AlignCenter)
        n.setFixedSize(24, 24)
        n.setStyleSheet(f"background:{theme.ACCENT}; color:{theme.ON_ACCENT}; border-radius:12px; font-weight:700;")
        head.addWidget(n)
    t = QLabel(title)
    f = t.font()
    f.setPointSizeF(f.pointSizeF() + 2)
    f.setBold(True)
    t.setFont(f)
    head.addWidget(t, 1)
    lay.addLayout(head)
    return box, lay


class _FileRow(QFrame):
    """An added video: a click shows it in the preview (Phase 88)."""

    def __init__(self, path: str, on_click):
        super().__init__(objectName="card")
        self.path = path
        self._on_click = on_click
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Show it in the preview")

    def mousePressEvent(self, e):
        self._on_click(self.path)
        super().mousePressEvent(e)


class QuickEditTab(QWidget, Stepwise):
    """Quick edit (see the module's note)."""
    fine_tune = Signal(list)                 # [a vedit.Project] – or the files – to open in the Editor

    def __init__(self, settings, parent=None, in_steps: bool = False):
        super().__init__(parent)
        self.start_making(self._make(settings), in_steps)

    def _make(self, settings):
        init_ui_relay()
        self.s = settings
        self.files: list[str] = []
        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(14)

        # ---- left: the three steps
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 6, 0)
        ll.setSpacing(12)
        box1, l1 = _card("Your video", 1)
        self.drop = DropZone()
        self.drop.dropped.connect(self.add_files)
        self.file_list = QVBoxLayout()
        self.file_list.setSpacing(6)
        l1.addWidget(self.drop)
        l1.addLayout(self.file_list)
        ll.addWidget(box1)

        box2, l2 = _card("What is it for?", 2)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.purpose_group = QButtonGroup(self)
        self.purpose_group.setExclusive(True)
        self.purposes = {}
        for i, key in enumerate(PURPOSES):
            c = PurposeCard(key)
            self.purpose_group.addButton(c)
            self.purposes[key] = c
            grid.addWidget(c, i // 2, i % 2)
            c.clicked.connect(lambda _c=False, k=key: self.choose_purpose(k))
        l2.addLayout(grid)
        ll.addWidget(box2)
        yield

        box3, l3 = _card("What should it do?", 3)
        hint = moved_to_help()
        l3.addWidget(hint)
        self.rows = {}
        for key, icon, title, line, extra in STEPS:
            row = StepRow(key, icon, title, line, extra, extra2=("Noise cleaning", list(NOISE)) if key == "colour"
                          else None)
            self.rows[key] = row
            l3.addWidget(row)
        ll.addWidget(box3)
        ll.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        yield
        outer.addWidget(scroll, 3)
        scroll.setWidget(left)
        yield

        # ---- right: the preview and the one button
        right = QVBoxLayout()
        right.setSpacing(10)
        pbox, pl = _card("Preview")
        self.compare = Compare()
        pl.addWidget(self.compare, 1)
        self.when = QSlider(Qt.Horizontal)                   # (which moment of the result is shown)
        self.when.setRange(0, 1000)
        self.when.setToolTip("Preview position")
        self.when.sliderPressed.connect(lambda: self._scrub(True))
        self.when.sliderReleased.connect(lambda: self._scrub(False))
        self.when.valueChanged.connect(lambda _v: self._preview_now())     # (Phase 130: also while it is dragged)
        self.play_b = QToolButton()                          # (Phase 130: at full speed, with the sound)
        self.play_b.setIcon(theme.icon("play"))
        self.play_b.setToolTip("Play (Space)")
        self.play_b.clicked.connect(self.toggle_play)
        self._playing = False
        when_row = QHBoxLayout()
        when_row.addWidget(self.play_b)
        when_row.addWidget(self.when, 1)
        self.when_box = QWidget()
        self.when_box.setLayout(when_row)
        when_row.setContentsMargins(0, 0, 0, 0)
        self.when_box.hide()
        pl.addWidget(self.when_box)
        self.compare_hint = QLabel("", objectName="hint", wordWrap=True)   # (Phase 88: only when it has news)
        self.compare_hint.hide()
        pl.addWidget(self.compare_hint)
        self.done_list = QLabel("", wordWrap=True)
        self.done_list.hide()
        pl.addWidget(self.done_list)
        right.addWidget(pbox, 1)
        self.summary = QLabel("", objectName="hint", wordWrap=True)
        right.addWidget(self.summary)
        prow = QHBoxLayout()
        self.prog = QProgressBar()
        self.prog.setRange(0, 1000)
        self.prog.setTextVisible(False)
        self.prog.setMaximumHeight(10)
        self.stop_b = QPushButton(theme.icon("x"), "Stop")
        self.stop_b.clicked.connect(self.stop_work)
        from .worktime import WorkTime
        self.work = WorkTime(self, lambda t: (self.status.setText(t), self.status.show()), self.prog)
        prow.addWidget(self.prog, 1)
        prow.addWidget(self.stop_b)
        self.work_row = QWidget()
        self.work_row.setLayout(prow)
        self.work_row.hide()
        right.addWidget(self.work_row)
        self.status = QLabel("", wordWrap=True)
        self.status.hide()
        right.addWidget(self.status)
        self.make_b = QPushButton(theme.icon("wand-sparkles", "ON_ACCENT"), "  Make my video", objectName="primary")
        self.make_b.setMinimumHeight(46)
        f = self.make_b.font()
        f.setPointSizeF(f.pointSizeF() + 2)
        f.setBold(True)
        self.make_b.setFont(f)
        self.make_b.clicked.connect(self.make)
        right.addWidget(self.make_b)
        after = QHBoxLayout()
        self.save_b = QPushButton(theme.icon("save"), "Save video…")
        self.edit_b = QPushButton(theme.icon("clapperboard"), "Fine-tune in the Editor")
        self.edit_b.setToolTip("Fine-tune in the Editor")
        self.edit_b.clicked.connect(self._fine_tune)
        self.save_b.clicked.connect(self.save)
        self.open_row = QHBoxLayout()
        self.open_b = QPushButton(theme.icon("play"), "Open")
        self.folder_b = QPushButton(theme.icon("folder-open-outline"), "Show in folder")
        for b in (self.open_b, self.folder_b):
            b.setObjectName("link")
            b.hide()
            self.open_row.addWidget(b)
        self.open_row.addStretch()
        self.open_b.clicked.connect(lambda: self._open_saved(False))
        self.folder_b.clicked.connect(lambda: self._open_saved(True))
        after.addWidget(self.save_b, 1)
        after.addWidget(self.edit_b, 1)
        right.addLayout(after)
        self.each_b = QPushButton(theme.icon("layers"), "Save each enhanced…")    # (Phase 108: one file per clip)
        self.each_b.setToolTip("Save each clip enhanced")
        self.each_b.clicked.connect(self._save_each_ask)
        right.addWidget(self.each_b)
        right.addLayout(self.open_row)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(420)
        outer.addWidget(rw, 2)
        self.result: dict | None = None
        self.music = ""
        self.saved = ""
        self._stop: threading.Event | None = None
        self._busy = False
        self._preview_token = 0
        self._scenes: dict = {}                             # (Phase 130) added file -> what the player shows of it
        self._player = None
        self._again = QTimer(self, singleShot=True, interval=80)
        self._again.timeout.connect(self._repaint)          # (the window changed size: a picture of the new size)
        self.compare.resized.connect(self._again.start)
        mb = self.rows["music"].choice
        mb.clicked.connect(self._choose_music)
        self.rows["colour"].tick.toggled.connect(
            lambda _on: self.each_b.setEnabled(not self._busy and self._each_ok()))
        self.rows["colour"].tick.toggled.connect(self.rows["style"].setEnabled)   # (a look needs the colour step)
        self.rows["style"].setEnabled(self.rows["colour"].tick.isChecked())
        self.rows["style"].choice.setToolTip("Look")
        for row in self.rows.values():                      # (a changed choice: the result is out of date)
            row.tick.toggled.connect(lambda _on: self._stale())
            if isinstance(row.choice, QComboBox):
                row.choice.currentIndexChanged.connect(lambda _i: self._stale())
            if row.choice2 is not None:
                row.choice2.currentIndexChanged.connect(lambda _i: self._stale())
        self.rows["colour"].choice.setToolTip("Source curve")
        self.choose_purpose("youtube")
        self._chosen = False                                # Phase 140: nobody has picked anything yet
        self._ticking = False
        for row in self.rows.values():
            row.tick.toggled.connect(self._ticked)
        self._refresh()

    # ---- choices
    def _ticked(self, _on: bool) -> None:
        if not self._ticking:
            self._chosen = True

    def choose_purpose(self, key: str):
        self._ticking, self._chosen = True, True
        try:
            self.purposes[key].setChecked(True)
            ticks = PURPOSES[key][3]
            for k, row in self.rows.items():
                row.tick.setChecked(k in ticks)
        finally:
            self._ticking = False
        self._refresh()

    def _start_from_shape(self, f: str) -> None:
        """Phase 140: a tall clip starts as "Reel / Short", a square one keeps its shape ("Just make it look better"), a wide
        one is a "YouTube video" – until you pick something yourself."""
        def found(m) -> None:
            if not isValid(self) or self._chosen or not self.files or self.files[0] != f:
                return
            key = purpose_of(m.width, m.height)
            if not self.purposes[key].isChecked():
                self.choose_purpose(key)
                self._chosen = False                        # (still ours: another first clip may change it)
        run_in_thread(lambda: ve.probe(f), found, lambda _m: None)

    def steps(self) -> dict:
        """What is ticked, with each step's own choice."""
        out = {}
        for k, row in self.rows.items():
            if row.tick.isChecked():
                c = row.choice
                out[k] = c.currentText() if isinstance(c, QComboBox) else True
        if "colour" in out:                                 # (Phase 108: the engine's choices)
            noise, best = NOISE.get(self.rows["colour"].choice2.currentText(), ("auto", False))
            out["colour"] = {"source": SOURCES.get(out["colour"], "auto"), "noise": noise, "best": best}
        return out

    def add_files(self, files: list[str]):
        new = [f for f in files if os.path.isfile(f) and f not in self.files]
        self.files.extend(new)
        if new and self.files[0] == new[0] and not self._chosen:
            self._start_from_shape(new[0])
        if new:
            self._stop_play()
            self._shown = new[0]                            # (the one just added shows at once)
            self._stale()
        self._refresh()
        if new:
            self.when.blockSignals(True)
            self.when.setValue(300)
            self.when.blockSignals(False)
            self._preview_now()

    def remove_file(self, f: str):
        if f in self.files:
            self.files.remove(f)
            self._scenes.pop(f, None)
            self._stop_play()
            self._stale()
            if getattr(self, "_shown", "") == f:
                self._shown = self.files[0] if self.files else ""
        self._refresh()
        if self.files:
            self._preview_now()
        else:
            self._clear_preview()                           # (nothing left behind – it left a "ghost")
            self.compare_hint.hide()

    def _refresh_rows(self):
        for i in range(self.file_list.count()):
            w = self.file_list.itemAt(i).widget()
            if w is not None and hasattr(w, "path"):
                w.setProperty("shown", w.path == getattr(self, "_shown", ""))
                w.style().unpolish(w)
                w.style().polish(w)

    def _refresh(self):
        while self.file_list.count():
            it = self.file_list.takeAt(0)
            if it.widget():
                it.widget().hide()                       # (gone at once – deleteLater only frees it later)
                it.widget().deleteLater()
        for f in self.files:
            row = _FileRow(f, self.show_file)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 6, 6, 6)
            ic = QLabel()
            theme.icon_pixmap(ic, "film", theme.MUTED, size=18)
            name = QLabel(os.path.basename(f))
            x = QToolButton()
            x.setIcon(theme.icon("x"))
            x.setToolTip("Take it out")
            x.clicked.connect(lambda _c=False, ff=f: self.remove_file(ff))
            rl.addWidget(ic)
            rl.addWidget(name, 1)
            rl.addWidget(x)
            self.file_list.addWidget(row)
        self._refresh_rows()
        self.drop.label.setText("Add another video" if self.files else "Drop your video here")
        self.drop.setMinimumHeight(70 if self.files else 118)
        n = len(self.steps())
        self.make_b.setEnabled(bool(self.files))
        self.save_b.setEnabled(False)
        self.edit_b.setEnabled(bool(self.files))
        self.each_b.setEnabled(self._each_ok())
        self.summary.setText((f"{len(self.files)} video(s) · {n} step(s) ticked · everything runs on this PC, "
                              f"nothing is uploaded") if self.files else
                             "Add a video to start – everything runs on this PC, nothing is uploaded.")

    # ---- doing it
    def _stale(self):
        if self.result is not None and not self._busy:
            self._stop_play()
            self.result = None
            self.save_b.setEnabled(False)
            self.done_list.hide()
            self.compare_hint.setText("Something changed – press Make my video again to see it.")
            self.compare_hint.show()
            if self.files:
                self._preview_now()                         # (the original again, not the old result)

    def _choose_music(self):
        f, _ = QFileDialog.getOpenFileName(self, "Choose the music", "",
                                           "Music (*.mp3 *.m4a *.aac *.wav *.flac *.ogg *.opus);;All files (*)")
        if f:
            self.use_music(f)

    def use_music(self, f: str) -> None:
        """(30 Dec 2026: also a song dropped on the page)"""
        self.music = f
        self.rows["music"].choice.setText(os.path.basename(f)[:28])
        self.rows["music"].tick.setChecked(True)
        self._stale()

    def _set_busy(self, on: bool, text: str = ""):
        self._busy = on
        self.work_row.setVisible(on)
        self.status.setVisible(bool(text))
        self.status.setStyleSheet("")
        self.status.setText(text)
        self.work.end()
        if on:
            self.work.begin(text)
        self.make_b.setEnabled(not on and bool(self.files))
        self.save_b.setEnabled(not on and self.result is not None)
        self.edit_b.setEnabled(not on and bool(self.files))
        self.each_b.setEnabled(not on and self._each_ok())
        self.drop.setEnabled(not on)

    def _say(self, text, frac=None):
        ui(lambda: self.work.tell(text, frac))

    def stop_work(self):
        if self._stop is not None and self._busy:
            self._stop.set()
            self.work.end()
            self.status.setText("Stopping…")

    def make(self):
        """Make my video: the ticked steps on the videos (a worker thread), then the before / after preview."""
        if not self.files or self._busy:
            return
        steps = self.steps()
        if steps.get("music") and not self.music:
            self._choose_music()
            if not self.music:
                steps.pop("music")
        purpose = next(k for k, c in self.purposes.items() if c.isChecked())
        self._stop = threading.Event()
        stop = self._stop
        self._stop_play()
        self.result = None
        self.saved = ""
        self.open_b.hide()
        self.folder_b.hide()
        self.prog.setValue(0)
        self._set_busy(True, "Starting…")
        files, music = list(self.files), self.music

        def job():
            return vquick.build(files, purpose, steps, {"music": music}, self._say, stop)

        def done(r):
            if stop.is_set():                                 # (stopped in its last moment: not used)
                failed("Stopped")
                return
            self.result = r
            self._set_busy(False)
            lines = "".join(f"<li>{x}</li>" for x in r["report"])
            notes = "".join(f"<li style='color:{theme.WARN}'>{x}</li>" for x in r["notes"])
            self.done_list.setText(f"<b>Done:</b><ul style='margin:2px 0 0 -18px'>{lines}{notes}</ul>")
            self.done_list.show()
            self.compare_hint.hide()                      # (the line and the slider explain themselves)
            self.when.blockSignals(True)
            self.when.setValue(300)
            self.when.blockSignals(False)
            self.when_box.show()
            self._preview_now()
            self.save_b.setEnabled(True)
            if self.isVisible():
                self.compare.setFocus()                    # (Space plays it – not a button that is next to it)

        def failed(msg):
            self._set_busy(False)
            if "Stopped" in msg or stop.is_set():
                self.status.setText("Stopped – nothing was changed.")
            else:
                from .. import explain
                self.status.setStyleSheet(f"color:{theme.ERR};")
                self.status.setText(explain.plain(msg))
            self.status.show()
        run_in_thread(job, done, failed)

    # ---- the preview (Phase 88: the original shows as soon as it is added; Play; nothing left behind)
    def show_file(self, f: str):
        """Which added video the preview shows before Make (a click on its row)."""
        if f in self.files:
            if f != getattr(self, "_shown", "") and self.result is None:
                self._stop_play()
            self._shown = f
            self._refresh_rows()
            if self.result is None:
                self._preview_now()

    @property
    def player(self):
        """The player (Phase 130) – made when the first video is shown."""
        if self._player is None:
            from .quick_player import QuickPlayer
            self._player = QuickPlayer(self.compare.sizes_for, self)
            self._player.shown.connect(self._show_pictures)
            self._player.position.connect(self._follow)
            self._player.playing_changed.connect(self._play_changed)
            self._player.said.connect(self.compare.set_note)
        return self._player

    def toggle_play(self):
        """Play / Pause – from the slider's place, or from the start when it is at the end."""
        self._playing = not self._playing
        self.play_b.setIcon(theme.icon("pause" if self._playing else "play"))
        if self._player is None or self._player.scene is None or self._player.scene is not self._wanted_scene():
            return                                          # (still being opened: it starts when it is there)
        if not self._playing:
            self._player.play(False)
            return
        if self.when.value() >= 990:
            self._set_slider(0)
        if self.when.value() != self._at(self._player.pos()):
            self._player.seek(self._moment())
        self._player.play(True)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Space and self.when_box.isVisible():
            if not e.isAutoRepeat():
                self.toggle_play()
            return
        super().keyPressEvent(e)

    def hideEvent(self, e):
        self._stop_play()                                   # (another page: nothing goes on being heard)
        super().hideEvent(e)

    def closeEvent(self, e):
        self.shutdown()
        super().closeEvent(e)

    def shutdown(self):
        """The app closes: the painters, their files and the sound."""
        self._preview_token += 1
        self._again.stop()
        if self._player is not None:
            self._player.shutdown()

    def _stop_play(self):
        if self._playing:
            self._playing = False
            self.play_b.setIcon(theme.icon("play"))
        if self._player is not None and self._player.playing():
            self._player.play(False)

    def _play_changed(self, on: bool):
        """The player started or stopped by itself (the end of the video)."""
        if on != self._playing:
            self._playing = on
            self.play_b.setIcon(theme.icon("pause" if on else "play"))

    def _set_slider(self, v: int):
        self.when.blockSignals(True)
        self.when.setValue(v)
        self.when.blockSignals(False)

    def _at(self, t: float) -> int:
        """A moment as the slider's value."""
        d = self._player.duration() if self._player is not None else 0.0
        return max(0, min(1000, round(1000 * t / d))) if d > 0 else 0

    def _moment(self) -> float:
        return self._player.duration() * self.when.value() / 1000.0

    def _follow(self, t: float):
        if not self.when.isSliderDown():
            self._set_slider(self._at(t))

    def _scrub(self, on: bool):
        """The slider held: its pictures come quickly; let go: the picture there, at its best."""
        if self._player is None:
            return
        self._player.scrubbing = on
        if not on:
            self._preview_now()

    def _repaint(self):
        if self._player is not None and self._player.scene is not None and not self._player.playing():
            self._player.request(self._player.last_time(), force=True)

    def _show_pictures(self, before, after):
        if before is None and after is None:
            self._stop_play()
            self.compare_hint.setText("This video can't be shown.")
            self.compare_hint.show()
        self.compare.set_images(before, after)

    def _clear_preview(self):
        self._preview_token += 1
        self._stop_play()
        if self._player is not None:
            self._player.close_scene()
        self.compare.set_note("")
        self.compare.set_images(None, None)
        self.when_box.hide()

    def _wanted_scene(self):
        """What the preview should show now: the result – or, before Make my video, the chosen file as it is (None:
        that file hasn't been looked at yet)."""
        if self.result is not None:
            if "scene" not in self.result:
                from .quick_player import Scene
                self.result["scene"] = Scene.of_result(self.result["project"])
            return self.result["scene"]
        return self._scenes.get(getattr(self, "_shown", ""))

    def _preview_original(self):
        """Before Make: the added video itself (looked at once, in a worker)."""
        f = getattr(self, "_shown", "")
        if not f or f not in self.files:
            self._clear_preview()
            return
        if f in self._scenes:
            self._open(self._scenes[f])
            return
        self._preview_token += 1
        token = self._preview_token

        def job():
            from .quick_player import Scene
            return Scene.of_file(ve.probe(f))

        def done(scene):
            self._scenes[f] = scene
            if token == self._preview_token and self.result is None and f in self.files:
                self._open(scene)

        def failed(msg):
            if token == self._preview_token:
                self._clear_preview()
                self.compare_hint.setText(f"This video can't be shown: {msg}")
                self.compare_hint.show()
        run_in_thread(job, done, failed)

    def _open(self, scene):
        """The slider's moment of this – opened in the player when it shows something else."""
        self._preview_token += 1
        pl = self.player
        if pl.scene is scene:
            pl.seek(self._moment())
            return
        play = self._playing                                # (Play was pressed while it was being opened)
        pl.open(scene, scene.project.duration() * self.when.value() / 1000.0)
        self.when_box.show()
        if play:
            self._playing = True
            self.play_b.setIcon(theme.icon("pause"))
            pl.play(True)

    def _preview_now(self):
        """The slider's moment: the result with the original beside it, or the added video."""
        if self.result is not None:
            self._open(self._wanted_scene())
        else:
            self._preview_original()

    def save(self):
        r = self.result
        if r is None or self._busy:
            return
        first = self.files[0]
        base = os.path.splitext(os.path.basename(first))[0]
        start = os.path.join(os.path.dirname(first), f"{base} (quick edit).mp4")
        out, _ = QFileDialog.getSaveFileName(self, "Save video", start, "MP4 video (*.mp4)")
        if not out:
            return
        if not out.lower().endswith(".mp4"):
            out += ".mp4"
        if any(os.path.normcase(os.path.abspath(out)) == os.path.normcase(os.path.abspath(f)) for f in self.files):
            QMessageBox.warning(self, "Save video", "Choose another name – this would write over your original.")
            return
        self._stop = threading.Event()
        stop = self._stop
        self.prog.setValue(0)
        self._set_busy(True, f"Saving {os.path.basename(out)}" +
                       (" – step 1 of 2: measuring the loudness…" if r.get("loudness") is not None else "…"))
        p = r["project"].copy()

        def step(n):
            if n == 2 and r.get("loudness") is not None:
                ui(lambda: self.work.on and self.work.begin(f"Saving {os.path.basename(out)} – step 2 of 2…"))

        def job():
            return ve.export(p, out, progress=lambda f: self._say(None, f), stop=stop, preset=r["preset"],
                             quality="good", size=None, fps=None, gpu=bool(getattr(self.s, "use_gpu", False)),
                             zone=None, loudness=r.get("loudness"), on_step=step)   # (Phase 95: the one GPU setting, everywhere)

        def done(path):
            self.saved = path
            self._set_busy(False, f"✓ Saved {os.path.basename(path)}")
            self.open_b.show()
            self.folder_b.show()
            offer = getattr(self.window(), "offer_next", None)
            if offer is not None:
                offer(path)

        def failed(msg):
            self._set_busy(False)
            from .. import explain
            self.status.setStyleSheet("" if stop.is_set() else f"color:{theme.ERR};")
            self.status.setText("Saving stopped." if stop.is_set() else f"Saving failed: {explain.plain(msg)}")
            self.status.show()
        run_in_thread(job, done, failed)

    # ---- Phase 108: every clip corrected and cleaned as its own file (nothing cut or joined)
    def _each_ok(self) -> bool:
        return bool(self.files) and self.rows["colour"].tick.isChecked()

    def _save_each_ask(self):
        if not self._each_ok() or self._busy:
            return
        folder = QFileDialog.getExistingDirectory(self, "Save each enhanced – choose a folder",
                                                  os.path.dirname(self.files[0]))
        if folder:
            self.save_each(folder)

    def save_each(self, folder: str):
        """Each added video through the enhancement engine (udp/venhance.py) into `folder` as "<name> (enhanced).mp4"
        – " (enhanced 2)" and on when that exists: nothing is written over, never the original. A worker thread,
        with the busy bar and Stop; a clip that fails is said and the next goes on."""
        if not self._each_ok() or self._busy:
            return
        from .. import venhance
        steps = self.steps()
        opts = vquick.enhance_opts(steps.get("colour"), steps.get("style"))
        files = list(self.files)
        self._stop = threading.Event()
        stop = self._stop
        self._stop_play()
        self.prog.setValue(0)
        self.open_b.hide()
        self.folder_b.hide()
        self._set_busy(True, "Starting…")

        def free_name(base: str) -> str:
            k = 1
            while True:
                out = os.path.join(folder, f"{base} (enhanced{'' if k == 1 else f' {k}'}).mp4")
                if not os.path.exists(out) and not os.path.exists(out + ".part.mp4"):
                    return out
                k += 1

        def job():
            lines, last = [], ""
            n = len(files)
            for i, f in enumerate(files):
                if stop.is_set():
                    break
                name = os.path.basename(f)
                self._say(f"Enhancing {name} ({i + 1} of {n})…", i / n)
                try:
                    an = venhance.analyse_cached(f, stop)
                    pl = venhance.plan(an, opts)
                    out = free_name(os.path.splitext(name)[0])
                    r = venhance.enhance(f, out, pl, progress=lambda x, i=i: self._say(None, (i + x) / n), stop=stop)
                except venhance.EnhanceError as e:
                    lines.append((name, str(e), False))
                    continue
                if r["skipped"]:
                    lines.append((name, "nothing needed – already looks right", True))
                else:
                    last = r["out"]
                    lines.append((name, "; ".join(r["done"]), True))
            return lines, last

        def done(res):
            lines, last = res
            self._set_busy(False, "Stopped – the clips finished before it are kept." if stop.is_set() else
                           f"✓ Saved in {os.path.basename(folder) or folder}")
            items = "".join(f"<li{'' if ok else f' style=color:{theme.WARN}'}>{n}: {t}</li>" for n, t, ok in lines)
            self.done_list.setText(f"<b>Each enhanced:</b><ul style='margin:2px 0 0 -18px'>{items}</ul>")
            self.done_list.show()
            if last:
                self.saved = last
                self.open_b.show()
                self.folder_b.show()

        def failed(msg):
            self._set_busy(False)
            from .. import explain
            self.status.setStyleSheet("" if stop.is_set() else f"color:{theme.ERR};")
            self.status.setText("Stopped – the clips finished before it are kept." if stop.is_set()
                                else explain.plain(msg))
            self.status.show()
        run_in_thread(job, done, failed)

    def _open_saved(self, folder: bool):
        from .. import system
        if self.saved and os.path.exists(self.saved):
            (system.reveal_in_folder if folder else system.open_path)(self.saved)

    def _fine_tune(self):
        """The result (or, before Make my video, just the videos) as an ordinary timeline in the Editor."""
        if self.result is not None:
            self.fine_tune.emit([self.result["project"].copy()])
        elif self.files:
            self.fine_tune.emit(list(self.files))

