"""Phase 142 step 2: the rows of the Downloads list (drawn first, the owner's yes of 27 Dec 2026).

* `PlaylistRow` – one row for all videos of a playlist; its arrow opens them.
* `DetailsRow` + `DetailsBox` – what a video's arrow opens:
  larger picture, length, quality, folder, Play / Show in folder / Edit.
* `NameCell` – arrow, small picture, name, and under it the website, length and quality.
* `Pictures` – makes and loads the pictures one after another off the window's thread, only for rows that are seen.

Colours, buttons and borders are the skin's own (theme.py); nothing here adds one."""
from __future__ import annotations

import logging
import os
import queue
import threading
from collections import OrderedDict

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPixmap, QColor, QIcon
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStyle, QStyledItemDelegate,
                               QStyleOptionViewItem, QToolTip, QVBoxLayout, QWidget)
from shiboken6 import isValid

from .. import row_pics, sources
from ..models import DownloadItem
from . import theme

log = logging.getLogger(__name__)

ROW_H, DETAILS_H = 48, 150
PIC = QSize(64, 36)
BIG = QSize(240, 135)
INDENT, ARROW, GAP = 30, 16, 8
SMALL_PT = 8.5
LEVEL_ROLE, ARROW_ROLE = Qt.UserRole + 1, Qt.UserRole + 2         # 0 / 1; "" | "right" | "down"


def is_video(it) -> bool:
    return it.category == "Video" and it.kind in ("media", "http")


# ------------------------------------------------------------------ rows that aren't one download
class PlaylistRow(DownloadItem):
    """All videos of one playlist as one row. It lives in the list only: never saved, never known to the manager."""

    def __init__(self, first: DownloadItem):
        super().__init__(url=first.playlist_url or first.url, id="playlist:" + first.playlist_id, kind="playlist",
                         category="Video")
        self.filename = first.playlist_title
        self.page_url = self.url
        self.kids: list[DownloadItem] = []
        self.done = self.bad = 0

    def sync(self) -> None:
        kids, states = self.kids, [k.status for k in self.kids]
        self.done, self.bad = states.count("completed"), states.count("failed")
        self.status = next((s for s in ("downloading", "processing", "queued", "paused", "failed") if s in states), "completed")
        self.downloaded = sum((k.size or k.downloaded) if k.status == "completed" else k.downloaded for k in kids)
        # (the whole size only once the site has told it for every video: a guess would be a wrong number)
        self.size = sum(k.size for k in kids) if all(k.size for k in kids) else None
        self.created_at = min(k.created_at for k in kids)
        self.save_dir, self.source = kids[0].save_dir, kids[0].source
        self.queue = kids[0].queue

    @property
    def progress(self) -> float:
        return sum(k.progress for k in self.kids) / len(self.kids) if self.kids else 0.0

    @property
    def path(self) -> str:
        return ""

    @property
    def count_text(self) -> str:
        return f"{self.done} of {len(self.kids)}"


class DetailsRow(DownloadItem):
    """The opened details under a video's row (`of`)."""

    def __init__(self, of: DownloadItem):
        super().__init__(url="", id="details:" + of.id, kind="details", status="completed", created_at=of.created_at)
        self.of = of


def videos_text(n: int) -> str:
    return f"{n} video" if n == 1 else f"{n} videos"


def under_name(it, level: int = 0) -> str:
    """The quiet line under a name (the website stands before it, with its badge)."""
    if it.kind == "playlist":
        return f"Playlist  ·  {videos_text(len(it.kids))}"
    parts = [row_pics.length_text(it.duration), row_pics.quality_text(it.width, it.height)]
    return "  ·  ".join(p for p in parts if p)


def eta_words(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return ""
    s = int(seconds)
    if s >= 3600:
        return f"{s // 3600} h {s % 3600 // 60:02d} min left"
    return f"{round(s / 60)} min left" if s >= 90 else f"{s} s left"


# ------------------------------------------------------------------ pictures
class Pictures(QObject):
    """One quiet thread: `want()` from a paint costs nothing, the picture arrives with `ready`."""
    ready = Signal(str)                     # the download's id
    _made = Signal(str, str, object, object)
    KEEP = 300

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.m = manager
        self.small: OrderedDict[str, QPixmap] = OrderedDict()
        self.tried: dict[str, tuple] = {}
        self._jobs: queue.LifoQueue = queue.LifoQueue()              # (the rows seen last come first)
        self._thread: threading.Thread | None = None
        self._made.connect(self._arrived)

    @staticmethod
    def _state(it) -> tuple:
        return (it.status == "completed", bool(it.thumb_url), it.filename if it.status == "completed" else "")

    def get(self, it) -> QPixmap | None:
        of = it.kids[0] if it.kind == "playlist" else it
        pm = self.small.get(of.id)
        if pm is not None:
            self.small.move_to_end(of.id)
        missing_facts = of.status == "completed" and not (of.duration and of.height)
        if (pm is None or missing_facts) and is_video(of) and self.tried.get(of.id) != self._state(of) and \
                (of.thumb_url or of.status == "completed"):
            self.tried[of.id] = self._state(of)
            self._jobs.put((next(_COUNT), of))
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=_picture_thread, args=(self, self._jobs, self.m.settings), daemon=True,
                                                name="row-pictures")
                self._thread.start()
        return pm

    def _arrived(self, item_id: str, _path: str, image, facts) -> None:
        if image is not None:
            self.small[item_id] = QPixmap.fromImage(image)
            while len(self.small) > self.KEEP:
                old, _pm = self.small.popitem(last=False)
                self.tried.pop(old, None)                            # (seen again: loaded again)
        if facts:
            self.m.set_facts(item_id, facts)
        if image is not None or facts:
            self.ready.emit(item_id)

    def forget(self, ids: set) -> None:
        """Only what is still in the list is kept."""
        for d in (self.small, self.tried):
            for k in [k for k in d if k not in ids]:
                d.pop(k, None)


def _counter():
    n = 0
    while True:
        n += 1
        yield n


_COUNT = _counter()


def _picture_thread(owner: Pictures, jobs: queue.LifoQueue, settings) -> None:
    while True:
        try:
            _n, it = jobs.get(timeout=5)
        except queue.Empty:
            if not isValid(owner):
                return
            continue
        path, facts, image = "", {}, None
        try:
            path, facts = row_pics.work(it, settings)
            if path:
                big = QImage(path)
                if not big.isNull():
                    image = fill(big, PIC * 3)
        except Exception:  # noqa: BLE001 – a row without a picture shows its icon
            log.info("a row's picture failed", exc_info=True)
        if not isValid(owner):
            return
        try:
            owner._made.emit(it.id, path, image, facts)
        except RuntimeError:                         # (the window closed this very moment)
            return


def fill(im: QImage, size: QSize) -> QImage:
    """The middle of a picture, filling `size`."""
    s = im.scaled(size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    return s.copy(QRect(QPoint((s.width() - size.width()) // 2, (s.height() - size.height()) // 2), size))


# ------------------------------------------------------------------ the first cell
class NameCell(QStyledItemDelegate):
    def __init__(self, view, pictures: Pictures, badge, cat_icons: dict):
        super().__init__(view)
        self.pictures, self.badge, self.cat_icons = pictures, badge, cat_icons

    @staticmethod
    def arrow_rect(cell: QRect, level: int) -> QRect:
        """Where a click opens or closes the row: the arrow with some room around it, the row's whole height."""
        return QRect(cell.x() + level * INDENT, cell.y(), GAP + ARROW + 8, cell.height())

    def sizeHint(self, option, index):
        return QSize(200, ROW_H)

    def paint(self, p, option, index):
        o = QStyleOptionViewItem(option)
        self.initStyleOption(o, index)
        name, o.text, o.icon = o.text, "", QIcon()
        style = o.widget.style()
        style.drawControl(QStyle.CE_ItemViewItem, o, p, o.widget)
        it = index.data(Qt.UserRole)
        if it is None or it.kind == "details":
            return
        level, arrow = index.data(LEVEL_ROLE) or 0, index.data(ARROW_ROLE)
        r = option.rect
        cy = r.center().y()
        x = r.x() + GAP + level * INDENT
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if arrow:
            theme.icon("chevron-" + arrow, theme.MUTED).paint(p, QRect(x, cy - ARROW // 2, ARROW, ARROW))
        x += ARROW + 8
        box = QRect(QPoint(x, cy - PIC.height() // 2 + 1), PIC)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(box), 4, 4)
        pm = self.pictures.get(it) if it.kind == "playlist" or is_video(it) else None
        if pm is not None:
            p.setClipPath(shape, Qt.IntersectClip)
            p.drawPixmap(box, pm)
            p.setClipping(False)
        else:
            p.fillPath(shape, QColor(theme.PANEL_2))
            theme.icon(self.cat_icons.get(it.category, "file-outline"), theme.MUTED).paint(
                p, QRect(box.center().x() - 9, cy - 9, 20, 20))
        p.setClipRect(r)
        x = box.right() + 13
        w = r.right() - x - 6
        font = QFont(o.font)
        p.setFont(font)
        p.setPen(QColor(theme.SEL_TEXT if o.state & QStyle.State_Selected else theme.TEXT))
        if level and it.playlist_index and not name.startswith(f"{it.playlist_index:02d}"):
            name = f"{it.playlist_index:02d}  {name}"
        p.drawText(QRect(x, cy - 20, w, 20), Qt.AlignVCenter | Qt.TextSingleLine,
                   QFontMetrics(font).elidedText(name, Qt.ElideMiddle, w))
        under = under_name(it, level)
        if not level:
            of = sources.origin(it)
            self.badge(it).paint(p, QRect(x, cy + 3, 14, 14))
            x, w = x + 20, w - 20
            under = "  ·  ".join(t for t in (of.name, under) if t)
        font.setPointSizeF(SMALL_PT)
        p.setFont(font)
        p.setPen(QColor(theme.MUTED))
        p.drawText(QRect(x, cy + 1, w, 18), Qt.AlignVCenter | Qt.TextSingleLine,
                   QFontMetrics(font).elidedText(under, Qt.ElideRight, w))
        p.restore()

    def helpEvent(self, event, view, option, index):
        arrow = index.data(ARROW_ROLE)
        if arrow and self.arrow_rect(option.rect, index.data(LEVEL_ROLE) or 0).contains(event.pos()):
            it = index.data(Qt.UserRole)
            what = ("the videos" if it.kind == "playlist" else "the details")
            QToolTip.showText(event.globalPos(), f"Close {what} (←)" if arrow == "down" else f"Show {what} (→)", view)
            return True
        return super().helpEvent(event, view, option, index)


# ------------------------------------------------------------------ the opened details
class OneLine(QLabel):
    """One line that is shortened in the middle instead of making the window wider."""

    def __init__(self, text: str = "", **kw):
        super().__init__(**kw)
        self.full = text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.say(text)

    def say(self, text: str) -> None:
        self.full = text
        self._fit()

    setText = say                                    # (for code that treats it as any label)

    def _fit(self) -> None:
        short = self.fontMetrics().elidedText(self.full, Qt.ElideMiddle, max(40, self.width()))
        super().setText(short)
        self.setToolTip(self.full if short != self.full else "")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()


class DetailsBox(QWidget):
    play = Signal(object)
    folder = Signal(object)
    edit = Signal(object)

    def __init__(self, it: DownloadItem, level: int = 0, parent=None):
        super().__init__(parent)
        self.it = it
        self._pic_seen = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(56 + level * INDENT, 2, 16, 12)
        lay.setSpacing(18)
        self.pic = QLabel()
        self.pic.setFixedSize(BIG)
        self.pic.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.pic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 2, 0, 0)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(1, 1)
        self.lines: dict[str, OneLine] = {}
        for n, name in enumerate(("Length", "Quality", "Folder")):
            label = QLabel(name)
            label.setStyleSheet(f"color: {theme.MUTED};")
            grid.addWidget(label, n, 0)
            self.lines[name] = OneLine()
            grid.addWidget(self.lines[name], n, 1)
        col.addLayout(grid)
        col.addStretch()
        row = QHBoxLayout()
        row.setSpacing(8)
        self.play_b = QPushButton(theme.icon("play"), "Play")
        self.folder_b = QPushButton(theme.icon("folder-open-outline"), "Show in folder")
        self.edit_b = QPushButton(theme.icon("content-cut"), "Edit")
        for b, sig in ((self.play_b, self.play), (self.folder_b, self.folder), (self.edit_b, self.edit)):
            b.clicked.connect(lambda _c=False, s=sig: s.emit(self.it))
            row.addWidget(b)
        row.addStretch()
        col.addLayout(row)
        lay.addLayout(col, 1)
        self.show_now(False)

    def show_now(self, there: bool) -> None:
        """`there`: the finished file is on the disk."""
        it = self.it
        self.lines["Length"].say(row_pics.length_words(it.duration) or "Not known yet")
        ext = os.path.splitext(it.filename or "")[1][1:].upper()
        size = f"{it.width} × {it.height}" if it.width and it.height else ""
        self.lines["Quality"].say("  ·  ".join(t for t in (row_pics.quality_text(it.width, it.height), size, ext) if t)
                                  or "Not known yet")
        self.lines["Folder"].say(it.save_dir or "Not known yet")
        going = it.status in ("downloading", "paused")
        self.play_b.setEnabled(there or going)
        self.play_b.setToolTip("Play in Rangvo" if there else "Play while it downloads" if going else "")
        self.folder_b.setEnabled(bool(it.save_dir))
        self.edit_b.setEnabled(there)
        self.edit_b.setToolTip("Edit this video" if there else "Ready once the video is finished")
        self._picture()

    def _picture(self) -> None:
        f = row_pics.picture_file(self.it.id)
        try:
            stamp = (f.stat().st_mtime_ns, theme.SKIN)
        except OSError:
            stamp = ("none", theme.SKIN)
        if stamp == self._pic_seen:
            return
        self._pic_seen = stamp
        k = 2 if self.devicePixelRatioF() <= 2 else 3
        size = BIG * k
        pm = QPixmap(size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0, 0, size.width(), size.height()), 6 * k, 6 * k)
        im = QImage(str(f)) if stamp[0] != "none" else QImage()
        if im.isNull():
            p.fillPath(shape, QColor(theme.PANEL_2))
            s = 32 * k
            theme.icon("movie-open-outline", theme.MUTED).paint(p, QRect((size.width() - s) // 2, (size.height() - s) // 2, s, s))
        else:                                        # (the whole picture: an upright video keeps its shape, on pure grey)
            p.setClipPath(shape)
            p.fillRect(pm.rect(), QColor(theme.MEDIA_BG))
            s = im.size().scaled(size, Qt.KeepAspectRatio)
            if abs(s.width() - size.width()) < 6 * k and abs(s.height() - size.height()) < 6 * k:
                s = size
            p.drawImage(QRect(QPoint((size.width() - s.width()) // 2, (size.height() - s.height()) // 2), s), im)
        p.end()
        pm.setDevicePixelRatio(k)
        self.pic.setPixmap(pm)
