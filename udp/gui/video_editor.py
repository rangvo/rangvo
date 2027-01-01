"""Video & Audio → Editor (Phase 36): a multi-track video editor in the manner of Kdenlive (the Reference folder).

Project bin (your files) · monitor (the timeline playing: the compositor's picture with handles to move, resize and
turn the selected clip – Phase 53 – and mpv's sound) · clip / project properties (the Motion inspector: position,
scale, rotation, opacity, crop, keyframes) · the timeline (video tracks above audio tracks: move, trim, cut, ripple
delete, snapping, zoom, a zone to export; keyframes as small diamonds on the clips) · export.
The edits themselves live in udp/vedit.py; every change is made on a copy of the project and taken only when it
worked, so Undo / Redo are whole snapshots."""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QMimeData, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QShortcut, QColor, QFont, QIcon, QImage, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF)
from PySide6.QtWidgets import (QAbstractItemView, QAbstractScrollArea, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox, QSplitter, QStackedWidget, QTabWidget,
                               QToolButton, QVBoxLayout, QWidget)

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from .steps import Stepwise
from .. import mpv_setup, paths, vhelper
from .. import vaudio
from .. import vcache
from .. import vcomp
from .. import vedit as ve
from .. import vauto, vcaptions, vexchange, vgrade, vkeep, vsmart, vtake, vtemplates, vtitles
from ..config import Settings
from . import sound_out, sound_studio as ss
from . import drops, ready, theme
from .bridge import init_ui_relay, run_in_thread, ui

log = logging.getLogger(__name__)
MIME = "application/x-udp-media"
MIME_TRANS = "application/x-udp-transition"      # (Phase 54: from the Transitions list)
MIME_GEN = "application/x-udp-generator"         # (Phase 54: from the Titles list)
PROJECT_FILTER = "Video projects (*.udpvideo);;All files (*)"
MEDIA_FILTER = ("Video, sound and pictures (" + " ".join(f"*{e}" for e in sorted(ve.VIDEO_EXTS | ve.AUDIO_EXTS | ve.IMAGE_EXTS |
                                                                                  {".gif"} | vtake.TO_PICTURE)) + ");;All files (*)")
SIZES = [("1920 × 1080 (Full HD)", 1920, 1080), ("1280 × 720 (HD)", 1280, 720), ("3840 × 2160 (4K)", 3840, 2160),
         ("1080 × 1920 (vertical – Reels, Shorts)", 1080, 1920), ("1080 × 1080 (square)", 1080, 1080),
         ("854 × 480", 854, 480)]
RATES = [23.976, 24, 25, 29.97, 30, 50, 59.94, 60]
SCOPES = {"clip": "Clip", "group": "Group", "film": "Whole film"}      # what the colour controls change
LOW_SCREEN = 760       # px the Editor is high: below this the colour controls under the picture show one part at a time
CLIP_COLOURS = {"video": QColor(59, 91, 140), "image": QColor(110, 74, 140), "audio": QColor(44, 110, 80),
                "title": QColor(150, 96, 40), "shape": QColor(128, 110, 46), "color": QColor(92, 92, 104),
                "adjust": QColor(96, 74, 150)}


def cache_dir() -> str:
    d = paths.data_dir() / "video_editor"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


# ====================================================================== the monitor
class Canvas(QWidget):
    """The compositor's picture (Phase 53), with the selected clip's outline and handles on it: drag inside to
    move it, a corner to resize, the round knob to turn it (Shift: straight lines / 15° steps; it snaps to the
    centre lines). Clicking a picture in the monitor selects its clip."""

    def __init__(self, monitor):
        super().__init__(monitor)
        self.mon = monitor
        self.img: QImage | None = None
        self.img_before: QImage | None = None      # (Phase 90: the left half of a before / after split)
        self.pair: list | None = None              # (Phase 137) trimming: [picture, picture, words, words]
        self.guides = False
        self.drag: dict | None = None
        self.snap_lines = (False, False)
        self.setMouseTracking(True)
        self.setMinimumSize(320, 180)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent)

    # ---- where the frame is
    def frame_rect(self) -> QRectF:
        p = self.mon.view_project()
        pw, ph = (p.width, p.height) if p is not None else (16, 9)
        r = QRectF(self.rect()).adjusted(6, 6, -6, -6)
        k = min(r.width() / pw, r.height() / ph)
        w, h = pw * k, ph * k
        return QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h)

    def _k(self) -> float:
        p = self.mon.view_project()
        return self.frame_rect().width() / max(1, p.width if p is not None else 16)

    def to_view(self, x: float, y: float) -> QPointF:
        fr = self.frame_rect()
        k = self._k()
        return QPointF(fr.left() + x * k, fr.top() + y * k)

    def to_project(self, pt: QPointF) -> tuple[float, float]:
        fr = self.frame_rect()
        k = self._k()
        return (pt.x() - fr.left()) / k, (pt.y() - fr.top()) / k

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.mon.resized()

    # ---- the selected clip
    def current_layer(self):
        p = self.mon.view_project()
        cid = "" if self.mon.bare else self.mon.selected           # (30 Dec 2026: on the whole screen only the picture)
        if p is None or not cid:
            return None
        t = self.mon.frame_t
        for c in p.layers_at(t):
            if c.id == cid:
                return p.layer(c, t)
        return None

    def _handles(self, L) -> dict:
        pts = [self.to_view(x, y) for x, y in L.corners()]
        top = QPointF((pts[0].x() + pts[1].x()) / 2, (pts[0].y() + pts[1].y()) / 2)
        c = self.to_view(L.cx, L.cy)
        d = top - c
        n = math.hypot(d.x(), d.y()) or 1.0
        knob = top + QPointF(d.x() / n * 26, d.y() / n * 26)
        return {"corners": pts, "top": top, "knob": knob, "centre": c}

    def _hit(self, pos: QPointF):
        L = self.current_layer()
        if L is None:
            return None, None
        h = self._handles(L)
        if math.hypot(pos.x() - h["knob"].x(), pos.y() - h["knob"].y()) <= 9:
            return "rotate", L
        for i, q in enumerate(h["corners"]):
            if abs(pos.x() - q.x()) <= 7 and abs(pos.y() - q.y()) <= 7:
                return f"scale{i}", L
        x, y = self.to_project(pos)
        if L.contains(x, y) and self._solid(L, x, y):
            return "move", L
        return None, L

    def _solid(self, L, x: float, y: float) -> bool:
        """Phase 88: a title or a shape is as big as the frame but mostly see-through – it is "hit" only where it is
        drawn (a small margin around its words), so a click elsewhere reaches the video under it. (Captions on top
        made every click pick a caption – the owner: "allowed to edit the caption only".)"""
        m = L.media
        if m.kind == "adjust":                             # (Phase 137: nothing to see of itself – what is under it is hit)
            return False
        if m.kind not in ("title", "shape"):
            return True
        c = L.clip
        t = self.mon.frame_t
        local = max(0.0, min(c.dur, t - c.start))
        key = (c.id, repr(sorted(c.gen.items())), round(local, 1))
        img = self._solid_cache.get(key) if hasattr(self, "_solid_cache") else None
        if img is None:
            from .. import vtitles
            w = 320
            h = max(16, int(round(w * (m.height or 1080) / max(1, m.width or 1920))))
            try:
                img = vtitles.render(m.kind, c.gen, w, h, local, c.dur)
            except Exception:  # noqa: BLE001 – can't tell: treat it as hit, as before
                return True
            self._solid_cache = {key: img}
        u, v = L.local(x, y)
        cx, cy = int(u * img.width()), int(v * img.height())
        r = max(2, img.width() // 40)                      # (about 2.5 % of the width around the click)
        for yy in range(max(0, cy - r), min(img.height(), cy + r + 1), 2):
            for xx in range(max(0, cx - r), min(img.width(), cx + r + 1), 2):
                if img.pixelColor(xx, yy).alpha() > 40:
                    return True
        return False

    # ---- painting
    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(11, 11, 13))
        if self.pair is not None:
            self._paint_pair(p)
            p.end()
            return
        fr = self.frame_rect()
        if self.img is not None and not self.img.isNull():
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(fr, self.img)
        else:
            p.fillRect(fr, Qt.black)
        b = self.img_before
        if self.mon.split is not None and b is not None and not b.isNull():   # (Phase 90: before | after)
            half = QRectF(fr.left(), fr.top(), fr.width() / 2, fr.height())
            p.drawImage(half, b, QRectF(0, 0, b.width() / 2, b.height()))
            p.setPen(QPen(QColor(255, 255, 255, 220), 2))
            p.drawLine(QPointF(fr.center().x(), fr.top()), QPointF(fr.center().x(), fr.bottom()))
            f = p.font()
            f.setBold(True)
            p.setFont(f)
            for text, x, align in (("Before", fr.left() + 10, Qt.AlignLeft),
                                   ("After", fr.center().x() + 10, Qt.AlignLeft)):
                r = QRectF(x, fr.top() + 8, 90, 22)
                p.fillRect(QRectF(r.left() - 4, r.top(), p.fontMetrics().horizontalAdvance(text) + 8, 22),
                           QColor(0, 0, 0, 140))
                p.setPen(QColor(255, 255, 255))
                p.drawText(r, align | Qt.AlignVCenter, text)
        pr = self.mon.view_project()
        if (self.guides or getattr(self, "caption_room", False)) and pr is not None and vcaptions.tall(pr.width, pr.height):
            # 30 Dec 2026: where Reels, Shorts and TikTok lay their own words and buttons over a tall video
            s = vcaptions.SAFE
            free = QRectF(fr.left() + fr.width() * s["left"], fr.top() + fr.height() * s["top"],
                          fr.width() * (1 - s["left"] - s["right"]), fr.height() * (1 - s["top"] - s["bottom"]))
            shade = QPainterPath()
            shade.addRect(fr)
            hole = QPainterPath()
            hole.addRect(free)
            p.fillPath(shade.subtracted(hole), QColor(0, 0, 0, 70))
            p.setPen(QPen(QColor(255, 255, 255, 120), 1, Qt.DashLine))
            p.drawRect(free)
            x = fr.right() - fr.width() * s["buttons"]
            p.drawLine(QPointF(x, free.top()), QPointF(x, free.bottom()))
        elif self.guides:
            p.setPen(QPen(QColor(255, 255, 255, 70), 1, Qt.DashLine))
            for f in (0.9, 0.8):                            # action safe, title safe
                p.drawRect(QRectF(fr.center().x() - fr.width() * f / 2, fr.center().y() - fr.height() * f / 2,
                                  fr.width() * f, fr.height() * f))
            p.drawLine(QPointF(fr.center().x(), fr.top()), QPointF(fr.center().x(), fr.bottom()))
            p.drawLine(QPointF(fr.left(), fr.center().y()), QPointF(fr.right(), fr.center().y()))
        if self.drag is not None:
            p.setPen(QPen(QColor(255, 80, 200), 1))
            if self.snap_lines[0]:
                p.drawLine(QPointF(fr.center().x(), fr.top()), QPointF(fr.center().x(), fr.bottom()))
            if self.snap_lines[1]:
                p.drawLine(QPointF(fr.left(), fr.center().y()), QPointF(fr.right(), fr.center().y()))
        L = self.current_layer()
        if L is not None:
            h = self._handles(L)
            acc = QColor(theme.ACCENT)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(QPen(acc, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(QPolygonF(h["corners"]))
            p.drawLine(h["top"], h["knob"])
            p.setBrush(QColor(255, 255, 255))
            for q in h["corners"]:
                p.drawRect(QRectF(q.x() - 4, q.y() - 4, 8, 8))
            p.drawEllipse(h["knob"], 5, 5)
            c = h["centre"]
            p.drawLine(c - QPointF(5, 0), c + QPointF(5, 0))
            p.drawLine(c - QPointF(0, 5), c + QPointF(0, 5))
        p.end()

    def pair_rects(self) -> tuple[QRectF, QRectF]:
        """Where the two pictures of a trim go: side by side, as big as they fit."""
        pr = self.mon.view_project()
        ratio = pr.width / max(1, pr.height) if pr is not None else 16 / 9
        r = QRectF(self.rect()).adjusted(6, 6, -6, -28)
        w = min((r.width() - 6) / 2, r.height() * ratio)
        h = w / ratio
        y = r.center().y() - h / 2
        return QRectF(r.center().x() - 3 - w, y, w, h), QRectF(r.center().x() + 3, y, w, h)

    def _paint_pair(self, p: QPainter):
        a, b, la, lb = self.pair
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        for r, img, text in zip(self.pair_rects(), (a, b), (la, lb)):
            if img is not None and not img.isNull():
                p.drawImage(r, img)
            else:
                p.fillRect(r, Qt.black)
            p.setPen(QColor(235, 235, 240))
            p.drawText(QRectF(r.left(), r.bottom() + 3, r.width(), 20), Qt.AlignCenter, text)

    # ---- dragging
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)
        pos = e.position()
        if self.pipette is not None:                          # (30 Dec 2026: "Pick" – this click takes a colour)
            rgb = self.colour_at(pos)
            if rgb is not None:
                self.pipette(rgb)
            return
        kind, L = self._hit(pos)
        p = self.mon.view_project()
        if kind in (None, "move") and p is not None:          # (Phase 88: the topmost thing drawn there wins –
            x, y = self.to_project(pos)                       #  a caption's words over the video, the video
            for c in reversed(p.layers_at(self.mon.frame_t)):  #  where no words are)
                lay = p.layer(c, self.mon.frame_t)
                if lay.contains(x, y) and self._solid(lay, x, y):
                    if L is None or c.id != L.clip.id:
                        kind, L = None, None
                    break
        if kind is None and p is not None:                    # a click on another picture selects its clip
            x, y = self.to_project(pos)
            for c in reversed(p.layers_at(self.mon.frame_t)):
                lay = p.layer(c, self.mon.frame_t)
                if lay.contains(x, y) and self._solid(lay, x, y):
                    self.mon.picked.emit(c.id)
                    self.mon.selected = c.id
                    kind, L = "move", lay
                    break
        if kind is None or L is None or p is None or p.track(L.clip.track).locked:
            return
        c = L.clip
        t = self.mon.frame_t
        self.drag = {"kind": kind, "cid": c.id, "p0": self.to_project(pos), "L": L,
                     "base": {n: c.value(n, t) for n in ve.PROPS}, "values": {}}
        e.accept()

    pipette = None                                            # called with the colour of the next click

    def colour_at(self, pos) -> list | None:
        """The picture's colour under the mouse (0–1; the middle of 5 × 5 points – never one noisy point)."""
        fr = self.frame_rect()
        if self.img is None or self.img.isNull() or not fr.contains(pos):
            return None
        x = int((pos.x() - fr.left()) / fr.width() * self.img.width())
        y = int((pos.y() - fr.top()) / fr.height() * self.img.height())
        near = [self.img.pixelColor(max(0, min(self.img.width() - 1, x + i)), max(0, min(self.img.height() - 1, y + j)))
                for i in range(-2, 3) for j in range(-2, 3)]
        return [sorted(v)[12] for v in zip(*((c.redF(), c.greenF(), c.blueF()) for c in near))]

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self.drag is None and self.pipette is not None:
            self.setCursor(Qt.CrossCursor)
            return
        if self.drag is None:
            kind, _L = self._hit(pos)
            self.setCursor({"move": Qt.SizeAllCursor, "rotate": Qt.CrossCursor}.get(
                kind, Qt.SizeFDiagCursor if kind and kind.startswith("scale") else Qt.ArrowCursor))
            return
        d = self.drag
        p = self.mon.view_project()
        W, H = float(p.width), float(p.height)
        x, y = self.to_project(pos)
        x0, y0 = d["p0"]
        L = d["L"]
        b = d["base"]
        snap = 7 / max(1e-6, self._k())                       # 7 screen pixels, in project pixels
        self.snap_lines = (False, False)
        if d["kind"] == "move":
            dx, dy = x - x0, y - y0
            if e.modifiers() & Qt.ShiftModifier:
                if abs(dx) > abs(dy):
                    dy = 0.0
                else:
                    dx = 0.0
            cx, cy = L.cx + dx, L.cy + dy
            if abs(cx - W / 2) < snap:
                cx, self.snap_lines = W / 2, (True, self.snap_lines[1])
            if abs(cy - H / 2) < snap:
                cy, self.snap_lines = H / 2, (self.snap_lines[0], True)
            d["values"] = {"x": (cx - W / 2) / W, "y": (cy - H / 2) / H}
        elif d["kind"].startswith("scale"):
            r0 = math.hypot(x0 - L.cx, y0 - L.cy) or 1.0
            r1 = math.hypot(x - L.cx, y - L.cy)
            sc = b["scale"] * r1 / r0
            if e.modifiers() & Qt.ShiftModifier:
                sc = round(sc * 20) / 20
            d["values"] = {"scale": max(0.01, sc)}
        else:
            a0 = math.degrees(math.atan2(y0 - L.cy, x0 - L.cx))
            a1 = math.degrees(math.atan2(y - L.cy, x - L.cx))
            da = (a1 - a0 + 180) % 360 - 180
            rot = b["rotation"] + da
            if e.modifiers() & Qt.ShiftModifier:
                rot = round(rot / 15) * 15
            d["values"] = {"rotation": rot}
        self.mon.preview_values(d["cid"], d["values"])

    def mouseDoubleClickEvent(self, e):
        p = self.mon.view_project()
        if p is None:
            return
        x, y = self.to_project(e.position())
        for c in reversed(p.layers_at(self.mon.frame_t)):
            if p.layer(c, self.mon.frame_t).contains(x, y):
                self.mon.activated.emit(c.id)
                return

    def mouseReleaseEvent(self, e):
        d, self.drag = self.drag, None
        self.snap_lines = (False, False)
        if d is not None and d["values"]:
            changed = {n: v for n, v in d["values"].items() if abs(v - d["base"][n]) > 1e-6}
            if changed:
                self.mon.motion_done.emit(d["cid"], changed)
            else:
                self.mon.clear_override()
        self.update()


class Monitor(QWidget):
    """The timeline playing. With PyAV (Phase 53) the compositor paints the picture – every track layered, with
    motion – and mpv plays only the sound and keeps the time; without it, mpv plays the picture cut list in a
    native window as before (the top track only)."""
    position = Signal(float)
    picked = Signal(str)                    # a clip clicked in the picture
    activated = Signal(str)                 # a clip double-clicked in the picture (a title: edit its words)
    painted = Signal(object)                # a new picture on the monitor (the scopes follow it)
    motion_done = Signal(str, dict)         # a clip dragged on the picture: its new values
    told = Signal(str)                      # (Phase 137) something the user should know: the preview was restarted …

    def __init__(self, parent=None):
        super().__init__(parent)
        self.video = QWidget()
        self.video.setAttribute(Qt.WA_NativeWindow)
        self.video.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.video.setStyleSheet("background:black;")
        self.video.setMinimumSize(320, 180)
        self.note = QLabel("Add clips to the timeline – they play here.", alignment=Qt.AlignCenter, wordWrap=True)
        self.note.setStyleSheet("background:#000; color:#a4a4a4;")          # (Phase 141: readable on black in every skin)
        self.canvas = Canvas(self)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.note)
        self.stack.addWidget(self.video)
        self.stack.addWidget(self.canvas)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)
        self.p = None
        self.error = ""
        self._prev: ve.Preview | None = None
        self._size = (1920, 1080, 30.0)
        self._token = 0
        self._ready = False
        self._ids: dict = {}
        self._want_pos, self._want_play = 0.0, False
        from PySide6.QtGui import QGuiApplication
        self.headless = QGuiApplication.platformName() in ("offscreen", "minimal")
        # ---- the compositor
        self.comp = os.environ.get("UDP_NO_COMPOSITOR") != "1" and vcomp.available()
        self.project: ve.Project | None = None
        self.override: ve.Project | None = None
        self.selected = ""
        self.bare = False                   # (30 Dec 2026: on the whole screen – no frame and handles on the picture)
        self.frame_t = 0.0
        self.quality = 1.0                  # 1 full, 0.5 half, 0.25 quarter (of the monitor's size)
        self.rendered = 0
        self.helper: vhelper.Helper | None = None        # (Phase 137: decodes, paints and plays in its own process)
        self._rt: vhelper.Painter | vcomp.RenderThread | None = None
        self._rt_b: vhelper.Painter | vcomp.RenderThread | None = None     # (Phase 90: the "before" side of a split)
        self.dragging = False                            # (Phase 137: the playhead is being dragged)
        self._last_frame = -1
        self._sought = (0.0, 0.0)           # (when, where to) – mpv still tells the old place for a moment
        self._moved = (0.0, -1.0)           # (when the sound's clock last moved, where)
        self._even: tuple | None = None     # (when, position) – the sound's clock made even, see pos()
        self._floor = 0.0                   # where it began to play (mpv first tells a place a little before it)
        self._no_device = False             # no speakers connected the last time it was asked
        self.rate = 1.0                     # (Phase 137: J / K / L – how fast it plays, below 0 backwards)
        self._pair_rt: list = [None, None]  # (Phase 137: the painters of the two pictures of a trim)
        self._shut = False
        self.split = None                                # fn(project copy) → the before; None = no split
        self._last_req = -1.0
        self._clock: tuple | None = None    # (monotonic at start, position at start) – no mpv: a silent clock
        self._tick = QTimer(self, interval=15)
        self._tick.timeout.connect(self._on_tick)
        self._rest = QTimer(self, singleShot=True, interval=20000)
        self._rest.timeout.connect(self._let_go)
        self._resize = QTimer(self, singleShot=True, interval=60)
        self._resize.timeout.connect(lambda: self.request(self.last_time(), force=True))

    # ---- the helper process (Phase 137)
    def _help(self) -> "vhelper.Helper":
        if self.helper is None:
            ref = __import__("weakref").ref(self)

            def back(info):                                  # (a thread of the helper's)
                ui(lambda: ref() is not None and ref()._helper_back(info))
            self.helper = vhelper.Helper(back, lambda text: ui(lambda: ref() is not None and ref().told.emit(text)))
        return self.helper

    def warm(self) -> None:
        """The Editor is shown: have the helper there before the first picture is wanted."""
        if self.comp and vhelper.enabled() and not self._shut:
            self._help().start()

    def _painter(self, lane: int, done):
        return self._help().painter(lane, done) if vhelper.enabled() else vcomp.RenderThread(done)

    def _helper_back(self, info: dict) -> None:
        """The helper had ended by itself and is there again (or rests): go on at the same moment."""
        if self._shut or self.helper is None:
            return
        play = self.playing() or (self.p is not None and self._want_play and self.pos() < self.duration() - 0.1)
        t = self.pos() if info.get("where") is None else min(info["where"], self.duration())
        if info["rest"]:
            self._want_pos, self._want_play, self._clock, self._ready = t, False, None, False
            self._tick.stop()
            self.told.emit("The preview stopped – press Play to try again")
            return
        if info["action"] == "no sound" and self.p is not None:
            self._no_sound(play, t)
        if self.p is not None and isinstance(self.p, vhelper.Mpv):
            self.p.revive()
            if self._prev is not None:
                self.show_preview(self._prev, t, not play, self._size)
        self.request(t, force=True)
        if self.split is not None:
            self._request_before(t, *self.render_size())
        name = os.path.basename(info["path"])
        if info["why"]:
            self.told.emit(f"{name} can't be read" if info["action"] == "unreadable" else
                           "The preview was restarted – no sound now" if info["action"] == "no sound" else
                           "The preview was restarted")

    def _no_sound(self, play: bool, t: float) -> None:
        """The picture plays on by its own clock."""
        old, self.p = self.p, None
        mpv_setup.stop(old)
        self._ready, self._clock = True, None
        self._want_pos, self._want_play = t, play
        if play:
            self.play(True)

    def _let_go(self) -> None:
        """Not looked at for a while: the files are closed (they are opened again when needed)."""
        if self.isVisible() or self.playing():
            return
        if self.helper is not None:
            threading.Thread(target=self.helper.let_go, daemon=True).start()
        elif self._rt is not None:
            threading.Thread(target=self._rt.let_go, daemon=True).start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._rest.start()

    def showEvent(self, e):
        super().showEvent(e)
        self._rest.stop()

    def _engine(self):
        """The player for the sound – in the helper's process (Phase 137)."""
        if self.p is None and self.comp and vhelper.enabled():
            if self._help().no_sound or mpv_setup.load() is None:
                self.error = "" if self.helper.no_sound else \
                    "The preview needs the player engine (mpv) – open the Player once to download it."
                return None
            opts = dict(keep_open="yes", idle="yes", ytdl=False, osc=False, input_default_bindings=False,
                        input_vo_keyboard=False, load_unsafe_playlists=False, config=False, load_scripts=False,
                        vo="null", vid="no", force_window="no", **({"ao": "null"} if self.headless else mpv_setup.KEEP_SOUND))
            self.p = mpv_setup.track(vhelper.Mpv(self._help(), opts), self.headless)
            sound_out.follow()                               # (a speaker switched on later is heard at once)
            self.p.af = vaudio.METER_AF
            return self.p
        return self._engine_here()

    def _engine_here(self):
        if self.p is not None:
            return self.p
        mod = mpv_setup.load()
        if mod is None:
            self.error = "The preview needs the player engine (mpv) – open the Player once to download it."
            if not self.comp:
                self.note.setText(self.error)
            return None
        opts = dict(keep_open="yes", idle="yes", ytdl=False, osc=False, input_default_bindings=False,
                    input_vo_keyboard=False, hwdec="auto-safe", force_window="yes", load_unsafe_playlists=False,
                    config=False, load_scripts=False, **mpv_setup.KEEP_SOUND)     # (Phase 109: no Lua scripts – nothing here uses them)
        if self.headless:
            opts.update(vo="null", ao="null", force_window="no")
        elif self.comp:
            opts.update(vo="null", vid="no", force_window="no")     # (sound and the clock only)
        else:
            opts["wid"] = str(int(self.video.winId()))
        try:
            self.p = mpv_setup.track(mod.MPV(loglevel="error", **opts), self.headless)
            sound_out.follow()
        except Exception as e:  # noqa: BLE001
            self.error = f"The preview couldn't start: {e}"
            if not self.comp:
                self.note.setText(self.error)
            return None
        try:                                               # (Phase 57: the master meter measures what plays)
            self.p.af = vaudio.METER_AF
        except Exception:  # noqa: BLE001
            pass
        return self.p

    # ---- the sound (Phase 57)
    def meter(self) -> dict | None:
        """The master's level now (peak / RMS per side, momentary loudness) – None when nothing plays."""
        if self.p is None or not self._ready or not self.playing():
            return None
        try:
            meta = self.p._get_property("af-metadata/udpmeter")
        except Exception:  # noqa: BLE001
            return None
        return vaudio.meter_levels(meta) if isinstance(meta, dict) and meta else None

    def remix(self, prev: ve.Preview) -> bool:
        """Only the mix changed (volumes, balance, effects of tracks and the master, the clips' gain and
        keyframes): give mpv the new mix without opening the cut lists again – playback carries on."""
        if (self.p is None or not self._ready or self._prev is None or prev is None or prev.sig != self._prev.sig
                or not self._ids):
            return False
        try:
            self.p.lavfi_complex = ve.mix_filter(prev, self._ids, *self._size)
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            return False
        self._prev = prev
        return True

    # ---- the compositor's side
    def view_project(self) -> ve.Project | None:
        return self.override or self.project

    def duration(self) -> float:
        if self.project is not None:
            return self.project.duration()
        return self._prev.duration if self._prev is not None else 0.0

    def set_project(self, p: ve.Project, t: float | None = None):
        """The timeline changed (or was opened): paint it again at once, at t (the playhead) – the sound follows
        when its cut lists are written."""
        self.project = p
        if t is not None and not self.playing():
            self._want_pos = max(0.0, t)
        self.override = None
        if not self.comp:
            return
        if p.duration() <= 0:
            self.stack.setCurrentWidget(self.note)
            self.note.setText("Add clips to the timeline – they play here.")
            self.canvas.img = None
            if self.helper is not None:                      # (Phase 137: an empty timeline keeps no file open)
                threading.Thread(target=self.helper.let_go, daemon=True).start()
            return                                           # (nothing to paint: no helper is started for it)
        self.stack.setCurrentWidget(self.canvas)
        self.request(self.pos() if self.playing() else self._want_pos, force=True)

    def set_selected(self, cid: str):
        if cid != self.selected:
            self.selected = cid
            self.canvas.update()

    def preview_values(self, cid: str, values: dict):
        """While a clip is dragged on the picture: show it with these values (nothing is changed yet)."""
        if self.project is None:
            return
        q = self.project.copy()
        try:
            q.set_props([cid], values, at=self.frame_t)
        except ve.EditError:
            return
        self.override = q
        self.request(self.frame_t, force=True)
        self.canvas.update()

    def last_time(self) -> float:
        """The time last asked for (the picture on screen may still be the one before)."""
        return self._last_req if self._last_req >= 0 else self.frame_t

    def preview_with(self, fn):
        """Show the timeline with a change made by fn(project copy) – nothing is changed yet (Phase 54)."""
        if self.project is None:
            return
        q = self.project.copy()
        try:
            fn(q)
        except ve.EditError:
            return
        self.override = q
        self.request(self.frame_t, force=True)

    def clear_override(self):
        if self.override is not None:
            self.override = None
            self.request(self.frame_t, force=True)

    def render_size(self) -> tuple[int, int]:
        fr = self.canvas.frame_rect()
        dpr = self.canvas.devicePixelRatioF() or 1.0
        w, h = fr.width() * dpr * self.quality, fr.height() * dpr * self.quality
        p = self.view_project()
        if p is not None and w > p.width:
            w, h = p.width, p.height
        return max(16, int(w)), max(9, int(h))

    def request(self, t: float, force: bool = False):
        if not self.comp or self.view_project() is None:
            return
        if not force and abs(t - self._last_req) < 1e-4:
            return
        p = self.view_project()
        if not force and not self.dragging and self.playing():
            # (Phase 137) each picture once, asked for a little early: it is on the screen when its sound is heard
            k = int(math.floor((t + self._lead()) * p.fps + 1e-6))
            if k == self._last_frame:
                return
            self._last_frame = k
            t = min(k / p.fps, max(0.0, p.duration() - 0.5 / p.fps))
        else:
            self._last_frame = -1
        self._last_req = t
        if self._rt is None:
            self._rt = self._painter(0, self._painted)
            self._rt.start()
        w, h = self.render_size()
        self._rt.request(p, max(0.0, t), w, h, rough=self.dragging)
        self._request_before(t, w, h)

    # ---- trimming: two pictures (Phase 137)
    def show_pair(self, p: ve.Project, ta: float | None, tb: float | None, la: str, lb: str) -> None:
        """The last picture before a cut and the first one after it, as the trial timeline p has them (None: black)."""
        if not self.comp:
            return
        c = self.canvas
        old = c.pair or [None, None]
        c.pair = [old[0] if ta is not None else None, old[1] if tb is not None else None, la, lb]
        r = c.pair_rects()[0]
        dpr = c.devicePixelRatioF() or 1.0
        w, h = max(16, int(r.width() * dpr)), max(9, int(r.height() * dpr))
        for i, t in enumerate((ta, tb)):
            if t is None:
                continue
            if self._pair_rt[i] is None:
                self._pair_rt[i] = self._painter(2 + i, lambda img, req, i=i: ui(lambda: self._show_half(i, img)))
                self._pair_rt[i].start()
            self._pair_rt[i].request(p, max(0.0, t), w, h)
        c.update()

    def _show_half(self, i: int, img) -> None:
        if img is not None and self.canvas.pair is not None:
            self.canvas.pair[i] = img
            self.canvas.update()

    def end_pair(self) -> None:
        if self.canvas.pair is not None:
            self.canvas.pair = None
            self.canvas.update()

    # ---- J / K / L (Phase 137)
    def _set_rate(self, r: float) -> None:
        if r != self.rate:
            if self.p is not None and 0 < r <= 2 or self.p is not None and self.p.speed not in (None, 1, 1.0):
                self.p.speed = float(r) if 0 < r <= 2 else 1.0
            self.rate = float(r)

    def play_at(self, rate: float) -> None:
        """Play at this speed (below 0: backwards). Up to double speed with the sound, otherwise the picture only."""
        t = self.pos()
        if self.playing():
            self.play(False)
        if not rate or self.duration() <= 0:
            return
        if rate > 0 and t >= self.duration() - 0.05:
            t = 0.0
        if 0 < rate <= 2 and self.p is not None and self._ready:
            self._set_rate(rate)
            if abs(self.pos() - t) > 0.04:
                self.seek(t)
            self._begin()
            return
        self._set_rate(rate)
        self._want_pos = t
        self._clock = (time.monotonic(), t)
        self._tick.start()

    def _lead(self) -> float:
        """How long a picture takes from being asked for to the screen (at most 0.08 s)."""
        return min(0.08, getattr(self._rt, "took", 0.0) + 0.008) if self._clock is None else 0.0

    def drag(self, on: bool) -> None:
        """The playhead is being dragged (Phase 137): the nearest picture at once, the exact one as soon as it is found."""
        if self.dragging != on:
            self.dragging = on
            if not on:
                self.request(self.last_time(), force=True)

    def set_split(self, fn) -> None:
        """Phase 90: before | after side by side – fn(project copy) makes the "before" (None: no split)."""
        self.split = fn
        self.canvas.img_before = None
        if fn is None:
            self.canvas.update()
            return
        self.request(self.frame_t, force=True)

    def _request_before(self, t: float, w: int, h: int) -> None:
        if self.split is None or self.project is None or self.playing():
            if self.split is not None and self.playing():
                self.canvas.img_before = None              # (while it plays: the after only – half the work)
            return
        q = self.view_project().copy()
        try:
            self.split(q)
        except ve.EditError:
            return
        if self._rt_b is None:
            self._rt_b = self._painter(1, lambda img, req: ui(lambda: self._show_before(img)))
            self._rt_b.start()
        self._rt_b.request(q, max(0.0, t), w, h)

    def _show_before(self, img) -> None:
        if img is not None and self.split is not None:
            self.canvas.img_before = img
            self.canvas.update()

    def _painted(self, img, req):
        """(the painter thread) – hand the picture to the screen."""
        ui(lambda: self._show(img, req))

    def _show(self, img, req):
        if img is None:
            return
        self.canvas.img = img
        self.frame_t = req[1]
        self.rendered += 1
        self.canvas.update()
        self.painted.emit(img)

    def resized(self):
        if self.comp:
            self._resize.start()

    def reset_painter(self):
        """(Phase 58) A fresh painter – it opens the files again (another decoder, proxies or cache deleted)."""
        if self.helper is not None:
            self.helper.refresh()
        if self._rt is not None:
            self._rt.stop()
            self._rt = None
        if self.project is not None:
            self.request(self.last_time(), force=True)

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """(tests) – until the painter has nothing left to do."""
        end = time.time() + timeout
        while time.time() < end:
            if self._rt is None or self._rt.idle():
                return True
            time.sleep(0.01)
        return False

    def _on_tick(self):
        if not self.playing():
            self._tick.stop()
            self.request(self.pos())
            return
        t = self.pos()
        if self._clock is not None and (t >= self.duration() - 1e-3 if self.rate > 0 else t <= 0.0):
            self.play(False)
            t = self.duration() if t > 0 else 0.0
        self.request(t)

    # ---- mpv's side (sound, the clock; the picture too without the compositor)
    def show_preview(self, prev: ve.Preview | None, pos: float, paused: bool, size: tuple):
        """Play this cut list from `pos` (keeping play / pause). While mpv is still opening it, seeks and play /
        pause are remembered and done once it's ready."""
        self._prev, self._size = prev, size
        self._token += 1
        self._ready = False
        self._ids = {}
        self._want_pos, self._want_play = max(0.0, pos), not paused
        self._set_rate(1.0)
        self._clock = None                                 # (Phase 137: Play pressed before the sound was there started the
        #                                                    silent clock, and it was never taken back)
        if prev is None:
            self.stack.setCurrentWidget(self.note)
            self.note.setText((self.error if not self.comp else "") or "Add clips to the timeline – they play here.")
            if self.p is not None:
                try:
                    self.p.command("stop")
                except Exception:  # noqa: BLE001
                    pass
            return
        self._no_device = self.comp and not self.headless and not mpv_setup.sound_device()
        if self._no_device:                                # (Phase 137: mpv would wait for speakers that aren't there)
            old, self.p = self.p, None
            mpv_setup.stop(old)
        p = None if self._no_device else self._engine()
        if p is None:
            if self.comp:                                  # (no mpv: the picture still plays, silently)
                self.stack.setCurrentWidget(self.canvas)
                self._ready = True
                if self._want_play:
                    self.play(True)
            return
        self.stack.setCurrentWidget(self.canvas if self.comp else self.video)
        start = max(0.0, min(pos, prev.duration - 0.001))
        try:
            p.pause = True
            p.lavfi_complex = ""
            p.audio_files = [a[0] for a in prev.audio]
            p.loadfile(prev.main, "replace", start=f"{start:.3f}")
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            return
        token = self._token
        started = time.time()
        self._moved, self._even = (time.monotonic(), -1.0), None

        def wire():
            """When mpv has opened the cut lists: route the audio tracks into the mix (their ids are known now)."""
            nonlocal started
            if token != self._token or self.p is None:
                return
            if self.helper is not None and not self.helper.ready and self.helper.pr is not None:
                started = time.time()                      # (Phase 137: the helper itself is still starting)
            try:
                tl = self.p.track_list or []
                loading = self.p.time_pos is None
            except Exception:  # noqa: BLE001
                tl, loading = [], True
            want = len(prev.audio)
            ids = {t.get("external-filename"): t["id"] for t in tl if t.get("type") == "audio" and t.get("external")}
            if (loading or not tl or len(ids) < want) and time.time() - started < 6:
                QTimer.singleShot(40, wire)
                return
            try:
                self.p.lavfi_complex = ve.mix_filter(prev, ids, *self._size)
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
            self._ids = ids
            self._ready = True
            if abs(self._want_pos - start) > 1e-3:
                self.seek(self._want_pos)
            self.play(self._want_play)
        QTimer.singleShot(0, wire)

    def _get(self, name, default):
        if not mpv_setup.alive(self.p):                    # (Phase 109: never a stopped player)
            return default
        try:
            v = getattr(self.p, name.replace("-", "_"))
            return default if v is None else v
        except Exception:  # noqa: BLE001
            return default

    def _raw_pos(self) -> float:
        if self._clock is not None:
            return max(0.0, min(self.duration(), self._clock[1] + self.rate * (time.monotonic() - self._clock[0])))
        if not self._ready or self.p is None:
            return self._want_pos
        return float(self._get("time-pos", self._want_pos) or 0.0)

    def pos(self) -> float:
        """Where it is now. Playing only sound, mpv tells its place about 11 times a second (measured) – pictures that
        followed that would step: between two of its answers the time runs on by itself, gently held to mpv's (Phase
        130 in Quick edit, 137 here)."""
        t = self._raw_pos()
        if self._clock is not None or not self._ready or self.p is None:
            return t
        now = time.monotonic()
        when, to = self._sought
        if abs(t - to) > 0.3 + (now - when) * abs(self.rate) and now - when < 0.3:           # (a jump not done yet)
            self._even = None
            return to
        if not self.playing():                               # (paused, mpv tells a place ~0.15 s before where it was put;
            self._even = None                                #  at the end it pauses by itself)
            return t if self._want_play else self._want_pos
        if t != self._moved[1]:                              # (a new answer)
            self._moved = (now, t)
            said = getattr(self.p, "_news", None) if isinstance(self.p, vhelper.Mpv) else None
            late = max(0.0, min(0.2, now - said[0])) if said and said[0] and said[1] == t else 0.0
            here = t + late * self.rate
            guess = self._even[1] + (now - self._even[0]) * self.rate if self._even else here
            self._even = (now, here if abs(here - guess) > 0.15 else guess + 0.1 * (here - guess))
        if self._even is None:
            return max(t, self._floor)
        t = min(self._even[1] + (now - self._even[0]) * self.rate, t + 0.3 * self.rate, self.duration())
        return max(t, self._floor)                           # (the sound takes ~0.1 s to be heard: the picture waits)

    def playing(self) -> bool:
        if self._clock is not None:
            return True
        if self.p is None or self._prev is None:
            return False
        if not self._ready:
            return self._want_play
        return not bool(self._get("pause", True))

    def play(self, on: bool):
        if on and self.helper is not None and self.helper.resting:      # (Phase 137: one more try)
            self._want_play = True
            self.helper.wake()
            return
        if on and self._no_device and self._prev is not None and mpv_setup.sound_device():   # (plugged in since)
            self.show_preview(self._prev, self.pos(), False, self._size)
            return
        if self.p is not None and self._clock is not None:  # (Phase 137: J / L ran the picture by its own clock)
            self._want_pos, self._clock = self.pos(), None
            self._set_rate(1.0)
            self.seek(self._want_pos)
            if not on:
                self.request(self._want_pos, force=True)
                return
        if self.comp and self.p is None:                    # the silent clock
            if on and self.duration() > 0:
                start = self.pos()
                if start >= self.duration() - 0.05:
                    start = 0.0
                self._clock = (time.monotonic(), start)
                self._tick.start()
            elif not on and self._clock is not None:
                self._want_pos = self.pos()
                self._clock = None
                self.rate = 1.0
            return
        if self.p is None or self._prev is None:
            return
        if not on and self._ready:
            self._want_pos = self.pos()
        if not on and self.rate != 1.0:
            t = self._want_pos
            self.p.pause = True
            self._set_rate(1.0)
            self.seek(t)
        elif on:
            self._set_rate(1.0)
        self._begin(on)

    def _begin(self, on: bool = True):
        self._floor = self._want_pos if on and self._ready else 0.0
        self._want_play = on
        self._moved, self._even = (time.monotonic(), -1.0), None
        if on and self.comp:
            self._tick.start()
        if not self._ready:
            return
        try:
            if on and self.pos() >= self._prev.duration - 0.05:
                self.seek(0)
            self.p.pause = not on
        except Exception:  # noqa: BLE001
            pass

    def seek(self, t: float):
        dur = self.duration()
        if dur <= 0:
            return
        self._want_pos = max(0.0, min(t, dur - 0.001))
        self._sought = (time.monotonic(), self._want_pos)
        self._floor = 0.0
        self._moved, self._even = (time.monotonic(), -1.0), None
        if self.helper is not None and self.helper.resting:
            self.helper.wake()
        if self._clock is not None:
            self._clock = (time.monotonic(), self._want_pos)
        if self.p is not None and self._ready and self._prev is not None:
            try:
                self.p.seek(self._want_pos, "absolute", "exact")
            except Exception:  # noqa: BLE001
                pass
        self.request(self._want_pos)

    def shutdown(self):
        self._tick.stop()
        for rt in self._pair_rt:
            if rt is not None:
                rt.stop()
        self._pair_rt = [None, None]
        if self._rt is not None:
            self._rt.stop()
            self._rt = None
        if self._rt_b is not None:
            self._rt_b.stop()
            self._rt_b = None
        p, self.p = self.p, None                            # (Phase 109: let go first, then stop it)
        mpv_setup.stop(p)
        self._shut = True
        h, self.helper = self.helper, None
        if h is not None:
            h.close()


# ====================================================================== the project bin
class Squeeze(QWidget):
    """A bar of buttons that never makes the window wider (Phase 86 – the editor fits a 1366 laptop screen): when
    there isn't room for the words, the buttons show their icons only (the tooltips keep the names) and `compact`
    is told (e.g. the time display drops the total)."""

    def __init__(self, layout, buttons=(), compact=None, parent=None):
        super().__init__(parent)
        self.setLayout(layout)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.buttons = list(buttons)
        self.on_compact = compact
        self.compact = False
        self._full_w = 0

    def _measure(self) -> int:
        if not self.compact:
            self._full_w = self.layout().sizeHint().width()
        return self._full_w

    def resizeEvent(self, e):
        super().resizeEvent(e)
        full = self._measure() or self.layout().sizeHint().width()
        want = self.width() < full
        if want != self.compact:
            self.compact = want
            for b in self.buttons:
                b.setToolButtonStyle(Qt.ToolButtonIconOnly if want else Qt.ToolButtonTextBesideIcon)
            if self.on_compact:
                self.on_compact(want)


class MediaBin(QListWidget):
    """Your files in this project. Drag one onto a track, or double-click to put it at the playhead."""
    files_dropped = Signal(list)

    def __init__(self, editor):
        super().__init__()
        self.ed = editor
        self.setIconSize(QSize(96, 54))
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setWordWrap(True)
        self.setSpacing(2)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)       # (Phase 142: names are shortened instead)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.oldSize().width() != e.size().width():                    # (names follow the panel's width)
            for i in range(self.count()):
                m = self.ed.project.media.get(self.item(i).data(Qt.UserRole))
                if m is not None:
                    self.item(i).setText(self.ed._bin_words(m))

    def mimeData(self, items):
        md = QMimeData()
        md.setData(MIME, ",".join(i.data(Qt.UserRole) for i in items).encode())
        return md

    def mimeTypes(self):
        return [MIME, "text/uri-list"]

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragMoveEvent(e)

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            self.files_dropped.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])
            e.acceptProposedAction()
        else:
            e.ignore()


class EffectList(QListWidget):
    """Transitions or titles to drag onto the timeline (Phase 54) – or double-click to use at the playhead."""

    def __init__(self, mime: str, items: list[tuple[str, str, str]]):
        super().__init__()
        self.mime = mime
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setIconSize(QSize(22, 22))
        self.setSpacing(1)
        for key, label, icon in items:
            it = QListWidgetItem(theme.icon(icon), label)
            it.setData(Qt.UserRole, key)
            self.addItem(it)

    def mimeData(self, items):
        md = QMimeData()
        md.setData(self.mime, (items[0].data(Qt.UserRole) if items else "").encode())
        return md

    def mimeTypes(self):
        return [self.mime]


TRANS_ICONS = {"dissolve": "blur", "dip_black": "circle-half-full", "dip_white": "circle-outline",
               "wipe": "arrow-left-bold-box-outline", "push": "arrow-collapse-left", "cover": "layers-outline",
               "iris": "circle-double", "clock": "clock-outline", "zoom": "magnify-expand", "blinds": "view-week-outline"}
GEN_ICONS = {"title": "format-text", "shape": "shape-outline", "color": "palette-outline", "adjust": "tune-vertical"}


class ColourButton(QPushButton):
    """A colour: a round chip of it and its code (#ffffff) – click to choose.

    Phase 84: the look is set for this button only (`ColourButton { … }`). It was a bare "background: …", which Qt
    applies to the button *and everything inside it* – the colour window opened from the button was its child, so
    after a black colour the whole window turned black. The window now belongs to the main window, and a white
    colour no longer looks like an empty box (the chip has a ring, the code is written)."""
    chosen = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.colour = "#ffffff"
        self.setFixedHeight(26)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click to choose the colour")
        self.setStyleSheet("ColourButton { text-align: left; padding-left: 8px; }")
        self.clicked.connect(self._pick)
        self.set_colour(self.colour)

    def set_colour(self, c: str):
        self.colour = QColor(c).name() if c and QColor(c).isValid() else "#000000"
        pm = QPixmap(32, 32)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.transparent)
        pa = QPainter(pm)
        pa.setRenderHint(QPainter.Antialiasing)
        pa.setPen(QPen(QColor(theme.BORDER or "#d0d5dd"), 1.2))
        pa.setBrush(QColor(self.colour))
        pa.drawEllipse(QRectF(1, 1, 14, 14))
        pa.end()
        self.setIcon(QIcon(pm))
        self.setIconSize(QSize(16, 16))
        self.setText(self.colour)

    def _pick(self):
        from PySide6.QtWidgets import QColorDialog
        c = QColorDialog.getColor(QColor(self.colour), self.window(), "Colour")
        if c.isValid():
            self.set_colour(c.name())
            self.chosen.emit(c.name())


class ColourWheel(QWidget):
    """A colour wheel (lift / gamma / gain): drag the dot towards a colour to push the picture that way; double-click
    to put it back in the middle (Phase 55). changed(list) – the push [r, g, b] while dragging; done – let go."""
    changed = Signal(list)
    done = Signal(list)

    def __init__(self, title: str, scale: float, parent=None):
        super().__init__(parent)
        self.title, self.scale = title, scale
        self.push = [0.0, 0.0, 0.0]
        self.setFixedSize(84, 100)
        self.setToolTip(title)
        self._drag = False

    def set_push(self, rgb):
        self.push = [float(v) for v in rgb]
        self.update()

    def _centre(self):
        return QPointF(42, 42), 36.0

    def paintEvent(self, _e):
        from PySide6.QtGui import QConicalGradient, QRadialGradient
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        c, r = self._centre()
        cg = QConicalGradient(c, 0)
        for i, col in enumerate(("#ff3030", "#ffff30", "#30ff30", "#30ffff", "#3030ff", "#ff30ff", "#ff3030")):
            cg.setColorAt(i / 6, QColor(col))
        p.setPen(Qt.NoPen)
        p.setBrush(cg)
        p.drawEllipse(c, r, r)
        rg = QRadialGradient(c, r)
        rg.setColorAt(0, QColor(70, 70, 70, 255))
        rg.setColorAt(1, QColor(70, 70, 70, 60))
        p.setBrush(rg)
        p.drawEllipse(c, r, r)
        ang, st = vgrade.angle_strength(self.push)
        st = min(1.0, st / self.scale)
        a = math.radians(-ang)                           # (screen y goes down)
        dot = QPointF(c.x() + math.cos(a) * st * r, c.y() + math.sin(a) * st * r)
        p.setPen(QPen(QColor(255, 255, 255), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(dot, 5, 5)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(0, 84, 84, 16), Qt.AlignCenter, self.title)
        p.end()

    def _at(self, pos):
        c, r = self._centre()
        dx, dy = pos.x() - c.x(), pos.y() - c.y()
        st = min(1.0, math.hypot(dx, dy) / r)
        ang = -math.degrees(math.atan2(dy, dx))
        return vgrade.push_from(ang, st * self.scale)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = True
            self.push = self._at(e.position())
            self.update()
            self.changed.emit(self.push)

    def mouseMoveEvent(self, e):
        if self._drag:
            self.push = self._at(e.position())
            self.update()
            self.changed.emit(self.push)

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = False
            self.done.emit(self.push)

    def mouseDoubleClickEvent(self, e):
        self.push = [0.0, 0.0, 0.0]
        self.update()
        self.done.emit(self.push)


class CurveEditor(QWidget):
    """Curves (Phase 55): drag a point; click on the line to add one; right-click or double-click a point to take it
    away (the two ends stay). changed(points) while dragging, done(points) when let go."""
    changed = Signal(list)
    done = Signal(list)
    COLOURS = {"m": "#dddddd", "r": "#ff5050", "g": "#50e050", "b": "#5a8cff"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.channel = "m"
        self.points = [[0.0, 0.0], [1.0, 1.0]]
        self.others: dict = {}
        self._drag = -1
        self.setMinimumSize(150, 150)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(190)

    def set_curves(self, curves: dict, channel: str):
        self.channel = channel
        self.others = {k: v for k, v in (curves or {}).items() if k != channel and v}
        self.points = [list(p) for p in (curves or {}).get(channel) or [[0.0, 0.0], [1.0, 1.0]]]
        self.update()

    def _box(self) -> QRectF:
        side = min(self.width(), self.height()) - 10
        return QRectF((self.width() - side) / 2, 5, side, side)

    def _to(self, x, y) -> QPointF:
        b = self._box()
        return QPointF(b.left() + x * b.width(), b.bottom() - y * b.height())

    def _from(self, pos):
        b = self._box()
        return [min(1.0, max(0.0, (pos.x() - b.left()) / b.width())),
                min(1.0, max(0.0, (b.bottom() - pos.y()) / b.height()))]

    def paintEvent(self, _e):
        import numpy as np
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        b = self._box()
        p.fillRect(b, QColor(24, 24, 28))
        p.setPen(QPen(QColor(255, 255, 255, 30), 1))
        for i in range(1, 4):
            p.drawLine(QPointF(b.left() + b.width() * i / 4, b.top()), QPointF(b.left() + b.width() * i / 4,
                                                                               b.bottom()))
            p.drawLine(QPointF(b.left(), b.top() + b.height() * i / 4), QPointF(b.right(), b.top() + b.height() * i / 4))
        xs = np.linspace(0, 1, 96)
        for ch, pts in list(self.others.items()) + [(self.channel, self.points)]:
            ys = vgrade._pchip(pts, xs)
            col = QColor(self.COLOURS.get(ch, "#ddd"))
            if ch != self.channel:
                col.setAlpha(90)
            p.setPen(QPen(col, 2 if ch == self.channel else 1))
            p.drawPolyline(QPolygonF([self._to(x, y) for x, y in zip(xs, ys)]))
        p.setBrush(QColor(self.COLOURS.get(self.channel)))
        p.setPen(QPen(QColor(0, 0, 0), 1))
        for x, y in self.points:
            p.drawEllipse(self._to(x, y), 4, 4)
        p.end()

    def _hit(self, pos) -> int:
        for i, (x, y) in enumerate(self.points):
            q = self._to(x, y)
            if abs(q.x() - pos.x()) <= 7 and abs(q.y() - pos.y()) <= 7:
                return i
        return -1

    def mousePressEvent(self, e):
        i = self._hit(e.position())
        if e.button() == Qt.RightButton:
            if 0 < i < len(self.points) - 1:
                del self.points[i]
                self.update()
                self.done.emit(self.points)
            return
        if i < 0:
            x, y = self._from(e.position())
            self.points.append([x, y])
            self.points.sort(key=lambda q: q[0])
            i = next(k for k, q in enumerate(self.points) if q == [x, y])
        self._drag = i
        self.update()
        self.changed.emit(self.points)

    def mouseMoveEvent(self, e):
        if self._drag < 0:
            return
        x, y = self._from(e.position())
        i = self._drag
        if i == 0:
            x = 0.0
        elif i == len(self.points) - 1:
            x = 1.0
        else:                                            # (between its neighbours)
            x = min(self.points[i + 1][0] - 0.01, max(self.points[i - 1][0] + 0.01, x))
        self.points[i] = [round(x, 4), round(y, 4)]
        self.update()
        self.changed.emit(self.points)

    def mouseReleaseEvent(self, e):
        if self._drag >= 0:
            self._drag = -1
            self.done.emit(self.points)

    def mouseDoubleClickEvent(self, e):
        i = self._hit(e.position())
        if 0 < i < len(self.points) - 1:
            del self.points[i]
            self.update()
            self.done.emit(self.points)


class ScopesView(QWidget):
    """Waveform, RGB parade, vectorscope or histogram of the monitor's picture (Phase 55)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kind = QComboBox()
        for k, label in (("waveform", "Waveform"), ("parade", "RGB parade"), ("vectorscope", "Vectorscope"),
                         ("histogram", "Histogram")):
            self.kind.addItem(label, k)
        self.kind.setFocusPolicy(Qt.NoFocus)
        self.view = QLabel(alignment=Qt.AlignCenter)
        self.view.setMinimumSize(200, 160)
        self.view.setStyleSheet("background:#000;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 0, 0, 0)
        lay.addWidget(self.kind)
        lay.addWidget(self.view, 1)
        self.src = None
        self.drawn = 0
        self._timer = QTimer(self, singleShot=True, interval=150)
        self._timer.timeout.connect(self._draw)
        self.kind.activated.connect(lambda _i: self._timer.start())

    def show_frame(self, img):
        self.src = img
        if self.isVisible() and not self._timer.isActive():
            self._timer.start()

    def _draw(self):
        if self.src is None or self.src.isNull():
            return
        w, h = max(160, self.view.width() - 4), max(120, self.view.height() - 4)
        try:
            img = vgrade.scopes(self.src, self.kind.currentData(), w, h)
        except Exception as e:  # noqa: BLE001
            self.view.setText(str(e))
            return
        self.view.setPixmap(QPixmap.fromImage(img))
        self.drawn += 1


class SmartDialog(QDialog):
    """Smart editing (Phase 56): find, then apply – quiet parts, no voice, "um"s, subtitles from speech, scene
    changes, auto reframe. The finding runs in the background (Stop any time); applying is one Undo step."""
    TITLES = {"quiet": "Remove quiet parts", "novoice": "Remove the parts with no voice",
              "fillers": "Remove “um”, “uh” …", "subtitles": "Subtitles from speech", "scenes": "Split at scene changes",
              "reframe": "Auto reframe", "duck": "Turn the music down under speech", "sync": "Line up by sound",
              "normalize": "Make the clips as loud as …", "loudness": "Loudness of the timeline",
              "mix": "Mix the sound in one click",
              "short": "Auto edit: talking video → Short", "clean": "Auto edit: clean up a talk",
              "captions": "Word-by-word captions", "beats": "Cut on the beat", "montage": "Music montage"}

    def __init__(self, editor, mode: str, clips: list, parent=None):
        super().__init__(parent or editor)
        self.ed, self.mode, self.clips = editor, mode, clips
        self.result = None
        self.stop = threading.Event()
        self.worker: threading.Thread | None = None
        self.setWindowTitle(self.TITLES[mode])
        self.resize(480, 300)
        lay = QVBoxLayout(self)
        intro = {
            "quiet": "Finds the quiet stretches of the selected clip's sound and cuts them out, closing the gaps "
                     "(the picture goes with it). A little air is kept round the words.",
            "novoice": "Listens for speech (voice detection, on this PC) and cuts out everything that isn't speech – "
                       "pauses, music, noise.",
            "fillers": "Writes down the speech (Whisper, on this PC) and cuts out “um”, “uh”, “er”, “hmm” …",
            "subtitles": "Writes down the speech (Whisper, on this PC) and puts it on a Subtitles track as captions, "
                         "timed to the words – edit or restyle them like any title, or save them as an .srt file.",
            "scenes": "Finds where the picture cuts to another shot and cuts the clip there.",
            "reframe": "Changes the frame to a tall or square shape and moves each picture so that the person (faces, "
                       "else what moves) stays in it – as position keyframes you can still change.",
            "duck": "Listens to the voice track and turns the other tracks' clips (music) down while someone speaks – "
                    "as volume keyframes you can still move on the timeline.",
            "sync": "Lines the selected clips up by their sound – the camera's clip and a separate sound recorder's, "
                    "or two cameras: the one with a picture stays, the others move (with their linked clips).",
            "mix": "Voices cleaned and equally loud, music under them and lower while someone speaks. Every volume can still "
                   "be changed by hand.",
            "normalize": "Measures how loud the selected clips are (EBU R128 loudness, with their effects) and sets "
                         "each one's volume so they are equally loud.",
            "loudness": "Measures the whole mix (or the zone) as the export would make it: loudness in LUFS, the "
                        "true peak and the loudness range.",
            "short": vauto.RECIPES["short"][1] + " Select the talking clip.",
            "clean": vauto.RECIPES["clean"][1] + " Select the talking clip.",
            "captions": "Writes down the speech (Whisper, on this PC) and puts short captions on the Subtitles track "
                        "that light up each word as it is said – restyle them like any title.",
            "beats": "Finds the beat of the music (on this PC) and cuts the selected video clip(s) on it. Select the "
                     "clip(s) and the music.",
            "montage": vauto.RECIPES["montage"][1],
        }[mode]
        lab = QLabel(intro, wordWrap=True)
        lay.addWidget(lab)
        self.form = QFormLayout()
        lay.addLayout(self.form)
        if mode == "quiet":
            self.thr = QComboBox()
            self.thr.addItem("Find it by itself (from the clip's noise)", None)
            for db in (-30, -35, -40, -45, -50, -55):
                self.thr.addItem(f"Quieter than {db} dB", float(db))
            self.form.addRow("Quiet means", self.thr)
        if mode in ("quiet", "novoice"):
            self.min_len = QDoubleSpinBox(minimum=0.2, maximum=10, singleStep=0.1, value=0.6, suffix=" s")
            self.pad = QDoubleSpinBox(minimum=0.0, maximum=1.0, singleStep=0.05, value=0.15, suffix=" s")
            self.form.addRow("At least", self.min_len)
            self.form.addRow("Keep round words", self.pad)
        if mode in ("short", "clean"):                          # Phase 78: what the recipe does
            self.a_quiet = QCheckBox("Cut out the quiet parts")
            self.a_quiet.setChecked(True)
            self.a_fillers = QCheckBox("Cut out “um”, “uh” …")
            self.a_fillers.setChecked(True)
            self.form.addRow("", self.a_quiet)
            self.form.addRow("", self.a_fillers)
            if mode == "short":
                self.a_reframe = QCheckBox("Keep the speaker in the tall frame (auto reframe)")
                self.a_reframe.setChecked(True)
                self.form.addRow("", self.a_reframe)
        if mode in ("short", "clean", "captions"):
            self.a_look = QComboBox()
            for k, (label, _lk) in vauto.CAPTION_LOOKS.items():
                self.a_look.addItem(label, k)
            self.a_words = QSpinBox(minimum=1, maximum=8, value=4 if mode == "short" else 5)
            self.a_words.setToolTip("Words at a time")
            self.form.addRow("Captions", self.a_look)
            self.form.addRow("Words at a time", self.a_words)
        if mode in ("beats", "montage"):
            self.a_every = QComboBox()
            for k, label in vauto.EVERY.items():
                self.a_every.addItem(label, k)
            self.a_every.setCurrentIndex(self.a_every.findData(4 if mode == "beats" else 2))
            self.form.addRow("Cut", self.a_every)
            if mode == "montage":
                self.a_pick = QComboBox()
                for k, label in vauto.PICKS.items():
                    self.a_pick.addItem(label, k)
                self.a_pick.setCurrentIndex(self.a_pick.findData("middle"))
                self.form.addRow("Use", self.a_pick)
        if mode in ("fillers", "subtitles", "short", "clean", "captions"):
            self.model = QComboBox()
            for k, (label, _repo, _mb) in vsmart.WHISPER_MODELS.items():
                self.model.addItem(label + ("  ✓ on this PC" if vsmart.have_model(k) else ""), k)
            self.model.setCurrentIndex(self.model.findData("base"))
            self.lang = QComboBox()
            for k, v in vsmart.LANGUAGES.items():
                self.lang.addItem(v, k)
            self.form.addRow("Speech model", self.model)
            self.form.addRow("Language", self.lang)
            if mode in ("subtitles", "captions"):
                self.translate = QCheckBox("Translate to English")
                self.form.addRow("", self.translate)
            note = QLabel("The model is downloaded once (from Hugging Face) – after that everything works without the "
                          "internet.", objectName="hint", wordWrap=True)
            self.form.addRow(note)
        if mode == "scenes":
            self.sens = QComboBox()
            for label, v in (("Normal", 27.0), ("More cuts (sensitive)", 18.0), ("Fewer cuts", 40.0)):
                self.sens.addItem(label, v)
            self.form.addRow("Sensitivity", self.sens)
        if mode == "duck":
            self.d_voice = QComboBox()
            p = editor.project
            sel_tracks = [p.clip(i).track for i in clips if any(c.id == i for c in p.clips)]
            for t in p.tracks_of("audio"):
                self.d_voice.addItem(t.name, t.id)
            first = next((t for t in sel_tracks if p.track(t).kind == "audio"), None) or next(
                (t.id for t in p.tracks_of("audio") if p.on_track(t.id)), None)
            if first:
                self.d_voice.setCurrentIndex(max(0, self.d_voice.findData(first)))
            self.d_which = QComboBox()
            self.d_which.addItem("Every clip on the other audio tracks", "others")
            self.d_which.addItem("Only the selected clips", "selected")
            self.d_depth = QDoubleSpinBox(minimum=-40, maximum=-3, singleStep=1, value=-12, suffix=" dB")
            self.d_how = QComboBox()
            self.d_how.addItem("Voice detection (only speech)", "voice")
            self.d_how.addItem("Loudness (anything on the voice track)", "level")
            self.d_attack = QDoubleSpinBox(minimum=0.05, maximum=3, singleStep=0.05, value=0.3, suffix=" s")
            self.d_release = QDoubleSpinBox(minimum=0.05, maximum=5, singleStep=0.05, value=0.6, suffix=" s")
            self.form.addRow("The voice is on", self.d_voice)
            self.form.addRow("Turn down", self.d_which)
            self.form.addRow("By", self.d_depth)
            self.form.addRow("Speech is found by", self.d_how)
            self.form.addRow("Going down takes", self.d_attack)
            self.form.addRow("Coming back takes", self.d_release)
        if mode == "normalize":
            self.n_target = QComboBox()
            for k, (label, v) in vaudio.LOUDNESS.items():
                if v is not None:
                    self.n_target.addItem(label, v)
            self.n_target.setCurrentIndex(max(0, self.n_target.findData(-16.0)))
            self.form.addRow("As loud as", self.n_target)
        if mode == "reframe":
            self.shape = QComboBox()
            for label, a in (("Tall 9:16 – Reels, Shorts, TikTok", (9, 16)), ("Square 1:1", (1, 1)),
                             ("Portrait 4:5 – Instagram feed", (4, 5)), ("Keep the frame as it is", None)):
                self.shape.addItem(label, a)
            self.every = QCheckBox("Every video clip on the timeline (not only the selected ones)")
            self.form.addRow("Frame", self.shape)
            self.form.addRow("", self.every)
        self.prog = QProgressBar()
        self.prog.setRange(0, 1000)
        self.status = QLabel("", wordWrap=True)
        lay.addWidget(self.prog)
        lay.addWidget(self.status, 1)
        from .worktime import WorkTime
        self.work = WorkTime(self, self.status.setText, self.prog)
        bb = QDialogButtonBox()
        self.find_b = bb.addButton("Measure" if mode in ("loudness", "normalize") else "Find",
                                   QDialogButtonBox.ActionRole)
        self.apply_b = bb.addButton("Apply", QDialogButtonBox.AcceptRole)
        self.apply_b.setObjectName("primary")
        self.apply_b.setEnabled(False)
        self.stop_b = bb.addButton("Stop", QDialogButtonBox.RejectRole)
        self.close_b = bb.addButton("Close", QDialogButtonBox.RejectRole)
        self.stop_b.hide()
        self.find_b.clicked.connect(self.start)
        self.apply_b.clicked.connect(self.apply_result)
        self.stop_b.clicked.connect(self.stop_now)
        self.close_b.clicked.connect(self.reject)
        lay.addWidget(bb)
        self.resize(self.sizeHint().expandedTo(QSize(480, 300)))   # (Phase 78: tall enough for every row)

    # ---- finding (a background thread)
    def options(self) -> dict:
        o = {}
        for name in ("thr", "model", "lang", "sens", "shape"):
            w = getattr(self, name, None)
            if w is not None:
                o[name] = w.currentData()
        for name in ("min_len", "pad"):
            w = getattr(self, name, None)
            if w is not None:
                o[name] = w.value()
        for name, attr in (("voice", "d_voice"), ("which", "d_which"), ("how", "d_how"), ("target", "n_target")):
            w = getattr(self, attr, None)                        # (Phase 57 – named apart from Qt's own names)
            if w is not None:
                o[name] = w.currentData()
        for name, attr in (("depth", "d_depth"), ("attack", "d_attack"), ("release", "d_release")):
            w = getattr(self, attr, None)
            if w is not None:
                o[name] = w.value()
        for name in ("translate", "every"):
            w = getattr(self, name, None)
            if w is not None:
                o[name] = w.isChecked()
        for name, attr in (("quiet", "a_quiet"), ("fillers", "a_fillers"), ("reframe", "a_reframe")):
            w = getattr(self, attr, None)                        # (Phase 78 – auto edit)
            if w is not None:
                o[name] = w.isChecked()
        for name, attr in (("look", "a_look"), ("every", "a_every"), ("pick", "a_pick")):
            w = getattr(self, attr, None)
            if w is not None:
                o[name] = w.currentData()
        if getattr(self, "a_words", None) is not None:
            o["words"] = self.a_words.value()
        return o

    def start(self):
        self.stop = stop = threading.Event()                    # (a new one: the last work may still be ending)
        self.result = None
        self.apply_b.setEnabled(False)
        self.find_b.setEnabled(False)
        self.stop_b.show()
        self.work.begin("Working…")
        o = self.options()
        snap = self.ed.project.copy()
        clips = list(self.clips)
        if self.mode == "reframe" and o.get("every"):
            clips = [c.id for c in snap.clips if snap.track(c.track).kind == "video" and
                     snap.media_of(c).kind == "video"]

        def say(text, frac=None):
            ui(lambda: self.stop is stop and self.work.tell(text, frac))

        def end(res, text):                                     # (stopped, or begun again: this one says nothing more)
            ui(lambda: self.stop is stop and not stop.is_set() and self._finished(res, text))

        def job():
            try:
                res = smart_find(self.mode, snap, clips, o, say, stop)
            except (vsmart.Stopped, InterruptedError):
                pass
            except (vsmart.SmartError, ve.EditError, vaudio.SoundError, vauto.AutoError) as e:
                msg = str(e)
                end(None, msg)
            except Exception as e:  # noqa: BLE001
                log.exception("smart editing")
                msg = f"{e.__class__.__name__}: {e}"
                end(None, msg)
            else:
                end(res, res["summary"])
        self.worker = threading.Thread(target=job, daemon=True, name="udp-smart")
        self.worker.start()

    def stop_now(self):
        """Stop: at once – the work ends by itself behind it, and what it still finds is not used."""
        self.stop.set()
        self._finished(None, "Stopped – nothing was changed.")

    def _finished(self, res, text):
        self.result = res
        self.work.end()
        self.status.setText(text)
        self.find_b.setEnabled(True)
        self.stop_b.hide()
        if res is not None:
            self.prog.setValue(1000)
            self.apply_b.setEnabled(bool(res.get("ok")))
        if getattr(self, "model", None) is not None:              # (the model list may say "on this PC" now)
            for i in range(self.model.count()):
                k = self.model.itemData(i)
                self.model.setItemText(i, vsmart.WHISPER_MODELS[k][0] + ("  ✓ on this PC" if vsmart.have_model(k)
                                                                          else ""))

    def apply_result(self):
        res = self.result
        if not res or not res.get("ok"):
            return
        if self.ed.apply(res["edit"], res["done"]):
            if res.get("select"):
                self.ed.timeline.set_selection(set(res["select"]))
            self.accept()

    def reject(self):
        self.stop.set()
        super().reject()


def smart_find(mode: str, p: ve.Project, clip_ids: list, o: dict, say, stop) -> dict:
    """Do the finding for a SmartDialog (any thread): {"ok", "summary", "edit" (fn(project)), "done"}."""
    if mode in ("duck", "sync", "normalize", "loudness"):                  # (Phase 57: the Sound menu)
        return ss.sound_find(mode, p, clip_ids, o, say, stop)
    if mode == "mix":                                                      # (30 Dec 2026)
        from .. import vmix
        return vmix.find(p, clip_ids, o, say, stop)
    if mode in vauto.MODES:                                                # (Phase 78: auto edit)
        return vauto.find(mode, p, clip_ids, o, say, stop)
    if not clip_ids:
        raise ve.EditError("Select a clip on the timeline first")
    c = p.clip(clip_ids[0])
    m = p.media_of(c)
    if mode in ("quiet", "novoice", "fillers", "subtitles"):
        snd = c if p.track(c.track).kind == "audio" else next(
            (p.clip(i) for i in p.linked([c.id]) if p.track(p.clip(i).track).kind == "audio"), None)
        if snd is None and not m.has_audio:
            raise ve.EditError("This clip has no sound")
        c = snd or c
        m = p.media_of(c)
        if c.retimed():
            raise ve.EditError("This works on clips at normal speed – set the clip's speed back to 100 % first")
        say("Reading the sound…", 0.0)
        first = {"quiet": 1.0, "novoice": 0.5}.get(mode, 0.05)
        audio = vsmart.read_sound(m.path, c.inp, c.dur, stop, lambda f: say(None, first * f))
        cid = c.id

        def to_tl(ranges):
            return [(c.start + a, c.start + b) for a, b in ranges]
        if mode in ("quiet", "novoice"):
            if mode == "quiet":
                found, thr = vsmart.quiet_ranges(audio, o.get("thr"), o["min_len"], o["pad"])
                how = f"quieter than {thr:.0f} dB"
            else:
                say("Listening for speech…", 0.5)
                found = vsmart.no_voice_ranges(audio, o["min_len"], o["pad"])
                how = "with no voice"
            total = sum(b - a for a, b in found)
            ranges = to_tl(found)
            if found and total >= 0.95 * c.dur:            # (Phase 84: never "cut" the whole clip away)
                return {"ok": False, "edit": None, "done": "",
                        "summary": ("No voice was heard in this clip – cutting would remove all of it, so nothing "
                                    "is cut. (It listens for speech: music or other sounds count as no voice.)"
                                    if mode == "novoice" else
                                    f"The whole clip is {how} – cutting would remove all of it, so nothing is cut. "
                                    f"Set a lower level and press Find again.")}
            return {"ok": bool(found), "edit": lambda q: q.remove_ranges(cid, ranges),
                    "done": f"Removed {len(found)} parts ({total:.1f} s)",
                    "summary": (f"Found {len(found)} parts {how} – {total:.1f} s of {c.dur:.1f} s. Apply cuts them "
                                f"out and closes the gaps." if found else f"Nothing {how} was long enough to cut.")}
        key = o.get("model") or "base"
        if not vsmart.have_model(key):
            say(f"Downloading the speech model ({vsmart.WHISPER_MODELS[key][2]} MB, once)…", 0.0)
            vsmart.get_model(key, lambda d, t: say(None, 0.5 * d / max(1, t)), stop)
        say("Writing down the speech…", 0.5)
        segs, lang = vsmart.transcribe(audio, key, o.get("lang") or "", bool(o.get("translate")),
                                       lambda f: say(None, 0.5 + 0.5 * f), stop)
        language = vsmart.LANGUAGES.get(lang, lang)
        if mode == "fillers":
            found = vsmart.filler_ranges(segs)
            total = sum(b - a for a, b in found)
            ranges = to_tl(found)
            return {"ok": bool(found), "edit": lambda q: q.remove_ranges(cid, ranges),
                    "done": f"Removed {len(found)} fillers ({total:.1f} s)",
                    "summary": (f"Found {len(found)} “um” / “uh” … ({total:.1f} s) in {language} speech."
                                if found else f"No “um” / “uh” found ({language} speech).")}
        cl = vsmart.cues(segs)
        cue_tl = [(c.start + a, c.start + b, t) for a, b, t in cl if a < c.dur]
        return {"ok": bool(cue_tl), "edit": lambda q: q.add_subtitles(cue_tl),
                "done": f"{len(cue_tl)} subtitles added",
                "summary": (f"{len(cue_tl)} subtitles from {language} speech. Apply puts them on the Subtitles "
                            f"track." if cue_tl else "No speech was found.")}
    if mode == "scenes":
        if m.kind != "video" or c.retimed():
            raise ve.EditError("Select a video clip at normal speed")
        cuts = vsmart.scene_cuts(m.path, c.inp, c.dur, float(o.get("sens") or 27.0),
                                 progress=lambda f: say(f"Looking at the picture… {f * 100:.0f} %", f), stop=stop)
        times = [c.start + (t - c.inp) for t in cuts if c.inp + 0.05 < t < c.inp + c.dur - 0.05]
        cid = c.id
        return {"ok": bool(times), "edit": lambda q: q.split_at(cid, times),
                "done": f"Cut into {len(times) + 1} scenes",
                "summary": (f"Found {len(times)} scene changes – Apply cuts the clip into {len(times) + 1} pieces."
                            if times else "No scene changes found.")}
    # reframe
    tracks, hows = {}, set()
    vids = [p.clip(i) for i in clip_ids if p.track(p.clip(i).track).kind == "video"
            and p.media_of(p.clip(i)).kind == "video"]
    if not vids:
        raise ve.EditError("Select a video clip")
    for k, v in enumerate(vids):
        if v.retimed():
            continue
        tr, how = vsmart.subject_track(p.media_of(v).path, v.inp, v.dur, 0.2,
                                       lambda f, k=k: say(f"Following the subject… clip {k + 1} of {len(vids)}",
                                                          (k + f) / len(vids)), stop)
        tracks[v.id] = vsmart.keyframes(tr)
        hows.add(how)
    shape = o.get("shape")

    def edit(q):
        if shape:
            q.set_aspect(*shape)
        for vid, kf in tracks.items():
            q.apply_reframe(vid, kf)
    return {"ok": bool(tracks), "edit": edit, "done": f"Reframed {len(tracks)} clip(s)",
            "summary": f"Followed {', '.join(sorted(hows)) or 'nothing'} in {len(tracks)} clip(s). Apply "
                       f"{'changes the frame and ' if shape else ''}moves the pictures to keep the subject in."}


# ====================================================================== the timeline
class Timeline(QAbstractScrollArea):
    """Tracks and clips. Select tool: click / Ctrl+click / drag a box to select, drag clips to move (also to another
    track of the same kind), drag a clip's edge to trim it. Razor tool: click to cut. Ctrl + wheel zooms, the wheel
    scrolls (Shift + wheel: up and down)."""
    HEADER, RULER, VH, AH = 150, 30, 64, 50
    EDGE = 7                                     # pixels at a clip's ends that trim it
    SNAP_PX = 9

    def __init__(self, editor):
        super().__init__()
        self.ed = editor
        self.pps = 40.0                          # pixels per second
        self.x0 = 0.0                            # the time at the left edge
        self.tool = "select"
        self.snap = True
        self.selected: set[str] = set()
        self.drag: dict | None = None
        self.hover_t: float | None = None
        self.snap_line: float | None = None
        self.drop_ghost: tuple | None = None     # (track id, start, dur) while dragging from the bin
        self.drop_trans: tuple | None = None     # (track id, clip id) while dragging a transition (Phase 54)
        self._seg_proj = None                    # (Phase 58) the render bar's states for this project
        self._seg_state: dict = {}
        self._seg_old: dict = {}                 # (Phase 137: shown until the new ones are worked out)
        self._seg_more = QTimer(self, singleShot=True, interval=0)
        self._seg_more.timeout.connect(self._work_out_segments)
        self._still = None                       # (Phase 137) the timeline without its playhead, as last painted
        self._still_key = None
        self._only_playhead = False
        self._there: dict = {}                   # file -> (is it there, when it was looked at)
        self.trial: ve.Project | None = None     # (Phase 137) the timeline as a trim being dragged would leave it
        self._trim_word = ""
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.viewport().setAcceptDrops(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.horizontalScrollBar().valueChanged.connect(self._hscroll)
        self.verticalScrollBar().valueChanged.connect(lambda _v: self.viewport().update())
        self.setMinimumHeight(200)

    # ---- geometry
    @property
    def p(self) -> ve.Project:
        return self.trial or self.ed.project                 # (Phase 137: trimming shows the timeline as it will be)

    def x(self, t: float) -> float:
        return self.HEADER + (t - self.x0) * self.pps

    def t(self, x: float) -> float:
        return max(0.0, self.x0 + (x - self.HEADER) / self.pps)

    def rows(self) -> list[tuple]:
        """[(track, y, height)] in the viewport's coordinates."""
        y = self.RULER - self.verticalScrollBar().value()
        out = []
        for tr in self.p.tracks:
            h = self.VH if tr.kind == "video" else self.AH
            out.append((tr, y, h))
            y += h
        return out

    def row_at(self, y: float):
        for tr, top, h in self.rows():
            if top <= y < top + h:
                return tr, top, h
        return None

    def clip_rect(self, c: ve.Clip, rows=None) -> QRectF | None:
        for tr, top, h in rows or self.rows():
            if tr.id == c.track:
                return QRectF(self.x(c.start), top + 2, max(2.0, c.dur * self.pps), h - 4)
        return None

    def clip_at(self, pos: QPointF):
        rows = self.rows()
        for c in self.p.clips:
            r = self.clip_rect(c, rows)
            if r is not None and r.contains(pos):
                return c, r
        return None, None

    def update_scroll(self):
        total = max(self.p.duration() + 30, 60) * self.pps
        hb = self.horizontalScrollBar()
        hb.blockSignals(True)
        hb.setRange(0, int(max(0, total - (self.viewport().width() - self.HEADER))))
        hb.setPageStep(max(1, self.viewport().width() - self.HEADER))
        hb.setSingleStep(20)
        hb.setValue(int(self.x0 * self.pps))
        hb.blockSignals(False)
        height = sum(self.VH if t.kind == "video" else self.AH for t in self.p.tracks) + self.RULER
        vb = self.verticalScrollBar()
        vb.setRange(0, max(0, height - self.viewport().height()))
        vb.setPageStep(max(1, self.viewport().height()))
        self.viewport().update()

    def _hscroll(self, v):
        self.x0 = v / self.pps
        self.viewport().update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.update_scroll()

    def set_zoom(self, pps: float, anchor_x: float | None = None):
        anchor_x = self.HEADER + (self.viewport().width() - self.HEADER) / 2 if anchor_x is None else anchor_x
        at = self.t(anchor_x)
        self.pps = max(0.5, min(600.0, pps))
        self.x0 = max(0.0, at - (anchor_x - self.HEADER) / self.pps)
        self.update_scroll()

    def fit(self):
        d = max(self.p.duration(), 5.0)
        self.pps = max(0.5, min(600.0, (self.viewport().width() - self.HEADER - 30) / d))
        self.x0 = 0.0
        self.update_scroll()

    def ensure_visible(self, t: float):
        w = self.viewport().width() - self.HEADER
        if t < self.x0 or t > self.x0 + w / self.pps:
            self.x0 = max(0.0, t - w / self.pps * 0.1)
            self.update_scroll()

    # ---- snapping
    def _targets(self, ignore=()) -> list[float]:
        pts = [0.0, self.ed.playhead]
        for c in self.p.clips:
            if c.id not in ignore:
                pts += [c.start, c.end]
        if self.p.zone:
            pts += list(self.p.zone)
        pts += [k["t"] for k in self.p.markers if k["id"] not in ignore]
        return pts

    def snapped(self, times: list[float], ignore=()) -> float:
        """The shift that brings the nearest of `times` onto a snap point (0 if none is near)."""
        self.snap_line = None
        if not self.snap:
            return 0.0
        best, shift = self.SNAP_PX / self.pps, 0.0
        for tgt in self._targets(ignore):
            for t in times:
                if abs(tgt - t) < best:
                    best, shift, self.snap_line = abs(tgt - t), tgt - t, tgt
        return shift

    # ---- painting
    def move_playhead(self):
        """Only the playhead moved (Phase 137): the rest is shown again as it was painted – while playing, the whole
        timeline was painted 25 times a second."""
        self._only_playhead = True
        self.viewport().update()

    def _key(self):
        """Everything the painted timeline depends on besides the playhead and the pointer."""
        ed = self.ed
        return (id(self.p), len(self.p.clips), len(ed.undo_stack), frozenset(self.selected), self.x0, self.pps,
                self.viewport().size().toTuple(), self.viewport().devicePixelRatioF(), self.verticalScrollBar().value(),
                ed._thumbs_made, len(ed._peaks), len(self._seg_state), theme.BG, self.tool)

    def _is_there(self, path: str) -> bool:
        """The file exists (looked at again after 2 s – not for every clip in every paint)."""
        now = time.monotonic()
        hit = self._there.get(path)
        if hit is None or now - hit[1] > 2.0:
            hit = self._there[path] = (os.path.exists(path), now)
        return hit[0]

    def paintEvent(self, _e):
        vp = self.viewport()
        quick, self._only_playhead = self._only_playhead, False
        moving = self.drag is not None and self.drag.get("kind") != "scrub" or self.drop_ghost or self.drop_trans
        razor = self.tool == "razor" and self.hover_t is not None
        if quick and not moving and self._still is not None and self._still_key == self._key():
            p = QPainter(vp)
            p.drawPixmap(0, 0, self._still)
            self._paint_moving(p, razor)
            p.end()
            return
        dpr = vp.devicePixelRatioF()
        if self._still is None or self._still.size() != vp.size() * dpr:
            self._still = QPixmap(vp.size() * dpr)
            self._still.setDevicePixelRatio(dpr)
        p = QPainter(self._still)
        p.setFont(self.font())
        self._paint_all(p)
        p.end()
        self._still_key = None if moving else self._key()
        p = QPainter(vp)
        p.setFont(self.font())
        p.drawPixmap(0, 0, self._still)
        self._paint_moving(p, razor)
        p.end()

    def _paint_moving(self, p: QPainter, razor: bool):
        """What moves without the clips changing: the razor's and the snap line, the playhead and its time."""
        h = self.viewport().height()
        if razor:
            p.setPen(QPen(QColor(255, 200, 60), 1))
            p.drawLine(QPointF(self.x(self.hover_t), self.RULER), QPointF(self.x(self.hover_t), h))
        if self.snap_line is not None and self.drag:
            p.setPen(QPen(QColor(255, 220, 90), 1, Qt.DashLine))
            p.drawLine(QPointF(self.x(self.snap_line), self.RULER), QPointF(self.x(self.snap_line), h))
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() - 1.5))
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRect(8, 0, self.HEADER - 10, self.RULER), Qt.AlignVCenter | Qt.AlignLeft,
                   ve.timecode(self.ed.playhead, self.p.fps))
        x = self.x(self.ed.playhead)
        if x >= self.HEADER:
            p.setPen(QPen(QColor(235, 70, 70), 1))
            p.drawLine(QPointF(x, 0), QPointF(x, h))
            p.setBrush(QColor(235, 70, 70))
            p.drawPolygon(QPolygonF([QPointF(x - 6, 0), QPointF(x + 6, 0), QPointF(x, 9)]))

    def _paint_all(self, p: QPainter):
        vp = self.viewport()
        p.setRenderHint(QPainter.Antialiasing, False)
        w, h = vp.width(), vp.height()
        p.fillRect(0, 0, w, h, QColor(theme.MEDIA_BG))
        rows = self.rows()
        moving = self._moving_offsets()
        self._pills = []                                  # (Phase 89: the dots on the clips – a click opens them)
        # track rows
        for i, (tr, top, th) in enumerate(rows):
            p.fillRect(self.HEADER, top, w - self.HEADER, th, QColor(theme.MEDIA_PANEL if i % 2 else theme.MEDIA_PANEL_2))
            p.setPen(QColor(theme.MEDIA_BORDER))
            p.drawLine(0, top + th - 1, w, top + th - 1)
        # zone
        if self.p.zone:
            a, b = self.p.zone
            p.fillRect(QRectF(self.x(a), self.RULER, (b - a) * self.pps, h), QColor(79, 140, 255, 26))
        # clips
        p.save()
        p.setClipRect(self.HEADER, self.RULER, w - self.HEADER, h - self.RULER)
        for c in self.p.clips:
            r = self.clip_rect(c, rows)
            if r is None or r.right() < self.HEADER or r.left() > w:
                continue
            if c.id in moving:
                ghost = self._ghost_rect(c, r, moving[c.id], rows)
                self._paint_clip(p, c, r, faint=True)
                if ghost is not None:
                    self._paint_clip(p, c, ghost, selected=True)
                continue
            self._paint_clip(p, c, r, selected=c.id in self.selected)
        self._paint_transitions(p, rows)
        if self.drop_trans:
            tid, cid = self.drop_trans
            c = self.p.clip(cid) if any(x.id == cid for x in self.p.clips) else None
            for tr, top, th in rows:
                if c is not None and tr.id == tid:
                    x = self.x(c.start)
                    p.fillRect(QRectF(x - 14, top + 2, 28, th - 4), QColor(255, 200, 60, 140))
        if self.drop_ghost:
            tid, s, d = self.drop_ghost
            for tr, top, th in rows:
                if tr.id == tid:
                    p.fillRect(QRectF(self.x(s), top + 2, d * self.pps, th - 4), QColor(79, 140, 255, 90))
        if self.drag and self.drag.get("kind") == "rubber":
            p.setPen(QPen(QColor(theme.ACCENT), 1, Qt.DashLine))
            p.setBrush(QColor(79, 140, 255, 40))
            p.drawRect(QRectF(self.drag["origin"], self.drag["now"]).normalized())
        p.restore()
        self._paint_ruler(p, w)
        self._paint_headers(p, rows)

    def _paint_ruler(self, p: QPainter, w: int):
        p.fillRect(0, 0, w, self.RULER, QColor(theme.MEDIA_PANEL))
        p.setPen(QColor(theme.MEDIA_BORDER))
        p.drawLine(0, self.RULER - 1, w, self.RULER - 1)
        self._paint_render_bar(p, w)
        if self.p.zone:
            a, b = self.p.zone
            p.fillRect(QRectF(self.x(a), self.RULER - 7, (b - a) * self.pps, 6), QColor(theme.ACCENT))
        steps = [1 / max(1.0, self.p.fps), 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600]
        minor = next((s for s in steps if s * self.pps >= 8), steps[-1])
        major = next((s for s in steps if s * self.pps >= 90 and s >= minor), steps[-1])
        t0 = int(self.x0 / minor) * minor
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() - 1.5))
        p.setFont(f)
        t = t0
        end = self.t(w)
        while t <= end + minor:
            x = self.x(t)
            if x >= self.HEADER:
                is_major = abs((t / major) - round(t / major)) < 1e-6
                p.setPen(QColor(theme.MUTED if is_major else theme.INDICATOR))
                p.drawLine(QPointF(x, self.RULER - (12 if is_major else 5)), QPointF(x, self.RULER - 1))
                if is_major:
                    tc = ve.timecode(t, self.p.fps)                  # hh:mm:ss:ff
                    label = tc[:-3] if t >= 3600 else tc[3:-3]
                    if major < 1 and not tc.endswith(":00"):
                        label += f" +{int(tc[-2:])}f"                # (frames past the second)
                    p.setPen(QColor(theme.TEXT))
                    p.drawText(QPointF(x + 3, 12), label)
            t += minor
        for k in self.p.markers:                                      # (Phase 137)
            x = self.x(k["t"])
            if self.HEADER - 6 <= x <= w + 6:
                p.setPen(QPen(QColor(0, 0, 0, 130), 1))
                p.setBrush(QColor(ve.MARKER_COLOURS[k["color"]]))
                p.drawPolygon(QPolygonF([QPointF(x - 5, 13), QPointF(x + 5, 13), QPointF(x + 5, 21), QPointF(x, 27),
                                         QPointF(x - 5, 21)]))
        p.setBrush(Qt.NoBrush)
        p.fillRect(0, 0, self.HEADER, self.RULER, QColor(theme.MEDIA_PANEL))      # (its time: _paint_moving)

    def _paint_render_bar(self, p: QPainter, w: int):
        """(Phase 58) Under the ruler: green where a heavy part is in the render cache, orange where one isn't yet
        (light parts play smoothly as they are – no mark)."""
        if not self.ed.monitor.comp or self.p.duration() <= 0:
            return
        a, b = self.t(self.HEADER), min(self.p.duration(), self.t(w))
        idxs = vcache.segments(self.p, a, b) if b > a else []
        if not idxs or len(idxs) > 400:
            return
        if self._seg_proj is not self.p:
            self._seg_old = {**self._seg_old, **self._seg_state}
            self._seg_proj, self._seg_state = self.p, {}
        step, total = vcache.seg_frames(self.p.fps) / self.p.fps, self.p.duration()
        self._seg_want = idxs
        self._work_out_segments(paint=False)
        for i in idxs:
            st = self._seg_state.get(i) or self._seg_old.get(i, "none")
            if st == "none":
                continue
            x0, x1 = max(self.HEADER, self.x(i * step)), self.x(min(total, (i + 1) * step))
            col = QColor(70, 190, 110) if st == "done" else QColor(230, 150, 50)
            p.fillRect(QRectF(x0, 14, max(1.0, x1 - x0 - 1), 3), col)

    def _work_out_segments(self, paint: bool = True):
        """The render bar's states, 8 ms at a time (Phase 137: with 500 clips they held the window for 0.7 s after every
        change); painted once all are known."""
        until = time.monotonic() + 0.008
        job = self.ed._render_job
        if job is not None and job.get("done") != getattr(self, "_seg_job", None):     # (one more part is ready)
            self._seg_job = job.get("done")
            for i in [i for i, st in self._seg_state.items() if st == "todo"]:
                self._seg_old[i] = self._seg_state.pop(i)
        if self._seg_proj is not self.p:
            return
        for i in getattr(self, "_seg_want", ()):
            if i in self._seg_state:
                continue
            if time.monotonic() > until:
                self._seg_more.start()
                return
            try:
                st = "none" if not vcache.heavy(self.p, i) else ("done" if vcache.cached(self.p, i) else "todo")
            except Exception:  # noqa: BLE001
                st = "none"
            self._seg_state[i] = st
        if paint:
            self.viewport().update()

    def _header_buttons(self, tr, top, th) -> dict:
        y = top + 6
        out = {"mute": QRect(self.HEADER - 52, y, 20, 20), "lock": QRect(self.HEADER - 28, y, 20, 20)}
        if tr.kind == "audio":                                    # (Phase 57)
            out["solo"] = QRect(self.HEADER - 76, y, 20, 20)
        return out

    def _paint_headers(self, p: QPainter, rows):
        p.save()
        p.setClipRect(0, self.RULER, self.HEADER, self.viewport().height() - self.RULER)
        for tr, top, th in rows:
            p.fillRect(0, top, self.HEADER, th, QColor(theme.MEDIA_PANEL))
            p.setPen(QColor(theme.MEDIA_BORDER))
            p.drawLine(self.HEADER - 1, top, self.HEADER - 1, top + th)
            p.drawLine(0, top + th - 1, self.HEADER, top + th - 1)
            p.setPen(QColor(theme.TEXT))
            f = QFont(self.font())
            f.setBold(True)
            p.setFont(f)
            p.drawText(QRect(10, top + 4, 60, 22), Qt.AlignVCenter | Qt.AlignLeft, tr.name)
            f.setBold(False)
            p.setFont(f)
            if tr.kind == "audio":                                   # (volume, balance, effects – Phase 57)
                bits = [x for x in (f"{tr.volume_db:+.1f} dB" if abs(tr.volume_db) > 0.01 else "",
                                    ss.pan_text(tr.pan) if abs(tr.pan) > 1e-3 else "",
                                    f"fx {len(tr.fx)}" if tr.fx else "") if x]
                if bits:
                    p.setPen(QColor(theme.MUTED))
                    p.drawText(QRect(10, top + 26, self.HEADER - 16, 18), Qt.AlignVCenter | Qt.AlignLeft,
                               "  ".join(bits))
            b = self._header_buttons(tr, top, th)
            if tr.kind == "video":
                icon = "eye-off-outline" if tr.muted else "eye-outline"
            else:
                icon = "volume-off" if tr.muted else "volume-high"
            colour = theme.WARN if tr.muted else theme.TEXT
            p.drawPixmap(b["mute"], theme.icon(icon, colour).pixmap(20, 20))
            p.drawPixmap(b["lock"], theme.icon("lock" if tr.locked else "lock-open-variant-outline",
                                               theme.WARN if tr.locked else theme.MUTED).pixmap(20, 20))
            if "solo" in b:
                r = QRectF(b["solo"]).adjusted(2, 2, -2, -2)
                p.setPen(QPen(QColor("#ffd84a") if tr.solo else QColor(theme.MUTED), 1))
                p.setBrush(QColor(255, 216, 74, 90) if tr.solo else Qt.NoBrush)
                p.drawRoundedRect(r, 3, 3)
                p.drawText(r, Qt.AlignCenter, "S")
                p.setBrush(Qt.NoBrush)
        p.restore()

    def _paint_clip(self, p: QPainter, c: ve.Clip, r: QRectF, selected=False, faint=False):
        m = self.p.media.get(c.media)
        if m is None:
            return
        tr = self.p.track(c.track)
        kind = "audio" if tr.kind == "audio" else m.kind
        gen = m.generated
        base = QColor(CLIP_COLOURS.get(kind, CLIP_COLOURS["video"]))
        if not gen and not self._is_there(m.path):
            base = QColor(150, 50, 50)                      # the file is missing
        if faint:
            base.setAlpha(70)
        if tr.muted:
            base = base.darker(150)
        p.fillRect(r, base)
        inner = r.adjusted(1, 1, -1, -1)
        if not faint and kind in ("video", "image") and not gen and r.width() > 30:
            pm = self.ed.thumb(m.path if kind == "video" else m.path, c.inp if kind == "video" else 0.0)
            if pm is not None and not pm.isNull():
                th = inner.height() - 16
                tw = th * pm.width() / max(1, pm.height())
                if tw < inner.width() - 4:
                    p.drawPixmap(QRectF(inner.left() + 2, inner.top() + 14, tw, th), pm, QRectF(pm.rect()))
                    if inner.width() > 2 * tw + 30 and kind == "video":
                        pm2 = self.ed.thumb(m.path, max(0.0, c.inp + c.dur - 0.1))
                        if pm2 is not None and not pm2.isNull():
                            p.drawPixmap(QRectF(inner.right() - tw - 2, inner.top() + 14, tw, th), pm2,
                                         QRectF(pm2.rect()))
        if not faint and kind == "audio" and r.width() > 4:
            self._paint_wave(p, c, m, inner)
            if c.channels != "stereo" or abs(c.pan) > 1e-3:      # (Phase 57: its own sound settings; 89: fx = a dot)
                p.setPen(QColor(255, 255, 255, 200))
                p.drawText(inner.adjusted(4, 0, -22, -2).toRect(), Qt.AlignBottom | Qt.AlignRight,
                           ss.pan_text(c.pan) if abs(c.pan) > 1e-3 else c.channels)
        if inner.width() < 12 and not selected and not c.trans:   # (Phase 137: too narrow for a word or a dot)
            p.setPen(QPen(QColor(0, 0, 0, 120), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r)
            return
        p.setPen(QColor(255, 255, 255, 230))
        label = m.label
        if gen:                                               # (Phase 54: what the title says)
            g = vtitles.look(m.kind, c.gen)
            label = {"adjust": "Adjustment",
                     "title": "T  " + str(g.get("text", "")).replace("\n", " "),
                     "shape": "◆  " + vtitles.SHAPES.get(g.get("shape"), "Shape"),
                     "color": "■  " + ("Gradient" if g.get("color2") else "Colour")}[m.kind]
            if m.kind == "color":
                sw = QColor(g.get("color", "#000"))
                p.fillRect(QRectF(inner.left() + 2, inner.top() + 16, 18, inner.height() - 20), sw)
        if c.retimed():                                       # (Phase 55: its speed)
            label += "  " + ("◀ " if c.reverse else "") + ("ramp" if c.ramp else f"{c.rate() * 100:g} %")
        pill = 0.0
        if not faint and r.width() > 40:                     # Phase 89: a dot for each kind of change on it
            from .editor_parts import DOTS, clip_kinds
            kinds = clip_kinds(self.p, c)
            if kinds:
                d, gap = 7.0, 4.0
                pw = 8 + len(kinds) * d + (len(kinds) - 1) * gap
                box = QRectF(inner.right() - pw - 3, inner.top() + 2, pw, 12)
                if box.left() > inner.left() + 20:
                    p.setRenderHint(QPainter.Antialiasing, True)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(0, 0, 0, 120))
                    p.drawRoundedRect(box, 6, 6)
                    x = box.left() + 4
                    for k in kinds:
                        dot = QRectF(x, box.top() + 2.5, d, d)
                        p.setBrush(QColor(DOTS[k]))
                        p.drawEllipse(dot)
                        self._pills.append((dot.adjusted(-2, -3, 2, 3), c.id, k))
                        x += d + gap
                    p.setBrush(Qt.NoBrush)
                    p.setRenderHint(QPainter.Antialiasing, False)
                    pill = pw + 6
        p.setPen(QColor(255, 255, 255, 230))
        p.drawText(inner.adjusted(4, 0, -4 - pill, 0).toRect(), Qt.AlignTop | Qt.AlignLeft,
                   label + (f"  {c.gain_db:+.1f} dB" if abs(c.gain_db) > 0.01 else ""))
        if c.link:
            p.setPen(QColor(255, 255, 255, 150))
            p.drawText(inner.adjusted(4, 0, -4, -2).toRect(), Qt.AlignBottom | Qt.AlignRight, "🔗")
        if not faint and tr.kind == "video" and not c.plain():          # motion: its keyframes (89: a dot says it)
            p.setPen(QPen(QColor(0, 0, 0, 160), 1))
            p.setBrush(QColor(255, 225, 120))
            y = inner.bottom() - 5
            for kt in c.key_times():
                x = self.x(kt)
                if r.left() - 1 <= x <= r.right() + 1:
                    p.drawPolygon(QPolygonF([QPointF(x, y - 4), QPointF(x + 4, y), QPointF(x, y + 4),
                                             QPointF(x - 4, y)]))
            p.setBrush(Qt.NoBrush)
        if not faint and kind == "audio" and (selected or c.vol_keys) and r.height() > 20:
            self._paint_volume(p, c, inner)
        if selected:
            p.setPen(QPen(QColor(theme.ACCENT), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r.adjusted(1, 1, -1, -1))
        else:
            p.setPen(QPen(QColor(0, 0, 0, 120), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r)

    def _paint_transitions(self, p: QPainter, rows):
        """Phase 54: each transition as a box across its cut; sound fades and cross-fades as ramps."""
        where = {tr.id: (top, th, tr.kind) for tr, top, th in rows}
        for c in self.p.clips:
            if c.track not in where:
                continue
            top, th, kind = where[c.track]
            sp = self.p.trans_span(c)
            if sp is not None and kind == "video":
                r = QRectF(self.x(sp[0]), top + th * 0.52, max(4.0, (sp[1] - sp[0]) * self.pps), th * 0.44)
                grad = QLinearGradient(r.topLeft(), r.topRight())
                grad.setColorAt(0, QColor(255, 255, 255, 40))
                grad.setColorAt(1, QColor(255, 255, 255, 170))
                p.setBrush(grad)
                p.setPen(QPen(QColor(20, 20, 20, 200), 1))
                p.drawRect(r)
                p.setPen(QPen(QColor(20, 20, 20, 160), 1))
                p.drawLine(r.bottomLeft(), r.topRight())
                if r.width() > 60:
                    p.setPen(QColor(15, 15, 15))
                    p.drawText(r.adjusted(3, 0, -3, 0).toRect(), Qt.AlignCenter,
                               ve.TRANSITIONS.get(c.trans.get("type"), ""))
        for tr, top, th in rows:
            if tr.kind != "audio":
                continue
            for sp in self.p.audio_spans(tr.id):
                for a, b, kind, _curve in sp["fades"]:
                    xa, xb = self.x(a), self.x(b)
                    y0, y1 = top + 3, top + th - 3
                    poly = QPolygonF([QPointF(xa, y1), QPointF(xb, y0), QPointF(xa, y0)]) if kind == "in" else \
                        QPolygonF([QPointF(xa, y0), QPointF(xb, y1), QPointF(xb, y0)])
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(0, 0, 0, 70))
                    p.drawPolygon(poly)
                    p.setPen(QPen(QColor(255, 255, 255, 200), 1))
                    p.drawLine(QPointF(xa, y1 if kind == "in" else y0), QPointF(xb, y0 if kind == "in" else y1))
        p.setBrush(Qt.NoBrush)

    def _paint_wave(self, p: QPainter, c: ve.Clip, m: ve.Media, r: QRectF):
        pk = self.ed.peaks(m.path)
        if pk is None or not len(pk):
            return
        mid = r.center().y() + 4
        half = (r.height() - 16) / 2
        x0 = max(r.left(), self.HEADER)
        x1 = min(r.right(), self.viewport().width())
        gain = 10 ** (c.gain_db / 20)
        path = QPainterPath()
        step = 1.0
        x = x0
        n = len(pk)
        per_px = 1 / self.pps
        while x < x1:
            t = c.inp + (x - r.left()) / self.pps
            i0 = int(t * ve.PEAKS_PER_SECOND)
            i1 = max(i0 + 1, int((t + per_px * step) * ve.PEAKS_PER_SECOND))
            if 0 <= i0 < n:
                v = float(pk[i0:min(i1, n)].max()) * gain
                # drawn on a decibel scale (−54 dB … 0 dB), like Kdenlive's, so quiet speech still shows
                hgt = (max(0.0, 1 + 20 * math.log10(v) / 54) if v > 1e-6 else 0.0) * half
                hgt = min(hgt, half)
                path.moveTo(x, mid - hgt)
                path.lineTo(x, mid + hgt)
            x += step
        p.setPen(QPen(QColor(200, 240, 215, 200), 1))
        p.drawPath(path)

    # ---- the volume line (Phase 57)
    # the height follows the square root of the loudness (0 dB half way up, +12 dB at the top): room where it
    # matters – a dip of 12 dB is a quarter of the clip's height
    def _vol_y(self, r: QRectF, db: float) -> float:
        u = 10 ** ((max(vaudio.DB_MIN, min(vaudio.DB_MAX, db)) - vaudio.DB_MAX) / 40)
        return r.bottom() - 3 - u * (r.height() - 6)

    def _vol_from_y(self, r: QRectF, y: float) -> float:
        u = (r.bottom() - 3 - y) / max(1.0, r.height() - 6)
        if u <= 10 ** ((vaudio.DB_MIN - vaudio.DB_MAX) / 40):
            return vaudio.DB_MIN
        return max(vaudio.DB_MIN, min(vaudio.DB_MAX, vaudio.DB_MAX + 40 * math.log10(min(1.0, u))))

    def _vol_clip(self, c: ve.Clip) -> ve.Clip:
        """The clip as its volume line is being dragged (or as it is)."""
        d = self.drag
        if d and d.get("kind") in ("vkey", "vgain") and d.get("clip") == c.id and d.get("obj") is not None:
            return d["obj"]
        return c

    def _paint_volume(self, p: QPainter, c: ve.Clip, r: QRectF):
        c = self._vol_clip(c)
        x0, x1 = max(r.left(), self.HEADER), min(r.right(), self.viewport().width())
        if x1 <= x0:
            return
        path = QPainterPath()
        x = x0
        first = True
        while True:
            t = max(c.start, min(c.end, self.t(x)))
            pt = QPointF(x, self._vol_y(r, c.vol_db(t)))
            path.moveTo(pt) if first else path.lineTo(pt)
            first = False
            if x >= x1:
                break
            x = min(x1, x + 3)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor(255, 196, 64), 1.5))
        p.drawPath(path)
        p.setPen(QPen(QColor(0, 0, 0, 180), 1))
        p.setBrush(QColor(255, 196, 64))
        for i, k in enumerate(c.vol_keys):
            t = c.tl_time(k[0])
            if c.start - 1e-6 <= t <= c.end + 1e-6:
                p.drawEllipse(QPointF(self.x(t), self._vol_y(r, c.gain_db + k[1])), 3.5, 3.5)
        p.setBrush(Qt.NoBrush)
        p.setRenderHint(QPainter.Antialiasing, False)

    def _vol_hit(self, c: ve.Clip, r: QRectF, pos: QPointF):
        """("key", index) on a volume keyframe, ("line", None) on the line, or None."""
        if self.p.track(c.track).kind != "audio" or r.height() <= 20 or not (c.id in self.selected or c.vol_keys):
            return None
        inner = r.adjusted(1, 1, -1, -1)
        for i, k in enumerate(c.vol_keys):
            t = c.tl_time(k[0])
            if c.start - 1e-6 <= t <= c.end + 1e-6 and math.hypot(pos.x() - self.x(t),
                                                                    pos.y() - self._vol_y(inner, c.gain_db + k[1])) <= 6:
                return ("key", i)
        t = max(c.start, min(c.end, self.t(pos.x())))
        if abs(pos.y() - self._vol_y(inner, c.vol_db(t))) <= 4:
            return ("line", None)
        return None

    def _moving_offsets(self) -> dict:
        d = self.drag
        if not d or d.get("kind") not in ("move", "trim_in", "trim_out") or not d.get("active"):
            return {}
        return {cid: d for cid in d["ids"]}

    def _ghost_rect(self, c, r, d, rows) -> QRectF | None:
        if d["kind"] == "move":
            tr = self.p.track(c.track)
            tid = c.track
            if d["dtrack"] and tr.kind == d["anchor_kind"]:
                same = self.p.tracks_of(tr.kind)
                i = [t.id for t in same].index(c.track) + d["dtrack"]
                if 0 <= i < len(same):
                    tid = same[i].id
            for t2, top, th in rows:
                if t2.id == tid:
                    return QRectF(self.x(c.start + d["dt"]), top + 2, r.width(), th - 4)
            return None
        if d["kind"] == "trim_in":
            nx = self.x(d["edge_t"])
            return QRectF(nx, r.top(), max(2.0, r.right() - nx), r.height())
        nx = self.x(d["edge_t"])
        return QRectF(r.left(), r.top(), max(2.0, nx - r.left()), r.height())

    # ---- the trim tool (Phase 137): the cut rolls, beside it one side ripples; a clip's upper half slips, its lower
    # half slides
    TRIMS = {"roll": "Roll", "ripple_out": "Ripple", "ripple_in": "Ripple", "slip": "Slip", "slide": "Slide"}

    def trim_hit(self, pos: QPointF):
        """(what, clip id) under the pointer for the trim tool, or None."""
        row = self.row_at(pos.y())
        if row is None or pos.x() < self.HEADER or row[0].locked:
            return None
        tr, top, th = row
        x = pos.x()
        cs = self.p.on_track(tr.id)
        for i, c in enumerate(cs):
            nxt = cs[i + 1] if i + 1 < len(cs) else None
            if nxt is not None and abs(nxt.start - c.end) < 1e-6 and abs(x - self.x(c.end)) <= 4:
                return "roll", c.id
        c = next((c for c in cs if self.x(c.start) <= x <= self.x(c.end)), None)
        if c is None:
            return None
        side = min(12.0, (self.x(c.end) - self.x(c.start)) / 4)
        if x - self.x(c.start) <= side:
            return "ripple_in", c.id
        if self.x(c.end) - x <= side:
            return "ripple_out", c.id
        still = self.p.media_of(c).still
        return ("slide" if pos.y() >= top + th / 2 or still else "slip"), c.id

    @staticmethod
    def do_trim(p: ve.Project, what: str, cid: str, dt: float) -> float:
        """This trim by dt seconds on project p; how far it went."""
        c = p.clip(cid)
        if what == "roll":
            return p.roll(cid, c.end + dt)
        if what == "ripple_out":
            return p.ripple_trim(cid, "out", c.end + dt)
        if what == "ripple_in":
            return p.ripple_trim(cid, "in", c.start + dt)
        return p.slip(cid, -dt) if what == "slip" else p.slide(cid, dt)

    def _trim_drag(self, d: dict, pos: QPointF):
        real = self.ed.project
        c = real.clip(d["clip"])
        dt = (pos.x() - d["x"]) / self.pps
        if d["op"] != "slip":
            at = c.start if d["op"] in ("ripple_in", "slide") else c.end
            dt += self.snapped([at + dt], ignore={g.id for g in real._same_edges(c)})
        trial = real.copy()
        try:
            gone = self.do_trim(trial, d["op"], c.id, dt)
        except ve.EditError as e:
            self.ed.say(str(e), error=True)
            return
        d["dt"] = dt
        self.trial = trial
        n = round(gone * trial.fps)
        self.ed.say(f"{self.TRIMS[d['op']]} {n:+d}")
        f = trial.frame()
        k = trial.clip(c.id)
        if d["op"] == "slip":
            a, b, la, lb = k.start, k.end - f / 2, "First", "Last"
        elif d["op"] == "slide":
            a, b, la, lb = k.start - f / 2, k.end, "Before", "After"
        else:
            cut = k.start if d["op"] == "ripple_in" else k.end
            a, b, la, lb = cut - f / 2, cut, "Out", "In"
        end = trial.duration()
        self.ed.monitor.show_pair(trial, a if a >= 0 else None, b if b < end else None, la, lb)

    # ---- mouse
    def marker_at(self, pos: QPointF) -> dict | None:
        if pos.y() >= self.RULER or pos.x() < self.HEADER or pos.y() < 11:
            return None
        near = [k for k in self.p.markers if abs(self.x(k["t"]) - pos.x()) <= 6]
        return min(near, key=lambda k: abs(self.x(k["t"]) - pos.x())) if near else None

    def viewportEvent(self, e):
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.ToolTip:                                      # (a marker's name)
            from PySide6.QtWidgets import QToolTip
            k = self.marker_at(QPointF(e.pos()))
            QToolTip.showText(e.globalPos(), k["name"] or "Marker", self.viewport()) if k else QToolTip.hideText()
            return True
        return super().viewportEvent(e)

    def mousePressEvent(self, e):
        self.setFocus()
        pos = e.position()
        if pos.y() < self.RULER and pos.x() >= self.HEADER:                 # (Phase 137: markers on the ruler)
            k = self.marker_at(pos)
            if e.button() == Qt.RightButton:
                self.ed.marker_menu(k, self.t(pos.x()), self.viewport().mapToGlobal(pos.toPoint()))
                return
            if k is not None and e.button() == Qt.LeftButton:
                self.drag = {"kind": "marker", "id": k["id"], "x": pos.x(), "active": False}
                self.ed.set_playhead(k["t"], from_timeline=True)
                return
        if pos.y() < self.RULER and pos.x() >= self.HEADER:                 # the ruler: move the playhead
            self.drag = {"kind": "scrub"}
            self.ed.monitor.drag(True)                                     # (Phase 137: a picture at once, exact after)
            self.ed.set_playhead(self.t(pos.x()), from_timeline=True)
            return
        row = self.row_at(pos.y())
        if pos.x() < self.HEADER:                                          # a track header
            if row and e.button() == Qt.LeftButton:
                tr, top, th = row
                for what, rect in self._header_buttons(tr, top, th).items():
                    if rect.contains(pos.toPoint()):
                        self.ed.toggle_track(tr.id, what)
                        return
                self.ed.select_track(tr.id)
            elif row and e.button() == Qt.RightButton:
                self.ed.track_menu(row[0], self.viewport().mapToGlobal(pos.toPoint()))
            return
        if e.button() == Qt.LeftButton:                        # Phase 89: a dot on a clip – show those settings
            for rect, cid, kind in getattr(self, "_pills", []):
                if rect.contains(pos):
                    from .editor_parts import SECTION_OF
                    self.ed._pick_group(cid)
                    cl = self.p.clip(cid)
                    self.ed.open_section("transition" if kind == "effects" and cl is not None and cl.plain()
                                         else SECTION_OF[kind])
                    return
        c, r = self.clip_at(pos)
        if e.button() == Qt.RightButton:
            if c is not None and c.id not in self.selected:
                self.set_selection(self.p.linked([c.id]))
            self.ed.context_menu(c, row[0] if row else None, self.t(pos.x()),
                                 self.viewport().mapToGlobal(pos.toPoint()))
            return
        if e.button() != Qt.LeftButton:
            return
        if self.tool == "select" and c is not None and not self.p.track(c.track).locked:
            hit = self._vol_hit(c, r, pos)                                  # (Phase 57: the volume line)
            inner = r.adjusted(1, 1, -1, -1)
            if hit and hit[0] == "key":
                if e.modifiers() & Qt.AltModifier:
                    cid, i = c.id, hit[1]
                    self.ed.apply(lambda p: p.remove_vol_key(cid, i), "Volume keyframe removed")
                    return
                self.drag = {"kind": "vkey", "clip": c.id, "index": hit[1], "obj": None, "r": inner, "x": pos.x(),
                             "y": pos.y(), "active": False}
                return
            if hit and e.modifiers() & Qt.ControlModifier:
                cid, t = c.id, max(c.start, min(c.end, self.t(pos.x())))
                db = self._vol_from_y(inner, pos.y()) - c.gain_db
                self.ed.apply(lambda p: p.set_vol_key(cid, t, db), "Volume keyframe added")
                return
            if hit and c.id in self.selected and not c.vol_keys:
                self.drag = {"kind": "vgain", "clip": c.id, "obj": None, "r": inner, "x": pos.x(), "y": pos.y(),
                             "g0": c.gain_db, "active": False}
                return
        if self.tool == "trim":
            hit = self.trim_hit(pos)
            if hit is not None:
                self.set_selection(self.p.linked([hit[1]]))
                self.ed.monitor.play(False)
                self.drag = {"kind": "trimtool", "op": hit[0], "clip": hit[1], "x": pos.x(), "active": False}
            return
        if self.tool == "razor":
            if c is not None:
                at = self.p.q(self.t(pos.x()) + self.snapped([self.t(pos.x())]))
                self.ed.apply(lambda p, cid=c.id, at=at: p.split(at, [cid]), "Cut the clip")
            return
        if c is None:
            if not e.modifiers() & Qt.ControlModifier:
                self.set_selection(set())
            self.drag = {"kind": "rubber", "origin": pos, "now": pos, "base": set(self.selected)}
            return
        alone = bool(e.modifiers() & Qt.AltModifier)        # (Phase 88: Alt+click – this part only, not its links)
        group = {c.id} if alone else self.p.linked([c.id])
        if e.modifiers() & Qt.ControlModifier:
            sel = set(self.selected)
            sel = sel - group if c.id in sel else sel | group
            self.set_selection(sel)
            return
        if c.id not in self.selected or (alone and self.selected != group):
            self.set_selection(group)
        locked = self.p.track(c.track).locked
        x = pos.x()
        if not locked and x - r.left() <= self.EDGE and r.width() > 3 * self.EDGE:
            self.drag = {"kind": "trim_in", "clip": c.id, "ids": group, "edge_t": c.start,
                         "x": x, "active": False}
        elif not locked and r.right() - x <= self.EDGE and r.width() > 3 * self.EDGE:
            self.drag = {"kind": "trim_out", "clip": c.id, "ids": group, "edge_t": c.end, "x": x,
                         "active": False}
        else:
            self.drag = {"kind": "move", "ids": set(self.selected) if alone else self.p.linked(self.selected),
                         "anchor": c.id, "x": x,
                         "y": pos.y(), "dt": 0.0, "dtrack": 0, "active": False,
                         "anchor_kind": self.p.track(c.track).kind}

    def mouseMoveEvent(self, e):
        pos = e.position()
        self.hover_t = self.t(pos.x()) if pos.x() >= self.HEADER else None
        d = self.drag
        if d is None:
            self._hover_cursor(pos)
            if self.tool == "razor":
                self.viewport().update()
            return
        if d["kind"] == "scrub":
            self.ed.set_playhead(self.t(pos.x()) + self.snapped([self.t(pos.x())]) if self.snap else
                                 self.t(pos.x()), from_timeline=True)
            return
        if d["kind"] == "rubber":
            d["now"] = pos
            rect = QRectF(d["origin"], pos).normalized()
            hit = {c.id for c in self.p.clips if (r := self.clip_rect(c)) is not None and r.intersects(rect)}
            self.set_selection(d["base"] | (self.p.linked(hit) if hit else set()))
            return
        if not d.get("active") and abs(pos.x() - d["x"]) < 3 and abs(pos.y() - d.get("y", pos.y())) < 3:
            return
        d["active"] = True
        if d["kind"] == "marker":
            t = self.t(pos.x())
            d["t"] = self.p.q(t + self.snapped([t], ignore={d["id"]}))
            self.trial = self.ed.project.copy()
            self.trial.set_marker(d["id"], t=d["t"])
            self.viewport().update()
            return
        if d["kind"] == "trimtool":
            self._trim_drag(d, pos)
            self.viewport().update()
            return
        if d["kind"] in ("vkey", "vgain"):                                  # (Phase 57)
            c = self.p.clip(d["clip"])
            q = self.p.copy()
            if d["kind"] == "vkey":
                t = max(c.start, min(c.end, self.t(pos.x())))
                db = self._vol_from_y(d["r"], pos.y()) - c.gain_db
                try:
                    q.set_vol_key(c.id, t, db, index=d["index"])
                except ve.EditError:
                    return
                d["t"], d["db"] = t, db
                self.ed.say(f"Volume {c.gain_db + db:+.1f} dB at {ve.timecode(t, self.p.fps)}")
            else:
                g = self._vol_from_y(d["r"], self._vol_y(d["r"], d["g0"]) + pos.y() - d["y"])
                g = round(max(-60.0, min(24.0, g)) * 2) / 2
                q.set_gain([c.id], g)
                d["g"] = g
                self.ed.say(f"Clip volume {g:+.1f} dB")
            d["obj"] = q.clip(c.id)
            self.viewport().update()
            return
        if d["kind"] == "move":
            clips = [self.p.clip(i) for i in d["ids"]]
            dt = (pos.x() - d["x"]) / self.pps
            dt = max(dt, -min(c.start for c in clips))
            edges = [c.start + dt for c in clips] + [c.end + dt for c in clips]
            dt += self.snapped(edges, ignore=d["ids"])
            d["dt"] = dt
            anchor_row = None
            for tr, top, th in self.rows():
                if tr.id == self.p.clip(d["anchor"]).track:
                    anchor_row = (top, th)
            row = self.row_at(pos.y())
            d["dtrack"] = 0
            if row and anchor_row and row[0].kind == d["anchor_kind"]:
                same = [t.id for t in self.p.tracks_of(d["anchor_kind"])]
                d["dtrack"] = same.index(row[0].id) - same.index(self.p.clip(d["anchor"]).track)
        else:
            t = self.t(pos.x())
            t += self.snapped([t], ignore=d["ids"])
            d["edge_t"] = self.p.q(t)
        self.viewport().update()
        if pos.x() > self.viewport().width() - 20:                        # dragging past the edge scrolls
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + 15)
        elif self.HEADER < pos.x() < self.HEADER + 20 and self.x0 > 0:
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - 15)

    def mouseReleaseEvent(self, e):
        d, self.drag = self.drag, None
        self.snap_line = None
        self.ed.monitor.drag(False)
        self.trial = None
        if not d:
            return
        if d["kind"] == "marker" and "t" in d:
            self.ed.apply(lambda p: p.set_marker(d["id"], t=d["t"]), "Marker moved")
            return
        if d["kind"] == "trimtool":
            self.ed.monitor.end_pair()
            if d.get("dt"):
                self.ed.apply(lambda p: self.do_trim(p, d["op"], d["clip"], d["dt"]), self.TRIMS[d["op"]])
            self.viewport().update()
            return
        if d["kind"] == "vkey" and d.get("active") and "t" in d:
            cid, t, db, i = d["clip"], d["t"], d["db"], d["index"]
            self.ed.apply(lambda p: p.set_vol_key(cid, t, db, index=i), "Volume keyframe moved")
        elif d["kind"] == "vgain" and d.get("active") and "g" in d:
            cid, g = d["clip"], d["g"]
            self.ed.apply(lambda p: p.set_gain([cid], g), f"Volume {g:+.1f} dB")
        elif d["kind"] == "move" and d.get("active") and (abs(d["dt"]) > 1e-6 or d["dtrack"]):
            ids, dt, dtrack, anchor = set(d["ids"]), d["dt"], d["dtrack"], d["anchor"]
            self.ed.apply(lambda p: p.move(ids, dt, dtrack, anchor), "Moved")
        elif d["kind"] in ("trim_in", "trim_out") and d.get("active"):
            cid, edge, t = d["clip"], "in" if d["kind"] == "trim_in" else "out", d["edge_t"]
            self.ed.apply(lambda p: p.trim(cid, edge, t), "Trimmed")
        self.viewport().update()

    def mouseDoubleClickEvent(self, e):
        k = self.marker_at(e.position())
        if k is not None:
            self.drag = None
            self.ed.edit_marker(k["id"])
            return
        if self.tool == "trim":
            return
        c, _r = self.clip_at(e.position())
        if c is not None:
            self.ed.set_playhead(c.start)

    def _hover_cursor(self, pos: QPointF):
        if self.tool == "trim":
            hit = self.trim_hit(pos)
            word = self.TRIMS[hit[0]] if hit else ""
            self.viewport().setCursor({"Roll": Qt.SplitHCursor, "Ripple": Qt.SizeHorCursor, "Slip": Qt.OpenHandCursor,
                                       "Slide": Qt.SizeAllCursor}.get(word, Qt.ArrowCursor))
            if word != self._trim_word:
                self._trim_word = word
                self.ed.say(word)
            return
        if self.tool == "razor" and pos.x() >= self.HEADER and pos.y() >= self.RULER:
            self.viewport().setCursor(Qt.SplitHCursor)
            return
        c, r = self.clip_at(pos)
        hit = self._vol_hit(c, r, pos) if c is not None and self.tool == "select" else None
        if hit and hit[0] == "key":
            self.viewport().setCursor(Qt.PointingHandCursor)
        elif hit and (c.id in self.selected and not c.vol_keys):
            self.viewport().setCursor(Qt.SizeVerCursor)
        elif c is not None and r.width() > 3 * self.EDGE and (pos.x() - r.left() <= self.EDGE
                                                              or r.right() - pos.x() <= self.EDGE):
            self.viewport().setCursor(Qt.SizeHorCursor)
        elif c is not None:
            self.viewport().setCursor(Qt.OpenHandCursor)
        else:
            self.viewport().setCursor(Qt.ArrowCursor)

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            self.set_zoom(self.pps * (1.2 ** (d / 120)), e.position().x())
        elif e.modifiers() & Qt.ShiftModifier:
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - d // 2)
        else:
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - d)
        e.accept()

    def event(self, e):
        # Ctrl+C / Ctrl+V are copy / paste of clips here (not the main window's "paste a link")
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.ShortcutOverride and (e.matches(QKeySequence.Copy) or e.matches(QKeySequence.Paste)):
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        if e.matches(QKeySequence.Copy):
            self.ed.copy_clips()
        elif e.matches(QKeySequence.Paste):
            self.ed.paste_clips()
        else:
            super().keyPressEvent(e)

    # ---- dropping files / bin clips
    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasFormat(MIME) or md.hasUrls() or md.hasFormat(MIME_TRANS) or md.hasFormat(MIME_GEN):
            e.acceptProposedAction()
            if md.hasUrls():
                vhelper.warm()                                     # (30 Dec 2026: ready to read it when it is dropped)

    def dragMoveEvent(self, e):
        pos = e.position()
        row = self.row_at(pos.y())
        md = e.mimeData()
        if row is None or pos.x() < self.HEADER:
            self.drop_ghost = None
            self.drop_trans = None
            if md.hasUrls():                          # (30 Dec 2026: beside the tracks – into the project's files)
                e.acceptProposedAction()
            self.viewport().update()
            return
        if md.hasFormat(MIME_TRANS):                  # (Phase 54: onto the cut nearest the pointer)
            t = self.t(pos.x())
            c = self.p.cut_near(row[0].id, t, max(0.6, 24 / self.pps))
            if c is None:
                c = next((x for x in self.p.clips if x.track == row[0].id and x.start <= t < x.end), None)
            self.drop_trans = (row[0].id, c.id) if c is not None else None
            self.drop_ghost = None
            e.acceptProposedAction()
            self.viewport().update()
            return
        if md.hasFormat(MIME_GEN) and row[0].kind != "video":
            self.drop_ghost = None
            self.viewport().update()
            return
        dur = 5.0
        if md.hasFormat(MIME):
            ids = bytes(md.data(MIME)).decode().split(",")
            m = self.p.media.get(ids[0])
            if m is not None:
                dur = m.duration if m.kind != "image" else ve.IMAGE_SECONDS
        t = self.t(pos.x())
        t += self.snapped([t, t + dur])
        self.drop_ghost = (row[0].id, self.p.q(t), dur)
        e.acceptProposedAction()
        self.viewport().update()

    def dragLeaveEvent(self, e):
        self.drop_ghost = None
        self.drop_trans = None
        self.snap_line = None
        self.viewport().update()

    def dropEvent(self, e):
        ghost, self.drop_ghost = self.drop_ghost, None
        trans, self.drop_trans = self.drop_trans, None
        self.snap_line = None
        self.viewport().update()
        md = e.mimeData()
        if md.hasFormat(MIME_TRANS):
            if trans is not None:
                self.ed.transition_here(bytes(md.data(MIME_TRANS)).decode(), [trans[1]])
                e.acceptProposedAction()
            return
        if ghost is None:
            if drops.files_in(md):
                self.ed.take_files(drops.files_in(md))
                e.acceptProposedAction()
            return
        tid, t, _d = ghost
        if md.hasFormat(MIME_GEN):
            self.ed.add_generator(bytes(md.data(MIME_GEN)).decode(), tid, t)
        elif md.hasFormat(MIME):
            self.ed.place_media(bytes(md.data(MIME)).decode().split(","), tid, t)
        elif md.hasUrls():
            self.ed.take_files([u.toLocalFile() for u in md.urls() if u.isLocalFile()], place=(tid, t))
        e.acceptProposedAction()

    # ---- selection
    def set_selection(self, ids: set):
        self.selected = set(ids)
        self.viewport().update()
        self.ed.selection_changed()


class PasteDialog(QDialog):
    """Which settings of the copied clip to paste (Phase 137); what it doesn't have can't be ticked."""

    def __init__(self, have: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Paste attributes")
        lay = QVBoxLayout(self)
        self.boxes = {}
        for k, label in ve.Project.ATTRIBUTES.items():
            b = QCheckBox(label)
            b.setEnabled(k in have)
            b.setChecked(k in have)
            lay.addWidget(b)
            self.boxes[k] = b
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Paste")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        for b in self.boxes.values():
            b.toggled.connect(lambda _on: bb.button(QDialogButtonBox.Ok).setEnabled(bool(self.chosen())))

    def chosen(self) -> list[str]:
        return [k for k, b in self.boxes.items() if b.isEnabled() and b.isChecked()]


# ====================================================================== export dialog
class ExportDialog(QDialog):
    def __init__(self, editor, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export the video")
        p = editor.project
        self.preset = QComboBox()
        for key, (label, _ext) in ve.PRESETS.items():
            self.preset.addItem(label, key)
        self.quality = QComboBox()
        for label, v in (("High (bigger file)", "high"), ("Good", "good"), ("Small file", "small")):
            self.quality.addItem(label, v)
        self.quality.setCurrentIndex(1)
        self.size = QComboBox()
        self.size.addItem(f"As the project ({p.width} × {p.height})", None)
        for label, w, h in SIZES:
            if (w, h) != (p.width, p.height):
                self.size.addItem(label, (w, h))
        self.rate = QComboBox()
        self.rate.addItem(f"As the project ({p.fps:g} fps)", None)
        for r in RATES:
            if abs(r - p.fps) > 1e-3:
                self.rate.addItem(f"{r:g} fps", r)
        self.gpu = QCheckBox("Use the graphics card (much faster, if it has a video encoder)")
        from ..converter import gpu_known                     # Phase 95: one GPU setting, said honestly
        known = gpu_known()
        try:
            from .. import config as _cfg
            self.gpu.setChecked(bool(_cfg.load().use_gpu) and known != ())
        except Exception:  # noqa: BLE001
            pass
        self._no_gpu = known == ()
        if self._no_gpu:
            self.gpu.setText("Use the graphics card (not available on this PC)")
        self.loud = QComboBox()
        for _k, (label, v) in vaudio.LOUDNESS.items():
            self.loud.addItem(label, v)
        self.loud.setToolTip("Loudness")
        want = (p.quick or {}).get("loud")                   # (Phase 88: Quick edit's "Even loudness" kept)
        if want is not None:
            i = self.loud.findData(float(want))
            self.loud.setCurrentIndex(max(0, i))
        self.range = QComboBox()
        self.range.addItem(f"The whole timeline ({ve.timecode(p.duration(), p.fps)})", None)
        if p.zone:
            a, b = p.zone
            self.range.addItem(f"The zone {ve.timecode(a, p.fps)} – {ve.timecode(b, p.fps)}", tuple(p.zone))
            self.range.setCurrentIndex(1)
        f = QFormLayout()
        f.addRow("Format", self.preset)
        f.addRow("Quality", self.quality)
        f.addRow("Size", self.size)
        f.addRow("Frame rate", self.rate)
        f.addRow("Part", self.range)
        f.addRow("Loudness", self.loud)
        f.addRow("", self.gpu)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Export…")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(f)
        lay.addWidget(bb)
        self.preset.currentIndexChanged.connect(self._kind)
        self._kind()

    def _kind(self, *_a):
        video = self.preset.currentData() not in ("mp3", "wav")
        for w in (self.quality, self.size, self.rate, self.gpu):
            w.setEnabled(video)
        self.gpu.setEnabled(video and self.preset.currentData() in ("mp4_h264", "mp4_h265") and not self._no_gpu)

    def options(self) -> dict:
        return {"preset": self.preset.currentData(), "quality": self.quality.currentData(),
                "size": self.size.currentData(), "fps": self.rate.currentData(), "gpu": self.gpu.isChecked(),
                "zone": self.range.currentData(), "loudness": self.loud.currentData()}


# ====================================================================== the editor
class EditorTab(QWidget, Stepwise):
    not_here = Signal(list)                     # 30 Dec 2026: dropped files the Editor can't use

    def __init__(self, settings: Settings, parent=None, in_steps: bool = False):
        """Phase 140 (freezes.log: 14 stops of 1.0–1.4 s on 26 Dec): the Editor is made in small steps. `in_steps`: only
        the first one now, the others by `make_more()` – until `made` is True nothing else may use it."""
        super().__init__(parent)
        if in_steps:
            self.hide()                                            # (never shown half-made)
        self.start_making(self._make(settings), in_steps)

    def _make(self, settings: Settings):
        init_ui_relay()
        self.s = settings
        vcache.BASE = cache_dir()                                  # (Phase 58: proxies and the render cache)
        vtemplates.BASE = cache_dir()                              # (Phase 59: templates and presets)
        self.keeper = vkeep.Keeper(cache_dir())                    # (Phase 137: autosave and the last ten versions)
        self._unkept = 0.0
        self._proxy_q: list = []
        self._proxy_now = None
        self._proxy_pct: dict = {}
        self._proxy_stop = threading.Event()
        self._render_job: dict | None = None
        self.project = ve.Project.new()
        self.playhead = 0.0
        self.undo_stack: list[dict] = []
        self.redo_stack: list[dict] = []
        self.dirty = False
        self.clipboard: list[dict] = []
        self._thumbs: dict = {}                    # (file, moment) -> its small picture; the ones used last stay
        self._thumbs_made = 0                      # (counts up: the timeline is drawn again when one arrives)
        self._peaks: dict = {}
        self._pending: set = set()
        self._pool = ThreadPoolExecutor(max_workers=2)
        self._preview_token = 0
        self._export_stop: threading.Event | None = None
        self._restore_checked = False

        # ---- top bar
        def tb(icon, tip, fn, text=""):
            b = QToolButton()
            b.setIcon(theme.icon(icon))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            if text:
                b.setText(text)
                b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.clicked.connect(fn)
            return b
        self.new_b = tb("file-outline", "New project", self.new_project, "New")
        self.open_b = tb("folder-open-outline", "Open a project (Ctrl+O)", self.open_project, "Open…")
        self.save_b = tb("content-save-outline", "Save the project (Ctrl+S)", self.save_project, "Save")
        self.saveas_b = tb("content-save-edit-outline", "Save the project under another name",
                           lambda: self.save_project(as_new=True))
        self.import_b = tb("file-video-outline", "Add media (Ctrl+I)",
                           self.import_dialog, "Add media…")
        self.undo_b = tb("undo", "Undo (Ctrl+Z)", self.undo)
        self.redo_b = tb("redo", "Redo (Ctrl+Y)", self.redo)
        self.export_b = QPushButton(theme.icon("export-variant", "ON_ACCENT"), "Export…", objectName="primary")
        self.export_b.setToolTip("Export (Ctrl+Enter)")
        self.export_b.clicked.connect(self.export_dialog)
        self.export_b.setFocusPolicy(Qt.NoFocus)
        self.otio_b = tb("swap-horizontal", "Exchange with other editors",
                         lambda: None, "Exchange")
        self.otio_b.setPopupMode(QToolButton.InstantPopup)
        self.otio_b.setMenu(self._exchange_menu())
        self.new_b.setPopupMode(QToolButton.MenuButtonPopup)        # (Phase 59: new from a template)
        self.new_b.setToolTip("New project (Ctrl+N)")
        self.new_b.setMenu(self._new_menu())
        self.profile_l = QLabel("", objectName="hint")
        # Phase 89 – one row: the project (its menu), Save, Undo / Redo · the workspaces · Add media, Export
        from .editor_parts import WorkspaceBar
        self.project_b = QToolButton(objectName="projectMenu")
        self.project_b.setText("New project")
        self.project_b.setToolTip("Project")
        self.project_b.setPopupMode(QToolButton.InstantPopup)
        self.project_b.setFocusPolicy(Qt.NoFocus)
        pm = QMenu(self)
        pm.addAction(theme.icon("file-outline"), "New project (Ctrl+N)", self.new_project)
        tmpl = self.new_b.menu()
        tmpl.setTitle("New from a template")
        tmpl.setIcon(theme.icon("file-star-outline"))
        pm.addMenu(tmpl)
        pm.addAction(theme.icon("folder-open-outline"), "Open… (Ctrl+O)", self.open_project)
        pm.addSeparator()
        pm.addAction(theme.icon("content-save-outline"), "Save (Ctrl+S)", self.save_project)
        pm.addAction(theme.icon("content-save-edit-outline"), "Save as…", lambda: self.save_project(as_new=True))
        self.versions_menu = pm.addMenu(theme.icon("restore"), "Earlier versions")      # (Phase 137)
        self.versions_menu.aboutToShow.connect(lambda: self._fill_versions(self.versions_menu))
        self._fill_versions(self.versions_menu)
        pm.addSeparator()
        ex = self.otio_b.menu()
        ex.setTitle("Exchange with other editors")
        ex.setIcon(theme.icon("swap-horizontal"))
        pm.addMenu(ex)
        pm.addSeparator()
        pm.addAction(theme.icon("cog-outline"), "Project settings (size, frame rate…)", self.show_project_settings)
        self.project_b.setMenu(pm)
        self.project_menu = pm
        for b in (self.new_b, self.open_b, self.saveas_b, self.otio_b):   # (in the project menu now)
            b.hide()
        self.ws_bar = WorkspaceBar()
        self.ws_bar.chosen.connect(self.show_workspace)
        self.workspace = "edit"
        self.export_b.setText("Export")
        self.export_b.clicked.disconnect()
        self.export_b.clicked.connect(lambda: self.show_workspace("export"))
        self.import_b.setText("Add media")
        top = QHBoxLayout()
        top.setSpacing(4)
        top.addWidget(self.project_b)
        top.addWidget(self.profile_l)
        top.addSpacing(6)
        for w in (self.save_b, self.undo_b, self.redo_b):
            top.addWidget(w)
        for w in (self.new_b, self.open_b, self.saveas_b, self.otio_b):
            top.addWidget(w)
        top.addSpacing(12)
        top.addWidget(self.ws_bar)
        top.addSpacing(12)
        top.addStretch(1)
        top.addWidget(self.import_b)
        top.addWidget(self.export_b)

        # ---- bin
        self.bin = MediaBin(self)
        self.bin.itemDoubleClicked.connect(lambda it: self.place_media([it.data(Qt.UserRole)], None, None))
        self.bin.files_dropped.connect(self.take_files)
        self.bin.setContextMenuPolicy(Qt.CustomContextMenu)
        self.bin.customContextMenuRequested.connect(self._bin_menu)
        binw = QWidget()
        bl = QVBoxLayout(binw)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(self.bin, 1)
        bl.addWidget(moved_to_help())

        # ---- monitor + transport
        self.monitor = Monitor()
        self.tc = QLabel("00:00:00:00 / 00:00:00:00")
        self.tc.setStyleSheet("font-family: Consolas, monospace; font-size: 11pt;")

        def mb(icon, tip, fn):
            b = QToolButton(objectName="tight")                 # (Phase 86: slimmer – it fits a laptop screen)
            b.setIcon(theme.icon(icon))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            return b
        self.play_b = mb("play", "Play / pause (Space)", self.toggle_play)
        self.play_b.setObjectName("playMain")                    # (Phase 89: the one big round button)
        self.play_b.setIcon(theme.icon("play", "ON_ACCENT"))
        trans = QHBoxLayout()
        to_start = mb("skip-previous", "To the start (Home)", lambda: self.set_playhead(0))
        to_end = mb("skip-next", "To the end (End)", lambda: self.set_playhead(self.project.duration()))
        for w in (to_start,
                  mb("chevron-double-left", "Previous edit point (↑)", lambda: self.jump_edit(-1)),
                  mb("chevron-left", "One frame back (←)", lambda: self.step(-1)), self.play_b,
                  mb("chevron-right", "One frame on (→)", lambda: self.step(1)),
                  mb("chevron-double-right", "Next edit point (↓)", lambda: self.jump_edit(1)), to_end):
            trans.addWidget(w)
            ready.needs(w, self._has_clips, "Add a clip to the timeline first")    # Phase 88: "not available yet"
        trans.addSpacing(10)
        trans.addWidget(self.tc)
        trans.addStretch()
        zone = [mb("contain-start", "Zone start here (I)", lambda: self.set_zone(0)),
                mb("contain-end", "Zone end here (O)", lambda: self.set_zone(1)),
                mb("close-box-outline", "Clear the zone", lambda: self.set_zone(None)),
                mb("bookmark-plus-outline", "Marker here (M)", self.add_marker)]
        for w in zone:
            trans.addWidget(w)
        # (Phase 86: a narrow window – these go into the ⋯ menu, so the time and Play always show)
        self.trans_more = mb("dots-horizontal", "More", lambda: None)
        self.trans_more.setPopupMode(QToolButton.InstantPopup)
        more_m = QMenu(self)
        more_m.addAction(theme.icon("skip-previous"), "To the start (Home)", lambda: self.set_playhead(0))
        more_m.addAction(theme.icon("skip-next"), "To the end (End)",
                         lambda: self.set_playhead(self.project.duration()))
        more_m.addSeparator()
        more_m.addAction(theme.icon("contain-start"), "Zone start here (I)", lambda: self.set_zone(0))
        more_m.addAction(theme.icon("contain-end"), "Zone end here (O)", lambda: self.set_zone(1))
        more_m.addAction(theme.icon("close-box-outline"), "Clear the zone", lambda: self.set_zone(None))
        more_m.addAction(theme.icon("bookmark-plus-outline"), "Marker here (M)", self.add_marker)
        self.trans_more.setMenu(more_m)
        self.trans_more.hide()
        trans.addWidget(self.trans_more)
        self._overflow = [to_start, to_end] + zone
        if self.monitor.comp:
            trans.addSpacing(8)
            self.guides_b = mb("grid", "Guides", self._guides_toggled)
            self.guides_b.setCheckable(True)
            self.quality_c = QComboBox()
            for label, q in (("Full", 1.0), ("Half", 0.5), ("Quarter", 0.25)):
                self.quality_c.addItem(label, q)
            self.quality_c.setToolTip("Preview quality")
            self.quality_c.setFocusPolicy(Qt.NoFocus)
            self.quality_c.activated.connect(self._quality_chosen)
            trans.addWidget(self.guides_b)
            self._guides_act = more_m.addAction(theme.icon("grid"), "Guides", lambda: self.guides_b.click())
            self._guides_act.setCheckable(True)
            more_m.aboutToShow.connect(lambda: self._guides_act.setChecked(self.guides_b.isChecked()))
            self._overflow.append(self.guides_b)
            trans.addWidget(self.quality_c)
            self._overflow.append(self.quality_c)               # (Phase 89: narrow – in the ⋯ menu too)
            qm = more_m.addMenu(theme.icon("quality-high"), "Preview quality")
            for i in range(self.quality_c.count()):
                qa = qm.addAction(self.quality_c.itemText(i), lambda i=i: (self.quality_c.setCurrentIndex(i),
                                                                          self._quality_chosen(i)))
                qa.setCheckable(True)
            qm.aboutToShow.connect(lambda m=qm: [a.setChecked(k == self.quality_c.currentIndex())
                                                 for k, a in enumerate(m.actions())])
            self.scopes_b = mb("chart-bell-curve", "Scopes",
                               lambda: self._scopes_toggled())
            self.scopes_b.setCheckable(True)
            trans.addWidget(self.scopes_b)
        self.pop_b = mb("open-in-new", "Pop out the picture", self.pop_monitor)   # Phase 89: a second screen
        self.pop_b.setCheckable(True)
        trans.addWidget(self.pop_b)
        self._overflow.append(self.pop_b)
        more_m.addAction(theme.icon("open-in-new"), "Pop out the picture", lambda: self.pop_b.click())
        self.place_b = mb("dock-right", "Where the controls are", lambda: None)      # 30 Dec 2026 (the Colour page only)
        self.place_b.setPopupMode(QToolButton.InstantPopup)
        place_m = QMenu(self)
        self.place_acts = {}
        for key, icon, text in (("right", "dock-right", "Controls on the right"), ("below", "dock-bottom", "Controls below")):
            a = place_m.addAction(theme.icon(icon), text, lambda key=key: self.set_colour_place(key))
            a.setCheckable(True)
            self.place_acts[key] = a
        place_m.aboutToShow.connect(lambda: [a.setChecked(k == self.colour_place()) for k, a in self.place_acts.items()])
        self.place_b.setMenu(place_m)
        self.place_b.hide()
        trans.addWidget(self.place_b)
        self.big_b = mb("arrow-expand-all", "Big picture (`)", self.big_picture)
        self.big_b.setCheckable(True)
        trans.addWidget(self.big_b)
        self.full_b = mb("fullscreen", "Full screen (Ctrl+`)", self.full_screen)       # 30 Dec 2026
        trans.addWidget(self.full_b)
        self._overflow.append(self.full_b)
        more_m.addAction(theme.icon("fullscreen"), "Full screen (Ctrl+`)", self.full_screen)
        self.monitor.picked.connect(self._monitor_picked)
        self.monitor.activated.connect(self._monitor_activated)
        self.monitor.motion_done.connect(self._motion_from_monitor)
        self.monitor.told.connect(self.say)                       # (Phase 137: "The preview was restarted")
        monw = QWidget()
        ml = QVBoxLayout(monw)
        ml.setContentsMargins(0, 0, 0, 0)
        self.scopes = ScopesView()
        self.scopes.hide()
        mon_row = QSplitter()
        self.mon_row = mon_row
        mon_row.addWidget(self.monitor)
        mon_row.addWidget(self.scopes)
        mon_row.setStretchFactor(0, 3)
        mon_row.setStretchFactor(1, 1)
        ml.addWidget(mon_row, 1)
        from .frame_walk import FrameWalk
        self.walk = FrameWalk(self)                               # 30 Dec 2026: frame by frame, where no timeline is
        self.walk.hide()
        ml.addWidget(self.walk)
        self.trans_bar = Squeeze(trans, compact=self._transport_compact)
        ml.addWidget(self.trans_bar)
        self.under = QVBoxLayout()                                # (the clips of the Colour page, controls at the right)
        ml.addLayout(self.under)
        self.monitor.painted.connect(self.scopes.show_frame)
        yield

        # Phase 140: the empty frames are put together first and everything is made inside them. Made the other way round,
        # the clip's panel (330 controls) was styled again at each of the six frames it was put into – 0.6 of the 1.0 s.
        self.left_stack = QStackedWidget()
        self.right_stack = QStackedWidget()
        top_split = QSplitter()
        top_split.addWidget(self.left_stack)
        top_split.addWidget(monw)
        top_split.addWidget(self.right_stack)
        top_split.setStretchFactor(1, 1)
        top_split.setChildrenCollapsible(False)
        self.top_split = top_split
        self.bottom_stack = QStackedWidget()
        main = QSplitter(Qt.Vertical)
        main.addWidget(top_split)
        main.addWidget(self.bottom_stack)
        main.setStretchFactor(0, 3)
        main.setStretchFactor(1, 2)
        main.setChildrenCollapsible(False)
        self.main_split = main
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.top_bar = Squeeze(top, [self.import_b])
        lay.addWidget(self.top_bar)
        lay.addWidget(main, 1)
        yield

        # ---- properties
        self.props = QStackedWidget()
        self.right_stack.addWidget(self.props)
        proj_scroll = QScrollArea()                                # (Phase 58: it grew – it scrolls)
        proj_scroll.setWidgetResizable(True)
        proj_scroll.setFrameShape(QFrame.NoFrame)
        proj_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.props.addWidget(proj_scroll)
        proj_scroll.setWidget(self._project_panel())
        yield
        clip_scroll = QScrollArea()
        clip_scroll.setWidgetResizable(True)
        clip_scroll.setFrameShape(QFrame.NoFrame)
        clip_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.props.addWidget(clip_scroll)
        yield from self._clip_panel(clip_scroll)
        self.props.setMinimumWidth(352)        # (Phase 57: the clip panel fits without being cut; 86: its cards)

        # Phase 89 – the workspaces: what is left, right and under the picture changes with the job
        from .editor_spaces import AudioPanel, CaptionsPanel, ColourClips, ColourDock, ExportPanel, TextPanel, scroll
        lib = self._effects_tabs(binw)
        self.audio_panel = AudioPanel(self)
        self.text_panel = TextPanel(self)
        self.export_panel = ExportPanel(self)
        self.captions_panel = CaptionsPanel(self)
        yield
        self.left_stack.addWidget(lib)
        self.left_stack.addWidget(self.mixer)
        self.left_stack.addWidget(self.captions_panel)
        self.colour_clips = ColourClips(self)
        self.left_stack.addWidget(self.colour_clips)
        for w in (self.audio_panel, self.text_panel, self.export_panel):
            self.right_stack.addWidget(scroll(w))
        self.colour_side = QWidget()                               # (30 Dec 2026: the colour controls right of the picture)
        side_lay = QVBoxLayout(self.colour_side)
        side_lay.setContentsMargins(0, 0, 0, 0)
        self.colour_side_scroll = scroll(self.colour_side)
        self.right_stack.addWidget(self.colour_side_scroll)
        self.right_stack.setMinimumWidth(352)
        yield

        # ---- timeline + its toolbar
        self.timeline = Timeline(self)
        self.tools = QButtonGroup(self)
        sel_b = tb("cursor-default-outline", "Select and move (S)", lambda: self.set_tool("select"), "Select")
        razor_b = tb("content-cut", "Razor (X)", lambda: self.set_tool("razor"), "Razor")
        trim_b = tb("arrow-split-vertical", "Trim: roll, ripple, slip, slide (T)", lambda: self.set_tool("trim"), "Trim")
        self.trim_tool_b = trim_b
        for b in (sel_b, razor_b, trim_b):
            b.setCheckable(True)
            self.tools.addButton(b)
        sel_b.setChecked(True)
        self.sel_tool_b, self.razor_tool_b = sel_b, razor_b
        self.snap_b = tb("magnet", "Snap", self._snap_toggled, "Snap")
        self.snap_b.setCheckable(True)
        self.snap_b.setChecked(True)
        split_b = tb("scissors-cutting", "Cut (Shift+R)",
                     self.split_at_playhead, "Cut")
        ripple_b = tb("delete-sweep-outline", "Ripple delete (Shift+Del)",
                      lambda: self.delete_selected(ripple=True), "Ripple delete")
        track_b = QToolButton()
        track_b.setIcon(theme.icon("table-row-plus-after"))
        track_b.setText("Track")
        track_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        track_b.setPopupMode(QToolButton.InstantPopup)
        track_b.setFocusPolicy(Qt.NoFocus)
        tm = QMenu(self)
        tm.addAction("Add a video track", lambda: self.apply(lambda p: p.add_track("video"), "Added a video track"))
        tm.addAction("Add an audio track", lambda: self.apply(lambda p: p.add_track("audio"), "Added an audio track"))
        track_b.setMenu(tm)
        zoom_out = tb("magnify-minus-outline", "Zoom out (−, Ctrl + wheel)", lambda: self.timeline.set_zoom(
            self.timeline.pps / 1.5))
        zoom_in = tb("magnify-plus-outline", "Zoom in (+, Ctrl + wheel)", lambda: self.timeline.set_zoom(
            self.timeline.pps * 1.5))
        fit_b = tb("arrow-expand-horizontal", "Show the whole timeline", self.timeline.fit, "Fit")
        smart_b = QToolButton()
        smart_b.setIcon(theme.icon("auto-fix"))
        smart_b.setText("Auto")
        smart_b.setToolTip("Auto tools")
        smart_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        smart_b.setPopupMode(QToolButton.InstantPopup)
        smart_b.setFocusPolicy(Qt.NoFocus)
        smart_b.setMenu(self._smart_menu())
        self.smart_b = smart_b
        sound_b = QToolButton()
        sound_b.setIcon(theme.icon("tune-vertical"))
        sound_b.setText("Sound")
        sound_b.setToolTip("Sound")
        sound_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        sound_b.setPopupMode(QToolButton.InstantPopup)
        sound_b.setFocusPolicy(Qt.NoFocus)
        sound_b.setMenu(self._sound_menu())
        self.sound_b = sound_b
        render_b = QToolButton()
        render_b.setIcon(theme.icon("play-box-outline"))
        render_b.setText("Render")
        render_b.setToolTip("Render (Shift+Enter)")
        render_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        render_b.setPopupMode(QToolButton.MenuButtonPopup)
        render_b.setFocusPolicy(Qt.NoFocus)
        render_b.clicked.connect(lambda: self.render_parts("zone"))
        render_b.setMenu(self._render_menu())
        self.render_b = render_b
        ready.needs(render_b, self._has_clips, "Add a clip to the timeline first")
        tl_bar = QHBoxLayout()
        for w in (sel_b, razor_b, trim_b, self.snap_b, split_b, ripple_b, track_b, smart_b, sound_b, render_b):
            tl_bar.addWidget(w)
        tl_bar.addSpacing(8)
        self.chips = QHBoxLayout()                      # Phase 89: what the whole project has (a click goes there)
        self.chips.setSpacing(4)
        tl_bar.addLayout(self.chips)
        self._chip_key = None
        tl_bar.addStretch()
        self.status = QLabel("", objectName="hint")
        tl_bar.addWidget(self.status)
        tl_bar.addSpacing(10)
        for w in (zoom_out, zoom_in, fit_b):
            tl_bar.addWidget(w)
        self.status.setMinimumWidth(0)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)   # (a long message never widens it)
        self.tl_bar = Squeeze(tl_bar, [sel_b, razor_b, trim_b, self.snap_b, split_b, ripple_b, track_b, smart_b, sound_b,
                                       render_b, fit_b])
        tlw = QWidget()
        tll = QVBoxLayout(tlw)
        tll.setContentsMargins(0, 0, 0, 0)
        tll.setSpacing(2)
        tll.addWidget(self.tl_bar)
        tll.addWidget(self.timeline, 1)

        # ---- export progress
        self.ex_bar = QFrame(objectName="card")
        el = QHBoxLayout(self.ex_bar)
        el.setContentsMargins(10, 4, 10, 4)
        self.ex_label = QLabel("")
        self.ex_prog = QProgressBar()
        self.ex_prog.setMaximumHeight(14)
        self.ex_stop = QPushButton("Stop")
        self.ex_stop.clicked.connect(self._stop_export)
        self.ex_open = QPushButton(theme.icon("open-in-app"), "Open")
        self.ex_folder = QPushButton(theme.icon("folder-open-outline"), "Show in folder")
        for w in (self.ex_label, self.ex_prog, self.ex_stop, self.ex_open, self.ex_folder):
            el.addWidget(w, 1 if w is self.ex_prog else 0)
        self.ex_bar.hide()
        self._export_out = ""
        self.ex_open.clicked.connect(lambda: self._open_export(False))
        self.ex_folder.clicked.connect(lambda: self._open_export(True))

        self.bottom_stack.addWidget(tlw)
        self.colour_dock = ColourDock(self)
        self.bottom_stack.addWidget(self.colour_dock)
        lay.addWidget(self.ex_bar)
        top_split.setSizes([284, 622, 352])
        main.setSizes([430, 330])
        yield
        theme.style_lists(self)
        yield

        # ---- keys (Kdenlive's where it has them; Phase 63: changeable in Settings → Help & tips)
        from .. import app_keys as ak

        def key(action, fn, widget=None, ctx=Qt.WidgetWithChildrenShortcut):
            ak.bind(widget or self, self.s, action, fn, ctx)
        key("editor.play", self.toggle_play)
        key("editor.big_picture", lambda: self.big_picture(not self.big))
        key("editor.full_screen", self.full_screen)
        key("editor.undo", self.undo)
        key("editor.redo", self.redo)
        key("editor.save", self.save_project)
        key("editor.open", self.open_project)
        key("editor.import", self.import_dialog)
        key("editor.export", lambda: self.show_workspace("export"))
        key("editor.render_zone", lambda: self.render_parts("zone"))
        key("editor.dissolve", lambda: self.transition_here("dissolve"))
        for w in (self.timeline, self.monitor):
            key("editor.frame_back", lambda: self.step(-1), w)
            key("editor.frame_fwd", lambda: self.step(1), w)
            key("editor.nudge_back", lambda: self.set_playhead(self.playhead - 1), w)
            key("editor.nudge_fwd", lambda: self.set_playhead(self.playhead + 1), w)
            key("editor.edit_prev", lambda: self.jump_edit(-1), w)
            key("editor.edit_next", lambda: self.jump_edit(1), w)
            key("editor.start", lambda: self.set_playhead(0), w)
            key("editor.end", lambda: self.set_playhead(self.project.duration()), w)
            key("editor.zone_in", lambda: self.set_zone(0), w)
            key("editor.zone_out", lambda: self.set_zone(1), w)
            key("editor.shuttle_back", lambda: self.shuttle(-1), w)             # (Phase 137)
            key("editor.shuttle_stop", lambda: self.shuttle(0), w)
            key("editor.shuttle_fwd", lambda: self.shuttle(1), w)
            key("editor.marker", self.add_marker, w)
            key("editor.marker_prev", lambda: self.jump_marker(-1), w)
            key("editor.marker_next", lambda: self.jump_marker(1), w)
        key("editor.tool_trim", lambda: self.set_tool("trim"), self.timeline)
        key("editor.paste_attributes", self.paste_attributes, self.timeline)
        key("editor.delete", lambda: self.delete_selected(False), self.timeline)
        key("editor.ripple_delete", lambda: self.delete_selected(True), self.timeline)
        key("editor.cut", self.split_at_playhead, self.timeline)
        key("editor.tool_select", lambda: self.set_tool("select"), self.timeline)
        key("editor.tool_razor", lambda: self.set_tool("razor"), self.timeline)
        key("editor.zoom_in", lambda: self.timeline.set_zoom(self.timeline.pps * 1.5), self.timeline)
        key("editor.zoom_out", lambda: self.timeline.set_zoom(self.timeline.pps / 1.5), self.timeline)
        key("editor.trim_in", lambda: self.trim_to_playhead("in"), self.timeline)
        key("editor.trim_out", lambda: self.trim_to_playhead("out"), self.timeline)
        key("editor.select_all", lambda: self.timeline.set_selection({c.id for c in self.project.clips}), self.timeline)

        self._poll = QTimer(self, interval=40)
        self._poll.timeout.connect(self._follow_playback)
        self._poll.start()
        self._preview_timer = QTimer(self, singleShot=True, interval=120)
        self._preview_timer.timeout.connect(self._rebuild_preview)
        self._auto_timer = QTimer(self, singleShot=True, interval=4000)
        self._auto_timer.timeout.connect(self._auto_render)
        if self.s.editor_gpu_decode:                               # (Phase 58: find the graphics card's decoder)
            run_in_thread(vcache.hw_probe, lambda hw: (setattr(vcache, "HW", hw), self.monitor.reset_painter()),
                          lambda _m: None)
        self._afx_timer = QTimer(self, singleShot=True, interval=450)
        self._afx_timer.timeout.connect(self._afx_commit)
        self._fx_dialogs: dict = {}
        self._fx_making: set = set()
        self._meters_live = False
        self._autosave_timer = QTimer(self, singleShot=True, interval=3000)
        self._autosave_timer.timeout.connect(lambda: self._autosave(wait=False))
        self.sound_b.hide()                                        # (Phase 89: in the Audio workspace)
        self.refresh(rebuild=False)

    # ------------------------------------------------------------------ panels
    def _project_panel(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        from .clip_fixes import ProjectSmart              # (Phase 86: where the fixes are; the whole-video tools)
        self.proj_smart = ProjectSmart(self)
        from .quick_choices import QuickChoices            # (Phase 88: Quick edit's choices, to change or take back)
        self.quick_choices = QuickChoices(self)
        f.addRow(self.quick_choices)
        f.addRow(self.proj_smart)
        f.addRow(QLabel("<b>Project</b>"))
        self.p_size = QComboBox()
        self.p_size.setMinimumWidth(90)                    # (Phase 142: its long names pushed the panel past the window)
        for label, pw, ph in SIZES:
            self.p_size.addItem(label, (pw, ph))
        self.p_size.addItem("Other…", "other")
        self.p_size.activated.connect(self._size_chosen)
        self.p_rate = QComboBox()
        for r in RATES:
            self.p_rate.addItem(f"{r:g} fps", r)
        self.p_rate.activated.connect(lambda _i: self.apply(self._set_rate, "Frame rate changed"))
        f.addRow("Size", self.p_size)
        f.addRow("Frame rate", self.p_rate)
        f.addRow(moved_to_help())
        # (Phase 88: the "Keys – Help" row went – the ? at the top of the page opens the editor's help and keys)
        if self.monitor.comp:
            f.addRow(self._playback_box())
        return w

    # ------------------------------------------------------------------ Phase 89: the workspaces
    def show_project_settings(self):
        """The project's own settings (size, frame rate, playback) – the right panel with no clip picked."""
        self.show_workspace("edit")
        self.timeline.set_selection(set())
        self.props.setCurrentIndex(0)

    def show_workspace(self, ws: str):
        """Edit · Colour · Audio · Text & captions · Export – the same project, the panels for one job."""
        if ws not in ("edit", "colour", "audio", "text", "export"):
            return
        if ws == "colour":
            vhelper.warm()                                         # (Phase 137: its small pictures come from a helper)
        if ws == "export" and not self.project.clips:
            self.say("Add a clip to the timeline first", error=True)
            self.ws_bar.set_current(self.workspace)
            return
        self.big_picture(False)
        old = self.workspace
        if not hasattr(self, "_ws_sizes"):
            self._ws_sizes = {}
        self._ws_sizes[self._size_key(old)] = (self.top_split.sizes(), self.main_split.sizes())
        self.workspace = ws
        self.ws_bar.set_current(ws)
        self._lay_out(ws, ws != old)
        if ws == "colour" and not self._grade_ids():            # (Colour: a clip to work on)
            pics = [c for c in self.project.clips if self.project.track(c.track).kind == "video"
                    and not self.project.media_of(c).generated]
            here = [c for c in pics if c.start <= self.playhead < c.end] or pics
            if here:
                self.colour_clips.strip._pick(here[0].id)
        if old != ws:
            self.say("")
        self._spaces_refresh()

    # ---- 30 Dec 2026 (his choice): the colour controls right of the picture or below it; one key for a big picture
    big = False

    def colour_place(self) -> str:
        return "below" if getattr(self.s, "editor_colour_place", "right") == "below" else "right"

    def set_colour_place(self, place: str) -> None:
        if place not in ("right", "below") or place == self.colour_place():
            return
        self.big_picture(False)
        sizes = (self.top_split.sizes(), self.main_split.sizes())
        if self.workspace == "colour":
            self.__dict__.setdefault("_ws_sizes", {})[self._size_key("colour")] = sizes
        self.s.editor_colour_place = place
        from .. import config
        config.save(self.s)
        if self.workspace == "colour":
            self._lay_out("colour", True)
            self._spaces_refresh()

    def _size_key(self, ws: str) -> str:
        return f"colour {self.colour_place()}" if ws == "colour" else ws

    def big_picture(self, on: bool | None = None) -> None:
        """Only the picture and its buttons; again: every panel as it was."""
        on = self.big_b.isChecked() if on is None else bool(on)
        if on != self.big:
            self.big = on
            panels = (self.left_stack, self.right_stack, self.bottom_stack, self.scopes) + (
                (self.colour_clips,) if self.under.count() else ())
            if on:
                self._put_away = ([w for w in panels if not w.isHidden()], self.top_split.sizes(), self.main_split.sizes())
                for w in panels:
                    w.hide()
            else:
                shown, top, main = self._put_away
                for w in shown:
                    w.show()
                self.top_split.setSizes(top)
                self.main_split.setSizes(main)
        self.big_b.setChecked(self.big)
        self._walk_shown()

    def _walk_shown(self) -> None:
        """The frame slider stands under the picture where the timeline isn't: on the Colour page and in the big picture."""
        self.walk.whole = self.workspace != "colour"
        self.walk.setVisible(self.workspace == "colour" or self.big)
        self.walk.refresh()

    # ---- 30 Dec 2026: the picture on the whole screen
    _full = None

    def full_screen(self) -> None:
        """Ctrl+` as in Premiere, Ctrl+F as in DaVinci: the picture alone; the same key, Esc or a double-click: back."""
        if self._full is not None:
            self._full.close()
            return
        from PySide6.QtWidgets import QApplication
        from .. import app_keys as ak
        from .frame_walk import FullScreen
        if getattr(self, "_pop", None) is not None:                # (in its own window: that one comes back first)
            self._pop.close()
        QApplication.sendPostedEvents()
        self._full_at = self.mon_row.indexOf(self.monitor), self.mon_row.sizes()
        win = self._full = FullScreen(self)
        self._full_hint = QLabel("The picture is on the whole screen – Esc brings it back", objectName="hint",
                                 alignment=Qt.AlignCenter)
        self.mon_row.insertWidget(self._full_at[0], self._full_hint)
        win.take(self.monitor)
        for action, fn in (("editor.full_screen", win.close), ("editor.play", self.toggle_play), ("editor.undo", self.undo),
                           ("editor.redo", self.redo)):                 # (← →, J K L, Home, End … came along with the picture)
            ak.bind(win, self.s, action, fn, Qt.WindowShortcut)
        QShortcut(QKeySequence(Qt.Key_Escape), win, activated=win.close, context=Qt.WindowShortcut)
        here = self.window().screen()
        if here is not None:
            win.setGeometry(here.geometry())
        win.showFullScreen()
        win.activateWindow()
        self.monitor.setFocus()
        win.wake()

    def _full_closed(self) -> None:
        if self._full is None:
            return
        win, self._full = self._full, None
        win.give_back()
        at, sizes = self._full_at
        self.mon_row.insertWidget(at, self.monitor)
        self._full_hint.setParent(None)
        self._full_hint.deleteLater()
        self.monitor.show()
        self.mon_row.setSizes(sizes)
        self.window().activateWindow()
        self.monitor.setFocus()
        self._update_tc()

    def _lay_out(self, ws: str, moved: bool) -> None:
        """What is left, right and under the picture in this workspace, in the sizes you left it."""
        side = ws == "colour" and self.colour_place() == "right"
        self._arrange(ws)
        left = {"edit": 0, "audio": 1, "text": 2, "colour": None if side else 3}.get(ws)
        self.left_stack.setVisible(left is not None)
        if left is not None:
            self._stack_show(self.left_stack, left)
        right = {"edit": 0, "audio": 1, "text": 2, "export": 3, "colour": 4 if side else None}.get(ws)
        self.right_stack.setVisible(right is not None)
        if right is not None:
            self._stack_show(self.right_stack, right)
        self.bottom_stack.setVisible(ws != "export" and not side)
        self._stack_show(self.bottom_stack, 1 if ws == "colour" and not side else 0)
        self.colour_clips.setVisible(True)
        self.place_b.setVisible(ws == "colour")
        self.place_b.setIcon(theme.icon("dock-right" if side else "dock-bottom"))
        self.sound_b.setVisible(ws == "audio")
        self.monitor.canvas.caption_room = ws == "text"          # (30 Dec 2026: on a tall video – where captions may stand)
        self.monitor.canvas.update()
        self.export_b.setVisible(ws != "export")
        if ws != "colour":
            self.colour_clips.stop_split()                     # (Phase 90: the split is Colour's)
        if getattr(self, "scopes_b", None) is not None:
            if side and getattr(self, "_scopes_auto", False):      # (the room is the picture's: Scopes shows them)
                self._scopes_auto = False
                self.scopes_b.setChecked(False)
                self._scopes_toggled()
            elif ws == "colour" and not side and not self.scopes_b.isChecked():
                self._scopes_auto = True
                self.scopes_b.setChecked(True)
                self._scopes_toggled()
            elif ws != "colour" and getattr(self, "_scopes_auto", False):
                self._scopes_auto = False
                self.scopes_b.setChecked(False)
                self._scopes_toggled()
        if ws == "export":
            self.export_panel.refresh()
            self.right_stack.setMinimumWidth(380)
        else:
            self.right_stack.setMinimumWidth(320 if side else 352)
        key = self._size_key(ws)
        sizes = self.__dict__.setdefault("_ws_sizes", {})
        if key in sizes:                                           # (as you left it)
            top, main = sizes[key]
        else:
            total = max(600, sum(self.top_split.sizes()))
            wide = {"colour": (0, 330) if side else (200, 0), "export": (0, 390)}.get(ws, (284, 352))
            top = [wide[0], total - wide[0] - wide[1], wide[1]]
            main = self.main_split.sizes()
            if ws == "colour" and not side:                        # (the picture first: the rest takes what it needs)
                need = self.bottom_stack.currentWidget().sizeHint().height()
                main = [max(200, sum(main) - need), need]
        if moved:
            self.top_split.setSizes(top)
            if sum(main) > 0:
                self.main_split.setSizes(main)

    @staticmethod
    def _stack_show(stack, i: int):
        """A page of a side panel: only it sets how narrow the panel can be."""
        for k in range(stack.count()):
            w = stack.widget(k)
            sp = w.sizePolicy()
            sp.setHorizontalPolicy(QSizePolicy.Preferred if k == i else QSizePolicy.Ignored)
            sp.setVerticalPolicy(QSizePolicy.Preferred if k == i else QSizePolicy.Ignored)
            w.setSizePolicy(sp)
        stack.setCurrentIndex(i)
        stack.updateGeometry()

    def _lay_spins(self, wide: int) -> None:
        """The colour sliders: one a row under "Light" and "Colour" (0: beside the picture), or `wide` columns read
        downwards (below it)."""
        grid, rows = self._spins_grid, list(self.g_rows.values())
        if not wide:
            grid.addWidget(self.colour_title, 4, 0)
        self.colour_title.setVisible(not wide)
        for i, row in enumerate(rows):
            deep = -(-len(rows) // wide) if wide else 0
            grid.addWidget(row, *((i % deep, i // deep) if wide else (i + (i > 3), 0)))
        grid.setHorizontalSpacing(24 if wide else 6)

    def _arrange(self, ws: str):
        """The controls that two places share move to where the workspace shows them."""
        from PySide6.QtWidgets import QBoxLayout
        place = "" if ws != "colour" else self.colour_place()
        was = getattr(self, "_folds_of", "edit")
        folds = self.__dict__.setdefault("_folds", {"right": (True, False, False, False)})      # (which parts are open, for each place)
        folds[was] = tuple(p.is_open() for p in self.colour_parts[1:])
        self._folds_of = place or "edit"
        low = place == "below" and self.height() < LOW_SCREEN
        if place == "below":
            if self.colour_box.parent() is not self.colour_dock:
                self.colour_dock.holder.addWidget(self.colour_box, 1)
            self.colour_lay.setDirection(QBoxLayout.LeftToRight)
            self.g_curve.setFixedHeight(112 if low else 150)
            self._lay_spins(3 if low else 2)
        else:
            home, inside = (self.colour_side.layout(), self.colour_side) if place else (self.colour_holder, self.colour_page)
            if self.colour_box.parentWidget() is not inside:
                home.addWidget(self.colour_box)
                self.colour_lay.setDirection(QBoxLayout.TopToBottom)
                self.g_curve.setFixedHeight(190)
                self._lay_spins(0)
        if not place and self.colour_scope != "clip":
            self.set_colour_scope("clip")                             # (the Edit page changes the clip itself)
        self.one_colour.pick_b.setChecked(False)
        self.one_colour.lay_rows(2 if low else 1)
        row = self.colour_dock.tab_row
        if low:
            row.insertWidget(0, self.scope_box)
            row.insertWidget(1, self.auto_b)
            row.addWidget(self.colour_reset)
        else:
            self._scope_row.addWidget(self.scope_box)
            self._auto_row.addWidget(self.auto_b, 1)
            self._auto_row.addWidget(self.colour_reset)
        self.scope_box.setVisible(bool(place))
        self.light_title.setVisible(not low)
        self.light_title.setText("Light and colour" if place == "below" else "Light")
        self.colour_parts[0].setVisible(True)
        for part, on in zip(self.colour_parts[1:], folds.get(self._folds_of, (True,) * 4)):
            part.setVisible(True)
            part.open(on)
            part.bare(low)
        for i, n in enumerate((2, 1, 1, 1, 1, 0) if place == "below" else (0, 0, 0, 0, 0, 1)):
            self.colour_lay.setStretch(i, n)
        self.colour_dock.show_parts(low)
        if place == "below" and self.left_stack.indexOf(self.colour_clips) < 0:
            self.colour_clips.lie(False)
            self.left_stack.addWidget(self.colour_clips)
        elif place == "right" and self.under.indexOf(self.colour_clips) < 0:
            self.colour_clips.lie(True)
            self.under.addWidget(self.colour_clips)
        elif not place and self.under.count():                        # (its row is Colour's own)
            self.colour_clips.lie(False)
            self.left_stack.addWidget(self.colour_clips)
        for page, panel, want, key in ((self.sound_page, self.audio_panel, "audio", "sound"),
                                       (self.text_page, self.text_panel, "text", "text")):
            if ws == want:
                if page.parentWidget() is not panel:
                    panel.holder.addWidget(page)
                page.setVisible(True)
            elif page.parentWidget() is panel:
                self.sections[key].restore()

    def _spaces_refresh(self):
        ws = getattr(self, "workspace", "edit")
        self._walk_shown()
        if ws == "colour":
            self.colour_dock.refresh()
            self.colour_clips.refresh()
        elif ws == "audio":
            self.audio_panel.refresh()
        elif ws == "text":
            self.captions_panel.refresh()
            self.text_panel.refresh()

    def _ws_dots(self):
        """A dot on a workspace the project uses (colour on a clip, sound effects, captions)."""
        from .editor_parts import clip_kinds
        p = self.project
        kinds = set()
        for c in p.clips:
            kinds.update(clip_kinds(p, c))
        self.ws_bar.set_dots({"colour": "colour" if "colour" in kinds else None,
                              "audio": "voice" if "voice" in kinds else None,
                              "text": "captions" if p.subtitle_cues() else None})

    def _chips_refresh(self):
        """Under the picture: what the whole project has – a click goes where it is set."""
        p = self.project
        chips = []
        cues = p.subtitle_cues()
        if cues:
            chips.append(("closed-caption-outline", f"Captions · {len(cues)}", "text"))
        loud = (p.quick or {}).get("loud")
        if loud is not None:
            chips.append(("gauge", f"Loudness {float(loud):g}".replace("-", "−"), "export"))
        if p.height > p.width:
            chips.append(("cellphone", "Tall 9:16" if abs(p.width / p.height - 9 / 16) < 0.02 else "Tall", "size"))
        elif p.height == p.width:
            chips.append(("crop-square", "Square", "size"))
        if chips == self._chip_key:
            return
        self._chip_key = chips
        while self.chips.count():
            it = self.chips.takeAt(0)
            if it.widget() is not None:
                it.widget().hide()
                it.widget().deleteLater()
        for icon, text, where in chips:
            b = QToolButton(objectName="chip")
            b.setIcon(theme.icon(icon, theme.MUTED))
            b.setText(text)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, w=where: self.show_project_settings() if w == "size"
                              else self.show_workspace(w))
            self.chips.addWidget(b)

    def _clip_head(self, c, m, ids):
        """The picked clip's picture and its one line under the name."""
        p = self.project
        pm = None if m.generated else self.thumb(m.path, c.inp)
        if pm is not None and not pm.isNull():
            self.c_thumb.setPixmap(pm)
        else:
            self.c_thumb.setPixmap(theme.icon(GEN_ICONS.get(m.kind, "file-video-outline") if m.generated else
                                              "file-video-outline", theme.MUTED).pixmap(34, 34))
        linked = [i for i in p.linked([c.id]) if i != c.id]
        what = {"audio": "Sound", "image": "Picture", "title": "Title", "shape": "Shape", "color": "Colour"}.get(
            m.kind, "Video")
        if m.kind == "video":
            what = "With its sound" if linked else ("Picture only" if not m.has_audio else "Video")
        self.c_sub.setText(f"{what} · {ve.timecode(c.dur, p.fps)}")

    def pop_monitor(self):
        """The picture in a window of its own (a second screen); closing it puts it back."""
        if getattr(self, "_pop", None) is not None:
            self._pop.close()
            return
        from PySide6.QtWidgets import QDialog
        win = QDialog(self.window(), Qt.Window)
        win.setWindowTitle("Picture – Rangvo")
        win.resize(960, 560)
        wl = QVBoxLayout(win)
        wl.setContentsMargins(0, 0, 0, 0)
        here = self.mon_row.parentWidget().layout()
        self._pop_at = here.indexOf(self.mon_row)
        wl.addWidget(self.mon_row)
        self._pop_hint = QLabel("The picture is in its own window", objectName="hint", alignment=Qt.AlignCenter)
        here.insertWidget(self._pop_at, self._pop_hint, 1)
        self._pop = win
        self.pop_b.setChecked(True)

        def back(*_a):
            lay = self._pop_hint.parentWidget().layout()
            lay.insertWidget(self._pop_at, self.mon_row, 1)
            self._pop_hint.hide()
            self._pop_hint.deleteLater()
            self._pop = None
            self.pop_b.setChecked(False)
            self.monitor.resized() if hasattr(self.monitor, "resized") else None
        win.finished.connect(back)
        win.show()

    def _clip_panel(self, scroll: QScrollArea):
        """(Phase 140: made inside `scroll`, a few sections at a time.) Phase 89 – the picked clip: its name, "On this clip" (everything on it, with dots), then folding sections
        (the owner: the panel was 2,700 pixels tall – now only what is opened takes room)."""
        from .clip_fixes import ClipFixes                 # (Phase 86: one-click fixes and the Smart tools)
        from .editor_parts import OnThisClip, Section
        w = QWidget(objectName="inspector")
        v = QVBoxLayout(w)
        v.setContentsMargins(2, 2, 6, 8)
        v.setSpacing(8)
        scroll.setWidget(w)
        self.c_thumb = QLabel()
        self.c_thumb.setFixedSize(60, 34)
        self.c_thumb.setScaledContents(True)
        self.c_name = QLabel("", wordWrap=True)
        self.c_sub = QLabel("", objectName="hint", wordWrap=True)
        self.c_file = QLabel("", objectName="hint", wordWrap=True)
        self.c_times = QLabel("", objectName="hint", wordWrap=True)
        self.c_gain = QDoubleSpinBox(minimum=-60, maximum=24, decimals=1, singleStep=1, suffix=" dB")
        self.c_gain.setToolTip("Volume")
        self.c_gain.editingFinished.connect(self._gain_set)
        self.c_gain_s = QSlider(Qt.Horizontal)
        self.c_gain_s.setRange(-600, 240)
        self.c_gain_s.sliderReleased.connect(lambda: (self.c_gain.setValue(self.c_gain_s.value() / 10),
                                                      self._gain_set()))
        self.c_link = QPushButton(theme.icon("link-variant-off"), "Unlink picture and sound")
        self.c_link.clicked.connect(self._link_toggle)
        dele = QPushButton(theme.icon("delete-outline"), "Delete")
        dele.clicked.connect(lambda: self.delete_selected(False))
        rip = QPushButton(theme.icon("delete-sweep-outline"), "Ripple delete")
        rip.clicked.connect(lambda: self.delete_selected(True))
        self.fixes = ClipFixes(self)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(self.c_thumb, 0, Qt.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(1)
        names.addWidget(self.c_name)
        names.addWidget(self.c_sub)
        head.addLayout(names, 1)
        v.addLayout(head)
        self.on_clip = OnThisClip(self)
        self.on_clip.show_section.connect(self.open_section)
        v.addWidget(self.on_clip)

        def body(*widgets, layout=None):
            b = QWidget()
            bl = layout or QVBoxLayout()
            b.setLayout(bl)
            bl.setContentsMargins(0, 2, 0, 6)
            bl.setSpacing(6)
            for x in widgets:
                if isinstance(x, QWidget):
                    bl.addWidget(x)
                else:
                    bl.addLayout(x)
            return b

        def inner(box):                                   # (the box's own heading: the section says it now)
            box.setObjectName("sectionBody")
            for lab in box.findChildren(QLabel):
                if lab.text().startswith("<b>") and lab is not getattr(self, "gen_head", None):
                    lab.hide()
                    break
            return box
        rows = QHBoxLayout()
        rows.addWidget(dele)
        rows.addWidget(rip)
        self.sections: dict[str, Section] = {}
        yield

        def fixes():
            return body(inner(self.fixes))

        def text():
            self.text_holder = QVBoxLayout()
            self.text_page = body(inner(self._gen_box()), layout=self.text_holder)
            return self.text_page

        def colour():
            self.colour_holder = QVBoxLayout()
            to_colour = QPushButton(theme.icon("palette-outline"), "Open the Colour workspace")
            to_colour.clicked.connect(lambda: self.show_workspace("colour"))
            self.colour_page = body(to_colour, inner(self._colour_box()), layout=self.colour_holder)
            return self.colour_page

        def sound():
            gain = QFormLayout()
            gain.setContentsMargins(0, 0, 0, 0)
            gain.addRow("Volume", self.c_gain)
            gain.addRow("", self.c_gain_s)
            self.sound_holder = QVBoxLayout()               # (Audio moves these to its own panel and back)
            self.sound_page = body(gain, inner(self._sound_box()), inner(self._fades_box()), layout=self.sound_holder)
            return self.sound_page

        for key, title, icon, make, open_ in (
                ("fixes", "One-click fixes", "auto-fix", fixes, True),
                ("text", "Title", "format-title", text, True),
                ("motion", "Motion", "arrow-all", lambda: body(inner(self._motion_box())), False),
                ("speed", "Speed", "speedometer", lambda: body(inner(self._speed_box())), False),
                ("colour", "Colour", "palette-outline", colour, False),
                ("sound", "Voice & sound", "volume-high", sound, False),
                ("transition", "Transition in", "transition", lambda: body(inner(self._trans_box())), False),
                ("clip", "File & place", "file-video-outline",
                 lambda: body(self.c_file, self.c_times, self.c_link, rows), False)):
            inside = make()
            yield                                           # (Phase 140: Title alone was 148 ms on his PC)
            sec = Section(key, title, icon, inside, open_)
            self.sections[key] = sec
            v.addWidget(sec)
            yield
        v.addStretch(1)

    def open_section(self, key: str):
        """Phase 89: show a section's controls (a click on a dot or on a line of "On this clip")."""
        if key == "colour" and getattr(self, "workspace", "edit") == "colour":
            return
        if key == "sound" and getattr(self, "workspace", "edit") == "audio":
            return
        if getattr(self, "workspace", "edit") not in ("edit",):
            self.show_workspace("edit")
        sec = self.sections.get(key)
        if sec is None:
            return
        sec.open(True)
        sec.setVisible(True)
        sc = self.props.currentWidget()
        if isinstance(sc, QScrollArea):
            QTimer.singleShot(0, lambda: sc.ensureWidgetVisible(sec.head, 0, 40))

    def _sections_refresh(self, ids):
        """Which sections apply to the picked clips, and the dots on them."""
        from .editor_parts import SECTION_OF, clip_kinds
        p = self.project
        group = [p.clip(i) for i in p.linked(list(ids))]
        group = [c for c in group if c is not None]
        kinds = set()
        for c in group:
            kinds.update(clip_kinds(p, c))
        pics = [c for c in group if p.track(c.track).kind == "video"]
        real = [c for c in pics if not p.media_of(c).generated]
        gen = [c for c in pics if p.media_of(c).generated]
        sounds = self._sound_ids()
        shown = {"fixes": bool(group), "text": bool(gen), "motion": bool(pics), "speed": bool(group),
                 "colour": bool(real), "sound": bool(sounds) or any(p.track(c.track).kind == "audio" for c in group),
                 "transition": bool(group), "clip": bool(group)}
        dot_for = {}
        for k in kinds:
            dot_for.setdefault(SECTION_OF[k], k)
        if any(c.trans for c in group):
            dot_for["transition"] = "effects"
        if any((c.fixes or {}) for c in group):
            dot_for.setdefault("fixes", next((k for k in ("colour", "steady", "voice") if k in kinds), None))
        for key, sec in self.sections.items():
            sec.setVisible(shown.get(key, True))
            sec.set_dot(dot_for.get(key))
        self.on_clip.refresh(ids)

    def _size_chosen(self, _i):
        v = self.p_size.currentData()
        if v == "other":
            text, ok = QInputDialog.getText(self, "Project size", "Width × height (e.g. 2560x1440):")
            try:
                pw, ph = (int(x) for x in text.lower().replace("×", "x").split("x"))
            except (ValueError, TypeError):
                ok = False
            if not ok or not (16 <= pw <= 8192 and 16 <= ph <= 8192):
                self.refresh(rebuild=False)
                return
            v = (pw, ph)

        def setsize(p):
            p.width, p.height = v[0] + v[0] % 2, v[1] + v[1] % 2
            p.profile_set = True
        self.apply(setsize, "Project size changed")

    def _set_rate(self, p):
        p.fps = float(self.p_rate.currentData())
        p.profile_set = True
        for c in p.clips:                                          # (back onto the new frame grid)
            c.start, c.inp, c.dur = p.q(c.start), p.q(c.inp), max(p.frame(), p.q(c.dur))

    def _gain_set(self):
        ids = [i for i in self.timeline.selected if self.project.track(self.project.clip(i).track).kind == "audio"] \
            or list(self.timeline.selected)
        v = self.c_gain.value()
        if ids and any(abs(self.project.clip(i).gain_db - v) > 0.01 for i in ids):
            self.apply(lambda p: p.set_gain(ids, v), f"Volume {v:+.1f} dB")

    def _link_toggle(self):
        ids = list(self.timeline.selected)
        if not ids:
            return
        if any(self.project.clip(i).link for i in ids):
            self.apply(lambda p: p.unlink(ids), "Unlinked")
        else:
            self.apply(lambda p: p.link(ids), "Linked")

    # ------------------------------------------------------------------ motion (Phase 53)
    # (property, label, lowest, highest, step, decimals, suffix) – shown in pixels / % / degrees
    MOTION_ROWS = [("x", "Position X", -20000, 20000, 1, 0, " px"), ("y", "Position Y", -20000, 20000, 1, 0, " px"),
                   ("scale", "Scale", 1, 2000, 5, 1, " %"), ("rotation", "Rotation", -3600, 3600, 5, 1, "°"),
                   ("opacity", "Opacity", 0, 100, 5, 0, " %"),
                   ("crop_l", "Crop left", 0, 95, 1, 1, " %"), ("crop_t", "Crop top", 0, 95, 1, 1, " %"),
                   ("crop_r", "Crop right", 0, 95, 1, 1, " %"), ("crop_b", "Crop bottom", 0, 95, 1, 1, " %")]
    MOTION_GROUPS = {"position": ("x", "y"), "scale": ("scale",), "rotation": ("rotation",),
                     "opacity": ("opacity",), "crop": ve.CROPS}

    def _motion_box(self) -> QWidget:
        box = QFrame(objectName="card")
        g = QGridLayout(box)
        g.setContentsMargins(8, 6, 8, 8)
        g.setHorizontalSpacing(6)
        g.setVerticalSpacing(4)
        head = QLabel("<b>Motion</b>")
        head.setToolTip("Motion")
        g.addWidget(head, 0, 0, 1, 2)
        nav = QHBoxLayout()
        nav.setSpacing(2)

        def small(icon, tip, fn, checkable=False):
            b = QToolButton()
            b.setIcon(theme.icon(icon))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCheckable(checkable)
            b.clicked.connect(fn)
            return b
        self.k_prev = small("chevron-left", "Previous keyframe", lambda: self._key_jump(-1))
        self.k_toggle = small("rhombus-outline", "Keyframe (add / remove)", self._key_toggle, checkable=True)
        self.k_next = small("chevron-right", "Next keyframe", lambda: self._key_jump(1))
        for b in (self.k_prev, self.k_toggle, self.k_next):
            nav.addWidget(b)
        g.addLayout(nav, 0, 2, 1, 2, Qt.AlignRight)
        self.m_fit = QComboBox()
        for k, label in ve.FITS.items():
            self.m_fit.addItem(label, k)
        self.m_fit.setToolTip("Fit")
        for cb in (self.m_fit,):
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(6)
        self.m_fit.activated.connect(lambda _i: self._motion_apply(
            lambda p, ids: p.set_fit(ids, self.m_fit.currentData()), "Fit changed"))
        g.addWidget(QLabel("Fit"), 1, 0)
        g.addWidget(self.m_fit, 1, 1, 1, 3)
        self.m_spin: dict[str, QDoubleSpinBox] = {}
        self.m_watch: dict[str, QToolButton] = {}
        row = 2
        for name, label, lo, hi, step, dec, suf in self.MOTION_ROWS:
            sp = QDoubleSpinBox(minimum=lo, maximum=hi, singleStep=step, decimals=dec, suffix=suf)
            sp.setKeyboardTracking(False)
            sp.setAccelerated(True)
            sp.setMinimumWidth(60)
            sp.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            sp.valueChanged.connect(lambda _v, n=name: self._motion_typed(n))
            self.m_spin[name] = sp
            g.addWidget(QLabel(label), row, 0)
            g.addWidget(sp, row, 1, 1, 2)
            group = next(k for k, v in self.MOTION_GROUPS.items() if name in v)
            if name == self.MOTION_GROUPS[group][0]:
                w = QToolButton()
                w.setIcon(theme.icon("timer-outline"))
                w.setCheckable(True)
                w.setFocusPolicy(Qt.NoFocus)
                w.setToolTip(f"Animate {group}")
                w.clicked.connect(lambda on, gr=group: self._motion_apply(
                    lambda p, ids: p.animate(ids, list(self.MOTION_GROUPS[gr]), on, self.playhead),
                    f"Animation of {gr} {'on' if on else 'off'}"))
                self.m_watch[group] = w
                g.addWidget(w, row, 3, len(self.MOTION_GROUPS[group]), 1, Qt.AlignVCenter)
            row += 1
        self.m_ease = QComboBox()
        for k, label in ve.EASES.items():
            self.m_ease.addItem(label, k)
        self.m_ease.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.m_ease.setMinimumContentsLength(6)
        self.m_ease.setToolTip("Keyframe curve")
        self.m_ease.activated.connect(lambda _i: self._motion_apply(
            lambda p, ids: p.set_ease(ids, self.m_ease.currentData(), self.playhead), "Keyframe motion changed"))
        g.addWidget(QLabel("Between keys"), row, 0)
        g.addWidget(self.m_ease, row, 1, 1, 3)
        row += 1
        quick = QToolButton()
        quick.setText("Quick motion")
        quick.setIcon(theme.icon("auto-fix"))
        quick.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        quick.setPopupMode(QToolButton.InstantPopup)
        quick.setFocusPolicy(Qt.NoFocus)
        quick.setMenu(self._preset_menu())
        reset = QPushButton(theme.icon("restore"), "Reset")
        reset.setToolTip("Reset")
        reset.clicked.connect(lambda: self._motion_apply(lambda p, ids: p.reset_motion(ids), "Motion reset"))
        bl = QHBoxLayout()
        bl.addWidget(quick)
        bl.addStretch()
        bl.addWidget(reset)
        g.addLayout(bl, row, 0, 1, 4)
        self._motion_timer = QTimer(self, singleShot=True, interval=350)
        self._motion_timer.timeout.connect(self._motion_commit)
        self._motion_pending: dict = {}
        self.motion_box = box
        return box

    def _preset_menu(self) -> QMenu:
        m = QMenu(self)
        for item in (("pip_tl", "arrow-top-left", "Picture in picture – top left"),
                                ("pip_tr", "arrow-top-right", "Picture in picture – top right"),
                                ("pip_bl", "arrow-bottom-left", "Picture in picture – bottom left"),
                                ("pip_br", "arrow-bottom-right", "Picture in picture – bottom right"),
                                ("left", "dock-left", "Side by side – left half"),
                                ("right", "dock-right", "Side by side – right half"), None,
                                ("zoom_in", "magnify-plus-outline", "Slow zoom in (Ken Burns)"),
                                ("zoom_out", "magnify-minus-outline", "Slow zoom out"),
                                ("fade_in", "gradient-horizontal", "Fade in (1 s)"),
                                ("fade_out", "gradient-horizontal", "Fade out (1 s)"), None,
                                ("full", "fullscreen", "Full frame (reset)")):
            if item is None:
                m.addSeparator()
                continue
            key, icon, text = item
            m.addAction(theme.icon(icon), text, lambda k=key, tx=text: self._motion_apply(
                lambda p, ids: p.preset(ids, k), tx.split(" (")[0]))
        m.addSeparator()                                           # (Phase 59: your saved motions)
        mine = self._presets_menu("motion", self.apply_motion_preset, lambda: self.save_motion_preset())
        mine.setTitle("My motions")
        mine.setIcon(theme.icon("star-outline"))
        m.addMenu(mine)
        return m

    def _picture_ids(self) -> list[str]:
        p = self.project
        out = []
        for i in self.timeline.selected:
            try:
                if p.track(p.clip(i).track).kind == "video":
                    out.append(i)
            except ve.EditError:
                pass
        return out

    def _motion_apply(self, fn, done: str):
        ids = self._picture_ids()
        if not ids:
            self.say("Select a picture clip (on a video track) first", error=True)
            self._motion_refresh()
            return
        ok = self.apply(lambda p: fn(p, ids), done)
        if not ok:
            self.monitor.clear_override()
            self._motion_refresh()

    @staticmethod
    def _to_ui(name: str, v: float, p: ve.Project) -> float:
        if name == "x":
            return p.width / 2 + v * p.width
        if name == "y":
            return p.height / 2 + v * p.height
        if name in ("scale", "opacity") or name in ve.CROPS:
            return v * 100
        return v

    @staticmethod
    def _from_ui(name: str, v: float, p: ve.Project) -> float:
        if name == "x":
            return (v - p.width / 2) / p.width
        if name == "y":
            return (v - p.height / 2) / p.height
        if name in ("scale", "opacity") or name in ve.CROPS:
            return v / 100
        return v

    def _motion_clip(self):
        ids = self._picture_ids()
        return self.project.clip(ids[0]) if ids else None

    def _motion_t(self, c) -> float:
        return min(max(self.playhead, c.start), c.end - self.project.frame())

    def _motion_typed(self, name: str):
        """A value typed / stepped: shown on the monitor at once, kept (one Undo step) when you pause."""
        c = self._motion_clip()
        if c is None:
            return
        v = self._from_ui(name, self.m_spin[name].value(), self.project)
        if abs(v - c.value(name, self._motion_t(c))) < 1e-6 and name not in self._motion_pending:
            return
        self._motion_pending[name] = v
        self.monitor.preview_values(c.id, dict(self._motion_pending))
        self._motion_timer.start()

    def _motion_commit(self):
        vals, self._motion_pending = self._motion_pending, {}
        if vals:
            at = self.playhead
            self._motion_apply(lambda p, ids: p.set_props(ids, vals, at), "Motion changed")

    def _pick_group(self, cid: str):
        """Phase 88: picking one clip anywhere picks its linked clips too (as a click on the timeline does); Alt –
        this one only."""
        alone = bool(QApplication.keyboardModifiers() & Qt.AltModifier)
        want = {cid} if alone else self.project.linked([cid])
        if cid not in self.timeline.selected or (alone and self.timeline.selected != want):
            self.timeline.set_selection(want)

    def _motion_from_monitor(self, cid: str, values: dict):
        self._pick_group(cid)
        at = self.monitor.frame_t
        ok = self.apply(lambda p: p.set_props([cid], values, at), "Moved on the picture" if "x" in values else
                        "Resized on the picture" if "scale" in values else "Turned on the picture")
        if not ok:
            self.monitor.clear_override()

    def _monitor_activated(self, cid: str):
        """A double-click on the picture: a title's words get the keyboard."""
        self._monitor_picked(cid)
        c = self.project.clip(cid)
        if self.project.media_of(c).kind == "title":
            w = self.gen_widgets["title"]["text"]
            w.setFocus()
            w.selectAll()

    def _monitor_picked(self, cid: str):
        self._pick_group(cid)

    def _key_toggle(self):
        at = self.playhead
        self._motion_apply(lambda p, ids: p.toggle_key(ids, at), "Keyframe changed")

    def _key_jump(self, d: int):
        c = self._motion_clip()
        if c is None:
            return
        ts = c.key_times()
        cand = [t for t in ts if t > self.playhead + 1e-6] if d > 0 else [t for t in ts if t < self.playhead - 1e-6]
        if cand:
            self.monitor.play(False)
            self.set_playhead(cand[0] if d > 0 else cand[-1])

    def _motion_refresh(self):
        """Show the selected picture clip's values at the playhead."""
        if not hasattr(self, "motion_box"):
            return
        c = self._motion_clip()
        self.motion_box.setEnabled(c is not None)
        if c is None or self._motion_pending:
            return
        p = self.project
        t = self._motion_t(c)
        for name, sp in self.m_spin.items():
            sp.blockSignals(True)
            sp.setValue(self._to_ui(name, c.value(name, t), p))
            sp.blockSignals(False)
        for group, b in self.m_watch.items():
            on = any(c.animated(n) for n in self.MOTION_GROUPS[group])
            b.setChecked(on)
            b.setIcon(theme.icon("timer" if on else "timer-outline", theme.ACCENT if on else None))
        self.m_fit.setCurrentIndex(max(0, self.m_fit.findData(c.fit)))
        anim = any(c.keys.values())
        here = anim and c.start - 1e-6 <= self.playhead <= c.end + 1e-6 and p.key_at(c, self.playhead)
        self.k_toggle.setEnabled(anim)
        self.k_toggle.setChecked(bool(here))
        self.k_toggle.setIcon(theme.icon("rhombus" if here else "rhombus-outline", theme.ACCENT if here else None))
        ts = c.key_times()
        self.k_prev.setEnabled(any(x < self.playhead - 1e-6 for x in ts))
        self.k_next.setEnabled(any(x > self.playhead + 1e-6 for x in ts))
        self.m_ease.setEnabled(anim)
        if anim:
            s = c.src(p.q(self.playhead))
            eases = [k[2] for ks in c.keys.values() for k in ks if (not here) or abs(k[0] - s) <= 0.5 / p.fps]
            if eases:
                self.m_ease.setCurrentIndex(max(0, self.m_ease.findData(max(set(eases), key=eases.count))))

    def _guides_toggled(self):
        self.monitor.canvas.guides = self.guides_b.isChecked()
        self.monitor.canvas.update()

    def _quality_chosen(self, _i):
        self.monitor.quality = float(self.quality_c.currentData())
        self.monitor.request(self.monitor.last_time(), force=True)

    # ------------------------------------------------------------------ transitions, fades, titles (Phase 54)
    # the look of generated clips: (key, label, kind of control, options)
    GEN_FIELDS = {
        "title": [("text", "Text", "text", None), ("text2", "Second line", "line", None),
                  ("layout", "Layout", "combo", {"title": "Title", "lower_third": "Lower third (with a bar)"}),
                  ("font", "Font", "font", None), ("size", "Size", "pct", (1, 60)),
                  ("bold", "Bold", "bool", None), ("italic", "Italic", "bool", None),
                  ("color", "Colour", "colour", None), ("outline", "Outline", "pct", (0, 30)),
                  ("outline_color", "Outline colour", "colour", None), ("shadow", "Shadow", "bool", None),
                  ("box", "Box behind", "bool", None), ("box_color", "Box colour", "colour", None),
                  ("box_opacity", "Box opacity", "pct", (0, 100)), ("accent", "Bar colour", "colour", None),
                  ("align", "Lines", "combo", {"left": "Left", "center": "Centred", "right": "Right"}),
                  ("anchor", "Place", "combo", vtitles.ANCHORS), ("margin", "Edge margin", "pct", (0, 40)),
                  ("in", "Comes in", "combo", vtitles.ANIMS), ("in_dur", "… over", "secs", None),
                  ("out", "Goes out", "combo", {k: v for k, v in vtitles.ANIMS.items() if k != "typewriter"}),
                  ("out_dur", "… over", "secs", None),
                  ("word_style", "Words", "combo", vtitles.WORD_STYLES),          # Phase 78: word by word
                  ("hl_color", "Spoken word", "colour", None)],
        "shape": [("shape", "Shape", "combo", vtitles.SHAPES), ("w", "Width", "pct", (0, 100)),
                  ("h", "Height", "pct", (0, 100)), ("fill", "Fill", "colour", None),
                  ("fill_opacity", "Fill opacity", "pct", (0, 100)), ("stroke", "Line colour", "colour", None),
                  ("stroke_w", "Line width", "pct", (0, 10)), ("radius", "Corner roundness", "pct", (0, 100)),
                  ("in", "Comes in", "combo", vtitles.ANIMS), ("in_dur", "… over", "secs", None),
                  ("out", "Goes out", "combo", {k: v for k, v in vtitles.ANIMS.items() if k != "typewriter"}),
                  ("out_dur", "… over", "secs", None)],
        "color": [("color", "Colour", "colour", None), ("color2", "Gradient to", "colour2", None),
                  ("angle", "Gradient angle", "deg", None), ("in", "Comes in", "combo", vtitles.ANIMS),
                  ("in_dur", "… over", "secs", None),
                  ("out", "Goes out", "combo", {k: v for k, v in vtitles.ANIMS.items() if k != "typewriter"}),
                  ("out_dur", "… over", "secs", None)],
    }

    def _effects_tabs(self, binw: QWidget) -> QWidget:
        """Phase 89 – the library: an icon rail (Media, Transitions, Effects, Titles, Music) beside the page it shows
        – instead of the cramped tabs (the Mixer moved to the Audio workspace)."""
        from .editor_parts import LibraryRail, library_page
        lib = LibraryRail()
        add = QToolButton(objectName="tight")
        add.setIcon(theme.icon("plus"))
        add.setToolTip("Add media (Ctrl+I)")
        add.setAutoRaise(True)
        add.clicked.connect(self.import_dialog)
        self.bin_empty = QPushButton(theme.icon("file-video-outline"), "Add media…")   # (an empty project)
        self.bin_empty.clicked.connect(self.import_dialog)
        empty_hint = QLabel("or drop videos, pictures and music here", objectName="hint", wordWrap=True,
                            alignment=Qt.AlignCenter)
        self.bin_empty_hint = empty_hint
        binw.layout().insertWidget(0, self.bin_empty)
        binw.layout().insertWidget(1, empty_hint)
        lib.add("media", "Media", "filmstrip", library_page("Media", binw, add))
        self.trans_list = EffectList(MIME_TRANS, [(k, v, TRANS_ICONS.get(k, "transition")) for k, v in
                                                  ve.TRANSITIONS.items()])
        self.trans_list.itemDoubleClicked.connect(lambda it: self.transition_here(it.data(Qt.UserRole)))
        lib.add("transitions", "Transitions", "transition", library_page("Transitions", self.trans_list))
        self.fx_list = QListWidget(objectName="libList")          # the fixes and the sound effects
        self.fx_list.setIconSize(QSize(18, 18))
        from .clip_fixes import FIXES
        for key, icon, label, _tip in FIXES:
            if key in ("pauses", "tall"):
                continue
            it = QListWidgetItem(theme.icon(icon), label.replace("&&", "&"))
            it.setData(Qt.UserRole, ("fix", key))
            self.fx_list.addItem(it)
        for k, spec in vaudio.EFFECTS.items():
            it = QListWidgetItem(theme.icon(spec.get("icon", "tune")), spec["label"])
            it.setData(Qt.UserRole, ("afx", k))
            self.fx_list.addItem(it)
        self.fx_list.itemDoubleClicked.connect(self._fx_item_used)
        fx_add = QToolButton(objectName="tight")
        fx_add.setIcon(theme.icon("plus"))
        fx_add.setToolTip("Put it on the picked clip")
        fx_add.setAutoRaise(True)
        fx_add.clicked.connect(lambda: self.fx_list.currentItem() and self._fx_item_used(self.fx_list.currentItem()))
        lib.add("effects", "Effects", "auto-fix", library_page("Effects", self.fx_list, fx_add))
        self.gen_list = EffectList(MIME_GEN, [(k, label, GEN_ICONS[kind]) for k, label, kind, _g in vtitles.PRESETS])
        self.gen_list.itemDoubleClicked.connect(lambda it: self.add_generator(it.data(Qt.UserRole), None, None))
        lib.add("titles", "Titles", "format-title", library_page("Titles", self.gen_list))
        self.music_list = QListWidget(objectName="libList")       # the project's sound files
        self.music_list.setIconSize(QSize(18, 18))
        self.music_list.itemDoubleClicked.connect(self._music_item_used)
        mu_add = QToolButton(objectName="tight")
        mu_add.setIcon(theme.icon("plus"))
        mu_add.setToolTip("Add music")
        mu_add.setAutoRaise(True)
        mu_add.clicked.connect(self.import_dialog)
        lib.add("music", "Music", "music", library_page("Music", self.music_list, mu_add))
        self.mixer = ss.MixerPanel(self)
        self.library = lib
        self.effect_tabs = lib                     # (the old name – some older code asks for it)
        return lib

    def _fx_item_used(self, it):
        kind, key = it.data(Qt.UserRole)
        if not self.timeline.selected:
            self.say("Pick a clip on the timeline first", error=True)
            return
        if kind == "fix":
            self.fixes.run(key)
        else:
            self.add_sound_effect(key)

    def add_sound_effect(self, kind: str):
        """Phase 89: a sound effect onto the picked clips' sound (from the Effects library or + Add)."""
        ids = self._sound_ids()
        if not ids:
            self.say("Pick a clip with sound first", error=True)
            return
        label = vaudio.EFFECTS[kind]["label"]

        def f(p):
            for i in ids:
                c = p.clip(i)
                p.set_afx([i], [dict(x) for x in c.afx] + [vaudio.default(kind)])
        self.apply(f, f"{label} added")

    def _music_item_used(self, it):
        mid = it.data(Qt.UserRole)
        tr = next((t for t in self.project.tracks_of("audio") if not t.locked and not any(
            c.track == t.id for c in self.project.clips)), None)
        self.place_media([mid], tr.id if tr is not None else None, self.playhead)

    def _fill_music(self):
        self.music_list.clear()
        for m in self.project.media.values():
            if m.kind == "audio" and not m.generated:
                it = QListWidgetItem(theme.icon("music"), m.label)
                it.setData(Qt.UserRole, m.id)
                it.setToolTip(m.path)
                self.music_list.addItem(it)

    def transition_here(self, kind: str = "dissolve", ids=None):
        """A transition into the selected clips – or at the cut nearest the playhead (on the selected clip's track,
        else the top video track with a cut there)."""
        ids = list(ids or self.timeline.selected)
        if not ids:
            p = self.project
            best = None
            for tr in p.tracks_of("video") + p.tracks_of("audio"):
                c = p.cut_near(tr.id, self.playhead, 2.0)
                if c is not None and (best is None or abs(c.start - self.playhead) < abs(best.start - self.playhead)):
                    best = c
            if best is None:
                self.say("Put the playhead near a cut between two clips, or select a clip", error=True)
                return
            ids = [best.id]
        spec = dict(ve.DEFAULT_TRANS, type=kind)
        if self.apply(lambda p: p.set_transition(ids, spec), f"{ve.TRANSITIONS.get(kind, 'Transition')} added"):
            self.timeline.set_selection(set(ids))

    def add_generator(self, key: str, tid: str | None, t: float | None):
        kind, g = vtitles.preset(key)
        at = self.playhead if t is None else t
        made = []

        def add(p):
            made.append(p.add_generated(kind, g, tid, at))
        if self.apply(add, f"{dict((k, lb) for k, lb, _kd, _g in vtitles.PRESETS)[key]} added"):
            self.timeline.set_selection(set(made))
            if kind == "title" and hasattr(self, "gen_widgets"):
                w = self.gen_widgets.get("title", {}).get("text")
                if w is not None:
                    w.setFocus()
                    w.selectAll()

    # ---- the clip panel's boxes
    def _trans_box(self) -> QWidget:
        box = QFrame(objectName="card")
        f = QFormLayout(box)
        f.setContentsMargins(8, 6, 8, 8)
        f.addRow(QLabel("<b>Transition in</b>"))
        self.t_type = QComboBox()
        self.t_type.setToolTip("Transition")
        self.t_dur = QDoubleSpinBox(minimum=0.04, maximum=30, singleStep=0.25, decimals=2, suffix=" s")
        self.t_dur.setKeyboardTracking(False)
        self.t_dir = QComboBox()
        for k, v in ve.DIRS.items():
            self.t_dir.addItem(v, k)
        self.t_soft = QSlider(Qt.Horizontal)
        self.t_soft.setRange(0, 100)
        self.t_soft.setToolTip("Softness of the edge (wipes, iris)")
        self.t_ease = QComboBox()
        self.t_ease.addItem("Smooth", "smooth")
        self.t_ease.addItem("Even", "linear")
        for cb in (self.t_type, self.t_dir, self.t_ease):
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(6)
            cb.activated.connect(lambda _i: self._trans_changed())
        self.t_dur.valueChanged.connect(lambda _v: self._trans_changed())
        self.t_soft.sliderReleased.connect(self._trans_changed)
        f.addRow("Type", self.t_type)
        f.addRow("Length", self.t_dur)
        f.addRow("Direction", self.t_dir)
        f.addRow("Soft edge", self.t_soft)
        f.addRow("Pace", self.t_ease)
        self.t_note = QLabel("", objectName="hint", wordWrap=True)
        f.addRow(self.t_note)
        self.trans_box = box
        return box

    def _fades_box(self) -> QWidget:
        box = QFrame(objectName="card")
        f = QFormLayout(box)
        f.setContentsMargins(8, 6, 8, 8)
        f.addRow(QLabel("<b>Sound fades</b>"))
        self.f_in = QDoubleSpinBox(minimum=0, maximum=600, singleStep=0.25, decimals=2, suffix=" s")
        self.f_out = QDoubleSpinBox(minimum=0, maximum=600, singleStep=0.25, decimals=2, suffix=" s")
        for sp, which in ((self.f_in, "in"), (self.f_out, "out")):
            sp.setKeyboardTracking(False)
            sp.valueChanged.connect(lambda v, w=which: self._fade_changed(w, v))
        f.addRow("Fade in", self.f_in)
        f.addRow("Fade out", self.f_out)
        self.fades_box = box
        return box

    def _gen_box(self) -> QWidget:
        """The look of a title / shape / colour – one page per kind, built from GEN_FIELDS."""
        box = QFrame(objectName="card")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 6, 8, 8)
        self.gen_head = QLabel("<b>Title</b>")
        head = QHBoxLayout()
        head.addWidget(self.gen_head, 1)
        head.addWidget(self._my_button("My styles", "My styles", self._presets_menu(
                                                        "title", self.apply_title_preset,
                                                        lambda: self.save_title_preset())))
        lay.addLayout(head)
        self.gen_pages = QStackedWidget()
        self.gen_widgets: dict[str, dict] = {}
        for kind, fields in self.GEN_FIELDS.items():
            page = QWidget()
            f = QFormLayout(page)
            f.setContentsMargins(0, 0, 0, 0)
            ws = {}
            for key, label, ctl, opt in fields:
                if ctl == "text":
                    w = QPlainTextEdit()
                    w.setFixedHeight(64)
                    w.textChanged.connect(lambda k=key, w=w: self._gen_edit(k, w.toPlainText()))
                elif ctl == "line":
                    w = QLineEdit()
                    w.textEdited.connect(lambda v, k=key: self._gen_edit(k, v))
                elif ctl == "combo":
                    w = QComboBox()
                    for k2, v2 in opt.items():
                        w.addItem(v2, k2)
                    w.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                    w.setMinimumContentsLength(6)
                    w.activated.connect(lambda _i, k=key, w=w: self._gen_edit(k, w.currentData(), now=True))
                elif ctl == "font":
                    from PySide6.QtWidgets import QFontComboBox
                    w = QFontComboBox()
                    w.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                    w.setMinimumContentsLength(6)
                    w.activated.connect(lambda _i, k=key, w=w: self._gen_edit(k, w.currentFont().family(), now=True))
                elif ctl in ("pct", "secs", "deg"):
                    lo, hi = opt or ((0, 30) if ctl == "secs" else (-360, 360))
                    w = QDoubleSpinBox(minimum=lo, maximum=hi, decimals=1 if ctl != "secs" else 2,
                                       singleStep=1 if ctl != "secs" else 0.25,
                                       suffix={"pct": " %", "secs": " s", "deg": "°"}[ctl])
                    w.setKeyboardTracking(False)
                    scale = 100.0 if ctl == "pct" else 1.0
                    w.valueChanged.connect(lambda v, k=key, sc=scale: self._gen_edit(k, v / sc))
                elif ctl == "bool":
                    w = QCheckBox()
                    w.toggled.connect(lambda on, k=key: self._gen_edit(k, bool(on), now=True))
                else:                                               # colour / colour2 (empty = none)
                    w = ColourButton()
                    w.chosen.connect(lambda c, k=key: self._gen_edit(k, c, now=True))
                    if ctl == "colour2":
                        row = QHBoxLayout()
                        row.addWidget(w, 1)
                        clear = QToolButton()
                        clear.setIcon(theme.icon("close"))
                        clear.setToolTip("No gradient – one colour")
                        clear.clicked.connect(lambda _c=False, k=key: self._gen_edit(k, "", now=True))
                        row.addWidget(clear)
                        f.addRow(label, row)
                        ws[key] = (w, ctl)
                        continue
                f.addRow(label, w)
                ws[key] = (w, ctl)
            self.gen_widgets[kind] = {k: v[0] for k, v in ws.items()}
            self.gen_widgets[kind]["_ctl"] = {k: v[1] for k, v in ws.items()}
            self.gen_pages.addWidget(page)
        lay.addWidget(self.gen_pages)
        self._gen_timer = QTimer(self, singleShot=True, interval=450)
        self._gen_timer.timeout.connect(self._gen_commit)
        self._gen_pending: dict = {}
        self._gen_filling = False
        self.gen_box = box
        return box

    def _gen_clip(self):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        for i in ids:
            c = self.project.clip(i)
            if self.project.media_of(c).generated and self.project.media_of(c).kind != "adjust":
                return c
        return None

    def _gen_edit(self, key: str, value, now: bool = False):
        """A look value changed: shown on the monitor at once, kept after a short pause (one Undo step)."""
        if self._gen_filling:
            return
        c = self._gen_clip()
        if c is None:
            return
        self._gen_pending[key] = value
        vals = dict(self._gen_pending)
        self.monitor.preview_with(lambda q: q.set_gen([c.id], vals))
        if now:
            self._gen_commit()
        else:
            self._gen_timer.start()

    def _gen_commit(self):
        self._gen_timer.stop()
        vals, self._gen_pending = self._gen_pending, {}
        c = self._gen_clip()
        if vals and c is not None:
            ids = [i for i in self.timeline.selected if self.project.media_of(self.project.clip(i)).kind ==
                   self.project.media_of(c).kind]
            if not self.apply(lambda p: p.set_gen(ids, vals), "Title changed" if
                              self.project.media_of(c).kind == "title" else "Look changed"):
                self.monitor.clear_override()

    def _gen_refresh(self):
        c = self._gen_clip()
        self.gen_box.setVisible(c is not None)
        if c is None or self._gen_pending:
            return
        kind = self.project.media_of(c).kind
        self.gen_head.setText(f"<b>{ {'title': 'Title', 'shape': 'Shape', 'color': 'Colour'}[kind] }</b>")
        self.gen_pages.setCurrentIndex(list(self.GEN_FIELDS).index(kind))
        g = vtitles.look(kind, c.gen)
        ws = self.gen_widgets[kind]
        self._gen_filling = True
        try:
            for key, ctl in ws["_ctl"].items():
                w, v = ws[key], g.get(key)
                w.blockSignals(True)
                if ctl == "text":
                    if w.toPlainText() != v:
                        w.setPlainText(str(v))
                elif ctl == "line":
                    if w.text() != v:
                        w.setText(str(v))
                elif ctl == "combo":
                    w.setCurrentIndex(max(0, w.findData(v)))
                elif ctl == "font":
                    from PySide6.QtGui import QFont as _QF
                    w.setCurrentFont(_QF(v or QFont().family()))
                elif ctl == "pct":
                    w.setValue(float(v) * 100)
                elif ctl in ("secs", "deg"):
                    w.setValue(float(v))
                elif ctl == "bool":
                    w.setChecked(bool(v))
                else:
                    w.set_colour(v or "#000000")
                    if ctl == "colour2" and not v:              # (no gradient: say so, no chip)
                        w.setIcon(QIcon())
                        w.setText("None – one colour")
                w.blockSignals(False)
            lower = g.get("layout") == "lower_third"
            if "accent" in ws:
                ws["accent"].setEnabled(lower)
        finally:
            self._gen_filling = False

    def _trans_refresh(self):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        c = self.project.clip(ids[0]) if ids else None
        self.trans_box.setVisible(c is not None)
        if c is None:
            return
        audio = self.project.track(c.track).kind == "audio"
        self.t_type.blockSignals(True)
        self.t_type.clear()
        self.t_type.addItem("None", "")
        if audio:
            self.t_type.addItem("Cross-fade", "crossfade")
        else:
            for k, v in ve.TRANSITIONS.items():
                self.t_type.addItem(theme.icon(TRANS_ICONS.get(k, "transition")), v, k)
        spec = c.trans or {}
        self.t_type.setCurrentIndex(max(0, self.t_type.findData(spec.get("type", ""))))
        self.t_type.blockSignals(False)
        for w, v in ((self.t_dur, float(spec.get("dur", ve.DEFAULT_TRANS["dur"]))),):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.t_dir.setCurrentIndex(max(0, self.t_dir.findData(spec.get("dir", "left"))))
        self.t_soft.setValue(int(round(float(spec.get("soft", 0.1)) * 100)))
        self.t_ease.setCurrentIndex(max(0, self.t_ease.findData(spec.get("ease", "smooth"))))
        on = bool(spec)
        kind = spec.get("type", "")
        self.t_dur.setEnabled(on)
        self.t_dir.setEnabled(on and kind in ve.DIRECTED)
        self.t_soft.setEnabled(on and kind in ("wipe", "iris"))
        self.t_ease.setEnabled(on and not audio)
        sp = self.project.trans_span(c)
        if not on:
            self.t_note.setText("")
        elif sp is None or sp[2] is None:
            self.t_note.setText("Nothing just before this clip on its track: it comes in over the tracks below."
                                if not audio else "Nothing just before it: the sound fades in.")
        else:
            real = sp[1] - sp[0]
            self.t_note.setText(f"Plays {real:.2f} s, centred on the cut" +
                                (" (shortened to fit the clips)" if real < float(spec.get("dur", 1)) - 1e-3 else ""))

    def _trans_changed(self):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        if not ids:
            return
        kind = self.t_type.currentData()
        if not kind:
            spec = None
        else:
            spec = {"type": kind, "dur": self.t_dur.value(), "dir": self.t_dir.currentData(),
                    "soft": self.t_soft.value() / 100, "ease": self.t_ease.currentData()}
        self.apply(lambda p: p.set_transition(ids, spec), "Transition changed" if spec else "Transition removed")

    def _fades_refresh(self):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        cs = [self.project.clip(i) for i in ids]
        cs = [c for c in cs if self.project.track(c.track).kind == "audio"]
        self.fades_box.setVisible(bool(cs))
        if cs:
            for sp, v in ((self.f_in, cs[0].fade_in), (self.f_out, cs[0].fade_out)):
                sp.blockSignals(True)
                sp.setValue(v)
                sp.blockSignals(False)

    def _fade_changed(self, which: str, v: float):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        self.apply(lambda p: p.set_fades(ids, fade_in=v if which == "in" else None,
                                         fade_out=v if which == "out" else None), f"Fade {which} {v:.2f} s")

    # ------------------------------------------------------------------ speed and colour (Phase 55)
    def _speed_box(self) -> QWidget:
        box = QFrame(objectName="card")
        f = QFormLayout(box)
        f.setContentsMargins(8, 6, 8, 8)
        f.addRow(QLabel("<b>Speed</b>"))
        self.s_speed = QDoubleSpinBox(minimum=ve.SPEED_MIN * 100, maximum=ve.SPEED_MAX * 100, decimals=1,
                                      singleStep=10, suffix=" %")
        self.s_speed.setKeyboardTracking(False)
        self.s_speed.setToolTip("Speed")
        self.s_speed.valueChanged.connect(lambda v: self._speed_apply(speed=v / 100))
        quick = QHBoxLayout()
        quick.setSpacing(2)
        for pct, text in ((25, "¼×"), (50, "½×"), (100, "1×"), (200, "2×"), (400, "4×")):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(f"{pct} %")
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _c=False, v=pct: self._speed_apply(speed=v / 100))
            quick.addWidget(b)
        quick.addStretch()
        self.s_rev = QCheckBox("Backwards")
        self.s_rev.toggled.connect(lambda on: self._speed_apply(reverse=on))
        self.s_frames = QComboBox()                                # (Phase 58: optical flow too)
        for label, v in (("Repeat frames", ""), ("Blend frames", "blend"),
                         ("Optical flow (new in-between frames)", "flow")):
            self.s_frames.addItem(label, v)
        self.s_frames.setToolTip("Slow motion")
        self.s_frames.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)   # (Phase 86: fits)
        self.s_frames.setMinimumContentsLength(10)
        self.s_frames.activated.connect(lambda _i: self._speed_apply(blend=self.s_frames.currentData() == "blend",
                                                                     flow=self.s_frames.currentData() == "flow"))
        self.s_pitch = QCheckBox("Keep the sound's pitch")
        self.s_pitch.toggled.connect(lambda on: self._speed_apply(keep_pitch=on))
        self.s_ripple = QCheckBox("Move the clips after it")
        self.s_ripple.setChecked(True)
        self.s_ripple.setToolTip("Move the clips after")
        self.s_ramp = QComboBox()
        self.s_ramp.addItem("None (one speed)", "")
        for k, (label, _pts) in ve.RAMPS.items():
            self.s_ramp.addItem(label, k)
        self.s_ramp.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.s_ramp.setMinimumContentsLength(6)
        self.s_ramp.activated.connect(self._ramp_chosen)
        self.s_note = QLabel("", objectName="hint", wordWrap=True)
        f.addRow("Speed", self.s_speed)
        f.addRow(quick)
        f.addRow("Ramp", self.s_ramp)
        f.addRow("Slow motion", self.s_frames)
        for w in (self.s_rev, self.s_pitch, self.s_ripple):
            f.addRow(w)
        f.addRow(self.s_note)
        self.speed_box = box
        return box

    def _speed_ids(self):
        return [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]

    def _speed_apply(self, **kw):
        if getattr(self, "_speed_filling", False):
            return
        ids = self._speed_ids()
        if not ids:
            return
        ripple = self.s_ripple.isChecked()
        what = ("Speed " + f"{kw['speed'] * 100:g} %" if "speed" in kw else "Backwards" if kw.get("reverse") else
                "Forwards" if "reverse" in kw else "Optical-flow slow motion" if kw.get("flow") else
                "Speed setting changed")
        if not self.apply(lambda p: p.set_speed(ids, ripple=ripple, **kw), what):
            self._speed_refresh()

    def _ramp_chosen(self, _i):
        ids = self._speed_ids()
        key = self.s_ramp.currentData()
        ripple = self.s_ripple.isChecked()
        if not self.apply(lambda p: p.set_ramp(ids, key or None, ripple=ripple),
                          f"Speed ramp: {self.s_ramp.currentText()}" if key else "Speed ramp removed"):
            self._speed_refresh()

    def _speed_refresh(self):
        ids = self._speed_ids()
        cs = [self.project.clip(i) for i in ids]
        c = cs[0] if cs else None
        m = self.project.media_of(c) if c else None
        self.speed_box.setVisible(c is not None and not m.still)
        if c is None or m.still:
            return
        self._speed_filling = True
        try:
            self.s_speed.setValue(c.rate() * 100)
            self.s_speed.setEnabled(not c.ramp)
            self.s_rev.setChecked(c.reverse)
            self.s_frames.setCurrentIndex(2 if c.flow else 1 if c.blend else 0)
            self.s_frames.setEnabled(self.project.track(c.track).kind == "video")
            self.s_pitch.setChecked(c.keep_pitch)
            key = next((k for k, (_l, pts) in ve.RAMPS.items() if ve.clean_ramp(pts) == c.ramp), "")
            self.s_ramp.setCurrentIndex(max(0, self.s_ramp.findData(key)) if c.ramp else 0)
            self.s_ramp.setEnabled(self.project.track(c.track).kind == "video")
        finally:
            self._speed_filling = False
        fps = self.project.fps
        bits = [f"Length {ve.timecode(c.dur, fps)}", f"shows {c.span():.2f} s of the file"]
        if c.ramp:
            bits.append(f"average {c.rate() * 100:.0f} %")
        self.s_note.setText(" · ".join(bits))

    # ------------------------------------------------------------------ sound studio (Phase 57)
    def _sound_box(self) -> QWidget:
        box = QFrame(objectName="card")
        f = QFormLayout(box)
        f.setContentsMargins(8, 6, 8, 8)
        f.addRow(QLabel("<b>Sound</b>"))
        self.a_pan = QSlider(Qt.Horizontal)
        self.a_pan.setRange(-100, 100)
        self.a_pan.setToolTip("Balance")
        self.a_pan_l = QPushButton("C")
        self.a_pan_l.setFlat(True)
        self.a_pan_l.setFixedWidth(40)
        self.a_pan_l.setToolTip("Centre")
        self.a_pan_l.clicked.connect(lambda: (self.a_pan.setValue(0), self._sound_set(pan=0.0)))
        self.a_pan.valueChanged.connect(lambda v: (self.a_pan_l.setText(ss.pan_text(v / 100)),
                                                   None if self.a_pan.isSliderDown() else self._sound_set(pan=v / 100)))
        self.a_pan.sliderReleased.connect(lambda: self._sound_set(pan=self.a_pan.value() / 100))
        pr = QHBoxLayout()
        pr.addWidget(self.a_pan, 1)
        pr.addWidget(self.a_pan_l)
        self.a_chan = QComboBox()
        for k, label in vaudio.CHANNELS.items():
            self.a_chan.addItem(label, k)
        self.a_chan.activated.connect(lambda _i: self._sound_set(channels=self.a_chan.currentData()))
        self.a_target = QComboBox()
        for w in (self.a_chan, self.a_target):                   # (narrow panels: the text is cut, not the panel)
            w.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            w.setMinimumContentsLength(8)
        kr = QHBoxLayout()
        kr.setSpacing(2)
        for icon, tip, fn in (("plus-circle-outline", "A volume keyframe at the playhead", self._vol_key_here),
                              ("minus-circle-outline", "Remove volume keyframe",
                               self._vol_key_remove),
                              ("close-circle-outline", "Remove all volume keyframes", lambda: self.apply(
                                  lambda p: p.clear_vol_keys(self._sound_ids()), "Volume keyframes removed"))):
            b = QToolButton()
            b.setIcon(theme.icon(icon))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            kr.addWidget(b)
        self.a_keys_l = QLabel("", objectName="hint")
        kr.addWidget(self.a_keys_l, 1)
        lr = QHBoxLayout()
        for _k, (label, v) in vaudio.LOUDNESS.items():
            if v is not None:
                self.a_target.addItem(label.split(" – ")[-1], v)
        self.a_target.setCurrentIndex(max(0, self.a_target.findData(-16.0)))
        norm = QPushButton("Apply")
        norm.setToolTip("Apply")
        norm.clicked.connect(lambda: self.sound_tool("normalize", target=self.a_target.currentData()))
        lr.addWidget(self.a_target, 1)
        lr.addWidget(norm)
        self.a_rack = ss.FxRack(measure=self._measure_noise, save=self.save_sound_preset)
        self.a_rack.changed.connect(lambda _fx: self._afx_timer.start())
        f.addRow("Balance", pr)
        f.addRow("Channels", self.a_chan)
        f.addRow("Keyframes", kr)
        f.addRow(moved_to_help())
        f.addRow("Loudness", lr)
        f.addRow(QLabel("<b>Effects</b>"))
        f.addRow(self.a_rack)
        self.sound_box = box
        return box

    def _sound_ids(self) -> list[str]:
        sel = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        return [c.id for c in self.project.sounds(sel)]

    def _sound_refresh(self):
        ids = self._sound_ids()
        self.sound_box.setVisible(bool(ids))
        if not ids:
            return
        c = self.project.clip(ids[0])
        for w in (self.a_pan, self.a_chan):
            w.blockSignals(True)
        try:
            self.a_pan.setValue(int(round(c.pan * 100)))
            self.a_pan_l.setText(ss.pan_text(c.pan))
            self.a_chan.setCurrentIndex(max(0, self.a_chan.findData(c.channels)))
        finally:
            for w in (self.a_pan, self.a_chan):
                w.blockSignals(False)
        n = len(c.vol_keys)
        self.a_keys_l.setText(f"{n} keyframe{'s' if n != 1 else ''}" if n else "none")
        if not self._afx_timer.isActive():
            self._afx_ids = ids
            self.a_rack.set_chain(c.afx)

    def _sound_set(self, **kw):
        ids = self._sound_ids()
        if not ids:
            return
        c = self.project.clip(ids[0])
        if all(getattr(c, k) == v for k, v in kw.items()):
            return
        what = (f"Balance {ss.pan_text(kw['pan'])}" if "pan" in kw else
                f"Channels: {vaudio.CHANNELS.get(kw.get('channels'), '')}")
        self.apply(lambda p: p.set_sound(ids, **kw), what)

    def _afx_commit(self):
        ids = getattr(self, "_afx_ids", None) or self._sound_ids()
        ids = [i for i in ids if any(c.id == i for c in self.project.clips)]
        fx = copy.deepcopy(self.a_rack.fx)
        if not ids or all(self.project.clip(i).afx == fx for i in ids):
            return
        self.apply(lambda p: p.set_afx(ids, fx), f"Sound effects: {vaudio.describe(fx) or 'none'}")

    def _afx_flush(self):
        """A pending effects change is kept before the selection moves on."""
        if self._afx_timer.isActive():
            self._afx_timer.stop()
            self._afx_commit()

    def _vol_key_here(self):
        t = self.playhead
        cs = [self.project.clip(i) for i in self._sound_ids()]
        c = next((c for c in cs if c.start - 1e-6 <= t <= c.end + 1e-6), None)
        if c is None:
            self.say("Move the playhead over the sound clip first", error=True)
            return
        cid = c.id
        self.apply(lambda p: p.set_vol_key(cid, t), "Volume keyframe added")

    def _vol_key_remove(self):
        t = self.playhead
        best = None
        for cid in self._sound_ids():
            c = self.project.clip(cid)
            for i, k in enumerate(c.vol_keys):
                d = abs(c.tl_time(k[0]) - t)
                if best is None or d < best[0]:
                    best = (d, cid, i)
        if best is None:
            self.say("This clip has no volume keyframes", error=True)
            return
        _d, cid, i = best
        self.apply(lambda p: p.remove_vol_key(cid, i), "Volume keyframe removed")

    def _measure_noise(self, rack):
        ids = self._sound_ids()
        if not ids:
            return
        snap = self.project.copy()
        cid = ids[0]
        self.say("Measuring the noise…")
        run_in_thread(lambda: ss.noise_floor(snap, cid),
                      lambda v: (rack.set_param("floor", v), self.say(f"Noise level {v:.0f} dB")),
                      lambda m: self.say(f"The noise couldn't be measured: {m}", error=True))

    def _sound_menu(self) -> QMenu:
        m = QMenu(self)
        m.addAction(theme.icon("tune-vertical"), "Mixer", lambda: self.show_workspace("audio"))
        m.addAction(theme.icon("microphone-outline"), "Record a voice-over…", self.voice_over)
        m.addSeparator()
        for mode, icon, text in (("mix", "auto-fix", "Mix in one click…"),                           # (30 Dec 2026)
                                 ("duck", "music-note-off-outline", "Turn the music down under speech…"),
                                 ("sync", "align-horizontal-left", "Line up the selected clips by their sound…"),
                                 ("normalize", "equalizer-outline", "Make the selected clips equally loud…"),
                                 ("loudness", "gauge", "Loudness of the timeline…")):
            act = m.addAction(theme.icon(icon), text, lambda md=mode: self.sound_tool(md))
            if mode in ("sync", "normalize"):                   # Phase 88: greyed until it can work, and says why
                ready.menu_needs(m, act, self._has_selected_clip, "Select the clips on the timeline first")
            else:
                ready.menu_needs(m, act, self._has_clips, "Add a clip to the timeline first")
        m.addSeparator()
        m.addAction(theme.icon("tune"), "Master effects…", lambda: self.track_effects(""))
        return m

    def _has_clips(self) -> bool:
        return bool(self.project.clips)

    def _has_selected_clip(self) -> bool:
        sel = self.timeline.selected
        return any(c.id in sel for c in self.project.clips)

    def sound_tool(self, mode: str, **preset):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        if not ids and mode in ("sync", "normalize"):
            self.say("Select the clips on the timeline first", error=True)
            return None
        if not self.project.clips:
            self.say("The timeline is empty", error=True)
            return None
        dlg = SmartDialog(self, mode, ids)
        if "target" in preset and hasattr(dlg, "n_target"):
            dlg.n_target.setCurrentIndex(max(0, dlg.n_target.findData(preset["target"])))
        self._smart_dialog = dlg
        dlg.open()
        if mode == "mix":                                    # (nothing to choose: it listens at once)
            dlg.start()
        return dlg

    def voice_over(self):
        dlg = ss.VoiceOverDialog(self)
        self._voice_dialog = dlg
        dlg.open()
        return dlg

    def place_recording(self, path: str, t: float, tid: str | None = None) -> bool:
        """A recording (voice-over) onto an audio track at timeline time t – the chosen track when it is free
        there, else a new one."""
        new = []

        def add(p):
            m = p.add_media(path)
            s = p.q(t)
            track = tid if tid and p._free(tid, s, s + m.duration) else None
            if track is None:
                track = p.add_track("audio").id
            new.extend(p.place(m.id, track, s))
        if self.apply(add, f"Voice-over added: {os.path.basename(path)}"):
            self.timeline.set_selection(set(new))
            return True
        return False

    # ---- the mixer
    def _mix_live(self, fn):
        """While a fader or balance knob is dragged: the new mix plays at once (nothing is changed yet)."""
        prev = self.monitor._prev
        if prev is None:
            return
        q = self.project.copy()
        try:
            fn(q)
        except ve.EditError:
            return
        import dataclasses
        live = dataclasses.replace(prev, tracks={tid: ve.track_chain(q.track(tid)) for tid in prev.tracks},
                                   master=ve.master_chain(q))
        self.monitor.remix(live)

    def mixer_volume(self, tid: str, db: float, final: bool):
        def change(p):
            if tid:
                p.set_track_sound(tid, volume_db=db)
            else:
                p.set_master(volume_db=db)
        if not final:
            self._mix_live(change)
            return
        now = self.project.track(tid).volume_db if tid else self.project.master_db
        if abs(now - db) > 0.01:
            name = self.project.track(tid).name if tid else "Master"
            self.apply(change, f"{name} {db:+.1f} dB")

    def mixer_pan(self, tid: str, v: float, final: bool):
        if not tid:
            return
        if not final:
            self._mix_live(lambda p: p.set_track_sound(tid, pan=v))
            return
        if abs(self.project.track(tid).pan - v) > 1e-3:
            self.apply(lambda p: p.set_track_sound(tid, pan=v),
                       f"{self.project.track(tid).name} balance {ss.pan_text(v)}")

    def mixer_toggle(self, tid: str, what: str):
        self.toggle_track(tid, what)

    def track_effects(self, tid: str):
        if tid and not any(t.id == tid for t in self.project.tracks):   # (Phase 84: a track removed meanwhile)
            self.say("That track isn't there any more", error=True)
            return None
        dlg = self._fx_dialogs.get(tid)
        if dlg is None:
            dlg = ss.FxDialog(self, tid)
            self._fx_dialogs[tid] = dlg
        else:
            dlg.sync()
        dlg.show()
        dlg.raise_()
        return dlg

    # ------------------------------------------------------------------ speed: proxies, render cache, GPU (Phase 58)
    def _playback_box(self) -> QWidget:
        box = QFrame(objectName="card")
        f = QFormLayout(box)
        f.setContentsMargins(8, 6, 8, 8)
        f.addRow(QLabel("<b>Smooth playback</b>"))
        self.pb_proxy = QCheckBox("Use proxies on the monitor")
        self.pb_proxy.setToolTip("Use proxies")
        self.pb_proxy.toggled.connect(lambda on: self.apply(lambda p: setattr(p, "proxy_on", on),
                                                            "Proxies on" if on else "Proxies off"))
        self.pb_size = QComboBox()
        for h, label in vcache.PROXY_SIZES.items():
            self.pb_size.addItem(label, h)
        self.pb_size.activated.connect(lambda _i: self.apply(
            lambda p: setattr(p, "proxy_height", self.pb_size.currentData()), "Proxy size changed"))
        self.pb_auto = QCheckBox("Make them for big videos when added")
        self.pb_auto.setToolTip("Proxies for big videos")
        mk_tip = "Make proxies now"
        self.pb_auto.toggled.connect(lambda on: self.apply(lambda p: setattr(p, "proxy_auto", on), "Proxy setting "
                                                                                                    "changed"))
        mk = QPushButton(theme.icon("file-video-outline"), "Make proxies now")
        mk.setToolTip(mk_tip)
        mk.clicked.connect(lambda: self.make_proxies(None))
        self.pb_proxy_l = QLabel("", objectName="hint", wordWrap=True)
        self.pb_cache = QCheckBox("Play rendered parts from the cache")
        self.pb_cache.setToolTip("Play rendered parts")
        self.pb_cache.toggled.connect(lambda on: self.apply(lambda p: setattr(p, "render_cache", on),
                                                            "Render cache on" if on else "Render cache off"))
        self.pb_autorender = QCheckBox("Render heavy parts when idle")
        self.pb_autorender.setChecked(bool(self.s.editor_auto_render))
        self.pb_autorender.setToolTip("Render when idle")
        self.pb_autorender.toggled.connect(self._auto_render_toggled)
        self.pb_cache_l = QLabel("", objectName="hint", wordWrap=True)
        row = QHBoxLayout()
        clr = QPushButton("Clear the cache")
        clr.clicked.connect(self.clear_render_cache)
        clp = QPushButton("Delete all proxies")
        clp.clicked.connect(self.clear_proxies)
        row.addWidget(clr)
        row.addWidget(clp)
        self.pb_gpu = QCheckBox("Decode with the graphics card")
        self.pb_gpu.setChecked(bool(self.s.editor_gpu_decode))
        self.pb_gpu.setToolTip("Graphics card decoding")
        self.pb_gpu.toggled.connect(self._gpu_toggled)
        self.pb_gpu_l = QLabel("", objectName="hint", wordWrap=True)
        f.addRow(self.pb_proxy)
        f.addRow("Proxy size", self.pb_size)
        f.addRow(self.pb_auto)
        f.addRow(mk)
        f.addRow(self.pb_proxy_l)
        f.addRow(self.pb_cache)
        f.addRow(self.pb_autorender)
        f.addRow(self.pb_cache_l)
        f.addRow(row)
        f.addRow(self.pb_gpu)
        f.addRow(self.pb_gpu_l)
        # Phase 88 (the owner's clutter check): these eight settings live in their own small window now; the panel
        # has one button for them (the defaults are as before)
        self.pb_dialog = QDialog(self)
        self.pb_dialog.setWindowTitle("Playback settings")
        dl = QVBoxLayout(self.pb_dialog)
        dl.addWidget(box)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.pb_dialog.reject)
        dl.addWidget(close)
        self.pb_open = QPushButton(theme.icon("tune-variant"), "Playback settings…")
        self.pb_open.setToolTip("Proxies, render cache, graphics card")
        self.pb_open.clicked.connect(self.open_playback_settings)
        return self.pb_open

    def open_playback_settings(self):
        self._playback_refresh()
        self.pb_dialog.show()
        self.pb_dialog.raise_()

    def _playback_refresh(self, sizes: bool = True):
        p = self.project
        for w, v in ((self.pb_proxy, p.proxy_on), (self.pb_auto, p.proxy_auto), (self.pb_cache, p.render_cache)):
            w.blockSignals(True)
            w.setChecked(v)
            w.blockSignals(False)
        self.pb_size.setCurrentIndex(max(0, self.pb_size.findData(p.proxy_height)))
        big = [m for m in p.media.values() if vcache.needs_proxy(m, p.proxy_height) and os.path.exists(m.path)]
        made = [m for m in big if vcache.have_proxy(m.path, p.proxy_height)]
        busy = len(self._proxy_q) + (1 if self._proxy_now else 0)
        text = (f"Proxies: {len(made)} of {len(big)} big videos" if big else "No video here needs a proxy at this "
                "size")
        if busy:
            text += f" · making {busy}"
        if sizes:
            text += f" · {vcache.human(vcache.folder_size(vcache.proxy_dir()))} on disk"
            self.pb_cache_l.setText(f"Render cache: {vcache.human(vcache.folder_size(vcache.render_dir()))} on disk "
                                    f"(the oldest parts go above {vcache.human(vcache.CACHE_LIMIT)}). Render → the "
                                    f"zone, Shift+Enter.")
        self.pb_proxy_l.setText(text)
        self.pb_gpu_l.setText(("Graphics card decoding: " + (vcache.HW or "not found on this PC – the processor "
                                                             "decodes")) if self.s.editor_gpu_decode else
                              "The processor decodes the videos.")

    def _gpu_toggled(self, on: bool):
        self.s.editor_gpu_decode = bool(on)
        try:
            from .. import config
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        if not on:
            vcache.HW = ""
            self.monitor.reset_painter()
            self._playback_refresh(False)
            return
        self.pb_gpu_l.setText("Trying the graphics card…")

        def found(hw):
            vcache.HW = hw
            self.monitor.reset_painter()
            self._playback_refresh(False)
            self.say(f"Graphics card decoding: {hw}" if hw else "No graphics-card decoding works on this PC – the "
                     "processor decodes")
        run_in_thread(vcache.hw_probe, found, lambda m: found(""))

    def _auto_render_toggled(self, on: bool):
        self.s.editor_auto_render = bool(on)
        try:
            from .. import config
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        if on:
            self._auto_timer.start()
        elif self._render_job and self._render_job.get("auto"):
            self.stop_render()

    # ---- proxies
    def make_proxies(self, ids: list[str] | None, force: bool = False):
        """Queue proxies for these files (None: every big video in the project)."""
        p = self.project
        h = p.proxy_height
        ms = [p.media[i] for i in ids if i in p.media] if ids else list(p.media.values())
        todo = [m for m in ms if m.kind == "video" and m.has_video and os.path.exists(m.path)
                and (force or vcache.needs_proxy(m, h)) and not vcache.have_proxy(m.path, h)]
        todo = [m for m in todo if m.id not in {x[0].id for x in self._proxy_q}
                and not (self._proxy_now and self._proxy_now[0].id == m.id)]
        if not todo:
            self.say("Every big video has its proxy" if not ids else "That file has its proxy already (or is small)")
            return 0
        self._proxy_q += [(m, h) for m in todo]
        self.say(f"Making {len(todo)} prox{'y' if len(todo) == 1 else 'ies'}…")
        self._next_proxy()
        return len(todo)

    def _next_proxy(self):
        if self._proxy_now or not self._proxy_q:
            return
        m, h = self._proxy_q.pop(0)
        self._proxy_now = (m, h)
        self._proxy_pct[m.id] = 0
        stop = self._proxy_stop

        def prog(f):
            pct = int(f * 100)
            if pct != self._proxy_pct.get(m.id):
                self._proxy_pct[m.id] = pct
                ui(self._fill_bin)

        def job():
            return vcache.make_proxy(m, h, prog, stop)

        def done(_path):
            self._proxy_now = None
            self._proxy_pct.pop(m.id, None)
            self._fill_bin()
            self.monitor.set_project(self.project.copy(), self.playhead)
            if self.props.currentIndex() == 0:
                self._playback_refresh()
            if not self._proxy_q:
                self.say(f"Proxy ready: {m.label}")
            self._next_proxy()

        def failed(msg):
            self._proxy_now = None
            self._proxy_pct.pop(m.id, None)
            self._fill_bin()
            if "Stopped" not in msg:
                self.say(f"The proxy for {m.label} couldn't be made: {msg[-200:]}", error=True)
            self._next_proxy()
        run_in_thread(job, done, failed)

    def delete_proxy(self, ids: list[str]):
        n = sum(vcache.delete_proxy(self.project.media[i].path) for i in ids if i in self.project.media)
        self._fill_bin()
        self.monitor.reset_painter()
        self.say(f"{n} prox{'y' if n == 1 else 'ies'} deleted")

    def clear_proxies(self):
        self._proxy_q.clear()
        freed = vcache.clear_folder(vcache.proxy_dir())
        self._fill_bin()
        self.monitor.reset_painter()
        self._playback_refresh()
        self.say(f"Proxies deleted – {vcache.human(freed)} freed")

    # ---- the render cache
    def _render_menu(self) -> QMenu:
        m = QMenu(self)
        m.addAction(theme.icon("play-box-outline"), "Render the zone (or the whole timeline)\tShift+Enter",
                    lambda: self.render_parts("zone"))
        m.addAction(theme.icon("filmstrip"), "Render the whole timeline", lambda: self.render_parts("all"))
        m.addAction(theme.icon("stop"), "Stop rendering", self.stop_render)
        m.addSeparator()
        a = m.addAction("Render heavy parts by itself when idle")
        a.setCheckable(True)
        m.aboutToShow.connect(lambda: a.setChecked(bool(self.s.editor_auto_render)))
        a.toggled.connect(lambda on: self.pb_autorender.setChecked(on))
        m.addAction(theme.icon("delete-outline"), "Clear the render cache", self.clear_render_cache)
        return m

    def render_parts(self, which: str = "zone"):
        """Paint the heavy parts of the zone / the timeline into the render cache, in the background."""
        p = self.project.copy()
        if p.duration() <= 0:
            return
        if which == "zone" and p.zone:
            a, b = p.zone
        else:
            a, b = 0.0, p.duration()
        idxs = [i for i in vcache.segments(p, a, b) if vcache.heavy(p, i) and not vcache.cached(p, i)]
        if which == "auto":
            here = vcache.seg_of(p, self.playhead)
            idxs.sort(key=lambda i: (i < here, abs(i - here)))
        if not idxs:
            if which != "auto":
                self.say("Nothing here needs rendering – it plays smoothly as it is")
            return
        self.stop_render()
        stop = threading.Event()
        self._render_job = {"stop": stop, "auto": which == "auto", "total": len(idxs), "done": 0}
        job = self._render_job
        from .. import timeleft
        left = timeleft.TimeLeft()
        if not job["auto"]:
            self.say(f"Rendering {len(idxs)} part(s)…")

        def prog(done, total):
            k = int(done)
            if k != job["done"]:
                job["done"] = k
                ui(self.timeline.viewport().update)
            pct = int(done / max(1, total) * 100)
            left.feed(done / max(1, total))
            sec = left.seconds()
            text = f"Render {pct} %" + (f" · {timeleft.say(sec).replace('about ', '')}" if sec is not None and pct < 100 else "")
            if text != job.get("text"):
                job["text"] = text
                ui(lambda: self._render_job is job and self.render_b.setText(text))

        def work():
            return vcache.render_segments(p, idxs, stop, prog)

        def done(n):
            if self._render_job is job:
                self._render_job = None
            self.render_b.setText("Render")
            self.timeline._seg_state = {}
            self.timeline.viewport().update()
            self.monitor.set_project(self.project.copy(), self.playhead)
            if self.props.currentIndex() == 0:
                self._playback_refresh()
            if not job["auto"]:
                self.say(f"Rendered {n} part(s) – they play from the render cache")

        def failed(msg):
            if self._render_job is job:
                self._render_job = None
            self.render_b.setText("Render")
            self.timeline._seg_state = {}
            self.timeline.viewport().update()
            if "Stopped" not in msg and not job["auto"]:
                self.say(f"Rendering stopped: {msg[-200:]}", error=True)

        def runner():
            try:
                return work()
            except vcache.Stopped:
                raise InterruptedError("Stopped") from None
        run_in_thread(runner, done, failed)

    def stop_render(self):
        if self._render_job:
            self._render_job["stop"].set()
            self._render_job = None
            self.render_b.setText("Render")

    def clear_render_cache(self):
        self.stop_render()
        freed = vcache.clear_folder(vcache.render_dir())
        self.timeline._seg_state = {}
        self.timeline.viewport().update()
        self.monitor.reset_painter()
        if self.props.currentIndex() == 0:
            self._playback_refresh()
        self.say(f"Render cache cleared – {vcache.human(freed)} freed")

    def _auto_render(self):
        if (not self.s.editor_auto_render or self.monitor.playing() or self._render_job or
                (self._export_stop is not None and self.ex_prog.isVisible())):
            return
        self.render_parts("auto")

    # ------------------------------------------------------------------ exchange, templates, presets (Phase 59)
    def _new_menu(self) -> QMenu:
        m = QMenu(self)
        m.addAction(theme.icon("file-outline"), "Empty project", self.new_project)
        m.addSeparator()
        for key, (label, desc, _fn) in vtemplates.BUILTIN.items():
            m.addAction(theme.icon("file-star-outline"), label, lambda k=key: self.new_from_template(builtin=k))
        mine = m.addMenu(theme.icon("folder-star-outline"), "My templates")
        delm = QMenu("Delete a template", self)

        def fill():
            mine.clear()
            delm.clear()
            items = vtemplates.list_templates()
            for name, path in items:
                mine.addAction(name, lambda pth=path: self.new_from_template(path=pth))
                delm.addAction(name, lambda pth=path, n=name: self.delete_template(pth, n))
            if not items:
                a = mine.addAction("(none yet – Save this project as a template)")
                a.setEnabled(False)
            mine.addSeparator()
            mine.addMenu(delm).setEnabled(bool(items))
        mine.aboutToShow.connect(fill)
        m.setToolTipsVisible(True)
        m.addSeparator()
        m.addAction(theme.icon("content-save-cog-outline"), "Save this project as a template…", self.save_template)
        return m

    def new_from_template(self, builtin: str = "", path: str = "") -> bool:
        if not self.keep_changes():
            return False
        try:
            p = vtemplates.builtin(builtin) if builtin else vtemplates.load_template(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Template", f"Couldn't open the template: {e}")
            return False
        self._set_project(p)
        self.say(f"New project from “{vtemplates.BUILTIN[builtin][0] if builtin else os.path.splitext(os.path.basename(path))[0]}”")
        return True

    def save_template(self, name: str = "", keep_clips: bool | None = None) -> str:
        if not name:
            name, ok = QInputDialog.getText(self, "Save as a template", "Name of the template:",
                                            text=os.path.splitext(os.path.basename(self.project.path))[0]
                                            if self.project.path else "")
            if not ok or not name.strip():
                return ""
        if keep_clips is None:
            keep_clips = not self.project.clips or QMessageBox.question(
                self, "Save as a template", "Keep the clips in the template too?\n\nYes: every new project from it "
                "starts with these clips (intros, titles, music).\nNo: only the size, tracks, mixer and effects.") \
                == QMessageBox.Yes
        try:
            path = vtemplates.save_template(self.project, name, keep_clips)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Save as a template", str(e))
            return ""
        self.say(f"Template saved: {name} – New ▸ My templates")
        return path

    def delete_template(self, path: str, name: str):
        vtemplates.delete_template(path)
        self.say(f"Template deleted: {name}")

    def _exchange_menu(self) -> QMenu:
        m = QMenu(self)
        m.addAction(theme.icon("file-import-outline"), "Import a timeline (.otio, .xml, .fcpxml, .edl)…",
                    self.import_timeline)
        m.addSeparator()
        m.addAction(theme.icon("swap-horizontal"), "Save as OpenTimelineIO (.otio) – Kdenlive, Resolve…",
                    self.export_otio)
        m.addAction(theme.icon("file-export-outline"), "Save as Final Cut Pro XML (.xml) – Premiere, Resolve…",
                    self.export_xml)
        m.addSeparator()
        m.addAction(theme.icon("file-find-outline"), "Find missing files…", self.find_missing)
        m.addAction(theme.icon("package-variant-closed"), "Save a copy with all its files…", self.archive_project)
        m.addSeparator()
        m.addAction(theme.icon("export"), "Export my presets…", self.export_presets)
        m.addAction(theme.icon("import"), "Import presets…", self.import_presets)
        return m

    def import_timeline(self, path: str = "") -> bool:
        if not self.keep_changes():
            return False
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Import a timeline from another editor", "",
                                                  vexchange.IMPORT_FILTER)
            if not path:
                return False
        self.say(f"Reading {os.path.basename(path)}…")
        box = {}

        def done(res):
            p, notes = res
            self._set_project(p)
            self.dirty = True
            self.refresh(rebuild=False)
            miss = p.missing()
            text = f"Imported {os.path.basename(path)}: {len(p.clips)} clip(s) on {len(p.tracks)} track(s)."
            self.say(text)
            if notes or miss:
                box["msg"] = text + ("\n\n" + "\n".join(f"• {n}" for n in notes[:14]) if notes else "")
                if miss and not any("Find missing files" in n for n in notes):
                    box["msg"] += f"\n\n{len(miss)} file(s) aren't on this PC – Exchange → Find missing files."
                if not os.environ.get("UDP_NO_DIALOGS"):
                    QMessageBox.information(self, "Import a timeline", box["msg"])
            self._import_notes = notes

        def failed(msg):
            self.say(f"Couldn't import: {msg}", error=True)
            if not os.environ.get("UDP_NO_DIALOGS"):
                QMessageBox.warning(self, "Import a timeline", f"Couldn't import {os.path.basename(path)}:\n\n{msg}")
        run_in_thread(lambda: vexchange.import_timeline(path), done, failed)
        return True

    def export_xml(self, out: str = "") -> str:
        if not out:
            base = os.path.splitext(self.project.path)[0] if self.project.path else os.path.join(
                self.s.download_dir, "My video")
            out, _ = QFileDialog.getSaveFileName(self, "Save for Premiere Pro / DaVinci Resolve", base + ".xml",
                                                 "Final Cut Pro XML (*.xml)")
            if not out:
                return ""
        try:
            notes = vexchange.export_xmeml(self.project, out, os.path.splitext(os.path.basename(out))[0])
        except OSError as e:
            QMessageBox.warning(self, "Final Cut Pro XML", f"Couldn't save: {e}")
            return ""
        self.say(f"Saved {os.path.basename(out)} – in Premiere: File → Import; in Resolve: File → Import → "
                 f"Timeline" + (f" ({len(notes)} note(s))" if notes else ""))
        if notes and not os.environ.get("UDP_NO_DIALOGS"):
            QMessageBox.information(self, "Final Cut Pro XML", "Saved. Good to know:\n\n" +
                                    "\n".join(f"• {n}" for n in notes))
        return out

    def find_missing(self, folder: str = "") -> int:
        miss = self.project.missing()
        if not miss:
            self.say("Every file is where it should be")
            return 0
        if not folder:
            folder = QFileDialog.getExistingDirectory(self, f"Where are the {len(miss)} missing file(s)? (folders "
                                                            f"inside it are searched too)")
            if not folder:
                return 0
        self.say(f"Looking in {folder}…")
        snap = self.project.copy()

        def done(mapping):
            if not mapping:
                self.say(f"None of the {len(miss)} missing file(s) is in that folder", error=True)
                return
            self.apply(lambda p: vexchange.relink(p, mapping), f"Found {len(mapping)} of {len(miss)} missing file(s)")
            self.monitor.reset_painter()
        run_in_thread(lambda: vexchange.find_missing(snap, folder), done, lambda m: self.say(m, error=True))
        return len(miss)

    def archive_project(self, folder: str = "") -> bool:
        if not self.project.clips:
            return False
        name = os.path.splitext(os.path.basename(self.project.path))[0] if self.project.path else "My video"
        if not folder:
            parent = QFileDialog.getExistingDirectory(self, "Save a copy with all its files – choose where (a folder "
                                                            f"“{name}” is made there)")
            if not parent:
                return False
            folder = os.path.join(parent, name)
        if os.path.exists(folder) and os.listdir(folder):
            k = 2
            while os.path.exists(f"{folder} ({k})"):
                k += 1
            folder = f"{folder} ({k})"
        snap = self.project.copy()
        stop = threading.Event()
        self._archive_stop = stop
        last = [-1]

        def prog(f):
            pct = int(f * 100)
            if pct != last[0]:
                last[0] = pct
                ui(lambda: self.say(f"Copying the files… {pct} %"))

        def done(res):
            path, notes = res
            self._archive_out = path
            self.say(f"Saved a copy with its files: {path}" + (f" – {len(notes)} not copied" if notes else ""))
            if notes and not os.environ.get("UDP_NO_DIALOGS"):
                QMessageBox.information(self, "Save a copy with all its files", "\n".join(notes[:12]))
        run_in_thread(lambda: vexchange.archive(snap, folder, name, prog, stop), done,
                      lambda m: self.say(f"Couldn't save the copy: {m}", error=True))
        return True

    def export_presets(self, path: str = "") -> int:
        if not path:
            path, _ = QFileDialog.getSaveFileName(self, "Export my presets", os.path.join(
                self.s.download_dir, "editor presets.json"), "Presets (*.json)")
            if not path:
                return 0
        n = vtemplates.export_presets(path)
        self.say(f"{n} preset(s) exported to {os.path.basename(path)}")
        return n

    def import_presets(self, path: str = "") -> int:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Import presets", "", "Presets (*.json)")
            if not path:
                return 0
        try:
            n = vtemplates.import_presets(path)
        except ValueError as e:
            self.say(str(e), error=True)
            return 0
        self.say(f"{n} preset(s) imported")
        return n

    # ---- saved presets in the boxes
    def _ask_name(self, title: str, default: str = "") -> str:
        name, ok = QInputDialog.getText(self, title, "Name:", text=default)
        return name.strip() if ok else ""

    def _presets_menu(self, kind: str, apply_fn, save_fn) -> QMenu:
        """A menu of your saved presets of one kind: apply one, save the current one, delete one."""
        m = QMenu(self)
        delm = QMenu("Delete", self)

        def fill():
            m.clear()
            delm.clear()
            items = vtemplates.load_presets()[kind]
            for name, value in items.items():
                m.addAction(name, lambda v=value, n=name: apply_fn(n, v))
                delm.addAction(name, lambda n=name: (vtemplates.delete_preset(kind, n),
                                                     self.say(f"Preset deleted: {n}")))
            if not items:
                a = m.addAction("(none saved yet)")
                a.setEnabled(False)
            m.addSeparator()
            m.addAction(theme.icon("content-save-outline"), "Save this one…", save_fn)
            m.addMenu(delm).setEnabled(bool(items))
        m.aboutToShow.connect(fill)
        fill()
        return m

    def _my_button(self, text: str, tip: str, menu: QMenu) -> QToolButton:
        b = QToolButton()
        b.setIcon(theme.icon("star-outline"))
        b.setText(text)
        b.setToolTip(tip)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setPopupMode(QToolButton.InstantPopup)
        b.setFocusPolicy(Qt.NoFocus)
        b.setMenu(menu)
        return b

    def save_colour_preset(self, name: str = "") -> str:
        ids = self._grade_ids()
        if not ids:
            return ""
        name = name or self._ask_name("Save this colour as a look")
        if not name:
            return ""
        vtemplates.save_preset("colour", name, self.project.scope_grade(ids[0], self.colour_scope))
        self.say(f"Colour look saved: {name}")
        return name

    def apply_colour_preset(self, name: str, grade: dict):
        ids = self._grade_ids()
        if ids:
            scope = self.colour_scope
            self.apply(lambda p: (p.set_grade(ids, None, scope), p.set_grade(ids, grade, scope)), f"Colour look: {name}")

    def save_title_preset(self, name: str = "") -> str:
        c = self._gen_clip()
        if c is None:
            return ""
        name = name or self._ask_name("Save this title style")
        if not name:
            return ""
        kind = self.project.media_of(c).kind
        vtemplates.save_preset("title", name, {"kind": kind, "look": c.gen})
        self.say(f"Style saved: {name}")
        return name

    def apply_title_preset(self, name: str, value: dict):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)
               and self.project.media_of(self.project.clip(i)).kind == value.get("kind")]
        if not ids:
            self.say(f"Select a {value.get('kind', 'title')} clip first", error=True)
            return
        look = dict(value.get("look") or {})
        self.apply(lambda p: p.set_gen(ids, look), f"Style: {name}")

    def save_motion_preset(self, name: str = "") -> str:
        ids = self._picture_ids()
        if not ids:
            return ""
        c = self.project.clip(ids[0])
        name = name or self._ask_name("Save this clip's motion")
        if not name:
            return ""
        vtemplates.save_preset("motion", name, {"fit": c.fit, "props": c.props,
                                                "keys": {n: [[k[0] - c.inp, k[1], k[2]] for k in ks]
                                                         for n, ks in c.keys.items()}})
        self.say(f"Motion saved: {name}")
        return name

    def apply_motion_preset(self, name: str, motion: dict):
        ids = self._picture_ids()
        if ids:
            self._motion_apply(lambda p, ids2: p.paste_motion(ids2, dict(motion, inp=0.0)), f"Motion: {name}")

    def save_sound_preset(self, rack, name: str = "") -> str:
        if not rack.fx:
            self.say("Add effects first – then save them as a preset", error=True)
            return ""
        name = name or self._ask_name("Save this sound chain")
        if not name:
            return ""
        vtemplates.save_preset("sound", name, rack.fx)
        self.say(f"Sound chain saved: {name}")
        return name

    def _colour_box(self) -> QWidget:
        """Phase 89: three parts – light & colour, the wheels, the curves – one under the other beside the picture
        (Edit), side by side under it (the Colour workspace)."""
        from PySide6.QtWidgets import QBoxLayout

        from .editor_parts import MidSlider, SlideRow
        box = QFrame(objectName="card")
        self.colour_lay = QBoxLayout(QBoxLayout.TopToBottom, box)
        self.colour_lay.setContentsMargins(8, 6, 8, 8)
        self.colour_lay.setSpacing(8)
        part1 = QWidget()
        f = QVBoxLayout(part1)
        f.setContentsMargins(0, 0, 0, 0)
        f.setSpacing(4)
        self.colour_reset = reset = QPushButton(theme.icon("restore", theme.ACCENT), "Reset colour", objectName="linkButton")
        reset.clicked.connect(lambda: self._grade_apply(None, "Colour reset"))
        self.scope_box = QFrame(objectName="wsBar")
        sb = QHBoxLayout(self.scope_box)
        sb.setContentsMargins(3, 3, 3, 3)
        sb.setSpacing(2)
        self.scope_b = {}
        grp = QButtonGroup(self)
        for k, text in SCOPES.items():
            b = QToolButton(objectName="wsButton")
            b.setText(text)
            b.setCheckable(True)
            b.setChecked(k == "clip")
            b.setFocusPolicy(Qt.NoFocus)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _c=False, k=k: self.set_colour_scope(k))
            grp.addButton(b)
            sb.addWidget(b, 1)
            self.scope_b[k] = b
        self.scope_l = QLabel(objectName="hint")
        self.scope_l.setWordWrap(True)
        self.scope_l.hide()
        self.auto_b = QPushButton(theme.icon("auto-fix"), "Auto")
        self.auto_b.setToolTip("Put light and colour right")
        self.auto_b.clicked.connect(lambda: self.auto_colour())
        self._scope_row, self._auto_row = QVBoxLayout(), QHBoxLayout()
        f.addLayout(self._scope_row)
        f.addWidget(self.scope_l)
        f.addLayout(self._auto_row)
        title_row = QHBoxLayout()
        self.light_title = QLabel("Light", objectName="sectionTitle")
        self.colour_title = QLabel("Colour", objectName="sectionTitle")
        self.colour_title.setContentsMargins(0, 8, 0, 0)
        title_row.addWidget(self.light_title)
        self._auto_row.addWidget(reset)
        f.addLayout(title_row)
        looks = QWidget()
        lk = QVBoxLayout(looks)
        lk.setContentsMargins(0, 0, 0, 4)
        lk.setSpacing(6)
        self.g_look = QComboBox()
        for k, v in vgrade.LOOKS.items():
            self.g_look.addItem(v, k)
        self.g_look.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.g_look.setMinimumContentsLength(6)
        self.g_look.activated.connect(lambda _i: self._grade_edit("look", self.g_look.currentData(), now=True))
        self.g_look.setToolTip("Look")
        look_row = QHBoxLayout()
        look_row.addWidget(self.g_look, 1)
        look_row.addWidget(self._my_button("Mine", "My looks",
                                           self._presets_menu("colour", self.apply_colour_preset,
                                                              lambda: self.save_colour_preset())))
        lk.addLayout(look_row)
        lut = QHBoxLayout()
        self.g_lut = QLabel("No LUT", objectName="hint")
        self.g_lut.setWordWrap(True)
        load = QPushButton(theme.icon("palette-swatch-outline"), "LUT…")
        load.setToolTip("LUT")
        load.clicked.connect(self._load_lut)
        clear = QToolButton()
        clear.setIcon(theme.icon("close"))
        clear.setToolTip("No LUT")
        clear.clicked.connect(lambda: self._grade_edit("lut", None, now=True))
        lut.addWidget(self.g_lut, 1)
        lut.addWidget(load)
        lut.addWidget(clear)
        spins = QGridLayout()
        spins.setVerticalSpacing(2)
        f.addLayout(spins)
        f.addStretch(1)
        self.g_spins = {}
        self.g_rows = {}
        for key, label, lo, hi, step, suf, scale in (
                ("lut_mix", "Strength", 0, 100, 5, "%", 100.0),
                ("exposure", "Exposure", -4, 4, 0.1, "", 1.0),
                ("contrast", "Contrast", -100, 100, 5, "", 100.0),
                ("highlights", "Highlights", -100, 100, 5, "", 100.0),          # (Phase 90)
                ("shadows", "Shadows", -100, 100, 5, "", 100.0),
                ("temperature", "Temperature", -100, 100, 5, "", 100.0),
                ("tint", "Tint", -100, 100, 5, "", 100.0),
                ("saturation", "Saturation", 0, 300, 5, "%", 100.0),
                ("vibrance", "Vibrance", -100, 100, 5, "", 100.0)):
            sp = QDoubleSpinBox(minimum=lo, maximum=hi, singleStep=step, decimals=2 if scale == 1 else 0, suffix=suf)
            sp.setToolTip(label)
            sp.setKeyboardTracking(False)
            sp.setAccelerated(True)
            sp.valueChanged.connect(lambda v, k=key, sc=scale: self._grade_edit(k, v / sc))
            self.g_spins[key] = sp
            row = SlideRow(label, sp, vgrade.DEFAULTS[key] * scale)
            row.slider.sliderReleased.connect(self._grade_commit)
            if key == "lut_mix":                          # (the strength of the look or the LUT: with them)
                self.look_mix = row
                lk.addWidget(row)
                lk.addLayout(lut)
            else:
                self.g_rows[key] = row
        self._spins_grid = spins
        self._lay_spins(0)
        wheels = QHBoxLayout()
        self.g_wheels = {}
        self.g_masters = {}
        for key, label, scale in (("lift", "Lift", 0.25), ("gamma", "Gamma", 0.6), ("gain", "Gain", 0.5)):
            col = QVBoxLayout()
            wh = ColourWheel(label, scale)
            wh.changed.connect(lambda rgb, k=key: self._wheel(k, rgb, False))
            wh.done.connect(lambda rgb, k=key: self._wheel(k, rgb, True))
            master = MidSlider()
            master.setRange(-100, 100)
            master.setToolTip(f"{label}: darker ← → brighter")
            master.valueChanged.connect(lambda v, k=key: self._master(k, v, False))
            master.sliderReleased.connect(lambda k=key: self._master(k, self.g_masters[k].value(), True))
            col.addWidget(wh, 0, Qt.AlignHCenter)
            col.addWidget(master)
            self.g_wheels[key], self.g_masters[key] = wh, master
            wheels.addLayout(col)
        part2 = QWidget()
        p2 = QVBoxLayout(part2)
        p2.setContentsMargins(0, 0, 0, 0)
        p2.addLayout(wheels)
        p2.addStretch(1)
        chans = QHBoxLayout()
        self.g_chan = QButtonGroup(self)
        for k, label in (("m", "All"), ("r", "Red"), ("g", "Green"), ("b", "Blue")):
            b = QToolButton()
            b.setText(label)
            b.setCheckable(True)
            b.setProperty("chan", k)
            self.g_chan.addButton(b)
            chans.addWidget(b)
            if k == "m":
                b.setChecked(True)
        self.g_chan.buttonClicked.connect(lambda _b: self._grade_refresh())
        chans.addStretch()
        reset_curve = QToolButton()
        reset_curve.setIcon(theme.icon("restore"))
        reset_curve.setToolTip("Straighten this curve")
        reset_curve.clicked.connect(lambda: self._curve(None, True))
        chans.addWidget(reset_curve)
        part3 = QWidget()
        p3 = QVBoxLayout(part3)
        p3.setContentsMargins(0, 0, 0, 0)
        p3.addLayout(chans)
        self.g_curve = CurveEditor()
        self.g_curve.changed.connect(lambda pts: self._curve(pts, False))
        self.g_curve.done.connect(lambda pts: self._curve(pts, True))
        p3.addWidget(self.g_curve)
        p3.addStretch(1)
        from .editor_parts import Section
        lk.addStretch(1)
        from .editor_spaces import OneColour
        self.one_colour = OneColour(self)
        self.colour_parts = (part1, Section("one", "One colour", "eyedropper", self.one_colour, True), Section("looks", "Looks and LUT", "palette-swatch-outline", looks, True),
                             Section("wheels", "Wheels", "palette-outline", part2, True),
                             Section("curves", "Curves", "chart-bell-curve-cumulative", part3, True))
        for part in self.colour_parts:
            self.colour_lay.addWidget(part)
        self.colour_lay.addStretch(1)
        self._grade_timer = QTimer(self, singleShot=True, interval=400)
        self._grade_timer.timeout.connect(self._grade_commit)
        self._grade_pending: dict = {}
        self._grade_filling = False
        self.colour_box = box
        return box

    def _grade_ids(self):
        p = self.project
        return [c.id for c in p.pictures(self._speed_ids()) if p.gradable(c)]

    def _grade_edit(self, key, value, now=False):
        if self._grade_filling:
            return
        ids = self._grade_ids()
        if not ids:
            return
        self._grade_pending[key] = value
        vals = dict(self._grade_pending)
        if not now:                                          # (while it moves: a quick table, the fine one when it stops)
            vals["draft"] = True
        scope = self.colour_scope
        self.monitor.preview_with(lambda q: q.set_grade(ids, vals, scope))
        if now:
            self._grade_commit()
        else:
            self._grade_timer.start()

    def _grade_commit(self):
        self._grade_timer.stop()
        vals, self._grade_pending = self._grade_pending, {}
        if vals:
            self._grade_apply(vals, "Colour changed")

    def _grade_apply(self, vals, done):
        ids = self._grade_ids()
        scope = self.colour_scope
        if ids and not self.apply(lambda p: p.set_grade(ids, vals, scope), done):
            self.monitor.clear_override()

    colour_scope = "clip"                                    # what the colour controls change: clip | group | film

    def set_colour_scope(self, scope: str) -> None:
        """The clip, the clips of its group or the whole film (30 Dec 2026)."""
        self._grade_commit()
        self.colour_scope = scope
        self.scope_b[scope].setChecked(True)
        self.walk.refresh()
        self.colour_clips.strip._ids = []
        self.colour_clips.refresh()
        self._grade_refresh()

    def auto_colour(self, wait: bool = False) -> None:
        """Put right, each clip on its own: the picked one, those of its group, or every clip of the film. The sliders show
        what was done; one Undo takes it back."""
        ids = self._grade_ids()
        p = self.project
        if self.colour_scope == "group" and ids:
            ids = p.colour_group(ids[0])
        elif self.colour_scope == "film":
            ids = [c.id for c in p.clips if p.track(c.track).kind == "video"]
        todo = [(c.id, m.path, c.inp, c.dur * (c.speed or 1.0) if m.kind != "image" else 0.1, m.rotate)
                for c in (p.clip(i) for i in ids) for m in (p.media_of(c),) if not m.generated]
        if not todo or not self.auto_b.isEnabled():
            self.say("Pick a video or picture clip first", error=True)
            return
        self.auto_b.setEnabled(False)
        self.say("Looking at the colours…")

        def work():
            import numpy as np

            from .. import vquick
            out = {}
            for cid, path, inp, dur, rotate in todo:
                try:
                    frames = vquick.sample_frames(path, inp, dur, 8, 200, rotate)
                    out[cid] = vgrade.auto_grade(np.concatenate([f.reshape(-1, 3) for f in frames]) / 255.0)
                except Exception as e:  # noqa: BLE001  (a clip that can't be read is left as it is)
                    log.info("auto colour: %s", e)
            return out

        def done(res):
            self.auto_b.setEnabled(True)
            keys = ("exposure", "contrast", "highlights", "shadows", "temperature", "tint", "vibrance")
            if not res:
                self.say("These clips can't be read", error=True)
                return

            def f(q):
                for cid, g in res.items():
                    if any(c.id == cid for c in q.clips):
                        q.set_grade([cid], {k: g.get(k) for k in keys})
            changed = sum(bool(g) for g in res.values())
            self.apply(f, "This clip is right as it is" if not changed and len(res) == 1 else
                       "Auto colour – the sliders show what was done" if len(res) == 1 else
                       f"Auto colour: {changed} of {len(res)} clips put right, each on its own")
        if wait:
            done(work())
            return
        from .bridge import run_in_thread
        run_in_thread(work, done, lambda _m: (self.auto_b.setEnabled(True), self.say("That didn't work", error=True)))

    def _current_grade(self) -> dict:
        ids = self._grade_ids()
        g = vgrade.look(self.project.scope_grade(ids[0], self.colour_scope) if ids else {})
        g.update(self._grade_pending)
        return g

    def _wheel(self, key, rgb, done):
        g = self._current_grade()
        self._grade_edit(key, [g[key][0], *rgb], now=done)

    def _master(self, key, v, done):
        if self._grade_filling:
            return
        g = self._current_grade()
        self._grade_edit(key, [v / 100 * (0.25 if key == "lift" else 1.0), *g[key][1:]], now=done)

    def _curve(self, pts, done):
        ch = self.g_chan.checkedButton().property("chan")
        curves = dict(self._current_grade().get("curves") or {})
        if pts is None:
            curves.pop(ch, None)
        else:
            curves[ch] = [list(p) for p in pts]
        self._grade_edit("curves", curves, now=done)
        if pts is None:
            self._grade_refresh()

    def _load_lut(self):
        path, _f = QFileDialog.getOpenFileName(self, "Colour LUT", "", "Colour LUTs (*.cube);;All files (*)")
        if not path:
            return
        why = vgrade.lut_ok(path)
        if why:
            QMessageBox.warning(self, "Colour LUT", f"This file can't be used: {why}")
            return
        self._grade_edit("lut", path, now=True)

    def _grade_refresh(self):
        ids = self._grade_ids()
        self.colour_box.setVisible(bool(ids))
        if not ids or self._grade_pending:
            return
        p = self.project
        g = vgrade.look(p.scope_grade(ids[0], self.colour_scope))
        for k, b in self.scope_b.items():                        # (a dot: there is colour at this place)
            b.setText(SCOPES[k] + ("  •" if p.scope_grade(ids[0], k) else ""))
        n = len(p.colour_group(ids[0]))
        self.scope_l.setText({"group": f"{n} clip{'s' * (n != 1)} – click one below to add it or take it out",
                              "film": "On top of every clip's own colour"}.get(self.colour_scope, ""))
        self.scope_l.setVisible(self.colour_scope != "clip")
        self._grade_filling = True
        try:
            self.one_colour.show_ones(g["ones"])
            self.g_look.setCurrentIndex(max(0, self.g_look.findData(g["look"])))
            self.g_lut.setText(os.path.basename(g["lut"]) if g["lut"] else "No LUT")
            self.g_lut.setToolTip(g["lut"])
            scale = {"lut_mix": 100.0, "exposure": 1.0, "temperature": 100.0, "tint": 100.0, "contrast": 100.0,
                     "saturation": 100.0, "highlights": 100.0, "shadows": 100.0, "vibrance": 100.0}
            for k, sp in self.g_spins.items():
                sp.blockSignals(True)
                sp.setValue(float(g[k]) * scale[k])
                sp.blockSignals(False)
                (self.look_mix if k == "lut_mix" else self.g_rows[k]).show_value()
            for k in ("lift", "gamma", "gain"):
                self.g_wheels[k].set_push(g[k][1:])
                self.g_masters[k].blockSignals(True)
                self.g_masters[k].setValue(int(round(float(g[k][0]) / (0.25 if k == "lift" else 1.0) * 100)))
                self.g_masters[k].blockSignals(False)
            ch = self.g_chan.checkedButton().property("chan")
            self.g_curve.set_curves(g["curves"], ch)
        finally:
            self._grade_filling = False

    def _scopes_toggled(self):
        on = self.scopes_b.isChecked()
        self.scopes.setVisible(on)
        if on and self.monitor.canvas.img is not None:
            self.scopes.show_frame(self.monitor.canvas.img)

    # ------------------------------------------------------------------ smart editing (Phase 56)
    def _smart_menu(self) -> QMenu:
        m = QMenu(self)
        for item in (("quiet", "volume-off", "Remove quiet parts…"),
                                 ("novoice", "account-voice-off", "Remove the parts with no voice…"),
                                 ("fillers", "comment-remove-outline", "Remove “um”, “uh” …"),
                                 ("subtitles", "subtitles-outline", "Subtitles from speech…"), None,
                                 ("scenes", "movie-open-outline", "Split at scene changes…"),
                                 ("reframe", "crop-portrait", "Auto reframe (tall / square)…")):
            if item is None:
                m.addSeparator()
                continue
            mode, icon, text = item
            self._smart_needs(m, m.addAction(theme.icon(icon), text, lambda md=mode: self.smart(md)), mode)
        m.addSeparator()                                         # Phase 78: auto edit
        auto = m.addMenu(theme.icon("auto-fix"), "Auto edit")
        for mode, icon, text in (("short", "crop-portrait", "Talking video → Short…"),
                                 ("clean", "account-voice", "Clean up a talk…"),
                                 ("montage", "music", "Music montage…")):
            self._smart_needs(auto, auto.addAction(theme.icon(icon), text, lambda md=mode: self.smart(md)), mode)
        self._smart_needs(m, m.addAction(theme.icon("subtitles-outline"), "Word-by-word captions…",
                                         lambda: self.smart("captions")), "captions")
        self._smart_needs(m, m.addAction(theme.icon("music"), "Cut on the beat…", lambda: self.smart("beats")), "beats")
        m.addSeparator()
        self.srt_act = m.addAction(theme.icon("content-save-outline"), "Save the subtitles as .srt…", self.save_srt)
        m.aboutToShow.connect(lambda: self.srt_act.setEnabled(bool(self.project.subtitle_cues())))
        return m

    def _smart_needs(self, menu, act, mode: str) -> None:
        """Phase 88: a Smart item is greyed (and says why) until it can work – the same check smart() makes."""
        if mode == "reframe":
            ready.menu_needs(menu, act, self._has_clips, "Add a clip to the timeline first")
        else:
            ready.menu_needs(menu, act, self._has_selected_clip, "Select a clip on the timeline first")

    def smart(self, mode: str):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        if not ids and mode != "reframe":
            self.say("Select a clip on the timeline first", error=True)
            return None
        dlg = SmartDialog(self, mode, ids)
        self._smart_dialog = dlg
        dlg.open()
        return dlg

    def save_srt(self, path: str = ""):
        cues = self.project.subtitle_cues()
        if not cues:
            self.say("There are no captions yet (Text & captions → Make captions from the speech)", error=True)
            return ""
        if not path:
            base = os.path.splitext(self.project.path)[0] if self.project.path else os.path.join(
                self.s.download_dir or os.path.expanduser("~"), "subtitles")
            path, _f = QFileDialog.getSaveFileName(self, "Save the subtitles", base + ".srt",
                                                   "Subtitles (*.srt);;All files (*)")
            if not path:
                return ""
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(vsmart.srt(cues))
        self.say(f"Subtitles saved: {os.path.basename(path)}")
        return path

    # ------------------------------------------------------------------ changes
    def apply(self, fn, done: str = "") -> bool:
        """Make a change on a copy of the project; take it only if it worked (one Undo step)."""
        trial = self.project.copy()
        try:
            fn(trial)
            vcaptions.follow(trial, self.project)          # 30 Dec 2026: the captions go where the video went
        except ve.EditError as e:
            self.say(str(e), error=True)
            return False
        before = self.project.to_dict()
        self.undo_stack.append(before)
        del self.undo_stack[:-300]
        self.redo_stack.clear()
        trial.path = self.project.path
        self.project = trial
        known = {c.id for c in trial.clips}
        self.timeline.selected &= known
        self.dirty = True
        self.refresh()
        if done:
            self.say(done)
        return True

    def _restore(self, d: dict):
        path = self.project.path
        self.project = ve.Project.from_dict(d)
        self.project.path = path
        self.timeline.selected &= {c.id for c in self.project.clips}
        self.dirty = True
        self.refresh()

    def undo(self):
        if self.undo_stack:
            self.redo_stack.append(self.project.to_dict())
            self._restore(self.undo_stack.pop())
            self.say("Undone")

    def redo(self):
        if self.redo_stack:
            self.undo_stack.append(self.project.to_dict())
            self._restore(self.redo_stack.pop())
            self.say("Redone")

    def refresh(self, rebuild: bool = True):
        p = self.project
        if getattr(self, "quick_choices", None) is not None:
            self.quick_choices.refresh()
        name = os.path.splitext(os.path.basename(p.path))[0] if p.path else "New project"
        self.project_b.setText(name.replace("&", "&&"))
        self.profile_l.setText("Not saved" if self.dirty else "Saved" if p.path else "")
        self.project_b.setToolTip(f"{p.path or 'Project'}\n{p.width} × {p.height} · {p.fps:g} fps · "
                                  f"{ve.timecode(p.duration(), p.fps)}")
        self._chips_refresh()
        if getattr(self, "ws_bar", None) is not None:
            self._ws_dots()
        self.undo_b.setEnabled(bool(self.undo_stack))
        self.redo_b.setEnabled(bool(self.redo_stack))
        has = bool(p.clips)
        self.export_b.setEnabled(has)
        # (Phase 137: findData never finds a pair – every change added one more "1920 × 1080" to the list, and everything
        # got slower the longer one worked)
        i = next((k for k in range(self.p_size.count()) if self.p_size.itemData(k) == (p.width, p.height)), -1)
        if i < 0:                                                  # a size from a video: listed as it is
            self.p_size.insertItem(self.p_size.count() - 1, f"{p.width} × {p.height}", (p.width, p.height))
            i = self.p_size.count() - 2
        self.p_size.setCurrentIndex(i)
        j = next((k for k in range(self.p_rate.count()) if abs(self.p_rate.itemData(k) - p.fps) < 1e-3), -1)
        if j < 0:
            self.p_rate.addItem(f"{p.fps:g} fps", p.fps)
            j = self.p_rate.count() - 1
        self.p_rate.setCurrentIndex(j)
        self._fill_bin()
        self.mixer.sync(p)
        for dlg in list(self._fx_dialogs.values()):
            if dlg.isVisible():
                dlg.sync()
        self.monitor.set_project(p.copy(), self.playhead)
        self.selection_changed()
        self.timeline.update_scroll()
        self._update_tc()
        if self.monitor.comp and self.props.currentIndex() == 0:
            self._playback_refresh()
        if rebuild:
            self._preview_timer.start()
            self._autosave_soon()
            if self._render_job and self._render_job.get("auto"):
                self.stop_render()                             # (the timeline changed: start again from it)
            if self.s.editor_auto_render:
                self._auto_timer.start()

    def say(self, text: str, error: bool = False):
        self.status.setStyleSheet(f"color:{theme.ERR};" if error else "")
        self.status.setText(text)

    # ------------------------------------------------------------------ media
    def import_dialog(self):
        vhelper.warm()
        files, _ = QFileDialog.getOpenFileNames(self, "Add video, sound or pictures", "", MEDIA_FILTER)
        if files:
            self.import_files(files)

    def take_files(self, files: list[str], place: tuple | None = None, on_picture: tuple | None = None):
        """Files dropped on the Editor (30 Dec 2026), each made part of the video: media and pictures come in (`place` = track and
        time, `on_picture` = where on the picture), subtitles become captions, a .cube the colour, a project or another
        editor's timeline opens; the rest is only named."""
        mine, rest = drops.split(files, "editor")
        what: dict = {}
        for f in mine:
            what.setdefault("project" if drops.ext_of(f) == drops.PROJECT else vtake.kind(f), []).append(f)
        media = what.get("", []) + what.get("picture", [])

        def then():
            for f in what.get("subtitles", []):
                self.take_subtitles(f)
            if what.get("look"):
                self.take_look(what["look"][0], place)
        if media:
            self.import_files(media, place, on_picture=on_picture, then=then)
        elif what.get("project"):
            self.open_project(what["project"][0])
        elif what.get("timeline"):
            self.import_timeline(what["timeline"][0])
        else:
            then()
        if rest:
            self.not_here.emit(rest)

    def take_subtitles(self, path: str) -> None:
        """A subtitle file dropped on the Editor: captions, each where its moment of the video is; one Undo."""
        from ..spoken import cues_of
        name = os.path.basename(path)
        try:
            cues = cues_of(path)
        except Exception as e:  # noqa: BLE001
            self.say(f"{name} can't be read: {e}", error=True)
            return
        cues = vtake.cues_on_video(self.project, cues, path) if cues else []
        if not cues:
            self.say(f"{name}: no subtitle lines for this video were found in it", error=True)
            return
        self.apply(lambda p: p.add_subtitles(cues), f"{len(cues)} caption{'s' if len(cues) > 1 else ''} from {name} on the video")

    def take_look(self, path: str, place: tuple | None = None) -> None:
        """A .cube file: the colour of the clip it was dropped on, else of the selected clips, else of every clip."""
        why = vgrade.lut_ok(path)
        if why:
            self.say(f"{os.path.basename(path)} can't be used: {why}", error=True)
            return
        p = self.project
        under = [c.id for c in p.clips if place and c.track == place[0] and c.start <= place[1] < c.end]
        ids = next((g for g in ([c.id for c in p.pictures(x) if p.gradable(c)] for x in
                                (under, self.timeline.selected, [c.id for c in p.clips])) if g), [])
        if not ids:
            self.say("Add a video first – then drop the colour look on it", error=True)
            return
        self.apply(lambda q: q.set_grade(ids, {"lut": path}), f"Colour look {os.path.basename(path)} on {len(ids)} clip(s)")

    def import_files(self, files: list[str], place: tuple | None = None, on_picture: tuple | None = None, then=None):
        """Read the files (in the background) and add them to the bin; `place` = (track, time): also put them on
        the timeline there, one after another."""
        files = [f for f in files if os.path.isfile(f)]
        if not files:
            return
        self.say(f"Reading {len(files)} file(s)…")
        logos: set = set()

        def read():
            out, bad = [], []
            for f in files:
                try:
                    made = vtake.pictures(f) if vtake.kind(f) == "picture" else [f]      # (30 Dec 2026: SVG, PDF, HEIC …)
                    got = [ve.probe(x) for x in made]
                    if made != [f]:                                   # (the file's own name in the list, not the made picture's)
                        for i, m in enumerate(got):
                            m.name = os.path.basename(f) + (f" – page {i + 1}" if len(got) > 1 else "")
                    logos.update(m.path for m in got if on_picture is not None and m.kind == "image" and vtake.see_through(m.path))
                    out += got
                except Exception as e:  # noqa: BLE001
                    bad.append(f"{os.path.basename(f)}: {e}")
            return out, bad

        def done(res):
            found, bad = res
            ids = []

            def add(p):
                for m in found:
                    known = next((x for x in p.media.values()
                                  if os.path.normcase(x.path) == os.path.normcase(m.path)), None)
                    if known is not None:
                        ids.append(known.id)
                        continue
                    p.media[m.id] = m
                    ids.append(m.id)
                    if not p.profile_set and m.kind == "video" and m.width and m.height:
                        p.width, p.height = m.width + m.width % 2, m.height + m.height % 2
                        p.fps = round(m.fps, 3) if 5 <= m.fps <= 120 else 30.0
                        p.profile_set = True
                if place:
                    tid, t = place
                    for mid in ids:
                        m, on = p.media[mid], tid
                        long = m.duration if m.kind != "image" else ve.IMAGE_SECONDS
                        if m.kind != "audio" and p.track(tid).kind == "video" and not p._free(tid, p.q(t), p.q(t) + p.q(long)):
                            on = vtake.free_track(p, p.q(t), p.q(t) + p.q(long), tid)     # (30 Dec: a clip is there: over it)
                            tid = on if len(ids) > 1 and m.kind == "image" else tid       # (the pages after it on the same track)
                        new = p.place(mid, on, t)
                        t = max(p.clip(i).end for i in new)
                elif on_picture is not None:
                    for mid in ids:
                        if p.media[mid].kind == "image" and any(c.media != mid for c in p.clips):
                            over.extend(vtake.put_on_picture(p, mid, self.playhead, on_picture, p.media[mid].path in logos))
            over: list = []
            if found:
                if self.apply(add, f"Added {len(found)} file(s)" + (f" – {len(bad)} couldn't be read" if bad else
                                                                      "")) and self.project.proxy_auto:
                    big = [m.id for m in found if m.id in self.project.media and
                           vcache.needs_proxy(self.project.media[m.id], max(self.project.proxy_height,
                                                                           vcache.AUTO_PROXY_ABOVE))]
                    if big:
                        self.make_proxies(big)
            if over:                                                # (its handles show at once: move and resize it there)
                self.timeline.set_selection({i for i in over if any(c.id == i for c in self.project.clips)})
            if then is not None:
                then()
            if bad:
                QMessageBox.warning(self, "Add media", "These couldn't be read:\n\n" + "\n".join(bad[:10]))
        run_in_thread(read, done, lambda m: self.say(m, error=True))

    def place_media(self, ids: list[str], tid: str | None, t: float | None):
        """Put bin files on the timeline (default: at the playhead, on V1 / A1)."""
        p = self.project
        t = self.playhead if t is None else t

        def put(pp):
            at = t
            for mid in ids:
                m = pp.media[mid]
                track = tid
                if track is None:
                    kind = "audio" if m.kind == "audio" else "video"
                    track = pp.tracks_of(kind)[-1 if kind == "video" else 0].id
                new = pp.place(mid, track, at)
                at = max(pp.clip(i).end for i in new)
        if self.apply(put, f"Put {len(ids)} clip(s) on the timeline"):
            self.timeline.ensure_visible(t)
        return p

    def _bin_words(self, m) -> str:
        """A file in the bin: its name (a long one shortened in the middle to two lines – whole in the tooltip) and its facts."""
        used = sum(1 for c in self.project.clips if c.media == m.id)
        info = (f"{ve.timecode(m.duration, self.project.fps)[:-3] if m.kind != 'image' else 'picture'}"
                f"{f' · {m.width}×{m.height}' if m.width else ''}{' · sound' if m.has_audio else ''}"
                f"{f' · on the timeline ×{used}' if used else ''}")
        room, fm = max(70, self.bin.viewport().width() - self.bin.iconSize().width() - 26), self.bin.fontMetrics()
        name = m.label
        if fm.horizontalAdvance(name) > room:                 # two lines, broken anywhere
            name = "\u200b".join(fm.elidedText(name, Qt.ElideMiddle, int(room * 1.8)))
        return f"{name}\n{info}{self._proxy_note(m)}"

    def _fill_bin(self):
        self._fill_music()
        none = not any(not m.generated for m in self.project.media.values())
        self.bin_empty.setVisible(none)
        self.bin_empty_hint.setVisible(none)
        cur = {self.bin.item(i).data(Qt.UserRole) for i in range(self.bin.count())}
        want = [m for m in self.project.media.values() if not m.generated]   # (titles live on the timeline)
        if cur == {m.id for m in want}:
            for i in range(self.bin.count()):
                it = self.bin.item(i)
                m = self.project.media.get(it.data(Qt.UserRole))
                if m is not None and it.text() != self._bin_words(m):      # (Phase 58: the proxy's state; 142: also how
                    it.setText(self._bin_words(m))                 #  often it is used – "×2" stayed on an empty timeline)
                self._bin_icon(it)
            return
        self.bin.clear()
        for m in want:
            it = QListWidgetItem(self._bin_words(m))
            it.setData(Qt.UserRole, m.id)
            it.setToolTip(m.path + ("" if os.path.exists(m.path) else "\n(missing – moved or deleted)"))
            self.bin.addItem(it)
            self._bin_icon(it)

    def _proxy_note(self, m) -> str:
        if m.kind != "video" or not m.has_video:
            return ""
        if m.id in self._proxy_pct:
            return f"  ·  proxy {self._proxy_pct[m.id]} %"
        if any(x[0].id == m.id for x in self._proxy_q):
            return "  ·  proxy waiting"
        try:
            if os.path.exists(m.path) and vcache.have_proxy(m.path, self.project.proxy_height):
                return "  ·  proxy ✓"
        except OSError:
            pass
        return ""

    def _bin_icon(self, it):
        m = self.project.media.get(it.data(Qt.UserRole))
        if m is None:
            return
        if m.kind == "audio":
            it.setIcon(theme.icon("music-note", theme.OK))
            return
        pm = self.thumb(m.path, min(1.0, m.duration / 3) if m.kind == "video" else 0.0)
        it.setIcon(pm if pm is not None else theme.icon("filmstrip"))

    def _bin_menu(self, pos):
        it = self.bin.itemAt(pos)
        if it is None:
            return
        ids = [i.data(Qt.UserRole) for i in self.bin.selectedItems()] or [it.data(Qt.UserRole)]
        m = QMenu(self)
        m.addAction(theme.icon("arrow-down-bold-box-outline"), "Put on the timeline at the playhead",
                    lambda: self.place_media(ids, None, None))
        vids = [i for i in ids if self.project.media[i].kind == "video" and self.project.media[i].has_video]
        if vids and self.monitor.comp:
            m.addSeparator()
            m.addAction(theme.icon("file-video-outline"), "Make a proxy (small copy for smooth editing)",
                        lambda: self.make_proxies(vids, force=True))
            m.addAction(theme.icon("file-remove-outline"), "Delete the proxy", lambda: self.delete_proxy(vids))
        m.addSeparator()
        m.addAction(theme.icon("delete-outline"), "Remove from the project (and its clips)",
                    lambda: self._remove_media(ids))
        m.exec(self.bin.viewport().mapToGlobal(pos))

    def _remove_media(self, ids):
        def rm(p):
            p.clips = [c for c in p.clips if c.media not in ids]
            for i in ids:
                p.media.pop(i, None)
        self.apply(rm, f"Removed {len(ids)} file(s) from the project")

    # thumbnails and waveforms, made in the background and kept
    KEEP_THUMBS = 400

    def thumb(self, path: str, at: float) -> QPixmap | None:
        key = (path, round(at, 1))
        pm = self._thumbs.pop(key, None)
        if pm is not None:
            self._thumbs[key] = pm                                # (used just now: the last to go)
        if pm is not None or key in self._pending or not os.path.exists(path):
            return pm
        self._pending.add(key)

        def work():
            try:
                data = ve.thumbnail(path, at, 72)
            except Exception:  # noqa: BLE001
                data = b""

            def done():
                self._pending.discard(key)
                q = QPixmap()
                if data:
                    q.loadFromData(data, "PNG")
                self._thumbs[key] = q
                self._thumbs_made += 1
                # Phase 132: every cut and trim asks for a new moment, and all of them were kept (~25 KB each) – the slow
                # growth of ~15 MB an hour. More than one timeline can show are kept, never fewer than it needs.
                for old in list(self._thumbs)[:-max(self.KEEP_THUMBS, 3 * len(self.project.clips))]:
                    del self._thumbs[old]
                self.timeline.viewport().update()
                for i in range(self.bin.count()):                 # (Phase 137: only this file's – was every one)
                    m = self.project.media.get(self.bin.item(i).data(Qt.UserRole))
                    if m is not None and m.path == path:
                        self._bin_icon(self.bin.item(i))
            ui(done)
        QTimer.singleShot(150, self, lambda: self._in_background(work))   # (Phase 137: the window first)
        return None

    def _in_background(self, fn) -> None:
        try:
            self._pool.submit(fn)
        except RuntimeError:                                      # (closing)
            pass

    def peaks(self, path: str):
        pk = self._peaks.get(path)
        if pk is not None or ("peaks", path) in self._pending or not os.path.exists(path):
            return pk
        self._pending.add(("peaks", path))

        def work():
            try:
                arr = ve.peaks(path, os.path.join(cache_dir(), "peaks"))
            except Exception:  # noqa: BLE001
                import numpy as np
                arr = np.zeros(1, np.float32)

            def done():
                self._pending.discard(("peaks", path))
                self._peaks[path] = arr
                self.timeline.viewport().update()
            ui(done)
        self._pool.submit(work)
        return None

    # ------------------------------------------------------------------ playhead and playback
    def set_playhead(self, t: float, from_timeline: bool = False):
        self.playhead = max(0.0, min(self.project.q(t), max(self.project.duration(), 0.0)))
        if not from_timeline:
            self.timeline.ensure_visible(self.playhead)
        self.monitor.seek(self.playhead)
        self.timeline.move_playhead()
        self._update_tc()
        self._motion_refresh()

    # ---- J / K / L and markers (Phase 137)
    def shuttle(self, way: int):
        """L forward, J backwards – pressed again: 2, 4, 8 times as fast; K stops."""
        if not self.project.clips:
            return
        now = self.monitor.rate if self.monitor.playing() else 0.0
        if not way:
            self.monitor.play_at(0)
            self.say("")
        else:
            rate = float(way) if now * way <= 0 else way * min(8.0, abs(now) * 2)
            self.monitor.play_at(rate)
            self.say("" if rate == 1 else f"{abs(rate):g} × {'back' if rate < 0 else 'forward'}")
        self._follow_playback()

    def add_marker(self):
        t = self.project.q(self.monitor.pos() if self.monitor.playing() else self.playhead)
        here = next((k for k in self.project.markers if abs(k["t"] - t) < self.project.frame() / 2), None)
        if here is not None:
            self.edit_marker(here["id"])
            return
        self.apply(lambda p: p.add_marker(t), "Marker added")

    def jump_marker(self, way: int):
        ts = [k["t"] for k in self.project.markers]
        ts = [t for t in ts if t < self.playhead - 1e-6][-1:] if way < 0 else \
            [t for t in ts if t > self.playhead + 1e-6][:1]
        if ts:
            self.set_playhead(ts[0])

    def edit_marker(self, mid: str):
        name, ok = QInputDialog.getText(self, "Marker", "Name:", text=self.project.marker(mid)["name"])
        if ok:
            self.apply(lambda p: p.set_marker(mid, name=name.strip()), "Marker named")

    def marker_menu(self, k: dict | None, t: float, gpos):
        self._marker_menu(k, t).exec(gpos)

    def _marker_menu(self, k: dict | None, t: float) -> QMenu:
        m = QMenu(self)
        if k is None:
            m.addAction(theme.icon("bookmark-plus-outline"), "Marker here", lambda: self.apply(
                lambda p: p.add_marker(t), "Marker added"))
            return m
        mid = k["id"]
        m.addAction(theme.icon("rename-box"), "Name…", lambda: self.edit_marker(mid))
        cm = m.addMenu(theme.icon("palette-outline"), "Colour")
        for c, code in ve.MARKER_COLOURS.items():
            pm = QPixmap(14, 14)
            pm.fill(QColor(code))
            a = cm.addAction(QIcon(pm), c.capitalize(), lambda c=c: self.apply(
                lambda p: p.set_marker(mid, color=c), "Marker coloured"))
            a.setCheckable(True)
            a.setChecked(c == k["color"])
        m.addAction(theme.icon("delete-outline"), "Delete", lambda: self.apply(
            lambda p: p.remove_marker(mid), "Marker deleted"))
        return m

    def step(self, frames: int):
        self.monitor.play(False)
        self.set_playhead(self.playhead + frames * self.project.frame())

    def jump_edit(self, d: int):
        pts = self.project.edit_points() + ([self.project.zone[0], self.project.zone[1]] if self.project.zone else [])
        pts = sorted(set(round(x, 6) for x in pts))
        if d < 0:
            cand = [x for x in pts if x < self.playhead - 1e-6]
            self.set_playhead(cand[-1] if cand else 0.0)
        else:
            cand = [x for x in pts if x > self.playhead + 1e-6]
            if cand:
                self.set_playhead(cand[0])

    def toggle_play(self):
        if not self.project.clips:
            return
        self.monitor.play(not self.monitor.playing())
        self.play_b.setIcon(theme.icon("pause" if self.monitor.playing() else "play", "ON_ACCENT"))
        self.play_b.setProperty("playing", self.monitor.playing())          # (Phase 109: the poll knows it)

    def _meters(self):
        """The mixer's meters while it is in view (Phase 57)."""
        if not self.mixer.isVisible():
            return
        if self.monitor.playing():
            t = self.monitor.pos()
            p = self.project
            levels = {}
            for tr, _cs in p.audio_plan(listen=True):
                try:
                    levels[tr.id] = p.sound_level(tr.id, t, self.peaks)
                except Exception:  # noqa: BLE001
                    levels[tr.id] = -120.0
            self.mixer.show_levels(levels, self.monitor.meter())
            self._meters_live = True
        elif self._meters_live:
            self.mixer.show_levels({}, None)
            self._meters_live = False

    def _follow_playback(self):
        self._meters()
        if self.monitor.playing():
            t = self.monitor.pos()
            if abs(t - self.playhead) > 1e-3:
                self.playhead = t
                self.timeline.ensure_visible(t)
                self.timeline.move_playhead()
                self._update_tc()
                if self.props.currentIndex() == 1:
                    self._motion_refresh()
        playing = self.monitor.playing()
        if playing != bool(self.play_b.property("playing")):    # (Phase 109: a new icon only when it changes –
            self.play_b.setIcon(theme.icon("pause" if playing else "play", "ON_ACCENT"))   # was 25 a second)
            self.play_b.setProperty("playing", playing)

    def _transport_compact(self, on: bool):
        """A narrow monitor (a laptop screen): the less used buttons go into the ⋯ menu, the time drops the total."""
        for w in self._overflow:
            w.setVisible(not on)
        self.trans_more.setVisible(on)
        self._update_tc()

    def _update_tc(self):
        p = self.project
        if getattr(self, "walk", None) is not None:
            self.walk.refresh()
        if self._full is not None:
            self._full.refresh()
        if getattr(self, "trans_bar", None) is not None and self.trans_bar.compact:   # (narrow: the time alone)
            self.tc.setText(ve.timecode(self.playhead, p.fps))
            self.tc.setToolTip(f"of {ve.timecode(p.duration(), p.fps)}")
            return
        self.tc.setText(f"{ve.timecode(self.playhead, p.fps)} / {ve.timecode(p.duration(), p.fps)}")

    def _rebuild_preview(self, again: int = 2):
        self._preview_token += 1
        token = self._preview_token
        snap = self.project.copy()

        picture = not self.monitor.comp

        def build():
            return ve.build_preview(snap, os.path.join(cache_dir(), "preview"), picture=picture)

        def done(prev):
            if token != self._preview_token:
                return
            if not self.monitor.remix(prev):                      # (Phase 57: only the mix changed – no reload)
                was = self.monitor.playing()
                self.monitor.show_preview(prev, self.monitor.pos() if was else self.playhead, not was,
                                          (snap.width, snap.height, snap.fps))
            if prev is not None and prev.pending:
                self._make_fx(prev.pending)

        def failed(m):                                            # (Phase 137: without cut lists the sound never came)
            log.warning("preview: %s", m)
            if token == self._preview_token:
                if again and not self.monitor._shut:
                    QTimer.singleShot(700, lambda: token == self._preview_token and not self.monitor._shut and
                                      self._rebuild_preview(again - 1))
                else:
                    self.say(f"Preview: {m}", error=True)
        run_in_thread(build, done, failed)

    def _make_fx(self, pending: list):
        """Clips with effects: their sound is made once in the background, then the preview plays them."""
        todo = [a for a in pending if a not in self._fx_making]
        if not todo:
            return
        self._fx_making.update(todo)

        def work():
            ok = True
            for args in todo:
                try:
                    ve.audio_proxy(*args)
                except Exception as e:  # noqa: BLE001
                    ok = False
                    msg = str(e)[-200:]
                    ui(lambda m=msg: self.say(f"A clip's effects couldn't be made: {m}", error=True))

            def finished():
                self._fx_making.difference_update(todo)
                if ok:
                    self._preview_timer.start()
            ui(finished)
        self._pool.submit(work)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if (getattr(self, "workspace", "") == "colour" and self.colour_place() == "below"
                and self.colour_dock.low != (self.height() < LOW_SCREEN)):
            self._arrange("colour")                                # (a low screen shows one part at a time)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self.monitor, self.monitor.warm)     # (Phase 137: its helper process, before it is needed)

    def set_zone(self, which):
        p = self.project
        if which is None:
            self.apply(lambda q: setattr(q, "zone", None), "Zone cleared")
            return
        a, b = p.zone or (0.0, p.duration())
        if which == 0:
            a = self.playhead
        else:
            b = self.playhead
        if b - a < p.frame():
            if which == 0:
                b = p.duration()
            else:
                a = 0.0
        if b - a < p.frame():
            self.say("The zone needs a start before its end", error=True)
            return
        self.apply(lambda q: setattr(q, "zone", [q.q(a), q.q(b)]),
                   f"Zone {ve.timecode(a, p.fps)} – {ve.timecode(b, p.fps)}")

    # ------------------------------------------------------------------ clip commands
    def set_tool(self, tool: str):
        self.timeline.tool = tool
        {"razor": self.razor_tool_b, "trim": self.trim_tool_b}.get(tool, self.sel_tool_b).setChecked(True)
        self.timeline.viewport().update()
        self.say("Razor: click a clip to cut it there (S = back to Select)" if tool == "razor" else "")

    def _snap_toggled(self):
        self.timeline.snap = self.snap_b.isChecked()

    def split_at_playhead(self):
        sel = list(self.timeline.selected)
        at = self.playhead

        def cut(p):
            if not p.split(at, sel or None):
                raise ve.EditError("No clip under the playhead to cut")
        self.apply(cut, "Cut at the playhead")

    def delete_selected(self, ripple: bool):
        ids = list(self.timeline.selected)
        if not ids:
            self.say("Select clips first (click, Ctrl+click or drag a box)", error=True)
            return
        if self.apply(lambda p: p.delete(ids, ripple), "Ripple deleted" if ripple else "Deleted"):
            self.timeline.set_selection(set())

    def trim_to_playhead(self, edge: str):
        ids = list(self.timeline.selected)
        if not ids:
            return
        t = self.playhead
        self.apply(lambda p: p.trim(ids[0], edge, t), "Trimmed to the playhead")

    def copy_clips(self):
        cs = [self.project.clip(i) for i in self.project.linked(self.timeline.selected)]
        if not cs:
            return
        first = min(c.start for c in cs)
        self.clipboard = [dict(json.loads(json.dumps(c.__dict__)), offset=c.start - first) for c in cs]
        self.say(f"Copied {len(cs)} clip(s) – Ctrl+V puts them at the playhead")

    def _clipboard_motion(self) -> dict | None:
        """The motion of the first copied picture clip that has some (for Paste motion)."""
        for x in self.clipboard:
            try:
                if self.project.track(x["track"]).kind != "video":
                    continue
            except ve.EditError:
                continue
            if x.get("fit", "fit") != "fit" or x.get("props") or x.get("keys"):
                return {"fit": x.get("fit", "fit"), "props": x.get("props") or {}, "keys": x.get("keys") or {},
                        "inp": x["inp"]}
        return None

    def _copied(self) -> list[ve.Clip]:
        return [ve.Clip(**{k: copy.deepcopy(v) for k, v in x.items() if k in ve.Clip.__dataclass_fields__})
                for x in self.clipboard]

    def attributes_to_paste(self) -> list[str]:
        """What the copied clips have to give (Phase 137)."""
        have = set()
        for c in self._copied():
            for audio in (False, True):
                have.update(self.project.attributes_of(c, audio))
        return [k for k in ve.Project.ATTRIBUTES if k in have]

    def paste_attributes(self, what: list[str] | None = None) -> bool:
        """Chosen settings of the copied clip on the selected ones."""
        ids = list(self.timeline.selected)
        have = self.attributes_to_paste()
        if not ids or not have:
            self.say("Copy a clip with settings, then select others" if not have else "Select clips first", error=True)
            return False
        if what is None:
            dlg = PasteDialog(have, self)
            if dlg.exec() != QDialog.Accepted:
                return False
            what = dlg.chosen()
        src = self._copied()
        return bool(what) and self.apply(lambda p: p.paste_attributes(ids, src, what), "Attributes pasted")

    def paste_clips(self):
        if not self.clipboard:
            return
        at = self.playhead
        items = [dict(x) for x in self.clipboard]

        def paste(p):
            links = {}
            new = []
            for x in items:
                if x["media"] not in p.media or x["track"] not in {t.id for t in p.tracks}:
                    raise ve.EditError("The copied clips' file or track isn't in this project any more")
                fields = {k: json.loads(json.dumps(v)) for k, v in x.items() if k in ve.Clip.__dataclass_fields__}
                fields.update(id=ve._id(), start=p.q(at + x["offset"]),
                              link=links.setdefault(x["link"], ve._id()) if x.get("link") else "")
                c = ve.Clip(**fields)
                if not p._free(c.track, c.start, c.end):
                    raise ve.EditError(f"There's already a clip on {p.track(c.track).name} at the playhead")
                p.clips.append(c)
                new.append(c.id)
            self._pasted = set(new)
        self._pasted = set()
        if self.apply(paste, f"Pasted {len(items)} clip(s)"):
            self.timeline.set_selection(self._pasted)

    # ------------------------------------------------------------------ menus
    def context_menu(self, clip, track, t, gpos):
        m = QMenu(self)
        if clip is not None:
            m.addAction(theme.icon("scissors-cutting"), "Cut here", lambda: self.apply(
                lambda p: p.split(p.q(t), [clip.id]), "Cut the clip"))
            m.addAction(theme.icon("content-copy"), "Copy\tCtrl+C", self.copy_clips)
            pa = m.addAction(theme.icon("content-paste"), "Paste attributes…\tCtrl+Shift+V", self.paste_attributes)
            pa.setEnabled(bool(self.attributes_to_paste()))              # (Phase 137)
            graded = next((x.get("grade") for x in self.clipboard if x.get("grade")), None)
            if graded and self.project.track(clip.track).kind == "video":
                gids = self._grade_ids() if clip.id in self.timeline.selected else [clip.id]
                m.addAction(theme.icon("palette-outline"), "Paste colour",
                            lambda: self.apply(lambda p: (p.set_grade(gids, None), p.set_grade(gids, graded)),
                                               "Colour pasted"))
            motion = self._clipboard_motion()
            if motion is not None and self.project.track(clip.track).kind == "video":
                ids = self._picture_ids() if clip.id in self.timeline.selected else [clip.id]
                m.addAction(theme.icon("content-paste"), "Paste motion (position, size, opacity, keyframes …)",
                            lambda: self.apply(lambda p: p.paste_motion(ids, motion), "Motion pasted"))
            m.addAction(theme.icon("delete-outline"), "Delete\tDel", lambda: self.delete_selected(False))
            m.addAction(theme.icon("delete-sweep-outline"), "Ripple delete\tShift+Del",
                        lambda: self.delete_selected(True))
            m.addSeparator()
            if clip.link:
                m.addAction(theme.icon("link-variant-off"), "Unlink picture and sound",
                            lambda: self.apply(lambda p: p.unlink([clip.id]), "Unlinked"))
            elif len(self.timeline.selected) >= 2:
                ids = list(self.timeline.selected)
                m.addAction(theme.icon("link-variant"), "Link the selected clips",
                            lambda: self.apply(lambda p: p.link(ids), "Linked"))
            m.addAction(theme.icon("crosshairs-gps"), "Playhead to the clip's start",
                        lambda: self.set_playhead(clip.start))
            tm = m.addMenu(theme.icon("transition"), "Transition in")
            if self.project.track(clip.track).kind == "audio":
                tm.addAction("Cross-fade from the clip before", lambda: self.transition_here("crossfade", [clip.id]))
            else:
                for k, v in ve.TRANSITIONS.items():
                    tm.addAction(theme.icon(TRANS_ICONS.get(k, "transition")), v,
                                 lambda kk=k: self.transition_here(kk, [clip.id]))
            if self.project.track(clip.track).kind == "audio" and clip.vol_keys:
                m.addAction(theme.icon("chart-line"), "Remove the volume keyframes",
                            lambda: self.apply(lambda p: p.clear_vol_keys([clip.id]), "Volume keyframes removed"))
            if clip.trans:
                tm.addSeparator()
                tm.addAction(theme.icon("close"), "No transition",
                             lambda: self.apply(lambda p: p.set_transition([clip.id], None), "Transition removed"))
            if self.project.track(clip.track).kind == "video":
                self._pick_group(clip.id)
                mm = self._preset_menu()
                mm.setTitle("Motion")
                mm.setIcon(theme.icon("auto-fix"))
                m.addMenu(mm)
        elif track is not None:
            m.addAction(theme.icon("arrow-collapse-left"), "Close this gap",
                        lambda: self.apply(lambda p: p.remove_gap(track.id, t), "Gap closed"))
            a = m.addAction(theme.icon("content-paste"), "Paste at the playhead\tCtrl+V", self.paste_clips)
            a.setEnabled(bool(self.clipboard))
        else:
            return
        m.exec(gpos)

    def track_menu(self, track, gpos):
        m = QMenu(self)
        m.addAction("Rename…", lambda: self._rename_track(track.id))
        if track.kind == "audio":
            m.addAction("Volume…", lambda: self._track_volume(track.id))
            m.addAction(theme.icon("tune-vertical"), "Effects…", lambda: self.track_effects(track.id))
            m.addAction("Solo" if not track.solo else "Not solo", lambda: self.toggle_track(track.id, "solo"))
        m.addSeparator()
        m.addAction("Add a video track", lambda: self.apply(lambda p: p.add_track("video"), "Added a video track"))
        m.addAction("Add an audio track", lambda: self.apply(lambda p: p.add_track("audio"), "Added an audio track"))
        m.addAction(theme.icon("delete-outline"), "Delete this track",
                    lambda: self.apply(lambda p: p.remove_track(track.id), "Track deleted"))
        m.exec(gpos)

    def _rename_track(self, tid):
        name, ok = QInputDialog.getText(self, "Track name", "Name:", text=self.project.track(tid).name)
        if ok and name.strip():
            self.apply(lambda p: setattr(p.track(tid), "name", name.strip()[:20]), "Renamed")

    def _track_volume(self, tid):
        v, ok = QInputDialog.getDouble(self, "Track volume", "Volume of the whole track (dB):",
                                       self.project.track(tid).volume_db, -60, 24, 1)
        if ok:
            self.apply(lambda p: setattr(p.track(tid), "volume_db", v), f"Track volume {v:+.1f} dB")

    def toggle_track(self, tid, what):
        tr = self.project.track(tid)
        if what == "solo":
            self.apply(lambda p: p.set_track_sound(tid, solo=not tr.solo), f"{tr.name} {'not ' if tr.solo else ''}"
                                                                           f"on solo")
            return
        if what == "mute":
            self.apply(lambda p: setattr(p.track(tid), "muted", not tr.muted),
                       f"{tr.name} {'shown' if tr.muted else 'hidden'}" if tr.kind == "video" else
                       f"{tr.name} {'on' if tr.muted else 'muted'}")
        else:
            self.apply(lambda p: setattr(p.track(tid), "locked", not tr.locked),
                       f"{tr.name} {'unlocked' if tr.locked else 'locked'}")

    def select_track(self, tid):
        self.timeline.set_selection({c.id for c in self.project.clips if c.track == tid})

    def show_selected(self, ids: list[str]) -> bool:
        """Phase 84: the monitor shows the frame at the playhead – so a clip picked while the playhead is elsewhere
        (a title at 8 s, the playhead at 0 s) showed nothing, and "selecting the text did nothing". Now the playhead
        goes into the picked clip (a title: once it has come in), unless it is there already or the timeline plays.
        Returns True when it moved."""
        if not ids or self.monitor.playing():
            return False
        clips = [self.project.clip(i) for i in ids]
        clips = [c for c in clips if c is not None]
        if not clips or any(c.start - 1e-6 <= self.playhead < c.end - 1e-6 for c in clips):
            return False
        pics = [c for c in clips if self.project.track(c.track).kind == "video"] or clips
        c = min(pics, key=lambda x: x.start)
        m = self.project.media_of(c)
        g = vtitles.look(m.kind, c.gen) if m.generated else {}        # (the look with its defaults filled in)
        settle = float(g.get("in_dur", 0) or 0) if g.get("in", "none") not in ("", "none") else 0.0
        t = c.start + min(max(settle + 0.04, 0.0), c.dur * 0.5)
        self.set_playhead(t)
        return True

    def selection_changed(self):
        ids = [i for i in self.timeline.selected if any(c.id == i for c in self.project.clips)]
        if set(ids) != getattr(self, "_shown_sel", set()):        # (Phase 84: a new pick – show it)
            self._shown_sel = set(ids)
            self.show_selected(ids)
        pics = self._picture_ids()
        self.monitor.set_selected(pics[0] if pics else "")
        self._spaces_refresh()
        if not ids:
            self.props.setCurrentIndex(0)
            self._afx_flush()
            if self.monitor.comp:
                self._playback_refresh()
            return
        self.props.setCurrentIndex(1)
        c = self.project.clip(ids[0])
        m = self.project.media_of(c)
        fps = self.project.fps
        more = f" (+{len(ids) - 1} more selected)" if len(ids) > 1 else ""
        short = self.c_name.fontMetrics().elidedText(m.label, Qt.ElideMiddle, 210)     # (Phase 142: a long name pushed the
        self.c_name.setText(f"<b>{short}</b>{more}")                                   #  panel out of the window; whole: tooltip)
        self.c_name.setToolTip(m.label if short != m.label else "")
        self.c_file.setText("Made in the editor – no file" if m.generated else
                            m.path.replace("\\", "\\\u200b").replace("/", "/\u200b"))   # (long paths wrap)
        self.c_times.setText(f"On the timeline {ve.timecode(c.start, fps)} – {ve.timecode(c.end, fps)}<br>" +
                             (f"Length {ve.timecode(c.dur, fps)} – drag its end to make it longer" if m.generated
                              else f"From the file {ve.timecode(c.inp, fps)} · length {ve.timecode(c.dur, fps)}"))
        self.c_gain.blockSignals(True)
        self.c_gain.setValue(c.gain_db)
        self.c_gain.blockSignals(False)
        self.c_gain_s.setValue(int(c.gain_db * 10))
        has_sound = self.project.track(c.track).kind == "audio" or any(
            self.project.track(self.project.clip(i).track).kind == "audio" for i in self.project.linked([c.id]))
        self.c_gain.setEnabled(has_sound)
        self.c_gain_s.setEnabled(has_sound)
        linked = any(self.project.clip(i).link for i in ids)
        self.c_link.setText("Unlink picture and sound" if linked else "Link the selected clips")
        self.c_link.setEnabled(linked or len(ids) >= 2)
        self._motion_refresh()
        self._gen_refresh()
        self._trans_refresh()
        self._fades_refresh()
        self._speed_refresh()
        self._grade_refresh()
        self._sound_refresh()
        self.fixes.refresh()                                       # (Phase 86)
        self._clip_head(c, m, ids)
        self._sections_refresh(ids)
        self._spaces_refresh()

    # ------------------------------------------------------------------ files
    def keep_changes(self) -> bool:
        """Before a new / other project or closing: save? False = cancelled."""
        if not (self.dirty and self.project.clips):
            return True
        r = QMessageBox.question(self, "Video editor", "Save the changes to the project first?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            return self.save_project()
        self._clear_autosave()                                     # (Discard: not offered back next time)
        return True

    def new_project(self):
        if not self.keep_changes():
            return
        self._set_project(ve.Project.new())

    def _set_project(self, p: ve.Project):
        self.project = p
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.timeline.selected.clear()
        self.playhead = 0.0
        self.dirty = False
        self.refresh()
        self.timeline.fit()

    def open_project(self, path: str = ""):
        if not self.keep_changes():
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Open a video project", "", PROJECT_FILTER)
        if not path:
            return
        vhelper.forgive()                                        # (Phase 137: files that couldn't be read are tried again)
        try:
            p = ve.load(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Open", f"Couldn't open {os.path.basename(path)}: {e}")
            return
        self._set_project(p)
        from .. import vfix
        vfix.keep_alive(p)                                       # (Phase 86: its steadied copies are in use)
        miss = p.missing()
        if miss and not os.environ.get("UDP_NO_DIALOGS"):
            r = QMessageBox.question(self, "Open", "These files aren't where they were (their clips are red):\n\n" +
                                     "\n".join(m.path for m in miss[:12]) + "\n\nLook for them in a folder now?")
            if r == QMessageBox.Yes:
                self.find_missing()

    def save_project(self, as_new: bool = False) -> bool:
        path = self.project.path
        if as_new or not path:
            start = path or os.path.join(self.s.download_dir, "My video.udpvideo")
            path, _ = QFileDialog.getSaveFileName(self, "Save the video project", start, PROJECT_FILTER)
            if not path:
                return False
            if not path.lower().endswith(".udpvideo"):
                path += ".udpvideo"
        try:
            ve.save(self.project, path)
            from .. import vfix
            vfix.keep_alive(self.project)                        # (Phase 86: its steadied copies are in use)
        except OSError as e:
            QMessageBox.warning(self, "Save", f"Couldn't save: {e}")
            return False
        self.dirty = False
        self._clear_autosave()
        self.refresh(rebuild=False)
        self.say(f"Saved {os.path.basename(path)}")
        return True

    def _autosave(self, wait: bool = True):
        """Every change is kept in the app's folder too, so a crash loses nothing (offered back next time). Phase 137:
        udp/vkeep.py – also the last ten versions."""
        self._unkept = 0.0
        if self.dirty:
            self.keeper.put(self.project if wait else self.project.copy(), self.project.path, wait)

    def _autosave_soon(self):
        """1.5 s after the last change – and at least every 5 s while changes keep coming (Phase 137: a timer that only
        starts afresh never came to it while someone worked quickly)."""
        now = time.monotonic()
        self._unkept = self._unkept or now
        left = 5.0 - (now - self._unkept)
        self._autosave_timer.start(max(0, int(min(1.5, left) * 1000)))

    def _clear_autosave(self):
        self._unkept = 0.0
        self.keeper.clear()

    def _fill_versions(self, m: QMenu):
        m.clear()
        vs = self.keeper.versions()
        for path, when, name in vs:
            m.addAction(f"{time.strftime('%d %b, %H:%M', time.localtime(when))}  –  {name}".replace("&", "&&"),
                        lambda p=path: self.open_version(p))
        if not vs:
            m.addAction("None yet").setEnabled(False)

    def open_version(self, path: str) -> bool:
        """An earlier version as it was – as a change like any other: Undo brings back what was there."""
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            p = ve.Project.from_dict(d)
        except Exception as e:  # noqa: BLE001
            self.say(f"This version can't be opened: {e}", error=True)
            return False
        of = d.get("autosave_of") or ""
        if of != (self.project.path or "") and self.project.clips:       # (another project's: opened instead of this one)
            if not self.keep_changes():
                return False
            p.path = of
            self._set_project(p)
            self.dirty = True
            self.refresh()
        else:
            self.undo_stack.append(self.project.to_dict())
            self.redo_stack.clear()
            p.path = self.project.path or of
            self.project = p
            self.timeline.selected.clear()
            self.dirty = True
            self.refresh()
        self.say("Earlier version opened")
        return True

    def offer_restore(self):
        """Once, when the editor is first shown: an unsaved project from last time is offered back."""
        if self._restore_checked:
            return
        self._restore_checked = True
        path = self.keeper.path
        if not os.path.exists(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            p = ve.Project.from_dict(d)
        except Exception:  # noqa: BLE001
            self._clear_autosave()
            return
        if not p.clips:
            return
        if QMessageBox.question(self, "Video editor", "A project wasn't saved last time (the app closed). Bring it "
                                                      "back?") == QMessageBox.Yes:
            p.path = d.get("autosave_of") or ""
            self._set_project(p)
            self.dirty = True
            self.refresh(rebuild=True)
        else:
            self._clear_autosave()

    def shutdown(self) -> bool:
        if not self.keep_changes():
            return False
        self._autosave_timer.stop()
        self._auto_timer.stop()
        self._proxy_stop.set()                                     # (Phase 58: proxies and rendering stop)
        self._proxy_q.clear()
        self.stop_render()
        self._poll.stop()                                          # (Phase 109: nothing asks the stopped monitor)
        self.monitor.shutdown()
        self._pool.shutdown(wait=False, cancel_futures=True)
        return True

    # ------------------------------------------------------------------ export
    def export_dialog(self):
        if not self.project.clips:
            return
        dlg = ExportDialog(self, self)
        if dlg.exec() != QDialog.Accepted:
            return
        o = dlg.options()
        ext = ve.PRESETS[o["preset"]][1]
        base = os.path.splitext(os.path.basename(self.project.path))[0] if self.project.path else "My video"
        start = os.path.join(os.path.dirname(self.project.path) if self.project.path else self.s.download_dir,
                             base + ext)
        out, _ = QFileDialog.getSaveFileName(self, "Export as", start, f"*{ext}")
        if not out:
            return
        if not out.lower().endswith(ext):
            out += ext
        self.start_export(out, o)

    def start_export(self, out: str, o: dict):
        snap = self.project.copy()
        self._export_stop = threading.Event()
        stop = self._export_stop
        self._export_out = out
        self.ex_bar.show()
        from .worktime import WorkTime
        two = o.get("loudness") is not None
        words = {1: "Step 1 of 2: measuring the loudness…", 2: f"{'Step 2 of 2: e' if two else 'E'}xporting {os.path.basename(out)}…"}
        self.ex_work = work = WorkTime(self, self.ex_label.setText, self.ex_prog)
        work.begin(words[1 if two else 2])
        self.ex_prog.show()
        self.ex_stop.setEnabled(True)
        self.ex_stop.show()
        self.ex_open.hide()
        self.ex_folder.hide()
        self.export_b.setEnabled(False)

        def prog(f):
            ui(lambda: work.tell(None, f))

        def step(n):
            if n == 2 and two:
                ui(lambda: work.on and work.begin(words[2]))

        def job():
            return ve.export(snap, out, progress=prog, stop=stop, preset=o["preset"], quality=o["quality"],
                             size=o["size"], fps=o["fps"], gpu=o["gpu"], zone=o["zone"], loudness=o.get("loudness"),
                             on_step=step)

        def done(path):
            work.end()
            self.export_b.setEnabled(True)
            self.ex_label.setText(f"✓ Exported {os.path.basename(path)}")
            offer = getattr(self.window(), "offer_next", None)
            if offer is not None:
                offer(path, "saved", ("editor",))
            self.ex_prog.hide()
            self.ex_stop.hide()
            self.ex_open.show()
            self.ex_folder.show()

        def failed(msg):
            work.end()
            self.ex_stop.setEnabled(True)
            self.export_b.setEnabled(True)
            self.ex_prog.hide()
            self.ex_stop.hide()
            self.ex_label.setText("Export stopped." if "Stopped" in msg else f"Export failed: {msg[-300:]}")
        run_in_thread(job, done, failed)

    def _stop_export(self):
        if self._export_stop is not None and not self._export_stop.is_set():
            self._export_stop.set()
            self.ex_work.end()
            self.ex_stop.setEnabled(False)                      # (pressed: it is heard)
            self.ex_label.setText("Stopping…")

    def _open_export(self, folder: bool):
        from .. import system
        if self._export_out and os.path.exists(self._export_out):
            if folder:
                system.reveal_in_folder(self._export_out)
            else:
                system.open_path(self._export_out) if hasattr(system, "open_path") else None

    def export_otio(self):
        base = os.path.splitext(self.project.path)[0] if self.project.path else os.path.join(
            self.s.download_dir, "My video")
        out, _ = QFileDialog.getSaveFileName(self, "Save for Kdenlive / DaVinci Resolve", base + ".otio",
                                             "OpenTimelineIO (*.otio)")
        if not out:
            return
        try:
            ve.save_otio(self.project, out)
        except OSError as e:
            QMessageBox.warning(self, "OpenTimelineIO", f"Couldn't save: {e}")
            return
        self.say(f"Saved {os.path.basename(out)} – in Kdenlive: File → OpenTimelineIO Import…")


# ====================================================================== the page
class VideoPage(QWidget, Stepwise):
    """Video & Audio: the Editor (Phase 36) and the batch tools (convert, compress, GIF, merge …) side by side."""

    def __init__(self, converter_tab, settings: Settings, parent=None, in_steps: bool = False):
        super().__init__(parent)
        self.start_making(self._make(converter_tab, settings), in_steps)

    def _make(self, converter_tab, settings: Settings):
        from .quick_edit import QuickEditTab
        self.s = settings
        self.setAcceptDrops(True)               # 30 Dec 2026: anywhere on the page, also in a window of its own
        self.drop_frame = drops.DropFrame(self)
        self._half: EditorTab | None = None     # Phase 140: … being made, a step at a time
        self._editor: EditorTab | None = None   # Phase 92: the Editor (0.8 s of widgets) is made when first needed –
        self.editor_box = QWidget(objectName="mediaRoom")   # (Phase 141: pure grey around the video)
        self.editor_box.setAttribute(Qt.WA_StyledBackground, True)
        # opened, or in idle time – so Video & Audio opens at once
        eb = QVBoxLayout(self.editor_box)
        eb.setContentsMargins(0, 0, 0, 0)
        self.converter = converter_tab
        self.quick = QuickEditTab(settings, in_steps=True)      # Phase 85: the one-click front door
        while self.quick.make_more():
            yield
        yield
        self.tabs = QTabWidget()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.tabs)
        self.tabs.addTab(self.quick, theme.icon("wand-sparkles"), "Quick edit")
        self.tabs.addTab(self.editor_box, theme.icon("movie-open-edit-outline"), "Editor")
        yield
        self.tabs.addTab(converter_tab, theme.icon("swap-horizontal-bold"), "Convert && batch tools")
        self.tabs.currentChanged.connect(lambda i: self.tabs.widget(i) is self.editor_box and
                                         self.editor.offer_restore())
        self.tabs.currentChanged.connect(self._only_shown_counts)   # (Phase 89: a laptop's 768-pixel screen)
        self._only_shown_counts(self.tabs.currentIndex())
        self.quick.fine_tune.connect(self.open_in_editor)
        lst = getattr(converter_tab, "files", None)
        for box in [self.quick.drop] + ([lst, lst.viewport(), converter_tab.out] if lst is not None else []):
            box.setAcceptDrops(False)                           # (the page takes it, and its frame shows that)

    # ---- 30 Dec 2026: a file dropped anywhere on the page goes to the tab that is open
    not_here = Signal(list, str)                                # (files it can't use, the place: quick / editor / convert)

    def drop_place(self) -> str:
        w = self.tabs.currentWidget()
        return "editor" if w is self.editor_box else "quick" if w is self.quick else "convert"

    def take_drop(self, files: list[str], pos=None) -> None:
        """`pos`: where on the page – a picture dropped on the Editor's monitor goes on the video just there."""
        self.drop_frame.done()
        place = self.drop_place()
        if place == "editor":
            self.editor.take_files(files, on_picture=self._on_monitor(pos))
            return
        mine, rest = drops.split(files, place)
        if place == "quick":
            songs = [f for f in mine if drops.ext_of(f) in ve.AUDIO_EXTS]
            if songs:
                self.quick.use_music(songs[0])
            mine = [f for f in mine if f not in songs]
        if mine:
            (self.quick if place == "quick" else self.converter).add_files(mine)
        if rest:
            self.not_here.emit(rest, place)

    def to_editor(self, files: list[str]) -> None:
        """Quick edit's work and these files (a logo, subtitles) go on together in the Editor."""
        what = [self.quick.result["project"].copy()] if self.quick.result is not None else list(self.quick.files)
        if what and not self.editor.project.clips:
            self.open_in_editor(what, then=lambda: self.editor.take_files(files, on_picture=()))
        else:
            self.show_editor()
            self.editor.take_files(files, on_picture=() if self.editor.project.clips else None)

    def _on_monitor(self, pos) -> tuple | None:
        """The place in the film's picture under this point of the page, None beside it."""
        if pos is None or self._editor is None or not self._editor.project.clips:
            return None
        cv = self._editor.monitor.canvas
        at = QPointF(cv.mapFrom(self, pos))
        return cv.to_project(at) if cv.isVisible() and cv.frame_rect().contains(at) else None

    def drag_over(self, files=(), pos=None) -> None:
        if not self.drop_frame.isVisible():
            vhelper.warm()                                         # (30 Dec 2026: ready to read the files when they are dropped)
        place = self.drop_place()
        self.drop_frame.over(drops.words(files, place, on_video=self._on_monitor(pos) is not None))

    def dragEnterEvent(self, e):
        files = drops.files_in(e.mimeData())
        if files:
            e.acceptProposedAction()
            self.drag_over(files, e.position().toPoint())

    def dragMoveEvent(self, e):
        self.dragEnterEvent(e)

    def dragLeaveEvent(self, _e):
        self.drop_frame.left()

    def dropEvent(self, e):
        files = drops.files_in(e.mimeData())
        if files:
            e.acceptProposedAction()
            self.take_drop(files, e.position().toPoint())

    @property
    def editor(self) -> "EditorTab":
        """The Editor – made the first time anything needs it (Phase 92)."""
        if self._editor is None:
            from PySide6.QtWidgets import QApplication
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                if self._half is None:
                    self._begin_editor()
                self._half.finish_making()
                self._editor_ready()
            finally:
                QApplication.restoreOverrideCursor()
        return self._editor

    def _begin_editor(self) -> None:
        with theme.building():
            self._half = EditorTab(self.s, self.editor_box, in_steps=True)     # (in its place from the start)
            self.editor_box.layout().addWidget(self._half)
            self._half.not_here.connect(lambda files: self.not_here.emit(files, "editor"))

    def _editor_ready(self) -> None:
        self._editor, self._half = self._half, None
        self._editor.show()

    @property
    def editor_made(self) -> bool:
        return self._editor is not None

    def editor_shown(self) -> bool:
        return self.tabs.currentWidget() is self.editor_box

    def prebuild(self) -> bool:
        """Idle time: the next step of making the Editor (True while there is something to make)."""
        if self._editor is not None:
            return False
        if self._half is None:
            self._begin_editor()
            return True
        try:
            if not self._half.make_more():
                self._editor_ready()
        except Exception:                       # (never kept half-made: opening the Editor starts afresh)
            self._half.hide()
            self._half.deleteLater()
            self._half = None
            raise
        return True

    def _only_shown_counts(self, cur: int):
        """The tabs not shown don't set how small the window can be (the batch tools need more height than the
        Editor – a laptop screen fits the Editor)."""
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            sp = w.sizePolicy()
            sp.setVerticalPolicy(QSizePolicy.Preferred if i == cur else QSizePolicy.Ignored)
            sp.setHorizontalPolicy(QSizePolicy.Preferred if i == cur else QSizePolicy.Ignored)
            w.setSizePolicy(sp)
        self.tabs.updateGeometry()

    def show_convert(self):
        self.tabs.setCurrentWidget(self.converter)

    def open_in_editor(self, what: list, then=None):
        """Quick edit → Fine-tune in the Editor: its result (a timeline) or, before it made one, the videos."""
        ed = self.editor
        if not ed.keep_changes():
            return
        if what and isinstance(what[0], ve.Project):
            ed._set_project(what[0])
            ed.dirty = True
            ed.say("Your quick edit – every cut, caption and setting can be changed here (Ctrl+S saves the project)")
            if then is not None:
                then()
        else:
            ed._set_project(ve.Project.new())
            v1 = ed.project.tracks_of("video")[-1].id
            ed.import_files([f for f in what if os.path.isfile(f)], place=(v1, 0.0), then=then)
        self.tabs.setCurrentWidget(self.editor_box)

    def show_editor(self):
        ed = self.editor
        self.tabs.setCurrentWidget(self.editor_box)
        ed.offer_restore()

    def showEvent(self, e):
        super().showEvent(e)
        if self.editor_shown():
            QTimer.singleShot(200, self.editor.offer_restore)

    def shutdown(self) -> bool:
        if self._editor is not None and not self._editor.shutdown():
            return False
        self.quick.shutdown()                                      # (Phase 130: Quick edit's player)
        return True
