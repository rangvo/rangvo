"""PDF Tools → Scan & enhance (Phases 32–33): scan paper (Windows' WIA – the scan window, the glass without a
window, the document feeder – or, Phase 33, a network scanner over eSCL / AirScan with no driver at all), or add
photos / pictures / PDF pages, clean them up and save one PDF, a multi-page TIFF or one picture per page.

Phase 33 (VueScan-style): several passes of the glass averaged (less noise), 48-bit scans with the scanner's
original files kept, split several photos laid on the glass, turn pages upright by reading them, dust & scratch
removal, restore faded colours, levels (black point, white point, midtones) that can be locked for all pages,
auto-save of every scan with your own file names, and saved option sets.

Per page: a look (Original, Auto, Black & white, Grayscale, Vivid, OCR cleanup, Whiten paper – each shown as a
small preview of THIS page), turn left / right, cut to the paper (found automatically, straightens photos taken at
an angle), and a whiteout brush with undo. Nothing is changed in the original pictures; every change can be taken
back. The pictures are made in background threads, so the window stays responsive."""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import threading
import uuid

import pymupdf as fitz
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QFrame,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem,
                               QMenu, QMessageBox, QPushButton, QScrollArea, QSlider, QSpinBox, QSplitter, QToolButton,
                               QVBoxLayout, QWidget)

from .. import config
from .. import docscan as ds
from .. import escl, pdf_jobs, scanner
from . import theme
from .bridge import run_in_thread
from .pdf_page import PDF_FILTER, Tool

THUMB = QSize(110, 150)
PREVIEW_SIDE = 1500                 # pictures on screen are made at most this big (the PDF gets full size)
MAX_PREVIEW = 4500                  # … and when zoomed in (Phase 34), at most this big
PICTURES = "Pictures (*.jpg *.jpeg *.png *.webp *.heic *.heif *.tif *.tiff *.bmp *.gif *.jfif);;All files (*)"


def _lang_names(codes) -> list[str]:
    from ..ocr import NAMES
    return [NAMES.get(c, c) for c in codes]


def _qimage(img) -> QImage:
    import cv2
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()


def lock_pdf(path: str, password: str) -> None:
    """Give a saved PDF a password (AES-256); printing and copying stay allowed for whoever opens it."""
    doc = fitz.open(path)
    tmp = path + ".lock.pdf"
    try:
        doc.save(tmp, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password,
                 permissions=int(fitz.PDF_PERM_ACCESSIBILITY | fitz.PDF_PERM_PRINT | fitz.PDF_PERM_COPY |
                                 fitz.PDF_PERM_PRINT_HQ), garbage=3, deflate=True)
    finally:
        doc.close()
    os.replace(tmp, path)


def _icon(pm: QPixmap) -> QIcon:
    """A page thumbnail that keeps its true colours when selected (no blue tint)."""
    icon = QIcon(pm)
    icon.addPixmap(pm, QIcon.Selected)
    return icon


class PageCanvas(QWidget):
    """The page, as big as fits – and the Eraser (strokes in 0–1 of the page).

    Phase 70: Cut to the paper by hand – four corner handles (`set_crop`), dragged one by one (perspective) or as a
    rectangle (normal), the whole cut dragged from inside; outside the cut is dimmed. Phase 34: Ctrl + mouse wheel (or a touchpad pinch) zooms around the pointer, Ctrl + / Ctrl − / Ctrl+0 (fit);
    when zoomed, the wheel scrolls (Shift + wheel sideways) and the page can be dragged (left button when the
    brush is off, middle button always)."""
    stroke = Signal(list, float)          # points, radius (both 0–1 of the page width / height)
    picked = Signal(float, float)         # (Phase 60) a spot clicked while picking a colour (0–1 of the page)
    zoomed = Signal()
    crop_changed = Signal()               # (Phase 70) a corner or the whole cut was dragged
    MAX_ZOOM = 8.0
    HANDLE = 9                            # (Phase 70) the corner handles' radius on screen

    def __init__(self):
        super().__init__()
        self.pix: QPixmap | None = None
        self.message = "Scan a page, or add pictures or a PDF"
        self.erasing = False
        self.picking = False                  # (Phase 60) the next click picks a colour
        self.brush_colour = QColor(255, 255, 255, 200)
        self.radius = 0.015
        self.zoom = 1.0                   # 1 = the whole page fits
        self.off = QPointF(0, 0)          # how far the zoomed page is moved from the centre
        self._pts: list[QPointF] = []
        self._drag: QPointF | None = None
        # Phase 70: Cut to the paper by hand – four corners (0–1 of the uncut page) that can be dragged
        self.cropping = False
        self.crop_quad: list | None = None    # [[x, y] × 4]: top-left, top-right, bottom-right, bottom-left
        self.crop_normal = False              # a plain rectangle (the corners stay square to the page)
        self._grab: tuple | None = None       # ("corner", i) | ("all", start point, start quad)
        self.setMinimumSize(320, 320)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.WheelFocus)

    def set_pixmap(self, pm: QPixmap | None, message: str = ""):
        self.pix, self.message = pm, message
        self.update()

    def fit(self):
        self.zoom, self.off = 1.0, QPointF(0, 0)
        self.update()

    def _base(self) -> QSize:
        return self.pix.size().scaled(self.size() - QSize(16, 16), Qt.KeepAspectRatio)

    def _rect(self) -> QRectF:
        if not self.pix or self.pix.isNull():
            return QRectF()
        s = self._base()
        w, h = s.width() * self.zoom, s.height() * self.zoom
        self.off = self._clamped(self.off, w, h)
        return QRectF((self.width() - w) / 2 + self.off.x(), (self.height() - h) / 2 + self.off.y(), w, h)

    def _clamped(self, off: QPointF, w: float, h: float) -> QPointF:
        """A zoomed page can't be pushed out of sight; one smaller than the view stays centred."""
        mx, my = max(0.0, (w - self.width()) / 2 + 8), max(0.0, (h - self.height()) / 2 + 8)
        return QPointF(max(-mx, min(mx, off.x())), max(-my, min(my, off.y())))

    def set_zoom(self, z: float, anchor: QPointF | None = None):
        """Zoom to `z` (1 = fit), keeping the spot under `anchor` (default: the middle) where it is."""
        r = self._rect()
        if r.isNull():
            return
        z = max(1.0, min(self.MAX_ZOOM, z))
        a = anchor if anchor is not None else QPointF(self.width() / 2, self.height() / 2)
        fx, fy = (a.x() - r.x()) / r.width(), (a.y() - r.y()) / r.height()      # the spot, 0–1 of the page
        s = self._base()
        w, h = s.width() * z, s.height() * z
        # place the page so that spot is under the anchor again
        x, y = a.x() - fx * w, a.y() - fy * h
        self.zoom = z
        self.off = self._clamped(QPointF(x - (self.width() - w) / 2, y - (self.height() - h) / 2), w, h)
        self.update()
        self.zoomed.emit()

    def pixels_needed(self) -> int:
        """How many pixels the page's long side needs on screen at this zoom (for a sharp picture)."""
        if not self.pix:
            return 0
        s = self._base()
        return int(max(s.width(), s.height()) * self.zoom * max(1.0, self.devicePixelRatioF()))

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            if d and self.pix:
                self.set_zoom(self.zoom * (1.15 ** (d / 120.0)), e.position())
            e.accept()
            return
        if self.zoom > 1.0 and d:                      # zoomed: the wheel moves the page
            step = d / 120.0 * 60
            if e.modifiers() & Qt.ShiftModifier or not e.angleDelta().y():
                self.off += QPointF(step, 0)
            else:
                self.off += QPointF(0, step)
            self.update()
            e.accept()
            return
        super().wheelEvent(e)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.MEDIA_BG))
        r = self._rect()
        if r.isNull():
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, self.message)
            return
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(r.toRect(), self.pix)
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.drawRect(r)
        if self._pts:
            path = QPainterPath(self._pts[0])
            for q in self._pts[1:]:
                path.lineTo(q)
            p.setPen(QPen(self.brush_colour, max(2.0, 2 * self.radius * r.width()), Qt.SolidLine, Qt.RoundCap,
                          Qt.RoundJoin))
            p.drawPath(path)
        if self.cropping and self.crop_quad:
            self._paint_crop(p, r)
        if self.message:
            p.setPen(QColor(theme.MUTED))
            p.drawText(QRectF(0, self.height() - 22, self.width(), 20), Qt.AlignCenter, self.message)
        if self.zoom > 1.001:                          # how far in, and how to get back
            label = f"{round(self.zoom * 100)} %  ·  Ctrl+0 = whole page"
            fm = p.fontMetrics()
            box = QRectF(self.width() - fm.horizontalAdvance(label) - 26, 8, fm.horizontalAdvance(label) + 16,
                         fm.height() + 8)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QColor(255, 255, 255))
            p.drawText(box, Qt.AlignCenter, label)

    # ---- the cut (Phase 70)
    def _screen(self, r: QRectF, pt) -> QPointF:
        return QPointF(r.x() + pt[0] * r.width(), r.y() + pt[1] * r.height())

    def _paint_crop(self, p: QPainter, r: QRectF):
        pts = [self._screen(r, q) for q in self.crop_quad]
        shade = QPainterPath()
        shade.addRect(r)
        poly = QPainterPath(pts[0])
        for q in pts[1:]:
            poly.lineTo(q)
        poly.closeSubpath()
        p.setRenderHint(QPainter.Antialiasing)
        p.fillPath(shade.subtracted(poly), QColor(0, 0, 0, 110))   # outside the cut: dimmed
        p.setPen(QPen(QColor(theme.MARK), 2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(poly)
        p.setPen(QPen(QColor(255, 255, 255, 140), 1, Qt.DashLine))    # thirds, like a photo editor's crop
        for t in (1 / 3, 2 / 3):
            a = pts[0] + (pts[1] - pts[0]) * t
            b = pts[3] + (pts[2] - pts[3]) * t
            p.drawLine(a, b)
            a = pts[0] + (pts[3] - pts[0]) * t
            b = pts[1] + (pts[2] - pts[1]) * t
            p.drawLine(a, b)
        p.setPen(QPen(QColor(theme.MARK), 2))
        p.setBrush(QColor(255, 255, 255))
        for q in pts:
            p.drawEllipse(q, self.HANDLE, self.HANDLE)

    def _corner_at(self, pos: QPointF) -> int:
        r = self._rect()
        for i, q in enumerate(self.crop_quad or []):
            s_ = self._screen(r, q)
            if (s_ - pos).manhattanLength() <= self.HANDLE * 2.2:
                return i
        return -1

    def _inside_cut(self, pos: QPointF) -> bool:
        r = self._rect()
        poly = QPainterPath(self._screen(r, self.crop_quad[0]))
        for q in self.crop_quad[1:]:
            poly.lineTo(self._screen(r, q))
        poly.closeSubpath()
        return poly.contains(pos)

    def _page_pt(self, pos: QPointF) -> list:
        r = self._rect()
        return [min(1.0, max(0.0, (pos.x() - r.x()) / r.width())), min(1.0, max(0.0, (pos.y() - r.y()) / r.height()))]

    def set_crop(self, quad: list | None, normal: bool):
        self.crop_normal = normal
        if quad and normal:
            xs, ys = [q[0] for q in quad], [q[1] for q in quad]
            x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
            quad = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        self.crop_quad = [list(q) for q in quad] if quad else None
        self.update()

    def _move_corner(self, i: int, pt: list):
        q = self.crop_quad
        if self.crop_normal:                       # a rectangle: the two neighbours follow
            x, y = pt
            q[i] = [x, y]
            if i == 0:
                q[1][1], q[3][0] = y, x
            elif i == 1:
                q[0][1], q[2][0] = y, x
            elif i == 2:
                q[1][0], q[3][1] = x, y
            else:
                q[2][1], q[0][0] = y, x
        else:
            q[i] = pt

    def mousePressEvent(self, e):
        self.setFocus(Qt.MouseFocusReason)
        r = self._rect()
        if self.cropping and self.crop_quad and not r.isNull() and e.button() == Qt.LeftButton:
            i = self._corner_at(e.position())
            if i >= 0:
                self._grab = ("corner", i)
            elif self._inside_cut(e.position()):
                self._grab = ("all", self._page_pt(e.position()), [list(q) for q in self.crop_quad])
                self.setCursor(Qt.ClosedHandCursor)
            return
        if self.picking and not r.isNull() and e.button() == Qt.LeftButton and r.contains(e.position()):
            self.picking = False
            self.setCursor(Qt.CrossCursor if self.erasing else Qt.ArrowCursor)
            self.picked.emit((e.position().x() - r.x()) / r.width(), (e.position().y() - r.y()) / r.height())
            return
        if self.erasing and not self._rect().isNull() and e.button() == Qt.LeftButton:
            self._pts = [e.position()]
            self.update()
        elif self.zoom > 1.0 and e.button() in (Qt.LeftButton, Qt.MiddleButton):
            self._drag = e.position()                  # move the zoomed page around
            self.setCursor(Qt.ClosedHandCursor)

    def mouseDoubleClickEvent(self, e):
        if not self.erasing and not self.cropping and self.pix:              # double-click: zoom in there / back to the whole page
            self.set_zoom(1.0 if self.zoom > 1.0 else 2.5, e.position())

    def mouseMoveEvent(self, e):
        if self.cropping and self.crop_quad:
            if self._grab is not None:
                pt = self._page_pt(e.position())
                if self._grab[0] == "corner":
                    self._move_corner(self._grab[1], pt)
                else:
                    _k, start, quad = self._grab
                    xs, ys = [q[0] for q in quad], [q[1] for q in quad]
                    dx = min(max(pt[0] - start[0], -min(xs)), 1 - max(xs))   # (the whole cut stays on the page)
                    dy = min(max(pt[1] - start[1], -min(ys)), 1 - max(ys))
                    self.crop_quad = [[x + dx, y + dy] for x, y in quad]
                self.update()
                return
            i = self._corner_at(e.position())
            self.setCursor(Qt.SizeAllCursor if i >= 0 else Qt.OpenHandCursor if self._inside_cut(e.position())
                           else Qt.ArrowCursor)
            if self._drag is None:
                return
        if self._drag is not None:
            self.off += e.position() - self._drag
            self._drag = e.position()
            self.update()
            return
        if self.picking:
            self.setCursor(Qt.PointingHandCursor)
        elif self.erasing:
            self.setCursor(Qt.CrossCursor)
            if self._pts:
                self._pts.append(e.position())
                self.update()
        else:
            self.setCursor(Qt.OpenHandCursor if self.zoom > 1.0 else Qt.ArrowCursor)

    def mouseReleaseEvent(self, _e):
        if self._grab is not None:
            self._grab = None
            self.setCursor(Qt.ArrowCursor)
            self.crop_changed.emit()
            return
        if self._drag is not None:
            self._drag = None
            self.setCursor(Qt.OpenHandCursor if self.zoom > 1.0 else Qt.ArrowCursor)
            return
        if not self._pts:
            return
        r = self._rect()
        pts = [[min(1.0, max(0.0, (q.x() - r.x()) / r.width())), min(1.0, max(0.0, (q.y() - r.y()) / r.height()))]
               for q in self._pts]
        self._pts = []
        self.update()
        self.stroke.emit(pts, self.radius)


class ScanTool(Tool):
    key = "scan"
    OPTION_KEYS = ("dpi", "colour", "depth", "passes", "crop", "split", "upright", "dust", "fmt", "size",
                   "quality", "ocr", "originals", "auto", "folder", "pattern", "area", "duplex", "straighten",
                   "blank")

    def __init__(self, page):
        super().__init__(page)
        self.pages: list[ds.Page] = []
        self.work = tempfile.mkdtemp(prefix="udp_scanwork_")    # scans and PDF pages (deleted when the app closes)
        atexit.register(shutil.rmtree, self.work, True)
        self._token = 0
        self._hist: dict[int, list[dict]] = {}          # Phase 71: page id → its settings before each change
        self._hist_last: dict[int, tuple] = {}
        self._stop = threading.Event()
        self.network: list[escl.Scanner] = []

        # ---- scanning
        self.source = QComboBox()
        self.source.setMinimumWidth(270)
        self.source.setToolTip("Scanner")
        self._fill_sources()
        self.source.currentIndexChanged.connect(self._source_changed)
        self.find_b = QToolButton(icon=theme.icon("lan-pending"))
        self.find_b.setToolTip("Find network scanners")
        self.find_b.clicked.connect(self._find_network)
        self.dpi = QComboBox()
        for label, v in (("150 dpi", 150), ("200 dpi", 200), ("300 dpi (text)", 300),
                         ("600 dpi (small print, photos)", 600), ("1200 dpi (photos to enlarge, stamps)", 1200),
                         ("2400 dpi (film, slides, stamps – a small area)", 2400),
                         ("4800 dpi (35 mm film – very slow)", 4800)):
            self.dpi.addItem(label, v)
        self.dpi.setCurrentIndex(2)
        self.dpi.setToolTip("Resolution")
        self.colour = QComboBox()
        self.colour.setToolTip("Colour mode")
        for label, v in (("Colour", "colour"), ("Grayscale", "gray"), ("Black & white", "bw")):
            self.colour.addItem(label, v)
        self.depth = QComboBox()
        self.depth.addItem("24-bit", 24)
        self.depth.addItem("48-bit (16 per colour)", 48)
        self.depth.setToolTip("Colour depth")
        self.passes = QSpinBox(minimum=1, maximum=4, value=1, prefix="passes ")   # (Phase 95: 4 at most)
        self.passes.setToolTip("Passes")
        self.area = QComboBox()                         # Phase 35 (Phase 60: photo sizes, a size of your own)
        for v, label in scanner.AREA_LABELS.items():
            self.area.addItem(label, v)
        self.area.addItem("Custom size…", "custom")
        self.area.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.area.setMinimumContentsLength(10)
        self.custom_area: tuple | None = None
        self.area.activated.connect(self._area_chosen)
        self.area.setToolTip("Scan area")
        self.duplex = QCheckBox("Both sides")
        self.duplex.setToolTip("Scan both sides")
        self.scan_b = QPushButton(theme.icon("scanner", "ON_ACCENT"), "Scan", objectName="primary")
        self.scan_b.clicked.connect(self.scan)
        # Phase 67: the scanner's settings are the top bar (with Help & tips); every row goes on to a second line
        # on a narrow window instead of making it wider than the screen
        from .flow import flow_of
        self.top_bar = QFrame(objectName="headBar")
        top = flow_of((self.source, self.find_b, self.dpi, self.colour, self.area, self.depth, self.passes,
                       self.duplex), self.top_bar, right=(self.scan_b,))
        top.setContentsMargins(10, 6, 8, 6)

        # ---- adding pages, what happens to new pages, option sets
        add_pic = QPushButton(theme.icon("image-plus"), "Add pictures…")
        add_pic.setToolTip("Add pictures")
        add_pic.clicked.connect(self._add_pictures)
        add_pdf = QPushButton(theme.icon("file-pdf-box"), "Add PDF pages…")
        add_pdf.setToolTip("Add PDF pages")
        add_pdf.clicked.connect(self._add_pdf)
        self.auto_crop = QCheckBox("Cut to the paper")
        self.auto_crop.setChecked(True)
        self.auto_crop.setToolTip("Cut to the paper")
        self.split = QCheckBox("Split photos")
        self.split.setToolTip("Split photos")
        self.upright = QCheckBox("Turn upright")
        self.upright.setToolTip("Turn upright")
        self.dust_new = QCheckBox("Remove dust")
        self.dust_new.setToolTip("Remove dust")
        self.straight_new = QCheckBox("Straighten")
        self.straight_new.setChecked(True)
        self.straight_new.setToolTip("Straighten")
        self.blank_new = QCheckBox("Skip blank pages")
        self.blank_new.setToolTip("Skip blank pages")
        self.opts = QComboBox()
        self.opts.setToolTip("Saved settings")
        self._fill_option_sets()
        self.opts.activated.connect(lambda _i: self._apply_option_set(self.opts.currentData()))
        save_opts = QToolButton(icon=theme.icon("content-save-cog-outline"))
        save_opts.setToolTip("Save these options under a name")
        save_opts.clicked.connect(self._save_option_set)
        del_opts = QToolButton(icon=theme.icon("delete-outline"))
        del_opts.setToolTip("Delete the chosen option set")
        del_opts.clicked.connect(self._delete_option_set)
        row2 = flow_of((add_pic, add_pdf, QLabel("New pages:", objectName="hint"), self.auto_crop,
                        self.straight_new, self.split, self.upright, self.dust_new, self.blank_new),
                       right=(QLabel("Options:", objectName="hint"), self.opts, save_opts, del_opts))

        # ---- the pages (drag to reorder)
        self.list = QListWidget(objectName="pageList")   # (a frame marks the selected pages – Phase 34)
        self.list.setViewMode(QListView.IconMode)
        self.list.setIconSize(THUMB)
        self.list.setGridSize(QSize(THUMB.width() + 22, THUMB.height() + 30))
        self.list.setFlow(QListView.TopToBottom)
        self.list.setWrapping(False)
        self.list.setMovement(QListView.Snap)
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setFixedWidth(THUMB.width() + 44)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)      # (Ctrl / Shift + click: several)
        self.list.currentRowChanged.connect(lambda _r: self._show())
        self.list.model().rowsMoved.connect(self._reordered)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._page_menu)
        QShortcut(QKeySequence.Delete, self.list, activated=self._delete, context=Qt.WidgetShortcut)
        del_b = QToolButton(icon=theme.icon("delete-outline"))
        del_b.setText("Remove")
        del_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        del_b.setToolTip("Remove (Del)")
        del_b.clicked.connect(self._delete)
        clr_b = QToolButton(icon=theme.icon("playlist-remove"))
        clr_b.setToolTip("Start again (all pages out)")
        clr_b.clicked.connect(self._clear)
        # Phase 70: Merge pages (replaces Phase 68's ID card button) – the selected pages joined into one
        self.merge_b = QToolButton(icon=theme.icon("set-merge"))
        self.merge_b.setText("Merge pages")
        self.merge_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.merge_b.setToolTip("Join pages into one")
        self.merge_b.clicked.connect(self._merge_pages)
        self._page_only = [del_b, clr_b]               # (Phase 62: off – and looking off – with no page)
        lb = QHBoxLayout()
        lb.addWidget(del_b)
        lb.addWidget(clr_b)
        lb.addStretch()
        lb2 = QHBoxLayout()                              # (its own line: the page column keeps its width)
        lb2.addWidget(self.merge_b)
        lb2.addStretch()
        left = QVBoxLayout()
        left.addWidget(self.list, 1)
        left.addLayout(lb)
        left.addLayout(lb2)
        leftw = QWidget()
        leftw.setLayout(left)

        # ---- the page
        self.canvas = PageCanvas()
        self.canvas.stroke.connect(self._stroke)
        self._side = PREVIEW_SIDE                      # zoomed in: the page is drawn again with more detail
        self._sharpen = QTimer(self, singleShot=True, interval=300)
        self._sharpen.timeout.connect(self._sharper)
        self.canvas.zoomed.connect(self._sharpen.start)

        # ---- looks, adjustments and changes
        # Phase 70: the looks as a compact two-column list of names (no pictures of the page in every look – they
        # took most of the panel and a lot of work after every change); each name's tooltip says what it does
        self.looks = QListWidget(objectName="looks")
        self.looks.setFlow(QListView.LeftToRight)
        self.looks.setWrapping(True)
        self.looks.setResizeMode(QListView.Adjust)
        self.looks.setUniformItemSizes(True)
        self.looks.setGridSize(QSize(128, 30))
        self.looks.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.looks.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        short = {"auto": "Auto", "restore": "Restore colours"}     # (the full names and what they do: tooltips)
        for key, label in ds.PRESETS:
            it = QListWidgetItem(short.get(key, label))
            it.setData(Qt.UserRole, key)
            it.setToolTip(f"{label} – {ds.PRESET_TIPS[key]}")
            it.setSizeHint(QSize(124, 28))
            self.looks.addItem(it)
        self.looks.setFixedHeight(30 * ((len(ds.PRESETS) + 1) // 2) + 8)
        self.looks.itemClicked.connect(lambda it: self._set_preset(it.data(Qt.UserRole)))
        self.dust = QCheckBox("Remove dust && scratches")
        self.dust.setToolTip("Remove dust & scratches")
        self.dust.toggled.connect(self._adjusted)
        self.neutral = QCheckBox("Neutral colours (remove colour cast)")
        self.neutral.setToolTip("Neutral colours")
        self.neutral.toggled.connect(self._adjusted)
        self.straight = QCheckBox("Straighten (by the lines of text)")
        self.straight.setToolTip("Straighten")
        self.straight.toggled.connect(self._adjusted)
        self.black, self.white, self.mid = QSlider(Qt.Horizontal), QSlider(Qt.Horizontal), QSlider(Qt.Horizontal)
        self.black.setRange(0, 200)
        self.white.setRange(55, 255)
        self.white.setValue(255)
        self.mid.setRange(30, 300)
        self.mid.setValue(100)
        for sl, tip in ((self.black, "Black point"),
                        (self.white, "White point"),
                        (self.mid, "Midtones")):
            sl.setToolTip(tip)
            sl.sliderReleased.connect(self._adjusted)
            sl.valueChanged.connect(lambda _v, s_=sl: None if s_.isSliderDown() else self._adjusted())
        adj = QFormLayout()
        adj.addRow(self.neutral)
        adj.addRow(self.straight)
        adj.addRow(self.dust)
        adj.addRow("Black", self.black)
        adj.addRow("White", self.white)
        adj.addRow("Midtones", self.mid)
        all_b = QPushButton(theme.icon("lock-outline"), "Use this look && settings for all pages")
        all_b.setToolTip("Use on all pages")
        all_b.clicked.connect(self._preset_all)
        rl = QToolButton(icon=theme.icon("rotate-left"))
        rl.setToolTip("Turn left")
        rl.clicked.connect(lambda: self._rotate(-1))
        rr = QToolButton(icon=theme.icon("rotate-right"))
        rr.setToolTip("Turn right")
        rr.clicked.connect(lambda: self._rotate(1))
        self.crop_b = QPushButton(theme.icon("crop-free"), "Cut to the paper")
        self.crop_b.setToolTip("Cut to the paper")
        self.crop_b.clicked.connect(self._crop)
        # Phase 70: while cutting – which kind of cut, what is kept, the whole picture again, cancel
        self.cut_kind = QComboBox()
        self.cut_kind.addItem("Perspective (set straight)", "perspective")
        self.cut_kind.addItem("Normal (plain rectangle)", "normal")
        self.cut_kind.setToolTip("Cut shape")
        self.cut_kind.currentIndexChanged.connect(self._cut_kind_changed)
        self.cut_keep = QComboBox()
        self.cut_keep.addItem("Only the cut part", "cut")
        self.cut_keep.addItem("Keep the page size", "page")
        self.cut_keep.setToolTip("Page size after cutting")
        self.cut_whole = QToolButton(text="Whole picture")
        self.cut_whole.setToolTip("No cut: the whole scan")
        self.cut_whole.clicked.connect(self._cut_whole)
        self.cut_cancel = QToolButton(icon=theme.icon("close"), text="Cancel")   # Phase 71: a clear ✕
        self.cut_cancel.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.cut_cancel.setToolTip("Cancel (Esc)")
        self.cut_cancel.clicked.connect(lambda: self._end_cut(apply=False))
        self.cut_box = QWidget()
        cbl = QVBoxLayout(self.cut_box)
        cbl.setContentsMargins(0, 0, 0, 0)
        cbl.addWidget(self.cut_kind)
        cbl.addWidget(self.cut_keep)
        cbr = QHBoxLayout()
        cbr.addWidget(self.cut_whole)
        cbr.addStretch()
        cbr.addWidget(self.cut_cancel)
        cbl.addLayout(cbr)
        self.cut_box.hide()
        self.canvas.crop_changed.connect(lambda: None)
        QShortcut(QKeySequence(Qt.Key_Escape), self.canvas, activated=lambda: self.canvas.cropping and
                  self._end_cut(apply=False), context=Qt.WidgetShortcut)
        # Phase 71: Ctrl+Z anywhere in Scan & enhance – a cut being made is cancelled, else the page's last change
        # (cut, look, turn, eraser stroke, adjustment) is taken back, else the page list's last change
        QShortcut(QKeySequence.Undo, self, activated=self.undo, context=Qt.WidgetWithChildrenShortcut)
        split_b = QToolButton(icon=theme.icon("image-multiple-outline"))
        split_b.setToolTip("Split photos")
        split_b.clicked.connect(self._split_current)
        self._page_only += [all_b, rl, rr, split_b]
        geo = QHBoxLayout()
        for w in (rl, rr, self.crop_b, split_b):
            geo.addWidget(w)
        geo.addStretch()
        # Phase 70: the Eraser – paints white; the dropper beside it picks the page's own colour to paint with
        # instead; right-click: White / the picked colour / Heal (filled from around – for stains on photos)
        self.erase_b = QPushButton(theme.icon("eraser"), "Eraser")
        self.erase_b.setCheckable(True)
        self.erase_b.setToolTip("Eraser")
        self.erase_b.toggled.connect(self._erase_mode)
        self.erase_b.setContextMenuPolicy(Qt.CustomContextMenu)
        self.erase_b.customContextMenuRequested.connect(self._eraser_menu)
        self.brush_mode = "white"
        self.pick_b = QToolButton(icon=theme.icon("eyedropper"))
        self.pick_b.setToolTip("Pick a colour")
        self.pick_b.clicked.connect(self._start_pick)
        self.swatch = QLabel()
        self.swatch.setFixedSize(18, 18)
        self.picked_bgr: tuple = (255, 255, 255)
        self.canvas.picked.connect(self._picked)
        self.scan_note = ""
        self.last_scan_dpi = 0
        self._brush_look()
        self.size = QSlider(Qt.Horizontal)
        self.size.setRange(2, 60)
        self.size.setValue(15)
        self.size.setToolTip("Brush size")
        self.size.valueChanged.connect(lambda v: setattr(self.canvas, "radius", v / 1000))
        undo = QToolButton(icon=theme.icon("undo"))
        undo.setToolTip("Undo (Ctrl+Z)")
        undo.clicked.connect(self.undo)
        self._page_only += [undo, self.size, self.pick_b]
        er = QHBoxLayout()
        er.addWidget(self.erase_b)
        er.addWidget(self.pick_b)
        er.addWidget(self.swatch)
        er.addWidget(self.size, 1)
        er.addWidget(undo)
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Look</b>"))
        right.addWidget(self.looks)
        right.addWidget(all_b)
        right.addWidget(QLabel("<b>Adjust</b>"))
        right.addLayout(adj)
        right.addWidget(QLabel("<b>Page</b>"))
        right.addLayout(geo)
        right.addWidget(self.cut_box)
        right.addLayout(er)
        right.addStretch(1)
        inner = QWidget()
        inner.setLayout(right)
        rightw = QScrollArea()
        rightw.setWidget(inner)
        rightw.setWidgetResizable(True)
        rightw.setFixedWidth(290)
        rightw.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        split = QSplitter()
        split.addWidget(leftw)
        split.addWidget(self.canvas)
        split.addWidget(rightw)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)

        # ---- saving
        self.fmt = QComboBox()
        for label, v in (("PDF", "pdf"), ("TIFF (multi-page)", "tiff"), ("JPEG – one per page", "jpg"),
                         ("PNG – one per page", "png")):
            self.fmt.addItem(label, v)
        self.fmt.currentIndexChanged.connect(self._fmt_changed)
        self.size_box = QComboBox()
        for label, v in (("As scanned (real size)", "fit"), ("A4", "a4"), ("Letter", "letter")):
            self.size_box.addItem(label, v)
        self.size_box.setToolTip("Page size")
        self.quality = QSpinBox(minimum=40, maximum=100, value=92, prefix="Quality ", suffix=" %")
        self.quality.setToolTip("Picture quality")
        self.ocr = QCheckBox("Searchable (OCR)")
        langs = ", ".join(_lang_names(self.s.ocr_languages or ["eng"]))
        self.ocr.setToolTip(f"Searchable PDF (OCR) · {langs}")
        self.ocr_hint = QLabel("read when you save", objectName="hint")     # (Phase 96: ticking it shows
        self.ocr_hint.setVisible(False)                                       #  nothing else until Save)
        self.ocr.toggled.connect(lambda _on: self._fmt_changed())
        self.originals = QCheckBox("Keep the scanner's files")
        self.originals.setToolTip("Keep the scanner's own files")
        self.auto = QCheckBox("Auto-save each scan")
        self.auto.setToolTip("Auto-save each scan")
        self.folder = QLineEdit(placeholderText="folder")
        self.folder.setText(os.path.join(self.s.download_dir, "Scans"))
        fb = QToolButton(icon=theme.icon("folder-outline"))
        fb.setToolTip("Scan folder")
        fb.clicked.connect(self._pick_folder)
        self.pattern = QLineEdit("Scan {date} {n}")
        self.pattern.setToolTip("File name pattern")
        self.pattern.setMaximumWidth(170)
        self.lock_b = QToolButton(icon=theme.icon("lock-outline"))      # Phase 35
        self.lock_b.setText("Password")
        self.lock_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.lock_b.setCheckable(True)
        self.lock_b.setToolTip("Password")
        self.lock_b.toggled.connect(self._lock_toggled)
        self._pdf_password = ""
        self.print_b = QPushButton(theme.icon("printer-outline"), "Print…")
        self.print_b.setToolTip("Print (Ctrl+P)")
        self.print_b.clicked.connect(self.print_pages)
        self.edit_b = QPushButton(theme.icon("file-document-edit-outline"), "Edit text && pictures…")
        self.edit_b.setToolTip("Open in Edit text & pictures")
        self.edit_b.clicked.connect(self.to_edit)
        self.save_b = QPushButton(theme.icon("content-save-outline", "ON_ACCENT"), "Save…", objectName="primary")
        self.save_b.clicked.connect(self._save)
        bottom = flow_of((self.fmt, self.size_box, self.quality, self.ocr, self.ocr_hint, self.originals, self.lock_b),
                         right=(self.print_b, self.edit_b, self.save_b))
        bottom2 = QHBoxLayout()
        for w in (self.auto, self.folder, fb, self.pattern):
            bottom2.addWidget(w)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay, row=top)
        lay.addWidget(self.top_bar)
        lay.addWidget(self._insert_banner())
        lay.addLayout(row2)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)
        lay.addLayout(bottom2)
        lay.addWidget(self.result)
        self.setAcceptDrops(True)
        from .. import app_keys as ak                 # (Phase 63: changeable in Settings → Help & tips)
        for action, fn in (("scan.zoom_in", lambda: self.canvas.set_zoom(self.canvas.zoom * 1.25)),
                           ("scan.zoom_out", lambda: self.canvas.set_zoom(self.canvas.zoom / 1.25)),
                           ("scan.zoom_fit", self.canvas.fit)):
            ak.bind(self, self.s, action, fn)
        # Phase 96: "searchable" after the fact – a PDF saved without it is made searchable with one click
        self.searchable_b = QPushButton(theme.icon("text-recognition"), "Make it searchable now")
        self.searchable_b.setToolTip("Read the saved PDF's text (OCR)")
        self.searchable_b.clicked.connect(self._searchable_now)
        self.searchable_b.hide()
        self.result.row.insertWidget(1, self.searchable_b)
        self.result.extras.append(self.searchable_b)
        self._last_pdf = ""
        # Phase 96 (the owner: "keep the settings that user has used for the last scan"): opened with them
        self._restore_choices()
        self._remember_t = QTimer(self, singleShot=True, interval=600)
        self._remember_t.timeout.connect(self._remember_choices)
        for box in (self.source, self.dpi, self.colour, self.depth, self.area, self.fmt, self.size_box):
            box.currentIndexChanged.connect(lambda *_a: self._remember_t.start())
        for chk in (self.duplex, self.auto_crop, self.split, self.upright, self.dust_new, self.straight_new,
                    self.blank_new, self.ocr, self.originals, self.auto):
            chk.toggled.connect(lambda *_a: self._remember_t.start())
        for spin in (self.passes, self.quality):
            spin.valueChanged.connect(lambda *_a: self._remember_t.start())
        for ed in (self.folder, self.pattern):
            ed.editingFinished.connect(self._remember_t.start)
        self._source_changed()
        self._enable()

    # ------------------------------------------------------------------ Phase 96: the last scan's choices
    def _remember_choices(self):
        last = {k: v for k, v in self.options().items() if k in self.OPTION_KEYS}
        if last.get("area") == "custom" and self.custom_area:
            last["custom_area"] = list(self.custom_area)
        last["source"] = self.source.currentText() if self.source.currentData() is not None else ""
        if last != (self.s.scan_last or {}):
            self.s.scan_last = last
            config.save(self.s)

    def _restore_choices(self):
        last = dict(self.s.scan_last or {})
        if not last:
            return
        if last.get("area") == "custom":
            ca = last.get("custom_area")
            if isinstance(ca, (list, tuple)) and len(ca) == 2:
                self.custom_area = tuple(float(v) for v in ca)
            else:
                last.pop("area")
        self._apply_option_set(last)
        i = self.source.findText(str(last.get("source") or ""))
        if i >= 0:
            self.source.setCurrentIndex(i)

    def _searchable_now(self):
        path = self._last_pdf
        if not path or not os.path.isfile(path):
            self.searchable_b.hide()
            return
        langs = list(self.s.ocr_languages or ["eng"])
        engine = getattr(self.s, "ocr_engine", "auto")
        self.searchable_b.hide()

        def job():
            tmp = path + ".ocr.pdf"
            res = pdf_jobs.run("ocr_pdf", progress=self.prog, path=path, out=tmp, languages=langs,
                               only_scans=False, engine=engine)
            os.replace(tmp, path)
            return res[1] if isinstance(res, (list, tuple)) and len(res) > 1 else 0

        def text(n):
            self._last_pdf = ""
            return f"{os.path.basename(path)} is searchable now ({n} page(s) read).", [path]
        self.run(job, text, determinate=True, busy="Reading the text…")

    # ------------------------------------------------------------------ where to scan from
    def _fill_sources(self):
        cur = self.source.currentData()
        self.source.blockSignals(True)
        self.source.clear()
        if scanner.available():
            self.source.addItem(theme.icon("monitor-screenshot"), "Windows scan window (WIA)", ("wia", "dialog"))
            self.source.addItem(theme.icon("scanner"), "Glass – no window (WIA)", ("wia", "flatbed"))
            self.source.addItem(theme.icon("tray-full"), "Document feeder (WIA)", ("wia", "feeder"))
        for i, sc in enumerate(self.network):
            if not sc.sources or "Platen" in sc.sources:
                self.source.addItem(theme.icon("lan"), f"{sc.name} – glass (AirScan)", ("escl", i, "Platen"))
            if "Feeder" in sc.sources:
                self.source.addItem(theme.icon("lan"), f"{sc.name} – feeder (AirScan)", ("escl", i, "Feeder"))
        if not self.source.count():
            self.source.addItem("No scanner yet – press the network button to look", None)
        idx = self.source.findData(cur)
        self.source.setCurrentIndex(max(0, idx))
        self.source.blockSignals(False)

    def _source_changed(self, *_a):
        d = self.source.currentData()
        self.scan_b.setEnabled(d is not None)
        glass = d == ("wia", "flatbed")
        self.passes.setEnabled(glass)
        self.depth.setEnabled(bool(d) and d[0] == "wia" and d[1] != "dialog")
        feeder = bool(d) and ((d[0] == "wia" and d[1] == "feeder") or (d[0] == "escl" and d[2] == "Feeder"))
        self.duplex.setEnabled(feeder)
        self.area.setEnabled(bool(d) and d != ("wia", "dialog"))

    def _find_network(self):
        self.find_b.setEnabled(False)
        self.result.busy("Looking for network scanners (AirScan / eSCL)…")

        def look():
            found = escl.discover()
            for sc in found:
                try:
                    escl.capabilities(sc)
                except Exception:  # noqa: BLE001  (listed anyway – capabilities are asked again when scanning)
                    pass
            return found

        def done(found):
            self.find_b.setEnabled(True)
            self.network = found
            self._fill_sources()
            self._source_changed()
            if found:
                self.result.done("Found: " + "; ".join(escl.describe(s) for s in found), [])
            else:
                self.result.done("No network scanner answered. It must be switched on, on the same network, and "
                                 "support AirScan / eSCL (most network scanners since about 2013).", [])

        def failed(msg):
            self.find_b.setEnabled(True)
            self.result.fail(f"Couldn't look for network scanners: {msg}")
        run_in_thread(look, done, failed)

    def scan_size_ok(self, dpi: int, area: str) -> bool:
        """(Phase 60) A very big scan is refused or confirmed first: memory and time grow with the resolution
        squared (a 2400-dpi colour A4 is about 557 megapixels – 1.7 GB in memory)."""
        mp = scanner.megapixels(dpi, area if area != "custom" else "a4", self.custom_area if area == "custom" else None)
        if mp > ds.MAX_PIXELS / 1e6:
            self.result.fail(f"{dpi} dpi on that area would be about {mp:.0f} megapixels – too big to work with. "
                             f"Choose a smaller area (a photo size or Custom size) or a lower resolution.")
            return False
        if mp > ds.BIG_PIXELS / 1e6 and not os.environ.get("UDP_NO_DIALOGS"):
            r = QMessageBox.question(self, "A very big scan", f"{dpi} dpi on this area is about {mp:.0f} megapixels "
                                     f"({mp * 3 / 1000:.1f} GB in memory) – the scan and saving take a while.\n\n"
                                     f"For a photo or a slide, a smaller area (Photo 6×4 in, Custom size) is quicker. "
                                     f"Scan anyway?")
            return r == QMessageBox.Yes
        return True

    def scan(self):
        d = self.source.currentData()
        if not d:
            return
        out = os.path.join(self.work, "scans", uuid.uuid4().hex[:6])
        dpi, colour = self.dpi.currentData(), self.colour.currentData()
        if not (d[0] == "wia" and d[1] == "dialog") and not self.scan_size_ok(dpi, self.area.currentData()):
            return
        info: dict = {}
        self.scan_b.setEnabled(False)
        self._stop = threading.Event()
        stop = self._stop
        if d[0] == "escl":
            sc, source = self.network[d[1]], d[2]
            self.result.busy(f"Scanning on {sc.name}…")
            # black & white: the scanner sends grey, the page is made black & white here (sharper, Phase 34)
            area = self.custom_area if self.area.currentData() == "custom" else \
                scanner.AREAS.get(self.area.currentData())
            duplex = self.duplex.isChecked()
            job = lambda: escl.scan(sc, out, source, dpi, "gray" if colour == "bw" else colour,  # noqa: E731
                                    duplex=duplex, stop=stop, area=area, info=info)
        else:
            mode, depth, passes = d[1], self.depth.currentData(), self.passes.value()
            self.result.busy({"dialog": "Scanning… (the Windows scan window may open behind this one)",
                              "flatbed": f"Scanning the glass{f' {passes} times' if passes > 1 else ''}…",
                              "feeder": "Scanning every sheet in the feeder…"}[mode])
            area, duplex = self.area.currentData(), self.duplex.isChecked()
            custom = self.custom_area
            job = lambda: scanner.scan(out, mode, dpi, "gray" if colour == "bw" else colour,  # noqa: E731
                                       passes=passes, depth=depth, area=area, duplex=duplex, custom=custom,
                                       info=info)

        def done(paths):
            self.scan_b.setEnabled(True)
            if not paths:
                self.result.clear()
                return
            real = int(info.get("dpi") or dpi)
            # Phase 70: every new scan starts as scanned (Original) – choose a look, then lock it for all pages
            self.add_pictures(paths, preset="bw" if colour == "bw" else "original", scanned=True, dpi=real)
            self.last_scan_dpi = real
            if real < dpi:
                self.scan_note = (f"Scanned at {real} dpi – the most this scanner does here (you chose {dpi} dpi).")
            elif real > dpi:
                self.scan_note = f"Scanned at {real} dpi (the scanner's nearest to {dpi} dpi)."
            else:
                self.scan_note = ""

        def failed(msg):
            self.scan_b.setEnabled(True)
            self.result.fail(msg)
        run_in_thread(job, done, failed)

    # ------------------------------------------------------------------ getting pages
    def open_path(self, path: str):
        if path.lower().endswith(".pdf"):
            self._add_pdf(path)
        else:
            self.add_pictures([path])

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.isLocalFile():
                self.open_path(u.toLocalFile())

    def _add_pictures(self):
        from ..config import last_folder, remember_folder
        paths, _ = QFileDialog.getOpenFileNames(self, "Add pictures of pages", last_folder(), PICTURES)
        if paths:
            remember_folder(paths)
            self.add_pictures(paths)

    def add_pictures(self, paths: list[str], preset: str = "original", scanned: bool = False,
                     crop: bool | None = None,
                     dpi: int = 0):
        """New pages. In the background, as chosen: several photos split, the paper found, turned upright, dust
        marked for removal – then they appear (and are auto-saved if that is on)."""
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            return
        crop = self.auto_crop.isChecked() if crop is None else crop
        split, upright, dust = self.split.isChecked() and scanned, self.upright.isChecked(), self.dust_new.isChecked()
        straight, skip_blank = self.straight_new.isChecked(), self.blank_new.isChecked() and scanned
        skipped = []
        langs = [lg for lg in (self.s.ocr_languages or ["eng"]) if lg == "eng"] or ["eng"]
        self.result.busy(f"Preparing {len(paths)} page(s)…")

        def prepare():
            new: list[ds.Page] = []
            for p in paths:
                try:
                    img = ds.original(p)
                except Exception:  # noqa: BLE001  (reported when the page is shown)
                    new.append(ds.Page(src=p, preset=preset, name=os.path.basename(p)))
                    continue
                if skip_blank and ds.is_blank(img):
                    skipped.append(p)
                    continue
                photos = ds.find_photos(img) if split else []
                if len(photos) >= 2:                    # photos: kept as they are (no "clean page" look)
                    new += [ds.Page(src=p, preset="original", quad=q, dust=dust, name=os.path.basename(p))
                            for q in photos]
                    continue
                q = ds.find_paper(img) if crop else None
                new.append(ds.Page(src=p, preset=preset, quad=q, dust=dust, name=os.path.basename(p),
                                   dpi=dpi,                         # (Phase 71: Neutral colours off – Adjust)
                                   straighten=straight))            # (only turned if its text lines lean)
            if upright:
                singles = [pg for pg in new if not pg.quad]
                if singles:
                    try:
                        turns = pdf_jobs.run("upright", timeout=60 + 30 * len(singles),
                                             paths=[pg.src for pg in singles], language=langs[0])
                        for pg, t in zip(singles, turns):
                            pg.rot = int(t) % 4
                    except Exception:  # noqa: BLE001  (no OCR language yet / helper failed: pages stay as they are)
                        pass
            return new

        def got(new):
            self._append(new)
            msg = f"Added {len(new)} page(s)."
            if scanned and len(new) > len(paths):
                msg = f"Scanned {len(paths)} – split into {len(new)} photos."
            elif scanned:
                msg = f"Scanned {len(new)} page(s)."
            if skipped:
                msg += f" {len(skipped)} blank page(s) left out."
            if scanned and getattr(self, "scan_note", ""):
                msg += " " + self.scan_note                # (Phase 60: the resolution the scanner really used)
            if scanned:
                msg += (" Shown as scanned (Original) – choose a look on the right; “Use this look for all pages” "
                        "gives it to every page.")
            self.result.done(msg, [])
            if scanned and self.auto.isChecked() and not self.target:   # (scanning into a document: no files)
                self._autosave(new)

        def failed(msg):
            self.result.fail(msg)
        run_in_thread(prepare, got, failed)

    def _append(self, new: list[ds.Page]):
        if not new:
            return
        first = len(self.pages)
        self.pages += new
        for pg in new:
            it = QListWidgetItem(QIcon(), "")
            it.setData(Qt.UserRole, id(pg))
            self.list.addItem(it)
        self._renumber()
        if self.list.currentRow() < 0:
            self.list.setCurrentRow(first)
        else:
            self._refresh(all_thumbs=True)
        self._enable()
        self._thumbs(new)

    def _add_pdf(self, path: str = ""):
        if not path:
            from ..config import last_folder, remember_folder
            path, _ = QFileDialog.getOpenFileName(self, "Add the pages of a PDF", last_folder(), PDF_FILTER)
            remember_folder(path)
        if not path:
            return
        out = os.path.join(self.work, uuid.uuid4().hex[:8])
        self.result.busy("Making pictures of the pages…")

        def done(paths):
            self.add_pictures(list(paths), preset="original", crop=False)   # (PDF pages are already cut)
        self.run(lambda: pdf_jobs.run("pdf_to_images", path=path, out_dir=out, fmt="png", dpi=200),
                 lambda paths: (done(paths), (f"Adding {len(paths)} page(s) of {os.path.basename(path)}…", []))[1])

    # ------------------------------------------------------------------ the list
    def _current(self) -> ds.Page | None:
        r = self.list.currentRow()
        return self.pages[r] if 0 <= r < len(self.pages) else None

    def _renumber(self):
        for i in range(self.list.count()):
            self.list.item(i).setText(f"Page {i + 1}")

    def _reordered(self, *_a):
        by_id = {id(p): p for p in self.pages}
        self.pages = [by_id[self.list.item(i).data(Qt.UserRole)] for i in range(self.list.count())]
        self._renumber()

    def _delete(self):
        """Take the selected pages out (the page shown, if none is selected)."""
        rows = sorted({self.list.row(i) for i in self.list.selectedItems()} or {self.list.currentRow()})
        rows = [r for r in rows if 0 <= r < len(self.pages)]
        if not rows:
            return
        self.list.blockSignals(True)
        for r in reversed(rows):
            self.pages.pop(r)
            self.list.takeItem(r)
        self.list.blockSignals(False)
        if self.list.count():
            self.list.setCurrentRow(min(rows[0], self.list.count() - 1))
        self._renumber()
        self._enable()
        self._show()
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(f"Took {len(rows)} page(s) out." if self.pages else "All pages taken out.")

    def _page_menu(self, pos):
        it = self.list.itemAt(pos)
        if it is None:
            return
        if not it.isSelected():
            self.list.clearSelection()
            it.setSelected(True)
        self.list.setCurrentItem(it)
        n = len(self.list.selectedItems())
        m = QMenu(self)
        m.addAction(theme.icon("delete-outline"), f"Remove {'this page' if n == 1 else f'{n} pages'}\tDel",
                    self._delete)
        m.addSeparator()
        m.addAction(theme.icon("rotate-left"), "Turn left", lambda: self._rotate(-1))
        m.addAction(theme.icon("rotate-right"), "Turn right", lambda: self._rotate(1))
        m.addAction(theme.icon("crop-free"), self.crop_b.text(), self._crop)
        m.addAction(theme.icon("book-open-page-variant-outline"), "Split into left and right pages (open book)",
                    self._split_book)
        a = m.addAction(theme.icon("set-merge"), f"Merge {'these pages' if n > 1 else 'pages'} into one page…",
                        self._merge_pages)
        a.setEnabled(n >= 2)
        m.addSeparator()
        many = len(self.pages) >= 2
        a = m.addAction(theme.icon("swap-vertical"), "Interleave – backs scanned after turning the stack over",
                        lambda: self._interleave(True))
        a.setEnabled(many)
        a = m.addAction("Interleave – backs in the same order", lambda: self._interleave(False))
        a.setEnabled(many)
        a = m.addAction(theme.icon("sort-reverse-variant"), "Reverse the order of all pages", self._reverse)
        a.setEnabled(many)
        m.addAction(theme.icon("file-hidden"), "Remove blank pages", self._remove_blank)
        a = m.addAction(theme.icon("undo-variant"), "Undo (interleave, reverse, split, blank pages)",
                        self._undo_list)
        a.setEnabled(bool(getattr(self, "_undo_pages", None)))
        m.addSeparator()
        m.addAction(theme.icon("playlist-remove"), "Start again (all pages out)", self._clear)
        m.exec(self.list.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------ whole-list changes (Phase 35)
    def _set_pages(self, pages: list[ds.Page], current: int = 0, msg: str = "", undoable: bool = True):
        if undoable:
            self._undo_pages = list(self.pages)          # (one step back: right-click → Undo)
        self.pages = pages
        live = {id(p) for p in pages + list(getattr(self, "_undo_pages", None) or [])}
        for k in [k for k in self._hist if k not in live]:     # (Phase 71: histories of pages gone)
            self._hist.pop(k, None)
            self._hist_last.pop(k, None)
        self.list.blockSignals(True)
        self.list.clear()
        for pg in pages:
            it = QListWidgetItem(QIcon(), "")
            it.setData(Qt.UserRole, id(pg))
            self.list.addItem(it)
        self.list.blockSignals(False)
        self._renumber()
        if pages:
            self.list.setCurrentRow(max(0, min(current, len(pages) - 1)))
        self._enable()
        self._show()
        self._thumbs(list(pages))
        self.result.prog.hide()                          # (Phase 71: a merge / blank-page search has ended)
        if msg:
            self.result.msg.setStyleSheet("")
            self.result.msg.setText(msg)

    def _merge_pages(self):
        """Phase 70: the selected pages (in their order) joined into one page – a gap between them, optionally on a
        sheet of paper; the pages are replaced by the new one (right-click → Undo brings them back)."""
        rows = sorted(self.list.row(i) for i in self.list.selectedItems())
        rows = [r for r in rows if 0 <= r < len(self.pages)]
        if len(rows) < 2:
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("Select the pages to merge first (Ctrl + click – e.g. the front and the back of "
                                    "a card, each cut with Cut to the paper), then press Merge pages.")
            return
        dlg = MergeDialog(self, len(rows))
        if not dlg.exec():
            return
        side, gap, paper = dlg.values()
        pages = [ds.Page(**self.pages[r].to_dict()) for r in rows]
        out = os.path.join(self.work, f"merged_{uuid.uuid4().hex[:8]}.png")

        def make():
            from .. import page_merge
            img, dpi = page_merge.merge([ds.render(p) for p in pages], [p.dpi for p in pages], side, gap, paper)
            with open(out, "wb") as f:
                f.write(ds.to_png(img))
            return dpi

        def done(dpi):
            new = ds.Page(src=out, preset="original", name=f"{len(rows)} pages merged", dpi=int(dpi))
            keep = [p for i, p in enumerate(self.pages) if i not in set(rows)]
            keep.insert(rows[0], new)
            self._set_pages(keep, rows[0], f"{len(rows)} pages merged into one – right-click → Undo brings them "
                                           "back.")

        self.result.busy("Merging…")
        run_in_thread(make, done, lambda msg: self.result.fail(msg))

    def _interleave(self, backs_reversed: bool):
        """Manual two-sided scanning: fronts first, then the backs – put in the order front, back, front, back."""
        if len(self.pages) < 2:
            return
        self._set_pages(ds.interleave(self.pages, backs_reversed), 0,
                        f"Interleaved {len(self.pages)} pages: front, back, front, back… (wrong order? right-click → "
                        "Undo, then the other Interleave)")

    def _undo_list(self):
        if getattr(self, "_undo_pages", None):
            pages, self._undo_pages = self._undo_pages, None
            self._set_pages(pages, 0, "The page list is back as it was.", undoable=False)

    def _reverse(self):
        self._set_pages(self.pages[::-1], 0, "The order of the pages is reversed.")

    def _split_book(self):
        """An open book on the glass: this page becomes its left and its right page."""
        r = self.list.currentRow()
        pg = self._current()
        if pg is None:
            return
        left, right = ds.halves(pg.quad)
        a = ds.Page(**{**pg.to_dict(), "quad": left, "strokes": []})
        b = ds.Page(**{**pg.to_dict(), "quad": right, "strokes": []})
        self._set_pages(self.pages[:r] + [a, b] + self.pages[r + 1:], r, "Split into the left and the right page.")

    def _remove_blank(self):
        pages = list(self.pages)
        self.result.busy("Looking for blank pages…")

        def find():
            return [i for i, pg in enumerate(pages) if ds.is_blank(ds.render(pg, 1200))]

        def done(blank):
            if not blank:
                self.result.done("No blank pages found.", [])
                return
            keep = [pg for i, pg in enumerate(pages) if i not in set(blank)]
            if not keep:
                self.result.fail("Every page looks blank – nothing was taken out.")
                return
            if pages is self.pages or [id(p) for p in pages] == [id(p) for p in self.pages]:
                self._set_pages(keep, 0, f"Took out {len(blank)} blank page(s): " +
                                ", ".join(str(i + 1) for i in blank) + ".")
            else:
                self.result.done("The pages changed meanwhile – nothing was taken out; try again.", [])
        run_in_thread(find, done, lambda m: self.result.fail(m))

    def _lock_toggled(self, on: bool):
        if not on:
            self._pdf_password = ""
            return
        pw, ok = QInputDialog.getText(self, "Password for the PDF", "Password (needed to open the saved PDFs):",
                                      QLineEdit.Password)
        if ok and pw:
            again, ok2 = QInputDialog.getText(self, "Password for the PDF", "The same password again:",
                                              QLineEdit.Password)
            if ok2 and again == pw:
                self._pdf_password = pw
                return
            QMessageBox.warning(self, "Password", "The two passwords weren't the same – no password set.")
        self.lock_b.blockSignals(True)
        self.lock_b.setChecked(False)
        self.lock_b.blockSignals(False)

    def _pdf_job(self, pages: list[ds.Page], out: str, ocr: bool, password: str = ""):
        """A worker making one PDF of these pages (optionally searchable / with a password); returns out."""
        size, quality = self.size_box.currentData(), self.quality.value()
        langs = list(self.s.ocr_languages or ["eng"])
        self._stop = threading.Event()
        stop = self._stop

        def job():
            ds.save_pdf(pages, out, size, quality, progress=lambda f: self.prog(f * (0.5 if ocr else 1.0)), stop=stop)
            if ocr:
                tmp = out + ".ocr.pdf"
                pdf_jobs.run("ocr_pdf", progress=lambda f: self.prog(0.5 + f / 2), stop=stop, path=out, out=tmp,
                             languages=langs, only_scans=False, engine=getattr(self.s, "ocr_engine", "auto"))
                os.replace(tmp, out)
            if password:
                lock_pdf(out, password)
            return out
        return job

    def print_pages(self):
        """Print the pages as they look here (Ctrl+P) – the usual print window with a preview."""
        if not self.pages:
            return
        pages = [ds.Page(**p.to_dict()) for p in self.pages]
        out = os.path.join(self.work, f"print_{uuid.uuid4().hex[:8]}.pdf")

        def ok(path):
            self.print_b.setEnabled(True)
            self.result.clear()
            from .printing import print_document
            doc = fitz.open(path)
            try:
                n = print_document(self, doc, 0, "Scan")
            finally:
                doc.close()
            if n:
                self.result.done(f"Sent {n} page(s) to the printer.", [])

        def bad(msg):
            self.print_b.setEnabled(True)
            self.result.fail(msg)
        self.print_b.setEnabled(False)
        self.result.busy("Preparing the pages for printing…", True)
        run_in_thread(self._pdf_job(pages, out, False), ok, bad)

    def to_edit(self):
        """Save the pages as a PDF (auto-save folder, name pattern – never overwriting) and open it in Edit."""
        if not self.pages:
            return
        folder = self.folder.text().strip() or os.path.join(self.s.download_dir, "Scans")
        try:
            os.makedirs(folder, exist_ok=True)
            out = ds.next_name(folder, self.pattern.text(), ".pdf")
        except (OSError, ValueError) as e:
            self.result.fail(f"Can't save in {folder}: {e}")
            return
        pages = [ds.Page(**p.to_dict()) for p in self.pages]

        def ok(path):
            self.edit_b.setEnabled(True)
            self.result.done(f"Saved {os.path.basename(path)} – opened in Edit text & pictures.", [path])
            ed = self.pg.show_tool("edit", push=False)        # (Phase 80: opened next to the PDFs open there)
            ed.open_path(path)

        def bad(msg):
            self.edit_b.setEnabled(True)
            self.result.fail(msg)
        self.edit_b.setEnabled(False)
        self.result.busy("Making the PDF…", True)
        run_in_thread(self._pdf_job(pages, out, self.ocr.isChecked()), ok, bad)

    def _clear(self):
        if self.pages and QMessageBox.question(self, "Scan & enhance", "Take all pages out and start again?") \
                != QMessageBox.Yes:
            return
        self.pages = []
        self.list.clear()
        self.result.clear()
        self._enable()
        self._show()

    def _enable(self):
        has = bool(self.pages)
        self.save_b.setEnabled(has)
        self.insert_b.setEnabled(has and bool(self.target))
        if self.target:
            self._banner_text()
        for w in (self.looks, self.crop_b, self.erase_b, self.dust, self.neutral, self.straight, self.black, self.white,
                  self.mid, self.print_b, self.edit_b, *getattr(self, "_page_only", [])):
            w.setEnabled(has)
        if hasattr(self, "id_b"):
            self.id_b.setEnabled(True)                   # (with no page it says how)

    # ------------------------------------------------------------------ changes to a page
    # ---- Phase 71: undo, page by page (Ctrl+Z)
    UNDO_STEPS = 40

    def _remember(self, pg: ds.Page | None, kind: str = ""):
        """Keep the page's settings before a change. Sliders moved in one go (the same kind within a second) are
        one step."""
        if pg is None:
            return
        import copy
        import time as _t
        hist = self._hist.setdefault(id(pg), [])
        now = _t.monotonic()
        last = self._hist_last.get(id(pg))
        if kind and last and last[0] == kind and now - last[1] < 1.0 and hist:
            self._hist_last[id(pg)] = (kind, now)
            return
        hist.append(copy.deepcopy(pg.to_dict()))
        del hist[:-self.UNDO_STEPS]
        self._hist_last[id(pg)] = (kind, now)

    def undo(self):
        """Ctrl+Z: a cut being made → cancelled; else the shown page's last change; else the page list's."""
        if self.canvas.cropping:
            self._end_cut(apply=False)
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("Cut cancelled – the page is as it was.")
            return
        pg = self._current()
        hist = self._hist.get(id(pg)) if pg is not None else None
        if hist:
            old = hist.pop()
            self._hist_last.pop(id(pg), None)
            for k, v in old.items():
                if k not in ("src", "name"):
                    setattr(pg, k, v)
            self._show_adjust(pg)
            self.result.prog.hide()
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("Undone." + ("" if hist else " (This page is back as it came in.)"))
            self._refresh()
            return
        if getattr(self, "_undo_pages", None):
            self._undo_list()
            return
        self.result.msg.setStyleSheet("")
        self.result.msg.setText("Nothing to undo on this page.")

    def _set_preset(self, key: str):
        pg = self._current()
        if pg and pg.preset != key:
            self._remember(pg, "look")
            pg.preset = key
            self._refresh()

    def _adjusted(self, *_a):
        pg = self._current()
        if pg is None or getattr(self, "_loading", False):
            return
        self._remember(pg, "adjust")
        pg.dust = self.dust.isChecked()
        pg.neutral = self.neutral.isChecked()
        pg.straighten = self.straight.isChecked()
        pg.black, pg.white, pg.gamma = self.black.value(), self.white.value(), self.mid.value() / 100
        self._refresh()

    def _show_adjust(self, pg: ds.Page):
        self._loading = True
        try:
            self.dust.setChecked(pg.dust)
            self.neutral.setChecked(pg.neutral)
            self.straight.setChecked(pg.straighten)
            self.black.setValue(pg.black)
            self.white.setValue(pg.white)
            self.mid.setValue(int(round(pg.gamma * 100)))
        finally:
            self._loading = False

    def _preset_all(self):
        pg = self._current()
        if pg:
            for p in self.pages:
                if p is not pg:
                    self._remember(p)
                p.preset, p.dust, p.black, p.white, p.gamma = pg.preset, pg.dust, pg.black, pg.white, pg.gamma
                p.neutral, p.straighten = pg.neutral, pg.straighten
            self._refresh(all_thumbs=True)

    def _rotate(self, d: int):
        pg = self._current()
        if self.canvas.cropping:
            self._end_cut(apply=False)
        if pg:
            self._remember(pg)
            pg.rot = (pg.rot + d) % 4
            pg.quad, pg.strokes = None, []            # (corners and strokes belonged to the old turn)
            self._refresh()

    # ---- Cut to the paper, by hand (Phase 70)
    def _crop(self):
        """First press: the cut is shown on the whole scan (found automatically, or the one there is) with four
        corners to drag; second press: it is applied."""
        pg = self._current()
        if not pg:
            return
        if self.canvas.cropping:
            self._end_cut(apply=True)
            return
        if self.erase_b.isChecked():
            self.erase_b.setChecked(False)
        self._cut_page = pg
        self.canvas.cropping = True
        self.canvas.fit()
        self.cut_kind.blockSignals(True)
        self.cut_kind.setCurrentIndex(max(0, self.cut_kind.findData(pg.cut or "perspective")))
        self.cut_kind.blockSignals(False)
        self.cut_keep.setCurrentIndex(1 if pg.keep_page else 0)
        self.cut_box.show()
        self.crop_b.setText("Apply the cut")
        self.crop_b.setIcon(theme.icon("check"))
        self.canvas.message = "Finding the edges…"
        self._show_uncut(pg)
        if pg.quad:
            self.canvas.set_crop(pg.quad, pg.cut == "normal")
            self.canvas.message = "Drag the corners (or the whole cut) – then press Apply the cut · Esc: cancel"
            return

        def find():
            return ds.find_paper(ds.rotate90(ds.original(pg.src), pg.rot))

        def got(q):
            if not self.canvas.cropping or self._cut_page is not pg:
                return
            found = bool(q)
            q = q or [[0.03, 0.03], [0.97, 0.03], [0.97, 0.97], [0.03, 0.97]]
            self.canvas.set_crop(q, self.cut_kind.currentData() == "normal")
            self.canvas.message = ("Edges found – drag the corners to adjust, then press Apply the cut · Esc: cancel"
                                   if found else "No clear edge was found – drag the corners onto the sheet or card, "
                                                 "then press Apply the cut")
            self.canvas.update()
        run_in_thread(find, got, self.result.fail)

    def _show_uncut(self, pg: ds.Page):
        """While cutting, the whole scan (in its look, not straightened) is shown – the corners belong to it."""
        self._token += 1
        token = self._token
        snap = ds.Page(**{**pg.to_dict(), "quad": None, "strokes": [], "straighten": False})
        side = self._side

        def make():
            return ds.to_png(ds.render(snap, side))

        def show(png):
            if token != self._token or not self.canvas.cropping:
                return
            pm = QPixmap()
            pm.loadFromData(png, "PNG")
            self.canvas.set_pixmap(pm, self.canvas.message)
        run_in_thread(make, show, lambda _m: None)

    def _cut_kind_changed(self, _i=0):
        if self.canvas.cropping and self.canvas.crop_quad:
            self.canvas.set_crop(self.canvas.crop_quad, self.cut_kind.currentData() == "normal")

    def _cut_whole(self):
        pg = getattr(self, "_cut_page", None)
        if pg is not None:
            had = bool(pg.strokes)
            if pg.quad is not None:
                self._remember(pg)
            pg.quad, pg.strokes, pg.keep_page = None, [], False
            self._end_cut(apply=False)
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("No cut – the whole scan." + (" (Its eraser strokes were removed – they belonged "
                                                                   "to the cut page.)" if had else ""))

    def _end_cut(self, apply: bool):
        pg = getattr(self, "_cut_page", None)
        quad = self.canvas.crop_quad
        if apply and pg is not None and quad:
            q = [list(map(float, p)) for p in ds._order(quad).tolist()] if self.cut_kind.currentData() != "normal" \
                else quad
            changed = q != pg.quad or self.cut_kind.currentData() != pg.cut
            keep_changed = (self.cut_keep.currentData() == "page") != pg.keep_page
            if changed or keep_changed:
                self._remember(pg)
            had = bool(pg.strokes) and changed
            pg.quad = [[min(1.0, max(0.0, x)), min(1.0, max(0.0, y))] for x, y in q]
            pg.cut = self.cut_kind.currentData()
            pg.keep_page = self.cut_keep.currentData() == "page"
            if changed:
                pg.strokes = []                          # (strokes were placed on the page as it was cut before)
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("Cut – Ctrl+Z takes it back." + (" Its eraser strokes were removed – they "
                                                                      "belonged to the old cut." if had else ""))
        self.canvas.cropping = False
        self.canvas.crop_quad = None
        self.canvas._grab = None
        self.canvas.message = ""
        self.cut_box.hide()
        self.crop_b.setIcon(theme.icon("crop-free"))
        self._cut_page = None
        self.canvas.fit()
        self._refresh()

    def _split_current(self):
        pg = self._current()
        if not pg:
            return

        def find():
            return ds.find_photos(ds.rotate90(ds.original(pg.src), pg.rot))

        def got(quads):
            if len(quads) < 2:
                self.result.done("Only one photo was found on this page.", [])
                return
            r = self.pages.index(pg)
            parts = [ds.Page(**{**pg.to_dict(), "quad": q, "strokes": []}) for q in quads]
            self.pages[r:r + 1] = parts
            self.list.takeItem(r)
            for i, part in enumerate(parts):
                it = QListWidgetItem(QIcon(), "")
                it.setData(Qt.UserRole, id(part))
                self.list.insertItem(r + i, it)
            self._renumber()
            self.list.setCurrentRow(r)
            self._thumbs(parts)
            self.result.done(f"Split into {len(parts)} photos.", [])
        run_in_thread(find, got, self.result.fail)

    def _erase_mode(self, on: bool):
        if on and self.canvas.cropping:
            self._end_cut(apply=False)
        self.canvas.erasing = on
        self.canvas.message = ({"white": "Paint over what should be white", "colour": "Paint with the picked colour",
                                "heal": "Paint over the stain – it is filled from around it"}.get(self.brush_mode, "")
                               if on else "")
        self.canvas.update()

    def _eraser_menu(self, pos):
        """Right-click on the Eraser: what it paints with."""
        m = QMenu(self)
        for key, text in (("white", "White"), ("colour", "The colour picked with the dropper"),
                          ("heal", "Heal – fill from what is around it (stains on photos, shaded paper)")):
            a = m.addAction(text, lambda k=key: self._set_brush(k))
            a.setCheckable(True)
            a.setChecked(self.brush_mode == key)
        m.exec(self.erase_b.mapToGlobal(pos))

    def _set_brush(self, mode: str):
        self.brush_mode = mode
        self._brush_look()
        if not self.erase_b.isChecked():
            self.erase_b.setChecked(True)
        else:
            self._erase_mode(True)

    def _stroke(self, pts, r):
        pg = self._current()
        if pg:
            mode = self.brush_mode
            st = {"pts": pts, "r": r, "mode": mode}
            if mode == "colour":
                st["colour"] = list(self.picked_bgr)
            self._remember(pg)
            pg.strokes.append(st)
            self._refresh()

    # ---- the retouch brush's colour (Phase 60)
    def _brush_look(self, *_a):
        mode = self.brush_mode
        b, g, r = self.picked_bgr
        col = {"white": QColor(255, 255, 255, 220), "colour": QColor(r, g, b, 230)}.get(mode, QColor(255, 235, 120,
                                                                                                    150))
        self.canvas.brush_colour = col
        self.swatch.setStyleSheet(f"background: rgb({r},{g},{b}); border: 1px solid #888;"
                                  if mode == "colour" else "border: 1px dashed #888;")
        self.swatch.setToolTip(f"Picked colour: #{r:02x}{g:02x}{b:02x}" if mode == "colour" else "")

    def _start_pick(self):
        if self.canvas.pix is None:
            return
        self.canvas.picking = True
        self.canvas.setCursor(Qt.PointingHandCursor)
        self.canvas.message = "Click the colour to use"
        self.canvas.update()

    def _picked(self, x: float, y: float):
        img = self.canvas.pix.toImage() if self.canvas.pix is not None else None
        if img is None or img.isNull():
            return
        px, py = int(min(img.width() - 1, max(0, x * img.width()))), int(min(img.height() - 1, max(0, y * img.height())))
        rs, gs, bs, n = 0, 0, 0, 0                     # (a few pixels round the spot: not one grain of the paper)
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                qx, qy = px + dx, py + dy
                if 0 <= qx < img.width() and 0 <= qy < img.height():
                    c = img.pixelColor(qx, qy)
                    rs, gs, bs, n = rs + c.red(), gs + c.green(), bs + c.blue(), n + 1
        self.picked_bgr = (round(bs / n), round(gs / n), round(rs / n))
        self.brush_mode = "colour"
        self._brush_look()
        if not self.erase_b.isChecked():
            self.erase_b.setChecked(True)
        self.canvas.message = "Paint with the picked colour"
        self.canvas.update()

    def _area_chosen(self, _i=0):
        if self.area.currentData() != "custom":
            return
        cur = self.custom_area or (100.0, 150.0)
        text, ok = QInputDialog.getText(self, "Custom scan area", "Width × height in millimetres, from the scanner's "
                                        "corner (e.g. 36x24 for a 35 mm slide):", text=f"{cur[0]:g}x{cur[1]:g}")
        try:
            w, h = (float(x) for x in text.lower().replace("×", "x").replace(" ", "").split("x"))
        except (ValueError, TypeError):
            ok = False
        if not ok or not (5 <= w <= 432 and 5 <= h <= 600):
            if self.custom_area is None:
                self.area.setCurrentIndex(0)
            return
        self.custom_area = (w, h)
        self.area.setItemText(self.area.currentIndex(), f"Custom {w:g} × {h:g} mm")

    def _undo_stroke(self):
        """(Kept for old callers: the last eraser stroke – Phase 71's undo() takes back any change.)"""
        self.undo()

    # ------------------------------------------------------------------ pictures (background threads)
    def _show(self):
        if self.canvas.cropping:                       # (another page chosen while cutting: that cut is left)
            self.canvas.cropping = False
            self.canvas.crop_quad = None
            self.cut_box.hide()
            self.crop_b.setIcon(theme.icon("crop-free"))
            self._cut_page = None
        self.canvas.fit()                              # another page: shown whole again
        self._side = PREVIEW_SIDE
        self._refresh(page_only=True)

    def _sharper(self):
        """Zoomed in past the preview's detail: draw the page again bigger (up to 4,500 pixels)."""
        need = self.canvas.pixels_needed()
        if need > self._side * 1.15 and self._side < MAX_PREVIEW:
            self._side = min(MAX_PREVIEW, int(need * 1.1))
            self._refresh(page_only=True)

    def _refresh(self, all_thumbs: bool = False, page_only: bool = False):
        pg = self._current()
        self._token += 1
        token = self._token
        if pg is None:
            self.canvas.set_pixmap(None, "Scan a page, or add pictures or a PDF")
            self._nothing_shown()
            return
        self._show_adjust(pg)
        if self.canvas.cropping:
            self._show_uncut(pg)
            return
        self.crop_b.setText("Change the cut" if pg.quad else "Cut to the paper")
        for i in range(self.looks.count()):
            it = self.looks.item(i)
            it.setSelected(it.data(Qt.UserRole) == pg.preset)
        self.canvas.set_pixmap(self.canvas.pix, "Working…")
        snap = ds.Page(**pg.to_dict())
        side = self._side

        def make():
            return ds.to_png(ds.render(snap, side))

        def show(png):
            if token != self._token:
                return
            pm = QPixmap()
            pm.loadFromData(png, "PNG")
            self.canvas.set_pixmap(pm, "")

        def fail(msg):
            if token == self._token:
                self.canvas.set_pixmap(None, f"This picture can't be opened: {msg[:120]}")
        run_in_thread(make, show, fail)
        if not page_only:
            self._thumbs([pg] if not all_thumbs else list(self.pages))

    def _nothing_shown(self):
        """Phase 62: no page left – nothing of the last one stays behind: the look chosen, the adjustments (back
        to their defaults), the brush and the eyedropper (Phase 70: and a cut being made)."""
        if self.canvas.cropping:
            self.canvas.cropping = False
            self.canvas.crop_quad = None
            self.cut_box.hide()
            self.crop_b.setIcon(theme.icon("crop-free"))
        for i in range(self.looks.count()):
            it = self.looks.item(i)
            it.setIcon(QIcon())
            it.setSelected(False)
        self.looks.clearSelection()
        self._show_adjust(ds.Page(src=""))
        self.crop_b.setText("Cut to the paper")
        if self.erase_b.isChecked():
            self.erase_b.setChecked(False)
        self.canvas.picking = False
        self.canvas.unsetCursor()
        self.canvas.set_pixmap(None, "Scan a page, or add pictures or a PDF")   # (the brush going off cleared it)

    def _thumbs(self, pages: list[ds.Page]):
        snaps = [(id(p), ds.Page(**p.to_dict())) for p in pages]

        def make():
            out = {}
            for key, snap in snaps:
                try:
                    out[key] = ds.to_png(ds.render(snap, 260))
                except Exception:  # noqa: BLE001
                    out[key] = b""
            return out

        def show(pngs):
            for i in range(self.list.count()):
                it = self.list.item(i)
                png = pngs.get(it.data(Qt.UserRole))
                if png:
                    pm = QPixmap()
                    pm.loadFromData(png, "PNG")
                    it.setIcon(_icon(pm))
        run_in_thread(make, show, lambda _m: None)

    # ------------------------------------------------------------------ saving
    def _fmt_changed(self, *_a):
        pdf = self.fmt.currentData() == "pdf"
        self.size_box.setEnabled(pdf)
        self.ocr.setEnabled(pdf)
        if hasattr(self, "ocr_hint"):
            self.ocr_hint.setVisible(pdf and self.ocr.isChecked())
        self.quality.setEnabled(self.fmt.currentData() in ("pdf", "jpg"))

    def _pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Auto-save scans in", self.folder.text())
        if d:
            self.folder.setText(d)

    _EXT = {"pdf": ".pdf", "tiff": ".tif", "jpg": "", "png": ""}

    def _save(self):
        if not self.pages:
            return
        fmt = self.fmt.currentData()
        first = self.pages[0].src
        start_dir = os.path.dirname(first) if not first.startswith(self.work) else self.s.download_dir
        if fmt in ("pdf", "tiff"):
            filt = PDF_FILTER if fmt == "pdf" else "TIFF (*.tif *.tiff)"
            out, _ = QFileDialog.getSaveFileName(self, "Save", os.path.join(start_dir, "Scan" + self._EXT[fmt]), filt)
            if not out:
                return
            if not out.lower().endswith((".pdf",) if fmt == "pdf" else (".tif", ".tiff")):
                out += self._EXT[fmt]
        else:
            out = QFileDialog.getExistingDirectory(self, "Save the pictures in", start_dir)
            if not out:
                return
        self._write([ds.Page(**p.to_dict()) for p in self.pages], fmt, out, button=self.save_b)

    def _autosave(self, new: list[ds.Page]):
        folder = self.folder.text().strip() or os.path.join(self.s.download_dir, "Scans")
        fmt = self.fmt.currentData()
        try:
            os.makedirs(folder, exist_ok=True)
            target = ds.next_name(folder, self.pattern.text(), self._EXT[fmt] or "") if fmt in ("pdf", "tiff") \
                else folder
        except (OSError, ValueError) as e:
            self.result.fail(f"Auto-save: {e}")
            return
        self._write([ds.Page(**p.to_dict()) for p in new], fmt, target, base=os.path.basename(
            ds.next_name(folder, self.pattern.text(), "")) if fmt in ("jpg", "png") else "")

    def _write(self, pages: list[ds.Page], fmt: str, out: str, button=None, base: str = ""):
        size, quality, ocr = self.size_box.currentData(), self.quality.value(), self.ocr.isChecked() and fmt == "pdf"
        keep = self.originals.isChecked()
        password = self._pdf_password if self.lock_b.isChecked() else ""
        langs = list(self.s.ocr_languages or ["eng"])
        work = self.work
        self._stop = threading.Event()
        stop = self._stop

        def job():
            share = 0.5 if ocr else 1.0
            prog = lambda f: self.prog(f * share)                       # noqa: E731
            if fmt == "pdf":
                ds.save_pdf(pages, out, size, quality, progress=prog, stop=stop)
                outs = [out]
            elif fmt == "tiff":
                outs = [ds.save_tiff(pages, out, progress=prog, stop=stop)]
            else:
                outs = ds.save_images(pages, out, base or "Scan", fmt, quality, progress=prog, stop=stop)
            n = 0
            if ocr:
                tmp = out + ".ocr.pdf"
                res = pdf_jobs.run("ocr_pdf", progress=lambda f: self.prog(0.5 + f / 2), stop=stop, path=out,
                                   out=tmp, languages=langs, only_scans=False,
                                   engine=getattr(self.s, "ocr_engine", "auto"))   # (Phase 75)
                os.replace(tmp, out)
                n = res[1] if isinstance(res, (list, tuple)) and len(res) > 1 else 0
            if fmt == "pdf" and password:                   # Phase 35: the PDF locked with your password
                lock_pdf(out, password)
            kept = 0
            if keep:                                    # the scanner's own files, untouched
                srcs = list(dict.fromkeys(p.src for p in pages if p.src.startswith(work)))
                if srcs:
                    dest = (os.path.splitext(out)[0] if fmt in ("pdf", "tiff") else out.rstrip("/\\")) + \
                        " – scanner files"
                    os.makedirs(dest, exist_ok=True)
                    for s_ in srcs:
                        shutil.copy2(s_, os.path.join(dest, os.path.basename(s_)))
                        kept += 1
            return outs, n, kept

        def text(res):
            outs, n, kept = res
            what = os.path.basename(outs[0]) if len(outs) == 1 else f"{len(outs)} pictures"
            self._last_pdf = outs[0] if fmt == "pdf" and not ocr else ""
            QTimer.singleShot(0, lambda: self.searchable_b.setVisible(bool(self._last_pdf)))
            return (f"Saved {what} – {len(pages)} page(s)" + (f", searchable ({n} page(s) read)" if ocr else "") +
                    (f"; {kept} scanner file(s) kept" if kept else "") + ".", outs[:1])
        self.run(job, text, button, determinate=True, busy="Saving…")

    # ------------------------------------------------------------------ scanning into an open document (Phase 34)
    def _insert_banner(self) -> QFrame:
        self.target: dict | None = None
        self.banner = QFrame(objectName="card")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(10, 6, 10, 6)
        ic = QLabel()
        theme.icon_pixmap(ic, "file-document-edit-outline", theme.ACCENT, size=22)
        bl.addWidget(ic)
        self.banner_l = QLabel("", wordWrap=True)
        bl.addWidget(self.banner_l, 1)
        self.insert_b = QPushButton(theme.icon("file-plus-outline", "ON_ACCENT"), "Insert", objectName="primary")
        self.insert_b.clicked.connect(self._insert_now)
        cancel = QPushButton("Cancel")
        cancel.setToolTip("Cancel")
        cancel.clicked.connect(lambda: self._end_insert(None))
        bl.addWidget(self.insert_b)
        bl.addWidget(cancel)
        self.banner.hide()
        return self.banner

    def start_insert(self, name: str, at: int, done, cancel, replace: list[int] | None = None):
        """Scan for a document open in Edit: the Insert button hands the pages over as a PDF – `done(path)` –
        instead of saving a file; `cancel()` goes back without them."""
        self.target = {"name": name, "at": at, "done": done, "cancel": cancel, "replace": list(replace or [])}
        self.banner.show()
        self._enable()
        self._banner_text()

    def _banner_text(self):
        t = self.target
        if not t:
            return
        n = len(self.pages)
        if t["replace"]:
            from .page_panel import _ranges
            where = f"replacing page{'s' if len(t['replace']) > 1 else ''} {_ranges(t['replace'], ', ')}"
        else:
            where = f"after page {t['at']}" if t["at"] else "at the start"
        self.banner_l.setText(f"<b>Scanning into {t['name']}</b> – the pages go in {where}. Scan (or add pictures), "
                              "clean them up, then press Insert." + (f" <br>{n} page(s) ready." if n else ""))
        self.insert_b.setText(f"Insert {n} page(s)" if n else "Insert")

    def _end_insert(self, path: str | None):
        t, self.target = self.target, None
        self.banner.hide()
        self._enable()
        if t:
            if path:
                t["done"](path)
            else:
                t["cancel"]()

    def _insert_now(self):
        if not (self.pages and self.target):
            return
        pages = [ds.Page(**p.to_dict()) for p in self.pages]
        out = os.path.join(self.work, f"insert_{uuid.uuid4().hex[:8]}.pdf")
        job = self._pdf_job(pages, out, self.ocr.isChecked())          # (searchable scans in the document too)

        def ok(path):
            self.insert_b.setEnabled(True)
            self.result.clear()
            self.pages = []                             # they are in the document now
            self.list.clear()
            self._show()
            self._end_insert(path)

        def bad(msg):
            self.insert_b.setEnabled(True)
            self.result.fail(msg)
        self.insert_b.setEnabled(False)
        self.result.busy("Preparing the pages…", True)
        run_in_thread(job, ok, bad)

    # ------------------------------------------------------------------ option sets
    def options(self) -> dict:
        return {"dpi": self.dpi.currentData(), "colour": self.colour.currentData(), "depth": self.depth.currentData(),
                "passes": self.passes.value(), "crop": self.auto_crop.isChecked(), "split": self.split.isChecked(),
                "upright": self.upright.isChecked(), "dust": self.dust_new.isChecked(), "fmt": self.fmt.currentData(),
                "size": self.size_box.currentData(), "quality": self.quality.value(), "ocr": self.ocr.isChecked(),
                "originals": self.originals.isChecked(), "auto": self.auto.isChecked(),
                "folder": self.folder.text(), "pattern": self.pattern.text(), "area": self.area.currentData(),
                "duplex": self.duplex.isChecked(), "straighten": self.straight_new.isChecked(),
                "blank": self.blank_new.isChecked()}

    def _apply_option_set(self, opts):
        if not isinstance(opts, dict):
            return
        for box, key in ((self.dpi, "dpi"), (self.colour, "colour"), (self.depth, "depth"), (self.fmt, "fmt"),
                         (self.size_box, "size"), (self.area, "area")):
            i = box.findData(opts.get(key))
            if i >= 0:
                box.setCurrentIndex(i)
        for chk, key in ((self.auto_crop, "crop"), (self.split, "split"), (self.upright, "upright"),
                         (self.dust_new, "dust"), (self.ocr, "ocr"), (self.originals, "originals"),
                         (self.auto, "auto"), (self.duplex, "duplex"), (self.straight_new, "straighten"),
                         (self.blank_new, "blank")):
            chk.setChecked(bool(opts.get(key, chk.isChecked())))
        self.passes.setValue(int(opts.get("passes", 1) or 1))
        self.quality.setValue(int(opts.get("quality", 85) or 85))
        self.folder.setText(str(opts.get("folder") or self.folder.text())[:500])
        self.pattern.setText(str(opts.get("pattern") or self.pattern.text())[:120])

    def _fill_option_sets(self):
        self.opts.blockSignals(True)
        self.opts.clear()
        self.opts.addItem("(choose)", None)
        for name, opts in sorted((self.s.scan_presets or {}).items()):
            if isinstance(opts, dict):
                self.opts.addItem(name, opts)
        self.opts.blockSignals(False)

    def _save_option_set(self):
        name, ok = QInputDialog.getText(self, "Save options", "Name for these options (e.g. Photos 600 dpi):")
        name = (name or "").strip()[:40]
        if not ok or not name:
            return
        presets = dict(self.s.scan_presets or {})
        presets[name] = {k: v for k, v in self.options().items() if k in self.OPTION_KEYS}
        self.s.scan_presets = presets
        config.save(self.s)
        self._fill_option_sets()
        self.opts.setCurrentIndex(self.opts.findText(name))

    def _delete_option_set(self):
        name = self.opts.currentText()
        if self.opts.currentData() is None:
            return
        presets = dict(self.s.scan_presets or {})
        presets.pop(name, None)
        self.s.scan_presets = presets
        config.save(self.s)
        self._fill_option_sets()

    def cleanup(self):
        shutil.rmtree(self.work, ignore_errors=True)


class MergeDialog(QDialog):
    """Phase 70: how the selected pages are joined."""

    def __init__(self, parent, n: int):
        super().__init__(parent)
        from .. import page_merge
        self.setWindowTitle("Merge pages")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"The {n} selected pages become one page, in their order (each keeps its real size).",
                             wordWrap=True, objectName="hint"))
        form = QFormLayout()
        self.side = QComboBox()
        self.side.addItem("One under the other", False)
        self.side.addItem("Side by side", True)
        self.gap = QDoubleSpinBox(minimum=0, maximum=50, decimals=1, singleStep=1, value=5.0, suffix=" mm")
        self.gap.setToolTip("The white space between the pages")
        self.paper = QComboBox()
        for key, label in page_merge.PAPER_NAMES.items():
            self.paper.addItem(label, key)
        self.paper.setToolTip("Sheet")
        form.addRow("Arrange", self.side)
        form.addRow("Gap", self.gap)
        form.addRow("Background", self.paper)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Merge")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def values(self) -> tuple[bool, float, str]:
        return bool(self.side.currentData()), float(self.gap.value()), self.paper.currentData()
