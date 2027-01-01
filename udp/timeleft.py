"""How far a long work is and how long it will still take (30 Dec 2026, the owner: on big files the bar stood still and no
time was said). Fed with the part done (0–1); says "42 % · about 3 min left". No Qt here: gui/worktime.py shows it.

The time comes from the speed of the last stretch more than from the whole, so it follows when a file's second half is
heavier than its first; it is not said before there is something to go by, and when nothing moves it grows – it never
counts down to zero and waits there."""
from __future__ import annotations

import time

FIRST = 3.0          # seconds of work before a time is said


class TimeLeft:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.begin()

    def begin(self) -> None:
        self.t0 = self.clock()
        self.at = [(self.t0, 0.0)]                       # (when, how far)
        self._shown: tuple[float, float] | None = None   # (seconds left, when that was worked out)

    @property
    def frac(self) -> float:
        return self.at[-1][1]

    def feed(self, frac: float) -> None:
        frac = max(0.0, min(1.0, float(frac)))
        if frac < self.frac - 0.02:                      # (a new step that counts from the start again)
            self.begin()
        now = self.clock()
        if frac > self.frac:
            self.at.append((now, frac))
            if len(self.at) > 600:                       # (every second one is enough of a long past)
                self.at = self.at[:1] + self.at[1:-100:2] + self.at[-100:]

    def seconds(self) -> float | None:
        """Seconds still to go, or None while it can't be known."""
        now, f = self.clock(), self.frac
        gone = now - self.t0
        if f >= 1.0:
            return 0.0
        if gone < FIRST or f < 0.004 or len(self.at) < 3:
            return None
        since = now - max(8.0, 0.25 * gone)
        a = next((p for p in reversed(self.at) if p[0] <= since), self.at[0])
        lately = (f - a[1]) / max(1e-6, now - a[0])
        whole = f / gone
        speed = 0.7 * lately + 0.3 * whole
        left = (1.0 - f) / max(speed, 1e-9)
        if self._shown is not None:                      # (steady to read: half counted down, half new)
            was = max(0.0, self._shown[0] - (now - self._shown[1]))
            left = was + (left - was) * min(1.0, 0.25 * max(0.2, now - self._shown[1]))
        self._shown = (left, now)
        return left

    def text(self) -> str:
        """"42 % · about 3 min left" ("" before anything is known)."""
        s = self.seconds()
        pct = f"{int(self.frac * 100)} %" if self.frac > 0 else ""
        return pct if s is None or self.frac >= 1.0 else f"{pct} · {say(s)} left"


def say(s: float) -> str:
    """A length of time as one says it."""
    if s < 7:
        return "a few seconds"
    if s < 55:
        return f"about {max(10, int(round(s / 5.0) * 5))} s"
    m = s / 60.0
    if m < 59.5:
        return f"about {max(1, int(round(m)))} min"
    q = int(round(m / 5.0) * 5)
    return f"about {q // 60} h" + (f" {q % 60} min" if q % 60 else "")
