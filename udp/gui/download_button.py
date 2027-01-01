"""Phase 141: the download button – the arrow dips once, a ring fills with the REAL progress, a tick draws itself,
"Saved" for 2.2 s, then the button is itself again. (Pattern: Apple's App Store button; looked up 27 Dec 2026.)

`draw()` paints the mark (used by the button and by each row in Downloads), `DownloadButton` is a main button that
follows one download or several. States: ready, waiting, running, unknown (no size known), paused, failed, saved."""
from __future__ import annotations

import time

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QPushButton

from . import motion, theme

DIP_MS, TICK_MS, SAVED_MS, TURN_MS = 420, 220, 2200, 1100
_EASE = QEasingCurve(QEasingCurve.OutCubic)


def draw(p: QPainter, r: QRectF, state: str, value: float = 0.0, ink=None, back=None, turn: float = 0.0,
         dip: float = 1.0, tick: float = 1.0) -> None:
    """`value` 0–1 = the real progress; `turn` 0–1 = where the arc is when no size is known; `dip`, `tick` 0–1 =
    how far those movements are."""
    ink = QColor(ink or theme.TEXT)
    faint = QColor(back) if back is not None else QColor(ink)
    if back is None:
        faint.setAlpha(60)
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(Qt.NoBrush)
    s = min(r.width(), r.height())
    w = max(1.6, s / 11)
    c = r.center()
    ring = QRectF(c.x() - s / 2 + w / 2, c.y() - s / 2 + w / 2, s - w, s - w)
    line = QPen(ink, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    u = s / 20.0

    def pt(x, y):
        return QPointF(c.x() + x * u, c.y() + y * u)
    if state not in ("ready", "saved"):
        p.setPen(QPen(faint, w))
        p.drawEllipse(ring)
    p.setPen(line)
    if state == "unknown":
        p.drawArc(ring, int((90 - 360 * turn) * 16), -int(90 * 16))
    elif state in ("running", "paused", "failed") and value > 0:
        p.drawArc(ring, 90 * 16, -int(360 * 16 * min(1.0, value)))
    if state in ("running", "unknown"):                                # a click pauses
        for x in (-2.2, 2.2):
            p.drawLine(pt(x, -3), pt(x, 3))
    elif state == "paused":                                            # a click goes on
        tri = QPainterPath(pt(-2.2, -3.8))
        tri.lineTo(pt(4, 0))
        tri.lineTo(pt(-2.2, 3.8))
        tri.closeSubpath()
        p.fillPath(tri, ink)
    elif state == "failed":                                            # a click tries again
        k = QRectF(pt(-3.6, -3.6), pt(3.6, 3.6))
        p.drawArc(k, 40 * 16, 280 * 16)
        a = pt(3.6, -4.2)
        p.drawLine(a, pt(3.4, -1.5))
        p.drawLine(pt(3.4, -1.5), pt(0.7, -1.7))
    elif state == "saved":
        a, b, d = pt(-6, 0.5), pt(-1.8, 4.8), pt(6.4, -4.6)
        p.setPen(QPen(ink, w * 1.25, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        one = min(1.0, tick / 0.35)
        p.drawLine(a, a + (b - a) * one)
        if tick > 0.35:
            p.drawLine(b, b + (d - b) * ((tick - 0.35) / 0.65))
    elif state in ("ready", "waiting"):
        k = 1.0 if state == "ready" else 0.62
        y = 3.2 * (1 - abs(2 * dip - 1)) if dip < 1 else 0
        p.drawLine(pt(0, (-7 + y) * k), pt(0, (3 + y) * k))
        p.drawLine(pt(-4 * k, (-1 + y) * k), pt(0, (3 + y) * k))
        p.drawLine(pt(4 * k, (-1 + y) * k), pt(0, (3 + y) * k))
        if state == "ready":
            p.drawPolyline([pt(-7, 4), pt(-7, 7.4), pt(7, 7.4), pt(7, 4)])
    p.restore()


def state_of(it) -> tuple[str, float]:
    """(state, progress 0–1) of one download."""
    v = min(1.0, it.downloaded / it.size) if it.size else 0.0
    return {"downloading": ("running" if it.size else "unknown", v), "processing": ("unknown", v),
            "queued": ("waiting", v), "paused": ("paused", v), "failed": ("failed", v),
            "completed": ("saved", 1.0)}.get(it.status, ("ready", 0.0))


def state_of_many(items) -> tuple[str, float]:
    items = list(items)
    if len(items) <= 1:
        return state_of(items[0]) if items else ("ready", 0.0)
    got = [state_of(i) for i in items]
    names = {s for s, _v in got}
    sizes = [i.size for i in items]
    v = sum(i.downloaded for i in items) / sum(sizes) if all(sizes) else sum(s == "saved" for s, _ in got) / len(got)
    for s in ("running", "unknown", "waiting", "paused", "failed"):
        if s in names:
            return ("running" if s == "unknown" else s), min(1.0, v)
    return "saved", 1.0


def words(state: str, v: float, it) -> str:
    from ..utils import human_size
    pct = f" · {round(v * 100)} %" if v > 0 else ""
    return {"waiting": "Starting…", "running": f"Downloading {int(v * 100)} %",
            "unknown": "Processing…" if it.status == "processing" else
                       "Downloading" + (f" · {human_size(it.downloaded)}" if it.downloaded else "…"),
            "paused": f"Resume{pct}", "failed": "Failed · Try again", "saved": "Saved"}.get(state, "Download")


class DownloadButton(QPushButton):
    SIZE, GAP = 18, 4
    let_free = Signal()                      # it showed "Saved" long enough and is itself again

    def __init__(self, text: str = "Download", parent=None):
        super().__init__(text, parent, objectName="primary")
        self.setIconSize(QSize(self.SIZE + self.GAP, self.SIZE))
        self.state, self.value, self.ready_text = "ready", 0.0, text
        self._since = 0.0
        self._shown = None
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._draw)
        self._items: list = []
        self._m = None
        self._poll = QTimer(self, interval=300)
        self._poll.timeout.connect(self.look)
        self._draw()

    # ---- following downloads (`manager`: the app's DownloadManager)
    @property
    def following(self) -> bool:
        return bool(self._items)

    def follow(self, items, manager) -> None:
        self._items, self._m = [i for i in items if i is not None], manager
        self.look()
        if self._items:
            self._poll.start()

    def let_go(self) -> None:
        """Back to the button it was."""
        self._items = []
        self._poll.stop()
        self.set_state("ready", 0, self.ready_text)

    def set_ready(self, text: str) -> None:
        """What it says when it follows nothing."""
        self.ready_text = text
        if not self._items:
            self.set_state("ready", 0, text)

    def look(self) -> None:
        if not self._items:
            return
        known = self._m.items
        self._items = [i for i in self._items if i.id in known]       # (removed from the list: no longer followed)
        if not self._items or (self.state == "saved" and self._age() > SAVED_MS):
            self.let_go()
            self.let_free.emit()
            return
        state, v = state_of_many(self._items)
        n, done = len(self._items), sum(i.status == "completed" for i in self._items)
        if n == 1:
            text = words(state, v, self._items[0])
        else:
            text = {"running": f"Downloading {done} of {n}", "waiting": "Starting…", "paused": f"Resume · {done} of {n}",
                    "failed": f"{sum(i.status == 'failed' for i in self._items)} failed · Try again",
                    "saved": f"{n} saved"}.get(state, self.ready_text)
        self.set_state(state, v, text)

    def take_click(self) -> bool:
        """A click while it follows: pause, go on or try again. False: it follows nothing (the page's own action)."""
        if not self._items:
            return False
        if self.state in ("running", "unknown", "waiting"):
            for i in self._items:
                if i.status in ("downloading", "queued"):
                    self._m.pause(i.id)
        elif self.state in ("paused", "failed"):
            for i in self._items:
                if i.status in ("paused", "failed"):
                    self._m.start(i.id)
        self.look()
        return True

    def set_icon(self, name: str) -> None:
        """An ordinary icon instead of the ring (Open …)."""
        self.state, self._shown = "icon", None
        self._timer.stop()
        self.setIcon(theme.icon(name, "ON_ACCENT"))

    def set_state(self, state: str, value: float = 0.0, text: str | None = None) -> None:
        if state != self.state:
            self._since = time.monotonic()
        self.state, self.value = state, max(0.0, min(1.0, float(value)))
        if text is not None and text != self.text():
            self.setText(text)
        self._draw()

    def _age(self) -> float:
        return (time.monotonic() - self._since) * 1000

    def _draw(self) -> None:
        if self.state == "icon":
            return
        moves = motion.allowed()
        age = self._age()
        busy = False
        dip = tick = 1.0
        turn = 0.12
        if moves and self.state == "waiting" and age < DIP_MS:
            dip, busy = age / DIP_MS, True
        if moves and self.state == "saved" and age < TICK_MS:
            tick, busy = _EASE.valueForProgress(age / TICK_MS), True
        if moves and self.state == "unknown":
            turn, busy = (time.monotonic() * 1000 % TURN_MS) / TURN_MS, True
        busy = busy and self.isVisible()
        ink = theme.ON_ACCENT if self.isEnabled() else theme.DISABLED
        key = (self.state, round(self.value, 3), round(dip, 2), round(tick, 2), round(turn, 2), ink)
        if key != self._shown:
            self._shown = key
            d = self.devicePixelRatioF()
            pm = QPixmap(int((self.SIZE + self.GAP) * d), int(self.SIZE * d))
            pm.setDevicePixelRatio(d)
            pm.fill(Qt.transparent)
            q = QPainter(pm)
            draw(q, QRectF(0, 0, self.SIZE, self.SIZE), self.state, self.value, ink, None, turn, dip, tick)
            q.end()
            ic = QIcon(pm)
            ic.addPixmap(pm, QIcon.Disabled)
            self.setIcon(ic)
        if busy != self._timer.isActive():
            self._timer.start() if busy else self._timer.stop()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() in (e.Type.EnabledChange, e.Type.StyleChange, e.Type.PaletteChange) and hasattr(self, "_timer"):
            self._draw()

    def showEvent(self, e):
        super().showEvent(e)
        self._draw()
