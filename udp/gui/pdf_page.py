"""PDF Tools page: one list of tools on the left, the chosen tool on the right."""
from __future__ import annotations

import dataclasses
import html
import itertools
import logging
import math
import os
import re
import time

import pymupdf as fitz
import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QIcon, QTextCursor, QImage, QKeySequence, QPainter, QPainterPath, QPainterPathStroker,
                           QPen, QPixmap, QPolygonF, QShortcut, QTransform)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox,
                               QDialog, QDialogButtonBox, QProgressDialog,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                               QRadioButton, QScrollArea, QSpinBox, QSplitter, QStackedWidget, QTabBar, QTableWidget,
                               QTableWidgetItem, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from .steps import Stepwise
from .. import page_objects as po
from .. import page_tree as ptree
from .. import pdf_convert as pcv
from .. import pdf_edit as pe
from .. import pdf_jobs
from .. import pdf_tools as pt
from ..config import Settings, last_folder, remember_folder
from ..utils import human_size
from . import save_live, spell_ui, theme
from . import drag_look, drops, live_doc, part_outline
from .parts_tree import EYE, LOCK, NAME, ROLE_CAN, ROLE_PATH, PartsTree, Row, Working
from .page_crop_ui import PageCrop
from .table_cells import PictureTables
from .bridge import init_ui_relay, run_in_thread, ui

TOOLS = [
    ("edit", "Edit text & pictures", "file-document-edit-outline",
     "Fix typos, change fonts, colours and sizes, add text, and move, resize, swap or delete pictures."),
    ("pages", "Organise pages", "file-multiple-outline",
     "All pages of the document you are editing: drag them into a new order, rotate, delete, duplicate, insert "
     "pages from files or the scanner, replace or extract pages – every change can be undone."),
    ("merge", "Merge", "set-merge", "Join PDFs, pictures, Word, Excel, PowerPoint and more into one PDF."),
    ("split", "Split", "call-split", "Split by page ranges, every N pages, one file per page, bookmarks or size."),
    ("compress", "Compress", "zip-box-outline", "Make a PDF smaller for email and WhatsApp."),
    ("from", "PDF → Word/Excel/PPT", "file-export-outline",
     "Editable Word, Excel tables, PowerPoint slides, pictures or plain text."),
    ("to", "Convert to PDF", "file-import-outline",
     "Pictures, web pages, Word, Excel, PowerPoint, HTML, EPUB, text → one PDF, optionally with a password."),
    ("scan", "Scan & enhance", "scanner",
     "Scan (Windows scanners, or network scanners with no driver), or clean up photos and scans – cut to the paper, "
     "split photos, black & white, restore colours, dust removal, levels, whiteout – PDF, TIFF or pictures."),
    ("ocr", "OCR – scans to text", "text-recognition",
     "Make scans and photos searchable, or turn them into an editable Word file. Hindi, Bengali and 100+ languages."),
    ("protect", "Password protect", "lock-outline",
     "Lock with a password (AES-256), stop copying, editing or printing – or unlock."),
    ("redact", "Redact", "marker",
     "Permanently black out private text and pictures, and remove hidden data, before sharing."),
    ("pagesetup", "Crop & resize pages", "crop",                    # Phase 79
     "Crop pages (or take off the white border by itself), put them on another paper size, and set the page "
     "numbers a viewer shows (i, ii, iii … 1, 2, 3)."),
    ("stamps", "Headers, footers & Bates", "file-certificate-outline",   # Phase 79
     "Headers and footers with page numbers, dates and the file name, Bates numbers across several files, a "
     "text or picture watermark, a background."),
    ("standards", "PDF/A & accessibility", "archive-outline",          # Phase 79
     "Check a PDF and make an archive copy (PDF/A), check it for screen readers and fix what can be fixed."),
    ("compare", "Compare two versions", "compare-horizontal",
     "See what was added, deleted or changed, side by side, and save a report."),
    ("review", "Comment & mark up", "comment-text-outline",       # Phase 76
     "Highlight, underline and strike out words, add notes, text boxes, shapes, arrows, the pen and stamps – "
     "a list of all comments with replies, and a summary."),
    ("fillsign", "Fill & sign", "draw-pen",                         # Phase 76
     "Type on any PDF, add the date, ticks and crosses, and your signature or initials – drawn, typed or a "
     "photo of your signature."),
    ("docinfo", "Bookmarks, links & more", "bookmark-multiple-outline",   # Phase 76
     "Bookmarks, links, attachments, layers, and the document's properties (title, author, how it opens)."),
    ("forms", "Forms – fill in & make", "form-textbox",          # Phase 65
     "Fill in a PDF form, make any PDF fillable (or let the app find the blanks), or fill one copy per row of a "
     "spreadsheet."),
    ("sign", "Sign digitally", "draw-pen",
     "Sign with a certificate – your own, a .pfx file or a USB token (DSC) – and check the signatures in a PDF."),
    ("batch", "Batch – a whole folder", "folder-multiple-outline",
     "Compress, protect, number, watermark, sign, OCR, convert… every file in a folder at once."),
]
PDF_FILTER = "PDF files (*.pdf);;All files (*)"
# Phase 143: a picture opened alone can be edited too, so the editor's Browse shows pictures beside the PDFs
EDIT_FILTER = ("PDFs and pictures (*.pdf *.png *.jpg *.jpeg *.webp *.heic *.heif *.avif *.bmp *.gif *.tif *.tiff);;PDF files (*.pdf);;"
               "All files (*)")


def _q(path: str) -> str:
    return QUrl.fromLocalFile(path).toString()


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


# ============================================================================ small widgets
def colour_swatch(c: str, size: int = 16):
    """Phase 100: a small rounded square of a colour, with a faint edge (so white shows on white)."""
    from PySide6.QtGui import QIcon
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(127, 127, 127, 140), 2))
    p.setBrush(QColor(c))
    p.drawRoundedRect(QRectF(1, 1, size * 2 - 2, size * 2 - 2), 6, 6)
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


class FileField(QWidget):
    changed = Signal(str)
    closed = Signal()                     # the ✕ button: stop working with this file
    loaded = Signal(str)                  # Phase 80: the tool really loaded this file (PDF Tools follows it)

    def __init__(self, placeholder="Choose a PDF…", filters=PDF_FILTER, mode="open", parent=None,
                 closable: bool | None = None, address: bool = False):
        super().__init__(parent)
        self.filters, self.mode = filters, mode
        self.address = address            # Phase 109.5: the whole path of the open file shown (Edit's top bar)
        self.accepted = ""                # the file the tool really has loaded
        self.edit = QLineEdit(placeholderText=placeholder, objectName="pathField")     # (Phase 67: quiet, not a box)
        self.edit.addAction(theme.icon("folder-outline" if mode == "folder" else "file-document-outline",
                                       theme.MUTED), QLineEdit.LeadingPosition)
        self.edit.editingFinished.connect(self._typed)
        b = QPushButton(theme.icon("folder-open-outline"), "Browse…")
        b.clicked.connect(self._browse)
        self.browse_b = b
        self.close_b = QPushButton(theme.icon("close"), "Close")
        self.close_b.setToolTip("Close this file (nothing is deleted)")
        self.close_b.clicked.connect(self.closed.emit)
        self.close_b.setVisible(False)
        self._closable = mode == "open" if closable is None else closable
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.edit, 1)
        lay.addWidget(b)
        lay.addWidget(self.close_b)
        self.edit.textChanged.connect(lambda _t: self._close_shown())
        # Phase 100 (the owner: "show only the PDF filename, not the raw Windows folder path"): an open file shows
        # its name; clicking in shows the whole path to edit, the tooltip always has it
        self._full, self._named, self._own = "", False, False
        self.edit.textChanged.connect(self._text_changed)
        self.edit.installEventFilter(self)
        self.setAcceptDrops(True)

    @property
    def path(self) -> str:
        return self._full if self._named else self.edit.text().strip().strip('"')

    def _close_shown(self) -> None:
        self.close_b.setVisible(self._closable and bool(self.edit.text().strip()))

    def _show(self, p: str) -> None:
        """Put this path in the field – as its name (an open file, while you aren't typing there) or in full."""
        self._full = p or ""
        self._own = True
        try:
            if self.mode == "open" and self._full and not self.edit.hasFocus() and not self.address:
                self.edit.setText(os.path.basename(self._full.rstrip("/\\")) or self._full)
                self._named = True
            else:
                # (Phase 101: shown the Windows way – a file window's "D:/Books/…" as "D:\\Books\\…")
                self.edit.setText(os.path.normpath(self._full) if self._full else "")
                self._named = False
        finally:
            self._own = False
        self.edit.setToolTip(os.path.normpath(self._full) if self._full else "")
        self.edit.setCursorPosition(0)

    def _text_changed(self, _t: str) -> None:
        if not self._own:                    # typed or pasted: that is the path now
            self._named = False

    def eventFilter(self, obj, e):
        from PySide6.QtCore import QEvent
        if obj is self.edit:
            if e.type() == QEvent.FocusIn and self._named:
                self._own = True
                self.edit.setText(os.path.normpath(self._full))
                self._own = False
                self._named = False
            elif e.type() == QEvent.FocusOut and self.mode == "open" and self._full and \
                    os.path.normpath(self.edit.text().strip().strip('"')) == os.path.normpath(self._full):
                self._show(self._full)
        return super().eventFilter(obj, e)

    def _typed(self):
        if self.path and self.accepted and os.path.normpath(self.path) == os.path.normpath(self.accepted):
            return                                       # (the same file, only written the Windows way)
        if self.path != self.accepted:
            self.changed.emit(self.path)

    def set(self, p: str, emit: bool = True):
        self._show(p)
        if emit:
            self.changed.emit(p)

    def accept(self, p: str):
        """The tool loaded this file."""
        self.accepted = p
        self._show(p)
        self.loaded.emit(p)

    def restore(self):
        """Loading was cancelled or failed: show the file that is really loaded again."""
        self._show(self.accepted)

    def clear(self):
        self.accepted = ""
        self._show("")

    def _browse(self):
        start = os.path.dirname(self.path) if self.path else last_folder()     # (Phase 60: the last folder used)
        if self.mode == "folder":
            p = QFileDialog.getExistingDirectory(self, "Choose a folder", start)
        elif self.mode == "save":
            p, _ = QFileDialog.getSaveFileName(self, "Save as", self.path or start, self.filters)
        else:
            p, _ = QFileDialog.getOpenFileName(self, "Open", start, self.filters)
        if p:
            remember_folder(p)
            self.set(p)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if urls:
            self.set(urls[0])


_KEEP_HINTS = re.compile(r"\s*[–-]\s*press Save to keep it(?:\s*\(Ctrl\+Z undoes it\))?\.?"
                         r"|\s*\(Ctrl\+Z undoes it\)\.?|\s*Ctrl\+Z undoes it\.?"
                         r"|\s*[–-]\s*Ctrl\+Y does it again\.?")


class _Said(QLabel):
    """106.1 (the owner: "remove 'press Save to keep it' and the bottom Undo – one pattern everywhere"): a finished
    change is said in a few words ("Deleted.", "Cleaned 17 pages.") that fade after 3 seconds; Undo / Redo live in the
    toolbar, and the Save button shows a dot while something isn't saved. Other messages (errors, results with files)
    stay as before."""

    def __init__(self):
        super().__init__("", wordWrap=True, textInteractionFlags=Qt.TextSelectableByMouse)
        from PySide6.QtWidgets import QGraphicsOpacityEffect
        self._fx = QGraphicsOpacityEffect(self)
        self._fx.setOpacity(1.0)
        self.setGraphicsEffect(self._fx)
        self._fade = QTimer(self, singleShot=True, interval=3000)
        self._fade.timeout.connect(self._fade_out)
        self._anim = None

    def setText(self, text):
        text = str(text or "")
        short = _KEEP_HINTS.sub("", text)
        short = re.sub(r"^(Changed|Erased|Rebuilt|Moved|Turned|Deleted) (?=[A-Z⚠])", r"\1. ", short)     # (Phase 133A: two sentences)
        short = re.sub(r"\s+\.", ".", short).replace("..", ".").strip()
        if self._anim is not None:
            self._anim.stop()
        self._fx.setOpacity(1.0)
        if short != text.strip():                    # (a change done: said briefly, then it fades)
            if short and short[-1] not in ".!?…)":
                short += "."
            super().setText(short)
            self._fade.start(min(12000, max(3000, 60 * len(short))))      # (Phase 133A: a long one can be read to its end)
        else:
            self._fade.stop()
            super().setText(text)

    def _fade_out(self):
        from PySide6.QtCore import QPropertyAnimation
        self._anim = QPropertyAnimation(self._fx, b"opacity", self)
        self._anim.setDuration(400)
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.finished.connect(lambda: (QLabel.setText(self, ""), self._fx.setOpacity(1.0)))
        self._anim.start()


class ResultBar(QWidget):
    """Progress, result message and Open / Show in folder buttons."""
    finished = Signal()                       # 30 Dec 2026: a work ended well (the pages beside a form look again)

    def __init__(self, parent=None):
        super().__init__(parent)
        from .work_mark import CalmBar
        self.prog = CalmBar()                              # (Phase 142: a thin still line; nothing moves over the page)
        self.prog.hide()
        self._clock = QTimer(self, interval=1000)          # (the words count the seconds of longer work)
        self._clock.timeout.connect(self._say)
        self._began, self._label = 0.0, ""
        self.msg = _Said()
        self.open_b = QPushButton(theme.icon("open-in-app"), "Open")
        self.open_b.setToolTip("Open")
        self.folder_b = QPushButton(theme.icon("folder-open-outline"), "Show in folder")
        self.here_b = QPushButton(theme.icon("file-document-edit-outline"), "Open here")     # Phase 80
        self.here_b.setToolTip("Open in PDF Tools")
        self.open_here = None                              # (set by the tool: path -> open it in PDF Tools)
        self.fix_b = QPushButton(theme.icon("wrench-outline"), "Fix it")   # Phase 83: the button that helps
        self.fix_b.clicked.connect(self._fix)
        self.fix_b.hide()
        self.fix_action = ""
        self.retry = None                                  # (Tool.run's failure: do the same work again)
        self.stop_ev = None                                # Phase 101: a job that can be stopped – its event
        self._busy_text = ""
        self.stop_b = QPushButton(theme.icon("stop"), "Stop")
        self.stop_b.setToolTip("Stop – nothing is saved")
        self.stop_b.clicked.connect(self._stop_job)
        self.stop_b.hide()
        self.open_b.clicked.connect(self._open)
        self.folder_b.clicked.connect(self._folder)
        self.here_b.clicked.connect(self._here)
        for b in (self.open_b, self.folder_b, self.here_b):
            b.hide()
        row = QHBoxLayout()
        self.row = row                                     # (Phase 96: a tool may add a button of its own –
        self.extras: list = []                             #  hidden again when the next work starts)
        row.addWidget(self.msg, 1)
        row.addWidget(self.stop_b)
        row.addWidget(self.fix_b)
        row.addWidget(self.here_b)
        row.addWidget(self.open_b)
        row.addWidget(self.folder_b)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.addWidget(self.prog)
        lay.addLayout(row)
        self.paths: list[str] = []
        self._watch = QTimer(self, interval=2500)          # the result deleted in Explorer: say so
        self._watch.timeout.connect(self._check)

    def _open(self):
        from .files import open_file
        if self.paths and not open_file(self, self.paths[0]):
            self._check()

    def _here(self):
        if self.paths and self.open_here and os.path.isfile(self.paths[0]):
            self.open_here(self.paths[0])
        else:
            self._check()

    def _here_shown(self) -> bool:
        p = self.paths[0] if self.paths else ""
        return bool(self.open_here and p.lower().endswith(".pdf") and os.path.isfile(p))

    def _folder(self):
        from .files import show_in_folder
        if self.paths and not show_in_folder(self, self.paths[0]):
            self._check()

    def _check(self):
        """Hide Open / Show in folder once the result file no longer exists."""
        if not self.paths or not self.isVisible():
            return
        if not any(os.path.exists(p) for p in self.paths):
            self._watch.stop()
            gone = os.path.basename(self.paths[0])
            self.paths = []
            self.open_b.hide()
            self.folder_b.hide()
            self.here_b.hide()
            self.msg.setStyleSheet(f"color:{theme.MUTED};")
            self.msg.setText(f"{gone} was moved or deleted.")

    def beside(self, on: bool) -> None:
        """Phase 100: a button right after the message (Undo) – the message keeps its own width, the room goes
        after the button; off: the message takes the room again, as before."""
        if self.row.count() < 3 or self.row.itemAt(2).spacerItem() is None:
            return
        self.row.setStretch(0, 0 if on else 1)
        self.row.setStretch(2, 1 if on else 0)
        self.msg.setMinimumWidth(min(700, self.msg.fontMetrics().horizontalAdvance(self.msg.text()) + 12)
                                 if on else 0)

    def clear(self):
        """Forget the last result (a new file was loaded, or the tool was reset)."""
        self.beside(False)
        for w in self.extras:
            w.hide()
        self._watch.stop()
        self.paths = []
        self._rest()
        self.msg.setStyleSheet("")
        self.msg.setText("")
        self.msg.setToolTip("")
        self.fix_b.hide()
        self.open_b.hide()
        self.folder_b.hide()
        self.here_b.hide()

    def busy(self, text="Working…", determinate=False):
        self.beside(False)
        for w in self.extras:
            w.hide()
        self.paths = []
        self._watch.stop()
        self.msg.setStyleSheet("")
        self.msg.setText(text)
        self.msg.setToolTip("")
        self._busy_text = text.rstrip("…. ")
        self.stop_b.setEnabled(True)
        self.stop_b.setVisible(self.stop_ev is not None)
        self.fix_b.hide()
        self.prog.setRange(0, 100 if determinate else 0)
        self.prog.setValue(0)
        self.prog.show()
        self._began, self._label = time.monotonic(), ""
        self._clock.start()
        self.open_b.hide()
        self.folder_b.hide()
        self.here_b.hide()

    def progress(self, frac: float, label: str = ""):
        self.prog.setRange(0, 100)
        self.prog.setValue(int(frac * 100))
        self._label = label
        if self.prog.isVisible():                         # Phase 101: "Converting – page 3 of 17"
            self._say()

    def _say(self) -> None:
        """Phase 142: what is being done, how far, and – from 3 seconds on – for how long: words, no movement."""
        if not self.prog.isVisible() or (self.stop_ev is not None and self.stop_ev.is_set()):
            self._clock.stop() if not self.prog.isVisible() else None
            return
        t = self._busy_text
        if self._label:
            t = f"{t} – {self._label}" if t else self._label
        elif self.prog.known and self.prog.value() > 0:
            t = f"{t}… {self.prog.value()} %"
        else:
            t += "…"
        gone = int(time.monotonic() - self._began)
        self.msg.setText(f"{t} · {gone} s" if gone >= 3 else t)

    def _rest(self) -> None:
        self.prog.hide()
        self._clock.stop()

    def _stop_job(self):
        if self.stop_ev is not None:
            self.stop_ev.set()
            self.stop_b.setEnabled(False)
            self.msg.setText("Stopping…")

    def done(self, text: str, paths: list[str] | None = None):
        self._rest()
        self.stop_b.hide()
        self.stop_ev = None
        self.fix_b.hide()
        self.msg.setToolTip("")
        self.msg.setStyleSheet(f"color:{theme.OK};")
        self.msg.setText(text)
        self.paths = [p for p in (paths or []) if p]
        self.open_b.setVisible(bool(self.paths) and os.path.isfile(self.paths[0]))
        self.folder_b.setVisible(bool(self.paths))
        self.here_b.setVisible(self._here_shown())
        if self.paths:
            self._watch.start()
        self.finished.emit()

    def say(self, text: str) -> None:
        """A plain sentence: nothing went wrong, nothing was saved (30 Dec 2026)."""
        self.fail(" ")
        self.msg.setStyleSheet("")
        self.msg.setText(text)

    def fail(self, text: str, retry=None):
        self.beside(False)
        for w in self.extras:
            w.hide()
        self.retry = retry
        self._rest()
        self.stop_b.hide()
        self.stop_ev = None
        self._watch.stop()
        self.paths = []
        self.open_b.hide()
        self.folder_b.hide()
        self.here_b.hide()
        self.msg.setStyleSheet(f"color:{theme.ERR};")
        self.msg.setToolTip("")
        self.fix_b.hide()
        self.fix_action = ""
        from .. import explain
        h = explain.explain(text)
        if h is None:
            self.msg.setText(text)
            return
        # Phase 83: the plain words first, the original message under them (it names the file) – and a button
        raw = " ".join(str(text).split())
        self.msg.setStyleSheet("")
        self.msg.setText(f"<b style='color:{theme.ERR}'>{html.escape(h.title)}</b> – {html.escape(h.text)}<br>"
                         f"<span style='color:{theme.MUTED}'>{html.escape(raw[:220] + ('…' if len(raw) > 220 else ''), quote=False)}</span>")
        self.msg.setToolTip(raw)
        from .fixes import available
        acts = available(h, {"retry": self.retry})
        if acts:
            self.fix_action, label = acts[0]
            self.fix_b.setText(label)
            self.fix_b.show()

    def _fix(self):
        from .fixes import run
        run(self.fix_action, self, {"retry": self.retry})


def ask_password(parent, path: str) -> str | None:
    pw, ok = QInputDialog.getText(parent, "Password", f"{os.path.basename(path)} is protected. Password:",
                                  QLineEdit.Password)
    return pw if ok else None


log = logging.getLogger(__name__)
_PASSWORDS: dict[str, str] = {}      # Phase 80: a PDF's password, asked once per run (in memory only, never saved)


def _pw_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def open_with_password(parent, path: str, need: str | None = None):
    """Open a PDF (from memory), asking for its open password or – when the author restricted changes –
    its permissions (owner) password. Returns (doc, password) or (None, ''). Phase 80: a password given once is
    remembered while the app runs, so going from tool to tool with the same PDF doesn't ask again."""
    pw = _PASSWORDS.get(_pw_key(path), "")
    while True:
        try:
            doc = pt.open_pdf(path, pw, need)
            if pw:
                _PASSWORDS[_pw_key(path)] = pw
            return doc, pw
        except pt.PdfError as e:
            msg = str(e)
            if "owner" in msg:
                got, ok = QInputDialog.getText(parent, "Permissions password", msg + "\n\nPermissions password:",
                                               QLineEdit.Password)
                if not ok:
                    return None, ""
                pw = got
            elif "password" in msg.lower():
                got = ask_password(parent, path)
                if got is None:
                    return None, ""
                pw = got
            else:
                QMessageBox.warning(parent, "PDF Tools", msg)
                return None, ""


def password_for(parent, path: str, need: str | None = None) -> str | None:
    """The password a job needs for this file ('' when none); None when the user cancelled."""
    s = parent.open_doc(path) if hasattr(parent, "open_doc") else None
    if live_doc.is_newer(s):                         # (30 Dec: the job gets what is open – its password is known)
        return s.password or ""
    if not path.lower().endswith(".pdf"):
        return ""
    doc, pw = open_with_password(parent, path, need)
    if doc is None:
        return None
    doc.close()
    return pw


def doc_title(widget, doc) -> str:
    """The file name to show when printing: the tool's file (documents are opened from memory), else the PDF's."""
    w = widget
    while w is not None:
        acc = getattr(getattr(w, "file", None), "accepted", "")
        if isinstance(acc, str) and acc:
            return os.path.basename(acc)
        w = w.parentWidget()
    return os.path.basename(getattr(doc, "name", "") or "") or "Document"


def _close_rect(a, b, tol: float = 0.05) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(fitz.Rect(a), fitz.Rect(b)))


# ============================================================================ page view
class PdfCanvas(QWidget):
    OUTLINE = "#8a8f98"                   # Phase 97: hover / selection outlines – a neutral grey, dotted
    DRAG_START = 4                        # Phase 97: pixels the pointer moves before a drag starts
    SLOP = 8                              # Phase 97: pixels around a thin line / a small thing that still pick it
    clicked = Signal(float, float)        # page coordinates (as in the PDF, not rotated)
    rect_drawn = Signal(object)           # fitz.Rect
    words_drawn = Signal(object)          # 30 Dec 2026: mode "words" – the words dragged over, as the page has them
    rect_moved = Signal(object)           # fitz.Rect (selection dragged / resized)
    laid_out = Signal()                   # the page was drawn again (zoom, page, edit)
    marquee = Signal(object)              # Phase 68: a box dragged over an empty spot (fitz.Rect) – select inside
    dragging = Signal(object)             # Phase 72: the box while it is dragged / resized (fitz.Rect) – live values
    rect_copied = Signal(object)          # Phase 72: the selection dragged with Ctrl or Alt held – a copy goes there
    menu_at = Signal(float, float, object)   # Phase 72: right-click (page x, y, global QPoint)
    crop_changed = Signal()               # Phase 72: the crop corners moved
    stroke_drawn = Signal(object)         # Phase 76: mode "ink" – a freehand stroke ([fitz.Point, …], page coords)
    line_drawn = Signal(object, object)   # Phase 76: mode "line" – from, to (fitz.Point, page coordinates)
    hovered = Signal(float, float)        # Phase 94: the pointer moved over the page (page coordinates)
    left = Signal()                       # Phase 94: the pointer left the page
    brushed = Signal(object)              # Phase 133A: mode "brush" – where the eraser went ([fitz.Point, …], page)
    rect_turned = Signal(float)           # Phase 133A: the selection turned with its round handle (degrees clockwise)
    double = Signal()                     # Phase 128: a double-click that reached the page itself
    again = Signal(float, float)          # Phase 133A: a second click soon after on a selected thing (no drag)
    tapped = Signal(float, float)         # Phase 133A: a click (no drag) on one of several selected things
    touched = Signal(float, float)        # Phase 143: a click (no drag) on the one selected thing

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pix: QPixmap | None = None
        self.to_disp = fitz.Identity
        self.from_disp = fitz.Identity
        self.overlays: list[tuple] = []   # (rect, fill QColor, border QColor)
        self.selected = None              # fitz.Rect
        self.movable = False
        self.idle_cursor = None           # Phase 109.5: the pointer while nothing else is meant (Copy look: a brush)
        self.resizable = True             # (several things selected: they move together, but aren't resized)
        self.pad = 0                      # text boxes: the frame sits a little outside the text (drag it)
        self.mode = "click"               # click | draw | words | ink | line | brush
        self.words_of = None              # mode "words": f(from, to) -> the words between two points of the page
        self._flow: list = []             # … and those under the drag right now
        self.grab_ok = None               # Phase 133A: f(x, y) -> whether the selected thing is taken hold of there
        self.marquee_ok = None            # Phase 68: f(x, y) -> True when a drag starting there selects a box
        self.mods = Qt.NoModifier         # the keys held at the last click (Shift / Ctrl + click: add to selection)
        self._drag = None                 # ("draw"|"move"|"resize"|"marquee"|"copy", start QPointF, start rect)
        self._temp = None
        self._ghost = None                # Phase 72: the selected thing's pixels, shown under the pointer while dragged
        self._cut = None                  # 30 Dec 2026: … its ink alone, cut out of what is on the screen (gui/drag_look.py)
        self._held = None                 # 30 Dec 2026: let go, and the page is being changed: it stays where it was dropped
        self.first = None                 # … f(): called before a press on the page does anything
        self.waits = False                # … the editor finishes the move in a moment (it is still being cut out)
        # Phase 72: crop with four corners (page coordinates) inside `crop_bounds`; "normal" keeps a rectangle (and
        # `crop_ratio` = width / height, None = freeform), "perspective" moves each corner on its own
        self.crop_quad = None
        self.crop_bounds = None
        self.crop_kind = "normal"
        self.crop_ratio = None
        self._crop_grab = None
        self.stroke_color = theme.MARK     # Phase 76: the live pen / line colour
        self.hover = None                     # Phase 94: what a click would pick (fitz.Rect) – a faint outline
        self.sel_path = None                  # 31 Dec 2026: the outline of a selected group (QPainterPath, page coordinates)
        self.hover_path = None                # 31 Dec 2026: … its exact outline (QPainterPath, page coordinates)
        self.point_path = None                # … and that of the thing whose row is pointed at
        self.point = None                     # 30 Dec 2026: the thing whose row in the list is pointed at (fitz.Rect)
        self.guides = False                   # Phase 96: rulers and a centimetre grid over the page
        self.typed = None                     # (31 Dec 2026: where the line being typed is now – only while it covers the page)
        self.cover = None                     # Phase 133A: (QPoint, QPixmap) – the page without the words being typed
        self.brush = 14.0                     # Phase 133A: how wide the eraser's brush is, in points
        self.painted = None                   # … a list: strokes stay on the page until they are used [(page points, width)]
        self._at = None                       # … and where the pointer is (its circle)
        self.turnable = False                 # Phase 133A: the selection has a round handle that turns it
        self._turn = 0.0
        self.look = None                      # Phase 133A: the selected thing cut out: (picture, its place, the paper left
        #                                       behind or None, that paper's place) – shown while it is dragged
        self.pieces: list = []                # Phase 133A: several things selected – the box of each (fitz.Rect): only they
        #                                       show under the pointer while they are dragged, not what lies between them
        self.pressed = None                   # … where the last click was (fitz.Point)
        self._handle = None                   # Phase 94: which of the 8 handles is being dragged
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)    # (Delete / the arrow keys reach the editor after a click)

    FULL_PX = 6_000_000     # Phase 131: a page picture up to this is drawn whole; a larger one only where you look
    _big = None             # (page, matrix, full size) while only the part in view is drawn
    pix_at = QPoint(0, 0)   # where `pix` lies on the canvas

    def show_page(self, page: fitz.Page, zoom: float):
        self.cover = None
        self._held, self.waits = None, False
        mat = fitz.Matrix(zoom, zoom)
        size = (page.rect * mat).irect
        self.to_disp = page.rotation_matrix * mat
        self.from_disp = ~self.to_disp
        if size.width * size.height > self.FULL_PX:        # zoomed far into a big page: A0 at 400 % took 9 s whole
            self._big = (page, mat, size)
            self.setFixedSize(size.width, size.height)
            self._draw_part()
        else:
            self._big, self.pix_at = None, QPoint(0, 0)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
            self.pix = QPixmap.fromImage(img)
            self.setFixedSize(self.pix.size())
        self.update()
        self.laid_out.emit()

    def _draw_part(self) -> None:
        """The part of a big page that is in view, with a margin, so a small scroll needs no new drawing."""
        page, mat, size = self._big
        whole = QRect(0, 0, size.width, size.height)
        seen = self.visibleRegion().boundingRect()
        if seen.isEmpty():                                  # (not on screen yet: a window's worth at the top left)
            seen = QRect(0, 0, 1600, 1000)
        seen = seen.intersected(whole)
        part = seen.adjusted(-seen.width() // 3, -seen.height() // 2,
                             seen.width() // 3, seen.height() // 2).intersected(whole)
        try:
            clip = fitz.Rect(size.x0 + part.x(), size.y0 + part.y(), size.x0 + part.x() + part.width(),
                             size.y0 + part.y() + part.height()) * ~mat
            pix = page.get_pixmap(matrix=mat, clip=clip, alpha=False)
        except Exception:  # noqa: BLE001 – (the document was closed under us: keep what is shown)
            self._big = None
            return
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
        self.pix = QPixmap.fromImage(img)
        self.pix_at = QPoint(pix.x - size.x0, pix.y - size.y0)

    def piece(self, areas: list) -> tuple:
        """The page's picture where these boxes lie, and where it lies: (QPixmap, QPoint). Far zoomed in, only the part in view is drawn –
        a line of text goes on beyond it (31 Dec 2026: its old letters showed there after scrolling), so that piece is drawn by itself."""
        whole = QRectF(areas[0])
        for a in areas[1:]:
            whole = whole.united(a)
        pad = max(16, int(1.2 * areas[0].height()))
        r = whole.toAlignedRect().adjusted(-pad, -pad, pad, pad).intersected(QRect(0, 0, self.width(), self.height()))
        have = QRect(self.pix_at, self.pix.size())
        if have.contains(r):
            return self.pix.copy(r.translated(-self.pix_at)), r.topLeft()
        if not self._big or r.width() * r.height() > 24_000_000:
            return self.pix, self.pix_at
        page, mat, size = self._big
        try:
            clip = fitz.Rect(size.x0 + r.x(), size.y0 + r.y(), size.x0 + r.right() + 1, size.y0 + r.bottom() + 1) * ~mat
            pix = page.get_pixmap(matrix=mat, clip=clip, alpha=False)
        except Exception:  # noqa: BLE001 – (what is shown, then)
            return self.pix, self.pix_at
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
        return QPixmap.fromImage(img), QPoint(pix.x - size.x0, pix.y - size.y0)

    CM = 72 / 2.54                            # (one centimetre in PDF points)

    def _paint_guides(self, p: QPainter) -> None:
        """Phase 96: a grid every centimetre (stronger every 5) and rulers along the top and the left edge, in
        centimetres from the page's top-left corner as it is shown."""
        w, h = self.width(), self.height()
        k = abs((fitz.Rect(0, 0, self.CM, self.CM) * self.to_disp).width) or 1.0   # (pixels per cm, any turn)
        line = QColor(theme.MARK)
        n = 0
        x = 0.0
        while x <= w:
            line.setAlpha(70 if n % 5 == 0 else 28)
            pen = QPen(line, 1)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawLine(QPointF(int(x) + 0.5, 0), QPointF(int(x) + 0.5, h))
            x += k
            n += 1
        n, y = 0, 0.0
        while y <= h:
            line.setAlpha(70 if n % 5 == 0 else 28)
            pen = QPen(line, 1)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawLine(QPointF(0, int(y) + 0.5), QPointF(w, int(y) + 0.5))
            y += k
            n += 1
        band = 16
        p.fillRect(QRectF(0, 0, w, band), QColor(255, 255, 255, 225))
        p.fillRect(QRectF(0, 0, band, h), QColor(255, 255, 255, 225))
        p.setPen(QColor(theme.MUTED))
        f = p.font()
        f.setPixelSize(9)
        p.setFont(f)
        half = k / 2
        i = 0
        while i * half <= max(w, h):
            pos = i * half
            tick = 7 if i % 2 == 0 else 4
            if pos <= w:
                p.drawLine(QPointF(pos, band - tick), QPointF(pos, band))
                if i % 2 == 0 and i and (k > 22 or i % 4 == 0):
                    p.drawText(QPointF(pos + 2, 9), str(i // 2))
            if pos <= h:
                p.drawLine(QPointF(band - tick, pos), QPointF(band, pos))
                if i % 2 == 0 and i and (k > 22 or i % 4 == 0):
                    p.drawText(QPointF(2, pos - 2), str(i // 2))
            i += 1

    def disp(self, r) -> QRectF:
        rr = fitz.Rect(r) * self.to_disp
        return QRectF(rr.x0, rr.y0, rr.width, rr.height)

    def page_pt(self, p: QPointF) -> fitz.Point:
        return fitz.Point(p.x(), p.y()) * self.from_disp

    def let_go(self) -> None:
        """The thing that was dropped is where it belongs (or stays where it was): the picture of the drag goes."""
        self._held, self.waits = None, False
        self.update()

    def paintEvent(self, e):
        if self._held is None or self._drag:
            self._paint(e)
            return
        was = self._drag, self._temp, self._ghost, self._cut
        self._drag, self._temp, self._ghost, self._cut = self._held
        try:
            self._paint(e)
        finally:
            self._drag, self._temp, self._ghost, self._cut = was

    def _paint(self, _e):
        if not self.pix:
            return
        if self._big:                                       # Phase 131: scrolled past what was drawn?
            seen = self.visibleRegion().boundingRect()
            if not seen.isEmpty() and not QRect(self.pix_at, self.pix.size()).contains(seen):
                self._draw_part()
        p = QPainter(self)
        p.drawPixmap(self.pix_at, self.pix)
        if self.cover is not None:
            p.drawPixmap(*self.cover)
        if self.guides:
            self._paint_guides(p)
        moving = self._drag is not None and self._drag[0] == "move" and self._temp is not None
        for ov in self.overlays:                 # (Phase 94: hairlines – 1 px at any zoom, never a heavy frame)
            r, fill, border = ov[:3]
            if moving and any(fitz.Rect(q) == fitz.Rect(r) for q in self.pieces):
                continue                         # (30 Dec: the frames of what is on its way don't stay behind)
            if border:
                pen = QPen(border, 1, ov[3] if len(ov) > 3 else Qt.SolidLine)
                pen.setCosmetic(True)
                p.setPen(pen)
            else:
                p.setPen(Qt.NoPen)
            p.setBrush(fill if fill else Qt.NoBrush)
            p.drawRect(self._crisp(self.disp(r)))
        if self.crop_quad is not None:
            self._paint_crop(p)
            return
        if self.point is not None and self._drag is None:
            self._paint_point(p)
        if self._flow:
            c = QColor(self.stroke_color)
            c.setAlpha(110)
            for w in self._flow:
                p.fillRect(self.disp(fitz.Rect(w[:4])), c)
        if self._drag and self._drag[0] in ("ink", "line") and len(self._drag[2]) >= 2:   # (Phase 76: live stroke)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(self.stroke_color), 2))
            pts = self._drag[2]
            for a, b in zip(pts, pts[1:]):
                p.drawLine(a, b)
        if self.mode == "brush":
            self._paint_brush(p)
        if self._drag and self._drag[0] == "turn":
            self._paint_turn(p)
            return
        if self.look is not None and self._temp is not None and self._drag and \
                self._drag[0] in ("move", "resize", "copy"):
            self._paint_look(p, self.look)
        elif self._cut is not None and self._temp is not None and self._drag and \
                self._drag[0] in ("move", "resize", "copy"):
            self._paint_look(p, self._cut)
        elif self._ghost is not None and self._temp is not None and self._drag and \
                self._drag[0] in ("move", "resize", "copy"):
            if self._drag[0] != "copy":                  # (moved: its old place shows as empty for now)
                for q in [self.disp(r) for r in self.pieces] or [self._drag[2]]:
                    p.fillRect(q, QColor(255, 255, 255, 190))
            p.setOpacity(0.88)
            p.drawPixmap(self.disp(self._temp), self._ghost, QRectF(self._ghost.rect()))
            p.setOpacity(1.0)
        sel = self._temp if self._temp is not None else self.selected
        grey = QColor(self.OUTLINE)
        if self.hover is not None and self._drag is None and (sel is None or fitz.Rect(self.hover) != fitz.Rect(sel)):
            if self.hover_path is not None:
                self._paint_outline(p, self.hover_path)
        if self.sel_path is not None and sel is not None and self._temp is None and self._held is None:
            self._paint_outline(p, self.sel_path)
        if self.hover is not None and self.hover_path is None and self._drag is None and \
                (sel is None or fitz.Rect(self.hover) != fitz.Rect(sel)):
            hv = QColor(grey)                    # Phase 94: what a click would pick – a faint outline, no fill
            hv.setAlpha(120)                     # (Phase 97: grey and dotted, fainter than the selection)
            pen = QPen(hv, 1, Qt.DotLine)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRect(self._crisp(self._min_size(self.disp(self.hover))))
        if sel is not None:
            # Phase 94 (the owner: "the heavy lines and boxes look vibe-coded"): the way Acrobat and the design
            # programs show a selection – one 1-px line in the accent colour, no fill over the page, small white
            # square handles at the corners and the middle of each side
            # Phase 97 (the owner's specification: "a faint, neutral gray single-pixel dotted outline … no
            # saturated fills or high-contrast accent colors on selection bounds"): one grey dotted pixel line,
            # small white handles with a grey edge – nothing coloured over the page
            q = self.sel_disp() if self._temp is None else \
                self._min_size(self.disp(sel).adjusted(-self.pad, -self.pad, self.pad, self.pad))
            dashed = bool(self._drag and self._drag[0] in ("draw", "marquee"))
            pen = QPen(grey, 1, Qt.DashLine if dashed else Qt.DotLine)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.setBrush(QColor(0, 0, 0, 8) if dashed else Qt.NoBrush)
            p.drawRect(self._crisp(q))
            if self.movable and not dashed and self.resizable:
                edge = QPen(grey, 1)
                edge.setCosmetic(True)
                p.setPen(edge)
                p.setBrush(QColor("#ffffff"))
                for c in self._handles(q):
                    p.drawRect(self._crisp(QRectF(c.x() - 3, c.y() - 3, 6, 6)))
                if self.turnable and self._temp is None:
                    c = self._turn_at(q)
                    p.drawLine(QPointF(q.center().x(), q.top()), c)
                    p.setRenderHint(QPainter.Antialiasing)
                    p.drawEllipse(c, 4.5, 4.5)

    def _paint_outline(self, p, path) -> None:
        """31 Dec 2026 (the owner: "shows its exact outline before I click, not only a box"): dark with a light edge – seen on
        paper and on ink, and no colour laid over the page."""
        m = self.to_disp
        shown = QTransform(m.a, m.b, m.c, m.d, m.e, m.f).map(path)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(Qt.NoBrush)
        for colour, width in (("#ffffff", 3.0), ("#1b1b1b", 1.4)):
            pen = QPen(QColor(colour), width)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.drawPath(shown)
        p.restore()

    def _paint_point(self, p):
        """The thing a row of the list stands for: framed, the rest of the page a little darker."""
        if self.point_path is not None:
            self._paint_outline(p, self.point_path)
            return
        q = self._min_size(self.disp(self.point)).adjusted(-3, -3, 3, 3)
        p.save()
        if q.width() * q.height() < 0.5 * self.width() * self.height():
            path = QPainterPath()
            path.addRect(QRectF(self.rect()))
            path.addRect(q)
            p.fillPath(path, QColor(0, 0, 0, 46))
        p.setBrush(Qt.NoBrush)
        for grow, colour, width in ((1, "#ffffff", 1), (0, "#1b1b1b", 2)):
            pen = QPen(QColor(colour), width)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawRect(q.adjusted(-grow, -grow, grow, grow))
        p.restore()

    # ---- Phase 133A: the eraser's brush, turning, and a thing cut out of the scan shown while it is dragged
    TURN_UP = 20                          # how far the round handle stands above the frame (pixels)

    def _turn_at(self, q: QRectF) -> QPointF:
        return QPointF(q.center().x(), q.top() - self.TURN_UP if q.top() > self.TURN_UP + 6 else q.top() + self.TURN_UP)

    def _on_turn(self, pos: QPointF) -> bool:
        if not self.turnable or not self.movable or self.selected is None:
            return False
        c = self._turn_at(self.sel_disp())
        return abs(pos.x() - c.x()) <= 8 and abs(pos.y() - c.y()) <= 8

    def brush_px(self) -> float:
        return max(2.0, self.brush * math.hypot(self.to_disp.a, self.to_disp.b))

    def _paint_brush(self, p):
        w = self.brush_px()
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        k = math.hypot(self.to_disp.a, self.to_disp.b)
        lines = [([QPointF(*(fitz.Point(q) * self.to_disp)) for q in pts], max(2.0, wide * k)) for pts, wide in self.painted or ()]
        if self._drag and self._drag[0] == "brush":
            lines.append((self._drag[2], w))
        area = QPainterPath()
        area.setFillRule(Qt.WindingFill)
        for pts, wide in lines:
            path = QPainterPath(pts[0])
            for q in pts[1:]:
                path.lineTo(q)
            if len(pts) == 1:
                path.lineTo(pts[0] + QPointF(0.01, 0))
            pen = QPainterPathStroker()
            pen.setWidth(wide)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            area.addPath(pen.createStroke(path))
        if lines:                                            # (one even colour, also where strokes cross)
            c = QColor(theme.MARK)
            c.setAlpha(90)
            p.fillPath(area.simplified(), c)
        if self._at is not None:
            p.setBrush(Qt.NoBrush)
            for col, r in ((QColor(255, 255, 255, 200), w / 2 + 1), (QColor(40, 48, 60, 220), w / 2)):
                p.setPen(QPen(col, 1))
                p.drawEllipse(self._at, r, r)
        p.restore()

    def _paint_look(self, p, look):
        """The thing itself under the pointer, see-through round it, and the clean paper where it stood."""
        pic, where, paper, there = look
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        if paper is not None and self._drag[0] != "copy":
            p.drawPixmap(self.disp(there), paper, QRectF(paper.rect()))
        a, b, w = fitz.Rect(self.selected), fitz.Rect(self._temp), fitz.Rect(where)
        kx, ky = b.width / max(1e-6, a.width), b.height / max(1e-6, a.height)
        r = fitz.Rect(b.x0 + (w.x0 - a.x0) * kx, b.y0 + (w.y0 - a.y0) * ky, b.x0 + (w.x1 - a.x0) * kx,
                      b.y0 + (w.y1 - a.y0) * ky)
        p.drawPixmap(self.disp(r), pic, QRectF(pic.rect()))

    def _paint_turn(self, p):
        q = self._drag[2]
        pic, src = (self.look[0], self.disp(self.look[1])) if self.look is not None else (self._ghost, q)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        if self.look is not None and self.look[2] is not None:
            p.drawPixmap(self.disp(self.look[3]), self.look[2], QRectF(self.look[2].rect()))
        elif self.look is None:
            p.fillRect(q, QColor(255, 255, 255, 190))
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.translate(q.center())
        p.rotate(self._turn)
        p.translate(-q.center())
        if pic is not None:
            p.drawPixmap(src, pic, QRectF(pic.rect()))
        pen = QPen(QColor(self.OUTLINE), 1, Qt.DotLine)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRect(q)
        p.restore()
        p.setPen(QPen(QColor("#1f2933")))
        box = QRectF(q.center().x() - 26, q.top() - 26 if q.top() > 30 else q.top() + 6, 52, 20)
        p.fillRect(box, QColor("#ffffff"))
        p.drawText(box, Qt.AlignCenter, f"{self._turn:.0f}°")

    def wheelEvent(self, e):
        e.ignore()

    # ---- Phase 72: crop with corners
    CROP_HANDLE = 7

    def set_crop(self, quad, bounds, kind: str = "normal", ratio=None):
        """Start (quad = 4 page points) or end (None) cropping."""
        self.crop_quad = [fitz.Point(*q) for q in quad] if quad else None
        self.crop_bounds = fitz.Rect(bounds) if bounds is not None else None
        self.crop_kind, self.crop_ratio = kind, ratio
        if self.crop_quad and kind == "normal":
            self._square_up()
        self._crop_grab = None
        self.update()

    def crop_rect(self) -> fitz.Rect:
        q = self.crop_quad or []
        return fitz.Rect(min(p.x for p in q), min(p.y for p in q), max(p.x for p in q), max(p.y for p in q))

    def _square_up(self, keep: int | None = None):
        """Normal crop: the corners as a rectangle (with the ratio, when one is chosen – the corner opposite
        `keep`… stays where it is), inside the picture."""
        r = self.crop_rect() & self.crop_bounds if self.crop_bounds is not None else self.crop_rect()
        if self.crop_ratio:
            k = float(self.crop_ratio)
            w, h = r.width, r.height
            if w / max(h, 0.01) > k:
                w = h * k
            else:
                h = w / k
            if keep is None:                                  # (centred in the old box)
                c = (r.tl + r.br) / 2
                r = fitz.Rect(c.x - w / 2, c.y - h / 2, c.x + w / 2, c.y + h / 2)
            else:                                             # (the opposite corner stays put)
                anchor = [r.br, fitz.Point(r.x0, r.y1), r.tl, fitz.Point(r.x1, r.y0)][keep]
                sx = -1 if keep in (0, 3) else 1
                sy = -1 if keep in (0, 1) else 1
                other = fitz.Point(anchor.x + sx * w, anchor.y + sy * h)
                r = fitz.Rect(min(anchor.x, other.x), min(anchor.y, other.y), max(anchor.x, other.x),
                              max(anchor.y, other.y))
        self.crop_quad = [r.tl, fitz.Point(r.x1, r.y0), r.br, fitz.Point(r.x0, r.y1)]

    def _paint_crop(self, p):
        b = self.disp(self.crop_bounds) if self.crop_bounds is not None else QRectF(self.rect())
        pts = [QPointF(*(tuple(fitz.Point(q) * self.to_disp))) for q in self.crop_quad]
        path = QPainterPath()
        path.addRect(b)
        inner = QPainterPath()
        inner.moveTo(pts[0])
        for q in pts[1:]:
            inner.lineTo(q)
        inner.closeSubpath()
        p.setRenderHint(QPainter.Antialiasing)
        p.fillPath(path.subtracted(inner), QColor(15, 23, 42, 120))
        p.setPen(QPen(QColor(255, 255, 255, 150), 1))
        for t in (1 / 3, 2 / 3):                             # thirds lines
            p.drawLine(pts[0] + (pts[1] - pts[0]) * t, pts[3] + (pts[2] - pts[3]) * t)
            p.drawLine(pts[0] + (pts[3] - pts[0]) * t, pts[1] + (pts[2] - pts[1]) * t)
        p.setPen(QPen(QColor(theme.MARK), 2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(inner)
        p.setBrush(QColor("#ffffff"))
        h = self.CROP_HANDLE
        for q in pts:
            p.drawRect(QRectF(q.x() - h, q.y() - h, 2 * h, 2 * h))

    def _crop_corner(self, pos: QPointF) -> int | None:
        for i, q in enumerate(self.crop_quad or []):
            d = fitz.Point(q) * self.to_disp
            if abs(d.x - pos.x()) <= self.CROP_HANDLE + 4 and abs(d.y - pos.y()) <= self.CROP_HANDLE + 4:
                return i
        if self.crop_kind == "normal" and self.crop_quad:      # (30 Dec: a side can be dragged too – 4 top, 5 right …)
            pts = [fitz.Point(q) * self.to_disp for q in self.crop_quad]
            for i in range(4):
                a, b = pts[i], pts[(i + 1) % 4]
                flat = abs(a.y - b.y) < abs(a.x - b.x)
                near = abs(pos.y() - a.y) if flat else abs(pos.x() - a.x)
                lo, hi = sorted((a.x, b.x) if flat else (a.y, b.y))
                if near <= self.CROP_HANDLE and lo < (pos.x() if flat else pos.y()) < hi:
                    return 4 + i
        return None

    def _crop_side(self, side: int, at: fitz.Point, old) -> None:
        """One side of the frame dragged; with fixed proportions the frame grows evenly to both sides of it."""
        xs, ys = [q.x for q in old], [q.y for q in old]
        r = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
        b = self.crop_bounds or r
        if side == 0:
            r.y0 = min(at.y, r.y1 - 4)
        elif side == 1:
            r.x1 = max(at.x, r.x0 + 4)
        elif side == 2:
            r.y1 = max(at.y, r.y0 + 4)
        else:
            r.x0 = min(at.x, r.x1 - 4)
        if self.crop_ratio:
            k, c = float(self.crop_ratio), (min(xs) + max(xs)) / 2 if side in (0, 2) else (min(ys) + max(ys)) / 2
            lo, hi = (b.x0, b.x1) if side in (0, 2) else (b.y0, b.y1)
            long = r.height * k if side in (0, 2) else r.width / k
            cut = min(1.0, (hi - lo) / long)
            long *= cut
            deep = (r.height if side in (0, 2) else r.width) * cut
            a = min(max(c - long / 2, lo), hi - long)
            if side in (0, 2):
                r.x0, r.x1 = a, a + long
                r.y0, r.y1 = (r.y1 - deep, r.y1) if side == 0 else (r.y0, r.y0 + deep)
            else:
                r.y0, r.y1 = a, a + long
                r.x0, r.x1 = (r.x1 - deep, r.x1) if side == 3 else (r.x0, r.x0 + deep)
        self.crop_quad = [r.tl, fitz.Point(r.x1, r.y0), r.br, fitz.Point(r.x0, r.y1)]

    def _crop_inside(self, pos: QPointF) -> bool:
        poly = QPolygonF([QPointF(*(tuple(fitz.Point(q) * self.to_disp))) for q in self.crop_quad])
        return poly.containsPoint(pos, Qt.OddEvenFill)

    def _crop_drag(self, pos: QPointF):
        kind, start, old = self._crop_grab
        b = self.crop_bounds
        pt_ = self.page_pt(pos)
        if b is not None:
            pt_ = fitz.Point(min(max(pt_.x, b.x0), b.x1), min(max(pt_.y, b.y0), b.y1))
        if kind == "all":
            s = self.page_pt(start)
            dx, dy = pt_.x - s.x, pt_.y - s.y
            if b is not None:
                xs, ys = [q.x for q in old], [q.y for q in old]
                dx = min(max(dx, b.x0 - min(xs)), b.x1 - max(xs))
                dy = min(max(dy, b.y0 - min(ys)), b.y1 - max(ys))
            self.crop_quad = [fitz.Point(q.x + dx, q.y + dy) for q in old]
        elif kind >= 4:
            self._crop_side(kind - 4, pt_, old)
        else:
            i = kind
            q = [fitz.Point(v) for v in old]
            if self.crop_kind == "normal":                    # a rectangle: the neighbours follow
                q[i] = pt_
                if i in (0, 2):
                    q[1 if i == 0 else 3] = fitz.Point(q[1 if i == 0 else 3].x, pt_.y)
                    q[3 if i == 0 else 1] = fitz.Point(pt_.x, q[3 if i == 0 else 1].y)
                else:
                    q[0 if i == 1 else 2] = fitz.Point(q[0 if i == 1 else 2].x, pt_.y)
                    q[2 if i == 1 else 0] = fitz.Point(pt_.x, q[2 if i == 1 else 0].y)
                self.crop_quad = q
                xs, ys = [v.x for v in q], [v.y for v in q]
                r = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
                if r.width >= 4 and r.height >= 4:
                    self.crop_quad = [r.tl, fitz.Point(r.x1, r.y0), r.br, fitz.Point(r.x0, r.y1)]
                    if self.crop_ratio:
                        opposite = (i + 2) % 4
                        self._square_up(keep=opposite)
                else:
                    self.crop_quad = old
            else:
                q[i] = pt_
                self.crop_quad = q
        self.update()
        self.crop_changed.emit()

    def leaveEvent(self, e):
        if self._at is not None:
            self._at = None
            self.update()
        if self.hover is not None:
            self.hover = self.hover_path = None
            self.update()
        self.left.emit()
        super().leaveEvent(e)

    def contextMenuEvent(self, e):
        """Phase 72: right-click – the editor shows what can be done with the thing there."""
        if self.crop_quad is not None:
            return
        pt_ = self.page_pt(QPointF(e.pos()))
        self.menu_at.emit(pt_.x, pt_.y, e.globalPos())

    @staticmethod
    def _crisp(q: QRectF) -> QRectF:
        """Phase 94: on the pixel grid (+0.5) – a 1-px line is one sharp pixel, not two blurred ones."""
        return QRectF(round(q.left()) + 0.5, round(q.top()) + 0.5, round(q.width()), round(q.height()))

    @staticmethod
    def _min_size(q: QRectF, least: float = 8.0) -> QRectF:
        """A line is a box with no height: shown (and grabbed) a few pixels tall."""
        if q.width() < least:
            q = q.adjusted(-(least - q.width()) / 2, 0, (least - q.width()) / 2, 0)
        if q.height() < least:
            q = q.adjusted(0, -(least - q.height()) / 2, 0, (least - q.height()) / 2)
        return q

    @staticmethod
    def _handles(q: QRectF) -> list:
        """The 8 handles, clockwise from the top-left corner: TL, T, TR, R, BR, B, BL, L."""
        cx, cy = q.center().x(), q.center().y()
        return [QPointF(q.left(), q.top()), QPointF(cx, q.top()), QPointF(q.right(), q.top()),
                QPointF(q.right(), cy), QPointF(q.right(), q.bottom()), QPointF(cx, q.bottom()),
                QPointF(q.left(), q.bottom()), QPointF(q.left(), cy)]

    HANDLE_CURSORS = (Qt.SizeFDiagCursor, Qt.SizeVerCursor, Qt.SizeBDiagCursor, Qt.SizeHorCursor,
                      Qt.SizeFDiagCursor, Qt.SizeVerCursor, Qt.SizeBDiagCursor, Qt.SizeHorCursor)

    def sel_disp(self) -> QRectF:
        if self.typed is not None and self.cover is not None:       # (31 Dec 2026: the frame goes with the line while it gets longer or shorter)
            return QRectF(self.typed).adjusted(-self.pad, -self.pad, self.pad, self.pad)
        return self._min_size(self.disp(self.selected).adjusted(-self.pad, -self.pad, self.pad, self.pad))

    def _handle_at(self, pos: QPointF):
        if self.selected is None or not self.resizable:
            return None
        for i, c in enumerate(self._handles(self.sel_disp())):
            if abs(pos.x() - c.x()) <= 6 and abs(pos.y() - c.y()) <= 6:
                return i
        return None

    def _near_handle(self, pos: QPointF) -> bool:
        return self._handle_at(pos) is not None

    def _on_frame(self, pos: QPointF) -> bool:
        """Text boxes are dragged by their frame (inside is for typing)."""
        if self.selected is None:
            return False
        q = self.sel_disp()
        if not self.pad:
            if self.grab_ok is not None and q.contains(pos):
                p = self.page_pt(pos)
                return bool(self.grab_ok(p.x, p.y))
            return q.contains(pos)
        return q.adjusted(-6, -6, 6, 6).contains(pos) and not q.adjusted(self.pad + 1, self.pad + 1,
                                                                         -self.pad - 1, -self.pad - 1).contains(pos)

    def _grab_ghost(self):
        """Phase 72: what the selected thing looks like now – drawn under the pointer while it is dragged."""
        self._ghost = self._cut = None
        if self.look is None and self._drag and self._drag[0] != "turn":
            try:
                self._cut = drag_look.from_screen(self)
            except Exception:  # noqa: BLE001 – (then its box, as before)
                log.exception("the dragged thing was not cut out")
        if self.pix is not None and self.selected is not None:
            q = self.disp(self.selected).toAlignedRect().intersected(QRect(self.pix_at, self.pix.size()))
            if q.width() > 1 and q.height() > 1:
                self._ghost = self.pix.copy(q.translated(-self.pix_at))
                if self.pieces:
                    whole = self._ghost
                    self._ghost = QPixmap(whole.size())
                    self._ghost.setDevicePixelRatio(whole.devicePixelRatio())
                    self._ghost.fill(Qt.transparent)
                    p = QPainter(self._ghost)
                    for r in self.pieces:
                        at = self.disp(r).toAlignedRect().adjusted(-1, -1, 1, 1).translated(-q.topLeft())
                        p.drawPixmap(at, whole, at)
                    p.end()

    def mouseDoubleClickEvent(self, e):
        """Phase 128 (seen on the owner's PC on a scanned page: "double-click a line and type" only selected it): the
        second click normally lands in the typing box the first one opened – when it reaches the page instead it
        was taken as the start of a drag. It means "type here" too."""
        self.mousePressEvent(e)
        if e.button() == Qt.LeftButton and self.mode == "click" and self.crop_quad is None:
            if self._drag and self._drag[0] != "marquee":        # (on empty paper it stays a click)
                self._drag = None
                self._temp = None
                self._ghost = None
            self.double.emit()

    def mousePressEvent(self, e):
        pos = e.position()
        self.stamp = e.timestamp(), pos                      # (31 Dec 2026: the typing box asks whether its first click is the second one)
        if self.waits and self.first is not None:
            self.first()
        self.mods = e.modifiers()
        self.pressed = self.page_pt(pos) if self.pix is not None else None
        if e.button() == Qt.RightButton:
            return                                           # (right-click: the menu – contextMenuEvent)
        if self.crop_quad is not None:                       # Phase 72: cropping – the corners or the whole box
            i = self._crop_corner(pos)
            if i is not None:
                self._crop_grab = (i, pos, [fitz.Point(q) for q in self.crop_quad])
            elif self._crop_inside(pos):
                self._crop_grab = ("all", pos, [fitz.Point(q) for q in self.crop_quad])
            return
        copy_keys = self.mods & (Qt.ControlModifier | Qt.AltModifier)
        if self.mode == "brush":                             # Phase 133A: the eraser's brush
            self._drag = ("brush", pos, [pos])
            self._at = pos
            self.update()
            return
        if self._on_turn(pos):
            self._turn = 0.0
            self._drag = ("turn", pos, self.disp(self.selected))
            self._grab_ghost()
            return
        if self.movable and self.selected is not None and self._near_handle(pos):
            self._handle = self._handle_at(pos)
            self._drag = ("resize", pos, self.disp(self.selected))
            self._grab_ghost()
        elif self.movable and self.selected is not None and self._on_frame(pos) and copy_keys and \
                not self.mods & Qt.ShiftModifier:
            self._drag = ("copy", pos, self.disp(self.selected))     # Phase 72: Ctrl / Alt + drag = a copy
            self._grab_ghost()
        elif self.movable and self.selected is not None and self._on_frame(pos) and \
                not self.mods & (Qt.ShiftModifier | Qt.ControlModifier):
            self._drag = ("move", pos, self.disp(self.selected))
            self._grab_ghost()
        elif self.mode == "draw":
            self._drag = ("draw", pos, None)
        elif self.mode == "words":
            self._drag, self._flow = ("words", pos, None), []
        elif self.mode in ("ink", "line"):                  # Phase 76: the pen and lines / arrows (comments)
            self._drag = (self.mode, pos, [pos])
        else:
            pt_ = self.page_pt(pos)
            if self.marquee_ok is not None and (self.mods & Qt.ShiftModifier and self.mode == "click" or
                                                self.marquee_ok(pt_.x, pt_.y)):      # (Shift + drag: from anywhere)
                self._drag = ("marquee", pos, None)          # a click (no drag) still selects, on release
                return
            self.clicked.emit(pt_.x, pt_.y)

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self.crop_quad is not None:
            if self._crop_grab is not None:
                self._crop_drag(pos)
                return
            i = self._crop_corner(pos)
            side = None
            if i is not None and i >= 4:
                a, b = (fitz.Point(self.crop_quad[k % 4]) * self.to_disp for k in (i, i + 1))
                side = Qt.SizeVerCursor if abs(a.y - b.y) < abs(a.x - b.x) else Qt.SizeHorCursor
            self.setCursor(side if side is not None else Qt.SizeAllCursor if i is None and self._crop_inside(pos) else
                           Qt.CrossCursor if i is not None else Qt.ArrowCursor)
            return
        if self.mode == "brush":
            self._at = pos
            if self._drag:
                self._drag[2].append(pos)
            self.setCursor(Qt.BlankCursor if self.brush_px() >= 8 else Qt.CrossCursor)
            self.update()
            return
        if self._drag and self._drag[0] == "turn":
            c = self._drag[2].center()
            a, b = self._drag[1] - c, pos - c
            deg = math.degrees(math.atan2(b.y(), b.x()) - math.atan2(a.y(), a.x()))
            deg = (deg + 180) % 360 - 180
            self._turn = round(deg / 15) * 15.0 if e.modifiers() & Qt.ShiftModifier else round(deg, 1)
            self.update()
            return
        if not self._drag:
            h = self._handle_at(pos) if self.movable else None
            self.setCursor(Qt.PointingHandCursor if self._on_turn(pos) else
                           self.HANDLE_CURSORS[h] if h is not None else
                           Qt.SizeAllCursor if self.movable and self._on_frame(pos) else
                           Qt.IBeamCursor if self.mode == "words" else Qt.CrossCursor if self.mode in ("draw", "ink", "line") else
                           self.idle_cursor or Qt.ArrowCursor)
            if self.mode == "click" and self.crop_quad is None:
                pt_ = self.page_pt(pos)
                self.hovered.emit(pt_.x, pt_.y)
            return
        kind, start, q = self._drag
        if kind == "words":                                 # (30 Dec 2026: the words themselves, while dragging)
            self._flow = self.words_of(self.page_pt(start), self.page_pt(pos)) if self.words_of else []
            self.update()
            return
        if kind in ("ink", "line"):                         # (Phase 76)
            if kind == "ink":
                q.append(pos)
            else:
                self._drag = (kind, start, [start, pos])
            self.update()
            return
        if kind in ("marquee", "copy") and (pos - start).manhattanLength() < 5:
            return
        if kind in ("move", "resize") and self._temp is None and (pos - start).manhattanLength() < self.DRAG_START:
            return                               # (Phase 97: a click that wobbles doesn't move anything)
        if kind in ("draw", "marquee"):
            r = QRectF(start, pos).normalized()
        elif kind in ("move", "copy"):
            r = q.translated(pos - start)
        else:                                               # Phase 94: any of the 8 handles
            h = self._handle if self._handle is not None else 4
            d = pos - start
            x0, y0, x1, y1 = q.left(), q.top(), q.right(), q.bottom()
            if h in (0, 6, 7):
                x0 += d.x()
            if h in (2, 3, 4):
                x1 += d.x()
            if h in (0, 1, 2):
                y0 += d.y()
            if h in (4, 5, 6):
                y1 += d.y()
            if h in (0, 2, 4, 6) and e.modifiers() & Qt.ShiftModifier and q.width() > 0 and q.height() > 0:
                k = max(abs(x1 - x0) / q.width(), abs(y1 - y0) / q.height())   # (Shift: proportions kept)
                w, hh = q.width() * k, q.height() * k
                if h in (0, 6):
                    x0 = x1 - w
                else:
                    x1 = x0 + w
                if h in (0, 2):
                    y0 = y1 - hh
                else:
                    y1 = y0 + hh
            r = QRectF(QPointF(x0, y0), QPointF(x1, y1)).normalized()
        a, b = self.page_pt(r.topLeft()), self.page_pt(r.bottomRight())
        self._temp = fitz.Rect(a, b).normalize()
        self.update()
        if kind in ("move", "resize", "copy"):
            self.dragging.emit(fitz.Rect(self._temp))

    _let_go = None

    def mouseReleaseEvent(self, e):
        if self.crop_quad is not None:
            self._crop_grab = None
            return
        last, self._let_go = self._let_go, (time.monotonic(), e.position())
        if not self._drag:
            return
        kind, start = self._drag[0], self._drag[1]
        if kind == "words":
            got = self.words_of(self.page_pt(start), self.page_pt(e.position())) if self.words_of else []
            self._drag, self._flow = None, []
            self.update()
            self.words_drawn.emit(got)
            return
        if kind == "brush":                                 # (Phase 133A)
            pts = [self.page_pt(p) for p in self._drag[2]]
            self._drag = None
            self.update()
            self.brushed.emit(pts)
            return
        if kind == "turn":
            self._drag, self._ghost = None, None
            self.update()
            if abs(self._turn) >= 0.5:
                self.rect_turned.emit(float(self._turn))
            return
        if kind in ("ink", "line"):                         # (Phase 76)
            pts = [self.page_pt(p) for p in self._drag[2]]
            self._drag = None
            self.update()
            if kind == "ink" and len(pts) >= 2:
                self.stroke_drawn.emit(pts)
            elif kind == "line" and len(pts) == 2 and abs(pts[0] - pts[1]) > 3:
                self.line_drawn.emit(pts[0], pts[1])
            return
        if getattr(self, "_grabbing", False):
            self._grabbing = False
            self.releaseMouse()
        held = (self._drag, self._temp, self._ghost, self._cut)
        r, self._temp, self._drag = self._temp, None, None
        self._ghost = self._cut = None
        self._handle = None
        self.update()
        if kind in ("marquee", "copy") and (r is None or r.width < 3 or r.height < 3):
            pt_ = self.page_pt(start)                   # only a click: as before (Ctrl + click adds to the selection)
            self.clicked.emit(pt_.x, pt_.y)
            return
        if kind == "copy":
            self.rect_copied.emit(r)
            return
        if kind == "move" and r is None and last is not None and self._let_go[0] - last[0] < 1.2 and \
                (start - last[1]).manhattanLength() < 6:
            # (a double-click that arrives as two clicks: the first one took a moment, or both carry the same time)
            pt_ = self.page_pt(start)
            self.again.emit(pt_.x, pt_.y)
            self.touched.emit(pt_.x, pt_.y)
            return
        if kind == "move" and r is None and self.pieces:
            pt_ = self.page_pt(start)
            self.tapped.emit(pt_.x, pt_.y)
            return
        if kind == "move" and r is None:
            pt_ = self.page_pt(start)
            self.touched.emit(pt_.x, pt_.y)
            return
        if r is None or kind != "move" and (r.width < 3 or r.height < 3):       # (31 Dec 2026: a fine line is moved like all else)
            return
        if kind == "draw":
            self.rect_drawn.emit(r)
        elif kind == "marquee":
            self.marquee.emit(r)
        else:
            self._held, self.waits = held, False         # (30 Dec: it stays where it was let go while the page is changed)
            self.repaint()
            self.rect_moved.emit(r)
            if not self.waits and self._held is held:    # (nothing changed)
                self.let_go()


class _Sheet(QWidget):
    """Phase 67: the grey surface the page lies on, with a soft shadow under the page (painted here – cheaper and
    steadier than a graphics effect on the page itself). Phase 73: a click on it (beside the page) = empty space."""
    clicked_outside = Signal()

    def __init__(self, canvas):
        super().__init__(objectName="docCanvas")
        self.canvas = canvas
        self.setAttribute(Qt.WA_StyledBackground, True)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked_outside.emit()
        super().mousePressEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        c = self.canvas
        if not c.isVisible() or c.width() < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        r = QRectF(c.geometry())
        for i, a in enumerate((26, 16, 10, 6, 3)):            # a few soft rings, darker close to the page
            d = i + 1.0
            p.setBrush(QColor(15, 23, 42, a))
            p.drawRoundedRect(r.adjusted(-d, -d + 2, d, d + 2), d + 1, d + 1)
        p.end()


class _SpaceKeys(QObject):
    """Phase 98: ONE app-wide listener for the Space key (Space + drag pans), shared by every page view. It lets
    every other event straight through, so the views don't each see every event in the app."""
    _one = None

    def __init__(self, app):
        super().__init__(app)
        import weakref
        self.views = weakref.WeakSet()
        theme.install_app_filter(self, (QEvent.KeyPress, QEvent.KeyRelease))

    @classmethod
    def add(cls, view) -> None:
        app = QApplication.instance()
        if cls._one is None or cls._one.parent() is not app:
            cls._one = cls(app)
        cls._one.views.add(view)

    def eventFilter(self, obj, e):
        t = e.type()
        if t != QEvent.KeyPress and t != QEvent.KeyRelease:
            return False
        if e.key() != Qt.Key_Space:
            return False
        for v in list(self.views):
            try:
                if v._pan_event(obj, e):
                    return True
            except RuntimeError:                         # (a view already gone)
                self.views.discard(v)
        return False


_PAPERS = [("A3", 297, 420), ("A4", 210, 297), ("A5", 148, 210), ("Letter", 215.9, 279.4), ("Legal", 215.9, 355.6),
           ("B5", 176, 250), ("Tabloid", 279.4, 431.8)]


def paper_name(rect) -> str:
    """Phase 106: "A4 (210 × 297 mm)", "Letter landscape (…)" or just the size in millimetres."""
    w, h = rect.width * 25.4 / 72, rect.height * 25.4 / 72
    lo, hi = sorted((w, h))
    size = f"{round(w)} × {round(h)} mm"
    for name, a, b in _PAPERS:
        if abs(lo - a) <= 2 and abs(hi - b) <= 2:
            return f"{name}{' landscape' if w > h else ''} ({size})"
    return size


class PdfView(QWidget):
    """Page viewer with page navigation and zoom, wrapping PdfCanvas."""
    page_changed = Signal(int)
    zoom_changed = Signal(float)          # 2.42.2: the zoom the user chose (0 = fit width) – Compare zooms both

    MARGIN = 24                           # Phase 67: room around the page (and a soft shadow under it)

    # 106.1 (the owner's udp.log: 458 × "ValueError: document closed" from go / refresh / zoom_factor / the wheel):
    # a tool closed its PDF while the view still held it, and even "if self.doc" asks a closed PyMuPDF document for
    # its length. The view now sees a closed document as no document, wherever it looks.
    _doc = None

    @property
    def doc(self):
        d = self._doc
        return None if d is None or getattr(d, "is_closed", False) else d

    @doc.setter
    def doc(self, d):
        self._doc = d

    def __init__(self, parent=None):
        super().__init__(parent)
        self.doc: fitz.Document | None = None
        self.pno = 0
        self.canvas = PdfCanvas()
        self.sheet = _Sheet(self.canvas)                  # the canvas sits centred on it, with a margin all round
        self.sheet.setAttribute(Qt.WA_StyledBackground, True)
        sl = QVBoxLayout(self.sheet)
        sl.setContentsMargins(self.MARGIN, self.MARGIN, self.MARGIN, self.MARGIN)
        sl.addWidget(self.canvas, 0, Qt.AlignHCenter | Qt.AlignTop)
        self.empty = QWidget()                             # nothing open yet: say what to do
        el = QVBoxLayout(self.empty)
        el.addStretch(1)
        eic = QLabel(alignment=Qt.AlignHCenter)
        theme.icon_pixmap(eic, "file-document-outline", theme.MUTED, size=44)
        self.empty_title = QLabel("Open a PDF", objectName="emptyTitle", alignment=Qt.AlignHCenter)
        self.empty_sub = QLabel("Drop it here, or choose Browse… above.", objectName="hint",
                                alignment=Qt.AlignHCenter, wordWrap=True)
        self.empty_b = QPushButton(theme.icon("folder-open-outline"), "Browse…")       # (Phase 141: one line, one button)
        self.empty_b.hide()
        for w in (eic, self.empty_title, self.empty_sub):
            el.addWidget(w)
        el.addSpacing(8)
        el.addWidget(self.empty_b, 0, Qt.AlignHCenter)
        el.addStretch(2)
        sl.addWidget(self.empty, 1)
        self.canvas.hide()
        self.area = QScrollArea(objectName="docArea")
        self.area.setFrameShape(QFrame.NoFrame)
        self.area.setWidget(self.sheet)
        self.area.setWidgetResizable(True)
        self.area.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        prev = QToolButton(icon=theme.icon("chevron-left"))
        prev.clicked.connect(lambda: self.go(self.pno - 1))
        prev.setToolTip("Previous page")
        nxt = QToolButton(icon=theme.icon("chevron-right"))
        nxt.setToolTip("Next page")
        nxt.clicked.connect(lambda: self.go(self.pno + 1))
        self.spin = QSpinBox(minimum=1, maximum=1)
        self.spin.setMaximumWidth(78)
        self.spin.valueChanged.connect(lambda v: self.go(v - 1))
        self.count = QLabel("of 0", objectName="hint")
        self.zoom = QComboBox()
        for label, v in (("Fit width", 0), ("50%", 0.5), ("75%", 0.75), ("100%", 1.0), ("125%", 1.25), ("150%", 1.5),
                         ("200%", 2.0)):
            self.zoom.addItem(label, v)
        self.zoom.currentIndexChanged.connect(lambda _i: self._hold_place(self.refresh))
        self.zoom.currentIndexChanged.connect(lambda _i: self.zoom_changed.emit(float(self.zoom.currentData() or 0)))
        self.zoom.setToolTip("Zoom (Ctrl + wheel)")
        self.print_b = QToolButton(icon=theme.icon("printer-outline"))
        self.print_b.setToolTip("Print (Ctrl+P)")
        self.print_b.clicked.connect(self.print_doc)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)
        self.line2 = QHBoxLayout()                     # (a narrow window: the tool's buttons on a second line)
        self.line2.setContentsMargins(0, 0, 0, 0)
        self.line2.setSpacing(4)
        self._tool_widgets: list[QWidget] = []
        self._right_widgets: list[QWidget] = []
        self.tools_row = QHBoxLayout()                 # (Phase 67: a tool's own buttons go here – see add_tools)
        self.tools_row.setContentsMargins(0, 0, 0, 0)
        self.tools_row.setSpacing(4)
        bar.addLayout(self.tools_row)
        self.tools_sep = QFrame(frameShape=QFrame.VLine)
        self.tools_sep.setStyleSheet(f"color: {theme.BORDER};")
        self.tools_sep.hide()
        bar.addWidget(self.tools_sep)
        bar.addStretch()
        for w in (prev, self.spin, self.count, nxt):
            bar.addWidget(w)
        bar.addStretch()
        self.right_row = QHBoxLayout()
        self.right_row.setContentsMargins(0, 0, 0, 0)
        bar.addLayout(self.right_row)
        bar.addWidget(self.zoom)
        bar.addWidget(self.print_b)
        self._doc_widgets = [prev, self.spin, self.count, nxt, self.zoom, self.print_b]   # (hidden with no file)
        self.bar = QFrame(objectName="docBar")          # Phase 67: one floating bar right above the page
        vb = QVBoxLayout(self.bar)
        vb.setContentsMargins(10, 6, 10, 6)
        vb.setSpacing(6)
        vb.addLayout(bar)
        vb.addLayout(self.line2)
        from PySide6.QtWidgets import QSizePolicy        # (its width never holds the window wide: it shows icons
        self.bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)   # only when there's no room – _compact)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(self.bar)
        lay.addWidget(self.area, 1)
        self._resize_timer = QTimer(self, singleShot=True, interval=120)
        self._resize_timer.timeout.connect(self.refresh)
        self._show_doc_widgets(False)                  # (calls _refresh_min)
        # Phase 32: Ctrl + mouse wheel (and touchpad pinch) zooms around the pointer; Ctrl+= / Ctrl+- / Ctrl+0
        from .zoomwheel import CtrlWheelZoom
        self.wheel = CtrlWheelZoom(self.area, self.zoom_factor, self._wheel_zoom)
        self.canvas.installEventFilter(self.wheel)      # (Phase 67: the page sits on a sheet – the wheel lands on it)
        # Phase 96: scrolling on past the end of a page goes on to the next one (and back up to the one before)
        self._over = 0
        for w_ in (self.area.viewport(), self.canvas, self.sheet):
            w_.installEventFilter(self)
        # Phase 98 (the owner's point 15): hold Space and drag to move round the page (not while typing)
        self._space = False
        self._pan = None                                # (where the drag started, and the scroll then)
        _SpaceKeys.add(self)                            # (one shared listener for the Space key, not one per view)
        from .. import app_keys as ak                 # (Phase 63: the keys from Settings → Help & tips)
        for action, fn in (("pdf.zoom_in", lambda: self.step_zoom(1)), ("pdf.zoom_out", lambda: self.step_zoom(-1)),
                           ("pdf.zoom_fit", lambda: self.set_zoom(0)),
                           # 2.43.1: turning pages from the keyboard, in every PDF tool with a page view
                           ("pdf.next_page", lambda: self.doc and self.go(min(self.doc.page_count - 1, self.pno + 1))),
                           ("pdf.prev_page", lambda: self.doc and self.go(max(0, self.pno - 1))),
                           ("pdf.first_page", lambda: self.doc and self.go(0)),
                           ("pdf.last_page", lambda: self.doc and self.go(self.doc.page_count - 1)),
                           ("pdf.goto_page", lambda: self.doc and (self.spin.setFocus(), self.spin.selectAll())),
                           ("pdf.guides", lambda: self.set_guides(not self.canvas.guides))):
            ak.bind(self, None, action, fn)

    # ------------------------------------------------------------- Phase 96: on through the pages; rulers and grid
    def set_guides(self, on: bool) -> None:
        self.canvas.guides = bool(on)
        self.canvas.update()

    def _space_ok(self) -> bool:
        """Space pans: this page is showing, the pointer is over it and nothing is being typed in."""
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QAbstractSpinBox, QLineEdit, QTextEdit
        if not self.doc or not self.isVisible() or not self.canvas.isVisible():
            return False
        vp = self.area.viewport()
        if not vp.rect().contains(vp.mapFromGlobal(QCursor.pos())) and not self._space:
            return False
        fw = QApplication.focusWidget()
        typing = isinstance(fw, (QLineEdit, QAbstractSpinBox, QTextEdit, QPlainTextEdit)) and \
            not getattr(fw, "box_mode", False)
        return not typing

    def _pan_event(self, obj, e) -> bool:
        """Phase 98: Space + drag. True when the event was used here."""
        from PySide6.QtCore import QEvent
        t = e.type()
        if t in (QEvent.KeyPress, QEvent.KeyRelease) and e.key() == Qt.Key_Space and \
                not e.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            if t == QEvent.KeyPress and (self._space or self._space_ok()):
                if not self._space:
                    self._space = True
                    self.area.viewport().setCursor(Qt.OpenHandCursor)
                    self.canvas.setCursor(Qt.OpenHandCursor)
                return True
            if t == QEvent.KeyRelease and self._space:
                if not e.isAutoRepeat():
                    self._space = False
                    self._pan = None
                    self.area.viewport().unsetCursor()
                    self.canvas.unsetCursor()
                return True
            return False
        if obj not in (self.canvas, self.sheet, self.area.viewport()):
            return False
        if t == QEvent.MouseButtonPress and self._space and e.button() == Qt.LeftButton:
            h, v = self.area.horizontalScrollBar(), self.area.verticalScrollBar()
            self._pan = (e.globalPosition(), h.value(), v.value())
            self.canvas.setCursor(Qt.ClosedHandCursor)
            self.area.viewport().setCursor(Qt.ClosedHandCursor)
            return True
        if t == QEvent.MouseMove and self._pan is not None:
            start, hx, vy = self._pan
            d = e.globalPosition() - start
            self.area.horizontalScrollBar().setValue(int(hx - d.x()))
            self.area.verticalScrollBar().setValue(int(vy - d.y()))
            return True
        if t == QEvent.MouseButtonRelease and self._pan is not None:
            self._pan = None
            cur = Qt.OpenHandCursor if self._space else Qt.ArrowCursor
            self.canvas.setCursor(cur)
            self.area.viewport().setCursor(cur)
            if not self._space:
                self.canvas.unsetCursor()
                self.area.viewport().unsetCursor()
            return True
        if self._space and t in (QEvent.MouseButtonDblClick, QEvent.MouseButtonPress):
            return True                                 # (no selecting while Space is held)
        return False

    def eventFilter(self, obj, e):
        from PySide6.QtCore import QEvent
        t = e.type()
        if t in (QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            if (self._space or self._pan is not None) and self._pan_event(obj, e):
                return True
            return super().eventFilter(obj, e)
        if t != QEvent.Wheel or e.modifiers() & Qt.ControlModifier or not self.doc:
            return super().eventFilter(obj, e)
        dy = e.angleDelta().y()
        sb = self.area.verticalScrollBar()
        if dy < 0 and sb.value() >= sb.maximum() and self.pno < self.doc.page_count - 1:
            self._over = min(0, self._over) + dy
            if self._over <= -240:                      # (two notches past the end: never by accident)
                self._over = 0
                self.go(self.pno + 1)
                sb.setValue(sb.minimum())
            return True
        if dy > 0 and sb.value() <= sb.minimum() and self.pno > 0:
            self._over = max(0, self._over) + dy
            if self._over >= 240:
                self._over = 0
                self.go(self.pno - 1)
                QTimer.singleShot(0, lambda: sb.setValue(sb.maximum()))   # (the page before, at its end)
            return True
        self._over = 0
        return super().eventFilter(obj, e)

    # ------------------------------------------------------------- zoom (Phase 32)
    def set_zoom(self, z: float, hold: bool = True):
        """0 = fit width; any other value is used as it is (a "135%" entry appears in the list for it)."""
        idx = next((i for i in range(self.zoom.count()) if self.zoom.itemData(i) is not None and
                    abs(float(self.zoom.itemData(i)) - z) < 1e-3 and not self.zoom.itemData(i, Qt.UserRole + 1)), -1)
        self.zoom.blockSignals(True)
        custom = next((i for i in range(self.zoom.count()) if self.zoom.itemData(i, Qt.UserRole + 1)), -1)
        if idx < 0:
            if custom < 0:
                self.zoom.addItem("", z)
                custom = self.zoom.count() - 1
                self.zoom.setItemData(custom, True, Qt.UserRole + 1)
            self.zoom.setItemText(custom, f"{round(z * 100)}%")
            self.zoom.setItemData(custom, z)
            idx = custom
        self.zoom.setCurrentIndex(idx)
        self.zoom.blockSignals(False)
        self._hold_place(self.refresh) if hold else self.refresh()
        self.zoom_changed.emit(float(z))

    focus_at = None          # a tool's own: the place on the canvas the user works at (the caret, the selected thing), or None

    def _hold_place(self, draw) -> None:
        """31 Dec 2026: zooming with the keys or the list went to the page's corner – the line being typed was gone. Now what the user works
        at stays where it is on the screen; with nothing selected the middle of the view does (a page shown from its top stays at its top)."""
        old, area = getattr(self, "_shown", 0.0), self.area
        port = area.viewport()
        f = self.focus_at() if self.focus_at is not None and self.doc else None
        if self._holding is not None:                      # (the key is held down: the page hasn't been scrolled for the last step yet)
            pt, at, top, mine = self._holding
            pt = f if mine and f is not None else pt
        else:
            at = QPointF(self.canvas.mapTo(port, f.toPoint())) if f is not None else None
            mine = at is not None and port.rect().contains(at.toPoint())
            at = at if mine else QPointF(port.rect().center())
            top = not mine and area.verticalScrollBar().value() <= area.verticalScrollBar().minimum()
            pt = f if mine else QPointF(self.canvas.mapFrom(port, at.toPoint()))
        draw()
        if old and self.doc:
            ratio = self.zoom_factor() / old
            self._holding = held = (pt * ratio, at, top, mine)
            self._keep(pt, ratio, at, top)
            QTimer.singleShot(0, lambda: self._holding is held and setattr(self, "_holding", None))

    _holding = None

    def _keep(self, pt: QPointF, ratio: float, at: QPointF, top: bool = False) -> None:
        from .zoomwheel import keep_point
        # Phase 67: the page lies centred on a margin – where it will be once Qt has laid it out again
        off = QPointF(max(self.MARGIN, (self.area.viewport().width() - self.canvas.width()) / 2), self.MARGIN)

        def keep():
            if not shiboken6.isValid(self.area):
                return
            # (Qt lays the page out a moment later: until then the bars end where the smaller page ended, and the place slipped away)
            self.sheet.layout().activate()
            QApplication.sendEvent(self.area, QEvent(QEvent.LayoutRequest))
            keep_point(self.area, pt, ratio, at - off)
            if top:
                self.area.verticalScrollBar().setValue(self.area.verticalScrollBar().minimum())
        keep()
        QTimer.singleShot(0, keep)

    def step_zoom(self, direction: int):
        from .zoomwheel import MAX_ZOOM, MIN_ZOOM, STEP
        self.set_zoom(max(MIN_ZOOM, min(MAX_ZOOM, self.zoom_factor() * (STEP ** (2 * direction)))))

    def _wheel_zoom(self, new: float, anchor):
        old = self.zoom_factor()
        pt = QPointF(self.canvas.mapFrom(self.area.viewport(), anchor.toPoint()))
        self.set_zoom(new, hold=False)
        self._keep(pt, self.zoom_factor() / max(1e-6, old), anchor)

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "_need_min", True):
            QTimer.singleShot(0, self._refresh_min)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()
        if not self.zoom.currentData():
            self._resize_timer.start()

    def _refresh_min(self):
        """The bar fits any width: the buttons' names when there is room, their icons only when not, and on a
        narrow window the tool's buttons on a second line – never squeezed out of sight. Qt settles new sizes on
        its next round, so the three widths are measured in steps (once the bar is on screen)."""
        if not self.isVisible():
            self._need_min = True
            return
        self._need_min = False
        self._gen = gen = getattr(self, "_gen", 0) + 1      # (a newer measuring round makes this one stop)
        self._measuring = True                              # (and no resize changes the level meanwhile)
        lay = self.bar.layout()
        self.bar.setMinimumWidth(0)
        self._level("full", force=True)

        def full():
            if gen != self._gen:
                return
            self._full_w = lay.sizeHint().width()
            self._level("icons", force=True)
            QTimer.singleShot(0, icons)

        def icons():
            if gen != self._gen:
                return
            self._icons_w = lay.sizeHint().width()
            self._level("rows", force=True)
            QTimer.singleShot(0, rows)

        def rows():
            if gen != self._gen:
                return
            self.bar.setMinimumWidth(lay.minimumSize().width())
            self._measuring = False
            self._fit()
        QTimer.singleShot(0, full)

    def _fit(self):
        if getattr(self, "_icons_w", None) is None or getattr(self, "_measuring", False):
            return
        w = self.width()
        self._level("full" if w >= self._full_w + 4 else "icons" if w >= self._icons_w + 4 else "rows")

    def _level(self, level: str, force: bool = False):
        if getattr(self, "_lvl", None) == level and not force:
            return
        self._lvl = level
        self._compact(level != "full", force=True)
        rows = level == "rows" and bool(self._tool_widgets)
        for w in self._tool_widgets:
            (self.line2 if rows else self.tools_row).addWidget(w)
        for w in self._right_widgets:
            if rows:
                self.line2.addWidget(w)
            else:
                self.right_row.addWidget(w)
        self.tools_sep.setVisible(bool(self._tool_widgets) and not rows)

    def _compact(self, on: bool, force: bool = False):
        """A narrow window: the tool buttons in the bar show their icons only (their names stay as tooltips)."""
        if getattr(self, "_is_compact", None) == on and not force:
            return
        self._is_compact = on
        for b in self.bar.findChildren(QToolButton):
            if b.text() and not b.icon().isNull() and b.toolButtonStyle() != Qt.ToolButtonIconOnly or \
                    b.property("compactable"):
                b.setProperty("compactable", True)
                if not b.toolTip():
                    b.setToolTip(b.text().replace("&&", "&"))
                b.setToolButtonStyle(Qt.ToolButtonIconOnly if on else Qt.ToolButtonTextBesideIcon)
        for c in self.bar.findChildren(QCheckBox):
            if c.property("full") is None:
                c.setProperty("full", c.text())
                c.setToolTip(c.toolTip() or c.text().replace("&&", "&"))
            c.setText((c.property("short") or "") if on else c.property("full"))

    def _show_doc_widgets(self, show: bool):
        """No file: no page numbers, zoom or print – and no bar at all unless the tool has its own buttons in it."""
        if getattr(self, "_docs_shown", None) != show:
            self._docs_shown = show
            for w in self._doc_widgets:
                w.setVisible(show)
            self._refresh_min()
        self.bar.setVisible(show or bool(self._tool_widgets or self._right_widgets))

    def add_tools(self, widgets, right: bool = False):
        """A tool's own controls in the bar above the page (left of the page numbers, or `right` – beside the zoom)."""
        row = self.right_row if right else self.tools_row
        for w in widgets:
            row.addWidget(w)
            (self._right_widgets if right else self._tool_widgets).append(w)
        if not right:
            self.tools_sep.show()
        self.bar.setVisible(True)
        self._refresh_min()

    def set_empty_text(self, title: str, sub: str = ""):
        self.empty_title.setText(title)
        self.empty_sub.setText(sub)

    def print_doc(self):
        from .printing import print_document
        if self.doc is not None:
            print_document(self, self.doc, self.pno, doc_title(self, self.doc))

    def set_doc(self, doc, pno: int = 0):
        self.doc = doc
        self.canvas.setVisible(doc is not None)
        self.empty.setVisible(doc is None)
        self._show_doc_widgets(doc is not None)
        if doc is None:                              # closed: an empty view
            c = self.canvas
            c.pix, c.overlays, c.selected = None, [], None
            c.laid_out.emit()
            c.update()
        n = doc.page_count if doc else 0
        self.spin.blockSignals(True)
        self.spin.setMaximum(max(1, n))
        self.spin.blockSignals(False)
        self.count.setText(f"of {n}")
        self.pno = -1
        self.go(min(pno, max(0, n - 1)))

    def go(self, pno: int):
        if not self.doc or not 0 <= pno < self.doc.page_count:
            return
        changed = pno != self.pno
        self.pno = pno
        if changed and self.canvas.painted:
            self.canvas.painted = []                 # (Phase 133A: painted on the other page)
        self.spin.blockSignals(True)
        self.spin.setValue(pno + 1)
        self.spin.blockSignals(False)
        self.refresh()
        if changed:
            self.page_changed.emit(pno)

    def zoom_factor(self) -> float:
        z = self.zoom.currentData()
        if z:
            return z
        r = self.doc[self.pno].rect if self.doc else fitz.Rect(0, 0, 600, 800)
        # (30 Dec 2026: with the room the bar on the right will take – before, it was taken away after the page was drawn,
        # and "Fit width" had a bar at the bottom too)
        room, bar = self.area.maximumViewportSize(), self.area.verticalScrollBar().sizeHint().width()

        def fits(width) -> float:
            return max(0.2, min(4.0, (width - 2 * self.MARGIN - 8) / max(1, r.width)))
        z = fits(room.width())
        return fits(room.width() - bar) if r.height * z + 2 * self.MARGIN > room.height() else z

    def refresh(self):
        if self.doc and 0 <= self.pno < self.doc.page_count:
            self._shown = self.zoom_factor()
            self.canvas.show_page(self.doc[self.pno], self._shown)



# ============================================================================ tool base
class Tool(QWidget):
    key = ""

    def __init__(self, page: "PdfToolsPage"):
        super().__init__()
        self.pg = page
        self.s = page.s
        self.result = ResultBar()
        self.result.open_here = lambda p: page.open_here(p)          # Phase 80: a new PDF opens in PDF Tools

    # Phase 80 – going from tool to tool with the same PDF
    def unsaved(self) -> bool:
        """Changes in this tool that aren't in the file yet (another tool reading the file wouldn't see them)."""
        return bool(getattr(self, "dirty", False) and getattr(self, "doc", None))

    def save_for_others(self) -> bool:
        """Write those changes into the same file. False: not saved."""
        save = getattr(self, "save", None)
        return bool(save()) if save else False

    def loaded_path(self) -> str:
        f = getattr(self, "file", None)
        return f.accepted if isinstance(f, FileField) else ""

    def header(self, lay, row: QHBoxLayout | None = None):
        """Phase 67: the tool's name and description are no longer repeated here (the list on the left shows the
        name, its tooltip the description, an empty page says what to do). The top bar is one slim line: the file
        (moved in by PdfToolsPage) and Help & tips. `row`: a tool's own top row to put Help & tips into instead."""
        key, name, icon, desc = next(t for t in TOOLS if t[0] == self.key)
        ic = QLabel()
        theme.icon_pixmap(ic, icon, theme.ACCENT, size=20)
        self._head = (QLabel(f"<b>{name}</b>"), QLabel(desc, objectName="hint", wordWrap=True), ic)
        from ..app_keys import keys_button               # Phase 63: how to use it – in Settings → Help & tips
        self.keys_b = keys_button(self, {"edit": "pdf", "pages": "pages", "scan": "scan", "forms": "pdfx",
                                         "sign": "pdfx", "batch": "pdfx", "review": "pdfx", "fillsign": "pdfx",
                                         "docinfo": "pdfx", "pagesetup": "pdfx", "stamps": "pdfx",
                                         "standards": "pdfx"}.get(self.key, "pdf"))
        self.keys_b.setVisible(False)       # (Phase 88: one way to help – the ? at the top of the page; no second one)
        if row is not None:
            row.addWidget(self.keys_b)
            return
        self.head_bar = QFrame(objectName="headBar")
        self.head_row = QHBoxLayout(self.head_bar)
        self.head_row.setContentsMargins(12, 6, 8, 6)
        self.head_row.setSpacing(8)
        self.head_row.addStretch(1)
        self.head_row.addWidget(self.keys_b)
        lay.addWidget(self.head_bar)
        lay.addSpacing(6)

    def merge_file_into_header(self):
        """Phase 67: the file field joins the top bar (one line instead of two)."""
        f = getattr(self, "file", None)
        row = getattr(self, "head_row", None)
        if row is None:
            return
        if not isinstance(f, FileField) or f.parentWidget() is not self:
            self._keys_into_first_row()
            return
        lay = self.layout()
        if lay is None or lay.indexOf(f) < 0:
            return
        lay.removeWidget(f)
        row.insertWidget(0, f, 1)
        row.takeAt(1)                                    # (the stretch: the file field fills the line now)

    def _keys_into_first_row(self):
        """A tool without one file (Merge, Batch, Compare): no top bar with nothing in it – Help & tips goes to the
        end of the tool's first row of buttons."""
        lay = self.layout()
        if lay is None:
            return
        for i in range(lay.count()):
            sub = lay.itemAt(i).layout()
            if isinstance(sub, QHBoxLayout):
                if sub.count() and sub.itemAt(sub.count() - 1).spacerItem() is None:
                    sub.addStretch(1)
                sub.addWidget(self.keys_b)
                at = lay.indexOf(self.head_bar)
                lay.removeWidget(self.head_bar)
                gap = lay.itemAt(at)
                if gap is not None and gap.spacerItem() is not None:
                    lay.takeAt(at)
                self.head_bar.hide()
                self.head_bar.deleteLater()
                self.head_bar = self.head_row = None
                return

    def set_header(self, key: str):
        _k, name, icon, desc = next(t for t in TOOLS if t[0] == key)
        self._head[0].setText(f"<b style='font-size:12pt'>{name}</b>")
        self._head[1].setText(desc)
        theme.icon_pixmap(self._head[2], icon, theme.ACCENT, size=24)

    def open_path(self, path: str):
        pass

    def use_file(self, field: "FileField", after=None):
        """Tools that only read a file when they run: a new file forgets the last result; Close empties it."""
        def changed(p):
            self.result.clear()
            if p and os.path.isfile(p):
                field.accept(p)
            if after:
                after(p if p and os.path.isfile(p) else "")

        def closed():
            field.clear()
            self.result.clear()
            if after:
                after("")
        field.changed.connect(changed)
        field.closed.connect(closed)

    def run(self, fn, done_text, button: QPushButton | None = None, determinate=False, busy="Working…"):
        if button:
            button.setEnabled(False)

        def ok(res):
            if button:
                button.setEnabled(True)
            text, paths = done_text(res)
            self.result.done(text, paths)

        def bad(msg):
            if button:
                button.setEnabled(True)
            self.result.fail(msg, retry=lambda: self.run(fn, done_text, button, determinate, busy))
        self.result.busy(busy, determinate)
        run_in_thread(fn, ok, bad)

    def prog(self, frac: float, label: str = ""):
        ui(lambda: self.result.progress(frac, label))

    def job(self, name: str, done_text, button=None, busy="Working…", determinate=False, stop=None, **kw):
        """Run a PDF job in the helper process (the window stays responsive). Phase 101: with a `stop` event the
        bar shows a Stop button."""
        self.result.stop_ev = stop
        s = self.open_doc(kw.get("path") or "")
        if live_doc.is_newer(s):                     # 30 Dec 2026: with the changes not saved yet, and a photo opened alone
            copy = live_doc.Copy(s)
            self.run(lambda: copy.run(name, progress=self.prog, stop=stop, **kw)[0], done_text, button,
                     determinate=determinate, busy=busy)
            return
        self.run(lambda: pdf_jobs.run(name, progress=self.prog, stop=stop, **kw), done_text, button,
                 determinate=determinate, busy=busy)

    def open_doc(self, path: str):
        """The document open in Edit under this path (its session), for a tool that works on what is open."""
        ed = self.pg.tools.get("edit") if self.key in live_doc.FROM_OPEN and path else None
        i = ed.doc_index(path) if ed is not None and getattr(ed, "docs", None) else -1
        if i < 0:
            return None
        s = ed.docs[i]["session"]
        if s is ed.session and ed._pending():
            ed._apply_text()
        return s

    def default_out(self, src: str, suffix: str, ext: str = ".pdf") -> str:
        return pt.out_path(src, suffix, ext)


# ============================================================================ edit
from .pdf_inline import InlineEditor  # noqa: E402,F401  (Phase 104: in its own module)


_QT_FONTS: dict = {}
def _the_same(a, b) -> bool:
    """The very same things in the same order."""
    return a is not None and b is not None and len(a) == len(b) and all(x is y for x, y in zip(a, b))


LAYERS_SHOWN = bool(os.environ.get("UDP_LAYERS_SHOWN"))      # (tests of the list start with it open)
SEARCH_ASIDE = not os.environ.get("UDP_SEARCH_WAITS")        # Phase 140: scans are looked through in the background


def qt_font_family(choice) -> str:
    """Load the font the PDF text is written in, so the on-page editor shows it too."""
    key = choice.path or (hash(choice.buffer) if choice.buffer else choice.name)
    if key not in _QT_FONTS:
        fam = ""
        try:
            from PySide6.QtCore import QByteArray
            from PySide6.QtGui import QFontDatabase
            fid = (QFontDatabase.addApplicationFontFromData(QByteArray(choice.buffer)) if choice.buffer else
                   QFontDatabase.addApplicationFont(choice.path) if choice.path else -1)
            fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            fam = fams[0] if fams else ""
        except Exception:  # noqa: BLE001
            fam = ""
        _QT_FONTS[key] = fam or {"Times": "Times New Roman", "Courier": "Courier New"}.get(choice.name, "Arial")
    return _QT_FONTS[key]


class DocTabBar(QTabBar):
    """Phase 111: the PDFs open in Edit text & pictures as tabs – a middle click closes a tab (as in a browser)."""

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MiddleButton:
            i = self.tabAt(e.position().toPoint())
            if i >= 0:
                self.tabCloseRequested.emit(i)
                return
        super().mouseReleaseEvent(e)


class _Group(list):
    """Things that stay together: their places (fitz.Rect) at one time; `nr` is the same for all times of one group."""

    def __init__(self, nr: int, places):
        super().__init__(places)
        self.nr = nr


class EditTool(PictureTables, PageCrop, Tool, Stepwise):
    key = "edit"

    def __init__(self, page, in_steps: bool = False):
        super().__init__(page)
        self.start_making(self._make(page), in_steps)

    def _make(self, page):
        self.session: pe.EditSession | None = None
        self.docs: list[dict] = []        # Phase 80: every PDF open here – {session, pno, edited, confirmed}
        # (Phase 109.5, the owner: no Close here – each PDF's tab has its ✕; the top bar shows where the PDF
        #  showing is – its whole path – and Browse… stays at its end, in one place)
        self.result.open_here = None      # (its results are the PDF open here already)
        self.sel = None                   # TextBlock | ImageItem | ("new", fitz.Rect)
        self._edited: dict[int, list] = {}   # page -> blocks written here (keep their box and font)
        self._opening = ""                # Phase 140: the file being made a PDF in the background
        self._late_click = None           # Phase 140: a click on a scan before its things were found
        self._picking = False             # Phase 109.5: copying a look – every text clicked takes it (Word's way)
        self._paint_src = None            # (the text whose look is being given)
        self._paint_doc = None
        self._loading = False
        self.file = FileField("Open a PDF – Browse…, or drop it here", EDIT_FILTER, closable=False, address=True)
        self.file.changed.connect(self.open_path)
        self.file.closed.connect(self.close_file)
        self.save_b = QPushButton(theme.icon("content-save-outline", "ON_ACCENT"), "Save", objectName="primary")
        self.save_b.clicked.connect(self._save)
        self.saveas_b = QPushButton("Save as…")
        self.saveas_b.clicked.connect(self._save_as)
        self.undo_b = QToolButton(icon=theme.icon("undo"))
        self.undo_b.setToolTip("Undo (Ctrl+Z)")
        self.undo_b.clicked.connect(self._undo)
        self.redo_b = QToolButton(icon=theme.icon("redo"))
        self.redo_b.setToolTip("Redo (Ctrl+Y)")
        self.redo_b.clicked.connect(self._redo)
        from .page_panel import PagePanel
        self.pages = PagePanel(self)                 # Phase 34: the pages of this document, with page changes
        self.organising = False
        self.pages_b = QToolButton(icon=theme.icon("page-layout-sidebar-left"))
        self.pages_b.setCheckable(True)
        self.pages_b.setChecked(bool(getattr(self.s, "pdf_page_panel", True)))
        self.pages_b.setToolTip("Pages panel")
        self.pages_b.toggled.connect(self._toggle_pages)
        # Phase 67: one top bar – the pages panel, the file, undo / redo, save, Help & tips …
        self.head_bar = QFrame(objectName="headBar")
        top = QHBoxLayout(self.head_bar)
        top.setContentsMargins(8, 6, 8, 6)
        top.setSpacing(8)
        top.addWidget(self.pages_b)
        top.addWidget(self.file, 1)
        self.top_row = top                                 # (Phase 109.5: PDF Tools puts "Back to the Reader" here)
        # Phase 111: the PDFs open here as tabs. Phase 109.5 (the owner, with WPS Office as the example): tabs only –
        # Phase 80's "N open · M unsaved ▾" button is gone; the tabs sit right above the editing tools (Select &
        # edit …), from the first PDF on, each with its own ✕ and a + after the last; when they don't all fit, a
        # small ▾ at the end of the row lists them all (as a browser does)
        self.tabs_row = QWidget(objectName="pdfTabsRow")
        trow = QHBoxLayout(self.tabs_row)
        trow.setContentsMargins(10, 0, 4, 0)
        trow.setSpacing(2)
        self.doc_tabs = DocTabBar(objectName="pdfTabs")
        self.doc_tabs.setDrawBase(False)
        self.doc_tabs.setExpanding(False)
        self.doc_tabs.setTabsClosable(True)
        self.doc_tabs.setMovable(True)
        self.doc_tabs.setUsesScrollButtons(True)
        self.doc_tabs.setElideMode(Qt.ElideMiddle)
        self.doc_tabs.setDocumentMode(True)
        self.doc_tabs.setIconSize(QSize(16, 16))
        self.doc_tabs.setAccessibleName("Open PDFs")
        self.doc_tabs.currentChanged.connect(self._tab_changed)
        self.doc_tabs.tabCloseRequested.connect(self._tab_close)
        self.doc_tabs.tabMoved.connect(self._tab_moved)
        self.tab_add = QToolButton(icon=theme.icon("plus"))
        self.tab_add.setToolTip("Open another PDF…")
        self.tab_add.setAutoRaise(True)
        self.tab_add.clicked.connect(self._open_another)
        self.tabs_more = QToolButton(objectName="tabsMore")
        self.tabs_more.setIcon(theme.icon("chevron-down"))
        self.tabs_more.setAutoRaise(True)
        self.tabs_more.setPopupMode(QToolButton.InstantPopup)
        self.tabs_more.setToolTip("All open PDFs (Ctrl+Tab)")
        self.tabs_more.setAccessibleName("All open PDFs")
        self.docs_m = QMenu(self.tabs_more)
        self.docs_m.aboutToShow.connect(self._fill_docs_menu)
        self.tabs_more.setMenu(self.docs_m)
        self.tabs_more.hide()
        trow.addWidget(self.doc_tabs, 0, Qt.AlignBottom)
        trow.addWidget(self.tab_add, 0, Qt.AlignVCenter)
        trow.addStretch(1)
        trow.addWidget(self.tabs_more, 0, Qt.AlignVCenter)
        self.tabs_row.installEventFilter(self)             # (resized: do all the tabs still fit?)
        self.tabs_row.hide()
        self._tabs_busy = False
        QShortcut(QKeySequence("Ctrl+Tab"), self, activated=lambda: self.next_doc(1),
                  context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Ctrl+Shift+Tab"), self, activated=lambda: self.next_doc(-1),
                  context=Qt.WidgetWithChildrenShortcut)
        # Phase 104 (the owner: "Copy / paste look keeping the box"): Word's format-painter keys
        QShortcut(QKeySequence("Ctrl+Shift+C"), self, activated=self.copy_look, context=Qt.WidgetWithChildrenShortcut)
        # Phase 133A (the owner: "like Photoshop use the third brackets buttons"): on only while a brush is in use, so they
        # can be typed everywhere else
        self._brush_keys = [QShortcut(QKeySequence(k), self, activated=lambda up=up: self._brush_step(up), enabled=False,
                                      context=Qt.WidgetWithChildrenShortcut) for k, up in (("[", False), ("]", True))]
        QShortcut(QKeySequence("Ctrl+Shift+V"), self, activated=self.paste_look,
                  context=Qt.WidgetWithChildrenShortcut)
        self._look_clip = None
        self._look_doc = None
        sep = QFrame(frameShape=QFrame.VLine)
        sep.setStyleSheet(f"color: {theme.BORDER};")
        for w in (sep, self.undo_b, self.redo_b, self.saveas_b, self.save_b):
            top.addWidget(w)
        # … and the editing tools in the bar right above the page (see below: view.add_tools)
        self.modes = QButtonGroup(self)
        mrow = QHBoxLayout()
        for i, (text, icon, tip) in enumerate((
                ("Select && edit", "cursor-default-click-outline", "Click text to type on the page, or a picture "
                                                                  "to move / change it (V)"),
                ("Add text", "format-text", "Drag a box where the new text should go (T)"),
                ("Add picture", "image-plus", "Drag a box where the picture should go (P)"),
                ("Erase area", "eraser", "Drag a box: everything in it is removed for real and filled with the "
                                         "paper colour around it (on a scan: its own pixels become paper) (E)"))):
            b = QToolButton()
            b.setText(text)
            b.setIcon(theme.icon(icon))
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setToolTip(tip)
            self.modes.addButton(b, i)
            mrow.addWidget(b)
        self.modes.button(0).setChecked(True)
        self.modes.idClicked.connect(self._mode)
        from . import ready                                  # (Phase 88: dimmed until a PDF is open)
        has = lambda: self.session is not None               # noqa: E731
        for b in self.modes.buttons():
            ready.needs(b, has, "Open a PDF first")
        ready.needs(self.undo_b, lambda: bool(self.session and self.session._undo),
                    "Nothing to undo yet")
        ready.needs(self.redo_b, lambda: bool(self.session and self.session._redo), "Nothing to redo")
        # Phase 97 (the owner, 26 Nov: "remove the 'boxes' option from PDF tool, it does not makes any sense"): no
        # outlines over every line any more – what a click would pick shows itself when the pointer is over it
        self.replace_b = QToolButton()
        self.replace_b.setText("Find && replace…")
        self.replace_b.setIcon(theme.icon("find-replace"))
        self.replace_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.replace_b.setToolTip("Find & replace (Ctrl+F)")
        self.replace_b.clicked.connect(self._find_replace)
        mrow.addWidget(self.replace_b)
        ready.needs(self.replace_b, has, "Open a PDF first")
        # Phase 68 had a "Clean background…" button here. 2.43.1, the owner: "this option is not required in the app
        # as separate clickable option just remove it … user can select the background and press delete" – the
        # scan's paper and the page's background are selected (right-click on the paper, On this page) and Delete
        # makes the page white. (self.clean_b stays as a hidden button: older code and tests reach it.)
        self.clean_b = QToolButton()
        self.clean_b.clicked.connect(self._clean_background)
        self.clean_b.hide()
        # a scanned page (one big picture): its text can be recognised and then edited (Phase 28)
        self.scan_bar = QFrame(objectName="card")
        sb = QHBoxLayout(self.scan_bar)
        sb.setContentsMargins(10, 6, 10, 6)
        ic = QLabel()
        theme.icon_pixmap(ic, "text-recognition", theme.ACCENT, size=20)
        sb.addWidget(ic)
        self.scan_msg = QLabel("", wordWrap=True)
        sb.addWidget(self.scan_msg, 1)
        self.scan_lang_b = QToolButton()
        self.scan_lang_b.setText("Languages…")
        self.scan_lang_b.setToolTip("Languages")
        self.scan_lang_b.clicked.connect(self._scan_languages)
        self.scan_stop_b = QToolButton()
        self.scan_stop_b.setText("Stop")
        self.scan_stop_b.clicked.connect(lambda: self._scan_stop.set())
        self.scan_stop_b.hide()
        self.scan_b = QPushButton(theme.icon("text-recognition", "ON_ACCENT"), "Make the text editable",
                                  objectName="primary")
        self.scan_b.clicked.connect(lambda: self._read_scan(None))
        # Phase 97: a web page printed to PDF – its browser lines, the site's title bar and shadows out in one go
        self.web_b = QPushButton(theme.icon("broom", "ON_ACCENT"), "Clean it up", objectName="primary")
        self.web_b.setToolTip("Clean up a web page printed to PDF")
        self.web_b.clicked.connect(self._clean_web)
        self.web_b.hide()
        self.table_b = QPushButton(theme.icon("table"), "Make a clean table")      # Phase 143: only on a page that is one
        self.table_b.setToolTip("Turn this page into a table")
        self.table_b.clicked.connect(self._make_page_table)
        self.table_b.hide()
        for w in (self.scan_lang_b, self.scan_stop_b, self.table_b, self.scan_b, self.web_b):
            sb.addWidget(w)
        self.scan_bar.hide()
        import threading
        self._scan_stop = threading.Event()
        self._scan_busy = False
        self._click_at = None                                       # (where the page was clicked last – Phase 129)

        yield
        self.view = PdfView()
        self.view.canvas.clicked.connect(self._clicked)
        self.view.canvas.double.connect(self._type_here)            # Phase 128
        self.view.canvas.again.connect(self._clicked_again)         # Phase 133A
        self.view.canvas.tapped.connect(self._tapped)
        self.view.canvas.rect_drawn.connect(self._drawn)
        self.view.canvas.rect_moved.connect(self._moved)
        self.view.canvas.marquee.connect(self._marquee)            # Phase 68: drag a box to select what's inside
        self.view.canvas.dragging.connect(self._show_values)        # Phase 72: Left / Top / Width / Height live
        self.view.canvas.brushed.connect(self._brushed)             # Phase 133A: Erase with the brush
        self.view.canvas.rect_turned.connect(self._turned)
        self.view.canvas.rect_copied.connect(self._copied)          # Phase 72: Ctrl / Alt + drag = a copy
        self.view.canvas.menu_at.connect(self._menu_at)             # Phase 72: right-click menu
        self.view.sheet.clicked_outside.connect(self._clicked_outside)   # Phase 73: beside the page = deselect
        self.view.canvas.marquee_ok = self._marquee_ok
        self.view.canvas.first = self._finish_drop
        self.view.canvas.grab_ok = self._grab_ok
        self.view.focus_at = self._works_at
        self._hover_pt = None                                       # Phase 94: what a click would pick
        self._hover_timer = QTimer(self, singleShot=True, interval=35)
        self._hover_timer.timeout.connect(self._show_hover)
        self.view.canvas.hovered.connect(self._hovered)
        self.view.canvas.installEventFilter(self)                  # Delete, arrows, Ctrl+C / V / D / A
        self.multi: list = []                    # Phase 68: several things selected (they move / go together)
        self.groups: dict[int, list[list]] = {}  # Phase 96: page → groups (each the places of its things)
        self._clip = None                        # what Ctrl+C copied (kept on its own – survives undo and pages)
        self._nudge_d = [0.0, 0.0]
        self._nudge_from = None
        self._prep_t = QTimer(self, singleShot=True, interval=250)  # Phase 97: the undo copy in a quiet moment
        self._prep_t.timeout.connect(lambda: self.session and self.session.prepare())
        self._nudge_timer = QTimer(self, singleShot=True, interval=450)
        self._nudge_timer.timeout.connect(self._apply_nudge)
        self._cropping = False
        self._tables_ready()                      # Phase 143: pictures that become editable, tables on the page
        self._cover_page = self._cover_bare = None      # (what `_place_scan_line` shows under the words being typed)
        self.view.canvas.laid_out.connect(self._page_drawn)
        self.view.page_changed.connect(lambda _p: not self._quiet and self._select(None))
        self.view.page_changed.connect(self.pages.page_shown)
        self._quiet = False                       # redrawing after a failed change: keep the selection
        self._applying = False
        self.inline = InlineEditor(self.view.canvas)
        spell_ui.install(self.inline)                  # (Phase 91: spelling as you type, on the page too)
        self.inline.textChanged.connect(self._inline_changed)
        self.inline.commit.connect(lambda: self._apply_text())
        self.inline.cancel.connect(self._cancel_text)
        self.inline.delete_box.connect(self._delete_selection)
        self.inline.nudge.connect(self._nudge)
        self.inline.duplicate.connect(self._duplicate)
        self.inline.mode_changed.connect(self._box_mode_changed)
        self.inline.drag_out.connect(self._drag_box)
        self._styled_dirty = False                                  # Phase 97: B / I / U inside the text
        self.inline.styled.connect(self._styled_changed)
        self.inline.style_key.connect(lambda k: self._style_clicked(k, key=True))
        self.inline.selectionChanged.connect(self._sync_style_buttons)
        self.inline.type_hint.connect(lambda: self.result.msg.setText(
            "Double-click the text, or press Enter, to type in it."))

        # properties
        from .style_bar import FitStack
        self.props = FitStack()                        # (Phase 100: as tall as the page shown – long notes never cut off)
        self.props.setMinimumWidth(220)
        # (Phase 63: one line when nothing is selected – how to use it is in Settings → Help & tips)
        hint = QLabel('Select text or a picture on the page.', objectName="hint", wordWrap=True)
        hint.setAlignment(Qt.AlignCenter)                 # (Phase 109.5: centred in the empty panel)
        self.props.addWidget(hint)
        yield
        self.props.addWidget(self._text_props())
        self.props.addWidget(self._image_props())
        self.props.addWidget(self._multi_props())
        self.props.addWidget(self._erase_props())             # (Phase 133A: box or brush)
        self.pc_panel = self._page_crop_props()               # (30 Dec: Crop page)
        self.props.addWidget(self.pc_panel)
        yield
        self.split = split = QSplitter()
        split.addWidget(self.pages)
        split.addWidget(self.view)
        self.props_card = QFrame(objectName="headBar")       # (Phase 67: the settings in a card of their own)
        pc = QVBoxLayout(self.props_card)
        pc.setContentsMargins(12, 12, 12, 12)
        props_scroll = QScrollArea()                      # Phase 91: the settings scroll on a 768-px-high screen
        props_scroll.setWidgetResizable(True)             # (they made the window 875 px high when text was picked)
        props_scroll.setFrameShape(QFrame.NoFrame)
        props_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        props_scroll.setWidget(self.props)
        props_scroll.viewport().setAutoFillBackground(False)
        props_scroll.setAutoFillBackground(False)
        self.props_scroll = props_scroll
        pc.addWidget(props_scroll, 1)
        pc.addWidget(self._objects_box())                 # Phase 68: everything on this page, in a list
        self.props_card.installEventFilter(self)
        split.addWidget(self.props_card)
        split.setStretchFactor(1, 1)
        split.setCollapsible(1, False)
        split.setSizes([165, 800, 320])
        self.pages.setVisible(self.pages_b.isChecked())
        self.mrow_w = QWidget()
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.setSpacing(4)
        self.mrow_w.setLayout(mrow)
        self.view.add_tools([self.mrow_w])
        vlay = self.view.layout()                          # Phase 109.5: the tabs right above Select & edit …
        vlay.insertWidget(0, self.tabs_row)
        vlay.setSpacing(0)
        vlay.insertSpacing(2, 10)                          # (the tabs sit on the tools' bar; the page 10 px below)
        self.view.set_empty_text("Open a PDF to edit, or drop it here")
        self.view.empty_sub.hide()
        self.view.empty_b.clicked.connect(self.file.browse_b.click)
        self.view.empty_b.show()
        split.setHandleWidth(12)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.header(lay, row=top)
        yield
        lay.addWidget(self.head_bar)
        lay.addWidget(self.scan_bar)
        lay.addWidget(split, 1)
        lay.addWidget(self.result)
        yield
        from .. import app_keys as ak
        ak.bind(self, self.s, "pdf.undo", self._undo)
        ak.bind(self, self.s, "pdf.redo", self._redo)
        # 2.43.1: the keys everyone knows (Settings → Help & tips can change them)
        ak.bind(self, self.s, "pdf.find", lambda: self.session and self._find_replace())
        ak.bind(self, self.s, "pdf.save", lambda: self.session and self.save_b.isEnabled() and self._save())
        ak.bind(self, self.s, "pdf.save_as", lambda: self.session and self._save_as())
        ak.bind(self, self.s, "pdf.close", lambda: self.session and self.file.closed.emit())
        for i, action in enumerate(("pdf.mode_select", "pdf.mode_text", "pdf.mode_picture", "pdf.mode_erase")):
            ak.bind(self, self.s, action, lambda i=i: self._key_mode(i))
        self._info_timer = QTimer(self, singleShot=True, interval=250)
        self._info_timer.timeout.connect(self._font_info)
        self._update_buttons()

    def _text_props(self):
        w = QWidget()
        f = QFormLayout(w)
        self.t_mode = moved_to_help()
        self.t_mode.hide()
        self.t_text = QPlainTextEdit()
        # (Phase 100: no spelling marks in this box – the same words are checked on the page, where you type;
        #  red lines here only repeated them)
        self.t_text.setMinimumHeight(90)
        self.t_text.setMaximumHeight(200)
        self.t_text.textChanged.connect(self._panel_changed)
        self.t_text.installEventFilter(self)
        self.t_font = QComboBox()
        self.t_font.setEditable(False)
        self.t_font.setMaxVisibleItems(25)
        self.t_size = QDoubleSpinBox(minimum=4, maximum=200, decimals=1, singleStep=0.5, suffix=" pt")
        self.t_color = QPushButton()
        self.t_color.clicked.connect(self._pick_color)
        # Phase 98 (the owner's point 18): flat icon buttons for the style and the alignment, in one row
        from . import style_bar as sb
        self.t_bold = sb.StyleToggle("format-bold", "Bold (Ctrl+B)")
        self.t_italic = sb.StyleToggle("format-italic", "Italic (Ctrl+I)")
        self.t_under = sb.StyleToggle("format-underline", "Underline (Ctrl+U)")
        self.t_strike = sb.StyleToggle("format-strikethrough-variant", "Strikethrough (Ctrl+Shift+X)")
        self.t_align = sb.AlignBar()
        self._style_btns = {"b": self.t_bold, "i": self.t_italic, "u": self.t_under, "s": self.t_strike}
        st = QHBoxLayout()
        st.setSpacing(2)
        for key, b in self._style_btns.items():
            b.clicked.connect(lambda _c=False, key=key: self._style_clicked(key))
            st.addWidget(b)
        st.addWidget(sb.divider())
        st.addWidget(self.t_align)
        st.addStretch()
        for sig in (self.t_font.currentIndexChanged, self.t_size.valueChanged, self.t_bold.toggled,
                    self.t_italic.toggled, self.t_align.currentIndexChanged):
            sig.connect(self._look_changed)
        # Phase 109.5 (the owner: "the opposite way to Word"): Copy look works as Word's format painter – select the
        # text whose look you want, press it, then click the texts that should get that look
        self.t_match = QPushButton(theme.icon("brush"), "Copy look")
        self.t_match.setToolTip("Copy look (Ctrl+Shift+C)")
        self.t_match.setCheckable(True)
        self.t_match.toggled.connect(self._paint_toggled)
        self.t_paint_note = QLabel("", objectName="hint", wordWrap=True)
        self.t_paint_note.hide()
        from .style_bar import NotePill
        self.t_info = NotePill()                      # Phase 100: one short line (✓ / ⚠) that opens to the details
        self.t_info.set_open(bool(getattr(self.s, "pdf_note_open", False)))
        self.t_info.toggled.connect(self._note_toggled)
        self.t_getfont = QPushButton(theme.icon("download"), "")      # Phase 68: fetch the missing font (free)
        self.t_getfont.clicked.connect(self._get_font)
        self.t_getfont.hide()
        self.t_apply = QPushButton(theme.icon("check", "ON_ACCENT"), "Apply", objectName="primary")
        self.t_apply.clicked.connect(lambda: self._apply_text())      # (not clicked(bool) as the frame)
        self.t_delete = QPushButton(theme.icon("delete-outline"), "Delete text")
        self.t_delete.clicked.connect(self._delete_text)
        row = QHBoxLayout()
        row.addWidget(self.t_delete)
        row.addStretch()
        row.addWidget(self.t_apply)
        f.addRow(self.t_mode)
        f.addRow(self.t_text)
        f.addRow("Font", self.t_font)
        f.addRow("Size", self.t_size)
        f.addRow("Colour", self.t_color)
        f.addRow("Style", st)
        f.addRow(self.t_match)
        f.addRow(self.t_paint_note)
        f.addRow(self.t_info)
        f.addRow(self.t_getfont)
        f.addRow(row)
        self._color = "#000000"
        return w

    def _image_props(self):
        w = QWidget()
        f = QFormLayout(w)
        self.i_info = QLabel("", objectName="hint", wordWrap=True)
        self.i_x = QDoubleSpinBox(maximum=10000, decimals=1, suffix=" pt")
        self.i_y = QDoubleSpinBox(maximum=10000, decimals=1, suffix=" pt")
        self.i_w = QDoubleSpinBox(minimum=2, maximum=10000, decimals=1, suffix=" pt")
        self.i_h = QDoubleSpinBox(minimum=2, maximum=10000, decimals=1, suffix=" pt")
        self.i_keep = QCheckBox("Keep proportions")
        self.i_keep.setChecked(True)
        self.i_w.valueChanged.connect(self._keep_w)
        self.i_h.valueChanged.connect(self._keep_h)
        # Phase 72: the values apply as you type (a moment after the last change, or at once with Enter / leaving
        # the box) – the "Apply size & position" button is gone; the frame on the page follows at once
        self._typed_timer = QTimer(self, singleShot=True, interval=600)
        self._typed_timer.timeout.connect(self._apply_image_rect)
        for sp in (self.i_x, self.i_y, self.i_w, self.i_h):
            sp.setKeyboardTracking(True)
            sp.valueChanged.connect(self._typed_values)
            sp.editingFinished.connect(self._typed_now)
        rep = QPushButton(theme.icon("image-edit-outline"), "Replace with another picture…")
        rep.clicked.connect(self._replace_image)
        dele = QPushButton(theme.icon("delete-outline"), "Delete picture")
        dele.clicked.connect(self._delete_image)
        self.i_delete = dele
        self.i_replace = rep        # Phase 68: crop, turn and flip a picture; copy anything
        tools = QHBoxLayout()
        tools.setSpacing(4)
        self.i_crop = QToolButton(icon=theme.icon("crop"), toolTip="Crop", checkable=True)
        self.i_crop.toggled.connect(self._start_crop)
        self.i_turn = QToolButton(icon=theme.icon("rotate-right"), toolTip="Turn 90° clockwise")
        self.i_turn.clicked.connect(lambda: self._picture_op("turn"))
        self.i_fliph = QToolButton(icon=theme.icon("flip-horizontal"), toolTip="Mirror left ↔ right")
        self.i_fliph.clicked.connect(lambda: self._picture_op("flip_h"))
        self.i_flipv = QToolButton(icon=theme.icon("flip-vertical"), toolTip="Mirror top ↕ bottom")
        self.i_flipv.clicked.connect(lambda: self._picture_op("flip_v"))
        self.i_dup = QToolButton(icon=theme.icon("content-copy"), toolTip="Duplicate (Ctrl+D)")
        self.i_dup.setText("Duplicate")
        self.i_dup.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.i_dup.clicked.connect(self._duplicate)
        self.i_look = QToolButton(icon=theme.icon("tune-variant"), toolTip="Adjust the picture")   # Phase 94
        self.i_look.clicked.connect(self._adjust_picture)
        for b in (self.i_crop, self.i_turn, self.i_fliph, self.i_flipv, self.i_look, self.i_dup):
            tools.addWidget(b)
        tools.addStretch()
        f.addRow(self.i_info)
        self.i_lift = QPushButton(theme.icon("layers-outline"), "Lift as object")
        self.i_lift.setToolTip("Lift as object")
        self.i_lift.clicked.connect(self._lift_object)
        f.addRow(self.i_lift)
        f.addRow("Left", self.i_x)
        f.addRow("Top", self.i_y)
        f.addRow("Width", self.i_w)
        f.addRow("Height", self.i_h)
        f.addRow("", self.i_keep)
        self.i_angle = QDoubleSpinBox(minimum=-180, maximum=180, decimals=1, singleStep=5, suffix=" °")   # Phase 133A
        self.i_angle.setWrapping(True)
        self.i_angle.setToolTip("Turn")
        self.i_angle.setKeyboardTracking(False)
        self._angle_timer = QTimer(self, singleShot=True, interval=500)
        self._angle_timer.timeout.connect(self._angle_typed)
        self.i_angle.valueChanged.connect(lambda _v: self._angle_timer.start())
        f.addRow("Angle", self.i_angle)
        f.addRow(tools)
        f.addRow(self._crop_bar())
        f.addRow(rep)
        f.addRow(dele)
        self.i_hint = moved_to_help()
        f.addRow(self.i_hint)
        self.i_ocr = QPushButton(theme.icon("text-recognition"), "Make the text in this picture editable")
        self.i_ocr.setToolTip("Make the text editable")
        self.i_ocr.clicked.connect(lambda: isinstance(self.sel, pe.ImageItem) and
                                   self._read_scan(tuple(self.sel.rect)))
        f.addRow(self.i_ocr)
        # Phase 104 (the owner: "spill / stain restoration"): a scan's paper or an area of it – stains out
        self.i_stains = QPushButton(theme.icon("auto-fix"), "Remove stains")
        self.i_stains.setToolTip("Remove stains and shadows")
        self.i_stains.clicked.connect(self._remove_stains)
        f.addRow(self.i_stains)
        return w

    def _remove_stains(self) -> None:
        """Stains, spills, damp marks and shadows taken out of the scan's paper – the selected area, or the whole
        page when its paper is selected; the writing stays."""
        it = self.sel
        if not self.session or not isinstance(it, (po.ScanPaper, po.ScanPicture)):
            return
        self.session.checkpoint()
        try:
            route = po.clean_stains(self.session.doc, it.page, None if isinstance(it, po.ScanPaper) else it.rect)
        except Exception as e:  # noqa: BLE001
            self.session.rollback()
            self.result.fail(f"The stains couldn't be removed ({str(e)[:80]}).")
            return
        self._after_change(None)
        self.result.msg.setText("Stains removed – press Save to keep it." +
                                (" (This scan couldn't be changed in place, so a cleaned copy covers it.)"
                                 if route == "covered" else ""))
        self._offer_undo()

    CROP_RATIOS = [("Freeform", None), ("Original", "orig"), ("1 : 1 (square)", 1.0), ("4 : 3", 4 / 3),
                   ("3 : 4", 3 / 4), ("3 : 2", 3 / 2), ("2 : 3", 2 / 3), ("16 : 9", 16 / 9), ("9 : 16", 9 / 16),
                   ("A4 (portrait)", 210 / 297), ("A4 (landscape)", 297 / 210), ("Letter (portrait)", 8.5 / 11),
                   ("Letter (landscape)", 11 / 8.5), ("Legal (portrait)", 8.5 / 14), ("Legal (landscape)", 14 / 8.5),
                   ("Photo 4 × 6 in", 4 / 6), ("Photo 6 × 4 in", 6 / 4), ("Photo 5 × 7 in", 5 / 7),
                   ("ID card (85.6 × 54 mm)", 85.6 / 54),
                   ("Passport photo (35 × 45 mm)", 35 / 45)]

    def _crop_bar(self):
        """Phase 72: while cropping a picture – Normal / Perspective, the ratio (Freeform first), Apply, ✕."""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(4)
        self.crop_kind = QComboBox()
        self.crop_kind.addItem("Normal (a rectangle)", "normal")
        self.crop_kind.addItem("Perspective (set straight)", "perspective")
        self.crop_kind.setToolTip("Crop shape")
        self.crop_ratio = QComboBox()
        for label, v in self.CROP_RATIOS:
            self.crop_ratio.addItem(label, v)
        self.crop_ratio.setToolTip("Crop ratio")
        self.crop_kind.currentIndexChanged.connect(self._crop_settings)
        self.crop_ratio.currentIndexChanged.connect(self._crop_settings)
        row = QHBoxLayout()
        self.crop_apply = QPushButton(theme.icon("check", "ON_ACCENT"), "Apply crop", objectName="primary")
        self.crop_apply.setToolTip("Apply crop (Enter)")
        self.crop_apply.clicked.connect(self._apply_crop)
        self.crop_cancel = QToolButton(icon=theme.icon("close"), text="Cancel")
        self.crop_cancel.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.crop_cancel.setToolTip("Cancel (Esc)")
        self.crop_cancel.clicked.connect(self._end_crop)
        row.addWidget(self.crop_apply, 1)
        row.addWidget(self.crop_cancel)
        lay.addWidget(self.crop_kind)
        lay.addWidget(self.crop_ratio)
        lay.addLayout(row)
        w.hide()
        self.crop_box = w
        return w

    def _multi_props(self):
        """Phase 68: several things selected."""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        self.m_info = QLabel("", wordWrap=True)
        self.m_delete = QPushButton(theme.icon("delete-outline"), "Delete them")
        self.m_delete.clicked.connect(self._delete_selection)
        self.m_dup = QPushButton(theme.icon("content-copy"), "Duplicate them")
        self.m_dup.clicked.connect(self._duplicate)
        # Phase 133A (the owner: "make group select multiple items and make them group … so that while moving and selecting
        # there will be no issue"): it was only in the right-click menu
        self.m_group = QPushButton(theme.icon("group"), "Group")
        self.m_group.setToolTip("One click then selects them all (Ctrl+G)")
        self.m_group.clicked.connect(self._group)
        self.m_ungroup = QPushButton(theme.icon("group"), "Ungroup")
        self.m_ungroup.setToolTip("Separate things again (Ctrl+Shift+G)")
        self.m_ungroup.clicked.connect(self._ungroup)
        lay.addWidget(self.m_info)
        pair = QHBoxLayout()
        pair.addWidget(self.m_group)
        pair.addWidget(self.m_ungroup)
        lay.addLayout(pair)
        lay.addWidget(self.m_delete)
        lay.addWidget(self.m_dup)
        lay.addWidget(moved_to_help())
        lay.addStretch()
        return w

    def _objects_box(self):
        """Phase 68: everything on the page in a list – also what lies under something else and can't be
        clicked. Ctrl / Shift + click picks several."""
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(4)
        self.obj_toggle = QToolButton(text="On this page", checkable=True, icon=theme.icon("layers-outline"))
        self.obj_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.obj_toggle.setToolTip("Layers: the pictures and parts of this page")
        # 31 Dec 2026 (the owner: "normal user will only … edit the texts … groups in front of them … will seem complicated"): closed
        # until it is wanted once, then it stays as it was left
        self.obj_toggle.setChecked(bool(getattr(self.s, "pdf_layers_open", False)) or LAYERS_SHOWN)
        from . import ready
        ready.needs(self.obj_toggle, lambda: self.session is not None, "Open a PDF first")
        self.obj_list = PartsTree()                                        # 31 Dec 2026: groups that open and close
        self.obj_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.obj_list.setMinimumHeight(110)
        self.obj_list.setFixedHeight(190)
        self.obj_list.renamed.connect(self._row_renamed)
        self.obj_list.eye.connect(self._row_eye)
        self.obj_list.padlock.connect(self._row_lock)
        self.obj_list.dropped.connect(self._rows_dropped)
        self.obj_list.itemSelectionChanged.connect(self._list_picked)
        self.obj_list.itemClicked.connect(self._object_row_clicked)        # (Phase 100: the background group)
        self.obj_list.setContextMenuPolicy(Qt.CustomContextMenu)          # Phase 72: the same menu as on the page
        self.obj_list.customContextMenuRequested.connect(
            lambda pos: self._object_menu(self.obj_list.viewport().mapToGlobal(pos)))
        self.obj_list.installEventFilter(self)
        self.obj_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # (a long text ends in …)
        self.obj_list.setIconSize(self.ROW_PIC)                            # 30 Dec 2026: a small picture of each thing …
        self.obj_list.setMouseTracking(True)                               # … and pointing at a row shows it on the page
        self.obj_list.itemEntered.connect(self._row_pointed)
        self.obj_list.viewport().installEventFilter(self)
        self._row_pics: dict = {}
        self.obj_list.setVisible(self.obj_toggle.isChecked())
        self.obj_toggle.toggled.connect(self._toggle_objects)
        lay.addWidget(self.obj_toggle)
        self.working = Working()                                            # 31 Dec 2026: with a moving bar and the time left
        self.look_l = self.working.label                                    # Phase 140 (_search_scan)
        lay.addWidget(self.working)
        lay.addWidget(self.obj_list)
        self._objs: list = []
        self._filling = False
        return box

    # ------------------------------------------------------------- file
    def keep_changes(self) -> bool:
        """Before another file is opened or this one closed: apply typed text, then ask about unsaved
        changes. False = the user cancelled."""
        if self._pending():
            self._apply_text()
        if not (self.session and self.session.dirty):
            return True
        r = QMessageBox.question(self, "Edit", f"Save the changes to {os.path.basename(self.session.path)}?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            if not self.session.is_pdf:
                self._save_as()
            else:
                self._write(self.session.path)
            return not self.session.dirty
        return True

    def open_path(self, path: str):
        """Open a PDF here – Phase 80: next to the ones already open (they keep their changes); one that is open
        already is switched to."""
        if not path:
            return
        if not os.path.exists(path):
            self.file.restore()
            return
        i = self.doc_index(path)
        if i >= 0:
            self.switch_to(i)
            return
        if SEARCH_ASIDE and pt.needs_preparing(path):       # Phase 140: a picture, an e-book – made a PDF in the background
            self._opening = path
            self.result.busy(f"Opening {os.path.basename(path)}…")
            run_in_thread(lambda: pt.prepare(path), lambda _r: self._prepared(path), lambda _m: self._prepared(path, True))
            return
        self._open_now(path)

    def _prepared(self, path: str, failed: bool = False) -> None:
        if not shiboken6.isValid(self) or self._opening != path:           # (another file was opened meanwhile)
            return
        self._opening = ""
        self.result.clear()
        if failed:
            log.info("%s: opened the ordinary way", os.path.splitext(path)[1])
        self._open_now(path)

    def _open_now(self, path: str) -> None:
        if self._pending():
            self._apply_text()
        doc, pw = open_with_password(self, path, need="modify")
        if doc is None:
            self.file.restore()
            return
        doc.close()
        try:
            session = pe.EditSession(path, pw)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Edit", str(e))
            self.file.restore()
            return
        self._stash()
        self.docs.append({"session": session, "pno": 0, "edited": {}, "confirmed": False})
        self._show_doc(len(self.docs) - 1)
        if session.signed:                         # Phase 98 (the owner's point 17)
            self.result.msg.setText("This PDF is digitally signed – editing breaks the signature, so your changes "
                                    "are saved to a copy and the signed original stays as it is.")

    def open_recovered(self, meta: dict) -> bool:
        """Phase 82: a copy from the recovery folder, opened here as unsaved changes to its own file (Save writes
        there, Save as… elsewhere). A protected PDF asks for its password as usual."""
        from .. import recovery
        target, rec = meta.get("target", ""), meta.get("pdf", "")
        name = meta.get("name") or os.path.basename(target)
        if self.doc_index(target) >= 0:
            self.result.msg.setText(f"{name} is open here already – its unsaved copy was kept for later.")
            return False
        doc, pw = open_with_password(self, rec, need="modify")
        if doc is None:
            return False
        doc.close()
        try:
            session = pe.EditSession(rec, pw)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Edit", str(e))
            return False
        session.path, session.is_pdf, session.dirty = target, True, True
        session.version = 1
        if pw:
            _PASSWORDS[_pw_key(target)] = pw
        if self._pending():
            self._apply_text()
        self._stash()
        self.docs.append({"session": session, "pno": 0, "edited": {}, "confirmed": False})
        self._show_doc(len(self.docs) - 1)
        note = (" The file was changed after this copy was made – Save as… keeps both." if recovery.changed_since(meta)
                else "")
        self.result.msg.setText(f"Restored {name} – not saved yet: Save puts it back in {target}.{note}")
        return True

    # ---- Phase 80: several PDFs open
    def doc_index(self, path: str) -> int:
        key = _pw_key(path)
        return next((i for i, d in enumerate(self.docs) if _pw_key(d["session"].path) == key), -1)

    def current_index(self) -> int:
        return next((i for i, d in enumerate(self.docs) if d["session"] is self.session), -1)

    def _stash(self):
        """Remember where we are in the PDF showing (its page, the blocks written, Save's confirmation)."""
        self._end_crop()
        i = self.current_index()
        if i >= 0:
            d = self.docs[i]
            d["pno"], d["edited"] = self.view.pno, self._edited
            d["confirmed"] = getattr(self, "_confirmed_overwrite", False)

    def _show_doc(self, i: int):
        d = self.docs[i]
        if self._picking:                                  # (the look stays for Ctrl+Shift+V – Phase 109.4)
            self.stop_painting(say=False)
        self.session = d["session"]
        self.groups = d.setdefault("groups", {})           # (Phase 96: groups belong to the file they were made in)
        self._confirmed_overwrite = d["confirmed"]
        self._edited = d["edited"]
        self.view.set_doc(self.session.doc, min(d["pno"], self.session.doc.page_count - 1))
        self.file.accept(self.session.path)
        self._select(None, apply=False)
        self._fill_fonts()
        self.result.clear()
        self.pages.refresh(select=[])
        self._update_buttons()
        self._docs_label()

    def switch_to(self, i: int):
        if not 0 <= i < len(self.docs) or self.docs[i]["session"] is self.session:
            return
        if self._pending():
            self._apply_text()
        self._stash()
        self._show_doc(i)

    def next_doc(self, step: int = 1):
        if len(self.docs) > 1:
            self.switch_to((self.current_index() + step) % len(self.docs))

    def _docs_label(self):
        self._tabs_refresh()

    # ---- Phase 111: the tabs
    @staticmethod
    def _tab_title(d: dict) -> str:
        s = d["session"]
        return os.path.basename(s.path) + (" •" if s.dirty else "")

    def _tabs_refresh(self):
        """The tabs follow `self.docs`: one per PDF, its name (a dot when it has unsaved changes), the one showing
        selected. Shown from two PDFs on."""
        bar = self.doc_tabs
        self._tabs_busy = True
        try:
            while bar.count() > len(self.docs):
                bar.removeTab(bar.count() - 1)
            while bar.count() < len(self.docs):
                bar.addTab("")
            for i, d in enumerate(self.docs):
                bar.setTabText(i, self._tab_title(d))
                bar.setTabToolTip(i, d["session"].path)
                if bar.tabIcon(i).isNull():
                    bar.setTabIcon(i, theme.icon("file-pdf-box", "ACCENT"))
                self._tab_close_button(i)
            cur = self.current_index()
            if cur >= 0 and bar.currentIndex() != cur:
                bar.setCurrentIndex(cur)
        finally:
            self._tabs_busy = False
        self.tabs_row.setVisible(len(self.docs) > 0)
        self._tabs_fit()
        QTimer.singleShot(0, self._tabs_fit)               # (once the row has its new width)

    def _tab_close_button(self, i: int) -> None:
        """A quiet ✕ on the tab (the skin's own colour – Qt's own close button showed as a red square)."""
        bar = self.doc_tabs
        side = QTabBar.RightSide
        old = bar.tabButton(i, side)
        if old is not None and old.property("udp_close"):
            return
        b = QToolButton(objectName="tabClose")
        b.setIcon(theme.icon("close", "MUTED"))
        b.setIconSize(QSize(12, 12))
        b.setFixedSize(18, 18)
        b.setToolTip("Close this PDF (Ctrl+W)")
        b.setProperty("udp_close", True)
        b.setCursor(Qt.ArrowCursor)
        b.clicked.connect(lambda _c=False, b=b: self._tab_close_clicked(b))
        bar.setTabButton(i, side, b)
        if old is not None:
            old.hide()
            old.deleteLater()

    def _tab_close_clicked(self, b) -> None:
        bar = self.doc_tabs
        for i in range(bar.count()):
            if bar.tabButton(i, QTabBar.RightSide) is b:
                bar.tabCloseRequested.emit(i)
                return

    def tabs_overflow(self) -> bool:
        """Do the tabs need more room than the row gives them (some only reachable by the scroll arrows)?"""
        bar = self.doc_tabs
        if bar.count() < 1:
            return False
        room = self.tabs_row.width() - self.tab_add.sizeHint().width() - self.tabs_more.sizeHint().width() - 12
        need = sum(bar.tabSizeHint(i).width() for i in range(bar.count()))
        return need > room

    def _tabs_fit(self):
        """Phase 109.5: the ▾ at the end of the tab row – only when not every tab fits (it lists them all)."""
        if shiboken6.isValid(self) and shiboken6.isValid(self.tabs_more):
            self.tabs_more.setVisible(len(self.docs) > 0 and self.tabs_overflow())

    def _tab_changed(self, i: int):
        if not self._tabs_busy:
            self.switch_to(i)

    def _tab_close(self, i: int):
        """✕ (or a middle click) on a tab: that PDF is shown and closed – asking about its unsaved changes first;
        Cancel keeps it open."""
        if not 0 <= i < len(self.docs):
            return
        keep = self.session if self.docs[i]["session"] is not self.session else None
        self.switch_to(i)
        if self.current_index() != i:
            return
        n = len(self.docs)
        self.close_file()
        if keep is not None and len(self.docs) < n:        # (closed: the PDF that was showing is shown again)
            back = next((k for k, d in enumerate(self.docs) if d["session"] is keep), -1)
            if back >= 0:
                self.switch_to(back)

    def _tab_moved(self, frm: int, to: int):
        if self._tabs_busy or not (0 <= frm < len(self.docs) and 0 <= to < len(self.docs)):
            return
        self.docs.insert(to, self.docs.pop(frm))

    def _fill_docs_menu(self):
        m = self.docs_m
        m.clear()
        for i, d in enumerate(self.docs):
            s = d["session"]
            a = m.addAction(os.path.basename(s.path) + ("  •  not saved" if s.dirty else ""),
                            lambda i=i: self.switch_to(i))
            a.setCheckable(True)
            a.setChecked(s is self.session)
            a.setToolTip(s.path)
        m.addSeparator()
        m.addAction(theme.icon("folder-open-outline"), "Open another PDF…", self._open_another)
        close = m.addAction(theme.icon("close"), "Close this PDF", self.file.closed.emit)   # (as its ✕ button)
        close.setEnabled(self.session is not None)

    def _open_another(self):
        p, _ = QFileDialog.getOpenFileName(self, "Open", last_folder(), EDIT_FILTER)
        if p:
            remember_folder(p)
            self.open_path(p)

    def unsaved(self) -> bool:
        return bool(self.session and self.session.is_pdf and (self.session.dirty or self._pending()))

    def save_for_others(self) -> bool:
        if self._pending():
            self._apply_text()
        if not (self.session and self.session.is_pdf):
            return False
        self._confirmed_overwrite = True
        return self._write(self.session.path)

    def loaded_path(self) -> str:
        return self.session.path if self.session else ""

    def keep_all_changes(self) -> bool:
        """Before the app closes: each PDF with unsaved changes is shown and asked about. False = cancelled."""
        for i in range(len(self.docs)):
            if self.docs[i]["session"].dirty or (self.docs[i]["session"] is self.session and self._pending()):
                self.switch_to(i)
                if not self.keep_changes():
                    return False
        return True

    def reload_if_changed(self, path: str) -> bool:
        """Another tool saved this PDF: open it again here, when nothing here is unsaved. True: reloaded."""
        i = self.doc_index(path)
        if i < 0:
            return False
        s = self.docs[i]["session"]
        if s.dirty:
            return False
        try:
            fresh = pe.EditSession(s.path, s.password)
        except Exception:  # noqa: BLE001
            return False
        was_current = s is self.session
        if was_current:
            self._stash()
        s.doc.close()
        self.docs[i]["session"] = fresh
        self.docs[i]["edited"] = {}
        if was_current:
            self.session = None
            self._show_doc(i)
        return True

    def close_file(self):
        """Stop editing this PDF (asks about unsaved changes; nothing is deleted). Phase 80: the next PDF open here
        is shown."""
        if not self.keep_changes():
            return
        self._end_crop()
        if self._picking:
            self.stop_painting(say=False)
        i = self.current_index()
        gone = self.session.path if self.session else ""
        if self.session:
            self.session.doc.close()
        if i >= 0:
            self.docs.pop(i)
        self.session = None
        if gone and _pw_key(getattr(self.pg, "current_pdf", "") or "") == _pw_key(gone):
            self.pg.current_pdf = ""                       # (closed: it no longer follows you to other tools)
        if self.docs:
            self._show_doc(min(i, len(self.docs) - 1) if i >= 0 else 0)
            return
        self._edited = {}
        self._select(None, apply=False)
        self.view.set_doc(None)
        self.file.clear()
        self.result.clear()
        self.pages.refresh()
        self._update_buttons()
        self._docs_label()

    def _fill_fonts(self):
        self.t_font.blockSignals(True)
        self.t_font.clear()
        self.t_font.addItem("Same as the PDF", None)
        pdf_fonts = []
        if self.session:
            seen = set()
            for pno in range(min(self.session.doc.page_count, 30)):
                for xref, name in pe.pdf_fonts(self.session.doc, pno):
                    if name not in seen:
                        seen.add(name)
                        pdf_fonts.append((xref, name))
        model = self.t_font.model()
        if pdf_fonts:
            self.t_font.addItem("── Fonts in this PDF ──", "")
            model.item(self.t_font.count() - 1).setEnabled(False)
            for xref, name in pdf_fonts:
                self.t_font.addItem(f"{name}  (in this PDF)", f"pdf:{xref}")
        self.t_font.addItem("── Fonts on this PC ──", "")
        model.item(self.t_font.count() - 1).setEnabled(False)
        for fam in pe.installed_families():
            self.t_font.addItem(fam, fam)
        self.t_font.blockSignals(False)

    def _save(self):
        if not self.session:
            return
        if self._pending():
            self._apply_text()
        if not self.session.is_pdf:                 # a photo / EPUB opened for editing: never overwrite it
            self._save_as()
            return
        if self.session.signed and os.path.abspath(self.session.path) == self.session.signed_path:
            self._save_as()                         # Phase 98: a signed original is never written over
            return
        if not self.session.dirty:                  # (30 Dec 2026: nothing changed – nothing to ask and nothing to write)
            self.result.done(f"{os.path.basename(self.session.path)} is saved – nothing has changed since", [self.session.path])
            return
        if not getattr(self, "_confirmed_overwrite", False):
            if QMessageBox.question(self, "Save", f"Overwrite {os.path.basename(self.session.path)} with your "
                                                  "changes?\n(Use “Save as…” to keep the original.)") != QMessageBox.Yes:
                return
            self._confirmed_overwrite = True
        self._write(self.session.path)

    def _save_as(self):
        if not self.session:
            return
        if self._pending():
            self._apply_text()
        p, _ = QFileDialog.getSaveFileName(self, "Save as", self.default_out(self.session.path, "_edited", ".pdf"),
                                           PDF_FILTER)
        if p and self.session.signed and os.path.abspath(p) == self.session.signed_path:
            QMessageBox.information(self, "Save as", "That is the signed original – saving over it would break its "
                                                     "signature. Choose another name.")
            return
        if p:
            other = self.doc_index(p)
            if other >= 0 and self.docs[other]["session"] is not self.session:     # (Phase 80)
                QMessageBox.information(self, "Save as", f"{os.path.basename(p)} is open here as another PDF – "
                                                         "close it first, or choose another name.")
                return
            self._write(p)

    def _write(self, p) -> bool:
        self._finish_drop()
        try:
            self.session.save_as(p, writer=save_live.writer(self, os.path.basename(p)))
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't save: {e}")
            return False
        self.file.accept(p)
        self.view.set_doc(self.session.doc, self.view.pno)
        self.result.done(f"Saved {os.path.basename(p)}", [p])
        self._update_buttons()
        return True

    def _undo(self):
        self._finish_drop()
        if self._cropping:                       # (a frame on the page: Undo takes the frame away)
            self._end_crop()
            return
        if self._cell is not None:               # (Phase 143: a cell – what was typed in it is forgotten first)
            typed = self._cell_changed()
            self._drop_cell()
            if typed:
                return
        if self._pending():
            self._cancel_text()                  # Undo first forgets what was typed but not applied
            return
        if self.session and self.session.undo():
            self._edited, self._scan_left = {}, ()
            self.view.set_doc(self.session.doc, self.view.pno)
            self._select(None, apply=False)
            self.result.msg.setText("Undone – Ctrl+Y does it again.")   # (said briefly: "Undone.")
        self._update_buttons()

    def _offer_undo(self) -> None:
        """Phase 100 (the owner: an inline "Undo" next to "Deleted – press Save to keep it."): one click takes the
        last change back – shown after a delete, move, erase or page change, gone when the next work starts.
        106.1 (the owner): no Undo at the bottom any more – the toolbar's Undo (Ctrl+Z) is the one place."""
        return

    def _undo_now(self) -> None:
        self._undo()

    def _redo(self):
        self._finish_drop()
        self._end_crop()
        self._drop_cell()
        if self._pending():
            self._cancel_text()
        if self.session and self.session.redo():
            self._edited, self._scan_left = {}, ()
            self.view.set_doc(self.session.doc, self.view.pno)
            self._select(None, apply=False)
            self.result.msg.setText("Done again – press Save to keep it.")   # (said briefly: "Done again.")
        self._update_buttons()

    def _update_buttons(self):
        if hasattr(self, "_prep_t"):
            self._prep_t.start()
        s = self.session
        for b in (self.save_b, self.saveas_b):
            b.setEnabled(bool(s))
        dirty = self.unsaved()                     # 106.1: the Save button says when something isn't saved
        self.save_b.setText("Save •" if dirty else "Save")
        self.save_b.setToolTip("Save (Ctrl+S) – not saved yet" if dirty else "Save (Ctrl+S)")
        for b in self.modes.buttons():
            b.setEnabled(bool(s))
        self.replace_b.setEnabled(bool(s))
        self.clean_b.setEnabled(bool(s))
        self.undo_b.setEnabled(bool(s and s._undo))
        self.redo_b.setEnabled(bool(s and s._redo))
        steps = s.undo_steps() if s else 0
        self.undo_b.setToolTip("Undo (Ctrl+Z)" + (f" – {steps} step{'s' if steps != 1 else ''} back" if steps
                                                   else ""))
        self.pages.schedule()
        if hasattr(self, "doc_tabs"):
            self._docs_label()

    # ------------------------------------------------------------- selection
    def _mode(self, i):
        if self._pending():
            self._apply_text()                   # (that switches back to Select – so pick the mode after it)
        self._end_crop()
        if self._picking:
            self.stop_painting(say=False)
        self.modes.button(i).setChecked(True)
        brush = i == 3 and not self.e_box.isChecked()        # (Phase 133A: the brush – and Rebuild, painted first)
        self.view.canvas.mode = "click" if i == 0 else "brush" if brush else "draw"
        self.view.canvas.painted = [] if i == 3 and self.e_new.isChecked() else None
        for k in self._brush_keys:
            k.setEnabled(brush)
        if brush:
            self.view.canvas.setFocusPolicy(Qt.StrongFocus)
            self.view.canvas.setFocus()                      # (so that [ and ] arrive)
        # Phase 94 (the owner: "the cursor should change so the user knows a picture will be added"): the cross at
        # once – not only after the pointer has moved – and a line saying what to do
        self.view.canvas.setCursor(Qt.ArrowCursor if i == 0 else Qt.CrossCursor)
        self.view.canvas.hover = None
        self._select(None, apply=False)
        tips = {1: "Drag a box on the page where the new text goes.",
                2: "Drag a box on the page where the picture goes – then choose the picture.",
                3: "Paint over the mark, then Rebuild it." if self.e_new.isChecked() else
                   "Go over what should be erased." if self.e_brush.isChecked() else
                   "Drag a box over what should be erased."}
        if i in tips:
            self.result.msg.setStyleSheet("")
            self.result.msg.setText(tips[i])

    def _overlays(self):
        c = self.view.canvas
        c.overlays = []
        c.hover_path = c.point_path = None
        c.hover = None                            # (Phase 94: the page changed – the next move shows it again)
        blocks = []
        if self.session:
            try:
                blocks = [self._remember(b) for b in pe.text_blocks(self.session.doc, self.view.pno)]
            except Exception:  # noqa: BLE001
                blocks = []
        try:                                        # 31 Dec 2026: a group of parts – one line round all of it, no box for each
            c.sel_path = self._outline(self.multi) if len(self.multi) > 1 and all(ptree.can(i) for i in self.multi) and \
                any(po._exact(i) or getattr(i, "part", "") for i in self.multi) else None
        except Exception:  # noqa: BLE001
            log.exception("no outline")
            c.sel_path = None
        for it in self.multi if c.sel_path is None else ():      # several selected: each one framed – the calm grey of Phase 97
            r = it.box if isinstance(it, pe.TextBlock) else fitz.Rect(it.rect)
            c.overlays.append((r, None, QColor(c.OUTLINE), Qt.DotLine))
        try:
            self._table_overlays()                  # (Phase 143: a table's cells to check)
        except Exception:  # noqa: BLE001
            log.exception("table overlays")
        c.update()
        self._update_scan_bar()
        self._late_click = None
        self._search_scan()
        self._fill_objects(blocks)

    # ------------------------------------------------------------- objects on the page (Phase 68)
    _scan_left: tuple = ()          # 30 Dec 2026: the scan's things that the last change left where they were

    def _search_scan(self) -> bool:
        """Phase 140: a scanned page is looked through in the background (it held the window for 1.0–1.5 s at every page and
        after every change). Meanwhile everything goes on with what is known; the list says it is still looking."""
        on = False
        if SEARCH_ASIDE and self.session is not None:
            try:
                known = self.session.__dict__.setdefault("scans", {})       # (30 Dec: goes with the PDF, through Undo, too)
                on = po.search_scan(self.session.doc, self.view.pno, lambda fn, done: run_in_thread(fn, done, done),
                                    self._scan_found, lambda fn: QTimer.singleShot(30, fn), known, self._scan_left)
            except Exception:  # noqa: BLE001
                on = False
        if hasattr(self, "look_l"):
            if on and self.obj_toggle.isChecked():
                doc, pno = self.session.doc, self.view.pno
                self.working.begin("look", "Looking for pictures and stamps…", self._scan_size(),
                                   lambda: self.session is not None and self.session.doc is doc and self.view.pno == pno and
                                   po.searching(doc, pno))
            elif self.working.kind == "look":
                self.working.end()
        return on

    def _scan_size(self, items=None) -> float:
        """How many million pixels of the scan are looked through (or lie under these things)."""
        try:
            base = po.scan_base(self.session.doc, self.view.pno)
            size = base[0]["width"] * base[0]["height"] / 1e6
            if items:
                whole = abs(fitz.Rect(base[1]).get_area()) or 1.0
                size *= sum(abs(fitz.Rect(i.rect).get_area()) for i in items) / whole
            return min(size, 40.0)
        except Exception:  # noqa: BLE001
            return 2.0

    def _wait_for_move(self, items) -> None:
        c = self.view.canvas
        self.working.begin("move", "Moving…", self._scan_size(items), lambda: c.waits)

    def _scan_found(self, pno: int) -> None:
        if not shiboken6.isValid(self) or not self.session or self.view.pno != pno or \
                po.searching(self.session.doc, pno):                    # (an older page's, or an older state's result)
            return
        if self.working.kind == "look":
            self.working.end()
        late, self._late_click = self._late_click, None
        self._fill_objects()
        if late is not None and self.sel is None and not self._pending():
            self._clicked(*late)                                        # (clicked before it was found: picked now)
        else:
            doc = self.session.doc
            QTimer.singleShot(250, lambda: self._read_ahead(doc, pno))

    def _read_ahead(self, doc, pno: int) -> None:
        """Phase 140b: the scan's own pixels, ready before something on it is clicked (half of what a first click cost)."""
        if not shiboken6.isValid(self) or not self.session or self.session.doc is not doc or self.view.pno != pno or \
                not self.obj_toggle.isChecked() or not self.isVisible():
            return
        try:
            if any(isinstance(o, po.ScanPicture) for o in self._page_objects()):
                po.read_ahead(doc, pno)
        except Exception:  # (read when it is needed, as before)
            log.info("the scan was not read ahead", exc_info=True)

    def _page_objects(self) -> list:
        if not self.session:
            return []
        try:
            self._search_scan()
            with po.softly():
                return po.objects(self.session.doc, self.view.pno)
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _key(it):
        if isinstance(it, po.CurveText) or isinstance(it, pe.TextBlock) and it.curve:        # (Phase 133A: the same thing)
            return "CurveText", tuple(round(v, 1) for v in it.rect)
        r = it.box if isinstance(it, pe.TextBlock) else fitz.Rect(it[1]) if isinstance(it, tuple) else fitz.Rect(it.rect)
        return type(it).__name__, tuple(round(v, 1) for v in r)

    # Phase 100 (the owner: "group or hide repetitive Shadow / see-through box artifacts … so real text layers stay
    # at the top"): shadows and see-through boxes sit last, in a folded "Background boxes (N)" group; each row
    # keeps the index of its object (UserRole); the group's own row (ROLE_GROUP) opens / folds it.
    ROLE_GROUP = Qt.UserRole + 7
    ROLE_ANNOTS = Qt.UserRole + 8        # Phase 103: the head row of the comments / form fields ("comment" / "field")

    def _fill_objects(self, blocks=None):
        if not hasattr(self, "obj_list"):
            return
        self._filling = True
        try:
            new = []
            if self.session and self.obj_list.isVisible():
                if blocks is None:
                    blocks = [self._remember(b) for b in pe.text_blocks(self.session.doc, self.view.pno)]
                things = list(reversed(self._page_objects()))                 # (the top one first)
                bottom = {id(o) for o in things if self._backdrop(o)}         # (asked once, not for every line)
                for b in [b for b in blocks if b.curve]:                      # Phase 133A: under the stamp they are on
                    row = po.CurveText(b.page, b.rect, b)
                    on = [i for i, o in enumerate(things) if isinstance(o, (po.ScanPicture, pe.ImageItem)) and
                          id(o) not in bottom and (fitz.Rect(o.rect) + (-3, -3, 3, 3)).contains(fitz.Rect(b.rect))]
                    at = min(on, key=lambda i: abs(fitz.Rect(things[i].rect))) + 1 if on else 0
                    while at < len(things) and isinstance(things[at], po.CurveText) and on:
                        at += 1
                    things.insert(at, row)
                new = [b for b in blocks if not b.curve] + things
            notes = [i for i in new if isinstance(i, po.AnnotItem) and i.kind == "comment"]   # Phase 103: comments
            fields = [i for i in new if isinstance(i, po.AnnotItem) and i.kind == "field"]   # and form fields
            real = [i for i in new if getattr(i, "kind", "") != "shadow" and not isinstance(i, po.AnnotItem)]
            back = [i for i in new if getattr(i, "kind", "") == "shadow"]
            nodes = self._nodes(real) if self.session else []        # 31 Dec 2026: … as a tree
            real = [t for n in nodes for t in n.things()]
            new = real + notes + fields + back
            sign = self._row_sign(nodes, len(notes), len(fields), len(back)) if self.session else ()
            same = len(new) == len(self._objs) and self.obj_list.count() == self._rows_made and sign == self._rows_sign and (
                all(a is b for a, b in zip(new, self._objs)) or                    # (Phase 128: the very same things, as
                [self._key(i) for i in new] == [self._key(i) for i in self._objs])  # kept: nothing compared)
            if same:
                self._objs = new                     # the same things (only the selection changed): the rows stay –
                self._sync_list()                    # never rebuilt while the list is handling its own click
                return
            at = self.obj_list.verticalScrollBar().value()
            self.obj_list.clear()
            self._objs = []
            open_ = bool(getattr(self.s, "pdf_background_open", False))
            for n in nodes:
                self._add_node(None, n)
            for group, things, title, icon in (("comment", notes, "Comments and stamps", "comment-text-outline"),
                                               ("field", fields, "Form fields", "form-textbox")):
                if things:                           # Phase 103: a head row – a click offers Flatten
                    g = Row(theme.icon(icon), f"{title} ({len(things)})")
                    g.setData(self.ROLE_ANNOTS, group)
                    g.setFlags(Qt.ItemIsEnabled)
                    g.setForeground(QColor(theme.MUTED))
                    g.setToolTip("Click: flatten them into the pages")
                    self.obj_list.addItem(g)
                for it in things:
                    self._add_row(None, it)
            if back:                                 # the folded group of background boxes
                g = Row(theme.icon("chevron-down" if open_ else "chevron-right"), f"Background boxes ({len(back)})")
                g.setData(self.ROLE_GROUP, True)
                g.setFlags(Qt.ItemIsEnabled)
                g.setForeground(QColor(theme.MUTED))
                g.setToolTip("Shadows and see-through boxes")
                self.obj_list.addItem(g)
                for it in back:
                    self._add_row(None, it).setHidden(not open_)
            self._rows_made, self._rows_sign = self.obj_list.count(), sign
            self._pic_run = getattr(self, "_pic_run", 0) + 1            # (the old rows are gone)
            self.obj_list.fold_as_kept()
            self._list_height()
            self.obj_list.verticalScrollBar().setValue(at)
            self.obj_toggle.setText(f"On this page ({len(self._objs)})" if self._objs else "On this page")
            self.view.canvas.point = None
            self._sync_list()
            QTimer.singleShot(0, self._list_pictures)
        finally:
            self._filling = False

    # ---- 31 Dec 2026: the tree (the owner: "one flat list … I cannot see what is what")
    _rows_made = 0
    _rows_sign = None
    TEXTS = ("Text",)                    # the row that holds the lines of a page that has parts (its path)

    def _nodes(self, real: list) -> list:
        """The rows for these things: groups with what is in them. On a scan with parts its lines of text lie in one row."""
        doc, pno = self.session.doc, self.view.pno
        texts = [i for i in real if isinstance(i, pe.TextBlock)]
        things = [i for i in real if not isinstance(i, pe.TextBlock)]
        hidden = ptree.hidden(doc, pno)
        self._hidden = hidden
        on, last = {}, None                                 # (a text on a curve stands under what it is written on)
        for t in things:
            if not isinstance(t, po.CurveText):
                last = t
            elif last is not None and fitz.Rect(last.rect).intersects(fitz.Rect(t.rect)):
                on[id(t)] = last
        nodes = ptree.tree(doc, pno, things + hidden, on)
        # the parts of a scan stand as one reads the page, from the top down (they lie beside each other; a part that was moved
        # doesn't jump to the head of the list), then all that isn't a part, as it lies
        parts, rest = [], []
        for n in nodes:
            its = n.things()
            (parts if any(po._exact(i) or getattr(i, "part", "") or id(i) in on for i in its) else rest).append(n)

        def lay(i):
            i = on.get(id(i), i)                             # (where it was in the scan: a row stays where it is when its thing moves)
            v = (i.thing.uid if po._exact(i) else getattr(i, "part", "")).split(" ")[1:]
            return fitz.Rect(*(float(x) * self._per_pixel() for x in v)) if len(v) == 4 else fitz.Rect(i.rect)

        def where(n):
            r = [lay(i) for i in n.things()]
            # (a seal that begins at the same height as the page's border lies on it: its row stands above the border's)
            under = any((i.thing.uid if po._exact(i) else getattr(i, "part", "")).startswith("border ") for i in n.things())
            return round(min(q.y0 for q in r) / 6) + 1.5 * under, min(q.x0 for q in r)
        nodes = sorted(parts, key=where)
        if len(texts) > 3 and any(po._exact(i) or getattr(i, "part", "") for i in things):
            row = ptree.Node("Text", None, self.TEXTS)
            row.kind = "text"
            row.rows = [ptree.Node("", t) for t in texts]
            return [*nodes, row, *rest]
        return [ptree.Node("", t) for t in texts] + nodes + rest

    def _per_pixel(self) -> float:
        base = po.scan_base(self.session.doc, self.view.pno)
        return abs(fitz.Rect(base[1]).width) / max(1, base[0]["width"]) if base is not None else 1.0

    def _row_sign(self, nodes: list, *more) -> tuple:
        doc, known = self.session.doc, ptree.notes(self.session.doc, self.view.pno)

        def one(n) -> tuple:
            if n.item is None:
                return n.path, tuple(one(r) for r in n.rows)
            it = n.item
            return (ptree.name_of(doc, it, known), ptree.locked(doc, it, known), it.hidden if isinstance(it, pe.ImageItem) else False) \
                if ptree.can(it) else (po.label(it),)
        return tuple(one(n) for n in nodes), more

    def _add_node(self, parent, node) -> None:
        if node.item is not None:
            self._add_row(parent, node.item)
            return
        doc = self.session.doc
        g = Row(QIcon(drag_look.small_icon(theme.icon("format-text" if getattr(node, "kind", "") else "folder-outline"), self.ROW_PIC)),
                node.name)
        (self.obj_list.addItem if parent is None else parent.addChild)(g)
        g.setData(ROLE_PATH, node.path)
        if getattr(node, "kind", ""):
            g.setText(NAME, f"{node.name} ({len(node.rows)})")
            g.setForeground(QColor(theme.MUTED))
        else:
            known = ptree.notes(doc, self.view.pno)
            things = [i for i in node.things() if ptree.can(i)]           # (the text on a ribbon goes with the ribbon)
            g.setData(ROLE_CAN, bool(things))
            g.setData(EYE, Qt.UserRole, all(getattr(i, "hidden", False) for i in things))
            g.setData(LOCK, Qt.UserRole, all(ptree.locked(doc, i, known) for i in things))
            self._row_look(g)
        for r in node.rows:
            self._add_node(g, r)

    def _add_row(self, parent, it):
        doc = self.session.doc
        can = ptree.can(it) and not self._backdrop(it)
        li = Row(ptree.name_of(doc, it) if can else po.label(it))
        kind = getattr(it, "kind", "")
        li.setIcon(QIcon(drag_look.small_icon(theme.icon(
            "format-text" if isinstance(it, (pe.TextBlock, po.CurveText)) else
            ("form-textbox" if it.kind == "field" else "comment-text-outline") if isinstance(it, po.AnnotItem) else
            "image-outline" if isinstance(it, (pe.ImageItem, po.ScanPicture)) else
            "table" if isinstance(it, po.TableItem) else
            "minus" if kind == "line" else "box-shadow" if kind == "shadow" else "shape-outline"), self.ROW_PIC)))
        li.setData(Qt.UserRole, len(self._objs))
        if can:
            li.setData(ROLE_CAN, True)
            li.setData(EYE, Qt.UserRole, bool(getattr(it, "hidden", False)))
            li.setData(LOCK, Qt.UserRole, ptree.locked(doc, it))
            self._row_look(li)
        li.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | ((Qt.ItemIsEditable | Qt.ItemIsDragEnabled) if can else Qt.NoItemFlags))
        (self.obj_list.addItem if parent is None else parent.addChild)(li)
        self._objs.append(it)
        return li

    def _row_look(self, li) -> None:
        if li.data(ROLE_PATH):
            li.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDropEnabled |
                        ((Qt.ItemIsEditable | Qt.ItemIsDragEnabled) if li.data(ROLE_CAN) else Qt.NoItemFlags))
        if li.data(EYE, Qt.UserRole):
            li.setForeground(QColor(theme.MUTED))

    def _list_height(self) -> None:
        """The list is as high as its rows need, up to half of the panel."""
        rows, was = self.obj_list, getattr(self, "props_card", None)
        need = sum(1 for r in range(rows.count()) if not rows.item(r).isHidden()) * 26 + 8
        room = max(190, int(was.height() * 0.5)) if was is not None else 190
        rows.setFixedHeight(max(190, min(need, room)))

    def _row_things(self, li) -> list:
        """What a row stands for: its thing, or everything in its group."""
        rows = [li] + (li.rows() if li.data(ROLE_PATH) else [])
        got = [self._objs[n] for n in (r.data(Qt.UserRole) for r in rows) if n is not None and 0 <= n < len(self._objs)]
        return [i for i in got if ptree.can(i)] if li.data(ROLE_PATH) and li.data(ROLE_CAN) else got

    def _tree_change(self, fn, done: str) -> bool:
        """A change of names, groups or locks: one undo step; the page looks as before, so it isn't drawn again."""
        if not self.session:
            return False
        self._finish_drop()
        if self._pending() and not self._apply_text():
            return False
        keep = [self._key(i) for i in (self.multi or ([self.sel] if po.is_object(self.sel) else []))]
        self.session.checkpoint()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            self.session.rollback()
            self.view.set_doc(self.session.doc, self.view.pno)
            self._update_buttons()
            self.result.fail(str(e) or "That didn't work")
            return False
        self._update_buttons()
        now = [i for i in self._page_objects() if self._key(i) in keep]
        self.sel, self.multi = None, []
        if len(now) > 1:
            self._select_many(now)
        else:
            self._select(now[0] if now else None, apply=False)
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(f"{done} – press Save to keep it.")
        return True

    def _row_renamed(self, li, name: str) -> None:
        doc, things = self.session.doc, self._row_things(li)
        path = li.data(ROLE_PATH)
        if path:
            path = tuple(path)
            taken = {tuple(r.data(ROLE_PATH)) for r in self.obj_list._all() if r.data(ROLE_PATH)} - {path}
            new, n = name, 2
            while (*path[:-1], new) in taken:                # (two groups of one name would become one)
                new, n = f"{name} {n}", n + 1
            QTimer.singleShot(0, lambda: self._tree_change(lambda: ptree.rename_group(doc, things, path, new), "Renamed"))
        elif things:
            QTimer.singleShot(0, lambda: self._tree_change(lambda: ptree.rename(doc, things[0], name), "Renamed"))

    def _row_lock(self, li) -> None:
        on = not li.data(LOCK, Qt.UserRole)
        things = self._row_things(li)
        doc = self.session.doc
        QTimer.singleShot(0, lambda: self._tree_change(lambda: ptree.lock(doc, things, on), "Locked" if on else "Unlocked"))

    def _row_eye(self, li) -> None:
        self._show_things(self._row_things(li), bool(li.data(EYE, Qt.UserRole)))

    def _show_things(self, things: list, on: bool) -> None:
        """Hide things or show them again. A part of the scan becomes a picture of its own first (what is behind it is seen)."""
        doc = self.session.doc
        if self._pending() and not self._apply_text():
            return
        self._finish_drop()
        items = [i for i in things if bool(getattr(i, "hidden", False)) == on]
        if not items:
            return

        ready = None if on else self._worked_out(items, "Hiding…")

        def go():
            ptree.hide(doc, [i for i in (items if on else po.lift_here(doc, items, ready)) if i is not None], not on)
        self._change(go, "Shown" if on else "Hidden", items)

    def _rows_dropped(self, rows: list, to) -> None:
        doc, jobs = self.session.doc, []
        to = tuple(to)
        if to == self.TEXTS:
            return
        inside = {id(r) for g in rows for r in g.rows()}
        for li in rows:
            if id(li) in inside:                             # (goes with its group)
                continue
            path = tuple(li.data(ROLE_PATH) or ())
            if path and (to[:len(path)] == path or path[:-1] == to):      # (a group into itself, or where it is)
                continue
            for it in self._row_things(li):
                if ptree.can(it):
                    have = ptree.path_of(doc, it)
                    new = to + have[len(path) - 1:] if path else to
                    if new != have:
                        jobs.append((it, new))
        if not jobs:
            return

        def go():
            for it, new in jobs:
                ptree.put_in(doc, [it], new)
        name = f"Put into {to[-1]}" if to else "Taken out of its group"
        QTimer.singleShot(0, lambda: self._tree_change(go, name))

    ROW_PIC = QSize(36, 24)

    def _pic_key(self, it) -> tuple:
        """What a row's picture depends on: a part of a scan looks the same after every other change of the page."""
        zoom = round(self.view.zoom_factor(), 3)
        if po._exact(it):
            return zoom, "part", id(it.thing)
        if getattr(it, "part", ""):
            return zoom, "lifted", it.xref, bool(it.hidden), *(round(v) for v in fitz.Rect(it.rect))
        return self.session.version, self.view.pno, zoom, self._key(it), getattr(it, "name", "")

    def _list_pictures(self) -> None:
        """The rows' small pictures, in the window's next free moments (the page is on the screen by then: cut from there) – a few
        at a time, so the window never waits for them (31 Dec 2026)."""
        if not shiboken6.isValid(self) or not self.session or not self.obj_list.isVisible():
            return
        if len(self._row_pics) > 600:
            self._row_pics = {}
        jobs = [(li, [it], self._pic_key(it)) for li, it in self._object_rows()]
        for li in self.obj_list._all():                      # 31 Dec 2026: a group's row shows all that is in it
            if li.data(ROLE_PATH) and li.data(ROLE_CAN):
                things = [i for i in self._row_things(li) if not getattr(i, "hidden", False)]
                if things:
                    jobs.append((li, things, ("group", *(self._pic_key(i) for i in things))))
        self._pic_run = run = getattr(self, "_pic_run", 0) + 1
        c, seen = self.view.canvas, []

        def some() -> None:
            if not shiboken6.isValid(self) or run != self._pic_run or not self.session or not self.obj_list.isVisible():
                return                                       # (the rows are others by now)
            t0 = time.monotonic()
            while jobs and time.monotonic() - t0 < 0.02:
                li, things, key = jobs.pop(0)
                pic = self._row_pics.get(key)
                if pic is None:
                    try:
                        pic = self._one_picture(c, things, key[0] == "group", seen)
                    except Exception:  # noqa: BLE001 – (its icon stays)
                        log.exception("no picture for a row")
                if pic is not None:
                    self._row_pics[key] = pic
                    was, self._filling = self._filling, True
                    li.setIcon(QIcon(pic))
                    self._filling = was
            if jobs:
                QTimer.singleShot(0, some)
        some()

    def _one_picture(self, c, things: list, group: bool, seen: list):
        doc, it = self.session.doc, things[0]
        if not group and getattr(it, "hidden", False):
            return drag_look.own_picture(doc, it, self.ROW_PIC)
        if not group and (not isinstance(it, (pe.ImageItem, po.ScanPicture, po.ShapeItem)) or self._backdrop(it)):
            return None
        if not seen:
            seen.append(drag_look.page_array(c))
        return drag_look.group_row_picture(c, doc, things, self.ROW_PIC, seen[0]) if group else \
            drag_look.row_picture(c, it, self.ROW_PIC, seen[0], doc)

    def _row_pointed(self, li) -> None:
        """Pointing at a row: that thing is shown on the page."""
        c = self.view.canvas
        things = [] if li is None or not self.session else [i for i in self._row_things(li) if not getattr(i, "hidden", False)]
        things = [i for i in things if not self._backdrop(i) and getattr(i, "kind", "") != "shadow"]
        r = None
        for it in things:
            q = fitz.Rect(it.rect) if isinstance(it, po.CurveText) else self._place(it)
            r = q if r is None else r | q
        if r != c.point:
            c.point = r
            c.point_path = self._outline(things)
            c.update()

    def _outline(self, things: list):
        """The exact outline of these things as one line (31 Dec 2026) – None: they have none but their box."""
        if not things or not any(isinstance(i, (po.ScanPicture, pe.ImageItem)) for i in things):
            return None
        doc = self.session.doc
        kept = po._cache(doc)
        key = ("outline", self.session.version, *(self._key(i) for i in things))     # (what lies on it may have moved)
        if key not in kept:
            t0 = time.monotonic()
            kept[key] = part_outline.path(part_outline.of(doc, things[0]) if len(things) == 1 else part_outline.together(doc, things))
            log.debug("outline of %d things: %.0f ms", len(things), 1000 * (time.monotonic() - t0))
        return kept[key]

    def _object_rows(self):
        """(row item, the object it stands for) for every object row – not the group's own row."""
        for r in range(self.obj_list.count()):
            li = self.obj_list.item(r)
            n = li.data(Qt.UserRole)
            if n is not None and 0 <= n < len(self._objs):
                yield li, self._objs[n]

    def _set_background_open(self, on: bool) -> None:
        self.s.pdf_background_open = bool(on)
        for r in range(self.obj_list.count()):
            li = self.obj_list.item(r)
            if li.data(self.ROLE_GROUP):
                li.setIcon(theme.icon("chevron-down" if on else "chevron-right"))
            elif li.data(Qt.UserRole) is not None and getattr(self._objs[li.data(Qt.UserRole)], "kind", "") == "shadow":
                li.setHidden(not on)
        try:
            from .. import config
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass

    def _object_row_clicked(self, li) -> None:
        if li is not None and li.data(self.ROLE_GROUP):
            self._set_background_open(not bool(getattr(self.s, "pdf_background_open", False)))
        elif li is not None and li.data(self.ROLE_ANNOTS):
            self._flatten_menu(li.data(self.ROLE_ANNOTS))

    def _flatten_menu(self, kind: str) -> None:
        """Phase 103: Flatten – every comment (or every form field) of the PDF baked into its pages."""
        from PySide6.QtGui import QCursor
        m = QMenu(self)
        what = "comments and stamps" if kind == "comment" else "form fields"
        act = m.addAction(theme.icon("layers-outline"), f"Flatten all {what} into the pages")
        act.setToolTip("Same look, but no longer changeable")
        chosen = m.exec(QCursor.pos())
        if chosen is act:
            self.flatten(kind)

    def flatten(self, kind: str) -> int:
        if not self.session:
            return 0
        if self._pending():
            self._apply_text()
        self.session.checkpoint()
        try:
            n = po.flatten(self.session.doc, kind)
        except Exception as e:  # noqa: BLE001
            self.session.rollback()
            self.result.fail(f"They couldn't be flattened ({str(e)[:80]}).")
            return 0
        self._select(None, apply=False)
        self._after_change(None)
        what = ("comment" if kind == "comment" else "form field") + ("" if n == 1 else "s")
        self.result.msg.setText(f"{n} {what} flattened into the pages – press Save to keep it.")
        self._offer_undo()
        return n

    def _sync_list(self):
        if not hasattr(self, "obj_list"):
            return
        want = {self._key(i) for i in (self.multi or ([self.sel] if self.sel is not None and
                                                         not isinstance(self.sel, tuple) else []))}
        was = self._filling
        self._filling = True
        try:
            first = None
            whole = set()                         # 31 Dec 2026: all of a group is selected – its row, not each of its parts
            for li in self.obj_list._all() if want else ():
                if not li.data(ROLE_PATH) or id(li) in whole:
                    continue
                mine = [i for i in self._row_things(li) if not self._stays(i)]
                on = len(want) > 1 and bool(mine) and all(self._key(i) in want for i in mine)
                if li.isSelected() != on:
                    li.setSelected(on)
                if on:
                    first = first or li
                    whole |= {id(r) for r in li.rows()}
            for li in self.obj_list._all() if not want else ():
                if li.data(ROLE_PATH) and li.isSelected():
                    li.setSelected(False)
            for li, it in self._object_rows():
                on = bool(want) and self._key(it) in want and id(li) not in whole
                if on and li.isHidden():           # a background box picked on the page: its group opens
                    self._set_background_open(True)
                if li.isSelected() != on:
                    li.setSelected(on)
                if on and first is None:
                    first = li
            if first is not None:                 # Phase 94: the list shows what is selected on the page
                self.obj_list.show_row(first)
        finally:
            self._filling = was

    def _toggle_objects(self, on: bool):
        self.obj_list.setVisible(on)
        self.s.pdf_layers_open = on
        try:
            from .. import config
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        self._fill_objects()

    def _list_picked(self):
        if self._filling or not self.session:
            return
        if getattr(self, "_drop", None) is not None:        # (30 Dec: the move that is under way first – then the list is new)
            self._finish_drop()
            return
        rows = self.obj_list.selectedItems()
        picked = {id(i) for li in rows for i in self._row_things(li)}      # (a group's row: all that is in it)
        items = [it for _li, it in self._object_rows() if id(it) in picked and not getattr(it, "hidden", False)]
        groups = [li for li in rows if li.data(ROLE_PATH)]
        if groups and len(items) > 1:
            items = [i for i in items if not self._stays(i)] or items
        self._inside = tuple(groups[0].data(ROLE_PATH))[:-1] if len(rows) == 1 and groups else ()
        if self._pending():
            self._apply_text()
        if len(items) == 1:
            self._select(items[0], apply=False)
        elif items:
            self._select_many(items)
        else:
            self._select(None, apply=False)

    def _select_many(self, items):
        """Several things at once: they are moved (drag the frame, arrow keys), deleted and copied together."""
        if getattr(self, "_drop", None) is not None and not self._now:      # (30 Dec: a move under way comes first)
            keys = [self._key(i) for i in items]
            self._finish_drop()
            now = {self._key(i): i for i in [self._remember(b) for b in pe.text_blocks(self.session.doc, self.view.pno)] +
                   self._page_objects()}
            items = [now[k] for k in keys if k in now]
            if not items:
                return
        items = self._whole_things([i for i in items if not _backdrop_item(i)] or items)
        if len(items) == 1:
            self._select(items[0], apply=False)
            return
        self.inline.hide()
        self.sel = None
        self.multi = list(items)
        c = self.view.canvas
        box = fitz.Rect()
        for it in items:
            box |= it.box if isinstance(it, pe.TextBlock) else fitz.Rect(it.rect)
        c.pieces = [self._place(i) for i in items]
        c.look = None
        self._look_done = self._look_job = None
        if not _the_same(self._group_job, items):
            self._group_job = None                           # (Group after selecting: the same things, the work goes on)
        QTimer.singleShot(40, lambda: shiboken6.isValid(self) and self._look_of_many(items))
        c.turnable = False
        c.selected = box
        c.movable = True
        c.resizable = False
        c.pad = 0
        texts = sum(isinstance(i, pe.TextBlock) for i in items)
        rest = len(items) - texts
        parts = ([f"{texts} text box{'es' if texts != 1 else ''}"] if texts else []) + \
            ([f"{rest} picture{'s' if rest != 1 else ''} / drawing{'s' if rest != 1 else ''}"] if rest else [])
        one = self._is_group()
        self.m_info.setText(f"{len(items)} things {'in one group' if one else 'selected'}: " + " and ".join(parts) + ".")
        self.m_group.setEnabled(not one)
        self.m_ungroup.setEnabled(one or self._in_group())
        self.props.setCurrentIndex(3)
        self._overlays()
        c.setFocus()

    REST_S = 0.3                     # with the list closed: the pointer rests this long on a picture before its outline shows

    def _hovered(self, x, y):
        self._hover_pt = (x, y)
        self._hover_at = time.monotonic()
        if not self._hover_timer.isActive() or self._hover_timer.interval() > 35:
            self._hover_timer.start(35)

    def _show_hover(self):
        """Phase 94: a faint outline round what a click would pick – so you see before you click whether you get
        the text, the line under it or the box behind it (backgrounds and shadows aren't outlined)."""
        c = self.view.canvas
        r, line = None, None
        if self.session and self._hover_pt and self.modes.checkedId() == 0 and not self._cropping:
            try:
                it = self._pick(*self._hover_pt)
            except Exception:  # noqa: BLE001
                it = None
            if it is not None and not self._backdrop(it) and \
                    not (isinstance(it, po.ShapeItem) and it.kind == "shadow"):
                r = fitz.Rect(it.box) if isinstance(it, pe.TextBlock) else fitz.Rect(it.rect)
                try:                                         # 31 Dec 2026: the very outline of what a click takes
                    line = self._hover_line(it)
                except Exception:  # noqa: BLE001 – (its box, then)
                    log.exception("no outline")
                # 31 Dec 2026: who only edits text isn't bothered by outlines that flash up on the way to it
                left = self.REST_S - (time.monotonic() - getattr(self, "_hover_at", 0.0))
                if left > 0 and not isinstance(it, pe.TextBlock) and not self.obj_toggle.isChecked() and (c.hover is None or c.hover != r):
                    r = line = None
                    self._hover_timer.start(int(left * 1000) + 15)
        if (r is None) != (c.hover is None) or line is not c.hover_path or (r is not None and fitz.Rect(c.hover) != r):
            c.hover, c.hover_path = r, line
            c.update()

    def _hover_line(self, it):
        if not isinstance(it, (po.ScanPicture, pe.ImageItem)):
            return None
        have = self.multi or ([self.sel] if po.is_object(self.sel) else [])
        if any(self._key(i) == self._key(it) for i in have):     # (it is selected already)
            return self._outline([it]) if self.multi and self._inside_next(it) else None
        was = self._inside
        try:
            self._look_inside(it)
            found = self._group_of(it)
        finally:
            self._inside = was
        return self._outline(found or [it])

    def _inside_next(self, it) -> bool:
        """A group is selected and the pointer is on one of its parts: a double-click would take that one."""
        return len(self.multi) > 1 and ptree.can(it) and bool(ptree.path_of(self.session.doc, it))

    def _stack_at(self, x, y) -> list:
        """Everything at (x, y), the top one first: the texts, then the pictures and drawings in the order they
        are painted, last first (the page's own background left out)."""
        doc, pno = self.session.doc, self.view.pno
        pt = fitz.Point(x, y)
        texts = [b for b in pe.text_blocks(doc, pno) if fitz.Rect(b.rect).contains(pt)]
        objs = [o for o in reversed(self._page_objects()) if fitz.Rect(o.rect).contains(pt) and not self._backdrop(o)]
        return texts + objs

    def _pick(self, x, y):
        """What a click at (x, y) picks: what is right there – or, when that is nothing (or only the page's
        background), the nearest thin line or small thing within a few pixels of the pointer (Phase 97: a hairline
        or a full stop is hard to hit exactly). Page-sized shadows and cards (a web page printed to PDF has many)
        never catch a click – they are picked in the list On this page."""
        self._search_scan()
        with po.softly():                            # (Phase 140: a page still being looked through never holds the pointer)
            return self._pick_now(x, y)

    def _pick_now(self, x, y):
        doc, pno = self.session.doc, self.view.pno
        page_area = abs(doc[pno].rect.get_area()) or 1.0

        def quiet(it) -> bool:
            return self._backdrop(it) or (isinstance(it, po.ShapeItem) and it.kind == "shadow" and
                                          abs(fitz.Rect(it.rect).get_area()) > 0.25 * page_area)
        hit = pe.hit(doc, pno, x, y)
        if hit is not None and not quiet(hit):
            return hit
        k = abs((fitz.Rect(0, 0, 1, 1) * self.view.canvas.to_disp).width) or 1.0     # (pixels per point)
        slop = self.view.canvas.SLOP / k
        best, best_d = None, slop
        cands = list(pe.text_blocks(doc, pno)) + [o for o in self._page_objects() if not _backdrop_item(o) and
                                                   not quiet(o) and not po.is_part(o)]
        for it in cands:
            r = fitz.Rect(it.rect)
            dx = max(r.x0 - x, 0, x - r.x1)
            dy = max(r.y0 - y, 0, y - r.y1)
            d = (dx * dx + dy * dy) ** 0.5
            if d <= best_d:
                best, best_d = it, d
        if best is not None:
            return best
        return None if hit is not None and isinstance(hit, po.ShapeItem) and hit.kind == "shadow" else hit

    def _grab_ok(self, x, y) -> bool:
        """A border's box is the whole page: it is dragged by its ink, everything inside it can still be clicked. Several
        things selected: any of them, or the empty paper between them – something else in between can be clicked."""
        try:
            if self.multi:
                pt, wide = fitz.Point(x, y), False
                for it in self.multi:
                    if po.is_part(it):
                        if po.on_part(self.session.doc, it, x, y):
                            return True
                        wide = wide or fitz.Rect(it.rect).get_area() > 0.25 * self._page_area()
                    elif (self._place(it) + (-3, -3, 3, 3)).contains(pt):
                        return True
                return not wide and self._marquee_ok(x, y)
            return not po.is_part(self.sel) or po.on_part(self.session.doc, self.sel, x, y)
        except Exception:  # noqa: BLE001
            return True

    def _marquee_ok(self, x, y) -> bool:
        """A drag starting here selects with a box: nothing to click there, or only the page's background or the
        scan's own picture (Select mode only)."""
        if not self.session or self.modes.checkedId() != 0 or self._picking or self._cropping:
            return False
        try:
            self._search_scan()
            with po.softly():
                hit = pe.hit(self.session.doc, self.view.pno, x, y)
        except Exception:  # noqa: BLE001
            return False
        if hit is None or _backdrop_item(hit) or (isinstance(hit, po.ShapeItem) and hit.kind == "shadow"):
            return True
        base = po.scan_base(self.session.doc, self.view.pno)
        return isinstance(hit, pe.ImageItem) and base is not None and hit.inline < 0 and \
            hit.xref == base[0].get("xref") and fitz.Rect(hit.rect) == fitz.Rect(base[0]["bbox"])

    def _marquee(self, r):
        if not self.session:
            return
        if self._pending():
            self._apply_text()
        doc, pno = self.session.doc, self.view.pno
        items = self._with_groups([self._remember(i) for i in po.inside(doc, pno, r)])
        add = bool(self.view.canvas.mods & (Qt.ShiftModifier | Qt.ControlModifier))
        if add:
            have = self.multi or ([self.sel] if self.sel is not None and not isinstance(self.sel, tuple) else [])
            keys = {self._key(i) for i in have}
            items = have + [i for i in items if self._key(i) not in keys]
        if not items and po.scan_base(doc, pno) is not None:
            # on a scan, any area you drag around becomes something you can delete, move or copy
            area = fitz.Rect(r) & fitz.Rect(po.scan_base(doc, pno)[1])
            if not area.is_empty and not _has_ink(doc, pno, area):
                # 2.43.1 (the owner: "while there is nothing to select after clicking and dragging the appeared box
                # will get automatically disappear"): only paper there – nothing is selected
                self._select(None, apply=False)
                self.result.msg.setStyleSheet("")
                self.result.msg.setText("Only paper there – nothing to select.")
                return
            if not area.is_empty:
                self._select(po.ScanPicture(pno, tuple(area), auto=False), apply=False)
                self.result.msg.setStyleSheet("")
                self.result.msg.setText("That area of the scan is selected – Delete makes it paper, drag it to "
                                        "move it, Ctrl+D copies it.")
                return
        if not items:
            self._select(None, apply=False)
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("Nothing lies completely inside that box.")
            return
        if len(items) == 1:
            self._select(items[0], apply=False)
        else:
            self._select_many(items)

    # ------------------------------------------------------------- scans (Phase 28)
    def _update_scan_bar(self):
        from .. import scan_edit
        s = self.session
        if self.organising:
            self.scan_bar.hide()
            return
        if not s or self._scan_busy:
            if not s:
                self.scan_bar.hide()
            return
        pno = self.view.pno
        try:
            have = scan_edit.has_lines(s.doc, pno)
            scan = have or scan_edit.is_scanned_page(s.doc, pno)
        except Exception:  # noqa: BLE001
            have = scan = False
        web = not scan and not getattr(s, "web_done", False) and self._is_web(s)
        for w in (self.scan_lang_b, self.scan_b):
            w.setVisible(not web)
        self.web_b.setVisible(web)
        if web:
            self.table_b.hide()
        if web:
            self.scan_msg.setText("This PDF is a web page saved from a browser. Clean it up: the browser's date, "
                                  "title and address lines, the site's title bar printed over the text and the "
                                  "shadows go; the text, its page numbers and the pictures stay.")
            self.scan_bar.show()
            return
        if not scan:
            self.scan_bar.hide()
            return
        langs = ", ".join(n for n, c in self._ocr_mod().LANGUAGES if c in self.s.scan_languages)
        if have:
            self.scan_msg.setText("✓ The text of this scan was recognised – double-click a line and type. "
                                  "Only the words you change are redrawn; the rest stays the original picture.")
            self.scan_b.setText("Read again")
        else:
            self.scan_msg.setText("This page is a scan – a picture. Make its text editable, or double-click a line "
                                  f"(read on this PC; language: {langs or 'found by itself'}).")
            self.scan_b.setText("Make the text editable")
        self.scan_bar.show()
        self._offer_table()

    @staticmethod
    def _is_web(session) -> bool:
        cached = getattr(session, "_web", None)
        if cached is None:
            from .. import web_print
            try:
                cached = web_print.is_web_print(session.doc)
            except Exception:  # noqa: BLE001
                cached = False
            session._web = cached
        return cached

    def _clean_web(self):
        """Phase 97, 106.1 (the owner: "Clean it up freezes the window"): a page at a time, the window staying usable
        between pages; the button says "Cleaning page 3 of 17…", a bar shows how far; one undo step for the whole."""
        from .. import web_print
        if not self.session or getattr(self, "_cleaning", None) is not None:
            return
        doc = self.session.doc
        self.session.checkpoint()
        po.last_route = "changed"
        steps = web_print.clean_steps(doc)
        self._cleaning = steps
        told: dict = {"pages": doc.page_count, "page": 0}
        bar = self.result.prog
        bar.setRange(0, max(1, doc.page_count))
        bar.setValue(0)
        bar.show()
        self.web_b.setText(f"Cleaning page 1 of {doc.page_count}…")
        self.setEnabled(False)                       # (nothing else changes the PDF meanwhile)

        def end():
            self._cleaning = None
            self.setEnabled(True)
            bar.hide()
            self.web_b.setText("Clean it up")

        def step():
            if self._cleaning is not steps:
                return
            t0 = time.monotonic()
            try:
                while time.monotonic() - t0 < 0.06:     # (a few small pages per turn, one big one)
                    told.update(next(steps))
            except StopIteration:
                end()
                po.forget(self.session.doc)
                self._edited = {}
                self._after_change(None)
                self.session.web_done = True
                self._update_scan_bar()
                n = told.get("pages", 0)
                self.result.msg.setText(f"Cleaned {n} page{'s' if n != 1 else ''} – {told.get('lines', 0)} "
                                        f"browser / title-bar line(s) and {told.get('shadows', 0)} shadow(s) taken "
                                        "out – press Save to keep it.")
                return
            except Exception as e:  # noqa: BLE001  (all of it back as it was)
                end()
                self.session.rollback()
                self.view.set_doc(self.session.doc, self.view.pno)
                self._update_buttons()
                self.result.fail(f"Couldn't clean it up: {e}")
                return
            bar.setValue(told.get("page", 0))
            self.web_b.setText(f"Cleaning page {told.get('page', 1)} of {told.get('pages', 1)}…")
            QTimer.singleShot(0, step)
        QTimer.singleShot(0, step)

    @staticmethod
    def _ocr_mod():
        from .. import ocr
        return ocr

    def _scan_languages(self):
        ocr = self._ocr_mod()
        dlg = QDialog(self)
        dlg.setWindowTitle("Languages of the text")
        lay = QVBoxLayout(dlg)
        own = QCheckBox("Found by itself (Bengali, Hindi, English …)")
        own.setChecked(not self.s.scan_languages)
        lay.addWidget(own)
        lay.addWidget(QLabel("Or tick every language on the page. A language that isn't on this PC yet is "
                             "downloaded once (1–15 MB, free).", wordWrap=True, objectName="hint"))
        lst = QListWidget()
        lst.setDisabled(own.isChecked())
        own.toggled.connect(lst.setDisabled)
        have = ocr.installed_languages()
        chosen = set(self.s.scan_languages or self.s.ocr_languages or ["eng"])
        for name, code in ocr.LANGUAGES:
            it = QListWidgetItem(name + ("   ✓ ready" if code in have else ""))
            it.setData(Qt.UserRole, code)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if code in chosen else Qt.Unchecked)
            lst.addItem(it)
        lay.addWidget(lst)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if not dlg.exec():
            return
        langs = [lst.item(i).data(Qt.UserRole) for i in range(lst.count())
                 if lst.item(i).checkState() == Qt.Checked]
        self.s.scan_languages = [] if own.isChecked() else langs
        if self.s.scan_languages:
            self.s.ocr_languages = langs                 # (the OCR tool's choice too, as before Phase 129)
        from .. import config
        config.save(self.s)
        self._update_scan_bar()

    def _ask_language(self, need: list[str]) -> list[str]:
        """Phase 129: the page is in a language whose file isn't on this PC – never downloaded without asking."""
        names = {c: n for n, c in self._ocr_mod().LANGUAGES}
        box = QMessageBox(QMessageBox.Question, "Language of this page",
                          f"This page is in {' or '.join(names.get(c, c) for c in need)}, and the language file isn't on "
                          "this PC yet. Which one should be downloaded? (once, free, 3–7 MB with its word list)", QMessageBox.Cancel, self)
        box.button(QMessageBox.Cancel).setText("Not now")
        picks = {box.addButton(names.get(c, c), QMessageBox.AcceptRole): [c] for c in need}
        box.setEscapeButton(QMessageBox.Cancel)
        box.exec()
        return picks.get(box.clickedButton(), [])

    def _get_language(self, need: list[str], area, then, picture: bool = False) -> None:
        """Asks, downloads and reads the page again; "Not now": the page is read in the languages that are here."""
        codes = self._ask_language(need)
        if not codes:
            self._read_scan(area, then, languages=[c for c in (self.s.ocr_languages or []) if c not in need] or ["eng"],
                            picture=picture)
            return
        ocr, quality = self._ocr_mod(), self.s.ocr_quality or "fast"
        session = self.session
        self._scan_busy = True
        self.scan_b.setEnabled(False)

        def work():
            for c in codes:
                ocr.download_language(c, quality, progress=lambda d, t: self.prog(d / t if t else 0))
                ocr._fetch_dictionary(c)                 # (its word list, 2–5 MB: joined words are cut better with it)

        def ok(_res):
            self._scan_busy = False
            self.scan_b.setEnabled(True)
            if self.session is session:
                self._read_scan(area, then, picture=picture)

        def bad(msg):
            self._scan_busy = False
            self.scan_b.setEnabled(True)
            self._update_scan_bar()
            self.result.fail(f"The language file couldn't be downloaded: {msg}")

        self.result.busy("Downloading the language file…", True)
        run_in_thread(work, ok, bad)

    def _read_scan(self, area, then=None, languages=None, picture=False):
        """Recognise the text of this page (area None) or of one picture, in the helper process. `then` = (x, y): the
        line there opens for typing afterwards (Phase 129: a double-click on a page that wasn't read yet)."""
        import tempfile
        from .. import scan_edit
        if not self.session or self._scan_busy:
            return
        if self._pending() and not self._apply_text():
            return
        session, pno = self.session, self.view.pno
        levelled = 0.0
        if area is None and self.s.ocr_straighten:      # Phase 91: a leaning page is set straight first
            try:
                if scan_edit.lean_of(session.doc, pno):
                    session.checkpoint()
                    levelled = scan_edit.straighten_page(session.doc, pno)
                    if not levelled:
                        session.rollback()
                    else:
                        self.view.set_doc(session.doc, pno)
            except Exception:  # noqa: BLE001 – read it as it is
                levelled = 0.0
        fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix="udp_scan_")
        os.close(fd)
        try:
            one = fitz.open()
            one.insert_pdf(session.doc, from_page=pno, to_page=pno)
            one.save(tmp)
            one.close()
        except Exception as e:  # noqa: BLE001
            pe._silent_remove(tmp)
            self.result.fail(f"Couldn't read this page: {e}")
            return
        langs = list(languages or self.s.scan_languages or ["auto"])
        hint = list(self.s.ocr_languages or [])
        quality = self.s.ocr_quality or "fast"
        started = time.monotonic()
        self._scan_stop.clear()
        self._scan_busy = True
        self.scan_b.setEnabled(False)
        self.i_ocr.setEnabled(False)
        self.scan_stop_b.show()
        self.scan_bar.setVisible(area is None or self.scan_bar.isVisible())

        def work():
            try:
                return pdf_jobs.run("picture_read" if picture else "scan_read", progress=self.prog, stop=self._scan_stop, path=tmp, pno=0,
                                    area=list(area) if area else None, languages=langs, quality=quality, hint=hint)
            finally:
                pe._silent_remove(tmp)

        def finish():
            self._scan_busy = False
            self.scan_b.setEnabled(True)
            self.i_ocr.setEnabled(True)
            self.scan_stop_b.hide()

        def ok(res):
            finish()
            if self.session is not session or pno >= session.doc.page_count:
                self.result.fail("The file was closed meanwhile – nothing was changed.")
                return
            if res.get("need"):
                self._update_scan_bar()
                self._get_language(res["need"], area, then, picture)
                return
            if not res.get("lines"):
                self._update_scan_bar()
                self.result.fail("No text was found there. If the page is in another language, choose it with "
                                 "Languages… and try again.")
                return
            session.checkpoint()
            try:
                n = scan_edit.add_lines(session.doc, pno, res)
            except Exception as e:  # noqa: BLE001
                session.rollback()
                self.result.fail(str(e))
                return
            self._edited.pop(pno, None)
            if self.view.pno == pno:
                self.view.set_doc(session.doc, pno)
            self._select(None, apply=False)
            self._fill_objects()                          # (Read again: the list showed the first reading's words)
            self._update_buttons()
            blurry = float(res.get("sharpness") or 1.0) < scan_edit.BLURRED
            how = {"enlarged": " (it was blurry: read enlarged)" if blurry else "",
                   "more contrast": " (it was faint: read with more contrast)"}.get(res.get("variant"), "")
            lev = f" The page leant {abs(levelled):.1f}° – it was set straight first." if levelled else ""
            names = {c: name for name, c in self._ocr_mod().LANGUAGES}
            tongue = ", ".join(names.get(c, c) for c in res.get("languages", []))
            bent = res.get("curved") or []                  # Phase 133A: on stamps, seals and ribbons
            unread = sum(1 for ln in bent if ln.get("unsure"))
            turned = (f" Text on stamps, seals or ribbons ({len(bent)}) stays a picture until you double-click it." if bent else
                      " Slanted text (a stamp, a seal) stays a picture." if res.get("left") else "") + \
                (f" {unread} of them couldn't be read: nothing was guessed – type what it says." if unread else "")
            if then is not None and self.view.pno == pno:
                self._clicked(*(self._line_near(*then) if picture else then))
                self._type_here()
            self.result.done(f"Found {n} line(s) of text in {time.monotonic() - started:.0f} s ({tongue}){how} – "
                             f"double-click a line and type. Ctrl+Z undoes it.{lev}{turned}", [])

        def bad(msg):
            finish()
            self._update_scan_bar()
            self.result.fail(msg if "stopped" not in str(msg).lower() else "Stopped – nothing was changed.")

        self.result.busy("Reading the text…", True)      # (Phase 133A: blur is said when the page is measured blurry)
        run_in_thread(work, ok, bad)

    def _remember(self, b):
        """Text written here earlier keeps its box, font and look (the page itself only knows the ink)."""
        if not isinstance(b, pe.TextBlock) or b.scan:
            return b
        r = fitz.Rect(b.rect)
        for e in self._edited.get(b.page, []):
            er = fitz.Rect(e.rect)
            inter = er & r
            if not inter.is_empty and inter.get_area() > 0.4 * min(r.get_area(), er.get_area()):
                same = " ".join(b.text.split()) == " ".join(e.text.split())
                return dataclasses.replace(e, rect=tuple(r), text=e.text if same else b.text, lines=b.lines,
                                           spans=b.spans, baseline=b.baseline, frame=tuple(fitz.Rect(e.box) | r))
        return b

    def _pending(self) -> bool:
        """Typed text or a changed look that hasn't been applied yet."""
        if self._cell_changed():
            return True
        it = self.sel
        if isinstance(it, tuple):
            return bool(self.t_text.toPlainText().strip())
        if not isinstance(it, pe.TextBlock) or not self.session:
            return False
        return (self.t_text.toPlainText() != it.text or abs(self.t_size.value() - it.size) > 0.05
                or self._color.lower() != it.color.lower() or self.t_bold.isChecked() != it.bold
                or self.t_italic.isChecked() != it.italic or self.t_align.currentData() != it.align
                or self.t_font.currentData() is not None or self._styled_dirty)

    def _select(self, item, apply: bool = True):
        if getattr(self, "_drop", None) is not None and not self._now:      # (30 Dec: a move under way comes first)
            key = None if item is None or isinstance(item, tuple) else self._key(item)
            self._finish_drop()
            if key is not None:                              # (the same thing as it is now)
                item = next((i for i in [self._remember(b) for b in pe.text_blocks(self.session.doc, self.view.pno)] +
                             self._page_objects() if self._key(i) == key), None)
        if isinstance(item, po.CurveText):                   # (Phase 133A: its row in the list – the text itself)
            item = item.block
        if self._page_crop is not None and item is None and self.session is not None:
            self._page_crop_follow()             # (30 Dec: another page came up – the page's frame stands there now)
            return
        if getattr(self, "_cropping", False) and (item is not getattr(self, "_crop_item", None) or self._page_crop):
            self._end_crop()                     # (Phase 72: another thing or page – the crop is left)
        if self._cell is not None:               # (Phase 143: a cell being typed in is written first)
            self._leave_cell()
            if isinstance(item, po.TableItem):
                item = self._same_table(item) or item
        if apply and item is not self.sel and self._pending():
            self._apply_text()                   # clicking elsewhere keeps what you typed (Ctrl+Z undoes it)
            if item is not None and not isinstance(item, tuple):
                return
        if self._nudge_timer.isActive():         # arrow-key moves waiting: done first
            self._nudge_timer.stop()
            self._apply_nudge()
        self.multi = []
        if item is None:
            self._inside = ()
        self.view.canvas.pieces = []
        if item is not self.sel:
            self.inline.hide()                   # (a new text box starts as "selected", not typing)
        self.sel = item
        c = self.view.canvas
        is_text = isinstance(item, (pe.TextBlock, tuple))
        is_obj = po.is_object(item)
        background = _backdrop_item(item)
        curve = isinstance(item, pe.TextBlock) and item.curve          # (Phase 133A: it moves with its stamp)
        held = is_obj and self.session is not None and self._stays(item)        # 31 Dec 2026: locked – it stays where it is
        c.movable = (is_obj and not background and not held) or is_text and not curve
        c.resizable = True
        c.look = None                            # (Phase 133A: the last thing's own picture)
        c.turnable = isinstance(item, pe.ImageItem) and not background and not self._backdrop(item) or \
            isinstance(item, po.ScanPicture) and (item.thing is not None or not item.auto)
        c.turnable = c.turnable and not held
        c.pad = 4 if is_text else 0
        c.selected = fitz.Rect(item.box) if isinstance(item, pe.TextBlock) else \
            fitz.Rect(item.rect) if is_obj else (item[1] if isinstance(item, tuple) else None)
        self._overlays()
        if is_text:
            self._show_text(item)
            self.props.setCurrentIndex(1)
        elif is_obj:
            r = fitz.Rect(item.rect)
            for sp, v in ((self.i_x, r.x0), (self.i_y, r.y0), (self.i_w, r.width), (self.i_h, r.height)):
                sp.blockSignals(True)
                sp.setValue(v)
                sp.blockSignals(False)
            self._ratio = r.height / max(1, r.width)
            picture = isinstance(item, pe.ImageItem)
            self.i_replace.setVisible(not isinstance(item, po.TableItem))
            if picture:
                self.i_info.setText(f"Picture: {item.width} × {item.height} pixels" +
                                    (" (written into the page itself)" if item.inline >= 0 else ""))
            elif isinstance(item, po.ScanPicture):
                if item.thing is not None:                   # Phase 133A: a stamp, a seal, an emblem, a drawing
                    self.i_info.setText(f"{ptree.name_of(self.session.doc, item)} – drag, resize, turn or delete it like any object. The paper "
                                        "behind it stays clean.")
                else:
                    self.i_info.setText("A photo in the scanned page" if item.auto else "An area of the scanned page")
                    self.i_info.setText(self.i_info.text() + " – Delete makes it paper; moving it cuts it out and "
                                        "makes it a picture of its own.")
            elif isinstance(item, po.ScanPaper):
                self.i_info.setText("The paper of this scan – Delete makes it white; the text and the photos stay. "
                                    "(More pages scanned on the same paper: select it there too.)")
            elif background:
                self.i_info.setText(f"The page's background {po._colour_name(item.colour)} – Delete removes it "
                                    "(the page becomes white); text and pictures stay.")
            elif isinstance(item, po.ShapeItem) and item.kind == "shadow":
                self.i_info.setText("A shadow or see-through box (a web page saved as PDF has many) – Delete "
                                    "removes it; nothing else changes.")
            elif isinstance(item, po.ShapeItem) and item.kind == "line":
                n = len(item.parts) or 1
                self.i_info.setText("A line" if n == 1 else f"{n} lines that touch (a table's lines)")
            elif isinstance(item, po.TableItem):             # Phase 143
                self.i_info.setText(f"A table: {item.rows} rows, {item.cols} columns – click a cell and type.")
            elif isinstance(item, po.AnnotItem):             # Phase 103
                self.i_info.setText(
                    (f"A form field ({item.what.lower()}) – it lies on the page; Delete removes it, *Flatten* in "
                     "the list makes every field part of the pages." if item.kind == "field" else
                     f"A comment ({item.what.lower()}) – it lies on the page; Delete removes it, *Flatten* in the "
                     "list makes every comment part of the pages.").replace("*", ""))
            else:
                self.i_info.setText("A drawing (lines and fills – a logo, a chart, a coloured box …)")
            if held:
                self.i_info.setText(f"{ptree.name_of(self.session.doc, item)} – locked. Its lock in the list opens it.")
            self.i_ocr.setVisible(picture and r.width > 20 and r.height > 8)
            self.i_stains.setVisible(isinstance(item, (po.ScanPaper, po.ScanPicture)))
            self.i_lift.setVisible(isinstance(item, po.ScanPicture))
            self.i_angle.blockSignals(True)
            self.i_angle.setValue(po.picture_angle(self.session.doc, item) if picture else 0.0)
            self.i_angle.blockSignals(False)
            self.i_angle.setEnabled(c.turnable)
            for b in (self.i_crop, self.i_turn, self.i_look):
                b.setVisible(picture)
            annot = isinstance(item, po.AnnotItem)
            for b in (self.i_fliph, self.i_flipv):        # (Phase 72: drawings and photos in scans too)
                b.setVisible(not background and not annot and not isinstance(item, po.TableItem))
            self.i_dup.setVisible(not background and not annot)
            for w in (self.i_x, self.i_y, self.i_w, self.i_h, self.i_keep, self.i_lift, self.i_fliph, self.i_flipv, self.i_crop,
                      self.i_turn, self.i_look, self.i_replace, self.i_delete):
                w.setEnabled(not background and not held or w is self.i_delete and not held)
            self.i_delete.setText("Delete picture" if picture else "Delete it")
            self.props.setCurrentIndex(2)
            c.setFocus()                         # (Delete and the arrow keys work at once)
            if SEARCH_ASIDE and picture:         # (Phase 140b: how it looks under the pointer – in the window's next free moment)
                QTimer.singleShot(15, lambda: shiboken6.isValid(self) and self.sel is item and self._look_of(item))
            else:
                self._look_of(item)
        else:
            erasing = self.modes.checkedId() == 3
            if erasing:
                self._fill_note()
            self.props.setCurrentIndex(4 if erasing else 0)
        self._place_inline()

    def _show_text(self, item):
        new = isinstance(item, tuple)
        self._loading = True
        self.t_text.setPlainText("" if new else item.text)
        self.inline.setPlainText("" if new else item.text)
        if not new:
            try:
                self.inline.raise_letters(pe._shift_marks(item))      # (Phase 103: 1st shown raised here too)
            except Exception:  # noqa: BLE001 - only the look of the box
                pass
        self._styled_dirty = False
        self.inline.base_bold = False if new else bool(item.bold)
        self.inline.base_italic = False if new else bool(item.italic)
        self.t_size.setValue(12 if new else item.size)
        self._set_color("#000000" if new else item.color)
        self.t_bold.setChecked(False if new else item.bold)
        self.t_italic.setChecked(False if new else item.italic)
        self.t_align.setCurrentIndex(max(0, self.t_align.findData("left" if new else item.align)))
        self.t_font.setItemText(0, "Arial (default)" if new else
                                f"Matched: {self._print_font(item)}" if item.scan else "Same as the PDF")
        self.t_font.setCurrentIndex(0)
        self._loading = False
        self.t_delete.setVisible(not new)
        self.t_apply.setText("Add text" if new else "Apply")
        self._font_offer(None)
        self._font_info()
        self._sync_style_buttons()
        self.t_align.setEnabled(new or not item.curve)       # (a text on a curve stays centred on it)
        self.t_text.setPlaceholderText("Couldn't be read – type what it should say" if not new and item.unsure else "")

    def _print_font(self, item) -> str:
        """The font that fits a scan's letters best (Phase 133A: measured – scan_look)."""
        try:
            ln = self._scan_line()
            look = ((ln or {}).get("flat") or ln or {}).get("look")
            return str(look["l"][0]) if look else item.font
        except Exception:  # noqa: BLE001
            return item.font

    def _note_toggled(self, on: bool) -> None:
        self.s.pdf_note_open = bool(on)
        try:
            from ..config import save
            save(self.s)
        except Exception:  # noqa: BLE001 – kept for this run anyway
            pass

    def _font_info(self):
        it = self.sel
        if isinstance(it, tuple):
            self.t_info.set_note("Type on the page (or here), then press Add text.",
                                 "Choose its font, size, colour and style above first if you like – Enter or a "
                                 "click outside the box adds it.")
            self._italic_avail()
            return
        if not isinstance(it, pe.TextBlock) or not self.session:
            return
        if it.curve:                                         # Phase 133A: on a stamp, a seal, a ribbon
            self._italic_avail()
            self.t_info.set_note(
                "This text couldn't be read reliably" if it.unsure else "Text on a curve or a slant",
                ("Nothing was guessed: the letters stay as they are until you type what should stand there.\n" if it.unsure else
                 "Only the words you change are drawn anew, in the look of the others.\n") +
                "The new words follow the same curve at the same size; a longer text gets a little narrower.\n"
                "Enter or Apply = keep it · Esc = cancel")
            self._style_inline()
            return
        text = self.t_text.toPlainText() or it.text
        ch = pe.font_for(self.session.doc, it, text, self.t_bold.isChecked(), self.t_italic.isChecked(),
                         self.t_font.currentData())
        self._italic_avail(ch)
        if it.scan:
            self.t_info.set_note(
                f"Recognised in the scan · written in {ch.name}",
                f"Looks like {it.font}, about {it.size:g} pt.\n"
                "Check the words you change – the recognised text may have mistakes, but only the words you "
                "change are re-typed: the others keep their original pixels (they just move along).\n"
                "Picking another font, size, colour or style re-types the whole line in it.\n"
                "Type on the page · Enter = apply · Esc = cancel")
            self._style_inline(ch)
            return
        pdf_name = re.sub(r"^[A-Z]{6}\+", "", it.font)
        self._font_offer(None)
        picked = self.t_font.currentData()
        # Phase 109.5 (the owner's recording: "✓ Same font as in the PDF: Arial" for Helvetica-Bold after a copied
        # look): "exact" says the picked font's own cut is installed – compared with the PDF's real font here
        same_family = pe._norm(ch.name) == pe._norm(pdf_name)
        if ch.buffer:
            how = short = f"✓ Uses the PDF's own copy of {ch.name}."
        elif ch.exact and (same_family or not picked):
            how = short = f"✓ Same font as in the PDF: {ch.name}."
        elif picked and not same_family and not str(picked).startswith("pdf:"):
            bold, italic = self.t_bold.isChecked(), self.t_italic.isChecked()
            used = ch.name + (" Bold" if bold else "") + (" Italic" if italic else "")
            near = pe.match_font(it.font, bold, italic, it.serif, it.mono)
            tag = "closest" if pe._norm(near.name) == pe._norm(ch.name) else "your choice"
            how = short = f"{pdf_name} → {used} ({tag})"
        elif picked:
            how = short = f"Uses the font you picked: {ch.name}."
        else:
            short = f"⚠ {pdf_name} isn't on this PC – using {ch.name}"
            how = (f"{pdf_name} isn't installed on this PC, and the PDF holds only some of its letters – the "
                   f"closest installed font is used: {ch.name}. Pick another font above, or install {pdf_name}.")
            how += self._font_offer(pdf_name, ch.name)
        lines = [f"Font in the PDF: {pdf_name} · {it.size:g} pt"] + ([] if how == short else [how])
        if len(it.sizes) > 1:
            short += " · ⚠ several sizes"
            lines.append(f"⚠ This text has several sizes ({', '.join(f'{v:g}' for v in it.sizes)} pt) – after "
                         f"Apply all of it is {self.t_size.value():g} pt.")
        lines.append("Changing words keeps each word's own font, size and colour (written at the same baseline, never "
                     "squeezed). Picking another font or size above rewrites the whole text in it.")
        lines.append("Type on the page · Enter = apply · Esc = cancel")
        self.t_info.set_note(short, "\n".join(lines))
        self._style_inline(ch)

    # ------------------------------------------------------------- free fonts (Phase 68)
    def _font_offer(self, pdf_name, using: str = "") -> str:
        """The Download button under the font notes: the very font when it is free, else its free twin."""
        if pdf_name is None:
            self.t_getfont.hide()
            self._offer = None
            return ""
        from .. import font_get as fg
        fam, how = fg.suggestion(pdf_name)
        if how == "paid" or not fam:
            return f"\n{fg.family_name(pdf_name)} is a paid font – it can't be downloaded free."
        if fg.is_installed(fam):
            return ""
        if how == "twin" and fg._norm(using) == fg._norm(fam):
            return ""
        self._offer = fam
        self.t_getfont.setText(f"Download {fam} (free)" if how == "same" else
                               f"Download {fam} – free, same letter widths as {fg.family_name(pdf_name)}")
        self.t_getfont.setToolTip("Get fonts")
        self.t_getfont.show()
        return ("\nIt is a free font – it can be downloaded below." if how == "same" else
                f"\nA free font with exactly the same letter widths can be downloaded below: {fam}.")

    def _get_font(self):
        fam = getattr(self, "_offer", None)
        if not fam:
            return
        from .. import font_get as fg
        self.t_getfont.setEnabled(False)
        self.result.busy(f"Downloading {fam}…", True)

        def ok(files):
            self.t_getfont.setEnabled(True)
            self._fill_fonts()
            self._font_info()
            self._style_inline()
            self.result.done(f"{fam} is ready ({len(files)} file{'s' if len(files) != 1 else ''}) – edited text is "
                             "written in it now.", [])

        def bad(msg):
            self.t_getfont.setEnabled(True)
            self.result.fail(f"Couldn't download {fam}: {msg}")
        run_in_thread(lambda: fg.download(fam, progress=self.prog), ok, bad)

    # ------------------------------------------------------------- clean background (Phase 68)
    def _clean_background(self):
        if not self.session:
            return
        if self._pending():
            self._apply_text()
        from .. import page_clean as pc
        from .pdf_cleanup import CleanDialog
        dlg = CleanDialog(self, self.session.doc, self.view.pno)
        if not dlg.exec():
            return
        strength, photos, where = dlg.values()
        doc = self.session.doc
        pages = list(range(doc.page_count)) if where == "all" else [self.view.pno]
        self.session.checkpoint()
        done, problems = 0, []
        from PySide6.QtWidgets import QApplication
        self.result.busy("Cleaning…", True)
        for i, pno in enumerate(pages):
            try:
                if pc.clean(doc, pno, strength, photos):
                    done += 1
            except Exception as e:  # noqa: BLE001
                problems.append(f"p. {pno + 1}: {e}")
            self.prog((i + 1) / len(pages))
            QApplication.processEvents()
        if not done:
            self.session.rollback()
            self._update_buttons()
            self.result.fail(problems[0] if problems else "There is no background to clean on "
                             + ("this page." if len(pages) == 1 else "these pages."))
            return
        po.forget(doc)
        self._edited = {}
        self.view.set_doc(doc, self.view.pno)
        self._after_change(None)
        self.pages.refresh(select=[])
        self.result.done(f"Cleaned {done} page{'s' if done != 1 else ''} – press Save to keep it." +
                         (f" ⚠ {len(problems)} not: {problems[0]}" if problems else ""), [])

    # ------------------------------------------------------------- the on-page editor
    def _box_mode_changed(self, on: bool):
        self.t_mode.setVisible(bool(on) and isinstance(self.sel, pe.TextBlock))
        if self._scan_line() is not None and not getattr(self, "_placing", False):
            self._place_inline()                     # (Phase 133A: the page without the line, or with it again)
        self._paint_inline()
        self._sync_style_buttons()

    # ------------------------------------------------------------- style buttons (Phase 98)
    def _style_clicked(self, which: str, key: bool = False) -> None:
        """B / I / U / S (button or Ctrl+B / I / U / Shift+X): on the selected words while typing – or, by the key
        with nothing selected, on what is typed next; otherwise on the whole text. On unless all of it already is."""
        ed = self.inline
        if not isinstance(self.sel, (pe.TextBlock, tuple)) or not self.session:
            return
        btn = self._style_btns[which]
        if not btn.isEnabled():
            self.result.msg.setText("This font has no italic – choose another font for italic text.")
            return
        typing = ed.isVisible() and not ed.box_mode
        if typing and (ed.textCursor().hasSelection() or key):
            ed.toggle_style(which)
        else:
            on = ed.styles_in(whole=True)[which] is not True
            if which in "bi":                              # the box's own look follows
                btn.blockSignals(True)
                btn.setChecked(on)
                btn.blockSignals(False)
                if which == "b":
                    ed.base_bold = on
                else:
                    ed.base_italic = on
            ed.toggle_style(which, whole=True, on=on)
            if which in "bi":
                self._look_changed()
        self._sync_style_buttons()

    def _sync_style_buttons(self) -> None:
        """What the buttons show: the selected words while typing, else the whole text – on, off or mixed."""
        ed = self.inline
        if not hasattr(self, "_style_btns"):
            return
        ed.base_bold, ed.base_italic = self.t_bold.isChecked(), self.t_italic.isChecked()
        typing = ed.isVisible() and not ed.box_mode
        st = ed.styles_in(whole=not (typing and ed.textCursor().hasSelection()))
        for k, b in self._style_btns.items():
            v = st[k]
            b.set_look("on" if v else "mixed" if v is None else "off")

    def _italic_avail(self, ch=None) -> None:
        """Italic dims for a font that has no italic of its own (most Bengali / Devanagari fonts)."""
        ch = ch if ch is not None else self._choice()
        it = self.sel
        ok = ch is None or pe.has_italic(ch.name) or (isinstance(it, pe.TextBlock) and bool(it.italic))
        self.t_italic.setEnabled(ok)
        self.t_italic.setToolTip(self.t_italic.tip if ok else "This font has no italic")

    def _choice(self):
        it = self.sel
        if not self.session or it is None or po.is_object(it):
            return None
        fam = self.t_font.currentData()
        if isinstance(it, tuple):
            return pe.match_font(fam or "Arial", self.t_bold.isChecked(), self.t_italic.isChecked(),
                                 family=fam or "Arial") if not (fam or "").startswith("pdf:") else \
                pe.font_for(self.session.doc, pe.TextBlock(it[2], tuple(it[1]), "", "", 12, "#000000",
                                                           False, False, False, False), "x",
                            self.t_bold.isChecked(), self.t_italic.isChecked(), fam)
        return pe.font_for(self.session.doc, it, self.t_text.toPlainText() or it.text, self.t_bold.isChecked(),
                           self.t_italic.isChecked(), fam)

    def _style_inline(self, choice=None):
        choice = choice or self._choice()
        if choice is None:
            return
        from PySide6.QtGui import QFont, QTextOption
        family = qt_font_family(choice)
        fake_bold = self.t_bold.isChecked() and not choice.path and not choice.buffer
        fake_italic = self.t_italic.isChecked() and not choice.path and not choice.buffer
        zoom = self.view.zoom_factor()
        dpi = max(1.0, float(self.inline.logicalDpiY()))
        pt_size = max(1.0, self.t_size.value() * zoom * 72.0 / dpi)   # the size it has on screen right now
        f = QFont(family)
        f.setPointSizeF(pt_size)
        f.setHintingPreference(QFont.PreferNoHinting)        # (Phase 133A: hinted, 9 pt text came out 3 % narrower)
        f.setBold(fake_bold)
        f.setItalic(fake_italic)
        from . import inline_fit
        f = inline_fit.true_width(f, pt_size * dpi / 72.0, self.inline.toPlainText())
        self.inline.setFont(f)
        opt = QTextOption({"center": Qt.AlignHCenter, "right": Qt.AlignRight,
                           "justify": Qt.AlignJustify}.get(self.t_align.currentData(), Qt.AlignLeft))
        it = self.sel
        self.inline.single = isinstance(it, pe.TextBlock) and it.single and "\n" not in self.inline.toPlainText()
        opt.setWrapMode(QTextOption.NoWrap if self.inline.single else QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.inline.setWordWrapMode(opt.wrapMode())
        self.inline.document().setDefaultTextOption(opt)
        self._inline_look = (family, pt_size, fake_bold, fake_italic, f.letterSpacing())
        self._paint_inline()
        self._place_inline()

    # Phase 133A (the owner: "typed text doesn't grow beyond its box"): a scan's line is typed in the look of its print
    def _scan_line(self) -> dict | None:
        """The recognised line that is selected (its record), None for any other text."""
        it = self.sel
        if not self.session or not isinstance(it, pe.TextBlock) or not it.scan:
            return None
        key = (id(self.session.doc), getattr(self.session, "version", 0), it.page, it.scan, it.text)
        got = getattr(self, "_line_kept", None)
        if got is not None and got[0] == key:
            return got[1]
        from .. import scan_edit, scan_look
        ln = next((x for x in scan_edit.load(self.session.doc, it.page) if x["id"] == it.scan), None)
        if ln is not None and not ln.get("path"):
            scan_look.of_line(self.session.doc, it.page, ln)
            lines = scan_edit.load(self.session.doc, it.page)
            par = scan_edit.paragraph(ln, lines)
            i = next((n for n, x in enumerate(par) if x["id"] == ln["id"]), 0)
            step = par[i + 1]["base"] - par[i]["base"] if i + 1 < len(par) else \
                par[i]["base"] - par[i - 1]["base"] if i else 1.3 * float(ln["size"])
            ln["_step"], ln["_right"] = step, scan_edit._right_edge(self.session.doc[it.page], ln, lines)
        self._line_kept = (key, ln)
        return ln

    @staticmethod
    def _word_family(name, bold: bool, script: str = "l"):
        from .. import scan_look
        ch = scan_look.choice_of(script) if name is None else pe.match_font(name, bold, False, family=name)
        ch = ch if ch is not None else pe.match_font("Arial", bold, False, family="Arial")
        return qt_font_family(ch), ch

    def _covered(self) -> bool:
        """While typing on a scan the page itself is shown without the line (canvas.cover) – no box of colour."""
        on = self.view.canvas.cover is not None
        self.inline.set_grey(on)
        return on

    def _place_scan_line(self, ln: dict) -> None:
        """The typing box over a recognised line: every word where it is printed, as large as it is printed."""
        from PySide6.QtGui import QTextOption

        from .. import scan_edit
        from . import inline_fit as fit
        c, it, ed = self.view.canvas, self.sel, self.inline
        zoom, dpi = self.view.zoom_factor(), max(1.0, float(ed.logicalDpiY()))
        fam = self.t_font.currentData()
        fam = None if (fam or "").startswith("pdf:") else fam
        size_same = abs(self.t_size.value() - it.size) < 0.051
        bold = None if self.t_bold.isChecked() == it.bold else self.t_bold.isChecked()
        look = ln["look"]
        if fam:
            look = dict(look, l=[fam, float(ln["size"]), 1.0, 1.0])
        scale = 1.0 if size_same else self.t_size.value() / float(ln["size"])
        self._placing = True
        try:
            a = self.t_align.currentData()
            same = fam is None and size_same and bold is None
            # (31 Dec 2026: words that aren't changed stay as they are printed – unless the look of the whole line was changed)
            own = same and not ed.box_mode and not self._styled_dirty and self._color.lower() == it.color.lower() and \
                a in (None, ln.get("align", "left"))
            got = fit.fit_line(ed, ln, look, zoom, dpi, self._word_family, scale, same, bold, own)
            x0 = ln["words"][0]["x"][0] * zoom - got["left"]
            right = max(ln["_right"], ln["rect"][2]) * zoom
            room = right - x0 + got["tail"] + 0.15 * float(ln["size"]) * zoom
            over = a in (None, "left", "justify") and not got["same"] and got["width"] > room
            if over and own:                                              # (it runs on to a second line: drawn in the font, all of it)
                own = False
                got = fit.fit_line(ed, ln, look, zoom, dpi, self._word_family, scale, same, bold)
            if a == "center" and not got["same"]:                        # (measured from ink to ink, as Apply does; an unchanged line stays)
                x0 = (ln["rect"][0] + ln["rect"][2]) / 2 * zoom - (got["width"] + got["left"] - got["tail"]) / 2
            elif a == "right" and not got["same"]:
                x0 = ln["rect"][2] * zoom - got["width"] + got["tail"]
            step = ln["_step"] * zoom * scale
            wrap = QTextOption.WrapAtWordBoundaryOrAnywhere if over else QTextOption.NoWrap
            if ed.wordWrapMode() != wrap:
                ed.setWordWrapMode(wrap)
            opt = ed.document().defaultTextOption()
            if opt.wrapMode() != wrap or opt.alignment() != Qt.AlignLeft:
                opt.setWrapMode(wrap)
                opt.setAlignment(Qt.AlignLeft)
                ed.document().setDefaultTextOption(opt)
            fit.set_pitch(ed, step)
            ed.band = 0.92 * float(ln["size"]) * zoom * scale, 0.28 * float(ln["size"]) * zoom * scale
            air = fit.headroom(ed, max((ln["base"] - ln["top"]) * zoom + 3, 1.1 * float(ln["size"]) * zoom * scale))
            w = (room if over else got["width"] + 24) + 2 * air
            ed.document().setTextWidth(w if over else -1)
            h = ed.document().size().height()
            rows = max(1, ed.document().firstBlock().layout().lineCount())
            ed.setGeometry(0, 0, int(w + 1), int(h + 4))                 # (laid out at its real width first)
            up = fit.baseline(ed)
            ink = (x0 + got["left"], x0 + max(got["width"] - got["tail"], got["left"] + 1)) if not over else \
                (ln["rect"][0] * zoom, max(ln["rect"][2], ln["_right"]) * zoom)
            x0 -= air
            fx = x0 - int(x0)
            ed.setGeometry(int(x0), int(round(ln["base"] * zoom - up)), int(w + 1 + fx), int(h + 4))
        finally:
            self._placing = False
        if ed.box_mode:
            if c.cover is not None:
                c.cover = None
                c.update()
        else:
            r = fitz.Rect(ln["rect"])
            # (31 Dec 2026: a centred line grows to both sides – its first letter was cut off where the picture of the page ended. So the
            #  picture grows along, a few letters at a time.)
            bit = 8 * float(ln["size"])
            r.x0 -= bit * math.ceil(max(0.0, r.x0 - ink[0] / zoom - 0.5) / bit)
            r.x1 += bit * math.ceil(max(0.0, ink[1] / zoom - r.x1 - 0.5) / bit)
            q = c.disp(it.box if it.box else ln["rect"])
            c.typed = None if got["same"] else QRectF(ink[0] - zoom, q.top(), ink[1] - ink[0] + 2 * zoom, q.height() + (rows - 1) * step)
            key = (it.scan, round(zoom, 4), rows, getattr(self.session, "version", 0), round(r.x0, 1), round(r.x1, 1))
            if c.cover is None or getattr(self, "_cover_key", None) != key:
                areas = [c.disp(fitz.Rect(r.x0 - 1, ln["top"] - 1, r.x1 + 1, ln["bottom"] + 1))]
                for n in range(1, rows):                              # (what runs on covers the lines below for now)
                    y = ln["_step"] * n
                    areas.append(c.disp(fitz.Rect(r.x0 - 1, ln["base"] - 0.95 * ln["size"] + y, ln["_right"],
                                                  ln["bottom"] + 1 + y)))
                pix, at = c.piece(areas)
                pics = fit.lifted(pix, at, ln, zoom, scan_edit.picture_zoom(self.session.doc[it.page], fitz.Rect(ln["rect"]))) \
                    if rows == 1 else None
                self._cover_page = (at, pics) if pics else None
                c.cover = self._cover_bare = (at, pics[0]) if pics else fit.bare_page(pix, at, areas)
                self._cover_key = key
                self._paint_inline()
                c.update()
            if own and self._cover_page is None:                          # (no picture to take the words from: all in the font)
                fit.fit_line(ed, ln, look, zoom, dpi, self._word_family, scale, same, bold)
                own = False
            if own:
                c.cover = fit.printed(ed, ln, got["parts"], zoom, *self._cover_page)
                c.update()
            elif c.cover is not self._cover_bare:
                c.cover = self._cover_bare
                c.update()

    def _paint_inline(self):
        """The typing box's look. Phase 97: only selected (not typing) it is see-through – the page itself shows,
        with its own line breaks and spacing, nothing drawn over it but the faint outline; typing, it covers the
        text with the words being typed (and spelling marks)."""
        look = getattr(self, "_inline_look", None)
        if look is None:
            return
        family, pt_size, fake_bold, fake_italic, apart = look
        self.inline.ink = self._color
        quiet = self.inline.box_mode
        spell = getattr(self.inline, "_udp_spell", None)
        if spell is not None and getattr(self.inline, "_spell_on", None) != (not quiet):
            # (Phase 100: remembered here – comparing the documents' Python wrappers wasn't reliable, so the
            #  checker was attached again and again, each time a "text change" that placed the box again: a loop)
            self.inline._spell_on = not quiet
            spell.setDocument(None if quiet else self.inline.document())
        # the app's style sheet sets a font for every widget, so the PDF's font goes in here too
        self.inline.setStyleSheet(
            f"QTextEdit {{ background: {'transparent' if quiet or self._covered() else self._page_colour()}; "
            f"color: {'rgba(0,0,0,0)' if quiet else self._color}; border: none; "
            f"padding: 0; font-family: \"{family}\"; font-size: {pt_size:.2f}pt; letter-spacing: {apart:.3f}px; "
            f"font-weight: {'bold' if fake_bold else 'normal'}; font-style: {'italic' if fake_italic else 'normal'}; "
            f"selection-background-color: transparent; selection-color: {'rgba(0,0,0,0)' if quiet else self._color}; }}")

    def _page_colour(self) -> str:
        """The paper colour around the text – the editor covers the old text with it while you type."""
        c = self.view.canvas
        if not c.pix or not c.selected:
            return "#ffffff"
        q = c.disp(c.selected).adjusted(1, 1, -1, -1).translated(-c.pix_at.x(), -c.pix_at.y())
        img = c.pix.toImage()
        cols = []                                   # the most common colour inside the box (text is thin)
        for i in range(1, 12):
            for j in range(1, 5):
                x, y = int(q.left() + q.width() * i / 12), int(q.top() + q.height() * j / 5)
                if 0 <= x < img.width() and 0 <= y < img.height():
                    cols.append(img.pixelColor(x, y).name())
        return max(set(cols), key=cols.count) if cols else "#ffffff"

    def _styled_changed(self):
        self._styled_dirty = True
        self.result.msg.setText("Style set – a click outside keeps it (Ctrl+Z undoes it).")

    def _drag_box(self, at):
        """Phase 97: a selected text box dragged by its text – the page's own drag takes over (the box's picture
        follows the pointer; dropped, it moves)."""
        c = self.view.canvas
        if c.selected is None or not c.movable:
            return
        self.inline.hide()
        c._drag = ("move", at, c.disp(c.selected))
        c._grab_ghost()
        c.grabMouse()
        c._grabbing = True

    def _page_drawn(self):
        """The page was drawn again. 31 Dec 2026 (the owner's recording): at another zoom the words being typed kept their size – tiny on a
        large page, huge over the lines beside them on a small one. The box gets its font for the new zoom, then its place."""
        zoom = self.view.zoom_factor()
        was, self._zoom_typed = getattr(self, "_zoom_typed", None), zoom
        if was is not None and abs(was - zoom) > 1e-6 and self.sel is not None and self.session and self.inline.isVisible():
            self._style_inline()
        else:
            self._place_inline()

    def _works_at(self):
        """Where on the canvas the user works: the caret while typing, else the middle of what is selected (None: nothing is)."""
        c, ed = self.view.canvas, self.inline
        if self.sel is None or c.selected is None:
            return None
        if ed.isVisible() and not ed.box_mode:
            return QPointF(ed.mapTo(c, ed.viewport().mapTo(ed, ed.caret().center().toPoint())))
        return c.sel_disp().center()

    def _place_inline(self):
        c = self.view.canvas
        it = self.sel
        show = self.session is not None and c.pix is not None and c.selected is not None and \
            isinstance(it, (pe.TextBlock, tuple))
        ln = self._scan_line() if show else None
        if ln is not None and ln.get("path"):
            self._place_curve(ln)
            return
        if c.cover is not None and (ln is None or self.inline.box_mode):
            c.cover = None
            c.update()
        if not show:
            self.inline.hide()
            return
        from . import inline_fit
        self.inline.band = None
        if ln is None:
            inline_fit.plain(self.inline)
        if ln is not None and not ln.get("path") and not self.session.doc[it.page].rotation:
            try:
                self._place_scan_line(ln)
                self._show_inline(it)
                return
            except Exception:  # noqa: BLE001 – (the plain box then)
                log.exception("typing box")
        q = c.disp(c.selected)
        self.inline.document().setDocumentMargin(0)
        fm = self.inline.fontMetrics()
        w = q.width()
        if self.inline.single:
            w = max(w, fm.horizontalAdvance(self.inline.toPlainText()) + 3)
        else:
            w = self._wrap_width(q)                   # Phase 109.5: its lines are the page's
        doc = self.inline.document()
        doc.setTextWidth(w)
        lines, blk = 0, doc.begin()
        while blk.isValid():                          # wrapped lines, not just the typed line breaks
            lines += max(1, blk.layout().lineCount())
            blk = blk.next()
        h = max(q.height(), fm.lineSpacing() * max(1, lines) + 2)
        a = self.t_align.currentData()
        x = q.left() + (q.width() - w) * {"center": 0.5, "right": 1.0}.get(a, 0.0)
        if not self.inline.single and a in (None, "left", "justify") and isinstance(it, pe.TextBlock) and \
                abs(w - q.width()) > 0.5:
            x = max(q.left(), c.disp(fitz.Rect(it.rect)).left())   # (Phase 109.5: where its lines start)
        top = q.top()
        if isinstance(it, pe.TextBlock) and not it.angle and not it.slant and it.baseline is not None and not it.scan and \
                not self.session.doc[it.page].rotation:
            # Phase 133A: the lines as far apart as on the page, the first one standing where it stands there
            from . import inline_fit as fit
            zoom = self.view.zoom_factor()
            self._placing = True
            try:
                fit.set_pitch(self.inline, self._pitch(it) * zoom if not self.inline.single and self._pitch(it) else None)
                doc.setTextWidth(w)
                air = fit.headroom(self.inline, 1.05 * self.t_size.value() * zoom)
                w, x = w + 2 * air, x - air
                doc.setTextWidth(w)
                h = max(h if self.inline.single else 0, q.height(), doc.size().height() + 2)
                self.inline.setGeometry(int(x), int(top), int(w + 1), int(h + 1))
                base = fitz.Point(it.rect[0], it.baseline) * c.to_disp
                top = min(q.top() + 0.6 * self.t_size.value() * zoom, max(q.top() - 0.8 * self.t_size.value() * zoom - air,
                                                                          base.y - fit.baseline(self.inline)))
            finally:
                self._placing = False
        self.inline.setGeometry(int(x), int(round(top)), int(w + 1), int(h + 1))
        self._show_inline(it)

    def _pitch(self, it) -> float:
        """The distance between a paragraph's lines on the page, in points (0: a single line)."""
        bases = [ln[1] for ln in it.lines]
        steps = sorted(b - a for a, b in zip(bases, bases[1:]) if b - a > 0.3 * it.size)
        size = self.t_size.value()
        if steps and abs(size - it.size) < 0.05:
            return steps[len(steps) // 2]
        return (it.line_height or 1.15) * size

    def _show_inline(self, it):
        if not self.inline.isVisible():
            # Phase 68: an existing text box starts selected (Delete / arrows act on the box); a new one types
            self._placing = True
            try:
                self.inline.set_box_mode(isinstance(it, pe.TextBlock))
                self._box_mode_changed(self.inline.box_mode)
            finally:
                self._placing = False
            self.inline.show()
            self.inline.setFocus()
            self.inline.moveCursor(QTextCursor.End)

    def _wrap_width(self, q) -> float:
        """Phase 109.5 (the owner's recording: the selected cell read "…the offices / mentioned on Note: 11" while
        the page shows "…the offices mentioned / on Note: 11"): the width the typing box wraps a paragraph at, so
        its lines are the page's. A paragraph keeping its look wraps where the page wraps it (its widest line –
        the same words then fall on the same lines); a new font, size or style is laid out in the whole box with
        the hair of room Apply gives it (pdf_edit.replace_text). The letters on screen are measured by Qt (with
        the screen's hinting) and differ a little from the PDF's own widths – the width is scaled by that
        difference, measured on the text itself."""
        it = self.sel
        w = float(q.width())
        if not isinstance(it, pe.TextBlock) or it.angle or it.slant or it.scan or not it.lines:
            return w
        zoom = self.view.zoom_factor()
        size = self.t_size.value()
        bold, italic = self.t_bold.isChecked(), self.t_italic.isChecked()
        look_same = (self.t_font.currentData() is None and abs(size - it.size) < 0.05 and bold == it.bold
                     and italic == it.italic)
        box = fitz.Rect(it.box)
        whole = box.width + max(1.5, 0.2 * size)
        key = (id(self.session.doc), getattr(self.session, "version", 0), it.page, it.font, self.t_font.currentData(),
               bold, italic)
        cached = getattr(self, "_wrap_font", None)
        if cached is not None and cached[0] == key:
            fobj = cached[1]                          # (measured on every key typed: the font is found once)
        else:
            try:
                ch = self._choice()
                fobj = ch.font(bold, italic) if ch else None
            except Exception:  # noqa: BLE001
                fobj = None
            self._wrap_font = (key, fobj)
        page_w = whole
        if look_same and len(it.lines) > 1:
            page_w = min(self._page_wrap(it, fobj, size), whole)
        k = 1.0
        text = self.inline.toPlainText() or it.text
        sample = max(text.split("\n"), key=len).strip()
        if sample and fobj is not None:
            try:
                from PySide6.QtGui import QFontMetricsF
                pdf_len = fobj.text_length(sample, fontsize=size) * zoom
                qf = QFont(self.inline.font())
                # (the page's own lines are compared as Qt draws them; a new look is written by MuPDF's layout,
                #  which kerns as Qt does – there only the letters' own widths are compared)
                qf.setKerning(look_same)
                qt_len = QFontMetricsF(qf).horizontalAdvance(sample)
                if pdf_len > 4 and qt_len > 4:
                    k = max(0.8, min(1.25, qt_len / pdf_len))
            except Exception:  # noqa: BLE001 – (a font that can't be measured: as it is)
                k = 1.0
        return max(8.0, page_w * zoom * k)

    @staticmethod
    def _page_wrap(it, fobj, size: float) -> float:
        """The width (points) a paragraph's lines on the page were wrapped at: wider than its widest line, narrower
        than any line plus the next word it didn't take – the middle of that range, so the small differences of the
        letters on screen don't move a word."""
        widest = max(x1 - x0 for x0, _b, x1, _s in it.lines) + 0.5
        if fobj is None or len(it.spans) != len(it.lines):
            return widest
        try:
            rows = [" ".join("".join(str(sp[0]) for sp in spans).split()) for spans in it.spans]
            lens = [fobj.text_length(r, fontsize=size) for r in rows]
            lo = max(lens)
            hi, pos, flat = None, 0, it.text
            for i, r in enumerate(rows[:-1]):
                j = flat.find(r.split()[-1] if r.split() else r, pos)
                if j < 0:
                    return widest
                pos = j + len(r.split()[-1] if r.split() else r)
                if flat[pos:pos + 1] == " " and rows[i + 1].split():       # (a line that wrapped by itself)
                    nxt = lens[i] + fobj.text_length(" " + rows[i + 1].split()[0], fontsize=size)
                    hi = nxt if hi is None else min(hi, nxt)
        except Exception:  # noqa: BLE001
            return widest
        if hi is None or hi <= lo:
            return max(widest, lo + 0.5)
        return (lo + hi) / 2

    def _inline_changed(self):
        if self._loading or getattr(self, "_placing", False):
            return                                   # (Phase 100: not while the box is being placed)
        t = self.inline.toPlainText()
        if self.t_text.toPlainText() != t:
            self._loading = True
            self.t_text.setPlainText(t)
            self._loading = False
        self._place_inline()
        self._info_timer.start()

    def _panel_changed(self):
        if self._loading:
            return
        t = self.t_text.toPlainText()
        if self.inline.toPlainText() != t:
            self._loading = True
            self.inline.setPlainText(t)
            self._loading = False
            self._style_inline()
        self._info_timer.start()

    def _look_changed(self, *_a):
        if not self._loading:
            self._style_inline()
            self._info_timer.start()

    def _cancel_text(self):
        """Esc: forget what was typed (Phase 109.5: and stop copying a look)."""
        if self._picking:
            self.stop_painting()
        self._loading = True
        orig = self.sel.text if isinstance(self.sel, pe.TextBlock) else ""
        self.t_text.setPlainText(orig)
        self.inline.setPlainText(orig)
        self._loading = False
        self._select(None, apply=False)

    # ------------------------------------------------------------- copy look (Phase 109.5: Word's way)
    @staticmethod
    def _quote(text: str, n: int = 30) -> str:
        t = " ".join((text or "").split())
        return t if len(t) <= n else t[:n - 1].rstrip() + "…"

    def _paint_toggled(self, on: bool):
        """The Copy look button: pressed – the look of the selected text is copied and every text clicked takes
        it; pressed again – stops."""
        if on:
            self.start_painting()
        else:
            self.stop_painting()

    def _set_paint_button(self, on: bool):
        self.t_match.blockSignals(True)
        try:
            self.t_match.setChecked(on)
        finally:
            self.t_match.blockSignals(False)

    @staticmethod
    def _brush_cursor():
        from PySide6.QtGui import QCursor
        pm = theme.icon("brush", theme.TEXT).pixmap(24, 24)
        return QCursor(pm, 3, 21) if not pm.isNull() else QCursor(Qt.PointingHandCursor)

    def start_painting(self) -> bool:
        """Word's format painter: the selected text's font, size, colour, bold and italic are copied; the pointer
        becomes a brush and every text clicked takes that look at once (one Ctrl+Z step each) – until Esc or
        Copy look again. The look also stays for Ctrl+Shift+V (Paste look)."""
        src = self.sel
        if not self.session or not isinstance(src, pe.TextBlock):
            self._set_paint_button(False)
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("Select the text whose look you want first – then press Copy look.")
            return False
        if self._pending():                          # (its own typed change is kept first; the look is copied then)
            centre = fitz.Rect(src.rect).tl + (fitz.Rect(src.rect).br - fitz.Rect(src.rect).tl) * 0.5
            if not self._apply_text():
                self._set_paint_button(False)
                return False
            again = self._remember(self._pick(centre.x, centre.y))
            if not isinstance(again, pe.TextBlock):
                self._set_paint_button(False)
                return False
            self._select(again, apply=False)
            src = again
        self._picking = True
        self._paint_src = src
        self._paint_doc = self.session.doc
        self._look_clip = src                        # (Ctrl+Shift+V pastes the same look later)
        self._look_doc = self.session.doc
        self._set_paint_button(True)
        c = self.view.canvas
        c.idle_cursor = self._brush_cursor()
        c.movable = False                            # (a click on the selected text paints – it doesn't drag it)
        c.setCursor(c.idle_cursor)
        note = f"Copying the look of “{self._quote(src.text)}” – click the text to give it to. Esc stops."
        self.t_paint_note.setText(note)
        self.t_paint_note.show()
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(f"Look copied from “{self._quote(src.text)}” – click the text to give it to. "
                                "Esc stops.")
        return True

    def stop_painting(self, say: bool = True):
        was = self._picking
        self._picking = False
        self._paint_src = None
        self._set_paint_button(False)
        self.t_paint_note.hide()
        c = self.view.canvas
        c.idle_cursor = None
        it = self.sel
        c.movable = isinstance(it, (pe.TextBlock, tuple)) or (po.is_object(it) and not _backdrop_item(it))
        c.setCursor(Qt.ArrowCursor if self.modes.checkedId() in (0, -1) else Qt.CrossCursor)
        if was and say:
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("Copy look stopped.")

    def _paint(self, hit, x: float, y: float):
        """A click while copying a look: the clicked text takes it at once – its words, box and place stay."""
        src = self._paint_src
        if not isinstance(hit, pe.TextBlock):
            self.result.msg.setText("That's not text – click text to give it the look (Esc stops).")
            return
        if hit.page == src.page and fitz.Rect(hit.rect) == fitz.Rect(src.rect):
            self.result.msg.setText("That is the text the look comes from – click other text (Esc stops).")
            return
        if self._pending() and self.sel is not None and self._key(self.sel) != self._key(hit):
            if not self._apply_text():
                return
            hit = self._remember(self._pick(x, y))
            if not isinstance(hit, pe.TextBlock):
                return
        self._select(hit, apply=False)
        self._copy_look(src, self._paint_doc)
        if not self._apply_text():
            return                                   # (refused: said in the message bar; the look stays copied)
        again = self._remember(self._pick(x, y))     # the text stays selected – the panel and the button stay
        if isinstance(again, pe.TextBlock):
            self._select(again, apply=False)
        self.view.canvas.movable = False
        self.result.msg.setText(f"Look given to “{self._quote(hit.text)}” – Ctrl+Z undoes it. Click more text, or "
                                "Esc to stop.")

    def _copy_look(self, src, doc=None):
        """Put `src`'s look in the panel. `doc` = the PDF it was copied in (Phase 109.4: a look copied in one PDF and
        pasted in another one crashed – its page number was looked up in the other PDF: "page 2 not in
        document"; that PDF's own fonts aren't in this one, so its look comes from the fonts on this PC)."""
        if not isinstance(src, pe.TextBlock):
            self.result.msg.setText("That's not text – nothing copied.")
            return
        here = doc is None or doc is self.session.doc
        text = self.t_text.toPlainText() or src.text
        ch = None
        if here:
            try:
                ch = pe.font_for(self.session.doc, src, text, src.bold, src.italic)
            except Exception:  # noqa: BLE001 – (its page deleted since)
                ch = None
        if ch is None:
            ch = pe.match_font(src.font, src.bold, src.italic, src.serif, src.mono)
        idx = self.t_font.findData(ch.name) if not ch.buffer else -1
        if idx < 0 and here:                            # its font isn't on this PC: use the PDF's own copy
            try:
                fonts = pe.pdf_fonts(self.session.doc, src.page)
            except Exception:  # noqa: BLE001
                fonts = []
            xref = next((x for x, n in fonts if pe._norm(n) == pe._norm(src.font)), None)
            idx = self.t_font.findData(f"pdf:{xref}") if xref else -1
        if idx >= 0:
            self.t_font.setCurrentIndex(idx)
        self.t_size.setValue(src.size)
        self._set_color(src.color)
        self.t_bold.setChecked(src.bold)
        self.t_italic.setChecked(src.italic)
        self._style_inline()
        self._font_info()                                # (the note names the PDF's own font and what is used)
        self.result.msg.setText(f"Look copied from “{src.text[:40]}”: {ch.name}, {src.size:g} pt.")

    def copy_look(self) -> None:
        """Ctrl+Shift+C – as the Copy look button (Phase 109.5: Word's format painter; pressed again it stops).
        The look is also kept for Ctrl+Shift+V (Paste look, also on several Shift-clicked boxes – Phase 109.4)."""
        if self._picking:
            self.stop_painting()
            return
        if not self.session or not isinstance(self.sel, pe.TextBlock):
            self.result.msg.setText("Select text first – then Ctrl+Shift+C copies its look.")
            return
        self.start_painting()

    def paste_look(self) -> None:
        """Ctrl+Shift+V: the copied look given to the selected text at once – its words, box and place stay."""
        src = self._look_clip
        if not self.session or src is None:
            self.result.msg.setText("Copy a look first: select text and press Ctrl+Shift+C.")
            return
        doc = getattr(self, "_look_doc", None)
        targets = [i for i in (self.multi or []) if isinstance(i, pe.TextBlock)]
        if len(targets) > 1:
            # Phase 109.4: several text boxes selected (Shift + click) – the look goes to each of them, like Word's
            # format painter on a few paragraphs; their words, boxes and places stay
            done = 0
            for blk in targets:
                self._select(blk, apply=False)
                self._copy_look(src, doc)
                if self._apply_text():
                    done += 1
            self._select(None, apply=False)
            self.result.msg.setText(f"Look pasted on {done} of {len(targets)} text boxes from “{src.text[:30]}” – "
                                    f"press Save to keep it (Ctrl+Z undoes them one at a time).")
            return
        if not isinstance(self.sel, pe.TextBlock):
            self.result.msg.setText("Select the text to give this look to, then press Ctrl+Shift+V.")
            return
        self._copy_look(src, doc)
        if self._apply_text():
            self.result.msg.setText(f"Look pasted from “{src.text[:30]}” – press Save to keep it (Ctrl+Z undoes it).")

    def _set_color(self, c):
        self._color = c
        self.t_color.setText(c)
        self.t_color.setIcon(colour_swatch(c))       # (Phase 100: a small square of the colour – the thick
        self.t_color.setIconSize(QSize(16, 16))       #  left border it was drawn with showed as a black blob)
        if not self._loading:
            self._style_inline()

    def _pick_color(self):
        c = QColorDialog.getColor(QColor(self._color), self, "Text colour")
        if c.isValid():
            self._set_color(c.name())

    def _clicked(self, x, y):
        self._click_at = (x, y)
        if not self.session:
            return
        if self.view.canvas.mods & Qt.AltModifier and not self.view.canvas.mods & Qt.ControlModifier:
            under = self._stack_at(x, y)             # Phase 97: Alt + click – the next thing down at this spot
            if under:
                keys = [self._key(i) for i in under]
                cur = self._key(self.sel) if self.sel is not None and not isinstance(self.sel, tuple) else None
                nxt = under[(keys.index(cur) + 1) % len(under)] if cur in keys else under[0]
                if self._pending():
                    self._apply_text()
                self._select(self._remember(nxt), apply=False)
                self.result.msg.setText(f"{po.label(nxt)} – Alt + click again for the one under it "
                                        f"({len(under)} here).")
                return
        hit = self._remember(self._pick(x, y))
        if self._picking:
            self._paint(hit, x, y)                    # Phase 109.5: copying a look – the clicked text takes it
            return
        if self.view.canvas.mods & (Qt.ShiftModifier | Qt.ControlModifier) and hit is not None:
            # Phase 68: Shift / Ctrl + click adds to the selection (or takes it out again)
            if self._pending():
                self._apply_text()
                hit = self._remember(self._pick(x, y))
            if self._backdrop(hit):
                return                               # (Phase 133A: empty paper – the page itself never joins)
            have = self.multi or ([self.sel] if self.sel is not None and not isinstance(self.sel, tuple) else [])
            keys = [self._key(i) for i in have]
            these = self._group_of(hit) or (self._whole_things([hit]) if have else [hit])       # (Phase 133A: a group as one)
            mine = [self._key(i) for i in these]
            if all(k_ in keys for k_ in mine):
                have = [i for i in have if self._key(i) not in mine]
            else:
                have = have + [i for i in these if self._key(i) not in keys]
            if len(have) == 1:
                self._select(have[0], apply=False)
            elif have:
                self._select_many(have)
            else:
                self._select(None, apply=False)
            return
        if isinstance(hit, pe.TextBlock) and isinstance(self.sel, pe.TextBlock) and \
                fitz.Rect(hit.rect) == fitz.Rect(self.sel.rect):
            return                                   # the same text again: keep typing
        if self._pending():
            if not self._apply_text():               # finish the text being edited, then pick the new one
                return                               # (it failed: keep it, so nothing typed is lost)
            hit = self._remember(self._pick(x, y))
        if self._backdrop(hit):
            hit = None                               # Phase 73: the scan's paper / the page's background = empty
        self._look_inside(hit)
        late = hit is None and po.searching(self.session.doc, self.view.pno)      # Phase 140: perhaps a stamp not found yet
        members = self._group_of(hit)
        if members:                                  # Phase 96: a thing in a group – the whole group is selected
            self._select_many(members)
            return
        self._select(hit, apply=False)
        if isinstance(hit, po.TableItem) and not self.view.canvas.mods & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier) \
                and QApplication.mouseButtons() != Qt.RightButton and not self._menu_opening:
            self._table_touched(x, y)                # Phase 143: a click on a cell opens it
        if late:
            self._late_click = (x, y)

    # ------------------------------------------------------------------ Phase 96: groups
    # Phase 133A: each step of a group's way over the page is kept (the newest first): after Undo its things lie at an older
    # place again, and the group is still one.
    GROUP_STEPS = 60

    @staticmethod
    def _same_place(a, b) -> bool:
        a, b = fitz.Rect(a), fitz.Rect(b)
        return (a & b).get_area() > 0.6 * max(a.get_area() or 1, b.get_area() or 1) or \
            all(abs(u - v) < 3 for u, v in zip(a, b))              # (a thin line: a pixel more is half of it)

    def _page_area(self) -> float:
        return abs(self.session.doc[self.view.pno].rect.get_area()) or 1.0

    def _pool(self) -> list:
        doc, pno = self.session.doc, self.view.pno
        return [self._remember(b) for b in pe.text_blocks(doc, pno) if not b.curve] + \
            [o for o in self._page_objects() if not _backdrop_item(o)]         # (30 Dec: nothing waits for the search)

    def _place(self, it) -> fitz.Rect:
        return fitz.Rect(it.box if isinstance(it, pe.TextBlock) else it.rect)

    def _find_at(self, pool: list, places) -> list:
        """The things of `pool` at these places, each once: the best fit for each."""
        found = []
        for r in places:
            r = fitz.Rect(r)
            fits = [o for o in pool if not any(o is f for f in found) and self._same_place(self._place(o), r)]
            if not fits:                                            # (copied words of one line can be one text box now)
                fits = [o for o in pool if isinstance(o, pe.TextBlock) and not any(o is f for f in found) and
                        (self._place(o) & r).get_area() > 0.6 * (r.get_area() or 1)]
            if fits:
                found.append(min(fits, key=lambda o: sum(abs(u - v) for u, v in zip(self._place(o), r))))
        return found

    def _whole_things(self, items) -> list:
        """The text on a stamp or seal moves with it: in a selection of several things it is the stamp."""
        out, keys = [], set()
        for i in items:
            b = i.block if isinstance(i, po.CurveText) else i
            if isinstance(b, pe.TextBlock) and b.curve:
                on = [o for o in self._page_objects()
                      if isinstance(o, (po.ScanPicture, pe.ImageItem)) and not po.is_part(o) and not self._backdrop(o) and
                      (fitz.Rect(o.rect) + (-2, -2, 2, 2)).contains(fitz.Rect(b.rect))]
                if not on:
                    continue
                b = min(on, key=lambda o: fitz.Rect(o.rect).get_area())
            if self._key(b) not in keys:
                keys.add(self._key(b))
                out.append(b)
        return out or list(items)

    def _with_groups(self, items) -> list:
        """These things, and the rest of every group one of them is in."""
        out, keys = [], set()
        for i in items:
            for m in self._group_of(i) or [i]:
                if self._key(m) not in keys:
                    keys.add(self._key(m))
                    out.append(m)
        return out

    def _group_of(self, item) -> list:
        """The things of the group `item` belongs to, as they are on the page now ([] when it is in none)."""
        return self._group_at(item)[1]

    def _group_at(self, item) -> tuple:
        """(the number of the group, its things on the page now) – (0, []): in none."""
        if item is None or not self.session or isinstance(item, tuple):
            return 0, []
        groups = self.groups.get(self.view.pno, [])
        if not groups:
            return self._tree_group(item)
        here = self._place(item)
        pool, some = None, (0, [])
        for g in groups:
            if any(self._same_place(r, here) for r in g):
                pool = self._pool() if pool is None else pool
                found = self._find_at(pool, g)
                if not any(self._key(f) == self._key(item) for f in found):
                    continue                                        # (something else lies there now)
                if len(found) == len(g):
                    return g.nr, found
                if len(found) > len(some[1]) and not any(          # (31 Dec 2026: the group is whole elsewhere – a copy put down
                        o.nr == g.nr and o is not g and             #  where the group once lay is no part of it)
                        len(self._find_at(pool, o)) == len(o) for o in groups):
                    some = g.nr, found                              # (one of them was deleted)
        return some if len(some[1]) > 1 else self._tree_group(item)

    # ---- 31 Dec 2026: the groups of the tree (page_tree). One click takes the whole group, a double-click goes inside.
    _inside: tuple = ()             # the group whose parts are picked one by one (its path)

    def _stays(self, it) -> bool:
        """A thing that is locked or hidden: it isn't taken along with its group."""
        return bool(getattr(it, "hidden", False)) or ptree.can(it) and ptree.locked(self.session.doc, it)

    def _tree_group(self, item) -> tuple:
        """(the path of the group a click on `item` means, all that is in it) – seen from the group one is inside of."""
        if not ptree.can(item) or self._backdrop(item):
            return 0, []
        doc, known = self.session.doc, ptree.notes(self.session.doc, item.page)
        path, n = ptree.path_of(doc, item, known), 0
        while n < min(len(path), len(self._inside)) and path[n] == self._inside[n]:
            n += 1
        if n >= len(path):
            return 0, []
        path = path[:n + 1]
        found = [o for o in self._page_objects() if ptree.can(o) and not self._backdrop(o) and
                 ptree.path_of(doc, o, known)[:n + 1] == path and not self._stays(o)]
        return (path, found) if len(found) > 1 and any(self._key(o) == self._key(item) for o in found) else (0, [])

    def _go_inside(self, item) -> None:
        """The part itself is picked, whatever group it lies in."""
        self._inside = ptree.path_of(self.session.doc, item) if ptree.can(item) else ()

    def _look_inside(self, item) -> None:
        """A click on another thing: one stays inside as far as it is in the same group."""
        if self._inside:
            path, n = ptree.path_of(self.session.doc, item) if item is not None and ptree.can(item) else (), 0
            while n < min(len(path), len(self._inside)) and path[n] == self._inside[n]:
                n += 1
            self._inside = self._inside[:n]

    def _step_out(self) -> bool:
        """Esc: from a part to the group it is in, from there to the next one – at last nothing is selected."""
        one = self.sel if po.is_object(self.sel) else self.multi[0] if self.multi else None
        if not self.session or one is None:
            return False
        if not self._inside and not self.multi and ptree.can(one):         # (picked by its row)
            self._inside = ptree.path_of(self.session.doc, one)
        while self._inside and one is not None:
            self._inside = self._inside[:-1]
            found = self._tree_group(one)[1]
            if len(found) > max(1, len(self.multi)):
                self._select_many(found)
                return True
        self._inside = ()
        return False

    def _tree_paths(self, items) -> set:
        """The groups of the tree that are selected as a whole (or that a selected part lies in)."""
        out = set()
        for i in items:
            p = self._tree_group(i)[0]
            if p:
                out.add(p)
            elif ptree.can(i) and ptree.path_of(self.session.doc, i):
                out.add(ptree.path_of(self.session.doc, i))
        return out

    def _group(self, *_a, said: bool = True):
        self._finish_drop()
        items = self.multi
        if len(items) < 2:
            return
        if said and self._tree_can(items):
            self._group_in_tree(items)
            return
        if said:                                                    # (a copy just put down is in none)
            self._ungroup(said=False)                               # (a thing is in one group only)
        self._group_nr = getattr(self, "_group_nr", 0) + 1
        self.groups.setdefault(self.view.pno, []).insert(0, _Group(self._group_nr, [self._place(i) for i in items]))
        self._select_many(items)
        if said:
            self.result.msg.setStyleSheet("")
            self.result.msg.setText(f"Grouped {len(items)} things – a click on one selects them all.")

    def _tree_can(self, items) -> bool:
        """Parts of a scan (still in it, or lifted): their group is kept in the PDF."""
        return all(ptree.can(i) for i in items) and any(po._exact(i) or getattr(i, "part", "") for i in items)

    def _group_in_tree(self, items) -> None:
        doc = self.session.doc
        known = ptree.notes(doc, self.view.pno)
        paths = [ptree.path_of(doc, i, known) for i in items]
        up = []                                              # (the group that holds all of them: the new one lies in it)
        for names in zip(*paths):
            if len(set(names)) > 1:
                break
            up.append(names[0])
        up = tuple(up)
        whole = self._tree_paths(items)
        taken = {ptree.path_of(doc, o, known)[:len(up) + 1] for o in self._page_objects() + ptree.hidden(doc, self.view.pno)
                 if ptree.can(o)}
        name, n = "Group", 1
        while (*up, name) in taken:
            n += 1
            name = f"Group {n}"
        new = (*up, name)

        def go():
            for i, p in zip(items, paths):                   # (a group that is taken whole stays one inside the new one)
                keep = next((p[len(up):] for w in whole if p[:len(w)] == w and len(w) > len(up)), ())
                ptree.put_in(doc, [i], (*new, *keep))
        self._inside = up
        if self._tree_change(go, f"Grouped {len(items)} things"):
            self.result.msg.setText(f"Grouped {len(items)} things – a click on one selects them all.")

    def _ungroup(self, *_a, said: bool = True):
        self._finish_drop()
        paths = self._tree_paths(self.multi) if said else set()
        if paths and not any(isinstance(self._group_at(i)[0], int) and self._group_at(i)[0] for i in self.multi):
            doc = self.session.doc
            known = ptree.notes(doc, self.view.pno)
            jobs = []
            for o in self._page_objects() + ptree.hidden(doc, self.view.pno):
                p = ptree.path_of(doc, o, known) if ptree.can(o) else ()
                w = next((w for w in paths if p[:len(w)] == w), None)
                if w:
                    jobs.append((o, w[:-1] + p[len(w):]))

            def go():
                for o, p in jobs:
                    ptree.put_in(doc, [o], p)
            self._tree_change(go, "Ungrouped")
            return
        hit = {self._group_at(i)[0] for i in self.multi}
        self.groups[self.view.pno] = [g for g in self.groups.get(self.view.pno, []) if g.nr not in hit]
        if said:
            self._select_many(list(self.multi))
            self.result.msg.setStyleSheet("")
            self.result.msg.setText("Ungrouped.")

    def _in_group(self) -> bool:
        return any(self._group_of(i) for i in self.multi)

    def _is_group(self) -> bool:
        """What is selected is exactly one group."""
        if len(self.multi) < 2:
            return False
        return {self._key(i) for i in self._group_of(self.multi[0])} == {self._key(i) for i in self.multi}

    def _groups_follow(self, moved: list) -> None:
        """Things were moved (from, to): their groups are where they are now – and still where they were, for Undo."""
        page = self.groups.get(self.view.pno, [])
        seen, new = set(), []
        for g in page:
            if g.nr in seen or not any(self._same_place(r, a) for r in g for a, _b in moved):
                continue
            seen.add(g.nr)
            new.append(_Group(g.nr, [next((fitz.Rect(b) for a, b in moved if self._same_place(r, a)), r) for r in g]))
        self.groups[self.view.pno] = (new + page)[:self.GROUP_STEPS]

    def _tapped(self, x: float, y: float) -> None:
        """A click, no drag, inside several selected things: the one there on its own; on a group nothing changes; on empty
        paper nothing is selected any more."""
        hit = self._remember(self._pick(x, y))
        if self._backdrop(hit):
            hit = None
        if hit is not None and self._is_group() and any(self._key(i) == self._key(hit) for i in self._whole_things([hit])
                                                        + self.multi):
            return
        self._click_at = (x, y)
        self._look_inside(hit)
        members = self._group_of(hit)
        if members:
            self._select_many(members)
        else:
            self._select(hit, apply=False)

    def _one_of_them(self) -> bool:
        """A double-click on one of several selected things (a group): that one is selected on its own."""
        at = self.view.canvas.pressed
        if not self.multi or at is None:
            return False
        hit = self._remember(self._pick(at.x, at.y))
        if hit is None or self._backdrop(hit):
            return False
        self._click_at = (at.x, at.y)
        self._go_inside(hit)
        self._select(hit, apply=False)
        return True

    def _type_here(self):
        """Phase 128: a double-click on a text – typing in it, whichever widget the second click reached. Phase 129: on
        a scan that wasn't read yet, the page is read first and the line under the pointer opens."""
        if self._unread_scan():
            self._read_scan(None, then=self._click_at)
            return
        if self._unread_picture():                    # Phase 143: a screenshot – the word under the pointer opens
            self._edit_in_picture(self.sel, then=self._click_at)
            return
        if isinstance(self.sel, pe.ImageItem) and self._click_at is not None and self.modes.checkedId() == 0 and \
                not self._cropping and not self._picking:
            near = self._line_near(*self._click_at)   # (… or the one beside it: the empty part of a cell)
            if near != tuple(self._click_at):
                self._clicked(*near)
        self._one_of_them()
        if self._open_curve():
            return
        if self.session and not self._cropping and not self._picking and self.modes.checkedId() == 0 and \
                isinstance(self.sel, pe.TextBlock) and self.inline.isVisible():
            self.inline.set_box_mode(False)
            self.inline.setFocus()
            self._mark_word(self._click_at)

    def _mark_word(self, at) -> None:
        """31 Dec 2026: the word that was double-clicked is marked, as in Word – also when the second click reached the page, not the box
        (then the caret stood at the end of the line, and what was typed went there)."""
        if at is None:
            return
        c, port = self.view.canvas, self.inline.viewport()
        q = port.mapFrom(c, c.disp(fitz.Rect(at[0], at[1], at[0] + 0.1, at[1] + 0.1)).topLeft().toPoint())
        if port.rect().contains(q):
            cur = self.inline.cursorForPosition(q)
            cur.select(QTextCursor.WordUnderCursor)
            self.inline.setTextCursor(cur)

    def _clicked_again(self, x: float, y: float) -> None:
        self._click_at = (x, y)
        if self.multi or self._unread_picture():
            self._type_here()
            return
        self._open_curve()

    def _open_curve(self) -> bool:
        """Phase 133A: a double-click on the letters of a stamp, a seal or a ribbon opens that text (one click takes the
        whole stamp). Its new words are typed in the panel and seen on the curve while you type."""
        if not self.session or self._cropping or self._picking or self.modes.checkedId() != 0 or self._click_at is None:
            return False
        if isinstance(self.sel, pe.TextBlock) and not self.sel.curve:
            return False
        b = pe.hit_curve(self.session.doc, self.view.pno, *self._click_at)
        if b is None:
            return False
        if not (isinstance(self.sel, pe.TextBlock) and self.sel.scan == b.scan):
            self._select(b, apply=False)
        self.t_text.setFocus()
        self.t_text.selectAll()
        return True

    def _curve_line(self) -> dict | None:
        """The record of the curved text that is selected."""
        it = self.sel
        if not isinstance(it, pe.TextBlock) or not it.curve:
            return None
        ln = self._scan_line()
        return ln if ln is not None and ln.get("path") else None

    def _place_curve(self, ln: dict) -> None:
        """What you type, seen on its curve: the page without the old letters, the new ones bent along the line."""
        from .. import scan_curve
        from . import inline_fit as fit
        c, it = self.view.canvas, self.sel
        self.inline.hide()
        text = " ".join(self.t_text.toPlainText().split())
        bold = None if self.t_bold.isChecked() == it.bold else self.t_bold.isChecked()
        fam = self.t_font.currentData()
        same = fam is None and bold is None and abs(self.t_size.value() - it.size) < 0.051 and \
            self._color.lower() == it.color.lower()
        if same and text == it.text or self.session.doc[it.page].rotation:
            if c.cover is not None:
                c.cover = None
                c.update()
            return
        zoom = self.view.zoom_factor()
        key = ("curve", it.scan, round(zoom, 4), id(c.pix))
        if getattr(self, "_bare_key", None) != key or self._bare is None:
            self._bare = fit.without_line(c.pix, c.pix_at, scan_curve.band(ln, 0.12 * ln["size"]) * zoom)
            self._bare_key = key
        if self._bare is None:
            return
        at, bare = self._bare
        pic = QPixmap(bare)
        shape = ln
        if fam and not str(fam).startswith("pdf:"):
            flat = dict(ln["flat"])
            look = dict(flat.get("look") or {})
            look.update({"l": [fam, flat["size"], 1.0, 1.0]})
            for k in ("b", "d"):
                look.setdefault(k, [1.1 * flat["size"], 1.0, 1.0])
            shape = dict(ln, flat=dict(flat, look=look))
        path = fit.bent(shape, text, zoom, self._word_family, self.t_size.value() / max(1.0, it.size), same, bold)
        p = QPainter(pic)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(-at)
        p.fillPath(path, QColor(self._color))
        p.end()
        c.cover = (at, pic)
        c.update()

    def _unread_scan(self) -> bool:
        from .. import scan_edit
        if not self.session or self._cropping or self._picking or self._scan_busy or self.organising or \
                self.modes.checkedId() != 0 or self._click_at is None or \
                self.multi or not (self.sel is None or self._backdrop(self.sel)):
            return False
        try:
            return not scan_edit.has_lines(self.session.doc, self.view.pno) and \
                scan_edit.is_scanned_page(self.session.doc, self.view.pno)
        except Exception:  # noqa: BLE001
            return False

    def _clicked_outside(self):
        if self.session and not self._cropping and (self.sel is not None or self.multi):
            self._select(None)

    def _backdrop(self, item) -> bool:
        """Phase 73: the whole scanned picture, or the page's background fill – what a click on "empty" paper
        hits. A click there clears the selection; they are picked from On this page, the right-click menu or
        Ctrl+A instead."""
        if isinstance(item, po.ScanPaper):
            return True
        if isinstance(item, po.ShapeItem):
            return item.kind == "background"
        if isinstance(item, pe.ImageItem) and self.session:
            base = po.scan_base(self.session.doc, self.view.pno)
            return base is not None and item.xref == base[0].get("xref") and item.inline < 0 and \
                fitz.Rect(item.rect) == fitz.Rect(base[0]["bbox"])
        return False

    def _drawn(self, r):
        if not self.session:
            return
        if self._cropping:
            self._crop_to(r)
            return
        mode = self.modes.checkedId()
        if mode == 3:                                # Phase 68: Erase area
            self._erase(r)
            return
        if mode == 1:
            self._select(("new", r, self.view.pno))
        elif mode == 2:
            p, _ = QFileDialog.getOpenFileName(self, "Picture to add", last_folder(),
                                               "Pictures (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff)")
            if p:
                remember_folder(p)
                self._add_picture(p, fitz.Rect(r), self.view.pno)

    def drop_pictures(self, files: list[str], at=None) -> None:
        """30 Dec 2026: pictures dropped on the open PDF go on its page, just there (`at`: a point of the canvas; None: the middle
        of what is shown) – they fit the page, the last one is selected with its handles. Each is one Undo."""
        c, v = self.view.canvas, self.view
        if at is None or not c.rect().contains(at):
            at = c.mapFrom(v.area.viewport(), v.area.viewport().rect().center())
        page = self.session.doc[v.pno]
        full = fitz.Rect(page.rect) * page.derotation_matrix             # (the page as its own coordinates have it)
        full.normalize()
        p = fitz.Point(at.x(), at.y()) * c.from_disp
        side = 0.4 * min(full.width, full.height)
        for i, f in enumerate(files):
            x, y = p.x + 18 * i, p.y + 18 * i
            x = min(max(x, full.x0 + side / 2), full.x1 - side / 2)
            y = min(max(y, full.y0 + side / 2), full.y1 - side / 2)
            self._add_picture(f, fitz.Rect(x - side / 2, y - side / 2, x + side / 2, y + side / 2), v.pno)

    def _add_picture(self, path: str, r, pno: int):
        """Phase 94 (the owner: "no sign it is loading, it takes a long time and the app freezes"): the picture is
        read and made ready in the background with a busy line; only the last step – a fraction of a second –
        touches the page. Its own pixels go in, so a small box still holds the picture at full quality."""
        from .bridge import run_in_thread
        session = self.session
        self.result.busy(f"Placing {os.path.basename(path)}…")
        self.view.canvas.setCursor(Qt.BusyCursor)

        def ok(pic):
            self.view.canvas.setCursor(Qt.CrossCursor if self.modes.checkedId() == 2 else Qt.ArrowCursor)
            if self.session is not session or session is None:
                self.result.clear()
                return
            session.checkpoint()
            try:
                where = pe.place_picture(session.doc, pno, r, pic)
            except Exception as e:  # noqa: BLE001
                session.rollback()
                self.result.fail(f"Couldn't add the picture: {e}")
                return
            if self.view.pno != pno:
                self.view.go(pno)
            self._after_change()
            self._mode(0)
            hit = next((i for i in pe.images(session.doc, pno)
                        if all(abs(a - b) < 1 for a, b in zip(i.rect, where))), None)
            if hit is not None:
                self._select(hit, apply=False)
            self.result.done(f"Picture added at full quality ({pic.width} × {pic.height} pixels) – press Save to "
                             "keep it.")

        def bad(msg):
            self.view.canvas.setCursor(Qt.CrossCursor if self.modes.checkedId() == 2 else Qt.ArrowCursor)
            self.result.fail(f"Couldn't add the picture: {msg}")

        def read():
            from .. import vtake
            drawing = os.path.splitext(path)[1].lower() == ".svg"        # (30 Dec 2026: a logo as SVG – drawn large, see-through)
            return pe.prepare_picture(vtake.pictures(path)[0] if drawing else path)
        run_in_thread(read, ok, bad)

    def _after_change(self, select=None):
        self.view.refresh()
        inside = self._inside                                # (31 Dec 2026: after a change one is still inside the same group)
        self._select(select, apply=False)
        self._inside = inside
        self._update_buttons()
        self.result.msg.setStyleSheet("")
        self.result.msg.setText("Changed – press Save to keep it.")
        if getattr(self, "undo_now_b", None) is not None:      # (Phase 100: the Undo button belongs to the
            self.undo_now_b.hide()                             #  message it stood beside)
            self.result.beside(False)

    # ------------------------------------------------------------- text actions
    def _apply_text(self, frame=None) -> bool:
        if self._cell is not None:                   # (Phase 143: a table's cell)
            return self._leave_cell()
        if self._applying or not self.session or self.sel is None or po.is_object(self.sel):
            return False
        self._applying = True
        try:
            return self._apply_text_now(frame)
        finally:
            self._applying = False
            QTimer.singleShot(0, self._keys_to_page)

    def _keys_to_page(self) -> None:
        """31 Dec 2026: after a click on Apply its button is gone and nothing had the keyboard: Ctrl+0, Ctrl+Z or PageDown did nothing."""
        if not shiboken6.isValid(self) or not self.isVisible():
            return
        w = QApplication.focusWidget()
        if (w is None or w is self.window() or not w.isVisible() or self.props.isAncestorOf(w)) and self.sel is None:
            self.view.canvas.setFocus(Qt.OtherFocusReason)

    def _apply_text_now(self, frame=None) -> bool:
        fam = self.t_font.currentData()
        text = self.t_text.toPlainText()
        old = self.sel
        pno = old.page if isinstance(old, pe.TextBlock) else old[2]   # (the view may already show another page)
        around = pe.items_around(self.session.doc, pno, old.rect if isinstance(old, pe.TextBlock) else
                                 (frame or old[1]))                  # (Phase 103: what's near, for the hint)
        try:
            self.session.checkpoint()
            if isinstance(old, tuple):
                if not text.strip():
                    self.session.rollback()
                    self._select(None, apply=False)
                    return True
                styled = None
                if self._styled_dirty and self.inline.toPlainText() == text:
                    self.inline.base_bold = self.t_bold.isChecked()
                    self.inline.base_italic = self.t_italic.isChecked()
                    styled = self.inline.runs()
                r = pe.add_text(self.session.doc, pno, tuple(frame or old[1]), text,
                                family=fam or "Arial", size=self.t_size.value(), color=self._color,
                                bold=self.t_bold.isChecked(), italic=self.t_italic.isChecked(),
                                align=self.t_align.currentData(), styled=styled)
                self._styled_dirty = False
            else:
                styled = None
                if self._styled_dirty and self.inline.toPlainText() == text:
                    self.inline.base_bold = self.t_bold.isChecked()
                    self.inline.base_italic = self.t_italic.isChecked()
                    styled = self.inline.runs()
                r = pe.replace_text(self.session.doc, old, text, family=fam,
                                    size=self.t_size.value(), color=self._color, bold=self.t_bold.isChecked(),
                                    italic=self.t_italic.isChecked(), align=self.t_align.currentData(),
                                    frame=frame, styled=styled)
                self._styled_dirty = False
        except Exception as e:  # noqa: BLE001
            self.session.rollback()                  # nothing half-done stays behind, and no stray redo step
            self._quiet = True                       # your typed text stays, so you can shorten it and retry
            try:
                self.view.set_doc(self.session.doc, self.view.pno)
            finally:
                self._quiet = False
            self._update_buttons()
            self.result.fail(str(e))
            return False
        self.modes.button(0).setChecked(True)
        self.view.canvas.mode = "click"
        if isinstance(old, pe.TextBlock) and old.scan:      # the recognised line keeps its own record
            from .. import scan_edit
            self._after_change(None)
            self.result.msg.setText(
                "Changed – press Save to keep it. Click the line again to keep editing." +
                (" The text is a little smaller, so it stays in its cell." if scan_edit.last_fit < 0.99 else "") +
                (" ⚠ This picture can't be changed in place, so the old words are only covered – use Redact for "
                 "anything confidential." if scan_edit.last_route == "covered" else ""))
            return True
        new = None
        r = fitz.Rect(r)
        if text.strip() and not r.is_empty:
            # the text written here keeps the box it was in (it doesn't shrink to the new words), its font
            # and look; a longer text widens the box
            got = [b for b in pe.text_blocks(self.session.doc, pno) if fitz.Rect(b.rect).intersects(r)]
            ink = fitz.Rect()
            for b in got:
                ink |= fitz.Rect(b.rect)
            if ink.is_empty:
                ink = r
            base = old if isinstance(old, pe.TextBlock) else pe.TextBlock(
                pno, tuple(ink), text, fam or "Arial", self.t_size.value(), self._color,
                self.t_bold.isChecked(), self.t_italic.isChecked(), False, False)
            box = fitz.Rect(frame) if frame else (fitz.Rect(base.box) if isinstance(old, pe.TextBlock) else
                                                   fitz.Rect(old[1]))
            new = dataclasses.replace(
                base, page=pno, rect=tuple(ink), text=text, size=self.t_size.value(), color=self._color,
                bold=self.t_bold.isChecked(), italic=self.t_italic.isChecked(), align=self.t_align.currentData(),
                frame=tuple(box | ink), single="\n" not in text and (base.single if isinstance(old, pe.TextBlock)
                                                                      else True),
                baseline=got[0].baseline if got else base.baseline, sizes=(self.t_size.value(),),
                lines=tuple(ln for b in got for ln in b.lines), spans=tuple(sp for b in got for sp in b.spans))
            if fam:
                ch = self._choice()
                if ch is not None:
                    new = dataclasses.replace(new, font=ch.name)
            lst = [e for e in self._edited.get(pno, []) if not fitz.Rect(e.rect).intersects(ink)]
            self._edited[pno] = lst + [new]
        self._after_change(None)
        over = pe.runs_over(around, r) if text.strip() and not getattr(old, "slant", 0) else ""   # (a watermark
        #                                                    lies over the text on purpose – no hint for it)
        self.result.msg.setText("Changed – press Save to keep it. Double-click the text to type in it again." +
                                (f" It now runs over {over} – drag its box or make it shorter." if over else ""))
        return True

    def _delete_text(self):
        if isinstance(self.sel, pe.TextBlock):
            self.session.checkpoint()
            try:
                pe.replace_text(self.session.doc, self.sel, "")
            except Exception as e:  # noqa: BLE001 – Fix 2.55.1: said plainly (was "Unexpected error" in his log)
                self.session.rollback()                  # nothing half-done stays behind
                self._update_buttons()
                self.result.fail(f"{e} To remove only that part, use Erase area (E) and draw over it.")
                return
            self._loading = True
            self.t_text.setPlainText("")
            self.inline.setPlainText("")
            self._loading = False
            self._after_change()
            self.result.msg.setText("Deleted – press Save to keep it.")     # (Phase 100: said as for pictures,
            self._offer_undo()                                              #  with Undo beside it)

    def _key_mode(self, i: int):
        """V / T / P / E: Select & edit, Add text, Add picture, Erase area (not while typing – the letter is typed
        then, as text boxes take their keys first)."""
        if not self.session or self.organising:
            return
        b = self.modes.button(i)
        if b is not None and b.isEnabled():
            b.setChecked(True)
            self._mode(i)
            self.result.msg.setText(b.toolTip())

    def _find_replace(self):
        if not self.session:
            return
        if self._pending():
            self._apply_text()
        dlg = QDialog(self)
        dlg.setWindowTitle("Find & replace")
        find = QLineEdit(placeholderText="e.g. 500 or Kolkata")
        new = QLineEdit(placeholderText="replace with…")
        case = QCheckBox("Match upper / lower case")
        case.setChecked(True)
        where = QComboBox()
        where.addItem("The whole document", "all")
        where.addItem("This page only", "page")
        f = QFormLayout(dlg)
        f.addRow("Find", find)
        f.addRow("Replace with", new)
        f.addRow("", case)
        f.addRow("In", where)
        f.addRow(moved_to_help())
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Replace all")
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if not dlg.exec() or not find.text():
            return
        self.session.checkpoint()
        pages = None if where.currentData() == "all" else [self.view.pno]
        total = self.session.doc.page_count if pages is None else len(pages)
        # Phase 92: page by page, the window answering – a long PDF shows its progress and can be stopped
        prog = QProgressDialog("Replacing…", "Stop", 0, total, self)
        prog.setWindowTitle("Find & replace")
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(400)
        bar = prog.findChild(QProgressBar)
        if bar is not None:
            bar.setTextVisible(False)                      # (the words above say how far it is)
        n, problems, stopped = 0, [], False
        try:
            for i, (pno, n, problems) in enumerate(pe.find_replace_steps(self.session.doc, find.text(), new.text(),
                                                                          case.isChecked(), pages)):
                prog.setValue(i + 1)
                prog.setLabelText(f"Replacing… page {pno + 1} of {self.session.doc.page_count} – {n} so far")
                QApplication.processEvents()
                if prog.wasCanceled():
                    stopped = True
                    break
        except Exception as e:  # noqa: BLE001
            prog.close()
            self.session.rollback()
            self.view.set_doc(self.session.doc, self.view.pno)
            self.result.fail(str(e))
            return
        if not n:
            prog.close()
            self.session.rollback()
            self.view.set_doc(self.session.doc, self.view.pno)
            self.result.msg.setStyleSheet("")
            self.result.msg.setText(f"“{find.text()}” wasn't found" + (" (a scanned page has no text until you "
                                                                         "press “Make the text editable”)."
                                                                         if not problems else "."))
            self._update_buttons()
            return
        prog.close()
        self._edited = {}
        self.view.set_doc(self.session.doc, self.view.pno)
        self._after_change()
        self.result.msg.setText(("Stopped – " if stopped else "") + f"Replaced {n} time(s) – press Save to keep it"
                                + (" (Ctrl+Z undoes all of them)." if stopped else ".") +
                                (f" ⚠ {len(problems)} place(s) couldn't be changed: {problems[0]}" if problems else ""))

    # ------------------------------------------------------------- picture actions
    def _keep_w(self, v):
        if self.i_keep.isChecked() and po.is_object(self.sel):
            self.i_h.blockSignals(True)
            self.i_h.setValue(v * getattr(self, "_ratio", 1))
            self.i_h.blockSignals(False)

    def _keep_h(self, v):
        if self.i_keep.isChecked() and po.is_object(self.sel):
            self.i_w.blockSignals(True)
            self.i_w.setValue(v / max(0.0001, getattr(self, "_ratio", 1)))
            self.i_w.blockSignals(False)

    def _typed_rect(self) -> fitz.Rect:
        return fitz.Rect(self.i_x.value(), self.i_y.value(), self.i_x.value() + self.i_w.value(),
                         self.i_y.value() + self.i_h.value())

    def _typed_values(self, *_a):
        """Phase 72: a value typed – the frame on the page follows at once, the change itself a moment later."""
        if not po.is_object(self.sel) or getattr(self, "_showing_values", False):
            return
        self.view.canvas.selected = self._typed_rect()
        self.view.canvas.update()
        self._typed_timer.start()

    def _typed_now(self):
        if self._typed_timer.isActive():
            self._typed_timer.stop()
            self._apply_image_rect()

    def _show_values(self, r):
        """Phase 72: while the thing is dragged or resized, Left / Top / Width / Height show where it is."""
        if not po.is_object(self.sel) or self.multi:
            return
        self._showing_values = True
        try:
            for sp, v in ((self.i_x, r.x0), (self.i_y, r.y0), (self.i_w, r.width), (self.i_h, r.height)):
                sp.blockSignals(True)
                sp.setValue(v)
                sp.blockSignals(False)
        finally:
            self._showing_values = False

    def _apply_image_rect(self):
        if po.is_object(self.sel):
            r = self._typed_rect()
            if _close_rect(r, self.sel.rect):
                return
            self._moved(r)

    def _copied(self, r):
        """Phase 72: the selection dragged with Ctrl or Alt held – a copy lands there (the original stays)."""
        if not self.session:
            return
        items = self.multi or ([self.sel] if self.sel is not None and not isinstance(self.sel, tuple) else [])
        items = [i for i in items if not _backdrop_item(i)]
        box = self.view.canvas.selected
        if not items or box is None:
            return
        if self._pending():
            self._apply_text()
            return
        dx, dy = r.x0 - box.x0, r.y0 - box.y0
        try:
            clip = po.make_clip(self.session.doc, items)
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't copy: {e}")
            return
        placed = []
        n, whole = len(items), self._is_group()
        clip["group"] = whole
        if self._change(lambda: placed.extend(po.paste_clip(self.session.doc, self.view.pno, clip, (dx, dy))),
                        f"Copied {n} thing{'s' if n != 1 else ''} there"):
            self._reselect_many([(None, fitz.Rect(q)) for q in placed])
            if whole and not self._in_group():
                self._group(said=False)

    def _moved(self, r):
        if isinstance(self.sel, tuple):              # the new text box, before it has text
            self.sel = ("new", fitz.Rect(r), self.sel[2])
            self.view.canvas.selected = fitz.Rect(r)
            self.view.canvas.update()
            self._place_inline()
            return
        if self.multi:                                # several things dragged together
            box = self.view.canvas.selected
            if box is not None:
                self._move_many(r.x0 - box.x0, r.y0 - box.y0)
            return
        if isinstance(self.sel, pe.TextBlock):       # text box dragged or made wider: write it there
            self._apply_text(frame=fitz.Rect(r))
            return
        if not po.is_object(self.sel):
            return
        item = self.sel
        if isinstance(item, po.ScanPicture):                 # Phase 133A: worked out already when it was selected
            ready = self._look_ready(item)
            if SEARCH_ASIDE and ready is None and getattr(self, "_look_job", None) is item:
                self._drop = fitz.Rect(r)                    # (Phase 140b: still being cut out in the background – it follows)
                self.view.canvas.waits = True                # (30 Dec: and stays in sight where it was let go)
                self.result.msg.setText("Moving…")
                self._wait_for_move([item])
                return
            if self._change(lambda: po.move_scan_picture(self.session.doc, item, tuple(r), ready=ready), "Moved", [item]):
                self._groups_follow([(fitz.Rect(item.rect), fitz.Rect(r))])
                self._select_newest(part=item)
            return
        if self._change(lambda: po.move(self.session.doc, item, tuple(r)), "Moved"):
            self._groups_follow([(fitz.Rect(item.rect), fitz.Rect(r))])
            self._reselect_at(r)

    def _change(self, fn, done: str = "Changed", gone=None) -> bool:
        """One change of the page as one undo step; a failure leaves the page exactly as it was. `gone`: the things that leave
        the scan (all others are still there, and stay on the list while the page is looked through again)."""
        if not self.session:
            return False
        def one(i):
            return id(getattr(i, "thing", None) or i)
        out = {one(i) for i in gone or ()}
        if gone and not done.startswith("Deleted"):          # 31 Dec 2026: what lies on them becomes a picture, too
            out |= {one(i) for i in po.lying_on(self.session.doc, [i for i in gone if isinstance(i, po.ScanPicture)])}
        left = [] if gone is None else [o for o in self._page_objects() if isinstance(o, po.ScanPicture) and one(o) not in out]
        self.session.checkpoint()
        po.last_route = "changed"
        QApplication.setOverrideCursor(Qt.WaitCursor)      # (Phase 133A: a big scan takes a second – it shows)
        try:
            try:
                fn()
            finally:
                QApplication.restoreOverrideCursor()
        except Exception as e:  # noqa: BLE001
            self.session.rollback()
            self._quiet = True
            try:
                self.view.set_doc(self.session.doc, self.view.pno)
            finally:
                self._quiet = False
            self._update_buttons()
            self.result.fail(str(e) or "That didn't work")
            return False
        po.forget(self.session.doc)
        self._edited.pop(self.view.pno, None)
        self._scan_left = tuple(left)
        self._after_change(None)
        covered = po.last_route == "covered"
        self.result.msg.setText(f"{done} – press Save to keep it." +
                                (" ⚠ This scan can't be changed in place, so that part is covered with paper "
                                 "(use Redact for anything confidential)." if covered else ""))
        self._offer_undo()
        return True

    def _reselect_at(self, r):
        """After a move: the thing now at that place is selected again (a moved photo is a picture now)."""
        if not self.session:
            return
        r = fitz.Rect(r)
        doc, pno = self.session.doc, self.view.pno
        best = None
        for o in self._page_objects():
            orr = fitz.Rect(o.rect)
            if abs(orr.x0 - r.x0) < 4.5 and abs(orr.y0 - r.y0) < 4.5 and abs(orr.width - r.width) < 9 and \
                    abs(orr.height - r.height) < 9:
                best = o
        if best is None:
            with po.softly():                                # (a moved thing is a picture of its own: known at once)
                best = pe.hit(doc, pno, r.x0 + r.width / 2, r.y0 + r.height / 2)
            if isinstance(best, pe.TextBlock):
                best = None
        if best is not None:
            self._select(best, apply=False)

    def _adjust_picture(self):
        """Phase 94: brightness, contrast, black & white, opacity and a frame – seen in a preview first, applied as
        one change (Ctrl+Z undoes it)."""
        if not isinstance(self.sel, pe.ImageItem) or not self.session:
            return
        from .picture_look import PictureLookDialog
        item = self.sel
        try:
            raw = pe.image_bytes(self.session.doc, item)
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't read the picture: {e}")
            return
        dlg = PictureLookDialog(raw, self)
        if dlg.exec() != QDialog.Accepted or not dlg.changed():
            return
        v = dlg.values()
        r = fitz.Rect(item.rect)
        if self._change(lambda: pe.adjust_picture(self.session.doc, item, **v), "Picture adjusted"):
            self._after_change(next((i for i in pe.images(self.session.doc, self.view.pno)
                                     if all(abs(a - b) < 1 for a, b in zip(i.rect, r))), None))

    def _replace_image(self):
        if not po.is_object(self.sel):
            return
        p, _ = QFileDialog.getOpenFileName(self, "New picture", last_folder(),
                                           "Pictures (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff)")
        if p:
            remember_folder(p)
            item, r, keep = self.sel, fitz.Rect(self.sel.rect), self.i_keep.isChecked()
            if self._change(lambda: po.replace(self.session.doc, item, p, keep_aspect=keep), "Replaced"):
                self._after_change(pe.hit(self.session.doc, self.view.pno, r.x0 + r.width / 2, r.y0 + r.height / 2))

    def _delete_image(self):
        if po.is_object(self.sel):
            item = self.sel
            if po._exact(item):
                ready = self._worked_out([item], "Deleting…", alone=True)
                self._change(lambda: po.remove_together(self.session.doc, [item], ready), "Deleted", [item])
                return
            self._change(lambda: po.remove(self.session.doc, item), "Deleted", [item])

    def _delete_selection(self):
        """Delete: the selected text box, picture, drawing – or all selected things (one undo step)."""
        self._finish_drop()
        if not self.session:
            return
        gone = [i for li in self.obj_list.selectedItems() for i in self._row_things(li) if getattr(i, "hidden", False)] \
            if self.sel is None and not self.multi else []
        if gone:                                             # (hidden things picked in the list)
            doc = self.session.doc

            def go():
                ptree.hide(doc, gone, False)
                there = {i.xref: i for i in pe.images(doc, self.view.pno)}
                self._remove_all([there[g.xref] for g in gone if g.xref in there])
            self._change(go, "Deleted", ())
            return
        if po.is_object(self.sel) and self._stays(self.sel):
            self.result.msg.setText(f"{ptree.name_of(self.session.doc, self.sel)} is locked – open its lock in the list first.")
            return
        if self.multi:
            items = [i for i in self.multi if not self._stays(i)]
            n = len(items)
            ready = self._worked_out(items, "Deleting…", alone=True) if not any(isinstance(i, pe.TextBlock) for i in items) else None
            self._change(lambda: self._remove_all(items, ready), f"Deleted {n} things", items)
        elif isinstance(self.sel, pe.TextBlock):
            self._delete_text()
        elif po.is_object(self.sel):
            self._delete_image()
        elif isinstance(self.sel, tuple):
            self._cancel_text()

    def _worked_out(self, items, text: str, alone: bool = False):
        """31 Dec 2026: what a change of these parts of a scan needs is worked out in a thread, while the window goes on being drawn
        (the whole border took 2.4 s, and the window stood still). Clicks and keys wait until it is done. None: nothing to do."""
        from PySide6.QtCore import QEventLoop
        items = [i for i in items if po._exact(i)]
        if not items or not self.session:
            return None
        try:
            job = po.lift_group_job(self.session.doc, items, alone=alone)
        except Exception:  # noqa: BLE001 – (worked out by the change itself, then)
            log.exception("not worked out ahead")
            return None
        if job is None:
            return None
        got, loop = [], QEventLoop()

        def done(res=None):
            got.append(res)
            loop.quit()
        size = self._scan_size(items)
        if size > 0.2:
            self.working.begin("lift", text, size, lambda: not got)
        run_in_thread(job[0], done, lambda _m: done())
        if not got:
            loop.exec(QEventLoop.ExcludeUserInputEvents)
        if self.working.kind == "lift":
            self.working.end()
        return got[0]

    def _remove_all(self, items, ready=None):
        doc = self.session.doc
        texts = [i for i in items if isinstance(i, pe.TextBlock)]
        objs = [i for i in items if not isinstance(i, pe.TextBlock)]
        from .. import scan_edit
        if ready is not None and not texts:
            po.remove_together(doc, objs, ready)
            return
        with scan_edit.together(doc):                 # (Phase 133A: a scan's picture is saved once)
            for t in texts:
                pe.replace_text(doc, t, "")
            po.remove_together(doc, objs)

    def _move_order(self, items: list, dx: float, dy: float) -> list:
        """Phase 133A: a scan's text is written into the scan's own pixels: each text goes once none of the others still lies
        where it is put – else the next one took slices of it along."""
        out = []
        left = [i for i in items if isinstance(i, pe.TextBlock)]
        old = {id(i): fitz.Rect(i.box) + (-3, -3, 3, 3) for i in left}
        while left:
            def lies_on(i):
                new = old[id(i)] + (dx, dy, dx, dy)
                return sum((new & old[id(o)]).get_area() for o in left if o is not i and new.intersects(old[id(o)]))
            nxt = min(left, key=lies_on)
            out.append(nxt)
            left = [i for i in left if i is not nxt]
        return out

    def _move_many(self, dx: float, dy: float):
        if not self.session or not self.multi or (abs(dx) < 0.01 and abs(dy) < 0.01):
            return
        items = list(self.multi)
        doc = self.session.doc
        got = self._group_look
        ready = got[1] if got is not None and _the_same(got[0], items) else None
        if ready is None and _the_same(self._group_job, items) and not self._now:
            self._drop = (dx, dy)                            # (30 Dec: still being cut out: it stays where it was let go and follows)
            self.view.canvas.waits = True
            self.result.msg.setText("Moving…")
            self._wait_for_move(items)
            return

        def go():
            def texts():
                for it in self._move_order(items, dx, dy):
                    pe.replace_text(doc, it, it.text, frame=tuple(fitz.Rect(it.box) + (dx, dy, dx, dy)))
            po.move_together(doc, [i for i in items if not isinstance(i, pe.TextBlock) and not _backdrop_item(i)], (dx, dy),
                             texts if any(isinstance(i, pe.TextBlock) for i in items) else None, ready)
        moved = [(type(i), fitz.Rect(i.box if isinstance(i, pe.TextBlock) else i.rect) + (dx, dy, dx, dy))
                 for i in items]
        if self._change(go, f"Moved {len(items)} things", items):
            self._groups_follow([(self._place(i), r) for i, (_t, r) in zip(items, moved)])     # (Phase 96: a group moves
            self._reselect_many(moved)                                                              # with its things)

    def _reselect_many(self, moved):
        found = self._find_at(self._pool(), [r for _t, r in moved])
        if len(found) > 1:
            self._select_many(found)
        elif found:
            self._select(found[0], apply=False)

    # arrow keys: the selection moves on screen at once, the page is changed once you stop pressing
    def _nudge(self, dx: float, dy: float):
        if isinstance(self.sel, pe.TextBlock) and self.sel.curve and not self.multi:
            return                                           # (Phase 133A: it moves with its stamp)
        c = self.view.canvas
        if not self.session or c.selected is None or not c.movable:
            return
        if self._nudge_from is None:
            self._nudge_from = fitz.Rect(c.selected)
            self._nudge_d = [0.0, 0.0]
        self._nudge_d[0] += dx
        self._nudge_d[1] += dy
        c.selected = self._nudge_from + (self._nudge_d[0], self._nudge_d[1], self._nudge_d[0], self._nudge_d[1])
        c.update()
        if isinstance(self.sel, pe.TextBlock):
            self._place_inline()
        self._nudge_timer.start()

    def _apply_nudge(self):
        start, (dx, dy) = self._nudge_from, self._nudge_d
        self._nudge_from = None
        self._nudge_d = [0.0, 0.0]
        if start is None or (abs(dx) < 0.01 and abs(dy) < 0.01) or not self.session:
            return
        if self.multi:
            self._move_many(dx, dy)
        elif self.sel is not None:
            self._moved(start + (dx, dy, dx, dy))

    def _duplicate(self):
        """Ctrl+D: a copy a little lower and to the right (text boxes in their own font, size and colour)."""
        self._finish_drop()
        if not self.session:
            return
        items = self.multi or ([self.sel] if self.sel is not None and not isinstance(self.sel, tuple) else [])
        items = [i for i in items if not _backdrop_item(i)]
        if not items:
            return
        if self._pending():
            self._apply_text()
            return
        clip = po.make_clip(self.session.doc, items)
        clip["group"] = self._is_group()
        self._paste(clip, offset=12.0)

    def _copy(self):
        self._finish_drop()
        items = self.multi or ([self.sel] if self.sel is not None and not isinstance(self.sel, tuple) else [])
        items = [i for i in items if not _backdrop_item(i)]
        if not self.session or not items:
            return
        try:
            self._clip = po.make_clip(self.session.doc, items)
            self._clip["group"] = self._is_group()                 # (Phase 133A: the copy of a group is a group)
        except Exception as e:  # noqa: BLE001
            self.result.fail(f"Couldn't copy: {e}")
            return
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(f"Copied {len(items)} thing{'s' if len(items) != 1 else ''} – Ctrl+V puts "
                                f"{'them' if len(items) != 1 else 'it'} on this or another page.")

    def _paste(self, clip=None, offset: float | None = None):
        clip = clip or self._clip
        if not self.session or not clip:
            return
        pno = self.view.pno
        if offset is None:                            # the same page: a little lower; another page: same place
            offset = 12.0 if clip.get("page") == pno and clip.get("doc") == id(self.session.doc) else 0.0
            if clip.get("page") == pno:
                clip["page"] = -1                     # (pasting again: the next copy goes further)
                clip["shift"] = clip.get("shift", 0.0) + 12.0
                offset = clip["shift"]
        placed = []
        if self._change(lambda: placed.extend(po.paste_clip(self.session.doc, pno, clip, offset)),
                        f"Pasted {len(clip['items'])} thing{'s' if len(clip['items']) != 1 else ''}"):
            self._reselect_many([(None, fitz.Rect(r)) for r in placed])
            if clip.get("group") and not self._in_group():
                self._group(said=False)

    # crop, turn, flip a picture
    def _start_crop(self, on: bool):
        """Phase 72: crop with four corners over the picture (in place of Phase 68's dragged box)."""
        if on and not isinstance(self.sel, pe.ImageItem):
            self.i_crop.setChecked(False)
            return
        if not on:
            self._end_crop()
            return
        self._cropping = True
        r = fitz.Rect(self.sel.rect)
        self._crop_item = self.sel
        c = self.view.canvas
        c.set_crop([r.tl, r.tr, r.br, r.bl], r, self.crop_kind.currentData(), self._crop_ratio_value())
        self._crop_room(True)
        self.crop_box.show()
        self.result.msg.setStyleSheet("")
        self.result.msg.setText("Drag the corners (or the whole box) – then Apply crop or Enter · Esc / Ctrl+Z: "
                                "cancel.")
        c.setFocus()

    def _crop_room(self, cropping: bool):
        """While cropping, the rows not needed then make room for the crop's own (a 768-pixel-high screen)."""
        if cropping:
            self._crop_hidden = [w for w in (self.i_hint, self.i_ocr, self.i_replace, self.i_delete)
                                 if w.isVisibleTo(self)]
            for w in self._crop_hidden:
                w.hide()
        else:
            for w in getattr(self, "_crop_hidden", []):
                w.show()
            self._crop_hidden = []

    def _crop_ratio_value(self):
        v = self.crop_ratio.currentData()
        if v == "orig" and isinstance(getattr(self, "_crop_item", None) or self.sel, pe.ImageItem):
            r = fitz.Rect((getattr(self, "_crop_item", None) or self.sel).rect)
            return r.width / max(0.01, r.height)
        return v if isinstance(v, float) else None

    def _crop_settings(self, *_a):
        kind = self.crop_kind.currentData()
        self.crop_ratio.setEnabled(kind == "normal")
        c = self.view.canvas
        if c.crop_quad is not None:
            c.set_crop([tuple(q) for q in c.crop_quad], c.crop_bounds, kind,
                       self._crop_ratio_value() if kind == "normal" else None)

    def _end_crop(self):
        if getattr(self, "_cropping", False) or self.view.canvas.crop_quad is not None:
            self.i_crop.blockSignals(True)
            self.i_crop.setChecked(False)
            self.i_crop.blockSignals(False)
            self._cropping = False
            self.view.canvas.set_crop(None, None)
            self._end_page_crop()
            self.crop_box.hide()
            self._crop_room(False)
            self.view.canvas.mode = "click" if self.modes.checkedId() == 0 else "draw"
            self.result.msg.setText("")

    def _apply_crop(self):
        if self._page_crop is not None:
            self._apply_page_crop()
            return
        item = getattr(self, "_crop_item", None)
        c = self.view.canvas
        if not self._cropping or c.crop_quad is None or not isinstance(item, pe.ImageItem):
            self._end_crop()
            return
        corners = [tuple(q) for q in c.crop_quad]
        persp = self.crop_kind.currentData() == "perspective"
        self._end_crop()
        where = []
        if self._change(lambda: where.append(po.cut_picture(self.session.doc, item, corners, persp)), "Cropped"):
            if where:
                self._reselect_at(where[0])

    def _crop_to(self, r):                               # (kept for older callers: a dragged box)
        item = self.sel
        self._end_crop()
        if isinstance(item, pe.ImageItem):
            keep = fitz.Rect(r) & fitz.Rect(item.rect)
            if self._change(lambda: po.crop_picture(self.session.doc, item, tuple(r)), "Cropped"):
                self._reselect_at(keep)

    def _picture_op(self, what: str):
        item = self.sel
        if not po.is_object(item) or (what == "turn" and not isinstance(item, pe.ImageItem)):
            return
        doc = self.session.doc
        sideways = doc[self.view.pno].rotation % 180 == 90     # (a turned page: mirror as it is seen)
        fn = {"turn": lambda: po.turn_picture(doc, item, 1), "flip_h": lambda: po.flip(doc, item, not sideways),
              "flip_v": lambda: po.flip(doc, item, sideways)}[what]
        r = fitz.Rect(item.rect)
        c = (r.tl + r.br) / 2
        if self._change(fn, {"turn": "Turned", "flip_h": "Mirrored", "flip_v": "Mirrored"}[what]):
            hit = po.hit(self.session.doc, self.view.pno, c.x, c.y)
            if hit is not None:
                self._select(hit, apply=False)

    # ---- Phase 72: the right-click menu – crop, duplicate, layer order, align, flip
    # Phase 143 (the owner: "make the right click more intelligent"): what fits the picture under the pointer comes first
    _menu_opening = False

    def _menu_at(self, x, y, gpos):
        if not self.session or self._cropping:
            return
        box = self.view.canvas.selected
        inside = box is not None and fitz.Rect(box).contains(fitz.Point(x, y)) and \
            (self.multi or (self.sel is not None and not isinstance(self.sel, tuple)))
        self._leave_cell()
        if not inside and self.modes.checkedId() == 0:
            self.view.canvas.mods = Qt.NoModifier
            self._menu_opening = True
            try:
                self._clicked(x, y)                      # (what is there gets selected first)
            finally:
                self._menu_opening = False
        self._menu_point = (x, y)
        try:
            self._object_menu(gpos)
        finally:
            self._menu_point = None

    def _object_menu(self, gpos):
        from PySide6.QtWidgets import QMenu
        if not self.session:
            return
        items = self.multi or ([self.sel] if self.sel is not None and not isinstance(self.sel, tuple) else [])
        one = items[0] if len(items) == 1 else None
        background = _backdrop_item(one)
        movable = [i for i in items if not _backdrop_item(i)]
        thing = one is not None and po.is_object(one) and not background
        m = QMenu(self)
        if isinstance(one, pe.ImageItem) and not self._scan_busy:       # Phase 143: what this kind of picture may need
            self._picture_entries(m, one)
            m.addSeparator()
        elif isinstance(one, po.TableItem):
            self._table_entries(m, one)
            m.addSeparator()
        elif (not items or isinstance(one, (po.ScanPicture, po.ScanPaper))) and not self._scan_busy:
            whole = self._page_picture()                # Phase 143 (the owner, 29 Dec: a picture opened on its own): the
            if whole is not None:                       # page IS the picture – wherever the click lands, a line, the
                self._picture_entries(m, whole)         # border, a stamp or empty paper, what fits it is offered
                m.addSeparator()
        if isinstance(one, pe.ImageItem) and not self._backdrop(one):     # (a picture that IS the page: Crop page, below)
            m.addAction(theme.icon("crop"), "Crop…", lambda: self.i_crop.setChecked(True))
        if movable:
            m.addAction(theme.icon("content-copy"), "Duplicate\tCtrl+D", self._duplicate)
            m.addAction(theme.icon("content-copy"), "Copy\tCtrl+C", self._copy)
        if self._clip:
            m.addAction(theme.icon("content-paste"), "Paste\tCtrl+V", self._paste)
        if items:
            m.addAction(theme.icon("delete-outline"), "Delete\tDel", self._delete_selection)
        if len(movable) > 1:                                   # (Phase 96: groups)
            if self._in_group():
                m.addAction(theme.icon("group"), "Ungroup\tCtrl+Shift+G", self._ungroup)
            if not self._is_group():
                m.addAction(theme.icon("group"), "Group – they stay together\tCtrl+G", self._group)
        if thing or self._in_tree(items):
            m.addSeparator()
            lay = m.addMenu(theme.icon("layers-outline"), "Layer order")
            self._tree_entries(lay, items)
        if thing:
            lay.addAction("Bring to front", lambda: self._layer(True))
            back = lay.addAction("Send to back", lambda: self._layer(False))
            back.setEnabled(not isinstance(one, po.ScanPicture))
        if movable:
            al = m.addMenu("Align on the page")
            for label, where in (("Left", "left"), ("Centre", "hcentre"), ("Right", "right"), (None, None),
                                 ("Top", "top"), ("Middle", "vcentre"), ("Bottom", "bottom")):
                if label is None:
                    al.addSeparator()
                else:
                    al.addAction(label, lambda w=where: self._align(w))
        if thing and not isinstance(one, po.TableItem):
            tf = m.addMenu(theme.icon("rotate-right"), "Turn and flip")       # (Phase 143: one entry for the three)
            if isinstance(one, pe.ImageItem):
                tf.addAction(theme.icon("rotate-right"), "Turn 90°", lambda: self._picture_op("turn"))
            tf.addAction(theme.icon("flip-horizontal"), "Flip horizontally", lambda: self._picture_op("flip_h"))
            tf.addAction(theme.icon("flip-vertical"), "Flip vertically", lambda: self._picture_op("flip_v"))
        if m.actions() and not m.actions()[-1].isSeparator():
            m.addSeparator()
        self._crop_entries(m)
        if not items:
            m.addAction("Select everything on the page\tCtrl+A", self._select_all)
            g = m.addAction("Rulers and grid\tCtrl+R")          # (Phase 96: on the menu, not on the screen)
            g.setCheckable(True)
            g.setChecked(self.view.canvas.guides)
            g.toggled.connect(self.view.set_guides)
            under = getattr(self, "_menu_point", None)
            hit = pe.hit(self.session.doc, self.view.pno, *under) if under else None
            if self._backdrop(hit):                   # (Phase 73: a click no longer picks it – here it can be)
                if isinstance(hit, pe.ImageItem):     # (2.43.1: the scan's paper – Delete makes it white)
                    paper = next((o for o in po.objects(self.session.doc, self.view.pno)
                                  if isinstance(o, po.ScanPaper)), None)
                    if paper is not None:
                        m.addAction(theme.icon("format-color-fill"), "Select the paper (Delete makes it white)",
                                    lambda p=paper: self._select(p, apply=False))
                m.addAction(theme.icon("file-image-outline" if isinstance(hit, pe.ImageItem) else "format-color-fill"),
                            "Select the whole scanned page" if isinstance(hit, pe.ImageItem) else
                            "Select the page's background", lambda h=hit: self._select(h, apply=False))
        if m.isEmpty():
            return
        self._run_menu(m, gpos)

    def _in_tree(self, items: list) -> bool:
        return any(li.data(ROLE_CAN) for li in self.obj_list.selectedItems()) or \
            bool(items) and all(ptree.can(i) and not self._backdrop(i) for i in items)

    def _tree_entries(self, m, items: list) -> None:
        """31 Dec 2026: rename, hide, lock and out of the group – for the parts in the tree."""
        if not self._in_tree(items):
            return
        rows = [li for li in self.obj_list.selectedItems() if li.data(ROLE_CAN)]
        doc = self.session.doc
        things = [i for li in rows for i in self._row_things(li)] or list(items)
        if len(rows) == 1:
            m.addAction(theme.icon("form-textbox"), "Rename\tF2", lambda: self.obj_list.edit_name(rows[0]))
        off = all(getattr(i, "hidden", False) for i in things)
        m.addAction(theme.icon("eye-outline" if off else "eye-off-outline"), "Show" if off else "Hide",
                    lambda: self._show_things(things, off))
        shut = all(ptree.locked(doc, i) for i in things)
        m.addAction(theme.icon("lock-open-outline" if shut else "lock-outline"), "Unlock" if shut else "Lock",
                    lambda: self._tree_change(lambda: ptree.lock(doc, things, not shut), "Unlocked" if shut else "Locked"))
        inner = [i for i in things if len(ptree.path_of(doc, i)) > 0]
        if inner and not any(li.data(ROLE_PATH) for li in rows):
            m.addAction(theme.icon("group"), f"Take out of {ptree.path_of(doc, inner[0])[-1]}", lambda: self._tree_change(
                lambda: [ptree.put_in(doc, [i], ptree.path_of(doc, i)[:-1]) for i in inner], "Taken out of its group"))
        m.addSeparator()

    def _run_menu(self, m, gpos):
        m.exec(gpos)

    def _select_all(self):
        doc, pno = self.session.doc, self.view.pno
        everything = [self._remember(b) for b in pe.text_blocks(doc, pno)] + \
            po.inside(doc, pno, doc[pno].rect, with_text=False)
        if everything:
            self._select_many(everything)

    def _layer(self, front: bool):
        item = self.sel
        if not po.is_object(item) or not self.session:
            return
        r = fitz.Rect(item.rect)
        if self._change(lambda: po.layer(self.session.doc, item, front),
                        "Brought to the front" if front else "Sent to the back"):
            self._reselect_at(r)

    def _align(self, where: str):
        """Move the selection to an edge or the centre of the page – as the page is seen (also when turned)."""
        c = self.view.canvas
        box = c.selected
        if box is None or not self.session:
            return
        page = self.session.doc[self.view.pno]
        bd, pd = c.disp(box), c.disp(page.rect)
        x, y = bd.x(), bd.y()
        if where == "left":
            x = pd.left()
        elif where == "right":
            x = pd.right() - bd.width()
        elif where == "hcentre":
            x = pd.center().x() - bd.width() / 2
        elif where == "top":
            y = pd.top()
        elif where == "bottom":
            y = pd.bottom() - bd.height()
        elif where == "vcentre":
            y = pd.center().y() - bd.height() / 2
        nd = QRectF(x, y, bd.width(), bd.height())
        a, b = c.page_pt(nd.topLeft()), c.page_pt(nd.bottomRight())
        r = fitz.Rect(a, b).normalize()
        if _close_rect(r, box):
            return
        if self.multi:
            self._move_many(r.x0 - box.x0, r.y0 - box.y0)
        else:
            self._moved(r)

    # ------------------------------------------------------------- erase (Phase 68; box or brush: Phase 133A)
    def _erase_props(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.e_box, self.e_brush = QToolButton(), QToolButton()
        self.e_kind = QButtonGroup(w)
        self.e_new = QToolButton()
        for i, (b, text, icon, tip) in enumerate((
                (self.e_box, "Box", "checkbox-blank-outline", "Erase with a box"), (self.e_brush, "Brush", "brush", "Erase with a brush – size: [ and ]"),
                (self.e_new, "Rebuild", "auto-fix", "Draw anew what a mark covers"))):
            b.setText(text)
            b.setIcon(theme.icon(icon))
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setToolTip(tip)
            self.e_kind.addButton(b, i)
            row.addWidget(b)
        row.addStretch()
        self.e_box.setChecked(True)
        self.e_kind.idClicked.connect(lambda _i: self._mode(3))
        lay.addLayout(row)
        self.e_size = QDoubleSpinBox(minimum=2, maximum=200, decimals=0, singleStep=2, suffix=" pt")
        self.e_size.setToolTip("Brush size ([ and ])")
        self.e_size.setValue(self.view.canvas.brush)
        self.e_size.valueChanged.connect(self._brush_size)
        self.e_size_w = QWidget()
        srow = QHBoxLayout(self.e_size_w)
        srow.setContentsMargins(0, 0, 0, 0)
        srow.addWidget(QLabel("Brush size"))
        srow.addWidget(self.e_size)
        srow.addStretch()
        lay.addWidget(self.e_size_w)
        self.e_note = QLabel("", objectName="hint", wordWrap=True)
        lay.addWidget(self.e_note)
        self.e_find = QCheckBox("Find the mark by itself")
        self.e_find.setChecked(True)
        self.e_find.setToolTip("Off: all you painted is drawn anew")
        lay.addWidget(self.e_find)
        self.e_go_w = QWidget()
        grow = QHBoxLayout(self.e_go_w)
        grow.setContentsMargins(0, 0, 0, 0)
        self.e_go = QPushButton("Rebuild it")
        self.e_go.clicked.connect(self._rebuild)
        self.e_clear = QPushButton("Clear")
        self.e_clear.clicked.connect(self._clear_painted)
        grow.addWidget(self.e_go, 1)
        grow.addWidget(self.e_clear)
        lay.addWidget(self.e_go_w)
        self.e_get = QPushButton(theme.icon("download"), f"Get the better fill ({self._fill_mod().MB} MB)")
        self.e_get.clicked.connect(self._get_fill)
        lay.addWidget(self.e_get)
        lay.addStretch()
        self._erasing = False
        self._fill_note()
        return w

    @staticmethod
    def _fill_mod():
        from .. import scan_fill
        return scan_fill

    def _brush_step(self, up: bool) -> None:
        """[ and ]: a smaller / larger brush – small steps for a small one, larger steps for a large one."""
        v = self.e_size.value()
        step = 1 if v < 10 or v == 10 and not up else 5 if v < 50 or v == 50 and not up else 10
        self.e_size.setValue(v + step if up else v - step)

    def _brush_size(self, v: float) -> None:
        self.view.canvas.brush = float(v)
        self.view.canvas.update()

    def _fill_note(self) -> None:
        """What the eraser can do on this PC – the model that fills holes inside pictures is offered, never fetched unasked."""
        sf = self._fill_mod()
        new = self.e_new.isChecked()
        self.e_size_w.setVisible(self.e_brush.isChecked() or new)
        have, runs = bool(sf.model_file()), sf.have_runtime()
        self.e_get.setVisible(not have and runs)
        self.e_go_w.setVisible(new)
        self.e_find.setVisible(new)
        self.e_go.setEnabled(bool(self.view.canvas.painted) and have and runs and not self._erasing)
        self.e_clear.setEnabled(bool(self.view.canvas.painted))
        if new:
            self.e_note.setText(
                "Paint over the mark, roughly. Rangvo finds the mark in it, and a small AI model on this PC draws what is under it "
                "from what is around it (a few seconds). [ and ] change the brush size." +
                ("" if have and runs else " It isn't on this PC yet." if runs else
                 " It needs the onnxruntime package – run setup.bat once."))
            return
        self.e_note.setText(
            "Only the ink goes; the paper stays." if have and runs else
            "Only the ink goes; the paper stays. Inside photos and drawings a free fill does better – it isn't on this "
            "PC yet." if runs else
            "Only the ink goes; the paper stays. The better fill for photos needs the onnxruntime package – run "
            "setup.bat once.")

    def _get_fill(self) -> None:
        import threading
        from .bridge import run_in_thread
        sf = self._fill_mod()
        self._fill_stop = threading.Event()
        self.e_get.setEnabled(False)
        self.result.stop_ev = self._fill_stop
        self.result.busy("Getting the better fill…", True)

        def finish():
            self.e_get.setEnabled(True)
            self.result.stop_ev = None
            self._fill_note()

        def ok(_r):
            finish()
            self.result.done("The better fill is ready – erase inside a picture again to use it.", [])

        def bad(msg):
            finish()
            self.result.fail("Stopped." if "stopped" in str(msg).lower() else f"The better fill couldn't be fetched: {msg}")

        run_in_thread(lambda: sf.download(progress=self.prog, stop=self._fill_stop), ok, bad)

    def _brushed(self, pts) -> None:
        """The eraser's brush went over the page (page coordinates)."""
        if not self.session or not pts:
            return
        w = float(self.view.canvas.brush)
        page = self.session.doc[self.view.pno]
        r = fitz.Rect(min(p.x for p in pts), min(p.y for p in pts), max(p.x for p in pts), max(p.y for p in pts))
        r = (r + (-w / 2 - 0.5, -w / 2 - 0.5, w / 2 + 0.5, w / 2 + 0.5)) & page.rect
        if r.is_empty:
            return
        if self.view.canvas.painted is not None:             # (Rebuild: painted first, used all at once)
            self.view.canvas.painted.append(([(p.x, p.y) for p in pts], w))
            self.view.canvas.update()
            self._fill_note()
            return
        stroke = [tuple(fitz.Point(p) * page.rotation_matrix) for p in pts]
        self._erase(r, stroke, w)

    def _clear_painted(self) -> None:
        if self.view.canvas.painted:
            self.view.canvas.painted = []
            self.view.canvas.update()
        self._fill_note()

    def _rebuild(self) -> None:
        """What was painted over is drawn anew by the model, from its close surroundings (scan_fill.rebuild)."""
        c = self.view.canvas
        if not self.session or self._erasing or not c.painted:
            return
        session, pno, sf = self.session, self.view.pno, self._fill_mod()
        page = session.doc[pno]
        r = fitz.Rect()
        for pts, w in c.painted:
            for x, y in pts:
                r |= fitz.Rect(x - w / 2 - 0.5, y - w / 2 - 0.5, x + w / 2 + 0.5, y + w / 2 + 0.5)
        r &= page.rect
        strokes = [([tuple(fitz.Point(q) * page.rotation_matrix) for q in pts], w) for pts, w in c.painted]
        try:
            job = po.rebuild_job(session.doc, pno, tuple(r), strokes)
        except Exception as e:  # noqa: BLE001
            self.result.fail(str(e))
            return
        if job is None:
            self.result.msg.setText("Rebuild works on scans and inside pictures – there is neither here.")
            return
        from .bridge import run_in_thread
        self._erasing = True
        self._fill_note()
        version = getattr(session, "version", 0)
        self.result.busy("Drawing what was behind…")

        def ok(done):
            self._erasing = False
            self.result.clear()
            if self.session is not session or getattr(session, "version", 0) != version or self.view.pno != pno:
                self._fill_note()
                self.result.msg.setText("The page changed meanwhile – nothing was rebuilt.")
                return
            c.painted = []
            self._change(lambda: po.put_rebuilt(session.doc, pno, tuple(r), done), "Rebuilt")
            self._fill_note()

        def bad(msg):
            self._erasing = False
            self._fill_note()
            self.result.fail(str(msg))
        find = self.e_find.isChecked()
        run_in_thread(lambda: sf.rebuild(*job, find=find), ok, bad)

    def _erase(self, r, stroke=None, width: float = 0.0):
        """Erase area: removed for real – only the ink or the object, the paper stays (Phase 133A). Inside a picture the
        model fills the hole; that takes a few seconds, so it is worked out in the background."""
        if not self.session or self._erasing:
            return
        session, pno, sf = self.session, self.view.pno, self._fill_mod()
        sf.last_kind = ""

        def apply(done=None):
            if self._change(lambda: po.erase_area(session.doc, pno, tuple(r), stroke, width, done), "Erased"):
                if sf.last_kind == "simple" and not sf.ready():
                    self._fill_note()
                    self.result.msg.setText("Erased. That spot lies in a picture, so it was filled in simply – the better fill "
                                            "(free, on the right) does this much better.")

        job = None
        if sf.ready():
            try:
                job = po.erase_job(session.doc, pno, tuple(r), stroke, width)
                if job is not None and not sf.wants_model(*job):
                    job = None
            except Exception:  # noqa: BLE001 – (then it is done the plain way)
                job = None
        if job is None:
            apply()
            return
        from .bridge import run_in_thread
        self._erasing = True
        version = getattr(session, "version", 0)
        self.result.busy("Filling the picture…")

        def ok(done):
            self._erasing = False
            self.result.clear()
            if self.session is not session or getattr(session, "version", 0) != version or self.view.pno != pno:
                self.result.msg.setText("The page changed meanwhile – nothing was erased.")
                return
            apply(done)

        def bad(msg):
            self._erasing = False
            self.result.fail(str(msg))
        run_in_thread(lambda: sf.erase(*job, use_model=True), ok, bad)

    # ------------------------------------------------------------- things lifted out of a scan (Phase 133A)
    def _look_of(self, item) -> None:
        """The selected thing on its own, for the drag: a stamp in a scan is cut out in the background as soon as it is
        selected (so moving it is quick, too); a see-through picture is simply its own pixels."""
        c = self.view.canvas
        self._look_done = self._look_job = self._drop = None
        self._group_look = self._group_job = None
        if not self.session or not c.turnable:
            return
        doc, pno = self.session.doc, self.view.pno
        page = doc[pno]
        try:
            if isinstance(item, pe.ImageItem):
                if not item.xref or doc.xref_get_key(item.xref, "SMask")[0] != "xref":
                    return
                pic = QPixmap()
                if pic.loadFromData(pe.image_bytes(doc, item)):
                    c.look = (pic, fitz.Rect(item.rect), *self._page_without(item))
                return
            job = po.lift_job(doc, item)
        except Exception:  # noqa: BLE001 – (dragged as its box then)
            return
        if job is None:
            return
        work, to_px = job
        back = ~to_px * page.derotation_matrix

        def over() -> None:
            """(Phase 140b: dropped before it was cut out – now it moves.)"""
            if self._look_job is not item:                   # (30 Dec: an older one – a move of other things may be waiting now)
                return
            drop, self._drop = self._drop, None
            self._look_job = None
            if drop is not None and self.sel is item and self.session is not None and self.session.doc is doc:
                self._moved(drop)
            elif drop is not None:
                c.let_go()

        def ok(res):
            if res is None or self.sel is not item or self.session is None or self.session.doc is not doc:
                over()
                return
            (own, alpha, where), paper, (x0, y0, x1, y1) = res
            import numpy as np
            self._look_done = (item, res)
            rgba = np.ascontiguousarray(np.dstack([own[:, :, :3], alpha]))
            h, w = alpha.shape
            pic = QPixmap.fromImage(QImage(rgba.data, w, h, w * 4, QImage.Format_RGBA8888).copy())
            h, w = paper.shape[:2]
            rest = QPixmap.fromImage(QImage(np.ascontiguousarray(paper).data, w, h, w * 3, QImage.Format_RGB888).copy())
            if page.rotation:                            # (a turned page: the pixels as they are seen)
                there = fitz.Rect(fitz.Point(x0, y0) * back, fitz.Point(x1, y1) * back)
                lies = fitz.Rect(fitz.Point(where.x0, where.y0) * page.derotation_matrix,
                                 fitz.Point(where.x1, where.y1) * page.derotation_matrix)
                there.normalize()
                lies.normalize()
            else:
                there, lies = fitz.Rect(fitz.Point(x0, y0) * back, fitz.Point(x1, y1) * back), fitz.Rect(where)
            c.look = (pic, lies, rest, there)
            over()

        from .bridge import run_in_thread
        self._look_job = item
        run_in_thread(work, ok, lambda _m: over())

    _group_look = None              # 30 Dec 2026: (the things selected together, all that a move of them needs)
    _group_job = None               # … the ones that are being cut out right now
    _now = False                    # … a waiting drop is carried out at once

    def _look_of_many(self, items: list) -> None:
        """Several things selected: they are cut out of the page in the background, all at once and in their order, so that the
        very things move under the pointer – and the drop has nothing left to work out."""
        if not _the_same(self.multi, items) or not self.session:
            return
        c, doc = self.view.canvas, self.session.doc
        items = list(items)
        if self._group_look is not None and _the_same(self._group_look[0], items) and self._group_look[2] is not None:
            c.look = self._group_look[2]
            return
        if _the_same(self._group_job, items):
            return
        self._group_look = None
        try:
            things = [i for i in items if not isinstance(i, pe.TextBlock)]
            if len(things) < len(items) or any(not isinstance(i, (po.ScanPicture, pe.ImageItem)) for i in things):
                pure = False                                 # (texts and drawings with it: they show as cut from the screen)
            else:
                pure = all(isinstance(i, po.ScanPicture) for i in things) or all(isinstance(i, pe.ImageItem) for i in things)
            if pure and isinstance(things[0], pe.ImageItem):
                c.look = drag_look.pictures_look(self.view, doc, things)
                return
            job = po.lift_group_job(doc, things, lambda: self._group_job is not items)
        except Exception:  # noqa: BLE001 – (cut from the screen then, worked out at the drop)
            log.exception("the group was not cut out ahead")
            return
        if job is None:
            return
        work, to_px = job
        back = doc[self.view.pno].derotation_matrix
        self._group_job = items                              # (before the work starts: it stops when this changes)

        def both():
            apart = work()
            return apart, drag_look.group_picture(apart, apart.was, to_px) if pure else None

        def over() -> None:
            if self._group_job is not items:
                return
            self._group_job = None
            drop, self._drop = getattr(self, "_drop", None), None
            if isinstance(drop, tuple) and self.session is not None and self.session.doc is doc and _the_same(self.multi, items):
                self._move_many(*drop)
            elif drop is not None:
                self.view.canvas.let_go()

        def ok(res):
            if self._group_job is items and self.session is not None and self.session.doc is doc and _the_same(self.multi, items):
                look = drag_look.to_look(res[1], back) if res[1] is not None else None
                self._group_look = items, res[0], look
                if look is not None:
                    c.look = look
                    c.update()
            over()
        run_in_thread(both, ok, lambda _m: over())

    def _finish_drop(self) -> None:
        """Something was let go and is still being cut out, and the next thing is done already: the move comes first."""
        drop, self._drop = getattr(self, "_drop", None), None
        if drop is None or not self.session:
            return
        self._now, self._look_job, self._group_job = True, None, None
        try:
            if isinstance(drop, tuple):
                self._move_many(*drop)
            elif isinstance(self.sel, po.ScanPicture):
                self._moved(drop)
        finally:
            self._now = False
            self.view.canvas.let_go()

    def _page_without(self, item) -> tuple:
        """The page under a picture (for the drag: the picture isn't seen twice): (its look, where) or (None, None)."""
        try:
            one = fitz.open()
            one.insert_pdf(self.session.doc, from_page=item.page, to_page=item.page, annots=False, links=False)
            same = next(i for i in pe.images(one, 0) if fitz.Rect(i.rect) == fitz.Rect(item.rect) and
                        (i.width, i.height) == (item.width, item.height))
            pe._remove_one(one, same)
            z = self.view.zoom_factor() * max(1.0, self.view.canvas.devicePixelRatioF())
            r = fitz.Rect(item.rect) & one[0].rect
            clip = (r * one[0].rotation_matrix * fitz.Matrix(z, z)).irect
            pix = one[0].get_pixmap(matrix=fitz.Matrix(z, z), clip=fitz.Rect(clip) * ~fitz.Matrix(z, z), alpha=False)
            img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
            there = fitz.Rect(pix.irect) * ~fitz.Matrix(z, z) * one[0].derotation_matrix
            there.normalize()
            one.close()
            return QPixmap.fromImage(img), there
        except Exception:  # noqa: BLE001 – (then the old one stays in sight until it is dropped)
            return None, None

    def _look_ready(self, item):
        got = getattr(self, "_look_done", None)
        return got[1] if got is not None and got[0] is item else None

    @staticmethod
    def _newest(found: list, part=None):
        """The picture put on the page last – or the one that was this part of the scan (31 Dec 2026: what lies on a border is put
        down after it)."""
        uid = part.thing.uid if part is not None and po._exact(part) else ""
        return next((i for i in reversed(found) if uid and i.part == uid), found[-1])

    def _select_newest(self, at=None, part=None) -> None:
        """The picture put on the page last (a lifted thing) is selected – or the one that lies `at` this place (30 Dec: a turned
        one keeps its place in the pile, so it isn't the last)."""
        try:
            found = pe.images(self.session.doc, self.view.pno)
        except Exception:  # noqa: BLE001
            return
        if at is not None:
            found = [i for i in found if all(abs(a - b) < 1.5 for a, b in zip(i.rect, at))] or found
        if found:
            self._select(self._newest(found, part), apply=False)

    def _lift_object(self) -> None:
        """Lift as object: the selected thing becomes a picture of its own where it lies – only its ink, no paper."""
        item = self.sel
        if not self.session or not isinstance(item, po.ScanPicture):
            return
        ready = self._look_ready(item)
        if self._change(lambda: po.move_scan_picture(self.session.doc, item, item.rect, ready=ready), "Lifted", [item]):
            self._select_newest(part=item)
            self.result.msg.setText("It is an object of its own now – drag, resize, turn or delete it. Press Save to keep it.")

    def _angle_typed(self) -> None:
        item = self.sel
        if not self.session or not self.view.canvas.turnable:
            return
        had = po.picture_angle(self.session.doc, item) if isinstance(item, pe.ImageItem) else 0.0
        by = self.i_angle.value() - had
        if abs((by + 180) % 360 - 180) >= 0.05:
            self._turned(by)

    def _turned(self, degrees: float) -> None:
        """The selection turned by any angle (its round handle, or the Angle box)."""
        item, doc = self.sel, self.session.doc if self.session else None
        if doc is None or not isinstance(item, (pe.ImageItem, po.ScanPicture)):
            return
        ready = self._look_ready(item)

        def work():
            it = item
            if isinstance(it, po.ScanPicture):
                po.move_scan_picture(doc, it, it.rect, ready=ready)
                it = self._newest(pe.images(doc, it.page), it)
            placed.append(po.rotate_picture(doc, it, degrees))
        placed: list = []
        if self._change(work, "Turned", [item]) and placed:
            self._select_newest(placed[0])

    def eventFilter(self, obj, e):
        """Phase 68: keys on the page (and in the "On this page" list) act on the selection."""
        from PySide6.QtCore import QEvent
        t = e.type()
        if t == QEvent.Resize and obj is getattr(self, "props_card", None):
            QTimer.singleShot(0, lambda: shiboken6.isValid(self) and self.session and self._list_height())
            return False
        if t == QEvent.Leave and getattr(self, "obj_list", None) is not None and obj is self.obj_list.viewport():
            self._row_pointed(None)
            return False
        if obj is getattr(self, "tabs_row", None):
            if t == QEvent.Resize:
                self._tabs_fit()                      # (Phase 109.5: the ▾ when not every tab fits)
            return False
        if obj is getattr(self, "t_text", None):             # Phase 133A: a curved text is typed in the panel
            if t == QEvent.KeyPress and isinstance(self.sel, pe.TextBlock) and self.sel.curve:
                if e.key() in (Qt.Key_Return, Qt.Key_Enter):
                    self._apply_text()
                    return True
                if e.key() == Qt.Key_Escape:
                    self._cancel_text()
                    return True
            return super().eventFilter(obj, e)
        if t not in (QEvent.ShortcutOverride, QEvent.KeyPress) or obj not in (self.view.canvas, self.obj_list):
            return super().eventFilter(obj, e)
        k, mods = e.key(), e.modifiers()
        ctrl = bool(mods & Qt.ControlModifier)
        has = bool(self.multi) or (self.sel is not None and not isinstance(self.sel, tuple))
        arrows = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}
        mine = (k in (Qt.Key_Delete, Qt.Key_Backspace) and has) or (k in arrows and has and obj is self.view.canvas) \
            or (k in (Qt.Key_Delete, Qt.Key_Backspace) and obj is self.obj_list and bool(self.obj_list.selectedItems())) \
            or (ctrl and k in (Qt.Key_C, Qt.Key_D) and has) or (ctrl and k == Qt.Key_V and self._clip) \
            or (ctrl and k == Qt.Key_G and len(self.multi) > 1) \
            or (ctrl and k == Qt.Key_A and obj is self.view.canvas and self.session is not None) \
            or (k == Qt.Key_Escape and (has or self._cropping or self._picking)) \
            or (self._cropping and (k in (Qt.Key_Return, Qt.Key_Enter) or (ctrl and k == Qt.Key_Z)))
        if not mine:
            return super().eventFilter(obj, e)
        if t == QEvent.ShortcutOverride:
            e.accept()                                # (the app's own Ctrl+V / Ctrl+D don't take these)
            return True
        self._finish_drop()
        if self._cropping and k in (Qt.Key_Return, Qt.Key_Enter):
            self._apply_crop()
            return True
        if self._cropping and ctrl and k == Qt.Key_Z:  # (Phase 72: a crop started by mistake – Ctrl+Z leaves it)
            self._end_crop()
            return True
        if k in (Qt.Key_Delete, Qt.Key_Backspace):
            self._delete_selection()
        elif k in arrows:
            step = 10.0 if mods & Qt.ShiftModifier else 1.0
            self._nudge(arrows[k][0] * step, arrows[k][1] * step)
        elif k == Qt.Key_C:
            self._copy()
        elif k == Qt.Key_V:
            self._paste()
        elif k == Qt.Key_D:
            self._duplicate()
        elif k == Qt.Key_G:                             # (Phase 133A: with nothing selected Ctrl+G goes to a page)
            if mods & Qt.ShiftModifier:
                self._ungroup()
            elif not self._is_group():
                self._group()
        elif k == Qt.Key_A:
            self._select_all()
        elif k == Qt.Key_Escape:
            if self._picking:                           # Phase 109.5: Esc stops copying a look (the text stays)
                self.stop_painting()
            elif self._cropping:
                self._end_crop()
                self.result.msg.setText("")
            elif not self._step_out():
                self._select(None, apply=False)
        return True

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Delete and (po.is_object(self.sel) or self.multi):
            self._delete_selection()
        else:
            super().keyPressEvent(e)

    # ------------------------------------------------------------- pages (Phase 34)
    def page_change(self, done: str, fn, select=None) -> bool:
        """Run one page change of the session (`fn` returns the new page order, or None = nothing changed), then
        show the result: the view follows the pages, the thumbnails are updated, `select(order)` picks the
        pages to select afterwards. One Undo step."""
        if not self.session:
            return False
        self._end_crop()
        if self._pending():
            self._apply_text()
        try:
            order = fn()
        except Exception as e:  # noqa: BLE001
            self.result.fail(str(e) or "That didn't work")
            return False
        if order is None:
            return False
        self._edited = {}                         # (it remembers text by page number – those just changed)
        rows = [r for r in (select(order) if select else []) if 0 <= r < len(order)]
        new_of = {o: i for i, o in enumerate(order) if o >= 0}
        cur = rows[0] if rows else new_of.get(self.view.pno, max(0, min(self.view.pno, len(order) - 1)))
        self.view.set_doc(self.session.doc, cur)
        self._select(None, apply=False)
        self.pages.refresh(select=rows)
        self._update_buttons()
        self.result.clear()
        self.result.msg.setText(f"{done} – press Save to keep it.")
        self._offer_undo()
        return True

    def open_source(self, path: str):
        """A file whose pages are inserted: PDFs ask for their password here; other files are converted later."""
        if path.lower().endswith(".pdf"):
            doc, _pw = open_with_password(self, path, need="modify")
            return doc
        return path

    def insert_files(self, paths: list[str], at: int, replace: list[int] | None = None, what: str = ""):
        """Insert the pages of these files in front of page `at` (replacing the pages `replace`), as one Undo step.
        Word, Excel, PowerPoint and web pages are converted in the background first."""
        s = self.session
        if not s or not paths:
            return
        ready = []
        for p in paths:
            got = self.open_source(p)
            if got is None:                       # password cancelled
                for d in ready:
                    if not isinstance(d, str):
                        d.close()
                return
            ready.append(got)

        def convert():
            return [pt.to_pdf(d) if isinstance(d, str) else d for d in ready]

        def ok(docs):
            try:
                if self.session is not s:
                    self.result.fail("The document was closed – nothing was inserted.")
                    return
                if len(docs) == 1:
                    src = docs[0]
                else:
                    src = fitz.open()
                    for d in docs:
                        src.insert_pdf(d)
                k = src.page_count
                gone = sorted(replace or [])
                from .page_panel import _ranges
                pages = f"{k} {what + ' ' if what else ''}page{'s' if k != 1 else ''}"
                if gone:
                    msg = f"Replaced page{'s' if len(gone) > 1 else ''} {_ranges(gone, ', ')} with {pages}"
                else:
                    msg = (f"Inserted {pages} as page {at + 1}" if k == 1 else
                           f"Inserted {pages} as pages {at + 1}–{at + k}")
                self.page_change(msg, lambda: s.insert_doc(src, at, gone),
                                 lambda order: [i for i, o in enumerate(order) if o < 0])
                if src not in docs:
                    src.close()
            finally:
                for d in docs:
                    d.close()

        def bad(msg):
            for d in ready:
                if not isinstance(d, str):
                    d.close()
            self.result.fail(f"Couldn't read the file: {msg}")
        if all(not isinstance(d, str) for d in ready):
            ok(ready)                             # PDFs: at once
        else:
            self.result.busy("Converting the file…")
            run_in_thread(convert, ok, bad)

    def scan_into(self, replace: bool = False):
        """Insert pages from the scanner (Scan & enhance opens in its "into this document" mode) – after the
        selected page, or replacing the selected pages (a signed page, say)."""
        s = self.session
        if not s:
            return
        rows = self.pages.selected()
        if replace and not rows:
            return
        if self._pending():
            self._apply_text()
        at = rows[0] if replace else self.pages.insert_at()
        back = "pages" if self.organising else "edit"

        def done(path):
            self.pg.show_tool(back)
            if self.session is not s:
                QMessageBox.information(self, "Scan", "The document was closed – the scanned pages are not inserted.")
                return
            self.insert_files([path], at, rows if replace else [], what="scanned")

        scan = self.pg.show_tool("scan")
        scan.start_insert(os.path.basename(s.path), at, done, lambda: self.pg.show_tool(back),
                          rows if replace else None)

    def set_organise(self, on: bool, page: int | None = None):
        """Organise pages = the same document with its pages filling the window; back = editing page `page`."""
        from .page_panel import GRID, STRIP
        if on:
            self._end_crop()
        if on and self._pending():
            self._apply_text()
        changed = on != self.organising
        self.organising = on
        self.pages.set_mode(GRID if on else STRIP)
        self.pages.setVisible(on or self.pages_b.isChecked())
        for w in (self.view, self.props_card):
            w.setVisible(not on)
        self.pages_b.setEnabled(not on)
        self.set_header("pages" if on else "edit")
        if on:
            self.scan_bar.hide()
            self.pages.list.setFocus()
        else:
            if changed:
                self.split.setSizes([165 if self.pages.isVisible() else 0, 800, 320])
            if page is not None:
                self.view.go(page)
            self._update_scan_bar()
        self.pg.mark_tool("pages" if on else "edit")

    def _toggle_pages(self, on: bool):
        self.pages.setVisible(on or self.organising)
        if on:
            self.pages.refresh()
        self.s.pdf_page_panel = on
        try:
            from .. import config
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass


# ============================================================================ merge
class _RowTable(QTableWidget):
    """Phase 101: rows dragged into a new order (whole rows, every cell with them); files dropped from outside are
    handed to `files_dropped`."""
    files_dropped = Signal(list)
    rows_moved = Signal()

    def __init__(self, rows: int, cols: int, parent=None):
        super().__init__(rows, cols, parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDropIndicatorShown(True)
        self.setDragDropOverwriteMode(False)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.source() is self:
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls() or e.source() is self:
            e.acceptProposedAction()
            super().dragMoveEvent(e)

    def dropEvent(self, e):
        if e.source() is not self:
            if e.mimeData().hasUrls():
                self.files_dropped.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])
                e.acceptProposedAction()
            return
        rows = sorted({i.row() for i in self.selectedIndexes()})
        if not rows:
            return
        at = self.rowAt(int(e.position().y()))
        if at < 0:
            at = self.rowCount()
        elif self.dropIndicatorPosition() == QAbstractItemView.BelowItem:
            at += 1
        self.move_rows(rows, at)
        e.setDropAction(Qt.IgnoreAction)              # (moved here – Qt must not remove the dragged rows itself)
        e.accept()

    def move_rows(self, rows: list[int], at: int) -> None:
        taken = [[self.takeItem(r, c) for c in range(self.columnCount())] for r in rows]
        for r in reversed(rows):
            self.removeRow(r)
        at -= sum(1 for r in rows if r < at)
        for k, cells in enumerate(taken):
            self.insertRow(at + k)
            for c, it in enumerate(cells):
                if it is not None:
                    self.setItem(at + k, c, it)
        from PySide6.QtCore import QItemSelection, QItemSelectionModel
        sel = QItemSelection(self.model().index(at, 0), self.model().index(at + len(taken) - 1,
                                                                           self.columnCount() - 1))
        self.selectionModel().select(sel, QItemSelectionModel.ClearAndSelect)     # (the moved rows stay picked)
        self.setCurrentCell(at, 0, QItemSelectionModel.NoUpdate)
        self.rows_moved.emit()


class MergeTool(Tool):
    key = "merge"
    FILTER = ("PDF, pictures, documents (*.pdf *.png *.jpg *.jpeg *.webp *.heic *.bmp *.tif *.tiff *.gif *.docx "
              "*.doc *.odt *.rtf *.xlsx *.xls *.ods *.csv *.pptx *.ppt *.odp *.epub *.xps *.oxps *.txt *.html *.htm "
              "*.svg *.cbz *.fb2 *.mobi);;All files (*)")
    C_FILE, C_PAGES, C_TOTAL, C_TYPE = range(4)
    PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".heic", ".bmp", ".tif", ".tiff", ".gif")

    def __init__(self, page):
        super().__init__(page)
        from .style_bar import EmptyHint
        self.table = _RowTable(0, 4)                 # Phase 101: rows dragged into order, files dropped in
        self.table.setHorizontalHeaderLabels(["File", "Pages (e.g. 1-3, 7 – empty = all)", "Total pages", "Type"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.files_dropped.connect(self.add_files)
        self.table.itemChanged.connect(self._check_range)
        self.table.model().rowsInserted.connect(lambda *_a: self._can_merge())
        self.table.model().rowsRemoved.connect(lambda *_a: self._can_merge())
        EmptyHint.install(self.table, "Drop files here – PDFs, pictures, Word, Excel, PowerPoint … – or press "
                                      "Add files…\nDrag the rows to change their order.")
        self.setAcceptDrops(True)
        row = QHBoxLayout()
        for text, icon, fn in (("Add files…", "plus", self._add_dialog), ("Remove", "minus", self._remove),
                               ("Up", "arrow-up", lambda: self._move(-1)), ("Down", "arrow-down", lambda: self._move(1)),
                               ("Clear all", "playlist-remove", self._clear_all)):
            b = QPushButton(theme.icon(icon), text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        self.bookmarks = QCheckBox("Add a bookmark for each file")
        self.bookmarks.setChecked(True)
        self.out = FileField("Save the merged PDF as…", mode="save")
        self.go = QPushButton(theme.icon("set-merge", "ON_ACCENT"), "Merge", objectName="primary")
        self.go.clicked.connect(self._run)
        self.need = QLabel("Add at least 2 files", objectName="hint")     # (beside the greyed Merge button)
        bottom = QHBoxLayout()
        bottom.addWidget(self.bookmarks)
        bottom.addStretch()
        bottom.addWidget(self.need)
        bottom.addWidget(self.go)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addLayout(row)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.out)
        lay.addLayout(bottom)
        lay.addWidget(self.result)
        self._can_merge()

    def _can_merge(self) -> None:
        enough = self.table.rowCount() >= 2
        self.go.setEnabled(enough)
        self.need.setVisible(not enough)

    @classmethod
    def page_count(cls, path: str) -> str:
        """The number of pages – "1" for a picture, "🔒" for a PDF with an open password, "–" when only known
        after converting (Word, Excel …)."""
        ext = os.path.splitext(path)[1].lower()
        if ext in cls.PICTURES:
            return "1"
        if ext in (".pdf", ".xps", ".oxps", ".epub", ".cbz", ".fb2", ".mobi", ".svg"):
            try:
                with fitz.open(path) as d:
                    return "🔒" if d.needs_pass else str(d.page_count)
            except Exception:  # noqa: BLE001
                return "?"
        return "–"

    def _check_range(self, it) -> None:
        """The Pages cell: said plainly when a range doesn't fit the file (checked again when merging)."""
        if it is None or it.column() != self.C_PAGES:
            return
        tot = self.table.item(it.row(), self.C_TOTAL)
        n = int(tot.text()) if tot is not None and tot.text().isdigit() else 0
        bad = ""
        if n and it.text().strip():
            try:
                pt.parse_ranges(it.text(), n)
            except pt.PdfError as e:
                bad = str(e)
        self.table.blockSignals(True)
        it.setForeground(QColor(theme.ERR) if bad else QColor(theme.TEXT))
        it.setToolTip(bad or (f"Pages 1–{n}" if n else ""))
        self.table.blockSignals(False)

    def add_files(self, paths):
        paths = [p for p in paths if p]
        was_empty = self.table.rowCount() == 0
        self.table.blockSignals(True)
        try:
            for p in paths:
                r = self.table.rowCount()
                self.table.insertRow(r)
                it = QTableWidgetItem(os.path.basename(p))
                it.setData(Qt.UserRole, p)
                it.setToolTip(os.path.normpath(p))
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r, self.C_FILE, it)
                self.table.setItem(r, self.C_PAGES, QTableWidgetItem(""))
                n = QTableWidgetItem(self.page_count(p))
                n.setFlags(n.flags() & ~Qt.ItemIsEditable)
                n.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(r, self.C_TOTAL, n)
                t = QTableWidgetItem(os.path.splitext(p)[1].upper().lstrip("."))
                t.setFlags(t.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(r, self.C_TYPE, t)
        finally:
            self.table.blockSignals(False)
        if paths and (not self.out.path or (was_empty and self.out.path == getattr(self, "_auto_out", None))):
            self._auto_out = pt.out_path(paths[0], "_merged")          # named after the first file
            self.out.set(self._auto_out, emit=False)
        if paths:
            self.result.clear()
        self._can_merge()

    def open_path(self, path):
        self.add_files([path])

    def _add_dialog(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "Files to merge", last_folder(), self.FILTER)
        remember_folder(ps)
        self.add_files(ps)

    def _remove(self):
        for r in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(r)
        self._emptied()

    def _clear_all(self):
        self.table.setRowCount(0)
        self._emptied()
        self.result.clear()

    def _emptied(self):
        if self.table.rowCount() == 0 and self.out.path == getattr(self, "_auto_out", None):
            self.out.set("", emit=False)                # the name came from a file that's gone from the list
        self._can_merge()

    def _move(self, d):
        r = self.table.currentRow()
        t = r + d
        if r < 0 or not 0 <= t < self.table.rowCount():
            return
        for c in range(self.table.columnCount()):
            a, b = self.table.takeItem(r, c), self.table.takeItem(t, c)
            self.table.setItem(r, c, b)
            self.table.setItem(t, c, a)
        self.table.selectRow(t)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_files([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def _run(self):
        items = [(self.table.item(r, 0).data(Qt.UserRole), (self.table.item(r, 1).text() or "").strip())
                 for r in range(self.table.rowCount())]
        if len(items) < 2 or not self.out.path:
            self.result.fail("Add at least 2 files and choose where to save.")
            return
        out = self.out.path if self.out.path.lower().endswith(".pdf") else self.out.path + ".pdf"
        bm = self.bookmarks.isChecked()
        full = []
        for path, rng in items:
            pw = password_for(self, path, "modify")
            if pw is None:
                return
            full.append((path, rng, pw))
        self.job("merge", lambda p: (f"Merged {len(items)} file(s) into {os.path.basename(p)}", [p]), self.go,
                 determinate=True, items=full, out=out, bookmarks=bm)


# ============================================================================ split
class SplitTool(Tool):
    key = "split"

    def __init__(self, page):
        super().__init__(page)
        self.file = FileField()
        self.info = QLabel("", objectName="hint")
        self.use_file(self.file, self._info)
        self.r_ranges = QRadioButton("Page ranges")
        self.ranges = QLineEdit(placeholderText="1-3, 4-10, 11-   (each range becomes a file)")
        self.r_every = QRadioButton("Every")
        self.every = QSpinBox(minimum=1, maximum=10000, value=2, suffix=" pages")
        self.r_single = QRadioButton("One file per page")
        self.r_bm = QRadioButton("One file per bookmark (chapter)")
        self.r_size = QRadioButton("Files of at most")
        self.size = QDoubleSpinBox(minimum=0.1, maximum=2000, value=10, suffix=" MB")
        self.r_ranges.setChecked(True)
        g = QGridLayout()
        g.addWidget(self.r_ranges, 0, 0)
        g.addWidget(self.ranges, 0, 1)
        g.addWidget(self.r_every, 1, 0)
        g.addWidget(self.every, 1, 1, Qt.AlignLeft)
        g.addWidget(self.r_single, 2, 0, 1, 2)
        g.addWidget(self.r_bm, 3, 0, 1, 2)
        g.addWidget(self.r_size, 4, 0)
        g.addWidget(self.size, 4, 1, Qt.AlignLeft)
        g.setColumnStretch(1, 1)
        self.out = FileField("Folder for the new files (empty = next to the PDF)", mode="folder")
        self.go = QPushButton(theme.icon("call-split", "ON_ACCENT"), "Split", objectName="primary")
        self.go.clicked.connect(self._run)
        self.why = QLabel("", objectName="hint")            # Phase 101: why Split is greyed, said beside it
        self._pages = self._chapters = 0
        for r in (self.r_ranges, self.r_every, self.r_single, self.r_bm, self.r_size):
            r.toggled.connect(lambda _on: self._sync())
        self.ranges.textChanged.connect(lambda _t: self._sync())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(self.info)
        box = QGroupBox("How to split")
        box.setLayout(g)
        lay.addWidget(box)
        lay.addWidget(self.out)
        grow = QHBoxLayout()
        grow.addStretch()
        grow.addWidget(self.why)
        grow.addWidget(self.go)
        lay.addLayout(grow)
        lay.addWidget(self.result)
        lay.addStretch()
        self._sync()

    def open_path(self, path):
        self.file.set(path)

    def _info(self, p):
        self._pages = self._chapters = 0
        if p:
            try:
                mine = self.open_doc(p)                 # (30 Dec: pages added or taken out in Edit, not saved yet)
                d = mine.doc if mine is not None else fitz.open(p)
                self._pages = d.page_count
                self._chapters = len([t for t in d.get_toc() if t[0] == 1])
                self.info.setText(f"{d.page_count} pages · {human_size(os.path.getsize(p))} · "
                                  f"{self._chapters} chapter bookmarks")
            except Exception:  # noqa: BLE001
                self.info.setText("")
        else:
            self.info.setText("")
        has_bm = bool(self._chapters) or not p
        self.r_bm.setEnabled(has_bm)
        self.r_bm.setToolTip("" if has_bm else "This PDF has no bookmarks")
        if not has_bm and self.r_bm.isChecked():
            self.r_ranges.setChecked(True)
        self._sync()

    def _sync(self) -> None:
        """Phase 101: only the chosen way's box is active; Split rests (and says why) while the ranges are empty or
        don't fit the PDF."""
        self.ranges.setEnabled(self.r_ranges.isChecked())
        self.every.setEnabled(self.r_every.isChecked())
        self.size.setEnabled(self.r_size.isChecked())
        why = ""
        if self.r_ranges.isChecked():
            text = self.ranges.text().strip()
            if not text:
                why = "Type the page ranges, e.g. 1-3, 4-10"
            elif self._pages:
                try:
                    pt.parse_ranges(text, self._pages)
                except pt.PdfError as e:
                    why = str(e)
        self.why.setText(why)
        self.why.setStyleSheet(f"color: {theme.ERR};" if why and self.ranges.text().strip() else "")
        self.go.setEnabled(not why)

    def _run(self):
        p = self.file.path
        if not os.path.isfile(p):
            self.result.fail("Choose a PDF first.")
            return
        mode, value = ("ranges", self.ranges.text()) if self.r_ranges.isChecked() else \
            ("every", str(self.every.value())) if self.r_every.isChecked() else \
            ("single", "") if self.r_single.isChecked() else ("bookmarks", "") if self.r_bm.isChecked() else \
            ("size", str(self.size.value()))
        out = self.out.path or os.path.join(os.path.dirname(p), os.path.splitext(os.path.basename(p))[0] + " – split")
        pw = password_for(self, p, "modify")
        if pw is None:
            return
        self.job("split", lambda files: (f"Made {len(files)} file(s) in {os.path.normpath(out)}", files), self.go,
                 path=p, out_dir=out, mode=mode, value=value, password=pw)


# ============================================================================ compress
class CompressTool(Tool):
    key = "compress"

    def __init__(self, page):
        super().__init__(page)
        self.file = FileField()
        self.info = QLabel("", objectName="hint")
        self.use_file(self.file, lambda p: self.info.setText(f"Now: {human_size(os.path.getsize(p))}" if p else ""))
        self.level = QComboBox()
        for k, (label, _d, _q_) in pt.COMPRESS_LEVELS.items():
            self.level.addItem(label, k)
        self.level.setCurrentIndex(1)
        self.gray = QCheckBox("Black && white (much smaller for scanned documents)")
        self.go = QPushButton(theme.icon("zip-box-outline", "ON_ACCENT"), "Compress", objectName="primary")
        self.go.clicked.connect(self._run)
        self.space_b = QPushButton(theme.icon("chart-donut"), "Where the space goes")   # Phase 79
        self.space_b.setToolTip("Where the space goes")
        self.space_b.clicked.connect(self.space)
        self.space_t = QTreeWidget()
        self.space_t.setHeaderLabels(["What", "Size", "Share"])
        self.space_t.setRootIsDecorated(False)
        self.space_t.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.space_t.setMaximumHeight(230)
        self.space_t.hide()
        f = QFormLayout()
        f.addRow("Quality", self.level)
        f.addRow("", self.gray)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(self.info)
        lay.addLayout(f)
        lay.addWidget(moved_to_help())
        brow = QHBoxLayout()
        brow.addStretch(1)
        brow.addWidget(self.space_b)
        brow.addWidget(self.go)
        lay.addLayout(brow)
        lay.addWidget(self.space_t)
        lay.addWidget(self.result)
        lay.addStretch()
        self.file.changed.connect(lambda _p: (self.space_t.clear(), self.space_t.hide()))

    def open_path(self, path):
        self.file.set(path)

    def space(self):
        """Phase 79: the file's bytes by kind (udp/pdf_pages.space_report) – what Compress can shrink."""
        p = self.file.path
        if not os.path.isfile(p):
            self.result.fail("Choose a PDF first.")
            return
        pw = password_for(self, p)
        if pw is None:
            return

        def done(rep):
            self.space_b.setEnabled(True)
            self.space_t.clear()
            total = max(1, rep["total"])
            for _k, label, size, count in rep["rows"]:
                it = QTreeWidgetItem([label + (f"  ({count})" if count else ""), human_size(size),
                                      f"{size * 100 / total:.0f} %"])
                it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
                it.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
                self.space_t.addTopLevelItem(it)
            self.space_t.show()
            top = rep["rows"][0][1] if rep["rows"] else ""
            self.result.done(f"{human_size(rep['total'])} in all – most of it: {top}", [])

        def fail(msg):
            self.space_b.setEnabled(True)
            self.result.fail(msg)
        self.space_b.setEnabled(False)
        self.result.busy("Looking inside the file…")
        run_in_thread(lambda: pdf_jobs.run("space_report", path=p, password=pw), done, fail)

    def _run(self):
        p = self.file.path
        if not os.path.isfile(p):
            self.result.fail("Choose a PDF first.")
            return
        out = self.default_out(p, "_compressed")
        lvl, gray = self.level.currentData(), self.gray.isChecked()

        def text(res):
            b, a = res
            pct = (1 - a / b) * 100 if b else 0
            if a >= b:
                return (f"This PDF is already as small as it gets ({human_size(b)}) – nothing to gain.", [out])
            return (f"{human_size(b)} → {human_size(a)} (−{pct:.0f}%) · {os.path.basename(out)}", [out])
        pw = password_for(self, p, "modify")
        if pw is None:
            return
        self.job("compress", text, self.go, busy="Compressing…", path=p, out=out, level=lvl, grayscale=gray,
                 password=pw)


# ============================================================================ from PDF
class FromPdfTool(Tool):
    key = "from"
    FORMATS = [("Word document (.docx) – editable", "docx"), ("Excel workbook (.xlsx) – tables", "xlsx"),
               ("PowerPoint (.pptx) – editable text", "pptx"), ("PowerPoint (.pptx) – exact look", "pptx_img"),
               ("Pictures (.png, one per page)", "png"), ("Pictures (.jpg, one per page)", "jpg"),
               ("Plain text (.txt)", "txt"),
               ("Web page (.html) – exact look", "html"),                        # Phase 79
               ("Web page (.html) – text that reflows (phones, websites)", "html_flow"),
               ("Rich Text (.rtf) – WordPad, Word, LibreOffice", "rtf")]

    LAYOUTS = [("Automatic", "auto", "Exact layout for pages with a background and a table, columns or a border; the rest flows."),
               ("Exact layout", "exact", "Looks like the PDF. The text can be edited, but doesn't move on to the next line."),
               ("Editable text (flowing)", "flow", "Text wraps and moves down as you type; complex pages may shift a little.")]
    EXT = {"docx": ".docx", "xlsx": ".xlsx", "pptx": ".pptx", "pptx_img": ".pptx", "png": "", "jpg": "",
           "html": ".html", "html_flow": ".html", "rtf": ".rtf", "txt": ".txt"}       # ("": a folder of pictures)

    def __init__(self, page):
        super().__init__(page)
        self.file = FileField()
        self.use_file(self.file, lambda _p: self._auto_out())
        self.fmt = QComboBox()
        for label, v in self.FORMATS:
            self.fmt.addItem(label, v)
        self.fmt.currentIndexChanged.connect(lambda _i: self._auto_out())
        self.pages = QLineEdit(placeholderText="all pages   (or e.g. 1-3, 5)")
        self.dpi = QSpinBox(minimum=50, maximum=600, value=150, suffix=" dpi")
        # Phase 101: where the result goes – the automatic name next to the PDF, which you can change
        self.out = FileField("Save as… (next to the PDF)", mode="save", closable=False)
        self.out.changed.connect(self._out_changed)
        self._auto: str | None = None
        self.read_scans = QCheckBox("Read scanned pages (OCR)")
        self.read_scans.setChecked(True)
        self.read_scans.setToolTip("Scanned pages become real text")
        # Phase 133: how the page goes to Word (udp/docx_layout.py)
        self.layout_mode = QComboBox()
        for label, v, _note in self.LAYOUTS:
            self.layout_mode.addItem(label, v)
        self.layout_mode.setToolTip("How the page is rebuilt in Word")
        self.layout_note = QLabel("", objectName="hint", wordWrap=True)
        self.layout_mode.currentIndexChanged.connect(lambda i: self.layout_note.setText(self.LAYOUTS[i][2]))
        self.layout_note.setText(self.LAYOUTS[0][2])
        self.go = QPushButton(theme.icon("file-export-outline", "ON_ACCENT"), "Convert", objectName="primary")
        self.go.clicked.connect(self._run)
        f = QFormLayout()
        f.addRow("Convert to", self.fmt)
        f.addRow("Layout", self.layout_mode)
        f.addRow("", self.layout_note)
        f.addRow("", self.read_scans)
        f.addRow("Pages", self.pages)
        f.addRow("Picture resolution", self.dpi)
        f.addRow("Save as", self.out)
        self._form = f
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addLayout(f)
        lay.addWidget(moved_to_help())
        lay.addWidget(self.go, 0, Qt.AlignRight)
        lay.addWidget(self.result)
        lay.addStretch()
        self._auto_out()

    def open_path(self, path):
        self.file.set(path)

    def _out_changed(self, p: str) -> None:
        if p and p != self._auto:
            self._auto = None                            # (your own choice from now on)
        elif not p:
            self._auto = ""
            self._auto_out()

    def _auto_out(self) -> None:
        """The Save as row follows the PDF and the format until you change it yourself."""
        fmt = self.fmt.currentData()
        for w in (self.layout_mode, self.layout_note, self.read_scans):
            self._form.setRowVisible(w, fmt == "docx")
        self._form.setRowVisible(self.dpi, fmt in ("png", "jpg", "pptx_img"))
        self.out.mode = "folder" if fmt in ("png", "jpg") else "save"
        p = self.file.path
        if self._auto is None and self.out.path:
            return                                       # (chosen by you: kept)
        if not p or not os.path.isfile(p):
            self._auto = ""
            self.out.set("", emit=False)
            return
        ext = self.EXT.get(fmt, ".txt")
        self._auto = (os.path.join(os.path.dirname(p), os.path.splitext(os.path.basename(p))[0] + " – pages")
                      if not ext else self.default_out(p, "", ext))
        self.out.set(self._auto, emit=False)

    def _run(self):
        p = self.file.path
        if not os.path.isfile(p):
            self.result.fail("Choose a PDF first.")
            return
        fmt, pages, dpi = self.fmt.currentData(), self.pages.text().strip(), self.dpi.value()
        ext = self.EXT.get(fmt, ".txt")
        out = self.out.path or self._auto or ""
        if ext and out and not out.lower().endswith(ext):
            out += ext
        if not out:
            self.result.fail("Choose where to save it.")
            return
        if os.path.abspath(out).lower() == os.path.abspath(p).lower():
            self.result.fail("That is the PDF itself – choose another name (the original is never written over).")
            return
        pw = password_for(self, p, "copy")
        if pw is None:
            return
        if fmt == "docx":
            name, kw = "pdf_to_docx", dict(path=p, out=out, pages=pages, password=pw,
                                           read_scans=self.read_scans.isChecked(), layout=self.layout_mode.currentData())
        elif fmt == "xlsx":
            name, kw = "pdf_to_xlsx", dict(path=p, out=out, pages=pages, password=pw)
        elif fmt in ("pptx", "pptx_img"):
            name, kw = "pdf_to_pptx", dict(path=p, out=out, editable=fmt == "pptx", pages=pages, password=pw)
        elif fmt in ("png", "jpg"):
            name, kw = "pdf_to_images", dict(path=p, out_dir=out, fmt=fmt, dpi=dpi, pages=pages, password=pw)
        elif fmt in ("html", "html_flow"):                    # Phase 79
            name, kw = "pdf_to_html", dict(path=p, out=out, layout="flow" if fmt == "html_flow" else "exact",
                                           pages=pages, password=pw)
        elif fmt == "rtf":
            name, kw = "pdf_to_rtf", dict(path=p, out=out, pages=pages, password=pw)
        else:
            name, kw = "pdf_to_text", dict(path=p, out=out, pages=pages, password=pw)

        def text(res):
            if self._auto is not None:
                self._auto_out()                         # (the next automatic name: this one exists now)
            if name == "pdf_to_images":
                return f"Saved {len(res)} picture(s) in {os.path.normpath(out)}", res
            if name == "pdf_to_xlsx":
                path_, n = res
                return (f"Saved {os.path.basename(path_)} – {n} table(s)" if n else
                        f"Saved {os.path.basename(path_)} – no tables found, the text is in the “Text” sheet"), [path_]
            return f"Saved {os.path.basename(res)}", [res]
        import threading
        self.job(name, text, self.go, busy="Converting…", stop=threading.Event(), **kw)


# ============================================================================ to PDF
class ToPdfTool(Tool):
    key = "to"

    def __init__(self, page):
        super().__init__(page)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.setAcceptDrops(True)
        add = QPushButton(theme.icon("plus"), "Add files…")
        add.clicked.connect(self._add)
        rem = QPushButton(theme.icon("minus"), "Remove")
        rem.setToolTip("Remove (Del)")
        rem.clicked.connect(self._remove)
        clr = QPushButton(theme.icon("playlist-remove"), "Clear all")
        clr.clicked.connect(self._clear_all)
        # 2.43.1 (the owner: "add feature copy from clipboard"): a picture, copied files, a link or text
        paste = QPushButton(theme.icon("content-paste"), "Paste")
        paste.setToolTip("Paste (Ctrl+V)")
        paste.clicked.connect(self.paste)
        self.paste_b = paste
        from PySide6.QtGui import QShortcut
        QShortcut(QKeySequence.Paste, self, activated=self.paste, context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence.Delete, self.list, activated=self._remove, context=Qt.WidgetShortcut)
        # 2.43.1: the file chosen in the list, shown beside it
        self.preview = QLabel("", alignment=Qt.AlignCenter, wordWrap=True, objectName="hint")
        self.preview.setMinimumWidth(220)
        self.preview.setMinimumHeight(220)
        self.list.currentItemChanged.connect(lambda cur, _prev: self._show_preview(cur))
        self.url = QLineEdit(placeholderText="https://…   a web page to save as PDF")
        addu = QPushButton(theme.icon("web"), "Add web page")
        addu.clicked.connect(self._add_url)
        self.url.returnPressed.connect(self._add_url)
        r1 = QHBoxLayout()
        r1.addWidget(add)
        r1.addWidget(paste)
        r1.addWidget(rem)
        r1.addWidget(clr)
        r1.addStretch()
        r2 = QHBoxLayout()
        r2.addWidget(self.url, 1)
        r2.addWidget(addu)
        self.size = QComboBox()
        for label, v in (("Same as the picture", "fit"), ("A4", "a4"), ("Letter", "letter"), ("Legal", "legal"),
                         ("A3", "a3")):
            self.size.addItem(label, v)
        self.depth = QComboBox()                                 # Phase 79: web capture with depth
        for label, v in (("Only the page itself", 0), ("The page and the pages it links to (same site)", 1),
                         ("… and the pages those link to (2 clicks away)", 2)):
            self.depth.addItem(label, v)
        self.depth.setToolTip("Capture a website")
        self.max_pages = QSpinBox(minimum=1, maximum=200, value=20, suffix=" pages at most")
        # Phase 101: the page limit only means something when linked pages are followed
        self.depth.currentIndexChanged.connect(lambda _i: self.max_pages.setEnabled(bool(self.depth.currentData())))
        self.max_pages.setEnabled(bool(self.depth.currentData()))
        self.pw = QLineEdit(placeholderText="optional – protects the new PDF")
        self.pw.setEchoMode(QLineEdit.Password)
        self.noprint = QCheckBox("Also stop copying and editing")
        self.out = FileField("Save the PDF as…", mode="save")
        self.go = QPushButton(theme.icon("file-import-outline", "ON_ACCENT"), "Create PDF", objectName="primary")
        self.go.clicked.connect(self._run)
        f = QFormLayout()
        f.addRow("Page size for pictures", self.size)
        wr = QHBoxLayout()
        wr.addWidget(self.depth, 1)
        wr.addWidget(self.max_pages)
        f.addRow("Web pages", wr)
        f.addRow("Password", self.pw)
        f.addRow("", self.noprint)
        office = pcv.office_app()
        self.office = QLabel(("Word / Excel / PowerPoint files: converted with " + office) if office else
                             "Word / Excel / PowerPoint files need Microsoft Office or the free LibreOffice.",
                             objectName="hint", wordWrap=True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addLayout(r1)
        # Phase 101 (the owner): short headers over both panes, the empty list says what to do
        from .style_bar import EmptyHint
        EmptyHint.install(self.list, "Drop files here – pictures, Word, Excel, PowerPoint, e-books … – "
                                     "or paste a web address below.")
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(4)
        ll.addWidget(QLabel("Files and web pages", objectName="kicker"))
        ll.addWidget(self.list, 1)
        lr = QSplitter()
        lr.addWidget(left)
        pv = QFrame(objectName="card")
        pvl = QVBoxLayout(pv)
        pvl.addWidget(QLabel("Preview", objectName="kicker"))
        pvl.addWidget(self.preview, 1)
        lr.addWidget(pv)
        lr.setSizes([420, 300])
        lay.addWidget(lr, 1)
        lay.addLayout(r2)
        lay.addWidget(self.office)
        lay.addLayout(f)
        lay.addWidget(self.out)
        lay.addWidget(self.go, 0, Qt.AlignRight)
        lay.addWidget(self.result)

    def _remove(self):
        """The selected files – or, with none selected, the one shown (2.43.1: Remove did nothing then)."""
        items = self.list.selectedItems() or ([self.list.currentItem()] if self.list.currentItem() else [])
        if not items and self.list.count() == 1:
            items = [self.list.item(0)]
        for i in items:
            self.list.takeItem(self.list.row(i))
        self._emptied()
        self._show_preview(self.list.currentItem())

    def _clear_all(self):
        self.list.clear()
        self._emptied()
        self._show_preview(None)
        self.result.clear()

    # ---- 2.43.1: preview and paste
    def _show_preview(self, it):
        self.preview.setPixmap(QPixmap())
        if it is None:
            self.preview.setText("Choose a file in the list to see it here.")
            return
        p = it.data(Qt.UserRole)
        name = os.path.basename(p) or p
        if "://" in p:
            self.preview.setText(f"🌐  A web page\n{p}\n\nSaved as it looks in a browser.")
            return
        ext = os.path.splitext(p)[1].lower()
        pm, note = QPixmap(), ""
        try:
            if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"):
                pm = QPixmap(p)
            elif ext in (".pdf", ".epub", ".xps", ".oxps", ".cbz", ".fb2", ".mobi", ".svg", ".txt", ".html", ".htm"):
                d = fitz.open(p)
                try:
                    n = d.page_count
                    pg = d[0]
                    z = 360 / max(1.0, pg.rect.width)
                    px = pg.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
                    pm = QPixmap.fromImage(QImage(px.samples, px.width, px.height, px.stride,
                                                  QImage.Format_RGB888).copy())
                    note = f"{n} page{'s' if n != 1 else ''}"
                finally:
                    d.close()
        except Exception:  # noqa: BLE001  (a file that can't be shown still converts – or says why)
            pm = QPixmap()
        if pm.isNull():
            kind = {".docx": "Word", ".doc": "Word", ".odt": "Word", ".rtf": "Word", ".xlsx": "Excel", ".xls": "Excel",
                    ".ods": "Excel", ".csv": "Excel", ".pptx": "PowerPoint", ".ppt": "PowerPoint",
                    ".odp": "PowerPoint"}.get(ext)
            self.preview.setText(f"{name}\n\n" + (f"A {kind} file – its pages are made when you press Create PDF."
                                                     if kind else "No preview for this file."))
            return
        w = max(200, self.preview.width() - 16)
        self.preview.setPixmap(pm.scaled(w, max(200, self.preview.height() - 16), Qt.KeepAspectRatio,
                                         Qt.SmoothTransformation))
        self.preview.setToolTip(f"{name}" + (f" · {note}" if note else ""))

    def paste(self):
        """Add what is on the clipboard: copied files, a picture (saved as a PNG in the app's own folder), links,
        or text (an .html file when it was copied with its formatting, else .txt)."""
        from PySide6.QtWidgets import QApplication
        md = QApplication.clipboard().mimeData()
        if md is None or not (md.hasUrls() or md.hasImage() or md.hasText() or md.hasHtml()):
            self.result.msg.setText("There is nothing on the clipboard to make a PDF from – copy a picture, files, "
                                    "a link or some text first.")
            return 0
        if md.hasUrls() and any(u.isLocalFile() for u in md.urls()):
            ps = [u.toLocalFile() for u in md.urls() if u.isLocalFile() and os.path.isfile(u.toLocalFile())]
            self.add_paths(ps)
            return len(ps)
        folder = _pasted_folder()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if md.hasImage():
            img = QApplication.clipboard().image()
            if not img.isNull():
                p = os.path.join(folder, f"Pasted picture {stamp}.png")
                img.save(p, "PNG")
                self.add_paths([p])
                return 1
        text = md.text().strip() if md.hasText() else ""
        links = [w for w in text.split() if re.match(r"https?://\S+$", w)]
        if text and links and len(links) == len(text.split()):
            self.add_paths(links)
            return len(links)
        if md.hasHtml() and md.html().strip():
            p = os.path.join(folder, f"Pasted text {stamp}.html")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(md.html())
            self.add_paths([p])
            return 1
        if text:
            p = os.path.join(folder, f"Pasted text {stamp}.txt")
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(md.text())
            self.add_paths([p])
            return 1
        self.result.msg.setText("There is nothing on the clipboard to make a PDF from – copy a picture, files, a link "
                                "or some text first.")
        return 0

    def _emptied(self):
        if self.list.count() == 0 and self.out.path == getattr(self, "_auto_out", None):
            self.out.set("", emit=False)

    def add_paths(self, paths):
        paths = [p for p in paths if p]
        was_empty = self.list.count() == 0
        for p in paths:
            it = QListWidgetItem(theme.icon("web" if "://" in p else "file-outline"), os.path.basename(p) or p)
            it.setData(Qt.UserRole, p)
            it.setToolTip(p)
            self.list.addItem(it)
        if paths:
            self.list.setCurrentRow(self.list.count() - 1)          # (2.43.1: the file added is shown)
        if paths and (not self.out.path or (was_empty and self.out.path == getattr(self, "_auto_out", None))):
            first = paths[0]
            self._auto_out = pt.out_path(first, "") if "://" not in first else \
                os.path.join(self.s.download_dir, "Web page.pdf")
            self.out.set(self._auto_out, emit=False)
        if paths:
            self.result.clear()

    def open_path(self, path):
        self.add_paths([path])

    def _add(self):
        ps, _ = QFileDialog.getOpenFileNames(self, "Files to turn into a PDF", last_folder(), MergeTool.FILTER)
        remember_folder(ps)
        self.add_paths(ps)

    def _add_url(self):
        u = self.url.text().strip()
        if u:
            if "://" not in u:
                u = "https://" + u
            self.add_paths([u])
            self.url.clear()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.mimeData().hasText():
            e.acceptProposedAction()

    def dropEvent(self, e):
        md = e.mimeData()
        self.add_paths([u.toLocalFile() if u.isLocalFile() else u.toString() for u in md.urls()])

    def _run(self):
        items = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]
        if not items or not self.out.path:
            self.result.fail("Add files or a web page, and choose where to save.")
            return
        out = self.out.path if self.out.path.lower().endswith(".pdf") else self.out.path + ".pdf"
        size, pw, lock = self.size.currentData(), self.pw.text(), self.noprint.isChecked()
        depth = self.depth.currentData() or 0
        if depth:                                                # Phase 79: a part of a website
            if len(items) != 1 or "://" not in items[0]:
                self.result.fail("To capture a website, put just one web page in the list (or choose “Only the "
                                 "page itself”).")
                return
            self.job("web_capture", lambda r: (f"Captured {r[1]} page(s) into {os.path.basename(r[0])}" +
                                               (f" – {r[2]} couldn't be printed" if r[2] else ""), [r[0]]),
                     self.go, busy="Capturing the website…", determinate=True, url=items[0], out=out, depth=depth,
                     max_pages=self.max_pages.value())
            return

        def text(p):
            if pw:
                return f"Created {os.path.basename(p)} (password-protected)", [p]
            d = fitz.open(p)
            n = d.page_count
            d.close()
            return f"Created {os.path.basename(p)} ({n} pages)", [p]
        self.job("any_to_pdf", text, self.go, busy="Creating the PDF…", items=items, out=out, page_size=size,
                 open_password=pw, lock=lock)


# ============================================================================ OCR
class OcrTool(Tool):
    key = "ocr"

    def __init__(self, page):
        super().__init__(page)
        from .. import ocr
        self.ocr = ocr
        self.file = FileField("Choose a scanned PDF or a photo…",
                              "Scans and photos (*.pdf *.png *.jpg *.jpeg *.tif *.tiff *.webp *.bmp);;All files (*)")
        self.use_file(self.file, lambda _p: self._auto_out())
        # Phase 101: where the result goes – the automatic name next to the scan (never the scan itself)
        self.out = FileField("Save as… (next to the scan)", mode="save", closable=False)
        self.out.changed.connect(self._out_changed)
        self._auto: str | None = ""
        self.writing = QComboBox()
        self.writing.addItem("Printed text – 100+ languages (Tesseract)", "printed")
        self.writing.addItem("Handwriting – English letters & digits (PP-OCR)", "handwriting")
        self.writing.setCurrentIndex(max(0, self.writing.findData(self.s.ocr_writing)))
        self.writing.currentIndexChanged.connect(self._writing_changed)
        self.engine = QComboBox()                       # Phase 75: printed text – which engine reads it
        self.engine.addItem("Auto – Tesseract, and PaddleOCR for pages it reads badly (recommended)", "auto")
        self.engine.addItem("Tesseract – quick; best for clean scans; 100+ languages", "tesseract")
        self.engine.addItem("PaddleOCR – for photos of documents (English and Latin-script languages)", "paddle")
        self.engine.setCurrentIndex(max(0, self.engine.findData(getattr(self.s, "ocr_engine", "auto"))))
        self.engine.setToolTip("Reading engine")
        self.engine.currentIndexChanged.connect(self._writing_changed)
        self.review = QCheckBox("Let me check the words it isn't sure about before saving")
        self.review.setChecked(self.s.ocr_review)
        self.straight = QCheckBox("Set crooked, sideways and upside-down pages straight")   # (Phase 91)
        self.straight.setToolTip("Straighten pages")
        self.straight.setChecked(getattr(self.s, "ocr_straighten", True))
        self.spell = QCheckBox("Also flag words that aren't in the English dictionary (catches most misreadings)")
        self.spell.setToolTip("Flag doubtful words")
        self.spell.setChecked(self.s.ocr_spell)
        self.reader = QComboBox()
        self.reader.addItem("Offline engine (PP-OCR) – fast, English letters only, needs checking", "ppocr")
        self.reader.addItem("AI on this PC – free, private, reads words in context (recommended)", "local")
        self.reader.addItem("AI online (Google Gemini, free key) – most accurate; pages are sent to Google", "gemini")
        self.reader.setCurrentIndex(max(0, self.reader.findData(self.s.hw_reader)))
        self.reader.currentIndexChanged.connect(self._writing_changed)
        self.ai_btn = QPushButton(theme.icon("cog-outline"), "AI reader settings…")
        self.ai_btn.clicked.connect(self._ai_settings)
        self.hw_lang = QComboBox()
        for label, v in (("English", "English"), ("Hindi (हिन्दी)", "Hindi"), ("Bengali (বাংলা)", "Bengali"),
                         ("Mixed – English with Hindi / Bengali", "Mixed")):
            self.hw_lang.addItem(label, v)
        self.hw_lang.setCurrentIndex(max(0, self.hw_lang.findData(self.s.hw_language)))
        self.hw_lang.currentIndexChanged.connect(self._writing_changed)
        self.reader_row = QWidget()
        rr = QHBoxLayout(self.reader_row)
        rr.setContentsMargins(0, 0, 0, 0)
        rr.addWidget(self.reader, 1)
        rr.addWidget(self.ai_btn)
        self.hw_note = QLabel("", objectName="hint", wordWrap=True)
        self.langs_label = QLabel("Languages in the document (tick all that appear; each is downloaded once, "
                                  "1–15 MB):")
        self.langs = QListWidget()
        self.langs.setSpacing(2)
        self.langs.setMaximumHeight(170)
        self.langs.itemChanged.connect(lambda _it: self._langs_summary())
        self.lang_filter = QLineEdit(placeholderText="Find a language…")      # Phase 101: 100+ to choose from
        self.lang_filter.setClearButtonEnabled(True)
        self.lang_filter.textChanged.connect(self._filter_langs)
        self.lang_chosen = QLabel("", objectName="hint", wordWrap=True)
        self.out_kind = QComboBox()
        for label, v in (("Searchable PDF – looks exactly the same, text can be searched and copied", "pdf"),
                         ("Editable Word document – paragraphs, sizes, headings", "docx"),
                         ("Plain text", "txt")):
            self.out_kind.addItem(label, v)
        self.out_kind.currentIndexChanged.connect(self._writing_changed)
        self.out_kind.currentIndexChanged.connect(lambda _i: self._auto_out())
        self.quality = QComboBox()
        self.quality.addItem("Fast (small language files)", "fast")
        self.quality.addItem("Best accuracy (bigger files, slower)", "best")
        self.quality.setCurrentIndex(max(0, self.quality.findData(self.s.ocr_quality)))
        self.only_scans = QCheckBox("Skip pages that already have text")
        self.only_scans.setChecked(True)
        self.pages = QLineEdit(placeholderText="all pages")
        self.go = QPushButton(theme.icon("text-recognition", "ON_ACCENT"), "Recognise text", objectName="primary")
        self.go.clicked.connect(self._run)
        self.stop_b = QPushButton(theme.icon("stop"), "Stop")
        self.stop_b.clicked.connect(lambda: self._stop.set())
        self.stop_b.hide()
        self.snip_b = QPushButton(theme.icon("selection-drag"), "Snip from screen")     # Phase 75
        self.snip_b.setToolTip("Text from the screen (Ctrl+Alt+T)")
        self.snip_b.clicked.connect(self._from_screen)
        self.file.layout().insertWidget(2, self.snip_b)   # (Phase 101: another way in – beside Browse…)
        import threading
        self._stop = threading.Event()
        f = self._form = QFormLayout()
        f.addRow("Writing", self.writing)
        f.addRow("Engine", self.engine)
        f.addRow("Reader", self.reader_row)
        f.addRow("Language", self.hw_lang)
        f.addRow("", self.hw_note)
        f.addRow("Result", self.out_kind)
        f.addRow("Save as", self.out)
        f.addRow("Accuracy", self.quality)
        f.addRow("Pages", self.pages)
        f.addRow("", self.only_scans)
        f.addRow("", self.straight)
        f.addRow("", self.review)
        f.addRow("", self.spell)
        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(self.stop_b)
        btns.addWidget(self.go)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addLayout(f)
        lrow = QHBoxLayout()
        lrow.addWidget(self.langs_label, 1)
        lrow.addWidget(self.lang_filter)
        lay.addLayout(lrow)
        lay.addWidget(self.lang_chosen)
        lay.addWidget(self.langs)
        lay.addWidget(moved_to_help())
        lay.addLayout(btns)
        lay.addWidget(self.result)
        lay.addStretch()
        self._fill_langs()
        self._writing_changed()
        self._auto_out()

    # ---- Phase 101: the language list's filter and summary; the Save as row
    def _filter_langs(self, text: str) -> None:
        t = text.strip().lower()
        for i in range(self.langs.count()):
            it = self.langs.item(i)
            it.setHidden(bool(t) and t not in it.text().lower() and t != str(it.data(Qt.UserRole)).lower())

    def _langs_summary(self) -> None:
        names = [self.langs.item(i).text().replace("   ✓ ready", "") for i in range(self.langs.count())
                 if self.langs.item(i).checkState() == Qt.Checked]
        self.lang_chosen.setText("Selected: " + (", ".join(names) if names else "none – English is used"))

    SUFFIX = {"pdf": ("_searchable", ".pdf"), "docx": ("_text", ".docx"), "txt": ("_text", ".txt")}

    def _out_changed(self, p: str) -> None:
        if p and p != self._auto:
            self._auto = None                            # (your own choice from now on)
        elif not p:
            self._auto = ""
            self._auto_out()

    def _auto_out(self) -> None:
        p = self.file.path
        if self._auto is None and self.out.path:
            return
        if not p or not os.path.isfile(p):
            self._auto = ""
            self.out.set("", emit=False)
            return
        suffix, ext = self.SUFFIX.get(self.out_kind.currentData(), ("_text", ".txt"))
        self._auto = self.default_out(p, suffix, ext)
        self.out.set(self._auto, emit=False)

    def _out_for(self, p: str, kind: str) -> str:
        """Where this result goes: your Save as name (with the right ending), else the automatic one."""
        suffix, ext = self.SUFFIX.get(kind, ("_text", ".txt"))
        mine = self.out.path if self._auto is None else ""
        if mine:
            if not mine.lower().endswith(ext):
                mine += ext
            if os.path.abspath(mine).lower() != os.path.abspath(p).lower():
                return mine
        return self.default_out(p, suffix, ext)

    def _from_screen(self):
        from . import screen_text
        screen_text.start(self.window(), self.s)

    def _writing_changed(self, *_a):
        hw = self.writing.currentData() == "handwriting"
        reader, lang = self.reader.currentData(), self.hw_lang.currentData()
        for w in (self.langs, self.langs_label, self.quality):
            w.setEnabled(not hw)
        for w in (self.reader_row, self.hw_lang):
            w.setVisible(hw)
            if self._form.labelForField(w):
                self._form.labelForField(w).setVisible(hw)
        self.engine.setVisible(not hw)                  # (Phase 75: the printed-text engine)
        if self._form.labelForField(self.engine):
            self._form.labelForField(self.engine).setVisible(not hw)
        self.review.setVisible(hw)
        self.spell.setVisible(hw and reader == "ppocr" and lang == "English")
        self.straight.setVisible(not hw and self.out_kind.currentData() == "pdf")   # (Phase 91: the searchable PDF)
        from .. import handwriting
        if hw and not handwriting.available():
            self.hw_note.setText("⚠ The handwriting engine isn't installed yet – run setup.bat again (it adds "
                                 "rapidocr and onnxruntime, about 60–90 MB; nothing else is downloaded). The AI "
                                 "readers need it too: it finds where the lines are.")
        elif hw and reader == "ppocr" and lang != "English":
            self.hw_note.setText("⚠ Hindi and Bengali handwriting need an AI reader – choose “AI on this PC” or "
                                 "“AI online”. (Printed Hindi / Bengali: choose Writing → Printed text.)")
        elif hw and reader == "ppocr":
            self.hw_note.setText("Reads letter shapes without understanding the words: neat writing is read well, "
                                 "fast cursive comes out with many mistakes. For notes like court papers choose an "
                                 "AI reader. Works offline; about 5–20 s per page.")
        elif hw and reader == "local":
            from .. import vlm
            m = vlm.MODELS.get(self.s.ai_model) or vlm.MODELS[vlm.DEFAULT_MODEL]
            ready = vlm.ready(m.key)
            self.hw_note.setText(("" if ready else "⚠ Not downloaded yet – press AI reader settings (one-time "
                                  f"download, about {m.size_gb:.1f} GB). ") +
                                 f"{m.name} runs on this PC (llama.cpp) – the page never leaves your computer; a "
                                 "graphics card is used if there is one. Reads like a person, not perfectly – words "
                                 "it isn't sure of are shown for checking.")
        elif hw:
            ok = bool(self.s.gemini_api_key) and self.s.gemini_consent
            self.hw_note.setText(("" if ok else "⚠ Needs your free key – press AI reader settings. ") +
                                 "Google's Gemini reads handwriting about as well as a careful person, including "
                                 "Hindi and Bengali. Free (a daily limit applies, no card). Each page picture is "
                                 "sent to Google, which may use free-tier data to improve its products – don't "
                                 "use it for papers that must stay confidential.")
        else:
            self.hw_note.setText("Handwritten notes? Choose “Handwriting” – this engine is made for print.")

    def _ai_settings(self) -> bool:
        dlg = AiReaderSettings(self, self.s)
        ok = bool(dlg.exec())
        self._writing_changed()
        return ok

    def _fill_langs(self):
        have = self.ocr.installed_languages()
        chosen = set(self.s.ocr_languages or ["eng"])
        self.langs.blockSignals(True)
        self.langs.clear()
        for name, code in self.ocr.LANGUAGES:
            it = QListWidgetItem(f"{name}" + ("   ✓ ready" if code in have else ""))
            it.setData(Qt.UserRole, code)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if code in chosen else Qt.Unchecked)
            self.langs.addItem(it)
        self.langs.blockSignals(False)
        if hasattr(self, "lang_filter"):
            self._filter_langs(self.lang_filter.text())
            self._langs_summary()

    def open_path(self, path):
        self.file.set(path)

    def _run(self):
        p = self.file.path
        if not os.path.isfile(p):
            self.result.fail("Choose a scan or photo first.")
            return
        langs = [self.langs.item(i).data(Qt.UserRole) for i in range(self.langs.count())
                 if self.langs.item(i).checkState() == Qt.Checked] or ["eng"]
        self.s.ocr_languages = langs
        self.s.ocr_quality = self.quality.currentData()
        from .. import config
        config.save(self.s)
        kind, pages, only, q = self.out_kind.currentData(), self.pages.text().strip(), self.only_scans.isChecked(), \
            self.quality.currentData()
        self.s.ocr_writing = self.writing.currentData()
        self.s.ocr_engine = engine = self.engine.currentData()
        self.s.ocr_review = self.review.isChecked()
        self.s.ocr_spell = self.spell.isChecked()
        self.s.ocr_straighten = straight = self.straight.isChecked()
        self.s.hw_reader = self.reader.currentData()
        self.s.hw_language = self.hw_lang.currentData()
        config.save(self.s)
        pw = password_for(self, p, "modify" if kind == "pdf" else "copy")
        if pw is None:
            return
        if self.writing.currentData() == "handwriting":
            return self._run_handwriting(p, kind, pages, only, pw)
        self._stop.clear()
        self.stop_b.show()
        ocr = self.ocr
        engine_name = {"auto": "Auto", "tesseract": "Tesseract", "paddle": "PaddleOCR"}.get(engine, engine)

        def work():
            missing = [c for c in langs if c not in ocr.installed_languages()]
            for n, c in enumerate(missing):
                ui(lambda c=c: self.result.msg.setText(f"Downloading the {c} language file…"))
                ocr.download_language(c, q, progress=lambda d, t: self.prog(d / t if t else 0))
            ui(lambda: self.result.msg.setText("Recognising text…"))
            ui(lambda: setattr(self.result, "_busy_text", f"Recognising text ({engine_name})"))
            if kind == "pdf":
                out = self._out_for(p, kind)
                return pdf_jobs.run("ocr_pdf", progress=self.prog, stop=self._stop, path=p, out=out, languages=langs,
                                    pages=pages, only_scans=only, password=pw, engine=engine, straighten=straight)
            if kind == "docx":
                out = self._out_for(p, kind)
                return pdf_jobs.run("scan_to_docx", progress=self.prog, stop=self._stop, path=p, out=out,
                                    languages=langs, pages=pages, password=pw, engine=engine), -1
            out = self._out_for(p, kind)
            return pdf_jobs.run("ocr_text", progress=self.prog, stop=self._stop, path=p, out=out, languages=langs,
                                pages=pages,
                                password=pw, engine=engine), -1

        def text(res):
            self.stop_b.hide()
            self._fill_langs()
            if self._auto is not None:
                self._auto_out()                         # (the next automatic name: this one exists now)
            out, n = res
            extra = "" if n < 0 else (f" – {n} page(s) recognised" if n else " – no scanned pages found (the text "
                                      "is already real text)")
            return f"Saved {os.path.basename(out)}{extra}", [out]
        self.go.setEnabled(False)

        def bad(msg):
            self.stop_b.hide()
            self.go.setEnabled(True)
            self.result.fail("Stopped." if msg.lower().startswith("stopped") else msg)

        def ok(res):
            self.go.setEnabled(True)
            t, paths = text(res)
            self.result.done(t, paths)
        self.result.busy("Preparing…", True)
        run_in_thread(work, ok, bad)

    # ------------------------------------------------------------- handwriting
    def _run_handwriting(self, p, kind, pages, only, pw):
        from .. import config, handwriting
        if not handwriting.available():
            self.result.fail("The handwriting engine isn't installed – run setup.bat again.")
            return
        reader, lang = self.reader.currentData(), self.hw_lang.currentData()
        if reader == "ppocr" and lang != "English":
            self.result.fail("Hindi and Bengali handwriting need an AI reader – choose “AI on this PC” or "
                             "“AI online” under Reader.")
            return
        if reader == "gemini" and not (self.s.gemini_api_key and self.s.gemini_consent):
            if not self._ai_settings() or not (self.s.gemini_api_key and self.s.gemini_consent):
                self.result.fail("Gemini needs your free API key and your OK to send the pages to Google – "
                                 "see AI reader settings.")
                return
            config.save(self.s)
        if reader == "local":
            from .. import vlm
            if not vlm.ready(self.s.ai_model):
                if not self._ai_settings() or not vlm.ready(self.s.ai_model):
                    self.result.fail("The AI on this PC needs its one-time download first – see AI reader settings.")
                    return
        ai = {"reader": reader, "language": lang, "ai_model": self.s.ai_model, "ai_gpu": self.s.ai_gpu,
              "gemini_model": self.s.gemini_model}
        if reader == "gemini":
            ai["api_key"] = self.s.gemini_api_key
        self._stop.clear()
        self.stop_b.show()
        self.go.setEnabled(False)
        self.result.busy({"ppocr": "Reading the handwriting…",
                          "local": "The AI on this PC is reading the handwriting (loading the model first)…",
                          "gemini": "Gemini is reading the handwriting…"}[reader], True)
        token = self._hw_token = object()            # a reading for a file you've since changed is dropped
        spell = self.spell.isChecked()

        def read():
            # (for Word / text the typed pages are read too – skipping them would leave them out of the file)
            return pdf_jobs.run("hw_read", progress=self.prog, stop=self._stop, path=p, pages=pages,
                                password=pw, only_scans=only and kind == "pdf", spell=spell, **ai)

        def bad(msg):
            self.stop_b.hide()
            self.go.setEnabled(True)
            if token is not self._hw_token or self.file.path != p:
                return
            self.result.fail("Stopped." if msg.lower().startswith("stopped") else msg)

        def got(data):
            self.stop_b.hide()
            self.go.setEnabled(True)
            if token is not self._hw_token or self.file.path != p:
                return
            n, doubtful = handwriting.stats(data)
            self._notes = [f"page {pg['pno'] + 1}: {pg['note']}" for pg in data.get("pages", []) if pg.get("note")]
            if data.get("stopped"):
                last = data["pages"][-1]["pno"] + 1 if data.get("pages") else 0
                self._notes.append(f"Reading stopped after page {last} – the pages read so far are saved. "
                                   f"Reason: {data['stopped']}")
            if not n:
                self.result.fail("No writing was found on these pages." +
                                 (" " + " ".join(self._notes) if self._notes else ""))
                return
            if self.review.isChecked() and doubtful:
                try:
                    dlg = HandwritingReview(self, p, pw, data)
                except Exception as e:  # noqa: BLE001 – e.g. the file was changed or deleted meanwhile
                    self.result.fail(f"Couldn't open {os.path.basename(p)} to check it: {e}")
                    return
                if not dlg.exec():
                    self.result.msg.setStyleSheet("")
                    self.result.msg.setText("Not saved – press Recognise text to read it again.")
                    return
                data = dlg.result_data()
            self._save_handwriting(p, kind, pw, data)
        run_in_thread(read, got, bad)

    def _save_handwriting(self, p, kind, pw, data):
        from .. import handwriting
        out = self._out_for(p, kind)
        n, doubtful = handwriting.stats(data)

        notes = getattr(self, "_notes", [])

        def text(o):
            note = (f" – {doubtful} doubtful line(s) left as read" + (", marked yellow" if kind == "docx" else "")) \
                if doubtful else ""
            extra = ("\n⚠ " + "\n⚠ ".join(notes)) if notes else ""
            secs = sum(pg.get("seconds", 0) for pg in data.get("pages", []))
            how = (f" (AI read it in {secs:.0f} s" + (f" on the {data['device']}" if data.get("device") else "") + ")") \
                if secs else ""
            return f"Saved {os.path.basename(o)} – {n} line(s){how}{note}{extra}", [o]
        self.job("hw_write", text, self.go, busy="Saving…", kind=kind, path=p, out=out, data=data, password=pw)


class HandwritingReview(QDialog):
    """Check what was read: each line next to the handwriting it came from; the doubtful ones first."""

    def __init__(self, parent, path: str, password: str, data: dict):
        super().__init__(parent)
        from .. import handwriting
        from ..ocr import _as_pdf, _cleanup
        self.hw = handwriting
        self.data = {"pages": [dict(p, lines=[dict(ln) for ln in p["lines"]]) for p in data["pages"]]}
        self.setWindowTitle("Check the handwriting")
        self.resize(1000, 720)
        src, tmp = _as_pdf(path)
        try:
            self.doc = pt.open_pdf(src, password)
        finally:
            _cleanup(tmp)
        n, doubtful = handwriting.stats(self.data)
        head = QLabel(f"<b>{doubtful} of {n} line(s)</b> have words that may be misread (orange): the engine "
                      "wasn't sure, or the word isn't in the dictionary. Compare them with the handwriting, correct "
                      "the text and tick <i>Correct</i> (editing ticks it) – then Save. Lines left unticked stay "
                      "marked as doubtful (yellow in the Word file).", wordWrap=True)
        self.only = QCheckBox("Show only the doubtful lines")
        self.only.setChecked(True)
        self.only.toggled.connect(self._fill)
        self.list = QWidget()
        self.rows_lay = QVBoxLayout(self.list)
        self.rows_lay.setAlignment(Qt.AlignTop)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(self.list)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(head)
        lay.addWidget(self.only)
        lay.addWidget(area, 1)
        lay.addWidget(bb)
        self.edits: dict[tuple[int, int], QLineEdit] = {}
        self.oks: dict[tuple[int, int], QCheckBox] = {}
        self._pix: dict[int, QImage] = {}
        self._fill()

    def _page_image(self, pi: int) -> QImage:
        if pi not in self._pix:
            p = self.data["pages"][pi]
            page = self.doc[p["pno"]]
            z = p["dpi"] / 72
            pix = page.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
            img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
            turn = p["turn"]
            if turn:                                  # show it the way it was read
                from PySide6.QtGui import QTransform
                img = img.transformed(QTransform().rotate(-turn))
            while len(self._pix) >= 2:                # (a few full pages at reading resolution, not all of them)
                self._pix.pop(next(iter(self._pix)))
            self._pix[pi] = img
        return self._pix[pi]

    def _fill(self):
        self._keep()
        while self.rows_lay.count():
            w = self.rows_lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.edits, self.oks = {}, {}
        for pi, p in enumerate(self.data["pages"]):
            img = None
            for li, ln in enumerate(p["lines"]):
                doubtful = self.hw.line_doubtful(ln)
                if self.only.isChecked() and not doubtful and not ln.get("_was_doubtful"):
                    continue
                if doubtful:
                    ln["_was_doubtful"] = True        # (stays in the list after you tick it)
                was = ln.get("_was_doubtful")
                if img is None:
                    img = self._page_image(pi)
                x0, y0, x1, y1 = (int(v) for v in ln["box"])
                pad = 6
                crop = img.copy(max(0, x0 - pad), max(0, y0 - pad), x1 - x0 + 2 * pad, y1 - y0 + 2 * pad)
                pic = QLabel()
                pic.setPixmap(QPixmap.fromImage(crop).scaledToHeight(min(70, max(28, crop.height())),
                                                                     Qt.SmoothTransformation))
                edit = QLineEdit(ln["text"])
                bad = [w for w in ln.get("words", []) if self.hw.word_doubtful(w)]
                unsure = [w["text"] + (f" → {w['suggestion']}?" if w.get("suggestion") else "") for w in bad]
                fixes = [(w["text"], w["suggestion"]) for w in bad if w.get("suggestion")]
                if was:
                    edit.setStyleSheet(f"QLineEdit {{ border: 1px solid {theme.WARN}; }}")
                    edit.setToolTip("Not sure about: " + ", ".join(unsure) if unsure else "")
                ok = QCheckBox("Correct")
                ok.setChecked(not doubtful)
                ok.setToolTip("Checked")
                edit.textChanged.connect(lambda _t, c=ok: c.setChecked(True))
                box = QFrame(objectName="card")
                bl = QVBoxLayout(box)
                top = QHBoxLayout()
                top.addWidget(QLabel(f"Page {p['pno'] + 1}", objectName="hint"))
                top.addStretch()
                top.addWidget(ok)
                bl.addLayout(top)
                bl.addWidget(pic)
                bl.addWidget(edit)
                if unsure:
                    hint = QLabel("Not sure about: " + ", ".join(f"<span style='color:{theme.WARN}'>{html.escape(w)}"
                                                                 "</span>" for w in unsure), objectName="hint",
                                  wordWrap=True)
                    if fixes and was:
                        row = QHBoxLayout()
                        row.addWidget(hint, 1)
                        use = QPushButton("Use the suggestions")
                        use.setToolTip("Use dictionary words")
                        use.clicked.connect(lambda _=False, e=edit, f=fixes: self.apply_fixes(e, f))
                        row.addWidget(use)
                        bl.addLayout(row)
                    else:
                        bl.addWidget(hint)
                self.rows_lay.addWidget(box)
                self.edits[(pi, li)] = edit
                self.oks[(pi, li)] = ok
        if not self.edits:
            self.rows_lay.addWidget(QLabel("Nothing doubtful left.", objectName="hint"))

    @staticmethod
    def apply_fixes(edit: QLineEdit, fixes: list) -> None:
        toks = edit.text().split()
        for bad, good in fixes:
            if bad in toks:
                toks[toks.index(bad)] = good
        edit.setText(" ".join(toks))

    def _keep(self):
        """Take over what is on screen: the text, and whether you ticked it as correct."""
        for (pi, li), e in getattr(self, "edits", {}).items():
            ln = self.data["pages"][pi]["lines"][li]
            ln["text"] = " ".join(e.text().split())
            if self.oks[(pi, li)].isChecked():
                ln["checked"] = True
            else:
                ln.pop("checked", None)

    def result_data(self) -> dict:
        self._keep()
        for p in self.data["pages"]:
            for ln in p["lines"]:
                ln.pop("_was_doubtful", None)
        return self.data

    def done(self, r):
        try:
            self.doc.close()
        except Exception:  # noqa: BLE001
            pass
        super().done(r)


class AiReaderSettings(QDialog):
    """The two free AI readers: a model on this PC (llama.cpp), or Google Gemini with your own free key."""

    def __init__(self, parent, settings: Settings):
        super().__init__(parent)
        from .. import ai_reader, vlm
        self.ai, self.vlm, self.s = ai_reader, vlm, settings
        self.setWindowTitle("AI reader settings")
        self.resize(760, 600)
        # ---- this PC
        local = QGroupBox("AI on this PC – free, private: the page never leaves your computer")
        self.m_combo = QComboBox()
        self.m_combo.currentIndexChanged.connect(self._model_status)
        self.gpu = QCheckBox("Use the graphics card if there is one (much faster – NVIDIA, AMD or Intel with its "
                             "normal driver; nothing to set up)")
        self.gpu.setChecked(settings.ai_gpu)
        self.m_status = QLabel("", objectName="hint", wordWrap=True)
        self.m_get = QPushButton(theme.icon("download"), "Download")
        self.m_get.clicked.connect(self._download)
        self.m_stop = QPushButton(theme.icon("stop"), "Stop")
        self.m_stop.clicked.connect(lambda: self._stop.set())
        self.m_stop.hide()
        self.m_del = QPushButton(theme.icon("delete-outline"), "Remove")
        self.m_del.setToolTip("Delete model")
        self.m_del.clicked.connect(self._remove)
        self.m_bar = QProgressBar()
        self.m_bar.hide()
        lf = QFormLayout(local)
        row = QHBoxLayout()
        row.addWidget(self.m_combo, 1)
        row.addWidget(self.m_get)
        row.addWidget(self.m_stop)
        row.addWidget(self.m_del)
        lf.addRow("Model", row)
        lf.addRow("", self.gpu)
        lf.addRow("", self.m_status)
        lf.addRow("", self.m_bar)
        lf.addRow("", QLabel("Free open models (Apache-2.0), run by llama.cpp (MIT). Downloaded once from Hugging "
                             "Face and GitHub into the app's data folder; after that no internet is needed.",
                             objectName="hint", wordWrap=True))
        self._fill_models()
        # ---- Gemini
        online = QGroupBox("AI online – Google Gemini (free key, most accurate, Hindi / Bengali)")
        self.g_key = QLineEdit(settings.gemini_api_key, echoMode=QLineEdit.Password,
                               placeholderText="paste the key from Google AI Studio")
        show = QCheckBox("Show")
        show.toggled.connect(lambda on: self.g_key.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password))
        self.g_model = QComboBox(editable=True)
        self.g_model.addItem(ai_reader.DEFAULT_GEMINI)
        self.g_model.setEditText(settings.gemini_model or ai_reader.DEFAULT_GEMINI)
        self.g_list = QPushButton(theme.icon("refresh"), "Test key && list models")
        self.g_list.clicked.connect(self._list_gemini)
        self.g_status = QLabel("", objectName="hint", wordWrap=True)
        getkey = QPushButton(theme.icon("web"), "Get a free key…")
        getkey.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://aistudio.google.com/apikey")))
        self.g_ok = QCheckBox("I understand that each page picture is sent to Google, and that on the free tier "
                              "Google may use it to improve its products.")
        self.g_ok.setChecked(settings.gemini_consent)
        self.g_ok.setStyleSheet("QCheckBox { spacing: 8px; }")
        gf = QFormLayout(online)
        krow = QHBoxLayout()
        krow.addWidget(self.g_key, 1)
        krow.addWidget(show)
        krow.addWidget(getkey)
        gf.addRow("API key", krow)
        mrow = QHBoxLayout()
        mrow.addWidget(self.g_model, 1)
        mrow.addWidget(self.g_list)
        gf.addRow("Model", mrow)
        gf.addRow("", QLabel("The key is free (sign in with a Google account, no card). It's stored encrypted "
                             "for your Windows account. Free use has a daily limit (a few hundred pages; Google "
                             "changes it).", objectName="hint", wordWrap=True))
        gf.addRow("", self.g_status)
        gf.addRow("", self.g_ok)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        self.save_btn = bb.button(QDialogButtonBox.Save)
        lay = QVBoxLayout(self)
        lay.addWidget(local)
        lay.addWidget(online)
        lay.addStretch()
        lay.addWidget(bb)
        import threading
        self._stop = threading.Event()
        self._alive = True

    # ---- the model on this PC
    def _fill_models(self):
        vlm = self.vlm
        want = self.m_combo.currentData() or self.s.ai_model
        self.m_combo.blockSignals(True)
        self.m_combo.clear()
        for key, m in vlm.MODELS.items():
            mark = "  ✓ downloaded" if vlm.model_ready(key) else f"  ({m.size_gb:.1f} GB)"
            self.m_combo.addItem(f"{m.name}{' – recommended' if key == vlm.DEFAULT_MODEL else ''} – {m.note}{mark}",
                                 key)
        self.m_combo.setCurrentIndex(max(0, self.m_combo.findData(want)))
        self.m_combo.blockSignals(False)
        self._model_status()

    def _model_status(self, *_a):
        vlm = self.vlm
        key = self.m_combo.currentData()
        if not key:
            return
        m = vlm.MODELS[key]
        busy = self.m_stop.isVisible()
        if vlm.ready(key):
            self.m_status.setText(f"✓ Ready – {vlm.disk_used(key) / 1e9:.1f} GB on this PC.")
        elif vlm.model_ready(key):
            self.m_status.setText("The model is here; the llama.cpp engine (33 MB) still has to be downloaded.")
        else:
            self.m_status.setText(f"Not downloaded yet – about {m.size_gb:.1f} GB (once).")
        self.m_get.setVisible(not busy and not vlm.ready(key))
        self.m_del.setVisible(not busy and vlm.disk_used(key) > 0)     # (also a half-finished download)

    def _download(self):
        key = self.m_combo.currentData()
        vlm = self.vlm
        self._stop.clear()
        self.m_get.hide()
        self.m_del.hide()
        self.m_stop.show()
        self.save_btn.setEnabled(False)          # (closing stops the download – Stop or wait for it first)
        self.m_bar.setValue(0)
        self.m_bar.show()

        def show(text, done, total):
            if self._alive:
                self.m_status.setText(f"{text} {done / 1e6:,.0f} of {total / 1e6:,.0f} MB…" if total else text)
                self.m_bar.setValue(int(done * 100 / total) if total else 0)

        def work():
            vlm.get_runtime(progress=lambda d, t: ui(lambda: show("Getting the llama.cpp engine:", d, t)),
                            stop=self._stop)
            vlm.get_model(key, progress=lambda d, t: ui(lambda: show(f"Getting {vlm.MODELS[key].name}:", d, t)),
                          stop=self._stop)

        def end():
            self.m_stop.hide()
            self.m_bar.hide()
            self.save_btn.setEnabled(True)
            self._fill_models()

        def ok(_r):
            if self._alive:
                end()

        def bad(msg):
            if self._alive:
                end()
                self.m_status.setText("Stopped – press Download to continue where it stopped."
                                      if msg.lower().startswith("stopped") else "⚠ " + msg)
        run_in_thread(work, ok, bad)

    def _remove(self):
        key = self.m_combo.currentData()
        m = self.vlm.MODELS[key]
        if QMessageBox.question(self, "Remove model", f"Delete {m.name} from this PC "
                                f"({self.vlm.disk_used(key) / 1e9:.1f} GB)? It can be downloaded again.") \
                != QMessageBox.Yes:
            return
        try:
            self.vlm.remove_model(key)
        except self.vlm.VlmError as e:
            QMessageBox.warning(self, "Remove model", str(e))
        self._fill_models()

    # ---- Gemini
    def _list_gemini(self):
        key = self.g_key.text().strip()
        self.g_status.setText("Asking Google…")
        ai = self.ai

        def ok(names):
            if not self._alive:
                return
            want = self.g_model.currentText().strip()
            self.g_model.clear()
            self.g_model.addItem(ai.DEFAULT_GEMINI)
            for n in names:
                if n != ai.DEFAULT_GEMINI:
                    self.g_model.addItem(n)
            self.g_model.setEditText(want or ai.DEFAULT_GEMINI)
            self.g_status.setText(f"✓ The key works – {len(names)} model(s) available. Keep "
                                  f"“{ai.DEFAULT_GEMINI}” unless you have a reason to change it.")

        def bad(msg):
            if self._alive:
                self.g_status.setText("⚠ " + msg)
        run_in_thread(lambda: ai.gemini_models(key), ok, bad)

    def accept(self):
        s = self.s
        s.ai_model = self.m_combo.currentData() or self.vlm.DEFAULT_MODEL
        s.ai_gpu = self.gpu.isChecked()
        s.gemini_api_key = self.g_key.text().strip()
        s.gemini_model = self.g_model.currentText().strip() or self.ai.DEFAULT_GEMINI
        s.gemini_consent = self.g_ok.isChecked()
        from .. import config
        config.save(s)
        super().accept()

    def done(self, r):
        self._alive = False
        self._stop.set()                 # (a model download stops; Download again continues where it stopped)
        super().done(r)


# ============================================================================ protect
class ProtectTool(Tool):
    key = "protect"

    def __init__(self, page):
        super().__init__(page)
        self.file = FileField()
        self.status = QLabel("", objectName="hint", wordWrap=True)
        self.use_file(self.file, self._status)
        lock = QGroupBox("Lock")
        lf = QFormLayout(lock)
        self.open_pw = QLineEdit(placeholderText="needed to open the file")
        self.open_pw2 = QLineEdit(placeholderText="type it again")
        self.owner_pw = QLineEdit(placeholderText="only to switch copying or editing off")
        for e in (self.open_pw, self.open_pw2, self.owner_pw):
            e.setEchoMode(QLineEdit.Password)
        self.p_print = QCheckBox("Printing")
        self.p_print.setChecked(True)
        self.p_copy = QCheckBox("Copying text and pictures")
        self.p_edit = QCheckBox("Editing and page changes")
        self.p_annot = QCheckBox("Comments")
        self.p_annot.setChecked(True)
        self.p_forms = QCheckBox("Filling in forms")
        self.p_forms.setChecked(True)
        perms = QVBoxLayout()
        for c in (self.p_print, self.p_copy, self.p_edit, self.p_annot, self.p_forms):
            perms.addWidget(c)
        lf.addRow("Open password", self.open_pw)
        lf.addRow("Repeat", self.open_pw2)
        lf.addRow("Allow", perms)
        lf.addRow("Permissions password", self.owner_pw)
        self.lock_b = QPushButton(theme.icon("lock-outline", "ON_ACCENT"), "Lock (AES-256)", objectName="primary")
        self.lock_b.clicked.connect(self._lock)
        lf.addRow(self.lock_b)
        unlock = QGroupBox("Unlock")
        uf = QFormLayout(unlock)
        self.un_pw = QLineEdit(placeholderText="the file's password")
        self.un_pw.setEchoMode(QLineEdit.Password)
        self.unlock_b = QPushButton(theme.icon("lock-open-variant-outline"), "Remove protection")
        self.unlock_b.clicked.connect(self._unlock)
        uf.addRow("Password", self.un_pw)
        uf.addRow(self.unlock_b)
        uf.addRow(QLabel("Removing copy / edit / print restrictions needs the permissions (owner) password – "
                         "the app never bypasses them.", objectName="hint", wordWrap=True))
        cols = QHBoxLayout()
        cols.addWidget(lock, 3)
        cols.addWidget(unlock, 2)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(self.status)
        lay.addLayout(cols)
        lay.addWidget(self.result)
        lay.addStretch()

    def open_path(self, path):
        self.file.set(path)

    def _status(self, p):
        if not p:
            self.status.setText("")
            return
        try:
            info = pt.permissions(p)
        except Exception:  # noqa: BLE001
            self.status.setText("")
            return
        if not info["encrypted"]:
            self.status.setText("This PDF is not protected.")
        else:
            allowed = [k for k in ("print", "copy", "edit", "annotate") if info.get(k)]
            self.status.setText(("Needs a password to open. " if info["needs_password"] else
                                 "Opens without a password. ") + "Allowed: " + (", ".join(allowed) or "nothing"))

    def _lock(self):
        p = self.file.path
        if not os.path.isfile(p):
            self.result.fail("Choose a PDF first.")
            return
        if self.open_pw.text() != self.open_pw2.text():
            self.open_pw2.setFocus()
            self.open_pw2.selectAll()
            self.result.fail("The two passwords are different.")
            return
        if not self.open_pw.text() and not self.owner_pw.text():
            # 30 Dec 2026: before, a file was saved that opens without any password, "protected" by one nobody ever saw
            self.open_pw.setFocus()
            self.result.say("Type the password first. Open password: needed to open the file. Permissions password: everyone "
                            "can open it, but copying, editing or printing stays off as ticked.")
            return
        out = self.default_out(p, "_protected")
        kw = dict(open_password=self.open_pw.text(), owner_password=self.owner_pw.text(),
                  allow_print=self.p_print.isChecked(), allow_copy=self.p_copy.isChecked(),
                  allow_edit=self.p_edit.isChecked(), allow_annotate=self.p_annot.isChecked(),
                  allow_forms=self.p_forms.isChecked())
        pw = password_for(self, p, "modify")
        if pw is None:
            return
        opens = "" if kw["open_password"] else " It opens without a password; what is switched off needs the permissions password."
        self.job("protect", lambda o: (f"Saved {os.path.basename(o)}.{opens} Keep the password safe: it can't be recovered.",
                                       [o]), self.lock_b, path=p, out=out, password=pw, **kw)

    def _unlock(self):
        p = self.file.path
        if not os.path.isfile(p):
            self.result.fail("Choose a PDF first.")
            return
        out = self.default_out(p, "_unlocked")
        pw = self.un_pw.text()
        self.job("unprotect", lambda o: (f"Saved {os.path.basename(o)} without protection", [o]), self.unlock_b,
                 path=p, out=out, password=pw)


# ============================================================================ redact
class RedactTool(Tool):
    key = "redact"

    def __init__(self, page):
        super().__init__(page)
        self.doc = None
        self.password = ""
        self.marks: list[pt.Mark] = []
        self.path = ""                    # the file the marks belong to
        self.file = FileField()
        self.file.changed.connect(self.open_path)
        self.file.closed.connect(self.close_file)
        self.view = PdfView()
        self.view.page_changed.connect(lambda _p: self._overlays())
        self.view.canvas.rect_drawn.connect(self._area)
        self.terms = QPlainTextEdit(placeholderText="Words or phrases to remove, one per line\ne.g. a name, "
                                                    "an account number")
        self.terms.setMaximumHeight(90)
        self.pats = []
        pg = QGridLayout()
        for n, name in enumerate(pt.REDACT_PATTERNS):
            c = QCheckBox(name)
            self.pats.append(c)
            pg.addWidget(c, n // 2, n % 2)
        self.case = QCheckBox("Match upper / lower case")
        self.find_b = find = QPushButton(theme.icon("magnify"), "Find")
        find.clicked.connect(lambda: self._find())
        self.looked = None                # (what was looked for last; missing / unread: what came out of it)
        self.missing: list[str] = []
        self.unread: list[int] = []
        self.area_b = QPushButton(theme.icon("selection-drag"), "Mark an area…")
        self.area_b.setCheckable(True)
        self.area_b.toggled.connect(lambda on: setattr(self.view.canvas, "mode", "draw" if on else "click"))
        self.list = QListWidget()
        self.list.itemChanged.connect(lambda _i: self._overlays())
        self.list.itemClicked.connect(self._jump)
        clear = QPushButton("Clear marks")
        clear.clicked.connect(self._clear)
        self.hidden = QCheckBox("Also remove hidden data")
        self.hidden.setToolTip("Also remove hidden data")
        self.hidden.setChecked(True)
        self.go = QPushButton(theme.icon("marker", "ON_ACCENT"), "Redact && save", objectName="primary")
        self.go.clicked.connect(self._run)
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>1. What to remove</b>"))
        right.addWidget(self.terms)
        right.addLayout(pg)
        r1 = QHBoxLayout()
        r1.addWidget(self.case)
        r1.addStretch()
        r1.addWidget(find)
        right.addLayout(r1)
        right.addWidget(self.area_b)
        right.addWidget(QLabel("<b>2. Check the marks</b> (untick to keep)"))
        right.addWidget(self.list, 1)
        right.addWidget(clear, 0, Qt.AlignLeft)
        right.addWidget(QLabel("<b>3. Remove for good</b>"))
        right.addWidget(self.hidden)
        right.addWidget(self.go, 0, Qt.AlignRight)
        rw = QWidget()
        rw.setLayout(right)
        rw.setMinimumWidth(330)
        split = QSplitter()
        split.addWidget(self.view)
        split.addWidget(rw)
        split.setStretchFactor(0, 1)
        split.setSizes([700, 380])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addWidget(self.file)
        lay.addWidget(split, 1)
        lay.addWidget(QLabel("The text and picture parts under each mark are deleted from the file – not just "
                             "covered – so they can't be copied or recovered.", objectName="hint", wordWrap=True))
        lay.addWidget(self.result)

    def open_path(self, path):
        if not path or path == self.path and self.doc:
            return
        if not os.path.isfile(path):
            self.file.restore()
            return
        doc, pw = open_with_password(self, path, need="modify")
        if doc is None:
            self.file.restore()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.password, self.path = doc, pw, path
        self.file.accept(path)
        self.view.set_doc(doc)
        self._clear()
        self.result.clear()

    def close_file(self):
        if self.doc:
            self.doc.close()
        self.doc, self.password, self.path = None, "", ""
        self.file.clear()
        self.view.set_doc(None)
        self.view.canvas.pix = None
        self.view.canvas.update()
        self._clear()
        self.result.clear()

    def _add_marks(self, marks):
        self.list.blockSignals(True)
        for m in marks:
            self.marks.append(m)
            it = QListWidgetItem(f"p. {m.page + 1}  ·  {m.text or 'area'}")
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            it.setData(Qt.UserRole, len(self.marks) - 1)
            self.list.addItem(it)
        self.list.blockSignals(False)
        self._overlays()
        self.result.msg.setStyleSheet("")
        self.result.msg.setText(f"{len(self.marks)} mark(s)")

    def _wanted(self) -> tuple:
        """What is asked for right now: (words, kinds of numbers, upper / lower case)."""
        return ([t.strip() for t in self.terms.toPlainText().splitlines() if t.strip()],
                [c.text().replace("&&", "&") for c in self.pats if c.isChecked()], self.case.isChecked())

    def _find(self, then=None):
        """Marks what is asked for – on scanned pages too: their words are read first (30 Dec 2026)."""
        if not self.doc:
            return
        terms, pats, case = want = self._wanted()
        if not terms and not pats:
            self.result.say("Type a word, or tick what to look for.")
            self.terms.setFocus()
            return
        path = self.path

        def got(res):
            if self.path != path or self.doc is None:
                return
            self.looked = want
            have = {(m.page, tuple(round(x) for x in m.rect)) for m in self.marks}
            self._add_marks([m for m in res["marks"] if (m.page, tuple(round(x) for x in m.rect)) not in have])
            texts = {m.text for m in self.marks}
            self.missing = [t for t in terms if t not in texts]
            self.unread = res["unread"]
            if then is not None:
                then()
                return
            self.result.say(" ".join(x for x in (
                f"{len(self.marks)} mark(s)." if self.marks else "Nothing found.", self._not_there(),
                "Scanned pages were read first – please look the marks over." if res["read"] and self.marks else "") if x))
        from .. import ocr
        if not any(ocr.page_needs_ocr(p) for p in self.doc):
            got({"marks": pt.find_marks(self.doc, terms, pats, case), "read": [], "unread": []})
            return
        langs = [c for c in (self.pg.s.ocr_languages or []) if c != "auto"] or ["eng"]
        self.go.setEnabled(False)
        self.find_b.setEnabled(False)
        self.result.busy("Reading the scanned pages…", True)

        def end(fn):
            def f(x):
                self.go.setEnabled(True)
                self.find_b.setEnabled(True)
                fn(x)
            return f
        run_in_thread(lambda: pdf_jobs.run("redact_find", progress=self.prog, path=path, terms=terms, patterns=pats,
                                           match_case=case, password=self.password, languages=langs),
                      end(got), end(self.result.fail))

    def _not_there(self) -> str:
        """What was asked for and is not in the marks – never left unsaid: somebody relies on it being gone."""
        said = []
        if self.missing:
            said.append("Not in this PDF: " + ", ".join(f"“{t}”" for t in self.missing) + ".")
        if self.unread:
            said.append(f"Page {', '.join(str(n + 1) for n in self.unread)} is a picture without words that can be read – "
                        "mark its places with Mark an area.")
        return " ".join(said)

    def _area(self, r):
        if self.doc:
            self._add_marks([pt.Mark(self.view.pno, tuple(r), "")])

    def _clear(self):
        self.marks = []
        self.looked, self.missing, self.unread = None, [], []
        self.list.clear()
        self._overlays()

    def _active(self) -> list[pt.Mark]:
        return [self.marks[self.list.item(i).data(Qt.UserRole)] for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]

    def _overlays(self):
        c = self.view.canvas
        c.overlays = [(m.rect, QColor(0, 0, 0, 170), QColor(theme.ERR)) for m in self._active()
                      if m.page == self.view.pno]
        c.update()

    def _jump(self, it):
        m = self.marks[it.data(Qt.UserRole)]
        self.view.go(m.page)

    def _run(self):
        if not self.doc:
            self.result.fail("Choose a PDF first.")
            return
        want = self._wanted()
        if (want[0] or want[1]) and self.looked != want:         # 30 Dec 2026: words typed but Find not pressed – before, a
            self._find(then=self._write)                         # file was saved with nothing removed from it
        else:
            self._write()

    def _write(self):
        marks = self._active()
        hidden = self.hidden.isChecked()
        terms, pats, _case = self._wanted()
        if not marks and (terms or pats) and self.list.count() == 0:
            self.result.fail(" ".join(x for x in (self._not_there() or "Nothing of what is ticked is in this PDF.",
                                                  "Nothing was saved.") if x))
            return
        if not marks and not hidden:
            self.result.fail("Nothing is marked yet – type a word, tick a kind, or mark an area.")
            return
        p = self.path                     # the file the marks were found on (not whatever is typed in the box)
        out = self.default_out(p, "_redacted")
        n = len(marks)
        gone = f"{n} place{'s' if n != 1 else ''} removed" if n else "no words or areas were marked"
        more = f" {self._not_there()}" if (terms or pats) and self._not_there() else ""
        self.job("redact", lambda o: (f"Saved {os.path.basename(o)} – {gone}"
                                      + (", hidden data cleaned" if hidden else "") + "." + more, [o]), self.go,
                 path=p, out=out, marks=marks, remove_hidden=hidden, password=self.password, terms=terms,
                 patterns=pats)


# ============================================================================ compare
class CompareTool(Tool):
    key = "compare"

    def __init__(self, page):
        super().__init__(page)
        self.res: pt.Comparison | None = None
        # 2.42.2 (the owner: "the file I have edited is on the old section that make user very confused"):
        # Original and Your version – the PDF you worked on goes to Your version; ⇄ swaps them; a note when the
        # original looks newer than your version. (Inside: old = the original, new = your version.)
        self.old = FileField("The original PDF…", closable=False)
        self.new = FileField("Your changed PDF…", closable=False)
        # 2.43.1 (the owner: "the files preview are not showing only appearing while compare button is clicked …
        # while doing swapping the files are getting removed from the preview"): a chosen file shows at once, and
        # with both chosen the comparison runs by itself (again after Swap) – Compare runs it again by hand
        self._auto = QTimer(self, singleShot=True, interval=250)
        self._auto.timeout.connect(self._auto_run)
        for f_ in (self.old, self.new):
            f_.changed.connect(lambda _p: self._forget())
            f_.changed.connect(lambda _p: self._check_order())
            f_.changed.connect(lambda _p: self._preview())
            f_.changed.connect(lambda _p: self._auto.start())
        self.swap_b = QPushButton(theme.icon("swap-vertical"), "Swap")
        self.swap_b.setToolTip("Swap the original and your version")
        self.swap_b.clicked.connect(self.swap)
        self.order_note = QLabel("", objectName="hint", wordWrap=True)
        dark = theme.BG.lstrip("#")[:2].lower() < "80"
        self.order_note.setStyleSheet(f"color: {'#fbbf24' if dark else '#b54708'}; font-weight: 600;")
        self.order_note.hide()
        self.go = QPushButton(theme.icon("compare-horizontal", "ON_ACCENT"), "Compare", objectName="primary")
        self.go.clicked.connect(self._run)
        self.report_b = QPushButton(theme.icon("file-pdf-box"), "Save report PDF…")
        self.report_b.clicked.connect(self._report)
        self.report_b.setEnabled(False)
        self.clear_b = QPushButton(theme.icon("close"), "Clear")
        self.clear_b.setToolTip("Start again with two other files")
        self.clear_b.clicked.connect(self.clear_all)
        f = QFormLayout()
        f.addRow("Original", self.old)
        yours = QHBoxLayout()
        yours.addWidget(self.new, 1)
        yours.addWidget(self.swap_b)
        f.addRow("Your version", yours)
        f.addRow("", self.order_note)
        self.summary = QLabel("", wordWrap=True)
        self.changes = QListWidget()
        self.changes.itemClicked.connect(self._jump)
        self.vold, self.vnew = PdfView(), PdfView()
        self.vold.page_changed.connect(lambda _p: self._overlays())
        self.vnew.page_changed.connect(lambda _p: self._overlays())
        # 2.42.2 (the owner: "while user is zooming into the original PDF page then synchronously the Your version
        # PDF page will must zoom"): pages, zoom and scrolling move together
        self.sync = QCheckBox("Move together")
        self.sync.setToolTip("Move together")
        self.sync.setChecked(True)
        self._syncing = False
        self.vnew.page_changed.connect(lambda p: self.sync.isChecked() and self.vold.go(p))
        self.vold.page_changed.connect(lambda p: self.sync.isChecked() and self.vnew.go(p))
        for a, b in ((self.vold, self.vnew), (self.vnew, self.vold)):
            a.zoom_changed.connect(lambda z, a=a, b=b: self._mirror(lambda: (
                b.set_zoom(z), QTimer.singleShot(40, lambda: self._follow_scroll(a, b)))))
            for sa, sb in ((a.area.horizontalScrollBar(), b.area.horizontalScrollBar()),
                           (a.area.verticalScrollBar(), b.area.verticalScrollBar())):
                sa.valueChanged.connect(lambda v, sa=sa, sb=sb: self._mirror(
                    lambda: sb.setValue(round(v / sa.maximum() * sb.maximum()) if sa.maximum() else 0)))
        ol = QVBoxLayout()
        ol.addWidget(QLabel("<b>Original</b>"))
        ol.addWidget(self.vold)
        nl = QVBoxLayout()
        nl.addWidget(QLabel("<b>Your version</b>"))
        nl.addWidget(self.vnew)
        ow, nw = QWidget(), QWidget()
        ow.setLayout(ol)
        nw.setLayout(nl)
        split = QSplitter()
        split.addWidget(self.changes)
        split.addWidget(ow)
        split.addWidget(nw)
        split.setSizes([280, 450, 450])
        row = QHBoxLayout()
        row.addWidget(self.summary, 1)
        row.addWidget(self.sync)
        row.addWidget(self.report_b)
        row.addWidget(self.clear_b)
        row.addWidget(self.go)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.header(lay)
        lay.addLayout(f)
        lay.addLayout(row)
        lay.addWidget(split, 1)
        lay.addWidget(QLabel("Green = added in your version · red = removed from the original · orange = changed. "
                             "An orange frame means the page looks different (pictures, layout).", objectName="hint",
                             wordWrap=True))
        lay.addWidget(self.result)

    def open_path(self, path):
        (self.new if self.old.path else self.old).set(path)

    def showEvent(self, e):
        super().showEvent(e)
        self._preview()                          # (a file put here by PDF Tools before the tool was shown)

    def _forget(self):
        """A file was changed: the old comparison no longer applies."""
        self.res = None
        self._pair = None
        self.summary.setText("")
        self.changes.clear()
        for v in (self.vold, self.vnew):
            if v.doc:
                v.doc.close()
            v.set_doc(None)
            v.canvas.pix = None
            v.canvas.overlays = []
            v.canvas.update()
        self.report_b.setEnabled(False)
        self.result.clear()

    def _follow_scroll(self, a, b):
        """b shows the same part of the page as a (after a zoom, once both are laid out again)."""
        for sa, sb in ((a.area.horizontalScrollBar(), b.area.horizontalScrollBar()),
                       (a.area.verticalScrollBar(), b.area.verticalScrollBar())):
            self._mirror(lambda sa=sa, sb=sb: sb.setValue(round(sa.value() / sa.maximum() * sb.maximum())
                                                          if sa.maximum() else 0))

    def _mirror(self, fn):
        """The other version follows (once – its own move doesn't come back here)."""
        if self._syncing or not self.sync.isChecked() or not (self.vold.doc and self.vnew.doc):
            return
        self._syncing = True
        try:
            fn()
        finally:
            self._syncing = False

    def clear_all(self):
        self.old.clear()
        self.new.clear()
        self._forget()
        self._check_order()

    def swap(self):
        a, b = self.old.path, self.new.path
        for f_, p in ((self.old, b), (self.new, a)):
            if p:
                f_.set(p)
            else:
                f_.clear()
        self._forget()
        self._check_order()
        self._preview()
        self._auto.start()

    def _preview(self):
        """Each chosen file shown in its own view straight away (a password-protected one once its password is
        known – Compare asks for it)."""
        for v, f_ in ((self.vold, self.old), (self.vnew, self.new)):
            p = f_.path
            if v.doc is not None or not (p and os.path.isfile(p)):
                continue
            try:
                v.set_doc(pt.open_pdf(p, _PASSWORDS.get(_pw_key(p), "")))
            except Exception:  # noqa: BLE001  (protected or unreadable: shown after Compare)
                continue

    def _auto_run(self):
        a, b = self.old.path, self.new.path
        if self.res is None and a and b and os.path.isfile(a) and os.path.isfile(b) and self.go.isEnabled():
            self._run()

    def _check_order(self):
        """A note (with Swap beside it) when the original was saved after your version – usually the two are the
        wrong way round."""
        a, b = self.old.path, self.new.path
        newer = False
        if a and b and os.path.isfile(a) and os.path.isfile(b) and not os.path.samefile(a, b):
            try:
                newer = os.path.getmtime(a) > os.path.getmtime(b) + 2
            except OSError:
                newer = False
        self.order_note.setText(f"⚠ The original ({os.path.basename(a)}) was saved after your version "
                                f"({os.path.basename(b)}) – are they the wrong way round? Swap puts them right."
                                if newer else "")
        self.order_note.setVisible(newer)
    def _run(self):
        a, b = self.old.path, self.new.path
        if not (os.path.isfile(a) and os.path.isfile(b)):
            self.result.fail("Choose both files.")
            return
        pa = password_for(self, a)
        pb = None if pa is None else password_for(self, b)
        if pb is None:
            return
        self._pw = (pa, pb)
        self._pair = (a, b)
        self.job("compare", self._show, self.go, busy="Comparing…", old_path=a, new_path=b, old_password=pa,
                 new_password=pb)

    def _show(self, res):
        if getattr(self, "_pair", None) != (res.old, res.new):
            return "That comparison is out of date – a file was changed meanwhile.", []
        self.res = res
        self.summary.setText(f"<b>{res.summary()}</b>")
        self.changes.clear()
        colors = {"added": theme.OK, "deleted": theme.ERR, "changed": theme.WARN}
        for ch in res.changes:
            if ch.kind == "added":
                t = f"Added: {ch.new_text}"
            elif ch.kind == "deleted":
                t = f"Removed: {ch.old_text}"
            else:
                t = f"Changed: {ch.old_text}  →  {ch.new_text}"
            page = ch.page_new if ch.page_new >= 0 else ch.page_old
            it = QListWidgetItem(f"p. {page + 1}   {t[:160]}")
            it.setForeground(QColor(colors[ch.kind]))
            it.setToolTip(t[:1000])
            it.setData(Qt.UserRole, ch)
            self.changes.addItem(it)
        for v, path, pw in ((self.vold, res.old, self._pw[0]), (self.vnew, res.new, self._pw[1])):
            if v.doc:
                v.doc.close()
            v.set_doc(pt.open_pdf(path, pw))          # from memory: the files stay free
        self._overlays()
        self.report_b.setEnabled(True)
        return res.summary(), []

    def _overlays(self):
        if not self.res:
            return
        cols = {"added": QColor(52, 195, 143, 90), "deleted": QColor(244, 106, 106, 90),
                "changed": QColor(241, 180, 76, 110)}
        o, n = [], []
        for ch in self.res.changes:
            o += [(r, cols[ch.kind], None) for p, r in ch.old_marks if p == self.vold.pno]
            n += [(r, cols[ch.kind], None) for p, r in ch.new_marks if p == self.vnew.pno]
        if self.vnew.pno in self.res.visual_pages and self.vnew.doc:
            n.append((self.vnew.doc[self.vnew.pno].rect, None, QColor(241, 140, 40)))
        self.vold.canvas.overlays, self.vnew.canvas.overlays = o, n
        self.vold.canvas.update()
        self.vnew.canvas.update()

    def _jump(self, it):
        ch = it.data(Qt.UserRole)
        if ch.page_old >= 0:
            self.vold.go(ch.page_old)
        if ch.page_new >= 0:
            self.vnew.go(ch.page_new)

    def _report(self):
        if not self.res:
            return
        p, _ = QFileDialog.getSaveFileName(self, "Save report", pt.out_path(self.res.new, "_comparison"), PDF_FILTER)
        if p:
            self.job("compare_report", lambda o: (f"Report saved: {os.path.basename(o)}", [o]), self.report_b,
                     res=self.res, out=p, old_password=self._pw[0], new_password=self._pw[1])


# ============================================================================ page
def _has_ink(doc, pno: int, rect) -> bool:
    """2.43.1: anything on the scan inside `rect` – ink, a stamp, a photo – or only paper? Pixels clearly darker or
    more coloured than the page's paper count; a few specks of grain don't."""
    import numpy as np
    r = fitz.Rect(rect)
    if r.is_empty or r.width < 2 or r.height < 2:
        return False
    z = max(1.0, min(3.0, 400 / max(r.width, r.height)))
    try:
        px = doc[pno].get_pixmap(matrix=fitz.Matrix(z, z), clip=r, alpha=False, colorspace=fitz.csRGB)
    except Exception:  # noqa: BLE001
        return True                                          # (can't tell: select it, as before)
    a = np.frombuffer(px.samples, np.uint8).reshape(px.height, px.width, px.n)[:, :, :3].astype(np.int16)
    if a.size == 0:
        return False
    page = doc[pno]                                          # (the paper's colour: from the whole page)
    zp = 300 / max(page.rect.width, page.rect.height)
    pp = page.get_pixmap(matrix=fitz.Matrix(zp, zp), alpha=False, colorspace=fitz.csRGB)
    whole = np.frombuffer(pp.samples, np.uint8).reshape(pp.height, pp.width, pp.n)[:, :, :3].reshape(-1, 3)
    paper = np.percentile(whole, 90, axis=0)
    diff = np.abs(a - paper).max(axis=2)
    ink = diff > 45
    return int(ink.sum()) >= max(8, int(0.002 * ink.size))


def _backdrop_item(item) -> bool:
    """A page's background fill or a scan's paper (2.43.1): selectable and deletable, never moved or copied."""
    return (isinstance(item, po.ShapeItem) and item.kind == "background") or isinstance(item, po.ScanPaper)


def _pasted_folder() -> str:
    """2.43.1: pictures and text pasted into Convert to PDF are kept here (in the app's own data folder – never
    in your Downloads); files older than a week are removed."""
    from ..paths import data_dir
    d = data_dir() / "pasted"
    d.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for f in d.iterdir():
        try:
            if now - f.stat().st_mtime > 7 * 86400:
                f.unlink()
        except OSError:
            pass
    return str(d)


RECOVERY_SECONDS = 10        # Phase 82: how often unsaved changes are copied to the recovery folder
_REC_TOKENS = itertools.count(1)   # (2.43.1: one number per open PDF for the autosave)
RECOVERY_MAX_MB = 300        # (bigger PDFs are left out – copying them that often would slow everything down)


def _doc_bytes(doc) -> bytes:
    """A PDF open in a tool, as bytes for the recovery folder – a protected PDF keeps its password."""
    # (no_new_id: the same content gives the same bytes – autosave can tell nothing changed)
    if getattr(doc, "_udp_protection", None):
        return doc.tobytes(encryption=fitz.PDF_ENCRYPT_KEEP, no_new_id=True)
    return doc.tobytes(no_new_id=True)


FORM_TOOLS = {"merge", "split", "compress", "from", "to", "protect", "pagesetup", "stamps", "standards"}   # tools that are a form (no page view)
CATEGORIES = [  # Phase 67: the tools in groups (Phase 71: they stay open – or one at a time, the user's choice)
    ("Edit", ["edit", "pages", "pagesetup", "stamps", "review", "forms", "fillsign", "docinfo", "compare"]),
    ("Convert", ["from", "to", "ocr", "scan", "standards"]),               # (Phase 79: three more)
    ("Combine & shrink", ["merge", "split", "compress", "batch"]),
    ("Security", ["protect", "redact", "sign"]),
]


class ToolNav(QTreeWidget):
    """The tool list, grouped (Edit · Convert · Combine & shrink · Security) – groups open and close with a click;
    choosing a tool opens its group. It speaks like the old list: currentRow() / setCurrentRow() / currentRowChanged
    use the tool's place in TOOLS. Phase 71: `keep_open` – groups stay open when another is opened (the owner: "user
    will choose drop down will stay visible or not"); False = one group at a time, as in Phase 67."""
    currentRowChanged = Signal(int)

    def __init__(self, parent=None, keep_open: bool = True):
        super().__init__(parent)
        self.keep_open = keep_open
        self.setObjectName("toolNav")
        self.setHeaderHidden(True)
        self.setIndentation(0)
        self.setRootIsDecorated(False)
        self.setIconSize(QSize(18, 18))
        self.setUniformRowHeights(False)
        self.setFocusPolicy(Qt.StrongFocus)
        self.items: dict[str, QTreeWidgetItem] = {}
        self.groups: list[QTreeWidgetItem] = []
        self.quiet = False
        keys = [t[0] for t in TOOLS]
        for gname, members in CATEGORIES:
            g = QTreeWidgetItem([gname.upper()])
            g.setFlags(Qt.ItemIsEnabled)
            f = g.font(0)
            f.setPointSizeF(8.2)
            f.setWeight(QFont.DemiBold)
            f.setLetterSpacing(QFont.AbsoluteSpacing, 0.6)
            g.setFont(0, f)
            g.setForeground(0, QColor(theme.MUTED))
            g.setSizeHint(0, QSize(10, 34))
            self.addTopLevelItem(g)
            self.groups.append(g)
            for key in members:
                _k, name, icon, desc = TOOLS[keys.index(key)]
                it = QTreeWidgetItem([name])
                it.setIcon(0, theme.icon(icon))
                it.setToolTip(0, desc)
                it.setData(0, Qt.UserRole, key)
                it.setSizeHint(0, QSize(10, 36))
                g.addChild(it)
                self.items[key] = it
        missing = [k for k in keys if k not in self.items]
        assert not missing, missing                      # (every tool is in a group)
        self.itemClicked.connect(self._clicked)
        self.itemExpanded.connect(self._arrow)
        self.itemExpanded.connect(self._only)
        self.itemCollapsed.connect(self._arrow)
        self.currentItemChanged.connect(self._changed)
        for g in self.groups:
            self._arrow(g)
        self.groups[0].setExpanded(True)                 # (Edit – the one used most – open at the start)

    def _arrow(self, g):
        if g.parent() is None:
            g.setIcon(0, theme.icon("chevron-down" if g.isExpanded() else "chevron-right", theme.MUTED))

    def _clicked(self, it, _col=0):
        if it.parent() is None:
            it.setExpanded(not it.isExpanded())

    def _only(self, g):
        """An accordion: opening a group closes the others (unless the groups are kept open – Phase 71)."""
        if g.parent() is None and g.isExpanded() and not self.keep_open:
            for other in self.groups:
                if other is not g and other.isExpanded():
                    other.setExpanded(False)

    def _changed(self, cur, _prev):
        if cur is None or cur.parent() is None:
            return
        cur.parent().setExpanded(True)
        if self.quiet:
            return
        self.currentRowChanged.emit([t[0] for t in TOOLS].index(cur.data(0, Qt.UserRole)))

    def currentRow(self) -> int:
        it = self.currentItem()
        if it is None or it.parent() is None:
            return -1
        return [t[0] for t in TOOLS].index(it.data(0, Qt.UserRole))

    def setCurrentRow(self, row: int):
        it = self.items.get(TOOLS[row][0]) if 0 <= row < len(TOOLS) else None
        if it is not None:
            it.parent().setExpanded(True)
            self.setCurrentItem(it)

    def count(self) -> int:
        return len(TOOLS)


# Phase 80: tools that work on the one PDF you have open – it follows you from one to the next. (Convert to PDF,
# Merge, Batch and Compare take lists or pairs; Scan & enhance makes new pages – they keep their own files.)
SHARED_TOOLS = {"edit", "pagesetup", "stamps", "review", "forms", "fillsign", "docinfo", "split", "compress", "from",
                "ocr", "standards", "protect", "redact", "sign"}


# Phase 88 – the "not available yet" rule in PDF Tools: what each tool's buttons need, said on them while it is missing
# (the owner: "there is no PDF open … but the buttons opacity are 100 percent so user get confused")
_NEEDS_FILE_TEXTS = {                       # buttons (by their words) that work on the open file only
    "protect": {"Remove protection"}, "redact": {"Find", "Mark an area…", "Clear marks"},
    "review": {"Edit…", "Done", "Delete", "Save as…", "Save"}, "fillsign": {"Change text…", "Remove"},
    "forms": {"Fill in"}, "docinfo": {"Save"},
}
_NEEDS_FILE_TIPS = {"docinfo": {"Add a bookmark to the page shown", "Rename", "Point it at the page shown", "Move up",
                                "Move down", "Put it under the one above", "Bring it out one level",
                                "Delete (and what is under it)", "Delete"}}


def _ready_rules(key: str, t) -> None:
    from PySide6.QtWidgets import QAbstractButton
    from . import ready
    if key == "edit":
        return                                                  # (its own rules, in EditTool)
    f = getattr(t, "file", None)

    def has_file(t=t, f=f) -> bool:
        p = (getattr(f, "accepted", "") or getattr(f, "path", "")) if f is not None else ""
        return bool(p) and os.path.exists(p)
    if key == "merge":
        rows = lambda: t.table.rowCount() > 0                   # noqa: E731
        some = lambda: bool(t.table.selectedIndexes())          # noqa: E731  (30 Dec 2026)
        ready.needs(t.go, lambda: t.table.rowCount() >= 2, "Add two files or more to merge")
        for b in t.findChildren(QAbstractButton):
            if b.text() in ("Remove", "Up", "Down", "Clear all") or b.toolTip().split(" (")[0] in ("Remove", "Up", "Down"):
                if b.text() == "Clear all":
                    ready.needs(b, rows, "Add files first")
                else:
                    ready.needs(b, lambda: rows() and some(), lambda: "Choose a file in the list first" if rows() else
                                "Add files first")
        return
    if key == "to":
        ready.needs(t.go, lambda: t.list.count() > 0, "Add files or a web page first")
        for b in t.findChildren(QAbstractButton):
            if b.text() == "Clear all":
                ready.needs(b, lambda: t.list.count() > 0, "Add files first")
            elif b.text() in ("Remove", "Up", "Down") or b.toolTip().split(" (")[0] in ("Remove", "Up", "Down"):
                ready.needs(b, lambda: bool(t.list.selectedItems()), lambda: "Choose a file in the list first" if t.list.count()
                            else "Add files first")
        return
    if key == "batch":
        ready.needs(t.go, lambda: bool(t.files) or (bool(t.src.path) and os.path.isdir(t.src.path)),
                    "Choose a folder first")
        return
    if key == "compare":
        both = lambda: all(bool(x.path) and os.path.isfile(x.path) for x in (t.old, t.new))   # noqa: E731
        ready.needs(t.go, both, "Choose both PDFs first")
        for b in t.findChildren(QAbstractButton):
            if b.text() in ("Swap", "Clear"):
                ready.needs(b, lambda: any(bool(x.path) for x in (t.old, t.new)), "Choose a PDF first")
        return
    if f is None:
        return
    texts = _NEEDS_FILE_TEXTS.get(key, set())
    tips = _NEEDS_FILE_TIPS.get(key, set())
    for b in t.findChildren(QAbstractButton):
        if b is getattr(f, "close_b", None) or b in f.findChildren(QAbstractButton):
            continue                                            # (the file field's own Browse / ✕)
        if (b.objectName() == "primary" or b.text().replace("&&", "&") in texts or
                b.toolTip().split(" (")[0] in tips):
            ready.needs(b, has_file, "Open a PDF first")
    _ready_picks(key, t, has_file)


def _ready_picks(key: str, t, has_file) -> None:
    """30 Dec 2026: a button that works on the thing chosen in a list says so while nothing is chosen (before, the click did
    nothing at all and nobody knew why)."""
    from PySide6.QtWidgets import QAbstractButton
    from . import ready
    rules = []                                                  # (its words or tip, is it ready, what is missing)
    if key == "review":
        rules = [({"Reply…", "Edit…", "Done"}, lambda: bool(t._current()), "Choose a comment in the list first"),
                 ({"Delete"}, lambda: bool(t.sel_xref or t._current()), "Choose a comment first"),
                 ({"Summary…"}, lambda: t.tree.topLevelItemCount() > 0, "No comments in this PDF yet")]
    elif key == "fillsign":
        picked = lambda: t.sel if 0 <= t.sel < len(t.items) else t.list.currentRow()                         # noqa: E731
        rules = [({"Change text…"}, lambda: 0 <= picked() < len(t.items) and t.items[picked()].kind in ("text", "date"),
                  "Choose a text you added first"),
                 ({"Remove"}, lambda: 0 <= picked() < len(t.items), "Choose something you added first"),
                 ({"Save signed copy"}, lambda: bool(t.items), "Add something to the page first")]
    elif key == "docinfo":
        rules = [(_NEEDS_FILE_TIPS["docinfo"] - {"Add a bookmark to the page shown"}, lambda: t.bm.currentItem() is not None,
                  "Choose a bookmark in the list first"),
                 ({"Save it…"}, lambda: t.att.currentItem() is not None, "Choose a file in the list first")]
    elif key == "forms":
        rules = [({"Clear answers", "Save filled copy", "Fill many from a spreadsheet…"}, lambda: bool(t.editors),
                  "This PDF has no boxes to fill in – Make a form puts them there"),
                 ({"Rename…", "Delete"}, lambda: t.flist.currentRow() >= 0, "Choose a box in the list first"),
                 ({"Save the form"}, lambda: t.flist.count() > 0, "Put a box on the page first")]
    elif key == "redact":
        rules = [({"Clear marks"}, lambda: t.list.count() > 0, "Nothing is marked yet")]
    for names, check, why in rules:
        for b in t.findChildren(QAbstractButton):
            if b.text().replace("&&", "&") in names or (not b.text() and b.toolTip().split(" (")[0] in
                                                        {n.split(" (")[0] for n in names}):
                ready.needs(b, lambda check=check: has_file() and check(),
                            lambda why=why: why if has_file() else "Open a PDF first")
    if key == "docinfo":                                         # (two buttons named Remove: a link, an attached file)
        for tab, lst, why in ((1, t.links, "Choose a link in the list first"), (2, t.att, "Choose a file in the list first")):
            for b in t.tabs.widget(tab).findChildren(QAbstractButton):
                if b.text() == "Remove":
                    ready.needs(b, lambda lst=lst: has_file() and lst.currentItem() is not None,
                                lambda why=why: why if has_file() else "Open a PDF first")


class BackButton(QPushButton):
    """Phase 109.5: "← Back to the Reader · <book>" – the book's name is shortened, or left out, when the top bar is
    short of room (a 1366-pixel screen with a long file name): the bar never grows because of it."""
    BASE = "Back to the Reader"

    def __init__(self, parent=None):
        super().__init__(theme.icon("arrow-left"), self.BASE, parent)
        self._name = ""
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)     # (may be narrower than its whole text)

    def set_name(self, name: str) -> None:
        self._name = " ".join((name or "").split())
        self.updateGeometry()
        self._fit()

    def _extra(self, text: str) -> int:
        return self.fontMetrics().horizontalAdvance(text) - self.fontMetrics().horizontalAdvance(self.text())

    def sizeHint(self):
        h = super().sizeHint()
        full = self.BASE + (f" · {self._name[:40]}" if self._name else "")
        return QSize(h.width() + self._extra(full), h.height())

    def minimumSizeHint(self):
        h = super().sizeHint()
        return QSize(h.width() + self._extra(self.BASE), h.height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def _fit(self) -> None:
        if not self._name:
            self.setText(self.BASE)
            return
        fm = self.fontMetrics()
        room = self.width() - self.minimumSizeHint().width() - fm.horizontalAdvance(" · ")
        name = fm.elidedText(self._name[:40], Qt.ElideRight, max(0, room))
        self.setText(self.BASE + (f" · {name}" if len(name) >= 4 else ""))


def ask_save_first(parent, title: str, text: str) -> int:
    """Save / Don't save / Cancel (Save is the default). Returns QMessageBox.Save, .Discard or .Cancel."""
    box = QMessageBox(QMessageBox.Question, title, text, QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                      parent)
    box.button(QMessageBox.Discard).setText("Don't save")
    box.setDefaultButton(QMessageBox.Save)
    box.setEscapeButton(QMessageBox.Cancel)
    return box.exec()


class PdfToolsPage(QWidget, Stepwise):
    back_requested = Signal(str)                 # Phase 109.5: "Back to the Reader" – the book's path

    def __init__(self, settings: Settings, parent=None, in_steps: bool = False):
        super().__init__(parent)
        self.start_making(self._make(settings), in_steps)

    def _make(self, settings: Settings):
        init_ui_relay()
        self.s = settings
        self.current_pdf = ""                    # Phase 80: the PDF you are working on (the last one a tool loaded)
        # Phase 109.5 (the owner's recording: no way back except the folded menu's unlabelled Library icon): a PDF
        # sent here from the Reader gets "← Back to the Reader · <book>" in the top bar of the tool showing
        self._return: tuple[str, str] | None = None      # (the book's path, its name)
        self.back_b = BackButton()
        self.back_b.setToolTip("Back to the Reader (the same page)")
        self.back_b.clicked.connect(self.go_back_to_reader)
        self.back_b.hide()
        self._seen: dict[str, tuple[str, float]] = {}   # tool -> (the file it has, the file's time when loaded)
        self.nav = ToolNav(keep_open=bool(getattr(settings, "pdf_groups_open", True)))
        self.nav.setFixedWidth(240)             # (30 Dec 2026: 224 cut two names)
        self.keep_groups = QCheckBox("Keep groups open")              # Phase 71: the owner's choice
        self.keep_groups.setToolTip("Keep groups open")
        self.keep_groups.setChecked(self.nav.keep_open)
        self.keep_groups.toggled.connect(self._keep_groups)
        nav_col = QWidget()
        nav_col.setFixedWidth(240)
        ncl = QVBoxLayout(nav_col)
        ncl.setContentsMargins(0, 0, 0, 0)
        ncl.setSpacing(4)
        ncl.addWidget(self.nav, 1)
        ncl.addWidget(self.keep_groups, 0, Qt.AlignLeft)
        self.stack = QStackedWidget()
        self.tools: dict[str, Tool] = {}
        self._classes = {"edit": EditTool, "merge": MergeTool, "split": SplitTool,
                         "compress": CompressTool, "from": FromPdfTool, "to": ToPdfTool, "ocr": OcrTool,
                         "protect": ProtectTool, "redact": RedactTool, "compare": CompareTool}
        from .scan_tool import ScanTool                    # Phase 32 (its own module)
        self._classes["scan"] = ScanTool
        from .pdf_extras import BatchTool, FormsTool, SignTool   # Phase 65
        self._classes.update(forms=FormsTool, sign=SignTool, batch=BatchTool)
        from .pdf_review import DocInfoTool, FillSignTool, ReviewTool      # Phase 76
        self._classes.update(review=ReviewTool, fillsign=FillSignTool, docinfo=DocInfoTool)
        from .pdf_pagetools import PageSetupTool, StampsTool, StandardsTool   # Phase 79
        self._classes.update(pagesetup=PageSetupTool, stamps=StampsTool, standards=StandardsTool)
        self._holders: dict[str, QWidget] = {}
        for key, name, icon, desc in TOOLS:
            if key == "pages":                              # Organise pages = a view of the Edit tool (Phase 34)
                continue
            holder = QWidget()
            QVBoxLayout(holder).setContentsMargins(16, 0, 0, 0)
            self._holders[key] = holder
            self.stack.addWidget(holder)
        self.nav.currentRowChanged.connect(lambda r: self.show_tool(TOOLS[r][0]))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(nav_col)
        lay.addWidget(self.stack, 1)
        self.setAcceptDrops(True)
        yield
        yield from self._first_tool()
        self.nav.setCurrentRow(0)
        from .. import app_keys as ak
        # (Phase 140: whenever this page is on screen – right after the page's own key the keyboard isn't on it yet, and Ctrl+O did nothing)
        ak.bind(self, self.s, "pdf.print", self.print_current, Qt.WindowShortcut)
        ak.bind(self, self.s, "pdf.open", self.open_dialog, Qt.WindowShortcut)          # (2.43.1: Ctrl+O – the tool on screen)
        # Phase 82: unsaved changes are copied to the recovery folder every few seconds (see autosave)
        self._rec_seen: dict[str, object] = {}
        self._rec_timer = QTimer(self, interval=RECOVERY_SECONDS * 1000)
        self._rec_timer.timeout.connect(self.autosave)
        self._rec_timer.start()

    def _first_tool(self):
        """Phase 140: Edit text & pictures, the tool that shows first, made in steps."""
        t = EditTool(self, in_steps=True)
        while t.make_more():
            yield
        yield
        self._place_tool("edit", t)
        yield

    def _keep_groups(self, on: bool):
        """Phase 71: groups stay open (on) or one at a time (off; the others close now) – remembered."""
        self.nav.keep_open = on
        if not on:
            cur = self.nav.currentItem()
            mine = cur.parent() if cur is not None and cur.parent() is not None else None
            for g in self.nav.groups:
                if g is not mine and g.isExpanded() and (mine is not None or g is not self.nav.groups[0]):
                    g.setExpanded(False)
        self.s.pdf_groups_open = on
        try:
            from .. import config
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass

    def print_current(self):
        """Ctrl+P (Phase 32): print the PDF open in the tool on screen – or choose one to print."""
        t = self.tools.get(self.current_tool())
        if hasattr(t, "print_pages"):                    # Scan & enhance: the pages as they look there (Phase 35)
            if t.pages:
                t.print_pages()
                return
        view = getattr(t, "view", None) or getattr(t, "vnew", None)
        doc = getattr(view, "doc", None)
        if doc is not None and getattr(doc, "page_count", 0):
            from .printing import print_document
            print_document(self, doc, getattr(view, "pno", 0), doc_title(t, doc))
            return
        path, _ = QFileDialog.getOpenFileName(self, "Print a PDF", last_folder(), PDF_FILTER)
        if path:
            remember_folder(path)
            from .printing import print_document
            d = fitz.open(path)
            try:
                if d.needs_pass:
                    QMessageBox.information(self, "Print", "This PDF has a password – open it in a tool first.")
                    return
                print_document(self, d, 0, os.path.basename(path))
            finally:
                d.close()

    def tool(self, key: str) -> Tool:
        key = "edit" if key == "pages" else key
        if key not in self.tools:
            self._place_tool(key, self._classes[key](self))
        return self.tools[key]

    def _place_tool(self, key: str, t: Tool) -> None:
        t.merge_file_into_header()                      # (Phase 67: the file in the top bar)
        if key in FORM_TOOLS:                           # (a form reads better than a 1,600-pixel-wide one)
            t.setMaximumWidth(1080)
        from . import pages_beside
        self._holders[key].layout().addWidget(pages_beside.PagesBeside(t, self) if key in pages_beside.TOOLS else t)
        self.tools[key] = t
        f = getattr(t, "file", None)
        if isinstance(f, FileField):                    # Phase 80: what each tool loads becomes the current PDF
            f.loaded.connect(lambda p, k=key: self._loaded(k, p))
            f.closed.connect(lambda k=key: QTimer.singleShot(0, lambda: self._closed(k)))
        _ready_rules(key, t)

    def _loaded(self, key: str, path: str):
        if path and path.lower().endswith(".pdf") and os.path.isfile(path):
            self._seen[key] = (_pw_key(path), _mtime(path))
            if key == "edit":
                self._seen["edit:" + _pw_key(path)] = _mtime(path)
            if key in SHARED_TOOLS:
                self.current_pdf = path

    def _closed(self, key: str):
        """A tool closed its PDF (✕): when that was the current one and no PDF is open in Edit, nothing follows you
        any more; with PDFs still open in Edit, the one showing there becomes the current one."""
        t = self.tools.get(key)
        if t is None or t.loaded_path():
            if key == "edit" and t is not None and t.loaded_path():
                self.current_pdf = t.loaded_path()
            return
        seen = self._seen.pop(key, None)
        if seen and seen[0] == _pw_key(self.current_pdf or ""):
            ed = self.tools.get("edit")
            self.current_pdf = ed.loaded_path() if ed is not None and key != "edit" else ""

    def show_tool(self, key: str, push: bool = True):
        """"pages" (Organise pages) is the Edit tool showing all pages of the same document. Phase 80: the tool gets
        the PDF you are working on (`push`) – after asking to save changes another tool still holds."""
        real = "edit" if key == "pages" else key
        prev = self._showing()
        cur = self.current_pdf if push and real in SHARED_TOOLS and os.path.isfile(self.current_pdf or "") else ""
        ed = self.tools.get("edit")
        now = ed.session if ed is not None and push and real != "edit" else None
        if now is not None and prev != "edit" and _pw_key(self.tools[prev].loaded_path() or "" if prev else "") != _pw_key(now.path):
            now = None                               # (that tool worked on another file)
        if now is not None and real in live_doc.FROM_OPEN:
            cur = now.path                           # 30 Dec 2026: these work on what is open, saved or not, PDF or photo
        elif now is not None and not now.is_pdf and real in SHARED_TOOLS:
            cur = self._photo_as_pdf(ed, now, real)
            if not cur:
                self.mark_tool(prev)
                return self.tools[prev]
        elif cur and prev and prev != real and not self._leave("edit" if now is not None else prev, real, cur):
            self.mark_tool(prev if prev != "edit" or not self.tools["edit"].organising else "pages")
            return self.tools[prev]
        t = self.tool(real)
        self.stack.setCurrentWidget(self._holders[real])
        if real == "edit":
            t.set_organise(key == "pages")
        self.mark_tool(key)
        self._place_back(t)
        if cur:
            self._give(real, t, cur)
        elif push and real in ("merge", "compare") and os.path.isfile(self.current_pdf or ""):
            if real == "merge" and t.table.rowCount() == 0:          # (merge it with others: it comes first)
                t.add_files([self.current_pdf])
            elif real == "compare" and not t.new.path:   # (2.42.2: the PDF you worked on is "your version")
                t.new.set(self.current_pdf)
        return t

    def _photo_as_pdf(self, ed, session, key: str) -> str:
        """30 Dec 2026: a photo or e-book is open and this tool works on a PDF file (before, it came up empty). "" = stay."""
        name = next((n for k, n, *_ in TOOLS if k == key), key)
        if QMessageBox.question(self, "PDF Tools", f"{name} works on a PDF file. Save {os.path.basename(session.path)} as a "
                                "PDF first?", QMessageBox.Save | QMessageBox.Cancel, QMessageBox.Save) != QMessageBox.Save:
            return ""
        ed._save_as()
        return session.path if session.is_pdf else ""

    # ------------------------------------------------------------------ Phase 109.5: back to the Reader
    def set_return(self, path: str, name: str = "") -> None:
        """The PDF on screen came from the Reader: the top bar offers the way back to it."""
        self._return = (path, name or os.path.splitext(os.path.basename(path))[0])
        self.back_b.set_name(self._return[1])
        t = self.tools.get(self._showing())
        if t is not None:
            self._place_back(t)

    def clear_return(self) -> None:
        self._return = None
        self.back_b.hide()

    def _place_back(self, t: Tool) -> None:
        """The button sits at the start of the shown tool's top bar (a tool without one: not shown there)."""
        if self._return is None:
            self.back_b.hide()
            return
        row = getattr(t, "top_row", None) or getattr(t, "head_row", None)
        if row is None:
            self.back_b.hide()
            return
        if row.indexOf(self.back_b) != 0:
            holder = self.back_b.parentWidget()
            was = holder.layout() if holder is not None else None
            if was is not None and was is not row and was.indexOf(self.back_b) >= 0:
                was.removeWidget(self.back_b)            # (from the last tool's bar to this one's)
            row.insertWidget(0, self.back_b)
        self.back_b.show()

    def _unsaved_for(self, path: str) -> list:
        """The tools holding changes to `path` that aren't in the file yet."""
        key = _pw_key(path)
        out = []
        for name, t in self.tools.items():
            if name == "edit":
                i = t.doc_index(path)
                if i >= 0:
                    s = t.docs[i]["session"]
                    if s.is_pdf and (s.dirty or (s is t.session and t._pending())):
                        out.append(t)
            elif t.unsaved() and _pw_key(t.loaded_path() or "") == key:
                out.append(t)
        return out

    def go_back_to_reader(self) -> bool:
        """"← Back to the Reader": changes to the book not saved yet are asked about first (Save / Don't save /
        Cancel – Don't save leaves them here, unsaved); then the Reader shows the book at the page you left,
        read from the file again. False = you stay here."""
        if self._return is None:
            return False
        path = self._return[0]
        holders = self._unsaved_for(path)
        if holders:
            a = ask_save_first(self, "PDF Tools", f"{os.path.basename(path)} has changes that aren't saved yet. Save "
                                                  f"them before going back to the Reader?\n\n(Don't save: they stay "
                                                  f"here, unsaved, and the Reader shows the file as it is saved.)")
            if a == QMessageBox.Cancel:
                return False
            if a == QMessageBox.Save:
                for t in holders:
                    if t.key == "edit":
                        t.switch_to(t.doc_index(path))
                    if not t.save_for_others():
                        return False                     # (couldn't save – said in the tool; you stay)
        self.clear_return()
        self.back_requested.emit(path)
        return True

    def _showing(self) -> str:
        w = self.stack.currentWidget()
        return next((k for k, h in self._holders.items() if h is w and k in self.tools), "")

    def _leave(self, prev: str, nxt: str, path: str) -> bool:
        """Leaving a tool whose changes to this PDF aren't saved, for a tool that reads the saved file: save them
        first? False = stay."""
        t = self.tools.get(prev)
        if t is None or not t.unsaved() or _pw_key(t.loaded_path() or "") != _pw_key(path):
            return True
        name = next((n for k, n, *_ in TOOLS if k == nxt), nxt)
        a = QMessageBox.question(
            self, "PDF Tools", f"{os.path.basename(path)} has changes that aren't saved yet. {name} works on the "
                               "saved file – save them first?\n\n(Not now: they stay here, unsaved, and the other "
                               "tool shows the file as it was saved.)",
            QMessageBox.Save | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Save)
        if a == QMessageBox.Cancel:
            return False
        if a == QMessageBox.Save:
            return t.save_for_others()
        return True

    def _give(self, key: str, t: "Tool", path: str):
        """The current PDF into tool `t` – unless it holds unsaved changes to another file. The same file changed
        on disk since the tool loaded it (another tool saved it): loaded again when nothing there is unsaved."""
        have = t.loaded_path()
        same = _pw_key(have) == _pw_key(path) if have else False
        if key == "edit":
            i = t.doc_index(path)
            if i >= 0:
                changed = self._seen.get("edit:" + _pw_key(path)) not in (None, _mtime(path))
                if changed and t.docs[i]["session"].dirty:
                    t.switch_to(i)
                    t.result.fail(f"{os.path.basename(path)} was changed by another tool since you started editing "
                                  "it here – Save would overwrite those changes; use Save as… to keep both.")
                    return
                if changed:
                    t.reload_if_changed(path)
                t.switch_to(t.doc_index(path))
            else:
                t.open_path(path)
            self._seen["edit:" + _pw_key(path)] = _mtime(path)
            return
        if same:
            seen = self._seen.get(key)
            if seen and seen[0] == _pw_key(path) and seen[1] != _mtime(path) and not t.unsaved() and \
                    getattr(t, "doc", None) is not None:
                t.path = ""                                   # (another tool saved it: read it again)
                t.open_path(path)
            return
        if have and t.unsaved():
            t.result.fail(f"This tool still has unsaved changes to {os.path.basename(have)} – save or close it to "
                          f"work on {os.path.basename(path)}.")
            return
        t.open_path(path)


    def mark_tool(self, key: str):
        row = [k for k, *_ in TOOLS].index(key)
        if self.nav.currentRow() != row:
            self.nav.quiet = True                         # (the groups still open and close – only the tool
            try:                                          #  isn't asked for twice)
                self.nav.setCurrentRow(row)
            finally:
                self.nav.quiet = False

    def current_tool(self) -> str:
        return TOOLS[self.nav.currentRow()][0]

    def status_text(self) -> str:
        """Phase 106: the status bar's line – the page you are on, its paper size, the zoom and (in Edit) how many
        things are on the page."""
        t = self.tools.get(self.current_tool())
        v = getattr(t, "view", None)
        doc = getattr(v, "doc", None)
        if v is None or doc is None or doc.is_closed or not (0 <= v.pno < doc.page_count):
            return ""
        parts = [f"Page {v.pno + 1} of {doc.page_count}", paper_name(doc[v.pno].rect),
                 f"{round(v.zoom_factor() * 100)} %"]
        session = getattr(t, "session", None)
        if session is not None and getattr(session, "doc", None) is doc:
            key = (id(session), getattr(session, "version", 0), v.pno)
            if getattr(self, "_objs_key", None) != key:
                try:
                    if getattr(t, "_search_scan", None) is not None and t._search_scan():
                        key, n = None, -1                    # (Phase 140: counted when the page has been looked through)
                    else:
                        n = len(pe.text_blocks(doc, v.pno)) + len(po.objects(doc, v.pno))
                except Exception:  # noqa: BLE001
                    n = -1
                self._objs_key, self._objs_n = key, n
            if self._objs_n >= 0:
                parts.append(f"{self._objs_n} thing{'s' if self._objs_n != 1 else ''} on this page")
        return "  ·  ".join(parts)

    def open_path(self, path: str, tool: str = ""):
        """Open a file in a tool (default: the one showing, or Edit)."""
        self.show_tool(tool or self.current_tool(), push=False).open_path(path)

    def open_here(self, path: str):
        """Phase 80: a PDF a tool made, opened in Edit text & pictures next to the ones open there."""
        self.open_path(path, "edit")

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        t = self.tool(self.current_tool())
        if isinstance(t, (MergeTool, ToPdfTool)) or t.key == "batch":
            t.dropEvent(e)
            return
        files = drops.files_in(e.mimeData())
        if files:
            e.acceptProposedAction()
            self.take_drop(files, e.position().toPoint())

    not_here = Signal(list, str)                        # 30 Dec 2026: files no PDF tool can use

    def take_drop(self, files: list[str], pos=None) -> None:
        """Files dropped anywhere on the page (30 Dec 2026). With a PDF open in Edit a picture goes on the page where it was dropped
        (before: it was opened as a second document); PDFs and documents open beside it. The other tools take the first file."""
        mine, rest = [f for f in files if drops.usable(f, "pdf")], [f for f in files if not drops.usable(f, "pdf")]
        t = self.tool(self.current_tool())
        if hasattr(t, "add_files") and isinstance(t, MergeTool):
            t.add_files(mine)
        elif isinstance(t, ToPdfTool):
            t.add_paths(mine)
        elif t.key == "edit":
            pics = [f for f in mine if drops.ext_of(f) in MergeTool.PICTURES + (".svg", ".heif", ".avif")]
            if pics and t.session is not None and t.session.is_pdf and not t._cropping:
                c = t.view.canvas
                t.drop_pictures(pics, c.mapFrom(self, pos) if pos is not None and c.isVisible() else None)
                mine = [f for f in mine if f not in pics]
            for f in mine:
                t.open_path(f)
        elif mine:
            t.open_path(mine[0])
        if rest:
            self.not_here.emit(rest, "pdf")

    def open_dialog(self):
        """Ctrl+O: the Browse… of the tool on screen (Edit: open another PDF next to the ones open)."""
        t = self.tools.get(self.current_tool() or "")
        if t is None:
            return
        if hasattr(t, "_open_another"):
            t._open_another()
            return
        f = getattr(t, "file", None)
        if isinstance(f, FileField):
            f._browse()
            return
        add = getattr(t, "_add", None)
        if callable(add):
            add()

    # ------------------------------------------------------------------ Phase 82: never lose your work
    def _unsaved_docs(self) -> dict:
        """key → (version or None, (tool, target), how to get the bytes) for every PDF with unsaved changes."""
        from .. import recovery
        out = {}
        ed = self.tools.get("edit")
        if ed:
            for d in ed.docs:
                s = d["session"]
                if s.is_pdf and s.dirty:
                    tok = getattr(s, "_rec_token", None)      # (2.43.1: not id(s) – Python gives a closed PDF's
                    if tok is None:                          #  number to the next one, which then looked copied)
                        tok = s._rec_token = next(_REC_TOKENS)
                    out[recovery.key("edit", s.path)] = ((tok, s.version), ("edit", s.path), s.recovery_copy,
                                                         s.doc.page_count)
        for name in ("review", "forms"):
            t = self.tools.get(name)
            doc = getattr(t, "doc", None) if t else None
            if doc is not None and getattr(t, "dirty", False) and getattr(t, "path", ""):
                target = t.path if name == "review" else t.default_out(t.path, "_form")
                out[recovery.key(name, target)] = (None, (name, target), lambda doc=doc: _doc_bytes(doc),
                                                   doc.page_count)
        return out

    def autosave(self) -> int:
        """Copy every PDF with unsaved changes that changed since the last copy; remove the copies of PDFs saved,
        closed or discarded since. Returns how many were written. (Big files – over RECOVERY_MAX_MB – are left
        out: copying them every few seconds would slow the app down.)"""
        from .. import recovery
        import hashlib
        written = 0
        docs = self._unsaved_docs()
        for k, (ver, (tool, target), get, pages) in docs.items():
            try:
                if os.path.getsize(target) > RECOVERY_MAX_MB * 1024 * 1024:
                    continue
            except OSError:
                pass
            if ver is not None and self._rec_seen.get(k) == ver:
                continue
            try:
                data = get()
            except Exception as e:  # noqa: BLE001  (a copy that can't be made must never stop the work)
                log.warning("autosave: %s: %s", target, e)
                continue
            mark = ver if ver is not None else hashlib.md5(data).hexdigest()
            if self._rec_seen.get(k) == mark:
                continue
            try:
                recovery.save(tool, target, data, pages)
            except OSError as e:
                log.warning("autosave: couldn't write the recovery copy of %s: %s", target, e)
                continue
            self._rec_seen[k] = mark
            written += 1
        for m in recovery.mine() if recovery.kept else ():   # (saved, closed or discarded since: not needed)
            if m["key"] not in docs and m.get("tool") != "reader":      # (the Reader keeps its own – Phase 92)
                recovery.remove(m["key"])
                self._rec_seen.pop(m["key"], None)
        return written

    def restore(self, entries: list[dict]) -> int:
        """Open copies from the recovery folder in Edit text & pictures (unsaved; Save writes to their files)."""
        from .. import recovery
        ed = self.show_tool("edit")
        n = 0
        for m in entries:
            if ed.open_recovered(m):
                recovery.remove(m["key"])                    # (from now on this start's autosave keeps it)
                self._rec_seen.pop(m["key"], None)
                n += 1
        self.autosave()
        return n

    def shutdown(self) -> bool:
        ed = self.tools.get("edit")
        if ed and not ed.keep_all_changes():                # (Phase 80: every PDF open there)
            return False
        fo = self.tools.get("forms")                       # Phase 65: boxes added and not saved
        if fo and not fo.keep_changes():
            return False
        for key in ("review", "fillsign", "docinfo"):      # Phase 76: comments / items / bookmarks not saved
            t = self.tools.get(key)
            if t and not t.keep_changes():
                return False
        from .. import recovery                            # (Phase 82: every unsaved PDF was asked about)
        self._rec_timer.stop()
        recovery.clear_mine()
        return True
