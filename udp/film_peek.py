"""Phase 145b: small pictures out of a film while it plays – what the Player's seek bar shows under the pointer, and the
picture of each film on "Continue watching".

Its own reader (PyAV) beside the player, in one thread: the newest question wins, only key frames are unpacked (a film at any
place in a few milliseconds), what was seen is kept. Files on this PC only – asking a web server for every move of the mouse
would slow the film down."""
from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict

log = logging.getLogger(__name__)
WIDTH = 240
KEEP = 240                       # pictures of one film kept in memory (about 25 MB)


def shot(container, stream, t: float, width: int = WIDTH):
    """The key frame at or before `t`: (its time, RGB array) or None."""
    tb = float(stream.time_base)
    start = (stream.start_time or 0) * tb
    container.seek(int(max(0.0, t + start) / tb), stream=stream, backward=True, any_frame=False)
    for n, frame in enumerate(container.decode(stream)):
        if frame.width and frame.height:
            sar = float(stream.sample_aspect_ratio or 1) or 1.0
            w, h = frame.width * sar, float(frame.height)
            k = min(width / w, width * 0.75 / h)
            small = frame.reformat(width=max(2, int(w * k) // 2 * 2), height=max(2, int(h * k) // 2 * 2), format="rgb24")
            import numpy as np
            img = small.to_ndarray()
            turn = int(getattr(frame, "rotation", 0) or 0) % 360
            if turn:                                       # (a phone's upright video is stored lying down)
                img = np.rot90(img, turn // 90)
            img = np.ascontiguousarray(img)                # (upright and square films come with gaps between the rows: QImage refuses them)
            return float(frame.time or 0.0) - start, img
        if n > 50:
            break
    return None


def _open(path: str):
    import av
    c = av.open(path)
    if not c.streams.video:
        c.close()
        return None, None
    s = c.streams.video[0]
    if s.disposition and "attached_pic" in str(s.disposition).lower():     # (a song's cover is not a film)
        c.close()
        return None, None
    s.thread_type = "AUTO"
    s.codec_context.skip_frame = "NONKEY"
    return c, s


def one(path: str, t: float, width: int = WIDTH):
    """One picture of a file (RGB array) or None."""
    try:
        c, s = _open(path)
        if c is None:
            return None
        try:
            got = shot(c, s, t, width)
            return got[1] if got else None
        finally:
            c.close()
    except Exception:  # noqa: BLE001 – (a damaged or unfinished file: no picture, no message)
        log.debug("no picture from %s", path, exc_info=True)
        return None


class Peek:
    """`want(t)` from the window's thread; `ready(t, array)` comes back in this one – hand it over with a signal."""

    def __init__(self, ready):
        self._ready = ready
        self._cv = threading.Condition()
        self._path, self._t, self._step, self._quit = "", None, 1.0, False
        self._cache: OrderedDict = OrderedDict()
        self._thread: threading.Thread | None = None
        self._busy = False

    def open(self, path: str, dur: float = 0.0) -> None:
        """Another film ("" = none: the file is let go of, so that it can be moved or deleted)."""
        with self._cv:
            if path == self._path:
                return
            self._path, self._t = path, None
            self._cache.clear()
            self._cv.notify_all()

    def length(self, dur: float) -> None:
        self._step = max(1.0, dur / KEEP)

    def want(self, t: float):
        """The picture nearest to `t` if it is here already; else it is fetched and `ready` is called."""
        k = round(t / self._step)
        got = self._cache.get(k)
        if got is not None or not self._path:
            return got
        with self._cv:
            self._t = t
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="film-peek")
                self._thread.start()
            self._cv.notify_all()
        return None

    def let_go(self, timeout: float = 1.5) -> None:
        """Close the file and wait until it is closed."""
        self.open("")
        with self._cv:
            self._cv.wait_for(lambda: not self._busy, timeout)

    def stop(self) -> None:
        with self._cv:
            self._quit, self._path = True, ""
            self._cv.notify_all()
        if self._thread is not None:
            self._thread.join(2)

    def _run(self) -> None:
        c = s = None
        here = ""
        while True:
            with self._cv:
                while not self._quit and self._t is None and here == self._path:
                    self._cv.wait()
                path, t, self._t = self._path, self._t, None
                quit_now = self._quit
            if path != here or quit_now:
                if c is not None:
                    c.close()
                c = s = None
                here = path
                with self._cv:
                    self._busy = False
                    self._cv.notify_all()
                if quit_now:
                    return
            if t is None or not path:
                continue
            try:
                if c is None:
                    self._busy = True
                    if not os.path.isfile(path):
                        continue
                    c, s = _open(path)
                    if c is None:                             # (music: nothing to see)
                        continue
                got = shot(c, s, t)
            except Exception:  # noqa: BLE001 – (damaged there: no picture)
                log.debug("no picture at %.1f s", t, exc_info=True)
                continue
            if got is None:
                continue
            with self._cv:
                if path != self._path:
                    continue
                self._cache[round(t / self._step)] = got[1]
                while len(self._cache) > KEEP:
                    self._cache.popitem(last=False)
            self._ready(t, got[1])
