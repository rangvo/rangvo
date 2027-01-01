"""The page panel of "Edit text & pictures" (Phase 34).

Thumbnails of the open document's pages, beside the page being edited – or filling the window as the
"Organise pages" view of the SAME document. Every page change (move, delete, rotate, duplicate, blank page,
pages from a file or the scanner, replace) goes through the edit session, so it is one Undo step like any text
change, and Save writes everything at once.

Thumbnails are drawn a few at a time (the visible ones first) and kept by what the page shows, so moving pages
around or undoing never draws them again – only pages whose content changed are redrawn."""
from __future__ import annotations

import os
import time

import pymupdf as fitz
from PySide6.QtCore import QItemSelectionModel, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QLabel, QListView, QListWidget,
                               QListWidgetItem, QMenu, QMessageBox, QToolButton, QVBoxLayout, QWidget)

from . import theme

INSERT_FILTER = ("PDF, pictures, documents (*.pdf *.png *.jpg *.jpeg *.webp *.heic *.tif *.tiff *.bmp *.gif *.docx "
                 "*.doc *.odt *.rtf *.xlsx *.xls *.pptx *.ppt *.epub *.xps *.txt *.html *.htm *.svg);;All files (*)")
STRIP, GRID = "strip", "grid"
AT_ONCE = 80                                    # Phase 143: a PDF with more pages gets its list in small pieces
SIZES = (110, 150, 200, 260, 330)               # thumbnail heights in the Organise view (Ctrl + mouse wheel)


def paper_name(rect) -> str:
    """'A4 portrait · 210 × 297 mm' – for the page tooltip."""
    w, h = rect.width * 25.4 / 72, rect.height * 25.4 / 72
    lo, hi = sorted((w, h))
    name = ""
    for n, (a, b) in (("A3", (297, 420)), ("A4", (210, 297)), ("A5", (148, 210)), ("Letter", (215.9, 279.4)),
                      ("Legal", (215.9, 355.6)), ("Foolscap", (215.9, 342.9))):
        if abs(lo - a) < 3 and abs(hi - b) < 3:
            name = n + (" portrait" if h >= w else " landscape") + " · "
            break
    return f"{name}{w:.0f} × {h:.0f} mm"


FRAME_ROOM = 5                   # the room beside the chosen page's frame (theme.py: QListWidget#pageList::item, margin)


class PageList(QListWidget):
    """The thumbnails. Drops are handled here (not by Qt moving the items), so the document is always the one
    truth: pages dragged inside the list are moved in the document, files dropped from Explorer are inserted
    exactly where the blue line shows."""
    moved = Signal(list, int)            # page numbers, in front of page …
    copied = Signal(list, int)           # Phase 72: the same, with Ctrl or Alt held – copies of them go there
    files = Signal(list, int)            # file paths, in front of page …
    zoomed = Signal(int)                 # Ctrl + wheel: +1 bigger / -1 smaller

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("pageList")
        self.setViewMode(QListView.IconMode)
        self.setMovement(QListView.Static)           # (that also switches dragging off – on again below)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDropIndicatorShown(False)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setResizeMode(QListView.Adjust)
        self.setWordWrap(True)
        self.setSpacing(4)
        self.on_resize = None                        # (Phase 67: the panel keeps the pages centred)
        self.drag_rows: list[int] | None = None      # pages being dragged from this list
        self.empty_text = ""
        self.drop_at: int | None = None
        self._scroll = QTimer(self, interval=60)
        self._scroll.timeout.connect(self._auto_scroll)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.on_resize:
            self.on_resize()

    def balance(self, on: bool) -> None:
        """31 Dec 2026: with a scroll bar on the right the same room is left on the left, so the pages lie in the middle of the panel
        whether there is one or not."""
        bar = self.verticalScrollBar()
        w = bar.width() if on and bar.parentWidget() is not None and bar.parentWidget().isVisibleTo(self) else 0
        if self.viewportMargins().left() != w:
            self.setViewportMargins(w, 0, 0, 0)

    def frame_rect(self, i: int) -> QRect:
        """Where the frame of the chosen page is drawn for page `i`."""
        return self.visualItemRect(self.item(i)).adjusted(FRAME_ROOM, 0, -FRAME_ROOM, 0)

    # ---- dragging pages
    def startDrag(self, actions):
        self.drag_rows = sorted(self.row(i) for i in self.selectedItems())
        try:
            super().startDrag(Qt.MoveAction | Qt.CopyAction)    # (Ctrl / Alt held: a copy – Phase 72)
        finally:
            self.drag_rows = None
            self._end_drag()

    @staticmethod
    def _copying(e) -> bool:
        from PySide6.QtWidgets import QApplication
        mods = QApplication.keyboardModifiers()
        try:
            mods |= e.modifiers()
        except Exception:  # noqa: BLE001
            pass
        return bool(mods & (Qt.ControlModifier | Qt.AltModifier))

    def _kind(self, e) -> str:
        md = e.mimeData()
        if self.drag_rows is not None:
            return "pages"
        if md.hasUrls() and any(u.isLocalFile() for u in md.urls()):
            return "files"
        return ""

    def drop_index(self, pos: QPoint) -> int:
        """Where a drop at `pos` puts the pages: in front of this page number (count = at the end)."""
        n = self.count()
        if not n:
            return 0
        it = self.itemAt(pos)
        if it is None:                                 # between thumbnails: the nearest one decides
            best, it = None, None
            for r in range(n):
                c = self.visualItemRect(self.item(r)).center()
                d = (c.x() - pos.x()) ** 2 + (c.y() - pos.y()) ** 2
                if best is None or d < best:
                    best, it = d, self.item(r)
        r = self.row(it)
        rect = self.visualItemRect(it)
        after = pos.x() > rect.center().x() if self.flow() == QListView.LeftToRight else pos.y() > rect.center().y()
        return r + 1 if after else r

    def dragEnterEvent(self, e):
        if self._kind(e):
            e.setDropAction(Qt.MoveAction if self._kind(e) == "pages" and not self._copying(e) else Qt.CopyAction)
            e.accept()
            self._scroll.start()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if not self._kind(e):
            e.ignore()
            return
        e.setDropAction(Qt.MoveAction if self._kind(e) == "pages" and not self._copying(e) else Qt.CopyAction)
        e.accept()
        at = self.drop_index(e.position().toPoint())
        if at != self.drop_at:
            self.drop_at = at
            self.viewport().update()

    def dragLeaveEvent(self, e):
        self._end_drag()
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        kind = self._kind(e)
        at = self.drop_index(e.position().toPoint())
        rows = list(self.drag_rows or [])
        self._end_drag()
        if kind == "pages" and rows:
            copy = self._copying(e)
            e.setDropAction(Qt.IgnoreAction)               # Qt must not move the items itself
            e.accept()
            (self.copied if copy else self.moved).emit(rows, at)
        elif kind == "files":
            e.setDropAction(Qt.CopyAction)
            e.accept()
            self.files.emit([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()], at)
        else:
            e.ignore()

    def _end_drag(self):
        self._scroll.stop()
        if self.drop_at is not None:
            self.drop_at = None
            self.viewport().update()

    def _auto_scroll(self):
        """Dragging near the top / bottom edge scrolls (also in a long document)."""
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        bar = self.verticalScrollBar() if self.flow() == QListView.LeftToRight or not self.isWrapping() \
            else self.horizontalScrollBar()
        edge, h = 36, self.viewport().height()
        if 0 <= pos.x() <= self.viewport().width():
            if pos.y() < edge:
                bar.setValue(bar.value() - 24)
            elif pos.y() > h - edge:
                bar.setValue(bar.value() + 24)

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.count() and self.empty_text:
            p = QPainter(self.viewport())
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.viewport().rect().adjusted(16, 16, -16, -16), Qt.AlignCenter | Qt.TextWordWrap,
                       self.empty_text)
            p.end()
        if self.drop_at is None or not self.count():
            return
        n = self.count()
        last = self.drop_at >= n
        rect = self.visualItemRect(self.item(n - 1 if last else self.drop_at))
        p = QPainter(self.viewport())
        p.setPen(QPen(QColor(theme.MARK), 4))
        if self.flow() == QListView.LeftToRight:
            x = rect.right() + 3 if last else rect.left() - 3
            p.drawLine(x, rect.top() + 4, x, rect.bottom() - 4)
        else:
            y = rect.bottom() + 3 if last else rect.top() - 3
            p.drawLine(rect.left() + 6, y, rect.right() - 6, y)
        p.end()

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.zoomed.emit(1 if e.angleDelta().y() > 0 else -1)
            e.accept()
            return
        super().wheelEvent(e)


class PagePanel(QWidget):
    """Thumbnails + page commands for an EditTool (`tool`): it uses tool.session, tool.view and tool.page_change."""

    def __init__(self, tool):
        super().__init__()
        self.t = tool
        self.mode = STRIP
        self.grid_h = SIZES[1]
        self.list = PageList()
        self.list.moved.connect(self.move_to)
        self.list.copied.connect(self.copy_to)
        self.list.files.connect(self._dropped_files)
        self.list.empty_text = "The pages appear here"
        self.list.zoomed.connect(self._zoom)
        self.list.on_resize = self._sizes
        self.list.itemClicked.connect(self._clicked)
        self.list.itemDoubleClicked.connect(self._double_clicked)
        self.list.currentRowChanged.connect(self._current_changed)
        self.list.itemSelectionChanged.connect(self._enable)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self._cache: dict[bytes, tuple[int, QIcon]] = {}     # page key -> (drawn height, thumbnail)
        self._keys: list[bytes] = []
        self._doc_id = None
        self._syncing = False
        self._draw = QTimer(self, interval=0)
        self._draw.timeout.connect(self._draw_some)
        self._todo: list[int] = []                          # Phase 143: pages whose item is still to be made
        self._labels = False
        self._rest = QTimer(self, interval=0)
        self._rest.timeout.connect(self._rows_later)
        self._later = QTimer(self, singleShot=True, interval=40)
        self._later.timeout.connect(self.refresh)
        self.list.verticalScrollBar().valueChanged.connect(lambda _v: self._draw.start())

        self.title = QLabel("<b>Pages</b>")
        self.count_l = QLabel("", objectName="hint")

        def tb(icon, tip, fn, text=""):
            b = QToolButton(objectName="tight")          # (Phase 67: a narrow panel – small padding)
            b.setIcon(theme.icon(icon))
            b.setToolTip(tip)
            b.setText(text)
            b.setAutoRaise(True)
            if fn:
                b.clicked.connect(fn)
            return b
        self.insert_b = tb("file-plus-outline", "Insert pages – after the selected page", None, "Insert")
        self.insert_b.setPopupMode(QToolButton.InstantPopup)
        m = QMenu(self)
        m.addAction(theme.icon("file-plus-outline"), "Pages from a file… (PDF, pictures, Word…)",
                    lambda: self.insert_files())
        m.addAction(theme.icon("scanner"), "Pages from the scanner…", lambda: self.t.scan_into())
        m.addAction(theme.icon("file-outline"), "Blank page", self.blank)
        m.addSeparator()
        m.addAction(theme.icon("file-replace-outline"), "Replace the selected pages with a file…", self.replace_file)
        m.addAction(theme.icon("scanner"), "Replace the selected pages with a scan…",
                    lambda: self.t.scan_into(replace=True))
        self.insert_b.setMenu(m)
        self.left_b = tb("rotate-left", "Rotate the selected pages left (Ctrl+[)", lambda: self.rotate(-90))
        self.right_b = tb("rotate-right", "Rotate the selected pages right (Ctrl+])", lambda: self.rotate(90))
        self.delete_b = tb("delete-outline", "Delete the selected pages (Del)", self.delete, "Delete")
        self.dup_b = tb("content-duplicate", "Duplicate the selected pages (Ctrl+D)", self.duplicate, "Duplicate")
        self.extract_b = tb("file-export-outline", "Save the selected pages as a new PDF", self.extract, "Extract…")
        self.grid_b = tb("view-grid-outline", "Organise pages (Esc: back)",
                         lambda: self.t.set_organise(self.mode == STRIP), "")
        self.grid_b.setCheckable(True)
        self.more_b = tb("dots-horizontal", "More", None)
        self.more_b.setPopupMode(QToolButton.InstantPopup)
        self.more_b.setMenu(QMenu(self))
        self.more_b.menu().aboutToShow.connect(lambda: self._fill_menu(self.more_b.menu(), more=True))
        self.buttons = [self.insert_b, self.left_b, self.right_b, self.delete_b, self.dup_b, self.extract_b,
                        self.more_b, self.grid_b]
        from . import ready                                  # (Phase 88: dimmed until a PDF is open)
        for b in self.buttons:
            ready.needs(b, lambda: self.list.count() > 0, "Open a PDF first")
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(1)
        for b in self.buttons[:-1]:
            bar.addWidget(b)
        bar.addStretch()
        bar.addWidget(self.grid_b)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.title)
        head.addWidget(self.count_l)
        head.addStretch()
        self.hint = QLabel("Drag pages to move them – or drop files here to insert them. Double-click a page to "
                           "edit it. Ctrl + mouse wheel: bigger / smaller.", objectName="hint", wordWrap=True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addLayout(head)
        lay.addLayout(bar)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.hint)
        self.hint.hide()                    # (Phase 63: moved to Settings → Help & tips; kept for older callers)
        for keys, fn in ((QKeySequence.Delete, self.delete), ("Return", self._enter),
                         ("Escape", lambda: self.mode == GRID and self.t.set_organise(False))):
            QShortcut(QKeySequence(keys), self.list, activated=fn, context=Qt.WidgetShortcut)
        from .. import app_keys as ak                 # (Phase 63: changeable in Settings → Help & tips)
        for action, fn in (("pages.duplicate", self.duplicate), ("pages.rotate_left", lambda: self.rotate(-90)),
                           ("pages.rotate_right", lambda: self.rotate(90)), ("pages.move_up", lambda: self.step(-1)),
                           ("pages.move_down", lambda: self.step(1))):
            ak.bind(self.list, getattr(self.t, "s", None), action, fn, Qt.WidgetShortcut)
        self.set_mode(STRIP)

    # ------------------------------------------------------------------ layout
    def set_mode(self, mode: str):
        self.mode = mode
        lst = self.list
        grid = mode == GRID
        lst.setFlow(QListView.LeftToRight if grid else QListView.TopToBottom)
        lst.setWrapping(grid)
        lst.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded if grid else Qt.ScrollBarAlwaysOff)
        self._sizes()
        for b in (self.insert_b, self.left_b, self.right_b, self.delete_b, self.dup_b, self.extract_b):
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if grid else Qt.ToolButtonIconOnly)
        self.left_b.setText("Rotate left" if grid else "")
        self.right_b.setText("Rotate right" if grid else "")
        self.dup_b.setVisible(grid)                      # (the narrow panel has them in the ⋯ menu)
        self.extract_b.setVisible(grid)
        self.more_b.setVisible(not grid)
        self.grid_b.setChecked(grid)
        self.grid_b.setText("Back to editing" if grid else "")
        self.grid_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if grid else Qt.ToolButtonIconOnly)
        self.grid_b.setIcon(theme.icon("file-document-edit-outline" if grid else "view-grid-outline"))
        self.title.setVisible(not grid)              # (the tool's own heading says "Organise pages")
        self.hint.setVisible(False)          # (Phase 63: see Help & tips)
        self.setMinimumWidth(0 if grid else 165)
        self.setMaximumWidth(16777215 if grid else 260)
        self._draw.start()
        cur = lst.currentItem()
        if cur:
            QTimer.singleShot(0, lambda: lst.scrollToItem(cur))

    def _thumb_h(self) -> int:
        return self.grid_h if self.mode == GRID else 118

    def _sizes(self):
        h = self._thumb_h()
        w = int(h * 0.78)
        self.list.setIconSize(QSize(w, h))
        cell = w + 30
        strip = self.mode != GRID
        self.list.balance(strip)
        if self.list.spacing() != (0 if strip else 4):
            self.list.setSpacing(0 if strip else 4)
        if strip:                                    # one column, exactly as wide as the list: as much room left as right
            cell = self.list.viewport().width()
        if self.list.gridSize() != QSize(cell, h + 46):
            self.list.setGridSize(QSize(cell, h + 46))
        hint = QSize(cell, h + 40) if strip else QSize()
        for i in range(self.list.count()):              # (an item as wide as its cell: the picture centred in it)
            self.list.item(i).setSizeHint(hint)

    def _zoom(self, d: int):
        if self.mode != GRID:
            return
        i = min(range(len(SIZES)), key=lambda k: abs(SIZES[k] - self.grid_h))
        self.grid_h = SIZES[max(0, min(len(SIZES) - 1, i + d))]
        self._sizes()
        self._draw.start()

    # ------------------------------------------------------------------ keeping in step with the document
    @property
    def doc(self):
        s = self.t.session
        return s.doc if s else None

    def schedule(self):
        """Something may have changed – look again shortly (several changes in a row = one look)."""
        self._later.start()

    def refresh(self, select: list[int] | None = None):
        """Make the list match the document: one item per page, redrawing only pages that changed."""
        self._later.stop()
        s, lst = self.t.session, self.list
        self._syncing = True
        try:
            if s is None:
                lst.clear()
                self._keys, self._todo = [], []
                self._cache.clear()
                self._doc_id = None
                self.count_l.setText("")
                self._enable()
                return
            if self._doc_id != id(s):                    # another document: forget the old thumbnails
                self._cache.clear()
                self._doc_id = id(s)
            doc = s.doc
            n = doc.page_count
            while lst.count() > n:
                lst.takeItem(lst.count() - 1)
            while lst.count() < n:
                it = QListWidgetItem()
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
                it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
                if self.mode != GRID:
                    it.setSizeHint(QSize(lst.gridSize().width(), lst.gridSize().height() - 6))
                lst.addItem(it)
            self._labels = bool(doc.get_page_labels()) if doc.is_pdf else False
            self._keys = [b""] * n
            if n <= AT_ONCE:
                self._todo = []
                for i in range(n):
                    self._row(i)
                self._tidy_cache()
            else:                                        # Phase 143: a long PDF – the pages you see now, the rest in small
                near = max(0, min(n, self.t.view.pno) - AT_ONCE // 4)          # pieces (800 pages held the window 0.2–0.4 s)
                first = list(range(near, min(n, near + AT_ONCE // 2)))
                for i in first:
                    self._row(i)
                known = set(first)
                self._todo = [i for i in range(n - 1, -1, -1) if i not in known]
                self._rest.start()
            self.count_l.setText(f"{n} page{'s' if n != 1 else ''}")
            if select is not None:
                lst.clearSelection()
                for r in select:
                    if 0 <= r < n:
                        lst.item(r).setSelected(True)
                if select and 0 <= select[0] < n:
                    lst.setCurrentRow(select[0], QItemSelectionModel.NoUpdate)
                    lst.scrollToItem(lst.item(select[0]))
            elif self.mode == STRIP:                     # (in Organise the selection is the user's own)
                self._show_current(self.t.view.pno)
        finally:
            self._syncing = False
        self._enable()
        self._draw.start()

    def _row(self, i: int) -> None:
        """One page's item: its number, what it says under the pointer, its thumbnail if that is drawn already."""
        s, it = self.t.session, self.list.item(i)
        doc, n = s.doc, len(self._keys)
        key = self._keys[i] = s.page_key(i)
        page = doc[i]
        text = str(i + 1)
        if self._labels:
            lab = page.get_label()
            if lab and lab != text:
                text += f" · {lab}"
        if it.text() != text:
            it.setText(text)
        rot = f" · turned {page.rotation}°" if page.rotation else ""
        it.setToolTip(f"Page {i + 1} of {n} · {paper_name(page.rect)}{rot}")
        got = self._cache.get(key)
        it.setIcon(got[1] if got else self._placeholder(page.rect))
        it.setData(Qt.UserRole, key)

    def _rows_later(self) -> None:
        """The rest of a long PDF's items, a few milliseconds at a time."""
        s = self.t.session
        if s is None or self._doc_id != id(s) or s.doc.page_count != len(self._keys) or self.list.count() != len(self._keys):
            self._todo = []                              # (another file, or pages came or went: refresh() comes)
        end = time.perf_counter() + 0.008
        was, self._syncing = self._syncing, True
        try:
            while self._todo and time.perf_counter() < end:
                i = self._todo.pop()
                if not self._keys[i]:
                    self._row(i)
        finally:
            self._syncing = was
        if not self._todo:
            self._rest.stop()
            self._tidy_cache()
            self._draw.start()

    def _tidy_cache(self) -> None:
        if len(self._cache) > 3 * len(self._keys) + 200:      # forget thumbnails of pages that no longer exist
            keep = set(self._keys)
            self._cache = {k: v for k, v in self._cache.items() if k in keep}

    def _placeholder(self, rect) -> QIcon:
        h = self._thumb_h()
        w = max(8, int(h * rect.width / max(1.0, rect.height)))
        if w > h * 1.3:
            w, h = int(h * 1.3), int(h * 1.3 * rect.height / max(1.0, rect.width))
        pm = QPixmap(w, h)
        pm.fill(QColor(235, 235, 235))
        return QIcon(pm)

    def _visible_rows(self) -> tuple[list[int], set[int]]:
        """All rows, those on the screen first – and which are on the screen."""
        lst, n = self.list, self.list.count()
        vp = lst.viewport().rect()
        first = lst.indexAt(vp.topLeft() + QPoint(8, 8)).row()
        last = lst.indexAt(vp.bottomRight() - QPoint(8, 8)).row()
        first = 0 if first < 0 else first
        last = n - 1 if last < 0 else last
        rows = list(range(max(0, first - 2), min(n, last + 3)))
        seen = set(rows)
        return rows + [r for r in range(n) if r not in seen], seen

    def showEvent(self, e):
        super().showEvent(e)
        self._draw.start()

    def _draw_some(self):
        """Draw up to six thumbnails, visible ones first; the timer calls again until all are drawn (only while
        the panel is on screen)."""
        s = self.t.session
        if s is None or not self._keys or not self.isVisible():
            self._draw.stop()
            return
        need = int(self._thumb_h() * max(1.0, self.devicePixelRatioF()))
        done = 0
        rows, shown = self._visible_rows()
        for r in rows:
            if r >= len(self._keys) or r >= s.doc.page_count:
                continue
            if not self._keys[r]:                          # (Phase 143: this page's turn hasn't come yet)
                if self._todo and r not in shown:
                    continue
                self._row(r)
            key = self._keys[r]
            got = self._cache.get(key)
            if got and got[0] >= need:
                if self.list.item(r).data(Qt.UserRole + 1) is not got[1]:
                    self.list.item(r).setIcon(got[1])
                    self.list.item(r).setData(Qt.UserRole + 1, got[1])
                continue
            try:
                icon = self._render(s.doc[r], need)
            except Exception:  # noqa: BLE001 – a damaged page keeps its grey placeholder
                icon = self._placeholder(s.doc[r].rect)
            self._cache[key] = (need, icon)
            self.list.item(r).setIcon(icon)
            self.list.item(r).setData(Qt.UserRole + 1, icon)
            done += 1
            if done >= 6:
                return
        self._draw.stop()

    @staticmethod
    def _render(page, height: int) -> QIcon:
        r = page.rect
        zoom = height / max(r.height, r.width * 0.78, 1)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(img)
        p = QPainter(pm)
        p.setPen(QColor(150, 150, 150))
        p.drawRect(QRect(0, 0, pm.width() - 1, pm.height() - 1))
        p.end()
        icon = QIcon(pm)
        icon.addPixmap(pm, QIcon.Selected)          # (no blue tint over a selected page – the frame shows it)
        return icon

    def _show_current(self, pno: int):
        """The page in the editor is the current thumbnail (a multi-page selection that holds it is kept)."""
        lst = self.list
        if not 0 <= pno < lst.count():
            return
        self._syncing = True
        try:
            it = lst.item(pno)
            lst.setCurrentRow(pno, QItemSelectionModel.NoUpdate if it.isSelected() else
                              QItemSelectionModel.ClearAndSelect)
            if self.mode == STRIP:
                lst.scrollToItem(it)
        finally:
            self._syncing = False

    def page_shown(self, pno: int):
        if not self._syncing and self.mode == STRIP:
            self._show_current(pno)

    def _clicked(self, it):
        if self.mode == STRIP and not self._syncing:
            self.t.view.go(self.list.row(it))

    def _current_changed(self, row: int):
        if self.mode == STRIP and not self._syncing and row >= 0 and self.t.view.pno != row:
            self.t.view.go(row)

    def _double_clicked(self, it):
        if self.mode == GRID:
            self.t.set_organise(False, page=self.list.row(it))

    def _enter(self):
        rows = self.selected()
        if self.mode == GRID and rows:
            self.t.set_organise(False, page=rows[0])

    def _enable(self):
        on = self.t.session is not None
        sel = bool(self.list.selectedItems()) or self.list.currentRow() >= 0
        self.insert_b.setEnabled(on)
        self.grid_b.setEnabled(on or self.mode == GRID)
        for b in (self.left_b, self.right_b, self.delete_b, self.dup_b, self.extract_b):
            b.setEnabled(on and sel)
        self.more_b.setEnabled(on)

    # ------------------------------------------------------------------ the page commands
    def selected(self) -> list[int]:
        rows = sorted(self.list.row(i) for i in self.list.selectedItems())
        if not rows and self.t.session:
            rows = [self.t.view.pno] if 0 <= self.t.view.pno < self.t.session.doc.page_count else []
        return rows

    def insert_at(self) -> int:
        """New pages go after the last selected page (or the page being edited); at the end when there is none."""
        rows = self.selected()
        return rows[-1] + 1 if rows else (self.t.session.doc.page_count if self.t.session else 0)

    @staticmethod
    def _words(n: int) -> str:
        return f"{n} page{'s' if n != 1 else ''}"

    def move_to(self, rows: list[int], before: int):
        s = self.t.session
        if not s or not rows:
            return
        pick = set(rows)
        self.t.page_change(f"Moved {self._words(len(rows))}", lambda: s.move_pages(rows, before),
                           lambda order: [i for i, o in enumerate(order) if o in pick])

    def copy_to(self, rows: list[int], before: int):
        """Phase 72: pages dragged with Ctrl or Alt held – copies of them in front of page `before`."""
        s = self.t.session
        if not s or not rows:
            return
        self.t.page_change(f"Copied {self._words(len(rows))}", lambda: s.duplicate_pages(rows, before), _new_pages)

    def step(self, d: int):
        """Alt+↑ / Alt+↓: the selected pages one place earlier / later."""
        rows = self.selected()
        if not rows or not self.t.session:
            return
        n = self.t.session.doc.page_count
        if d < 0 and rows[0] > 0:
            self.move_to(rows, rows[0] - 1)
        elif d > 0 and rows[-1] < n - 1:
            self.move_to(rows, rows[-1] + 2)

    def rotate(self, angle: int):
        s, rows = self.t.session, self.selected()
        if not s or not rows:
            return
        self.t.page_change(f"Turned {self._words(len(rows))}", lambda: s.rotate_pages(rows, angle),
                           lambda _o: rows)

    def delete(self):
        s, rows = self.t.session, self.selected()
        if not s or not rows:
            return
        if len(rows) >= s.doc.page_count:
            QMessageBox.information(self, "Pages", "A PDF needs at least one page – keep one, or add a page first.")
            return
        first = rows[0]
        self.t.page_change(f"Deleted {self._words(len(rows))} (Ctrl+Z brings them back)",
                           lambda: s.delete_pages(rows), lambda order: [min(first, len(order) - 1)])

    def duplicate(self):
        s, rows = self.t.session, self.selected()
        if not s or not rows:
            return
        self.t.page_change(f"Duplicated {self._words(len(rows))}", lambda: s.duplicate_pages(rows), _new_pages)

    def blank(self):
        s = self.t.session
        if not s:
            return
        at = self.insert_at()
        self.t.page_change(f"Added a blank page as page {at + 1}", lambda: s.blank_page(at), _new_pages)

    def insert_files(self, paths: list[str] | None = None, at: int | None = None, replace: list[int] | None = None):
        """Insert pages from files (PDF, pictures, Word, Excel, PowerPoint, EPUB… – converted first) in front of
        page `at`; with `replace`, those pages are swapped for them (one Undo step)."""
        s = self.t.session
        if not s:
            return
        if paths is None:
            paths, _ = QFileDialog.getOpenFileNames(self, "Replace the selected pages with" if replace else
                                                    "Insert pages from", os.path.dirname(s.path), INSERT_FILTER)
        paths = [p for p in paths or [] if os.path.isfile(p)]
        if not paths:
            return
        at = self.insert_at() if at is None else at
        self.t.insert_files(paths, at, replace or [])

    def _dropped_files(self, paths: list[str], at: int):
        """Files dropped on the pages: inserted there – or, with no document open yet, the first one is opened."""
        if self.t.session is None:
            if paths:
                self.t.open_path(paths[0])
        else:
            self.insert_files(paths, at)

    def replace_file(self):
        rows = self.selected()
        if rows:
            self.insert_files(at=rows[0], replace=rows)

    def extract(self):
        s, rows = self.t.session, self.selected()
        if not s or not rows:
            return
        from .pdf_page import PDF_FILTER
        from .. import pdf_tools as pt
        base = pt.out_path(s.path, f"_pages_{_ranges(rows)}", ".pdf")
        out, _ = QFileDialog.getSaveFileName(self, f"Save {self._words(len(rows))} as", base, PDF_FILTER)
        if not out:
            return
        if os.path.abspath(out) == os.path.abspath(s.path):
            QMessageBox.information(self, "Extract", "Choose another name – this would replace the document you are "
                                                     "editing.")
            return
        try:
            s.extract(rows, out)
        except Exception as e:  # noqa: BLE001
            self.t.result.fail(f"Couldn't save the pages: {e}")
            return
        self.t.result.done(f"Saved {self._words(len(rows))} ({_ranges(rows, ', ')}) as {os.path.basename(out)}",
                           [out])

    def _context_menu(self, pos):
        if not self.t.session:
            return
        it = self.list.itemAt(pos)
        if it is not None and not it.isSelected():
            self.list.clearSelection()
            it.setSelected(True)
        m = QMenu(self)
        self._fill_menu(m)
        m.exec(self.list.viewport().mapToGlobal(pos))

    def _fill_menu(self, m: QMenu, more: bool = False):
        """The right-click menu – and the ⋯ menu of the narrow panel (`more`: without what its buttons do)."""
        m.clear()
        if not self.t.session:
            return
        rows = self.selected()
        n = self.t.session.doc.page_count
        if rows and more:
            m.addAction(theme.icon("content-duplicate"), "Duplicate\tCtrl+D", self.duplicate)
            m.addAction(theme.icon("file-export-outline"), f"Save {self._words(len(rows))} as a new PDF…",
                        self.extract)
            m.addSeparator()
            a = m.addAction(theme.icon("arrow-up"), "Move to the start", lambda: self.move_to(rows, 0))
            a.setEnabled(rows != list(range(len(rows))))
            a = m.addAction(theme.icon("arrow-down"), "Move to the end", lambda: self.move_to(rows, n))
            a.setEnabled(rows != list(range(n - len(rows), n)))
            m.addSeparator()
            self.t._crop_entries(m, rows)
            m.addSeparator()
            m.addAction("Select all pages\tCtrl+A", self.list.selectAll)
            return
        if rows:
            m.addAction(theme.icon("rotate-left"), "Rotate left\tCtrl+[", lambda: self.rotate(-90))
            m.addAction(theme.icon("rotate-right"), "Rotate right\tCtrl+]", lambda: self.rotate(90))
            self.t._crop_entries(m, rows)
            m.addAction(theme.icon("content-duplicate"), "Duplicate\tCtrl+D", self.duplicate)
            m.addAction(theme.icon("delete-outline"), "Delete\tDel", self.delete)
            m.addSeparator()
            a = m.addAction(theme.icon("arrow-up"), "Move to the start", lambda: self.move_to(rows, 0))
            a.setEnabled(rows != list(range(len(rows))))
            a = m.addAction(theme.icon("arrow-down"), "Move to the end", lambda: self.move_to(rows, n))
            a.setEnabled(rows != list(range(n - len(rows), n)))
            m.addSeparator()
        m.addAction(theme.icon("file-outline"), "Insert a blank page after", self.blank)
        m.addAction(theme.icon("file-plus-outline"), "Insert pages from a file…", lambda: self.insert_files())
        m.addAction(theme.icon("scanner"), "Insert pages from the scanner…", lambda: self.t.scan_into())
        if rows:
            m.addAction(theme.icon("file-replace-outline"), "Replace with a file…", self.replace_file)
            m.addAction(theme.icon("scanner"), "Replace with a scan…", lambda: self.t.scan_into(replace=True))
            m.addSeparator()
            m.addAction(theme.icon("file-export-outline"), f"Save {self._words(len(rows))} as a new PDF…",
                        self.extract)
        m.addSeparator()
        m.addAction("Select all\tCtrl+A", self.list.selectAll)


def _new_pages(order: list[int]) -> list[int]:
    return [i for i, o in enumerate(order) if o < 0]


def _ranges(rows: list[int], sep: str = "_") -> str:
    """[0, 1, 2, 4] -> '1-3_5' (page numbers for a file name or a message)."""
    out, start = [], None
    rows = sorted(rows)
    for i, r in enumerate(rows):
        if start is None:
            start = r
        if i + 1 == len(rows) or rows[i + 1] != r + 1:
            out.append(f"{start + 1}" if start == r else f"{start + 1}-{r + 1}")
            start = None
    return sep.join(out)

