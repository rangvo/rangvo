"""Images page: batch convert / resize / edit / watermark images with a live preview."""
from __future__ import annotations

import os
import threading
import time
from dataclasses import replace

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QMessageBox, QProgressBar, QPushButton, QSlider, QSpinBox, QSplitter,
                               QStackedWidget, QTabBar, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from ..config import Settings
from ..images import INPUT_EXTS, LIMITED, OUTPUTS, POSITIONS, ImageBatch, ImageOptions, preview, run_batch
from ..utils import human_size
from .empty_note import EmptyNote
from .steps import Stepwise
from . import pathlist, ready, theme
from .bridge import run_in_thread

# Phase 31: each file in the list shows how its conversion went, live
MODES = ("convert", "enhance")                  # Phase 113: Images → Convert | Enhance
_STATES = {"waiting": ("clock-outline", "MUTED", "Waiting"), "working": ("progress-clock", "ACCENT", "Converting…"),
           "ok": ("check-circle", "OK", "Converted"), "failed": ("close-circle", "ERR", "Failed"),
           "skipped": ("minus-circle-outline", "MUTED", "Not converted (stopped)")}


def _left(seconds: float) -> str:
    if seconds < 60:
        return "less than a minute left"
    if seconds < 3600:
        return f"about {round(seconds / 60)} min left"
    return f"about {seconds / 3600:.1f} h left"


class ImageList(pathlist.ListUndo, QListWidget):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        pathlist.setup(self)
        self.undo_init()
        self.locked = False                      # while converting, the list can't be changed

    def keyPressEvent(self, e):
        if self.undo_key(e):                                                  # (Phase 95: Ctrl+Z / Ctrl+Y)
            return
        if e.key() == Qt.Key_Delete and not getattr(self, "locked", False):     # Delete takes files off the list
            for it in self.selectedItems():
                self.takeItem(self.row(it))
            return
        super().keyPressEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        if self.locked:
            return
        self.add_paths([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def add_paths(self, paths):
        have = set(self.files())
        for p in paths:
            if os.path.isdir(p):
                for dp, _d, fs in os.walk(p):
                    self.add_paths([os.path.join(dp, f) for f in fs])
                continue
            if os.path.splitext(p)[1].lower() in INPUT_EXTS and p not in have:
                self.addItem(pathlist.make_item(p))
                have.add(p)

    def files(self):
        return [self.item(i).text() for i in range(self.count())]


class ImagesPage(QWidget, Stepwise):
    not_here = Signal(list, str)                # 30 Dec 2026: dropped files that are no pictures

    def __init__(self, settings: Settings, parent=None, in_steps: bool = False):
        super().__init__(parent)
        self.start_making(self._make(settings), in_steps)

    def _make(self, settings: Settings):
        """Phase 141: in small steps (`steps.py`), so the window answers in between."""
        self.s = settings
        self._stop: threading.Event | None = None
        self._batch: ImageBatch | None = None

        # ---- files
        self.list = ImageList()
        self.list.currentItemChanged.connect(lambda *_: self._schedule_preview())
        self.list.itemDoubleClicked.connect(self._open_result)
        b_add = QPushButton(theme.icon("plus"), "Add images")
        b_add.clicked.connect(self._add_files)
        b_dir = QPushButton(theme.icon("folder-plus-outline"), "Add folder")
        b_dir.clicked.connect(self._add_folder)
        b_rm = QPushButton(theme.icon("minus"), "Remove")
        b_rm.clicked.connect(lambda: [self.list.takeItem(self.list.row(i)) for i in self.list.selectedItems()])
        b_rm.setToolTip("Remove")
        b_clr = QPushButton("Clear")
        b_clr.clicked.connect(self.list.clear)
        # Phase 88 – the "not available yet" rule: dimmed until it can work, and hovering says what is needed
        ready.needs(b_rm, lambda: bool(self.list.selectedItems()), "Select a picture in the list first")
        ready.needs(b_clr, lambda: self.list.count() > 0, "The list is empty")
        row = QHBoxLayout()
        self._list_btns = (b_add, b_dir, b_rm, b_clr)
        for b in self._list_btns:
            row.addWidget(b)
        row.addStretch()
        left = QFrame(objectName="card")
        ll = QVBoxLayout(left)
        what = QLabel("Images  (drag files or folders here)")   # (Phase 138: the long line made the page too wide)
        what.setToolTip("JPG, PNG, HEIC, WebP, RAW, PSD, PDF …")
        ll.addWidget(what)
        ll.addWidget(self.list, 1)
        self.empty_note = EmptyNote(self.list, "image-outline", "No images yet – drop some here", "Add images…", b_add.click)
        ll.addLayout(row)

        yield
        # ---- options
        tabs = QTabWidget()
        self.tabs = tabs                                    # (Phase 87: Find anything opens a tab)
        tabs.addTab(self._tab_format(), "Format && size")
        tabs.addTab(self._tab_edit(), "Edit")
        yield
        tabs.addTab(self._tab_watermark(), "Watermark")
        tabs.addTab(self._tab_output(), "Output")
        self.preview = QLabel("Select an image to see the result", objectName="hint")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setProperty("room", True)              # (Phase 141: pure grey around a picture)
        self.preview.setMinimumSize(320, 130)                 # (Phase 138: 220 – too high for a 768 screen)
        right = QFrame(objectName="card")
        rl = QVBoxLayout(right)
        rl.addWidget(tabs)
        self.preview_btn = QToolButton(text="Preview (result)")
        self.preview_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.preview_btn.setCheckable(True)
        self.preview_btn.setChecked(settings.images_preview)
        self.preview_btn.setIcon(theme.icon("eye-outline" if settings.images_preview else "eye-off-outline"))
        self.preview_btn.setToolTip("Preview")
        self.preview_btn.toggled.connect(self._preview_toggled)
        rl.addWidget(self.preview_btn, 0, Qt.AlignLeft)
        rl.addWidget(self.preview, 1)
        # 30 Dec 2026: the crop frame on the picture – the one of the PDF editor, made when a crop is chosen
        self.crop_area = QWidget()
        self.crop_area.setProperty("room", True)
        self.crop_area.setMinimumSize(320, 130)
        self.crop_lay = QVBoxLayout(self.crop_area)
        self.crop_lay.setContentsMargins(0, 0, 0, 0)
        self.crop_area.hide()
        rl.addWidget(self.crop_area, 1)
        self.crop_canvas = None
        self._frames: dict[str, tuple] = {}                 # path -> (shape, (left, top, right, bottom) 0 to 1)
        self.preview.setVisible(settings.images_preview)
        self._preview_token = 0
        self._preview_path = ""

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([430, 620])

        yield
        # ---- run
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)                 # (Phase 141: no "0%" while nothing is converted)
        self.status = QLabel("", objectName="hint")
        self.stop_btn = QPushButton(theme.icon("stop"), "Stop")
        self.stop_btn.clicked.connect(lambda: self._stop and self._stop.set())
        self.stop_btn.setEnabled(False)
        self.open_btn = QPushButton(theme.icon("folder-open-outline"), "Open output folder")
        self.open_btn.clicked.connect(self._open_out)
        self.start_btn = QPushButton(theme.icon("play", "ON_ACCENT"), "Convert all", objectName="primary")
        self.start_btn.clicked.connect(self._start)
        ready.needs(self.start_btn, lambda: self.list.count() > 0, "Add pictures first")
        ready.needs(self.open_btn, lambda: bool(self.out.text().strip()) or any(
            os.path.exists(p) for p in (self._batch.outputs if self._batch else [])),
            "Nothing converted yet")
        run = QHBoxLayout()
        run.addWidget(self.progress, 1)
        run.addWidget(self.status)
        run.addWidget(self.open_btn)
        run.addWidget(self.stop_btn)
        run.addWidget(self.start_btn)

        # Phase 113: Convert | Enhance at the top – Convert is the page as it was; Enhance (the photo enhancer) is made
        # the first time it is shown (its engine loads nothing until then)
        self.convert_w = QWidget()
        cl = QVBoxLayout(self.convert_w)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addWidget(split, 1)
        cl.addLayout(run)
        self.enhance_w = None
        self.stack = QStackedWidget()
        self.stack.addWidget(self.convert_w)
        # the switch looks and sits like the Video page's tabs: beside the page's name in the window's title line
        # (MainWindow.page moves it there – no extra row, so the page still fits 768 px); alone, on its own row
        self.mode_bar = QTabBar(objectName="headTabs")
        self.mode_bar.setDrawBase(False)
        self.mode_bar.setExpanding(False)
        self.mode_bar.addTab(theme.icon("image-edit-outline"), "Convert")
        self.mode_bar.addTab(theme.icon("auto-fix"), "Enhance")
        self.mode_bar.setTabToolTip(0, "Convert many pictures")
        self.mode_bar.setTabToolTip(1, "Enhance one photo")
        self.mode_bar.currentChanged.connect(lambda i: self.show_mode(MODES[i]))
        self.mode_top = QWidget()
        top = QHBoxLayout(self.mode_top)
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.mode_bar)
        top.addStretch()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.mode_top)
        lay.addWidget(self.stack, 1)

        self._ptimer = QTimer(self, singleShot=True, interval=350)
        self._ptimer.timeout.connect(self._render_preview)
        self._poll = QTimer(self, interval=300)
        self._poll.timeout.connect(self._tick)
        m = self.list.model()
        m.rowsRemoved.connect(self._schedule_preview)
        m.modelReset.connect(self._schedule_preview)
        self._exists_timer = QTimer(self, interval=2500)      # files deleted in Explorer leave the list
        self._exists_timer.timeout.connect(self._check_files)
        self._exists_timer.start()

    # ---------------------------------------------------------------- Convert | Enhance (Phase 113)
    def show_mode(self, key: str):
        if key == "enhance":
            if self.enhance_w is None:
                from .photo_enhance_page import PhotoEnhancePage
                self.enhance_w = PhotoEnhancePage(self.s)
                self.stack.addWidget(self.enhance_w)
            self.stack.setCurrentWidget(self.enhance_w)
        else:
            self.stack.setCurrentWidget(self.convert_w)
        i = MODES.index(key)
        if self.mode_bar.currentIndex() != i:
            self.mode_bar.blockSignals(True)
            try:
                self.mode_bar.setCurrentIndex(i)
            finally:
                self.mode_bar.blockSignals(False)

    def show_enhance(self, path: str = ""):
        """Images → Enhance, with `path` opened in it (open_file_in_app(path, "images:enhance"))."""
        self.show_mode("enhance")
        if path:
            self.enhance_w.open_path(path)

    # ---------------------------------------------------------------- tabs
    def _watch(self, *widgets):
        for w in widgets:
            for sig in ("currentIndexChanged", "valueChanged", "toggled", "textChanged"):
                if hasattr(w, sig):
                    getattr(w, sig).connect(self._schedule_preview)
                    break

    def _tab_format(self):
        w = QWidget()
        f = QFormLayout(w)
        self.fmt = QComboBox()
        for k, (label, _e, _f) in OUTPUTS.items():
            self.fmt.addItem(label, k)
        self.quality = QSpinBox(minimum=1, maximum=100, value=90, suffix=" %")
        self.resize_mode = QComboBox()
        # (30 Dec: "Exact size" pulled a photo out of shape; it cuts what doesn't fit now. A form asks for cm, or for KB)
        for label, v in (("Keep size", ""), ("Fit inside (max width/height)", "fit"), ("Exact size in pixels", "fill"),
                         ("Print size in cm", "cm"), ("Exact size, stretched", "exact"), ("Percent", "percent")):
            self.resize_mode.addItem(label, v)
        self.width_ = QSpinBox(minimum=0, maximum=30000, value=1920, suffix=" px W")
        self.height_ = QSpinBox(minimum=0, maximum=30000, value=1080, suffix=" px H")
        self.percent = QSpinBox(minimum=1, maximum=1000, value=50, suffix=" %")
        size = QHBoxLayout()
        self.cm_w = QDoubleSpinBox(minimum=0.5, maximum=300, value=3.5, singleStep=0.1, decimals=1, suffix=" cm W")
        self.cm_h = QDoubleSpinBox(minimum=0.5, maximum=300, value=4.5, singleStep=0.1, decimals=1, suffix=" cm H")
        for x in (self.width_, self.height_, self.cm_w, self.cm_h, self.percent):
            size.addWidget(x)
        self.max_kb = QSpinBox(minimum=0, maximum=100000, value=0, singleStep=10, specialValueText="No limit", suffix=" KB")
        self.max_kb.setToolTip("For forms: 20, 50, 100 KB …")
        self.pdf_one = QCheckBox("PDF: put all images into one PDF")

        def mode_changed():
            m = self.resize_mode.currentData()
            self.width_.setVisible(m in ("fit", "fill", "exact"))
            self.height_.setVisible(m in ("fit", "fill", "exact"))
            self.cm_w.setVisible(m == "cm")
            self.cm_h.setVisible(m == "cm")
            self.max_kb.setEnabled(self.fmt.currentData() in LIMITED)
            self.percent.setVisible(m == "percent")
            self.quality.setEnabled(self.fmt.currentData() in ("jpg", "webp", "avif", "heic"))
            self.pdf_one.setVisible(self.fmt.currentData() == "pdf")
        self.resize_mode.currentIndexChanged.connect(mode_changed)
        self.fmt.currentIndexChanged.connect(mode_changed)
        mode_changed()
        f.addRow("Convert to", self.fmt)
        f.addRow("Quality", self.quality)
        f.addRow("Resize", self.resize_mode)
        f.addRow("", size)
        f.addRow("Not bigger than", self.max_kb)
        f.addRow("", self.pdf_one)
        self._watch(self.fmt, self.resize_mode, self.width_, self.height_, self.cm_w, self.cm_h, self.percent)
        return w

    def _tab_edit(self):
        w = QWidget()
        f = QFormLayout(w)
        self.rotate = QComboBox()
        for label, v in (("No rotation", 0), ("90° right", 90), ("180°", 180), ("90° left", 270)):
            self.rotate.addItem(label, v)
        self.flip_h, self.flip_v = QCheckBox("Flip horizontal"), QCheckBox("Flip vertical")
        fl = QHBoxLayout()
        fl.addWidget(self.flip_h)
        fl.addWidget(self.flip_v)
        self.crop = QComboBox()
        for label, v in (("No crop", ""), ("By hand", "hand"), ("Square 1:1", "1:1"), ("16:9", "16:9"), ("4:3", "4:3"),
                         ("3:4", "3:4"), ("3:2", "3:2"), ("2:3", "2:3"), ("9:16 (story)", "9:16"),
                         ("4:5 (portrait post)", "4:5"), ("Passport photo 35 × 45", "35:45"), ("A4 upright", "210:297"),
                         ("A4 sideways", "297:210"), ("ID card", "85.6:54")):
            self.crop.addItem(label, v)
        self.crop.setToolTip("Drag the frame on the picture")
        self.gray, self.sepia, self.levels = QCheckBox("Black && white"), QCheckBox("Sepia"), QCheckBox("Auto levels")
        fx = QHBoxLayout()
        for c in (self.gray, self.sepia, self.levels):
            fx.addWidget(c)
        self.adj = {}
        adj = QGridLayout()                                     # (Phase 138: two by two, one row was 710 px wide)
        for key, label in (("brightness", "Bright"), ("contrast", "Contrast"), ("saturation", "Colour"),
                           ("sharpness", "Sharp")):
            s = QDoubleSpinBox(minimum=0.0, maximum=3.0, value=1.0, singleStep=0.1)
            self.adj[key] = s
            n = len(self.adj) - 1
            adj.addWidget(QLabel(label), n // 2, n % 2 * 2)
            adj.addWidget(s, n // 2, n % 2 * 2 + 1)
        self.orient = QCheckBox("Apply camera rotation (EXIF)")
        self.orient.setChecked(True)
        f.addRow("Rotate", self.rotate)
        f.addRow("", fl)
        f.addRow("Crop", self.crop)
        f.addRow("Filters", fx)
        f.addRow("Adjust", adj)
        f.addRow("", self.orient)
        self._watch(self.rotate, self.flip_h, self.flip_v, self.crop, self.gray, self.sepia, self.levels,
                    self.orient, *self.adj.values())
        f.addRow(moved_to_help())
        return w

    def _tab_watermark(self):
        w = QWidget()
        f = QFormLayout(w)
        self.wm_text = QLineEdit(placeholderText="© Your name")
        self.wm_pos = QComboBox()
        for p in POSITIONS:
            self.wm_pos.addItem(p.replace("-", " ").capitalize(), p)
        self.wm_size = QSpinBox(minimum=0, maximum=600, value=0, specialValueText="Auto size", suffix=" px")
        self.wm_opacity = QSlider(Qt.Horizontal)
        self.wm_opacity.setRange(5, 100)
        self.wm_opacity.setValue(70)
        self.wm_color = QComboBox()
        for label, v in (("White", "#ffffff"), ("Black", "#000000"), ("Yellow", "#ffd400"), ("Red", "#ff3b30"),
                         ("Blue", "#4f8cff")):
            self.wm_color.addItem(label, v)
        self.wm_img = QLineEdit(placeholderText="Logo image (optional)")
        ib = QToolButton(icon=theme.icon("image-outline"))
        ib.setToolTip("Choose a picture")            # (Phase 63: no button without a word)
        ib.clicked.connect(self._pick_logo)
        il = QHBoxLayout()
        il.addWidget(self.wm_img)
        il.addWidget(ib)
        self.wm_scale = QDoubleSpinBox(minimum=0.02, maximum=1.0, value=0.2, singleStep=0.02)
        f.addRow("Text", self.wm_text)
        f.addRow("Colour", self.wm_color)
        f.addRow("Size", self.wm_size)
        f.addRow("Position", self.wm_pos)
        f.addRow("Opacity", self.wm_opacity)
        f.addRow("Logo", il)
        f.addRow("Logo size", self.wm_scale)
        self._watch(self.wm_text, self.wm_pos, self.wm_size, self.wm_opacity, self.wm_color, self.wm_img, self.wm_scale)
        return w

    def _tab_output(self):
        w = QWidget()
        f = QFormLayout(w)
        self.out = QLineEdit(placeholderText="Same folder as each image")
        ob = QToolButton(icon=theme.icon("folder-outline"))
        ob.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        ob.clicked.connect(self._pick_out)
        ol = QHBoxLayout()
        ol.addWidget(self.out)
        ol.addWidget(ob)
        self.suffix = QLineEdit(placeholderText="e.g. _small (added to file names)")
        self.dpi = QSpinBox(minimum=0, maximum=2400, value=0, specialValueText="Keep", suffix=" DPI")
        self.bg = QComboBox()
        for label, v in (("White", "#ffffff"), ("Black", "#000000"), ("Light gray", "#eeeeee")):
            self.bg.addItem(label, v)
        self.meta = QCheckBox("Keep photo information (EXIF, colour profile)")
        self.meta.setChecked(True)
        f.addRow("Save to", ol)
        f.addRow("File name suffix", self.suffix)
        f.addRow("DPI", self.dpi)
        f.addRow("Background", self.bg)
        f.addRow("", moved_to_help())
        f.addRow("", self.meta)
        self._watch(self.bg)
        return w

    # --------------------------------------------------------------- options
    def options(self) -> ImageOptions:
        mode, w, h, dpi = self.resize_mode.currentData(), self.width_.value(), self.height_.value(), self.dpi.value()
        if mode == "cm":                                   # (printed at 300 dots an inch unless Output says otherwise)
            mode, dpi = "fill", dpi or 300
            w, h = (max(1, round(sp.value() / 2.54 * dpi)) for sp in (self.cm_w, self.cm_h))
        crop = self.crop.currentData()
        return ImageOptions(
            fmt=self.fmt.currentData(), quality=self.quality.value(), max_kb=self.max_kb.value(),
            resize_mode=mode, width=w, height=h,
            percent=self.percent.value(), rotate=self.rotate.currentData(), flip_h=self.flip_h.isChecked(),
            flip_v=self.flip_v.isChecked(), crop_aspect="" if crop == "hand" else crop, auto_orient=self.orient.isChecked(),
            crop_frames={p: f for p, (c, f) in self._frames.items() if c == crop},
            grayscale=self.gray.isChecked(), sepia=self.sepia.isChecked(), auto_levels=self.levels.isChecked(),
            brightness=self.adj["brightness"].value(), contrast=self.adj["contrast"].value(),
            saturation=self.adj["saturation"].value(), sharpness=self.adj["sharpness"].value(),
            wm_text=self.wm_text.text(), wm_size=self.wm_size.value(), wm_color=self.wm_color.currentData(),
            wm_opacity=self.wm_opacity.value() / 100, wm_pos=self.wm_pos.currentData(),
            wm_image=self.wm_img.text().strip(), wm_scale=self.wm_scale.value(), dpi=dpi,
            background=self.bg.currentData(), keep_metadata=self.meta.isChecked(),
            pdf_single_file=self.pdf_one.isChecked(), output_dir=self.out.text().strip(),
            suffix=self.suffix.text().strip())

    # --------------------------------------------------------------- actions
    def take_drop(self, files: list[str]) -> None:
        """Dropped beside the list (30 Dec 2026): pictures join it, in Enhance the first one opens there; the rest is only named."""
        from ..formats import IMAGE_INPUT_EXTS
        mine = [f for f in files if os.path.isdir(f) or os.path.splitext(f)[1].lower() in IMAGE_INPUT_EXTS]
        rest = [f for f in files if f not in mine]
        if mine and self.enhance_w is not None and self.stack.currentWidget() is self.enhance_w:
            self.enhance_w.open_path(mine[0])
        elif mine:
            self.add_files(mine, select=len(mine) == 1)
        if rest:
            self.not_here.emit(rest, "images")

    def add_files(self, paths, select: bool = False):
        self.list.add_paths(paths)
        if select and paths:                     # e.g. "Edit / convert image…" from Downloads: show that one
            for i in range(self.list.count()):
                if self.list.item(i).text() == paths[0]:
                    self.list.setCurrentRow(i)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)

    def _add_files(self):
        exts = " ".join(f"*{e}" for e in sorted(INPUT_EXTS))
        paths, _ = QFileDialog.getOpenFileNames(self, "Add images", "", f"Images ({exts});;All files (*)")
        self.add_files(paths)

    def _add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Add a folder of images")
        if d:
            self.add_files([d])

    def _pick_logo(self):
        p, _ = QFileDialog.getOpenFileName(self, "Logo", "", "Images (*.png *.jpg *.jpeg *.webp)")
        if p:
            self.wm_img.setText(p)

    def _pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Save to")
        if d:
            self.out.setText(d)

    def _open_out(self):
        from .files import open_file, show_in_folder
        outs = [p for p in (self._batch.outputs if self._batch else []) if os.path.exists(p)]
        if outs:
            show_in_folder(self, outs[0])
        elif self.out.text().strip():
            open_file(self, self.out.text().strip())
        else:
            QMessageBox.information(self, "Images", "Nothing converted yet – the pictures are saved next to the "
                                                    "originals unless you choose a folder in Output.")

    def _schedule_preview(self, *_):
        self._ptimer.start()

    def _preview_toggled(self, on: bool):
        from .. import config
        self.s.images_preview = on
        config.save(self.s)
        self.preview.setVisible(on)
        self.preview_btn.setIcon(theme.icon("eye-outline" if on else "eye-off-outline"))
        if on:
            self._render_preview()
        else:
            self._clear_preview()

    def _clear_preview(self, text: str = "Select an image to see the result"):
        self._preview_token += 1
        self._preview_path = ""
        self.preview.setPixmap(QPixmap())
        self.preview.setText(text)
        self.crop_area.hide()
        self.preview.setVisible(self.preview_btn.isChecked())

    def _check_files(self):
        """Images deleted outside the app are taken off the list (and out of the preview)."""
        if not self.isVisible() or not self.list.count() or self.stop_btn.isEnabled():   # not while converting
            return
        gone = [self.list.item(i) for i in range(self.list.count()) if not os.path.exists(self.list.item(i).text())]
        for it in gone:
            self.list.takeItem(self.list.row(it))
        if gone:
            self.status.setText(f"{len(gone)} image(s) no longer exist and were taken off the list")

    def _render_preview(self):
        if not self.preview_btn.isChecked():
            return
        it = self.list.currentItem() or (self.list.item(0) if self.list.count() else None)
        if not it:
            self._clear_preview()
            return
        path, o = it.text(), self.options()
        if not os.path.exists(path):
            self._check_files()
            return
        self._preview_token += 1
        token, self._preview_path = self._preview_token, path
        framed = bool(self.crop.currentData())
        self.crop_area.setVisible(framed)
        self.preview.setVisible(not framed)
        if framed:                                         # (the picture before its crop, with the frame on it)
            o = replace(o, crop_aspect="", crop_frames={}, rotate=0, flip_h=False, flip_v=False, resize_mode="", wm_text="", wm_image="")

        def show(png):
            if token != self._preview_token:
                return                           # another image was picked, or it was removed
            if framed:
                self._show_frame(path, png)
                return
            pm = QPixmap()
            pm.loadFromData(png)
            self.preview.setPixmap(pm.scaled(self.preview.width(), self.preview.height(), Qt.KeepAspectRatio,
                                             Qt.SmoothTransformation))

        def fail(e):
            if token == self._preview_token:
                self.preview.setText(f"Preview failed: {e[:160]}")
        run_in_thread(lambda: preview(path, o), show, fail)

    # ------------------------------------------------------------- the crop frame (30 Dec 2026)
    def _show_frame(self, path: str, png: bytes) -> None:
        import pymupdf as fitz
        if self.crop_canvas is None:
            from .pdf_page import PdfCanvas
            self.crop_canvas = PdfCanvas()
            self.crop_canvas.crop_changed.connect(self._frame_moved)
            self.crop_lay.addWidget(self.crop_canvas, 0, Qt.AlignCenter)
        c, shape = self.crop_canvas, self.crop.currentData()
        doc = fitz.open("png", png)
        page = fitz.open("pdf", doc.convert_to_pdf())
        self._crop_doc, r = page, page[0].rect             # (kept: the canvas draws from it)
        c.show_page(page[0], max(0.02, min((self.crop_area.width() - 12) / r.width, (self.crop_area.height() - 12) / r.height)))
        ratio = None
        if shape != "hand":
            a, b = (float(x) for x in shape.split(":"))
            ratio = a / b
        was = self._frames.get(path)
        f = was[1] if was is not None and was[0] == shape else (0, 0, 1, 1)
        q = fitz.Rect(f[0] * r.width, f[1] * r.height, f[2] * r.width, f[3] * r.height)
        c.set_crop([q.tl, q.tr, q.br, q.bl], r, "normal", ratio)
        self._framed = path
        c.show()

    def _frame_moved(self) -> None:
        r, b = self.crop_canvas.crop_rect(), self.crop_canvas.crop_bounds
        self._frames[self._framed] = (self.crop.currentData(), (r.x0 / b.width, r.y0 / b.height, r.x1 / b.width, r.y1 / b.height))

    # ------------------------------------------------------------- converting, with a live tick per file
    def _icon(self, state: str):
        cache = self.__dict__.setdefault("_icons", {})
        if state not in cache:
            name, colour, _t = _STATES[state]
            cache[state] = theme.icon(name, getattr(theme, colour) or theme.TEXT)
        return cache[state]

    def _set_state(self, item, state: str, detail: str = ""):
        item.setIcon(self._icon(state))
        item.setData(Qt.UserRole, state)
        item.setData(Qt.UserRole + 1, detail if state == "ok" else "")
        tip = f"{item.text()}\n{_STATES[state][2]}"
        if state == "ok" and detail:
            tip += f" → {detail}\n(double-click to show it)"
        elif state == "failed" and detail:
            tip += f": {detail[:300]}"
        item.setToolTip(tip.replace("<", "‹").replace(">", "›"))      # (never read as rich text)

    def _lock(self, on: bool):
        self.progress.setTextVisible(on)
        self.list.locked = on
        for b in self._list_btns:
            b.setEnabled(not on)
        self.start_btn.setEnabled(not on)
        self.stop_btn.setEnabled(on)

    def _start(self):
        files = self.list.files()
        if not files:
            QMessageBox.information(self, "Images", "Add some images first.")
            return
        self._batch = ImageBatch(files, self.options())
        self._stop = threading.Event()
        batch, stop = self._batch, self._stop
        self._items = {self.list.item(i).text(): self.list.item(i) for i in range(self.list.count())}
        self._seen = 0                                   # events already shown
        self._follow, self._auto_pos = True, None
        for it in self._items.values():
            self._set_state(it, "waiting")
        self._lock(True)
        self.progress.setValue(0)
        self._poll.start()

        def done(b):
            self._poll.stop()
            self._tick()
            self._lock(False)
            for it in self._items.values():          # stopped part-way: the rest say so
                if it.data(Qt.UserRole) in ("waiting", "working"):
                    self._set_state(it, "skipped")
            ok = sum(1 for it in self._items.values() if it.data(Qt.UserRole) == "ok")
            msg = f"✓ {ok} of {len(b.files)} converted"
            made = [p for p in b.outputs if os.path.isfile(p)]
            if len(made) == 1:                               # (a form asks for the size: here it is)
                msg += " · " + human_size(os.path.getsize(made[0]))
                offer = getattr(self.window(), "offer_next", None)
                if offer is not None:
                    offer(made[0], "saved", ("images",))
            if b.status == "canceled":
                msg += " (stopped)"
            if b.failed:
                msg += f" · ✗ {len(b.failed)} failed – the red ones (point at one to see why)"
                QMessageBox.warning(self, "Images", f"{len(b.failed)} file(s) could not be converted – they are "
                                    "marked red in the list:\n\n" +
                                    "\n".join(f"{os.path.basename(p)}: {e[:120]}" for p, e in b.failed[:12]))
            self.status.setText(msg)

        def fail(e):
            self._poll.stop()
            self._lock(False)
            self.status.setText(e)
        run_in_thread(lambda: run_batch(batch, stop), done, fail)

    def _tick(self):
        b = self._batch
        if not (b and b.files):
            return
        new = b.events[self._seen:]                       # (a slice of a list: safe while the batch works)
        self._seen += len(new)
        last_working = None
        for path, state, detail in new:
            it = self._items.get(path)
            if it is None or it.listWidget() is None:
                continue
            self._set_state(it, state, detail)
            if state == "working":
                last_working = it
        if last_working is not None and self._follow:     # keep the file being converted in view…
            sb = self.list.verticalScrollBar()
            if getattr(self, "_auto_pos", None) not in (None, sb.value()):
                self._follow = False                      # …until you scroll the list yourself
            else:
                self.list.scrollToItem(last_working, QAbstractItemView.PositionAtCenter)
                self._auto_pos = sb.value()
        n = len(b.files)
        self.progress.setValue(int(b.done * 100 / n))
        text = f"{b.done} / {n}"
        if b.failed:
            text += f" · {len(b.failed)} failed"
        spent = time.time() - (b.started or time.time())
        if 0 < b.done < n and spent > 3:
            text += " · " + _left(spent / b.done * (n - b.done))
        self.status.setText(text)

    def _open_result(self, item):
        out = item.data(Qt.UserRole + 1)
        if out and os.path.exists(out):
            from .files import show_in_folder
            show_in_folder(self, out)
