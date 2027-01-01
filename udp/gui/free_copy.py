"""A free, legal copy of a book, got where the person looks at the book (30 Dec 2026, the owner: "the person stays where the
job began; the other parts work for him in the background and hand the result back there").

Library → a book → Find a free copy: the copies appear here, "Get it" loads the chosen one with its progress in the button,
it lands on the shelf, and the book's own button says "Read now". The search is Find Files' (`finder.search`), the
download is the app's own manager – neither page opens, and it works when the Downloader isn't one of the chosen parts."""
from __future__ import annotations

import logging
import os
import threading

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QPushButton, QRadioButton, QVBoxLayout, QFrame
from shiboken6 import isValid as alive

from .. import book_world as bw
from .. import finder as fd
from .bridge import run_in_thread, ui
from .download_button import DownloadButton

log = logging.getLogger(__name__)
SHOW = 5
FORMATS = {".epub": 0, ".pdf": 1, ".azw3": 2, ".mobi": 2, ".fb2": 3, ".cbz": 3, ".djvu": 4}
TRUSTED = ("Standard Ebooks", "Project Gutenberg", "Wikisource")


def is_it(book: bw.WorldBook, f: fd.Found) -> bool:
    """The same book – not one about it, nor another one with some of its words."""
    want, got = bw._norm(book.title), bw._norm(f.title)
    if not want or not got or f.risky or f.ext.lower() not in FORMATS:
        return False
    if want != got and fd.match_detail(want, f.title)[0] < 0.62:
        return False
    last = book.authors[0].split()[-1] if book.authors and book.authors[0].split() else ""
    return not last or not f.author or last.casefold() in f.author.casefold()


def order(book: bw.WorldBook, files: list, language: str = "") -> list:
    """The best copy first: the book itself, a language you read, a format that fits every screen, a careful edition."""
    from ..finder import has_language
    want = bw._norm(book.title)

    def key(f):
        said = has_language(f, language or "English")
        return (bw._norm(f.title) != want, {True: 0, None: 1}.get(said, 2), FORMATS.get(f.ext.lower(), 9),
                TRUSTED.index(f.source) if f.source in TRUSTED else len(TRUSTED), -(f.match or 0))
    out, seen = [], set()
    for f in sorted((f for f in files if is_it(book, f)), key=key):
        same = (f.source, f.ext.lower(), f.size or f.url)
        if same not in seen:
            seen.add(same)
            out.append(f)
    return out


class FreeCopy(QFrame):
    more = Signal(str)                       # "More results in Find Files" – the search words
    arrived = Signal(object, str)            # the book, its file: it is on the shelf now
    offers = Signal(bool)                    # copies are listed here: "Get it" is the one next step (the page's own button goes)

    def __init__(self, lib, settings, parent=None):
        super().__init__(parent, objectName="card")
        self.lib, self.s = lib, settings
        self.m = None                        # the app's download manager (set by the window)
        self.may_open_finder = lambda: False
        self.book: bw.WorldBook | None = None
        self.files: list[fd.Found] = []
        self._stop: threading.Event | None = None
        self._nr = 0
        self._taken: dict[str, tuple] = {}   # book key → (download, the copy) – a book you come back to shows how far it is
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        self.say = QLabel("", wordWrap=True)
        lay.addWidget(self.say)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        lay.addLayout(self.rows)
        self.pick = QButtonGroup(self)
        foot = QHBoxLayout()
        foot.setSpacing(10)
        self.get_b = DownloadButton("Get it")
        self.get_b.clicked.connect(self._get)
        self.more_b = QPushButton("More results in Find Files", objectName="linkButton")
        self.more_b.clicked.connect(lambda: self.book and self.more.emit(bw.free_copy_query(self.book)))
        foot.addWidget(self.get_b)
        foot.addWidget(self.more_b)
        foot.addStretch(1)
        lay.addLayout(foot)
        self._watch = QTimer(self, interval=300)
        self._watch.timeout.connect(self._look)
        self.hide()

    # ------------------------------------------------------------- which book
    def show_book(self, book: bw.WorldBook) -> None:
        self._end_search()
        self.book, self.files = book, []
        self._clear()
        self.get_b.let_go()
        self.get_b.setEnabled(True)
        self.more_b.hide()
        it, f = self._taken.get(book.key, (None, None))
        if it is not None and self.m is not None and it.id in self.m.items and it.status != "completed":
            self.files = [f]
            self._list()
            self._follow(it)
            self.offers.emit(True)
            self.show()
        else:
            self.hide()

    def busy_with(self, item_id: str) -> bool:
        """This download was asked for here: what comes next is shown here too."""
        return any(it.id == item_id for it, _f in self._taken.values())

    def _end_search(self) -> None:
        self._nr += 1
        if self._stop is not None:
            self._stop.set()
            self._stop = None

    # ------------------------------------------------------------- looking
    def look(self) -> None:
        book = self.book
        if book is None or self._stop is not None:
            return
        self._nr += 1
        nr, stop = self._nr, threading.Event()
        self._stop = stop
        self.files = []
        self._clear()
        self.show()
        self.get_b.hide()
        self.more_b.hide()
        self.say.setText("Looking for a free, legal copy…")
        got: list = []
        if book.gutenberg:                                 # (its own page is known: this copy is there for certain)
            nr_ = book.key.partition(":")[2]
            if nr_.isdigit():
                got.append(fd.Found(title=book.title, author=book.author, ext=".epub", source="Project Gutenberg",
                                    url=f"https://www.gutenberg.org/ebooks/{nr_}.epub3.images",
                                    name=fd.safe_name(book.title, ".epub"), licence="Public domain (USA)",
                                    page=f"https://www.gutenberg.org/ebooks/{nr_}"))
        language = getattr(self.s, "finder_language", "") or ""

        def grown(_source, files):                         # (in the search's thread)
            ui(lambda: alive(self) and nr == self._nr and add(files))

        def add(files):
            got.extend(files)
            self._show(order(book, got, language), True)

        def done(res):
            if not alive(self) or nr != self._nr:
                return
            self._stop = None
            self._show(order(book, [*got[:1 if book.gutenberg else 0], *res.files], language), False, res)

        def bad(msg):
            if alive(self) and nr == self._nr:
                self._stop = None
                self.say.setText(f"The search didn't work: {fd.clean_text(str(msg), 160)}. Try again in a moment.")
                self._foot(False)
        if got:
            self._show(got, True)
        sources = [k for k in (getattr(self.s, "finder_sources", None) or fd.DEFAULT_SOURCES)]
        run_in_thread(lambda: fd.search(bw.free_copy_query(book), "ebooks", sources, self.s, stop=stop,
                                        on_found=grown), done, bad)

    def _show(self, files: list, looking: bool, res=None) -> None:
        if self.get_b.following:                           # (one is on its way already: the list stays as it is)
            return
        was = self._chosen()
        self.files = files[:SHOW]
        self._list(was.url if was else "")
        if files:
            self.say.setText("Free, legal copies" + (" – still looking…" if looking else ""))
        elif not looking:
            n = len(res.counts) if res is not None else 0
            borrow = " You can borrow it free on Open Library, with the button above." if \
                (self.book.access == "borrowable" or res is not None and res.borrow) else ""
            down = res is not None and not n and bool(res.problems)
            self.say.setText("The libraries didn't answer – is this PC online? Try again in a moment." if down else
                             "No free, legal copy of this book was found." + borrow)
        self._foot(bool(files), looking)

    def _foot(self, any_: bool, looking: bool = False) -> None:
        self.get_b.setVisible(any_)
        self.offers.emit(any_ or looking)
        self.more_b.setVisible(not looking and self.may_open_finder())

    def _clear(self) -> None:
        while self.rows.count():
            w = self.rows.takeAt(0).widget()
            if w is not None:
                self.pick.removeButton(w)
                w.hide()
                w.deleteLater()

    def _list(self, chosen: str = "") -> None:
        self._clear()
        for i, f in enumerate(self.files):
            size = fd.size_text(f)
            bits = [f.ext.lstrip(".").upper(), f.source, size if f.size else "", fd.language_shown(f), f.licence]
            b = QRadioButton("  ·  ".join(x for x in bits if x))
            b.setToolTip(f.title[:45])
            b.setProperty("nr", i)
            self.pick.addButton(b)
            self.rows.addWidget(b)
            if f.url == chosen or i == 0:
                b.setChecked(True)

    def _chosen(self):
        b = self.pick.checkedButton()
        i = b.property("nr") if b is not None else None
        return self.files[i] if i is not None and i < len(self.files) else None

    # ------------------------------------------------------------- getting it
    def _get(self) -> None:
        if self.get_b.take_click():                        # (it is on its way: pause, go on, try again)
            return
        f, book = self._chosen(), self.book
        if f is None or self.m is None:
            return
        self._end_search()
        nr = self._nr
        self.get_b.setEnabled(False)
        self.get_b.set_state("waiting", 0, "Starting…")
        self.say.setText("Checking the file…")

        def done(got):
            verdict, msg, _size, final = got
            if verdict not in ("ok", "unchecked"):
                if alive(self) and nr == self._nr:
                    self.get_b.setEnabled(True)
                    self.get_b.let_go()
                    self.say.setText(f"This copy can't be had right now: {msg}." +
                                     (" Take another one." if len(self.files) > 1 else ""))
                return
            it = self.m.add(final or f.url, start_now=True, filename=f.name, source="finder", public_only=True,
                            page_url=f.url if final and final != f.url else None, expected_checksum=f.checksum or None)
            self._taken[book.key] = (it, f)
            self._watch.start()
            if alive(self) and nr == self._nr:
                self.get_b.setEnabled(True)
                self._follow(it)

        def bad(msg):
            if alive(self) and nr == self._nr:
                self.get_b.setEnabled(True)
                self.get_b.let_go()
                self.say.setText(f"Couldn't get it: {fd.clean_text(str(msg), 160)}")
        self._books = getattr(self, "_books", {})
        self._books[book.key] = book
        run_in_thread(lambda: fd.check(f, self.s), done, bad)

    def _follow(self, it) -> None:
        for b in self.pick.buttons():
            b.setEnabled(False)
        self.say.setText("On its way to your shelf.")
        self.more_b.hide()
        self.get_b.show()
        self.get_b.follow([it], self.m)
        self._watch.start()

    def _look(self) -> None:
        """Has one of them arrived? (Also one asked for on a book that isn't on screen any more.)"""
        waiting = False
        for key, (it, f) in list(self._taken.items()):
            here = self.book is not None and self.book.key == key
            if it.status == "completed":
                self._taken.pop(key)
                self._arrived(key, it, f, here)
            elif it.id not in self.m.items:                # (taken off the list in Downloads)
                self._taken.pop(key)
                if here:
                    self.show_book(self.book)
            else:
                waiting = True
                if here and it.status == "failed" and not self.say.text().startswith("It stopped"):
                    from .. import explain
                    h = explain.explain(it.error, kind=it.kind)
                    self.say.setText("It stopped: " + (f"{h.title}. {h.text}" if h else fd.clean_text(it.error, 160)))
                    for b in self.pick.buttons():
                        b.setEnabled(True)
                elif here and it.status == "downloading":
                    self.say.setText("On its way to your shelf.")
        if not waiting:
            self._watch.stop()

    def _arrived(self, key: str, it, f, here: bool) -> None:
        book = getattr(self, "_books", {}).pop(key, None) or self.book
        path = it.path or ""
        if not path or not os.path.isfile(path):
            if here:
                self.say.setText("The file isn't where it was saved any more.")
            return
        try:
            b = self.lib.add(path)
            if b is not None and bw.owned(self.lib, book) is None:       # (a file that doesn't say its own name: a scan)
                b.title, b.author = book.title, b.author or book.author
                self.lib.update(b)
        except Exception:  # noqa: BLE001
            log.exception("the copy couldn't be put on the shelf")
        self.arrived.emit(book, path)
        if here:
            self.get_b.let_go()
            self._clear()
            self.files = []
            self.get_b.hide()
            self.say.setText(f"On your shelf: {f.ext.lstrip('.').upper()} from {f.source}.")
            self.show()
