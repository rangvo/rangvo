"""Library & Reader page.

Bookshelf: covers, All / Recently read / Favourites / Authors / Tags / Formats, search, add files
or folders, sync (cloud folder or WebDAV).
Reader: single page, two pages side by side or continuous scroll; fit width/page and zoom;
12 colour themes incl. night and blue-light filter; font size for EPUB/MOBI/FB2/TXT; reflowed
text view (trimmed blank lines, justified); table of contents; search; bookmarks; PDF
annotations (highlight, underline, strike-out, squiggly, sticky notes, freehand pen) saved into the
PDF; PDF form filling; dictionary look-up (double-click a word) and translate; read aloud
(adjustable speed, continues to the next page); auto-scroll (smooth, line by line, page by page).

Phase 46: a Home (gui/library_home.py – greeting, Continue reading, What to read next?, New on your shelf, the
reading calendar), a details page for every book, collapsible Authors / Series / Formats with counts, and the reader
counts real reading time (reading_log.ReadingClock) for the calendar.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict, deque

import pymupdf
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QProgressBar,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QPushButton, QScrollArea, QSpinBox, QSplitter,
                               QStackedWidget, QTabWidget, QTextBrowser, QToolButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget, QWidgetAction, QApplication)

from shiboken6 import isValid

from .. import paths, reader_comfort as rcm, reader_core as rc
from ..config import Settings
from ..library import Book, Library, unknown_author
from . import spell_ui, theme
from .steps import Stepwise
from .bridge import run_in_thread
from .files import show_in_folder

log = logging.getLogger(__name__)

GAP = 14


def pix_to_qimage(pix: pymupdf.Pixmap) -> QImage:
    fmt = QImage.Format_RGB888 if pix.n == 3 else QImage.Format_RGBA8888
    return QImage(pix.samples, pix.width, pix.height, pix.stride, fmt).copy()


# =========================================================================== canvas
COVER_DUE = Qt.UserRole + 7    # Phase 143: a book on the list whose cover isn't shown yet
AHEAD_MS = 220                 # Phase 143: a page that stood this long – the next one is drawn


def _tell(w: QWidget, text: str) -> None:
    """A result in the window's bottom line – nothing to close (30 Dec 2026; a problem still opens a window)."""
    bar = getattr(w.window(), "statusBar", None)
    if bar is not None:
        bar().showMessage(text, 10000)


class PageCanvas(QWidget):
    """Paints the visible pages; handles annotation tools and word look-up."""
    word_clicked = Signal(int, float, float)          # page, x, y (page coordinates)
    annotated = Signal(int)
    selected = Signal(int, str)                       # Phase 91: page, the selected text (released)

    def __init__(self, reader: "ReaderView"):
        super().__init__()
        self.r = reader
        self.slots: list[tuple[int, QRect]] = []
        self.cache: OrderedDict[tuple, QPixmap] = OrderedDict()
        self.tool = "select"
        self._drag: QPoint | None = None
        self._cur: QPoint | None = None
        self._ink: list[QPoint] = []
        self.book_geo: dict | None = None   # Phase 48: the open book's geometry (Book view)
        self.turning = None                 # Phase 49: a page turn in progress (page_curl.Curl / Slide)
        self._curl_drag = None              # Phase 49: (curl, press point, held point at press, [(t, x)…])
        self.sel: tuple[int, list] | None = None   # Phase 91: (page, the selected words)
        self.reading: tuple[int, list] | None = None   # Phase 91: (page, the words being read aloud)
        self._words: dict = {}                     # page → its words (for selecting)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

    def _made_page(self, kind: str, zoom: float) -> QPixmap:
        """Phase 52: pages the book doesn't have – its back cover (the front cover's colour, title, description,
        author) and an empty page after an odd last page (the chosen paper)."""
        from . import book_view
        dpr = self.devicePixelRatioF()
        r = self.r
        n = r.doc.page_count
        ref = 0 if kind == book_view.BACK else n - 1
        if kind == book_view.BACK:                         # exactly the front cover's picture size
            fr = self.pixmap(0, zoom)
            w, h = fr.width(), fr.height()
        else:
            import math
            w0, h0 = r._page_size(ref)
            w, h = max(1, math.ceil(w0 * zoom * dpr)), max(1, math.ceil(h0 * zoom * dpr))
        key = (kind, w, h, r.theme, self.paper_kind(), getattr(r.book, "id", ""))
        pm = self.cache.get(key)
        if pm is None:
            if kind == book_view.BACK:
                front = self.pixmap(0, zoom).toImage()
                b = r.book
                desc = (getattr(b, "description", "") or "") if getattr(b, "desc_source", "") != "opening" else ""
                img = book_view.back_cover(front, w, h, getattr(b, "title", "") or "", getattr(b, "author", "") or "",
                                           desc)
            else:
                img = QImage(w, h, QImage.Format_RGB32)
                img.fill(QColor(rc.THEMES.get(r.theme, rc.THEMES["Normal"])[0]
                                if isinstance(rc.THEMES.get(r.theme, rc.THEMES["Normal"])[0], str) else "#ffffff"))
                if self.paper_kind() != "white":
                    img = book_view.paper_image(img, self.paper_kind())
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(dpr)
            self.cache[key] = pm
            while len(self.cache) > 24:
                self.cache.popitem(last=False)
        return pm

    def paper_kind(self) -> str:
        """Phase 50: the paper the pages look printed on – only with the Normal reading theme (the others are
        their own colours)."""
        if self.r.theme != "Normal":
            return "white"
        from .book_view import PAPERS
        k = getattr(self.r.s, "reader_paper", "offset")
        return k if k in PAPERS else "offset"

    def paper_color(self) -> str:
        paper, _ink = rc.THEMES.get(self.r.theme, rc.THEMES["Normal"])
        if self.r.theme == "Normal":
            from .book_view import paper as _paper
            tint = _paper(self.paper_kind())["tint"]
            if tint:
                return tint
        return paper if isinstance(paper, str) else "#ffffff"

    def words(self, page: int) -> list:
        key = (id(self.r.doc), page)
        if key not in self._words:
            if len(self._words) > 12:
                self._words.clear()
            self._words[key] = rc.page_words(self.r.doc, page) if self.r.doc else []
        return self._words[key]

    def selected_text(self) -> str:
        return rc.words_text(self.sel[1]) if self.sel else ""

    def clear_selection(self):
        if self.sel is not None:
            self.sel = None
            self.update()

    def invalidate(self, page: int | None = None):
        self._words.clear()
        if page is None:
            self.cache.clear()
        else:
            for k in [k for k in self.cache if k[0] == page]:
                del self.cache[k]
        self.update()

    def _key(self, page, zoom: float) -> tuple:
        ink = bool(getattr(self.r, "ink", False))                  # Phase 110: darker ink for faded scans
        return (page, round(zoom, 3), self.r.theme, round(self.devicePixelRatioF(), 2), self.paper_kind(), ink)

    def drawn(self, page, zoom: float) -> bool:
        return self._key(page, zoom) in self.cache

    def pixmap(self, page, zoom: float) -> QPixmap:
        if isinstance(page, str):                          # Phase 52: the back cover / an empty page (made here)
            return self._made_page(page, zoom)
        key = self._key(page, zoom)
        dpr, kind, ink = self.devicePixelRatioF(), key[4], key[5]
        pm = self.cache.get(key)
        if pm is None:
            pix = rc.render_page(self.r.doc, page, zoom * dpr, self.r.theme, ink_darken=ink)
            img = pix_to_qimage(pix)
            if kind != "white":                            # Phase 50: the chosen paper (Normal reading theme)
                from .book_view import paper_image
                img = paper_image(img, kind)
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(dpr)
            self.cache[key] = pm
            while len(self.cache) > 24:
                self.cache.popitem(last=False)
        else:
            self.cache.move_to_end(key)
        return pm

    def paintEvent(self, e):
        p = QPainter(self)
        paper, _ink = rc.THEMES.get(self.r.theme, rc.THEMES["Normal"])
        p.fillRect(self.rect(), QColor(theme.BG))
        vis = e.rect()
        booklike = bool(self.book_geo) and self.r.booklike()
        turning = self.turning
        if turning is not None and not self.r.doc:                # the book was closed during a turn
            self.turning = turning = None
        if turning is not None and getattr(turning, "kind", "") == "curl":     # Phase 49: a page curling over
            from . import book_view

            def under():
                if booklike:
                    book_view.paint(self, p, left=turning.left, right=turning.under)   # (spine line included –
                elif turning.under is not None:                                       #  under the sheet, never on it)
                    pm = self.pixmap(turning.under, self.r.zoom)
                    p.fillRect(turning.rect.adjusted(3, 3, 3, 3), QColor(0, 0, 0, 90))
                    p.drawPixmap(turning.rect.topLeft(), pm)

            p.save()
            try:
                turning.sheen = book_view.paper(self.paper_kind())["sheen"]

                def decorate(pm, side):                   # Phase 50: the bow of that side (thick side higher)
                    return book_view.decorated(pm, side, book_view.bow(self, side))
                turning.paint(p, under, self.paper_color(), decorate if booklike else None)
                p.restore()
                return
            except Exception:  # noqa: BLE001 – a drawing problem must never take the reader down: show the page
                p.restore()
                log.exception("page curl could not be drawn")
                self.turning = turning = None
                self._curl_drag = None
                p.fillRect(self.rect(), QColor(theme.BG))
        if turning is not None and getattr(turning, "kind", "") == "slide":
            w = self.width()
            off = int(turning.direction * (1 - turning.t) * w)
            p.drawPixmap(-turning.direction * int(turning.t * w), 0, turning.old)
            p.translate(off, 0)
        if booklike:                                           # Phase 48/49: two pages as an open book
            from . import book_view
            book_view.paint(self, p)
        for page, rect in ([] if booklike or not self.r.doc else self.slots):
            if not rect.intersects(vis):
                continue
            p.fillRect(rect.adjusted(3, 3, 3, 3), QColor(0, 0, 0, 90))
            p.drawPixmap(rect.topLeft(), self.pixmap(page, self.r.zoom))
            for hr in self.r.hits_on(page):
                p.fillRect(self.to_widget(page, hr), QColor(255, 200, 0, 90))
        if self.reading is not None:                           # Phase 91: the words being read aloud
            under = QColor(theme.MARK)
            under.setAlpha(42)
            for w in self.reading[1]:
                r = self.to_widget(self.reading[0], pymupdf.Rect(w[:4]))
                if not r.isNull():
                    p.fillRect(r.adjusted(-1, 0, 1, 1), under)
        if self.sel is not None:                               # Phase 91: the selected words
            sel_c = QColor(theme.MARK)
            sel_c.setAlpha(80)
            for w in self.sel[1]:
                r = self.to_widget(self.sel[0], pymupdf.Rect(w[:4]))
                if not r.isNull():
                    p.fillRect(r.adjusted(-1, -1, 1, 1), sel_c)
        if self._drag and self._cur and self.tool in rc.ANNOT_KINDS:      # 30 Dec 2026: the very words, while dragging
            page, words = self._marking(self._cur)
            c = QColor(*(int(255 * v) for v in rc.ANNOT_COLORS[self.tool]))
            c.setAlpha(110)
            for w in words:
                r = self.to_widget(page, pymupdf.Rect(w[:4]))
                if not r.isNull():
                    p.fillRect(r if self.tool == "highlight" else QRect(r.left(), r.bottom() - 2, r.width(), 3), c)
        if self._ink:
            path = QPainterPath(self._ink[0])
            for pt in self._ink[1:]:
                path.lineTo(pt)
            p.setPen(QPen(QColor(230, 30, 30), 2.5))
            p.drawPath(path)

    # ---- coordinates
    def slot_at(self, pos: QPoint):
        for page, rect in self.slots:
            if rect.contains(pos):
                return page, rect
        return None, None

    def to_page(self, rect: QRect, pos: QPoint) -> tuple[float, float]:
        z = self.r.zoom
        return (pos.x() - rect.x()) / z, (pos.y() - rect.y()) / z

    def to_widget(self, page: int, r: pymupdf.Rect) -> QRect:
        for pg, rect in self.slots:
            if pg == page:
                z = self.r.zoom
                return QRect(int(rect.x() + r.x0 * z), int(rect.y() + r.y0 * z), int(r.width * z), int(r.height * z))
        return QRect()

    # ---- mouse
    def _turn_zone(self, pos) -> int:
        """Phase 49: +1 / -1 on the outer part of the right / left page (where a page can be taken and turned)."""
        r = self.r
        if r.mode not in ("single", "dual") or r.page_effect() != "curl" or self.tool != "select" or not r.doc:
            return 0
        if self.book_geo and r.booklike():
            from .book_view import edge_zone
            return edge_zone(self, pos)
        if r.mode == "single" and self.slots:
            rect = QRectF(self.slots[0][1])
            if rect.top() <= pos.y() <= rect.bottom():
                if rect.right() - rect.width() * 0.25 <= pos.x() <= rect.right() + 12:
                    return 1
                if rect.left() - 12 <= pos.x() <= rect.left() + rect.width() * 0.25:
                    return -1
        return 0

    def mousePressEvent(self, e):
        self.setFocus()
        self.r._poke()
        if e.button() != Qt.LeftButton:
            return
        zone = self._turn_zone(e.position())
        if zone:                                               # Phase 49: take the page and turn it by hand
            curl = self.r.begin_curl(zone, e.position().y())
            if curl is not None:
                self._curl_drag = (curl, QPointF(e.position()), QPointF(curl.d), [(time.monotonic(), e.position().x())])
                self.setCursor(Qt.ClosedHandCursor)
                return
        self._drag = self._cur = e.position().toPoint()
        if self.tool == "pen":
            self._ink = [self._drag]
        if self.tool == "select":
            self.clear_selection()

    def _marking(self, to: QPoint) -> tuple:
        """(page, the words between where the drag began and `to`)"""
        page, rect = self.slot_at(self._drag)
        if not isinstance(page, int):
            return None, []
        return page, rc.words_between(self.words(page), self.to_page(rect, self._drag), self.to_page(rect, to))

    def mouseMoveEvent(self, e):
        if self._curl_drag is not None:                        # Phase 49: the paper follows the pointer
            curl, press, d0, track = self._curl_drag
            pos = e.position()
            curl.move_to(QPointF(d0.x() + pos.x() - press.x(), d0.y() + pos.y() - press.y()))
            track.append((time.monotonic(), pos.x()))
            del track[:-6]
            self.r._poke()
            return
        if self._drag is None:
            if self.tool == "select":
                self.setCursor(Qt.OpenHandCursor if self._turn_zone(e.position()) else Qt.ArrowCursor)
            return
        self._cur = e.position().toPoint()
        if self.tool == "pen":
            self._ink.append(self._cur)
        if self.tool == "select":                              # Phase 91: words follow the pointer
            page, rect = self.slot_at(self._drag)
            if page is not None and isinstance(page, int) and (self._cur - self._drag).manhattanLength() > 4:
                a = self.to_page(rect, self._drag)
                b = self.to_page(rect, self._cur)
                got = rc.select_words(self.words(page), a, b)
                self.sel = (page, got) if got else None
        self.update()

    def mouseReleaseEvent(self, e):
        if self._curl_drag is not None:                        # Phase 49: let go – finish the turn or fall back
            curl, press, _d0, track = self._curl_drag
            self._curl_drag = None
            self.setCursor(Qt.OpenHandCursor)
            moved = abs(e.position().x() - press.x()) + abs(e.position().y() - press.y())
            v = 0.0
            if len(track) >= 2 and track[-1][0] > track[0][0]:
                v = (track[-1][1] - track[0][1]) / max(1e-3, (track[-1][0] - track[0][0]) * 1000)   # px / ms
            self.r.release_curl(curl, clicked=moved < 5, velocity=v)
            return
        if self._drag is None:
            return
        start, end = self._drag, e.position().toPoint()
        self._drag = self._cur = None
        page, rect = self.slot_at(start)
        if page is None:
            self._ink = []
            self.update()
            return
        if self.tool == "select" and isinstance(page, int):    # Phase 91: a click follows a link; a drag selects
            if (end - start).manhattanLength() <= 4:
                x, y = self.to_page(rect, start)
                link = rc.link_at(self.r.doc, page, x, y)
                if link is not None:
                    self.r.follow_link(link)
            elif self.sel is not None:
                self.selected.emit(self.sel[0], self.selected_text())
            self.update()
            return
        try:
            if self.tool in rc.ANNOT_KINDS:
                self._drag = start
                _page, words = self._marking(end)
                self._drag = None
                if words and rc.add_markup_words(self.r.doc, page, words, self.tool):
                    self.annotated.emit(page)
            elif self.tool == "note":
                x, y = self.to_page(rect, start)
                text, ok = spell_ui.ask_text(self, "Sticky note", "Note:")
                if ok and text.strip():
                    rc.add_note(self.r.doc, page, x, y, text.strip())
                    self.annotated.emit(page)
            elif self.tool == "pen" and len(self._ink) > 2:
                pts = [self.to_page(rect, pt) for pt in self._ink]
                rc.add_ink(self.r.doc, page, [pts])
                self.annotated.emit(page)
        except rc.UnsupportedFormat as ex:
            QMessageBox.information(self, "Annotations", str(ex))
        self._ink = []
        self.update()

    def keyPressEvent(self, e):
        from PySide6.QtGui import QKeySequence
        if e.matches(QKeySequence.Copy) and self.sel is not None:     # Phase 91: Ctrl+C copies the selection
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(self.selected_text())
            return
        if e.key() == Qt.Key_Escape and self.sel is not None:
            self.clear_selection()
            return
        super().keyPressEvent(e)

    def contextMenuEvent(self, e):
        if self.sel is not None and self.tool == "select":     # Phase 91: right-click on a selection
            self.r.selection_menu(e.globalPos())
            return
        super().contextMenuEvent(e)

    def mouseDoubleClickEvent(self, e):
        page, rect = self.slot_at(e.position().toPoint())
        if page is not None:
            x, y = self.to_page(rect, e.position().toPoint())
            self.word_clicked.emit(page, x, y)


class ElidedLabel(QLabel):
    """A one-line label that shortens its text with "…" instead of growing the window (Phase 48)."""

    def __init__(self, text: str = "", **kw):
        super().__init__(**kw)
        from PySide6.QtWidgets import QSizePolicy
        self._full = text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setTextFormat(Qt.PlainText)
        self.setText(text)

    def setText(self, text: str):
        self._full = text or ""
        self.setToolTip(self._full if len(self._full) > 60 else "")
        self._elide()

    def text(self) -> str:
        return self._full

    def _elide(self):
        w = max(40, self.width() - 4)
        super().setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, w))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()


# =========================================================================== reader
class SpeedSpin(QDoubleSpinBox):
    """Phase 110: the voice speed as people say it – "1.0×" – while the stored value stays −1 … +1 (the PC's own voice
    takes it as it is; the natural voice maps it to 0.5 … 1.5 ×)."""

    def textFromValue(self, v: float) -> str:
        return rcm.speed_text(v)

    def valueFromText(self, text: str) -> float:
        v = rcm.speed_value(text)
        return self.value() if v is None else v

    def validate(self, text: str, pos: int):
        from PySide6.QtGui import QValidator
        ok = rcm.speed_value(text) is not None
        return (QValidator.Acceptable if ok else QValidator.Intermediate), text, pos


class ReaderView(QWidget):
    back = Signal()
    focus_changed = Signal(bool)                      # Phase 110: focus mode on / off (the window hides its menu)
    pdf_tools = Signal(str, str)                      # path, tool key (opens the PDF Tools page)
    details = Signal(str)                             # Phase 46: book id – show its details page

    def __init__(self, library: Library, settings: Settings, parent=None):
        super().__init__(parent)
        self.lib = library
        self.s = settings
        self.doc: rc.Document | None = None
        self.book: Book | None = None
        self.parked: Book | None = None                  # Phase 109.5: the book sent to PDF Tools (see park())
        self.page = 0
        self.closed_back = False                         # Phase 52: the book closed at the back (after its last page)
        self.zoom = 1.3
        self.fit = "width"                # width | page | manual
        self.mode = "single"              # single | dual | book (Phase 48) | scroll
        self.theme = "Normal"
        self.ink = bool(getattr(settings, "reader_ink_darken", False))   # Phase 110: darker ink for faded scans
        self._focus = False                               # Phase 110: focus mode – only the page
        self._focus_hidden: list = []
        self.dirty = False
        self.hits: list[tuple[int, pymupdf.Rect]] = []
        self._found: dict | None = None                   # Phase 143: the search that is going on, or was done last
        self.tts = None
        self.clock = None                 # Phase 46: reading_log.ReadingClock while a book is open
        self.timer_goal_s = 0.0           # Phase 46: a timed reading session (seconds of real reading wanted)
        self.timer_done_s = 0.0
        self._toc_cache: list = []

        # ---- toolbar
        def tb(icon, tip, fn, checkable=False):
            b = QToolButton(icon=theme.icon(icon))
            b.setToolTip(tip)
            b.setCheckable(checkable)
            b.clicked.connect(fn)
            return b

        self.back_b = tb("arrow-left", "Back to the library", self._back)
        self.info_b = tb("information-outline", "About this book", lambda: self.book and self.details.emit(self.book.id))
        self.side_b = tb("format-list-bulleted", "Contents, bookmarks, notes, forms and Ask", self._toggle_side, True)
        self.prev_b = tb("chevron-left", "Previous page (PgUp)", lambda: self.turn(-1))
        self.next_b = tb("chevron-right", "Next page (PgDn / Space)", lambda: self.turn(1))
        self.page_spin = QSpinBox(minimum=1, maximum=1)
        self.page_spin.editingFinished.connect(lambda: self.go(self.page_spin.value() - 1))
        self.page_total = QLabel("/ 1")
        self.mode_box = QComboBox()
        for label, v in (("Single page", "single"), ("Two pages", "dual"), ("Continuous scroll", "scroll")):
            self.mode_box.addItem(label, v)
        self.effect_box = QComboBox()                          # Phase 49: how a page turns – its own choice
        for label, v in (("Turn: page curl", "curl"), ("Turn: slide", "slide"), ("Turn: instant", "none")):
            self.effect_box.addItem(label, v)
        self.effect_box.setToolTip("Page curl")
        eff = getattr(settings, "reader_page_effect", "curl")
        if not getattr(settings, "reader_page_turn", True):
            eff = "none"
        self.effect_box.setCurrentIndex(max(0, self.effect_box.findData(eff)))
        self.effect_box.currentIndexChanged.connect(self._effect_changed)
        self.mode_box.currentIndexChanged.connect(self._mode_changed)
        self.fit_box = QComboBox()
        for label, v in (("Fit width", "width"), ("Fit page", "page"), ("50%", 0.5), ("75%", 0.75), ("100%", 1.0),
                         ("125%", 1.25), ("150%", 1.5), ("200%", 2.0), ("300%", 3.0)):
            self.fit_box.addItem(label, v)
        self.fit_box.currentIndexChanged.connect(self._fit_changed)
        saved = getattr(settings, "reader_mode", "single")      # Phase 48: the view you used last
        if saved == "book":                                     # (Phase 48's "Book" view = two pages + curl)
            saved = "dual"
        if saved in ("dual", "scroll"):
            self.mode = saved
            book = saved == "dual" and self.page_effect() == "curl"
            for box, val in ((self.mode_box, saved), (self.fit_box, "page" if book else "width")):
                box.blockSignals(True)
                box.setCurrentIndex(max(0, box.findData(val)))
                box.blockSignals(False)
            if book:
                self.fit = "page"
        self.theme_box = QComboBox()
        for name in rc.THEMES:
            self.theme_box.addItem(name, name)
        self.theme_box.currentIndexChanged.connect(self._theme_changed)
        self.font_minus = tb("format-font-size-decrease", "Smaller text (EPUB/MOBI/FB2/TXT)", lambda: self._font(-1))
        self.font_plus = tb("format-font-size-increase", "Bigger text (EPUB/MOBI/FB2/TXT)", lambda: self._font(1))
        self.reflow_b = tb("text-box-outline", "Reflow view", self._toggle_reflow, True)
        self.search_edit = QLineEdit(placeholderText="Search…")
        self.search_edit.setMaximumWidth(170)
        self.search_edit.returnPressed.connect(self._search)
        self.mark_b = tb("bookmark-plus-outline", "Bookmark this page", self._bookmark)
        self.tool_b = QToolButton(icon=theme.icon("marker"))
        self.tool_b.setToolTip("Annotate")
        self.tool_b.setPopupMode(QToolButton.InstantPopup)
        tm = QMenu(self)
        for key, label, ic in (("select", "Select / look up words (double-click)", "cursor-default-outline"),
                               ("highlight", "Highlight", "marker"), ("underline", "Underline", "format-underline"),
                               ("strikeout", "Strike-out", "format-strikethrough"),
                               ("squiggly", "Squiggly", "wave"), ("note", "Sticky note", "note-text-outline"),
                               ("pen", "Freehand pen", "draw")):
            a = tm.addAction(theme.icon(ic), label)
            a.triggered.connect(lambda _c=False, k=key, i=ic: self._set_tool(k, i))
        tm.addSeparator()
        tm.addAction(theme.icon("export"), "Export notes && highlights…").triggered.connect(self._export_notes)
        self.tool_b.setMenu(tm)
        self.save_b = tb("content-save-outline", "Save annotations / form into the PDF", self._save)
        self.print_b = tb("printer-outline", "Print (Ctrl+P)",
                          self.print_doc)
        self.save_b.setEnabled(False)
        self.pdft_b = QToolButton(icon=theme.icon("file-pdf-box"))
        self.pdft_b.setText("PDF Tools")
        self.pdft_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.pdft_b.setToolTip("PDF Tools")
        self.pdft_b.setPopupMode(QToolButton.InstantPopup)
        pm = QMenu(self)
        for key, label, ic in (("edit", "Edit text && pictures", "file-document-edit-outline"),
                               ("pages", "Organise pages", "file-multiple-outline"),
                               ("compress", "Compress", "zip-box-outline"),
                               ("from", "Convert to Word, Excel, PowerPoint…", "file-export-outline"),
                               ("ocr", "OCR (make a scan searchable)", "text-recognition"),
                               ("protect", "Password && permissions", "lock-outline"),
                               ("redact", "Redact", "marker"), ("split", "Split", "call-split")):
            a = pm.addAction(theme.icon(ic), label)
            a.triggered.connect(lambda _c=False, k=key: self._to_pdf_tools(k))
        self.pdft_b.setMenu(pm)
        self.tts_b = tb("account-voice", "Read aloud", self._toggle_tts, True)
        self.tts_b.setPopupMode(QToolButton.MenuButtonPopup)       # Phase 91: the voice on its arrow
        self.tts_b.setMenu(self._voice_menu())
        self.voice = None                                          # (the natural voice's player, made when used)
        self.tts_rate = SpeedSpin(minimum=-1.0, maximum=1.0, value=0.0, singleStep=0.2)   # (Phase 110: shown as 1.0×)
        self.tts_rate.setMinimumWidth(90)
        self.tts_rate.setToolTip("Reading speed (0.5× … 1.5×)")
        self.auto_box = QComboBox()
        for label, v in (("Auto-scroll: off", ""), ("Smooth", "smooth"), ("Line by line", "line"),
                         ("Page by page", "page")):
            self.auto_box.addItem(label, v)
        self.auto_box.currentIndexChanged.connect(self._auto_changed)
        self.auto_speed = QSpinBox(minimum=1, maximum=10, value=3)
        self.auto_speed.setMinimumWidth(70)

        # ---- Phase 110: ONE calm toolbar. What is changed rarely sits in small pop-ups beside it: View (pages, turn,
        # zoom, colours, text size, darker ink, focus mode), the read-aloud speed and auto-scroll.
        self.ink_box = QCheckBox("Darker ink (faded scans)")
        self.ink_box.setToolTip("Darker writing on faded scans")
        self.ink_box.setChecked(self.ink)
        self.ink_box.toggled.connect(self._ink_changed)
        self.focus_btn = QPushButton(theme.icon("fullscreen"), "Focus mode  (F11)")
        self.focus_btn.clicked.connect(lambda: QTimer.singleShot(0, self.toggle_focus))
        self.view_b = self._pop_button("tune-variant", "View", "View: pages, zoom, colours, text, focus", self._view_panel())
        self.speed_b = self._pop_button("speedometer", rcm.speed_text(self.tts_rate.value()),
                                        "Read-aloud speed", self._speed_panel())
        self.tts_rate.valueChanged.connect(lambda v: self.speed_b.setText(rcm.speed_text(v)))
        self.scroll_b = self._pop_button("chevron-double-down", "", "Auto-scroll", self._scroll_panel())
        self.scroll_b.setToolButtonStyle(Qt.ToolButtonIconOnly)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.title = ElidedLabel(objectName="readerTitle")     # Phase 48: a long title no longer widens the window
        self.title.setMinimumWidth(60)
        self.timer_l = QLabel("", objectName="chip")          # Phase 46: the timed session's countdown
        self.timer_l.hide()
        for w in (self.back_b, self.info_b, self.side_b, self.prev_b, self.page_spin, self.page_total, self.next_b):
            bar.addWidget(w)
        bar.addWidget(self.title, 1)
        bar.addWidget(self.timer_l)
        self.search_edit.setMaximumWidth(150)
        for w in (self.search_edit, self.view_b, self.mark_b, self.tool_b, self.save_b, self.print_b, self.pdft_b,
                  self.tts_b, self.speed_b, self.scroll_b):
            bar.addWidget(w)

        # ---- side panel
        self.toc_tree = QTreeWidget()
        self.toc_tree.setHeaderHidden(True)
        self.toc_tree.itemClicked.connect(lambda it: self.go(it.data(0, Qt.UserRole)))
        self.marks = QListWidget()
        self.marks.itemClicked.connect(lambda it: self.go(it.data(Qt.UserRole)))
        self.marks.setContextMenuPolicy(Qt.CustomContextMenu)
        self.marks.customContextMenuRequested.connect(self._mark_menu)
        self.annots = QListWidget()
        self.annots.itemClicked.connect(lambda it: self.go(it.data(Qt.UserRole)[0]))
        self.annots.setContextMenuPolicy(Qt.CustomContextMenu)
        self.annots.customContextMenuRequested.connect(self._annot_menu)
        self.forms = QWidget()
        self.forms_lay = QFormLayout(self.forms)
        forms_area = QScrollArea()
        forms_area.setWidgetResizable(True)
        forms_area.setWidget(self.forms)
        self.side = QTabWidget()
        self.side.addTab(self.toc_tree, theme.icon("format-list-bulleted"), "")
        self.side.addTab(self.marks, theme.icon("bookmark-outline"), "")
        self.side.addTab(self.annots, theme.icon("marker"), "")
        self.side.addTab(forms_area, theme.icon("form-textbox"), "")
        from .ask_panel import AskPanel                     # (Phase 91: ask the book)
        self.ask_panel = AskPanel(self)
        self.side.addTab(self.ask_panel, theme.icon("chat-question-outline"), "")
        for i, tip in enumerate(("Contents", "Bookmarks", "Notes & highlights", "Form fields", "Ask the book")):
            self.side.setTabToolTip(i, tip)
        self.side.setMinimumWidth(260)                      # (Phase 91: five tabs, all in view)
        self.side.setObjectName("sideTabs")
        self.side.tabBar().setUsesScrollButtons(False)
        self.side.hide()

        # ---- pages / reflow
        self.canvas = PageCanvas(self)
        self.canvas.word_clicked.connect(self._lookup)
        self.canvas.selected.connect(lambda _pg, _t: self.selection_menu(QCursor.pos()))   # (Phase 91)
        self.canvas.annotated.connect(self._annotated)
        from PySide6.QtGui import QKeySequence, QShortcut      # Phase 95: marks can be undone with the keyboard
        for keys, fn in ((QKeySequence.Undo, self.undo_mark), (QKeySequence("Ctrl+Y"), self.redo_mark),
                         (QKeySequence("Ctrl+Shift+Z"), self.redo_mark)):
            QShortcut(keys, self, activated=fn, context=Qt.WidgetWithChildrenShortcut)
        self._undo_fresh()
        self.area = QScrollArea()
        self.area.setWidget(self.canvas)
        self.area.setAlignment(Qt.AlignHCenter)
        self.area.verticalScrollBar().valueChanged.connect(self._scrolled)
        # Phase 32: Ctrl + mouse wheel / touchpad pinch zooms around the pointer; Ctrl+= / Ctrl+- / Ctrl+0; Ctrl+P
        from .zoomwheel import CtrlWheelZoom
        self.wheel = CtrlWheelZoom(self.area, lambda: self.zoom, self._wheel_zoom)
        from .. import app_keys as ak                 # (Phase 63: changeable in Settings → Help & tips)
        for action, fn in (("reader.zoom_in", lambda: self._step_zoom(1)), ("reader.zoom_out", lambda: self._step_zoom(-1)),
                           ("reader.zoom_fit", lambda: self.fit_box.setCurrentIndex(self.fit_box.findData("width"))),
                           ("reader.print", self.print_doc), ("reader.focus", self.toggle_focus)):
            ak.bind(self, getattr(self, "s", None), action, fn)
        self._esc_focus = QShortcut(QKeySequence("Esc"), self, activated=lambda: self.set_focus(False),
                                    context=Qt.WidgetWithChildrenShortcut)      # (Phase 110: Esc leaves focus mode)
        self._esc_focus.setEnabled(False)
        self.reflow = QTextBrowser()
        self.reflow.setOpenExternalLinks(True)
        self.center = QStackedWidget()
        self.center.addWidget(self.area)
        self.center.addWidget(self.reflow)
        split = QSplitter()
        split.addWidget(self.side)
        split.addWidget(self.center)
        split.setSizes([250, 900])

        bars = QFrame(objectName="readerBar")         # Phase 46: one calm toolbar band
        bl = QVBoxLayout(bars)
        bl.setContentsMargins(8, 6, 8, 6)
        bl.setSpacing(4)
        bar.setSpacing(2)                              # (Phase 138: 1093 px wide = 1366 at 125 %)
        bl.addLayout(bar)
        self.bars = bars
        self.book_bar = QProgressBar(objectName="thinBar", textVisible=False, maximum=1000)
        self.book_bar.setToolTip("How far you are in the book")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(bars)
        lay.addWidget(self._scan_bar())                # (Phase 91: a scanned book – make its text selectable)
        lay.addWidget(self._voice_bar())               # (Phase 91: getting the natural voice)
        lay.addWidget(split, 1)
        lay.addWidget(self.book_bar)

        self.tick_timer = QTimer(self, interval=5000)       # Phase 46: counts real reading time
        self.tick_timer.timeout.connect(self._tick)
        self.rec_timer = QTimer(self, interval=10_000)      # Phase 92: unsaved highlights copied for recovery
        self.rec_timer.timeout.connect(self._keep_copy)
        self.rec_timer.start()
        self.reflow.verticalScrollBar().valueChanged.connect(lambda _v: self._poke())

        from .book_view import warm
        warm(getattr(settings, "reader_paper", "offset"))
        self.auto_timer = QTimer(self)
        self.auto_timer.timeout.connect(self._auto_step)
        self.ahead = QTimer(self, singleShot=True)            # Phase 143
        self.ahead.timeout.connect(self._draw_ahead)
        self.save_pos = QTimer(self, singleShot=True, interval=1500)
        self.save_pos.timeout.connect(self._store_position)

    # ------------------------------------------------------------- open/close
    def _to_pdf_tools(self, key: str):
        """Phase 109.5: the book goes to PDF Tools – and the Reader lets go of its file (park()): Windows can't save
        a PDF over a file another part of the app holds open, so Save there would fail. "← Back to the Reader"
        (or the Library in the menu) opens it again at the same page, with what was saved there."""
        if not self.book:
            return
        if self.dirty:
            from .pdf_page import ask_save_first
            a = ask_save_first(self, "Reader", "Save your highlights and notes into the PDF before it goes to PDF "
                                               "Tools?\n\n(Don't save: they are left out.)")
            if a == QMessageBox.Cancel:
                return
            if a == QMessageBox.Save:
                self._save()
                if self.dirty:
                    return                              # (couldn't be saved – the book stays open, nothing lost)
            self.dirty = False                          # (Don't save: left out – the question was asked)
        path = self.book.path
        if not self.park():
            return
        self.pdf_tools.emit(path, key)

    def park(self) -> bool:
        """Close the book but keep it ready to come back to: its page is stored (as when it is closed) and
        unpark() opens it again – read from the file again, so changes saved by PDF Tools show."""
        book = self.book
        if book is None or not self.close_book():
            return False
        self.parked = book
        return True

    def unpark(self) -> bool:
        """Open the parked book again at the page it was left at. False: nothing parked, or it couldn't open."""
        book, self.parked = self.parked, None
        if book is None or self.doc is not None:
            return False
        if not os.path.exists(book.path):
            return False
        fresh = self.lib.get(book.id) or book          # (its stored page and look)
        return self.open_book(fresh)

    def status_text(self) -> str:
        """Phase 106: the status bar while a book is open – where you are in it."""
        if not self.doc or not self.book:
            return ""
        n = max(1, self.doc.page_count)
        p = min(self._vpage() + 1, n)
        title = self.book.title or os.path.basename(self.book.path)
        if len(title) > 60:
            title = title[:57] + "…"
        return f"{title}  ·  page {p} of {n}  ·  {round(100 * p / n)} %"

    def open_book(self, book: Book) -> bool:
        if not self.close_book():
            return False
        try:
            doc = rc.open_document(book.path, font_size=book.font_size or 11)
        except (rc.UnsupportedFormat, Exception) as e:  # noqa: BLE001
            QMessageBox.warning(self, "Reader", f"Can't open {os.path.basename(book.path)}:\n{e}")
            return False
        self.doc, self.book = doc, book
        self._undo_fresh()                                      # (Phase 95: undo starts with each book)
        self.theme = book.theme or self.theme
        self.theme_box.blockSignals(True)
        self.theme_box.setCurrentIndex(max(0, self.theme_box.findData(self.theme)))
        self.theme_box.blockSignals(False)
        self.dirty = False
        self.save_b.setEnabled(False)
        self.hits, self._found = [], None
        self._toc_cache = []
        for w in (self.font_minus, self.font_plus):
            w.setEnabled(doc.reflowable)
        self.tool_b.setEnabled(doc.is_pdf)
        self._set_tool("select", "cursor-default-outline")     # a pen / highlighter from a PDF doesn't carry over
        self.pdft_b.setVisible(book.path.lower().endswith(".pdf"))
        book.last_opened = time.time()
        self.lib.update(book)
        self.page = min(book.page, doc.page_count - 1)
        self._load_side()
        self.canvas.invalidate()
        self._relayout()
        from ..reading_log import ReadingClock
        self.clock = ReadingClock(self.page)
        self.tick_timer.start()
        self.go(self.page, force=True)
        self.canvas.setFocus()
        self.canvas.sel = None
        self._check_scan()
        return True

    # ------------------------------------------------------------- Phase 91: a scanned book
    def _scan_bar(self) -> QFrame:
        bar = QFrame(objectName="infoBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 6, 8, 6)
        self.scan_l = QLabel("This book is a scan – its words can't be selected, searched or read aloud yet.")
        self.scan_l.setWordWrap(True)
        self.scan_go = QPushButton(theme.icon("text-recognition"), "Make the text selectable")
        self.scan_go.clicked.connect(self.make_selectable)
        self.scan_prog = QProgressBar(objectName="thinBar", maximum=1000, textVisible=False)
        self.scan_prog.setFixedWidth(160)
        self.scan_prog.hide()
        self.scan_stop = QToolButton()
        self.scan_stop.setIcon(theme.icon("close"))
        self.scan_stop.setToolTip("Close")
        self.scan_stop.setAutoRaise(True)
        self.scan_stop.clicked.connect(self._scan_close)
        bl.addWidget(self.scan_l, 1)
        bl.addWidget(self.scan_prog)
        bl.addWidget(self.scan_go)
        bl.addWidget(self.scan_stop)
        bar.hide()
        self.scan_bar = bar
        self._scan_job = None
        return bar

    def _check_scan(self) -> None:
        """A PDF whose first pages are pictures without text: offer to read it (once per opening)."""
        self.scan_bar.hide()
        d = self.doc
        if d is None or not d.is_pdf or self._scan_job is not None:
            return
        try:
            from ..ocr import page_needs_ocr
            n = min(d.doc.page_count, 6)
            scans = sum(page_needs_ocr(d.doc[i]) for i in range(n))
        except Exception:  # noqa: BLE001 – an odd file: no offer
            return
        if n and scans >= max(1, n // 2):
            self.scan_l.setText("This book is a scan – its words can't be selected, searched or read aloud yet.")
            self.scan_go.show()
            self.scan_go.setEnabled(True)
            self.scan_prog.hide()
            self.scan_bar.show()

    def make_selectable(self) -> None:
        """Read the scan (pages set straight, the text on the words) into a copy next to it – the original stays as
        it is; the book on the shelf follows the copy (reading place, notes and all)."""
        import threading
        if self.doc is None or self.book is None:
            return
        book = self.book
        src = book.path
        stem, _ext = os.path.splitext(src)
        out = stem + " (selectable text).pdf"
        n = 2
        while os.path.exists(out):
            out = f"{stem} (selectable text {n}).pdf"
            n += 1
        stop = threading.Event()
        self._scan_job = stop
        self.scan_go.setEnabled(False)
        self.scan_go.hide()
        self.scan_prog.setValue(0)
        self.scan_prog.show()
        self.scan_l.setText("Reading the pages… you can keep reading meanwhile.")
        self.scan_stop.setToolTip("Stop")
        langs = list(getattr(self.s, "ocr_languages", None) or ["eng"])
        done_part = [0.0]                                  # (the worker writes it, a timer shows it)
        tick = QTimer(self)
        tick.timeout.connect(lambda: self.scan_prog.setValue(int(done_part[0] * 1000)))
        tick.start(200)
        self._scan_tick = tick

        def work():
            from .. import ocr
            missing = [c for c in langs if c not in ocr.installed_languages()]
            if missing:
                raise RuntimeError("The language files aren't installed yet – use PDF Tools → OCR once")
            return ocr.ocr_pdf(src, out, langs, only_scans=True, straighten=True, stop=stop,
                               progress=lambda f: done_part.__setitem__(0, f))

        def done(res):
            tick.stop()
            self._scan_job = None
            self.scan_prog.hide()
            self.scan_stop.setToolTip("Close")
            if self.book is not book:                         # (another book opened meanwhile – just keep the copy)
                return
            reopen = self.page
            book.path = res[0]
            self.lib.update(book)
            self.scan_l.setText(f"Done – {res[1]} page(s) read. The text can be selected now (the copy is saved next to "
                                f"the original as “{os.path.basename(res[0])}”).")
            if self.close_book():
                book.page = reopen
                self.open_book(book)
                self.scan_bar.show()
                self.scan_go.hide()

        def failed(msg):
            tick.stop()
            self._scan_job = None
            self.scan_prog.hide()
            self.scan_stop.setToolTip("Close")
            for f in (out,):
                try:
                    os.remove(f)
                except OSError:
                    pass
            self.scan_l.setText("Stopped." if "stopped" in msg.lower() else f"Couldn't read it: {msg}")
            self.scan_go.show()
            self.scan_go.setEnabled(True)
        run_in_thread(work, done, failed)

    def _scan_close(self) -> None:
        if self._scan_job is not None:
            self._scan_job.set()                                 # (Stop)
            return
        self.scan_bar.hide()

    def close_book(self) -> bool:
        if not self.doc:
            return True
        self.set_focus(False)                             # (Phase 110: a closed book never leaves the window in focus mode)
        if self.dirty:
            r = QMessageBox.question(self, "Reader", "Save your annotations / form entries into the PDF?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return False
            if r == QMessageBox.Save:
                self._save()
        self._drop_copy()                                 # (saved or discarded: no recovery copy needed)
        self._stop_tts()
        self.ask_panel.book_changed()
        self.auto_box.setCurrentIndex(0)
        self._store_position()
        self._flush_clock()
        self.clock = None
        self.tick_timer.stop()
        self.stop_timer()
        self.doc.close()
        self.doc = None
        self.closed_back = False
        self.canvas.turning = None                        # (nothing of the closed book is drawn any more)
        self.canvas._curl_drag = None
        self.canvas.slots = []
        self.canvas.book_geo = None
        self.canvas.cache.clear()
        self.canvas.update()
        return True

    # ------------------------------------------------------------- reading time (Phase 46)
    def _active(self) -> bool:
        from PySide6.QtWidgets import QApplication
        win = self.window()
        return bool(self.doc and self.isVisible() and win is not None and win.isActiveWindow()
                    and not win.isMinimized() and QApplication.applicationState() == Qt.ApplicationActive)

    def _poke(self):
        if self.clock:
            self.clock.poke(self.page)

    def _tick(self):
        if not self.clock or not self.book:
            return
        before = self.clock.seconds
        done = self.clock.tick(self._active() or bool(self.tts_b.isChecked()))
        gained = self.clock.seconds - before
        if done:                                   # midnight: yesterday's part goes to yesterday
            self.lib.add_session(self.book, done.start, done.seconds, done.page_from, done.page_to, done.read_pages)
        if self.clock.seconds >= 120:              # keep it safe if the app is closed abruptly
            self._flush_clock()
        if self.timer_goal_s:
            self.timer_done_s += max(0.0, gained)
            self._show_timer()

    def _flush_clock(self):
        if self.clock and self.book:
            sess = self.clock.flush()
            if sess:
                self.lib.add_session(self.book, sess.start, sess.seconds, sess.page_from, sess.page_to,
                                     sess.read_pages)

    def start_timer(self, minutes: int):
        self.timer_goal_s, self.timer_done_s = minutes * 60.0, 0.0
        self.timer_l.show()
        self._show_timer()

    def stop_timer(self):
        self.timer_goal_s = self.timer_done_s = 0.0
        self.timer_l.hide()

    def _show_timer(self):
        left = self.timer_goal_s - self.timer_done_s
        if left <= 0:
            self.timer_l.setText(f"✓ {int(self.timer_goal_s // 60)} minutes read – well done")
            self.timer_l.setToolTip("")
        else:
            m, sec = divmod(int(left), 60)
            self.timer_l.setText(f"⏱ {m}:{sec:02d} left")
            self.timer_l.setToolTip("Reading time")

    def _chapter(self) -> str:
        if not self.doc:
            return ""
        if not self._toc_cache:
            try:
                self._toc_cache = [(page, title) for _lvl, title, page in rc.toc(self.doc)] or [(-1, "")]
            except Exception:  # noqa: BLE001
                self._toc_cache = [(-1, "")]
        name = ""
        for page, title in self._toc_cache:
            if 0 <= page <= self.page:
                name = title
        return name

    def _update_title(self):
        if not self.book:
            return
        parts = [self.book.title + (f" — {self.book.author}" if self.book.author else "")]
        ch = self._chapter()
        if ch and ch.strip().lower() != self.book.title.strip().lower():
            parts.append(ch)
        self.title.setText("  ·  ".join(parts))
        if self.doc:
            self.book_bar.setValue(int(1000 * (self.page + 1) / max(1, self.doc.page_count)))

    def _back(self):
        if self.close_book():
            self.back.emit()

    # ------------------------------------------------------------- layout
    def _page_size(self, i) -> tuple[float, float]:
        if isinstance(i, str):                           # Phase 52: the back cover is the front's size, an empty
            i = 0 if i == "back" else self.doc.page_count - 1   # page the last page's
        r = self.doc.doc[i].rect
        return r.width, r.height

    def _vpage(self) -> int:
        """Phase 52: the page the open book is at – `page_count` when it is closed at the back."""
        return self.doc.page_count if (self.closed_back and self.booklike()) else self.page

    def _go_book(self, target: int):
        """Go to a page of the open book – `page_count` closes it at the back (Phase 52)."""
        n = self.doc.page_count
        if target >= n and self.booklike():
            self.go(n - 1, force=True)
            self.closed_back = True
            self._relayout()
        else:
            self.go(target, force=True)

    def _step(self) -> int:
        return 2 if self.mode == "dual" else 1

    # ------------------------------------------------------------- page turns (Phase 49)
    def page_effect(self) -> str:
        """curl | slide | none – chosen beside the layout, works with single and two pages."""
        box = getattr(self, "effect_box", None)
        return (box.currentData() if box is not None else None) or "curl"

    def booklike(self) -> bool:
        """Two pages with the page curl: the pages lie as an open book (cover alone on the right, the spine)."""
        return self.mode == "dual" and self.page_effect() == "curl"

    def _effect_changed(self):
        eff = self.page_effect()
        self.s.reader_page_effect = eff
        self.s.reader_page_turn = eff != "none"
        try:
            from .. import config
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        self._end_turn()
        if self.mode == "dual" and eff == "curl" and self.fit == "width":
            self._set_fit_page()
        self.canvas.invalidate()
        self._relayout()
        self.go(self.page, force=True)

    def _set_fit_page(self):
        self.fit_box.blockSignals(True)
        self.fit_box.setCurrentIndex(self.fit_box.findData("page"))
        self.fit_box.blockSignals(False)
        self.fit = "page"

    def _target(self, direction: int) -> int | None:
        n = self.doc.page_count
        if self.booklike():
            from .book_view import turn_target
            return turn_target(self._vpage(), n, direction)
        t = self.page + direction * self._step()
        if self.mode == "dual":
            t = max(0, t)
        return t if 0 <= t < n and (t != self.page) else None

    def _drop_turn(self):
        """The window was resized / zoomed / the layout changed during a turn: its picture is out of date. A turn
        that was playing lands where it was going; one held by hand is put back."""
        t = self.canvas.turning
        if t is None:
            return
        self.canvas.turning = None
        self.canvas._curl_drag = None
        anim = getattr(t, "anim", None)
        playing = anim is not None and anim.state() == anim.State.Running
        if anim is not None:
            anim.stop()
        if getattr(t, "kind", "") == "curl" and playing and t.result is None:
            page = t.after if getattr(t, "heading", "") == "after" else t.before
            if page != self.page:
                QTimer.singleShot(0, lambda: self.go(page, force=True))
        self.canvas.update()

    def _end_turn(self):
        """Finish whatever turn is on screen at once."""
        t = self.canvas.turning
        if t is not None:
            t.finish_now()
            if self.canvas.turning is t:              # (a slide has no commit of its own)
                self.canvas.turning = None
                self.canvas.update()

    def turn(self, direction: int):
        """One page (or one opening of the book) forward / back – with the chosen effect."""
        if not self.doc:
            return
        self._end_turn()
        target = self._target(direction)
        if target is None:
            return
        eff = self.page_effect()
        if eff == "none" or self.mode == "scroll" or not self.canvas.isVisible():
            self._go_book(target)
            return
        if eff == "slide":
            from .page_curl import Slide
            old = self.canvas.grab()
            self.go(target)
            sl = Slide(self.canvas, before=self.page, after=target, direction=direction)
            sl.kind, sl.old = "slide", old

            def fin():
                if self.canvas.turning is sl:
                    self.canvas.turning = None
                    self.canvas.update()
            sl.anim.finished.connect(fin)
            self.canvas.turning = sl
            sl.anim.start()
            return
        curl = self.begin_curl(direction)
        if curl is None:
            self._go_book(target)
            return
        # played by itself: from the bottom corner, the corner lifting a little on its way over
        curl.settle(direction > 0, 640, self._curl_done, arc=curl.rect.height() * 0.07)

    def begin_curl(self, direction: int, grab_y: float | None = None):
        """Set up one sheet turning (forward: this page; back: the previous sheet, already lying turned over)."""
        from .page_curl import Curl
        if not self.doc or self.mode not in ("single", "dual"):
            return None
        target = self._target(direction)
        if target is None:
            return None
        n = self.doc.page_count
        geo = self.canvas.book_geo
        if self.booklike() and geo:
            from .book_view import spread
            vp = self._vpage()
            cur_l, cur_r = spread(vp, n)
            if direction > 0:
                nl, nr = spread(target, n)
                front, back, under, left, before, after = cur_r, nl, nr, cur_l, vp, target
            else:
                pl, pr = spread(target, n)
                front, back, under, left, before, after = pr, cur_l, cur_r, pl, target, vp
            if front is None:
                return None
            w, h = self._page_size(front)
            rect = QRectF(geo["spine"], geo["top"], w * self.zoom, h * self.zoom)
            spine = float(geo["spine"])
            two = True
        else:
            if not self.canvas.slots:
                return None
            slot = QRectF(self.canvas.slots[0][1])
            if self.mode == "dual":
                return None                                # (two pages side by side: the curl uses the book layout)
            if direction > 0:
                front, under, before, after = self.page, target, self.page, target
            else:
                front, under, before, after = target, self.page, target, self.page
            back, left, rect, spine, two = None, None, slot, slot.left(), False
        y = grab_y if grab_y is not None else rect.bottom() - rect.height() * 0.03
        y = max(rect.top() + 1, min(rect.bottom() - 1, y))
        curl = Curl(self.canvas, before=before, after=after, front=front, back=back, under=under, left=left,
                    rect=rect, spine=spine, g=QPointF(rect.right(), y), start_at_end=direction < 0, two_pages=two)
        curl.kind = "curl"
        self._end_turn()
        self.canvas.turning = curl
        self.canvas.update()
        return curl

    def release_curl(self, curl, clicked: bool, velocity: float):
        """Let go of a page: past a third of the way (or flicked) it turns, otherwise it falls back."""
        if clicked:
            to_end = curl.progress() < 0.5
            curl.settle(to_end, 600, self._curl_done, arc=curl.rect.height() * 0.07)
            return
        prog = curl.progress()
        width = max(1.0, curl.rect.width())
        started_at_end = curl.started_at_end               # a backward turn starts with the sheet turned over
        if started_at_end:                                 # pulled back over by more than a third of the page?
            pulled = (curl.d.x() - curl.end.x()) / width
            to_end = not (pulled > 0.35 or velocity > 0.5)
        else:                                              # pulled across by more than a third of the page?
            pulled = (curl.g.x() - curl.d.x()) / width
            to_end = pulled > 0.35 or velocity < -0.5
        remaining = (1 - prog) if to_end else prog
        curl.settle(to_end, int(150 + 420 * remaining), self._curl_done)

    def _curl_done(self, curl):
        if self.canvas.turning is curl:
            self.canvas.turning = None
        page = curl.after if curl.result == "after" else curl.before
        if page != self._vpage():
            self._go_book(page)
        else:
            self.canvas.update()

    def _relayout(self):
        if not self.doc:
            return
        self._drop_turn()
        vw = self.area.viewport().width() - 2 * GAP
        vh = self.area.viewport().height() - 2 * GAP
        w0, h0 = self._page_size(self.page)
        if self.fit == "width":
            self.zoom = max(0.2, vw / (w0 * (2 if self.mode == "dual" else 1) + (GAP if self.mode == "dual" else 0)))
        elif self.fit == "page":
            per = 2 if self.mode == "dual" else 1
            self.zoom = max(0.2, min(vw / (w0 * per + GAP * (per - 1)), vh / h0))
        slots = []
        self.canvas.book_geo = None
        if self.booklike():
            self._layout_book()
            return
        if self.mode == "scroll":
            y = GAP
            width = 0
            for i in range(self.doc.page_count):
                w, h = self._page_size(i)
                pw, ph = int(w * self.zoom), int(h * self.zoom)
                slots.append((i, QRect(0, y, pw, ph)))
                y += ph + GAP
                width = max(width, pw)
            total_w = max(width + 2 * GAP, self.area.viewport().width())
            slots = [(i, r.translated((total_w - r.width()) // 2, 0)) for i, r in slots]
            self.canvas.resize(total_w, y)
        else:
            first = self.page - (self.page % 2 if self.mode == "dual" and self.page > 0 else 0)
            pages = [first] + ([first + 1] if self.mode == "dual" and first + 1 < self.doc.page_count else [])
            x = GAP
            hmax = 0
            for i in pages:
                w, h = self._page_size(i)
                pw, ph = int(w * self.zoom), int(h * self.zoom)
                slots.append((i, QRect(x, GAP, pw, ph)))
                x += pw + GAP
                hmax = max(hmax, ph)
            total_w = max(x, self.area.viewport().width())
            off = (total_w - x) // 2
            slots = [(i, r.translated(off, 0)) for i, r in slots]
            self.canvas.resize(total_w, max(hmax + 2 * GAP, self.area.viewport().height()))
        self.canvas.slots = slots
        self.canvas.update()

    def _layout_book(self):
        """Phase 48: the open book – two pages meeting at the spine in the middle, the board around them."""
        from .book_view import BOARD, DEPTH, SIDE_DX, SIDE_DY, spread
        left, right = spread(self._vpage(), self.doc.page_count)
        ref = right if isinstance(right, int) else left if isinstance(left, int) else self.doc.page_count - 1
        w0, h0 = self._page_size(ref)
        vw0 = self.area.viewport().width()
        # Phase 50: room for the blocks of pages beside and below the pages (at most DEPTH of a page's width)
        margin = GAP * 2 + BOARD + int(DEPTH * SIDE_DX * vw0 / 2) + 2
        vw = vw0 - 2 * margin
        vh = self.area.viewport().height() - 2 * (GAP + BOARD) - 12 - int(DEPTH * SIDE_DY * vw0 / 2)
        if self.fit == "width":
            self.zoom = max(0.2, vw / (2 * w0))
        elif self.fit == "page":
            self.zoom = max(0.2, min(vw / (2 * w0), vh / h0))
        pw, ph = int(w0 * self.zoom), int(h0 * self.zoom)
        total_w = max(self.area.viewport().width(), 2 * pw + 2 * margin)
        spine = total_w // 2
        top = GAP + BOARD
        slots = []
        for idx, side in ((left, "left"), (right, "right")):
            if not isinstance(idx, int):                 # (the app's own pages: nothing to select or click on)
                continue
            w, h = self._page_size(idx)
            iw, ih = int(w * self.zoom), int(h * self.zoom)
            slots.append((idx, QRect(spine - iw if side == "left" else spine, top, iw, ih)))
        self.canvas.slots = slots
        self.canvas.book_geo = {"spine": spine, "top": top, "pw": pw, "ph": ph, "left": left, "right": right}
        self.canvas.resize(total_w, max(ph + 2 * (GAP + BOARD) + 14, self.area.viewport().height()))
        self.canvas.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.doc and self.fit in ("width", "page"):
            QTimer.singleShot(0, self._relayout)

    def go(self, page: int, force: bool = False):
        if not self.doc:
            return
        self.closed_back = False                         # (Phase 52: any page opens the book again)
        page = max(0, min(self.doc.page_count - 1, page))
        if page == self.page and not force and self.mode != "scroll":
            return
        if self.voice is not None and self.voice.playing and getattr(self, "_speaking", False) and \
                not getattr(self, "_voice_turning", False):
            QTimer.singleShot(0, self._read_from_here)       # (Phase 91: you turned the page – reading follows)
        if self.canvas.turning is not None and getattr(self.canvas.turning, "kind", "") == "curl" \
                and self.canvas.turning.result is None:
            t, self.canvas.turning = self.canvas.turning, None      # a jump: no half-turned page left on screen
            if t.anim is not None:
                t.anim.stop()
        self.page = page
        self.page_spin.blockSignals(True)
        self.page_spin.setMaximum(self.doc.page_count)
        self.page_spin.setValue(page + 1)
        self.page_spin.blockSignals(False)
        self.page_total.setText(f"/ {self.doc.page_count}")
        if self.mode == "scroll":
            if not self.canvas.slots or len(self.canvas.slots) != self.doc.page_count:
                self._relayout()
            rect = self.canvas.slots[page][1]
            self._scrolling = True
            self.area.verticalScrollBar().setValue(rect.y() - GAP)
            self._scrolling = False
        else:
            self._relayout()
            self.area.verticalScrollBar().setValue(0)
        if self.center.currentWidget() is self.reflow:
            self._show_reflow()
        self._refresh_annots()
        self._poke()
        self._update_title()
        self.save_pos.start()
        self.ahead.start(AHEAD_MS)

    def _draw_ahead(self) -> None:
        """Phase 143: once a page has stood for a moment, the one you will probably turn to is drawn too – one page at a
        time, so a turn starts at once (a scanned page took 0.1 s and more, in the middle of the turn)."""
        if not self.doc or not self.canvas.isVisible() or self.canvas.turning is not None or \
                self.center.currentWidget() is self.reflow:
            return
        n = self.doc.page_count
        if self.mode == "scroll":
            pages = [self.page + 1, self.page + 2]
        elif self.booklike() and self.canvas.book_geo:
            from .book_view import spread
            t = self._target(1)
            pages = list(spread(t, n)) if t is not None else []
        else:
            step = 2 if self.mode == "dual" else 1
            pages = [self.page + step, self.page + 2 * step - 1]
        for p in pages:
            if isinstance(p, int) and 0 <= p < n and not self.canvas.drawn(p, self.zoom):
                try:
                    self.canvas.pixmap(p, self.zoom)
                except Exception:  # (a damaged page: said when you get there)
                    log.info("page %s was not drawn ahead", p + 1, exc_info=True)
                    return
                self.ahead.start(60)
                return

    def _scrolled(self, v):
        self._poke()
        self.ahead.start(AHEAD_MS)
        if self.mode != "scroll" or getattr(self, "_scrolling", False) or not self.doc:
            return
        mid = v + self.area.viewport().height() // 3
        for i, r in self.canvas.slots:
            if r.top() <= mid <= r.bottom() + GAP:
                if i != self.page:
                    self.page = i
                    self.page_spin.blockSignals(True)
                    self.page_spin.setValue(i + 1)
                    self.page_spin.blockSignals(False)
                    self._poke()
                    self._update_title()
                    self.save_pos.start()
                break

    def _store_position(self):
        if self.book and self.doc:
            self.book.page = self.page
            self.book.progress = round(100 * (self.page + 1) / max(1, self.doc.page_count), 1)
            if self.book.progress >= 99 and not self.book.finished:
                self.book.finished = time.time()          # Phase 46: "Finished on …", next-in-series picks
            self.book.theme = self.theme
            self.book.font_size = self.doc.font_size
            self.lib.update(self.book)

    # ------------------------------------------------------------- toolbar actions
    def _mode_changed(self):
        self.mode = self.mode_box.currentData()
        self._end_turn()
        if self.booklike() and self.fit == "width":         # an open book is seen whole
            self._set_fit_page()
        if getattr(self.s, "reader_mode", "single") != self.mode:
            self.s.reader_mode = self.mode                  # Phase 48: remembered
            try:
                from .. import config
                config.save(self.s)
            except Exception:  # noqa: BLE001
                pass
        self.canvas.invalidate()
        self._relayout()
        self.go(self.page, force=True)

    def _fit_changed(self):
        v = self.fit_box.currentData()
        if isinstance(v, str):
            self.fit = v
        else:
            self.fit, self.zoom = "manual", float(v)
        self.canvas.invalidate()
        self._relayout()
        self.go(self.page, force=True)

    def set_zoom(self, z: float):
        """Any zoom (Phase 32): a "135%" entry appears in the list for a value that isn't one of its own."""
        self.fit, self.zoom = "manual", float(z)
        box = self.fit_box
        idx = next((i for i in range(box.count()) if isinstance(box.itemData(i), float) and
                    not box.itemData(i, Qt.UserRole + 1) and abs(box.itemData(i) - z) < 1e-3), -1)
        box.blockSignals(True)
        if idx < 0:
            idx = next((i for i in range(box.count()) if box.itemData(i, Qt.UserRole + 1)), -1)
            if idx < 0:
                box.addItem("", z)
                idx = box.count() - 1
                box.setItemData(idx, True, Qt.UserRole + 1)
            box.setItemText(idx, f"{round(z * 100)}%")
            box.setItemData(idx, float(z))
        box.setCurrentIndex(idx)
        box.blockSignals(False)
        self.canvas.invalidate()
        self._relayout()
        self.go(self.page, force=True)

    def _wheel_zoom(self, new: float, anchor):
        from PySide6.QtCore import QPointF
        from .zoomwheel import keep_point
        if not self.doc:
            return
        old = self.zoom
        pt = QPointF(self.canvas.mapFrom(self.area.viewport(), anchor.toPoint()))
        self.set_zoom(new)
        keep_point(self.area, pt, self.zoom / max(1e-6, old), anchor)

    def _step_zoom(self, direction: int):
        from .zoomwheel import MAX_ZOOM, MIN_ZOOM, STEP
        if self.doc:
            self.set_zoom(max(MIN_ZOOM, min(MAX_ZOOM, self.zoom * STEP ** (2 * direction))))

    def print_doc(self):
        from .printing import print_document
        if self.doc:
            print_document(self, self.doc.doc, self.page, os.path.basename(self.doc.path))

    def _theme_changed(self):
        self.theme = self.theme_box.currentData()
        self.canvas.invalidate()
        if self.center.currentWidget() is self.reflow:
            self._show_reflow()
        self.save_pos.start()

    def _font(self, d: int):
        if not self.doc or not self.doc.reflowable:
            return
        frac = self.page / max(1, self.doc.page_count)
        rc.relayout(self.doc, max(6, min(40, self.doc.font_size + d)))
        self.canvas.invalidate()
        self._load_side()
        self.go(int(frac * self.doc.page_count), force=True)

    # ------------------------------------------------------------- Phase 110: reader comfort
    def _pop_button(self, icon: str, text: str, tip: str, panel: QWidget) -> QToolButton:
        """A toolbar button that opens `panel` as a small pop-up."""
        b = QToolButton(icon=theme.icon(icon))
        b.setText(text)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if text else Qt.ToolButtonIconOnly)
        b.setToolTip(tip)
        b.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(b)
        act = QWidgetAction(m)
        act.setDefaultWidget(panel)
        m.addAction(act)
        b.setMenu(m)
        b.pop_menu = m
        return b

    def _panel(self) -> tuple[QWidget, QFormLayout]:
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(12, 10, 12, 10)
        f.setSpacing(8)
        return w, f

    def _view_panel(self) -> QWidget:
        w, f = self._panel()
        f.addRow("Pages", self.mode_box)
        f.addRow("Page turn", self.effect_box)
        f.addRow("Zoom", self.fit_box)
        f.addRow("Colours", self.theme_box)
        row = QHBoxLayout()
        for b in (self.font_minus, self.font_plus, self.reflow_b):
            row.addWidget(b)
        row.addStretch()
        f.addRow("Text", row)
        f.addRow(self.ink_box)
        f.addRow(self.focus_btn)
        return w

    def _speed_panel(self) -> QWidget:
        w, f = self._panel()
        f.addRow("Voice speed", self.tts_rate)
        return w

    def _scroll_panel(self) -> QWidget:
        w, f = self._panel()
        f.addRow("Auto-scroll", self.auto_box)
        f.addRow("Speed", self.auto_speed)
        return w

    def _ink_changed(self, on: bool):
        """Darker ink for faded scans – the page picture only; remembered."""
        self.ink = bool(on)
        if getattr(self.s, "reader_ink_darken", False) != self.ink:
            self.s.reader_ink_darken = self.ink
            try:
                from .. import config
                config.save(self.s)
            except Exception:  # noqa: BLE001
                pass
        self.canvas.invalidate()

    def toggle_focus(self):
        self.set_focus(not self._focus)

    def set_focus(self, on: bool) -> bool:
        """Focus mode: only the page (and the thin progress line). The toolbar, the side panel and the notices go;
        the window hides its menu and fills the screen (focus_changed). F11 or Esc brings everything back."""
        on = bool(on) and self.doc is not None
        if on == self._focus:
            return self._focus
        self._focus = on
        if on:
            self._focus_hidden = [w for w in (self.scan_bar, self.voice_bar) if w.isVisible()]
            for w in self._focus_hidden:
                w.hide()
            self.side.hide()
        else:
            for w in self._focus_hidden:
                w.show()
            self._focus_hidden = []
            self.side.setVisible(self.side_b.isChecked())
        self.bars.setVisible(not on)
        self._esc_focus.setEnabled(on)
        self.focus_changed.emit(on)
        QTimer.singleShot(0, self._relayout)
        self.canvas.setFocus()
        return on

    def _export_notes(self):
        """The highlights, underlines and notes of the open PDF → a Markdown or Word file."""
        if not self.doc or not self.book:
            return
        notes = rcm.collect_notes(self.doc.doc)
        if not notes:
            _tell(self, "Nothing is highlighted or noted in this book yet.")
            return
        base = os.path.splitext(self.book.path)[0] + " - notes"
        path, flt = QFileDialog.getSaveFileName(self, "Export notes & highlights", base + ".md",
                                                "Markdown (*.md);;Word document (*.docx)")
        if not path:
            return
        if "docx" in flt and not path.lower().endswith(".docx"):
            path = os.path.splitext(path)[0] + ".docx"
        elif "Markdown" in flt and not path.lower().endswith(".md"):
            path = os.path.splitext(path)[0] + ".md"
        try:
            rcm.export_notes(self.doc.doc, path, self.book.title or "")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Reader", f"Couldn't write the notes:\n{e}")
            return
        self.notes_exported = path
        _tell(self, f"{len(notes)} note{'s' if len(notes) != 1 else ''} saved: {path}")

    def _toggle_side(self):
        self.side.setVisible(self.side_b.isChecked())
        QTimer.singleShot(0, self._relayout)

    def _toggle_reflow(self):
        if self.reflow_b.isChecked():
            self.center.setCurrentWidget(self.reflow)
            self._show_reflow()
        else:
            self.center.setCurrentWidget(self.area)

    def _show_reflow(self):
        paper, ink = rc.THEMES.get(self.theme, rc.THEMES["Normal"])
        size = max(10, int((self.doc.font_size if self.doc else 11) * 1.25))
        paras = rc.reflow_text(self.doc, self.page)
        html = "".join(f"<p>{p.replace('&', '&amp;').replace('<', '&lt;')}</p>" for p in paras) or "<p><i>No text on this page.</i></p>"
        self.reflow.setHtml(f"<div style='background:{paper};color:{ink};font-size:{size}pt;line-height:150%;"
                            f"text-align:justify;padding:24px;'><p style='color:gray'>Page {self.page + 1}</p>{html}</div>")
        self.reflow.setStyleSheet(f"background:{paper};")

    def _search(self):
        text = self.search_edit.text().strip()
        if not self.doc or not text:
            self.hits, self._found = [], None
            self.canvas.update()
            return
        # Phase 143 (an 800-page book held the window for 0.6 s at every Enter): the pages after this one first, a few
        # milliseconds at a time – the first match shows at once, the rest is counted while you read. Enter again goes on
        # through what was found.
        key = (id(self.doc), self.doc.page_count, self.doc.font_size, text.casefold())
        if self._found is not None and self._found["key"] == key:
            later = [p for p, _r in self.hits if p > self.page] or ([] if self._found["order"] else [p for p, _r in self.hits])
            if later:
                self._show_hit(min(later))
            return
        self.hits = []
        n, at = self.doc.page_count, self.page
        self._found = {"key": key, "text": text, "order": deque([*range(at + 1, n), *range(min(n, at + 1))]),
                       "shown": False}
        self._search_on(0.05)

    def _search_on(self, for_s: float = 0.012) -> None:
        """The next pages of the search – called again until the book is through."""
        f = self._found
        if f is None or self.doc is None or f["key"][0] != id(self.doc) or f["key"][1] != self.doc.page_count:
            self._found = None
            return
        end = time.perf_counter() + for_s
        order, before = f["order"], len(self.hits)
        while order and len(self.hits) < rc.MAX_HITS and time.perf_counter() < end:
            page = order.popleft()
            self.hits += [(page, r) for r in rc.search_page(self.doc, page, f["text"])]
        if len(self.hits) >= rc.MAX_HITS:
            order.clear()
        if not order:
            self.hits.sort(key=lambda h: h[0])
        if self.hits and not f["shown"]:
            f["shown"] = True
            self._show_hit(min([p for p, _r in self.hits if p > self.page] or [p for p, _r in self.hits]))
        elif len(self.hits) != before:
            self._say_hits()
            self.canvas.update()
        if order:
            QTimer.singleShot(0, self._search_on)
            return
        self._say_hits()
        if not self.hits:
            self._found = None
            self.title.setText(f"“{f['text']}” is not in this book")        # (30 Dec 2026: no window to close, as Acrobat and Chrome)

    def _show_hit(self, page: int) -> None:
        self.go(page, force=True)
        self._say_hits()

    def _say_hits(self) -> None:
        f = self._found
        if f is None or not self.hits:
            return
        some = " so far" if f["order"] else ""
        self.title.setText(f"{len(self.hits)} match(es){some} for “{f['text']}” – press Enter for the next one")

    def hits_on(self, page: int):
        return [r for p, r in self.hits if p == page]

    def _bookmark(self):
        if not self.book:
            return
        label, ok = QInputDialog.getText(self, "Bookmark", "Name:", text=f"Page {self.page + 1}")
        if ok:
            self.book.bookmarks.append({"page": self.page, "label": label or f"Page {self.page + 1}"})
            self.lib.update(self.book)
            self._load_side()

    def _mark_menu(self, pos):
        it = self.marks.itemAt(pos)
        if not it:
            return
        m = QMenu(self)
        m.addAction("Delete bookmark", lambda: self._del_mark(self.marks.row(it)))
        m.exec(self.marks.mapToGlobal(pos))

    def _del_mark(self, row):
        del self.book.bookmarks[row]
        self.lib.update(self.book)
        self._load_side()

    def _set_tool(self, key, icon):
        self.canvas.tool = key
        self.tool_b.setIcon(theme.icon(icon, theme.ACCENT if key != "select" else theme.TEXT))
        self.canvas.setCursor(Qt.CrossCursor if key != "select" else Qt.ArrowCursor)

    # ------------------------------------------------------------- Phase 95: Ctrl+Z / Ctrl+Y for marks
    UNDO_STEPS = 40
    UNDO_MAX_MB = 150                                   # (a bigger PDF: no undo copies – the memory stays free)

    def _undo_fresh(self) -> None:
        self._undo_states: list[bytes] = []              # [-1] is the document as it is now
        self._redo_states: list[bytes] = []

    def _undo_ok(self) -> bool:
        d = self.doc
        try:
            return bool(d and d.is_pdf and os.path.getsize(d.path) <= self.UNDO_MAX_MB * 1024 * 1024)
        except OSError:
            return False

    def _undo_record(self) -> None:
        """After a highlight, underline, note, ink, deletion or form entry: the document as it is now. (The first
        time, the document before it – the file on the disk, read as it is.)"""
        if not self._undo_ok():
            return
        st = getattr(self, "_undo_states", None)
        if st is None:
            self._undo_fresh()
            st = self._undo_states
        try:
            if not st:
                with open(self.doc.path, "rb") as f:
                    st.append(f.read())
            st.append(self.doc.doc.tobytes())
        except Exception:  # noqa: BLE001 – no undo for this step; the mark itself is kept
            return
        del st[:-(self.UNDO_STEPS + 1)]
        self._redo_states.clear()

    def undo_mark(self) -> bool:
        st = getattr(self, "_undo_states", None)
        if not st or len(st) < 2:
            return False
        self._redo_states.append(st.pop())
        return self._undo_load(st[-1], "Undone")

    def redo_mark(self) -> bool:
        rd = getattr(self, "_redo_states", None)
        if not rd:
            return False
        data = rd.pop()
        self._undo_states.append(data)
        return self._undo_load(data, "Redone")

    def _undo_load(self, data: bytes, word: str) -> bool:
        import pymupdf
        try:
            new = pymupdf.open("pdf", data)
        except Exception:  # noqa: BLE001
            return False
        old = self.doc.doc
        self.doc.doc = new
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass
        self.dirty = len(self._undo_states) > 1
        self.save_b.setEnabled(self.dirty)
        self._rec_ver = getattr(self, "_rec_ver", 0) + 1
        self.canvas.invalidate()
        self._refresh_annots()
        self.go(min(self.page, new.page_count - 1), force=True)
        try:
            self.window().statusBar().showMessage(f"{word} – Ctrl+Z goes back, Ctrl+Y forward", 4000)
        except Exception:  # noqa: BLE001
            pass
        return True

    def _annotated(self, page):
        self._undo_record()
        self.dirty = True
        self._rec_ver = getattr(self, "_rec_ver", 0) + 1         # (Phase 92: a new recovery copy is due)
        self.save_b.setEnabled(True)
        self.canvas.invalidate(page)
        self._refresh_annots()

    def _save(self):
        if not self.doc or not self.doc.is_pdf:
            return
        try:
            rc.save(self.doc)
        except Exception as e:  # noqa: BLE001
            p, _ = QFileDialog.getSaveFileName(self, "Save a copy", self.doc.path.replace(".pdf", "_annotated.pdf"),
                                               "PDF (*.pdf)")
            if not p:
                QMessageBox.warning(self, "Save", str(e))
                return
            rc.save(self.doc, p)
        self.dirty = False
        self.save_b.setEnabled(False)
        self._drop_copy()
        self._undo_fresh()                                      # (Phase 95: saved – this is the start now)
        if self._undo_ok():
            try:
                self._undo_states.append(self.doc.doc.tobytes())
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------- Phase 92: never lose highlights and notes
    RECOVERY_MAX_MB = 300

    def _keep_copy(self) -> bool:
        """Every 10 s: highlights, notes and form entries not saved yet are copied to the recovery folder (as
        PDF Tools does since Phase 82) – after a crash or a power cut the next start offers them back."""
        from .. import recovery
        d, book = self.doc, self.book
        if d is None or not d.is_pdf or not self.dirty or book is None:
            self._drop_copy()
            return False
        ver = getattr(self, "_rec_ver", 0)
        if getattr(self, "_rec_done", None) == (book.path, ver):
            return False
        try:
            if os.path.getsize(book.path) > self.RECOVERY_MAX_MB * 1024 * 1024:
                return False
            data = d.doc.tobytes()
            self._rec_key = recovery.save("reader", book.path, data, d.page_count)
        except Exception:  # noqa: BLE001 – a copy that can't be made must never stop the reading
            return False
        self._rec_done = (book.path, ver)
        return True

    def _drop_copy(self) -> None:
        k = getattr(self, "_rec_key", None)
        if k:
            from .. import recovery
            recovery.remove(k)
            self._rec_key = None
            self._rec_done = None

    def _refresh_annots(self):
        self.annots.clear()
        if not self.doc or not self.doc.is_pdf:
            return
        for i in range(self.doc.page_count):
            for xref, kind, content in rc.list_annotations(self.doc, i):
                it = QListWidgetItem(f"p.{i + 1} · {kind}" + (f": {content[:60]}" if content else ""))
                it.setData(Qt.UserRole, (i, xref))
                self.annots.addItem(it)

    def _annot_menu(self, pos):
        it = self.annots.itemAt(pos)
        if not it:
            return
        page, xref = it.data(Qt.UserRole)
        m = QMenu(self)

        def delete():
            rc.delete_annotation(self.doc, page, xref)
            self._annotated(page)
        m.addAction("Delete", delete)
        m.exec(self.annots.mapToGlobal(pos))

    def _load_side(self):
        self.toc_tree.clear()
        stack: list[QTreeWidgetItem | None] = [None]
        for lvl, title, page in rc.toc(self.doc):
            it = QTreeWidgetItem([title])
            it.setData(0, Qt.UserRole, page)
            parent = stack[lvl - 1] if len(stack) >= lvl else None
            (parent.addChild(it) if parent else self.toc_tree.addTopLevelItem(it))
            stack = stack[:lvl] + [it]
        self.marks.clear()
        for b in self.book.bookmarks if self.book else []:
            it = QListWidgetItem(theme.icon("bookmark", theme.ACCENT), f"{b['label']}  (p.{b['page'] + 1})")
            it.setData(Qt.UserRole, b["page"])
            self.marks.addItem(it)
        while self.forms_lay.rowCount():
            self.forms_lay.removeRow(0)
        fields = rc.form_fields(self.doc)
        if not fields:
            self.forms_lay.addRow(QLabel("This document has no form fields.", objectName="hint"))
        for f in fields:
            self.forms_lay.addRow(f"{f['name']} (p.{f['page'] + 1})", self._field_editor(f))
        self._refresh_annots()

    def _field_editor(self, f: dict):
        def changed(value, f=f):
            rc.set_field(self.doc, f["page"], f["name"], value)
            self._annotated(f["page"])
        if f["type"] == "CheckBox":
            w = QCheckBox()
            w.setChecked(f["value"] not in ("Off", "", None, False))
            w.toggled.connect(changed)
        elif f["choices"]:
            w = QComboBox()
            w.addItems([str(c) for c in f["choices"]])
            w.setCurrentText(str(f["value"] or ""))
            w.currentTextChanged.connect(changed)
        else:
            w = QLineEdit(str(f["value"] or ""))
            w.editingFinished.connect(lambda w=w: changed(w.text()))
        return w

    # ------------------------------------------------------------- dictionary
    # ------------------------------------------------------------- Phase 91: a selection, a link
    def follow_link(self, link: dict):
        if link["kind"] == "page":
            self.go(link["page"], force=True)
        elif link["kind"] == "uri":
            uri = link["uri"]
            if uri.lower().startswith(("http://", "https://", "mailto:")):
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices
                QDesktopServices.openUrl(QUrl(uri))

    def selection_menu(self, where):
        """Copy · Highlight · Underline · Look up · Search the book · Read aloud from here."""
        c = self.canvas
        if c.sel is None:
            return
        page, words = c.sel
        text = c.selected_text()
        m = QMenu(self)
        m.addAction(theme.icon("content-copy"), "Copy (Ctrl+C)",
                    lambda: QApplication.clipboard().setText(text))
        if self.doc is not None and self.doc.is_pdf:
            m.addAction(theme.icon("marker"), "Highlight", lambda: self._mark_selection("highlight"))
            m.addAction(theme.icon("format-underline"), "Underline", lambda: self._mark_selection("underline"))
        if len(words) <= 3:
            w = words[0]
            m.addAction(theme.icon("book-open-variant"), f"Look up “{text[:30]}”",
                        lambda: self._lookup(page, (w[0] + w[2]) / 2, (w[1] + w[3]) / 2))
        m.addAction(theme.icon("magnify"), "Search the book for this", lambda: self._search_for(text))
        m.addAction(theme.icon("account-voice"), "Read aloud from here", lambda: self._speak_text(text))
        m.addAction(theme.icon("chat-question-outline"), "Ask about this", lambda: self.ask_about(text))
        m.popup(where)
        self._sel_menu = m

    def ask_about(self, text: str = ""):
        """Phase 91: the Ask panel, with the selection to ask about (the question is yours to finish)."""
        if not self.side.isVisible():
            self.side_b.setChecked(True)
            self._toggle_side()
        self.side.setCurrentWidget(self.ask_panel)
        self.ask_panel.fill_engines()
        if text:
            t = " ".join(text.split())
            self.ask_panel.q.setText(f"Explain “{t[:200]}”")
        self.ask_panel.q.setFocus()

    def _mark_selection(self, kind: str):
        c = self.canvas
        if c.sel is None:
            return
        page, words = c.sel
        try:
            if rc.add_markup_words(self.doc, page, words, kind):
                c.clear_selection()
                self._annotated(page)
        except rc.UnsupportedFormat as ex:
            QMessageBox.information(self, "Annotations", str(ex))

    def _search_for(self, text: str):
        self.search_edit.setText(" ".join(text.split())[:80])
        self._search()

    def _speak_text(self, text: str):
        """Read aloud from the selection (this text only – the pages don't follow)."""
        self._stop_tts()
        if self._natural():
            from .. import reading_voice as rv
            self._speaking = False
            if self._voice_player().start(rv.plan(text), self._narrator(), self._speed()):
                self.tts_b.setChecked(True)
            return
        if not self._system_tts():
            return
        self._speaking = False                              # (only this text – the page turns don't follow)
        self.tts.setRate(self.tts_rate.value())
        self.tts.say(text)

    def _lookup(self, page, x, y):
        if self.canvas.tool != "select":
            return
        word = rc.word_at(self.doc, page, x, y)
        if not word:
            return
        from .. import wordnet_lite as wnl
        dlg = QDialog(self)
        dlg.setWindowTitle(f"“{word}”")
        lay = QVBoxLayout(dlg)
        body = QLabel("Looking up…")
        body.setWordWrap(True)
        body.setTextFormat(Qt.RichText)
        body.setMinimumWidth(380)
        lang = QComboBox()
        for label, code in (("Hindi", "hi"), ("Bengali", "bn"), ("English", "en"), ("Tamil", "ta"), ("Telugu", "te"),
                            ("Marathi", "mr"), ("Urdu", "ur"), ("Spanish", "es"), ("French", "fr"), ("German", "de")):
            lang.addItem(label, code)
        tr = QPushButton(theme.icon("translate"), "Translate in browser")
        tr.clicked.connect(lambda: __import__("webbrowser").open(rc.translate_url(word, lang.currentData())))
        row = QHBoxLayout()
        row.addWidget(lang)
        row.addWidget(tr)
        # Phase 110: the offline dictionary (WordNet) – downloaded once, on this click
        get = QPushButton(theme.icon("download"), "Get the offline dictionary (12 MB, once)")
        get.setVisible(not wnl.installed())
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(body)
        lay.addWidget(get)
        lay.addLayout(row)
        lay.addWidget(bb)
        st = {"off": None, "on": None, "err": "", "online_done": False}

        def show():
            body.setText(rcm.lookup_text(st["off"], st["on"], st["err"], looking=not st["online_done"] and not st["off"],
                                         have_offline=wnl.installed()))

        def ask_offline():
            if wnl.installed():
                run_in_thread(lambda: wnl.define(word), lambda d: (st.update(off=d), show()), lambda _e: None)

        def fetched(_n):
            get.hide()
            ask_offline()

        def failed(msg):
            get.setEnabled(True)
            get.setText("Get the offline dictionary (12 MB, once)")
            st["err"] = st["err"] or f"download: {msg[:80]}"
            show()

        def download():
            get.setEnabled(False)
            get.setText("Downloading…")
            run_in_thread(wnl.download, fetched, failed)
        get.clicked.connect(download)
        ask_offline()
        run_in_thread(lambda: rc.define(word),
                      lambda defs: (st.update(on=defs, online_done=True), show()),
                      lambda e: (st.update(err=e, online_done=True), show()))
        dlg.show()

    # ------------------------------------------------------------- read aloud
    def _voice_menu(self) -> QMenu:
        """Phase 91: the voices – natural ones (Kokoro, on this PC) or the PC's own; words in quotes apart."""
        from PySide6.QtGui import QActionGroup
        from .. import reading_voice as rv
        m = QMenu(self)
        m.addSection("Natural voice")
        grp = QActionGroup(m)
        cur = getattr(self.s, "reader_voice", "af_heart")
        for vid, name, _lang in rv.VOICES:
            a = m.addAction(name)
            a.setCheckable(True)
            a.setChecked(vid == cur)
            a.setData(vid)
            grp.addAction(a)
        m.addSeparator()
        a = m.addAction("The PC's own voice")
        a.setCheckable(True)
        a.setChecked(cur == "system")
        a.setData("system")
        grp.addAction(a)
        grp.triggered.connect(lambda act: self._set_voice(act.data()))
        dm = m.addMenu("Words in quotes")
        dgrp = QActionGroup(dm)
        dcur = getattr(self.s, "reader_dialogue_voice", "")
        for vid, name in [("", "The same voice, livelier")] + [(v, n) for v, n, lang in rv.VOICES
                                                                if not lang.startswith("hi")]:
            a = dm.addAction(name)
            a.setCheckable(True)
            a.setChecked(vid == dcur)
            a.setData(vid)
            dgrp.addAction(a)
        dgrp.triggered.connect(lambda act: self._set_voice(dialogue=act.data()))
        self._voice_actions = (grp, dgrp)
        return m

    def _set_voice(self, voice=None, dialogue=None):
        if voice is not None:
            self.s.reader_voice = voice
        if dialogue is not None:
            self.s.reader_dialogue_voice = dialogue
        try:
            from .. import config
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        if self.tts_b.isChecked() and getattr(self, "_speaking", False):     # (the new voice from this page on)
            self._stop_tts()
            self.tts_b.setChecked(True)
            self._toggle_tts()

    def _natural(self) -> bool:
        """The natural voice is chosen and ready (when it is chosen but not here yet: offer it, read with the PC's
        voice meanwhile)."""
        from .. import reading_voice as rv
        if getattr(self.s, "reader_voice", "af_heart") == "system" or not rv.have_engine():
            return False
        if rv.have_model():
            return True
        if self._voice_job is None:
            self.voice_l.setText(f"The natural voice is downloaded once ({rv.MB} MB, free – Kokoro). Meanwhile the "
                                 "PC's own voice reads.")
            self.voice_go.show()
            self.voice_go.setEnabled(True)
            self.voice_prog.hide()
            self.voice_bar.show()
        return False

    def _speed(self) -> float:
        return 1.0 + 0.5 * self.tts_rate.value()            # (−1 … +1 → 0.5 × … 1.5 ×)

    def _narrator(self):
        from .. import reading_voice as rv
        v, d = getattr(self.s, "reader_voice", "af_heart"), getattr(self.s, "reader_dialogue_voice", "")
        hindi = "hm_omega" if v.startswith(("am_", "bm_", "hm_")) else "hf_alpha"
        n = getattr(self, "_narr", None)
        if n is None or (n.voice, n.dialogue_voice, n.hindi_voice) != (v, d, hindi):
            self._narr = n = rv.Narrator(v, d, hindi)
        return n

    def _voice_player(self):
        if self.voice is None:
            from .voice_player import VoicePlayer
            self.voice = VoicePlayer(self)
            self.voice.piece_started.connect(self._piece_heard)
            self.voice.finished.connect(self._voice_done)
            self.voice.failed.connect(self._voice_failed)
            self.voice.slow.connect(self._voice_slow)
        return self.voice

    def _system_tts(self) -> bool:
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
        except Exception:  # noqa: BLE001
            QMessageBox.information(self, "Read aloud", "Text-to-speech is not available on this PC.")
            self.tts_b.setChecked(False)
            return False
        if self.tts is None:
            self.tts = QTextToSpeech(self)
            self.tts.stateChanged.connect(self._tts_state)
        return True

    def _toggle_tts(self):
        if self.tts_b.isChecked():
            if self._natural():
                self._read_natural()
            elif self._system_tts():
                self._speak_page()
        else:
            self._stop_tts()

    def _page_pieces(self, page: int):
        from .. import reading_voice as rv
        pieces = rv.plan(rc.page_text(self.doc, page) if self.doc else "")
        for p in pieces:
            p.page = page
        return pieces

    def _read_natural(self):
        """From this page on, page after page – the next page planned while this one is heard (no gap)."""
        if not self.doc:
            return
        self._speaking = True
        self._voice_next = self.page + 1
        first = self._page_pieces(self.page)
        pl = self._voice_player()
        if not pl.start(first, self._narrator(), self._speed(), more=True):
            self.tts_b.setChecked(False)
            return
        self._plan_more()

    def _plan_more(self):
        """Keep about two pages planned ahead of the one being heard."""
        pl = self.voice
        if pl is None or pl.reading is None or not self._speaking or not self.doc:
            return
        while self._voice_next < self.doc.page_count and self._voice_next <= self._voice_heard_page() + 1:
            pl.add(self._page_pieces(self._voice_next))
            self._voice_next += 1
        if self._voice_next >= self.doc.page_count:
            pl.close()

    def _voice_heard_page(self) -> int:
        return getattr(self, "_heard_page", self.page)

    def _piece_heard(self, index, piece):
        """A piece starts to be heard: its page shown, its words marked."""
        if piece.page >= 0 and self.doc:
            self._heard_page = piece.page
            shown = [self.page, self.page + 1] if self.mode in ("dual", "book") else [self.page]
            if piece.page not in shown:
                self._voice_turning = True
                try:
                    self.go(piece.page)
                finally:
                    self._voice_turning = False
            self._plan_more()
        page = piece.page if piece.page >= 0 else self.page
        self.canvas.reading = (page, self._words_of(page, piece.text)) if self.doc else None
        self.canvas.update()

    def _words_of(self, page: int, text: str) -> list:
        """The page's words that make up a piece (found from where the last piece ended)."""
        import re as _re
        norm = lambda w: _re.sub(r"[^\w]", "", w.lower())                         # noqa: E731
        want = [norm(w) for w in text.split() if norm(w)]
        if not want:
            return []
        words = self.canvas.words(page)
        keys = [norm(w[4]) for w in words]
        start = getattr(self, "_read_at", (page, 0))
        at = start[1] if start[0] == page else 0
        for i in list(range(at, len(keys))) + list(range(0, at)):
            if keys[i] != want[0] and not want[0].startswith(keys[i] or "\0"):
                continue
            j, g, part = i, 0, ""
            while j < len(keys) and g < len(want):
                k = keys[j]
                if k and part + k == want[g]:
                    g, part = g + 1, ""
                elif k and want[g].startswith(part + k):            # (a word split over two lines: "over-" "head")
                    part += k
                elif k:
                    break
                j += 1
            if g >= min(len(want), 3):
                self._read_at = (page, j)
                return words[i:j]
        return []

    def _read_from_here(self):
        if self.voice is not None and self.voice.playing and getattr(self, "_speaking", False):
            self.voice.stop()
            self._read_at = (0, 0)
            self._heard_page = self.page
            self._read_natural()

    def _voice_done(self):
        self.canvas.reading = None
        self.canvas.update()
        self._speaking = False
        self.tts_b.setChecked(False)

    def _voice_failed(self, msg):
        self._voice_done()
        self.voice_l.setText(f"The natural voice stopped: {msg}. The PC's own voice can read instead (the arrow "
                             "next to Read aloud).")
        self.voice_go.hide()
        self.voice_bar.show()

    def _voice_slow(self, ratio):
        if self._voice_job is None:
            self.voice_l.setText("This PC makes the natural voice a little more slowly than it speaks, so there may "
                                 "be short pauses. The PC's own voice has none (the arrow next to Read aloud).")
            self.voice_go.hide()
            self.voice_prog.hide()
            self.voice_bar.show()

    def _voice_bar(self) -> QFrame:
        bar = QFrame(objectName="infoBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 6, 8, 6)
        self.voice_l = QLabel("")
        self.voice_l.setWordWrap(True)
        self.voice_go = QPushButton(theme.icon("download"), "Get the natural voice")
        self.voice_go.clicked.connect(self.get_voice)
        self.voice_prog = QProgressBar(objectName="thinBar", maximum=1000, textVisible=False)
        self.voice_prog.setFixedWidth(160)
        self.voice_prog.hide()
        self.voice_stop = QToolButton()
        self.voice_stop.setIcon(theme.icon("close"))
        self.voice_stop.setToolTip("Close")
        self.voice_stop.setAutoRaise(True)
        self.voice_stop.clicked.connect(self._voice_close)
        for w in (self.voice_l, self.voice_prog, self.voice_go, self.voice_stop):
            bl.addWidget(w, 1 if w is self.voice_l else 0)
        bar.hide()
        self.voice_bar = bar
        self._voice_job = None
        return bar

    def get_voice(self):
        """Download the natural voice (in the background – reading goes on); when it is here, the reading carries
        on in it from the page you are on."""
        import threading
        from .. import reading_voice as rv
        stop = threading.Event()
        self._voice_job = stop
        self.voice_go.hide()
        self.voice_prog.setValue(0)
        self.voice_prog.show()
        self.voice_l.setText(f"Getting the natural voice ({rv.MB} MB)… you can keep reading.")
        self.voice_stop.setToolTip("Stop")
        part = [0.0]
        tick = QTimer(self)
        tick.timeout.connect(lambda: self.voice_prog.setValue(int(part[0] * 1000)))
        tick.start(200)

        def done(_r):
            tick.stop()
            self._voice_job = None
            self.voice_prog.hide()
            self.voice_stop.setToolTip("Close")
            self.voice_l.setText("The natural voice is ready.")
            QTimer.singleShot(4000, lambda: self._voice_job is None and self.voice_bar.hide())
            if self.tts_b.isChecked() and getattr(self, "_speaking", False):     # (go on in the new voice)
                self._stop_tts()
                self.tts_b.setChecked(True)
                self._toggle_tts()

        def failed(msg):
            tick.stop()
            self._voice_job = None
            self.voice_prog.hide()
            self.voice_stop.setToolTip("Close")
            self.voice_l.setText("Stopped." if "stopped" in msg.lower() else f"Couldn't get it: {msg}")
            self.voice_go.show()
        run_in_thread(lambda: rv.download(progress=lambda f: part.__setitem__(0, f), stop=stop), done, failed)

    def _voice_close(self):
        if self._voice_job is not None:
            self._voice_job.set()
            return
        self.voice_bar.hide()

    def _speak_page(self):
        text = rc.page_text(self.doc, self.page) if self.doc else ""
        self.tts.setRate(self.tts_rate.value())
        self._speaking = True
        self.tts.say(text or " ")

    def _tts_state(self, state):
        from PySide6.QtTextToSpeech import QTextToSpeech
        if state == QTextToSpeech.Ready and getattr(self, "_speaking", False) and self.tts_b.isChecked() \
                and (self.voice is None or not self.voice.playing):
            if self.doc and self.page < self.doc.page_count - 1:
                self.go(self.page + 1)
                self._speak_page()
            else:
                self.tts_b.setChecked(False)
                self._speaking = False

    def _stop_tts(self):
        self._speaking = False
        if self.tts:
            self.tts.stop()
        if self.voice is not None:
            self.voice.stop()
        self.canvas.reading = None
        self._read_at = (0, 0)
        self._heard_page = self.page
        self.canvas.update()
        self.tts_b.setChecked(False)

    # ------------------------------------------------------------- auto-scroll
    def _auto_changed(self):
        mode = self.auto_box.currentData()
        self.auto_timer.stop()
        if not mode:
            return
        if mode == "smooth" and self.mode != "scroll":
            self.mode_box.setCurrentIndex(self.mode_box.findData("scroll"))
        self.auto_timer.start(30 if mode == "smooth" else (2500 if mode == "line" else 1000))
        self._auto_tick = 0

    def _auto_step(self):
        mode = self.auto_box.currentData()
        speed = self.auto_speed.value()
        sb = self.area.verticalScrollBar()
        if mode == "smooth":
            sb.setValue(sb.value() + max(1, speed // 2))
        elif mode == "line":
            self.auto_timer.setInterval(int(3200 / speed))
            if sb.value() >= sb.maximum() and self.mode != "scroll":
                self.turn(1)
            else:
                sb.setValue(sb.value() + int(18 * self.zoom))
        elif mode == "page":
            self._auto_tick += 1
            if self._auto_tick >= 30 // speed + 3:
                self._auto_tick = 0
                self.turn(1)

    def keyPressEvent(self, e):
        self._poke()
        k = e.key()
        if k in (Qt.Key_PageDown, Qt.Key_Space) and self.mode != "scroll":
            self.turn(1)
        elif k == Qt.Key_PageUp and self.mode != "scroll":
            self.turn(-1)
        elif k in (Qt.Key_Right, Qt.Key_Left) and self.mode in ("single", "dual"):
            self.turn(1 if k == Qt.Key_Right else -1)
        elif k == Qt.Key_Home:
            self.go(0)
        elif k == Qt.Key_End and self.doc:
            self.go(self.doc.page_count - 1)
        else:
            super().keyPressEvent(e)


# =========================================================================== bookshelf
class LibraryPage(QWidget, Stepwise):
    pdf_tools = Signal(str, str)                      # path, tool (forwarded from the reader)
    open_in_app = Signal(str, str)                    # Phase 42: path, where – route a book to any in-app tool
    batch_requested = Signal(list, str)               # Phase 44: paths, "ebook" – convert several books at once
    find_files = Signal(str)                          # Phase 47: "Find a free copy" – search words for Find Files
    view_changed = Signal()                           # Phase 110: shelf ⇄ book ⇄ details – the window folds its menu in the Reader
    reader_focus = Signal(bool)                       # Phase 110: the Reader's focus mode on / off

    def __init__(self, settings: Settings, library: Library | None = None, parent=None, in_steps: bool = False):
        super().__init__(parent)
        self.start_making(self._make(settings, library), in_steps)

    def _make(self, settings: Settings, library: Library | None):
        self.s = settings
        self.lib = library or Library()
        self.shelf = "home"
        self.collapsed: set[str] = set()       # Phase 46: side-list groups folded away
        self._backfilled = False

        self.shelves = QListWidget(objectName="sidebar")
        self.shelves.setFixedWidth(210)
        self.shelves.setIconSize(QSize(20, 20))
        self.shelves.setItemDelegate(theme.SeparatorDelegate(self.shelves))      # (Phase 102: the thin line)
        self.shelves.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)          # (long names end in "…" –
        self.shelves.setTextElideMode(Qt.ElideRight)                               # the full name on hover)
        self.shelves.currentItemChanged.connect(self._shelf_changed)
        self.search = QLineEdit(placeholderText="Search title, author, tag…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh_books)
        add = QPushButton(theme.icon("book-plus-outline"), "Add books…")
        add.clicked.connect(self._add_files)
        addf = QPushButton(theme.icon("folder-plus-outline"), "Add folder…")
        addf.clicked.connect(self._add_folder)
        self.sync_b = QPushButton(theme.icon("cloud-sync-outline"), "Sync")
        self.sync_b.setToolTip("Sync")
        self.sync_b.clicked.connect(self.sync)
        top = QHBoxLayout()
        top.addWidget(self.search, 1)
        for w in (add, addf, self.sync_b):
            top.addWidget(w)
        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(120, 170))
        self.grid.setGridSize(QSize(160, 250))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setWordWrap(True)
        self.grid.setSpacing(8)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.itemDoubleClicked.connect(lambda it: self.open_book(it.data(Qt.UserRole)))
        self._due_books: dict[str, Book] = {}               # Phase 143: books on the list whose cover still comes
        self._making_cover = False
        self._home_wants: OrderedDict = OrderedDict()
        self._no_cover: set[str] = set()
        self.cover_timer = QTimer(self, singleShot=True)
        self.cover_timer.timeout.connect(self._next_covers)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._menu)
        self.empty = QLabel("Your library is empty. Add books (PDF, EPUB, MOBI, AZW3, FB2, CBZ/CBR, TXT…) "
                            "or download some – finished eBooks and PDFs appear here automatically.",
                            objectName="hint", wordWrap=True)
        grid_page = QWidget()
        gl = QVBoxLayout(grid_page)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.addWidget(self.empty)
        self.lost_bar = QFrame(objectName="card")          # Phase 139: books whose file is gone (they were only red)
        lb = QHBoxLayout(self.lost_bar)
        lb.setContentsMargins(12, 6, 8, 6)
        self.lost_l = QLabel(wordWrap=True)
        self.lost_b = QPushButton(theme.icon("folder-search-outline"), "Find them…")
        self.lost_b.setToolTip("Show the folder they are in now")
        self.lost_b.clicked.connect(lambda: self.find_lost())
        lb.addWidget(self.lost_l, 1)
        lb.addWidget(self.lost_b)
        self.lost_bar.hide()
        gl.addWidget(self.lost_bar)
        gl.addWidget(self.grid, 1)
        from .library_home import BookDetails, HomeView     # Phase 46
        yield
        self.home = HomeView(self.lib, settings, self._cover_soon)
        yield
        self.home.open_book.connect(self.open_book)
        self.home.show_details.connect(self.show_details)
        self.home.show_shelf.connect(self.select_shelf)
        self.home.start_session.connect(self.start_session)
        self.home.open_world.connect(self.show_world)
        from .library_world import WishView, WorldDetails  # Phase 47
        self.wish_view = WishView(self.lib, settings)
        self.wish_view.open_world.connect(self.show_world)
        self.views = QStackedWidget()
        self.views.addWidget(self.home)
        self.views.addWidget(grid_page)
        self.views.addWidget(self.wish_view)
        right = QVBoxLayout()
        right.addLayout(top)
        right.addWidget(self.views, 1)
        shelf_page = QWidget()
        sl = QHBoxLayout(shelf_page)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(self.shelves)
        sl.addLayout(right, 1)
        yield

        self.reader = ReaderView(self.lib, settings)
        yield
        self.reader.back.connect(self._show_shelf)
        self.reader.pdf_tools.connect(self.pdf_tools.emit)
        self.reader.details.connect(self._details_from_reader)
        self.details = BookDetails(self.lib, self._cover_file)
        self.details.s = settings
        self.details.back.connect(self._details_back)
        self.details.read.connect(self.open_book)
        self.details.act.connect(self.open_in_app.emit)
        self.details.changed.connect(self.refresh_shelves)
        self.details.open_world.connect(lambda wb: self.show_world(wb))        # Phase 49: the author's other books
        self.details.show_other.connect(self.show_details)                     # Phase 49: next / previous in a series
        self._details_return = 0
        self.world_details = WorldDetails(self.lib, settings)
        self.world_details.back.connect(self._show_shelf)
        self.world_details.read.connect(self.open_book)
        self.world_details.find_free.connect(self.find_files.emit)
        self.world_details.wished.connect(self.refresh_shelves)
        self.world_details.on_shelf.connect(self.refresh_shelves)
        self.stack = QStackedWidget()
        self.stack.addWidget(shelf_page)
        self.stack.addWidget(self.reader)
        self.stack.addWidget(self.details)
        self.stack.addWidget(self.world_details)
        yield
        self.stack.currentChanged.connect(lambda _i: self.view_changed.emit())
        self.reader.focus_changed.connect(self.reader_focus.emit)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)
        self.covers_dir = paths.data_dir() / "covers"
        self.covers_dir.mkdir(exist_ok=True)
        yield
        self.refresh_shelves()
        if settings.library_sync_folder or settings.webdav_url:
            QTimer.singleShot(1500, lambda: self.sync(quiet=True))

    def reader_open(self) -> bool:
        """Phase 110: a book is on screen (the window folds its side menu to icons then)."""
        return self.stack.currentWidget() is self.reader

    def status_text(self) -> str:
        """Phase 106: the status bar's line for this page (the Reader's place while a book is open)."""
        return self.reader.status_text() if self.stack.currentWidget() is self.reader else ""

    # ------------------------------------------------------------- shelves
    def refresh_shelves(self):
        cur = self.shelf
        self.shelves.blockSignals(True)
        self.shelves.clear()

        from .library_home import initials_icon, photo_icon

        def add(label, key, icon, header=False):
            if key == "-":                # Phase 102: a thin line (before the "Author not known" look-alikes)
                it = QListWidgetItem("")
                it.setFlags(Qt.NoItemFlags)
                it.setData(Qt.AccessibleDescriptionRole, "separator")
                self.shelves.addItem(it)
                return
            ic = icon if isinstance(icon, QIcon) else (theme.icon(icon, theme.MUTED) if icon else QIcon())
            it = QListWidgetItem(ic, label)
            if key and key.startswith("author:") and unknown_author(key[7:]):
                it.setForeground(QColor(theme.MUTED))
            if key and key.split(":", 1)[0] in ("author", "series", "tag") and len(label) > 24:
                it.setToolTip(label)      # (the whole name – the list cuts it with "…")
            if key and key.startswith("merge:"):          # Phase 107: an offer, in the accent colour
                it.setForeground(QColor(theme.MARK))
                it.setToolTip("Click: one person or two?")
            if header:                    # Phase 46: a group heading – click it to fold / unfold the group
                it.setFlags(Qt.ItemIsEnabled)
                it.setForeground(QColor(theme.MUTED))
                f = it.font()
                f.setPointSizeF(8.5)
                f.setBold(True)
                it.setFont(f)
                it.setData(Qt.UserRole + 1, header)
                it.setToolTip("Click to fold or unfold")
            it.setData(Qt.UserRole, key)
            self.shelves.addItem(it)

        def group(name, entries):
            if not entries:
                return
            folded = name in self.collapsed
            add(f"{name}   {'▸' if folded else '▾'}", None, None, name)
            if not folded:
                for label, key, icon in entries:
                    add(label, key, icon)
        add("Home", "home", "home-outline")
        add("All books", "all", "bookshelf")
        add("Recently read", "recent", "history")
        add("Favourites", "favorites", "star-outline")
        wishes = len(self.lib.wishes())
        if wishes or getattr(self.s, "library_popular", True):
            add(f"Want to read  ({wishes})" if wishes else "Want to read", "wish", "bookmark-outline")
        books = self.lib.all()
        counts: dict[str, int] = {}
        for b in books:
            counts[b.author or "Unknown"] = counts.get(b.author or "Unknown", 0) + 1
        tags = self.lib.tags()
        group("SHELVES", [(t, f"tag:{t}", "tag-outline") for t in tags])
        def author_icon(a):                     # Phase 49: the author's photo when the app found one
            ph = self.lib.author_photo(a)
            icon = photo_icon(ph) if ph else QIcon()
            return icon if not icon.isNull() else initials_icon(a)
        named, alike = self.lib.authors_split()
        entries = [(f"{a}  ({counts.get(a, 0)})", f"author:{a}", author_icon(a)) for a in named[:60]]
        # Phase 102 (the owner: "Author not known" stood between real names): books without a real author – none at
        # all, "Unknown", "Anonymous", "Microsoft Office User", "admin" … – last, under a thin line, in grey
        alike.sort(key=lambda a: (a != "Unknown", a.casefold()))
        if alike and entries:
            entries.append(("", "-", None))
        for a in alike:
            entries.append((f"{'Author not known' if a == 'Unknown' else a}  ({counts.get(a, 0)})", f"author:{a}",
                            "account-question-outline"))
        # Phase 107: names that are probably one person written two ways – offered at the top of the group
        try:
            near = self.lib.near_authors(getattr(self.s, "library_not_same", []) or [])
        except Exception:  # noqa: BLE001
            near = []
        for a, b in near[:5]:
            entries.insert(0, (f"Same person? {a} / {b}", f"merge:{a}\n{b}", "account-multiple-outline"))
        group("AUTHORS", entries)
        group("SERIES", [(f"{name}  ({n})", f"series:{name}", "bookshelf") for name, n in self.lib.series()])
        group("FORMATS", [(f"{f}  ({n})", f"format:{f}", "file-document-outline") for f, n in self.lib.formats()])
        for r in range(self.shelves.count()):
            if self.shelves.item(r).data(Qt.UserRole) == cur:
                self.shelves.setCurrentRow(r)
        if self.shelves.currentRow() < 0:
            self.shelves.setCurrentRow(0)
        self.shelves.blockSignals(False)
        self.refresh_books()

    def _shelf_changed(self, cur, _prev):
        if cur and cur.data(Qt.UserRole + 1):              # a group heading: fold / unfold it
            g = cur.data(Qt.UserRole + 1)
            self.collapsed ^= {g}
            from PySide6.QtCore import QTimer as _T
            _T.singleShot(0, self.refresh_shelves)
            return
        if cur and str(cur.data(Qt.UserRole) or "").startswith("merge:"):
            a, b = cur.data(Qt.UserRole)[6:].split("\n", 1)
            from PySide6.QtCore import QTimer as _T
            _T.singleShot(0, lambda: self.offer_merge(a, b))
            return
        if cur and cur.data(Qt.UserRole):
            self.shelf = cur.data(Qt.UserRole)
            self.refresh_books()

    def offer_merge(self, a: str, b: str, answer=None) -> str:
        """Phase 107: "Samareśa Basu" and "Samaresh Basu" – one person? Merge under the name you pick, or remember
        that they are two people (never asked again). `answer` (tests): "a", "b" or "no". Returns what was done."""
        from PySide6.QtWidgets import QMessageBox
        from .. import config as _cfg
        from ..book_names import pair_id
        n_a = sum(1 for x in self.lib.all() if x.author == a)
        n_b = sum(1 for x in self.lib.all() if x.author == b)
        if answer is None:
            box = QMessageBox(self)
            box.setWindowTitle("Same person?")
            box.setText(f"Are “{a}” ({n_a} book{'s' if n_a != 1 else ''}) and “{b}” ({n_b} book"
                        f"{'s' if n_b != 1 else ''}) the same person?")
            box.setInformativeText("Merged, their books are listed under one name. Nothing in the files changes.")
            keep_a = box.addButton(f"Same – call them “{a}”", QMessageBox.AcceptRole)
            keep_b = box.addButton(f"Same – call them “{b}”", QMessageBox.AcceptRole)
            two = box.addButton("Two people", QMessageBox.RejectRole)
            box.addButton(QMessageBox.Cancel)
            box.exec()
            c = box.clickedButton()
            answer = "a" if c is keep_a else "b" if c is keep_b else "no" if c is two else ""
        if answer in ("a", "b"):
            into, other = (a, b) if answer == "a" else (b, a)
            self.lib.merge_authors([other], into)
            if self.shelf == f"author:{other}":
                self.shelf = f"author:{into}"
        elif answer == "no":
            seen = list(getattr(self.s, "library_not_same", []) or [])
            if pair_id(a, b) not in seen:
                seen.append(pair_id(a, b))
            self.s.library_not_same = seen[-200:]
            try:
                _cfg.save(self.s)
            except Exception:  # noqa: BLE001
                pass
        if answer:
            self.refresh_shelves()
        return answer or ""

    def select_shelf(self, key: str):
        """Show one shelf (from the home's "See all" or a series stack)."""
        self.shelf = key
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        if key.split(":", 1)[0] in ("author", "series", "format", "tag"):
            self.collapsed.discard({"author": "AUTHORS", "series": "SERIES", "format": "FORMATS",
                                    "tag": "SHELVES"}[key.split(":", 1)[0]])
        self.refresh_shelves()

    def refresh_books(self):
        text = self.search.text().strip()
        if self.shelf == "home" and not text:
            self.views.setCurrentWidget(self.home)
            self.home.refresh()
            return
        if self.shelf == "wish" and not text:
            self.views.setCurrentWidget(self.wish_view)
            self.wish_view.refresh()
            return
        self.views.setCurrentIndex(1)
        books = self.lib.query("all" if self.shelf in ("home", "wish") else self.shelf, text)
        self.grid.clear()
        self.empty.setVisible(not self.lib.all())
        lost, due = 0, False
        from .library_home import skeleton_cover
        blank = QIcon(skeleton_cover(120, 170))
        for b in books:
            label = b.title if len(b.title) < 48 else b.title[:46] + "…"
            sub = (b.author or b.fmt) + (f" · {b.progress:.0f}%" if b.progress else "")
            if self.shelf.startswith("series:") and b.series_index:
                sub = f"Book {b.series_index:g} · " + sub
            gone = not os.path.exists(b.path)
            if gone:
                lost += 1
                sub = "file missing"
            it = QListWidgetItem(self._cover_now(b, blank), f"{'★ ' if b.favorite else ''}{label}\n{sub}")
            it.setData(Qt.UserRole, b.id)
            it.setData(COVER_DUE, it.icon().cacheKey() == blank.cacheKey())
            due = due or it.data(COVER_DUE)
            it.setToolTip(f"{b.title}\n{b.author}\n{b.path}")
            if gone:
                it.setForeground(QColor(theme.MUTED))
                it.setToolTip(it.toolTip() + "\n(file missing)")
            self.grid.addItem(it)
        self.lost_l.setText(f"{lost} book{'s aren' if lost != 1 else ' isn'}'t where "
                            f"{'they were' if lost != 1 else 'it was'} – moved, renamed or deleted.")
        self.lost_bar.setVisible(lost > 0)
        self._due_books = {b.id: b for b in books} if due else {}
        if due:
            self.cover_timer.start(0)

    # Phase 143 (500 books on "All books" held the window for seconds: every cover read, scaled and – the first time – made
    # from the book itself before the list showed): the list comes at once, covers follow, those on the screen first.
    def _cover_now(self, b: Book, blank: QIcon) -> QIcon:
        from .library_home import cover_kept
        path = self._cover_file(b, make=False)
        pm = cover_kept(path, 120, 170) if path else None
        return QIcon(pm) if pm is not None else blank

    def _next_covers(self) -> None:
        if not self._due_books or self._making_cover:
            return                                              # (goes on when that cover is made)
        if not self.grid.isVisible():
            self.cover_timer.start(500)
            return
        items = [it for it in (self.grid.item(i) for i in range(self.grid.count())) if it.data(COVER_DUE)]
        if not items:
            self._due_books = {}
            return
        view = self.grid.viewport().rect().adjusted(0, -60, 0, 260)
        items.sort(key=lambda it: not self.grid.visualItemRect(it).intersects(view))        # (keeps the order otherwise)
        end = time.perf_counter() + 0.010
        for it in items:
            b = self._due_books.get(it.data(Qt.UserRole))
            if b is not None and not self._cover_file(b, make=False) and os.path.exists(b.path):
                self._make_cover(b)
                return
            self._set_cover(it, b)
            if time.perf_counter() > end:
                break
        self.cover_timer.start(0)

    def _set_cover(self, it: QListWidgetItem, b: Book | None) -> None:
        from .library_home import cover_pixmap                  # Phase 46: a tidy placeholder instead of an icon
        it.setData(COVER_DUE, False)
        if b is not None:
            it.setIcon(QIcon(cover_pixmap(b, lambda x: self._cover_file(x, make=False), 120, 170)))

    def _make_cover(self, b: Book) -> None:
        """A cover made from the book itself – opening it and drawing its first page: in a thread, one at a time."""
        self._making_cover = True
        run_in_thread(lambda: self._cover_file(b), lambda _p: self._cover_made(b), lambda _m: self._cover_made(b))

    def _cover_soon(self, b: Book) -> str:
        """For Home: the cover's file, or "" (the drawn stand-in) while it is being made – then Home is drawn again."""
        path = self._cover_file(b, make=False)
        if not path and b.id not in self._no_cover and os.path.exists(b.path):
            self._home_wants[b.id] = b
            if not self._making_cover:
                self._make_cover(self._home_wants.popitem(last=False)[1])
        return path

    def _cover_made(self, b: Book) -> None:
        self._making_cover = False
        if not isValid(self):
            return
        if not self._cover_file(b, make=False):
            self._no_cover.add(b.id)                             # (a damaged book: not tried again and again)
        self._home_wants.pop(b.id, None)
        if self._home_wants:
            self._make_cover(self._home_wants.popitem(last=False)[1])
        elif self.views.currentWidget() is self.home and self.home.isVisible():
            self.home.refresh()
        for i in range(self.grid.count()):
            it = self.grid.item(i)
            if it.data(Qt.UserRole) == b.id and it.data(COVER_DUE):
                self._set_cover(it, b)
        self.cover_timer.start(0)

    def find_lost(self, folder: str = "") -> None:
        """Phase 139: all missing books at once – you show the folder, Rangvo knows them by their contents."""
        folder = folder or QFileDialog.getExistingDirectory(self, "Where are the books now?", self.s.download_dir)
        if not folder:
            return
        self.lost_b.setEnabled(False)
        self.lost_l.setText("Looking for the books…")

        def look():
            places = []
            for here, dirs, _files in os.walk(folder):
                dirs[:] = [d for d in dirs if not d.startswith((".", "$"))]
                places.append(here)
                if len(places) >= 5000:
                    break
            return self.lib.relink_missing(places)

        def done(n):
            self.lost_b.setEnabled(True)
            self.refresh_shelves()
            left = sum(1 for b in self.lib.all() if not os.path.exists(b.path))
            if left:
                self.lost_l.setText((f"{n} found. " if n else "None of them is in that folder. ") +
                                    f"{left} still missing – try another folder, or right-click a book to remove it.")

        def failed(e):
            self.lost_b.setEnabled(True)
            self.refresh_books()
            QMessageBox.warning(self, "Library", str(e))
        run_in_thread(look, done, failed)

    def _cover_file(self, b: Book, make: bool = True) -> str:
        """The cover picture (made once from the first page and kept), or "" when there is none. Phase 49: a book
        whose file has no cover picture (its first page is text) shows Open Library's cover once it was fetched."""
        if b.own_cover == 0 and b.online_cover:
            from ..book_world import cached_cover
            online = cached_cover(b.online_cover, "L")
            if online:
                return online
        png = self.covers_dir / f"{b.id}.png"
        if make and not png.exists() and os.path.exists(b.path):
            try:
                d = rc.open_document(b.path, font_size=10, convert=False)   # (Phase 64: not a DjVu conversion here)
                w, _h = d.doc[0].rect.width, d.doc[0].rect.height
                pix = d.doc[0].get_pixmap(matrix=pymupdf.Matrix(240 / max(1, w), 240 / max(1, w)), alpha=False)
                d.close()
                part = png.with_suffix(f".{threading.get_ident()}.part")       # (whole or not at all: another thread may look)
                part.write_bytes(pix.tobytes("png"))
                os.replace(part, png)
            except Exception:  # noqa: BLE001
                pass
        return str(png) if png.exists() else ""

    # ------------------------------------------------------------- actions
    def add_paths(self, paths_: list[str], done=None) -> int:
        """Files: added now, returns how many. A folder, or many files (Phase 143: 500 books held the window for 10–20 s):
        in a thread, the count in the status bar; `done(n)` at the end."""
        paths_ = list(paths_)
        if len(paths_) <= 5 and not any(os.path.isdir(p) for p in paths_):
            n = sum(1 for p in paths_ if self.lib.add(p))
            self.refresh_shelves()
            if done:
                done(n)
            return n
        count = [0]

        def work():
            for p in paths_:
                if os.path.isdir(p):
                    before = count[0]
                    self.lib.add_folder(p, seen=lambda k, before=before: count.__setitem__(0, before + k))
                elif self.lib.add(p):
                    count[0] += 1
            return count[0]
        say = QTimer(self, interval=300)
        say.timeout.connect(lambda: self._status(f"Adding books… {count[0]} so far"))
        say.start()

        def over(n):
            say.stop()
            say.deleteLater()
            if not isValid(self):
                return
            self._status(f"Added {n} book(s).")
            self.refresh_shelves()
            if done:
                done(n)

        def failed(msg):
            over(count[0])
            QMessageBox.warning(self, "Library", str(msg))
        run_in_thread(work, over, failed)
        return 0

    def _status(self, text: str) -> None:
        win = self.window()
        if hasattr(win, "statusBar"):
            win.statusBar().showMessage(text, 4000)

    def _add_files(self):
        exts = " ".join(f"*{e}" for e in sorted(rc.BOOK_EXTS))
        paths_, _ = QFileDialog.getOpenFileNames(self, "Add books", "", f"Books & documents ({exts})")
        self.add_paths(paths_)

    def _add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Add every book in a folder")
        if d:
            self.add_paths([d], done=lambda n: _tell(self, f"Added {n} book{'s' if n != 1 else ''}." if n else
                                                        "No new books in that folder."))

    def open_path(self, path: str):
        b = self.lib.add(path) or self.lib.by_path(path)
        if b:
            self.refresh_shelves()
            self.open_book(b.id)

    def open_book(self, book_id: str):
        b = self.lib.get(book_id)
        if not b:
            return
        if not os.path.exists(b.path) and not self._missing(b):
            return
        from .. import reader_formats as rf
        if rf.converted(b.path) and not rf.cached(b.path):
            self._convert_then_open(b)                  # (Phase 64: Word / DjVu – made readable first)
            return
        if self.reader.open_book(b):
            self.stack.setCurrentWidget(self.reader)

    def _convert_then_open(self, b):
        """Phase 64: a Word or DjVu book is made readable once (in the background, with Stop), then opened."""
        import threading
        from PySide6.QtWidgets import QProgressDialog
        from .. import reader_formats as rf
        from .bridge import ui
        name = os.path.basename(b.path)
        dlg = QProgressDialog(f"Getting “{name}” ready to read (only the first time)…", "Stop", 0, 0, self)
        dlg.setWindowTitle("Library")
        dlg.setMinimumDuration(400)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        stop = threading.Event()
        dlg.canceled.connect(stop.set)
        self._converting = dlg

        def progress(done, total):
            ui(lambda: (dlg.setMaximum(total), dlg.setValue(done),
                        dlg.setLabelText(f"Getting “{name}” ready to read – page {done} of {total} (only the "
                                         f"first time)…")))

        def ok(_path):
            dlg.close()
            if self.reader.open_book(b):
                self.stack.setCurrentWidget(self.reader)

        def failed(msg):
            dlg.close()
            if "Stopped" in str(msg):
                return
            QMessageBox.warning(self, "Library", f"Can't open {name}:\n{msg}")

        def work():
            try:
                return rf.prepare(b.path, progress, stop)
            except rf.NeedsProgram as e:
                ui(lambda e=e: (dlg.close(), self._needs_program(e, b)))
                raise InterruptedError("Stopped") from None
        run_in_thread(work, ok, failed)

    def _needs_program(self, e, b):
        """A free program opens this kind of book: say so, and offer to install it (Windows asks you to agree to
        its licence in its own window) or to open its download page."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from .. import reader_formats as rf
        box = QMessageBox(QMessageBox.Information, "Library", str(e), parent=self)
        inst = box.addButton(f"Install {e.program}", QMessageBox.AcceptRole) if e.winget else None
        page = box.addButton("Open its download page", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Cancel)
        box.setInformativeText(f"{e.program} is free software from its own authors. After installing it, open the "
                               "book again.")
        box.exec()
        if inst is not None and box.clickedButton() is inst:
            started = rf.start_install(e.winget)
            if not started:
                QDesktopServices.openUrl(QUrl(e.url))
        elif box.clickedButton() is page:
            QDesktopServices.openUrl(QUrl(e.url))

    def start_session(self, book_id: str, minutes: int):
        """Start reading with a timed session (Start reading → "Make it a 20-minute reading session")."""
        self.open_book(book_id)
        if self.stack.currentWidget() is self.reader and self.reader.book and self.reader.book.id == book_id:
            self.reader.start_timer(minutes)

    def show_details(self, book_id: str):
        if self.details.show_book(book_id):
            self._details_return = self.stack.currentIndex() if self.stack.currentWidget() is not self.details \
                else self._details_return
            self.stack.setCurrentWidget(self.details)

    def show_world(self, book):
        """Phase 47: a book from Popular Now / Want to read (an Open Library work)."""
        self.world_details.show_book(book)
        self.stack.setCurrentWidget(self.world_details)

    def _details_from_reader(self, book_id: str):
        self._details_return = 1
        if self.details.show_book(book_id):
            self.stack.setCurrentWidget(self.details)

    def _details_back(self):
        if self._details_return == 1 and self.reader.doc:
            self.stack.setCurrentWidget(self.reader)
        else:
            self._show_shelf()

    def back_from_tools(self, path: str) -> bool:
        """Phase 109.5: "← Back to the Reader" in PDF Tools – the book the PDF came from, at the page it was left
        at (read again: what PDF Tools saved shows; annotations saved in the file stay)."""
        parked = self.reader.parked
        if parked is not None and os.path.normcase(os.path.abspath(parked.path)) == \
                os.path.normcase(os.path.abspath(path)):
            if self.reader.unpark():
                self.stack.setCurrentWidget(self.reader)
                return True
            self._show_shelf()
            return False
        self.reader.parked = None
        b = self.lib.by_path(path)
        if b is None:
            self.open_path(path)
            return self.reader.doc is not None
        self.open_book(b.id)
        return self.reader.doc is not None

    def _unpark(self) -> None:
        """The Library shown again (from the menu) while its book is in PDF Tools: the book comes back."""
        if self.reader.parked is not None and self.reader.doc is None and self.stack.currentWidget() is self.reader:
            if self.reader.unpark():
                return
            self._show_shelf()

    def showEvent(self, e):
        super().showEvent(e)
        if self.reader.parked is not None:
            QTimer.singleShot(0, self._unpark)
        if not self._backfilled:                  # Phase 46: books added before 2.10 – read their details once
            self._backfilled = True
            s = self.s

            def housekeeping():               # Phase 48: renamed files found again, junk titles fixed, details
                from .. import book_world as bw
                n = self.lib.relink_missing([s.download_dir])
                n += self.lib.backfill_meta()
                n += bw.fill_details(self.lib, s)
                if getattr(s, "library_details_online", True):
                    for b in self.lib.all():              # Phase 49: covers for books whose file has none
                        if b.own_cover == 0 and b.online_cover and not bw.cached_cover(b.online_cover, "L"):
                            n += bool(bw.fetch_online_cover(b, s))
                    n += bw.fill_authors(self.lib, s)      # Phase 49: authors' photos and life stories
                return n

            def done(n):
                if n:
                    self.home.world.state["stories"] = ""    # the titles may have changed: look again
                    self.refresh_shelves()
            run_in_thread(housekeeping, done, lambda _e: None)

    def _missing(self, b: Book) -> bool:
        """The book's file was moved or deleted: find it again, or take it off the shelf. True = found."""
        if self.lib.relink_missing([self.s.download_dir]):    # Phase 48: renamed / moved – found by fingerprint
            fresh = self.lib.get(b.id)
            if fresh and os.path.exists(fresh.path):
                b.path, b.title = fresh.path, fresh.title
                self.refresh_shelves()
                return True
        box = QMessageBox(QMessageBox.Warning, "Library", f"“{b.title}” is no longer where it was – it was moved, "
                          f"renamed or deleted:\n{b.path}", parent=self)
        locate = box.addButton("Find it…", QMessageBox.AcceptRole)
        remove = box.addButton("Remove from library", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() is locate:
            ext = os.path.splitext(b.path)[1]
            p, _ = QFileDialog.getOpenFileName(self, f"Where is {os.path.basename(b.path)}?",
                                               os.path.dirname(b.path), f"Book (*{ext});;All files (*)")
            if p:
                b.path = os.path.abspath(p)
                self.lib.update(b)
                self.refresh_books()
                return True
        elif box.clickedButton() is remove:
            self._remove([b], confirm=False)
        return False

    def release_files(self, paths: list[str]) -> None:
        """A download is about to be deleted: close it in the reader first (Windows can't delete an open
        file). Safe to call from any thread."""
        import threading
        from .bridge import ui
        if threading.current_thread() is not threading.main_thread():
            done = threading.Event()

            def run():
                try:
                    self.release_files(paths)
                finally:
                    done.set()
            ui(run)
            done.wait(4)
            return
        book = self.reader.book if self.reader.doc else None
        if not book:
            return
        bp = os.path.normcase(os.path.abspath(book.path))
        for p in paths:
            ap = os.path.normcase(os.path.abspath(p))
            if bp == ap or bp.startswith(ap.rstrip("\\/") + os.sep):
                self.reader.dirty = False                    # the file is going away: nothing to save into
                self.reader.close_book()
                self._show_shelf()
                return

    def _show_shelf(self):
        self.stack.setCurrentWidget(self.stack.widget(0))
        self._details_return = 0
        self.refresh_shelves()

    def _menu(self, pos):
        items = self.grid.selectedItems()
        if not items:
            return
        books = [self.lib.get(i.data(Qt.UserRole)) for i in items]
        m = QMenu(self)
        if len(books) == 1:
            m.addAction(theme.icon("book-open-variant"), "Read", lambda: self.open_book(books[0].id))
            m.addAction(theme.icon("information-outline"), "About this book",
                        lambda: self.show_details(books[0].id))
            from .file_actions import add_file_actions       # Phase 42: the same verbs as everywhere else
            add_file_actions(m, self.open_in_app.emit, books[0].path, skip=("library",), os_open=True,
                             reveal=True, parent=self)
            m.addAction(theme.icon("pencil-outline"), "Edit title / author…", lambda: self._edit(books[0]))
        if len(books) > 1:                               # Phase 44: convert a pile of books at once
            from .file_actions import batch_actions
            paths_ = [b.path for b in books if b.path and os.path.exists(b.path)]
            for label, ic, where in (batch_actions(paths_) if len(paths_) == len(books) else []):
                m.addAction(theme.icon(ic), label, lambda w=where, ps=paths_: self.batch_requested.emit(ps, w))
        m.addAction(theme.icon("star-outline"), "Favourite on/off", lambda: self._fav(books))
        m.addAction(theme.icon("tag-plus-outline"), "Add tag…", lambda: self._tag(books))
        m.addAction(theme.icon("tag-remove-outline"), "Remove tags", lambda: self._untag(books))
        m.addSeparator()
        m.addAction(theme.icon("playlist-remove"), "Remove from library (keeps the file)", lambda: self._remove(books))
        m.exec(self.grid.viewport().mapToGlobal(pos))

    def _edit(self, b: Book):
        t, ok = QInputDialog.getText(self, "Title", "Title:", text=b.title)
        if not ok:
            return
        a, ok = QInputDialog.getText(self, "Author", "Author:", text=b.author)
        if ok:
            b.title, b.author = t.strip() or b.title, a.strip()
            self.lib.update(b)
            self.refresh_shelves()

    def _fav(self, books):
        for b in books:
            b.favorite = not b.favorite
            self.lib.update(b)
        self.refresh_books()

    def _tag(self, books):
        t, ok = QInputDialog.getText(self, "Tag", "Tag (e.g. study, novels, work):")
        if ok and t.strip():
            for b in books:
                if t.strip() not in b.tags:
                    b.tags.append(t.strip())
                    self.lib.update(b)
            self.refresh_shelves()

    def _untag(self, books):
        if QMessageBox.question(self, "Library", f"Remove all tags from {len(books)} book(s)?") != QMessageBox.Yes:
            return
        for b in books:
            b.tags = []
            self.lib.update(b)
        self.refresh_shelves()

    def _remove(self, books, confirm: bool = True):
        if confirm and QMessageBox.question(
                self, "Library", f"Take {len(books)} book(s) off the shelf?\nReading position, bookmarks and tags "
                                 "are forgotten. The files stay where they are.") != QMessageBox.Yes:
            return
        for b in books:
            if self.reader.doc and self.reader.book and self.reader.book.id == b.id:
                if not self.reader.close_book():
                    continue
                self._show_shelf()
            self.lib.remove(b.id)
            try:
                (self.covers_dir / f"{b.id}.png").unlink()      # its cover picture too
            except OSError:
                pass
        self.refresh_shelves()

    def sync(self, quiet: bool = False):
        s = self.s
        if not (s.library_sync_folder or s.webdav_url):
            if quiet:
                return
            # 30 Dec 2026: before, a message sent the user to Settings → Library. Now the folder is chosen here, and it goes on
            start = next((d for d in (os.environ.get("OneDrive"), os.path.expanduser("~/Dropbox"),
                                      os.path.expanduser("~/OneDrive")) if d and os.path.isdir(d)), "")
            d = QFileDialog.getExistingDirectory(self, "Choose a folder that all your PCs share (OneDrive, Dropbox, Google Drive)",
                                                 start)
            if not d:
                return
            s.library_sync_folder = os.path.normpath(d)
            from .. import config
            config.save(s)
        self.sync_b.setEnabled(False)

        def work():
            n = 0
            if s.library_sync_folder:
                n += self.lib.sync_folder(s.library_sync_folder)
            if s.webdav_url:
                n += self.lib.sync_webdav(s.webdav_url, s.webdav_user, s.webdav_password)
            return n

        def done(n):
            self.sync_b.setEnabled(True)
            self.refresh_shelves()                  # tags / favourites from other PCs show up too
            if not quiet:
                _tell(self, f"Synced – {n} book{'s' if n != 1 else ''} updated from your other PCs." if n else
                      "Synced – everything is up to date.")

        def fail(e):
            self.sync_b.setEnabled(True)
            if not quiet:
                QMessageBox.warning(self, "Sync", e)
        run_in_thread(work, done, fail)

    def close_reader(self) -> bool:
        return self.reader.close_book()
