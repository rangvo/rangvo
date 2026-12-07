"""Choose which files of a torrent to download (Phase 51).

Opens by itself when a torrent with several files has its file list (straight away for a .torrent file, after the
"Fetching metadata…" step for a magnet link) – nothing is downloaded until you choose – and any time later from the
right-click menu (Choose files…). The files as a folder tree with tick boxes (a folder ticks / unticks everything in
it), sizes and types; quick choices (All, None, Only video & audio, The biggest file), a filter box, the size of your
choice against the free space on the drive. Unticking a file that is already downloaded doesn't delete it – it is
just not fetched any more.
"""
from __future__ import annotations

import os
import shutil

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPushButton, QTreeWidget, QTreeWidgetItem, QTreeWidgetItemIterator, QVBoxLayout)

from ..utils import CATEGORIES, human_size
from . import theme

ROLE_INDEX = Qt.UserRole + 1          # the file's index in the torrent (files only; folders have none)


def _kind(path: str) -> tuple[str, str]:
    ext = os.path.splitext(path)[1].lower()
    if ext in (".iso", ".img", ".dmg", ".vhd", ".vhdx", ".vmdk"):
        return "Disc image", "disc"
    for cat, ic in (("Video", "movie-open-outline"), ("Music", "music-note"), ("Images", "image-outline"),
                    ("eBooks", "book-open-page-variant-outline"), ("Documents", "file-document-outline"),
                    ("Compressed", "zip-box-outline"), ("Programs", "application-outline")):
        if ext in CATEGORIES.get(cat, set()):
            return cat, ic
    if ext in (".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"):
        return "Subtitles", "subtitles-outline"
    if ext in (".nfo", ".txt"):
        return "Text", "text-box-outline"
    return (ext[1:].upper() if ext else "File"), "file-outline"


class TorrentFilesDialog(QDialog):
    chosen = Signal(list)              # [bool] per file

    def __init__(self, item, parent=None):
        super().__init__(parent)
        self.item = item
        self.files = list(item.torrent_files or [])
        self.real = [i for i, f in enumerate(self.files) if not f.get("pad")]   # (padding files are not shown)
        name = item.filename or "Torrent"
        self.setWindowTitle(f"Choose files – {name}")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        total = sum(int(self.files[i].get("size", 0)) for i in self.real)
        head = QLabel(f"<b>{_esc(name)}</b><br><span style='color:{theme.MUTED}'>{len(self.real)} files · "
                      f"{human_size(total)}. Tick the ones you want – only those are downloaded.</span>")
        head.setWordWrap(True)
        lay.addWidget(head)

        quick = QHBoxLayout()
        for text, ic, fn in (("All", "checkbox-multiple-marked-outline", self.select_all),
                             ("None", "checkbox-multiple-blank-outline", self.select_none),
                             ("Only video && audio", "movie-open-outline", self.select_media),
                             ("The biggest file", "arrow-expand-all", self.select_biggest)):
            b = QPushButton(theme.icon(ic), text)
            b.clicked.connect(fn)
            quick.addWidget(b)
        quick.addStretch()
        self.filter = QLineEdit(placeholderText="Filter by name…")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._filter)
        quick.addWidget(self.filter)
        lay.addLayout(quick)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Size", "Type"])
        self.tree.setUniformRowHeights(True)
        h = self.tree.header()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        lay.addWidget(self.tree, 1)
        self._build()
        self.tree.itemChanged.connect(lambda *_: self._update())

        self.summary = QLabel()
        lay.addWidget(self.summary)
        note = QLabel("Unticking a file that is already downloaded doesn't delete it – it is just not fetched any more.",
                      objectName="hint")
        note.setWordWrap(True)
        lay.addWidget(note)
        bb = QDialogButtonBox()
        self.ok = bb.addButton("Download the ticked files", QDialogButtonBox.AcceptRole)
        self.ok.setObjectName("primary")
        bb.addButton("Later", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._update()

    # ------------------------------------------------------------------ the tree
    def _build(self):
        wanted = list(self.item.file_wanted or [])
        if len(wanted) != len(self.files) or not any(wanted):
            wanted = [True] * len(self.files)
        folders: dict[tuple, QTreeWidgetItem] = {}
        self.tree.blockSignals(True)
        real = [self.files[k] for k in self.real]
        for i in self.real:
            f = self.files[i]
            parts = [p for p in str(f.get("path", "")).replace("\\", "/").split("/") if p]
            if len(parts) > 1 and len(real) > 1 and all(
                    str(g.get("path", "")).replace("\\", "/").split("/")[0] == parts[0] for g in real):
                parts = parts[1:]                                   # (the torrent's own top folder: not repeated)
            parent = self.tree.invisibleRootItem()
            for depth in range(len(parts) - 1):
                key = tuple(parts[:depth + 1])
                if key not in folders:
                    node = QTreeWidgetItem([parts[depth], "", "Folder"])
                    node.setIcon(0, theme.icon("folder-outline", theme.MUTED))
                    node.setFlags(node.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
                    node.setCheckState(0, Qt.Checked)
                    parent.addChild(node)
                    folders[key] = node
                parent = folders[key]
            kind, ic = _kind(parts[-1] if parts else "")
            leaf = QTreeWidgetItem([parts[-1] if parts else f"file {i + 1}", human_size(int(f.get("size", 0))), kind])
            leaf.setIcon(0, theme.icon(ic, theme.MUTED))
            leaf.setData(0, ROLE_INDEX, i)
            leaf.setData(1, Qt.UserRole, int(f.get("size", 0)))
            leaf.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            leaf.setFlags(leaf.flags() | Qt.ItemIsUserCheckable)
            leaf.setCheckState(0, Qt.Checked if wanted[i] else Qt.Unchecked)
            leaf.setToolTip(0, str(f.get("path", "")))
            parent.addChild(leaf)
        for node in folders.values():                             # folder sizes
            node.setText(1, human_size(sum(self._leaf_size(c) for c in self._leaves(node))))
            node.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
        self.tree.blockSignals(False)
        self.tree.expandToDepth(0)

    @staticmethod
    def _leaf_size(leaf) -> int:
        return int(leaf.data(1, Qt.UserRole) or 0)

    def _leaves(self, root=None):
        out = []
        it = QTreeWidgetItemIterator(self.tree) if root is None else None
        if root is not None:
            stack = [root]
            while stack:
                n = stack.pop()
                if n.data(0, ROLE_INDEX) is not None:
                    out.append(n)
                stack.extend(n.child(k) for k in range(n.childCount()))
            return out
        while it.value():
            n = it.value()
            if n.data(0, ROLE_INDEX) is not None:
                out.append(n)
            it += 1
        return out

    # ------------------------------------------------------------------ choices
    def wanted(self) -> list[bool]:
        out = [False] * len(self.files)
        for leaf in self._leaves():
            out[int(leaf.data(0, ROLE_INDEX))] = leaf.checkState(0) == Qt.Checked
        return out

    def _set(self, pick):
        self.tree.blockSignals(True)
        for leaf in self._leaves():
            i = int(leaf.data(0, ROLE_INDEX))
            leaf.setCheckState(0, Qt.Checked if pick(i, self.files[i]) else Qt.Unchecked)
        self.tree.blockSignals(False)
        self._refresh_folders()
        self._update()

    def _refresh_folders(self):
        # (signals were blocked: let every folder recompute its tick from its files)
        it = QTreeWidgetItemIterator(self.tree)
        folders = []
        while it.value():
            n = it.value()
            if n.data(0, ROLE_INDEX) is None:
                folders.append(n)
            it += 1
        self.tree.blockSignals(True)
        for node in reversed(folders):
            leaves = self._leaves(node)
            on = sum(1 for lf in leaves if lf.checkState(0) == Qt.Checked)
            node.setCheckState(0, Qt.Checked if on == len(leaves) else Qt.Unchecked if on == 0 else
                               Qt.PartiallyChecked)
        self.tree.blockSignals(False)

    def select_all(self):
        self._set(lambda i, f: True)

    def select_none(self):
        self._set(lambda i, f: False)

    def select_media(self):
        media = CATEGORIES["Video"] | CATEGORIES["Music"]
        self._set(lambda i, f: os.path.splitext(str(f.get("path", "")))[1].lower() in media)

    def select_biggest(self):
        if not self.real:
            return
        big = max(self.real, key=lambda k: int(self.files[k].get("size", 0)))
        self._set(lambda i, f: i == big)

    def _filter(self, text: str):
        text = text.strip().lower()
        for leaf in self._leaves():
            leaf.setHidden(bool(text) and text not in leaf.text(0).lower())
        it = QTreeWidgetItemIterator(self.tree)
        folders = []
        while it.value():
            n = it.value()
            if n.data(0, ROLE_INDEX) is None:
                folders.append(n)
            it += 1
        for node in reversed(folders):
            node.setHidden(all(node.child(k).isHidden() for k in range(node.childCount())))
            if text:
                node.setExpanded(True)

    def _update(self):
        w = self.wanted()
        n = sum(w)
        size = sum(int(f.get("size", 0)) for f, on in zip(self.files, w) if on)
        total = sum(int(self.files[i].get("size", 0)) for i in self.real)
        free = self._free()
        txt = f"<b>{n} of {len(self.real)} files</b> · {human_size(size)} of {human_size(total)}"
        if free is not None:
            short = size > free
            colour = theme.ERR if short else theme.MUTED
            txt += (f" &nbsp;·&nbsp; <span style='color:{colour}'>free on the drive: {human_size(free)}"
                    + (" – not enough room" if short else "") + "</span>")
        self.summary.setText(txt)
        self.ok.setEnabled(n > 0)

    def _free(self):
        folder = self.item.save_dir
        while folder and not os.path.isdir(folder):
            parent = os.path.dirname(folder)
            folder = "" if parent == folder else parent
        try:
            return shutil.disk_usage(folder).free if folder else None
        except OSError:
            return None

    def _accept(self):
        w = self.wanted()
        if any(w):
            self.chosen.emit(w)
            self.accept()


def _esc(s: str) -> str:
    import html
    return html.escape(s or "")
