"""The video helper (Phase 137): the Editor's picture and sound, renders, exports and everything else that decodes video
run in a process of their own – FFmpeg's decoders and mpv are other people's native code, and a crash in them used to end
the whole of Rangvo. Now it ends the helper; Rangvo stays open, starts it again at the same moment and writes a note.

This file is Rangvo's side (udp/vhelper_child.py is the helper's):

* `Helper` – one running helper: its messages, its watch (no answer for 3 s, or a picture that takes 20 s: it is ended),
  the start again, and what is done about a clip that crashes it again and again: decoded with one thread after the second
  time, shown as "can't be read" when that crashes at the same place too. Never a loop: after MAX_IN_MINUTE starts within a
  minute it waits until the user presses Play or moves the playhead.
* `Painter` – stands in for vcomp.RenderThread (request / idle / stop): pictures come back through shared memory.
* `Mpv` – stands in for an mpv player: set, seek, loadfile … are sent without waiting; what it says (where it is, paused,
  its tracks, the level) comes back by itself about 50 times a second, so nothing asks and waits on the window's thread.
* `run_job` / `stream` – one piece of work (a render, an export's pictures, frames to analyse) in a helper process.

The helper is this same program started with `--video-helper` (as `--pdf-job` is): no script, no hidden command. It talks
over its own standard input and output, and it ends when Rangvo ends."""
from __future__ import annotations

import atexit
import itertools
import logging
import os
import pickle
import struct
import subprocess
import sys
import threading
import time
import weakref
from collections import OrderedDict, deque

log = logging.getLogger(__name__)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
BELOW_NORMAL = 0x00004000 if os.name == "nt" else 0
NO_ANSWER = 3.0                          # seconds without an answer: the helper is stuck
SLOW_PICTURE = 20.0                      # seconds one picture may take (a big file on a slow disk)
NO_WORD = 10.0                           # s without a word from a job's process ("alive" comes twice a second)
START_TIME = 45.0                        # seconds it may need to start (a USB disk, a virus scanner)
MAX_IN_MINUTE = 6                        # starts within a minute; then it waits for the user
SAME_PLACE = 2.0                         # seconds: a crash this near the last one is "the same moment"
SLOTS = 3                                # pictures in the shared memory at a time
HEAD = 64                                # bytes before each picture: its number, written before and after it
CRUMB = 2048                             # bytes per lane: what it is decoding just now
LANES = 4
IN_HELPER = False                        # (set by the child: there everything runs directly)
KEEP_PROJECTS = 12                       # timelines the helper remembers: the ones painted last (both sides count alike)
JOB_IDLE = 25.0                          # seconds a finished job's process waits for the next one

TROUBLE: dict = {}                       # file -> [crashes, last place (s), …] – this run of Rangvo
SAFE: set = set()                        # files decoded with one thread (they crashed the helper twice)
UNREADABLE: set = set()                  # files that crash it even so


def enabled() -> bool:
    return not IN_HELPER and os.environ.get("UDP_NO_VIDEO_HELPER") != "1"


class HelperError(RuntimeError):
    pass


# ------------------------------------------------------------------ messages (a length, then a pickle – our own process)
def pack(msg) -> bytes:
    b = pickle.dumps(msg, protocol=pickle.HIGHEST_PROTOCOL)
    return struct.pack("<I", len(b)) + b


def read_msg(stream):
    """The next message, or None at the end."""
    head = _read(stream, 4)
    if head is None:
        return None
    body = _read(stream, struct.unpack("<I", head)[0])
    return None if body is None else pickle.loads(body)


def _read(stream, n: int):
    out = bytearray()
    while len(out) < n:
        b = stream.read(n - len(out))
        if not b:
            return None
        out += b
    return bytes(out)


def command(mode: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--video-helper", mode]
    return [sys.executable, "-m", "udp.vhelper_child", mode]


def _faults_path(pid: int) -> str:
    from . import crash
    return str(crash.crash_dir() / f"faults-{pid}.txt")


def settings() -> dict:
    """What the helper has to know: folders, the graphics card, the troubled files, the app's letters."""
    from . import vcache, vtemplates
    font = ""
    try:
        from PySide6.QtGui import QGuiApplication
        if QGuiApplication.instance() is not None:
            font = QGuiApplication.font().toString()
    except Exception:  # noqa: BLE001
        pass
    return {"base": vcache.BASE, "tbase": getattr(vtemplates, "BASE", ""), "hw": vcache.HW, "safe": set(SAFE),
            "unreadable": set(UNREADABLE), "font": font, "level": logging.getLogger().getEffectiveLevel()}


class _Process:
    """A helper process and its two pipes. on_msg(message) is called on the reader's thread; on_end() once, when it is gone
    – whatever the reason."""

    def __init__(self, mode: str, on_msg, on_end, low: bool = False):
        self.mode, self.low = mode, low
        self.proc = self.tree = None
        self.pid = 0
        self.why = ""
        self.on_msg, self.on_end = on_msg, on_end
        self.cond = threading.Condition()
        self.out: deque = deque()
        self.paints: OrderedDict = OrderedDict()             # lane -> the newest picture wanted (older ones are dropped)
        self.sent: OrderedDict = OrderedDict()               # number -> weak reference: what the helper still has
        self.sent_ids: dict = {}                             # id -> number
        self.number = itertools.count(1)
        self.closing = self.killed = self.gone = False
        threading.Thread(target=self._write, daemon=True, name="udp-vhelper-write").start()

    def _start(self) -> None:
        """(the writer's thread: starting a program can take Windows 0.1 s and more – never on the window's thread)"""
        from .pdf_jobs import _KillTree
        from .tools import app_root, popen
        mode, low = self.mode, self.low
        env = dict(os.environ)
        root = str(app_root())
        env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONUTF8"] = "1"
        env["UDP_HELPER_FAULTS"] = os.path.dirname(_faults_path(0))
        proc = popen(command(mode), cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=NO_WINDOW | (BELOW_NORMAL if low else 0),
                          **({} if os.name == "nt" else {"start_new_session": True}))
        self.tree = _KillTree(proc)
        self.pid = proc.pid
        self.proc = proc
        threading.Thread(target=self._read, daemon=True, name="udp-vhelper-read").start()
        if self.killed:
            self.kill()

    def send(self, *msg) -> None:
        with self.cond:
            self.out.append(msg)
            self.cond.notify()

    def paint(self, lane: int, msg: tuple) -> None:
        with self.cond:
            self.paints[lane] = msg
            self.cond.notify()

    def _project(self, p) -> int:
        """The project's number in the helper – sent the first time it is painted (a painted project isn't changed
        afterwards: the screen hands over copies)."""
        n = self.sent_ids.get(id(p))
        if n in self.sent and self.sent[n]() is p:
            self.sent.move_to_end(n)
            return n
        n = next(self.number)
        self.proc.stdin.write(pack(("project", n, p)))
        self.sent[n], self.sent_ids[id(p)] = weakref.ref(p), n
        # Phase 132: the helper forgets the one not painted for longest, and so does this side – before, a timeline still in
        # use (one of many videos in Quick edit) could be gone there while it was thought to be known: a black picture
        if len(self.sent) > KEEP_PROJECTS:
            old, _ref = self.sent.popitem(last=False)
            self.sent_ids = {k: v for k, v in self.sent_ids.items() if v != old}
        return n

    def _write(self) -> None:
        try:
            self._start()
        except Exception as e:  # noqa: BLE001  (refused by Windows, no memory …)
            log.warning("the video helper can't be started: %s", e)
            self.why = f"couldn't be started: {e}"
            self.gone = True
            self.on_end()
            return
        f = self.proc.stdin
        try:
            while True:
                with self.cond:
                    while not self.out and not self.paints and not self.closing:
                        self.cond.wait()
                    if self.out:
                        msg, paint = self.out.popleft(), None
                    elif self.paints:
                        msg, paint = None, self.paints.popitem(last=False)
                    else:
                        break
                if msg is not None:
                    f.write(pack(msg))
                else:
                    lane, (rid, p, t, w, h, rough, look) = paint
                    f.write(pack(("paint", lane, rid, self._project(p), t, w, h, rough, look)))
                f.flush()
        except (OSError, ValueError):
            pass
        finally:
            try:
                f.close()                                    # (the end of its input: the helper leaves by itself)
            except OSError:
                pass

    def _read(self) -> None:
        try:
            while True:
                msg = read_msg(self.proc.stdout)
                if msg is None:
                    break
                try:
                    self.on_msg(msg)
                except Exception:  # noqa: BLE001
                    log.exception("video helper message")
        except Exception as e:  # noqa: BLE001  (a message cut off in the middle: it died while writing)
            log.debug("video helper: %s", e)
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.kill()
        self.gone = True
        with self.cond:
            self.closing = True
            self.cond.notify()
        self.tree.close()
        try:
            self.proc.stdout.close()
        except OSError:
            pass
        self.on_end()

    def alive(self) -> bool:
        return not self.gone and not self.killed and (self.proc is None or self.proc.poll() is None)

    def code(self):
        return self.proc.returncode if self.proc is not None else None

    def kill(self) -> None:
        self.killed = True
        if self.proc is None:                                # (still being started: ended as soon as it is there)
            return
        try:
            if os.name != "nt":                              # (with the FFmpeg it may have started)
                import signal
                os.killpg(self.pid, signal.SIGKILL)
            else:
                self.tree.kill(self.proc)
        except (OSError, ProcessLookupError):
            try:
                self.proc.kill()
            except OSError:
                pass

    def close(self, wait: float = 0.0) -> None:
        """Let it leave by itself (its input ends); ended by force when it doesn't within `wait` seconds (in the
        background when wait is 0)."""
        with self.cond:
            self.closing = True
            self.out.clear()
            self.paints.clear()
            self.cond.notify()

        def end():
            until = time.monotonic() + (wait or 3.0)
            while not self.gone and time.monotonic() < until:
                time.sleep(0.02)
            if not self.gone:
                self.kill()
        if wait:
            end()
        else:
            threading.Thread(target=end, daemon=True).start()

    def faults(self) -> str:
        """What Python's faulthandler wrote down as it crashed ("" when nothing)."""
        path = _faults_path(self.pid)
        text = ""
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read().strip()
        except OSError:
            pass
        try:
            os.remove(path)
        except OSError:
            pass
        return text


def _shm(size: int):
    from multiprocessing import shared_memory
    return shared_memory.SharedMemory(create=True, size=size, track=False)


def _drop_shm(m) -> None:
    if m is None:
        return
    for fn in (m.close, m.unlink):
        try:
            fn()
        except (OSError, BufferError, ValueError):
            pass


def read_crumb(buf, lane: int) -> tuple[str, float, float]:
    """(file, timeline moment, since when) a lane was decoding – ("", …) when it wasn't."""
    raw = bytes(buf[lane * CRUMB:(lane + 1) * CRUMB])
    n, since, t = struct.unpack_from("<Idd", raw, 0)
    if not 0 < n <= CRUMB - 24:
        return "", t, since
    return raw[24:24 + n].decode("utf-8", "replace"), t, since


def write_crumb(buf, lane: int, path: str, t: float) -> None:
    b = path.encode("utf-8", "replace")[:CRUMB - 24]
    at = lane * CRUMB
    struct.pack_into("<Idd", buf, at, 0, time.monotonic(), t)
    if b:
        buf[at + 24:at + 24 + len(b)] = b
        struct.pack_into("<I", buf, at, len(b))


def blame(path: str, t: float) -> str:
    """A file crashed (or hung) the helper while it was decoded: what to do from now on – "again" (as before), "safe" (one
    thread, no graphics card) or "unreadable" (it isn't decoded any more)."""
    n, last = TROUBLE.get(path, (0, None))
    same = last is not None and abs(t - last) <= SAME_PLACE
    TROUBLE[path] = (n + 1, t)
    if path in SAFE:
        if same or n + 1 >= 6:
            UNREADABLE.add(path)
            return "unreadable"
        return "safe"
    if n + 1 >= 2:
        SAFE.add(path)
        return "safe"
    return "again"


def forgive(paths=None) -> None:
    """Try troubled files afresh (a file was replaced, the project opened again)."""
    for p in list(TROUBLE) if paths is None else paths:
        TROUBLE.pop(p, None)
        SAFE.discard(p)
        UNREADABLE.discard(p)


# ------------------------------------------------------------------ the monitor's helper
_helpers: "weakref.WeakSet" = weakref.WeakSet()


class Helper:
    """The helper of one monitor – started when first needed, started again when it dies. `on_restart(info)` is called (on
    a thread) once the new one is there: the owner asks for its picture and gives the sound back."""

    def __init__(self, on_restart=None, on_note=None):
        self.on_restart = on_restart or (lambda info: None)
        self.on_note = on_note or (lambda text: None)
        self.lock = threading.RLock()
        self.pr: _Process | None = None
        self.ready = False
        self.started = 0.0
        self.starts: deque = deque(maxlen=MAX_IN_MINUTE)
        self.resting = False                                 # (too many crashes: waiting for the user)
        self.closed = False
        self.restarts = 0
        self.painters: dict = {}
        self.mpv: Mpv | None = None
        self.crumbs = None
        self.bufs: dict = {}                                 # lane -> its shared memory
        self.asked = self.heard = 0.0                        # the last ping, the last answer
        self.releases: dict = {}
        self._token = itertools.count(1)
        self._watcher: threading.Thread | None = None
        self.last_report = None
        self.sound_trouble: tuple = (0, None)
        self.no_sound = False                                # (the sound crashed it twice at one moment)
        self.opened = 0                                      # (Phase 132: videos this helper has opened so far)
        _helpers.add(self)
        from . import vcomp
        vcomp.RELEASERS.add(self)

    # ---- running
    def start(self) -> bool:
        """Make sure it runs (False: it may not just now – too many crashes)."""
        with self.lock:
            if self.closed:
                return False
            if self.pr is not None:
                return True
            if self.resting:
                return False
            now = time.monotonic()
            self.starts.append(now)
            if self.crumbs is None:
                self.crumbs = _shm(CRUMB * LANES)
            for i in range(LANES):
                write_crumb(self.crumbs.buf, i, "", 0.0)
            self.ready = False
            self.started = self.heard = now
            self.asked = 0.0
            holder: list = []
            pr = _Process("watch", lambda m: self._msg(holder[0], m), lambda: self._ended(holder[0]))
            holder.append(pr)                                # (its messages wait for self.lock or come much later)
            self.pr = pr
            pr.send("start", settings(), self.crumbs.name)
            for lane, m in self.bufs.items():
                pr.send("buf", lane, m.name, (m.size // SLOTS))
            if self._watcher is None or not self._watcher.is_alive():
                self._watcher = threading.Thread(target=self._watch, args=(weakref.ref(self),), daemon=True,
                                                 name="udp-vhelper-watch")
                self._watcher.start()
            return True

    def wake(self) -> None:
        """The user pressed Play or moved the playhead: one more try after a rest."""
        with self.lock:
            if self.resting and not self.closed:
                self.resting = False
                self.starts.clear()
                again = True
            else:
                again = False
        if again and self.start():
            self.on_restart({"why": "", "path": "", "action": "again", "rest": False})

    def running(self) -> bool:
        return self.pr is not None and self.pr.alive()

    def pid(self) -> int:
        return self.pr.pid if self.pr is not None else 0

    def send(self, *msg) -> None:
        pr = self.pr
        if pr is not None:
            pr.send(*msg)

    def refresh(self) -> None:
        """The settings changed (the graphics card, a file's state …)."""
        self.send("settings", settings())

    # ---- what it says
    def _msg(self, pr, m) -> None:
        if pr is not None and pr is not self.pr:
            return
        self.heard = time.monotonic()
        kind = m[0]
        if kind == "frame":
            p = self.painters.get(m[1])
            if p is not None:
                p._frame(*m[2:])
        elif kind == "mpv":
            if self.mpv is not None:
                self.mpv._said(m[1])
        elif kind == "gone":
            hit = self.releases.pop(m[1], None)
            if hit is not None:
                hit[1].append(m[2])
                hit[0].set()
        elif kind == "pong":
            self.opened = m[1]
        elif kind == "ready":
            self.ready = True
        elif kind == "log":
            log.log(m[1], "helper: %s", m[2])

    @staticmethod
    def _watch(ref) -> None:
        last = time.monotonic()
        while True:
            time.sleep(0.25)
            self = ref()
            if self is None or self.closed:
                return
            now = time.monotonic()
            late, last = now - last > 1.5, now
            pr = self.pr
            if pr is None:
                del self
                continue
            if late:                                         # (the PC slept, or this process wasn't given any time)
                self.heard = max(self.heard, now)
                self.asked = 0.0
                for i in range(LANES):
                    p = self.painters.get(i)
                    if p is not None:
                        p.since = now
                del self
                continue
            why = ""
            if not self.ready:
                if now - self.started > START_TIME:
                    why = "didn't start"
            else:
                if self.heard >= self.asked and now - self.asked > 0.5:
                    self.asked = now
                    pr.send("ping")
                elif self.asked > self.heard and now - self.asked > NO_ANSWER:
                    why = f"didn't answer for {NO_ANSWER:g} s"
                for p in list(self.painters.values()):
                    if not p.idle() and now - p.since > SLOW_PICTURE:
                        why = f"needed more than {SLOW_PICTURE:g} s for one picture"
            if why:
                pr.why = why
                pr.kill()
                self.asked, self.heard = 0.0, now + START_TIME     # (once; its end is dealt with in _ended)
            del self, pr

    def _ended(self, pr) -> None:
        """It is gone (on its reader's thread): why, what to do, and start it again."""
        with self.lock:
            if self.closed or pr is None or pr is not self.pr:
                if pr is not None:
                    pr.faults()
                return
            self.pr = None
            was_ready, self.ready = self.ready, False
            why = pr.why or f"ended by itself (exit code {pr.code()})"
            faults = pr.faults()
            path, t, action = "", 0.0, "again"
            for lane in range(LANES):
                f, ft, _since = read_crumb(self.crumbs.buf, lane)
                if f:
                    path, t = f, ft
                    break
            for ev, out in self.releases.values():
                out.append(0)
                ev.set()
            self.releases.clear()
            p = self.mpv
            if path:
                action = blame(path, t)
            elif p is not None and was_ready and p.playing_now():
                n, at = self.sound_trouble
                here = p.where()
                n = n + 1 if at is not None and abs(here - at) <= SAME_PLACE else 1
                self.sound_trouble = (n, here)
                if n >= 2:
                    self.no_sound, action = True, "no sound"
            self.restarts += 1
            now = time.monotonic()
            self.resting = len(self.starts) == MAX_IN_MINUTE and now - self.starts[0] < 60 or not was_ready and \
                len(self.starts) >= 3 and now - self.starts[-3] < 180
            rest = self.resting
        from . import crash
        self.last_report = crash.helper_report(
            why, f"It was decoding: {path or 'nothing'}\nMoment of the timeline: {t:.2f} s\nWhat was done: "
                 + ("nothing more until Play is pressed (too many in a minute)" if rest else
                    {"again": "started again", "safe": "started again, this file is decoded with one thread now",
                     "unreadable": "started again, this file is shown as \"can't be read\" now",
                     "no sound": "started again without sound"}[action]), faults)
        log.warning("video helper %s – %s (%s)", why, action, os.path.basename(path))
        info = {"why": why, "path": path, "t": t, "action": action, "rest": rest,
                "where": self.mpv.where() if self.mpv is not None and self.mpv.playing_now() else None}
        for q in self.painters.values():
            q._lost()
        if self.mpv is not None:
            self.mpv._lost()
        if rest or self.start():
            self.on_restart(info)

    # ---- files
    def let_go(self, under: str = "", timeout: float = 4.0) -> int:
        """Close the files it has open for the picture (see vcomp.release) and wait until that is done."""
        pr = self.pr
        if pr is None or not pr.alive():
            return 0
        token, ev, out = next(self._token), threading.Event(), []
        self.releases[token] = (ev, out)
        pr.send("letgo", token, under)
        ev.wait(timeout)
        self.releases.pop(token, None)
        return sum(out)

    # ---- parts
    def painter(self, lane: int, done) -> "Painter":
        p = Painter(self, lane, done)
        self.painters[lane] = p
        return p

    def buffer(self, lane: int, size: int):
        """The lane's shared memory, at least this big per picture."""
        m = self.bufs.get(lane)
        if m is None or m.size // SLOTS < size:
            new = _shm((size + size // 2 + 4096) // 4096 * 4096 * SLOTS)
            self.bufs[lane] = new
            self.send("buf", lane, new.name, new.size // SLOTS)
            _drop_shm(m)
        return self.bufs[lane]

    def close(self, wait: float = 0.0) -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
            pr, self.pr = self.pr, None
        if pr is not None:
            pr.close(wait)
        for p in self.painters.values():
            p._lost()
        for m in self.bufs.values():
            _drop_shm(m)
        self.bufs.clear()
        m, self.crumbs = self.crumbs, None
        _drop_shm(m)

    def __del__(self):
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass


class Painter:
    """vcomp.RenderThread's stand-in: done(image, request) is called on the reader's thread; the newest request wins."""

    def __init__(self, helper: Helper, lane: int, done):
        self.h = weakref.ref(helper)
        self.lane, self.done = lane, done
        self.lock = threading.Lock()
        self.last = self.answered = 0
        self.reqs: OrderedDict = OrderedDict()
        self.since = time.monotonic()
        self.took = 0.02                                     # (how long a picture takes, evened out)

    def start(self) -> None:
        h = self.h()
        if h is not None:
            h.start()

    def request(self, project, t: float, width: int, height: int, tag=None, rough: bool = False,
                look: str = "") -> None:
        """look (Phase 132, Quick edit): "true" – the videos themselves, never small copies; "best" – and scaled as well as
        the export does it. "": the Editor's monitor."""
        h = self.h()
        if h is None or not h.start():
            return
        h.buffer(self.lane, HEAD + ((int(width) * 4 + 63) // 64 * 64) * int(height))
        with self.lock:
            if self.last == self.answered:
                self.since = time.monotonic()
            self.last += 1
            rid = self.last
            self.reqs[rid] = ((project, float(t), int(width), int(height), tag), time.monotonic())
            while len(self.reqs) > 64:
                self.reqs.popitem(last=False)
        pr = h.pr
        if pr is not None:
            pr.paint(self.lane, (rid, project, float(t), int(width), int(height), bool(rough), look))

    def _frame(self, rid: int, slot: int, number: int, w: int, h: int, stride: int, fmt: int, rough: bool) -> None:
        from PySide6.QtGui import QImage
        helper = self.h()
        img = None
        if helper is not None and slot >= 0:
            m = helper.bufs.get(self.lane)
            size = m.size // SLOTS if m is not None else 0
            at = slot * size
            try:
                if size >= HEAD + stride * h and struct.unpack_from("<QQ", m.buf, at) == (number, number):
                    img = QImage(bytes(m.buf[at + HEAD:at + HEAD + stride * h]), w, h, stride, QImage.Format(fmt)).copy()
                    if struct.unpack_from("<QQ", m.buf, at) != (number, number):
                        img = None                           # (overwritten while it was read: a newer one follows)
            except (ValueError, TypeError, struct.error):    # (the memory was just replaced by a bigger one)
                img = None
        now = time.monotonic()
        with self.lock:
            req, asked = self.reqs.get(rid, (None, now))
            if not rough:
                self.answered = max(self.answered, rid)
                self.took += 0.1 * (min(0.5, now - asked) - self.took)
                for k in [k for k in self.reqs if k <= rid]:
                    del self.reqs[k]
            self.since = now
        if req is not None:
            self.done(img, req)

    def _lost(self) -> None:
        with self.lock:
            self.answered = self.last
            self.reqs.clear()

    def idle(self) -> bool:
        with self.lock:
            return self.answered >= self.last

    def stop(self) -> None:
        h = self.h()
        if h is not None:
            h.send("drop", self.lane)
            if h.painters.get(self.lane) is self:
                del h.painters[self.lane]
        self._lost()


class Mpv:
    """An mpv player living in the helper. Setting a property, `seek`, `loadfile` and `command` are sent and not waited
    for; `time_pos`, `pause`, `track_list` … are what it last said. After each order older news about it is ignored."""
    _OWN = {"_h", "_opts", "_state", "_sent", "_alive", "_kept", "_news", "_lock", "handle", "error"}

    def __init__(self, helper: Helper, opts: dict):
        put = object.__setattr__
        put(self, "_h", helper)
        put(self, "_lock", threading.RLock())                # (an order and older news about it never cross)
        put(self, "_opts", dict(opts))
        put(self, "_state", {**opts, "pause": False, "mute": False, "time_pos": None, "track_list": []})
        put(self, "_sent", 0)
        put(self, "_kept", {})
        put(self, "_news", (0.0, None))                      # (when, where) of the last word about its place
        put(self, "_alive", True)
        put(self, "handle", 1)
        put(self, "error", "")
        helper.mpv = self
        helper.start()
        helper.send("mpv", 0, "new", dict(opts))

    @property
    def core_shutdown(self) -> bool:
        return not self._alive

    def _order(self, *msg) -> None:
        with self._lock:
            if not self._alive:
                raise HelperError("the player was stopped")
            object.__setattr__(self, "_sent", self._sent + 1)
            self._h.send("mpv", self._sent, *msg)

    def __setattr__(self, name, value):
        if name in self._OWN:
            return object.__setattr__(self, name, value)
        with self._lock:
            self._state[name] = value
            if name == "af":
                self._kept[name] = value
            self._order("set", name, value)

    def __getattr__(self, name):
        if name.startswith("__") or name in self._OWN:
            raise AttributeError(name)
        return self._state.get(name)

    def _get_property(self, name, *_a, **_k):
        return self._state.get("meter") if name.startswith("af-metadata/") else \
            self._state.get(name.replace("-", "_"))

    def command(self, *args) -> None:
        with self._lock:
            if args and args[0] == "stop":
                self._state.update(time_pos=None, track_list=[])
            self._order("call", "command", args, {})

    def seek(self, *args) -> None:
        with self._lock:
            if args:
                self._state["time_pos"] = float(args[0])
                object.__setattr__(self, "_news", (time.monotonic(), float(args[0])))
            self._order("call", "seek", args, {})

    def loadfile(self, *args, **kw) -> None:
        with self._lock:
            self._state.update(time_pos=None, track_list=[])
            self._order("call", "loadfile", args, kw)

    def _said(self, d: dict) -> None:
        """(the reader's thread) – news. `n` is the last order it had carried out when it looked."""
        with self._lock:
            self._take(d)

    def _take(self, d: dict) -> None:
        fresh = d.pop("n", 0) >= self._sent
        when = d.pop("when", 0.0)
        err = d.pop("error", "")
        if err:
            object.__setattr__(self, "error", err)
        if not fresh:                                        # (an order is still on its way: its answer isn't known yet)
            d = {k: v for k, v in d.items() if k == "meter"}
        if d.get("time_pos") is not None:
            object.__setattr__(self, "_news", (when, d["time_pos"]))
        self._state.update(d)

    def playing_now(self) -> bool:
        return bool(self._alive and self._state.get("track_list") and not self._state.get("pause", True))

    def where(self) -> float:
        when, t = self._news
        return float(t or 0.0) + (time.monotonic() - when if when and self.playing_now() else 0.0)

    def _lost(self) -> None:
        """Its process is gone: the next one gets a player with the same settings (the cut lists come from the
        monitor)."""
        self._state.update(track_list=[], meter=None)

    def revive(self) -> None:
        """In the new helper: made again as it was."""
        if self._alive:
            self._h.send("mpv", self._sent, "new", dict(self._opts))
            for k, v in self._kept.items():
                self._order("set", k, v)

    def terminate(self) -> None:
        if self._alive:
            object.__setattr__(self, "_alive", False)
            object.__setattr__(self, "handle", None)
            self._h.send("mpv", self._sent + 1, "end")
            if self._h.mpv is self:
                self._h.mpv = None


# ------------------------------------------------------------------ jobs
class _Worker:
    """A helper process for jobs, one after the other."""

    def __init__(self):
        self.q: deque = deque()
        self.cond = threading.Condition()
        self.crumbs = _shm(CRUMB)
        write_crumb(self.crumbs.buf, 0, "", 0.0)
        self.pr = _Process("jobs", self._put, lambda: self._put(None), low=True)
        self.since = time.monotonic()
        self.spoke = False                                   # (it has said something: it has finished starting)
        self.closed = False

    def _put(self, m) -> None:
        self.spoke = self.spoke or m is not None
        with self.cond:
            while len(self.q) > 48 and not self.closed and m is not None:   # (never more waiting pictures than that)
                self.cond.wait(0.5)
            self.q.append(m)
            self.cond.notify_all()

    def get(self, timeout: float):
        """The next message; () when there was none for `timeout` s; None when the process is gone."""
        with self.cond:
            if not self.q:
                self.cond.wait(timeout)
            m = self.q.popleft() if self.q else ()
            self.cond.notify_all()
            return m

    def close(self) -> None:
        with self.cond:
            self.closed = True
            self.q.clear()
            self.cond.notify_all()
        self.pr.close()
        _drop_shm(self.crumbs)


_idle: list = []
_jobs_lock = threading.Lock()
_busy: set = set()


def _take() -> _Worker:
    with _jobs_lock:
        while _idle:
            w = _idle.pop()
            if w.pr.alive():
                _busy.add(w)
                return w
            w.close()
    w = _Worker()
    with _jobs_lock:
        _busy.add(w)
    return w


def _give(w: _Worker) -> None:
    w.since = time.monotonic()
    with _jobs_lock:
        _busy.discard(w)
        keep = w.pr.alive() and len(_idle) < 2 and not _closed
        if keep:
            _idle.append(w)
    if not keep:
        w.close()
        return
    t = threading.Timer(JOB_IDLE + 1, _tidy)
    t.daemon = True
    t.start()


def _tidy() -> None:
    now = time.monotonic()
    with _jobs_lock:
        old = [w for w in _idle if now - w.since > JOB_IDLE]
        for w in old:
            _idle.remove(w)
    for w in old:
        w.close()


def warm() -> None:
    """Have a job process ready (the Colour page: its small pictures then come at once)."""
    if enabled():
        with _jobs_lock:
            if _idle or _busy:
                return

        def make():
            try:
                _give(_take())
            except OSError:
                pass
        threading.Thread(target=make, daemon=True).start()


def _error(kind: str, text: str, job: str) -> Exception:
    """The helper's exception as the caller of this job expects it."""
    from . import vcache, vsmart
    from . import vedit as ve
    if kind in ("Stopped", "InterruptedError") and job == "render_segments":
        return vcache.Stopped(text)
    if kind == "Stopped":
        return vsmart.Stopped(text)
    return {"InterruptedError": InterruptedError, "EditError": ve.EditError,
            "ValueError": ValueError, "FileNotFoundError": FileNotFoundError, "OSError": OSError,
            "MemoryError": MemoryError}.get(kind, RuntimeError)(text)


def stream(name: str, kwargs: dict, stop=None, progress=None):
    """Run a job and yield what it hands over one by one; its result is the generator's return value. The helper dies: the
    job starts again – the file it died on is then decoded more carefully – at most until that file is given up."""
    given = 0
    for attempt in range(4):
        w = _take()
        pr = w.pr
        good = False
        try:
            pr.send("job", name, kwargs, settings(), w.crumbs.name)
            seen = 0
            told = False
            heard = before = time.monotonic()
            while True:
                if stop is not None and stop.is_set() and not told:
                    pr.send("stop")
                    told, stop_at = True, time.monotonic()
                m = w.get(0.1)
                now = time.monotonic()
                if now - before > 1.5:                       # (the PC slept, or this process wasn't given any time)
                    heard = now
                before = now
                if m == ():
                    if told and now - stop_at > 4:
                        pr.kill()
                        raise _error("Stopped" if name == "frames" else "InterruptedError", "Stopped", name)
                    if now - heard > (NO_WORD if w.spoke else START_TIME) and not told:
                        pr.why = "didn't answer"              # (it says "alive" twice a second)
                        pr.kill()
                    continue
                heard = now
                if m is None:
                    break
                if m[0] == "item":
                    seen += 1
                    if seen > given:
                        given = seen
                        yield m[1]
                elif m[0] == "progress":
                    if progress:
                        progress(*m[1])
                elif m[0] == "done":
                    good = True
                    return m[1]
                elif m[0] == "error":
                    good = True
                    raise _error(m[1], m[2], name)
                elif m[0] == "log":
                    log.log(m[1], "helper: %s", m[2])
            # it is gone without a word
            path, t, _s = read_crumb(w.crumbs.buf, 0)
            if stop is not None and stop.is_set():
                raise _error("Stopped" if name == "frames" else "InterruptedError", "Stopped", name)
            action = blame(path, t) if path else "again"
            why = pr.why or f"ended by itself (exit code {pr.code()})"
            from . import crash
            crash.helper_report(f"{why} during a job ({name})", f"It was decoding: {path or 'nothing'} at {t:.2f} s\n"
                                                                f"What was done: {action}", pr.faults())
            log.warning("video job %s: %s – %s", name, why, action)
            if action == "unreadable":
                raise RuntimeError(f"{os.path.basename(path)} can't be read (the decoder fails on it)")
        except GeneratorExit:                                # (enough was seen: the process stays for the next job)
            pr.send("stop")
            until = time.monotonic() + 1.5
            while time.monotonic() < until:
                m = w.get(0.1)
                if m is None or m and m[0] in ("done", "error"):
                    good = m is not None
                    break
            raise
        finally:
            if good:
                _give(w)
            else:
                with _jobs_lock:
                    _busy.discard(w)
                if pr.alive():
                    pr.kill()
                w.close()
    raise RuntimeError("The video helper stopped again and again – the notes are in the crash folder")


def run_job(name: str, kwargs: dict, stop=None, progress=None):
    g = stream(name, kwargs, stop, progress)
    while True:
        try:
            next(g)
        except StopIteration as e:
            return e.value


_closed = False


@atexit.register
def close_all() -> None:
    """Rangvo closes: every helper ends."""
    global _closed
    _closed = True
    for h in list(_helpers):
        h.close()
    with _jobs_lock:
        ws = list(_idle) + list(_busy)
        _idle.clear()
        _busy.clear()
    for w in ws:
        w.pr.kill()
        _drop_shm(w.crumbs)
