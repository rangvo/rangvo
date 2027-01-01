"""The Library's home (Phase 46): greeting, Continue reading, "What to read next?", New on your shelf, the reading
calendar – and the book details page.

Everything here comes from your own shelf and your own reading history (`library.Library`); nothing goes online
(the online parts – Popular Now and Book World – are Phase 47). Colours come from the skin's tokens and the global
style sheet (object names `homeCard`, `inkPill` …), so the page follows every skin; it was designed for "Paper".
"""
from __future__ import annotations

import datetime as dt
import os
from collections import OrderedDict

from PySide6.QtCore import (QDate, QEasingCurve, QEvent, QLocale, QObject, QPointF, QPropertyAnimation, QRectF, QSize,
                            Qt, Signal)
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
import time

from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QPlainTextEdit, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from .. import config
from ..library import READ_DAY_MIN_S, Book, Library
from ..reading_log import minutes_text
from . import theme

NAME_MAX = 40


# ------------------------------------------------------------------ small helpers
def esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def clean_name(s: str) -> str:
    return " ".join((s or "").split())[:NAME_MAX]


def placeholder_cover(title: str, author: str, w: int, h: int) -> QPixmap:
    """A plain, tidy cover for a book that has none: the skin's colours, the title in a serif face."""
    pm = QPixmap(w, h)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    seed = sum(map(ord, title or "?"))
    base = QColor(theme.ACCENT)                      # a calm colour of its own for each title
    base.setHsv((base.hue() + (seed * 47) % 200 - 60) % 360, max(70, min(150, base.saturation() - 40)), 150)
    base = base.darker(110 + seed % 50)
    g = QLinearGradient(0, 0, 0, h)
    g.setColorAt(0, base.lighter(130))
    g.setColorAt(1, base)
    p.setBrush(g)
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(0, 0, w, h), 6, 6)
    p.setPen(QPen(QColor(255, 255, 255, 70), 1))
    p.drawRoundedRect(QRectF(6, 6, w - 12, h - 12), 3, 3)
    f = QFont("Georgia")
    f.setPixelSize(max(10, int(w / 8.5)))
    p.setFont(f)
    p.setPen(QColor("#fbf6ee"))
    p.drawText(QRectF(12, 14, w - 24, h * 0.62), Qt.AlignHCenter | Qt.AlignVCenter | Qt.TextWordWrap,
               (title or "Untitled")[:90])
    f.setPixelSize(max(8, int(w / 13)))
    p.setFont(f)
    p.setPen(QColor(255, 255, 255, 190))
    p.drawText(QRectF(12, h * 0.72, w - 24, h * 0.2), Qt.AlignHCenter | Qt.TextWordWrap, (author or "")[:60])
    p.end()
    return pm


_COVERS: OrderedDict = OrderedDict()
COVERS_KEPT = 400                      # (about 30 MB of small covers)


def _cover_key(path: str, w: int, h: int, radius: float) -> tuple | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return path, st.st_mtime_ns, st.st_size, w, h, radius


def cover_kept(path: str, w: int, h: int, radius: float = 6) -> QPixmap | None:
    """The scaled cover, if it was made before."""
    return _COVERS.get(_cover_key(path, w, h, radius))


def cover_pixmap(book: Book, cover_file, w: int, h: int, radius: float = 6) -> QPixmap:
    """The book's cover scaled into w×h with rounded corners (or a placeholder)."""
    path = cover_file(book) if cover_file else ""
    key = _cover_key(path, w, h, radius) if path else None
    if key is not None and key in _COVERS:                 # (Phase 143: read and scaled once, not at every look at the Library)
        _COVERS.move_to_end(key)
        return _COVERS[key]
    src = QPixmap(path) if path else QPixmap()
    if src.isNull():
        return placeholder_cover(book.title, book.author, w, h)
    src = src.scaled(w, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    out = QPixmap(w, h)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
    p.setClipPath(clip)
    p.drawPixmap((w - src.width()) // 2, (h - src.height()) // 2, src)
    p.end()
    if key is not None:
        _COVERS[key] = out
        while len(_COVERS) > COVERS_KEPT:
            _COVERS.popitem(last=False)
    return out


def skeleton_cover(w: int, h: int) -> QPixmap:
    """Phase 102: a quiet grey stand-in, the size of a cover, while a list of books loads (the card keeps its size)."""
    pm = QPixmap(w, h)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    fill = QColor(theme.BORDER)
    fill.setAlpha(90)
    p.setBrush(fill)
    p.drawRoundedRect(QRectF(0, 0, w, h), 6, 6)
    line = QColor(theme.BORDER)
    p.setBrush(line)
    p.drawRoundedRect(QRectF(14, h * 0.62, w - 28, 7), 3, 3)
    p.drawRoundedRect(QRectF(26, h * 0.62 + 14, w - 52, 6), 3, 3)
    p.end()
    return pm


class _EdgeFade(QWidget):
    """A soft fade over one end of a row of covers: there is more that way."""

    def __init__(self, parent, left: bool):
        super().__init__(parent)
        self.left = left
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, _e):
        p = QPainter(self)
        c = QColor(theme.PANEL)
        g = QLinearGradient(0, 0, self.width(), 0)
        clear = QColor(c)
        clear.setAlpha(0)
        g.setColorAt(0, c if self.left else clear)
        g.setColorAt(1, clear if self.left else c)
        p.fillRect(self.rect(), g)


class RowArrows(QObject):
    """Phase 102 (the owner: Popular now needs arrows and a fade): ‹ › buttons over a long row of covers – each
    press slides one screenful – and a fade at the end that has more. The scroll bar is gone; the mouse wheel
    still scrolls the page."""
    FADE = 56

    def __init__(self, row: QListWidget):
        super().__init__(row)
        self.row = row
        row.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        row.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.fade_l, self.fade_r = _EdgeFade(row, True), _EdgeFade(row, False)
        self.back_b = self._button("chevron-left", "Back", -1)
        self.next_b = self._button("chevron-right", "More books", 1)
        self.anim = QPropertyAnimation(row.horizontalScrollBar(), b"value", self)
        self.anim.setDuration(260)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        sb = row.horizontalScrollBar()
        sb.valueChanged.connect(self.place)
        sb.rangeChanged.connect(self.place)
        row.installEventFilter(self)

    def _button(self, icon: str, tip: str, d: int) -> QToolButton:
        b = QToolButton(self.row, objectName="rowArrow", icon=theme.icon(icon))
        b.setToolTip(tip)
        b.setFixedSize(34, 34)
        b.setIconSize(QSize(20, 20))
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda: self.step(d))
        return b

    def step(self, d: int) -> None:
        sb = self.row.horizontalScrollBar()
        page = max(140, self.row.viewport().width() - 140)
        self.anim.stop()
        self.anim.setStartValue(sb.value())
        self.anim.setEndValue(max(0, min(sb.maximum(), sb.value() + d * page)))
        self.anim.start()

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Resize, QEvent.Show, QEvent.LayoutRequest):
            self.place()
        return False

    def place(self, *_a) -> None:
        sb = self.row.horizontalScrollBar()
        vp = self.row.viewport().geometry()
        idle = bool(self.row.property("skeleton"))          # (grey stand-ins while loading: nothing to slide)
        more_back, more_next = sb.value() > 0 and not idle, sb.value() < sb.maximum() and not idle
        top = vp.top() + 4
        h = vp.height() - 8
        self.fade_l.setGeometry(vp.left(), top, self.FADE, h)
        self.fade_r.setGeometry(vp.right() - self.FADE + 1, top, self.FADE, h)
        y = vp.top() + 162 // 2 - 17 + 4                        # (beside the middle of the covers)
        self.back_b.move(vp.left() + 4, y)
        self.next_b.move(vp.right() - 34 - 3, y)
        for w, on in ((self.fade_l, more_back), (self.back_b, more_back), (self.fade_r, more_next),
                      (self.next_b, more_next)):
            w.setVisible(on)
            w.raise_()


def initials_icon(name: str, size: int = 22) -> QIcon:
    """A round badge with someone's initials (authors in the side list) – no photos are fetched."""
    parts = [p for p in (name or "?").replace(".", " ").split() if p[:1].isalnum()]
    text = ((parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")) if parts else "?").upper()
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    c = QColor(theme.ACCENT)
    c.setHsv((c.hue() + sum(map(ord, name or "")) * 37) % 360, max(60, c.saturation() - 60), 160)
    p.setBrush(c)
    p.setPen(Qt.NoPen)
    p.drawEllipse(0, 0, size * 2, size * 2)
    f = QFont()
    f.setPixelSize(int(size * 0.85))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(pm.rect(), Qt.AlignCenter, text)
    p.end()
    return QIcon(pm)


def shadowed(w: QWidget, blur: int = 24, dy: int = 8) -> QWidget:
    eff = QGraphicsDropShadowEffect(w)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.setColor(QColor(0, 0, 0, 70))
    w.setGraphicsEffect(eff)
    return w


def card(name: str = "homeCard") -> tuple[QFrame, QVBoxLayout]:
    f = QFrame(objectName=name)
    lay = QVBoxLayout(f)
    lay.setContentsMargins(22, 18, 22, 18)
    lay.setSpacing(10)
    return f, lay


def short(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def part_label(b: Book) -> str:
    if not b.series:
        return ""
    n = b.series_index
    num = (str(int(n)) if float(n).is_integer() else f"{n:g}") if n else ""
    return f"{b.series}" + (f" · Book {num}" if num else "")


# ------------------------------------------------------------------ the week strip of the reading calendar
class WeekStrip(QWidget):
    """Seven days. Today has a filled circle; a day you read on has a dot; with a daily goal, a ring around the date
    fills up to the goal. Click a day to see what you read."""
    day_clicked = Signal(object)                       # datetime.date

    def __init__(self, parent=None):
        super().__init__(parent)
        self.days: list[dt.date] = []
        self.secs: dict[str, float] = {}
        self.goal_s = 0.0
        self.selected: dt.date | None = None
        self.setMinimumHeight(92)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_week(self, days: list[dt.date], secs: dict[str, float], goal_s: float, selected: dt.date | None):
        self.days, self.secs, self.goal_s, self.selected = days, secs, goal_s, selected
        self.update()

    def _col(self, i: int) -> QRectF:
        w = self.width() / max(1, len(self.days))
        return QRectF(i * w, 0, w, self.height())

    def mousePressEvent(self, e):
        for i, d in enumerate(self.days):
            if self._col(i).contains(e.position()) and d <= dt.date.today():
                self.selected = d
                self.update()
                self.day_clicked.emit(d)
                return

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        today = dt.date.today()
        loc = QLocale()
        for i, d in enumerate(self.days):
            r = self._col(i)
            cx = r.center().x()
            secs = self.secs.get(d.isoformat(), 0.0)
            future = d > today
            name = loc.dayName(QDate(d.year, d.month, d.day).dayOfWeek(), QLocale.ShortFormat)
            f = QFont(self.font())
            f.setPointSizeF(9)
            p.setFont(f)
            p.setPen(QColor(theme.ACCENT if secs >= READ_DAY_MIN_S else (theme.DISABLED if future else theme.MUTED)))
            p.drawText(QRectF(r.x(), 0, r.width(), 20), Qt.AlignCenter, name)
            circle = QRectF(cx - 19, 26, 38, 38)
            if d == self.selected or d == today:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(theme.ACCENT) if d == self.selected else QColor(theme.SELECT))
                p.drawEllipse(circle)
            if self.goal_s > 0 and secs > 0 and not future:
                frac = min(1.0, secs / self.goal_s)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(theme.BORDER), 3))
                p.drawEllipse(circle.adjusted(-4, -4, 4, 4))
                p.setPen(QPen(QColor(theme.OK if frac >= 1 else theme.ACCENT), 3, Qt.SolidLine, Qt.RoundCap))
                p.drawArc(circle.adjusted(-4, -4, 4, 4), 90 * 16, -int(360 * 16 * frac))
            f.setPointSizeF(12)
            f.setBold(d == today)
            p.setFont(f)
            p.setPen(QColor(theme.ON_ACCENT) if d == self.selected else
                     QColor(theme.DISABLED if future else theme.TEXT))
            p.drawText(circle, Qt.AlignCenter, str(d.day))
            if secs >= READ_DAY_MIN_S:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(theme.ACCENT))
                p.drawEllipse(QPointF(cx, 78), 3, 3)
        p.end()


# ------------------------------------------------------------------ "What to read next?"
class StartPicker(QDialog):
    """Start reading: up to three picks from your shelf (next in a series, newest, a short read) + Surprise me, and –
    with a daily goal – an optional timed reading session."""

    def __init__(self, lib: Library, settings, cover_file, parent=None):
        super().__init__(parent)
        self.setWindowTitle("What to read next?")
        self.lib = lib
        self.chosen: str = ""
        self.minutes = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(QLabel("What to read next?", objectName="homeH2"))
        picks = lib.suggestions()
        row = QHBoxLayout()
        row.setSpacing(14)
        if not lib.all():
            lay.addWidget(QLabel("Your shelf is empty – add some books (or download them) and they'll show up here.",
                                 objectName="hint", wordWrap=True))
        elif not picks:
            lay.addWidget(QLabel("You've opened every book on your shelf. Try Surprise me, or add new books.",
                                 objectName="hint", wordWrap=True))
        for reason, b in picks:
            c, cl = card("homeCard")
            c.setFixedWidth(210)
            cov = QLabel()
            cov.setPixmap(cover_pixmap(b, cover_file, 120, 176))
            cov.setAlignment(Qt.AlignCenter)
            cl.addWidget(cov)
            k = QLabel(reason.upper() if len(reason) < 28 else reason, objectName="kicker", wordWrap=True)
            cl.addWidget(k)
            t = QLabel(esc(short(b.title, 70)), wordWrap=True)
            t.setStyleSheet("font-weight:600;")
            cl.addWidget(t)
            if b.author:
                cl.addWidget(QLabel(esc(short(b.author, 50)), objectName="hint", wordWrap=True))
            cl.addStretch(1)
            go = QPushButton("Read", objectName="inkPill")
            go.clicked.connect(lambda _c=False, bid=b.id: self._choose(bid))
            cl.addWidget(go)
            row.addWidget(c)
        row.addStretch(1)
        lay.addLayout(row)
        goal = int(getattr(settings, "reading_goal_min", 0) or 0)
        self.timed = QCheckBox(f"Make it a {goal}-minute reading session (a timer counts only real reading)")
        self.timed.setVisible(goal > 0)
        self._goal = goal
        lay.addWidget(self.timed)
        bottom = QHBoxLayout()
        sur = QPushButton(theme.icon("dice-5-outline"), "Surprise me")
        sur.setEnabled(bool(lib.all()))
        sur.clicked.connect(self._surprise)
        bottom.addWidget(sur)
        bottom.addStretch(1)
        close = QPushButton("Not now")
        close.clicked.connect(self.reject)
        bottom.addWidget(close)
        lay.addLayout(bottom)

    def _choose(self, book_id: str):
        self.chosen = book_id
        self.minutes = self._goal if self._goal > 0 and self.timed.isChecked() else 0
        self.accept()

    def _surprise(self):
        b = self.lib.surprise()
        if b:
            self._choose(b.id)


# ------------------------------------------------------------------ edit a book's details
class EditDetails(QDialog):
    def __init__(self, b: Book, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit details")
        self.b = b
        f = QFormLayout(self)
        self.title = QLineEdit(b.title)
        self.author = QLineEdit(b.author)
        self.series = QLineEdit(b.series, placeholderText="e.g. Mistborn")
        self.index = QDoubleSpinBox(minimum=0, maximum=9999, decimals=1, value=b.series_index or 0)
        self.index.setSpecialValueText("–")
        self.lang = QLineEdit(b.language)
        self.year = QLineEdit(b.year)
        self.year.setMaxLength(4)
        self.publisher = QLineEdit(b.publisher)
        self.desc = QPlainTextEdit(b.description)
        self.desc.setMinimumHeight(120)
        for label, w in (("Title", self.title), ("Author", self.author), ("Series", self.series),
                         ("Number in series", self.index), ("Language", self.lang), ("Year", self.year),
                         ("Publisher", self.publisher), ("Description", self.desc)):
            f.addRow(label, w)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def apply(self) -> None:
        b = self.b
        if self.title.text().strip() and self.title.text().strip() != b.title:
            b.title_from = "user"                         # (never replaced by a file name or a look-up again)
        if self.desc.toPlainText().strip() != b.description:
            b.desc_source = "user" if self.desc.toPlainText().strip() else ""
        b.title = self.title.text().strip() or b.title
        b.author = self.author.text().strip()
        b.series = self.series.text().strip()
        b.series_index = self.index.value() if b.series else 0.0
        b.language = self.lang.text().strip()
        b.year = self.year.text().strip()
        b.publisher = self.publisher.text().strip()
        b.description = self.desc.toPlainText().strip()[:4000]


# ------------------------------------------------------------------ the book details page
class _PanelBody(QWidget):
    """The details page's background: a light panel that starts behind the lower part of the cover, so the cover
    sits half on the page and half on the panel."""

    def __init__(self):
        super().__init__(objectName="homeBody")
        self.anchor: QWidget | None = None
        self.above: list[QWidget] = []          # what must stay above the panel's edge (the progress line)

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.BG))
        if self.anchor is not None:
            g = self.anchor.geometry()
            low = max([w.geometry().bottom() for w in self.above if w.isVisible()] or [0]) + 26
            top = min(g.bottom() - 70, max(g.top() + int(g.height() * 0.5), low))
            r = QRectF(self.rect().adjusted(24, 0, -24, -18))
            r.setTop(top)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(theme.BORDER), 1))
            p.setBrush(QColor(theme.PANEL))
            p.drawRoundedRect(r, 18, 18)
        p.end()


def photo_icon(path: str, size: int = 22) -> QIcon:
    """A round portrait for the side list (Phase 49)."""
    pm = round_photo(path, size * 2)
    return QIcon(pm) if pm is not None else QIcon()


def round_photo(path: str, size: int):
    src = QPixmap(path) if path else QPixmap()
    if src.isNull():
        return None
    src = src.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    out = QPixmap(size, size)
    out.fill(Qt.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.Antialiasing)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, size, size))
    p.setClipPath(clip)
    p.drawPixmap((size - src.width()) // 2, (size - src.height()) // 4, src)     # (faces sit high in portraits)
    p.end()
    return out


class BookDetails(QWidget):
    back = Signal()
    read = Signal(str)                       # book id
    act = Signal(str, str)                   # path, where (the shared Act-on-file verbs)
    changed = Signal()
    open_world = Signal(object)              # Phase 49: one of the author's other books (book_world.WorldBook)
    show_other = Signal(str)                 # Phase 49: another book of the series on your shelf

    def __init__(self, lib: Library, cover_file, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.cover_file = cover_file
        self.book: Book | None = None
        self.s = None                    # the settings (set by LibraryPage) – for the online look-up
        self._looking = ""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.setContentsMargins(16, 8, 16, 0)
        self.back_b = QPushButton(theme.icon("arrow-left", theme.ACCENT), "Library")
        self.back_b.setObjectName("linkButton")
        self.back_b.clicked.connect(self.back.emit)
        top.addWidget(self.back_b)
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
        b.setSpacing(0)
        # --- upper part: cover + title block
        upper = QHBoxLayout()
        upper.setSpacing(40)
        self.cover = shadowed(QLabel(), 34, 14)
        self.cover.setFixedSize(230, 340)
        upper.addWidget(self.cover, 0, Qt.AlignTop)
        self.body.anchor = self.cover
        tb = QVBoxLayout()
        tb.setSpacing(8)
        self.series_l = QLabel(objectName="kicker")
        self.title_l = QLabel(objectName="bookTitleBig", wordWrap=True)
        self.title_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.author_l = QLabel(wordWrap=True)
        self.author_l.setStyleSheet("font-size:12.5pt;font-weight:600;")
        self.tag_l = QLabel(objectName="hint", wordWrap=True)
        self.tag_l.setStyleSheet("font-style:italic;font-size:10.5pt;")
        self.subtitle_l = QLabel(wordWrap=True)                     # Phase 49
        self.subtitle_l.setStyleSheet("font-family:Georgia,Cambria,serif;font-size:13pt;font-style:italic;")
        self.rating_l = QLabel(objectName="hint")
        self.rating_l.setTextFormat(Qt.RichText)
        self.length_l = QLabel(objectName="hint", wordWrap=True)
        self.chips = QHBoxLayout()
        self.chips.setSpacing(6)
        self.prog_text = QLabel(objectName="hint")
        self.prog = QProgressBar(objectName="thinBar", textVisible=False, maximum=1000)
        self.prog.setMaximumWidth(420)
        btns = QHBoxLayout()
        btns.setSpacing(10)
        self.read_b = QPushButton(objectName="inkPill")
        self.read_b.clicked.connect(lambda: self.book and self.read.emit(self.book.id))
        btns.addWidget(self.read_b)
        btns.addSpacing(14)

        def rtool(icon, tip, fn):
            t = QToolButton(objectName="roundTool", icon=theme.icon(icon))
            t.setIconSize(QSize(18, 18))
            t.setToolTip(tip)
            t.clicked.connect(fn)
            btns.addWidget(t)
            return t
        self.fav_b = rtool("star-outline", "Favourite on/off", self._fav)
        rtool("folder-open-outline", "Show in folder", self._reveal)
        self.more_b = rtool("dots-horizontal", "More: convert, edit, OCR …", self._more)
        rtool("pencil-outline", "Edit details", self._edit)
        btns.addStretch(1)
        for w in (self.series_l, self.title_l, self.subtitle_l, self.author_l, self.rating_l, self.length_l):
            tb.addWidget(w)
        tb.addLayout(self.chips)
        tb.addSpacing(10)
        tb.addLayout(btns)
        tb.addSpacing(8)
        tb.addWidget(self.prog_text)
        tb.addWidget(self.prog)
        tb.addStretch(1)
        self.body.above = [self.prog_text, self.prog]
        upper.addLayout(tb, 1)
        b.addLayout(upper)
        b.addSpacing(26)
        # --- lower part (drawn on the panel): description + facts
        panel = QWidget()
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(0, 0, 0, 0)
        cols = QHBoxLayout()
        cols.setSpacing(40)
        left = QVBoxLayout()
        left.setSpacing(12)
        left.addWidget(QLabel("About this book", objectName="homeH2"))
        self.desc = QLabel(wordWrap=True)
        self.desc.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.desc.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.desc.setStyleSheet("font-size:10.5pt;line-height:150%;")
        left.addWidget(self.desc)
        src = QHBoxLayout()
        self.src_l = QLabel(objectName="hint", wordWrap=True)
        self.find_b = QPushButton(theme.icon("cloud-search-outline"), "Find details online", objectName="linkButton")
        self.find_b.setToolTip("Find details online")
        self.find_b.clicked.connect(lambda: self.lookup(force=True))
        src.addWidget(self.src_l, 1)
        src.addWidget(self.find_b)
        left.addLayout(src)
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
        pl.addLayout(cols)
        # --- Phase 49: the series around this book, and the author
        self.series_box = QLabel(wordWrap=True)
        self.series_box.setTextFormat(Qt.RichText)
        self.series_box.linkActivated.connect(lambda bid: self.show_other.emit(bid))
        pl.addSpacing(18)
        pl.addWidget(self.series_box)
        self.author_box = QWidget()
        al = QHBoxLayout(self.author_box)
        al.setContentsMargins(0, 22, 0, 0)
        al.setSpacing(24)
        self.author_pic = QLabel()
        self.author_pic.setFixedSize(112, 112)
        al.addWidget(self.author_pic, 0, Qt.AlignTop)
        ac = QVBoxLayout()
        ac.setSpacing(6)
        ac.addWidget(QLabel("About the author", objectName="homeH2"))
        self.author_name = QLabel()
        self.author_name.setStyleSheet("font-size:12pt;font-weight:600;")
        self.author_life = QLabel(objectName="hint")
        self.author_bio = QLabel(wordWrap=True)
        self.author_bio.setTextFormat(Qt.RichText)
        self.author_bio.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.author_bio.linkActivated.connect(self._bio_link)
        self.author_src = QLabel(objectName="hint")
        self.more_l = QLabel("More by this author", objectName="kicker")
        self.more_row = QListWidget(objectName="shelfRow")
        self.more_row.setViewMode(QListWidget.IconMode)
        self.more_row.setFlow(QListWidget.LeftToRight)
        self.more_row.setWrapping(False)
        self.more_row.setMovement(QListWidget.Static)
        self.more_row.setIconSize(QSize(80, 118))
        self.more_row.setGridSize(QSize(112, 178))
        self.more_row.setWordWrap(True)
        self.more_row.setFixedHeight(194)
        self.more_row.itemClicked.connect(self._more_clicked)
        for w in (self.author_name, self.author_life, self.author_bio, self.author_src, self.more_l, self.more_row):
            ac.addWidget(w)
        al.addLayout(ac, 1)
        pl.addWidget(self.author_box)
        self._bio_full = ""
        self._works: list = []
        b.addWidget(panel)
        b.addStretch(1)

    def show_book(self, book_id: str) -> bool:
        b = self.lib.get(book_id)
        if not b:
            return False
        self.book = b
        self.cover.setPixmap(cover_pixmap(b, self.cover_file, 230, 340, 8))
        self.series_l.setText(esc(part_label(b)).upper())
        self.series_l.setVisible(bool(b.series))
        self.title_l.setText(esc(b.title))
        self.subtitle_l.setText(esc(b.subtitle))
        self.subtitle_l.setVisible(bool(b.subtitle))
        self.author_l.setText(esc(b.author or "Author not known"))
        self.tag_l.hide()
        if b.rating_count:
            full = int(b.rating + 0.25)
            self.rating_l.setText(f"<span style='color:{theme.WARN};font-size:12pt;'>{'★' * full}{'☆' * (5 - full)}"
                                  f"</span> <b>{b.rating:.2f}</b> · {b.rating_count:,} rating"
                                  f"{'s' if b.rating_count != 1 else ''} on Open Library")
        self.rating_l.setVisible(bool(b.rating_count))
        from ..book_meta import reading_time
        bits = [f"{b.pages} pages" if b.pages else "", f"about {b.words:,} words" if b.words else ""]
        rt = reading_time(b.words, b.pages)
        if rt:
            bits.append(f"{rt} to read")
        pace = self.lib.pace()
        if pace and b.pages:
            left = max(0, b.pages - b.page - 1) if b.progress else b.pages
            mine = reading_time(0, left, pace)
            if mine:
                bits.append(f"{mine} {'left ' if b.progress else ''}at your pace")
        self.length_l.setText(" · ".join(x for x in bits if x))
        while self.chips.count():
            w = self.chips.takeAt(0).widget()
            if w:
                w.deleteLater()
        for sub in b.subjects[:5]:
            self.chips.addWidget(QLabel(esc(short(sub, 32)), objectName="chip"))
        self.chips.addStretch(1)
        if b.done:
            self.read_b.setText("Read again  ↗")
            self.prog_text.setText("Finished" + (f" on {dt.date.fromtimestamp(b.finished):%d %b %Y}"
                                                 if b.finished else ""))
        elif b.progress > 0 or b.last_opened:
            self.read_b.setText("Resume reading  ↗")
            self.prog_text.setText(f"Page {b.page + 1} of {b.pages or '?'} · {b.progress:.0f}%")
        else:
            self.read_b.setText("Start reading  ↗")
            self.prog_text.setText("Not started yet")
        self.prog.setValue(int(b.progress * 10))
        self.prog.setVisible(b.progress > 0)
        self.fav_b.setIcon(theme.icon("star" if b.favorite else "star-outline",
                                      theme.WARN if b.favorite else theme.TEXT))
        self.desc.setText(esc(b.description).replace("\n", "<br><br>") if b.description else
                          "<i>No description yet.</i>")
        self.src_l.setText({"openlibrary": "Description from Open Library (openlibrary.org).",
                            "wikipedia": "Description from Wikipedia – CC BY-SA 4.0.",
                            "googlebooks": "Description from Google Books.",
                            "opening": "No description was found online – these are the book's own first lines.",
                            "file": "Description from the book file itself.",
                            "user": "Description written by you."}.get(b.desc_source, ""))
        self._facts(b)
        self._series(b)
        self._author(b)
        from ..book_world import needs_details
        if needs_details(b) and self.s is not None and self._looking != b.id:
            self.lookup()
        return True

    # ---- Phase 49: series and author
    def _series(self, b: Book):
        if not b.series:
            self.series_box.hide()
            return
        books = self.lib.query(f"series:{b.series}")
        idx = next((i for i, x in enumerate(books) if x.id == b.id), -1)
        link = f"color:{theme.ACCENT};text-decoration:none;"
        parts = [f"<b>{esc(part_label(b))}</b> – {len(books)} book{'s' if len(books) != 1 else ''} of this series "
                 f"on your shelf"]
        if idx > 0:
            p = books[idx - 1]
            parts.append(f"‹ Before: <a href='{p.id}' style='{link}'>{esc(short(p.title, 60))}</a>")
        if 0 <= idx < len(books) - 1:
            n = books[idx + 1]
            parts.append(f"Next: <a href='{n.id}' style='{link}'>{esc(short(n.title, 60))}</a> ›")
        self.series_box.setText("&nbsp;&nbsp;·&nbsp;&nbsp;".join(parts))
        self.series_box.show()

    def _author(self, b: Book):
        from ..book_meta import is_junk_author
        name = (b.author or "").split(",")[0].strip()
        if not name or is_junk_author(name):
            self.author_box.hide()
            return
        info = self.lib.get_author(name)
        self._fill_author(name, info)
        online = self.s is not None and bool(getattr(self.s, "library_details_online", True))
        if online and (not info or (not info.get("checked") and not info.get("bio"))) and \
                getattr(self, "_author_looking", "") != name:
            self._author_looking = name
            from .. import book_world as bw
            from .bridge import run_in_thread
            key = b.author_key

            def work():
                data = bw.author_info(name, key, self.s)
                data["checked"] = time.time()
                self.lib.set_author(name, data)
                return data

            def done(data):
                self._author_looking = ""
                try:
                    if self.book is not None and (self.book.author or "").split(",")[0].strip() == name:
                        self._fill_author(name, data)
                except RuntimeError:
                    pass
            run_in_thread(work, done, lambda _e: setattr(self, "_author_looking", ""))

    def _fill_author(self, name: str, info: dict):
        self.author_box.show()
        self.author_name.setText(esc(info.get("name") or name))
        life = " – ".join(x for x in (info.get("born", ""), info.get("died", "")) if x)
        if info.get("born") and not info.get("died"):
            life = f"Born {info['born']}"
        self.author_life.setText(esc(life))
        self.author_life.setVisible(bool(life))
        pm = round_photo(info.get("photo", ""), 112)
        if pm is None:
            big = initials_icon(name, 56).pixmap(112, 112)
            self.author_pic.setPixmap(big)
        else:
            self.author_pic.setPixmap(pm)
        bio = info.get("bio", "")
        self._bio_full = bio
        if bio:
            self.author_bio.setText(self._bio_html(expanded=False))
        else:
            self.author_bio.setText(f"<span style='color:{theme.MUTED}'>"
                                    + ("Looking for the author online…" if not info.get("checked") else
                                       "No life story of this author was found online.") + "</span>")
        src = {"openlibrary": "From Open Library", "wikipedia": "From Wikipedia – CC BY-SA 4.0"}.get(
            info.get("source", ""), "")
        self.author_src.setText(src)
        self.author_src.setVisible(bool(src))
        self._works = info.get("works") or []
        own = {(x.title or "").lower() for x in self.lib.all()}
        self.more_row.clear()
        from ..book_world import WorldBook, cached_cover
        for w in self._works:
            if (w.get("title") or "").lower() in own:
                continue
            path = cached_cover(int(w.get("cover_id") or 0), "M")
            wb = WorldBook(key=w["key"], title=w["title"], authors=[info.get("name") or name],
                           year=int(w.get("year") or 0), cover_id=int(w.get("cover_id") or 0))
            pm = cover_pixmap(wb, (lambda _b, p=path: p) if path else None, 80, 118)
            it = QListWidgetItem(QIcon(pm), short(w["title"], 30) + (f"\n{w['year']}" if w.get("year") else ""))
            it.setData(Qt.UserRole, w["key"])
            it.setToolTip(w["title"])
            self.more_row.addItem(it)
        has_more = self.more_row.count() > 0
        self.more_l.setVisible(has_more)
        self.more_row.setVisible(has_more)
        if has_more and self.s is not None:
            todo = [w for w in self._works if w.get("cover_id") and not cached_cover(int(w["cover_id"]), "M")]
            if todo:
                from .. import book_world as bw
                from .bridge import run_in_thread
                run_in_thread(lambda: [bw.cover_file(int(w["cover_id"]), "M", self.s) for w in todo[:8]],
                              lambda _r: self._refresh_more_covers(), lambda _e: None)

    def _refresh_more_covers(self):
        from ..book_world import WorldBook, cached_cover
        try:
            for i in range(self.more_row.count()):
                it = self.more_row.item(i)
                w = next((x for x in self._works if x["key"] == it.data(Qt.UserRole)), None)
                path = cached_cover(int(w.get("cover_id") or 0), "M") if w else ""
                if path:
                    wb = WorldBook(key=w["key"], title=w["title"])
                    it.setIcon(QIcon(cover_pixmap(wb, lambda _b, p=path: p, 80, 118)))
        except RuntimeError:
            pass

    def _bio_html(self, expanded: bool) -> str:
        bio = self._bio_full
        link = f"color:{theme.ACCENT};text-decoration:none;"
        if expanded or len(bio) <= 520:
            return esc(bio).replace("\n", "<br><br>") + (f" <a href='less' style='{link}'>Show less</a>"
                                                          if len(bio) > 520 else "")
        return esc(short(bio, 500)) + f" <a href='more' style='{link}'>Read more</a>"

    def _bio_link(self, which: str):
        self.author_bio.setText(self._bio_html(expanded=which == "more"))

    def _more_clicked(self, it):
        w = next((x for x in self._works if x["key"] == it.data(Qt.UserRole)), None)
        if w:
            from ..book_world import WorldBook
            self.open_world.emit(WorldBook(key=w["key"], title=w["title"], authors=[self.author_name.text()],
                                           year=int(w.get("year") or 0), cover_id=int(w.get("cover_id") or 0)))

    def lookup(self, force: bool = False):
        """Phase 48: fill the description and details from the internet (in the background)."""
        b = self.book
        if b is None or self._looking == b.id:
            return
        from .. import book_world as bw
        from .bridge import run_in_thread
        online = bool(getattr(self.s, "library_details_online", True))
        self._looking = b.id
        self.find_b.setEnabled(False)
        if online:
            self.src_l.setText("Looking this book up online…")
        bid = b.id

        def work():
            info = bw.lookup_book(b, self.s) if online else {}
            fresh = self.lib.get(bid) or b
            return bw.apply_details(self.lib, fresh, info, asked=online), info

        def done(r):
            try:
                self.find_b.setEnabled(True)
            except RuntimeError:
                return
            self._looking = ""
            changed, info = r
            if self.book is not None and self.book.id == bid:
                self.show_book(bid)
                if force and not info:
                    self.src_l.setText(self.src_l.text() + ("  Nothing more was found online." if online else
                                                            "  (Looking online is off – Settings → Library.)"))
            if changed:
                self.changed.emit()

        def fail(msg):
            try:
                self.find_b.setEnabled(True)
                self._looking = ""
                self.src_l.setText(f"Couldn't look it up: {msg[:120]}")
            except RuntimeError:
                pass
        run_in_thread(work, done, fail)

    def _facts(self, b: Book):
        while self.facts.count():
            w = self.facts.takeAt(0).widget()
            if w:
                w.deleteLater()
        try:
            size = os.path.getsize(b.path)
        except OSError:
            size = -1
        secs = self.lib.book_seconds(b.id)
        rows = [("Format", b.fmt), ("Pages", str(b.pages) if b.pages else ""),
                ("Words", f"about {b.words:,}" if b.words else ""), ("Language", b.language),
                ("Series", part_label(b)), ("Edition", b.edition), ("Publisher", b.publisher),
                ("First published", b.year), ("ISBN-13", b.isbn if len(b.isbn) == 13 else ""),
                ("ISBN-10", b.isbn10 or (b.isbn if len(b.isbn) == 10 else "")), ("Audience", b.maturity),
                ("Subjects", ", ".join(b.subjects[:8])),
                ("File size", ("file missing" if size < 0 else f"{size / 1048576:.1f} MB" if size >= 1048576
                               else f"{max(1, round(size / 1024))} KB")),
                ("Added", f"{dt.date.fromtimestamp(b.added):%d %b %Y}" if b.added else ""),
                ("Last read", f"{dt.date.fromtimestamp(b.last_opened):%d %b %Y}" if b.last_opened else ""),
                ("Time read", minutes_text(secs) if secs >= 60 else ""),
                ("Bookmarks", str(len(b.bookmarks)) if b.bookmarks else ""),
                ("Tags", ", ".join(b.tags))]
        r = 0
        for label, value in rows:
            if not value:
                continue
            k = QLabel(label, objectName="factLabel")
            v = QLabel(esc(value), wordWrap=True)
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.facts.addWidget(k, r, 0, Qt.AlignTop)
            self.facts.addWidget(v, r, 1)
            r += 1
        self.facts.setColumnStretch(1, 1)

    def _fav(self):
        if self.book:
            self.book.favorite = not self.book.favorite
            self.lib.update(self.book)
            self.show_book(self.book.id)
            self.changed.emit()

    def _reveal(self):
        if self.book:
            from .files import show_in_folder
            show_in_folder(self.book.path)

    def _more(self):
        if not self.book:
            return
        from .file_actions import add_file_actions
        m = QMenu(self)
        add_file_actions(m, self.act.emit, self.book.path, skip=("library",), os_open=True, reveal=False,
                         parent=self)
        m.exec(self.more_b.mapToGlobal(self.more_b.rect().bottomLeft()))

    def _edit(self):
        if not self.book:
            return
        dlg = EditDetails(self.book, self)
        if dlg.exec():
            dlg.apply()
            self.lib.update(self.book)
            self.show_book(self.book.id)
            self.changed.emit()


# ------------------------------------------------------------------ the home
class HomeView(QWidget):
    open_book = Signal(str)                  # book id
    show_details = Signal(str)               # book id
    show_shelf = Signal(str)                 # shelf key ("all", "series:…")
    start_session = Signal(str, int)         # book id, minutes
    open_world = Signal(object)              # Phase 47: a book from Popular Now (book_world.WorldBook)

    def __init__(self, lib: Library, settings, cover_file, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.s = settings
        self.cover_file = cover_file
        self.week_start = self._week_start(dt.date.today())
        self.selected_day: dt.date = dt.date.today()
        self.cur_id = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        area = QScrollArea(objectName="homeScroll")
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget(objectName="homeBody")
        area.setWidget(body)
        outer.addWidget(area)
        grid = QGridLayout(body)
        grid.setContentsMargins(4, 6, 8, 16)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(18)
        from .library_world import BookWorldCard, OnlineNote, PopularCard     # Phase 47: the online half
        self.note = OnlineNote(settings)
        self.note.changed.connect(self.refresh)
        self.popular = PopularCard(settings, lib=lib)
        self.popular.open_world.connect(self.open_world.emit)
        self.world = BookWorldCard(settings, self._story_books)
        grid.addWidget(self.note, 0, 0, 1, 2)
        grid.addWidget(self._greeting(), 1, 0)
        grid.addWidget(self._continue(), 1, 1)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.setSpacing(18)
        right.setSpacing(18)
        left.addWidget(self.popular)
        left.addWidget(self._shelf_row())
        left.addStretch(1)
        right.addWidget(self._calendar())
        right.addWidget(self.world)
        right.addStretch(1)
        grid.addLayout(left, 2, 0)
        grid.addLayout(right, 2, 1)
        grid.setColumnStretch(0, 5)
        grid.setColumnStretch(1, 6)
        grid.setRowStretch(3, 1)

    # -------------------------------------------------- greeting
    def _greeting(self) -> QFrame:
        c, lay = card("heroCard")
        lay.setContentsMargins(26, 22, 26, 22)
        lay.setSpacing(14)
        self.hello = QLabel(objectName="homeHello", wordWrap=True)
        self.hello.setTextFormat(Qt.RichText)
        self.hello.linkActivated.connect(lambda _l: self.edit_name())
        lay.addWidget(self.hello)
        self.ask = QWidget()
        al = QHBoxLayout(self.ask)
        al.setContentsMargins(0, 0, 0, 0)
        self.name_edit = QLineEdit(placeholderText="What should we call you?")
        self.name_edit.setMaxLength(NAME_MAX)
        self.name_edit.returnPressed.connect(self._save_asked_name)
        ok = QPushButton("Save")
        ok.clicked.connect(self._save_asked_name)
        from . import ready                           # (Phase 88: the "not available yet" rule)
        ready.needs(ok, lambda: bool(self.name_edit.text().strip()), "Type your name first")
        later = QPushButton("Not now", objectName="linkButton")
        later.clicked.connect(self._skip_name)
        al.addWidget(self.name_edit, 1)
        al.addWidget(ok)
        al.addWidget(later)
        lay.addWidget(self.ask)
        tiles = QHBoxLayout()
        tiles.setSpacing(12)
        self.streak_big, self.streak_sub = self._tile(tiles, "fire")
        self.today_big, self.today_sub = self._tile(tiles, "timer-outline")
        lay.addLayout(tiles)
        self.today_bar = QProgressBar(objectName="thinBar", textVisible=False, maximum=1000)
        lay.addWidget(self.today_bar)
        lay.addStretch(1)
        row = QHBoxLayout()
        self.start_b = QPushButton("Start reading  ↗", objectName="inkPill")
        self.start_b.setToolTip("Start reading")
        self.start_b.clicked.connect(self.start_reading)
        row.addWidget(self.start_b)
        row.addStretch(1)
        lay.addLayout(row)
        return c

    def _tile(self, parent_lay, icon: str):
        t = QFrame(objectName="statTile")
        tl = QGridLayout(t)
        tl.setContentsMargins(14, 10, 14, 10)
        big = QLabel(objectName="statBig")
        sub = QLabel(objectName="hint", wordWrap=True)      # (27 Dec: "read today to start a streak" made the page
        ic = QLabel()                                       # 30 px too wide for a 1366 screen on Windows)
        sub.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        theme.icon_pixmap(ic, icon, theme.ACCENT, size=20)
        tl.addWidget(big, 0, 0)
        tl.addWidget(ic, 0, 1, Qt.AlignRight | Qt.AlignTop)
        tl.addWidget(sub, 1, 0, 1, 2)
        parent_lay.addWidget(t, 1)
        return big, sub

    def _refresh_greeting(self):
        name = clean_name(getattr(self.s, "display_name", ""))
        link = f"color:{theme.TEXT};text-decoration:none;"
        if name:
            self.hello.setText(f"Happy reading,<br><a href='name' style='{link}'>{esc(name)}</a>!")
            self.hello.setToolTip("Click your name to change it")
        elif getattr(self.s, "name_asked", False):
            self.hello.setText(f"Happy reading!<span style='font-size:10pt;'>&nbsp;&nbsp;"
                               f"<a href='name' style='color:{theme.ACCENT};'>add your name</a></span>")
            self.hello.setToolTip("")
        else:
            self.hello.setText("Happy reading!")         # the "What should we call you?" row asks below
        self.ask.setVisible(not name and not getattr(self.s, "name_asked", False))
        streak = self.lib.streak()
        if streak:
            self.streak_big.setText(f"{streak}-day")
            self.streak_sub.setText("streak")
        else:
            self.streak_big.setText("0 days")
            self.streak_sub.setText("read today to start a streak")
        today = self.lib.seconds_on(dt.date.today().isoformat())
        goal = int(getattr(self.s, "reading_goal_min", 0) or 0)
        self.today_big.setText(minutes_text(today))
        self.today_sub.setText(f"today · goal {goal} min" if goal else "today")
        self.today_bar.setVisible(goal > 0)
        if goal:
            self.today_bar.setValue(int(min(1.0, today / (goal * 60)) * 1000))

    def _save_name(self, name: str):
        self.s.display_name = clean_name(name)
        self.s.name_asked = True
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001 - the name still shows this session
            pass
        self._refresh_greeting()

    def _save_asked_name(self):
        if self.name_edit.text().strip():
            self._save_name(self.name_edit.text())

    def _skip_name(self):
        self.s.name_asked = True
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001
            pass
        self._refresh_greeting()

    def edit_name(self):
        name, ok = QInputDialog.getText(self, "Your name", "What should the Library call you?\n"
                                        "(kept only on this PC – leave empty for no name)",
                                        text=getattr(self.s, "display_name", ""))
        if ok:
            self._save_name(name)

    # -------------------------------------------------- continue reading
    def _continue(self) -> QFrame:
        c, lay = card("homeCard")
        lay.setContentsMargins(24, 22, 26, 22)
        row = QHBoxLayout()
        row.setSpacing(26)
        self.cur_cover = shadowed(QLabel(), 26, 10)
        self.cur_cover.setFixedSize(150, 222)
        self.cur_cover.setCursor(Qt.PointingHandCursor)
        self.cur_cover.mousePressEvent = lambda _e: self.cur_id and self.show_details.emit(self.cur_id)
        row.addWidget(self.cur_cover, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        self.cur_kicker = QLabel("CONTINUE READING", objectName="kicker")
        self.cur_title = QLabel(objectName="bookTitle", wordWrap=True)
        self.cur_author = QLabel(objectName="hint")
        prow = QHBoxLayout()
        self.cur_pages = QLabel()
        self.cur_pct = QLabel()
        self.cur_pct.setStyleSheet("font-weight:600;")
        prow.addWidget(self.cur_pages)
        prow.addStretch(1)
        prow.addWidget(self.cur_pct)
        self.cur_bar = QProgressBar(objectName="thinBar", textVisible=False, maximum=1000)
        self.cur_desc = QLabel(objectName="hint", wordWrap=True)
        self.cur_desc.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        brow = QHBoxLayout()
        self.resume_b = QPushButton("Resume reading  ↗", objectName="accentPill")
        self.resume_b.clicked.connect(lambda: self.cur_id and self.open_book.emit(self.cur_id))
        self.info_b = QToolButton(objectName="roundTool", icon=theme.icon("information-outline"))
        self.info_b.setToolTip("About this book")
        self.info_b.clicked.connect(lambda: self.cur_id and self.show_details.emit(self.cur_id))
        brow.addWidget(self.resume_b)
        brow.addWidget(self.info_b)
        brow.addStretch(1)
        # Phase 102 (the owner: a × on the card): this book off the card until it is opened again
        krow = QHBoxLayout()
        krow.setContentsMargins(0, 0, 0, 0)
        krow.addWidget(self.cur_kicker)
        krow.addStretch(1)
        self.hide_b = QToolButton(objectName="roundTool", icon=theme.icon("close"))
        self.hide_b.setToolTip("Remove from Continue reading")
        self.hide_b.clicked.connect(self.hide_current)
        krow.addWidget(self.hide_b)
        col.addLayout(krow)
        for w in (self.cur_title, self.cur_author):
            col.addWidget(w)
        col.addSpacing(6)
        col.addLayout(prow)
        col.addWidget(self.cur_bar)
        col.addWidget(self.cur_desc, 1)
        col.addLayout(brow)
        row.addLayout(col, 1)
        lay.addLayout(row)
        return c

    def hide_current(self) -> None:
        """The × on Continue reading: the book leaves the card (the next unfinished one takes its place) and comes
        back when it is opened again. Nothing else changes – its page, Recently read, the reading history."""
        b = self.lib.get(self.cur_id) if self.cur_id else None
        if not b:
            return
        hidden = dict(getattr(self.s, "continue_hidden", {}) or {})
        hidden[b.id] = b.last_opened
        known = {x.id for x in self.lib.all()}
        self.s.continue_hidden = {k: v for k, v in hidden.items() if k in known}     # (removed books drop out)
        try:
            config.save(self.s)
        except Exception:  # noqa: BLE001 - hidden for this session anyway
            pass
        self._refresh_continue()

    def _refresh_continue(self):
        b = self.lib.current(getattr(self.s, "continue_hidden", {}) or {})
        self.cur_id = b.id if b else ""
        for w in (self.cur_cover, self.cur_pages, self.cur_pct, self.cur_bar, self.resume_b, self.info_b,
                  self.cur_author, self.hide_b):
            w.setVisible(bool(b))
        if not b:
            self.cur_title.setText("Nothing in progress")
            self.cur_desc.setText("Open any book and it waits here, at your page. Not sure what to read? "
                                  "Press Start reading.")
            return
        self.cur_cover.setPixmap(cover_pixmap(b, self.cover_file, 150, 222))
        self.cur_title.setText(esc(short(b.title, 80)))
        self.cur_author.setText(esc(b.author or part_label(b)))
        self.cur_author.setVisible(bool(b.author or b.series))
        self.cur_pages.setText(f"Page {b.page + 1} of {b.pages}" if b.pages else f"Page {b.page + 1}")
        self.cur_pct.setText(f"{b.progress:.0f}%")
        self.cur_bar.setValue(int(b.progress * 10))
        self.cur_desc.setText(esc(short(b.description, 300)) if b.description else
                              (f"Last read {dt.date.fromtimestamp(b.last_opened):%d %b}" if b.last_opened else ""))

    # -------------------------------------------------- new on your shelf
    def _shelf_row(self) -> QFrame:
        c, lay = card("homeCard")
        head = QHBoxLayout()
        head.addWidget(QLabel("New on your shelf", objectName="homeH2"))
        head.addStretch(1)
        see = QPushButton("See all", objectName="linkButton")
        see.clicked.connect(lambda: self.show_shelf.emit("all"))
        head.addWidget(see)
        lay.addLayout(head)
        lay.addWidget(moved_to_help())
        self.row = QListWidget(objectName="shelfRow")
        self.row.setViewMode(QListWidget.IconMode)
        self.row.setFlow(QListWidget.LeftToRight)
        self.row.setWrapping(False)
        self.row.setMovement(QListWidget.Static)
        self.row.setIconSize(QSize(110, 162))
        self.row.setGridSize(QSize(138, 226))
        self.row.setWordWrap(True)
        self.row.setFixedHeight(246)
        self.row.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.row.itemClicked.connect(self._row_clicked)
        self.row.itemActivated.connect(self._row_clicked)
        self.row_arrows = RowArrows(self.row)
        lay.addWidget(self.row)
        self.row_empty = QLabel("No books yet – finished e-books and PDFs land here by themselves.", objectName="hint", wordWrap=True)
        lay.addWidget(self.row_empty)
        lay.addStretch(1)
        return c

    def _refresh_shelf_row(self):
        self.row.clear()
        newest = self.lib.newest(40)
        series_count = dict(self.lib.series())
        shown_series: set[str] = set()
        n = 0
        for b in newest:
            if n >= 20:
                break
            if b.series and series_count.get(b.series, 0) > 1:
                if b.series in shown_series:
                    continue
                shown_series.add(b.series)
                it = QListWidgetItem(QIcon(self._stack_pixmap(b)), f"{short(b.series, 34)}\n"
                                                                    f"{series_count[b.series]} books")
                it.setData(Qt.UserRole, f"series:{b.series}")
                it.setToolTip(f"{b.series} – {series_count[b.series]} books in your library")
            else:
                it = QListWidgetItem(QIcon(cover_pixmap(b, self.cover_file, 110, 162)),
                                     f"{short(b.title, 34)}\n{b.fmt}")
                it.setData(Qt.UserRole, f"book:{b.id}")
                it.setToolTip(f"{b.title}\n{b.author}")
            self.row.addItem(it)
            n += 1
        self.row_empty.setVisible(n == 0)
        self.row.setVisible(n > 0)

    def _stack_pixmap(self, b: Book) -> QPixmap:
        """A series as a little stack of books."""
        pm = QPixmap(110, 162)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        for off, alpha in ((12, 90), (6, 150)):
            p.setOpacity(alpha / 255)
            p.setBrush(QColor(theme.MUTED))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(off, 0, 110 - 12, 162 - off), 5, 5)
        p.setOpacity(1)
        p.drawPixmap(0, 12, cover_pixmap(b, self.cover_file, 98, 150))
        p.end()
        return pm

    def _row_clicked(self, it):
        key = it.data(Qt.UserRole) or ""
        if key.startswith("book:"):
            self.show_details.emit(key[5:])
        elif key.startswith("series:"):
            self.show_shelf.emit(key)

    # -------------------------------------------------- reading calendar
    def _calendar(self) -> QFrame:
        c, lay = card("homeCard")
        head = QHBoxLayout()
        head.addWidget(QLabel("Reading calendar", objectName="homeH2"))
        head.addStretch(1)
        self.week_l = QLabel(objectName="hint")
        head.addWidget(self.week_l)
        prev = QToolButton(icon=theme.icon("chevron-left"))
        prev.setToolTip("Previous week")
        prev.clicked.connect(lambda: self._move_week(-7))
        self.next_w = QToolButton(icon=theme.icon("chevron-right"))
        self.next_w.setToolTip("Next week")
        self.next_w.clicked.connect(lambda: self._move_week(7))
        head.addWidget(prev)
        head.addWidget(self.next_w)
        lay.addLayout(head)
        self.strip = WeekStrip()
        self.strip.day_clicked.connect(self._pick_day)
        lay.addWidget(self.strip)
        self.day_title = QLabel(objectName="factLabel")
        self.day_list = QLabel(wordWrap=True)
        self.day_list.setTextFormat(Qt.RichText)
        self.day_list.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.day_list.linkActivated.connect(lambda bid: self.show_details.emit(bid))
        lay.addWidget(self.day_title)
        lay.addWidget(self.day_list)
        lay.addStretch(1)
        goal_row = QHBoxLayout()
        self.goal_l = QLabel(objectName="hint")
        gb = QPushButton("Set a daily goal", objectName="linkButton")
        gb.clicked.connect(self._set_goal)
        self.goal_b = gb
        goal_row.addWidget(self.goal_l)
        goal_row.addWidget(gb)
        goal_row.addStretch(1)
        lay.addLayout(goal_row)
        return c

    @staticmethod
    def _week_start(d: dt.date) -> dt.date:
        first = QLocale().firstDayOfWeek()                # Qt: Monday = 1 … Sunday = 7
        return d - dt.timedelta(days=(d.isoweekday() - int(first.value if hasattr(first, "value") else first)) % 7)

    def _move_week(self, days: int):
        nxt = self.week_start + dt.timedelta(days=days)
        if nxt > dt.date.today():
            return
        self.week_start = nxt
        self._refresh_calendar()

    def _pick_day(self, d: dt.date):
        self.selected_day = d
        self._refresh_day()

    def _set_goal(self):
        cur = int(getattr(self.s, "reading_goal_min", 0) or 0)
        v, ok = QInputDialog.getInt(self, "Daily reading goal", "Minutes a day (0 = no goal):", cur or 20, 0, 600, 5)
        if ok:
            self.s.reading_goal_min = v
            try:
                config.save(self.s)
            except Exception:  # noqa: BLE001
                pass
            self.refresh()

    def _refresh_calendar(self):
        days = [self.week_start + dt.timedelta(days=i) for i in range(7)]
        secs = self.lib.reading_by_day(days[0].isoformat(), days[-1].isoformat())
        goal = int(getattr(self.s, "reading_goal_min", 0) or 0)
        sel = self.selected_day if days[0] <= self.selected_day <= days[-1] else None
        self.strip.set_week(days, secs, goal * 60, sel)
        same = days[0].month == days[-1].month           # (Phase 102: "23–29 Nov" – the home fits 1366 px)
        self.week_l.setText(f"{days[0]:%d}–{days[-1]:%d %b}" if same else f"{days[0]:%d %b} – {days[-1]:%d %b}")
        self.next_w.setEnabled(days[-1] < dt.date.today())
        read_days = sum(1 for d in days if secs.get(d.isoformat(), 0) >= READ_DAY_MIN_S)
        met = sum(1 for d in days if goal and secs.get(d.isoformat(), 0) >= goal * 60)
        if goal:
            self.goal_l.setText(f"Daily goal: {goal} min · reached on {met} of 7 days this week ·")
            self.goal_b.setText("change")
        else:
            self.goal_l.setText(f"Read on {read_days} of 7 days this week ·")
            self.goal_b.setText("set a daily goal")
        self._refresh_day()

    def _refresh_day(self):
        d = self.selected_day
        label = "Today" if d == dt.date.today() else ("Yesterday" if d == dt.date.today() - dt.timedelta(days=1)
                                                       else f"{d:%A %d %b}")
        detail = self.lib.day_detail(d.isoformat())
        total = sum(x["seconds"] for x in detail)
        self.day_title.setText(f"{label} — {minutes_text(total)}" if detail else label)
        if not detail:
            self.day_list.setText(f"<span style='color:{theme.MUTED}'>No reading on this day.</span>")
            return
        lines = []
        for x in detail[:6]:
            pages = (f"p. {x['page_from'] + 1}–{x['page_to'] + 1}" if x["page_to"] > x["page_from"]
                     else f"p. {x['page_from'] + 1}")
            name = (f"<a href='{x['book_id']}' style='color:{theme.TEXT};text-decoration:none;'>"
                    f"{esc(short(x['title'], 60))}</a>" if x["exists"] else f"<i>{esc(short(x['title'], 60))}</i>")
            lines.append(f"• {name} <span style='color:{theme.MUTED}'>— {minutes_text(x['seconds'])}, {pages}</span>")
        self.day_list.setText("<br>".join(lines))

    # -------------------------------------------------- start reading
    def start_reading(self):
        dlg = StartPicker(self.lib, self.s, self.cover_file, self)
        if dlg.exec() and dlg.chosen:
            if dlg.minutes:
                self.start_session.emit(dlg.chosen, dlg.minutes)
            else:
                self.open_book.emit(dlg.chosen)

    # -------------------------------------------------- the online half (Phase 47)
    def _story_books(self) -> list[Book]:
        """The books whose background Book World looks up: the current one, then recently read, then favourites."""
        from ..book_meta import is_junk_title
        books = [b for b in self.lib.all() if os.path.exists(b.path) and not is_junk_title(b.title)]
        order = sorted([b for b in books if b.last_opened], key=lambda b: -b.last_opened) + \
            [b for b in books if b.favorite and not b.last_opened] + sorted(books, key=lambda b: -b.added)
        seen, out = set(), []
        for b in order:
            if b.id not in seen:
                seen.add(b.id)
                out.append(b)
        return out[:8]

    def _refresh_online(self):
        s = self.s
        self.note.setVisible(not (getattr(s, "library_online_noted", False) and
                                  getattr(s, "library_details_noted", False)) and
                             (getattr(s, "library_popular", True) or getattr(s, "library_news", True)
                              or getattr(s, "library_stories", True) or getattr(s, "library_details_online", True)))
        self.popular.setVisible(bool(getattr(s, "library_popular", True)))
        self.world.apply_settings()
        if self.isVisible():
            if self.popular.isVisibleTo(self):
                self.popular.load()
            if self.world.isVisibleTo(self):
                self.world.load()

    # -------------------------------------------------- everything
    def refresh(self):
        self._refresh_online()
        if self.selected_day > dt.date.today():
            self.selected_day = dt.date.today()
        self._refresh_greeting()
        self._refresh_continue()
        self._refresh_shelf_row()
        self._refresh_calendar()

    def showEvent(self, e):
        super().showEvent(e)
        today = dt.date.today()
        if self.week_start + dt.timedelta(days=7) <= today and self.selected_day < today:
            self.week_start, self.selected_day = self._week_start(today), today   # a new day since it was built
        self.refresh()


__all__ = ["HomeView", "BookDetails", "StartPicker", "WeekStrip", "cover_pixmap", "initials_icon",
           "placeholder_cover", "clean_name"]
