"""Phase 64: what the Player remembers about each file or stream – where you stopped, and your bookmarks.

Kept in <data>/player_memory.json: {key: {"pos": seconds, "dur": seconds, "at": unix time, "name": shown name,
"marks": [[seconds, "name"], …]}}. The key is the file's full path (case as Windows compares it) or the stream's
address. Only things longer than a minute are remembered; stopping in the first 15 seconds or near the end (the
last 5 %, at least 20 s) forgets the position – it starts from the beginning next time. At most 500 files; the
oldest go first, but never one with bookmarks.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

log = logging.getLogger(__name__)

MIN_LENGTH = 60.0          # shorter clips always start at 0
START_GRACE = 15.0         # stopped in the first seconds: no position kept
MAX_ENTRIES = 500
MAX_MARKS = 200


_shared: dict = {}


def shared(path=None) -> "PlayerMemory":
    """One memory per file for the whole app (the Player and Settings → Player share it)."""
    if path is None:
        from . import paths
        path = paths.data_dir() / "player_memory.json"
    k = str(path)
    if k not in _shared:
        _shared[k] = PlayerMemory(k)
    return _shared[k]


def key_for(src: str) -> str:
    if not src:
        return ""
    if "://" in src and not src.startswith("file://"):
        return src.strip()[:2000]
    return os.path.normcase(os.path.abspath(src))


def end_margin(dur: float) -> float:
    return max(20.0, dur * 0.05)


class PlayerMemory:
    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.Lock()
        self.data: dict = {}
        self.dirty = False
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                d = json.load(fh)
            self.data = {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, dict)} \
                if isinstance(d, dict) else {}
        except FileNotFoundError:
            self.data = {}
        except (OSError, ValueError):
            log.warning("player memory unreadable – starting empty")
            self.data = {}

    def save(self) -> bool:
        with self.lock:
            if not self.dirty:
                return True
            tmp = self.path + ".tmp"
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self.data, fh, ensure_ascii=False)
                os.replace(tmp, self.path)
                self.dirty = False
                return True
            except OSError as e:
                log.warning("player memory not saved: %s", e)
                return False

    def _entry(self, src: str, create: bool = False) -> dict | None:
        k = key_for(src)
        if not k:
            return None
        e = self.data.get(k)
        if e is None and create:
            e = self.data[k] = {}
        return e

    # ------------------------------------------------------------ where you stopped
    def remember(self, src: str, pos: float, dur: float, name: str = "") -> None:
        """Keep the place (or forget it at the start / near the end – it starts over next time)."""
        try:
            pos, dur = float(pos), float(dur)
        except (TypeError, ValueError):
            return
        if dur < MIN_LENGTH or pos < 0:
            return
        with self.lock:
            e = self._entry(src, create=pos >= START_GRACE)
            if e is None:
                return
            if pos < START_GRACE or pos > dur - end_margin(dur):
                if e.pop("pos", None) is not None:
                    self.dirty = True
            elif abs(e.get("pos", -99) - pos) >= 1:
                e["pos"] = round(pos, 1)
                self.dirty = True
            e["dur"], e["at"] = round(dur, 1), time.time()
            if name:
                e["name"] = str(name)[:300]
            self._trim()

    def resume_pos(self, src: str) -> float | None:
        e = self._entry(src)
        if not e:
            return None
        pos, dur = e.get("pos"), e.get("dur", 0)
        if not isinstance(pos, (int, float)) or pos < START_GRACE:
            return None
        if dur and pos > dur - end_margin(dur):
            return None
        return float(pos)

    def forget_position(self, src: str) -> None:
        with self.lock:
            e = self._entry(src)
            if e and e.pop("pos", None) is not None:
                self.dirty = True

    def clear_positions(self) -> int:
        with self.lock:
            n = 0
            for e in self.data.values():
                if e.pop("pos", None) is not None:
                    n += 1
            self.data = {k: v for k, v in self.data.items() if v.get("marks")}
            self.dirty = True
            return n

    # ------------------------------------------------------------ bookmarks
    def bookmarks(self, src: str) -> list[tuple[float, str]]:
        e = self._entry(src)
        out = []
        for m in (e or {}).get("marks", []):
            try:
                out.append((float(m[0]), str(m[1])))
            except (TypeError, ValueError, IndexError):
                continue
        return sorted(out)

    def add_bookmark(self, src: str, pos: float, name: str = "") -> int:
        """Add one (a bookmark within a second of another replaces its name). Returns its place in the list."""
        with self.lock:
            e = self._entry(src, create=True)
            if e is None:
                return -1
            marks = [m for m in e.get("marks", []) if abs(float(m[0]) - pos) >= 1.0]
            if len(marks) >= MAX_MARKS:
                return -1
            marks.append([round(float(pos), 2), (name or "").strip()[:120]])
            marks.sort(key=lambda m: m[0])
            e["marks"] = marks
            e["at"] = time.time()
            self.dirty = True
            return next(i for i, m in enumerate(marks) if abs(m[0] - pos) < 0.01)

    def rename_bookmark(self, src: str, index: int, name: str) -> None:
        with self.lock:
            e = self._entry(src)
            marks = (e or {}).get("marks", [])
            marks.sort(key=lambda m: m[0])
            if 0 <= index < len(marks):
                marks[index][1] = (name or "").strip()[:120]
                self.dirty = True

    def remove_bookmark(self, src: str, index: int) -> None:
        with self.lock:
            e = self._entry(src)
            marks = (e or {}).get("marks", [])
            marks.sort(key=lambda m: m[0])
            if 0 <= index < len(marks):
                marks.pop(index)
                self.dirty = True

    def next_bookmark(self, src: str, pos: float, direction: int) -> float | None:
        """The bookmark after (direction 1) or before (-1) the playhead – a second's slack, so pressing again
        from a bookmark moves on to the next one."""
        times = [t for t, _n in self.bookmarks(src)]
        if direction > 0:
            later = [t for t in times if t > pos + 1.0]
            return later[0] if later else None
        earlier = [t for t in times if t < pos - 1.0]
        return earlier[-1] if earlier else None

    # ------------------------------------------------------------ size
    def _trim(self):
        if len(self.data) <= MAX_ENTRIES:
            return
        plain = sorted((k for k, v in self.data.items() if not v.get("marks")), key=lambda k: self.data[k].get("at", 0))
        for k in plain[:len(self.data) - MAX_ENTRIES]:
            self.data.pop(k, None)
