"""Phase 113 – Images → Enhance: the one-click photo enhancer's screen.

[Open photo…]  name  size                                   [Enhance] [Stop] [Save…]
┌ Before │ After (drag the line; wheel = zoom, drag = move – both sides stay together) ┐
└──────────────────────────────────────────────────────────────────────────────────────┘
Strength ━━━━●━ 80 %   the plain line of what was done / progress with ETA          [Adjust ▸]
(Adjust, folded: Colour & light · Faces · Repair damage · Detail & size 1× 2× 4× · Personal model · brush ·
 Crop · Whole photo)

Phase 114: Crop (C) shows the whole uncut photo with the print's four corners (the finder's proposal, or the corners
in use) to drag; Crop again / Enter uses them – Enhance runs again for the new crop; Esc leaves them as they were.

The AI runs once in the helper process (`photo_enhance.enhance`); Strength, the switches and the size then re-mix the
saved stages (`photo_enhance.Stages`) in a thread – only the part on screen, at screen size – so nothing waits on the
AI again and nothing over 150 ms runs on the UI thread. Buttons never move (Stop is always there, faded when idle).
"""
from __future__ import annotations

import hashlib
import math
import os
import tempfile
import threading
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QSizePolicy, QSlider, QToolButton, QVBoxLayout, QWidget)

from . import ready, theme
from .bridge import init_ui_relay, run_in_thread, ui
from .flow import FlowLayout

MIN_ZOOM, MAX_ZOOM = 0.02, 16.0


def _left(seconds: float) -> str:
    if seconds < 60:
        return "less than a minute left"
    if seconds < 3600:
        return f"about {round(seconds / 60)} min left"
    return f"about {seconds / 3600:.1f} h left"


def _qimage(a) -> QImage:
    import numpy as np
    a = np.ascontiguousarray(a)
    h, w = a.shape[:2]
    return QImage(a.data, w, h, 3 * w, QImage.Format_RGB888).copy()


def cache_for(path: str) -> str:
    """One cache folder per photo version (path + size + time), so reopening a photo shows its result at once."""
    st = os.stat(path)
    key = hashlib.sha1(f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), "rangvo-photo", key)


def new_run(path: str) -> str:
    """Each Enhance / Repair again writes into a run folder of its own: on Windows the stages on screen are open
    (memory-mapped), so they can't be overwritten – the old run is cleared once it is let go (`latest_run`)."""
    return os.path.join(cache_for(path), f"run{time.time_ns()}")


def latest_run(path: str, clear_older: bool = False) -> str:
    """The newest finished run of this photo ("" when none); the older ones removed when asked (best effort)."""
    import shutil
    base = cache_for(path)
    try:
        runs = sorted((d for d in os.listdir(base) if d.startswith("run")), reverse=True)
    except OSError:
        return ""
    done = [d for d in runs if os.path.exists(os.path.join(base, d, "meta.json"))]
    if clear_older:
        for d in runs:
            if done and d != done[0]:
                shutil.rmtree(os.path.join(base, d), ignore_errors=True)
    return os.path.join(base, done[0]) if done else ""


# ============================================================================ Before | After view
class CompareView(QWidget):
    """The original on the left of the line, the result on the right; the same place and zoom on both sides."""
    view_changed = Signal()
    marks_changed = Signal()
    crop_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(320, 200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.original = None           # the upright photo (numpy, 1×)
        self.stages = None             # photo_enhance.Stages once the AI ran
        self.settings: dict = {}
        self.scale = 1
        self.split = 0.5               # where the line is (share of the width)
        self.zoom = 1.0                # screen pixels per output pixel
        self.center = QPointF(0, 0)    # output pixel at the middle of the view
        self.fitted = True
        self.brush = ""                # "" | "mark" | "unmark"
        self.brush_size = 24           # screen pixels (diameter)
        self.marks = None              # uint8 1× (255 = repair here)
        self._drag = ""
        self._last = QPointF()
        self._pix: tuple | None = None   # (rect in output px, before QImage, after QImage | None)
        self._token = 0
        self._busy = False
        self._again = False
        self._timer = QTimer(self, singleShot=True, interval=25)
        self._timer.timeout.connect(self._request)
        self._mouse = QPointF(-100, -100)
        self.crop = None               # Phase 114: [[x, y] × 4] (TL TR BR BL, the uncut original's pixels) while the
        self._corner = -1              # crop tool is on – the view then shows the uncut original; corner dragged

    # ---- content
    @property
    def cropping(self) -> bool:
        return self.crop is not None and self.original is not None

    def _scale_now(self) -> int:
        return 1 if self.cropping else self.scale

    def set_crop(self, corners):
        """Crop tool on (corners) or off (None): the view switches between the uncut original and the result."""
        old_w = self.out_size()[0] or 1
        self.crop = [list(map(float, c)) for c in corners] if corners is not None else None
        self._corner = -1
        self._pix = None
        self._rescale(old_w)
        self.fit()

    def out_size(self) -> tuple[int, int]:
        if self.cropping:
            return self.original.shape[1], self.original.shape[0]
        if self.stages is not None:
            return self.stages.size(self.scale)
        if self.original is not None:
            return self.original.shape[1] * self.scale, self.original.shape[0] * self.scale
        return 0, 0

    def set_original(self, img):
        self.original, self.stages, self.marks, self.scale = img, None, None, 1
        self._pix = None
        self.fit()
        self.has_photo = img is not None
        if getattr(self, "note", None) is not None:
            self.note.look()

    def set_stages(self, stages, scale: int):
        old_w = self.out_size()[0] or 1
        self.stages = stages
        self.scale = scale
        self._rescale(old_w)
        self.refresh()

    def set_scale(self, scale: int):
        old_w = self.out_size()[0] or 1
        self.scale = scale
        self._rescale(old_w)
        self.refresh()

    def _rescale(self, old_w: int):
        new_w = self.out_size()[0] or 1
        r = new_w / old_w
        self.center = QPointF(self.center.x() * r, self.center.y() * r)
        self.zoom = self.zoom / r
        if self.fitted:
            self.fit()

    def set_settings(self, settings: dict):
        self.settings = dict(settings)
        self.refresh()

    def fit(self):
        W, H = self.out_size()
        if not W:
            self.update()
            return
        self.zoom = max(MIN_ZOOM, min(self.width() / W, self.height() / H) * 0.98)
        self.center = QPointF(W / 2, H / 2)
        self.fitted = True
        self.refresh()

    def actual_size(self):
        self.zoom = 1.0 / max(1.0, self.devicePixelRatioF())
        self.fitted = False
        self.refresh()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fitted:
            self.fit()
        else:
            self.refresh()

    # ---- geometry
    def visible_rect(self) -> QRectF:
        """The part of the output on screen (output pixels), clipped to the picture."""
        W, H = self.out_size()
        w, h = self.width() / self.zoom, self.height() / self.zoom
        r = QRectF(self.center.x() - w / 2, self.center.y() - h / 2, w, h)
        return r.intersected(QRectF(0, 0, W, H))

    def to_screen(self, p: QPointF) -> QPointF:
        return QPointF((p.x() - self.center.x()) * self.zoom + self.width() / 2,
                       (p.y() - self.center.y()) * self.zoom + self.height() / 2)

    def to_output(self, p: QPointF) -> QPointF:
        return QPointF((p.x() - self.width() / 2) / self.zoom + self.center.x(),
                       (p.y() - self.height() / 2) / self.zoom + self.center.y())

    # ---- rendering (in a thread, only what is on screen)
    def refresh(self):
        self.update()
        self._timer.start()
        self.view_changed.emit()

    def _request(self):
        if self.original is None and self.stages is None:
            return
        if self._busy:
            self._again = True
            return
        r = self.visible_rect()
        if r.width() < 1 or r.height() < 1:
            return
        dpr = max(1.0, self.devicePixelRatioF())
        if self.cropping:                                  # the uncut original only (no After side)
            return self._request_original(r, dpr)
        vw = max(1, round(r.width() * self.zoom * dpr))
        vh = max(1, round(r.height() * self.zoom * dpr))
        rect = (r.x(), r.y(), r.width(), r.height())
        stages, original, scale, settings = self.stages, self.original, self.scale, dict(self.settings)
        self._token += 1
        token = self._token
        self._busy = True

        def work():
            if stages is not None:
                b = stages.before(scale, rect, (vw, vh))
                a = stages.render(settings, scale, rect, (vw, vh))
            else:
                from ..photo_enhance import Stages
                b = Stages._crop_resize(original, 1 / scale, rect, (vw, vh))
                a = None
            return token, rect, _qimage(b), (_qimage(a) if a is not None else None)

        def done(res):
            self._busy = False
            tok, rect_, b, a = res
            if tok == self._token:
                self._pix = (QRectF(*rect_), b, a)
                self.update()
            if self._again:
                self._again = False
                self._timer.start()

        def failed(_msg):
            self._busy = False
            if self._again:
                self._again = False
                self._timer.start()

        run_in_thread(work, done, failed)

    def _request_original(self, r, dpr):
        vw = max(1, round(r.width() * self.zoom * dpr))
        vh = max(1, round(r.height() * self.zoom * dpr))
        rect = (r.x(), r.y(), r.width(), r.height())
        original = self.original
        self._token += 1
        token = self._token
        self._busy = True

        def work():
            from ..photo_enhance import Stages
            return token, rect, _qimage(Stages._crop_resize(original, 1, rect, (vw, vh)))

        def done(res):
            self._busy = False
            tok, rect_, b = res
            if tok == self._token and self.cropping:
                self._pix = (QRectF(*rect_), b, None)
                self.update()
            if self._again:
                self._again = False
                self._timer.start()

        def failed(_msg):
            self._busy = False

        run_in_thread(work, done, failed)

    # ---- painting
    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.MEDIA_BG))
        if self._pix is None:
            p.setPen(QColor(theme.MUTED))
            if getattr(self, "note", None) is None:
                p.drawText(self.rect(), Qt.AlignCenter, "Open or drop a photo")
            return
        rect, before, after = self._pix
        tl = self.to_screen(rect.topLeft())
        br = self.to_screen(rect.bottomRight())
        target = QRectF(tl, br)
        p.setRenderHint(QPainter.SmoothPixmapTransform, self.zoom < 2)
        sx = self.width() * self.split if after is not None else self.width() + 1
        p.save()
        p.setClipRect(QRectF(0, 0, sx, self.height()))
        p.drawImage(target, before)
        p.restore()
        if after is not None:
            p.save()
            p.setClipRect(QRectF(sx, 0, self.width() - sx, self.height()))
            p.drawImage(target, after)
            p.restore()
        if self.marks is not None and self.brush and not self.cropping:
            self._paint_marks(p)
        if self.cropping:
            self._paint_crop(p)
        if after is not None:
            pen = QPen(QColor("#ffffff"), 2)
            p.setPen(pen)
            p.drawLine(QPointF(sx, 0), QPointF(sx, self.height()))
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(sx, self.height() / 2), 9, 9)
            p.setPen(QPen(QColor("#555555"), 1.5))
            y = self.height() / 2
            p.drawLine(QPointF(sx - 4, y - 3), QPointF(sx - 6, y))
            p.drawLine(QPointF(sx - 6, y), QPointF(sx - 4, y + 3))
            p.drawLine(QPointF(sx + 4, y - 3), QPointF(sx + 6, y))
            p.drawLine(QPointF(sx + 6, y), QPointF(sx + 4, y + 3))
            self._pill(p, "Before", sx - 8, right=True)
            self._pill(p, "After", sx + 8, right=False)
        if self.brush and 0 <= self._mouse.x() <= self.width():
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#ffffff"), 1.5, Qt.DashLine))
            p.drawEllipse(self._mouse, self.brush_size / 2, self.brush_size / 2)

    def _crop_screen(self):
        return [self.to_screen(QPointF(x, y)) for x, y in self.crop]

    def _paint_crop(self, p):
        from PySide6.QtGui import QPainterPath, QPolygonF
        pts = self._crop_screen()
        outside = QPainterPath()
        outside.addRect(QRectF(self.rect()))
        quad = QPainterPath()
        quad.addPolygon(QPolygonF(pts + [pts[0]]))
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillPath(outside.subtracted(quad), QColor(0, 0, 0, 120))
        p.setPen(QPen(QColor("#ffffff"), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawPolygon(QPolygonF(pts))
        for i, c in enumerate(pts):
            p.setBrush(QColor(theme.MARK if i == self._corner else "#ffffff"))
            p.setPen(QPen(QColor(0, 0, 0, 160), 1))
            p.drawEllipse(c, 7, 7)
        p.restore()

    def _corner_at(self, pos: QPointF) -> int:
        best, best_d = -1, 14.0
        for i, c in enumerate(self._crop_screen()):
            d = math.hypot(c.x() - pos.x(), c.y() - pos.y())
            if d <= best_d:
                best, best_d = i, d
        return best

    def _pill(self, p, text, x, right):
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(text) + 16
        r = QRectF(x - w if right else x, 10, w, fm.height() + 6)
        if r.left() < 4 or r.right() > self.width() - 4:
            return
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 140))
        p.drawRoundedRect(r, 8, 8)
        p.setPen(QColor("#ffffff"))
        p.drawText(r, Qt.AlignCenter, text)

    def _paint_marks(self, p):
        import cv2
        import numpy as np
        r = self.visible_rect()
        if r.width() < 1 or self.original is None:
            return
        k = 1 / self._scale_now()
        x0, y0 = max(0, int(r.x() * k)), max(0, int(r.y() * k))
        x1 = min(self.marks.shape[1], int(math.ceil((r.x() + r.width()) * k)))
        y1 = min(self.marks.shape[0], int(math.ceil((r.y() + r.height()) * k)))
        if x1 <= x0 or y1 <= y0:
            return
        crop = self.marks[y0:y1, x0:x1]
        if not crop.any():
            return
        tl = self.to_screen(QPointF(x0 / k, y0 / k))
        br = self.to_screen(QPointF(x1 / k, y1 / k))
        w, h = max(1, round(br.x() - tl.x())), max(1, round(br.y() - tl.y()))
        if w * h > 6_000_000:
            return
        m = cv2.resize(crop, (w, h), interpolation=cv2.INTER_NEAREST)
        rgba = np.zeros((h, w, 4), np.uint8)
        rgba[..., 0] = 255
        rgba[..., 1] = 60
        rgba[..., 2] = 60
        rgba[..., 3] = (m > 0) * 110
        img = QImage(rgba.data, w, h, 4 * w, QImage.Format_RGBA8888).copy()
        p.drawImage(QRectF(tl, br), img)

    # ---- mouse and keys
    def _near_line(self, x: float) -> bool:
        return self._pix is not None and self._pix[2] is not None and abs(x - self.width() * self.split) <= 8

    def mousePressEvent(self, e):
        self._last = e.position()
        if self.cropping and e.button() == Qt.LeftButton and self._corner_at(e.position()) >= 0:
            self._corner = self._corner_at(e.position())
            self._drag = "corner"
            self.update()
        elif self.cropping and e.button() in (Qt.LeftButton, Qt.MiddleButton):
            self._drag = "pan"
            self.setCursor(Qt.ClosedHandCursor)
        elif e.button() == Qt.LeftButton and self._near_line(e.position().x()) and not self.brush:
            self._drag = "split"
        elif self.brush and e.button() in (Qt.LeftButton, Qt.RightButton) and self.marks is not None:
            self._drag = "unmark" if (e.button() == Qt.RightButton or self.brush == "unmark") else "mark"
            self._paint_at(e.position())
        elif e.button() in (Qt.LeftButton, Qt.MiddleButton):
            self._drag = "pan"
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        pos = e.position()
        self._mouse = pos
        if self._drag == "corner":
            o = self.to_output(pos)
            W, H = self.out_size()
            self.crop[self._corner] = [max(0.0, min(W - 1.0, o.x())), max(0.0, min(H - 1.0, o.y()))]
            self.update()
        elif self._drag == "split":
            self.split = max(0.0, min(1.0, pos.x() / max(1, self.width())))
            self.update()
        elif self._drag == "pan":
            d = pos - self._last
            self.center = QPointF(self.center.x() - d.x() / self.zoom, self.center.y() - d.y() / self.zoom)
            self.fitted = False
            self.refresh()
        elif self._drag in ("mark", "unmark"):
            self._paint_at(pos)
        else:
            if self.cropping:
                self.setCursor(Qt.SizeAllCursor if self._corner_at(pos) >= 0 else Qt.OpenHandCursor)
            elif self.brush:
                self.setCursor(Qt.CrossCursor)
                self.update()
            else:
                self.setCursor(Qt.SplitHCursor if self._near_line(pos.x()) else Qt.OpenHandCursor)
        self._last = pos

    def mouseReleaseEvent(self, _e):
        if self._drag in ("mark", "unmark"):
            self.marks_changed.emit()
        elif self._drag == "corner":
            self.crop_changed.emit()
        self._drag = ""
        self.unsetCursor()

    def leaveEvent(self, _e):
        self._mouse = QPointF(-100, -100)
        self.update()

    def _paint_at(self, pos: QPointF):
        import cv2
        o = self.to_output(pos)
        k = 1 / self.scale
        r = max(1, round(self.brush_size / 2 / self.zoom * k))
        cv2.circle(self.marks, (round(o.x() * k), round(o.y() * k)), r, 0 if self._drag == "unmark" else 255, -1)
        self.update()

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if not d or not self.out_size()[0]:
            return
        anchor = e.position()
        before = self.to_output(anchor)
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom * (1.15 ** (d / 120))))
        after = self.to_output(anchor)
        self.center = QPointF(self.center.x() + before.x() - after.x(), self.center.y() + before.y() - after.y())
        self.fitted = False
        self.refresh()
        e.accept()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_F:
            self.fit()
        elif e.key() == Qt.Key_1:
            self.actual_size()
        elif e.key() in (Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus):
            f = 1.25 if e.key() != Qt.Key_Minus else 0.8
            self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom * f))
            self.fitted = False
            self.refresh()
        else:
            super().keyPressEvent(e)


# ============================================================================ the page
class PhotoEnhancePage(QWidget):
    """Open a photo, Enhance, compare, Save."""
    result_ready = Signal()

    def __init__(self, settings=None, parent=None):
        super().__init__(parent)
        init_ui_relay()
        self.s = settings
        self.path = ""
        self.stages = None
        self._stop: threading.Event | None = None
        self._running = False
        self._saving = False
        self._started = 0.0
        self._load_token = 0
        self._crop_want = None         # Phase 114: None = the finder decides · [[x, y] × 4] = the user's corners ·
        self._crop_off = False         # True = the whole photo (Whole photo)
        self._crop_before = None       # the corners when the crop tool was turned on (Esc goes back to them)
        self.setAcceptDrops(True)

        # ---- top bar (fixed places)
        self.open_b = QPushButton(theme.icon("folder-open-outline"), "Open photo…")
        self.open_b.setToolTip("Open photo (Ctrl+O)")
        self.open_b.clicked.connect(self.pick)
        self.name_l = QLabel("", objectName="hint")
        self.name_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.name_l.setMinimumWidth(60)
        self.name_l.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.enhance_b = QPushButton(theme.icon("auto-fix", "ON_ACCENT"), "Enhance", objectName="primary")
        self.enhance_b.setToolTip("Enhance (Ctrl+E)")
        self.enhance_b.clicked.connect(self.enhance)
        self.stop_b = QPushButton(theme.icon("stop"), "Stop")
        self.stop_b.setToolTip("Stop (Esc)")
        self.stop_b.clicked.connect(self.stop)
        self.stop_b.setEnabled(False)
        self.save_b = QPushButton(theme.icon("content-save-outline"), "Save…")
        self.save_b.setToolTip("Save (Ctrl+S)")
        self.save_b.clicked.connect(self.save)
        ready.needs(self.enhance_b, self._can_enhance, "Open a photo first")
        ready.needs(self.save_b, lambda: self.stages is not None and not self._running, "Enhance a photo first")
        top = QHBoxLayout()
        top.addWidget(self.open_b)
        top.addWidget(self.name_l, 1)
        top.addWidget(self.enhance_b)
        top.addWidget(self.stop_b)
        top.addWidget(self.save_b)

        # ---- the view
        self.view = CompareView()
        self.view.marks_changed.connect(self._marks_changed)
        from .empty_note import EmptyNote
        self.view.note = self.empty_note = EmptyNote(self.view, "image-outline", "No photo open – drop one here", "Open photo…", self.pick,
                                    on=lambda: not getattr(self.view, "has_photo", False))
        self.view.crop_changed.connect(lambda: self._show_line("Drag the corners onto the print – Crop again (Enter) "
                                                               "to use them"))
        frame = QFrame(objectName="card")
        fl = QVBoxLayout(frame)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.addWidget(self.view)

        # ---- strength + the plain line + progress
        self.strength = QSlider(Qt.Horizontal, minimum=0, maximum=100, value=80)
        self.strength.setFixedWidth(160)
        self.strength.setToolTip("Strength")
        self.strength.valueChanged.connect(self._changed)
        self.strength_l = QLabel("80 %")
        self.strength_l.setFixedWidth(42)
        self.line = QLabel("", objectName="hint")
        self.line.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.prog = QProgressBar()
        self.prog.setRange(0, 1000)
        self.prog.setFixedWidth(170)
        self.prog.setTextVisible(False)
        sp = self.prog.sizePolicy()
        sp.setRetainSizeWhenHidden(True)                   # (nothing shifts when it hides)
        self.prog.setSizePolicy(sp)
        self.prog.hide()
        self.adjust_b = QToolButton(text="Adjust")
        self.adjust_b.setCheckable(True)
        self.adjust_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.adjust_b.setArrowType(Qt.RightArrow)
        self.adjust_b.setToolTip("Adjust")
        self.adjust_b.toggled.connect(self._fold)
        row = QHBoxLayout()
        row.addWidget(QLabel("Strength"))
        row.addWidget(self.strength)
        row.addWidget(self.strength_l)
        row.addWidget(self.line, 1)
        row.addWidget(self.prog)
        row.addWidget(self.adjust_b)

        # ---- Adjust (folded)
        self.adjust = QFrame(objectName="card")
        af = FlowLayout(self.adjust, spacing=10)
        self.sw = {}
        for key, label in (("colour", "Colour && light"), ("faces", "Faces"), ("repair", "Repair damage"),
                           ("detail", "Detail && size")):
            cb = QCheckBox(label)
            cb.setChecked(True)
            cb.toggled.connect(self._changed)
            self.sw[key] = cb
            af.addWidget(cb)
        self.scale_bar = QFrame(objectName="wsBar")
        sl = QHBoxLayout(self.scale_bar)
        sl.setContentsMargins(2, 2, 2, 2)
        sl.setSpacing(2)
        self.scale_group = QButtonGroup(self)
        self.scale_btns = {}
        for s in (1, 2, 4):
            b = QToolButton(objectName="wsButton", text=f"{s}×")
            b.setCheckable(True)
            b.setToolTip(f"{s}× size")
            b.setFocusPolicy(Qt.NoFocus)
            self.scale_group.addButton(b, s)
            self.scale_btns[s] = b
            sl.addWidget(b)
        self.scale_btns[1].setChecked(True)
        self.scale_group.idClicked.connect(self._scale_chosen)
        af.addWidget(self.scale_bar)
        self.private_cb = QCheckBox("Personal face model")
        self.private_cb.setToolTip("CodeFormer – personal use only")
        self.private_cb.setChecked(True)
        self.private_cb.toggled.connect(self._changed)
        af.addWidget(self.private_cb)
        sep = QFrame()
        sep.setFrameShape(QFrame.VLine)
        af.addWidget(sep)
        self.mark_b = QToolButton(text="Mark damage")
        self.mark_b.setIcon(theme.icon("brush"))
        self.mark_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.mark_b.setCheckable(True)
        self.mark_b.setToolTip("Mark damage (B)")
        self.unmark_b = QToolButton(text="Unmark")
        self.unmark_b.setIcon(theme.icon("eraser"))
        self.unmark_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.unmark_b.setCheckable(True)
        self.unmark_b.setToolTip("Unmark (right-drag)")
        self.brush_group = QButtonGroup(self)
        self.brush_group.setExclusive(False)
        for b in (self.mark_b, self.unmark_b):
            self.brush_group.addButton(b)
        self.mark_b.toggled.connect(lambda on: self._brush("mark", on))
        self.unmark_b.toggled.connect(lambda on: self._brush("unmark", on))
        self.brush_size = QSlider(Qt.Horizontal, minimum=6, maximum=120, value=24)
        self.brush_size.setFixedWidth(90)
        self.brush_size.setToolTip("Brush size ([ ])")
        self.brush_size.valueChanged.connect(self._brush_size)
        self.repair_b = QPushButton(theme.icon("refresh"), "Repair again")
        self.repair_b.setToolTip("Repair again")
        self.repair_b.clicked.connect(self.repair_again)
        for w in (self.mark_b, self.unmark_b, self.brush_size, self.repair_b):
            af.addWidget(w)
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.VLine)
        af.addWidget(sep2)
        self.crop_b = QToolButton(text="Crop")                  # Phase 114: the print's four corners
        self.crop_b.setIcon(theme.icon("crop"))
        self.crop_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.crop_b.setCheckable(True)
        self.crop_b.setToolTip("Crop to the print (C)")
        self.crop_b.toggled.connect(self._crop_tool)
        self.whole_b = QToolButton(text="Whole photo")
        self.whole_b.setIcon(theme.icon("crop-free"))
        self.whole_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.whole_b.setToolTip("Whole photo – no crop")
        self.whole_b.clicked.connect(self.whole_photo)
        af.addWidget(self.crop_b)
        af.addWidget(self.whole_b)
        ready.needs(self.crop_b, lambda: self.view.original is not None and not self._running, "Open a photo first")
        ready.needs(self.whole_b, lambda: self._is_cropped() and not self._running and not self.crop_b.isChecked(),
                    "The whole photo is in use")
        ready.needs(self.mark_b, lambda: self.view.marks is not None and not self._running, "Enhance a photo first")
        ready.needs(self.unmark_b, lambda: self.view.marks is not None and not self._running, "Enhance a photo first")
        ready.needs(self.repair_b, lambda: self._marks_dirty and not self._running, "Mark or unmark damage first")
        for key, cb in self.sw.items():
            ready.needs(cb, lambda k=key: self.stages is not None and self.stages.can(k), self._why(key))
        ready.needs(self.private_cb, lambda: self.stages is not None and self.stages.can("private"),
                    "No face rebuilt with it")
        for s, b in self.scale_btns.items():
            ready.needs(b, lambda s=s: self.stages is not None and s in self.stages.scales, self._why_scale(s))
        self.adjust.hide()
        self._marks_dirty = False
        self.private_cb.setVisible(self._private_installed())

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(top)
        lay.addWidget(frame, 1)
        lay.addLayout(row)
        lay.addWidget(self.adjust)
        self._keys()
        self._show_line()

    # ---- small helpers
    @staticmethod
    def _private_installed() -> bool:
        from .. import photo_models
        return bool(photo_models.private())

    def _why(self, key: str) -> str:
        return {"colour": "Enhance a photo first", "faces": "No face needed rebuilding",
                "repair": "No damage found – mark it with the brush", "detail": "Already sharp"}[key]

    def _why_scale(self, s: int) -> str:
        if self.stages is None:
            return "Enhance a photo first"
        return "Too big for this photo" if s > 1 else ""

    def _can_enhance(self) -> bool:
        from .. import photo_models
        return bool(self.path) and not self._running and photo_models.ready()

    def _keys(self):
        from PySide6.QtGui import QKeySequence, QShortcut
        for seq, fn in (("Ctrl+O", self.pick), ("Ctrl+E", self.enhance), ("Ctrl+S", self.save),
                        ("Esc", self._escape), ("B", lambda: self.mark_b.toggle()),
                        ("C", self._crop_key), ("Return", self._enter), ("Enter", self._enter),
                        ("[", lambda: self.brush_size.setValue(self.brush_size.value() - 6)),
                        ("]", lambda: self.brush_size.setValue(self.brush_size.value() + 6))):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

    def settings_now(self) -> dict:
        return {"strength": self.strength.value() / 100, **{k: cb.isChecked() for k, cb in self.sw.items()},
                "private": self.private_cb.isChecked()}

    def _fold(self, on: bool):
        self.adjust_b.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.adjust.setVisible(on)
        if not on:
            for b in (self.mark_b, self.unmark_b):
                b.setChecked(False)
            if self.crop_b.isChecked():
                self._cancel_crop()

    # ---- Phase 114: crop to the print
    def _is_cropped(self) -> bool:
        """Is a crop in use – the shown result's, or one set for the next Enhance?"""
        if self._crop_off:
            return False
        if self.stages is not None:
            return bool(self.stages.meta.get("framed"))
        return self._crop_want is not None

    def _corners_now(self):
        if self.stages is not None and self.stages.meta.get("framed") and not self._crop_off:
            return self.stages.meta["framed"]
        return self._crop_want

    def _crop_key(self):
        if ready.waiting(self.crop_b):
            return
        if not self.adjust_b.isChecked():
            self.adjust_b.setChecked(True)
        self.crop_b.toggle()

    def _crop_tool(self, on: bool):
        if on:
            if self.view.original is None or self._running:
                self.crop_b.blockSignals(True)
                try:
                    self.crop_b.setChecked(False)
                finally:
                    self.crop_b.blockSignals(False)
                return
            for b in (self.mark_b, self.unmark_b):
                b.setChecked(False)
            now = self._corners_now()
            self._crop_before = now
            if now is not None:
                self.view.set_crop(now)
                self._show_line("Drag the corners onto the print – Crop again (Enter) to use them")
                return
            img, token = self.view.original, self._load_token
            self._show_line("Finding the print…")

            def work():
                from ..photo_enhance import propose_corners
                return propose_corners(img)

            def done(res):
                corners, found = res
                if token != self._load_token or not self.crop_b.isChecked():
                    return
                self.view.set_crop(corners)
                self._show_line("Drag the corners onto the print – Crop again (Enter) to use them" if found else
                                "Drag the corners onto the print's corners – Crop again (Enter) to use them")

            def failed(msg):
                if token == self._load_token and self.crop_b.isChecked():
                    self.crop_b.setChecked(False)
                    self._show_line(f"Couldn't start cropping: {msg}")

            run_in_thread(work, done, failed)
        else:
            self._apply_crop()

    def _apply_crop(self):
        corners = self.view.crop
        self.view.set_crop(None)
        if corners is None:
            self._show_line()
            return
        same = self._crop_before is not None and all(
            abs(a - b) < 0.5 for c, d in zip(corners, self._crop_before) for a, b in zip(c, d))
        self._crop_before = None
        if same and not self._crop_off:
            self._show_line()
            return
        self._crop_want, self._crop_off = [list(map(float, c)) for c in corners], False
        if self.stages is not None and self._can_enhance():
            self._run("")                              # the new crop: the photo is enhanced again
        else:
            self._show_line("Crop set – press Enhance")

    def _cancel_crop(self):
        """Esc: the corners stay as they were."""
        self.crop_b.blockSignals(True)
        try:
            self.crop_b.setChecked(False)
        finally:
            self.crop_b.blockSignals(False)
        self._crop_before = None
        self.view.set_crop(None)
        self._show_line()

    def whole_photo(self):
        if not self._is_cropped() or self._running:
            return
        self._crop_want, self._crop_off = None, True
        if self.stages is not None and self._can_enhance():
            self._run("")
        else:
            self._show_line("Whole photo – press Enhance")

    def _escape(self):
        if self.crop_b.isChecked():
            self._cancel_crop()
        else:
            self.stop()

    def _enter(self):
        if self.crop_b.isChecked() and self.view.cropping:
            self.crop_b.setChecked(False)

    def _changed(self, *_):
        self.strength_l.setText(f"{self.strength.value()} %")
        self.view.set_settings(self.settings_now())
        self._show_line()

    def _scale_chosen(self, s: int):
        if self.stages is not None and s in self.stages.scales:
            self.view.set_scale(s)
            self._show_line()

    def _brush(self, kind: str, on: bool):
        other = self.unmark_b if kind == "mark" else self.mark_b
        if on:
            other.blockSignals(True)
            try:
                other.setChecked(False)
            finally:
                other.blockSignals(False)
            if self.view.marks is None and self.view.original is not None:
                import numpy as np
                self.view.marks = np.zeros(self.view.original.shape[:2], np.uint8)
            self.view.brush = kind
        elif self.view.brush == kind:
            self.view.brush = ""
        self.view.update()

    def _brush_size(self, v: int):
        self.view.brush_size = v
        self.view.update()

    def _marks_changed(self):
        self._marks_dirty = True

    def _show_line(self, text: str = ""):
        if text:
            self.line.setText(text)
        elif self.stages is not None:
            self.line.setText(self.stages.describe(self.settings_now(), self.view.scale))
        elif self.path:
            self.line.setText("Press Enhance")
        else:
            self.line.setText("")

    # ---- opening
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and not self._running:
            e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self.open_path(u.toLocalFile())
                return

    def pick(self):
        if self._running:
            return
        from ..photo_enhance import INPUT_EXTS
        start = os.path.dirname(self.path) if self.path else ""
        pats = " ".join("*" + e for e in INPUT_EXTS)
        path, _ = QFileDialog.getOpenFileName(self, "Open photo", start, f"Photos ({pats})")
        if path:
            self.open_path(path)

    def open_path(self, path: str):
        from ..photo_enhance import INPUT_EXTS
        if self._running or os.path.splitext(path)[1].lower() not in INPUT_EXTS or not os.path.isfile(path):
            if path and not self._running:
                self._show_line("Not a photo Rangvo can enhance (JPG, PNG, WebP, HEIC, TIFF, BMP)")
            return
        if self.crop_b.isChecked():
            self._cancel_crop()
        self.path = path
        self.stages = None
        self._marks_dirty = False
        self._crop_want, self._crop_off = None, False
        self.name_l.setText(os.path.basename(path))
        self._load_token += 1
        token = self._load_token
        self._show_line("Opening…")

        def work():
            from ..photo_enhance import Stages, load_upright
            img, _src = load_upright(path)
            cache = latest_run(path, clear_older=True)
            st = None
            if cache:
                try:
                    st = Stages(cache)
                except (OSError, ValueError, KeyError):
                    st = None
            return token, img, st

        def done(res):
            tok, img, st = res
            if tok != self._load_token:
                return
            self.view.set_original(img)
            h, w = img.shape[:2]
            self.name_l.setText(f"{os.path.basename(path)}   {w}×{h}")
            if st is not None:
                self._use_stages(st)
            else:
                self._show_line()

        def failed(msg):
            if token == self._load_token:
                self.path = ""
                self.name_l.setText("")
                self._show_line(f"Couldn't open the photo: {msg}")

        run_in_thread(work, done, failed)

    # ---- the AI (once)
    def enhance(self, marks: str = ""):
        if not self._can_enhance():
            from .. import photo_models
            if self.path and not photo_models.ready():
                self._show_line("The photo enhancer's models aren't installed – Settings → Features & engines")
            return
        self._run(marks if isinstance(marks, str) else "")

    def repair_again(self):
        if self.view.marks is None or self._running:
            return
        import cv2
        cache = cache_for(self.path)
        os.makedirs(cache, exist_ok=True)
        mp = os.path.join(cache, "marks.png")
        cv2.imencode(".png", self.view.marks)[1].tofile(mp)
        if self.stages is not None:                    # the marks belong to the shown result's crop – keep it
            framed = self.stages.meta.get("framed")
            self._crop_want, self._crop_off = (framed, False) if framed else (None, True)
        self._run(mp)

    def _run(self, marks: str):
        from .. import photo_enhance
        self._running = True
        self._stop = stop = threading.Event()
        self.stop_b.setEnabled(True)
        self.open_b.setEnabled(False)
        self.prog.setValue(0)
        self.prog.show()
        self._started = time.monotonic()
        path, cache = self.path, new_run(self.path)
        corners, crop = self._crop_want, not self._crop_off
        if self.stages is not None:
            self.stages.close()
        self._show_line("Starting…")

        def progress(frac, label=""):
            ui(lambda: self._progress(frac, label))

        def work():
            photo_enhance.prune_caches(spare=os.path.dirname(cache))
            photo_enhance.enhance(path, cache, progress=progress, stop=stop, marks=marks, corners=corners, crop=crop)
            return photo_enhance.Stages(cache)

        def done(st):
            self._finish()
            if path == self.path:
                self._marks_dirty = False
                self._use_stages(st)
                run_in_thread(lambda: latest_run(path, clear_older=True))     # (the run let go is cleared)

        def failed(msg):
            self._finish()
            self._show_line("Stopped" if msg == "Stopped" else f"Couldn't enhance: {msg}")

        run_in_thread(work, done, failed)

    def _progress(self, frac: float, label: str):
        if not self._running:
            return
        self.prog.setValue(int(frac * 1000))
        took = time.monotonic() - self._started
        eta = f" · {_left(took * (1 - frac) / frac)}" if frac > 0.12 and took > 3 else ""
        pct = f" {round(frac * 100)} %" if label.startswith("Adding detail") else ""
        self.line.setText(f"{label}{pct}{eta}")

    def _finish(self):
        self._running = False
        self._stop = None
        self.stop_b.setEnabled(False)
        self.open_b.setEnabled(True)
        self.prog.hide()

    def stop(self):
        if self._stop is not None:
            self._stop.set()
            self._show_line("Stopping…")

    def _use_stages(self, st):
        import numpy as np
        self.stages = st
        for key, cb in self.sw.items():
            cb.blockSignals(True)
            try:
                cb.setChecked(st.can(key))
            finally:
                cb.blockSignals(False)
        self.private_cb.setVisible(bool(st.meta.get("private_faces")) or self._private_installed())
        scale = st.meta.get("default_scale", 1)
        self.scale_btns[scale].setChecked(True)
        if os.path.exists(os.path.join(st.folder, "m.npy")):
            self.view.marks = np.array(np.load(os.path.join(st.folder, "m.npy")))
        elif self.view.original is not None:
            self.view.marks = np.zeros(self.view.original.shape[:2], np.uint8)
        self.view.settings = self.settings_now()
        self.view.set_stages(st, scale)
        self._show_line()
        self.result_ready.emit()

    # ---- saving
    def save(self):
        if self.stages is None or self._running or self._saving:
            return
        from .. import photo_enhance
        suggested = photo_enhance.output_path(self.path)
        out, _ = QFileDialog.getSaveFileName(self, "Save enhanced photo", suggested,
                                             "Photos (*.jpg *.png *.webp *.tif)")
        if not out:
            return
        if os.path.abspath(out) == os.path.abspath(self.path):
            self._show_line("The original is never overwritten – choose another name")
            return
        self._saving = True
        folder, settings, scale, src = str(self.stages.folder), self.settings_now(), self.view.scale, self.path
        self._show_line("Saving…")

        def work():
            img = photo_enhance.render_full(folder, settings, scale)
            return photo_enhance.save(img, src, out)

        def done(p):
            self._saving = False
            self._show_line(f"Saved: {os.path.basename(p)}")
            offer = getattr(self.window(), "offer_next", None)
            if offer is not None:
                offer(p, "saved", ("images:enhance",))

        def failed(msg):
            self._saving = False
            self._show_line(f"Couldn't save: {msg}")

        run_in_thread(work, done, failed)
