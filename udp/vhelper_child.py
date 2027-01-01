"""The video helper's own side (Phase 137) – see udp/vhelper.py. Started as `--video-helper watch` (the Editor's picture
and sound) or `--video-helper jobs` (renders, exports, frames to analyse); it leaves when its input ends."""
from __future__ import annotations

import logging
import os
import struct
import sys
import threading
import time
from collections import OrderedDict

_T: threading.local = threading.local()


def _stdio():
    """Our own copies of the two pipes; anything a library prints goes nowhere instead of between the messages."""
    if sys.stdin is not None and sys.stdout is not None:
        fin, fout = os.dup(sys.stdin.fileno()), os.dup(sys.stdout.fileno())
        null = os.open(os.devnull, os.O_RDWR)
        os.dup2(null, 0)
        os.dup2(null, 1)
    else:                                                    # (the windowed .exe: Python left them empty)
        import ctypes
        import msvcrt
        k32 = ctypes.windll.kernel32
        k32.GetStdHandle.restype = ctypes.c_void_p
        fin = msvcrt.open_osfhandle(k32.GetStdHandle(-10), os.O_RDONLY | os.O_BINARY)
        fout = msvcrt.open_osfhandle(k32.GetStdHandle(-11), os.O_WRONLY | os.O_BINARY)
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(fin, os.O_BINARY)
        msvcrt.setmode(fout, os.O_BINARY)
    return os.fdopen(fin, "rb", buffering=1 << 16), os.fdopen(fout, "wb", buffering=0)


class _Out:
    def __init__(self, f):
        self.f = f
        self.lock = threading.Lock()

    def send(self, *msg) -> None:
        from .vhelper import pack
        b = pack(msg)
        with self.lock:
            view = memoryview(b)
            while view:                                      # (an unbuffered pipe may take a part)
                n = self.f.write(view)
                view = view[n or 0:]


class _Log(logging.Handler):
    def __init__(self, out: _Out):
        super().__init__(logging.INFO)
        self.out = out

    def emit(self, r):
        try:
            self.out.send("log", r.levelno, f"{r.name}: {r.getMessage()}"[:2000])
        except Exception:  # noqa: BLE001
            pass


def _stacks() -> str:
    """Where every thread is just now, and the programs this process started (for the log, when a job seems stuck)."""
    import faulthandler
    import tempfile
    try:
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as f:
            faulthandler.dump_traceback(file=f, all_threads=True)
            f.seek(0)
            out = f.read()
        import psutil
        for k in psutil.Process().children(recursive=True):
            out += f"\n{k.name()} {k.status()} cpu {sum(k.cpu_times()[:2]):.1f} s, {k.num_threads()} threads"
        return out
    except Exception as e:  # noqa: BLE001
        return f"(no stacks: {e})"


def _faults() -> None:
    d = os.environ.get("UDP_HELPER_FAULTS")
    if os.name == "nt":                                      # (no "stopped working" window over Rangvo)
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)
    if d:
        import faulthandler
        try:
            f = open(os.path.join(d, f"faults-{os.getpid()}.txt"), "w", encoding="utf-8")   # noqa: SIM115
            from .crash import ALL_THREADS                   # (Phase 132: never all threads – it could crash by itself)
            faulthandler.enable(file=f, all_threads=ALL_THREADS)
            _faults.file = f
        except (OSError, ValueError, RuntimeError):
            pass


def _no_faults() -> None:
    f = getattr(_faults, "file", None)
    if f is not None:
        import faulthandler
        faulthandler.disable()
        f.close()
        try:
            os.remove(f.name)
        except OSError:
            pass


def _apply(st: dict) -> None:
    from . import vcache, vcomp, vtemplates
    if st.get("base") != vcache.BASE:
        vcache.BASE = st.get("base") or ""
        vcache._have.clear()
    vtemplates.BASE = st.get("tbase") or ""
    vcache.HW = st.get("hw") or ""
    vcomp.SAFE = set(st.get("safe") or ())
    vcomp.UNREADABLE = set(st.get("unreadable") or ())
    logging.getLogger().setLevel(max(logging.INFO, int(st.get("level") or logging.INFO)))


def _crumbs(name: str):
    """TRACE writes what is being decoded into Rangvo's memory, where it is still readable after a crash."""
    from multiprocessing import shared_memory

    from . import vcomp
    from .vhelper import write_crumb
    m = shared_memory.SharedMemory(name=name, track=False)
    bad = os.environ.get("UDP_TEST_CRASH_ON", "")            # (tests: "name" – this file crashes every decoder,
    unless_safe = bad.startswith("fast:")                    #  "fast:name" – only the usual, many-threaded one)
    bad = bad.removeprefix("fast:")

    def trace(path: str) -> None:
        _T_BEAT[0] += 1
        write_crumb(m.buf, getattr(_T, "lane", 0), path, getattr(_T, "t", 0.0))
        if bad and os.path.basename(path) == bad and not (unless_safe and path in vcomp.SAFE):
            os.abort()
    vcomp.TRACE = trace
    return m


# ------------------------------------------------------------------ the Editor's picture and sound
class _Sound:
    """mpv, made and ordered on one thread of its own (loading a cut list may take long), and its news."""

    def __init__(self, out: _Out):
        import queue
        self.out = out
        self.q: queue.Queue = queue.Queue()
        self.p = None
        self.n = 0
        self.error = ""
        self.loaded = 0.0
        self.loading = False
        self.last: dict = {}
        self.alive = True
        threading.Thread(target=self._orders, daemon=True, name="orders").start()
        threading.Thread(target=self._news, daemon=True, name="news").start()

    def order(self, n: int, *msg) -> None:
        self.q.put((n, msg))

    def _orders(self) -> None:
        while True:
            n, msg = self.q.get()
            try:
                self._do(msg)
            except Exception as e:  # noqa: BLE001
                self.error = f"{msg[0]} {msg[1] if len(msg) > 1 and isinstance(msg[1], str) else ''}: {e}"
                logging.getLogger("udp").info("player: %s", self.error)
            self.n = n

    def _do(self, msg) -> None:
        kind = msg[0]
        if kind == "new":
            old, self.p = self.p, None
            if old is not None:
                old.terminate()
            from . import mpv_setup
            mod = mpv_setup.load()
            if mod is None:
                raise RuntimeError("no player engine")
            self.loading = False
            self.p = mod.MPV(loglevel="error", **msg[1])

            @self.p.event_callback("file-loaded")
            def _loaded(_e):
                self.loading = False
        elif kind == "end":
            old, self.p = self.p, None
            if old is not None:
                old.terminate()
        elif self.p is None:
            return
        elif kind == "set":
            setattr(self.p, msg[1], msg[2])
        elif kind == "call":
            if msg[1] == "loadfile":
                self.loaded = time.monotonic()
                self.loading = True                          # (until then it still tells the old file's place)
            getattr(self.p, msg[1])(*msg[2], **msg[3])

    def _news(self) -> None:
        k = 0
        while self.alive:
            time.sleep(0.016)
            p = self.p
            if p is None:
                continue
            k += 1
            d: dict = {}
            try:
                n = self.n
                loading, seeking = self.loading, bool(p.seeking)
                where = p.time_pos
                when = time.monotonic()
                if loading:
                    d["time_pos"] = None
                elif not seeking:
                    d["time_pos"] = where
                d["pause"] = bool(p.pause)
                if k % 4 == 0 and not d["pause"]:
                    meta = p._get_property("af-metadata/udpmeter")
                    if isinstance(meta, dict) and meta:
                        d["meter"] = dict(meta)
                if k % 60 == 0:                              # (30 Dec 2026: "null" = it found no sound card)
                    d["current_ao"] = p._get_property("current-ao")
                if n != self.last.get("n") or k % (3 if when - self.loaded < 8 else 60) == 0:
                    d["track_list"] = [] if loading else [{a: t.get(a) for a in ("id", "type", "external", "external-filename", "selected")}
                                       for t in p.track_list or []]
            except Exception:  # noqa: BLE001  (being made, being stopped)
                continue
            new = {a: b for a, b in d.items() if self.last.get(a, self) != b}
            if n != self.last.get("n"):                      # (every order gets an answer with all that is known)
                new = dict(d)
            if self.error:
                new["error"], self.error = self.error, ""
            if new:
                self.last.update(d, n=n)
                self.out.send("mpv", dict(new, n=n, when=when))

    def stop(self) -> None:
        self.alive = False
        p, self.p = self.p, None
        if p is not None:
            p.terminate()


class _Watch:
    def __init__(self, out: _Out):
        self.out = out
        self.lanes: dict = {}
        self.bufs: dict = {}
        self.projects: OrderedDict = OrderedDict()           # (the ones painted last – as in vhelper._Process)
        self.sound: _Sound | None = None
        self.count = 0
        self.crumbs = None

    def handle(self, m) -> None:
        kind = m[0]
        if kind == "ping":
            from . import vcomp
            self.out.send("pong", vcomp.OPENED[0])
        elif kind == "paint":
            self.paint(*m[1:])
        elif kind == "project":
            from .vhelper import KEEP_PROJECTS
            self.projects[m[1]] = m[2]
            while len(self.projects) > KEEP_PROJECTS:
                self.projects.popitem(last=False)
        elif kind == "mpv":
            if self.sound is None:
                self.sound = _Sound(self.out)
            self.sound.order(m[1], *m[2:])
        elif kind == "start":
            _apply(m[1])
            self.crumbs = _crumbs(m[2])
            self.out.send("ready")
        elif kind == "settings":
            _apply(m[1])
        elif kind == "buf":
            from multiprocessing import shared_memory
            try:
                new = (shared_memory.SharedMemory(name=m[2], track=False), m[3], threading.Lock())
            except OSError:                                  # (already replaced by a bigger one, which follows)
                return
            old = self.bufs.get(m[1])
            self.bufs[m[1]] = new
            if old is not None:
                with old[2]:
                    old[0].close()
        elif kind == "letgo":
            token, under = m[1], m[2]
            lanes = list(self.lanes.values())

            def go():                                        # (waits for the picture being painted – not here)
                self.out.send("gone", token, sum(t.let_go(under) for t in lanes))
            threading.Thread(target=go, daemon=True).start()
        elif kind == "drop":
            t = self.lanes.pop(m[1], None)
            if t is not None:
                t.stop()

    def paint(self, lane: int, rid: int, project: int, t: float, w: int, h: int, rough: bool, look: str = "") -> None:
        th = self.lanes.get(lane)
        p = self.projects.get(project)
        if p is None:
            self.out.send("frame", lane, rid, -1, 0, 0, 0, 0, 0, False)
            return
        self.projects.move_to_end(project)
        if th is None:
            th = _lane(self, lane, not look)
            self.lanes[lane] = th
            th.start()
        th.request(p, t, w, h, (rid, look == "best"), rough)

    def show(self, lane: int, img, req) -> None:
        """(the lane's thread) – the picture into Rangvo's memory, and word of it."""
        from .vhelper import HEAD, SLOTS
        rid, rough = req[4][0], len(req) > 5 and req[5] == "rough"
        slot = -1
        w = h = stride = fmt = number = 0
        buf = self.bufs.get(lane)
        if img is not None and not img.isNull() and buf is not None:
            w, h, stride = img.width(), img.height(), img.bytesPerLine()
            fmt = int(img.format().value)
            shm, size, lock = buf
            with lock:
                if self.bufs.get(lane) is buf and HEAD + stride * h <= size:
                    self.count += 1
                    number = self.count
                    slot = number % SLOTS
                    at = slot * size
                    struct.pack_into("<QQ", shm.buf, at, 0, number)
                    shm.buf[at + HEAD:at + HEAD + stride * h] = img.constBits()[:stride * h]
                    struct.pack_into("<QQ", shm.buf, at, number, number)
        self.out.send("frame", lane, rid, slot, number, w, h, stride, fmt, rough)

    def end(self) -> None:
        for t in self.lanes.values():
            t.stop()
        if self.sound is not None:
            self.sound.stop()
        for t in self.lanes.values():
            t.join(1.0)


def _lane(watch: _Watch, lane: int, preview: bool = True):
    from . import vcomp

    class Lane(vcomp.RenderThread):
        PREVIEW = preview

        def run(self):
            _T.lane = lane
            super().run()

        def render(self, comp, req):
            _T.t = req[1]
            return comp.render(*req[:4], best=req[4][1])
    return Lane(lambda img, req: watch.show(lane, img, req))


# ------------------------------------------------------------------ jobs
def _render_segments(p, idxs, stop, progress):
    from . import vcache
    return vcache.render_segments(p, idxs, stop, progress)


def _render_to(cmd, p, a, total, width, height, fps, stop, progress):
    from . import vcomp
    return vcomp.render_to(cmd, p, a, total, width, height, fps, stop, progress)


def _frames(stop, progress, **kw):
    from . import vsmart
    for t, a in vsmart._frames(stop=stop, progress=progress if kw.pop("tell", False) else None, **kw):
        yield t, a


def _info(path, stop, progress):
    from . import vsmart
    return vsmart.video_info(path)


def _look(path, stop, progress):
    from . import vedit
    return vedit.look_inside(path)


def _hw_probe(stop, progress):
    from . import vcache
    return vcache.hw_probe()


def _nothing(stop, progress, crash_at: str = ""):
    """(tests) – a job that does nothing, or ends the process in the given way."""
    from . import vcomp
    if crash_at:
        vcomp.TRACE(crash_at)
        os.abort()
    return "ok"


JOBS = {"render_segments": _render_segments, "render_to": _render_to, "frames": _frames, "info": _info,
        "look": _look, "hw_probe": _hw_probe, "nothing": _nothing}


_T_BEAT = [0]                                                 # grows with every picture and every word of progress
STUCK = 25.0                                                 # s without either: the threads' places go to the log


class _Jobs:
    def __init__(self, out: _Out):
        self.out = out
        self.stop = threading.Event()
        self.crumbs = None

    def handle(self, m) -> None:
        if m[0] == "stop":
            self.stop.set()
        elif m[0] == "job":
            self.stop = threading.Event()
            threading.Thread(target=self.run, args=(self.stop, *m[1:]), daemon=True).start()

    def run(self, stop, name, kwargs, st, crumbs) -> None:
        done = threading.Event()

        def alive():
            seen, since, told = -1, time.monotonic(), False
            while not done.wait(0.5):
                self.out.send("alive")
                if _T_BEAT[0] != seen:
                    seen, since = _T_BEAT[0], time.monotonic()
                elif not told and time.monotonic() - since > STUCK:
                    told = True
                    self.out.send("log", logging.WARNING, f"{name}: nothing new for {STUCK:.0f} s\n{_stacks()}")
        threading.Thread(target=alive, daemon=True).start()
        try:
            _apply(st)
            if self.crumbs is None:
                self.crumbs = _crumbs(crumbs)
            last = [0.0]

            def progress(*a):
                _T_BEAT[0] += 1
                now = time.monotonic()
                if now - last[0] > 0.05 or (a and isinstance(a[0], float) and a[0] >= 1.0) or len(a) > 1:
                    last[0] = now
                    self.out.send("progress", a)
            res = JOBS[name](stop=stop, progress=progress, **kwargs)
            if hasattr(res, "__next__"):
                for x in res:
                    self.out.send("item", x)
                res = None
            done.set()
            self.out.send("done", res)
        except BaseException as e:  # noqa: BLE001
            done.set()
            self.out.send("error", type(e).__name__, str(e) or type(e).__name__)

    def end(self) -> None:
        self.stop.set()


def main(mode: str) -> int:
    fin, fout = _stdio()
    _faults()
    if os.environ.get("UDP_TEST_SLOW_START"):                # (tests: a slow disk, a virus scanner)
        time.sleep(float(os.environ["UDP_TEST_SLOW_START"]))
    out = _Out(fout)
    logging.getLogger().addHandler(_Log(out))
    from . import vhelper
    vhelper.IN_HELPER = True
    os.environ["UDP_NO_VIDEO_HELPER"] = "1"
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QFont, QFontDatabase, QGuiApplication

    from . import vcomp  # noqa: F401  (everything is there before the first order comes)
    first = vhelper.read_msg(fin)
    if first is None:
        _no_faults()
        return 0
    app = QGuiApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    from .gui import gc_guard
    gc_guard.install(app)                                    # (as in Rangvo: never in the middle of a paint)
    from .tools import resource_path
    for f in sorted(resource_path("assets/fonts").glob("Inter-*.ttf")):
        QFontDatabase.addApplicationFont(str(f))
    font = (first[1] if first[0] == "start" else first[3]).get("font")
    if font:                                                 # (titles without a font of their own look as in Rangvo)
        f = QFont()
        if f.fromString(font):
            app.setFont(f)
    side = _Watch(out) if mode == "watch" else _Jobs(out)
    ended = threading.Event()

    def handle(m):
        try:
            side.handle(m)
        except Exception:  # noqa: BLE001
            logging.getLogger("udp").exception("helper: %s", m[0])
    handle(first)

    def listen():
        try:
            while (m := vhelper.read_msg(fin)) is not None:
                handle(m)
        except Exception:  # noqa: BLE001  (a broken pipe: Rangvo is gone)
            pass
        ended.set()
    threading.Thread(target=listen, daemon=True, name="listen").start()
    # (the main thread only keeps Qt's and Windows' own messages moving)
    tick = QTimer()
    tick.timeout.connect(lambda: app.quit() if ended.is_set() else None)
    tick.start(100)
    app.exec()
    side.end()
    _no_faults()
    # everything is closed; the libraries' own tidying up at exit is skipped (it can crash with threads still ending)
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        k32.TerminateProcess(k32.GetCurrentProcess(), 0)
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "watch"))
