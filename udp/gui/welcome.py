"""Phase 93 – the first run: one calm card that says what Rangvo is for and where to start (the two hero flows –
get a video → make it good; open or scan a PDF → edit → save – and the books), with the privacy line. Shown once;
only the parts you chose (feature packs) are offered."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .. import APP_NAME, packs
from . import theme

CHOICES = [  # key, icon, title, line, page it needs
    ("get", "download", "Get a video or a file", "Paste a link – videos, files, torrents", "downloads"),
    ("quick", "wand-sparkles", "Make a video look good", "Colour, clear voice, captions, 9:16 – in one click",
     "video"),
    ("pdf", "file-document-edit-outline", "Open or scan a PDF", "Edit the text, sign, read crooked scans", "pdf"),
    ("read", "book-open-variant", "Read a book", "Your PDFs and eBooks – ask them, listen to them", "library"),
]


class Card(QFrame):
    """One way in: an icon, its name, one line – the whole card is the button."""
    clicked = Signal()

    def __init__(self, icon: str, title: str, line: str, parent=None):
        super().__init__(parent, objectName="welcomeCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(270)
        self.setMinimumHeight(104)
        self.setStyleSheet(f"QFrame#welcomeCard {{ background: {theme.PANEL}; border: 1px solid {theme.BORDER}; "
                           f"border-radius: 12px; }} QFrame#welcomeCard:hover {{ border: 1px solid {theme.ACCENT}; }}"
                           " QFrame#welcomeCard QLabel { background: transparent; border: none; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(4)
        pic = QLabel()
        theme.icon_pixmap(pic, icon, theme.ACCENT, size=26)
        lay.addWidget(pic)
        t = QLabel(title)
        f = t.font()
        f.setBold(True)
        t.setFont(f)
        lay.addWidget(t)
        ln = QLabel(line, objectName="hint", wordWrap=True)
        lay.addWidget(ln)
        lay.addStretch()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(e)


class WelcomeDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Welcome to {APP_NAME}")
        self.choice = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 20)
        lay.setSpacing(10)
        head = QLabel(f"Welcome to {APP_NAME}", objectName="welcomeTitle")
        head.setStyleSheet("QLabel#welcomeTitle { font-size: 22px; font-weight: 700; }")
        lay.addWidget(head)
        lay.addWidget(QLabel("One calm app for your videos, PDFs and books. It works offline – your files never "
                             "leave this PC.", wordWrap=True))
        grid = QGridLayout()
        grid.setSpacing(10)
        shown = [c for c in CHOICES if packs.page_shown(settings, c[4])]
        for i, (key, icon, title, line, _page) in enumerate(shown):
            b = Card(icon, title, line)
            b.clicked.connect(lambda k=key: self._pick(k))
            grid.addWidget(b, i // 2, i % 2)
        lay.addLayout(grid)
        lay.addWidget(QLabel("Every page has a ? at the top – it opens its part of Help & tips.", objectName="hint",
                             wordWrap=True))
        row = QHBoxLayout()
        row.addStretch()
        start = QPushButton("Look around first", objectName="primary")
        start.clicked.connect(self.accept)
        row.addWidget(start)
        lay.addLayout(row)
        self.cards = shown

    def _pick(self, key: str):
        self.choice = key
        self.accept()


def show_once(window) -> str:
    """The welcome card, the first time only (settings.welcome_shown). Returns the choice ("" = none)."""
    s = window.s
    if getattr(s, "welcome_shown", False):
        return ""
    s.welcome_shown = True
    try:
        from .. import config
        config.save(s)
    except Exception:  # noqa: BLE001
        pass
    dlg = WelcomeDialog(s, window)
    dlg.exec()
    go = {"get": lambda: (window.show_page("downloads"), window.open_add_dialog()),
          "quick": lambda: (window.show_page("video"),
                            window.page("video").tabs.setCurrentWidget(window.page("video").quick)),
          "pdf": lambda: window.show_page("pdf"),
          "read": lambda: window.show_page("library")}.get(dlg.choice)
    if go:
        go()
    return dlg.choice
