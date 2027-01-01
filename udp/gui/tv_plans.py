"""Phase 145b: the planner of the TV tab – it looks every few seconds whether a reminder or a timed recording is due, and has the
list of them. The recording itself: tv_plan.py."""
from __future__ import annotations

import logging
import os
import time

from PySide6.QtCore import QDateTime, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QDateTimeEdit, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QSpinBox, QVBoxLayout)
from shiboken6 import isValid

from .. import iptv, tv_plan
from . import theme
from .bridge import ui

log = logging.getLogger(__name__)
STATE = {"waiting": "planned", "on": "recording now", "done": "finished", "missed": "missed", "failed": "didn't work"}
MUST = "Rangvo must be open and the PC on at that time (it doesn't go to sleep while it records)."


def when(a: float, b: float | None = None) -> str:
    day = time.strftime("%a %d %b", time.localtime(a))
    if time.strftime("%Y%j", time.localtime(a)) == time.strftime("%Y%j"):
        day = "Today"
    return f"{day} {iptv.fmt_clock(a)}" + (f"–{iptv.fmt_clock(b)}" if b else "")


class TvPlanner(QObject):
    said = Signal(str)
    changed = Signal()
    watch = Signal(object)                       # Channel
    file_wanted = Signal(str)                    # a finished recording to play

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.plans = tv_plan.Plans()
        self.recs: dict[str, tv_plan.Recorder] = {}
        self.cards: list[ReminderCard] = []
        self.timer = QTimer(self, interval=5000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    # ------------------------------------------------------------------ planning
    def one_line(self, ch) -> bool:
        """Does this login allow one connection only (as far as the provider says)?"""
        src = next((s for s in self.panel.s.iptv_sources if s.get("name") == ch.source), {})
        return iptv.source_info(src).get("max") == 1

    def remind(self, ch, title: str, start: float, stop: float) -> tv_plan.Plan:
        p = self.plans.add(tv_plan.Plan("remind", ch.key, ch.name, title, start, stop))
        self.said.emit(f"Reminder: {title}, {when(start)}")
        self.changed.emit()
        return p

    def record(self, ch, title: str, start: float, stop: float) -> tv_plan.Plan:
        p = self.plans.add(tv_plan.Plan("record", ch.key, ch.name, title, start, stop))
        words = f"Recording {'now' if p.begins <= time.time() else 'planned'}: {title or ch.name}, {when(start, stop)}. {MUST}"
        if self.one_line(ch):
            words += " Your login allows one connection: while it records, no other channel of it can be watched."
        elif [x for x in self.plans.clash(p) if x.key.split("|")[0] == ch.source]:
            words += " Another recording runs at the same time: many logins allow only one connection."
        self.said.emit(words)
        self.changed.emit()
        self.tick()
        return p

    def drop(self, p: tv_plan.Plan) -> None:
        """Off the list – a recording that is on is ended (its file stays)."""
        rec = self.recs.pop(p.id, None)
        if rec is not None:
            rec.stop()
            p.stop = time.time()
            self.said.emit("The recording was ended. Its file is kept.")
        else:
            self.plans.remove(p)
        self.changed.emit()

    # ------------------------------------------------------------------ at its time
    def tick(self) -> None:
        for p in self.plans.due():
            if p.kind == "remind":
                p.state = "done"
                self.plans.save()
                self._remind(p)
                self.changed.emit()
            elif p.id not in self.recs:
                self._begin(p)

    def _remind(self, p: tv_plan.Plan) -> None:
        card = ReminderCard(p)
        card.watch.connect(lambda: self._watch(p.key))
        self.cards = [c for c in self.cards if isValid(c) and c.isVisible()] + [card]
        card.place(len(self.cards) - 1)
        card.show()

    def _watch(self, key: str) -> None:
        ch = self.panel.find(key)
        if ch is None:
            self.said.emit("This channel isn't in the list any more")
        else:
            self.watch.emit(ch)

    def _begin(self, p: tv_plan.Plan) -> None:
        ch = self.panel.find(p.key)
        if ch is None:                                    # (the channels are still being loaded, or it is gone: tried again)
            p.note = "The channel isn't in the list"
            return
        p.note = ""
        s = self.panel.s
        now = self.panel.playing_channel()
        if now is not None and now.source == ch.source and self.one_line(ch):
            self.panel.stop_requested.emit()
            self.said.emit(f"{p.title or p.name} is being recorded now. Your login allows one connection, so the channel was stopped.")
        folder = s.iptv_record_dir or os.path.join(s.download_dir, "TV recordings")
        rec = tv_plan.Recorder(p, ch.url, ch.headers, folder, told=lambda q: ui(lambda: self._told(q)))
        self.recs[p.id] = rec
        p.state = "on"
        self.plans.save()
        rec.start()
        self.changed.emit()

    def _told(self, p: tv_plan.Plan) -> None:
        if not isValid(self):
            return
        self.plans.save()
        if p.state != "on":
            self.recs.pop(p.id, None)
            self.said.emit(f"Recording finished: {p.title or p.name}" if p.state == "done" else
                           f"Recording {p.title or p.name}: {p.note}" if p.note else "")
        self.changed.emit()

    def recording(self) -> list[tv_plan.Plan]:
        return [p for p in self.plans.all if p.state == "on"]

    def shutdown(self) -> None:
        self.timer.stop()
        for c in self.cards:
            if isValid(c):
                c.close()
        recs = list(self.recs.values())
        for r in recs:
            r.stop(closing=True)
        for r in recs:
            r.join(12)
        self.plans.save()


class ReminderCard(QDialog):
    """A small window in the corner: it doesn't take the keyboard away from what you are doing."""
    watch = Signal()

    def __init__(self, p: tv_plan.Plan):
        super().__init__(None, Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.setWindowTitle("Rangvo TV")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_DeleteOnClose)
        lay = QVBoxLayout(self)
        t = QLabel(p.title or p.name)
        t.setTextFormat(Qt.PlainText)
        t.setWordWrap(True)
        t.setMinimumWidth(280)
        sub = QLabel(f"{p.name} · {when(p.start, p.stop)}", objectName="hint")
        sub.setTextFormat(Qt.PlainText)
        self.watch_b = QPushButton(theme.icon("play"), "Watch")
        self.watch_b.clicked.connect(lambda: (self.watch.emit(), self.close()))
        no = QPushButton("Close")
        no.clicked.connect(self.close)
        row = QHBoxLayout()
        row.addWidget(self.watch_b)
        row.addWidget(no)
        row.addStretch()
        lay.addWidget(t)
        lay.addWidget(sub)
        lay.addLayout(row)
        QTimer.singleShot(int(max(60.0, min(3600.0, p.stop - time.time())) * 1000), self.close)

    def place(self, n: int) -> None:
        self.adjustSize()
        a = QGuiApplication.primaryScreen().availableGeometry()
        self.move(a.right() - self.width() - 24, a.bottom() - (self.height() + 40) * (n + 1))


class RecordDialog(QDialog):
    """Record a channel at a time (for channels without a guide)."""

    def __init__(self, ch, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Record {ch.name}")
        self.at = QDateTimeEdit(QDateTime.currentDateTime())
        self.at.setCalendarPopup(True)
        self.at.setDisplayFormat("ddd d MMM yyyy  HH:mm")
        self.long = QSpinBox(suffix=" minutes", minimum=1, maximum=24 * 60, value=60)
        form = QFormLayout()
        form.addRow("From", self.at)
        form.addRow("For", self.long)
        hint = QLabel(MUST + " Only record what you are allowed to.", objectName="hint", wordWrap=True)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Record")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(bb)

    def times(self) -> tuple[float, float]:
        a = max(float(self.at.dateTime().toSecsSinceEpoch()), time.time() - 60)
        return a, a + self.long.value() * 60


class PlansDialog(QDialog):
    """Recordings and reminders: what is planned, what is on, what is finished."""

    def __init__(self, planner: TvPlanner, parent=None):
        super().__init__(parent)
        self.planner = planner
        self.setWindowTitle("Recordings and reminders")
        self.resize(620, 380)
        self.list = QListWidget()
        self.list.itemSelectionChanged.connect(self._look)
        self.list.itemDoubleClicked.connect(lambda _i: self._play())
        self.none = QLabel("Nothing is planned. In the TV guide click a programme, or right-click a channel → Record.", objectName="hint",
                           wordWrap=True)
        self.play_b = QPushButton(theme.icon("play"), "Play")
        self.play_b.clicked.connect(self._play)
        self.folder_b = QPushButton(theme.icon("folder-outline"), "Show the folder")
        self.folder_b.clicked.connect(self._folder)
        self.drop_b = QPushButton(theme.icon("delete-outline"), "Remove")
        self.drop_b.clicked.connect(self._drop)
        row = QHBoxLayout()
        for b in (self.play_b, self.folder_b, self.drop_b):
            row.addWidget(b)
        row.addStretch()
        lay = QVBoxLayout(self)
        lay.addWidget(self.none)
        lay.addWidget(self.list, 1)
        lay.addLayout(row)
        planner.changed.connect(self.fill)
        self.fill()

    def fill(self) -> None:
        keep = self._plan()
        self.list.clear()
        order = {"on": 0, "waiting": 1}
        for p in sorted(self.planner.plans.all, key=lambda p: (order.get(p.state, 2), p.start if p.state in order else -p.start)):
            it = QListWidgetItem(theme.icon("record-rec" if p.kind == "record" else "bell-outline"),
                                 f"{when(p.start, p.stop)}   {p.name}" + (f" – {p.title}" if p.title and p.title != p.name else "") +
                                 f"\n{STATE[p.state] if p.kind == 'record' or p.state != 'done' else 'shown'}" + (f" · {p.note}" if p.note else ""))
            it.setData(Qt.UserRole, p.id)
            self.list.addItem(it)
            if keep is not None and p.id == keep.id:
                self.list.setCurrentItem(it)
        self.none.setVisible(self.list.count() == 0)
        self._look()

    def _plan(self) -> tv_plan.Plan | None:
        it = self.list.currentItem()
        return next((p for p in self.planner.plans.all if it is not None and p.id == it.data(Qt.UserRole)), None)

    def _file(self) -> str:
        p = self._plan()
        return next((f for f in (p.files if p else []) if os.path.exists(f)), "")

    def _look(self) -> None:
        p = self._plan()
        self.play_b.setEnabled(bool(self._file()))
        self.folder_b.setEnabled(bool(self._file()))
        self.drop_b.setEnabled(p is not None)
        self.drop_b.setText("Stop recording" if p is not None and p.state == "on" else "Remove")
        self.drop_b.setToolTip("Off this list – the file stays")

    def _play(self) -> None:
        if self._file():
            self.planner.file_wanted.emit(self._file())

    def _folder(self) -> None:
        if self._file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(self._file())))

    def _drop(self) -> None:
        if self._plan() is not None:
            self.planner.drop(self._plan())
