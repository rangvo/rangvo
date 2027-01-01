"""Converter tab (UniConverter part): pick files, choose an operation, queue jobs."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QListWidget, QMenu, QMessageBox, QProgressBar,
                               QPushButton, QRadioButton, QSpinBox, QScrollArea, QSizePolicy, QSplitter, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from .. import explain
from ..config import Settings
from ..converter import (OPERATIONS, PRESETS, ConverterQueue, available_gpu_encoders,
                         parse_time)
from . import pathlist, ready, theme
from .bridge import run_in_thread
from .download_rows import OneLine

MEDIA_FILTER = ("Media files (*.mp4 *.mkv *.webm *.avi *.mov *.flv *.wmv *.m4v *.ts *.3gp *.mp3 "
                "*.m4a *.aac *.flac *.wav *.ogg *.opus *.wma *.gif *.jpg *.jpeg *.png *.webp *.bmp);;"
                "All files (*)")


class FileList(pathlist.ListUndo, QListWidget):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        pathlist.setup(self)                     # name first, folder dimmed (Phase 31)
        self.undo_init()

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

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_files([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def add_files(self, paths):
        existing = set(self.files())
        for p in paths:
            if p and os.path.isfile(p) and p not in existing:
                self.addItem(pathlist.make_item(p))
                existing.add(p)

    def files(self):
        return [self.item(i).text() for i in range(self.count())]


class ConverterTab(QWidget):
    def __init__(self, queue: ConverterQueue, settings: Settings, parent=None):
        super().__init__(parent)
        self.q = queue
        self.s = settings
        self.rows: dict[str, int] = {}

        hint = QLabel('Drag files here', objectName="hint")
        hint.setWordWrap(True)

        # files
        self.files = FileList()
        self.files.setMinimumHeight(140)
        self.files.model().rowsRemoved.connect(lambda *_: QTimer.singleShot(0, self._check_preview_source))
        self.files.model().modelReset.connect(lambda *_: QTimer.singleShot(0, self._check_preview_source))
        add = QPushButton(theme.icon("plus"), "Add files")
        add.clicked.connect(self._add_files)
        rem = QPushButton(theme.icon("minus"), "Remove")
        rem.clicked.connect(lambda: [self.files.takeItem(self.files.row(i)) for i in self.files.selectedItems()])
        clr = QPushButton("Clear")
        clr.clicked.connect(self.files.clear)
        up = QToolButton(icon=theme.icon("arrow-up"))
        up.setToolTip("Move up (merge order)")
        up.clicked.connect(lambda: self._move(-1))
        down = QToolButton(icon=theme.icon("arrow-down"))
        down.setToolTip("Move down (merge order)")            # (Phase 63: no button without a word)
        down.clicked.connect(lambda: self._move(1))
        # Phase 88 – the "not available yet" rule: dimmed until it can work, and hovering says what is needed
        ready.needs(rem, lambda: bool(self.files.selectedItems()), "Select a file in the list first")
        ready.needs(clr, lambda: self.files.count() > 0, "The list is empty")
        for w in (up, down):
            ready.needs(w, lambda: bool(self.files.selectedItems()) and self.files.count() > 1,
                        "Select a file first")
        frow = QHBoxLayout()
        for w in (add, rem, clr, up, down):
            frow.addWidget(w)
        frow.addStretch()
        left = QVBoxLayout()
        left.addWidget(QLabel("Files  (drag & drop)"))
        left.addWidget(self.files, 1)
        from .empty_note import EmptyNote
        self.empty_note = EmptyNote(self.files, "file-video-outline", "No files yet – drop some here", "Add files…", add.click)
        left.addLayout(frow)

        # operation + options
        self.op = QComboBox()
        for key, label in OPERATIONS.items():
            self.op.addItem(label, key)
        self.stack = QStackedWidget()
        self.pages: dict[str, QWidget] = {}
        self._build_pages()
        self.op.currentIndexChanged.connect(self._op_changed)

        self.out = QLineEdit(placeholderText="Same folder as the source file")
        self.out.setText(settings.converter_output_dir)
        ob = QToolButton(icon=theme.icon("folder-outline"))
        ob.setToolTip("Choose a folder")            # (Phase 63: no button without a word)
        ob.clicked.connect(self._browse_out)
        orow = QHBoxLayout()
        orow.addWidget(self.out)
        orow.addWidget(ob)
        self.gpu_label = OneLine("Checking GPU…", objectName="hint")       # (Phase 142: a long reason made the window wider)
        start = QPushButton(theme.icon("play", "ON_ACCENT"), "Start", objectName="primary")
        start.clicked.connect(self._start)
        ready.needs(start, lambda: self.files.count() >= (2 if self.op.currentData() == "merge" else 1),
                    "Add files first")

        right = QFormLayout()
        right.addRow("Operation", self.op)
        # Phase 141: the tallest of the options pages made the whole window 796 px high on a 768 screen – they scroll
        self.stack_area = QScrollArea(widgetResizable=True, frameShape=QFrame.NoFrame)
        self.stack_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.stack_area.setWidget(self.stack)
        self.stack_area.setMinimumSize(self.stack.minimumSizeHint().width() + 12, 110)
        self.stack_area.viewport().setAutoFillBackground(False)
        self.stack.setAutoFillBackground(False)
        right.addRow(self.stack_area)
        self.stack.currentChanged.connect(lambda _i: self._stack_height())
        self._stack_height()
        right.addRow("Output folder", orow)
        right.addRow("", self.gpu_label)
        right.addRow("", start)

        card_l, card_r = QFrame(objectName="card"), QFrame(objectName="card")
        card_l.setLayout(left)
        card_r.setLayout(right)
        top = QSplitter()
        top.addWidget(card_l)
        top.addWidget(card_r)
        top.setSizes([520, 420])
        self._top_split = top

        # jobs
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Task", "Progress", "Status", "Output"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(32)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        h.setSectionResizeMode(3, QHeaderView.Stretch)
        h.resizeSection(1, 160)
        h.resizeSection(2, 100)
        self.table.doubleClicked.connect(lambda i: self._open(False))
        jb = QHBoxLayout()
        for text, ic, fn in (("Open", "open-in-app", lambda: self._open(False)),
                             ("Show in folder", "folder-open-outline", lambda: self._open(True))):
            b = QPushButton(theme.icon(ic), text)
            b.clicked.connect(fn)
            jb.addWidget(b)
            check, why = self._JOB_NEEDS[text]
            ready.needs(b, lambda c=check: c(self), why)
        # Phase 88 (the owner's clutter check): the other four in one menu – the ⋯ button and a right-click
        self.job_menu = QMenu(self)
        for item in (("Cancel", "stop", self._cancel), ("Retry", "restart", self._retry),
                     ("Remove", "playlist-remove", self._remove), None, ("Clear finished", "broom", self._clear)):
            if item is None:
                self.job_menu.addSeparator()
                continue
            text, ic, fn = item
            act = self.job_menu.addAction(theme.icon(ic), text, fn)
            check, why = self._JOB_NEEDS[text]
            ready.menu_needs(self.job_menu, act, lambda c=check: c(self), why)
        more = QToolButton(objectName="more")
        more.setIcon(theme.icon("dots-horizontal"))
        more.setToolTip("More")
        more.setPopupMode(QToolButton.InstantPopup)
        more.setMenu(self.job_menu)
        jb.addWidget(more)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(
            lambda pos: self.job_menu.popup(self.table.viewport().mapToGlobal(pos)))
        jb.addStretch()

        split = QSplitter(Qt.Vertical)
        self._v_split = split
        split.addWidget(top)
        jobs_w = QWidget()
        jl = QVBoxLayout(jobs_w)
        jl.setContentsMargins(0, 0, 0, 0)
        jl.addWidget(QLabel("Queue"))
        jl.addWidget(self.table)
        jl.addLayout(jb)
        split.addWidget(jobs_w)
        split.setSizes([330, 300])

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split, 1)

        self.rebuild()
        run_in_thread(available_gpu_encoders, self._gpu_found, lambda e: self.gpu_label.setText("GPU: not detected"))

    # ---------------------------------------------------------------- pages
    def _build_pages(self):
        # convert
        p = QWidget()
        f = QFormLayout(p)
        self.preset = QComboBox()
        for key, (label, _e, _k) in PRESETS.items():
            self.preset.addItem(label, key)
        f.addRow("Format", self.preset)
        self.pages["convert"] = p
        # compress
        p = QWidget()
        f = QFormLayout(p)
        self.c_quality_rb = QRadioButton("By quality")
        self.c_quality_rb.setChecked(True)
        self.c_quality = QComboBox()
        for k, label in (("high", "High (almost no visible loss)"), ("medium", "Medium (recommended)"),
                         ("small", "Small file"), ("tiny", "Tiny file (lower quality)")):
            self.c_quality.addItem(label, k)
        self.c_quality.setCurrentIndex(1)
        self.c_size_rb = QRadioButton("To exact size")
        self.c_size = QDoubleSpinBox(minimum=0.5, maximum=100000, value=25, suffix=" MB", decimals=1)
        self.c_height = QComboBox()
        for label, v in (("Keep resolution", 0), ("Max 1080p", 1080), ("Max 720p", 720), ("Max 480p", 480)):
            self.c_height.addItem(label, v)
        self.c_hevc = QCheckBox("Use H.265 (smaller, newer devices)")
        f.addRow(self.c_quality_rb, self.c_quality)
        f.addRow(self.c_size_rb, self.c_size)
        f.addRow("Resolution", self.c_height)
        f.addRow("", self.c_hevc)
        self.pages["compress"] = p
        # trim
        p = QWidget()
        f = QFormLayout(p)
        self.t_start = QLineEdit(placeholderText="0  or  1:30  or  00:01:30")
        self.t_end = QLineEdit(placeholderText="empty = until the end")
        self.t_acc = QCheckBox("Frame-accurate (re-encodes, slower)")
        f.addRow("Start", self.t_start)
        f.addRow("End", self.t_end)
        f.addRow("", self.t_acc)
        f.addRow("", moved_to_help())
        self.pages["trim"] = p
        # merge
        p = QWidget()
        f = QFormLayout(p)
        self.m_fast = QCheckBox("Instant (only when all files have the same format/size)")
        f.addRow("", self.m_fast)
        f.addRow("", moved_to_help())
        self.pages["merge"] = p
        # extract audio
        p = QWidget()
        f = QFormLayout(p)
        self.a_fmt = QComboBox()
        for k in ("mp3", "m4a", "flac", "wav", "opus"):
            self.a_fmt.addItem(PRESETS[k][0], k)
        f.addRow("Audio format", self.a_fmt)
        self.pages["extract_audio"] = p
        # resize
        p = QWidget()
        f = QFormLayout(p)
        self.r_height = QComboBox()
        for v in (2160, 1440, 1080, 720, 480, 360, 240):
            self.r_height.addItem(f"{v}p", v)
        self.r_height.setCurrentIndex(3)
        f.addRow("Height", self.r_height)
        self.pages["resize"] = p
        # gif
        p = QWidget()
        f = QFormLayout(p)
        self.g_start = QLineEdit(placeholderText="0")
        self.g_end = QLineEdit(placeholderText="e.g. 5  (keep GIFs short)")
        self.g_width = QSpinBox(minimum=120, maximum=1920, value=480, suffix=" px", singleStep=40)
        self.g_fps = QSpinBox(minimum=5, maximum=30, value=12, suffix=" fps")
        f.addRow("Start", self.g_start)
        f.addRow("End", self.g_end)
        f.addRow("Width", self.g_width)
        f.addRow("Frame rate", self.g_fps)
        self.pages["gif"] = p
        # mute
        p = QWidget()
        QFormLayout(p).addRow(moved_to_help())
        self.pages["mute"] = p
        self.pages["edit"] = self._edit_page()
        self.pages["subtitles"] = self._subs_page()
        for key in OPERATIONS:
            self.stack.addWidget(self.pages[key])

    # ---------------------------------------------------------------- burn in subtitles (Phase 66)
    def _subs_page(self):
        from PySide6.QtWidgets import QButtonGroup, QHBoxLayout as _H
        from .. import vsmart, vsubs
        w = QWidget()
        f = QFormLayout(w)
        st = {**vsubs.STYLE, **(self.s.burn_style or {})}
        self.sb_side = QRadioButton("The subtitle file next to each video (same name)")
        self.sb_file = QRadioButton("This file:")
        self.sb_track = QRadioButton("A track inside the video:")
        self.sb_speech = QRadioButton("Write them down from the speech (on this PC)")
        grp = QButtonGroup(w)
        for b in (self.sb_side, self.sb_file, self.sb_track, self.sb_speech):
            grp.addButton(b)
        self.sb_side.setChecked(True)
        self.sb_path = QLineEdit(placeholderText=".srt, .vtt, .ass")
        self.sb_path.textChanged.connect(lambda t: t and self.sb_file.setChecked(True))
        pick = QToolButton(icon=theme.icon("folder-outline"))
        pick.setToolTip("Choose the subtitle file")
        pick.clicked.connect(self._pick_subs)
        r1 = _H()
        r1.addWidget(self.sb_file)
        r1.addWidget(self.sb_path, 1)
        r1.addWidget(pick)
        self.sb_tracks = QComboBox()
        self.sb_tracks.setMinimumWidth(200)
        self.sb_tracks.activated.connect(lambda _i: self.sb_track.setChecked(True))
        r2 = _H()
        r2.addWidget(self.sb_track)
        r2.addWidget(self.sb_tracks, 1)
        self.sb_lang = QComboBox()
        for k, v in vsmart.LANGUAGES.items():
            self.sb_lang.addItem(v, k)
        self.sb_model = QComboBox()
        for k, (name, _repo, _mb) in vsmart.WHISPER_MODELS.items():
            self.sb_model.addItem(name, k)
        self.sb_model.setCurrentIndex(max(0, self.sb_model.findData("base")))
        r3 = _H()
        r3.addWidget(QLabel("Language"))
        r3.addWidget(self.sb_lang, 1)
        r3.addWidget(self.sb_model, 1)
        self.sb_size = QComboBox()
        for label, v in (("Small", "small"), ("Medium", "medium"), ("Large", "large"), ("Very large", "huge")):
            self.sb_size.addItem(label, v)
        self.sb_colour = QComboBox()
        for label, v in (("White", "white"), ("Yellow", "yellow"), ("Light blue", "cyan"), ("Green", "green")):
            self.sb_colour.addItem(label, v)
        self.sb_back = QComboBox()
        for label, v in (("Black outline", "outline"), ("Dark box behind", "box"), ("Nothing", "none")):
            self.sb_back.addItem(label, v)
        self.sb_pos = QComboBox()
        self.sb_pos.addItem("Bottom", "bottom")
        self.sb_pos.addItem("Top", "top")
        self.sb_shift = QDoubleSpinBox(minimum=-600, maximum=600, decimals=1, singleStep=0.5, suffix=" s")
        self.sb_shift.setToolTip("Subtitle delay")
        self.sb_keep = QCheckBox("An .ass file keeps its own look")
        self.sb_keep.setChecked(bool(st.get("keep_ass_style", True)))
        for box, key in ((self.sb_size, "size"), (self.sb_colour, "colour"), (self.sb_pos, "position")):
            box.setCurrentIndex(max(0, box.findData(st.get(key))))
        self.sb_back.setCurrentIndex(max(0, self.sb_back.findData(
            "box" if st.get("box") else ("outline" if st.get("outline", True) else "none"))))
        look = _H()
        for wdg in (self.sb_size, self.sb_colour, self.sb_back, self.sb_pos):
            look.addWidget(wdg)
        f.addRow("Subtitles", self.sb_side)
        f.addRow("", r1)
        f.addRow("", r2)
        f.addRow("", self.sb_speech)
        f.addRow("", r3)
        f.addRow("Look", look)
        f.addRow("Move them", self.sb_shift)
        f.addRow("", self.sb_keep)
        hint = QLabel("The words become part of the picture: they show everywhere (WhatsApp, any TV) and can't be "
                      "switched off. Any script. From speech, the .srt is kept next to the video.", objectName="hint",
                      wordWrap=True)
        hint.setMinimumHeight(hint.sizeHint().height() + 14)
        f.addRow("", hint)
        self.files.currentRowChanged.connect(lambda _r: self._load_tracks())
        self.files.model().rowsInserted.connect(lambda *_: QTimer.singleShot(0, self._load_tracks))
        return w

    def preset_burn(self, sub: str = ""):
        """Burn in subtitles chosen (from the Player): with its subtitle file, or the one next to the video."""
        self.op.setCurrentIndex(self.op.findData("subtitles"))
        if sub:
            self.sb_path.setText(sub)
            self.sb_file.setChecked(True)
        else:
            self.sb_side.setChecked(True)

    def _pick_subs(self):
        p, _ = QFileDialog.getOpenFileName(self, "Subtitles", os.path.dirname(self.files.files()[0])
                                           if self.files.files() else "", "Subtitles (*.srt *.vtt *.ass *.ssa)")
        if p:
            self.sb_path.setText(p)

    def _load_tracks(self):
        """The subtitle tracks of the chosen (or first) video."""
        if not hasattr(self, "sb_tracks"):
            return
        files = self.files.files()
        it = self.files.currentItem()
        video = it.text() if it is not None else (files[0] if files else "")
        self.sb_tracks.clear()
        if not video:
            return
        from .. import vsubs

        def done(res):
            self.sb_tracks.clear()
            for t in res:
                self.sb_tracks.addItem(vsubs.track_label(t), t["index"])
            if not res:
                self.sb_tracks.addItem("(no subtitle tracks in this video)", None)
        run_in_thread(lambda: vsubs.tracks(video), done, lambda _e: None)

    def subs_options(self) -> dict:
        back = self.sb_back.currentData()
        style = {"size": self.sb_size.currentData(), "colour": self.sb_colour.currentData(),
                 "position": self.sb_pos.currentData(), "box": back == "box", "outline": back == "outline",
                 "keep_ass_style": self.sb_keep.isChecked()}
        self.s.burn_style = style
        o = dict(style, shift=self.sb_shift.value())
        if self.sb_file.isChecked():
            path = self.sb_path.text().strip().strip('"')
            if not path or not os.path.isfile(path):
                raise ValueError("Choose the subtitle file (.srt, .vtt, .ass)")
            o.update(sub_source="file", sub_file=path)
        elif self.sb_track.isChecked():
            if self.sb_tracks.currentData() is None:
                raise ValueError("This video has no subtitle tracks – choose a file, or write them from the speech")
            o.update(sub_source="track", track=int(self.sb_tracks.currentData()))
        elif self.sb_speech.isChecked():
            o.update(sub_source="speech", speech_lang=self.sb_lang.currentData() or "",
                     speech_model=self.sb_model.currentData() or "base")
        else:
            o.update(sub_source="sidecar")
        return o

    def _stack_height(self) -> None:
        """Only the options page on screen decides the height (Phase 141)."""
        for i in range(self.stack.count()):
            self.stack.widget(i).setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred if i == self.stack.currentIndex()
                                               else QSizePolicy.Ignored)
        self.stack.updateGeometry()

    def _op_changed(self):
        op = self.op.currentData()
        self.stack.setCurrentWidget(self.pages[op])
        if op == "edit":                         # the editor needs room for its options + preview
            self._top_split.setSizes([330, 820])
            self._v_split.setSizes([600, 120])
        else:
            self._top_split.setSizes([520, 420])
            self._v_split.setSizes([330, 300])

    def _edit_page(self):
        from PySide6.QtWidgets import QScrollArea, QSlider
        from ..converter import ASPECTS
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(0, 0, 0, 0)
        self.e_crop = QComboBox()
        self.e_crop.addItem("Keep", "")
        for a in ASPECTS:
            self.e_crop.addItem(f"Crop to {a}", a)
        self.e_pad = QComboBox()
        self.e_pad.addItem("Keep", "")
        for a in ASPECTS:
            self.e_pad.addItem(f"Fit into {a} (black bars)", a)
        self.e_rot = QComboBox()
        for label, v in (("No rotation", 0), ("90° right", 90), ("180°", 180), ("90° left", 270)):
            self.e_rot.addItem(label, v)
        self.e_fh, self.e_fv = QCheckBox("Flip horizontal"), QCheckBox("Flip vertical")
        flips = QHBoxLayout()
        flips.addWidget(self.e_fh)
        flips.addWidget(self.e_fv)
        self.e_speed = QDoubleSpinBox(minimum=0.25, maximum=4.0, value=1.0, singleStep=0.25, suffix="×")
        self.e_bri = QDoubleSpinBox(minimum=-0.5, maximum=0.5, value=0.0, singleStep=0.05)
        self.e_con = QDoubleSpinBox(minimum=0.5, maximum=2.0, value=1.0, singleStep=0.05)
        self.e_sat = QDoubleSpinBox(minimum=0.0, maximum=3.0, value=1.0, singleStep=0.1)
        look = QHBoxLayout()
        for lbl, wdg in (("Bright", self.e_bri), ("Contrast", self.e_con), ("Colour", self.e_sat)):
            look.addWidget(QLabel(lbl))
            look.addWidget(wdg)
        self.e_fx = {k: QCheckBox(lbl) for k, lbl in (("grayscale", "Black && white"), ("sepia", "Sepia"),
                                                      ("sharpen", "Sharpen"), ("blur", "Blur"),
                                                      ("vignette", "Vignette"))}
        fx = QHBoxLayout()
        for c in self.e_fx.values():
            fx.addWidget(c)
        self.e_text = QLineEdit(placeholderText="Watermark text (optional)")
        self.e_pos = QComboBox()
        for p_ in ("bottom-right", "bottom-left", "top-right", "top-left", "center"):
            self.e_pos.addItem(p_.replace("-", " ").capitalize(), p_)
        self.e_size = QSpinBox(minimum=10, maximum=200, value=36, suffix=" px")
        self.e_op = QDoubleSpinBox(minimum=0.1, maximum=1.0, value=0.8, singleStep=0.1)
        self.e_color = QComboBox()
        for label, v in (("White", "ffffff"), ("Black", "000000"), ("Yellow", "ffd400"), ("Red", "ff3b30"),
                         ("Blue", "4f8cff")):
            self.e_color.addItem(label, v)
        wm = QHBoxLayout()
        for wdg in (self.e_pos, self.e_size, QLabel("Opacity"), self.e_op, self.e_color):
            wm.addWidget(wdg)
        self.e_img = QLineEdit(placeholderText="Logo image (PNG with transparency works best)")
        ib = QToolButton(icon=theme.icon("image-outline"))
        ib.setToolTip("Choose a picture")            # (Phase 63: no button without a word)
        ib.clicked.connect(self._pick_logo)
        self.e_scale = QDoubleSpinBox(minimum=0.05, maximum=0.8, value=0.18, singleStep=0.02)
        il = QHBoxLayout()
        il.addWidget(self.e_img)
        il.addWidget(ib)
        il.addWidget(QLabel("Size"))
        il.addWidget(self.e_scale)
        self.e_quality = QComboBox()
        for label, v in (("High quality", "high"), ("Medium", "medium"), ("Small file", "small")):
            self.e_quality.addItem(label, v)
        f.addRow("Crop", self.e_crop)
        f.addRow("Aspect ratio", self.e_pad)
        f.addRow("Rotate", self.e_rot)
        f.addRow("", flips)
        f.addRow("Speed", self.e_speed)
        f.addRow("Adjust", look)
        f.addRow("Filters", fx)
        f.addRow("Text", self.e_text)
        f.addRow("", wm)
        f.addRow("Logo", il)
        f.addRow("Quality", self.e_quality)
        # preview
        self.e_at = QSlider(Qt.Horizontal)
        self.e_at.setRange(0, 100)
        self.e_at.setValue(10)
        pbtn = QPushButton(theme.icon("eye-outline"), "Preview")
        pbtn.clicked.connect(self._edit_preview)
        prow = QHBoxLayout()
        prow.addWidget(QLabel("Frame"))
        prow.addWidget(self.e_at, 1)
        prow.addWidget(pbtn)
        f.addRow(prow)
        self.e_preview = QLabel("Add a video, then press Preview to see the result", objectName="hint")
        self.e_preview.setAlignment(Qt.AlignCenter)
        self.e_preview.setMinimumHeight(170)
        f.addRow(self.e_preview)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setWidget(w)
        return area

    def _pick_logo(self):
        p, _ = QFileDialog.getOpenFileName(self, "Logo image", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if p:
            self.e_img.setText(p)

    def edit_options(self) -> dict:
        o = {"crop": self.e_crop.currentData(), "pad_aspect": self.e_pad.currentData(),
             "rotate": self.e_rot.currentData(), "flip_h": self.e_fh.isChecked(), "flip_v": self.e_fv.isChecked(),
             "speed": self.e_speed.value(), "brightness": self.e_bri.value(), "contrast": self.e_con.value(),
             "saturation": self.e_sat.value(), "wm_text": self.e_text.text(), "wm_pos": self.e_pos.currentData(),
             "wm_size": self.e_size.value(), "wm_opacity": self.e_op.value(), "wm_color": self.e_color.currentData(),
             "wm_image": self.e_img.text().strip(), "wm_scale": self.e_scale.value(),
             "quality": self.e_quality.currentData()}
        o.update({k: c.isChecked() for k, c in self.e_fx.items()})
        return o

    def _edit_preview(self):
        from PySide6.QtGui import QPixmap
        from ..converter import preview_frame, probe_media
        files = self.files.files()
        if not files:
            self.e_preview.setText("Add a video first")
            return
        src = (self.files.currentItem().text() if self.files.currentItem() else files[0])
        if not os.path.exists(src):
            self.e_preview.setText("That video no longer exists")
            return
        opts = self.edit_options()
        frac = self.e_at.value() / 100
        self._e_token = getattr(self, "_e_token", 0) + 1
        token, self._e_src = self._e_token, src
        self.e_preview.setText("Rendering preview…")

        def work():
            dur = probe_media(src).duration or 1
            return preview_frame(src, opts, at=dur * frac)

        def show(png):
            if token != self._e_token:
                return                           # the video was removed meanwhile
            pm = QPixmap()
            pm.loadFromData(png)
            self.e_preview.setPixmap(pm.scaled(max(200, self.e_preview.width()), 240, Qt.KeepAspectRatio,
                                               Qt.SmoothTransformation))
        run_in_thread(work, show, lambda e: token == self._e_token and
                      self.e_preview.setText(f"Preview failed: {e[:200]}"))

    def _check_preview_source(self, *_):
        """The preview goes when its video leaves the list (Remove, Clear, converted) or is deleted."""
        src = getattr(self, "_e_src", "")
        if src and (src not in self.files.files() or not os.path.exists(src)):
            self._e_src = ""
            self._e_token = getattr(self, "_e_token", 0) + 1
            self.e_preview.setPixmap(QPixmap())
            self.e_preview.setText("Add a video, then press Preview to see the result")

    def _gpu_found(self, encs):
        from ..converter import gpu_summary
        if encs:                                    # (Phase 95: the same words as Settings and About)
            txt = f"Graphics card: {gpu_summary(encs)}"
            txt += " (on)" if self.s.use_gpu else " (off in Settings → After download)"
            self.gpu_label.setText(txt)
            self.gpu_label.setStyleSheet(f"color:{theme.OK}")
        else:
            self.gpu_label.setText(f"Graphics card: {gpu_summary()}")

    # -------------------------------------------------------------- actions
    def add_files(self, paths):
        self.files.add_files(paths)

    def select_file(self, path):
        for i in range(self.files.count()):
            if self.files.item(i).text() == path:
                self.files.setCurrentRow(i)

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Add files", "", MEDIA_FILTER)
        self.files.add_files(paths)

    def _move(self, d):
        r = self.files.currentRow()
        if r < 0:
            return
        n = max(0, min(self.files.count() - 1, r + d))
        it = self.files.takeItem(r)
        self.files.insertItem(n, it)
        self.files.setCurrentRow(n)

    def _browse_out(self):
        d = QFileDialog.getExistingDirectory(self, "Output folder", self.out.text())
        if d:
            self.out.setText(d)

    def _options(self, op) -> dict:
        if op == "compress":
            o = {"height": self.c_height.currentData() or None, "hevc": self.c_hevc.isChecked()}
            if self.c_size_rb.isChecked():
                o["target_mb"] = self.c_size.value()
            else:
                o["quality"] = self.c_quality.currentData()
            return o
        if op == "trim":
            parse_time(self.t_start.text())
            parse_time(self.t_end.text())
            return {"start": self.t_start.text().strip() or 0, "end": self.t_end.text().strip() or None,
                    "accurate": self.t_acc.isChecked()}
        if op == "merge":
            return {"fast": self.m_fast.isChecked()}
        if op == "extract_audio":
            return {"audio_format": self.a_fmt.currentData()}
        if op == "resize":
            return {"height": self.r_height.currentData()}
        if op == "edit":
            return self.edit_options()
        if op == "subtitles":
            return self.subs_options()
        if op == "gif":
            parse_time(self.g_start.text())
            parse_time(self.g_end.text())
            return {"start": self.g_start.text().strip() or None, "end": self.g_end.text().strip() or None,
                    "width": self.g_width.value(), "fps": self.g_fps.value()}
        return {}

    def _start(self):
        files = self.files.files()
        op = self.op.currentData()
        if not files:
            QMessageBox.information(self, "Converter", "Add at least one file.")
            return
        if op == "merge" and len(files) < 2:
            QMessageBox.information(self, "Converter", "Merging needs at least two files.")
            return
        try:
            opts = self._options(op)
        except ValueError as e:
            QMessageBox.warning(self, "Converter", str(e))
            return
        out = self.out.text().strip()
        self.q.add_batch(files, op, self.preset.currentData(), opts, out)
        self.files.clear()

    # Phase 88: what each queue button needs (the same checks the buttons make when clicked)
    _JOB_NEEDS = {
        "Open": (lambda self: any(j.status == "completed" or (j.status == "failed" and j.error)
                                  for j in self._selected_jobs()), "Select a finished job in the queue first"),
        "Show in folder": (lambda self: any(j.status == "completed" and j.output for j in self._selected_jobs()),
                           "Select a finished job in the queue first"),
        "Cancel": (lambda self: any(j.status not in ("completed", "failed", "canceled")
                                    for j in self._selected_jobs()), "Select a waiting or running job first"),
        "Retry": (lambda self: any(j.status in ("failed", "canceled") for j in self._selected_jobs()),
                  "Select a failed or cancelled job first"),
        "Remove": (lambda self: bool(self._selected_jobs()), "Select a job in the queue first"),
        "Clear finished": (lambda self: any(j.status in ("completed", "canceled") for j in self.q.list_jobs()),
                           "Nothing has finished yet"),
    }

    def _selected_jobs(self):
        ids = {self.table.item(i.row(), 0).data(Qt.UserRole) for i in self.table.selectionModel().selectedRows()}
        return [j for j in self.q.list_jobs() if j.id in ids]

    def _open(self, folder: bool):
        from PySide6.QtWidgets import QMessageBox
        from .files import open_file, show_in_folder
        jobs = self._selected_jobs()
        if not jobs:
            QMessageBox.information(self, "Queue", "Select a finished job in the queue first.")
            return
        j = jobs[0]
        if j.status == "failed" and j.error and not folder:       # Phase 83: what went wrong, and what helps
            from .fixes import help_box
            h = explain.explain(j.error)
            if h:
                help_box(self, h, {"retry": lambda: self.q.retry(j.id)}, j.title)
                return
        if not j.output or j.status != "completed":
            QMessageBox.information(self, "Queue", f"“{j.title}” hasn't finished yet – there's nothing to open.")
            return
        (show_in_folder if folder else open_file)(self, j.output)

    def _cancel(self):
        for j in self._selected_jobs():
            self.q.cancel(j.id)

    def _retry(self):
        for j in self._selected_jobs():
            self.q.retry(j.id)

    def _remove(self):
        for j in self._selected_jobs():
            self.q.remove(j.id)

    def _clear(self):
        self.q.clear_finished()

    # ---------------------------------------------------------------- table
    def rebuild(self):
        jobs = self.q.list_jobs()
        self.table.setRowCount(len(jobs))
        self.rows = {}
        for r, j in enumerate(jobs):
            self.rows[j.id] = r
            name = QTableWidgetItem(j.title)
            name.setData(Qt.UserRole, j.id)
            name.setToolTip("\n".join(j.inputs))
            self.table.setItem(r, 0, name)
            bar = QProgressBar()
            bar.setRange(0, 1000)
            self.table.setCellWidget(r, 1, bar)
            self.table.setItem(r, 2, QTableWidgetItem())
            self.table.setItem(r, 3, QTableWidgetItem())
        self.tick()

    def tick(self):
        if getattr(self, "_e_src", "") and not os.path.exists(self._e_src):
            self._check_preview_source()          # deleted in Explorer
        jobs = {j.id: j for j in self.q.list_jobs()}
        if set(jobs) != set(self.rows):
            self.rebuild()
            return
        for jid, r in self.rows.items():
            j = jobs[jid]
            bar = self.table.cellWidget(r, 1)
            if bar:
                bar.setValue(int(j.progress * 10))
                bar.setFormat(f"{j.progress:.0f}%")
            st = self.table.item(r, 2)
            st.setText(j.status.capitalize())
            st.setForeground(QColor(theme.STATUS_COLORS.get(j.status, theme.TEXT)))
            h = explain.explain(j.error) if j.error else None           # Phase 83: in plain words
            st.setToolTip(f"{h.title} – {h.text}\n\nDetails: {j.error}" if h else j.error)
            out = self.table.item(r, 3)
            out.setText(os.path.basename(j.output) if j.output else "")
            if j.error:
                out.setText(f"{h.title} – double-click for what helps" if h else j.error.splitlines()[-1][:160])
                out.setToolTip(st.toolTip())
                out.setForeground(QColor(theme.ERR))
            else:
                out.setForeground(QColor(theme.MUTED if j.output and j.status == "completed" and
                                         not os.path.exists(j.output) else theme.TEXT))
                if j.output and j.status == "completed" and not os.path.exists(j.output):
                    out.setText(os.path.basename(j.output) + "  (moved or deleted)")
