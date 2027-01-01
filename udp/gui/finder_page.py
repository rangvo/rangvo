"""Find Files page (Phases 29–31): keywords (+ an optional file type) → files from free, legal sources → download.

Everything shown here came from the internet, so it is shown as plain text only (never as rich text / HTML),
every link is checked again before it is used (udp/finder.py), and each file is checked (first 2 KB) before
its download starts. Phase 30: a match score with weak matches hidden, help when nothing free is found (shorter
searches, books to borrow free, legal places to look), your own sources, and sources found automatically.
Phase 31: a picture of every result (its cover / thumbnail, the picture itself, or the front page of a PDF or
eBook – drawn in the helper process), a preview panel with all the details, a tidier list (title and author in
one cell, a tick column whose header ticks / unticks all, Space ticks the selected rows), "Untick all", and the
long line about sources that didn't answer moved behind a "Details" button."""
from __future__ import annotations

import os
import re
import threading
import time
from urllib.parse import urlparse

from PySide6.QtCore import QRect, QSize, QStringListModel, Qt, QTimer, QUrl
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QGuiApplication, QKeySequence, QPainter, QPen,
                           QPixmap, QShortcut)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QCompleter, QDialog,
                               QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QProgressBar, QPushButton, QScrollArea, QSplitter, QStyle, QStyledItemDelegate, QTableWidget,
                               QTableWidgetItem, QToolButton, QVBoxLayout, QWidget)

from .. import config
from .. import finder as fd
from ..config import Settings
from ..manager import DownloadManager
from ..utils import human_size
from .steps import Stepwise
from .download_button import SAVED_MS, DownloadButton, state_of, words
from . import ready, theme
from .bridge import init_ui_relay, run_in_thread, ui
from .files import open_file, show_in_folder

COLS = ["", "Title", "Match", "Type", "Language", "Size", "Status", "Source"]
C_TICK, C_TITLE, C_MATCH, C_TYPE, C_LANG, C_SIZE, C_STATE, C_SOURCE = range(8)   # (Language: 61, Status: 63)
THUMB = QSize(44, 58)                       # the picture in the list
BIG = QSize(290, 300)                       # the picture in the preview panel
PREVIEWS_AT_ONCE = 3
SUB_ROLE, LOOK_ROLE = Qt.UserRole + 1, Qt.UserRole + 2
TORRENT_FROM = 200 * 1024 * 1024            # Phase 105: from this size the panel offers the item's torrent


def _item(text: str, tip: str = "") -> QTableWidgetItem:
    it = QTableWidgetItem(text)               # (table items never interpret HTML)
    it.setToolTip(tip.replace("<", "‹").replace(">", "›") if tip else "")
    return it


def _label(text: str = "", hint: bool = True) -> QLabel:
    lb = QLabel(text, wordWrap=True)
    if hint:
        lb.setObjectName("hint")
    lb.setTextFormat(Qt.PlainText)            # text from the internet is never shown as HTML
    return lb


def _open(url: str) -> None:
    if url.startswith("https://") and fd.safe_link(url)[0]:
        QDesktopServices.openUrl(QUrl(url))


_TYPE_ICONS = [((".pdf",), "file-pdf-box"), ((".epub", ".mobi", ".azw", ".azw3", ".fb2", ".djvu", ".djv", ".cbz"),
                                              "book-open-page-variant-outline"),
               ((".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".tif", ".tiff", ".bmp"), "image-outline"),
               ((".mp3", ".ogg", ".oga", ".opus", ".flac", ".wav", ".m4a", ".mid", ".midi"), "music-note-outline"),
               ((".mp4", ".webm", ".mkv", ".ogv", ".avi", ".mov", ".m4v"), "movie-open-outline"),
               ((".zip", ".7z", ".rar", ".gz", ".tgz", ".tar"), "folder-zip-outline"),
               ((".doc", ".docx", ".odt", ".rtf", ".txt"), "file-document-outline"),
               ((".xls", ".xlsx", ".ods", ".csv"), "file-table-outline"),
               ((".ppt", ".pptx", ".odp"), "file-presentation-box")]
_placeholders: dict = {}


def placeholder(ext: str, size: QSize, risky: bool = False) -> QPixmap:
    """A neat stand-in while (or when no) picture is there: a card with the file type's icon and its name."""
    key = (ext, size.width(), size.height(), risky, theme.SKIN)
    if key in _placeholders:
        return _placeholders[key]
    name = "application-cog-outline" if risky else next((i for exts, i in _TYPE_ICONS if ext in exts), "file-outline")
    ratio = QGuiApplication.primaryScreen().devicePixelRatio() if QGuiApplication.primaryScreen() else 1.0
    pm = QPixmap(size * ratio)
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(theme.BORDER)))
    p.setBrush(QColor(theme.PANEL_2))
    p.drawRoundedRect(QRect(0, 0, size.width() - 1, size.height() - 1), 5, 5)
    side = int(min(size.width(), size.height()) * 0.55)
    colour = theme.ERR if risky else (theme.ACCENT if ext == ".pdf" else theme.MUTED)
    ic = theme.icon(name, colour).pixmap(QSize(side, side))
    p.drawPixmap((size.width() - side) // 2, int(size.height() * 0.16), ic)
    if ext:
        f = QFont(p.font())
        f.setPixelSize(max(9, size.height() // 6))
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(QColor(theme.MUTED)))
        p.drawText(QRect(0, int(size.height() * 0.62), size.width(), int(size.height() * 0.34)),
                   Qt.AlignCenter, ext.lstrip(".").upper()[:5])
    p.end()
    _placeholders[key] = pm
    return pm


# ------------------------------------------------------------------ what happened to a result (Phase 63)
# code -> (text in the Status column, colour key)
STATE_TEXT = {"": ("", ""), "checking": ("Checking…", "muted"), "queued": ("Waiting…", "muted"),
              "active": ("⬇ {pct}", "accent"), "paused": ("Paused {pct}", "warn"), "failed": ("✗ Failed", "err"),
              "done": ("✓ Downloaded", "ok"), "disk": ("✓ In your folder", "ok"),
              "gone": ("Downloaded before", "muted"), "library": ("✓ In your Library", "ok")}
# Phase 105: what the look at a visible result's first bytes found (shown while it isn't downloaded)
CHECK_TEXT = {"ok": ("✓ Real file", "ok"), "unchecked": ("Reachable", "muted"), "web page": ("✗ A web page", "err"),
              "mismatch": ("✗ Not that type", "err"), "disguised": ("⚠ Disguised program", "err"),
              "unreachable": ("✗ Not reachable", "err"), "refused": ("Refuses apps", "warn")}
POINT_AT = {"web page": "The site shows a page here, not the file itself.", "refused": "The site lets only browsers in.",
            "mismatch": "This address gives something else.", "unreachable": "Rangvo couldn't open this address."}
BAD_CHECKS = {"web page", "mismatch", "disguised", "unreachable"}


def expected_path(settings, f: fd.Found, folder: str = "") -> str:
    """Where Find Files would save this result: the folder typed in "Save in", or the download folder (with its
    category folder when Settings uses them)."""
    from ..utils import category_for
    base = folder or getattr(settings, "download_dir", "") or ""
    if not folder and getattr(settings, "use_categories", False):
        base = os.path.join(base, category_for(f.name))
    return os.path.join(base, f.name) if base and f.name else ""


def library_key(text: str) -> str:
    """Phase 105: a title or file name without case, spaces, punctuation or its type – to find it in your Library."""
    t = text or ""
    root, ext = os.path.splitext(os.path.basename(t))
    if ext and 2 <= len(ext) <= 6 and ext[1:].isalnum():
        t = root                                     # (a file name: without its type)
    return re.sub(r"[\W_]+", "", t.lower())


def download_state(f: fd.Found, items: dict, settings=None, folder: str = "", checking: set | None = None,
                   disk: dict | None = None, library: dict | None = None) -> tuple[str, object, str]:
    """(code, the download, the file) for one result: a download in the list for the same address (the file, a
    copy elsewhere, or the address it moved to) – else a file with its name in the folder it would go to – else
    (Phase 105) a book in your Library with the same title or file name (`library`: key -> its file)."""
    if checking and f.url in checking:
        return "checking", None, ""
    it = None
    for u in [f.url] + list(f.alt or []):
        it = items.get(u)
        if it is not None:
            break
    if it is not None:
        st = it.status
        path = it.path if it.filename else ""
        if st == "completed":
            if path and os.path.exists(path):
                return "done", it, path
            return "gone", it, path
        if st in ("downloading", "processing"):
            return "active", it, path
        if st == "paused":
            return "paused", it, path
        if st == "failed":
            return "failed", it, path
        return "queued", it, path
    key = (f.url, folder)
    if disk is not None and key in disk:
        p = disk[key]
    else:
        p = expected_path(settings, f, folder)
        p = p if p and os.path.isfile(p) else ""
        if disk is not None:
            disk[key] = p
    if p:
        return "disk", None, p
    if library:                                      # (the same title or file name, and the same type of file)
        ext = (f.ext or "").lower()
        for k in (library_key(f.title), library_key(f.name)):
            if len(k) >= 4 and k + ext in library:
                return "library", None, library[k + ext]
    return "", None, ""


def _pct(it) -> str:
    if it is None or not getattr(it, "size", None):
        return ""
    return f"{min(100, int(it.downloaded * 100 / max(1, it.size)))} %"


def _save(s) -> bool:
    """Phase 61: the settings saved without ever breaking the page – a full disk or a settings file another program
    holds is written to the log (and the next save tries again)."""
    try:
        config.save(s)
        return True
    except OSError as e:
        import logging
        logging.getLogger(__name__).warning("Find Files: settings not saved (%s)", e)
        return False


def folder_problem(folder: str) -> str:
    """Phase 61: why files can't be saved in a folder typed into "Save in" ("" = fine): not a full path, a file, or
    a place that can't be made or written to."""
    import tempfile
    folder = os.path.expandvars(os.path.expanduser(folder))
    if not os.path.isabs(folder):
        return "it isn't a full folder path (like D:\\Books)"
    if os.path.isfile(folder):
        return "that is a file, not a folder"
    try:
        os.makedirs(folder, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            pass
    except PermissionError:
        return "no permission to write there"
    except OSError as e:
        return {28: "the disk is full", 30: "the drive is read-only"}.get(e.errno or 0,
                                                                          "the folder can't be made or written to")
    return ""


NO_LANGUAGE = ("images", "archives", "programs")    # Phase 99: file types that have no language


class TitleDelegate(QStyledItemDelegate):
    """The title cell: the picture on the left, the title on the first line, author · year · website under it."""

    def paint(self, painter, option, index):
        self.initStyleOption(option, index)
        title = option.text
        pm = index.data(Qt.DecorationRole)
        option.text = ""
        option.icon = option.icon.__class__()
        style = option.widget.style() if option.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, option, painter, option.widget)
        r = option.rect
        painter.save()
        x = r.x() + 6
        if isinstance(pm, QPixmap) and not pm.isNull():
            w = pm.width() / pm.devicePixelRatio()
            h = pm.height() / pm.devicePixelRatio()
            painter.drawPixmap(int(x + (THUMB.width() - w) / 2), int(r.y() + (r.height() - h) / 2), pm)
        x += THUMB.width() + 10
        text_r = QRect(x, r.y() + 6, r.right() - x - 6, r.height() - 12)
        selected = bool(option.state & QStyle.State_Selected)
        look = index.data(LOOK_ROLE) or ""
        colour = theme.ERR if look == "risky" else (theme.MUTED if look == "weak" else
                                                     (theme.SEL_TEXT if selected else theme.TEXT))
        f = QFont(option.font)
        f.setBold(look != "weak")
        painter.setFont(f)
        painter.setPen(QPen(QColor(colour)))
        fm = painter.fontMetrics()
        half = text_r.height() // 2
        painter.drawText(QRect(text_r.x(), text_r.y(), text_r.width(), half), Qt.AlignLeft | Qt.AlignBottom,
                         fm.elidedText(title, Qt.ElideRight, text_r.width()))
        painter.setFont(option.font)
        painter.setPen(QPen(QColor(theme.MUTED)))
        sub = index.data(SUB_ROLE) or ""
        painter.drawText(QRect(text_r.x(), text_r.y() + half + 2, text_r.width(), half - 2), Qt.AlignLeft | Qt.AlignTop,
                         painter.fontMetrics().elidedText(sub, Qt.ElideRight, text_r.width()))
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(260, THUMB.height() + 12)


class PreviewPanel(QFrame):
    """The panel on the right: a big picture of the selected result and everything known about it."""

    def __init__(self, page: "FinderPage"):
        super().__init__(objectName="card")
        self.page = page
        self.f: fd.Found | None = None
        self.setMinimumWidth(330)
        self.pic = QLabel(alignment=Qt.AlignCenter)
        self.pic.setMinimumSize(BIG.width() // 2, BIG.height() // 2)
        self.pic.setFixedHeight(BIG.height())
        self.what = _label("")
        self.what.setAlignment(Qt.AlignCenter)
        self.title = _label("", hint=False)
        tf = self.title.font()
        tf.setBold(True)
        tf.setPointSizeF(tf.pointSizeF() * 1.1)
        self.title.setFont(tf)
        self.warn = _label("", hint=False)
        self.warn.setStyleSheet(f"color: {theme.ERR};")
        self.info = QFormLayout()
        self.info.setLabelAlignment(Qt.AlignRight)
        self.info.setHorizontalSpacing(10)
        self.fields = {}
        for key in ("Type", "Language", "Licence", "Author", "Year", "Source", "Website", "File name", "Match",
                    "Checked", "Checksum", "About"):
            lb = _label("", hint=False)
            lb.setWordWrap(True)
            lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.fields[key] = lb
            self.info.addRow(_label(key), lb)
        self.page_b = QPushButton(theme.icon("open-in-new"), "Open page")
        self.page_b.setToolTip("Open page")
        self.page_b.clicked.connect(lambda: self.f and _open(self.f.page or self.f.url))
        self.copy_b = QPushButton(theme.icon("content-copy"), "Copy link")
        self.copy_b.clicked.connect(lambda: self.f and QGuiApplication.clipboard().setText(self.f.url))
        self.cite_b = QPushButton(theme.icon("format-quote-close"), "Cite")   # Phase 40: papers/books
        self.cite_b.setToolTip("Copy citation")
        cm = QMenu(self.cite_b)
        cm.addAction("Copy as BibTeX").triggered.connect(lambda: self._cite("bibtex"))
        cm.addAction("Copy as APA").triggered.connect(lambda: self._cite("apa"))
        self.cite_b.setMenu(cm)
        self.get_b = DownloadButton("Download this")
        self.get_b.clicked.connect(self._main_action)
        self._saved_t = QTimer(self, singleShot=True, interval=SAVED_MS)
        self._saved_t.timeout.connect(lambda: self.show_state(self.state, self.item, self.path))
        # Phase 63: what is happening to this file – progress while it downloads, Open / Show in folder after
        self.state_l = _label("", hint=False)
        self.state_l.setWordWrap(True)
        self.prog = QProgressBar()
        self.prog.setMaximumHeight(12)
        self.prog.setTextVisible(False)
        self.prog.hide()
        self.folder_b = QPushButton(theme.icon("folder-open-outline"), "Show in folder")
        self.folder_b.clicked.connect(lambda: self.path and show_in_folder(self, self.path))
        self.again_b = QPushButton(theme.icon("download-outline"), "Download again")
        self.again_b.setToolTip("Download again")
        self.again_b.clicked.connect(lambda: self.f and self.page.download([self.f], again=True))
        # Phase 105: a big Internet Archive item comes faster (and resumes better) as its torrent
        self.torrent_b = QPushButton(theme.icon("magnet"), "Whole item by torrent")
        self.torrent_b.setToolTip("Faster for big files – the whole item")
        self.torrent_b.clicked.connect(self._torrent)
        self.state, self.item, self.path = "", None, ""
        btns = QGridLayout()
        btns.addWidget(self.page_b, 0, 0)
        btns.addWidget(self.copy_b, 0, 1)
        btns.addWidget(self.cite_b, 0, 2)
        btns.addWidget(self.state_l, 1, 0, 1, 3)
        # Phase 142: this result's address shows a page, not the file: he points at the file there
        self.take_b = QPushButton(theme.icon("cursor-default-click-outline"), "Take exactly this")
        self.take_b.setToolTip("Point at the file in your browser")
        self.take_b.clicked.connect(lambda: self.f and self.page.point(self.f))
        ready.needs(self.take_b, self.page.linked_browser, "Needs the Rangvo extension, in an open browser")
        btns.addWidget(self.take_b, 2, 0, 1, 3)
        btns.addWidget(self.prog, 3, 0, 1, 3)
        btns.addWidget(self.get_b, 4, 0, 1, 3)
        after = QHBoxLayout()                            # (two equal buttons: both names fit)
        after.addWidget(self.folder_b, 1)
        after.addWidget(self.again_b, 1)
        btns.addLayout(after, 5, 0, 1, 3)
        btns.addWidget(self.torrent_b, 6, 0, 1, 3)
        self.auto = QCheckBox("Pictures for all results")
        self.auto.setToolTip("Pictures for all results")
        self.auto.setChecked(bool(page.s.finder_previews))
        self.auto.toggled.connect(page._previews_toggled)
        self.empty = _label("Pick a result to see its cover or front page and all its details here.")
        self.empty.setAlignment(Qt.AlignCenter)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 4, 0)
        il.addWidget(self.pic)
        il.addWidget(self.what)
        il.addSpacing(4)
        il.addWidget(self.title)
        il.addWidget(self.warn)
        il.addLayout(self.info)
        il.addWidget(self.empty)
        il.addStretch(1)
        scroll = QScrollArea()                     # (a small window: the details scroll, the buttons stay)
        scroll.setWidget(inner)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        lay = QVBoxLayout(self)
        lay.addWidget(scroll, 1)
        lay.addLayout(btns)
        lay.addWidget(self.auto)
        self.show_found(None)

    def show_found(self, f: fd.Found | None):
        self.f = f
        has = f is not None
        for w in (self.title, self.what, self.page_b, self.copy_b, self.get_b):
            w.setVisible(has)
        if not has:
            for w in (self.state_l, self.prog, self.folder_b, self.again_b, self.take_b):
                w.hide()
        self.torrent_b.setVisible(has and bool(f.torrent) and (f.size or 0) >= TORRENT_FROM)
        self.cite_b.setVisible(has and bool(f.author or f.doi or f.isbn))   # a paper or book to cite
        for i in range(self.info.rowCount()):
            self.info.setRowVisible(i, has)
        self.empty.setVisible(not has)
        self.warn.setVisible(has and f.risky)
        if not has:
            self.pic.setPixmap(placeholder("", QSize(160, 210)))
            return
        self.title.setText(f.title or "(no title)")
        self.warn.setText("⚠ A program or script – it can harm your PC. Only download it from a source you trust.")
        # (Phase 61: missing details are said plainly – nothing is left blank for the eye to fill in)
        vals = {"Type": " · ".join(x for x in ((f.ext or "").lstrip(".").upper() or "unknown type",
                                               fd.size_text(f) or "size not stated") if x),
                "Language": fd.language_shown(f),
                "Licence": f.licence or "not stated – check the page", "Author": f.author or "not stated",
                "Year": f.year or "not stated",
                "Source": (f.source or "?") + (f" ({f.note})" if f.note else ""),
                "Website": urlparse(f.url or "").hostname or "",
                "File name": f.name, "Match": f"{int(round(f.match * 100))} % – {f.why}" if f.why else
                f"{int(round(f.match * 100))} %",
                "Checked": self.page.check_line(f),
                "Checksum": ("the publisher's " + f.checksum.split(":")[0].upper() + " is known – the download is "
                             "compared with it") if f.checksum else "",
                "About": (f.about[:400] + ("…" if len(f.about) > 400 else "")) if f.about else ""}
        for i, (k, lb) in enumerate(self.fields.items()):
            lb.setText(vals[k])
            lb.setStyleSheet(f"color: {theme.MUTED};" if vals[k].startswith(("not stated", "size not", "unknown"))
                             or k == "About" else "")
            self.info.setRowVisible(i, bool(vals[k]))
        self.page_b.setEnabled(bool(f.page or f.url))
        self.show_state(*self.page.state_of(f))
        self.set_picture(*self.page.preview_of(f))

    def show_state(self, state: str, item, path: str):
        """Phase 63: the main button says what happens / happened to this file."""
        self.state, self.item, self.path = state, item, path
        if self.f is None:
            return
        pct = _pct(item)
        texts = {
            "": ("Download this", True, ""),
            "checking": ("Checking the file…", False, "Checking that the file is really there and what it is…"),
            "queued": ("Waiting to download…", False, "It is in Downloads, waiting for a free slot."),
            "active": (f"Downloading… {pct}".strip(), False,
                       f"Downloading – {human_size(item.downloaded) if item else ''}"
                       + (f" of {human_size(item.size)}" if item is not None and item.size else "")
                       + ". It goes on in Downloads if you leave this page."),
            "paused": ("Resume the download", True, f"Paused at {pct or 'the start'}."),
            "failed": ("Try again", True, "It didn't download: " + fd.clean_text(getattr(item, "error", ""), 160)),
            "done": ("Open", True, "✓ Downloaded – in “" + os.path.basename(os.path.dirname(path)) + "”"),
            "disk": ("Open", True, "✓ A file with this name is already in “" +
                     os.path.basename(os.path.dirname(path)) + "” – most likely this one (open it to check)."),
            "gone": ("Download again", True, "You downloaded it before, but the file isn't there any more "
                                              "(moved or deleted)."),
            "library": ("Open", True, "✓ A book with this title is in your Library already."),
        }
        text, enabled, line = texts.get(state, texts[""])
        point = state in ("", "failed") and (state == "failed" or self.f.checked in POINT_AT)       # (Phase 142)
        self.take_b.setVisible(point)
        if point and not line:
            line = POINT_AT.get(self.f.checked, "")
        # Phase 141: the button is the progress – the ring fills with the real bytes, a click pauses; "Saved" for a moment
        was = getattr(self, "_shown_state", ("", None))
        self._shown_state = (state, self.f)
        self._saved_t.stop() if state != "done" else None
        ring = {"checking": "waiting", "queued": "waiting", "paused": "paused", "failed": "failed"}.get(state, "")
        part = min(1.0, item.downloaded / item.size) if item is not None and item.size else 0.0
        if state == "active":
            ring, part = state_of(item) if item is not None else ("unknown", 0.0)
        if state == "done" and was[0] in ("active", "queued") and was[1] is self.f:
            self.get_b.set_state("saved", 1.0, "Saved")
            self._saved_t.start()
        elif state == "done" and self._saved_t.isActive():
            pass
        elif ring:
            self.get_b.set_state(ring, part, words(ring, part, item) if item is not None and state != "queued" else text)
        else:
            self.get_b.setText(text)
            if state in ("done", "disk", "library"):
                self.get_b.set_icon("open-in-app")
            else:
                self.get_b.set_state("ready", 0, text)
        self.get_b.setEnabled(enabled or state in ("active", "queued"))
        self.state_l.setText(line)
        if state == "done" and getattr(item, "checksum_ok", None) is True:
            line += " · identical to the publisher's file (checksum)"
            self.state_l.setText(line)
        self.state_l.setStyleSheet(f"color: {theme.ERR};" if state == "failed" else
                                   f"color: {theme.OK};" if state in ("done", "disk", "library") else "")
        self.state_l.setVisible(bool(line))
        self.state_l.setToolTip(path or "")
        busy = state in ("checking", "queued", "active")
        self.prog.setVisible(busy)
        if busy:
            if state == "active" and item is not None and item.size:
                self.prog.setRange(0, 1000)
                self.prog.setValue(int(item.downloaded * 1000 / max(1, item.size)))
            else:
                self.prog.setRange(0, 0)                     # (moving: size not known yet)
        self.folder_b.setVisible(state in ("done", "disk", "library"))
        self.again_b.setVisible(state in ("done", "disk", "library"))

    def _main_action(self):
        f, st = self.f, self.state
        if f is None:
            return
        if st in ("done", "disk", "library") and self.path:
            open_file(self, self.path)
        elif st in ("active", "queued") and self.item is not None:         # (Phase 141)
            self.page.m.pause(self.item.id)
            self.page.refresh_states()
        elif st in ("paused", "failed") and self.item is not None:
            self.page.m.start(self.item.id)
            self.page.refresh_states()
        else:
            self.page.download([f], again=st == "gone")

    def _torrent(self):
        """Phase 105: the item's torrent goes to Downloads (you choose its files there, as for any torrent)."""
        f = self.f
        if f is None or not f.torrent or not fd.safe_link(f.torrent)[0]:
            return
        try:
            self.page.m.add(f.torrent, start_now=True, source="finder", save_dir=self.page.folder.text().strip()
                            or None)
        except Exception as e:  # noqa: BLE001
            self.page.status.setText(f"The torrent couldn't be added ({fd.clean_text(str(e), 80)}).")
            return
        self.page.status.setText("The item's torrent is in Downloads – choose its files there.")

    def _cite(self, style: str):
        if self.f is not None:
            QGuiApplication.clipboard().setText(fd.citation(self.f, style))
            self.page.status.setText(("APA" if style == "apa" else "BibTeX") + " citation copied to the clipboard.")

    def set_picture(self, pm: QPixmap | None, what: str, loading: bool = False):
        f = self.f
        if f is None:
            return
        if pm is not None and not pm.isNull():
            self.pic.setPixmap(pm.scaled(BIG, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.pic.setPixmap(placeholder(f.ext, QSize(160, 210), f.risky))
        self.what.setText("Loading a preview…" if loading else what)


class FinderPage(QWidget, Stepwise):
    def __init__(self, manager: DownloadManager, settings: Settings, parent=None, library=None, in_steps: bool = False):
        super().__init__(parent)
        self.start_making(self._make(manager, settings, library), in_steps)

    def _make(self, manager: DownloadManager, settings: Settings, library):
        """Phase 141: in small steps (`steps.py`), so the window answers in between."""
        self.m = manager
        self.s = settings
        init_ui_relay()
        self.library = library                    # Phase 105: a function giving your Library ("In your Library")
        self._lib_index: dict = {}
        self._lib_at = 0.0
        self._cache = None                        # Phase 105: files found before (finder_cache.py), opened when used
        self._sgen = 0                            # the search being shown (older answers are ignored)
        self._live: list[fd.Found] = []           # what the sources have answered so far
        self._earlier: list[fd.Found] = []        # what earlier searches found for these words
        self._answered, self._asked = 0, 0
        self._grow_timer = QTimer(self, singleShot=True, interval=250)     # (the list grows at most 4 times a second)
        self._grow_timer.timeout.connect(self._show_growing)
        self._peeked: dict = {}                   # Phase 105: address -> (verdict, message, size, extra) of a quick look
        self._peeking: set = set()
        self._peek_timer = QTimer(self, singleShot=True, interval=400)
        self._peek_timer.timeout.connect(self._peek_visible)
        self._touched = False                     # Phase 139: you clicked or scrolled in the results
        self._sink_timer = QTimer(self, singleShot=True, interval=700)
        self._sink_timer.timeout.connect(self._sink)
        self.res: fd.SearchResult | None = None
        self.files: list[fd.Found] = []           # what the table shows, row by row
        self._stop: threading.Event | None = None
        self._last = 0.0
        self._previews: dict[str, tuple[QPixmap | None, str]] = {}   # file address → (picture, what it shows)
        self._queue: list[fd.Found] = []
        self._loading: set[str] = set()
        self._gen = 0                             # a new search makes older previews' answers stale
        self._checking: set[str] = set()          # Phase 63: results being checked before they download
        self._disk: dict = {}                     # (address, folder) -> a file with its name there ("" = none)
        self._state_timer = QTimer(self, interval=800)      # the Status column follows the downloads
        self._state_timer.timeout.connect(self.refresh_states)
        self._prev_stop = threading.Event()
        self.browsers = lambda: None              # Phase 142: the linked browsers (udp.browser_link.BrowserLinks)
        self._points: dict[str, fd.Found] = {}    # token -> the result he is pointing for
        self._taken: dict[str, str] = {}          # a result's address -> the download taken for it
        self._migrate()

        self.query = QLineEdit(placeholderText="e.g.  sabiston textbook of surgery   ·   solar cell efficiency   ·   "
                                               "rain sound   ·   taj mahal filetype:jpg")
        self.query.setMaxLength(200)
        self.query.setClearButtonEnabled(True)
        self.query.returnPressed.connect(self.search)
        self._hist_model = QStringListModel(list(self.s.finder_history or []), self)   # Phase 40: recent searches
        self._completer = QCompleter(self._hist_model, self)
        self._completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.query.setCompleter(self._completer if self.s.finder_history_on else None)
        self.kind = QComboBox()
        for key, label, _e in fd.KINDS:
            self.kind.addItem(label, key)
        self.kind.setCurrentIndex(max(0, self.kind.findData(self.s.finder_kind)))
        self.kind.setToolTip("File type")
        self.lang = QComboBox()                       # Phase 61
        self.lang.addItem("Any language", "")
        for name in fd.LANGUAGE_CHOICES:
            self.lang.addItem(name, name)
        self.lang.setCurrentIndex(max(0, self.lang.findData(getattr(self.s, "finder_language", "") or "")))
        self.lang.setToolTip("Language")
        self.lang.currentIndexChanged.connect(self._lang_changed)
        self.kind.currentIndexChanged.connect(self._kind_changed)      # Phase 99: no language for pictures …
        self._kind_changed()
        self.src_b = QPushButton(theme.icon("database-search-outline"), "Sources…")
        self.src_b.setToolTip("Sources")
        self.src_b.clicked.connect(self._sources_dialog)
        self.places_b = QToolButton()
        self.places_b.setText("More places")
        self.places_b.setIcon(theme.icon("open-in-new"))
        self.places_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.places_b.setPopupMode(QToolButton.InstantPopup)
        self.places_b.setToolTip("More places")
        self.places_menu = QMenu(self.places_b)
        self.places_menu.aboutToShow.connect(self._fill_places)
        self.places_b.setMenu(self.places_menu)
        self.go = QPushButton(theme.icon("magnify", "ON_ACCENT"), "Search", objectName="primary")
        self.go.clicked.connect(self.search)
        self.stop_b = QPushButton(theme.icon("stop"), "Stop")
        self.stop_b.clicked.connect(self._stop_search)
        self.stop_b.hide()
        top = QHBoxLayout()
        top.addWidget(self.query, 1)
        for w in (self.kind, self.lang, self.src_b, self.places_b, self.stop_b, self.go):
            top.addWidget(w)

        self.note = _label("Free, legal sources only – never past paywalls, logins or copy protection. Sources… "
                           "shows where it looks and lets you add your own.")
        self.note.setToolTip("Free, legal sources")

        yield
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(THUMB.height() + 12)
        self.table.setItemDelegateForColumn(C_TITLE, TitleDelegate(self.table))
        from .empty_note import EmptyNote
        from .row_hover import RowHover
        self.hover = RowHover(self.table)
        self.empty_note = EmptyNote(self.table, "file-search-outline", "Nothing searched yet", "Type a few words",
                                    lambda: self.query.setFocus())
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(C_TITLE, QHeaderView.Stretch)
        for c in (C_MATCH, C_TYPE, C_LANG, C_SIZE, C_STATE, C_SOURCE):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(C_TICK, QHeaderView.Fixed)
        self.table.setColumnWidth(C_TICK, 34)
        h.setSectionsClickable(True)
        h.sectionClicked.connect(lambda c: c == C_TICK and self._tick_toggle())
        self.table.horizontalHeaderItem(C_TICK).setToolTip("Tick / untick all")
        self.table.horizontalHeaderItem(C_MATCH).setToolTip("Match")
        self.table.horizontalHeaderItem(C_LANG).setToolTip("Language")
        self.table.horizontalHeaderItem(C_STATE).setToolTip("Status")
        self.table.doubleClicked.connect(lambda _i: self._open_page())
        self.table.itemChanged.connect(lambda _i: self._update_buttons())
        self.table.currentCellChanged.connect(lambda *_a: self._selected_changed())
        QShortcut(QKeySequence(Qt.Key_Space), self.table, activated=self._tick_selected, context=Qt.WidgetShortcut)
        self.table.verticalScrollBar().valueChanged.connect(lambda _v: self._peek_timer.start())
        self.table.verticalScrollBar().actionTriggered.connect(self._list_touched)          # (Phase 139)
        self.table.cellPressed.connect(self._list_touched)

        yield
        self.panel = PreviewPanel(self)
        yield
        split = QSplitter()
        split.addWidget(self.table)
        split.addWidget(self.panel)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        split.setSizes([860, 360])
        split.setChildrenCollapsible(False)

        # help when nothing (good) free was found
        self.help = QFrame(objectName="card")
        hl = QVBoxLayout(self.help)
        self.help_msg = _label("", hint=False)
        hl.addWidget(self.help_msg)
        self.help_grid = QGridLayout()
        hl.addLayout(self.help_grid)
        self.help.hide()

        self.status = _label("")
        self.details_b = QToolButton(text="Details")
        self.details_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.details_b.setToolTip("Details")
        self.details_b.clicked.connect(self._details)
        self.details_b.hide()
        self.weak = QCheckBox("Show weak matches")
        self.weak.setToolTip("Show weak matches")
        self.weak.setChecked(bool(self.s.finder_weak))
        self.weak.toggled.connect(self._weak_toggled)
        srow = QHBoxLayout()
        srow.addWidget(self.status, 1)
        srow.addWidget(self.details_b)
        srow.addWidget(self.weak)
        self.folder = QLineEdit(placeholderText="Save in: the usual download folder")
        self.folder.textChanged.connect(lambda _t: (self._disk.clear(), self.refresh_states()))
        fb = QToolButton(icon=theme.icon("folder-outline"))
        fb.setToolTip("Choose the folder")
        fb.clicked.connect(self._pick_folder)
        self.clear_b = QPushButton(theme.icon("broom"), "Clear list")
        self.clear_b.setToolTip("Clear list")
        self.clear_b.clicked.connect(self.clear)
        self.all_b = QPushButton("Tick all")
        self.all_b.setToolTip("Tick all (Space)")
        self.all_b.clicked.connect(self._tick_toggle)
        self.dl_b = DownloadButton("Download ticked")
        self.dl_b.clicked.connect(lambda: self.dl_b.take_click() or self.download())
        self.dl_b.let_free.connect(self._update_buttons)
        bottom = QHBoxLayout()
        bottom.addWidget(self.folder, 1)
        bottom.addWidget(fb)
        for w in (self.clear_b, self.all_b, self.dl_b):
            bottom.addWidget(w)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(top)
        lay.addWidget(self.note)
        lay.addWidget(split, 1)
        lay.addWidget(self.help)
        lay.addLayout(srow)
        lay.addLayout(bottom)
        self._update_buttons()
        self._auto_refresh()

    # ------------------------------------------------------------- settings from older versions
    def _migrate(self):
        s = self.s
        changed = False
        known = set(s.finder_known or [])
        cur = [k for k in (s.finder_sources or []) if k in fd.SOURCES or k.startswith("my:")]
        for k in fd.SOURCES:                          # a new built-in source starts ticked, once
            if k not in known:
                if k not in cur and k not in fd.START_OFF:     # (Phase 105: a few start unticked)
                    cur.append(k)
                known.add(k)
                changed = True
        for k, key_field in fd.KEY_SOURCES.items():  # Phase 105: a source that needs a key is ticked only with one
            if k in cur and not getattr(s, key_field, ""):
                cur.remove(k)
        if s.finder_searx_url:                        # Phase 29's single SearXNG address → one of your sources
            ok, _why, src = fd.check_source({"name": urlparse(s.finder_searx_url).hostname or "SearXNG",
                                             "kind": "searxng", "url": s.finder_searx_url,
                                             "lan": not fd.safe_link(s.finder_searx_url)[0]})
            if ok:
                s.finder_custom = list(s.finder_custom or []) + [src]
                if "searxng" in (s.finder_sources or []):
                    cur.append(f"my:{src['id']}")
            s.finder_searx_url = ""
            changed = True
        if cur != list(s.finder_sources or []):
            changed = True
        s.finder_sources, s.finder_known = cur, sorted(known)
        if changed:
            _save(s)

    def _auto_refresh(self, force: bool = False, done=None):
        """Look for new sources (weekly, or now) in the background; new ones are listed, never switched on."""
        if not force and not self.s.finder_auto:
            return
        if not force and time.time() - float(self.s.finder_checked or 0) < fd.AUTO_EVERY:
            return

        def ok(result):
            _all, new = result
            _save(self.s)
            if new:
                names = [str(n).split(" – ")[0] for n in new]          # (Phase 93: one short line – it was cut off)
                more = f" and {len(names) - 3} more" if len(names) > 3 else ""
                text = f"New sources found: {', '.join(names[:3])}{more} – tick them under Sources… to use them."
                (self.status if self.res is None and self._stop is None else self.note).setText(text)
            if done:
                done(new)

        def bad(msg):
            if done:
                done(None, msg)
        run_in_thread(lambda: fd.refresh_found(self.s, force=force), ok, bad)

    # ------------------------------------------------------------- sources
    def _sources_dialog(self):
        dlg = SourcesDialog(self, self.s)
        dlg.exec()
        _save(self.s)
        self._hist_model.setStringList(list(self.s.finder_history or []))   # Phase 40: reflect history on/off now
        self.query.setCompleter(self._completer if self.s.finder_history_on else None)

    def _fill_places(self):
        m = self.places_menu
        m.clear()
        q = fd.clean_query(self.query.text()) or "books"
        kind = self.kind.currentData()
        mine = [(s["name"], s["url"], s.get("what") or "", s.get("types") or []) for s in fd.user_sources(self.s)
                if s["kind"] == "browser" and s.get("on")]
        for name, url, what in fd.places_for(fd.parse_query(q, kind)[0] or q, kind, mine):
            a = m.addAction(f"{name}  –  {what}")
            a.triggered.connect(lambda _c=False, u=url: _open(u))

    # ------------------------------------------------------------- searching
    def search(self, text: str | None = None):
        if isinstance(text, str):
            self.query.setText(text)
        text = self.query.text().strip()
        if len(fd.clean_query(text)) < 2:
            self.status.setText("Type a few words to search for.")
            return
        if time.monotonic() - self._last < 2.0 or self._stop is not None:
            return                                   # (one search at a time, and not faster than every 2 s)
        self._last = time.monotonic()
        kind = self.kind.currentData()
        self.s.finder_kind = kind
        language = "" if kind in NO_LANGUAGE else (self.lang.currentData() or "")
        if kind not in NO_LANGUAGE:                  # (the language chosen for texts is kept for next time)
            self.s.finder_language = language
        if self.s.finder_history_on:                 # Phase 40: remember this search (only when turned on)
            hist = [x for x in (self.s.finder_history or []) if isinstance(x, str) and x != text]
            hist.insert(0, text)
            self.s.finder_history = hist[:50]
            self._hist_model.setStringList(self.s.finder_history)
            if self.query.completer() is None:
                self.query.setCompleter(self._completer)
        _save(self.s)
        self._reset_results()                        # Phase 61: the old results go – never shown under new words
        self._stop = stop = threading.Event()
        self.go.setEnabled(False)
        self.stop_b.show()
        self.status.setText("Searching…" if not language else f"Searching for {language} books…")
        sources = list(self.s.finder_sources or fd.DEFAULT_SOURCES)
        self._sgen += 1
        gen = self._sgen
        self._touched = False
        self._live, self._answered = [], 0
        self._asked = len([k for k in sources if k in fd.SOURCES or k.startswith("my:")])
        q, qkind, _exts = fd.parse_query(text, kind)
        self._growing = fd.SearchResult(query=q, kind=qkind, language=language)
        # Phase 105: what earlier searches found for these words shows at once; the sources' answers replace it
        self._earlier = []
        if self.s.finder_cache_on:
            try:
                self._earlier = self.cache().similar(text, kind, language)
            except Exception:  # noqa: BLE001  (a damaged cache never stops a search)
                self._earlier = []
            if self._earlier:
                self._show_growing()

        def found(label, files):                     # (in the search's thread, as each source answers)
            ui(lambda: self._grown(gen, files))

        def done(res: fd.SearchResult):
            if gen != self._sgen:
                return
            self._finish()
            self._grow_timer.stop()
            # what an earlier search found from a source that didn't answer this time stays (marked as earlier)
            now = {f.url for f in res.files}
            silent = set(res.problems) | set(res.busy)
            keep = [f for f in self._earlier if f.url not in now and f.source in silent]
            if keep:
                res.files = fd.arrange(res.files + keep, language)
            self.res = res
            self._fill()
            self._retire(res)
            self._remember(res)

        def failed(msg):
            if gen != self._sgen:
                return
            self._finish()
            self._grow_timer.stop()
            self.status.setText(f"Search failed: {fd.clean_text(msg, 200) or 'unknown error'} – try again.")

        run_in_thread(lambda: fd.search(text, kind, sources, self.s, stop=stop, language=language, on_found=found),
                      done, failed)

    # ------------------------------------------------------------- Phase 105: the list grows as sources answer
    def cache(self):
        if self._cache is None:
            from ..finder_cache import Cache
            self._cache = Cache()
        return self._cache

    def _remember(self, res: fd.SearchResult):
        if not self.s.finder_cache_on or not res.files:
            return
        files = [f for f in res.files if not f.earlier]
        run_in_thread(lambda: self.cache().put(files), None, lambda _m: None)

    def _grown(self, gen: int, files: list):
        if gen != self._sgen or self._stop is None:
            return                                   # (an older search's answer, or the search has finished)
        self._live += files
        self._answered += 1
        if not self._grow_timer.isActive():
            self._grow_timer.start()

    def _show_growing(self):
        if self._stop is None:
            return
        live = {f.url for f in self._live}
        files = [fd.Found(**f.to_dict()) for f in self._live + [e for e in self._earlier if e.url not in live]]
        g = self._growing
        g.files = fd.arrange(files, g.language)
        self.res = g
        self._fill(growing=True)

    def showEvent(self, e):
        super().showEvent(e)
        self._disk.clear()                              # (files may have been downloaded, moved or deleted since)
        self.refresh_states()

    def _kind_changed(self, _i=0):
        """Phase 99: pictures, archives and programs have no language – the box shows "Any language" and rests;
        the language chosen for texts comes back with them."""
        none = self.kind.currentData() in NO_LANGUAGE
        self.lang.blockSignals(True)
        self.lang.setCurrentIndex(0 if none else max(0, self.lang.findData(getattr(self.s, "finder_language", "")
                                                                            or "")))
        self.lang.blockSignals(False)
        self.lang.setEnabled(not none)
        self.lang.setToolTip("No language for this file type" if none else "Language")

    def _lang_changed(self, _i=0):
        if not self.lang.isEnabled():
            return
        self.s.finder_language = self.lang.currentData() or ""
        if self.res is not None and self.query.text().strip():
            self.status.setText(f"Press Search to look again in {self.lang.currentText().lower()}."
                                if self.s.finder_language else "Press Search to look again in any language.")

    def _finish(self):
        self._stop = None
        self.go.setEnabled(True)
        self.stop_b.hide()

    def _stop_search(self):
        if self._stop is not None:
            self._stop.set()
        self._prev_stop.set()

    def _weak_toggled(self, on: bool):
        self.s.finder_weak = on
        _save(self.s)
        if self.res is not None:
            self._fill()

    def _fill(self, growing: bool = False):
        """The table from self.res. Phase 105: also while the sources are still answering (`growing`) – what you
        ticked, the selected row and where you scrolled to stay; what a quick look found stays with each file."""
        res = self.res
        keep = self._selected()
        ticked = {f.url for f in self._ticked()}
        scroll = self.table.verticalScrollBar().value()
        self.files = [f for f in res.files if self.weak.isChecked() or f.cover >= fd.WEAK]
        for f in self.files:
            got = self._peeked.get(f.url)
            if got is not None:
                self._apply_peek(f, got)
        self.files = self._order_files(self.files)
        t = self.table
        t.blockSignals(True)
        t.setRowCount(0)
        for f in self.files:
            r = t.rowCount()
            t.insertRow(r)
            tick = _item("", "Tick to download" if not f.risky else "A program – ticked only one at a time")
            tick.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            tick.setCheckState(Qt.Checked if f.url in ticked else Qt.Unchecked)
            t.setItem(r, C_TICK, tick)
            title = ("⚠ " if f.risky else "") + f.title
            it = _item(title, f"{f.title}\n{f.name}\n{f.url}" + ("\n⚠ A program or script – it can harm your PC. "
                                                              "Only download it from a source you trust."
                                                              if f.risky else ""))
            it.setData(SUB_ROLE, "  ·  ".join(x for x in (f.author, f.year, urlparse(f.url or "").hostname or "",
                                                          f.language) if x))
            it.setData(LOOK_ROLE, "risky" if f.risky else ("weak" if f.cover < fd.WEAK or f.checked in BAD_CHECKS
                                                             else ""))
            pm = self._previews.get(f.url, (None, ""))[0]
            it.setData(Qt.DecorationRole, self._small(pm) if pm is not None else placeholder(f.ext, THUMB, f.risky))
            t.setItem(r, C_TITLE, it)
            pct = _item(f"{int(round(f.match * 100))} %", (f.why or "") + "\n100 % = the title is exactly your words. "
                        "Words count, and whether they stand together in your order – not their meaning.")
            pct.setTextAlignment(Qt.AlignCenter)
            if f.cover < fd.WEAK:
                pct.setForeground(QColor(theme.MUTED or "#888888"))
            elif f.match >= 0.99:
                pct.setForeground(QColor(theme.OK))
            t.setItem(r, C_MATCH, pct)
            t.setItem(r, C_TYPE, _item((f.ext or "").lstrip(".").upper() or "?"))
            lang = _item(f.language or "—", fd.language_shown(f))
            if not f.language:
                lang.setForeground(QColor(theme.MUTED or "#888888"))
            t.setItem(r, C_LANG, lang)
            size = _item(fd.size_text(f) or "—", "" if fd.size_text(f) else
                         "The source doesn't say – the size is checked when you download")
            if not fd.size_text(f):
                size.setForeground(QColor(theme.MUTED or "#888888"))
            t.setItem(r, C_SIZE, size)
            t.setItem(r, C_STATE, _item(""))
            t.setItem(r, C_SOURCE, _item(f.source or "?", f.note))
        t.blockSignals(False)
        t.verticalScrollBar().setValue(scroll)
        if growing:                                  # (Phase 105: still asking – the rest of the page waits)
            early = sum(1 for f in self.files if f.earlier)
            self.status.setText(f"Searching… {self._answered} of {self._asked} sources answered – "
                                f"{len(self.files)} file{'s' if len(self.files) != 1 else ''} so far"
                                + (f" ({early} from earlier searches)" if early else ""))
            self._update_buttons()
            row = next((r for r, f in enumerate(self.files) if keep is not None and f.url == keep.url), -1)
            if row >= 0:
                t.setCurrentCell(row, C_TITLE)
            elif self.files and keep is None:
                t.setCurrentCell(0, C_TITLE)
            self.refresh_states()
            self._queue_previews()
            self._peek_timer.start()
            return
        self.status.setText(fd.summary(res, len(self.files)))
        self.details_b.setText(f"{len(res.problems)} didn't answer – details" if res.problems else
                               f"{len(res.busy)} busy – details" if res.busy else "Details")
        self.details_b.setIcon(theme.icon("alert-circle-outline", theme.WARN) if res.problems else
                               theme.icon("information-outline"))
        self.details_b.show()
        self._fill_help()
        self._update_buttons()
        row = next((r for r, f in enumerate(self.files) if keep is not None and f.url == keep.url), 0)
        if self.files:
            t.setCurrentCell(row, C_TITLE)
        self._disk.clear()
        self._library_index(fresh=True)
        self.refresh_states()
        self._selected_changed()
        self._queue_previews()
        self._peek_timer.start()

    # ------------------------------------------------------------- Phase 105: a quick look at the files you can see
    def _apply_peek(self, f: fd.Found, got) -> None:
        verdict, _msg, size, extra = got
        f.checked = verdict
        if size and not f.size:
            f.size = size
        if extra.get("resumable") is not None:
            f.resumable = bool(extra["resumable"])
        name = extra.get("filename") or ""
        if name and fd.ext_of(name) == f.ext and not f.earlier:
            f.name = fd.safe_name(os.path.splitext(name)[0], f.ext)     # (the website's own name for the file)

    def check_line(self, f: fd.Found) -> str:
        """What the quick look found, in words (the panel's "Checked" line)."""
        got = self._peeked.get(f.url)
        if got is None:
            return "looked at when it shows in the list" if self.s.finder_check_visible else ""
        verdict, msg, _size, extra = got
        kind = (f.ext or "").lstrip(".").upper() or "file"
        text = {"ok": f"✓ its first bytes are a real {kind}",
                "unchecked": "✓ the website answers (this type can't be told from its first bytes)",
                "refused": "the website doesn't let apps look – the download tries again"}.get(verdict, "")
        text = text or ("✗ " + (msg or verdict))
        if verdict == "ok" and f.resumable:
            text += " · can resume if it stops"
        if extra.get("ms"):
            text += f" · answered in {extra['ms']} ms"
        return text

    def _peek_visible(self):
        """Look at the first 2 KB of the results on screen, four at a time (never the whole list – that would be
        hundreds of requests; a website asked too often refuses)."""
        if not self.s.finder_check_visible or not self.files or not self.isVisible():
            return
        t = self.table
        top = max(0, t.rowAt(0))
        bottom = t.rowAt(max(0, t.viewport().height() - 1))
        bottom = len(self.files) - 1 if bottom < 0 else bottom
        gen = self._sgen
        for r in range(top, min(bottom, len(self.files) - 1) + 1):
            if len(self._peeking) >= 4:
                break
            f = self.files[r]
            if f.url in self._peeked or f.url in self._peeking or f.url in self._checking:
                continue
            self._peeking.add(f.url)
            look = fd.Found(**f.to_dict())

            def done(got, url=f.url, gen=gen):
                self._peeking.discard(url)
                verdict, msg, size, _final, extra = got
                self._peeked[url] = (verdict, msg, size, extra)
                if gen == self._sgen:
                    self._peeked_one(url)
                self._peek_timer.start()

            def failed(_msg, url=f.url):
                self._peeking.discard(url)
                self._peeked[url] = ("unreachable", "couldn't look at it", None, {})
                self._peek_timer.start()

            run_in_thread(lambda look=look: fd.peek(look, self.s), done, failed)

    # ---- Phase 139 (his first screens were full of "✗ Not reachable", the files to download lay under them)
    @staticmethod
    def _order_files(files: list) -> list:
        """What can't be downloaded goes to the end; else the order stays (the best match first)."""
        return sorted(files, key=lambda f: f.checked in BAD_CHECKS)

    def _sink(self) -> None:
        """The quick looks after a search found more that can't be had: down with it – until you work in the list."""
        if self._touched or self._stop is not None or self.res is None or self._ticked():
            return
        if [f.url for f in self._order_files(self.files)] != [f.url for f in self.files]:
            first = self.table.currentRow() <= 0
            self._fill()
            if first and self.files:
                self.table.setCurrentCell(0, C_TITLE)

    def _list_touched(self, *_a) -> None:
        self._touched = True

    def _peeked_one(self, url: str):
        for r, f in enumerate(self.files):
            if f.url != url:
                continue
            self._apply_peek(f, self._peeked[url])
            cell = self.table.item(r, C_SIZE)
            if cell is not None and fd.size_text(f):
                cell.setText(fd.size_text(f))
                cell.setForeground(QColor(theme.TEXT))
                cell.setToolTip("Size from the website")
            title = self.table.item(r, C_TITLE)
            if title is not None and f.checked in BAD_CHECKS and not f.risky:
                title.setData(LOOK_ROLE, "weak")
            if self.panel.f is f:
                self.panel.show_found(f)
            if f.checked in BAD_CHECKS:
                self._sink_timer.start()
        self.refresh_states()

    def _library_index(self, fresh: bool = False) -> dict:
        """Your Library's books by title and file name (rebuilt at most once a minute)."""
        if self.library is None:
            return {}
        if fresh and time.monotonic() - self._lib_at > 60:
            idx: dict = {}
            try:
                lib = self.library() if callable(self.library) else self.library
                for b in lib.all():
                    ext = os.path.splitext(b.path or "")[1].lower()
                    for k in (library_key(b.title), library_key(b.path)):
                        if len(k) >= 4:
                            idx.setdefault(k + ext, b.path)
            except Exception:  # noqa: BLE001  (no Library, or a busy one: no badge)
                idx = {}
            self._lib_index, self._lib_at = idx, time.monotonic()
        return self._lib_index

    # ------------------------------------------------------------- what happened to each result (Phase 63)
    def _items_index(self) -> dict:
        """address -> the newest download for it (its own address, the link given, or the address it moved to)."""
        idx: dict = {}
        lock = getattr(self.m, "lock", None)
        try:
            if lock is not None:
                with lock:
                    items = list((getattr(self.m, "items", None) or {}).values())
            else:
                items = list((getattr(self.m, "items", None) or {}).values())
        except Exception:  # noqa: BLE001
            items = []
        items.sort(key=lambda i: getattr(i, "created_at", 0) or 0)
        for it in items:
            for u in (getattr(it, "url", ""), getattr(it, "page_url", ""), getattr(it, "final_url", "")):
                if u:
                    idx[u] = it
        known = {getattr(i, "id", ""): i for i in items}
        for u, ident in self._taken.items():                   # Phase 142: taken by pointing
            if ident in known:
                idx[u] = known[ident]
        return idx

    # ------------------------------------------------------------- "Take exactly this" (Phase 142)
    def linked_browser(self) -> str:
        try:
            link = self.browsers()
            return (link.browsers() or [""])[0] if link is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    def point(self, f: fd.Found) -> None:
        """The result's page comes to the front in the browser, ready to point; what he takes belongs to this result."""
        import secrets
        token, link = secrets.token_hex(8), self.browsers()
        self._points = dict(list(self._points.items())[-20:])
        self._points[token] = f
        self.status.setText(f"Point at the file in {self.linked_browser()}. Esc stops.")
        run_in_thread(lambda: link.pick(f.page or f.url, token), lambda why: why and self.status.setText(why),
                      self.status.setText)

    def take(self, req: dict, grabber) -> bool:
        """What he pointed at for one of these results. False: it isn't for this page."""
        f = self._points.get(req.get("token") or "")
        if f is None:
            return False

        def begun(item):
            self._taken[f.url] = item.id
            self.status.setText(f"Taken from {req['browser'] or 'your browser'}: the one file you pointed at")
            self.refresh_states()
        grabber.take(req, begun, self.folder.text().strip())
        return True

    def state_of(self, f: fd.Found) -> tuple[str, object, str]:
        return download_state(f, self._items_index(), self.s, self.folder.text().strip(), self._checking,
                              self._disk, self._lib_index)

    def refresh_states(self):
        """The Status column and the panel follow every result's download; the timer runs while any is busy."""
        if not self.files:
            self._state_timer.stop()
            return
        idx = self._items_index()
        folder = self.folder.text().strip()
        busy = False
        colours = {"ok": theme.OK, "accent": theme.ACCENT, "warn": theme.WARN, "err": theme.ERR,
                   "muted": theme.MUTED or "#888888"}
        for r, f in enumerate(self.files):
            st, it, path = download_state(f, idx, self.s, folder, self._checking, self._disk, self._lib_index)
            busy = busy or st in ("checking", "queued", "active")
            cell = self.table.item(r, C_STATE)
            if cell is None:
                continue
            text, col = STATE_TEXT.get(st, ("", ""))
            tip = {"done": f"Downloaded: {path}", "disk": f"A file with this name is in {path}",
                   "failed": fd.clean_text(getattr(it, "error", ""), 200),
                   "gone": "Downloaded before – the file was moved or deleted",
                   "library": f"A book with this title is in your Library: {path}"}.get(st, "")
            if st == "done" and getattr(it, "checksum_ok", None) is True:    # Phase 105: the publisher's checksum
                text, tip = "✓ Downloaded · identical", f"Identical to the publisher's file (checksum) – {path}"
            elif not st and f.checked:                                    # Phase 105: what the quick look found
                text, col = CHECK_TEXT.get(f.checked, ("", ""))
                got = self._peeked.get(f.url)
                tip = (got[1] if got and got[1] else "Its first bytes show it is this type of file"
                       if f.checked == "ok" else "") + ("\nThe website can resume it if it stops"
                                                        if f.resumable else "")
                if f.checked == "ok" and f.resumable:
                    text += " · resumes"
            elif not st and f.earlier:                                    # Phase 105: kept from an earlier search
                text, col, tip = "Found before", "muted", f.note
            text = text.replace("{pct}", _pct(it)).strip()
            if cell.text() != text:
                cell.setText(text)
                cell.setForeground(QColor(colours.get(col) or theme.TEXT))
                cell.setToolTip(tip.strip())
        sel = self._selected()
        if sel is not None and self.panel.f is sel:
            self.panel.show_state(*download_state(sel, idx, self.s, folder, self._checking, self._disk,
                                                  self._lib_index))
        if busy and not self._state_timer.isActive():
            self._state_timer.start()
        elif not busy and self._state_timer.isActive():
            self._state_timer.stop()

    def clear(self):
        """Phase 32: an empty list again – results, pictures, help and the status line."""
        self._stop_search()
        self._reset_results()
        self.status.setText("")

    def _reset_results(self):
        """Phase 61: everything that belongs to one search goes – the list, the details, the pictures being fetched,
        the help and the Details button – so nothing of an older search shows with a new one (or after a failed
        one)."""
        self._new_previews()
        self._peeked.clear()
        self._peeking.clear()
        self.res, self.files = None, []
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        while self.help_grid.count():
            w = self.help_grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.help.hide()
        self.details_b.hide()
        self.panel.show_found(None)
        self._update_buttons()

    def _retire(self, res: fd.SearchResult):
        """Phase 33: your "SearXNG servers" that refuse apps (403 – e.g. a website that isn't one) are switched off
        at once, so they don't fail every search; Sources… shows them and can switch them on again."""
        if not res.retire:
            return
        keys = set(res.retire)
        self.s.finder_sources = [k for k in self.s.finder_sources or [] if k not in keys]
        names = []
        for lst in (self.s.finder_custom or [], self.s.finder_found or []):
            for src in lst:
                if f"my:{src.get('id')}" in keys:
                    src["on"] = False
                    names.append(src.get("name") or "?")
        _save(self.s)
        self.status.setText(self.status.text() + f" · switched off (not SearXNG servers): {', '.join(names)}")

    def _details(self):
        if self.res is None:
            return
        DetailsDialog(self, self.res).exec()

    def _fill_help(self):
        """Nothing (or little) good and free: say so plainly and show what's left – a shorter search, books to
        borrow free, and legal places to look."""
        res = self.res
        while self.help_grid.count():
            w = self.help_grid.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        if res is None or len(res.good) >= 3:
            self.help.hide()
            return
        q = res.query
        if res.good:
            msg = f"Only {len(res.good)} good match(es) for “{q}” in the free sources."
        else:
            msg = (f"No free copy of “{q}” was found in the free sources. If it is a book that is still sold "
                   "(most textbooks are), there is no free legal download – but you may borrow it, find it in a "
                   "library, or read parts of it:")
        self.help_msg.setText(msg)
        row = 0
        for s in res.suggestions:
            b = QPushButton(theme.icon("magnify"), f"Search: {s}"[:80])
            b.clicked.connect(lambda _c=False, x=s: self.search(x))
            self.help_grid.addWidget(b, row // 3, row % 3)
            row += 1
        for title, url in res.borrow[:6]:
            b = QPushButton(theme.icon("book-open-variant"), f"Borrow free: {title}"[:80])
            b.setToolTip("Borrow online")
            b.clicked.connect(lambda _c=False, u=url: _open(u))
            self.help_grid.addWidget(b, row // 3, row % 3)
            row += 1
        for name, url, what in res.places[:9]:
            b = QPushButton(theme.icon("open-in-new"), name[:60])
            b.setToolTip(what)
            b.clicked.connect(lambda _c=False, u=url: _open(u))
            self.help_grid.addWidget(b, row // 3, row % 3)
            row += 1
        self.help.show()

    # ------------------------------------------------------------- ticking
    def _ticked(self) -> list[fd.Found]:
        return [self.files[r] for r in range(self.table.rowCount())
                if self.table.item(r, C_TICK).checkState() == Qt.Checked]

    def _selected(self) -> fd.Found | None:
        r = self.table.currentRow()
        return self.files[r] if 0 <= r < len(self.files) else None

    def _tick_all(self, on: bool):
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            if not on or not self.files[r].risky:     # programs are never ticked in bulk
                self.table.item(r, C_TICK).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.table.blockSignals(False)
        self._update_buttons()

    def _tick_toggle(self):
        """One button (and the tick column's header): untick all when anything is ticked, otherwise tick all."""
        self._tick_all(not self._ticked())

    def _tick_selected(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if not rows:
            return
        on = any(self.table.item(r, C_TICK).checkState() != Qt.Checked for r in rows)
        self.table.blockSignals(True)
        for r in rows:
            if not on or not self.files[r].risky or len(rows) == 1:    # a program: only on its own
                self.table.item(r, C_TICK).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.table.blockSignals(False)
        self._update_buttons()

    def _update_buttons(self):
        n = len(self._ticked()) if self.files else 0
        if n and self.dl_b.following:                                    # (Phase 141: new ones are ticked: those come first)
            self.dl_b.let_go()
        self.dl_b.setEnabled(n > 0 or self.dl_b.following)
        self.dl_b.set_ready(f"Download ticked ({n})" if n else "Download ticked")
        self.all_b.setEnabled(bool(self.files))
        self.clear_b.setEnabled(bool(self.files) or self.res is not None)
        self.all_b.setText("Untick all" if n else "Tick all")
        self.all_b.setIcon(theme.icon("checkbox-multiple-blank-outline" if n else "checkbox-multiple-marked-outline"))
        tickable = sum(1 for f in self.files if not f.risky)
        icon = ("checkbox-blank-outline" if not n else
                "checkbox-marked" if n >= tickable else "minus-box")
        self.table.horizontalHeaderItem(C_TICK).setIcon(theme.icon(icon, theme.ACCENT if n else theme.MUTED))

    def _open_page(self):
        f = self._selected()
        if f is not None:
            _open(f.page or f.url)

    def _copy(self):
        f = self._selected()
        if f is not None:
            QGuiApplication.clipboard().setText(f.url)

    def _pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Save the files in", self.folder.text() or self.s.download_dir)
        if d:
            self.folder.setText(d)

    # ------------------------------------------------------------- pictures of the results (Phase 31)
    def _small(self, pm: QPixmap) -> QPixmap:
        return pm.scaled(THUMB, Qt.KeepAspectRatio, Qt.SmoothTransformation)

    def preview_of(self, f: fd.Found) -> tuple[QPixmap | None, str, bool]:
        """(picture, what it shows, still loading) – asks for it if it isn't there yet."""
        if f.url in self._previews:
            pm, what = self._previews[f.url]
            return pm, what, False
        if not fd.preview_kind(f):
            return None, "no preview for this type of file", False
        self._want(f, first=True)
        return None, "", True

    def _new_previews(self):
        self._prev_stop.set()                         # the old search's pictures aren't needed any more
        self._prev_stop = threading.Event()
        self._gen += 1
        self._queue.clear()
        self._loading.clear()

    def _previews_toggled(self, on: bool):
        self.s.finder_previews = on
        _save(self.s)
        if on:
            self._queue_previews()
        else:
            self._queue = [f for f in self._queue[:1] if f is self._selected()]

    def _queue_previews(self):
        if not self.s.finder_previews:
            return
        cheap = [f for f in self.files if fd.preview_kind(f) in ("thumb", "picture")]
        pages = [f for f in self.files if fd.preview_kind(f) == "page"]
        for f in cheap + pages:                       # covers first (small), then front pages
            self._want(f)

    def _want(self, f: fd.Found, first: bool = False):
        if f.url in self._previews or f.url in self._loading:
            return
        self._queue = [x for x in self._queue if x.url != f.url]
        self._queue.insert(0, f) if first else self._queue.append(f)
        self._pump()

    def _pump(self):
        while self._queue and len(self._loading) < PREVIEWS_AT_ONCE:
            f = self._queue.pop(0)
            if f.url in self._previews or f.url in self._loading:
                continue
            self._loading.add(f.url)
            gen, stop = self._gen, self._prev_stop

            def done(result, f=f, gen=gen):
                png, what = result
                pm = None
                if png:
                    pm = QPixmap()
                    if not pm.loadFromData(png, "PNG"):
                        pm = None
                self._got(f, pm, what, gen)

            def failed(msg, f=f, gen=gen):
                self._got(f, None, "no preview (" + fd.clean_text(msg, 80) + ")", gen)
            run_in_thread(lambda f=f, stop=stop: fd.preview(f, self.s, stop), done, failed)

    def _got(self, f: fd.Found, pm: QPixmap | None, what: str, gen: int):
        if gen != self._gen:
            return                                     # an older search's picture
        self._loading.discard(f.url)
        if "stopped" in what.lower():
            self._pump()
            return
        self._previews[f.url] = (pm, what)
        if len(self._previews) > 400:                  # (keep memory small)
            for k in list(self._previews)[:100]:
                self._previews.pop(k, None)
        for r, x in enumerate(self.files):
            if x.url == f.url:
                it = self.table.item(r, C_TITLE)
                if it is not None:
                    it.setData(Qt.DecorationRole, self._small(pm) if pm is not None
                               else placeholder(x.ext, THUMB, x.risky))
        sel = self._selected()
        if sel is not None and sel.url == f.url:
            self.panel.set_picture(pm, what)
        self._pump()

    def _selected_changed(self):
        self.panel.show_found(self._selected())

    # ------------------------------------------------------------- downloading
    def download(self, chosen: list[fd.Found] | None = None, again: bool = False):
        chosen = list(chosen) if chosen else self._ticked()
        if not chosen:
            return
        if not again:                                    # Phase 63: you have it already, or it is on its way
            have = [(f, self.state_of(f)) for f in chosen]
            busy = [f for f, (st, _i, _p) in have if st in ("checking", "queued", "active")]
            got = [(f, p) for f, (st, _i, p) in have if st in ("done", "disk", "library")]
            chosen = [f for f in chosen if f not in busy]
            if got:
                names = "\n".join(f"• {f.name}" for f, _p in got[:8])
                box = QMessageBox(QMessageBox.Question, "Already downloaded",
                                  f"You have {'this file' if len(got) == 1 else f'{len(got)} of these files'} "
                                  f"already:\n{names}\n\nDownload {'it' if len(got) == 1 else 'them'} again "
                                  "(a new copy)?", QMessageBox.Yes | QMessageBox.No, self)
                box.setDefaultButton(QMessageBox.No)
                if box.exec() != QMessageBox.Yes:
                    chosen = [f for f in chosen if f not in [g for g, _p in got]]
            if busy and not chosen:
                self.status.setText("Already downloading – see the Status column (and Downloads).")
                return
            if not chosen:
                return
        risky = [f for f in chosen if f.risky]
        if risky:
            names = "\n".join(f"• {f.name}" for f in risky[:8])
            box = QMessageBox(QMessageBox.Warning, "Programs can harm your PC",
                              f"These are programs or scripts:\n{names}\n\nThey can take over your PC if they come "
                              "from the wrong person. Download them only if you trust the source. (Windows will "
                              "check them again before they run.)\n\nDownload them anyway?",
                              QMessageBox.Yes | QMessageBox.No, self)
            box.setTextFormat(Qt.PlainText)
            box.setDefaultButton(QMessageBox.No)
            if box.exec() != QMessageBox.Yes:
                chosen = [f for f in chosen if not f.risky]
                if not chosen:
                    return
        folder = self.folder.text().strip() or None
        if folder:                                       # Phase 61: a typed folder is checked before anything starts
            problem = folder_problem(folder)
            if problem:
                self.status.setText(f"Can't save in “{folder[:80]}”: {problem}. Choose another folder (or leave "
                                    "the box empty for the usual download folder).")
                return
        self.dl_b.setEnabled(False)
        self._checking |= {f.url for f in chosen}
        self.refresh_states()
        self.status.setText(f"Checking {len(chosen)} file(s) before downloading…")

        def work():
            import concurrent.futures as cf
            with cf.ThreadPoolExecutor(4) as pool:
                return list(zip(chosen, pool.map(lambda f: fd.check(f, self.s), chosen)))

        def done(results):
            added, refused, sent, begun = 0, [], set(), []
            for f, (verdict, msg, _size, final) in results:
                self._checking.discard(f.url)
                if verdict in ("ok", "unchecked"):
                    try:
                        begun.append(self.m.add(final or f.url, start_now=True, filename=f.name, save_dir=folder,
                                   source="finder", public_only=True,
                                   page_url=f.url if final and final != f.url else None,
                                   expected_checksum=f.checksum or None))   # (Phase 105: compared when done)
                    except Exception as e:  # noqa: BLE001  (Phase 61: a clean line, never a traceback)
                        refused.append(f"{f.name}: couldn't be added ({fd.clean_text(str(e), 80) or 'error'})")
                        continue
                    added += 1
                    sent.add(f.url)
                else:
                    refused.append(f"{f.name}: {msg}")
            self.table.blockSignals(True)                # added ones are unticked, so a second click
            for r, f in enumerate(self.files):           # doesn't download them twice
                if f.url in sent and self.table.item(r, C_TICK) is not None:
                    self.table.item(r, C_TICK).setCheckState(Qt.Unchecked)
            self.table.blockSignals(False)
            if len(chosen) > 1:                          # (one file: the button beside its picture shows it)
                self.dl_b.follow(begun, self.m)
            self._update_buttons()
            self._checking -= {f.url for f in chosen}
            self.refresh_states()
            text = (f"Added {added} download{'s' if added != 1 else ''} – the Status column and the panel show how "
                    "far each one is (also in Downloads)." if added else "")
            if refused:
                text += f" Not downloaded ({len(refused)}): " + " · ".join(refused[:4])
            self.status.setText(text)
            win = self.window()
            if added and hasattr(win, "statusBar"):
                win.statusBar().showMessage(f"Added {added} download(s)", 4000)

        def failed(msg):
            self._update_buttons()
            self._checking -= {f.url for f in chosen}
            self.refresh_states()
            self.status.setText(f"Couldn't check the files: {msg}")

        run_in_thread(work, done, failed)


# ============================================================================ the details of a search (Phase 32)
class DetailsDialog(QDialog):
    """Which sources had results and which didn't answer – with what you can do about it: add a contact for
    Wikimedia, and switch off the sources that refused (e.g. an address that isn't a SearXNG server)."""

    def __init__(self, page: "FinderPage", res: fd.SearchResult):
        super().__init__(page)
        self.page, self.s, self.res = page, page.s, res
        self.setWindowTitle("Find Files – sources")
        self.resize(640, 420)
        text = QLabel(fd.problems_text(res), wordWrap=True)
        text.setTextFormat(Qt.PlainText)
        text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        scroll = QScrollArea()
        scroll.setWidget(text)
        scroll.setWidgetResizable(True)
        lay = QVBoxLayout(self)
        lay.addWidget(scroll, 1)
        self.refused = [label for label, why in res.problems.items() if "refused (403)" in why
                        and res.keys.get(label) not in res.retire]
        commons = fd.SOURCES["commons"][0]
        if commons in res.needs or "contact" in res.problems.get(commons, ""):
            box = QFrame(objectName="card")
            bl = QFormLayout(box)
            bl.addRow(_label("Wikimedia lets an app search only if it gives a way to contact its user (their rule "
                             "against anonymous bots). Type your e-mail or a web page – it is sent only to "
                             "Wikimedia, nowhere else."))
            self.contact = QLineEdit(self.s.finder_contact, placeholderText="e.g. you@example.com")
            self.contact.setMaxLength(80)
            save = QPushButton(theme.icon("content-save-outline"), "Save and search again")
            save.clicked.connect(self._save_contact)
            bl.addRow("Your contact", self.contact)
            bl.addRow("", save)
            lay.addWidget(box)
        s2 = fd.SOURCES["semanticscholar"][0]
        if s2 in res.busy or "key" in res.problems.get(s2, ""):
            box = QFrame(objectName="card")
            bl = QFormLayout(box)
            bl.addRow(_label("Semantic Scholar's free service is shared by everyone, so it is often busy. A free "
                             "key of your own gives you your own quota: request it on "
                             "semanticscholar.org/product/api (“Request an API key” – free, approved by e-mail), "
                             "then paste it here. It is stored encrypted and sent only to Semantic Scholar."))
            self.s2 = QLineEdit(self.s.finder_s2_key, placeholderText="your Semantic Scholar API key")
            self.s2.setEchoMode(QLineEdit.Password)
            self.s2.setMaxLength(100)
            get = QPushButton(theme.icon("open-in-new"), "Request a free key")
            get.clicked.connect(lambda: _open("https://www.semanticscholar.org/product/api#api-key-form"))
            save2 = QPushButton(theme.icon("content-save-outline"), "Save and search again")
            save2.clicked.connect(self._save_s2)
            row = QHBoxLayout()
            row.addWidget(get)
            row.addWidget(save2)
            bl.addRow("Your key", self.s2)
            bl.addRow("", row)
            lay.addWidget(box)
        core = fd.SOURCES["core"][0]
        if core in res.needs or "CORE key" in res.problems.get(core, ""):
            box = QFrame(objectName="card")
            bl = QFormLayout(box)
            bl.addRow(_label("CORE is the largest collection of open-access research papers. It gives each app its "
                             "own free key: request one at core.ac.uk/services/api (approved by e-mail), then "
                             "paste it here. It is stored encrypted and sent only to CORE."))
            self.core = QLineEdit(self.s.finder_core_key, placeholderText="your CORE API key")
            self.core.setEchoMode(QLineEdit.Password)
            self.core.setMaxLength(120)
            getc = QPushButton(theme.icon("open-in-new"), "Request a free key")
            getc.clicked.connect(lambda: _open("https://core.ac.uk/services/api"))
            savec = QPushButton(theme.icon("content-save-outline"), "Save and search again")
            savec.clicked.connect(self._save_core)
            rowc = QHBoxLayout()
            rowc.addWidget(getc)
            rowc.addWidget(savec)
            bl.addRow("Your key", self.core)
            bl.addRow("", rowc)
            lay.addWidget(box)
        btns = QDialogButtonBox(QDialogButtonBox.Close)
        btns.rejected.connect(self.reject)
        if self.refused:
            off = btns.addButton(f"Switch off the {len(self.refused)} that refused", QDialogButtonBox.ActionRole)
            off.setToolTip("Hide these sources")
            off.clicked.connect(self._switch_off)
        lay.addWidget(btns)

    def _save_s2(self):
        self.s.finder_s2_key = "".join(ch for ch in self.s2.text().strip() if ch.isalnum() or ch in "-_.")[:100]
        _save(self.s)
        self.accept()
        self.page._last = 0.0
        self.page.search()

    def _save_core(self):
        self.s.finder_core_key = "".join(ch for ch in self.core.text().strip() if ch.isalnum() or ch in "-_.")[:120]
        cur = [k for k in self.s.finder_sources or [] if k != "core"]   # (Phase 105: ticked with its key, not without)
        self.s.finder_sources = cur + (["core"] if self.s.finder_core_key else [])
        _save(self.s)
        self.accept()
        self.page._last = 0.0
        self.page.search()

    def _save_contact(self):
        self.s.finder_contact = fd.clean_text(self.contact.text(), 80)
        _save(self.s)
        self.accept()
        self.page._last = 0.0
        self.page.search()

    def _switch_off(self):
        keys = {self.res.keys.get(label) for label in self.refused}
        self.s.finder_sources = [k for k in self.s.finder_sources or [] if k not in keys]
        for lst in (self.s.finder_custom or [], self.s.finder_found or []):
            for src in lst:
                if f"my:{src.get('id')}" in keys:
                    src["on"] = False
        _save(self.s)
        self.page.status.setText(f"Switched off: {', '.join(self.refused)} – Sources… switches them on again.")
        self.accept()


# ============================================================================ the sources dialog
class SourcesDialog(QDialog):
    """Built-in sources, your own (websites, SearXNG servers, links to open) and the ones found automatically."""

    def __init__(self, parent, settings: Settings):
        super().__init__(parent)
        self.s = settings
        self.setWindowTitle("Where Find Files searches")
        self.resize(820, 640)                        # (Phase 105: a few more options – still fits 1366×768)
        self.list = QListWidget()
        self.list.itemChanged.connect(self._ticked)
        self.list.currentItemChanged.connect(lambda *_a: self._update())
        add_site = QPushButton(theme.icon("web-plus"), "Add a website…")
        add_site.setToolTip("")
        add_site.clicked.connect(lambda: self._add("site"))
        add_searx = QPushButton(theme.icon("server-plus"), "Add a SearXNG server…")
        add_searx.clicked.connect(lambda: self._add("searxng"))
        add_link = QPushButton(theme.icon("link-plus"), "Add a link to open…")
        add_link.setToolTip("")
        add_link.clicked.connect(lambda: self._add("browser"))
        self.rm_b = QPushButton(theme.icon("delete-outline"), "Remove")
        self.rm_b.clicked.connect(self._remove)
        self.look_b = QPushButton(theme.icon("refresh"), "Look for new sources now")
        self.look_b.clicked.connect(self._look)
        self.health_b = QPushButton(theme.icon("stethoscope"), "Check sources")      # Phase 105
        self.health_b.setToolTip("Which sources answer, and how fast")
        self.health_b.clicked.connect(self._health)
        row = QHBoxLayout()
        for w in (add_site, add_searx, add_link, self.rm_b):
            row.addWidget(w)
        row.addStretch()
        row.addWidget(self.look_b)
        self.auto = QCheckBox("Look for new sources automatically once a week (they are listed here, switched off)")
        self.auto.setChecked(bool(settings.finder_auto))
        self.translit = QCheckBox("Also search Bengali/Hindi words in English letters and the other script "
                                  "(গীতা → Gita → गीता)")       # Phase 40
        self.translit.setChecked(bool(getattr(settings, "finder_translit", True)))
        self.history = QCheckBox("Remember my recent searches to suggest as I type (off = nothing is kept)")  # Phase 40
        self.history.setChecked(bool(getattr(settings, "finder_history_on", False)))
        self.cache_on = QCheckBox("Keep found files for 7 days (a repeat search shows them at once)")   # 105
        self.cache_on.setChecked(bool(getattr(settings, "finder_cache_on", True)))
        self.forget_b = QPushButton(theme.icon("delete-sweep-outline"), "Forget them")
        self.forget_b.setToolTip("Forget the files kept from searches")
        self.forget_b.clicked.connect(self._forget)
        self.peek = QCheckBox("Look at the files on screen (first 2 KB): real file, size, resumes?")
        self.peek.setChecked(bool(getattr(settings, "finder_check_visible", True)))
        self.catalog = QLineEdit(settings.finder_catalog_url, placeholderText="https://…/finder_catalog.json "
                                                                             "(your signed list – optional)")
        self.contact = QLineEdit(settings.finder_contact, placeholderText="optional – an e-mail or website")
        self.contact.setToolTip("Contact for Wikimedia")
        self.msg = _label("")
        form = QFormLayout()
        form.addRow(self.auto)
        form.addRow(self.translit)
        form.addRow(self.history)
        crow = QHBoxLayout()
        crow.addWidget(self.cache_on, 1)
        crow.addWidget(self.forget_b)
        form.addRow(crow)
        form.addRow(self.peek)
        form.addRow("Signed source list", self.catalog)
        form.addRow("Your contact", self.contact)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(_label("Ticked sources are searched. Your own and automatically found sources are checked "
                             "like everything else (no addresses on your network unless you say so, https on the "
                             "internet); new ones are never switched on by themselves."))
        lay.addWidget(self.list, 1)
        lay.addLayout(row)
        lay.addLayout(form)
        mrow = QHBoxLayout()                                               # (Phase 105: the check, with its answer)
        mrow.addWidget(self.msg, 1)
        mrow.addWidget(self.health_b)
        lay.addLayout(mrow)
        lay.addWidget(bb)
        self._fill()

    def done(self, r):
        self.s.finder_auto = self.auto.isChecked()
        self.s.finder_translit = self.translit.isChecked()                 # Phase 40
        self.s.finder_history_on = self.history.isChecked()                # Phase 40
        self.s.finder_cache_on = self.cache_on.isChecked()                 # Phase 105
        self.s.finder_check_visible = self.peek.isChecked()
        if not self.s.finder_cache_on:                                     # (off = nothing kept)
            self._forget(quiet=True)
        if not self.s.finder_history_on:
            self.s.finder_history = []                                     # turning it off forgets what was kept
        url = self.catalog.text().strip()
        self.s.finder_catalog_url = url if not url or (url.startswith("https://") and fd.safe_link(url)[0]) else ""
        self.s.finder_contact = fd.clean_text(self.contact.text(), 80)
        _save(self.s)
        super().done(r)

    def _fill(self):
        self.list.blockSignals(True)
        self.list.clear()
        on = set(self.s.finder_sources or [])

        def head(text):
            it = QListWidgetItem(text)
            it.setFlags(Qt.NoItemFlags)
            f = it.font()
            f.setBold(True)
            it.setFont(f)
            self.list.addItem(it)

        def add(key, text, checked, tip="", data=None):
            it = QListWidgetItem(text)
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            it.setData(Qt.UserRole, key)
            it.setData(Qt.UserRole + 1, data)
            it.setToolTip(tip)
            self.list.addItem(it)
        head("Built in – free, legal libraries")
        for key, (label, _fn, what) in fd.SOURCES.items():
            if key in fd.PERSONAL_KEYS:
                continue
            needs = key in fd.KEY_SOURCES and not getattr(self.s, fd.KEY_SOURCES[key], "")
            add(key, f"{label}  –  {what}" + ("  (add its free key in Details first)" if needs else ""), key in on)
        if fd.PERSONAL_KEYS:                                               # Phase 105
            head("Personal use – the whole web (left out of a public release)")
            for key in sorted(fd.PERSONAL_KEYS, key=list(fd.SOURCES).index):
                label, _fn, what = fd.SOURCES[key]
                add(key, f"{label}  –  {what}", key in on)
        kinds = {"searxng": "SearXNG server", "site": "website search", "browser": "link opened in your browser"}
        mine = [s for s in self.s.finder_custom or [] if fd.check_source(s)[0]]
        head("Yours")
        for s in mine:
            checked = (f"my:{s['id']}" in on) if s["kind"] != "browser" else bool(s.get("on", True))
            add(f"my:{s['id']}", f"{s['name']}  –  {kinds[s['kind']]}" + ("  (on your network)" if s.get("lan") else ""),
                checked, s["url"], "custom")
        found = [s for s in self.s.finder_found or [] if fd.check_source(s)[0]]
        head("Found automatically")
        for s in found:
            checked = (f"my:{s['id']}" in on) if s["kind"] != "browser" else bool(s.get("on"))
            add(f"my:{s['id']}", f"{s['name']}  –  {s.get('what') or kinds[s['kind']]}", checked, s["url"], "found")
        if not found:
            it = QListWidgetItem("   (none yet – “Look for new sources now”)")
            it.setFlags(Qt.NoItemFlags)
            self.list.addItem(it)
        self.list.blockSignals(False)
        self._update()

    def _update(self):
        it = self.list.currentItem()
        self.rm_b.setEnabled(bool(it and it.data(Qt.UserRole + 1) in ("custom", "found")))

    def _ticked(self, it: QListWidgetItem):
        key = it.data(Qt.UserRole)
        if not key:
            return
        checked = it.checkState() == Qt.Checked
        if checked and key in fd.KEY_SOURCES and not getattr(self.s, fd.KEY_SOURCES[key], ""):
            self.list.blockSignals(True)                                   # Phase 105: no key, no tick
            it.setCheckState(Qt.Unchecked)
            self.list.blockSignals(False)
            self.msg.setText(f"{fd.SOURCES[key][0]} needs a free key of your own – add it in Details after a search, "
                             "then tick it here.")
            return
        cur = [k for k in self.s.finder_sources or [] if k != key]
        sid = key[3:] if key.startswith("my:") else ""
        browser = False
        for lst in (self.s.finder_custom or [], self.s.finder_found or []):
            for s in lst:
                if s.get("id") == sid:
                    s["on"] = checked
                    browser = s.get("kind") == "browser"
        if checked and not browser:
            cur.append(key)
        self.s.finder_sources = cur
        _save(self.s)

    def _forget(self, quiet: bool = False):
        """Phase 105: the files kept from earlier searches are forgotten."""
        try:
            from ..finder_cache import Cache
            Cache().clear()
        except Exception as e:  # noqa: BLE001
            if not quiet:
                self.msg.setText(f"Couldn't forget them ({fd.clean_text(str(e), 80)}).")
            return
        if not quiet:
            self.msg.setText("Forgotten – nothing from earlier searches is kept now.")

    def _health(self):
        """Phase 105: every ticked source is asked one small search; each line says how it went."""
        keys = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).data(Qt.UserRole) and self.list.item(i).checkState() == Qt.Checked]
        keys = [k for k in keys if k in fd.SOURCES or k.startswith("my:")]
        if not keys:
            self.msg.setText("Tick some sources first.")
            return
        self.health_b.setEnabled(False)
        self.msg.setText(f"Asking {len(keys)} sources one small search…")
        s = self.s

        def done(res):
            self.health_b.setEnabled(True)
            bad = 0
            for i in range(self.list.count()):
                it = self.list.item(i)
                key = it.data(Qt.UserRole)
                if key not in keys:
                    continue
                base = it.data(Qt.UserRole + 2) or it.text()
                it.setData(Qt.UserRole + 2, base)
                label = next((lb for lb, k in res.keys.items() if k == key), "")
                secs = res.timing.get(label)
                if label in res.problems:
                    note, bad = f"✗ {fd.clean_text(res.problems[label], 70)}", bad + 1
                elif label in res.busy:
                    note = "busy right now – try later"
                elif label in res.needs and not res.counts.get(label):
                    note = fd.clean_text(res.needs[label], 70)
                else:
                    note = "✓ answers" + (f" in {secs:.1f} s" if secs is not None else "")
                self.list.blockSignals(True)
                it.setText(f"{base}     {note}")
                self.list.blockSignals(False)
            self.msg.setText("All ticked sources answer." if not bad else
                             f"{bad} source{'s' if bad != 1 else ''} didn't answer – see the list.")

        def failed(msg):
            self.health_b.setEnabled(True)
            self.msg.setText(f"Couldn't check: {fd.clean_text(msg, 120)}")

        run_in_thread(lambda: fd.search("water", "any", keys, s, limit=3), done, failed)

    def _remove(self):
        it = self.list.currentItem()
        if not it or it.data(Qt.UserRole + 1) not in ("custom", "found"):
            return
        sid = it.data(Qt.UserRole)[3:]
        self.s.finder_custom = [s for s in self.s.finder_custom or [] if s.get("id") != sid]
        self.s.finder_found = [s for s in self.s.finder_found or [] if s.get("id") != sid]
        self.s.finder_sources = [k for k in self.s.finder_sources or [] if k != f"my:{sid}"]
        _save(self.s)
        self._fill()

    def _look(self):
        self.look_b.setEnabled(False)
        self.msg.setText("Looking for new sources… (the signed list, then public SearXNG servers that allow apps – "
                         "each one is tried first; this takes up to a minute)")

        def ok(result):
            self.look_b.setEnabled(True)
            _all, new = result
            _save(self.s)
            self.msg.setText(("New: " + ", ".join(new) + " – tick the ones you want.") if new else
                             "Nothing new found.")
            self._fill()

        def bad(msg):
            self.look_b.setEnabled(True)
            self.msg.setText(f"Couldn't look for sources: {msg}")
        self.s.finder_catalog_url = self.catalog.text().strip() if fd.safe_link(self.catalog.text().strip())[0] \
            and self.catalog.text().strip().startswith("https://") else ""
        run_in_thread(lambda: fd.refresh_found(self.s, force=True), ok, bad)

    def _add(self, kind: str):
        dlg = AddSourceDialog(self, kind, self.s)
        if dlg.exec() and dlg.result_source:
            src = dlg.result_source
            self.s.finder_custom = [s for s in self.s.finder_custom or [] if s.get("id") != src["id"]] + [src]
            if kind != "browser":
                self.s.finder_sources = [k for k in self.s.finder_sources or [] if k != f"my:{src['id']}"] + \
                    [f"my:{src['id']}"]
            _save(self.s)
            self._fill()


class AddSourceDialog(QDialog):
    """Add a website (its search found automatically, or from a search you did in your browser), a SearXNG
    server, or a link to open."""

    def __init__(self, parent, kind: str, settings: Settings):
        super().__init__(parent)
        self.kind = kind
        self.s = settings
        self.result_source: dict | None = None
        self.setWindowTitle({"site": "Add a website", "searxng": "Add a SearXNG server",
                             "browser": "Add a link to open"}[kind])
        self.name = QLineEdit(placeholderText="a short name")
        self.name.setMaxLength(40)
        self.addr = QLineEdit()
        self.addr.setMaxLength(500)
        self.word = QLineEdit(placeholderText="the word you searched for, e.g. test")
        self.lan = QCheckBox("It is on my own network (home server / NAS) – allow its local address")
        self.find_b = QPushButton(theme.icon("magnify"), "Find its search")
        self.find_b.clicked.connect(self._discover)
        self.msg = _label("")
        f = QFormLayout(self)
        if kind == "site":
            f.addRow(_label("Type the website's address and press “Find its search” – most sites describe their "
                            "search for apps (OpenSearch). If not: search the site in your browser for a word "
                            "(e.g. test), copy the address bar here and type that word below."))
            self.addr.setPlaceholderText("https://library.example.org   or   a search address from your browser")
            f.addRow("Address", self.addr)
            f.addRow("", self.find_b)
            f.addRow("Word you searched", self.word)
        elif kind == "searxng":
            f.addRow(_label("SearXNG is a free, open-source search server that asks Google, Bing, DuckDuckGo and "
                            "others for you. Run your own (e.g. with Docker) or use one you trust, with JSON output "
                            "switched on. Your search words go to that server."))
            self.addr.setPlaceholderText("https://searx.example.org   or   http://192.168.1.20:8080")
            f.addRow("Address", self.addr)
        else:
            f.addRow(_label("A search page opened in your browser with your words, e.g. "
                            "https://www.example.org/search?q={q}  –  {q} is where the words go."))
            self.addr.setPlaceholderText("https://www.example.org/search?q={q}")
            f.addRow("Address", self.addr)
        f.addRow("Name", self.name)
        if kind != "browser":
            f.addRow("", self.lan)
        f.addRow(self.msg)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok_b = bb.button(QDialogButtonBox.Ok)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def _discover(self):
        addr = self.addr.text().strip()
        if not addr:
            return
        self.find_b.setEnabled(False)
        self.msg.setText("Looking for the website's search…")
        lan = self.lan.isChecked()

        def ok(src):
            self.find_b.setEnabled(True)
            self.addr.setText(src["url"])
            if not self.name.text().strip():
                self.name.setText(src["name"])
            self.msg.setText("Found its search ✓ – press OK to add it.")

        def bad(msg):
            self.find_b.setEnabled(True)
            self.msg.setText(str(msg))
        run_in_thread(lambda: fd.discover_site(addr, self.s, lan), ok, bad)

    def _ok(self):
        addr = self.addr.text().strip()
        if self.kind == "site" and "{q}" not in addr and self.word.text().strip():
            try:
                addr = fd.from_browser_address(addr, self.word.text())
            except ValueError as e:
                self.msg.setText(str(e))
                return
        if self.kind == "site" and "{q}" not in addr:
            self.msg.setText("Press “Find its search”, or type the word you searched for so the app knows where the "
                             "search words go.")
            return
        name = self.name.text().strip() or (urlparse(addr.replace("{q}", "x")).hostname or "")
        ok, why, src = fd.check_source({"name": name, "kind": self.kind, "url": addr, "lan": self.lan.isChecked(),
                                        "on": True})
        if not ok:
            self.msg.setText(f"Not added: {why}.")
            return
        if self.kind != "searxng":
            self.result_source = src
            self.accept()
            return
        self.msg.setText("Trying a search on it…")             # Phase 32: only a server that really answers apps
        self.ok_b.setEnabled(False)

        def done(result):
            self.ok_b.setEnabled(True)
            good, reason = result
            if good:
                self.result_source = src
                self.accept()
            else:
                self.msg.setText(f"Not added: {reason}.")

        def failed(msg):
            self.ok_b.setEnabled(True)
            self.msg.setText(f"Not added: {msg}")
        run_in_thread(lambda: fd.test_searxng(src, self.s), done, failed)
