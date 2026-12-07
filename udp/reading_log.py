"""Counting real reading time (Phase 46) – what feeds the reading calendar, the streak and "minutes today".

A book left open doesn't count as reading. Time counts only while

* the reader is the window in front (`active`), and
* you did something in the book recently – turned a page, scrolled, pressed a key, listened to it being read aloud
  (`poke()`); after `IDLE_S` without any of that the clock stops until the next page turn.

The class only does the arithmetic (it's handed the clock, so it can be tested exactly); the reader calls `tick()`
every few seconds and `flush()` when you leave the book, and `flush()` returns a finished session to store in the
library's history. A session is also cut at midnight, so each day gets its own minutes.
"""
from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass

IDLE_S = 180.0        # no page turn / scroll / key for 3 minutes: you've stopped reading
MAX_GAP_S = 30.0      # a tick that comes much later than expected (PC asleep) counts only this much
STREAK = 3            # Phase 103: pages count as *read* only in a run of at least 3 pages turned one after another


@dataclass
class Session:
    start: float
    seconds: float
    page_from: int
    page_to: int
    read_pages: int = 0       # Phase 103: pages turned one after another (a jump from page 1 to 201 isn't reading)


class ReadingClock:
    def __init__(self, page: int = 0, now: float | None = None):
        now = time.time() if now is None else now
        self.start = now
        self.last_tick = now
        self.last_activity = now
        self.seconds = 0.0
        self.page_from = self.page_to = self.current = page
        self.read_pages = 0
        self.streak = 0

    def poke(self, page: int | None = None, now: float | None = None) -> None:
        """Something happened in the book (a page turn, a scroll, a key, read-aloud moved on)."""
        now = time.time() if now is None else now
        self.last_activity = now
        if page is not None:                         # the pages covered: lowest … highest seen
            self.page_from = min(self.page_from, page)
            self.page_to = max(self.page_to, page)
            self._step(page - self.current)
            self.current = page

    def _step(self, d: int) -> None:
        """Phase 103 (the owner: a jump from page 1 to page 201 made "time left at your pace" nonsense): a page
        forward (or two – a spread) continues a run; a jump or going back starts again. A run counts once it is
        STREAK pages long – then its first pages count too."""
        if d == 0:
            return
        if 0 < d <= 2:
            self.streak += d
            if self.streak >= STREAK:
                self.read_pages += d if self.streak - d >= STREAK else self.streak
        else:
            self.streak = 0

    def tick(self, active: bool, now: float | None = None) -> Session | None:
        """Called every few seconds. Returns the day's finished part when midnight passed, else None."""
        now = time.time() if now is None else now
        done = None
        gap = min(max(0.0, now - self.last_tick), MAX_GAP_S)
        counting = active and now - self.last_activity <= IDLE_S
        if self._day(now) != self._day(self.start):
            # a new day: the part before midnight belongs to yesterday's session
            midnight = time.mktime(dt.datetime.fromtimestamp(now).date().timetuple())
            before = max(0.0, min(gap, midnight - (now - gap)))
            if counting:
                self.seconds += before
            done = self.flush(midnight)
            gap -= before
        if counting:
            self.seconds += gap
        self.last_tick = now
        return done

    def flush(self, now: float | None = None) -> Session | None:
        """Hand over what was read so far (None if nothing) and start counting afresh."""
        now = time.time() if now is None else now
        out = (Session(self.start, round(self.seconds, 1), self.page_from, self.page_to, self.read_pages)
               if self.seconds >= 1 else None)
        self.start = self.last_tick = now
        self.seconds = 0.0
        self.page_from = self.page_to = self.current
        self.read_pages = 0
        return out

    @staticmethod
    def _day(ts: float) -> str:
        return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def minutes_text(seconds: float) -> str:
    if 0 < seconds < 60:
        return "under a minute"                       # (not "0 min" for a short look – Phase 48)
    m = int(round(seconds / 60))
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60:02d} min"
