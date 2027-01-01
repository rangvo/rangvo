"""Link Grabber page: find downloadable things on a page, a whole site, a playlist, a pasted list
or the clipboard (links collect here, JDownloader-style), preview, filter, pick, download."""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QSpinBox,
                               QSplitter, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout,
                               QWidget, QWidgetAction)

from ..config import Settings
from ..engine.media_engine import FORMAT_PRESETS
from ..grabber import (GrabbedLink, GrabError, fetch_preview, fill_sizes, grab_page, links_from_file,
                       links_from_list, links_from_text,
                       playlist_fields)
from ..manager import DownloadManager
from ..models import Kind
from ..spider import SpiderOptions, crawl
from ..take import choose
from ..utils import CATEGORY_NAMES, category_for, extract_urls, human_size
from . import theme
from .bridge import run_in_thread
from .download_button import DownloadButton

TYPE_LABEL = {"media": "Video (site)", "torrent": "Torrent", "gallery": "Image gallery"}
KIND_ICON = {"media": "movie-open-outline", "torrent": "magnet", "gallery": "image-multiple-outline"}
SITE_PAGES = 50                 # Phase 142 (his word): a site is read through his browser, one page after another
C_NAME, C_TYPE, C_SIZE, C_DIM, C_FROM, C_LINK = range(6)


class _Seen:
    """What the browser knew about a video pointed at (the preview needs no second question to the site)."""

    def __init__(self, title: str, duration: int, size: int, thumbnail: str):
        self.title, self.duration, self.size, self.thumbnail = title, duration, size, thumbnail
        self.heights: list = []
        self.uploader = ""


class GrabberTab(QWidget):
    count_changed = Signal(int)

    def __init__(self, manager: DownloadManager, settings: Settings, parent=None):
        super().__init__(parent)
        self.m = manager
        self.s = settings
        self._text_test = lambda text: True
        self.links: list[GrabbedLink] = []
        self.cookies = ""
        self.cookie_url = ""
        self._spider_stop: threading.Event | None = None

        # ---- mode + input
        self.mode_page = QRadioButton("Page, playlist or list of links")
        self.mode_site = QRadioButton("Whole website (site spider)")
        self.mode_page.setChecked(True)
        mg = QButtonGroup(self)
        mg.addButton(self.mode_page)
        mg.addButton(self.mode_site)
        self.mode_site.toggled.connect(self._mode_changed)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("https://example.com/downloads   •   a YouTube playlist   •   "
                                      "or paste many links / DOIs / magnet links")
        self.input.setFixedHeight(62)
        self.grab_btn = QPushButton(theme.icon("magnify-scan", "ON_ACCENT"), "Grab", objectName="primary")
        self.grab_btn.clicked.connect(self.grab)
        self.stop_btn = QPushButton(theme.icon("stop"), "Stop")
        self.stop_btn.clicked.connect(self._stop_spider)
        self.stop_btn.hide()
        imp = QPushButton(theme.icon("file-import-outline"), "Import list…")
        imp.setToolTip("Load links from a .txt or .csv file")
        imp.clicked.connect(self._import)
        clr = QPushButton(theme.icon("broom"), "Clear list")
        clr.setToolTip("Clear list")
        clr.clicked.connect(self.clear)
        # Phase 95 (the owner: a court order on CaseMine – "pasted in Link Grabber, it can't extract the text"):
        # the page itself saved as a PDF, as the browser shows it (pages that build their text with scripts too)
        self.page_pdf = QPushButton(theme.icon("file-pdf-box"), "Save this page as PDF")
        self.page_pdf.setToolTip("Save the page as PDF")
        self.page_pdf.clicked.connect(self.save_page_pdf)
        # Phase 104 (the owner: "the Grabber reading a page through the browser extension"): the page opened by your
        # browser in the background – pages built by scripts and pages behind your login give their real links
        self.browser_link = None                     # (udp.browser_link.BrowserLinks – set at start-up)
        self.browser_btn = QPushButton(theme.icon("web"), "Through my browser")
        self.browser_btn.setToolTip("Grab as your browser shows it")
        self.browser_btn.clicked.connect(self.grab_via_browser)
        self.browser_btn.hide()
        # Phase 142: "Take exactly this" – one file or video, pointed at on the page in the browser
        self.take_btn = QPushButton(theme.icon("cursor-default-click-outline"), "Take exactly this")
        self.take_btn.setToolTip("Point at one file or video in your browser")
        self.take_btn.clicked.connect(self.point)
        self._pointed: set[str] = set()              # the rows that came this way
        top = QHBoxLayout()
        top.addWidget(self.mode_page)
        top.addWidget(self.mode_site)
        top.addStretch()
        for w in (imp, clr, self.page_pdf, self.stop_btn, self.browser_btn, self.take_btn, self.grab_btn):
            top.addWidget(w)

        # ---- spider options
        self.site_box = QFrame(objectName="card")
        g = QGridLayout(self.site_box)
        self.depth = QSpinBox(minimum=0, maximum=6, value=2, prefix="Depth ")
        self.depth.setToolTip("Link depth")
        self.max_pages = QSpinBox(minimum=1, maximum=SITE_PAGES, value=SITE_PAGES, suffix=" pages max")   # (Phase 142)
        self.same_site = QCheckBox("Same site only")
        self.same_site.setChecked(True)
        self.in_folder = QCheckBox("Stay inside this folder")
        self.robots = QCheckBox("Respect robots.txt")
        self.robots.setChecked(True)
        g.addWidget(self.depth, 0, 0)
        g.addWidget(self.max_pages, 0, 1)
        g.addWidget(self.same_site, 0, 2)
        g.addWidget(self.in_folder, 0, 3)
        g.addWidget(self.robots, 0, 4)
        self.site_types: dict[str, QCheckBox] = {}
        for i, cat in enumerate(CATEGORY_NAMES):
            c = QCheckBox(cat)
            c.setChecked(cat in ("Documents", "eBooks"))
            self.site_types[cat] = c
            g.addWidget(c, 1, i % 5) if i < 5 else g.addWidget(c, 2, i % 5)
        self.site_box.hide()

        # ---- filters
        self.status = QLabel("", objectName="hint")
        self.filter = QComboBox()
        self.filter.addItem("All types", "")
        self.filter.addItem("Videos (sites)", "media")
        self.filter.addItem("Torrents", "torrent")
        self.filter.addItem("Image galleries", "gallery")
        for c in CATEGORY_NAMES:
            self.filter.addItem(c, c)
        self.filter.currentIndexChanged.connect(self._apply_filter)
        self.images = QCheckBox("Include images")
        self.images.toggled.connect(self._images_toggled)
        self.min_w = QSpinBox(minimum=0, maximum=20000, value=0, prefix="width ", suffix=" px", singleStep=50)
        self.min_h = QSpinBox(minimum=0, maximum=20000, value=0, prefix="height ", suffix=" px", singleStep=50)
        self.img_fmt = QComboBox()
        for label, v in (("Any format", ""), ("JPG", "JPEG"), ("PNG", "PNG"), ("WebP", "WEBP"), ("GIF", "GIF"),
                         ("AVIF", "AVIF"), ("SVG", "SVG")):
            self.img_fmt.addItem(label, v)
        for w in (self.min_w, self.min_h):
            w.valueChanged.connect(self._apply_filter)
        self.img_fmt.currentIndexChanged.connect(self._apply_filter)
        for w in (self.min_w, self.min_h, self.img_fmt):
            w.setToolTip("Image filters")
        self.text = QLineEdit(placeholderText="Filter: words to keep · -words to hide · re:expression")
        self.text.setToolTip("Filter")
        self.text.setClearButtonEnabled(True)
        self.text.setMinimumWidth(170)
        self.text.textChanged.connect(self._apply_filter)
        self.max_mb = QSpinBox(minimum=0, maximum=1_000_000, value=0, prefix="max ", suffix=" MB",
                               specialValueText="any size", singleStep=10)
        self.max_mb.setToolTip("Largest size")
        self.max_mb.setMaximumWidth(120)
        self.max_mb.valueChanged.connect(self._apply_filter)
        self.presets = QComboBox()
        self.presets.setToolTip("Saved filter settings")
        self._fill_presets()
        self.presets.activated.connect(self._use_preset)
        save_p = QToolButton(text="Save filter…")
        save_p.clicked.connect(self._save_preset)
        sel_all = QToolButton(text="Select all")
        sel_all.clicked.connect(lambda: self._check_all(True))
        sel_none = QToolButton(text="Select none")
        sel_none.clicked.connect(lambda: self._check_all(False))
        self.check_btn = QPushButton(theme.icon("scale-balance"), "Check sizes")
        self.check_btn.clicked.connect(self.check_sizes)
        from . import ready                                 # Phase 88: the "not available yet" rule
        for w in (sel_all, sel_none, self.check_btn):
            ready.needs(w, lambda: self.table.rowCount() > 0, "Look at a page first")
        # Phase 102 (the owner: "merge the two stacked filter rows into a single clean toolbar row"): the picture
        # filters (smallest width / height, format) live in one "Picture size" button
        self.pic_b = QToolButton(text="Picture size")
        self.pic_b.setIcon(theme.icon("image-size-select-large"))
        self.pic_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.pic_b.setToolTip("Smallest size and format of pictures")
        self.pic_b.setPopupMode(QToolButton.InstantPopup)
        pic_menu = QMenu(self)
        holder = QWidget()
        pf = QFormLayout(holder)
        pf.setContentsMargins(10, 8, 10, 8)
        pf.addRow("At least", self.min_w)
        pf.addRow("", self.min_h)
        pf.addRow("Format", self.img_fmt)
        wa = QWidgetAction(pic_menu)
        wa.setDefaultWidget(holder)
        pic_menu.addAction(wa)
        self.pic_b.setMenu(pic_menu)
        for w in (self.min_w, self.min_h):
            w.valueChanged.connect(lambda _v: self._pic_label())
        self.img_fmt.currentIndexChanged.connect(lambda _i: self._pic_label())
        self.images.toggled.connect(lambda on: self.pic_b.setEnabled(on))
        self.pic_b.setEnabled(self.images.isChecked())
        bar = QHBoxLayout()
        for w in (QLabel("Show"), self.filter):
            bar.addWidget(w)
        bar.addWidget(self.text, 1)
        for w in (self.max_mb, self.images, self.pic_b, sel_all, sel_none):
            bar.addWidget(w)
        # Phase 88 (the owner's clutter check): saved filters and "Save filter…" in one "Filters" menu; Select all /
        # none became one tick box in the table's header (beside "Name")
        self.filters_b = QToolButton(text="Filters")
        self.filters_b.setIcon(theme.icon("filter-variant"))
        self.filters_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.filters_b.setToolTip("Saved filters")
        self.filters_b.setPopupMode(QToolButton.InstantPopup)
        self.filters_menu = QMenu(self)
        self.filters_menu.aboutToShow.connect(self._fill_filters_menu)
        self.filters_b.setMenu(self.filters_menu)
        self._save_p = save_p
        for w in (self.presets, save_p, sel_all, sel_none):
            w.hide()
        for w in (self.presets, save_p, self.filters_b, self.check_btn):
            bar.addWidget(w)

        self._narrow_btns = [imp, clr, self.page_pdf, self.pic_b, self.filters_b]      # Phase 138 (_fit_width)
        self._narrow_words = {b: b.text() for b in (imp, clr, self.page_pdf)}
        self._narrow = False

        # ---- table + preview
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Name", "Type", "Size", "Dimensions", "Found in", "Link"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(C_NAME, QHeaderView.Stretch)
        h.setSectionResizeMode(C_LINK, QHeaderView.Stretch)
        for c, w in ((C_TYPE, 110), (C_SIZE, 85), (C_DIM, 95), (C_FROM, 85)):
            h.resizeSection(c, w)
        self.table.itemSelectionChanged.connect(self._preview)
        self.all_tick = QCheckBox(self.table.horizontalHeader().viewport())     # (Phase 88: tick all / none)
        self.all_tick.setToolTip("Tick all")
        self.all_tick.setTristate(False)
        self.all_tick.clicked.connect(lambda on: self._check_all(on))
        self.all_tick.move(8, max(0, (self.table.horizontalHeader().sizeHint().height() - 18) // 2))
        self.table.setHorizontalHeaderItem(C_NAME, QTableWidgetItem("      Name"))
        self.table.itemChanged.connect(lambda _it: self._all_tick_look())
        self.table.itemChanged.connect(lambda _it: self.now.following and self._any_ticked() and self.now.let_go())
        from .empty_note import EmptyNote
        from .row_hover import RowHover
        self.hover = RowHover(self.table)
        self.empty_note = EmptyNote(self.table, "link-variant", "No links yet – paste a page's address above", "Paste",
                                    lambda: (self.input.setFocus(), self.input.paste()))
        self.preview_img = QLabel("Select an item to preview it", objectName="hint")
        self.preview_img.setAlignment(Qt.AlignCenter)
        self.preview_img.setMinimumSize(220, 180)
        self.preview_img.setProperty("room", True)          # (Phase 141: pure grey around a picture)
        self.preview_info = QLabel("", objectName="hint")
        self.preview_info.setWordWrap(True)
        self.pv = pv = QFrame(objectName="card")
        pl = QVBoxLayout(pv)
        pl.addWidget(QLabel("Preview"))
        pl.addWidget(self.preview_img, 1)
        pl.addWidget(self.preview_info)
        split = QSplitter()
        split.addWidget(self.table)
        split.addWidget(pv)
        split.setSizes([780, 260])
        self._preview_token = 0                  # a picture that arrives late for an old selection is ignored
        self.preview_btn = QToolButton(text="Preview")
        self.preview_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.preview_btn.setCheckable(True)
        self.preview_btn.setChecked(settings.grabber_preview)
        self.preview_btn.setToolTip("Preview")
        self.preview_btn.toggled.connect(self._preview_toggled)
        pv.setVisible(settings.grabber_preview)
        self.preview_btn.setIcon(theme.icon("eye-outline" if settings.grabber_preview else "eye-off-outline"))
        bar.addWidget(self.preview_btn)

        # ---- bottom
        self.quality = QComboBox()
        for key, (label, _a, _h) in FORMAT_PRESETS.items():
            self.quality.addItem(label, key)
        self.quality.setCurrentIndex(max(0, self.quality.findData(settings.media_format)))
        self.folder = QLineEdit(placeholderText="Automatic folder")
        fbtn = QToolButton(icon=theme.icon("folder-outline"))
        fbtn.setToolTip("Download folder")
        fbtn.clicked.connect(self._browse)
        self.later = QPushButton(theme.icon("playlist-plus"), "Add to queue")
        self.later.clicked.connect(lambda: self.download(False))
        self.now = DownloadButton("Download selected")
        self.now.clicked.connect(lambda: self.now.take_click() or self.download(True))
        self.now.let_free.connect(self._now_free)
        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("Video quality"))
        bottom.addWidget(self.quality)
        bottom.addWidget(self.folder, 1)
        bottom.addWidget(fbtn)
        bottom.addWidget(self.later)
        bottom.addWidget(self.now)
        # (Phase 139: they looked ready over an empty list; 141: while it follows downloads the button works too)
        ready.needs(self.take_btn, self.linked_browser, "Needs the Rangvo extension, in an open browser")
        ready.needs(self.later, self._any_ticked, "Tick a link first")
        ready.needs(self.now, lambda: self.now.following or self._any_ticked(), "Tick a link first")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(top)
        lay.addWidget(self.input)
        lay.addWidget(self.site_box)
        lay.addLayout(bar)
        lay.addWidget(self.status)
        lay.addWidget(split, 1)
        lay.addLayout(bottom)

    # ------------------------------------------------------------ input
    def _pic_label(self) -> None:
        """The Picture size button says what it filters by ("≥ 800×600 px · JPG")."""
        w, h, f = self.min_w.value(), self.min_h.value(), self.img_fmt.currentText()
        bits = []
        if w and h:
            bits.append(f"≥ {w}×{h} px")
        elif w or h:
            bits.append(f"≥ {w} px wide" if w else f"≥ {h} px tall")
        if self.img_fmt.currentData():
            bits.append(f)
        self.pic_b.setText(" · ".join(bits) if bits else "Picture size")

    def _images_toggled(self, on: bool):
        # images are only collected when asked for: re-read the page once if needed
        if on and self.mode_page.isChecked() and len(extract_urls(self.input.toPlainText())) == 1 \
                and not any(l.category == "Images" for l in self.links):
            self.grab()
        else:
            self._apply_filter()

    def _mode_changed(self, site: bool):
        self.site_box.setVisible(site)
        self.grab_btn.setText("Crawl site" if site else "Grab")
        self._sync_browser_btn()

    def set_input(self, text: str, auto: bool = True, cookies: str = "", links: list | None = None,
                  images: bool = False):
        self.cookies = cookies
        self.cookie_url = (text.strip().splitlines() or [""])[0] if cookies else ""   # (whose login – Phase 26)
        self.mode_page.setChecked(True)
        self.input.setPlainText(text)
        if images:
            self.images.blockSignals(True)
            self.images.setChecked(True)
            self.images.blockSignals(False)
            self.filter.setCurrentIndex(self.filter.findData("Images"))
            if not self.min_w.value():
                self.min_w.setValue(100)                    # skip icons/thumbnails by default
                self.min_h.setValue(100)
        if links:
            include = self.images.isChecked()
            self.status.setText("Reading links from your browser…")
            run_in_thread(lambda: links_from_list(links, text, include), self._show, self._fail)
        elif auto:
            self.grab()

    def add_links(self, links: list[GrabbedLink]) -> int:
        """Collect more links (clipboard, extension) without losing the ones already listed."""
        have = {l.url for l in self.links}
        new = [l for l in links if l.url not in have]
        if new:
            self._show(self.links + new, check=bool(new))
        return len(new)

    # ---- Phase 138: a small window – the rows' lesser buttons become icons (their names on hover)
    NARROW_MIN = 840

    def minimumSizeHint(self):
        h = super().minimumSizeHint()
        return QSize(min(h.width(), self.NARROW_MIN), h.height())

    def event(self, e):
        done = super().event(e)
        if e.type() in (QEvent.Resize, QEvent.LayoutRequest) and hasattr(self, "_narrow_btns"):
            self._fit_width()
        return done

    def _fit_width(self) -> None:
        if not self._narrow:
            self._words_need = super().minimumSizeHint().width()     # (with every word shown)
        narrow = self.width() < self._words_need
        if narrow == self._narrow:
            return
        self._narrow = narrow
        for b in self._narrow_btns:
            if b in self._narrow_words:
                b.setText("" if narrow else self._narrow_words[b])
            else:
                b.setToolButtonStyle(Qt.ToolButtonIconOnly if narrow else Qt.ToolButtonTextBesideIcon)

    def clear(self):
        self._new_gen()                          # a grab / crawl still running no longer fills the list
        if getattr(self, "_spider_stop", None):
            self._spider_stop.set()
        self.stop_btn.hide()
        self.grab_btn.setEnabled(True)
        self.links = []
        self._fill()
        self.clear_preview()
        self.status.setText("")
        self.count_changed.emit(0)

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import links", "", "Link lists (*.txt *.csv *.html *.htm);;All files (*)")
        if path:
            self.import_list(path)

    def import_list(self, path: str) -> None:
        """(30 Dec 2026: also a list dropped on the page)"""
        n = self.add_links(links_from_file(path))
        self.status.setText(f"Imported {n} new link(s) from {os.path.basename(path)}")

    def save_page_pdf(self):
        """The page in the box (one web address) goes to Downloads as a PDF of the page: its article when it has
        one, else the whole page printed as the browser shows it."""
        from ..models import Kind
        urls = [u for u in extract_urls(self.input.toPlainText()) if u.lower().startswith(("http://", "https://"))]
        if len(urls) != 1:
            self.status.setText("Paste one web page's address first.")
            return
        self.m.add(urls[0], start_now=True, kind=Kind.ARTICLE.value, article_format="pdf",
                   save_dir=self.folder.text().strip() or None, cookies=self.cookies,
                   cookie_url=self.cookie_url if self.cookies else "")
        self.status.setText("Saving the page as PDF – see Downloads.")

    def linked_browser(self) -> str:
        """The browser the extension links to the app ("Chrome", "Edge" …), "" when none is."""
        try:
            names = self.browser_link.browsers() if self.browser_link is not None else []
        except Exception:  # noqa: BLE001
            names = []
        return names[0] if names else ""

    # ------------------------------------------------------------ "Take exactly this" (Phase 142)
    def point(self) -> None:
        """The page comes to the front in the browser, ready to point (no address: the tab looked at last)."""
        urls = extract_urls(self.input.toPlainText().strip())
        name, link = self.linked_browser() or "your browser", self.browser_link
        self.status.setToolTip("")
        self.status.setText(f"Point at the file or video in {name}. Esc stops.")
        run_in_thread(lambda: link.pick(urls[0] if urls else ""), lambda why: why and self._fail(why), self._fail)

    def take(self, req: dict, on_item=None, folder: str = "") -> None:
        """The one thing the person pointed at: a row of its own, downloading at once with the quality and folder chosen
        here. `on_item(item)`: told which download it became."""
        run_in_thread(lambda: choose(req, self.m.detect_kind), lambda t: self._taken(req, t, on_item, folder), self._fail)

    def _taken(self, req: dict, t, on_item=None, folder: str = "") -> None:
        media = t.kind == Kind.MEDIA.value
        row = GrabbedLink(t.url, t.name, "Video" if media or req["kind"] == "video" else "Images" if req["kind"] == "image"
                          else category_for(t.filename or t.name), t.kind, "pointed", size=req["size"] or None)
        fields = {**t.fields, "save_dir": folder or self.folder.text().strip() or None, "filename": t.filename}
        if media:
            fields.update(media_format=self.quality.currentData(), media_title=req["name"], thumb_url=t.picture,
                          duration=float(req["length"]))
        with self.m.lock:                                # (pointed at twice: the download that runs already)
            item = next((i for i in self.m.items.values() if i.url == t.url and
                         i.status in ("queued", "downloading", "processing")), None)
        if item is None:
            item = self.m.add(t.url, start_now=True, kind=t.kind, **fields)
        if t.picture:
            self.__dict__.setdefault("_media_cache", {})[t.url] = _Seen(t.name, req["length"], req["size"], t.picture)
        self._sync_checks()
        known = self.m.items                             # (what was pointed at before and is finished leaves the list)
        busy = {i.url for i in known.values() if i.status not in ("completed",)}
        kept = [x for x in self.links if x.url != t.url and not (x.source == "pointed" and x.url not in busy)]
        self._pointed = {t.url} | {x.url for x in kept if x.source == "pointed"}
        self.links = [row, *kept]
        self._fill()
        self.count_changed.emit(len(self.links))
        self.table.selectRow(0)
        what = {"video": "video", "image": "picture"}.get(req["kind"], "file")
        self.status.setToolTip("")
        self.status.setText(f"Taken from {req['browser'] or 'your browser'}: the one {what} you pointed at")
        self.now.follow([i for i in known.values() if i.url in self._pointed and i.status != "completed"] or [item], self.m)
        if on_item is not None:
            on_item(item)

    def _now_free(self) -> None:
        """The downloads the main button followed are done: the rows pointed at are no longer ticked (a second click would
        fetch them again)."""
        self.now.set_ready("Download selected")
        for r, x in enumerate(self.links):
            if x.url in self._pointed and r < self.table.rowCount():
                x.checked = False
                self.table.item(r, C_NAME).setCheckState(Qt.Unchecked)
        self._pointed = set()

    def _sync_browser_btn(self) -> None:
        name = self.linked_browser()
        self.take_btn.setVisible(not self.mode_site.isChecked())
        self.browser_btn.setVisible(bool(name) and not self.mode_site.isChecked())
        if name:
            self.browser_btn.setText(f"Through {name}")

    def showEvent(self, e):
        super().showEvent(e)
        self._sync_browser_btn()

    def grab_via_browser(self, _checked: bool = False, refused_first: str = ""):
        """Phase 104: the page read by your browser (opened in a background tab and closed again). `refused_first`:
        the site had refused Rangvo itself (Phase 139), with that message."""
        urls = extract_urls(self.input.toPlainText().strip())
        if not urls:
            QMessageBox.information(self, "Link Grabber", "Paste the page's link first.")
            return
        url = urls[0]
        name = self.linked_browser() or "your browser"
        link = self.browser_link
        self.grab_btn.setEnabled(False)
        self.browser_btn.setEnabled(False)
        self.status.setText(f"The site refused Rangvo – reading the page through {name}…" if refused_first else
                            f"{name} is opening the page in the background…")
        include = self.images.isChecked()
        gen = self._new_gen()

        def work():
            res = link.read_page(url) if link is not None else None
            if not res:
                raise RuntimeError(f"{name} didn't hand the page over – is it open, with the Rangvo extension 1.7 "
                                   "or newer?")
            return res

        def done(res):
            self.browser_btn.setEnabled(True)
            if gen != self._gen:
                return
            if res.get("cookies"):
                self.cookies, self.cookie_url = res["cookies"], res["url"]
            if not res["links"]:
                self.grab_btn.setEnabled(True)
                self.status.setText(f"{name} found no links on that page.")
                return
            run_in_thread(lambda: links_from_list(res["links"], res["url"], include),
                          lambda r: gen == self._gen and shown(r),
                          lambda e: gen == self._gen and self._fail(e))

        def shown(r):
            self._show(r)
            if refused_first:
                self.status.setText(f"{len(r)} link(s) found, read through {name}")

        def fail(e):
            self.browser_btn.setEnabled(True)
            if gen == self._gen:
                self._fail(refused_first or str(e), plain=self._refused_text(url) if refused_first else "")

        run_in_thread(work, done, fail)

    def grab(self):
        text = self.input.toPlainText().strip()
        urls = extract_urls(text)
        if not urls:
            QMessageBox.information(self, "Link Grabber", "Paste a link or some text containing links.")
            return
        if self.mode_site.isChecked():
            return self._crawl(urls[0])
        self.grab_btn.setEnabled(False)
        self.status.setText("Grabbing…")
        include = self.images.isChecked()

        refused = []

        def work():
            if len(urls) == 1:
                try:
                    return grab_page(urls[0], self.s, include_images=include, cookies=self.cookies,
                                     cookie_url=self.cookie_url)
                except GrabError as e:
                    if e.kind == "refused":
                        refused.append(urls[0])
                    raise
            return links_from_text(text)

        gen = self._new_gen()

        def fail(e):
            if gen != self._gen:
                return
            if refused and self.linked_browser():        # Phase 139: what the button "Through Edge" does, by itself
                self.grab_via_browser(refused_first=str(e))
            elif refused:
                self._fail(str(e), plain=self._refused_text(refused[0]))
            else:
                self._fail(e)

        run_in_thread(work, lambda r: gen == self._gen and self._show(r), fail)

    @staticmethod
    def _refused_text(url: str) -> str:
        from urllib.parse import urlparse
        return (f"{urlparse(url).netloc or url} doesn't let programs read this page.\n\nOpen it in your browser, "
                "right-click the page and choose “Grab all links on this page” (the Rangvo extension).")

    def _new_gen(self) -> int:
        """Each grab / crawl gets a number; a result for an older one (after Clear list) is dropped."""
        self._gen = getattr(self, "_gen", 0) + 1
        return self._gen

    def _crawl(self, url: str):
        cats = {c for c, box in self.site_types.items() if box.isChecked()}
        opts = SpiderOptions(max_depth=self.depth.value(), max_pages=self.max_pages.value(),
                             same_site=self.same_site.isChecked(), path_prefix=self.in_folder.isChecked(),
                             respect_robots=self.robots.isChecked(), categories=cats,
                             include_images="Images" in cats or not cats)
        self._spider_stop = threading.Event()
        stop = self._spider_stop
        self.grab_btn.setEnabled(False)
        self.stop_btn.show()
        name = self.linked_browser()                 # Phase 142: read as the browser shows it, when one is linked
        how = f"Reading the site through {name}" if name else "Crawling"
        self.status.setText(how + "…")
        progress = {"v": 0, "f": 0}
        read = (lambda u: None if stop.is_set() else self.browser_link.read_page(u)) if name else None

        def prog(visited, found, page):
            progress.update(v=visited, f=found)

        gen = self._new_gen()

        def done(res):
            if gen != self._gen:
                return                               # (a newer crawl owns the Stop button now)
            self.stop_btn.hide()
            self.status.setText((f"Read {res.pages_visited} page(s) through {name}" if name else
                                 f"Read {res.pages_visited} page(s) without your browser (none is linked)")
                                + (f", {res.pages_skipped_robots} blocked by robots.txt" if res.pages_skipped_robots else "")
                                + f" · {len(res.links)} file(s) found")
            self._show(res.links, keep_status=True)

        def fail(msg):
            if gen == self._gen:
                self.stop_btn.hide()
                self._fail(msg)

        from PySide6.QtCore import QTimer
        t = QTimer(self, interval=500)
        t.timeout.connect(lambda: (self.status.setText(
            f"{how}… {progress['v']} page(s) read · {progress['f']} file(s) found") if not stop.is_set() else None)
            if self.stop_btn.isVisible() else t.stop())
        t.start()
        run_in_thread(lambda: crawl(url, self.s, opts, stop, prog, self.cookies, self.cookie_url, read), done, fail)

    def _stop_spider(self):
        if self._spider_stop:
            self._spider_stop.set()
        self.status.setText("Stopping…")

    def _fail(self, msg, plain: str = ""):
        """`plain` (Phase 139): the short words to show; `msg`, with the site's codes, stays in the tooltip."""
        self.grab_btn.setEnabled(True)
        first = (plain or msg).splitlines()[0] if msg else "Failed"
        self.status.setText(f"<span style='color:{theme.ERR}'>{first[:110]}{'…' if len(first) > 110 else ''}</span>")
        self.status.setToolTip(msg)
        QMessageBox.warning(self, "Link Grabber", plain or msg)

    def _show(self, links, check: bool = True, keep_status: bool = False):
        if not self.stop_btn.isVisible():
            self.grab_btn.setEnabled(True)
        self.links = links
        if not keep_status:
            self.status.setText(f"{len(links)} link(s) found")
        self._fill()
        self.count_changed.emit(len(links))
        if check and any(l.kind == Kind.HTTP.value and l.size is None for l in links) and len(links) <= 500:
            self.check_sizes()

    # ------------------------------------------------------------ table
    def _fill(self):
        sel = self._selected_link() if hasattr(self, "_preview_token") else None
        was = sel.url if sel else None
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setRowCount(len(self.links))
        for r, l in enumerate(self.links):
            name = QTableWidgetItem(theme.icon(KIND_ICON.get(l.kind, "file-outline"), theme.MUTED), l.name)
            name.setFlags(name.flags() | Qt.ItemIsUserCheckable)
            name.setCheckState(Qt.Checked if l.checked else Qt.Unchecked)
            name.setData(Qt.UserRole, r)
            size = human_size(l.size) if l.size is not None else ("…" if l.kind == "http" else "—")
            dim = f"{l.width}×{l.height}" if l.width else ""
            cells = [name, QTableWidgetItem(TYPE_LABEL.get(l.kind, l.category)), QTableWidgetItem(size),
                     QTableWidgetItem(dim), QTableWidgetItem(l.source), QTableWidgetItem(l.url)]
            cells[C_LINK].setForeground(QColor(theme.MUTED))
            cells[C_SIZE].setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            for c, it in enumerate(cells):
                self.table.setItem(r, c, it)
        self.table.blockSignals(False)
        row = next((r for r, l in enumerate(self.links) if l.url == was), -1) if was else -1
        if row >= 0:
            self.table.selectRow(row)                # the same link stays selected (and previewed)
        self._apply_filter()
        if hasattr(self, "_preview_token") and (row < 0 or self._selected_link() is None):
            self.clear_preview()

    def _passes(self, l: GrabbedLink) -> bool:
        if not self._text_test(f"{l.name} {l.url}"):
            return False
        if self.max_mb.value() and l.size and l.size > self.max_mb.value() * 1_000_000:
            return False
        key = self.filter.currentData()
        if key in ("media", "torrent", "gallery"):
            if l.kind != key:
                return False
        elif key and (l.kind != Kind.HTTP.value or l.category != key):
            return False
        if l.category == "Images" and l.kind == Kind.HTTP.value:
            if not self.images.isChecked() and l.source in ("img", "source", "page"):
                return False
            if l.width is not None:
                if l.width < self.min_w.value() or (l.height or 0) < self.min_h.value():
                    return False
            fmt = self.img_fmt.currentData()
            if fmt and l.fmt and l.fmt != fmt:
                return False
        return True

    def _apply_filter(self):
        from ..grabber import text_filter
        self._text_test = text_filter(self.text.text())
        QTimer.singleShot(0, self._all_tick_look)          # (Phase 88: the header's tick follows what is shown)
        shown = 0
        for r, l in enumerate(self.links):
            ok = self._passes(l)
            self.table.setRowHidden(r, not ok)
            shown += ok
        if self._selected_link() is None:
            self.table.clearSelection()
            self.clear_preview()
        has_images = any(l.category == "Images" for l in self.links)
        for w in (self.min_w, self.min_h, self.img_fmt):
            w.setVisible(has_images or self.images.isChecked())

    # ---- saved filters
    def _filter_state(self) -> dict:
        return {"type": self.filter.currentData(), "images": self.images.isChecked(), "min_w": self.min_w.value(),
                "min_h": self.min_h.value(), "fmt": self.img_fmt.currentData(), "text": self.text.text(),
                "max_mb": self.max_mb.value()}

    def _fill_presets(self):
        self.presets.blockSignals(True)
        self.presets.clear()
        self.presets.addItem("Saved filters…", None)
        for p in self.s.grabber_presets:
            if isinstance(p, dict) and p.get("name"):
                self.presets.addItem(p["name"], p)
        self.presets.addItem("Delete a saved filter…", "delete")
        self.presets.blockSignals(False)

    def _use_preset(self, i: int):
        p = self.presets.itemData(i)
        self.presets.setCurrentIndex(0)
        if p == "delete":
            from PySide6.QtWidgets import QInputDialog
            names = [x.get("name") for x in self.s.grabber_presets if isinstance(x, dict)]
            if names:
                name, ok = QInputDialog.getItem(self, "Delete a saved filter", "Filter", names, 0, False)
                if ok:
                    self.s.grabber_presets = [x for x in self.s.grabber_presets if x.get("name") != name]
                    self._save_settings()
            return
        if not isinstance(p, dict):
            return
        self.filter.setCurrentIndex(max(0, self.filter.findData(p.get("type", ""))))
        self.images.setChecked(bool(p.get("images")))
        self.min_w.setValue(int(p.get("min_w", 0)))
        self.min_h.setValue(int(p.get("min_h", 0)))
        self.img_fmt.setCurrentIndex(max(0, self.img_fmt.findData(p.get("fmt", ""))))
        self.text.setText(p.get("text", ""))
        self.max_mb.setValue(int(p.get("max_mb", 0)))
        self._apply_filter()

    def _save_preset(self):
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "Save filter", "Name for these filter settings")
        name = (name or "").strip()
        if not ok or not name:
            return
        self.s.grabber_presets = [x for x in self.s.grabber_presets if x.get("name") != name] + \
            [{"name": name, **self._filter_state()}]
        self._save_settings()

    def _save_settings(self):
        from .. import config
        config.save(self.s)
        self._fill_presets()

    def _fill_filters_menu(self):
        m = self.filters_menu
        m.clear()
        saved = [(i, self.presets.itemText(i)) for i in range(self.presets.count())
                 if isinstance(self.presets.itemData(i), dict)]
        for i, name in saved:
            m.addAction(name, lambda i=i: self._use_preset(i))
        if not saved:
            m.addAction("No saved filters yet").setEnabled(False)
        m.addSeparator()
        m.addAction(theme.icon("content-save-outline"), "Save these filters…", self._save_preset)
        d = m.addAction(theme.icon("delete-outline"), "Delete a saved filter…",
                        lambda: self._use_preset(self.presets.findData("delete")))
        d.setEnabled(bool(saved))

    def _all_tick_look(self):
        rows = [r for r in range(self.table.rowCount()) if not self.table.isRowHidden(r) and self.table.item(r, 0)]
        on = bool(rows) and all(self.table.item(r, 0).checkState() == Qt.Checked for r in rows)
        if self.all_tick.isChecked() != on:
            self.all_tick.setChecked(on)
        self.all_tick.setEnabled(bool(rows))

    def _any_ticked(self) -> bool:
        return any(self.table.item(r, 0) and self.table.item(r, 0).checkState() == Qt.Checked
                   and not self.table.isRowHidden(r) for r in range(self.table.rowCount()))

    def _check_all(self, on):
        for r in range(self.table.rowCount()):
            if not self.table.isRowHidden(r):
                self.table.item(r, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def _sync_checks(self):
        for r, l in enumerate(self.links):
            it = self.table.item(r, 0)
            if it:
                l.checked = it.checkState() == Qt.Checked

    def check_sizes(self):
        if not self.links:
            return
        self._sync_checks()
        self.check_btn.setEnabled(False)
        self.status.setText("Checking names, sizes and image dimensions…")
        links = self.links

        def done(_):
            self.check_btn.setEnabled(True)
            if links is self.links:
                self._fill()
                total = sum(l.size or 0 for l in links if l.kind == "http")
                self.status.setText(f"{len(links)} link(s) · {human_size(total)} in files")
            elif self.status.text().startswith("Checking"):
                self.status.setText(f"{len(self.links)} link(s)")      # (the list changed meanwhile)

        def fail(e):
            self.check_btn.setEnabled(True)
            if self.status.text().startswith("Checking"):
                self.status.setText(f"{len(self.links)} link(s) · sizes couldn't be checked")
        run_in_thread(lambda: fill_sizes(links, self.s, cookies=self.cookies, cookie_url=self.cookie_url), done, fail)

    def _preview_toggled(self, on: bool):
        from .. import config
        self.s.grabber_preview = on
        config.save(self.s)
        self.pv.setVisible(on)
        self.preview_btn.setIcon(theme.icon("eye-outline" if on else "eye-off-outline"))
        if on:
            self._preview()
        else:
            self.clear_preview()

    def clear_preview(self, text: str = "Select an item to preview it"):
        self._preview_token += 1
        self.preview_img.setPixmap(QPixmap())
        self.preview_img.setText(text)
        self.preview_info.setText("")

    def _selected_link(self) -> GrabbedLink | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        r = rows[0].row()
        if r >= len(self.links) or self.table.isRowHidden(r):
            return None
        return self.links[r]

    def _preview(self):
        """Preview of the selected link. When the selection is gone (Clear list, a new Grab, a filter that
        hides it, nothing selected) the old picture goes too."""
        l = self._selected_link()
        if l is None or not self.preview_btn.isChecked():
            self.clear_preview()
            return
        self._preview_token += 1
        token = self._preview_token
        info = [l.name, TYPE_LABEL.get(l.kind, l.category)]
        if l.size:
            info.append(human_size(l.size))
        if l.width:
            info.append(f"{l.width} × {l.height} px {l.fmt}")
        self.preview_info.setText("\n".join(info) + f"\n{l.url}")
        self.preview_img.setPixmap(QPixmap())
        if l.kind == Kind.MEDIA.value or l.url in self.__dict__.get("_media_cache", {}):
            self._preview_media(l, token)                 # Phase 102: a video's title, length, size, picture
            return
        if l.category != "Images" or l.kind != Kind.HTTP.value:
            self.preview_img.setText("No preview for this type")
            return
        self.preview_img.setText("Loading…")
        url = l.url

        def show(data):
            if token != self._preview_token:
                return                           # the selection changed meanwhile
            pm = QPixmap()
            if pm.loadFromData(data):
                self.preview_img.setPixmap(pm.scaled(self.preview_img.width(), self.preview_img.height(),
                                                     Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                self.preview_img.setText("Preview not available for this format")

        def fail(_e):
            if token == self._preview_token:
                self.preview_img.setText("Preview failed")
        run_in_thread(lambda: fetch_preview(url, self.s, self.cookies, cookie_url=self.cookie_url), show, fail)

    def _preview_media(self, l, token: int) -> None:
        """Phase 102 (the owner: "fetch the real video title, duration, estimated size and thumbnail"): asked for
        when the row is selected (not for every link on the page – that would be slow and the site could block
        it), in the background, and kept for next time."""
        cache = self.__dict__.setdefault("_media_cache", {})
        url = l.url

        def show_info(mi):
            if token != self._preview_token:
                return
            cache[url] = mi
            from ..utils import tidy_title
            title = tidy_title(mi.title) if getattr(self.s, "tidy_names", True) else mi.title
            rows = [title]
            if mi.duration:
                d = int(mi.duration)
                rows.append(f"{d // 3600}:{d % 3600 // 60:02d}:{d % 60:02d}" if d >= 3600 else f"{d // 60}:{d % 60:02d}")
            if mi.size:
                rows.append(f"about {human_size(mi.size)} (best quality)")
            if mi.heights:
                rows.append(f"up to {mi.heights[0]}p")
            if mi.uploader:
                rows.append(mi.uploader)
            self.preview_info.setText("\n".join(rows) + f"\n{url}")
            if mi.thumbnail:
                thumb = cache.get(("thumb", url))
                if thumb is not None:
                    show_picture(thumb)
                else:
                    self.preview_img.setText("Loading the picture…")
                    run_in_thread(lambda: fetch_preview(mi.thumbnail, self.s), lambda d: (
                        cache.__setitem__(("thumb", url), d), show_picture(d)), lambda _e: self._no_picture(token))
            else:
                self._no_picture(token)

        def show_picture(data):
            if token != self._preview_token:
                return
            pm = QPixmap()
            if pm.loadFromData(data):
                self.preview_img.setPixmap(pm.scaled(self.preview_img.width(), self.preview_img.height(),
                                                     Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                self._no_picture(token)

        def fail(_e):
            if token == self._preview_token:
                self.preview_img.setText("No details for this video (the site didn't say)")
        if url in cache:
            show_info(cache[url])
            return
        self.preview_img.setText("Getting the video's details…")
        from ..engine.media_engine import get_info
        run_in_thread(lambda: get_info(url, self.s), show_info, fail)

    def _no_picture(self, token: int) -> None:
        if token == self._preview_token:
            self.preview_img.setText("No picture for this video")

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Save to", self.folder.text() or self.s.download_dir)
        if d:
            self.folder.setText(d)

    def download(self, start_now: bool):
        self._sync_checks()
        chosen = [self.links[r] for r in range(self.table.rowCount())
                  if not self.table.isRowHidden(r) and self.table.item(r, 0).checkState() == Qt.Checked]
        if not chosen:
            QMessageBox.information(self, "Link Grabber", "Tick at least one link.")
            return
        folder = self.folder.text().strip() or None
        page = (self.input.toPlainText().strip().splitlines() or [""])[0]
        begun = []
        with self.m.together():
            for l in chosen:
                fields = {"save_dir": folder}
                if l.kind == Kind.MEDIA.value:
                    fields["media_format"] = self.quality.currentData()
                    fields.update(playlist_fields(l, folder or "", fields["media_format"] or ""))   # (Phase 142)
                elif l.source == "a (download)" and l.name:
                    fields["filename"] = l.name
                if self.cookies and l.kind != Kind.TORRENT.value:
                    # the page's login, marked as the page's: the engines only send it to that same website, so a
                    # link to another site never gets it (Phase 26 – before, every link got the page's cookies)
                    fields["cookies"] = self.cookies
                    fields["cookie_url"] = self.cookie_url or page
                    fields["referer"] = page
                begun.append(self.m.add(l.url, start_now=start_now, kind=l.kind, **fields))
        if start_now:
            self.now.follow(begun, self.m)               # (Phase 141: coming back here, it shows how far they are)
        done = {l.url for l in chosen}
        self.links = [l for l in self.links if l.url not in done]      # downloaded ones leave the list
        self._fill()
        self.count_changed.emit(len(self.links))
        win = self.window()
        if hasattr(win, "statusBar"):
            win.statusBar().showMessage(f"Added {len(chosen)} download(s)", 4000)
        if hasattr(win, "links_added"):
            win.links_added(len(chosen))
