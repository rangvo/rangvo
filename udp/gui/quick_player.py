"""Phase 130 – Quick edit's player: the original and the result playing together at full speed, with the sound.

Before, every picture of the preview opened the video file again (about 2.6 pictures a second at 1080p, no sound).
Now the files stay open and are read in order, and the Editor's own Monitor gives the clock and the sound:

- `Scene` – what is shown: the timeline (an added video as it is, or what Make my video built) and, for a result, which
  moment of which original belongs to each moment of it (cuts, enhanced and steadied copies are followed back).
- `PairPainter` – paints both pictures of ONE moment side by side in time, each by its own thread and compositor; the
  newest moment asked for wins, so a slow PC shows fewer pictures and never falls behind the sound.
- `QuickPlayer` – the Editor's Monitor without its screen: mpv plays the timeline's sound and keeps the time (no mpv, or
  no sound device: a silent clock), and the pictures go to Quick edit's before / after view.

Phase 132: the painting and the sound run in the video helper (udp/vhelper.py), as the Editor's do since Phase 137 – a
video that crashes a decoder ends the helper, not Rangvo; it starts again at the same moment.

Playing is painted with the quick scaling, a paused picture with the export's – what is shown is what is saved."""
from __future__ import annotations

import logging
import os
import threading
import time

from PySide6.QtCore import QTimer, Signal

from .. import mpv_setup, vcomp, vhelper
from .. import vedit as ve
from ..mpv_setup import sound_device
from .bridge import run_in_thread, ui
from .video_editor import Monitor, cache_dir

log = logging.getLogger(__name__)
MAX_WIDTH = 1280                 # a preview picture is never painted wider than this
STUCK = 3.0                      # seconds the sound's clock may stand still while playing (then: the silent clock)
RETIRE_MS = 20000                # no video for this long: the helper process ends
SOUND_DAYS = 30                  # cleaned sounds made for the preview are kept this long


NO_DEVICE = "No speakers connected – no sound"


def _whole(m: ve.Media) -> ve.Project:
    """A timeline that holds one video as it is, in its own size and frame rate (`width` / `height` are as shown –
    a phone's upright video is upright)."""
    q = ve.Project.new()
    q.width, q.height = (m.width or 1280), (m.height or 720)
    q.fps = round(m.fps, 3) if 5 <= m.fps <= 120 else 30.0
    q.profile_set = True
    q.media[m.id] = m
    q.place(m.id, q.tracks_of("video")[-1].id, 0.0)
    return q


class Scene:
    """What the preview plays: `project` is painted and heard; for a result (`compare`) the original is painted too."""

    def __init__(self, project: ve.Project, compare: bool):
        self.project = project
        self.compare = compare
        self._orig: dict = {}

    @classmethod
    def of_file(cls, m: ve.Media) -> Scene:
        return cls(_whole(m), False)

    @classmethod
    def of_result(cls, p: ve.Project) -> Scene:
        s = cls(p.copy(), True)
        q = s.project
        for c in q.clips:
            m = q.media_of(c)
            if q.track(c.track).kind == "video" and not m.generated:
                o = s._original(c, m)
                if o.id not in s._orig:
                    s._orig[o.id] = _whole(o)
        return s

    def _original(self, c: ve.Clip, m: ve.Media) -> ve.Media:
        """The added file behind a clip: before enhancing (Phase 108) and steadying – both are noted on the clip."""
        media = self.project.media
        return media.get(c.fixes.get("enhance_orig", "")) or media.get(c.fixes.get("orig", "")) or \
            next((o for o in media.values() if m.name.endswith("(steady)") and
                  o.label == m.name[:-len(" (steady)")]), m)

    def original_at(self, t: float) -> tuple[ve.Project, float] | None:
        """(the original's timeline, the moment in it) that the result shows at t – None in a gap."""
        p = self.project
        for c in p.clips:
            if not c.start - 1e-9 <= t < c.end - 1e-9 or p.track(c.track).kind != "video":
                continue
            m = p.media_of(c)
            if m.generated:                                  # (a caption or title: not a picture of a file)
                continue
            q = self._orig[self._original(c, m).id]
            return q, max(0.0, min(c.src(t), q.duration() - 0.5 / q.fps))
        return None

    def ratios(self, t: float) -> tuple[float, float]:
        """Width / height of (the original, the result) at t."""
        p = self.project
        r = p.width / max(1, p.height)
        o = self.original_at(t) if self.compare else None
        return (o[0].width / max(1, o[0].height) if o else r), r


class _Side(threading.Thread):
    """One of the two painters: its own compositor (the files stay open between pictures), one job at a time."""

    def __init__(self, done):
        super().__init__(daemon=True, name="udp-quick-painter")
        self.done = done
        self.cond = threading.Condition()
        self.job = None
        self.alive = True
        vcomp._threads.add(self)                             # (stopped before Python closes, like the Editor's)

    def give(self, job) -> None:
        with self.cond:
            self.job = job
            self.cond.notify()

    def stop(self) -> None:
        with self.cond:
            self.alive = False
            self.cond.notify()

    def run(self):
        comp = None
        scene = None
        try:
            while True:
                with self.cond:
                    while self.job is None and self.alive:
                        self.cond.wait()
                    if not self.alive:
                        return
                    (new, what), self.job = self.job, None
                img = None
                try:
                    if new is not scene and comp is not None:   # (another video, or none: let go of the files –
                        comp.close()                            #  Windows won't move or delete an open file)
                        comp = None
                    scene = new
                    if what is not None:
                        if comp is None:
                            comp = vcomp.Compositor()           # (never proxies: the true picture)
                        img = comp.render(*what)
                except Exception as e:  # noqa: BLE001  (one bad picture must not end the painter)
                    log.warning("quick preview: %s", e)
                self.done(img)
        finally:
            if comp is not None:
                comp.close()


class PairPainter:
    """The original and the result of the same moment, painted at the same time by two threads and handed over
    together. While one pair is painted only the newest request is kept. done(before, after, request) is called on a
    painter's thread."""

    def __init__(self, done):
        self.done = done
        self.lock = threading.Lock()
        self.next = None                                     # the newest request not started yet
        self.now = None                                      # the request being painted
        self.left = 0
        self.imgs: dict = {}
        self.sides = {k: _Side(lambda img, k=k: self._one_done(k, img)) for k in ("before", "after")}
        for s in self.sides.values():
            s.start()

    def request(self, scene: Scene | None, t: float, sizes, best: bool) -> None:
        """sizes: ((w, h) of the original, (w, h) of the result). scene None: only let go of the files."""
        with self.lock:
            self.next = (scene, t, sizes, best)
            if self.now is None:
                self._start()

    def _start(self) -> None:                                # (the lock is held)
        self.now, self.next = self.next, None
        if self.now is None:
            return
        scene, t, (sb, sa), best = self.now
        before = after = None
        if scene is not None and scene.compare:
            after = (scene.project, t, sa[0], sa[1], best)
            o = scene.original_at(t)
            before = (o[0], o[1], sb[0], sb[1], best) if o else None
        elif scene is not None:
            before = (scene.project, t, sb[0], sb[1], best)
        self._hand_out(scene, before, after, best)

    def _hand_out(self, scene, before, after, _best: bool) -> None:
        self.left, self.imgs = 2, {}
        self.sides["before"].give((scene, before))
        self.sides["after"].give((scene, after))

    def _one_done(self, which: str, img) -> None:
        with self.lock:
            self.imgs[which] = img
            self.left -= 1
            if self.left:
                return
            req, imgs = self.now, self.imgs
            self._start()
        self.done(imgs["before"], imgs["after"], req)

    def idle(self) -> bool:
        with self.lock:
            return self.now is None and self.next is None

    def stop(self) -> None:
        with self.lock:
            self.next = None
        for s in self.sides.values():
            s.stop()


class _HelperSide:
    """One of the two painters in the video helper: a lane of its own there (its files stay open between pictures)."""

    def __init__(self, helper: vhelper.Helper, lane: int, done):
        self.helper = helper
        self.wanted = 0                                      # (an answer to an older request is dropped)
        self.done = done
        self.painter = helper.painter(lane, self._painted)
        self.pr = None

    def give(self, what, best: bool) -> None:
        self.wanted += 1
        self.painter.request(*what[:4], tag=self.wanted, look="best" if best else "true")
        self.pr = self.helper.pr or self.pr

    def _painted(self, img, req) -> None:
        if req[4] == self.wanted:
            self.done(img)

    def stop(self) -> None:
        self.wanted += 1
        self.painter.stop()

    def is_alive(self) -> bool:
        return self.pr is not None and not self.pr.gone

    def join(self, timeout: float) -> None:
        end = time.monotonic() + timeout
        while self.is_alive() and time.monotonic() < end:
            time.sleep(0.01)


class HelperPair(PairPainter):
    """PairPainter with both sides in the video helper (Phase 132)."""

    def __init__(self, helper: vhelper.Helper, done):
        self.done = done
        self.helper = helper
        self.lock = threading.Lock()
        self.next = self.now = None
        self.left = 0
        self.imgs: dict = {}
        self.sides = {k: _HelperSide(helper, i, lambda img, k=k: self._one_done(k, img))
                      for i, k in enumerate(("before", "after"))}

    def request(self, scene: Scene | None, t: float, sizes, best: bool) -> None:
        if scene is None:                                    # (nothing to show: the files are let go)
            self.lost()
            threading.Thread(target=self.helper.let_go, daemon=True).start()
            return
        super().request(scene, t, sizes, best)

    def _hand_out(self, scene, before, after, best: bool) -> None:
        jobs = [(k, w) for k, w in (("before", before), ("after", after)) if w is not None]
        self.left, self.imgs = len(jobs), {"before": None, "after": None}
        for k, what in jobs:
            self.sides[k].give(what, best)

    def lost(self) -> None:
        """The helper is gone, or nothing is wanted any more: no answer comes to what was asked."""
        with self.lock:
            self.now = self.next = None
            self.left = 0
            for s in self.sides.values():
                s.wanted += 1


def _sound_dir() -> str:
    """<data>/video_editor/quick – the preview's cut lists and cleaned sounds (its own: the Editor writes files of the
    same names in "preview"); sounds older than SOUND_DAYS are removed (made again when needed)."""
    d = os.path.join(cache_dir(), "quick")
    os.makedirs(d, exist_ok=True)
    now = time.time()
    for f in os.listdir(d):
        full = os.path.join(d, f)
        try:
            if f.startswith(("fx_", "speed_")) and now - os.path.getmtime(full) > SOUND_DAYS * 86400:
                os.remove(full)
        except OSError:
            pass
    return d


class QuickPlayer(Monitor):
    """See the module's note. Never shown itself: its pictures go out with `shown`."""
    shown = Signal(object, object)          # (the original's picture, the result's or None)
    playing_changed = Signal(bool)
    said = Signal(str)                      # something the user should know ("" takes it back)

    def __init__(self, sizes, parent=None):
        super().__init__(parent)
        self.hide()
        self.comp = True                    # (always the compositor's pictures – mpv only for the sound)
        self.sizes = sizes                  # fn(ratio of the original, ratio of the result or None) -> two sizes
        self.scene: Scene | None = None
        self.scrubbing = False
        self._pair: PairPainter | None = None
        self._last_key = None
        self._sound_token = 0
        self._preparing = False
        self._waiting = False               # Play pressed, the picture there still being painted
        self._no_device = False             # the last try found no speakers: looked for again at the next Play
        self._engine_lock = threading.Lock()
        self._gone = False
        self._was_playing = False
        self.told.connect(self._say_for_a_while)
        self._retire = QTimer(self, singleShot=True, interval=RETIRE_MS)
        self._retire.timeout.connect(self._close_helper)

    # ---- the helper process (Phase 132)
    def _helper_back(self, info: dict) -> None:
        """It had ended by itself: what was asked of it isn't answered any more; then as in the Editor."""
        if self._pair is not None and isinstance(self._pair, HelperPair):
            self._pair.lost()
        self._last_key = None
        if self.scene is None:
            return
        if self._waiting:                                    # (Play was pressed and waited for this picture)
            self._waiting, self._want_play = False, True
        super()._helper_back(info)
        self._tell()

    def _say_for_a_while(self, text: str) -> None:
        self.said.emit(text)
        token = self._sound_token
        QTimer.singleShot(6000, lambda: self.said.emit("") if token == self._sound_token and not self._gone else None)

    def _close_helper(self) -> None:
        """No video in Quick edit for a while: its process ends (made again when one is added)."""
        if self.scene is not None or self.helper is None:
            return
        old, self.p = self.p, None
        mpv_setup.stop(old)
        if self._pair is not None:
            self._pair.stop()
            self._pair = None
        h, self.helper = self.helper, None
        h.close()

    # ---- what is shown
    def open(self, scene: Scene, t: float) -> None:
        """Show this at t, paused; its sound is made ready in the background."""
        self._halt()
        self._gone = self._shut = False
        self._retire.stop()
        if vhelper.enabled():
            self._help()                                     # (made here: the sound's thread uses it too)
        self.scene = scene
        self.project = scene.project
        self._prev = None
        self._ready = False
        self._want_pos = max(0.0, min(t, self.duration()))
        self._want_play = False
        self.said.emit("")
        self.request(self._want_pos, force=True)
        self._prepare_sound()

    def close_scene(self) -> None:
        """Nothing to show: the files are let go."""
        self._halt()
        self.scene = self.project = None
        self._prev = None
        self._ready = False
        self._want_pos, self._want_play = 0.0, False
        if self._pair is not None:
            self._pair.request(None, 0.0, ((2, 2), (2, 2)), False)
        self._retire.start()

    def _halt(self) -> None:
        """Stop playing and forget the sound being made."""
        self._sound_token += 1
        self._token += 1                                     # (the Monitor's own: cut lists still being opened)
        self._preparing = self._waiting = False
        self._clock = None
        self._tick.stop()
        if mpv_setup.alive(self.p):
            try:
                self.p.pause = True
                self.p.command("stop")
            except Exception:  # noqa: BLE001
                pass
        self._tell()

    # ---- the pictures
    def _moment(self, t: float) -> float:
        """The start of the frame shown at t (the last frame at the very end – never the black after it)."""
        p = self.project
        n = max(1, round(p.duration() * p.fps))
        return max(0, min(n - 1, int(t * p.fps + 1e-6))) / p.fps

    def request(self, t: float, force: bool = False):
        if self.scene is None:
            return
        t = self._moment(t)
        best = not (self.scrubbing or self.playing())
        if not force and (t, best) == self._last_key:        # (the same frame again: nothing to paint)
            return
        self._last_key = (t, best)
        self._last_req = t
        if self._pair is None:
            self._pair = HelperPair(self._help(), self._pair_done) if vhelper.enabled() else \
                PairPainter(self._pair_done)
        rb, ra = self.scene.ratios(t)
        self._pair.request(self.scene, t, self.sizes(rb, ra if self.scene.compare else None), best)

    def _pair_done(self, before, after, req):
        """(a painter's thread)"""
        if req[0] is not None:
            ui(lambda: self._show_pair(before, after, req))

    def _show_pair(self, before, after, req):
        if req[0] is not self.scene:                         # (a late picture of the video before)
            return
        self.frame_t = req[1]
        self.rendered += 1
        self.shown.emit(before, after)
        if self._waiting and self._pair.idle():
            self._start()

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """(tests)"""
        end = time.time() + timeout
        while time.time() < end:
            if self._pair is None or self._pair.idle():
                return True
            time.sleep(0.01)
        return False

    # ---- the sound
    def _prepare_sound(self) -> None:
        """The player engine and the cut lists, off the window's thread; Play pressed meanwhile starts when ready."""
        self._sound_token += 1
        token = self._sound_token
        self._preparing = True
        p = self.project

        def job():
            with self._engine_lock:                          # (one at a time: they write the same cut lists)
                if token != self._sound_token:
                    return None
                if not sound_device():
                    return None
                self._engine()
                return ve.build_preview(p, _sound_dir(), picture=False)

        def done(prev):
            if self._gone:                                   # (closed while the engine was starting)
                Monitor.shutdown(self)
                return
            if token != self._sound_token:
                return
            self._sound_ready(prev)

        def failed(msg):
            if token == self._sound_token and not self._gone:
                log.warning("quick preview sound: %s", msg)
                self._go_silent("No sound for this video")
        run_in_thread(job, done, failed)

    def _sound_ready(self, prev: ve.Preview | None) -> None:
        t, play = self.pos(), self.playing()
        self._preparing = False
        self._clock = None
        self._moved, self._even = (time.monotonic(), -1.0), None
        p = self.project
        self._no_device = not sound_device()
        if self._no_device:                                  # (mpv would wait 6 s for a device that isn't there)
            self._go_silent(NO_DEVICE, play, t)
            return
        if self.p is None:
            self._go_silent("No sound – open the Player once", play, t)
            return
        self.error = ""
        self.show_preview(prev, t, not play, (p.width, p.height, p.fps))
        if self.error:                                       # (the lists couldn't be opened: never a frozen picture)
            log.warning("quick preview sound: %s", self.error)
            self._go_silent("No sound for this video", play, t)
            return
        if play:
            self._tick.start()
        if prev is not None and prev.pending:
            self._make_sounds(list(prev.pending))
        else:
            self.said.emit("")

    def _go_silent(self, why: str, play: bool | None = None, t: float | None = None) -> None:
        """No sound here: the picture plays on by itself, and it is said."""
        play = self.playing() if play is None else play
        t = self.pos() if t is None else t
        self._preparing = False
        old, self.p = self.p, None
        mpv_setup.stop(old)
        self._ready, self._prev = True, None
        self._want_pos, self._want_play = t, play
        if self.project is not None and any(self.project.track(c.track).kind == "audio" for c in self.project.clips):
            self.said.emit(why)
        if play:
            Monitor.play(self, True)

    def _make_sounds(self, todo: list) -> None:
        """The cleaned voice (each clip's effects) is made once in the background; until then the clip is heard as it
        was filmed, and this is said."""
        token = self._sound_token
        self.said.emit("Cleaning the voice…")

        def job():
            for args in todo:
                if token != self._sound_token:
                    return False
                ve.audio_proxy(*args)
            return True

        def done(ok):
            if ok and token == self._sound_token and not self._gone:
                self.said.emit("")
                self._sought = (0.0, 0.0)
                keep, pos = self.playing(), self.pos()
                self._want_pos, self._want_play = pos, keep
                self._reload_sound()

        def failed(msg):
            log.warning("quick preview effects: %s", msg)
            if token == self._sound_token:
                self.said.emit("Voice cleaning failed – original sound")
        run_in_thread(job, done, failed)

    def _reload_sound(self) -> None:
        """The cut lists again (a cleaned sound was made) – what plays goes on until they are ready."""
        token = self._sound_token
        p = self.project

        def job():
            with self._engine_lock:
                return ve.build_preview(p, _sound_dir(), picture=False) if token == self._sound_token else None

        def done(prev):
            if prev is None or token != self._sound_token or self._gone or self.p is None:
                return
            play, t = self.playing(), self.pos()
            self._moved, self._even = (time.monotonic(), -1.0), None
            self.show_preview(prev, t, not play, (p.width, p.height, p.fps))
        run_in_thread(job, done, lambda m: log.warning("quick preview sound: %s", m))

    # ---- playing
    def playing(self) -> bool:
        return self._want_play if self._preparing else (self._waiting or super().playing())

    def pos(self) -> float:
        """Where it is now – the Monitor's even clock (Phase 137: it was made here, for Phase 130)."""
        return self._want_pos if self._waiting else super().pos()

    def play(self, on: bool):
        if self.scene is None:
            return
        if on and not self._preparing and self._no_device == sound_device():      # (plugged in or out since)
            self._want_pos = self.pos()
            self._prepare_sound()
        if self._preparing:
            if on and self._want_pos >= self.duration() - 0.05:
                self._want_pos = 0.0
            self._want_play = on
            token = self._sound_token
            if on:
                QTimer.singleShot(600, lambda: self.said.emit("Getting the sound ready…")
                                  if self._preparing and token == self._sound_token and self._want_play else None)
        elif on and not self._waiting and self._pair is not None and not self._pair.idle():
            self._want_pos = self.pos()                      # (after a jump back the first picture can take 0.3 s:
            self._waiting = True                             #  sound and picture start together, not the sound first)
            self._want_play = True                           # (lists still being opened start it too)
            QTimer.singleShot(1500, self._start)
        elif on:
            self._waiting = True
            self._start()
        else:
            self._waiting = False
            super().play(False)
            self.request(self.pos())                         # (the paused picture: painted once more, at its best)
        self._tell()

    def _start(self) -> None:
        if not self._waiting or self.scene is None:
            return
        self._waiting = False
        self._moved, self._even = (time.monotonic(), -1.0), None
        super().play(True)
        self._tell()

    def seek(self, t: float):
        if self.scene is None:
            return
        super().seek(t)

    def _tell(self) -> None:
        on = self.playing()
        if on != self._was_playing:
            self._was_playing = on
            self.playing_changed.emit(on)

    def _on_tick(self):
        super()._on_tick()
        if self.scene is None:
            return
        t = self.pos()
        self.position.emit(t)
        why = getattr(self.p, "error", "") if isinstance(self.p, vhelper.Mpv) else ""
        if why.startswith(("new", "call loadfile")):         # (the helper's player couldn't be made, or can't open it)
            log.warning("quick preview sound: %s", why)
            self._go_silent("No sound for this video", True, t)
        elif self.playing() and self._ready and self.p is not None and self._clock is None:
            if time.monotonic() - self._moved[0] > STUCK:    # (no sound device: mpv's clock never starts)
                self._go_silent("No sound device", True, t)
        self._tell()

    def shutdown(self):
        self._gone = True
        self._sound_token += 1
        self._preparing = False
        self._clock = None
        self.scene = None
        self._retire.stop()
        if self._pair is not None:
            self._pair.stop()
            self._pair = None
        super().shutdown()
