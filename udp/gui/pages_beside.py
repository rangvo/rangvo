"""The pages beside a form (30 Dec 2026, seen in the real window): Crop, Headers & footers, Split, Compress … worked blind – half
the window was empty and "Cropped 4 pages" could not be seen anywhere. Now the PDF stands beside them, with what is not saved
yet, and shows each result at once (as Acrobat and Foxit do). Narrow window: the form alone, as before."""
from __future__ import annotations

import os

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QWidget

from .. import pdf_tools as pt

TOOLS = {"split", "compress", "from", "protect", "pagesetup", "stamps", "standards"}
FORM, PAGES = 560, 360                    # the least room of the form and of the pages


class PagesBeside(QWidget):
    """The tool `t` on the left, its PDF on the right."""

    def __init__(self, t, page):
        super().__init__()
        self.t, self.page = t, page
        self.view = None
        self._own = None                  # the file read for looking only (when it isn't open in Edit)
        self._key = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        lay.addWidget(t, 1)
        self.soon = QTimer(self, singleShot=True, interval=60)
        self.soon.timeout.connect(self.look)
        t.file.loaded.connect(lambda _p: self.soon.start())
        t.file.closed.connect(self.soon.start)
        t.result.finished.connect(self.soon.start)

    def _room(self) -> bool:
        return self.width() - max(FORM, self.t.minimumSizeHint().width()) >= PAGES + 16

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.view is None or self._room() == self.view.isHidden():
            self.soon.start()

    def showEvent(self, e):
        super().showEvent(e)
        self.soon.start()                 # (changed in Edit meanwhile)

    def hideEvent(self, e):
        super().hideEvent(e)
        self.drop()

    def drop(self) -> None:
        """Holds no file while it isn't on the screen (another tool may want to write it)."""
        if self.view is not None:
            self.view.set_doc(None)
        if self._own is not None:
            self._own.close()
        self._own = self._key = None

    def look(self) -> None:
        if not self.isVisible():
            return
        path = self.t.file.path
        room = self._room() and bool(path) and os.path.isfile(path)
        if self.view is None:
            if not room:
                return
            from .pdf_page import PdfView
            self.view = PdfView()
            self.layout().addWidget(self.view, 1)
        self.view.setVisible(room)
        if not room:
            self.drop()
            return
        s = self._session(path)
        key = (path, id(s), s.version) if s is not None else (path, None, os.path.getmtime(path))
        if key == self._key and self.view.doc is not None:
            return
        at = self.view.pno if self._key is not None and self._key[0] == path else 0
        self.drop()
        doc = s.doc if s is not None else self._read(path)
        if doc is None:
            self.view.empty_title.setText("Locked")
            self.view.empty_sub.setText("This PDF opens with its password.")
        self.view.set_doc(doc, at)
        self._key = key

    def _session(self, path: str):
        """The open document in Edit, with its changes that aren't saved."""
        ed = self.page.tools.get("edit")
        i = ed.doc_index(path) if ed is not None and getattr(ed, "docs", None) else -1
        return ed.docs[i]["session"] if i >= 0 else None

    def _read(self, path: str):
        from .pdf_page import _PASSWORDS, _pw_key
        try:
            self._own = pt.open_pdf(path, _PASSWORDS.get(_pw_key(path), ""))
        except Exception:  # noqa: BLE001 – (a password not given yet, a broken file: the tool itself says it)
            self._own = None
        return self._own
