"""Images page: batch convert / resize / edit / watermark images with a live preview."""
from __future__ import annotations

import os
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QMessageBox, QProgressBar, QPushButton, QSlider, QSpinBox, QSplitter,
                               QTabWidget, QToolButton, QVBoxLayout, QWidget)

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from ..config import Settings
from ..images import INPUT_EXTS, OUTPUTS, POSITIONS, ImageBatch, ImageOptions, preview, run_batch
from . import pathlist, ready, theme
from .bridge import run_in_thread

# Phase 31: each file in the list shows how its conversion went, live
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


class ImagesPage(QWidget):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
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
        ll.addWidget(QLabel("Images  (drag files or folders here – JPG, PNG, HEIC, WebP, RAW, PSD, PDF …)"))
        ll.addWidget(self.list, 1)
        ll.addLayout(row)

        # ---- options
        tabs = QTabWidget()
        self.tabs = tabs                                    # (Phase 87: Find anything opens a tab)
        tabs.addTab(self._tab_format(), "Format && size")
        tabs.addTab(self._tab_edit(), "Edit")
        tabs.addTab(self._tab_watermark(), "Watermark")
        tabs.addTab(self._tab_output(), "Output")
        self.preview = QLabel("Select an image to see the result", objectName="hint")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(320, 220)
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
        self.preview.setVisible(settings.images_preview)
        self._preview_token = 0
        self._preview_path = ""

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([430, 620])

        # ---- run
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status = QLabel("", objectName="hint")
        self.stop_btn = QPushButton(theme.icon("stop"), "Stop")
        self.stop_btn.clicked.connect(lambda: self._stop and self._stop.set())
        self.stop_btn.setEnabled(False)
        self.open_btn = QPushButton(theme.icon("folder-open-outline"), "Open output folder")
        self.open_btn.clicked.connect(self._open_out)
        self.start_btn = QPushButton(theme.icon("play", "#ffffff"), "Convert all", objectName="primary")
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

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split, 1)
        lay.addLayout(run)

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
        for label, v in (("Keep size", ""), ("Fit inside (max width/height)", "fit"), ("Exact size", "exact"),
                         ("Percent", "percent")):
            self.resize_mode.addItem(label, v)
        self.width_ = QSpinBox(minimum=0, maximum=30000, value=1920, suffix=" px W")
        self.height_ = QSpinBox(minimum=0, maximum=30000, value=1080, suffix=" px H")
        self.percent = QSpinBox(minimum=1, maximum=1000, value=50, suffix=" %")
        size = QHBoxLayout()
        for x in (self.width_, self.height_, self.percent):
            size.addWidget(x)
        self.pdf_one = QCheckBox("PDF: put all images into one PDF")

        def mode_changed():
            m = self.resize_mode.currentData()
            self.width_.setVisible(m in ("fit", "exact"))
            self.height_.setVisible(m in ("fit", "exact"))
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
        f.addRow("", self.pdf_one)
        self._watch(self.fmt, self.resize_mode, self.width_, self.height_, self.percent)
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
        for label, v in (("No crop", ""), ("Square 1:1", "1:1"), ("16:9", "16:9"), ("4:3", "4:3"), ("3:2", "3:2"),
                         ("9:16 (story)", "9:16"), ("4:5 (portrait post)", "4:5")):
            self.crop.addItem(label, v)
        self.gray, self.sepia, self.levels = QCheckBox("Black && white"), QCheckBox("Sepia"), QCheckBox("Auto levels")
        fx = QHBoxLayout()
        for c in (self.gray, self.sepia, self.levels):
            fx.addWidget(c)
        self.adj = {}
        adj = QHBoxLayout()
        for key, label in (("brightness", "Bright"), ("contrast", "Contrast"), ("saturation", "Colour"),
                           ("sharpness", "Sharp")):
            s = QDoubleSpinBox(minimum=0.0, maximum=3.0, value=1.0, singleStep=0.1)
            self.adj[key] = s
            adj.addWidget(QLabel(label))
            adj.addWidget(s)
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
        return ImageOptions(
            fmt=self.fmt.currentData(), quality=self.quality.value(),
            resize_mode=self.resize_mode.currentData(), width=self.width_.value(), height=self.height_.value(),
            percent=self.percent.value(), rotate=self.rotate.currentData(), flip_h=self.flip_h.isChecked(),
            flip_v=self.flip_v.isChecked(), crop_aspect=self.crop.currentData(), auto_orient=self.orient.isChecked(),
            grayscale=self.gray.isChecked(), sepia=self.sepia.isChecked(), auto_levels=self.levels.isChecked(),
            brightness=self.adj["brightness"].value(), contrast=self.adj["contrast"].value(),
            saturation=self.adj["saturation"].value(), sharpness=self.adj["sharpness"].value(),
            wm_text=self.wm_text.text(), wm_size=self.wm_size.value(), wm_color=self.wm_color.currentData(),
            wm_opacity=self.wm_opacity.value() / 100, wm_pos=self.wm_pos.currentData(),
            wm_image=self.wm_img.text().strip(), wm_scale=self.wm_scale.value(), dpi=self.dpi.value(),
            background=self.bg.currentData(), keep_metadata=self.meta.isChecked(),
            pdf_single_file=self.pdf_one.isChecked(), output_dir=self.out.text().strip(),
            suffix=self.suffix.text().strip())

    # --------------------------------------------------------------- actions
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

        def show(png):
            if token != self._preview_token:
                return                           # another image was picked, or it was removed
            pm = QPixmap()
            pm.loadFromData(png)
            self.preview.setPixmap(pm.scaled(self.preview.width(), self.preview.height(), Qt.KeepAspectRatio,
                                             Qt.SmoothTransformation))

        def fail(e):
            if token == self._preview_token:
                self.preview.setText(f"Preview failed: {e[:160]}")
        run_in_thread(lambda: preview(path, o), show, fail)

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
