"""A file dropped anywhere on a page belongs to the job of that page (30 Dec 2026).

Before, only a small box took it (9 % of Quick edit, 37 % of the Editor); beside it the main window looked at the file's type
alone and opened the Player, in the middle of someone's work. Now the page that is open is asked first, and it makes the file fit
its job (vtake.py: a logo or a page becomes a picture on the video, subtitles become captions; PDF Tools puts a picture on the page).
Only what truly has no use there opens nothing by itself: you stay, and the bar under the page offers where it would go."""
from __future__ import annotations

import os

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .. import vedit as ve
from .. import vtake
from ..formats import BOOK_EXTS, IMAGE_INPUT_EXTS
from . import theme

PROJECT = ".udpvideo"
WORDS = {"quick": "Drop to add the video to Quick edit", "editor": "Drop to add to this project",
         "convert": "Drop to add to the list"}
NAMES = {"quick": "Quick edit", "editor": "the Editor", "convert": "this list", "pdf": "PDF Tools", "images": "Images", "player": "the Player"}
_VIDEO, _SOUND, _PICTURE = ve.VIDEO_EXTS, ve.AUDIO_EXTS, ve.IMAGE_EXTS


def ext_of(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def usable(path: str, place: str) -> bool:
    """Can this place use the file? A kind Rangvo doesn't know is tried (FFmpeg reads far more than any list names)."""
    e = ext_of(path)
    if place == "player":
        return e == ".gif" or os.path.isdir(path) or e not in BOOK_EXTS and e not in IMAGE_INPUT_EXTS and \
            vtake.kind(path) not in ("look", "timeline") and e != PROJECT
    if place == "pdf":
        return e not in _VIDEO | _SOUND | vtake.SUBTITLES | vtake.LOOKS | {PROJECT}
    if e == PROJECT or vtake.kind(path) in ("subtitles", "look", "timeline"):
        return place == "editor"
    if e in _VIDEO | _SOUND:                             # (a song on Quick edit: its music)
        return True
    if place == "editor" and vtake.kind(path) == "picture":
        return True
    if place == "quick" and (e in _PICTURE or e in (".gif", ".svg") or e in IMAGE_INPUT_EXTS):
        return False
    if e in _PICTURE or e == ".gif":
        return True
    if place == "convert" and e in IMAGE_INPUT_EXTS and e != ".pdf":
        return True
    return bool(e) and e not in BOOK_EXTS and e not in IMAGE_INPUT_EXTS


def split(files: list[str], place: str) -> tuple[list[str], list[str]]:
    """(what the place can use, the rest). A folder counts as the videos, sounds and pictures lying in it."""
    mine, rest = [], []
    for f in files:
        if os.path.isdir(f):
            try:
                inside = sorted(os.path.join(f, n) for n in os.listdir(f))
            except OSError:
                inside = []
            good = [p for p in inside if ext_of(p) in _VIDEO | _SOUND | _PICTURE and usable(p, place) and os.path.isfile(p)]
            mine += good
            if not good:
                rest.append(f)
        else:
            (mine if usable(f, place) else rest).append(f)
    return mine, rest


def files_in(md) -> list[str]:
    """The files of a drag that a page may take. Torrents and web links stay with the main window (Add download)."""
    files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()] if md.hasUrls() else []
    return [] if any(ext_of(f) == ".torrent" for f in files) else files


def words(files, place: str, on_video: bool = False) -> str:
    """What the frame says while the files are over the page: what will happen with them."""
    kinds = {vtake.kind(f) for f in files}
    exts = {ext_of(f) for f in files}
    if files and place == "editor":
        if on_video and all(e in _PICTURE or k == "picture" for e, k in ((ext_of(f), vtake.kind(f)) for f in files)):
            return "Drop to put it on the video, just here"
        if kinds == {"subtitles"}:
            return "Drop to make captions of it"
        if kinds == {"look"}:
            return "Drop to give the video these colours"
        if exts == {PROJECT} or kinds == {"timeline"}:
            return "Drop to open this project"
    if files and place == "quick" and exts <= _SOUND:
        return "Drop to use it as the music"
    return WORDS[place]


def other_words(rest: list[str], place: str) -> tuple[str, str]:
    """(what the bar says, what its button says – "" = no button) about files the place can't use."""
    if len(rest) > 1:
        return f"{len(rest)} of these files can't be used in {NAMES[place]}", ""
    name = os.path.basename(rest[0].rstrip("/\\"))
    if len(name) > 48:
        name = name[:30] + "…" + name[-14:]
    e = ext_of(rest[0])
    if os.path.isdir(rest[0]):
        return f"{name}: no video, sound or picture lies in this folder", ""
    if place == "player" and e in vtake.SUBTITLES:
        return f"{name}: open its film first, then drop the subtitles on it", ""
    if place == "quick" and usable(rest[0], "editor"):
        return f"{name} goes on the video in the Editor", "Open in the Editor"
    button = "Play it" if e in _VIDEO | _SOUND else "Open the PDF" if e == ".pdf" else "Read it" if e in BOOK_EXTS else "Open in Images" if e in IMAGE_INPUT_EXTS else ""
    return f"{name} can't be used in {NAMES[place]}", button


class DropFrame(QWidget):
    """The frame around the page while a file is over it: anywhere is right. The mouse goes through it."""

    def __init__(self, page: QWidget):
        super().__init__(page)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.text = ""
        self.leaving = QTimer(self, singleShot=True, interval=120)      # (between two parts of the page: no flicker)
        self.leaving.timeout.connect(self.hide)
        self.hide()

    def over(self, text: str) -> None:
        self.leaving.stop()
        self.text = text
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()
        self.update()

    def left(self) -> None:
        self.leaving.start()

    def done(self) -> None:
        self.leaving.stop()
        self.hide()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        veil = QColor(theme.BG)
        veil.setAlpha(110)
        p.fillRect(self.rect(), veil)
        p.setPen(QPen(QColor(theme.ACCENT), 2, Qt.DashLine))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(5, 5, -5, -5), 12, 12)
        f = self.font()
        f.setPointSizeF(f.pointSizeF() + 3)
        f.setBold(True)
        p.setFont(f)
        w = p.fontMetrics().horizontalAdvance(self.text) + 48
        box = QRectF((self.width() - w) / 2, self.height() / 2 - 24, w, 48)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT))
        p.drawRoundedRect(box, 12, 12)
        p.setPen(QColor(theme.ON_ACCENT))
        p.drawText(box, Qt.AlignCenter, self.text)
