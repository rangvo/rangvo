"""Phase 145b: the TV guide by the hour – channels down, time across. One painted view, not a widget for each programme: with two
thousand channels only what is in sight is drawn. From it: watch, remind, record, and – where the provider keeps it – what was on."""
from __future__ import annotations

import bisect
import time

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QAbstractScrollArea, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QToolButton, QToolTip,
                               QVBoxLayout, QWidget)

from .. import iptv, iptv_more
from . import theme

HOUR = 240                       # pixels
ROW, HEAD, LEFT = 46, 28, 190
SLOT = 1800


class Grid(QAbstractScrollArea):
    picked = Signal(object, object)                  # Channel, Programme | None
    opened = Signal(object, object)                  # a double click, or Enter

    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.rows: list[iptv.Channel] = []
        self.progs: dict[int, tuple[list, list]] = {}           # row -> (programmes, their starts), when first in sight
        self.sel: tuple[int, float] | None = None               # (row, start of the programme)
        self.lo = self.hi = 0.0
        self.setFrameShape(QAbstractScrollArea.NoFrame)
        self.setFocusPolicy(Qt.StrongFocus)
        self.viewport().setMouseTracking(True)
        self.horizontalScrollBar().setSingleStep(HOUR // 4)
        self.verticalScrollBar().setSingleStep(ROW)

    # ------------------------------------------------------------------ what is in it
    def fill(self, rows: list, back: float) -> None:
        now = time.time()
        keep = self.lo + self.horizontalScrollBar().value() / HOUR * 3600 if self.rows else None
        self.rows, self.progs = rows, {}
        self.lo = (now - max(back, iptv.EPG_HOURS_BACK * 3600)) // SLOT * SLOT
        self.hi = now + iptv.EPG_HOURS_AHEAD * 3600
        self._ranges()
        self.go_to(keep if keep is not None else now - 1800)
        self.viewport().update()

    def programmes(self, row: int) -> tuple[list, list]:
        got = self.progs.get(row)
        if got is None:
            lst = iptv.programmes(self.panel.guide, self.rows[row])
            got = self.progs[row] = (lst, [p.start for p in lst])
        return got

    def _ranges(self) -> None:
        w, h = self.viewport().width() - LEFT, self.viewport().height() - HEAD
        self.horizontalScrollBar().setRange(0, max(0, int((self.hi - self.lo) / 3600 * HOUR) - w))
        self.horizontalScrollBar().setPageStep(max(1, w))
        self.verticalScrollBar().setRange(0, max(0, len(self.rows) * ROW - h))
        self.verticalScrollBar().setPageStep(max(1, h))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._ranges()

    def scrollContentsBy(self, _dx, _dy):  # noqa: N802
        self.viewport().update()

    def go_to(self, t: float) -> None:
        self.horizontalScrollBar().setValue(round((t - self.lo) / 3600 * HOUR))

    def x_of(self, t: float) -> int:
        return LEFT + round((t - self.lo) / 3600 * HOUR) - self.horizontalScrollBar().value()

    def t_of(self, x: int) -> float:
        return self.lo + (x - LEFT + self.horizontalScrollBar().value()) / HOUR * 3600

    def rect_of(self, row: int, p) -> QRect:
        x, y = self.x_of(p.start), HEAD + row * ROW - self.verticalScrollBar().value()
        return QRect(x, y, max(3, self.x_of(p.stop) - x), ROW)

    def at(self, pos: QPoint) -> tuple[int, object]:
        """(row, programme) under the pointer; row -1: none."""
        row = (pos.y() - HEAD + self.verticalScrollBar().value()) // ROW
        if pos.y() < HEAD or not 0 <= row < len(self.rows):
            return -1, None
        if pos.x() < LEFT:
            return row, None
        lst, starts = self.programmes(row)
        i = bisect.bisect_right(starts, self.t_of(pos.x())) - 1
        return row, lst[i] if i >= 0 and self.t_of(pos.x()) < lst[i].stop else None

    # ------------------------------------------------------------------ drawing
    def paintEvent(self, _e):
        p = QPainter(self.viewport())
        w, h = self.viewport().width(), self.viewport().height()
        now, top = time.time(), self.verticalScrollBar().value()
        text, muted, line = QColor(theme.TEXT), QColor(theme.MUTED), QColor(theme.BORDER)
        p.fillRect(self.viewport().rect(), QColor(theme.PANEL))
        fm = QFontMetrics(self.font())
        t0, t1 = self.t_of(LEFT), self.t_of(w)
        plans = {(x.key, round(x.start)): x.kind for x in self.panel.planner.plans.all if x.state in ("waiting", "on")}
        for row in range(max(0, top // ROW), min(len(self.rows), (top + h - HEAD) // ROW + 1)):
            ch = self.rows[row]
            y = HEAD + row * ROW - top
            p.setClipRect(QRect(LEFT, HEAD, w - LEFT, h - HEAD))
            lst, starts = self.programmes(row)
            i = max(0, bisect.bisect_right(starts, t0) - 1)
            while i < len(lst) and lst[i].start < t1:
                pr = lst[i]
                i += 1
                if pr.stop <= t0:
                    continue
                r = self.rect_of(row, pr).adjusted(1, 1, -1, -1)
                on = pr.start <= now < pr.stop
                chosen = self.sel == (row, pr.start)
                p.fillRect(r, QColor(theme.SELECT if chosen else theme.PANEL_2 if on else theme.PANEL))
                p.setPen(QPen(QColor(theme.ACCENT) if chosen else line, 1))
                p.drawRect(r.adjusted(0, 0, -1, -1))
                x = max(r.left(), LEFT) + 6
                room = r.right() - x - 4
                if room < 12:
                    continue
                kind = plans.get((ch.key, round(pr.start)))
                if kind and room > 34:
                    theme.icon("record-rec" if kind == "record" else "bell-outline", theme.ACCENT).paint(p, QRect(x, r.top() + 5, 14, 14))
                past = pr.stop <= now and not iptv_more.can_catch_up(ch, pr, now)
                p.setPen(QColor(theme.SEL_TEXT) if chosen else muted if past else text)
                d = 18 if kind and room > 34 else 0
                p.drawText(QRect(x + d, r.top() + 3, room - d, fm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                           fm.elidedText(pr.title or "–", Qt.ElideRight, room - d))
                p.setPen(QColor(theme.SEL_TEXT) if chosen else muted)
                p.drawText(QRect(x, r.top() + 4 + fm.height(), room, fm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                           fm.elidedText(f"{iptv.fmt_clock(pr.start)}–{iptv.fmt_clock(pr.stop)}", Qt.ElideRight, room))
            if not lst:
                p.setPen(muted)
                p.drawText(QRect(LEFT + 8, y, w - LEFT, ROW), Qt.AlignLeft | Qt.AlignVCenter, "No guide for this channel")
            p.setClipRect(QRect(0, HEAD, LEFT, h - HEAD))
            r = QRect(0, y, LEFT, ROW)
            playing = bool(self.panel.playing_url) and ch.url == self.panel.playing_url
            p.fillRect(r, QColor(theme.SELECT if self.sel == (row, 0.0) else theme.PANEL))
            logo = self.panel._logos.get(ch.logo)
            (logo or theme.icon("television-classic", theme.MUTED)).paint(p, QRect(8, y + 9, 28, 28))
            f = p.font()
            f.setBold(playing)
            p.setFont(f)
            p.setPen(QColor(theme.SEL_TEXT) if self.sel == (row, 0.0) else text)
            p.drawText(QRect(44, y, LEFT - 52, ROW), Qt.AlignLeft | Qt.AlignVCenter,
                       QFontMetrics(f).elidedText(ch.name, Qt.ElideRight, LEFT - 52))
            f.setBold(False)
            p.setFont(f)
            p.setPen(line)
            p.drawLine(0, y + ROW - 1, LEFT, y + ROW - 1)
        p.setClipRect(QRect(LEFT, 0, w - LEFT, h))                      # the hours, and the line of now
        p.fillRect(QRect(LEFT, 0, w - LEFT, HEAD), QColor(theme.PANEL))
        t = t0 // SLOT * SLOT
        while t < t1:
            x = self.x_of(t)
            p.setPen(line)
            p.drawLine(x, HEAD - 6, x, HEAD)
            p.setPen(muted)
            here = time.localtime(t)
            words = time.strftime("%a %d %b", here) if here.tm_hour == 0 and here.tm_min == 0 else iptv.fmt_clock(t)
            p.drawText(QRect(x + 5, 0, HOUR // 2, HEAD), Qt.AlignLeft | Qt.AlignVCenter, words)
            t += SLOT
        x = self.x_of(now)
        if x >= LEFT:
            p.fillRect(QRect(x, HEAD - 6, 2, h), QColor(theme.ACCENT))
        p.setClipping(False)
        p.fillRect(QRect(0, 0, LEFT, HEAD), QColor(theme.PANEL))
        p.setPen(text)
        p.drawText(QRect(8, 0, LEFT, HEAD), Qt.AlignLeft | Qt.AlignVCenter, time.strftime("%A %d %B", time.localtime(max(t0, self.lo))))
        p.setPen(line)
        p.drawLine(0, HEAD, w, HEAD)
        p.drawLine(LEFT, 0, LEFT, h)
        p.end()

    # ------------------------------------------------------------------ choosing
    def choose(self, row: int, prog, show: bool = False) -> None:
        self.sel = None if row < 0 else (row, prog.start if prog is not None else 0.0)
        if show and row >= 0:
            y, v = row * ROW, self.verticalScrollBar()
            if not v.value() <= y <= v.value() + self.viewport().height() - HEAD - ROW:
                v.setValue(y - (self.viewport().height() - HEAD) // 2)
            if prog is not None and not LEFT <= self.x_of(prog.start) < self.viewport().width() - 80:
                self.go_to(prog.start - 1800)
        self.viewport().update()
        if row >= 0:
            self.picked.emit(self.rows[row], prog)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.choose(*self.at(e.position().toPoint()))

    def mouseDoubleClickEvent(self, e):
        row, prog = self.at(e.position().toPoint())
        if row >= 0:
            self.opened.emit(self.rows[row], prog)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ShiftModifier or abs(e.angleDelta().x()) > abs(e.angleDelta().y()):
            d = e.angleDelta().x() or e.angleDelta().y()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - d)
            e.accept()
        else:
            super().wheelEvent(e)

    def viewportEvent(self, e):
        if e.type() == QEvent.ToolTip:
            row, prog = self.at(e.pos())
            if prog is not None:
                QToolTip.showText(e.globalPos(), f"{prog.title}\n{iptv.fmt_clock(prog.start)}–{iptv.fmt_clock(prog.stop)}", self)
            else:
                QToolTip.hideText()
            return True
        return super().viewportEvent(e)

    def keyPressEvent(self, e):
        k = e.key()
        if k not in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter) or not self.rows:
            return super().keyPressEvent(e)
        row, start = self.sel or (max(0, self.verticalScrollBar().value() // ROW), 0.0)
        row = min(row, len(self.rows) - 1)
        lst, starts = self.programmes(row)
        i = bisect.bisect_right(starts, start or time.time()) - 1
        if k in (Qt.Key_Return, Qt.Key_Enter):
            if self.sel:
                self.opened.emit(self.rows[row], lst[i] if start and 0 <= i < len(lst) else None)
            return
        if k in (Qt.Key_Left, Qt.Key_Right):
            i = max(0, min(len(lst) - 1, i + (1 if k == Qt.Key_Right else -1)))
            self.choose(row, lst[i] if lst else None, True)
            return
        t = max(start or time.time(), self.t_of(LEFT + 1))
        row = max(0, min(len(self.rows) - 1, row + (1 if k == Qt.Key_Down else -1)))
        lst, starts = self.programmes(row)
        i = bisect.bisect_right(starts, t) - 1
        self.choose(row, lst[i] if 0 <= i < len(lst) else (lst[0] if lst else None), True)


class TvGuide(QWidget):
    """The guide's own window: the film or the channel goes on in the Player beside it."""

    def __init__(self, panel, parent=None):
        super().__init__(parent, Qt.Window)
        self.panel = panel
        self.setWindowTitle("TV guide")
        self.resize(1120, 600)
        self.ch, self.prog = None, None
        self.group = QComboBox()
        self.group.currentIndexChanged.connect(self._rows)
        self.search = QLineEdit(placeholderText="Find a programme")
        self.search.setClearButtonEnabled(True)
        self.search.returnPressed.connect(self.find_next)
        self.search.setToolTip("Find a programme – Enter: the next one")
        now_b = QPushButton(theme.icon("clock-outline"), "Now")
        now_b.clicked.connect(lambda: self.grid.go_to(time.time() - 1800))
        self.prev_b = QToolButton(icon=theme.icon("chevron-left"))
        self.prev_b.setToolTip("A day earlier")
        self.prev_b.clicked.connect(lambda: self._day(-1))
        self.next_b = QToolButton(icon=theme.icon("chevron-right"))
        self.next_b.setToolTip("A day later")
        self.next_b.clicked.connect(lambda: self._day(1))
        top = QHBoxLayout()
        for w in (self.group, now_b, self.prev_b, self.next_b):
            top.addWidget(w)
        top.addStretch()
        top.addWidget(self.search)
        self.search.setMinimumWidth(240)
        self.grid = Grid(panel)
        self.grid.picked.connect(self._picked)
        self.grid.opened.connect(self._opened)
        self.title = QLabel("", wordWrap=True)
        self.title.setTextFormat(Qt.PlainText)
        self.desc = QLabel("", objectName="hint", wordWrap=True)
        self.desc.setTextFormat(Qt.PlainText)
        self.desc.setMaximumHeight(56)
        self.watch_b = QPushButton(theme.icon("play"), "Watch")
        self.watch_b.clicked.connect(self._watch)
        self.again_b = QPushButton(theme.icon("restart"), "From the beginning")
        self.again_b.clicked.connect(lambda: self.panel.catch_up(self.ch, self.prog))
        self.remind_b = QPushButton(theme.icon("bell-outline"), "Remind me")
        self.remind_b.clicked.connect(lambda: self._plan("remind"))
        self.rec_b = QPushButton(theme.icon("record-rec"), "Record")
        self.rec_b.clicked.connect(lambda: self._plan("record"))
        self.note = QLabel("", objectName="hint", wordWrap=True)
        self.note.setTextFormat(Qt.PlainText)
        row = QHBoxLayout()
        for w in (self.watch_b, self.again_b, self.remind_b, self.rec_b):
            row.addWidget(w)
        row.addWidget(self.note, 1)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.grid, 1)
        lay.addWidget(self.title)
        lay.addWidget(self.desc)
        lay.addLayout(row)
        self._minute = QTimer(self, interval=30_000)
        self._minute.timeout.connect(self.grid.viewport().update)
        panel.planner.said.connect(self.note.setText)
        panel.planner.changed.connect(self._look)
        self.fill()

    def sizeHint(self):
        return QSize(1120, 600)

    def showEvent(self, e):
        super().showEvent(e)
        self._minute.start()
        self.grid.setFocus()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._minute.stop()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)

    # ------------------------------------------------------------------ filling
    def fill(self) -> None:
        keep = self.group.currentData()
        self.group.blockSignals(True)
        self.group.clear()
        box = self.panel.group_choices()
        for icon, words, data in box:
            self.group.addItem(theme.icon(icon), words, data) if icon else self.group.addItem(words, data)
        self.group.setCurrentIndex(max(0, self.group.findData(keep)))
        self.group.blockSignals(False)
        self._rows()

    def _rows(self) -> None:
        chans = self.panel.live_channels(self.group.currentData())
        with_guide = [c for c in chans if iptv.programmes(self.panel.guide, c)]
        back = max((min(c.catchup_days, iptv.EPG_DAYS_CATCHUP) for c in with_guide if c.catchup), default=0) * 86400
        seen = {id(c) for c in with_guide}
        self.grid.sel = None
        self.grid.fill(with_guide + [c for c in chans if id(c) not in seen], back)        # (those with a guide first)
        self.ch, self.prog = None, None
        self._look()
        self.title.setText("" if self.panel.guide else "No TV guide yet: your provider's list has none, or it is still being loaded "
                           "(TV → ⋮ → Change this source: a guide link can be added).")

    def _day(self, d: int) -> None:
        self.grid.go_to(self.grid.t_of(LEFT) + d * 86400)

    def find_next(self) -> bool:
        """The next programme (by time, from now) with these words in its name."""
        q = self.search.text().strip().casefold()
        if not q:
            return False
        now = time.time()
        hits = sorted((p.start, r, p) for r in range(len(self.grid.rows)) for p in self.grid.programmes(r)[0]
                      if p.stop > now and q in p.title.casefold()) if q else []
        if not hits:
            self.note.setText("Not found in the guide")
            return False
        here = (self.prog.start, self.grid.sel[0]) if self.prog is not None and self.grid.sel else (0.0, -1)
        t, r, p = next((h for h in hits if h[:2] > here), hits[0])
        self.grid.choose(r, p, True)
        self.note.setText(f"{len(hits)} found")
        return True

    # ------------------------------------------------------------------ what can be done with it
    def _picked(self, ch, prog) -> None:
        self.ch, self.prog = ch, prog
        self.note.setText("")
        self._look()

    def _look(self) -> None:
        ch, pr, now = self.ch, self.prog, time.time()
        self.grid.viewport().update()
        self.watch_b.setEnabled(ch is not None)
        self.again_b.setVisible(ch is not None and pr is not None and iptv_more.can_catch_up(ch, pr, now))
        self.remind_b.setEnabled(pr is not None and pr.start > now + 30)
        self.rec_b.setEnabled(pr is not None and pr.stop > now)
        for b, kind, off in ((self.remind_b, "remind", "Remind me"), (self.rec_b, "record", "Record")):
            on = self._planned(kind)
            b.setText({"remind": "Reminder off", "record": "Don't record"}[kind] if on else off)
        if ch is None:
            self.title.setText("")
            self.desc.setText("")
            return
        self.title.setText(ch.name + (f" – {pr.title}   {iptv.fmt_clock(pr.start)}–{iptv.fmt_clock(pr.stop)}" if pr else ""))
        self.desc.setText((pr.desc[:300] + ("…" if len(pr.desc) > 300 else "")) if pr else "")

    def _planned(self, kind: str):
        if self.ch is None or self.prog is None:
            return None
        p = self.panel.planner.plans.find(kind, self.ch.key, self.prog.start)
        return p if p is not None and p.state in ("waiting", "on") else None

    def _plan(self, kind: str) -> None:
        pl, was = self.panel.planner, self._planned(kind)
        if was is not None:
            pl.drop(was)
        elif self.prog is not None:
            (pl.remind if kind == "remind" else pl.record)(self.ch, self.prog.title, self.prog.start, self.prog.stop)
        self._look()

    def _watch(self) -> None:
        if self.ch is not None:
            self.panel.watch(self.ch)

    def _opened(self, ch, prog) -> None:
        """A double click: what is on now is watched, what was on is watched from its beginning, what comes gets a reminder."""
        now = time.time()
        self._picked(ch, prog)
        if prog is None or prog.start <= now < prog.stop:
            self._watch()
        elif prog.stop <= now and iptv_more.can_catch_up(ch, prog, now):
            self.panel.catch_up(ch, prog)
        elif prog.start > now and self._planned("remind") is None:
            self._plan("remind")
