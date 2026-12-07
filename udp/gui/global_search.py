"""Find your files – a command-palette search over your own downloads and Library (Phase 43).

Opened with Ctrl+Shift+F. Type a few words; results from your download history and your Library appear live, each
with the same "Act on this file" verbs as everywhere else (right-click, or Enter / double-click to open it in the
tool that handles it). It searches your own records only – nothing leaves the machine.
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QVBoxLayout)

from . import theme
from .file_actions import add_file_actions
from .files import _missing
from ..search_index import find

_ICONS = [((".pdf",), "file-pdf-box"),
          ((".epub", ".mobi", ".azw", ".azw3", ".fb2", ".djvu", ".djv", ".cbz", ".cbr"), "book-open-page-variant"),
          ((".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v", ".mpg", ".ts"), "movie-outline"),
          ((".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma"), "music-note-outline"),
          ((".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".tif", ".tiff", ".heic"), "image-outline"),
          ((".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".zst"), "zip-box-outline")]


def _icon_name(path: str, source: str) -> str:
    ext = os.path.splitext(path or "")[1].lower()
    for exts, name in _ICONS:
        if ext in exts:
            return name
    return "book-outline" if source == "Library" else "file-outline"


def _elide(s: str, n: int = 80) -> str:
    s = (s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


class GlobalSearch(QDialog):
    def __init__(self, parent, manager, library, open_fn, goto):
        super().__init__(parent)
        self.m, self.lib, self.open_fn, self.goto = manager, library, open_fn, goto
        self.setWindowTitle("Find your files")
        self.setModal(True)
        self.resize(660, 500)
        self.box = QLineEdit(placeholderText="Search your downloads and library…   (name, author, link)")
        self.box.setClearButtonEnabled(True)
        self.box.textChanged.connect(self._search)
        self.box.returnPressed.connect(lambda: self._open())
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.itemActivated.connect(self._open)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.hint = QLabel("Type to search across your download history and your Library.", objectName="hint")
        self.hint.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.addWidget(self.box)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.hint)
        self.box.setFocus()
        self._hits: list = []

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Down and self.box.hasFocus() and self.list.count():
            self.list.setCurrentRow(0)
            self.list.setFocus()
            return
        super().keyPressEvent(e)

    def _search(self, text):
        try:
            self._hits = find(text, self.m.list_items(), self.lib.all())
        except Exception:  # noqa: BLE001 - a search box must never crash the app
            self._hits = []
        self.list.clear()
        for h in self._hits:
            tag = h.source if (h.source == "Library" or h.status == "completed") else f"{h.source} · {h.status}"
            it = QListWidgetItem(theme.icon(_icon_name(h.path, h.source)),
                                 f"{h.title}\n{_elide(h.subtitle)}   —   {tag}")
            it.setData(Qt.UserRole, h)
            it.setToolTip(f"{h.title}\n{h.path or h.subtitle}\n{h.source}"
                          + ("" if h.exists or not h.path else "  (file no longer there)"))
            self.list.addItem(it)
        self.hint.setText(f"{len(self._hits)} result(s)" if text.strip()
                          else "Type to search across your download history and your Library.")

    def _current(self):
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _open(self, item=None):
        h = (item.data(Qt.UserRole) if item else None) or self._current()
        if h is None and self._hits:
            h = self._hits[0]
        if h is None:
            return
        if h.path and h.exists:
            self.open_fn(h.path, "")
            self.accept()
        elif h.source == "Download":
            self.goto("downloads")                       # not finished yet – show it on the Downloads page
            self.accept()
        else:
            _missing(self, h.path)

    def _menu(self, pos):
        h = self._current()
        if not h or not (h.path and h.exists):
            return
        m = QMenu(self)
        add_file_actions(m, lambda p, w: (self.open_fn(p, w), self.accept()), h.path, parent=self)
        m.exec(self.list.viewport().mapToGlobal(pos))
