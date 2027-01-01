"""The video editor's compositor (Phase 53): one picture of the timeline at any moment – every visible video track
layered bottom to top, each clip with its position, size, rotation, opacity and crop (keyframes blended) – painted
with Qt from frames PyAV decodes.

The monitor shows it (live, while you scrub, play or drag a clip on the picture) and the export uses the very same
code for timelines that need layering (`render_to` pipes the frames into FFmpeg, which encodes them and mixes the
sound) – so what you see is what you get.

Video files are read in order with a little look-back (a jump back or far ahead seeks to the keyframe before), the
frame shown is the one on screen at that moment, decoded straight at the size it is drawn (no full-size frame
when the monitor is small), and the last one is kept so a paused picture re-paints at once. Pictures (PNG, JPG …)
are read once, upright (EXIF), with their transparency (logos).

Phase 58 (udp/vcache.py): the monitor's compositor reads a video's proxy when there is one and proxies are on,
plays the parts of the timeline that are in the render cache from their files, decodes with the graphics card when
that is switched on, and makes slow motion's in-between frames by optical flow when a clip asks for it. The export's
compositor always reads the originals and paints everything itself.

Phase 137: the monitor's compositor runs in the video helper (udp/vhelper.py), so a decoder that crashes never reaches
Rangvo. `TRACE` says which file is being decoded (the helper notes it, a crash can then be laid at its door); a file in
`SAFE` is decoded with one thread and without the graphics card, one in `UNREADABLE` is shown as "can't be read". A
compositor can be told to let go of its files (`let_go`, `release`) – Windows doesn't delete or move an open file."""
from __future__ import annotations

import atexit
import json
import logging
import math
import os
import subprocess
import tempfile
import threading
import time
import weakref
from collections import OrderedDict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QImage, QImageReader, QLinearGradient, QPainter, QPainterPath,
                           QRadialGradient, QTransform)

from . import vcache
from . import vedit as ve
from . import vtitles

log = logging.getLogger(__name__)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
MAX_OPEN = 12                              # video readers kept open at once (the least recently used is closed)
GEN_CACHE = 12                             # generated pictures kept (titles, shapes …)
KEEP_BYTES = 160 * 2 ** 20                 # (Phase 137) frames one file keeps for playing backwards – was 64 frames: 800 MB in 4K
REST = 15.0                                # (Phase 137) s without a new picture, then only the last one's files stay open
OPEN_BYTES = 600 * 2 ** 20                 # (Phase 137) what all open readers may hold together (the picture's own always stay)
_av = None
SAFE: set = set()                          # (Phase 137) files decoded with one thread – they crashed a decoder twice
UNREADABLE: set = set()                    # (Phase 137) files that crash every decoder: a card says so instead
TRACE = None                               # (Phase 137) fn(path or "") – told what is being decoded (the helper)
OPENED = [0]                             # (Phase 132) how many videos were opened so far
_threads: "weakref.WeakSet" = weakref.WeakSet()
_comps: "weakref.WeakSet" = weakref.WeakSet()


def available() -> bool:
    """PyAV is there (it brings its own FFmpeg libraries for decoding)."""
    global _av
    if _av is None:
        try:
            import av  # noqa: F401
            _av = av
        except Exception:  # noqa: BLE001
            _av = False
    return bool(_av)


class Superseded(Exception):
    """(Phase 137) A newer picture was asked for while this one was still being looked for in the file."""


class _Video:
    """One video file being read: the frame on screen at a file time, at a size."""

    def __init__(self, path: str):
        self.path = path
        OPENED[0] += 1
        self.f = None
        self.give_up = None                  # (Phase 137) fn() → True: a newer picture is wanted, stop looking
        if TRACE:
            TRACE(path)
        safe = path in SAFE                           # (Phase 137: it crashed a decoder – one thread, no graphics card)
        self.c, self.f = vcache.open_shared(path, safe)    # (Phase 58: the graphics card when switched on)
        try:
            self.s = self.c.streams.video[0]
        except IndexError:
            self.close()
            raise ValueError("no picture in it") from None
        self.s.thread_type = "NONE" if safe else "AUTO"
        if safe:
            self.s.codec_context.thread_count = 1
        self.tb = float(self.s.time_base)
        self.t0 = float(self.s.start_time * self.s.time_base) if self.s.start_time is not None else 0.0
        rate = self.s.average_rate or self.s.guessed_rate
        self.fps = float(rate) if rate else 30.0
        self.gen = None
        self.last = self.peek = None
        self.last_t = self.peek_t = 0.0
        self.eof = False
        self.ckey = None
        self.cimg = None
        self.back: list = []                 # (Phase 55) frames just before the last one, for playing backwards
        self.flow = vcache.FlowMemo()        # (Phase 58) the motion between the last pair of frames
        cc = self.s.codec_context
        deep = 2 if any(x in str(cc.pix_fmt or "") for x in ("10", "12", "16")) else 1
        self.frame_bytes = max(1, int((cc.width or 1920) * (cc.height or 1080) * 1.5 * deep))
        self.keep = max(8, min(64, KEEP_BYTES // self.frame_bytes))
        self.used = 0                        # (the picture that used it last, Compositor._tidy)

    def held(self) -> int:
        """(Phase 137) About how many bytes this reader holds: the frames kept, and the decoder's own."""
        threads = 1 if self.path in SAFE else min(16, (os.cpu_count() or 4) + 1)
        return (len(self.back) + threads + 6) * self.frame_bytes + 12 * 2 ** 20

    def close(self):
        self.last = self.peek = self.gen = None
        self.ckey = self.cimg = None
        self.back = []
        for x in (self.c, self.f):                    # (the container first, then the file it reads from)
            try:
                if x is not None:
                    x.close()
            except Exception:  # noqa: BLE001
                pass

    def _time(self, f) -> float:
        if f.pts is None:
            return float(f.time or 0.0) - self.t0
        return f.pts * self.tb - self.t0

    def _seek(self, s: float):
        target = max(0.0, s)
        try:
            self.c.seek(int((target + self.t0) / self.tb), stream=self.s, backward=True, any_frame=False)
        except Exception:  # noqa: BLE001
            self.c.seek(0, stream=self.s)
        self.gen = self.c.decode(self.s)
        self.last = self.peek = None
        self.eof = False

    def _next(self):
        try:
            return next(self.gen)
        except StopIteration:
            self.eof = True
        except Exception as e:  # noqa: BLE001  (a damaged packet: end here, keep the last good frame)
            log.debug("decode: %s", e)
            self.eof = True
        return None

    def frame_at(self, s: float):
        """(frame, its file time) on screen at file time s: the last frame starting no later than s (half a frame
        of slack, so a frame lands on its own tick)."""
        tol = 0.5 / self.fps
        if self.back and s > self.back[-1][0] + 1.0:   # (Phase 137: playing on forwards – they aren't needed any more)
            self.back = []
        if self.last is not None and self.last_t <= s + tol and (
                s + tol < self.peek_t if self.peek is not None else self.eof):   # (137: no peek and no end – read on)
            return self.last, self.last_t
        if self.last is not None and s < self.last_t - tol and self.last_t - s < 3.0:
            return self._backwards(s, tol)              # (playing backwards / stepping back a little)
        if self.gen is None or (self.last is None and self.peek is None) or \
                (self.last is not None and s < self.last_t - 1e-6) or \
                (self.last is not None and s > self.last_t + 2.5) or (self.last is None and s < self.peek_t - tol):
            self._seek(s)
        for attempt in range(2):
            while True:
                if self.peek is None:
                    if self.eof:
                        break
                    f = self._next()
                    if f is None:
                        break
                    self.peek, self.peek_t = f, self._time(f)
                    if self.give_up is not None and self.peek_t < s - 3 / self.fps and self.give_up():
                        self.last, self.last_t, self.peek = self.peek, self.peek_t, None   # (go on from here)
                        raise Superseded()
                if self.peek_t <= s + tol:
                    self.last, self.last_t, self.peek = self.peek, self.peek_t, None
                else:
                    break
            if self.last is None and self.peek is not None and attempt == 0 and s > 0.5 and self.peek_t > s + tol:
                self._seek(s - 2.0)                    # (the seek landed after s: go back further, once)
                continue
            break
        if self.last is None:
            return (self.peek, self.peek_t) if self.peek is not None else (None, 0.0)
        return self.last, self.last_t

    def near(self, s: float):
        """(Phase 137, dragging the playhead) The keyframe before s – shown at once while the exact picture is looked
        for. None when the exact one is as quick (it is just ahead, or among the frames kept)."""
        if self.last is not None and self.last_t - 0.6 < s < self.last_t + 0.6:
            return None
        self._seek(s)
        f = self._next()
        if f is None:
            return None
        self.last, self.last_t = f, self._time(f)
        return f if s - self.last_t > 6 / self.fps else None

    def _backwards(self, s: float, tol: float):
        """A frame a little before the last one: from the frames kept of the last stretch decoded – or decode the
        stretch before (one seek per stretch, not one per frame, when a clip plays backwards)."""
        hit = [x for x in self.back if x[0] <= s + tol]
        if self.back and hit and self.back[0][0] <= s + tol and s <= self.back[-1][0] + 2 * tol:
            t, f = hit[-1]
            return f, t
        window = max(0.5, 24.0 / self.fps)
        self._seek(max(0.0, s - window))
        kept = []
        while True:
            f = self._next()
            if f is None:
                break
            t = self._time(f)
            if t > s + tol:
                self.peek, self.peek_t = f, t
                break
            self.last, self.last_t = f, t
            if self.give_up is not None and t < s - 3 / self.fps and self.give_up():
                self.back = []
                raise Superseded()
            if t >= s - window - tol:
                kept.append((t, f))
                del kept[:-self.keep]
        self.back = kept
        if self.last is None:
            return (self.peek, self.peek_t) if self.peek is not None else (None, 0.0)
        return self.last, self.last_t

    def next_after(self, ft: float):
        """(frame, time) of the frame after the one at ft, if known (for blending slow motion)."""
        for t, f in self.back:
            if t > ft + 1e-6:
                return f, t
        if self.last is not None and abs(self.last_t - ft) < 1e-6:
            if self.peek is None and not self.eof and self.gen is not None:
                nf = self._next()
                if nf is not None:
                    self.peek, self.peek_t = nf, self._time(nf)
            if self.peek is not None:
                return self.peek, self.peek_t
        return None, 0.0

    def _convert(self, f, w, h, rotate, best) -> QImage:
        cw, ch = (h, w) if rotate in (90, 270) else (w, h)
        cs = f.colorspace if getattr(f, "colorspace", 2) not in (None, 0, 2) else (1 if f.height >= 700 else 5)
        try:
            g = f.reformat(width=cw, height=ch, format="bgra", src_colorspace=_cs_name(cs),
                           interpolation="BICUBIC" if best else "BILINEAR", threads=1)
        except Exception:  # noqa: BLE001
            g = f.reformat(width=cw, height=ch, format="bgra", threads=1)
        plane = g.planes[0]
        img = QImage(bytes(plane), cw, ch, plane.line_size, QImage.Format_RGB32)
        if rotate:
            return img.transformed(QTransform().rotate(rotate), Qt.SmoothTransformation if best else
                                   Qt.FastTransformation)
        return img.copy()

    def image(self, s: float, w: int, h: int, rotate: int, best: bool, blend=False) -> QImage | None:
        """The picture at file time s, w × h. blend: slow motion between frames – True / "blend" mixes the two
        frames, "flow" moves them along their motion (optical flow, Phase 58)."""
        # (before the file's start – a transition's lead-in: frame 1; blending: the frame at or before s)
        f, ft = self.frame_at(max(0.0, s - (0.5 / self.fps - 1e-6 if blend else 0.0)))
        if f is None:
            return None
        frac, nxt = 0.0, None
        if blend:                                      # (Phase 55: slow motion – mix the frame with the next one)
            nf, nt = self.next_after(ft)
            if nf is not None and nt > ft:
                frac = max(0.0, min(1.0, (s - ft) / (nt - ft)))
                frac = round(frac * (32 if blend == "flow" else 16)) / (32 if blend == "flow" else 16)
                nxt = nf if frac > 0 else None
        key = (ft, w, h, rotate, best, frac, blend)
        if key == self.ckey:
            return self.cimg
        if nxt is not None and frac >= 1.0:
            img = self._convert(nxt, w, h, rotate, best)
            self.ckey, self.cimg = key, img
            return img
        if nxt is not None and blend == "flow" and vcache.flow_available():
            img = self._convert(f, w, h, rotate, best)
            img2 = self._convert(nxt, w, h, rotate, best)
            try:
                img = vcache.interpolate(img, img2, frac, self.flow, (ft, nt, w, h, rotate))
            except Exception as e:  # noqa: BLE001  (no motion found: the frames are mixed instead)
                log.debug("optical flow: %s", e)
                p = QPainter(img)
                p.setOpacity(frac)
                p.drawImage(0, 0, img2)
                p.end()
            self.ckey, self.cimg = key, img
            return img
        if nxt is not None:
            img = self._convert(f, w, h, rotate, best)
            img2 = self._convert(nxt, w, h, rotate, best)
            p = QPainter(img)
            p.setOpacity(frac)
            p.drawImage(0, 0, img2)
            p.end()
            self.ckey, self.cimg = key, img
            return img
        # (threads=1 in _convert: one scaler thread – faster here than FFmpeg's slice threads, and nothing is left
        # waiting on helper threads when a process forks – a forked child freeing a threaded scaler hangs on Linux)
        img = self._convert(f, w, h, rotate, best)
        self.ckey, self.cimg = key, img
        return img


def _cs_name(cs) -> str:
    v = int(cs)
    return {1: "ITU709", 5: "ITU601", 6: "SMPTE170M", 7: "SMPTE240M", 4: "FCC", 9: "DEFAULT"}.get(v, "ITU601")


class _Still:
    def __init__(self, path: str):
        r = QImageReader(path)
        r.setAutoTransform(True)
        img = r.read()
        if img.isNull():
            raise ValueError(r.errorString())
        self.full = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self.sized: OrderedDict = OrderedDict()

    def close(self):
        self.sized.clear()

    def image(self, _s: float, w: int, h: int, _rotate: int, best: bool, blend: bool = False) -> QImage:
        if (w, h) == (self.full.width(), self.full.height()):
            return self.full
        key = (w, h, best)
        img = self.sized.get(key)
        if img is None:
            img = self.full.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            self.sized[key] = img
            while len(self.sized) > 3:
                self.sized.popitem(last=False)
        return img


def _give_back() -> None:
    """(Linux: freed memory goes back to the system – Windows does that by itself for blocks as big as pictures)"""
    if os.name == "posix":
        try:
            import ctypes
            ctypes.CDLL(None).malloc_trim(0)
        except (OSError, AttributeError):
            pass


class Compositor:
    """Paints timeline pictures. One per thread (it keeps the files it reads open). preview=True (the monitor):
    proxies and the render cache are used (Phase 58); the export's compositor reads only the originals."""

    def __init__(self, preview: bool = False):
        if not available():
            raise RuntimeError("The compositor needs the PyAV package")
        self.preview = preview
        self.cache_hits = 0
        self._keys: OrderedDict = OrderedDict()          # (project, part) -> the part's cache file or ""
        self.sources: OrderedDict = OrderedDict()
        self.bad: set = set()
        self.gens: OrderedDict = OrderedDict()
        self.graded: OrderedDict = OrderedDict()           # (Phase 55) (clip, picture, grade) -> graded picture
        self.lock = threading.RLock()                      # (Phase 137: files are never closed in mid-picture)
        self.give_up = None                                # (Phase 137) fn() → True: stop, a newer picture is wanted
        self.hurry = False                                 # (Phase 137) somebody waits for the files: leave this picture
        self.rough = False                                 # (Phase 137) the keyframe before will do (dragging)
        self.was_rough = False
        self.serial = 0
        self.held = 0                                      # (bytes, about – Compositor._tidy)
        _comps.add(self)

    def close(self):
        with self.lock:
            for s in self.sources.values():
                s.close()
            self.sources.clear()
            self.held = 0

    def _enough(self) -> bool:
        return self.hurry or (self.give_up is not None and self.give_up())

    def let_go(self, under: str = "") -> int:
        """Close the files open here (Phase 137) – all, or the ones in this folder / this very file. They are opened again
        when a picture needs them. How many were closed."""
        want = os.path.normcase(os.path.abspath(under)) if under else ""
        n = 0
        self.hurry = self.preview                          # (a picture being painted is left, and painted again after this)
        with self.lock:
            self.hurry = False
            for key, s in list(self.sources.items()):
                path = os.path.normcase(os.path.abspath(getattr(s, "path", "") or ""))
                if not want or path == want or path.startswith(want.rstrip(os.sep) + os.sep):
                    del self.sources[key]
                    s.close()
                    n += 1
            self._keys.clear()
            self._tidy()
        return n

    def quiet(self):
        """Nothing is looked at any more (an empty timeline): files, titles and coloured pictures go."""
        self.hurry = self.preview
        with self.lock:
            self.let_go()
            self.gens.clear()
            self.graded.clear()
        _give_back()

    def rest(self):
        """(Phase 137) No picture was wanted for a while: only the files of the last one stay open."""
        with self.lock:
            for key, s in list(self.sources.items()):
                if isinstance(s, _Video) and s.used != self.serial:
                    self.sources.pop(key).close()
                elif isinstance(s, _Video):
                    s.back = []
            self._tidy()
        _give_back()

    def _tidy(self):
        """(Phase 137) Readers hold a lot (4K: 0.3 GB each). Over the limit the ones not used the longest are closed –
        never one this picture used."""
        held = {k: s.held() for k, s in self.sources.items() if isinstance(s, _Video)}
        total = self.held = sum(held.values())
        room = max(OPEN_BYTES // 3, OPEN_BYTES - sum(c.held for c in list(_comps) if c is not self))
        for key in list(held):
            if total <= room:
                break
            if self.sources[key].used != self.serial:
                total -= held[key]
                self.sources.pop(key).close()
        self.held = total

    def _source(self, m: ve.Media, cid: str = "", proxy: int = 0):
        """A reader for the file: one per clip for videos (two clips of one file – a transition, a picture over
        itself – each read in order instead of seeking back and forth), one per file for pictures. proxy: read the
        proxy of that size instead, when it has been made (Phase 58)."""
        path = m.path
        if proxy and m.kind == "video":
            path = vcache.have_proxy(m.path, proxy) or m.path
        key = m.path if m.kind == "image" else (path, cid)
        src = self.sources.get(key)
        if src is not None:
            self.sources.move_to_end(key)
            if TRACE and m.kind != "image":
                TRACE(path)
            src.give_up = self._enough
            src.used = self.serial
            return src
        if path in UNREADABLE or path in self.bad or not os.path.exists(path):
            return None
        try:
            src = _Still(path) if m.kind == "image" else _Video(path)
            src.give_up = self._enough
            src.used = self.serial
        except Exception as e:  # noqa: BLE001
            log.info("compositor can't read %s: %s", os.path.basename(path), e)
            self.bad.add(path)
            return None
        self.sources[key] = src
        while len(self.sources) > MAX_OPEN:
            _p, old = self.sources.popitem(last=False)
            old.close()
        return src

    def render(self, p: ve.Project, t: float, width: int, height: int, best: bool = False) -> QImage:
        """The timeline at time t as a width × height picture (the project frame fitted in, black round it).
        best=True: full-quality scaling (export); otherwise quick (monitor)."""
        with self.lock:
            self.was_rough = False
            self.serial += 1
            try:
                return self._render(p, t, width, height, best)
            finally:
                self._tidy()
                if TRACE:
                    TRACE("")

    def _render(self, p: ve.Project, t: float, width: int, height: int, best: bool) -> QImage:
        width, height = max(2, int(width)), max(2, int(height))
        img = QImage(width, height, QImage.Format_RGB32)
        img.fill(0xFF000000)
        if p.width <= 0 or p.height <= 0:
            return img
        k = min(width / p.width, height / p.height)
        ox, oy = (width - p.width * k) / 2, (height - p.height * k) / 2
        if self.preview and self._from_cache(p, t, img, QRectF(ox, oy, p.width * k, p.height * k)):
            return img
        painter = QPainter(img)
        try:
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            if ox > 0.5 or oy > 0.5:
                painter.setClipRect(QRectF(ox, oy, p.width * k, p.height * k))
            frame = QRectF(ox, oy, p.width * k, p.height * k)
            for tr in reversed(p.tracks_of("video")):              # (bottom track first)
                if tr.muted:
                    continue
                items = p.track_items(tr.id, t)
                if any(c is not None and p.media_of(c).kind == "adjust" for c, _n in items):   # (Phase 137)
                    painter = self._adjust(painter, img, p, items, t, k, ox, oy, best)
                elif len(items) == 1:
                    self._safe_paint(painter, p, items[0][0], t, k, ox, oy, best)
                elif len(items) == 2:                               # a transition (Phase 54)
                    (a, _n), (b, (prog, spec)) = items
                    imgs = []
                    for c in (a, b):
                        layer = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
                        layer.fill(Qt.transparent)
                        if c is not None:
                            lp = QPainter(layer)
                            try:                                    # (Phase 137: ended before the layer goes, always)
                                lp.setRenderHint(QPainter.SmoothPixmapTransform, True)
                                self._safe_paint(lp, p, c, t, k, ox, oy, best)
                            finally:
                                lp.end()
                        imgs.append(layer)
                    blend(painter, imgs[0], imgs[1], prog, spec, frame)
        finally:
            painter.end()
        return img

    def _adjust(self, painter: QPainter, img: QImage, p: ve.Project, items, t: float, k: float, ox: float, oy: float,
                best: bool) -> QPainter:
        """(Phase 137) An adjustment clip: its colour on the picture as it is so far – inside its own frame (position, size,
        turn, crop) and as strong as its opacity. A transition fades it in or out. Returns the painter to go on with."""
        prog = items[1][1][0] if len(items) == 2 else 0.0
        for n, (c, _tr) in enumerate(items):
            if c is None:
                continue
            part = 1.0 if len(items) == 1 else (prog if n else 1.0 - prog)
            if p.media_of(c).kind != "adjust":                       # (a picture beside it, fading)
                painter.setOpacity(part)
                self._safe_paint(painter, p, c, t, k, ox, oy, best)
                painter.setOpacity(1.0)
                continue
            L = p.layer(c, t)
            if not c.grade or L.opacity * part <= 0.002:
                continue
            painter.end()                                            # (nothing may paint on it while it is read)
            try:
                from . import vgrade
                done = vgrade.apply(img, c.grade)
            except Exception as e:  # noqa: BLE001
                log.debug("adjustment: %s", e)
                done = None
            painter = QPainter(img)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            if ox > 0.5 or oy > 0.5:
                painter.setClipRect(QRectF(ox, oy, p.width * k, p.height * k))
            if done is None:
                continue
            dw, dh = L.w * L.sx * k, L.h * L.sy * k
            cl, ct, cr, cb = L.crop
            path = QPainterPath()
            path.addRect(QRectF(-dw / 2 + cl * dw, -dh / 2 + ct * dh, dw * (1 - cl - cr), dh * (1 - ct - cb)))
            place = QTransform().translate(ox + L.cx * k, oy + L.cy * k).rotate(L.rot)
            painter.save()
            painter.setClipPath(place.map(path), Qt.IntersectClip)
            painter.setOpacity(L.opacity * part)
            painter.drawImage(0, 0, done)
            painter.restore()
        return painter

    def _from_cache(self, p: ve.Project, t: float, img: QImage, frame: QRectF) -> bool:
        """(the monitor) The part of the timeline t is in, from the render cache when it has been painted there."""
        if t >= p.duration() or not p.render_cache:
            return False
        i = vcache.seg_of(p, t)
        key = (id(p), i)
        hit = self._keys.get(key)
        now = time.monotonic()
        # (a part not in the cache is looked for again after a second – it may have just been rendered; the
        # project is held weakly, so a new project that happens to get the same id is never taken for the old one)
        if hit is None or hit[0]() is not p or (not hit[1] and now - hit[2] > 1.0):
            try:
                path = vcache.cached(p, i) or ""
            except Exception as e:  # noqa: BLE001
                log.debug("render cache: %s", e)
                path = ""
            self._keys[key] = (weakref.ref(p), path, now)
            self._keys.move_to_end(key)
            while len(self._keys) > 512:
                self._keys.popitem(last=False)
            if path:
                vcache.touch(path)
        else:
            path = hit[1]
            if path and not os.path.exists(path):
                self._keys[key] = (weakref.ref(p), "", now)
                path = ""
        if not path:
            return False
        src = self.sources.get(("cache", path))
        if src is None:
            try:
                src = _Video(path)
            except Exception as e:  # noqa: BLE001
                log.debug("render cache file: %s", e)
                self._keys[key] = (weakref.ref(p), "", time.monotonic())
                return False
            self.sources[("cache", path)] = src
            while len(self.sources) > MAX_OPEN:
                _p, old = self.sources.popitem(last=False)
                old.close()
        else:
            self.sources.move_to_end(("cache", path))
        src.used = self.serial
        _a, _b, k0, _n = vcache.seg_span(p, i)
        local = (math.floor(t * p.fps + 1e-6) - k0) / p.fps
        pic = src.image(max(0.0, local), _size(frame.width(), 8192, False), _size(frame.height(), 8192, False), 0,
                        False)
        if pic is None:
            return False
        painter = QPainter(img)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawImage(frame, pic)
        painter.end()
        self.cache_hits += 1
        return True

    def _safe_paint(self, painter, p, c, t, k, ox, oy, best):
        if self.hurry:
            raise Superseded()
        try:
            self._paint(painter, p, c, t, k, ox, oy, best)
        except Superseded:
            raise
        except Exception as e:  # noqa: BLE001  (one bad layer must not blank the picture)
            log.debug("layer %s: %s", c.id, e)

    def _grade(self, c: ve.Clip, img: QImage, grade: dict) -> QImage:
        """The clip's colour on its picture – kept for the same picture and grade (a paused frame, a drag)."""
        from . import vgrade
        key = (c.id, img.cacheKey(), json.dumps(grade, sort_keys=True))
        out = self.graded.get(key)
        if out is None:
            try:
                out = vgrade.apply(img, grade)
            except Exception as e:  # noqa: BLE001  (a broken grade must not blank the clip)
                log.debug("grade: %s", e)
                out = img
            self.graded[key] = out
            while len(self.graded) > 8:
                self.graded.popitem(last=False)
        else:
            self.graded.move_to_end(key)
        return out

    def _generated(self, m: ve.Media, c: ve.Clip, t: float, w: int, h: int, fps: float) -> QImage:
        """A title / shape / colour at the drawn size – kept while it doesn't move (its animation in or out)."""
        local = t - c.start
        key = (m.kind, json.dumps(c.gen, sort_keys=True), w, h, c.dur,
               vtitles.anim_key(m.kind, c.gen, local, c.dur, fps))
        img = self.gens.get(key)
        if img is None:
            img = vtitles.render(m.kind, c.gen, w, h, local, c.dur)
            self.gens[key] = img
            while len(self.gens) > GEN_CACHE:
                self.gens.popitem(last=False)
        else:
            self.gens.move_to_end(key)
        return img

    def _paint(self, painter: QPainter, p: ve.Project, c: ve.Clip, t: float, k: float, ox: float, oy: float,
               best: bool):
        L = p.layer(c, t)
        if L.opacity <= 0.002:
            return
        dw, dh = L.w * L.sx * k, L.h * L.sy * k
        l, tp, r, b = L.crop
        if dw < 0.5 or dh < 0.5 or l + r >= 0.999 or tp + b >= 0.999:
            return
        if L.media.generated:                                       # (Phase 54: drawn by the app at its size)
            img = self._generated(L.media, c, t, _size(dw, 8192, best), _size(dh, 8192, best), p.fps)
        else:
            src = self._source(L.media, c.id, p.proxy_height if self.preview and p.proxy_on else 0)
            if src is None:
                if L.media.path in UNREADABLE:                       # (Phase 137)
                    self._cant_read(painter, L, k, ox, oy, dw, dh)
                return
            # decode at the size it is drawn: the monitor never more than the file has (Qt enlarges), the export
            # straight to the drawn size (FFmpeg's bicubic scaling, as the plain export path uses)
            cap = 8192 if best else None
            iw = _size(dw, cap or L.w, best)
            ih = _size(dh, cap or L.h, best)
            slow = c.speed_at(t - c.start) < 0.999
            grade = p.grade_of(c)                            # (30 Dec 2026: with its group's and the film's)
            if self.rough and L.media.kind != "image":       # (Phase 137: dragging – the keyframe before, at once)
                f = src.near(max(0.0, c.src(t)))
                if f is not None:
                    self.was_rough = True
                    img = src._convert(f, iw, ih, L.media.rotate, best)
                    if grade:
                        img = self._grade(c, img, grade)
                    self._place(painter, L, img, k, ox, oy, dw, dh)
                    return
            img = src.image(c.src(t), iw, ih, L.media.rotate if L.media.kind != "image" else 0, best,
                            blend="flow" if c.flow and slow else ("blend" if c.blend and slow else False))
            if img is not None and grade:                     # (Phase 55: the clip's colour)
                img = self._grade(c, img, grade)
        if img is None or img.isNull():
            return
        self._place(painter, L, img, k, ox, oy, dw, dh)

    def _place(self, painter: QPainter, L, img: QImage, k: float, ox: float, oy: float, dw: float, dh: float):
        """The clip's picture where it goes: turned, cropped, see-through as it is set."""
        l, tp, r, b = L.crop
        painter.save()
        painter.translate(ox + L.cx * k, oy + L.cy * k)
        if abs(L.rot) > 1e-6:
            painter.rotate(L.rot)
            painter.setRenderHint(QPainter.Antialiasing, True)
        if L.opacity < 0.999:
            painter.setOpacity(painter.opacity() * L.opacity)
        sw, sh = img.width(), img.height()
        target = QRectF(-dw / 2 + l * dw, -dh / 2 + tp * dh, dw * (1 - l - r), dh * (1 - tp - b))
        source = QRectF(l * sw, tp * sh, sw * (1 - l - r), sh * (1 - tp - b))
        painter.drawImage(target, img, source)
        painter.restore()

    @staticmethod
    def _cant_read(painter: QPainter, L, k: float, ox: float, oy: float, dw: float, dh: float):
        """(Phase 137) In place of a file that crashes every decoder."""
        painter.save()
        painter.translate(ox + L.cx * k, oy + L.cy * k)
        box = QRectF(-dw / 2, -dh / 2, dw, dh)
        painter.fillRect(box, QColor(52, 24, 26))
        f = painter.font()
        f.setPixelSize(max(9, int(dh / 16)))
        painter.setFont(f)
        painter.setPen(QColor(255, 210, 210))
        painter.drawText(box.adjusted(8, 8, -8, -8), int(Qt.AlignCenter) | int(Qt.TextWordWrap),
                         f"Can't be read\n{L.media.label}")
        painter.restore()


def release(under: str = "") -> int:
    """Every compositor of this process lets go of the files in this folder / this file (Phase 137) – and the ones in the
    video helpers too. Call it before deleting or moving them."""
    n = sum(c.let_go(under) for c in list(_comps))
    for h in list(RELEASERS):
        try:
            n += int(h.let_go(under) or 0)
        except Exception as e:  # noqa: BLE001  (a helper that doesn't answer: its files go with it)
            log.debug("release: %s", e)
    return n


RELEASERS: "weakref.WeakSet" = weakref.WeakSet()       # (udp/vhelper.py: the running helpers)


# ------------------------------------------------------------------ transitions (Phase 54)
def _eased(prog: float, spec: dict) -> float:
    u = max(0.0, min(1.0, prog))
    return u * u * (3 - 2 * u) if spec.get("ease", "smooth") == "smooth" else u


def blend(p: QPainter, a: QImage, b: QImage, prog: float, spec: dict, r: QRectF) -> None:
    """Paint the track's two pictures – a (going) and b (coming) – mixed by the transition at progress 0–1, inside
    the frame r. Both pictures may be transparent where nothing is (the tracks below show through)."""
    e = _eased(prog, spec)
    kind = spec.get("type", "dissolve")
    d = spec.get("dir", "left")
    soft = max(0.0, min(1.0, float(spec.get("soft", 0.1))))
    w, h = a.width(), a.height()
    if kind in ("dissolve", "zoom"):
        t = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
        t.fill(Qt.transparent)
        tp = QPainter(t)
        tp.setRenderHint(QPainter.SmoothPixmapTransform, True)
        for img, op, sc in ((a, 1 - e, 1 + 0.5 * e), (b, e, 1 + 0.5 * (1 - e))):
            tp.save()
            tp.setOpacity(op)
            if kind == "zoom":
                tp.translate(r.center())
                tp.scale(sc, sc)
                tp.translate(-r.center())
            tp.drawImage(0, 0, img)
            tp.restore()
            tp.setCompositionMode(QPainter.CompositionMode_Plus)     # (a·(1−e) + b·e, exactly)
        tp.end()
        p.drawImage(0, 0, t)
        return
    if kind in ("dip_black", "dip_white"):
        col = QColor(0, 0, 0) if kind == "dip_black" else QColor(255, 255, 255)
        first = e < 0.5
        p.drawImage(0, 0, a if first else b)
        col.setAlphaF(min(1.0, 2 * e if first else 2 - 2 * e))
        p.fillRect(r, col)
        return
    if kind in ("push", "cover"):
        vec = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}[d]
        dx, dy = vec[0] * r.width(), vec[1] * r.height()
        p.save()
        if kind == "push":
            p.drawImage(QPointF(dx * e, dy * e), a)
        else:
            p.drawImage(0, 0, a)
        p.drawImage(QPointF(-dx * (1 - e), -dy * (1 - e)), b)
        p.restore()
        return
    p.drawImage(0, 0, a)
    if e <= 0.0:
        return
    if kind == "clock":
        path = QPainterPath()
        c = r.center()
        rad = math.hypot(r.width(), r.height())
        path.moveTo(c)
        path.arcTo(QRectF(c.x() - rad, c.y() - rad, 2 * rad, 2 * rad), 90, -360 * e)
        path.closeSubpath()
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setClipPath(path, Qt.IntersectClip)
        p.drawImage(0, 0, b)
        p.restore()
        return
    if kind == "blinds":
        n = 8
        path = QPainterPath()
        horiz = d in ("left", "right")
        span = r.width() / n if horiz else r.height() / n
        for i in range(n):
            if horiz:
                x0 = r.left() + i * span + (span * (1 - e) if d == "left" else 0)
                path.addRect(QRectF(x0, r.top(), span * e, r.height()))
            else:
                y0 = r.top() + i * span + (span * (1 - e) if d == "up" else 0)
                path.addRect(QRectF(r.left(), y0, r.width(), span * e))
        p.save()
        p.setClipPath(path, Qt.IntersectClip)
        p.drawImage(0, 0, b)
        p.restore()
        return
    # wipe / iris: b through a soft-edged mask
    m = QImage(b)
    mp = QPainter(m)
    mp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    clear, solid = QColor(0, 0, 0, 0), QColor(0, 0, 0, 255)
    if kind == "iris":
        rad = math.hypot(r.width(), r.height()) / 2
        sp = max(1.0, soft * rad * 0.5)
        radius = e * (rad + sp)
        if radius < 0.5:
            mp.end()
            return
        grad = QRadialGradient(r.center(), radius)
        grad.setColorAt(max(0.0, (radius - sp) / radius), solid)
        grad.setColorAt(1.0, clear)
    else:
        horiz = d in ("left", "right")
        length = r.width() if horiz else r.height()
        sp = max(1.0, soft * length * 0.5)
        edge = e * (length + sp)
        if d == "left":                                       # (comes in from the right edge)
            x = r.right() - edge
            grad = QLinearGradient(QPointF(x, 0), QPointF(x + sp, 0))
        elif d == "right":
            x = r.left() + edge
            grad = QLinearGradient(QPointF(x, 0), QPointF(x - sp, 0))
        elif d == "up":
            y = r.bottom() - edge
            grad = QLinearGradient(QPointF(0, y), QPointF(0, y + sp))
        else:
            y = r.top() + edge
            grad = QLinearGradient(QPointF(0, y), QPointF(0, y - sp))
        grad.setColorAt(0.0, clear)
        grad.setColorAt(1.0, solid)
    mp.fillRect(QRectF(0, 0, m.width(), m.height()), QBrush(grad))
    mp.end()
    p.drawImage(0, 0, m)


def _size(drawn: float, limit: float, best: bool) -> int:
    v = min(abs(drawn), float(limit))
    if best:
        return max(2, int(math.ceil(v - 1e-6)))
    return max(8, int(math.ceil(v / 8.0)) * 8)          # (monitor: steps of 8 px, so a drag doesn't re-scale)


# ------------------------------------------------------------------ the monitor's painter thread
class RenderThread(threading.Thread):
    """Paints in the background: the newest request wins (while playing, the picture keeps up with the time and
    frames that would be late are simply not painted). done(image, request) is called on this thread.
    Phase 137: `rough` requests (the playhead being dragged) show the keyframe before at once and then the exact picture;
    looking for an exact picture stops when a newer one is wanted. `let_go` closes the files between two pictures."""
    PREVIEW = True                                         # (Phase 132: False – never proxies, for Quick edit)

    def __init__(self, done):
        super().__init__(daemon=True, name="udp-compositor")
        self.done = done
        self.cond = threading.Condition()
        self.req = None
        self.alive = True
        self.busy = False
        self.emptied = False                               # (let go of everything: the timeline is empty)
        self.comp: Compositor | None = None
        _threads.add(self)

    def request(self, project, t: float, width: int, height: int, tag=None, rough: bool = False):
        with self.cond:
            self.req = (project, float(t), int(width), int(height), tag, rough)
            self.cond.notify()

    def render(self, comp, req):
        return comp.render(*req[:4])

    def newer(self) -> bool:
        return self.req is not None or not self.alive

    def let_go(self, under: str = "") -> int:
        if self.comp is None:
            return 0
        if not under:
            # (a picture on its way is still painted after this and opens its files again: they go at the next rest)
            self.emptied = True
            n = len(self.comp.sources)
            self.comp.quiet()
            return n
        return self.comp.let_go(under)

    def stop(self):
        with self.cond:
            self.alive = False
            self.cond.notify()

    def idle(self) -> bool:
        with self.cond:
            return self.req is None and not self.busy

    def run(self):
        comp = self.comp = Compositor(preview=self.PREVIEW)
        rested = True
        try:
            while True:
                with self.cond:
                    if self.req is None and self.alive:
                        self.cond.wait(None if rested else REST)
                    if not self.alive:
                        return
                    if self.req is None:
                        rest, rested = not rested, True
                    else:
                        rest = rested = False
                if rest:
                    if self.emptied:
                        self.emptied = False
                        comp.quiet()
                    else:
                        comp.rest()
                if rested:
                    continue
                with self.cond:
                    req, self.req = self.req, None
                    self.busy = True
                img = None
                try:
                    try:
                        if req[5]:                           # (dragging: something at once, then the exact picture)
                            comp.rough = True
                            img = self.render(comp, req)
                            comp.rough = False
                            if comp.was_rough:
                                self.done(img, req[:5] + ("rough",))
                                img = None
                                if self.newer():
                                    raise Superseded()
                                comp.give_up = self.newer
                                img = self.render(comp, req)
                        else:
                            img = self.render(comp, req)
                    except Superseded:
                        with self.cond:                      # (left because its files had to be closed: once more)
                            if self.req is None and self.alive:
                                self.req = req
                        continue
                    except Exception as e:  # noqa: BLE001
                        log.warning("compositor: %s", e)
                        img = None
                    finally:
                        comp.rough, comp.give_up = False, None
                    self.done(img, req)
                finally:
                    with self.cond:
                        self.busy = False
        finally:
            comp.close()


@atexit.register
def _stop_all():
    """At exit: every painter thread stops and closes its files before Python tears down (a painter still holding
    decoders while the interpreter and Qt go away can crash the exit)."""
    for t in list(_threads):
        t.stop()
    for t in list(_threads):
        if t.is_alive():
            t.join(2.0)
    for c in list(_comps):                               # (and any compositor left open – its decoders go now)
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ export
def render_to(cmd: list[str], p: ve.Project, a: float, total: float, width: int, height: int, fps: float,
              stop: threading.Event, progress) -> None:
    """Run the export command (vedit.export_plan(piped=True)) and feed it the timeline's pictures from a to
    a + total, frame by frame."""
    from . import vhelper
    if vhelper.enabled():                                    # (Phase 137: a decoder's crash doesn't reach Rangvo)
        return vhelper.run_job("render_to", {"cmd": cmd, "p": p, "a": a, "total": total, "width": width,
                                             "height": height, "fps": fps}, stop, progress)
    n = max(1, int(round(total * fps)))
    err = tempfile.TemporaryFile()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err,
                            creationflags=NO_WINDOW)
    comp = Compositor()
    over, ran_away = threading.Event(), []

    def watch():
        """(Phase 137) Writing to FFmpeg waits as long as it doesn't read: Stop ends it here, and so does an FFmpeg that
        only writes warnings any more (thousands a second – it would never end, and fill the disk)."""
        while not over.wait(0.25):
            try:
                loud = os.fstat(err.fileno()).st_size > 16 * 2 ** 20
            except (OSError, ValueError):
                return
            if stop.is_set() or loud:
                ran_away.append(loud)
                proc.kill()
                return
    threading.Thread(target=watch, daemon=True).start()
    try:
        for c in p.clips:                                    # (Phase 137: never a film with a "can't be read" card in it)
            if p.media_of(c).path in UNREADABLE and p.track(c.track).kind == "video" and c.end > a and \
                    c.start < a + total:
                raise RuntimeError(f"{p.media_of(c).label} can't be read (the decoder fails on it)")
        last = -1.0
        for i in range(n):
            if stop.is_set():
                raise InterruptedError("Stopped")
            img = comp.render(p, a + i / fps, width, height, best=True)
            try:
                proc.stdin.write(img.constBits())
            except (BrokenPipeError, OSError):
                break                                       # (FFmpeg stopped – its message is read below)
            f = (i + 1) / n
            if f - last >= 0.005:
                progress(f)
                last = f
        try:
            proc.stdin.close()
        except OSError:
            pass
        proc.wait()
        if stop.is_set():
            raise InterruptedError("Stopped")
        if proc.returncode != 0:
            err.seek(max(0, os.fstat(err.fileno()).st_size - 20000))
            msg = err.read().decode("utf-8", "replace").strip().splitlines()[-6:]
            raise RuntimeError(("FFmpeg ran away: " if any(ran_away) else "FFmpeg failed: ") + ("\n".join(msg)[-500:] or f"exit code {proc.returncode}"))
    finally:
        over.set()
        comp.close()
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        err.close()
