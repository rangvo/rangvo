"""The Library's online half on screen (Phase 47): Popular Now, a world book's details, Book World (news + the stories
behind your books) with an in-app reading view, the Want to read shelf, and the one-time note about going online.
Data and all network access: udp/book_world.py. Everything slow runs in `run_in_thread`; every callback checks that
its widget still exists (the page may have been closed meanwhile)."""
from __future__ import annotations

import datetime as dt
import time

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QListWidget, QListWidgetItem, QMenu, QPushButton, QScrollArea, QTextBrowser,
                               QToolButton, QVBoxLayout, QWidget)

from .. import book_world as bw
from .. import config
from . import theme
from .bridge import run_in_thread
from .library_home import (RowArrows, _PanelBody, cover_pixmap, esc, placeholder_cover, shadowed, short,
                           skeleton_cover)


def alive(w) -> bool:
    try:
        w.objectName()
        return True
    except RuntimeError:
        return False


def ago(ts: float) -> str:
    if not ts:
        return ""
    s = max(0, time.time() - ts)
    if s < 3600:
        return f"{max(1, int(s // 60))} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    if s < 7 * 86400:
        return f"{int(s // 86400)} d ago"
    return f"{dt.date.fromtimestamp(ts):%d %b}"


def world_cover(book: bw.WorldBook, path: str, w: int, h: int) -> QPixmap:
    return cover_pixmap(book, (lambda _b: path) if path else None, w, h) if path else \
        placeholder_cover(book.title, book.author, w, h)


def stars(r: float) -> str:
    full = int(r + 0.25)
    return "★" * full + "☆" * (5 - full)


# ------------------------------------------------------------------ Popular Now
class PopularCard(QFrame):
    open_world = Signal(object)                    # bw.WorldBook

    def __init__(self, settings, parent=None, lib=None):
        super().__init__(parent)
        self.setObjectName("homeCard")
        self.s = settings
        self.lib = lib                                # Phase 107: books you have are left out
        self.pool: list[bw.WorldBook] = []
        self.books: list[bw.WorldBook] = []
        self.loading = False
        self.loaded_period = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(QLabel("Popular now", objectName="homeH2"))
        head.addStretch(1)
        chips_row = QHBoxLayout()                    # Phase 102: the chips on a line of their own – the home fits
        chips_row.setSpacing(6)                      # 1366 × 768 (they pushed the card past the window's edge)
        self.chips = QButtonGroup(self)
        self.chips.setExclusive(True)
        for key, label in bw.PERIODS.items():
            b = QToolButton(objectName="chip", text=label, checkable=True)
            b.setProperty("period", key)
            b.setChecked(key == getattr(settings, "popular_period", "daily"))
            self.chips.addButton(b)
            chips_row.addWidget(b)
        chips_row.addStretch(1)
        self.chips.buttonClicked.connect(self._period)
        self.reload_b = QToolButton(icon=theme.icon("refresh"))
        self.reload_b.setToolTip("Show the next books")
        self.reload_b.clicked.connect(self.next_batch)
        head.addWidget(self.reload_b)
        lay.addLayout(head)
        lay.addLayout(chips_row)
        self.status = QLabel(self.ABOUT, objectName="hint", wordWrap=True)
        self.status.ensurePolished()
        self.status.setFixedHeight(2 * self.status.fontMetrics().lineSpacing() + 6)   # (Phase 102: no jump)
        self.status.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        lay.addWidget(self.status)
        self.row = QListWidget(objectName="shelfRow")
        self.row.setViewMode(QListWidget.IconMode)
        self.row.setFlow(QListWidget.LeftToRight)
        self.row.setWrapping(False)
        self.row.setMovement(QListWidget.Static)
        self.row.setIconSize(QSize(110, 162))
        self.row.setGridSize(QSize(138, 232))
        self.row.setWordWrap(True)
        self.row.setFixedHeight(252)
        self.row.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.row.itemClicked.connect(self._clicked)
        self.row.itemActivated.connect(self._clicked)
        self.arrows = RowArrows(self.row)                # Phase 102: ‹ › and a fade instead of the scroll bar
        lay.addWidget(self.row)
        foot = QHBoxLayout()
        self.retry_b = QPushButton("Try again", objectName="linkButton")
        self.retry_b.clicked.connect(lambda: self.load(force=True))
        self.retry_b.hide()
        foot.addWidget(self.retry_b)
        foot.addStretch(1)
        credit = QLabel("Sources: Open Library · Project Gutenberg", objectName="hint")
        credit.setToolTip("Open Library and Project Gutenberg")
        foot.addWidget(credit)
        lay.addLayout(foot)

    def period(self) -> str:
        b = self.chips.checkedButton()
        return b.property("period") if b else "daily"

    def _period(self, _b):
        self.s.popular_period = self.period()
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        self.load()

    ABOUT = "Trending books, your shelves' subjects and free classics – a new mix every day."

    def load(self, force: bool = False):
        if self.loading:
            return
        period = self.period()
        if not force and self.loaded_period == period and self.books:
            return
        self.loading = True
        self.retry_b.hide()
        if not self.books:
            self.status.setText("Loading the list from Open Library and Project Gutenberg…")
            self._skeleton()
        mine = self.lib.all() if self.lib is not None else []

        def done(r):
            if not alive(self):
                return
            self.loading = False
            pool, fresh = r
            self.loaded_period = period
            self.pool = pool
            self._show_batch()
            self.status.setText(self._about_text() if fresh else
                                "You seem to be offline – these are the last lists the app fetched.")

        def fail(msg):
            if not alive(self):
                return
            self.loading = False
            self.status.setText(msg if msg.startswith("Open Library") else f"Couldn't load the list: {msg}")
            self.retry_b.show()
        run_in_thread(lambda: bw.popular(period, self.s, mine, force), done, fail)

    def _about_text(self) -> str:
        srcs = []
        for b in self.books:
            k = ("Project Gutenberg" if b.gutenberg else "your shelves' subjects" if b.source.startswith("Because")
                 else "trending on Open Library")
            if k not in srcs:
                srcs.append(k)
        if not srcs:
            return self.ABOUT
        text = ", ".join(sorted(srcs, reverse=True))
        return text[:1].upper() + text[1:] + " – ↻ shows the next books."

    def _show_batch(self):
        books, seen = bw.batch(self.pool, list(getattr(self.s, "library_popular_seen", []) or []), self.lib)
        self.s.library_popular_seen = seen[-400:]
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        self.books = books
        self._fill()
        run_in_thread(lambda: bw.covers(books, self.s), self._covers, lambda _e: None)

    def next_batch(self):
        """Phase 107: Refresh – the next books not seen today (the lists are fetched again only when old)."""
        if self.loading:
            return
        if not self.pool:
            self.load(force=True)
            return
        self._show_batch()
        self.status.setText(self._about_text())

    SKELETONS = 8

    def _skeleton(self) -> None:
        """Phase 102: grey stand-ins of the covers' size while the list loads (or when it can't), so the card
        keeps its size and nothing jumps when the books arrive."""
        self.row.clear()
        self.row.setProperty("skeleton", True)
        for _ in range(self.SKELETONS):
            it = QListWidgetItem(QIcon(skeleton_cover(110, 162)), "\n")
            it.setFlags(Qt.NoItemFlags)                   # (not clickable)
            self.row.addItem(it)
        self.arrows.place()

    def _fill(self):
        self.row.setProperty("skeleton", False)
        self.row.clear()
        for b in self.books:
            badge = {"public": "Free to read", "borrowable": "Borrow free"}.get(b.access, "")
            src = ("Gutenberg" if b.gutenberg else "For you" if b.source.startswith("Because") else "Trending")
            text = f"{short(b.title, 34)}\n{short(b.author, 26)}\n{src}" + (f" · {badge}" if badge else "")
            it = QListWidgetItem(QIcon(placeholder_cover(b.title, b.author, 110, 162)), text)
            it.setData(Qt.UserRole, b.key)
            it.setToolTip(f"{b.title}\n{b.author}" + (f"\nFirst published {b.year}" if b.year else "")
                          + (f"\n{b.source}" if b.source else ""))
            self.row.addItem(it)

    def _covers(self, files: dict):
        if not alive(self):
            return
        by_key = {b.key: b for b in self.books}
        for i in range(self.row.count()):
            it = self.row.item(i)
            k = it.data(Qt.UserRole)
            if k in files and k in by_key:
                it.setIcon(QIcon(world_cover(by_key[k], files[k], 110, 162)))

    def _clicked(self, it):
        b = next((x for x in self.books if x.key == it.data(Qt.UserRole)), None)
        if b:
            self.open_world.emit(b)


# ------------------------------------------------------------------ a world book's details
class WorldDetails(QWidget):
    back = Signal()
    read = Signal(str)                       # your copy's book id
    find_free = Signal(str)                  # search words for Find Files
    wished = Signal()
    on_shelf = Signal()                      # 30 Dec 2026: a free copy arrived

    def __init__(self, lib, settings, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.s = settings
        self.book: bw.WorldBook | None = None
        self.mine = None
        self.det: bw.WorldDetails | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.setContentsMargins(16, 8, 16, 0)
        back = QPushButton(theme.icon("arrow-left", theme.ACCENT), "Library", objectName="linkButton")
        back.clicked.connect(self.back.emit)
        top.addWidget(back)
        top.addStretch(1)
        outer.addLayout(top)
        area = QScrollArea(objectName="homeScroll")
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        self.body = _PanelBody()
        area.setWidget(self.body)
        outer.addWidget(area, 1)
        b = QVBoxLayout(self.body)
        b.setContentsMargins(64, 18, 64, 40)
        upper = QHBoxLayout()
        upper.setSpacing(40)
        self.cover = shadowed(QLabel(), 34, 14)
        self.cover.setFixedSize(230, 340)
        upper.addWidget(self.cover, 0, Qt.AlignTop)
        self.body.anchor = self.cover
        tb = QVBoxLayout()
        tb.setSpacing(8)
        self.kicker = QLabel(objectName="kicker")
        self.title_l = QLabel(objectName="bookTitleBig", wordWrap=True)
        self.title_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.author_l = QLabel(wordWrap=True)
        self.author_l.setStyleSheet("font-size:12.5pt;font-weight:600;")
        self.rating_l = QLabel(objectName="hint", wordWrap=True)
        self.rating_l.setTextFormat(Qt.RichText)
        btns = QHBoxLayout()
        btns.setSpacing(10)
        self.main_b = QPushButton(objectName="inkPill")
        self.main_b.clicked.connect(self._main)
        self.ol_b = QPushButton()
        self.ol_b.clicked.connect(lambda: self.book and QDesktopServices.openUrl(QUrl(self.book.url)))
        self.wish_b = QToolButton(objectName="roundTool")
        self.wish_b.setIconSize(QSize(18, 18))
        self.wish_b.clicked.connect(self._wish)
        btns.addWidget(self.main_b)
        btns.addWidget(self.ol_b)
        btns.addWidget(self.wish_b)
        btns.addStretch(1)
        self.access_l = QLabel(objectName="hint", wordWrap=True)
        for w in (self.kicker, self.title_l, self.author_l, self.rating_l):
            tb.addWidget(w)
        tb.addSpacing(10)
        tb.addLayout(btns)
        tb.addWidget(self.access_l)
        tb.addStretch(1)
        self.body.above = [self.access_l]
        upper.addLayout(tb, 1)
        b.addLayout(upper)
        from .free_copy import FreeCopy                    # 30 Dec 2026: the copies come here – no other page opens
        self.free = FreeCopy(lib, settings)
        self.free.more.connect(self.find_free.emit)
        self.free.arrived.connect(self._arrived)
        self.free.offers.connect(lambda on: self.main_b.setVisible(not on))
        b.addSpacing(18)
        b.addWidget(self.free)
        b.addSpacing(26)
        cols = QHBoxLayout()
        cols.setSpacing(40)
        left = QVBoxLayout()
        left.setSpacing(12)
        left.addWidget(QLabel("About this book", objectName="homeH2"))
        self.desc = QLabel(wordWrap=True)
        self.desc.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.desc.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.desc.setStyleSheet("font-size:10.5pt;")
        left.addWidget(self.desc)
        credit = QLabel("Description, ratings and reading counts from Open Library (openlibrary.org).",
                        objectName="hint", wordWrap=True)
        left.addWidget(credit)
        left.addStretch(1)
        cols.addLayout(left, 3)
        right = QVBoxLayout()
        right.setSpacing(12)
        right.addWidget(QLabel("Details", objectName="homeH2"))
        self.facts = QGridLayout()
        self.facts.setHorizontalSpacing(18)
        self.facts.setVerticalSpacing(8)
        right.addLayout(self.facts)
        right.addStretch(1)
        cols.addLayout(right, 2)
        b.addLayout(cols)
        b.addStretch(1)

    def show_book(self, book: bw.WorldBook):
        self.book, self.det = book, None
        self.mine = bw.owned(self.lib, book)
        self.main_b.show()
        self.free.show_book(book)
        self.cover.setPixmap(placeholder_cover(book.title, book.author, 230, 340))
        self.kicker.setText(book.source.upper() if book.source else
                            ("POPULAR ON OPEN LIBRARY · " + bw.PERIODS.get(book.period, "").upper()).rstrip(" ·")
                            if book.period else "FROM OPEN LIBRARY")
        self.title_l.setText(esc(book.title))
        self.author_l.setText(esc(book.author or "Unknown author"))
        self.rating_l.setText("Loading details…" if book.gutenberg else "Loading details from Open Library…")
        if self.mine:
            self.main_b.setText("Read your copy  ↗")
            self.main_b.setToolTip("This book is already in your Library")
        else:
            self.main_b.setText("Find a free copy")
            self.main_b.setToolTip("Free, legal copies – shown here")
        self.ol_b.setText("Read free on Project Gutenberg" if book.gutenberg else
                          {"public": "Read free on Open Library", "borrowable": "Borrow free on Open Library"}
                          .get(book.access, "See on Open Library"))
        self.access_l.setText("Free – out of copyright, from Project Gutenberg" if book.gutenberg else
                              bw.ACCESS.get(book.access, ""))
        self._wish_icon()
        self.desc.setText("<i>Loading…</i>")
        self._facts()

        def done(d):
            if alive(self) and self.book is book:
                self.det = d
                self._fill()

        def fail(msg):
            if alive(self) and self.book is book:
                self.rating_l.setText(esc(msg))
                self.desc.setText(f"<i>{esc(msg)}</i>")
        run_in_thread(lambda: bw.details(book, self.s), done, fail)
        run_in_thread(lambda: bw.book_cover(book, "L", self.s),
                      lambda p: alive(self) and self.book is book and p and
                      self.cover.setPixmap(world_cover(book, p, 230, 340)), lambda _e: None)

    def _fill(self):
        d = self.det
        bits = []
        if d.rating_count:
            bits.append(f"<span style='color:{theme.WARN};font-size:12pt;'>{stars(d.rating)}</span> "
                        f"<b>{d.rating:.2f}</b> · {d.rating_count:,} ratings")
        if d.want_to_read:
            bits.append(f"{d.want_to_read:,} want to read")
        if d.reading:
            bits.append(f"{d.reading:,} reading now")
        if d.downloads:
            bits.append(f"{d.downloads:,} downloads on Project Gutenberg in the last 30 days")
        self.rating_l.setText(" · ".join(bits) or ("" if self.book.gutenberg else "No ratings on Open Library yet"))
        self.desc.setText(esc(d.description).replace("\n", "<br><br>") if d.description else
                          "<i>Open Library has no description for this book yet.</i>")
        self._facts()

    def _facts(self):
        while self.facts.count():
            w = self.facts.takeAt(0).widget()
            if w:
                w.deleteLater()
        from ..book_meta import language_name
        b, d = self.book, self.det
        langs = ", ".join(dict.fromkeys(language_name(x) for x in b.languages[:6]))
        rows = [("First published", str(b.year) if b.year else ""), ("Editions", str(b.editions or "")),
                ("Typical length", f"{d.pages} pages" if d and d.pages else ""),
                ("Publisher", d.publisher if d else ""), ("ISBN", d.isbn if d else ""), ("Languages", langs),
                ("Subjects", ", ".join(d.subjects[:8]) if d else ""),
                ("Have read it", f"{d.have_read:,} readers" if d and d.have_read else ""),
                ("In your Library", "Yes" if self.mine else "")]
        r = 0
        for label, value in rows:
            if not value:
                continue
            v = QLabel(esc(value), wordWrap=True)
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.facts.addWidget(QLabel(label, objectName="factLabel"), r, 0, Qt.AlignTop)
            self.facts.addWidget(v, r, 1)
            r += 1
        self.facts.setColumnStretch(1, 1)

    def _main(self):
        if not self.book:
            return
        if self.mine:
            self.read.emit(self.mine.id)
        elif self.free.m is None:                          # (no download manager: the page on its own)
            self.find_free.emit(bw.free_copy_query(self.book))
        else:
            self.main_b.hide()
            self.free.look()

    def _arrived(self, book, _path: str) -> None:
        """The copy asked for here is on the shelf: the book's own button reads it."""
        self.on_shelf.emit()
        if self.book is None or self.book.key != book.key:
            return
        self.mine = bw.owned(self.lib, book)
        if self.mine:
            self.main_b.show()
            self.main_b.setText("Read now  ↗")
            self.main_b.setToolTip("Open the book in the Reader")
        self._facts()

    def _wish_icon(self):
        on = bool(self.book and self.lib.is_wished(self.book.key))
        self.wish_b.setIcon(theme.icon("bookmark-check" if on else "bookmark-plus-outline",
                                       theme.ACCENT if on else theme.TEXT))
        self.wish_b.setToolTip("On your Want to read list – click to take it off" if on else "Add to Want to read")

    def _wish(self):
        if not self.book:
            return
        if self.lib.is_wished(self.book.key):
            self.lib.remove_wish(self.book.key)
        else:
            from dataclasses import asdict
            self.lib.add_wish(self.book.key, asdict(self.book))
        self._wish_icon()
        self.wished.emit()


# ------------------------------------------------------------------ the reading view (news, Wikipedia)
class ReadingView(QDialog):
    """A clean, readable page for one news article or Wikipedia article – always with its source and a link."""
    outside = Signal()               # 30 Dec 2026: this page can't be shown here – it is opened in the browser instead
    AGAIN_MS = 6000                  # how often a website that doesn't answer is asked again while the window is open

    def __init__(self, title: str, source: str, url: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title[:80])
        self.resize(820, 760)
        self.url = url
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 20, 28, 16)
        self.kicker = QLabel(esc(source).upper(), objectName="kicker")
        self.title_l = QLabel(esc(title), objectName="bookTitle", wordWrap=True)
        self.meta = QLabel(objectName="hint", wordWrap=True)
        self.body = QTextBrowser(objectName="readingBody")
        self.body.setOpenExternalLinks(True)
        self.body.document().setDefaultStyleSheet(
            f"p {{ line-height: 150%; margin-bottom: 10px; }} a {{ color: {theme.ACCENT}; }} "
            "h2, h3 { font-family: Georgia, Cambria, serif; }")
        self.body.setHtml("<p><i>Loading…</i></p>")
        foot = QHBoxLayout()
        self.credit = QLabel(objectName="hint", wordWrap=True)
        orig = QPushButton(theme.icon("open-in-new"), "Open original")
        orig.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.url)))
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        foot.addWidget(self.credit, 1)
        foot.addWidget(orig)
        foot.addWidget(close)
        for w in (self.kicker, self.title_l, self.meta):
            lay.addWidget(w)
        lay.addWidget(self.body, 1)
        lay.addLayout(foot)

    def show_news(self, item: bw.NewsItem, settings):
        self.credit.setText(f"Article from {esc(item.source)} – read at the source with Open original.")

        def done(art):
            if not alive(self):
                return
            if art.title:
                self.title_l.setText(esc(art.title))
            self.meta.setText(" · ".join(x for x in (esc(art.byline), esc(art.site), esc(art.published)) if x))
            body = bw.reader_html(art.html)
            if art.held_back:
                body += f"<p><i>{esc(art.held_back)}</i></p>"
            self.body.setHtml(body)

        def read():
            from .. import article
            try:
                return bw.news_article(item.link, settings)
            except article.ArticleError as e:
                return "waiting" if getattr(e, "no_answer", False) else "outside"

        def got(r):
            if not alive(self):
                return
            if r == "outside":                       # 30 Dec 2026: nothing to read here (a video, a login): the website shows it
                self.outside.emit()
                self.accept()
            elif r == "waiting":
                self.body.setHtml((f"<p>{esc(item.summary)}</p>" if item.summary else "") +
                                  f"<p><i>{esc(item.source)} doesn't answer right now. The article comes here by itself as soon as "
                                  "it does.</i></p>")
                QTimer.singleShot(self.AGAIN_MS, lambda: alive(self) and self.isVisible() and run_in_thread(read, got, lambda _m: None))
            else:
                done(r)
        run_in_thread(read, got, lambda _m: got("outside"))

    def show_wiki(self, story: bw.Story, settings):
        self.meta.setText(f"About “{esc(story.book_title)}”")
        self.credit.setText("From Wikipedia, the free encyclopedia – text under CC BY-SA 4.0.")

        def done(r):
            if not alive(self):
                return
            text, self.url = r
            parts = []
            for para in text.split("\n"):
                para = para.strip()
                if not para:
                    continue
                m = __import__("re").fullmatch(r"=+\s*(.+?)\s*=+", para)
                parts.append(f"<h3>{esc(m.group(1))}</h3>" if m else f"<p>{esc(para)}</p>")
            self.body.setHtml("".join(parts))

        def fail(msg):
            if alive(self):
                self.body.setHtml(f"<p>{esc(story.extract)}</p><p><i>{esc(msg)}</i></p>")
        run_in_thread(lambda: bw.wiki_article(story.wiki_title, settings), done, fail)


# ------------------------------------------------------------------ Book World
class _Row(QFrame):
    clicked = Signal()

    def __init__(self, title: str, meta: str, text: str, outside: bool = False):
        super().__init__(objectName="worldRow")
        if outside:                                          # (said before the click: it opens in the browser)
            meta = f"{meta} · opens in your browser ↗" if meta else "Opens in your browser ↗"
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(2)
        t = QLabel(esc(title), wordWrap=True)
        t.setStyleSheet("font-weight:600;")
        lay.addWidget(t)
        if meta:
            lay.addWidget(QLabel(esc(meta), objectName="kicker"))
        if text:
            lay.addWidget(QLabel(esc(text), objectName="hint", wordWrap=True))

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit()


class BookWorldCard(QFrame):
    """News from the book world and the stories behind your own books."""

    def __init__(self, settings, books_fn, parent=None):
        super().__init__(parent)
        self.setObjectName("homeCard")
        self.s = settings
        self.books_fn = books_fn
        self.items: list[bw.NewsItem] = []
        self.stories: list[bw.Story] = []
        self.state = {"news": "", "stories": ""}      # "" not loaded · "loading" · "done"
        self.shown_outside: set[str] = set()          # 30 Dec 2026: links whose page has no text for the reading view
        self.more = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(QLabel("Book world", objectName="homeH2"))
        head.addStretch(1)
        self.tabs = QButtonGroup(self)
        self.news_b = QToolButton(objectName="chip", text="News", checkable=True, checked=True)
        self.story_b = QToolButton(objectName="chip", text="Behind your books", checkable=True)
        for b in (self.news_b, self.story_b):
            self.tabs.addButton(b)
            head.addWidget(b)
        self.tabs.buttonClicked.connect(lambda _b: self.show_tab())
        rb = QToolButton(icon=theme.icon("refresh"))
        rb.setToolTip("Fetch again")
        rb.clicked.connect(lambda: self.load(force=True))
        head.addWidget(rb)
        lay.addLayout(head)
        self.status = QLabel(objectName="hint", wordWrap=True)
        lay.addWidget(self.status)
        self.list = QVBoxLayout()
        self.list.setSpacing(2)
        lay.addLayout(self.list)
        foot = QHBoxLayout()
        self.more_b = QPushButton("Show more", objectName="linkButton")
        self.more_b.clicked.connect(self._toggle_more)
        foot.addWidget(self.more_b)
        foot.addStretch(1)
        self.credit = QLabel(objectName="hint")
        foot.addWidget(self.credit)
        lay.addLayout(foot)
        lay.addStretch(1)
        self.apply_settings()

    def apply_settings(self):
        news, st = bool(getattr(self.s, "library_news", True)), bool(getattr(self.s, "library_stories", True))
        self.news_b.setVisible(news)
        self.story_b.setVisible(st)
        if not news and st:
            self.story_b.setChecked(True)
        elif news and not st:
            self.news_b.setChecked(True)
        self.setVisible(news or st)

    def tab(self) -> str:
        return "stories" if self.story_b.isChecked() and self.story_b.isVisible() else "news"

    def load(self, force: bool = False):
        tab = self.tab()
        if self.state[tab] == "loading" or (self.state[tab] == "done" and not force):
            self.show_tab()
            return
        self.state[tab] = "loading"
        self.show_tab()
        if tab == "news":
            def done(r):
                if alive(self):
                    self.items, problems = r
                    self.state["news"] = "done"
                    self._problems = problems
                    self.show_tab()
            run_in_thread(lambda: bw.news(self.s, force), done, lambda m: alive(self) and self._failed("news", m))
        else:
            books = self.books_fn()
            s = self.s

            def both():
                st = bw.stories(books, s)
                gn = []
                if getattr(s, "library_google_news", True):     # Phase 107 (the personal-use file)
                    try:
                        from ..finder_personal import book_news
                        gn = book_news(books, s)
                    except Exception:  # noqa: BLE001 - (left out of a public copy, or no answer)
                        gn = []
                return st, gn

            def done2(r):
                if alive(self):
                    self.stories, self.gnews = r
                    self.state["stories"] = "done"
                    self.show_tab()
            run_in_thread(both, done2, lambda m: alive(self) and self._failed("stories", m))

    def _failed(self, tab, msg):
        self.state[tab] = "done"
        self.status.setText(f"Couldn't load: {msg[:120]}")

    def _toggle_more(self):
        self.more = not self.more
        self.show_tab()

    def show_tab(self):
        while self.list.count():
            w = self.list.takeAt(0).widget()
            if w:
                w.deleteLater()
        tab = self.tab()
        if self.state[tab] != "done":
            if self.state[tab] == "":
                self.load()
                return
            self.status.setText("Loading…")
            self.status.show()
            self.more_b.hide()
            return
        n = 12 if self.more else 5
        if tab == "news":
            self.credit.setText("The Guardian · Literary Hub · Open Culture · NPR")
            probs = getattr(self, "_problems", [])
            self.status.setText("Book news from public feeds – click one to read it here."
                                + (f" ({len(probs)} source(s) didn't answer.)" if probs else "")
                                if self.items else "No news could be fetched right now – try again later.")
            for it in self.items[:n]:
                row = _Row(it.title, " · ".join(x for x in (it.source, ago(it.published)) if x), it.summary,
                           it.link in self.shown_outside)
                row.clicked.connect(lambda i=it: self.open_news(i))
                self.list.addWidget(row)
            self.more_b.setVisible(len(self.items) > 5)
        else:
            gnews = getattr(self, "gnews", []) or []
            self.credit.setText("From Wikipedia" + (" · Google News" if gnews else ""))
            failed, asked = bw.LAST_STORY_FAILURES
            self.status.setText("The story behind the books you're reading."
                                if self.stories or gnews else
                                (bw.LAST_STORY_WHY[0].replace("answered 403 (refused) – ", "")
                                 if "contact" in bw.LAST_STORY_WHY[0] else
                                 "Wikipedia couldn't be reached just now – try the refresh button in a moment.")
                                if asked and failed >= asked else
                                "Wikipedia has no article yet about these books or their authors. Well-known titles "
                                "work best – books from small or self-publishers often have none.")
            for s in self.stories[:n]:
                if s.kind == "author":
                    row = _Row(f"About {s.wiki_title}", f"The author of “{s.book_title}”", short(s.extract, 240))
                else:
                    row = _Row(f"Behind “{s.book_title}”", s.wiki_title, short(s.extract, 240))
                row.clicked.connect(lambda st=s: self.open_story(st))
                self.list.addWidget(row)
            for book_title, it in gnews[:max(0, n - len(self.stories[:n])) or (2 if gnews else 0)]:
                row = _Row(it.title, " · ".join(x for x in (f"In the news: “{book_title}”", it.source,
                                                            ago(it.published)) if x), it.summary, bw.opens_outside(it.link))
                row.clicked.connect(lambda i=it: self.open_news(i))
                self.list.addWidget(row)
            self.more_b.setVisible(len(self.stories) + len(gnews) > 5)
        self.more_b.setText("Show less" if self.more else "Show more")

    def open_news(self, item: bw.NewsItem):
        if bw.opens_outside(item.link) or item.link in self.shown_outside:
            QDesktopServices.openUrl(QUrl(item.link))
            return
        dlg = ReadingView(item.title, item.source, item.link, self)

        def outside():
            QDesktopServices.openUrl(QUrl(item.link))
            self.shown_outside.add(item.link)                # (its row says so from now on)
            self.show_tab()
            self.status.setText(f"“{short(item.title, 60)}” can only be read on its website – opened in your browser.")
        dlg.outside.connect(outside)
        dlg.show_news(item, self.s)
        dlg.show()

    def open_story(self, story: bw.Story):
        dlg = ReadingView(story.wiki_title, "Wikipedia", story.url, self)
        dlg.show_wiki(story, self.s)
        dlg.show()


# ------------------------------------------------------------------ Want to read
class WishView(QWidget):
    open_world = Signal(object)

    def __init__(self, lib, settings, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.s = settings
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.hint = QLabel("Books you'd like to read – add them from Popular Now with the bookmark button. "
                           "Click one to see where to get it.", objectName="hint", wordWrap=True)
        lay.addWidget(self.hint)
        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(120, 170))
        self.grid.setGridSize(QSize(160, 250))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setWordWrap(True)
        self.grid.itemActivated.connect(self._open)
        self.grid.itemClicked.connect(self._open)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.grid, 1)
        self.books: list[bw.WorldBook] = []

    def refresh(self):
        self.books = [bw.WorldBook.from_dict(d) for d in self.lib.wishes() if d.get("key")]
        self.grid.clear()
        for b in self.books:
            it = QListWidgetItem(QIcon(placeholder_cover(b.title, b.author, 120, 170)),
                                 f"{short(b.title, 40)}\n{short(b.author, 30)}")
            it.setData(Qt.UserRole, b.key)
            self.grid.addItem(it)
        if not self.books:
            self.hint.setText("Nothing on your Want to read list yet – open a book in Popular Now and press the "
                              "bookmark button.")
        books = list(self.books)

        def done(files):
            if not alive(self):
                return
            by = {b.key: b for b in books}
            for i in range(self.grid.count()):
                it = self.grid.item(i)
                k = it.data(Qt.UserRole)
                if k in files and k in by:
                    it.setIcon(QIcon(world_cover(by[k], files[k], 120, 170)))
        run_in_thread(lambda: bw.covers(books, self.s), done, lambda _e: None)

    def _open(self, it):
        b = next((x for x in self.books if x.key == it.data(Qt.UserRole)), None)
        if b:
            self.open_world.emit(b)

    def _menu(self, pos):
        it = self.grid.itemAt(pos)
        if not it:
            return
        m = QMenu(self)
        m.addAction(theme.icon("bookmark-remove-outline"), "Take off Want to read",
                    lambda k=it.data(Qt.UserRole): (self.lib.remove_wish(k), self.refresh()))
        m.exec(self.grid.viewport().mapToGlobal(pos))


# ------------------------------------------------------------------ the one-time note + the switches
class OnlineChoices(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Online parts of the Library")
        self.s = settings
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Choose what the Library may fetch from the internet:", wordWrap=True))
        self.pop = QCheckBox("Popular Now – Open Library's trending books and subjects of your shelves, Project "
                             "Gutenberg's most downloaded, with covers")
        self.news = QCheckBox("Book World news – The Guardian, Literary Hub, Open Culture, NPR (books)")
        self.st = QCheckBox("Behind your books – Wikipedia (the titles of books you're reading are searched there)")
        self.gn = QCheckBox("Behind your books – also Google News (stories naming a book you're reading and its "
                            "author; sends those titles and authors to Google)")
        self.det = QCheckBox("Descriptions and details of your books – Open Library, Wikipedia (sends a book's title "
                             "and author)")
        for cb, attr in ((self.pop, "library_popular"), (self.news, "library_news"), (self.st, "library_stories"),
                         (self.gn, "library_google_news"), (self.det, "library_details_online")):
            cb.setChecked(bool(getattr(settings, attr, True)))
            lay.addWidget(cb)
        lay.addWidget(QLabel("Nothing about you is sent. You can change this any time in Settings → Library.",
                             objectName="hint", wordWrap=True))
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _save(self):
        self.s.library_popular = self.pop.isChecked()
        self.s.library_news = self.news.isChecked()
        self.s.library_stories = self.st.isChecked()
        self.s.library_google_news = self.gn.isChecked()
        self.s.library_details_online = self.det.isChecked()
        self.s.library_online_noted = self.s.library_details_noted = True
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        self.accept()


class OnlineNote(QFrame):
    changed = Signal()

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setObjectName("heroCard")
        self.s = settings
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 10, 14, 10)
        ic = QLabel()
        theme.icon_pixmap(ic, "earth", theme.ACCENT, size=22)
        lay.addWidget(ic)
        t = QLabel("<b>Online parts of the Library.</b> Popular Now, Book World and the descriptions of your books "
                   "load from Open Library, Wikipedia and public book-news feeds. Nothing about you is sent – only "
                   "the titles and authors of your books are looked up.", wordWrap=True)
        lay.addWidget(t, 1)
        ok = QPushButton("Got it")
        ok.clicked.connect(self._ok)
        ch = QPushButton("Choose…")
        ch.clicked.connect(self._choose)
        lay.addWidget(ok)
        lay.addWidget(ch)

    def _ok(self):
        self.s.library_online_noted = self.s.library_details_noted = True
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        self.hide()
        self.changed.emit()

    def _choose(self):
        if OnlineChoices(self.s, self).exec():
            self.hide()
            self.changed.emit()
