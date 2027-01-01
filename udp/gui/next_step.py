"""Phase 93 – the next step: when something is ready (a download, a recording), one slim bar under the page says
so and offers what people usually do next with that kind of file – a video: Make a Short · Make it look good · Edit
in the Editor; a scanned PDF: Make it searchable; a book: Read it … – so the tools feel like one app, not ten.

It never opens anything by itself, goes away on its own after a while (or with ✕), and can be switched off
(Settings field `next_steps`). The verbs are the ones `MainWindow.open_file_in_app` already knows."""
from __future__ import annotations

import os

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QToolButton

from ..formats import BOOK_EXTS
from ..utils import CATEGORIES
from . import theme

SHOW_MS = 45_000


def _scanned_pdf(path: str) -> bool:
    try:
        import pymupdf
        from ..ocr import page_needs_ocr
        with pymupdf.open(path) as d:
            n = min(3, d.page_count)
            return n > 0 and sum(page_needs_ocr(d[i]) for i in range(n)) >= max(1, n // 2 + n % 2)
    except Exception:  # noqa: BLE001
        return False


def steps_for(path: str, how: str = "download", skip=()) -> list[tuple[str, str, str]]:
    """[(label, icon, where)] – the usual next steps for this file, best first (at most three)."""
    ext = os.path.splitext(path or "")[1].lower()
    out: list[tuple[str, str, str]] = []
    if ext in CATEGORIES["Video"]:
        if how == "recording":
            out += [("Cut the pauses", "content-cut", "quick:talk"), ("Make it look good", "auto-fix", "quick:look")]
        elif how == "saved":
            out.append(("Play", "play-circle-outline", "player"))
        else:
            out += [("Make a Short", "cellphone", "quick:short"), ("Make it look good", "auto-fix", "quick:look")]
        out.append(("Edit in the Editor", "movie-open-edit-outline", "editor"))
    elif ext in CATEGORIES["Music"]:
        out += [("Play", "play-circle-outline", "player"), ("Convert", "swap-horizontal-bold", "convert")]
    elif ext == ".pdf":
        if _scanned_pdf(path):
            out.append(("Make it searchable", "text-recognition", "pdf:ocr"))
        out += [("Read", "book-open-variant", "library"), ("Edit in PDF Tools", "file-pdf-box", "pdf:edit")]
    elif ext in BOOK_EXTS:
        out.append(("Read", "book-open-variant", "library"))
    elif ext in CATEGORIES["Images"]:
        out += [("Crop or edit the page", "crop", "pdf:edit"), ("Enhance", "auto-fix", "images:enhance"),
                ("Convert", "image-edit-outline", "images")]
    return [s for s in out if s[2] not in skip][:3]


class NextStepBar(QFrame):
    def __init__(self, open_fn, parent=None):
        super().__init__(parent, objectName="infoBar")
        self.open_fn = open_fn
        self.path = ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 5, 6, 5)
        self.text = QLabel("")
        lay.addWidget(self.text, 1)
        self.buttons: list[QPushButton] = []
        for _ in range(3):
            b = QPushButton()
            b.clicked.connect(lambda _c=False, b=b: self._go(b.property("where")))
            lay.addWidget(b)
            self.buttons.append(b)
        close = QToolButton(icon=theme.icon("close"))
        close.setAutoRaise(True)
        close.setToolTip("Close")
        close.clicked.connect(self.hide)
        lay.addWidget(close)
        self.timer = QTimer(self, singleShot=True, interval=SHOW_MS)
        self.timer.timeout.connect(self.hide)
        self.hide()

    def offer(self, path: str, how: str = "download", skip=()) -> bool:
        """how: "download", "recording" or "saved" (30 Dec 2026: what another part made); skip: the places it comes from."""
        steps = steps_for(path, how, skip)
        if not steps or not os.path.isfile(path):
            return False
        self.path = path
        self._notice_fn = None
        name = os.path.basename(path)
        if len(name) > 48:
            name = name[:30] + "…" + name[-14:]
        self.text.setText(f"✓ {name} {'recorded' if how == 'recording' else 'saved' if how == 'saved' else 'downloaded'} – next:")
        self.text.setToolTip(path)
        for b, step in zip(self.buttons, steps + [None] * 3):
            b.setVisible(step is not None)
            if step:
                label, icon, where = step
                b.setText(label.replace("&", "&&"))
                b.setIcon(theme.icon(icon))
                b.setProperty("where", where)
        self.show()
        self.timer.start(SHOW_MS)
        return True

    def notice(self, text: str, label: str, fn) -> None:
        """Phase 95: a message that stays until it is acted on or closed, with one button (no timer)."""
        self.path = ""
        self.text.setText(text)
        self.text.setToolTip("")
        for i, b in enumerate(self.buttons):
            b.setVisible(i == 0)
        b = self.buttons[0]
        b.setText(label.replace("&", "&&"))
        b.setIcon(theme.icon("wrench-outline"))
        b.setProperty("where", "")
        self._notice_fn = fn
        self.timer.stop()
        self.show()

    def told(self, text: str, label: str, icon: str, fn) -> bool:
        """30 Dec 2026: something happened on another page – one button goes there, and it leaves by itself. False: a message
        that waits for an answer stands here, it stays."""
        if self.isVisible() and getattr(self, "_notice_fn", None) is not None and not self.timer.isActive():
            return False
        self.notice(text, label, fn)
        self.buttons[0].setIcon(theme.icon(icon))
        self.timer.start(12_000)
        return True

    def _go(self, where: str):
        fn = getattr(self, "_notice_fn", None)
        if not where and fn is not None:
            self._notice_fn = None
            self.hide()
            fn()
            return
        self.hide()
        if where and self.path:
            self.open_fn(self.path, where)
