"""Downloads list: sidebar filters, search, table with progress bars, context menu.

Phase 51: a "From" column – the website each download came from (`udp.sources.origin`: YouTube, Internet Archive,
example.com, Magnet link …) with a coloured letter badge, a site filter, search by site, "Open the page" in the menu;
torrents with several files ask which ones to download (`torrent_files_dialog`), and "Choose files…" changes it any
time.

Phase 142: a small picture, website, length and quality in each video's row; its arrow opens the details; a playlist is one
row that opens to its videos (gui/download_rows.py). Five columns are shown: From stands under the name, Speed and ETA under
the status (the model still answers for all eight)."""
from __future__ import annotations

import datetime as dt
import html
import logging
import os
import time

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QInputDialog,
                               QLineEdit, QMenu, QMessageBox,
                               QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableView,
                               QVBoxLayout, QWidget)

from .. import explain, sources, system
from ..manager import DownloadManager
from ..models import DownloadItem, Status
from ..utils import CATEGORY_NAMES, filename_from_url, human_eta, human_size, human_speed, sanitize_filename, tidy_title
from .download_button import SAVED_MS, TICK_MS, TURN_MS, draw, state_of
from .download_rows import (ARROW_ROLE, DETAILS_H, LEVEL_ROLE, ROW_H, SMALL_PT, DetailsBox, DetailsRow, NameCell, Pictures,
                            PlaylistRow, eta_words, is_video)
from .empty_note import EmptyNote
from .row_hover import RowHover
from . import motion, theme
from .bridge import run_in_thread
from .files import show_in_folder

log = logging.getLogger(__name__)

COLUMNS = ["Name", "From", "Size", "Progress", "Speed", "ETA", "Status", "Added"]
C_NAME, C_FROM, C_SIZE, C_PROG, C_SPEED, C_ETA, C_STATUS, C_ADDED = range(8)
OFF = (C_FROM, C_SPEED, C_ETA)             # Phase 142: said in a second line instead of a column of their own
_BADGES: dict[str, QIcon] = {}


def site_badge(name: str, site: str) -> QIcon:
    """A round badge with the site's first letter in its own steady colour (drawn here – nothing is fetched)."""
    key = f"{site}|{name}"
    if key not in _BADGES:
        pm = QPixmap(36, 36)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(sources.badge_color(site)))
        p.drawEllipse(1, 1, 34, 34)
        p.setPen(QColor("#ffffff"))
        f = p.font()
        f.setPixelSize(19)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRect(0, 0, 36, 36), Qt.AlignCenter, sources.badge_letter(name))
        p.end()
        _BADGES[key] = QIcon(pm)
    return _BADGES[key]


def from_icon(it: DownloadItem) -> QIcon:
    o = sources.origin(it)
    if not o.site:
        return theme.icon({"Magnet link": "magnet", "Torrent file": "file-download-outline"}.get(o.name, "laptop"), theme.MUTED)
    return site_badge(o.name, o.site)


def from_text(o: "sources.Origin") -> str:
    return o.name                     # (sent from your phone / found with Find Files: in the tooltip)

FILTERS = [
    ("all", "All", "format-list-bulleted"),
    ("active", "Downloading", "download"),
    ("queued", "Queued", "timer-sand"),
    ("paused", "Paused", "pause-circle-outline"),
    ("completed", "Completed", "check-circle-outline"),
    ("failed", "Failed", "alert-circle-outline"),
]
CAT_ICONS = {"Video": "movie-open-outline", "Music": "music-note", "Compressed": "zip-box-outline",
             "eBooks": "book-open-page-variant-outline", "Torrents": "magnet",
             "Programs": "application-outline", "Documents": "file-document-outline",
             "Images": "image-outline", "Other": "file-outline"}


_EXISTS: dict[str, tuple[float, bool]] = {}


def file_exists(path: str) -> bool:
    """os.path.exists, remembered for 2 s (the list repaints often)."""
    import time
    now = time.monotonic()
    hit = _EXISTS.get(path)
    if hit and now - hit[0] < 2:
        return hit[1]
    ok = bool(path) and os.path.exists(path)
    _EXISTS[path] = (now, ok)
    if len(_EXISTS) > 5000:
        _EXISTS.clear()
    return ok


def shown_name(it: DownloadItem, tidy: bool = True) -> str:
    """Phase 139: the name in the list – without the counts a site put before it ("36K views · 12K reactions ｜ …").
    Only what is shown: the file keeps its name (it is in the tooltip)."""
    name = it.filename or it.media_title or filename_from_url(it.url) or it.url
    if not tidy or not (it.filename or it.media_title) or not any(x in name for x in ("|", "｜", "#")):
        return name
    stem, ext = os.path.splitext(name) if it.filename else (name, "")
    return tidy_title(stem.replace("｜", "|")).strip() + ext


def status_text(item: DownloadItem) -> str:
    st = item.status
    if item.kind == "playlist":                       # Phase 142
        return f"{item.bad} of {len(item.kids)} failed" if st == Status.FAILED.value else Status(st).label
    if st == Status.COMPLETED.value and item.kind != "gallery" and item.filename and not file_exists(item.path):
        return "File deleted"
    if st == Status.PROCESSING.value:
        return "Processing…"
    if st == Status.FAILED.value:                     # Phase 83: why, in a few words ("Failed – Disk full")
        h = explain.explain(item.error, kind=item.kind) if item.error else None
        return f"Failed – {h.title}" if h else "Failed"
    if st == Status.COMPLETED.value and item.error:
        return "Completed ⚠"
    if st == Status.PAUSED.value and item.waiting_link:          # (Phase 134)
        return "Your turn – pass the check in the browser" if item.needs_person else "Waiting for the new link"
    if st == Status.QUEUED.value and item.retry_at:
        left = item.retry_at - time.time()
        return f"Trying again in {round(left / 60)} min" if left > 90 else "Trying again in a moment"
    if st == Status.DOWNLOADING.value and item.note:
        return item.note
    if st == Status.DOWNLOADING.value and not item.size and item.downloaded == 0:
        return "Connecting…"
    return Status(st).label


def size_text(it: DownloadItem) -> str:
    """Phase 141: "298 of 480 MB" – the unit once ("298.00 MB / 480.00 MB" was cut off at 1366 px)."""
    if it.status == Status.COMPLETED.value or not it.size:
        return human_size(it.size) if it.status == Status.COMPLETED.value else \
            human_size(it.downloaded) if it.downloaded else ""
    whole = human_size(it.size)
    num, _, unit = whole.partition(" ")
    step = {"B": 0, "KB": 1, "MB": 2, "GB": 3, "TB": 4}.get(unit)
    if step is None:
        return f"{human_size(it.downloaded)} / {whole}"
    size = float(num)
    have = it.downloaded / 1024 ** step
    places = 0 if size >= 100 or unit == "B" else 1 if size >= 10 else 2
    return f"{have:.{places}f} of {size:.{places}f} {unit}"


def second_line(model, it: DownloadItem) -> str:
    """Phase 142: what stands small under the status – speed and time left; of a playlist also what failed."""
    parts = []
    if it.status == Status.DOWNLOADING.value:
        parts = [human_speed(model.speed(it)), eta_words(model.eta(it))]
    if it.kind == "playlist" and it.bad and it.status != Status.FAILED.value:
        parts.append(f"{it.bad} failed")
    return "  ·  ".join(p for p in parts if p)


def _error_text(it: DownloadItem) -> str:
    """Phase 83: the plain words, with the original message under them (for Properties)."""
    if not it.error:
        return "—"
    h = explain.explain(it.error, kind=it.kind)
    return f"{h.title} – {h.text}\n\nDetails: {it.error}" if h else it.error


class DownloadsModel(QAbstractTableModel):
    def __init__(self, manager: DownloadManager):
        super().__init__()
        self.m = manager
        self.rows: list[DownloadItem] = []
        self.levels: list[int] = []              # Phase 142: 1 = a video under its playlist
        self.opened: set[str] = set()            # … rows whose arrow is down (ids)
        self.lists: dict[str, PlaylistRow] = {}
        self.filter_key = "all"
        self.category = ""
        self.queue: str | None = None            # None = every queue, "" = the main queue
        self.search = ""
        self.site: str | None = None             # Phase 51: None = every site; else an Origin name
        s = getattr(manager.settings, "downloads_sort", None)      # Phase 139: [column, largest / newest first]
        self.sort = (int(s[0]), bool(s[1])) if isinstance(s, (list, tuple)) and len(s) == 2 and \
            s[0] in range(len(COLUMNS)) and s[0] not in OFF else (C_ADDED, True)

    # ---------------------------------------------------------------- data
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return COLUMNS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        it = self.rows[index.row()]
        c = index.column()
        if role == Qt.UserRole:
            return it
        if role == LEVEL_ROLE:
            return self.levels[index.row()]
        if it.kind == "details":
            return None
        if role == ARROW_ROLE:
            return "" if not (it.kind == "playlist" or is_video(it)) else "down" if self.is_open(index.row()) else "right"
        if role == Qt.DisplayRole:
            if c == C_NAME:
                return shown_name(it, getattr(self.m.settings, "tidy_names", True))
            if c == C_FROM:
                return from_text(sources.origin(it))
            if c == C_SIZE:
                return size_text(it)
            if c == C_PROG:
                return it.progress
            if c == C_SPEED:
                return human_speed(self.speed(it))
            if c == C_ETA:
                return human_eta(self.eta(it))
            if c == C_STATUS:
                return status_text(it)
            if c == C_ADDED:
                return dt.datetime.fromtimestamp(it.created_at).strftime("%d %b %H:%M")
        if role == Qt.ToolTipRole and c == C_FROM:
            o = sources.origin(it)
            tip = f"From: {o.name}" + (f"\nPage: {o.url}" if o.url else "")
            if o.via:
                tip += f"\nFile served by: {o.via}"
            if o.how == "phone":
                tip += "\nSent from your phone"
            elif o.how == "finder":
                tip += "\nFound with Find Files"
            if it.kind == "torrent" and it.torrent_files:
                n = sum(1 for f in it.torrent_files if not f.get("pad"))
                want = sum(1 for w, f in zip(it.file_wanted or [], it.torrent_files) if w and not f.get("pad"))
                tip += f"\nTorrent: {want or n} of {n} files"
            return tip
        if role == Qt.ToolTipRole and it.kind == "playlist":
            return f"{it.filename}\n{it.url}\nFolder: {it.save_dir}\n{it.count_text} finished"
        if role == Qt.ToolTipRole:
            tip = f"{it.filename or it.url}\n{it.page_url or it.url}"
            if it.page_url and it.page_url != it.url:
                tip += f"\n→ {it.url}"
            if it.note:
                tip += f"\n{it.note}"
            if it.save_dir:
                tip += f"\nFolder: {it.save_dir}"
            if it.error:
                h = explain.explain(it.error, kind=it.kind)
                tip += (f"\n\n⚠ {h.title}\n{h.text}\nDouble-click for the buttons that help." if h else
                        f"\n\n⚠ {it.error}")
            return tip
        if role == Qt.ForegroundRole and c == C_STATUS:
            color = theme.MUTED if row_problem(it) == "deleted" else \
                theme.WARN if (it.status == "completed" and it.error) else \
                theme.STATUS_COLORS.get(it.status, theme.TEXT)       # (Phase 99: "File deleted" in grey)
            return QBrush(QColor(color))
        if role == Qt.DecorationRole and c == C_NAME:
            return theme.icon(CAT_ICONS.get(it.category, "file-outline"), theme.MUTED)
        if role == Qt.DecorationRole and c == C_FROM:
            return from_icon(it)
        if role == Qt.TextAlignmentRole and c in (C_SIZE, C_SPEED, C_ETA):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def flags(self, index):
        it = self.rows[index.row()] if index.isValid() and index.row() < len(self.rows) else None
        return Qt.NoItemFlags if it is not None and it.kind == "details" else super().flags(index)

    def speed(self, it) -> float:
        return sum(self.m.speed_of(k.id) or 0 for k in it.kids) if it.kind == "playlist" else self.m.speed_of(it.id)

    def eta(self, it) -> float | None:
        if it.kind != "playlist":
            return self.m.eta_of(it.id)
        speed = self.speed(it)
        return (it.size - it.downloaded) / speed if it.size and speed else None

    # -------------------------------------------------------------- Phase 142: playlists and opened rows
    def is_open(self, row: int) -> bool:
        """What follows the row belongs to it: its details, or its first video."""
        if row + 1 >= len(self.rows):
            return False
        it, after = self.rows[row], self.rows[row + 1]
        return after in it.kids if it.kind == "playlist" else after.kind == "details"

    def units(self) -> list[DownloadItem]:
        """What the list and the counts on the filter buttons count: a playlist is one."""
        items, by = self.m.list_items(), {}
        for i in items:
            if i.playlist_id:
                by.setdefault(i.playlist_id, []).append(i)
        out, seen, lists = [], set(), {}
        for i in items:
            kids = by.get(i.playlist_id, []) if i.playlist_id else []
            if len(kids) < 2:                            # (one video of a playlist is a video)
                out.append(i)
            elif i.playlist_id not in seen:
                seen.add(i.playlist_id)
                row = self.lists.get(i.playlist_id) or PlaylistRow(i)
                row.kids = sorted(kids, key=lambda k: (k.playlist_index, k.position))
                row.sync()
                lists[i.playlist_id] = row
                out.append(row)
        self.lists = lists
        return out

    def _has(self, it: DownloadItem) -> bool:
        """The search words are in the name or address (of a playlist: in its own, not its videos')."""
        o = sources.origin(it)
        return self.search.lower() in f"{it.filename} {it.media_title} {it.url} {o.name} {o.site} {it.page_url}".lower()

    # -------------------------------------------------------------- refresh
    def _matches(self, it: DownloadItem) -> bool:
        f = self.filter_key
        if f == "active" and it.status not in ("downloading", "processing"):
            return False
        if f in ("queued", "paused", "completed", "failed") and it.status != f:
            return False
        if self.category and it.category != self.category:
            return False
        if self.queue is not None and (it.queue if self.m.queue_conf(it.queue) else "") != self.queue:
            return False
        if self.site is not None and sources.origin(it).name != self.site:
            return False
        return not self.search or self._has(it) or (it.kind == "playlist" and any(map(self._has, it.kids)))

    def rebuild(self):
        self.beginResetModel()
        self.rows, self.levels = [], []

        def put(it, level):
            self.rows.append(it)
            self.levels.append(level)
            if it.kind != "playlist" and it.id in self.opened and is_video(it):
                self.rows.append(DetailsRow(it))
                self.levels.append(level)
        for it in self._sorted([i for i in self.units() if self._matches(i)]):
            put(it, 0)
            if it.kind == "playlist":
                found = [k for k in it.kids if self._has(k)] if self.search and not self._has(it) else None
                for k in found if found is not None else it.kids if it.id in self.opened else []:
                    put(k, 1)
        self.endResetModel()

    def _sorted(self, rows: list) -> list:
        """Phase 139: as the heading clicked says – newest first to begin with. Waiting downloads, shown alone, stay
        in the order they will run (that is what Move up / Move down change)."""
        col, down = self.sort
        if self.filter_key == "queued" and col == C_ADDED:
            return rows
        key = {C_NAME: lambda i: shown_name(i).casefold(), C_FROM: lambda i: sources.origin(i).name.casefold(),
               C_SIZE: lambda i: i.size or i.downloaded or 0, C_PROG: lambda i: i.progress,
               C_SPEED: lambda i: self.speed(i) or 0, C_ETA: lambda i: self.eta(i) or 0,
               C_STATUS: lambda i: status_text(i).casefold()}.get(col, lambda i: i.created_at)
        return sorted(rows, key=lambda i: (key(i), i.created_at), reverse=down)

    def refresh_values(self):
        for row in self.lists.values():
            row.sync()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(COLUMNS) - 1))


def row_problem(it: DownloadItem | None) -> str:
    """Phase 99: "deleted" (finished, but the file is gone), "failed", or "" – what the progress cell shows."""
    if it is None or it.kind == "playlist":          # (Phase 142: its videos say it, each in its own row)
        return ""
    if it.status == Status.FAILED.value:
        return "failed"
    if it.status == Status.COMPLETED.value and it.kind != "gallery" and it.filename and not file_exists(it.path):
        return "deleted"
    return ""


class ProgressDelegate(QStyledItemDelegate):
    """The progress bar. Phase 99: a download whose file is gone is drawn grey ("Deleted"), a failed one red, and
    both get their one action at the end of the bar – Download again / remove, or Why it failed."""
    action = Signal(object)                  # the DownloadItem whose action was clicked
    go = Signal(object)                      # Phase 141: its round button (pause, go on, start now, try again)
    ICON = 18
    RING = 20
    TIPS = {"deleted": "File deleted – download again or remove", "failed": "Why it failed – and what helps"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.saved: dict[str, float] = {}         # id -> when it was finished (its tick shows for 2.2 s)

    def just_saved(self, it) -> float:
        """How long ago (ms) this download finished while the list was open; 0 = not just now."""
        t = self.saved.get(it.id)
        if t is None:
            return 0.0
        ms = (time.monotonic() - t) * 1000
        if ms > SAVED_MS or it.status != "completed":
            self.saved.pop(it.id, None)
            return 0.0
        return max(1.0, ms)

    def ring_of(self, option, it) -> QRect | None:
        """Where a download that isn't finished has its round button (and, for a moment, a finished one its tick)."""
        if it is None or not (it.status in ("downloading", "queued", "paused", "failed") or self.just_saved(it)):
            return None
        return QRect(option.rect.right() - 5 - self.RING, option.rect.center().y() + 1 - self.RING // 2, self.RING, self.RING)

    def _rects(self, option, problem: str, it=None):
        r = option.rect.adjusted(6, option.rect.height() // 2 - 7, -6, -(option.rect.height() // 2 - 7))
        if self.ring_of(option, it) is not None:           # (Phase 141: room for the round button)
            r = r.adjusted(0, 0, -(self.RING + 8), 0)
        if not problem:
            return r, None
        ic = QRect(r.right() + 1 - self.ICON, option.rect.center().y() - self.ICON // 2,
                   self.ICON, self.ICON)
        return r.adjusted(0, 0, -(self.ICON + 6), 0), ic

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        it: DownloadItem = index.data(Qt.UserRole)
        value = float(index.data(Qt.DisplayRole) or 0)
        problem = row_problem(it)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        r, ic = self._rects(option, problem, it)
        ring = self.ring_of(option, it)
        if ring is not None:
            state, part = state_of(it)
            if it.kind == "playlist":                # (Phase 142: how far the whole list is)
                state, part = "running" if state == "unknown" else state, it.progress / 100
            moves = motion.allowed()
            draw(painter, QRectF(ring), state, part,
                 {"failed": theme.ERR, "paused": theme.WARN, "waiting": theme.MUTED, "saved": theme.OK}.get(state, theme.TEXT),
                 turn=(time.monotonic() * 1000 % TURN_MS) / TURN_MS if moves else 0.12,
                 tick=min(1.0, self.just_saved(it) / TICK_MS) if moves and state == "saved" else 1.0)
        painter.setPen(Qt.NoPen)
        if it is None or it.status != "completed" or it.error or problem:
            painter.setBrush(QColor(theme.PANEL_2))
            painter.drawRoundedRect(r, 6, 6)
        color = theme.STATUS_COLORS.get(it.status if it else "", theme.ACCENT)
        if it and it.status == "completed" and not it.error and not problem:
            # Phase 139: finished and in its place – a thin quiet line (37 full green bars with "100.0%" shouted)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(QRect(r.x(), option.rect.center().y() - 1, r.width(), 4), 2, 2)     # (r: beside the tick)
            painter.restore()
            return
        if it and it.status == "completed" and it.error:
            color = theme.WARN
        if problem == "deleted":
            color = theme.MUTED
        w = max(10, int(r.width() * value / 100)) if value > 0 else 0
        if w:
            c = QColor(color)
            if problem == "deleted":
                c.setAlpha(110)                  # (quiet: it's a record of a file that is gone)
            painter.setBrush(c)
            painter.drawRoundedRect(QRect(r.x(), r.y(), w, r.height()), 6, 6)
        f = painter.font()
        f.setPointSizeF(8.5)
        f.setBold(True)
        painter.setFont(f)
        unknown = it and it.status == "downloading" and not it.size
        label = "Deleted" if problem == "deleted" else "…" if unknown and value == 0 else f"{value:.1f}%"
        if it and it.kind == "playlist":
            label = it.count_text                    # Phase 142: "7 of 24"
        # Phase 99: the label white over the coloured part and in the text colour over the empty part (white on
        # light grey was unreadable below about half)
        for clip, pen in ((QRect(r.x(), r.y(), w, r.height()), theme.ON_ACCENT),
                          (QRect(r.x() + w, r.y(), r.width() - w, r.height()), theme.TEXT)):
            if clip.width() <= 0:
                continue
            painter.save()
            painter.setClipRect(clip)
            painter.setPen(QPen(QColor(pen)))
            painter.drawText(r, Qt.AlignCenter, label)
            painter.restore()
        if ic is not None:
            name = "download" if problem == "deleted" else "help-circle-outline"
            tint = theme.MUTED if problem == "deleted" else theme.ERR
            painter.drawPixmap(ic, theme.icon(name, tint).pixmap(self.ICON, self.ICON))
        painter.restore()

    def editorEvent(self, event, model, option, index):
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            it = index.data(Qt.UserRole)
            problem = row_problem(it)
            _r, ic = self._rects(option, problem, it)
            ring = self.ring_of(option, it)
            if ring is not None and ring.adjusted(-3, -5, 4, 5).contains(event.position().toPoint()):
                self.go.emit(it)
                return True
            if ic is not None and ic.adjusted(-3, -3, 3, 3).contains(event.position().toPoint()):
                self.action.emit(it)
                return True
        return super().editorEvent(event, model, option, index)

    def helpEvent(self, event, view, option, index):
        it = index.data(Qt.UserRole)
        ring = self.ring_of(option, it)
        tip = {"downloading": "Pause", "queued": "Start now", "paused": "Resume", "failed": "Try again"}.get(
            it.status if it else "")
        if ring is not None and tip and ring.adjusted(-3, -5, 4, 5).contains(event.pos()):
            from PySide6.QtWidgets import QToolTip
            QToolTip.showText(event.globalPos(), tip, view)
            return True
        problem = row_problem(it)
        _r, ic = self._rects(option, problem, it)
        if ic is not None and ic.adjusted(-3, -3, 3, 3).contains(event.pos()):
            from PySide6.QtWidgets import QToolTip
            QToolTip.showText(event.globalPos(), self.TIPS[problem], view)
            return True
        return super().helpEvent(event, view, option, index)

    def sizeHint(self, option, index):
        return QSize(140, 30)


def rangvo_pages(path: str) -> list[tuple[str, str, str]]:
    """Phase 102 (the owner: "Open in Rangvo Player … Open in PDF Tools"): where in Rangvo a finished file opens –
    (page, icon, tooltip) – a PDF both to read and to edit."""
    from ..formats import BOOK_EXTS
    from ..utils import CATEGORIES
    ext = os.path.splitext(path or "")[1].lower()
    if ext == ".pdf":
        return [("library", "book-open-variant", "Read in Rangvo"), ("pdf:edit", "file-document-edit-outline",
                                                                     "Edit in PDF Tools")]
    if ext in CATEGORIES["Video"] | CATEGORIES["Music"]:
        return [("player", "play-circle-outline", "Play in Rangvo")]
    if ext in BOOK_EXTS:
        return [("library", "book-open-variant", "Read in Rangvo")]
    if ext in CATEGORIES.get("Images", set()) or ext in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"):
        return [("images", "image-outline", "Open in Images")]
    return []


class RowActions(QStyledItemDelegate):
    """Phase 102: on the row under the pointer, a finished download whose file is there shows its actions at the end
    of the Status cell – Show in folder, and open it in Rangvo (Player, Reader, PDF Tools, Images). Quiet otherwise."""
    action = Signal(object, str)                 # the item, "folder" or a page ("player", "library", "pdf:edit" …)
    ICON = 18

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.hover_row = -1

    def actions(self, it) -> list[tuple[str, str, str]]:
        if it is None or it.status != Status.COMPLETED.value or row_problem(it) or not it.filename or \
                it.kind == "gallery":
            return []
        return [("folder", "folder-open-outline", "Show in folder")] + rangvo_pages(it.path)

    def _rects(self, option, n: int) -> list:
        out = []
        x = option.rect.right() - 6
        for _k in range(n):
            x -= self.ICON
            out.append(QRect(x, option.rect.center().y() - self.ICON // 2, self.ICON, self.ICON))
            x -= 6
        return list(reversed(out))

    def _two_lines(self, p, option, index, first: str, second: str) -> None:
        """Phase 142: the status, and small under it what belongs to it."""
        o = QStyleOptionViewItem(option)
        self.initStyleOption(o, index)
        o.text = ""
        o.widget.style().drawControl(QStyle.CE_ItemViewItem, o, p, o.widget)
        r = option.rect.adjusted(7, 0, -4, 0)
        cy, font = r.center().y(), QFont(o.font)
        p.save()
        for text, top, pt in ((first, cy - 20, 0), (second, cy + 1, SMALL_PT)):
            if pt:
                font.setPointSizeF(pt)
                p.setPen(QColor(theme.MUTED))
            else:
                p.setPen(QColor(theme.SEL_TEXT) if o.state & QStyle.State_Selected else index.data(Qt.ForegroundRole).color())
            p.setFont(font)
            p.drawText(QRect(r.x(), top, r.width(), 18 if pt else 20), Qt.AlignVCenter | Qt.TextSingleLine,
                       QFontMetrics(font).elidedText(text, Qt.ElideRight, r.width()))
        p.restore()

    def paint(self, painter, option, index):
        it = index.data(Qt.UserRole)
        first, _dash, second = (index.data() or "").partition(" – ")          # ("Failed – Disk full")
        second = second[:1].upper() + second[1:] or (second_line(index.model(), it) if it is not None else "")
        if second:
            self._two_lines(painter, option, index, first, second)
        else:
            super().paint(painter, option, index)
        if index.row() != self.hover_row:
            return
        acts = self.actions(index.data(Qt.UserRole))
        if not acts:
            return
        rects = self._rects(option, len(acts))
        painter.save()
        bg = QColor(theme.PANEL)
        painter.fillRect(QRect(rects[0].left() - 8, option.rect.top() + 1, option.rect.right() - rects[0].left() + 8,
                               option.rect.height() - 2), bg)
        for (_k, icon, _tip), r in zip(acts, rects):
            painter.drawPixmap(r, theme.icon(icon, theme.ACCENT).pixmap(self.ICON, self.ICON))
        painter.restore()

    def editorEvent(self, event, model, option, index):
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            it = index.data(Qt.UserRole)
            acts = self.actions(it)
            for (key, _i, _t), r in zip(acts, self._rects(option, len(acts))):
                if r.adjusted(-3, -3, 3, 3).contains(event.position().toPoint()):
                    self.action.emit(it, key)
                    return True
        return super().editorEvent(event, model, option, index)

    def helpEvent(self, event, view, option, index):
        acts = self.actions(index.data(Qt.UserRole)) if index.row() == self.hover_row else []
        for (_k, _i, tip), r in zip(acts, self._rects(option, len(acts))):
            if r.adjusted(-3, -3, 3, 3).contains(event.pos()):
                from PySide6.QtWidgets import QToolTip
                QToolTip.showText(event.globalPos(), tip, view)
                return True
        return super().helpEvent(event, view, option, index)


class DownloadsView(QWidget):
    convert_requested = Signal(list)        # file paths
    open_requested = Signal(str, str)       # path, page (player | library | images | edit)
    batch_requested = Signal(list, str)     # Phase 44: paths, "tags" | "ebook" (several finished files at once)
    selection_changed = Signal()
    renamed = Signal(str, str)              # Phase 139: a finished file got a new name (old path, new path)
    find_moved_requested = Signal()         # 2.45.1: a renamed / moved download folder – the window looks for them

    def __init__(self, manager: DownloadManager, parent=None):
        super().__init__(parent)
        self.m = manager
        self.model = DownloadsModel(manager)

        # status filter chips (one row) + category box + search: no second sidebar
        from PySide6.QtWidgets import QButtonGroup, QComboBox, QToolButton
        self.chip_group = QButtonGroup(self)
        self.chip_group.setExclusive(True)
        self.chips: dict[str, QToolButton] = {}
        chip_row = QHBoxLayout()
        chip_row.setSpacing(6)
        for key, label, ic in FILTERS:
            b = QToolButton(objectName="chip")
            b.setCheckable(True)
            b.setIcon(theme.icon(ic, theme.MUTED))
            b.setText(label)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setProperty("key", key)
            b.clicked.connect(lambda _c=False, k=key: self._set_status(k))
            self.chip_group.addButton(b)
            self.chips[key] = b
            chip_row.addWidget(b)
        self.chips["all"].setChecked(True)
        chip_row.addStretch()
        self.category = QComboBox()
        self.category.addItem(theme.icon("shape-outline", theme.MUTED), "All types", "")
        for cat in CATEGORY_NAMES:
            self.category.addItem(theme.icon(CAT_ICONS[cat], theme.MUTED), cat, cat)
        self.category.currentIndexChanged.connect(self._set_category)
        chip_row.addWidget(self.category)
        self.site_box = QComboBox()                              # Phase 51: downloads from one website
        self.site_box.setToolTip("Show the downloads from one website")
        self.site_box.activated.connect(self._site_chosen)
        chip_row.addWidget(self.site_box)
        self.queue_box = QComboBox()
        self.queue_box.setToolTip("Download queues")
        self.queue_box.activated.connect(self._queue_chosen)
        chip_row.addWidget(self.queue_box)
        self.refresh_queues()
        for box in (self.category, self.site_box, self.queue_box):   # full text when there is room; they shrink
            box.setSizeAdjustPolicy(QComboBox.AdjustToContents)       # on a narrow window instead of widening it
            box.setMinimumWidth(92)
        # Phase 106 (the owner: "the Downloads drop-downs at 1366 px" – they showed "All ty", "All w", "All que"): when
        # the row hasn't room for all three at full width, they fold into one Filters menu (each choice in its own
        # sub-menu, the count of filters in use on the button)
        from PySide6.QtWidgets import QMenu
        self.filters_b = QToolButton()
        self.filters_b.setIcon(theme.icon("filter-variant", theme.MUTED))
        self.filters_b.setText("Filters")
        self.filters_b.setToolTip("Type, website and queue")
        self.filters_b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.filters_b.setPopupMode(QToolButton.InstantPopup)
        self.filters_menu = QMenu(self.filters_b)
        self.filters_menu.aboutToShow.connect(self._fill_filters_menu)
        self.filters_b.setMenu(self.filters_menu)
        self.filters_b.hide()
        chip_row.addWidget(self.filters_b)
        self._folded = False

        self.search = QLineEdit(placeholderText="Search downloads…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(100)          # (Phase 87: with the counts on the chips it still fits 1366)
        self.search.setMaximumWidth(260)
        self.search.addAction(theme.icon("magnify", theme.MUTED), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self._search_changed)
        chip_row.addWidget(self.search)

        self.table = QTableView()
        self.table.setModel(self.model)
        self.progress_delegate = ProgressDelegate(self.table)
        self.progress_delegate.go.connect(self._ring_clicked)            # (Phase 141: the round button)
        self._seen: dict[str, str] = {}
        self._turn = QTimer(self, interval=40)                           # (only while a tick or an arc moves)
        self._turn.timeout.connect(self._turn_rings)
        self.progress_delegate.action.connect(self._row_action)          # (Phase 99: the icon at the bar's end)
        self.table.setItemDelegateForColumn(C_PROG, self.progress_delegate)
        self.row_actions = RowActions(self.table)                       # (Phase 102: hover actions)
        self.row_actions.action.connect(self._hover_action)
        self.table.setItemDelegateForColumn(C_STATUS, self.row_actions)
        self.pictures = Pictures(manager, self)                         # Phase 142: the small pictures, the arrow
        self.pictures.ready.connect(self._picture_ready)
        self.name_cell = NameCell(self.table, self.pictures, from_icon, CAT_ICONS)
        self.table.setItemDelegateForColumn(C_NAME, self.name_cell)
        self.table.quiet_row = lambda r: r < len(self.model.rows) and self.model.rows[r].kind == "details"
        self.boxes: list[DetailsBox] = []
        self.table.setMouseTracking(True)
        self.table.viewport().installEventFilter(self)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(ROW_H)
        self.table.setIconSize(QSize(18, 18))
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideMiddle)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(C_NAME, QHeaderView.Stretch)
        for c, w in ((C_SIZE, 125), (C_PROG, 150), (C_STATUS, 170), (C_ADDED, 115)):
            h.resizeSection(c, w)
        for c in OFF:                                           # (Phase 142: five columns, so that names fit)
            self.table.setColumnHidden(c, True)
        h.setHighlightSections(False)
        h.setSectionsClickable(True)                            # Phase 139: a click on a heading sorts by it
        h.setSortIndicatorShown(True)
        self._show_order()
        h.sectionClicked.connect(self.sort_by)
        self.empty_note = EmptyNote(self.table, "download", "", on=lambda: not self.model.rows)    # (Phase 141)
        self.empty_l = self.empty_note.line                                      # … and an empty list says why
        self.hover = RowHover(self.table)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.table.doubleClicked.connect(self._double_clicked)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.selection_changed.emit())
        # 2.43.1: Ctrl+F searches the list; Enter opens the selected download (as a double-click does)
        from .. import app_keys as ak
        from PySide6.QtGui import QKeySequence, QShortcut
        ak.bind(self, None, "downloads.search", lambda: (self.search.setFocus(), self.search.selectAll()))
        QShortcut(QKeySequence(Qt.Key_Return), self.table, context=Qt.WidgetShortcut,
                  activated=lambda: self.table.currentIndex().isValid() and
                  self._double_clicked(self.table.currentIndex()))
        for key, down in ((Qt.Key_Right, True), (Qt.Key_Left, False)):          # Phase 142: as in every tree
            QShortcut(QKeySequence(key), self.table, context=Qt.WidgetShortcut,
                      activated=lambda d=down: self._open_current(d))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(chip_row)
        lay.addWidget(self.table)
        self.rebuild()

    # ------------------------------------------------------------- helpers
    def _selected_rows(self) -> list[DownloadItem]:
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return [self.model.rows[r] for r in rows if r < len(self.model.rows)]

    def selected(self) -> list[DownloadItem]:
        """The downloads selected – for a playlist's row all its videos (Phase 142)."""
        out: dict[str, DownloadItem] = {}
        for it in self._selected_rows():
            for i in it.kids if it.kind == "playlist" else [it]:
                out[i.id] = i
        return list(out.values())

    # ------------------------------------------------------------- Phase 142: rows that open, playlists
    def toggle(self, it) -> None:
        """The arrow: a video's details, a playlist's videos."""
        self.model.opened ^= {it.id}
        self.rebuild()

    def _open_current(self, down: bool) -> None:
        index = self.table.currentIndex()
        arrow = index.data(ARROW_ROLE) if index.isValid() else ""
        if arrow and (arrow == "right") == down:
            self.toggle(self.model.rows[index.row()])

    def _arrow_at(self, pos):
        """The row whose arrow is under the pointer, or None."""
        index = self.table.indexAt(pos)
        if index.isValid() and index.column() == C_NAME and index.data(ARROW_ROLE) and \
                self.name_cell.arrow_rect(self.table.visualRect(index), index.data(LEVEL_ROLE)).contains(pos):
            return self.model.rows[index.row()]
        return None

    def start_items(self, items: list) -> None:
        self.m.start_many([i.id for i in items if i.status != "completed"])

    def pause_items(self, items: list) -> None:
        for i in sorted(items, key=lambda i: i.status != "queued"):     # (waiting ones first: none starts meanwhile)
            self.m.pause(i.id)

    def _open_details(self) -> None:
        """The opened details get their room and their widget (Qt drops both when the list is made again)."""
        self.boxes = []
        self.table.clearSpans()
        for r, row in enumerate(self.model.rows):
            high = DETAILS_H if row.kind == "details" else ROW_H
            if self.table.rowHeight(r) != high:              # (Qt keeps the old heights by number, not by row)
                self.table.setRowHeight(r, high)
            if row.kind != "details":
                continue
            self.table.setSpan(r, 0, 1, len(COLUMNS))
            box = DetailsBox(row.of, self.model.levels[r])
            box.play.connect(self._play)
            box.folder.connect(self._folder)
            box.edit.connect(lambda it: self._hover_action(it, "edit"))
            self.table.setIndexWidget(self.model.index(r, 0), box)
            self.boxes.append(box)
        self._refresh_details()

    def _refresh_details(self) -> None:
        for box in self.boxes:
            it = box.it
            box.show_now(it.status == "completed" and bool(it.filename) and file_exists(it.path))

    def _picture_ready(self, item_id: str) -> None:
        self.table.viewport().update()
        for box in self.boxes:
            if box.it.id == item_id:
                self._refresh_details()

    def _play(self, it) -> None:
        if it.status == "completed":
            self._hover_action(it, "player")
        else:
            self._play_partial(it)

    def _folder(self, it) -> None:
        if it.status == "completed":
            self._hover_action(it, "folder")
        else:
            show_in_folder(self, it.save_dir)

    def rebuild(self):
        keep = {i.id for i in self._selected_rows()}
        index, bar = self.table.currentIndex(), self.table.verticalScrollBar()
        current = self.model.rows[index.row()].id if index.isValid() and index.row() < len(self.model.rows) else ""
        at = bar.value()
        self.table.setUpdatesEnabled(False)
        try:
            self._make_again(keep, current)
            self.table.updateGeometries()
            bar.setValue(at)
        finally:
            self.table.setUpdatesEnabled(True)

    def _make_again(self, keep: set, current: str) -> None:
        self.model.rebuild()
        self._open_details()
        self.pictures.forget({i.id for i in self.m.list_items()})
        if current:
            r = next((r for r, it in enumerate(self.model.rows) if it.id == current), -1)
            if r >= 0:
                sel = self.table.selectionModel()
                sel.setCurrentIndex(self.model.index(r, 0), sel.SelectionFlag.NoUpdate)
        if keep:
            sel = self.table.selectionModel()
            for r, it in enumerate(self.model.rows):
                if it.id in keep:
                    sel.select(self.model.index(r, 0),
                               sel.SelectionFlag.Select | sel.SelectionFlag.Rows)
        self._update_counts()
        self._fit_columns()
        self._show_empty()

    # ------------------------------------------------------------- Phase 139: order, columns, an empty list
    def sort_by(self, col: int) -> None:
        old, down = self.model.sort
        self.model.sort = (col, not down if col == old else col in (C_SIZE, C_PROG, C_SPEED, C_ADDED))
        self.m.settings.downloads_sort = list(self.model.sort)
        from .. import config
        try:
            config.save(self.m.settings)
        except Exception:  # noqa: BLE001 – it is remembered for this run anyway
            log.debug("the order of the list wasn't saved", exc_info=True)
        self._show_order()
        self.rebuild()

    def _show_order(self) -> None:
        col, down = self.model.sort
        self.table.horizontalHeader().setSortIndicator(col, Qt.DescendingOrder if down else Qt.AscendingOrder)

    def _fit_columns(self, look: bool = True) -> None:
        """Progress only while a row has something to show there – else the names get the room. `look`: also whether finished
        files are still there (asks the disk, so not at every tick: a sleeping USB disk would hold the window up)."""
        rows = self.model.rows
        if look:
            self._gone_rows = any(row_problem(i) for i in rows[:300])
        loading = any(i.status in ("downloading", "processing") for i in rows)
        progress = loading or not rows or self._gone_rows or any(i.status != "completed" or i.error for i in rows)
        if self.table.isColumnHidden(C_PROG) == progress:
            self.table.setColumnHidden(C_PROG, not progress)

    def empty_text(self) -> str:
        if self.model.rows:
            return ""
        m = self.model
        if not self.m.list_items():
            return "No downloads yet"
        if m.search:
            return f"No download matches “{m.search}”."
        if m.category or m.site is not None or m.queue is not None:
            return "Nothing here with these filters."
        return {"failed": "Nothing has failed.", "active": "Nothing is downloading right now.",
                "queued": "Nothing is waiting.", "paused": "Nothing is paused.",
                "completed": "Nothing has finished yet."}.get(m.filter_key, "")

    def _show_empty(self) -> None:
        text = self.empty_text()
        if not self.m.list_items():
            self.empty_note.say(text, "Add links", lambda: self.window().open_add_dialog())
            self.empty_note.button.setToolTip("Add links (Ctrl+N)")
        else:
            self.empty_note.say(text, "Show all", lambda: self.show_all())
            self.empty_note.button.setToolTip("")

    def rename(self, it, name: str) -> str:
        """A finished file's new name (its ending stays). "" = done, else why not. Never over another file."""
        stem = (name or "").strip()
        old, ext = it.path, os.path.splitext(it.filename or "")[1]
        if ext and stem.lower().endswith(ext.lower()):
            stem = stem[:-len(ext)].strip()
        if not stem:
            return "Type a name."
        new_name = sanitize_filename(stem + ext)
        if new_name == it.filename:
            return ""
        new = os.path.join(it.save_dir, new_name)
        same = os.path.normcase(new) == os.path.normcase(old)             # (only capitals changed)
        if os.path.exists(new) and not same:
            return f"“{new_name}” is already in this folder."
        try:
            os.rename(old, new)
        except OSError as e:
            return explain.plain(str(e))
        for i in self.m.list_items():
            if i.status == "completed" and os.path.normcase(i.path) == os.path.normcase(old):
                self.m.locate_file(i.id, new)
        _EXISTS.clear()
        self.rebuild()
        self.renamed.emit(old, new)
        return ""

    def _ask_rename(self, it) -> None:
        name = os.path.splitext(it.filename)[0]
        why = ""
        while True:
            name, ok = QInputDialog.getText(self, "Rename", (why + "\n\n" if why else "") + "New name:",
                                            QLineEdit.Normal, name)
            if not ok:
                return
            why = self.rename(it, name)
            if not why:
                return

    def _ring_clicked(self, it) -> None:
        """Phase 141: one click on the round button does what it shows."""
        if it.kind == "playlist":                         # Phase 142: all its videos
            (self.pause_items if it.status == "downloading" else self.start_items)(it.kids)
        elif it.status == "downloading":
            self.m.pause(it.id)
        else:
            self.m.start(it.id)
        self.table.viewport().update()

    def _turn_rings(self) -> None:
        """Only the round buttons that move are drawn again, and only while they are on screen."""
        d, moving = self.progress_delegate, False
        if self.isVisible() and motion.allowed():
            vp = self.table.viewport().rect()
            first, last = self.table.rowAt(0), self.table.rowAt(vp.height() - 1)
            for r in range(max(0, first), (last if last >= 0 else len(self.model.rows) - 1) + 1):
                it = self.model.rows[r]
                if (it.status == "downloading" and not it.size) or it.id in d.saved:
                    moving = True
                    cell = self.table.visualRect(self.model.index(r, C_PROG))
                    self.table.viewport().update(cell.adjusted(cell.width() - d.RING - 12, 0, 0, 0))
        if not moving:
            self._turn.stop()

    def _look_for_finished(self) -> None:
        now = {}
        for it in self.model.rows:
            now[it.id] = it.status
            was = self._seen.get(it.id)
            if it.status == "completed" and was in ("downloading", "processing"):
                self.progress_delegate.saved[it.id] = time.monotonic()
        self._seen = now
        if self.progress_delegate.saved or any(i.status == "downloading" and not i.size for i in self.model.rows):
            if not self._turn.isActive() and self.isVisible() and motion.allowed():
                self._turn.start()

    def tick(self):
        self.model.refresh_values()
        self._refresh_details()
        self._look_for_finished()
        self._fit_columns(look=False)
        self._update_counts()
        self._ask_torrent_files()

    # ------------------------------------------------------------ Phase 51: sites, torrent files
    def refresh_sites(self):
        from collections import Counter
        counts, firsts = Counter(), {}
        for i in self.m.list_items():
            o = sources.origin(i)
            counts[o.name] += 1
            firsts.setdefault(o.name, o)
        b = self.site_box
        keep = self.model.site
        sig = (tuple(sorted(counts.items())), keep)
        if getattr(self, "_site_sig", None) == sig:
            return
        self._site_sig = sig
        b.blockSignals(True)
        b.clear()
        b.addItem(theme.icon("web", theme.MUTED), "All websites", None)
        for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())):
            o = firsts[name]
            ic = site_badge(o.name, o.site) if o.site else theme.icon("magnet" if name == "Magnet link" else
                                                                       "file-download-outline", theme.MUTED)
            b.addItem(ic, f"{name}  ({n})", name)
        i = b.findData(keep) if keep is not None else 0
        if i < 0:
            i, self.model.site = 0, None
        b.setCurrentIndex(i)
        b.blockSignals(False)
        self.fit_filters()                                       # (Phase 106: its width may have changed)

    def _site_chosen(self, i):
        self.model.site = self.site_box.itemData(i)
        self.rebuild()

    def _ask_torrent_files(self):
        """A torrent whose files are known and waits for your choice: ask once (right-click → Choose files… later)."""
        asked = self.__dict__.setdefault("_asked_files", set())
        for it in self.m.list_items():
            if it.kind == "torrent" and it.files_pending and it.torrent_files and it.id not in asked:
                asked.add(it.id)
                self.choose_torrent_files(it)
                break

    def choose_torrent_files(self, it):
        from .torrent_files_dialog import TorrentFilesDialog
        dlg = TorrentFilesDialog(it, self)
        dlg.chosen.connect(lambda wanted, _id=it.id: self.m.choose_files(_id, wanted))
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()
        dlg.raise_()
        self._files_dialog = dlg

    def _update_counts(self):
        self.refresh_sites()
        items = self.model.units()                           # (Phase 142: a playlist counts as one)
        cat = self.model.category
        pool = [i for i in items if not cat or i.category == cat]
        counts = {"all": len(pool),
                  "active": sum(i.status in ("downloading", "processing") for i in pool)}
        for st in ("queued", "paused", "completed", "failed"):
            counts[st] = sum(i.status == st for i in pool)
        for key, label, _ic in FILTERS:
            n = counts.get(key, 0)
            self.chips[key].setText(f"{label}  {n}" if n else label)

    def show_all(self) -> None:
        """Phase 141: every filter off (the button of an empty, filtered list)."""
        self.chips["all"].setChecked(True)
        self.search.clear()
        self.category.setCurrentIndex(0)
        self.model.site = self.model.queue = None
        self.model.search = ""
        self._set_status("all")

    def _set_status(self, key: str):
        self.model.filter_key = key
        self.rebuild()

    def _set_category(self, _i=None):
        self.model.category = self.category.currentData() or ""
        self.rebuild()

    # --------------------------------------------------------------- Phase 106: the Filters menu on a narrow window
    def _boxes(self):
        return [("File type", self.category, None), ("Website", self.site_box, self._site_chosen),
                ("Queue", self.queue_box, self._queue_chosen)]

    def _row_needs(self) -> int:
        """The width the filter row needs with the three drop-downs at full width (and room to type a search)."""
        chips = sum(b.sizeHint().width() + 6 for b in self.chips.values())
        boxes = sum(box.sizeHint().width() + 6 for _t, box, _h in self._boxes())
        return chips + boxes + 200

    def fit_filters(self) -> None:
        if not hasattr(self, "filters_b"):
            return                                       # (the boxes are still being made)
        fold = self.width() < self._row_needs()
        if fold != self._folded or self.filters_b.isVisible() != fold:
            self._folded = fold
            for _t, box, _h in self._boxes():
                box.setVisible(not fold)
            self.filters_b.setVisible(fold)
        self._filters_text()

    def _filters_text(self) -> None:
        used = sum(1 for _t, box, _h in self._boxes() if box.currentIndex() > 0)
        self.filters_b.setText(f"Filters · {used}" if used else "Filters")

    def _fill_filters_menu(self) -> None:
        m = self.filters_menu
        m.clear()
        for title, box, handler in self._boxes():
            sub = m.addMenu(f"{title}: {box.currentText().strip()}")
            for i in range(box.count()):
                if box.itemData(i, Qt.AccessibleDescriptionRole) == "separator":
                    sub.addSeparator()
                    continue
                act = sub.addAction(box.itemIcon(i), box.itemText(i))
                if box.itemData(i) != "__manage__":
                    act.setCheckable(True)
                    act.setChecked(i == box.currentIndex())

                def chosen(_c=False, box=box, i=i, handler=handler):
                    if box.itemData(i) != "__manage__":
                        box.setCurrentIndex(i)
                    if handler is not None:
                        handler(i)
                    self._filters_text()
                act.triggered.connect(chosen)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit_filters()
        self._show_empty()

    # --------------------------------------------------------------- queues
    def refresh_queues(self):
        b = self.queue_box
        keep = self.model.queue
        b.blockSignals(True)
        b.clear()
        b.addItem(theme.icon("tray-full", theme.MUTED), "All queues", None)
        b.addItem(theme.icon("tray-full", theme.MUTED), "Main queue", "")
        for n in self.m.queue_names():
            b.addItem(theme.icon("tray-full", theme.MUTED), n + ("" if self.m.queue_running_for(n) else "  (stopped)"), n)
        b.insertSeparator(b.count())
        b.addItem(theme.icon("cog-outline", theme.MUTED), "Manage queues…", "__manage__")
        i = b.findData(keep) if keep is not None else 0
        if i < 0:
            i, self.model.queue = 0, None
        b.setCurrentIndex(i)
        b.blockSignals(False)
        self.fit_filters()                                       # (Phase 106: its width may have changed)

    def _queue_chosen(self, i):
        data = self.queue_box.itemData(i)
        if data == "__manage__":
            self.manage_queues()
            return
        self.model.queue = data
        self.rebuild()

    def manage_queues(self):
        from .queues_dialog import QueuesDialog
        QueuesDialog(self.m, self).exec()
        self.refresh_queues()
        self.rebuild()

    def _move_to_queue(self, items, name=None):
        if name is None:
            name, ok = QInputDialog.getText(self, "New queue", "Name of the queue:")
            name = name.strip()
            if not ok or not name:
                return
            if not self.m.queue_conf(name):
                from .. import config
                self.m.settings.queues = list(self.m.settings.queues or []) + [{"name": name, "max_parallel": 1}]
                config.save(self.m.settings)
                self.refresh_queues()
        self.m.set_queue([i.id for i in items], name)
        self.rebuild()

    def _search_changed(self, text):
        self.model.search = text.strip()
        self.rebuild()

    def eventFilter(self, obj, e):
        from PySide6.QtCore import QEvent
        if obj is self.table.viewport() and e.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and \
                e.button() == Qt.LeftButton:
            it = self._arrow_at(e.position().toPoint())
            if it is not None:                               # (Phase 142: the arrow only opens – nothing is selected or played)
                self.toggle(it)
                return True
        if obj is self.table.viewport() and e.type() in (QEvent.MouseMove, QEvent.Leave):
            row = self.table.rowAt(int(e.position().y())) if e.type() == QEvent.MouseMove else -1
            if row != self.row_actions.hover_row:
                self.row_actions.hover_row = row
                self.table.viewport().update()
        return super().eventFilter(obj, e)

    def _hover_action(self, it, key: str) -> None:
        if not os.path.exists(it.path):
            self._gone(it)
        elif key == "folder":
            show_in_folder(self, it.path)
        else:
            self.open_requested.emit(it.path, key)

    def _double_clicked(self, index):
        it = self.model.rows[index.row()]
        if it.kind in ("playlist", "details"):               # Phase 142
            if it.kind == "playlist":
                self.toggle(it)
            return
        if it.status == Status.COMPLETED.value:
            if not os.path.exists(it.path):
                self._gone(it)
            elif getattr(self.m.settings, "open_finished_in", "rangvo") == "rangvo" and rangvo_pages(it.path):
                self.open_requested.emit(it.path, "")    # (Phase 102: in Rangvo – a PDF: read or edit, as chosen)
            else:
                system.open_path(it.path)
        elif it.status in ("downloading", "processing"):
            self.m.pause(it.id)
        elif it.status == Status.FAILED.value and self.explain_failure(it):
            pass                                        # (Phase 83: what went wrong, and the buttons that help)
        else:
            self.m.start(it.id)

    # ------------------------------------------------------------------ Phase 83: clear errors
    def fix_context(self, it) -> dict:
        """What this list can do for a download that went wrong (gui/fixes.py runs the actions)."""
        o = sources.origin(it)
        ctx = {"retry": lambda: self.m.start(it.id), "refresh_link": lambda: self._refresh_link(it),
               "redownload": lambda: self.m.redownload(it.id)}
        if it.kind != "torrent":
            ctx["choose_folder"] = lambda: self._choose_folder(it)
        if o.url and o.url.lower().startswith(("http://", "https://")):
            ctx["open_page"] = lambda: self._open_page(o.url)
        return ctx

    def _row_action(self, it) -> None:
        """Phase 99: the icon at the end of a deleted / failed row's bar."""
        problem = row_problem(it)
        if problem == "deleted":
            self._gone(it)
        elif problem == "failed" and not self.explain_failure(it):
            self.m.start(it.id)                          # (an unknown error: try again, as a double-click does)

    def explain_failure(self, it) -> bool:
        """The "What went wrong" window for a failed download. False when its error isn't one of the known ones
        (then a double-click simply tries again, as before)."""
        h = explain.explain(it.error, kind=it.kind) if it.error else None
        if h is None:
            return False
        from .fixes import help_box
        help_box(self, h, self.fix_context(it), it.filename or it.url)
        return True

    def _choose_folder(self, it):
        from PySide6.QtWidgets import QFileDialog
        start = it.save_dir or self.m.settings.download_dir
        d = QFileDialog.getExistingDirectory(self, "Continue the download in this folder", start)
        if not d:
            return
        sb = getattr(self.window(), "statusBar", None)
        if sb:
            sb().showMessage(f"Moving {it.filename or 'the download'} to {d}…", 8000)
        run_in_thread(lambda: self.m.change_folder(it.id, d), None,
                      lambda e: QMessageBox.warning(self, "Choose another folder", explain.plain(e)))

    def _gone(self, it):
        """A finished download whose file was moved or deleted: download it again, or take it off the list."""
        box = QMessageBox(QMessageBox.Information, "File not found",
                          f"“{it.filename}” is no longer in {it.save_dir} – it was moved, renamed or deleted.\n\n"
                          "If you renamed or moved the folder, show Rangvo where the file is now.",
                          parent=self)
        find = box.addButton("Find the file…", QMessageBox.ActionRole)
        folder = box.addButton("Find moved files…", QMessageBox.ActionRole)
        again = box.addButton("Download again", QMessageBox.AcceptRole)
        remove = box.addButton("Remove from list", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() is find:
            self.locate(it)
        elif box.clickedButton() is folder:
            self.find_moved_requested.emit()
        elif box.clickedButton() is again:
            self.m.redownload(it.id)
        elif box.clickedButton() is remove:
            self.m.remove(it.id)

    def locate(self, it):
        """2.45.1: "Find the file…" – the user shows where a moved download is now; the list points there."""
        from PySide6.QtWidgets import QFileDialog
        start = it.save_dir if os.path.isdir(it.save_dir or "") else self.m.settings.download_dir
        ext = os.path.splitext(it.filename or "")[1]
        path, _ = QFileDialog.getOpenFileName(self, f"Where is “{it.filename}” now?", start,
                                              (f"*{ext};;" if ext else "") + "All files (*)")
        if path and self.m.locate_file(it.id, path):
            _EXISTS.clear()
            self.rebuild()

    def refresh_files(self):
        """After files were found again: forget the "is it there?" answers and redraw."""
        _EXISTS.clear()
        self.rebuild()
        self.model.refresh_values()

    # --------------------------------------------------------- context menu
    def _context_menu(self, pos):
        items = self.selected()
        if not items:
            return
        one = items[0] if len(items) == 1 else None
        rows = self._selected_rows()
        plist = rows[0] if len(rows) == 1 and rows[0].kind == "playlist" else None      # Phase 142
        menu = QMenu(self)

        def add(text, ic, fn, enabled=True):
            a = QAction(theme.icon(ic), text, menu)
            a.triggered.connect(fn)
            a.setEnabled(enabled)
            menu.addAction(a)
            return a

        if plist:
            add("Close the playlist" if plist.id in self.model.opened else "Show the videos", "playlist-play",
                lambda: self.toggle(plist))
            add("Show in folder", "folder-open-outline",
                lambda: show_in_folder(self, plist.save_dir or self.m.settings.download_dir))
            if plist.url.lower().startswith(("http://", "https://")):
                add(f"Open the page on {sources.origin(plist).name}", "web", lambda: self._open_page(plist.url))
            menu.addSeparator()
        done = one is not None and one.status == "completed" and os.path.exists(one.path)
        gone = one is not None and one.status == "completed" and not done and one.kind != "gallery"
        if gone:                                     # 2.45.1: a renamed / moved folder isn't a deleted file
            add("Find the file…", "file-search-outline", lambda: self.locate(one))
            add("Find moved files (a renamed folder)…", "folder-search-outline", self.find_moved_requested.emit)
            add("File was moved or deleted – download again", "restart", lambda: self.m.redownload(one.id))
            menu.addSeparator()
        if one:
            ext = os.path.splitext(one.path)[1].lower() if one.path else ""
            from ..utils import CATEGORIES
            if not done and one.status not in ("failed", "completed") and (one.kind in ("media", "torrent") or
                                                        ext in CATEGORIES["Video"] | CATEGORIES["Music"]):
                add("Play while downloading", "play-speed", lambda: self._play_partial(one))
            if done and one.path:                        # Phase 42: the one shared "act on this file" menu
                from .file_actions import add_file_actions
                add_file_actions(menu, self.open_requested.emit, one.path, os_open=False, reveal=False)
            add("Open with Windows", "open-in-app", lambda: system.open_path(one.path), done)
            o = sources.origin(one)
            if o.url:                                    # Phase 51: the page it came from, in your browser
                add(f"Open the page on {o.name}", "web", lambda: self._open_page(o.url))
            if one.kind == "torrent" and sum(1 for f in one.torrent_files if not f.get("pad")) > 1:
                add("Choose files…", "file-tree-outline", lambda: self.choose_torrent_files(one))
            if done:
                add("Show in folder", "folder-open-outline", lambda: show_in_folder(self, one.path))
            else:                                    # nothing to point at yet (or any more): just the folder
                add("Open the download folder", "folder-open-outline",
                    lambda: show_in_folder(self, one.save_dir or self.m.settings.download_dir),
                    bool(one.save_dir or self.m.settings.download_dir))
            menu.addSeparator()
        if len(items) > 1:                           # Phase 44: an album's tags, a pile of books – all at once
            files = [i.path for i in items if i.status == "completed" and i.path and os.path.exists(i.path)]
            if len(files) == len(items):
                from .file_actions import batch_actions
                acts = batch_actions(files)
                for label, ic, where in acts:
                    add(label, ic, lambda _c=False, w=where: self.batch_requested.emit(files, w))
                if acts:
                    menu.addSeparator()
        add("Start / Resume", "play", lambda: self.start_items(items),      # (Phase 139: only what can work)
            any(i.status in ("paused", "failed", "queued") for i in items))
        add("Pause", "pause", lambda: self.pause_items(items),
            any(i.status in ("downloading", "processing", "queued") for i in items))
        add("Re-download", "restart", lambda: [self.m.redownload(i.id) for i in items])
        if one and one.status != "completed":
            add("Refresh link (expired URL)…", "link-variant", lambda: self._refresh_link(one))
            if one.waiting_link:                     # Phase 134
                add("Stop waiting for the new link", "close", lambda: self.m.stop_waiting(one.id))
            if one.kind == "http":
                add("Add another address (mirror)…", "source-branch", lambda: self._add_mirror(one))
            if one.streams and one.status in ("failed", "paused"):
                add("Choose the video…", "filmstrip", lambda: self._choose_stream(one))
        if one and one.status == "failed":           # Phase 83: what went wrong – and the button that helps
            h = explain.explain(one.error, kind=one.kind) if one.error else None
            if h:
                from .fixes import available, run as run_fix
                ctx = self.fix_context(one)
                acts = available(h, ctx)
                if acts and acts[0][0] not in ("retry", "refresh_link"):     # (those two are in the menu already)
                    a, label = acts[0]
                    add(label, "wrench-outline", lambda _c=False, a=a: run_fix(a, self, ctx))
                add("What went wrong…", "help-circle-outline", lambda: self.explain_failure(one))
        # Phase 37: a link that turned out to be a web page (a news story) – its article as PDF / e-book
        pages = [i for i in items if i.status in ("failed", "paused", "queued") and i.kind in ("http", "media")
                 and (i.page_url or i.url).lower().startswith(("http://", "https://"))]
        if pages:
            am = menu.addMenu(theme.icon("newspaper-variant-outline"), "Save as article")
            am.addAction(theme.icon("file-pdf-box"), "PDF",
                         lambda: [self.m.save_as_article(i.id, "pdf") for i in pages])
            am.addAction(theme.icon("book-open-page-variant-outline"), "E-book (EPUB)",
                         lambda: [self.m.save_as_article(i.id, "epub") for i in pages])
        menu.addSeparator()
        add("Copy link", "content-copy",
            lambda: self._copy("\n".join(i.url for i in items)))
        qmenu = menu.addMenu(theme.icon("tray-full"), "Move to queue")
        for label, name in [("Main queue", "")] + [(n, n) for n in self.m.queue_names()]:
            a = qmenu.addAction(label, lambda n=name: self._move_to_queue(items, n))
            a.setCheckable(True)
            a.setChecked(all((i.queue if self.m.queue_conf(i.queue) else "") == name for i in items))
        qmenu.addSeparator()
        qmenu.addAction(theme.icon("plus"), "New queue…", lambda: self._move_to_queue(items))
        waiting = any(i.status in ("queued", "paused", "failed") for i in items)
        add("Move up", "arrow-up", lambda: [self.m.move(i.id, -1) for i in items], waiting)
        add("Move down", "arrow-down", lambda: [self.m.move(i.id, 1) for i in reversed(items)], waiting)
        if one and done:
            menu.addSeparator()
            add("Calculate checksum (SHA-256 / MD5)", "shield-check-outline",
                lambda: self._checksum(one))
            from ..postprocess import is_archive
            if is_archive(one.path):
                add("Extract here", "package-variant", lambda: self._extract(one))
            add("Convert…", "swap-horizontal", lambda: self.convert_requested.emit([one.path]))
        elif len(items) > 1 and all(i.status == "completed" for i in items):
            add("Convert…", "swap-horizontal",
                lambda: self.convert_requested.emit([i.path for i in items if os.path.exists(i.path)]))
        if one:
            add("Rename…", "pencil-outline", lambda: self._ask_rename(one), done and one.kind not in ("gallery", "torrent"))
            add("Properties", "information-outline", lambda: self._properties(one))
        menu.addSeparator()
        add("Remove from list", "playlist-remove", lambda: self._remove(items, False))
        add("Remove and delete file", "delete-outline", lambda: self._remove(items, True))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _open_page(self, url: str):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        if url.lower().startswith(("http://", "https://")):     # (only web pages – never a local file or a script)
            QDesktopServices.openUrl(QUrl(url))

    def _play_partial(self, item):
        """Open the part already downloaded. Torrents switch to downloading pieces in order."""
        path = self.m.playable_path(item.id)
        if item.status in ("paused", "queued") and item.kind == "torrent":
            self.m.start(item.id)
        if path:
            self.open_requested.emit(path, "player")
            return
        QMessageBox.information(self, "Play while downloading",
                                "Nothing playable yet – wait until the first part has downloaded, then try again."
                                + (" The torrent now downloads its pieces in order." if item.kind == "torrent" else ""))

    def _copy(self, text):
        win = self.window()
        if hasattr(win, "ignore_next_clipboard"):
            win.ignore_next_clipboard = text
        QGuiApplication.clipboard().setText(text)

    def _refresh_link(self, it):
        """Phase 134: the new link comes from the page itself (the browser's next download of this file is taken over
        when it is the same file) – or pasted, as before."""
        page = sources.origin(it).url
        if page and it.kind == "http":
            box = QMessageBox(self)
            box.setWindowTitle("Refresh link")
            box.setText("<b>Get the new link from the page?</b>")
            box.setInformativeText("Rangvo opens the page in your browser. Start the download there as usual – wait for a "
                                   "countdown or answer a check yourself if the page has one. Rangvo checks that it is "
                                   "the same file and goes on from where it stopped.\n\nThis needs the Rangvo extension "
                                   "in that browser.")
            take = box.addButton("Get it from the page", QMessageBox.AcceptRole)
            paste = box.addButton("Paste a link…", QMessageBox.ActionRole)
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(take)
            box.exec()
            if box.clickedButton() is take:
                page = self.m.wait_for_link(it.id)
                if page:
                    self._open_page(page)
                return
            if box.clickedButton() is not paste:
                return
        url, ok = QInputDialog.getText(self, "Refresh link",
                                       "Paste the new link for this file.\nThe download continues "
                                       "from where it stopped if it is the same file.",
                                       text=it.url)
        if ok and url.strip():
            self.m.refresh_link(it.id, url.strip())

    def _add_mirror(self, it):
        """Phase 134: another address of the same file, tried when this one fails."""
        url, ok = QInputDialog.getText(self, "Add another address", "The same file at another address (a mirror).\n"
                                       "Rangvo goes on there when the first address fails, after checking that it is "
                                       "the same file.")
        url = url.strip()
        if ok and url.lower().startswith(("http://", "https://")) and url != it.url and url not in it.mirrors:
            it.mirrors = [*it.mirrors, url]
            self.m.db.save(it)

    def _choose_stream(self, it):
        """Phase 134: which of the videos the browser plays on that page."""
        from .. import streams
        names = {}
        for n, s in enumerate(it.streams, start=1):
            names[f"{n}.  {streams.label(s)}"] = s
        pick, ok = QInputDialog.getItem(self, "Choose the video", "The browser plays these on the page. Their links last "
                                        "only a short time – choose one now:", list(names), 0, False)
        if ok and pick in names:
            self.m.use_stream(it.id, names[pick])

    def _remove(self, items, delete):
        if delete:
            r = QMessageBox.question(self, "Delete files",
                                     f"Remove {len(items)} download(s) and delete the file(s) from disk?")
            if r != QMessageBox.Yes:
                return
        for i in items:
            self.m.remove(i.id, delete_file=delete)

    def _checksum(self, it):
        from ..postprocess import file_hash
        sb = getattr(self.window(), "statusBar", None)
        if sb:
            sb().showMessage(f"Calculating checksum of {it.filename}…", 5000)

        def work():
            return file_hash(it.path, "sha256"), file_hash(it.path, "md5")

        def show(res):
            box = QMessageBox(self)
            box.setWindowTitle("Checksum")
            box.setText(f"<b>{it.filename}</b><br><br>SHA-256:<br><code>{res[0]}</code>"
                        f"<br><br>MD5:<br><code>{res[1]}</code>")
            box.setTextInteractionFlags(Qt.TextSelectableByMouse)
            box.exec()
        run_in_thread(work, show, lambda e: QMessageBox.warning(self, "Checksum", e))

    def _extract(self, it):
        from .. import config
        from ..postprocess import extract_archive
        s = config.load()
        pw, ok = QInputDialog.getText(self, "Extract", "Password (leave empty if none):",
                                      QLineEdit.Password)
        if not ok:
            return
        pws = ([pw] if pw else []) + list(s.archive_passwords)

        def done(folder):
            if it.id in self.m.items:                # (not if it was removed meanwhile – it would come back)
                it.output_files.append(folder)
                self.m._persist(it)
            system.open_path(folder)
        run_in_thread(lambda: extract_archive(it.path, pws), done,
                      lambda e: QMessageBox.warning(self, "Extract failed", e))

    def _properties(self, it):
        o = sources.origin(it)
        rows = [("File", it.filename), ("Folder", it.save_dir), ("From", from_text(o)), ("Page", o.url or "—"),
                ("URL", it.url),
                ("Final URL", it.final_url or "—"), ("Type", f"{it.kind} / {it.category}"),
                ("Size", human_size(it.size)), ("Downloaded", human_size(it.downloaded)),
                ("Resumable", "yes" if it.resumable else "no / unknown"),
                ("Status", status_text(it)), ("Error", _error_text(it)),
                ("Checksum", {None: "not checked", True: "✔ OK", False: "✘ mismatch"}[it.checksum_ok]),
                ("Outputs", "\n".join(it.output_files) or "—")]
        html = "<table>" + "".join(
            f"<tr><td style='color:{theme.MUTED};padding-right:12px'>{k}</td>"
            f"<td>{html.escape(str(v)).replace(chr(10), '<br>')}</td></tr>"     # (names and links are shown as text)
            for k, v in rows) + "</table>"
        box = QMessageBox(self)
        box.setWindowTitle("Properties")
        box.setText(html)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        box.exec()
