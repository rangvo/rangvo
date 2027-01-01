"""Phase 145b: what the Player shows while nothing plays – "Continue watching": the films stopped in the middle, each with the
picture it was stopped at, and the next episode of a series seen to its end. One click goes on.

Looking whether the files are still there and taking the pictures happens in one thread (a sleeping disk or a memory stick that
is gone can take seconds)."""
from __future__ import annotations

import logging
import os
import threading
import time

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QLabel, QListView, QListWidget, QListWidgetItem, QMenu, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)
from shiboken6 import isValid

from .. import episodes, film_peek
from ..utils import CATEGORIES
from . import theme
from .empty_note import EmptyNote
from .seek_bar import clock

log = logging.getLogger(__name__)
MOST = 24                                    # cards shown
PIC = QSize(224, 126)
CARD = QSize(PIC.width() + 16, PIC.height() + 62)
ITEM, SHOT = Qt.UserRole, Qt.UserRole + 1


class _Card(QStyledItemDelegate):
    """The picture, how far it was seen, the name, what is left."""

    def sizeHint(self, _o, _i):  # noqa: N802
        return CARD

    def paint(self, p: QPainter, o, index):
        it, pix = index.data(ITEM), index.data(SHOT)
        r = o.rect.adjusted(8, 8, -8, -6)
        pic = QRect(r.topLeft(), PIC)
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        shape = QPainterPath()
        shape.addRoundedRect(pic, 6, 6)
        p.setClipPath(shape)
        p.fillRect(pic, QColor(theme.MEDIA_PANEL_2))
        if pix is not None:
            k = max(PIC.width() / pix.width(), PIC.height() / pix.height())
            w, h = round(pix.width() * k), round(pix.height() * k)
            p.drawPixmap(QRect(pic.center().x() - w // 2, pic.center().y() - h // 2, w, h), pix)
        else:
            theme.icon(it["icon"], theme.MUTED).paint(p, QRect(pic.center().x() - 18, pic.center().y() - 18, 36, 36))
        if it["dur"] and it["pos"]:
            bar = QRect(pic.left(), pic.bottom() - 3, pic.width(), 4)
            p.fillRect(bar, QColor(theme.MEDIA_BORDER))
            p.fillRect(QRect(bar.topLeft(), QSize(round(bar.width() * min(1.0, it["pos"] / it["dur"])), 4)),
                       QColor(theme.ACCENT))
        p.setClipping(False)
        on = bool(o.state & (QStyle.State_MouseOver | QStyle.State_HasFocus))
        if on:
            p.setPen(QColor(theme.ACCENT))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(pic, 6, 6)
        fm = QFontMetrics(o.font)
        p.setFont(o.font)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRect(r.left(), pic.bottom() + 6, r.width(), fm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(it["name"], Qt.ElideRight, r.width()))
        p.setPen(QColor(theme.MUTED))
        p.drawText(QRect(r.left(), pic.bottom() + 8 + fm.height(), r.width(), fm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   it["hint"])
        p.restore()


def _real_case(path: str) -> str:
    """The name as the disk has it (what was remembered before 29 Dec 2026 is in small letters on Windows)."""
    real = os.path.realpath(path)
    return real if os.path.normcase(real) == os.path.normcase(path) else path


def _under(path: str, folders) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    return any(p == f or p.startswith(f.rstrip("\\/") + os.sep) for f in folders)


def cards(entries: list[dict], halt: threading.Event | None = None) -> list[dict]:
    """(In a thread.) What can be gone on with: files that are there, web videos, next episodes."""
    out, seen = [], {os.path.normcase(e["src"]) for e in entries}
    for e in entries:
        if halt is not None and halt.is_set() or len(out) >= MOST:
            break
        src, web = e["src"], "://" in e["src"]
        tv = src.startswith("rangvo-tv://")                                # (a film of the TV provider)
        if web and not tv and not src.lower().startswith(("http://", "https://")):
            continue                                                       # (a disc: it may be another one now)
        if e["done"] and not e["pos"]:
            nxt = "" if web else episodes.next_of(src, CATEGORIES["Video"])
            if nxt and os.path.normcase(nxt) not in seen:
                seen.add(os.path.normcase(nxt))
                out.append({"src": nxt, "pos": 0.0, "dur": 0.0, "name": os.path.basename(nxt), "hint": "Next episode",
                            "icon": "movie-open-outline"})
            continue
        if not web and not os.path.isfile(src):
            continue
        if not web and os.path.normcase("A") == "a" and os.path.normcase(src) == src:       # (Windows, remembered long ago)
            src = _real_case(src)
            e = {**e, "src": src, "name": os.path.basename(src) if e["name"] == e["name"].lower() else e["name"]}
        song = os.path.splitext(src)[1].lower() in CATEGORIES["Music"]
        out.append({**e, "hint": f"{clock(e['dur'] - e['pos'])} left" if e["dur"] else "",
                    "icon": "television-classic" if tv else "web" if web else "music-note" if song else "movie-open-outline"})
    return out


class PlayerHome(QWidget):
    chosen = Signal(str)
    removed = Signal(str)
    open_files = Signal()
    resized = Signal(QSize)
    _found = Signal(int, object)                                           # (from the thread)
    _shot = Signal(int, str, object)

    def __init__(self, memory, parent=None):
        super().__init__(parent)
        self.memory = memory
        self._run = 0
        self._halt = threading.Event()
        self._pics: dict[tuple, QPixmap] = {}
        self._was = None
        self._thread: threading.Thread | None = None
        self._open = ""                                                    # the file whose picture is being taken
        self._gone: dict[str, float] = {}                                  # about to be deleted: not to be opened -> until when
        self.title = QLabel("Continue watching")
        f = self.title.font()
        f.setPointSizeF(f.pointSizeF() * 1.25)
        f.setBold(True)
        self.title.setFont(f)
        self.list = QListWidget()
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setUniformItemSizes(True)
        self.list.setSelectionMode(QAbstractItemView.NoSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setItemDelegate(_Card(self.list))
        self.list.setMouseTracking(True)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setStyleSheet("QListWidget { background: transparent; border: none; }")
        self.list.itemClicked.connect(lambda it: self.chosen.emit(it.data(ITEM)["src"]))
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.viewport().setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 8, 8)
        lay.addWidget(self.title)
        lay.addWidget(self.list, 1)
        self.note = EmptyNote(self.list, "play-circle-outline", "What you stop in the middle waits here", "Open files…",
                              self.open_files.emit)
        self._found.connect(self._fill)
        self._shot.connect(self._picture)
        self.title.hide()

    # ------------------------------------------------------------------ filling
    def look(self, again: bool = False) -> None:
        """Bring it up to date (only when something changed)."""
        self._gone = {p: t for p, t in self._gone.items() if t > time.monotonic()}
        entries = [e for e in self.memory.recent(MOST * 3) if "://" in e["src"] or not _under(e["src"], self._gone)]
        now = [(e["src"], round(e["pos"]), e["done"]) for e in entries]
        if now == self._was and not again:
            return
        self._was = now
        self._halt.set()
        self._halt = halt = threading.Event()
        self._run += 1
        self._thread = threading.Thread(target=self._work, args=(self._run, entries, halt), daemon=True, name="player-home")
        self._thread.start()

    def let_go(self, paths: list[str], timeout: float = 1.5) -> None:
        """These files are about to be deleted or moved: no picture is taken of them now (Windows can't delete an open file)."""
        for p in paths:
            self._gone[os.path.normcase(os.path.abspath(p))] = time.monotonic() + 20
        t = self._thread
        if t is not None and t.is_alive():
            self._halt.set()
            self._was = None
            if self._open and _under(self._open, self._gone):
                t.join(timeout)

    def _work(self, run: int, entries: list, halt: threading.Event) -> None:
        try:
            got = cards(entries, halt)
            if halt.is_set():
                return
            self._found.emit(run, got)
            for c in got:
                if halt.is_set():
                    return
                if c["icon"] != "movie-open-outline" or self._key(c) in self._pics:
                    continue
                self._open = c["src"]
                img = None if halt.is_set() else film_peek.one(c["src"], c["pos"] or 60.0, PIC.width() * 2)
                self._open = ""
                if img is not None and not halt.is_set():
                    self._shot.emit(run, c["src"], img)
        except RuntimeError:                                               # (the window was closed meanwhile)
            pass
        except Exception:  # noqa: BLE001 – (the page stays as it is)
            log.warning("continue watching", exc_info=True)

    @staticmethod
    def _key(c: dict) -> tuple:
        return c["src"], round(c["pos"])

    def _fill(self, run: int, got: list) -> None:
        if run != self._run or not isValid(self.list):
            return
        self.list.clear()
        for c in got:
            it = QListWidgetItem()
            it.setData(ITEM, c)
            it.setData(SHOT, self._pics.get(self._key(c)))
            it.setData(Qt.AccessibleTextRole, f"{c['name']}, {c['hint']}")
            it.setToolTip(c["name"])
            self.list.addItem(it)
        self._pics = {k: v for k, v in self._pics.items() if k in {self._key(c) for c in got}}
        self.title.setVisible(bool(got))
        self.note.look()

    def _picture(self, run: int, src: str, img) -> None:
        if run != self._run:
            return
        h, w, _c = img.shape
        pix = QPixmap.fromImage(QImage(img.data, w, h, w * 3, QImage.Format_RGB888).copy())
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(ITEM)["src"] == src:
                self._pics[self._key(it.data(ITEM))] = pix
                it.setData(SHOT, pix)

    def _menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        if it is None:
            return
        c = it.data(ITEM)
        m = QMenu(self)
        m.addAction(theme.icon("play"), "Continue" if c["pos"] else "Play", lambda: self.chosen.emit(c["src"]))
        if c["pos"]:
            m.addAction(theme.icon("close"), "Remove from this list", lambda: self.removed.emit(c["src"]))
        m.exec(self.list.viewport().mapToGlobal(pos))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resized.emit(e.size())

    def close_all(self) -> None:
        self._halt.set()
        self._run += 1
