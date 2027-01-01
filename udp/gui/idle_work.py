"""Phase 92 – smooth on an ordinary CPU.

* **IdleBuilder** – the heavy pages (Video & Audio and its Editor, PDF Tools, Library, Player …) are made while
  you aren't using the app: one at a time, only after 1.2 s without a key or a click, never while a window or
  menu is open over it. A page made like that opens at once when you click it. (Measured on a 2-core test PC:
  Video & Audio's first open 1.9 s → under 0.1 s; PDF Tools 3.7 s → under 0.1 s.)
* **FreezeWatch** – a small thread checks every half second that the window is still answering. When it hasn't
  answered for 1 second (Phase 128; it was 2), what it was doing is written to `freezes.log` in the app's data folder (the place in
  the code, not your files or text) – so a freeze you see can be fixed, not guessed at. Nothing is sent anywhere;
  the log keeps the last 60 freezes.
"""
from __future__ import annotations

import sys
import threading
import time
import traceback

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication

from . import theme

from .. import extra_tab, paths

WARM_WAIT_S = 45.0            # Phase 128: idle work waits at most this long for the big parts to be read (see WarmFiles)
QUIET_S = 1.2                 # seconds without input before idle work goes on
# Phase 132 (freezes.log of 24-25 Dec: Video & Audio opened right after the start held the window for ~3 s, half of it
# reading and loading its parts from the USB disk): the parts of the big pages, loaded by WarmFiles' thread. Only modules
# without import circles belong here (two threads loading a circle from both ends could get half a module).
PAGE_PARTS = {
    "video": ("av", "numpy", "udp.gui.video_editor", "udp.gui.quick_edit", "udp.gui.quick_player", "udp.gui.sound_studio",
              "udp.gui.clip_fixes", "udp.gui.editor_parts", "udp.gui.editor_spaces", "udp.gui.quick_choices", "udp.vfix",
              "udp.vquick"),
    "pdf": ("pymupdf", "udp.gui.pdf_page", "udp.gui.scan_tool", "udp.gui.pdf_extras", "udp.gui.pdf_review",
            "udp.gui.page_panel", "udp.gui.pdf_pagetools", "udp.gui.zoomwheel", "udp.gui.style_bar", "udp.scan_fill",
            "udp.scan_edit", "udp.gui.work_mark", "multiprocessing.shared_memory"),
    "player": ("udp.gui.player_page", "udp.gui.tv_panel", "udp.player_memory"),
    # Phase 140: what the other pages load, and the ~1,800 video sites (yt-dlp) – 0.8 s that the Settings window or the
    # first link pasted into Add download used to wait for
    "library": ("udp.gui.library_page", "udp.gui.library_home", "udp.gui.library_world", "udp.reading_voice",
                "udp.gui.ask_panel", "udp.vlm", "udp.book_names", "udp.book_meta"),
    "images": ("udp.gui.images_page",),
    # (not finder_page: finder and finder_personal are a circle. httpx loads httpcore and its parts only when first used)
    "search": ("httpx", "httpcore", "anyio", "h11", "h2", "udp.translit", "Cryptodome.Signature.eddsa"),
    "sites": ("yt_dlp.extractor", "udp.gui.rules_editor", "udp.gui.features_page", "udp.gui.health_page",
              "udp.gui.remote_check", "qrcode", "qrcode.image.pil"),
}
if _TAB := extra_tab.tab():                       # (31 Dec 2026: a page only some copies have)
    PAGE_PARTS[_TAB.PACK["pages"][0]] = _TAB.MODULES
MORE_MS = 25                  # Phase 140: between two pieces of one page
FIRST_DELAY_MS = 2500         # (after the window opens: its own first work first)


class WarmFiles(threading.Thread):
    """Phase 128 (the owner's freezes.log of 23 Dec 2026: six freezes of 1.1–1.5 s in the first 20 seconds, each while a
    page's parts – PyAV, the player's library, Pillow – came from a slow USB disk in the window's own thread): those
    files are read once, by this thread, before the pages are made. Windows then has them in memory and loading them
    takes a moment. Nothing is run or changed here – the files are only read, a piece at a time.
    Phase 132: then the pages' `modules` (page -> module names) are loaded here too; no window or button is made.
    `want(page)`: the user opened that page – the reading stops, its parts come first."""
    PIECE = 1 << 20

    def __init__(self, roots, extra=(), modules=None):
        super().__init__(name="warm-files", daemon=True)
        self.roots, self.extra = list(roots), list(extra)
        self.halt = threading.Event()
        self.modules = dict(modules or {})
        self.wanted: list[str] = []
        self.loaded: set[str] = set()
        self.bytes = 0
        self.started_at = time.monotonic()

    def files(self):
        import os
        for f in self.extra:
            if f and os.path.isfile(f):
                yield str(f)
        for root in self.roots:
            for folder, dirs, names in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in ("tests", "test"))
                for n in sorted(names):
                    if n.endswith((".dll", ".pyd", ".so", ".pyc")):
                        yield os.path.join(folder, n)

    def want(self, page: str) -> None:
        self.wanted.append(page)

    def loading(self, page: str) -> bool:
        """This page's parts are still to come from here."""
        return page in self.modules and page not in self.loaded and self.is_alive()

    def run(self):
        self._read()
        while not self.halt.is_set():
            left = [p for p in self.modules if p not in self.loaded]
            if not left:
                break
            page = next((p for p in self.wanted if p in left), left[0])
            if not load_parts(page, self.modules[page], self.halt.is_set):
                return
            self.loaded.add(page)
            if page == "pdf" and not self.halt.is_set():         # Phase 131: the list of this PC's fonts, ahead
                threading.Thread(target=_read_fonts, name="font-list", daemon=True).start()

    def _read(self):
        for path in self.files():
            if self.wanted:
                return
            try:
                with open(path, "rb") as f:
                    while not self.halt.is_set() and not self.wanted:
                        got = f.read(self.PIECE)
                        if not got:
                            break
                        self.bytes += len(got)
            except OSError:
                continue
            if self.halt.is_set():
                return

    def busy(self) -> bool:
        return self.is_alive() and time.monotonic() - self.started_at < WARM_WAIT_S


def load_parts(page: str, names=None, halted=lambda: False) -> bool:
    """What `page` needs, loaded in the calling thread (test_phase140 loads it with this too, so it measures what the app
    does). False: stopped on the way."""
    import importlib
    for name in PAGE_PARTS.get(page, ()) if names is None else names:
        if halted():
            return False
        try:
            importlib.import_module(name)
        except Exception:  # noqa: BLE001 – (a part that isn't here: the page itself says so when it is opened)
            pass
    first = {"sites": _read_sites, "player": _first_player}.get(page)
    if first is not None and not halted():
        first()
    return True


def _first_player() -> None:
    """Phase 140 (measured on his PC: 266 ms): the player's library is loaded, and a player without picture or sound is
    started and stopped once – Windows then has all of it in memory and the real one starts in a moment."""
    try:
        from .. import mpv_setup
        mod = mpv_setup.load()
        if mod is not None:
            mod.MPV(vo="null", ao="null", config=False, ytdl=False, idle="yes").terminate()
    except Exception:  # noqa: BLE001 – (the Player says what is wrong when it is opened)
        pass


def _read_sites() -> None:
    try:
        from .. import remote
        remote.qr_png("Rangvo")                                  # (the first QR picture: 350 ms on his PC)
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..engine import media_engine
        media_engine._extractors()
    except Exception:  # noqa: BLE001 – (the first link loads them, as before)
        pass


def _read_fonts() -> None:
    """The first PDF opened waited ~1 s for the font list (Phase 128's note): it is made ready before that."""
    try:
        from .. import pdf_edit
        pdf_edit.installed_families()
    except Exception:  # noqa: BLE001 – (the editor reads it itself then, and says what is wrong)
        pass


def warm_parts() -> WarmFiles:
    """The parts the idle pages load: PyAV, OpenCV, NumPy, Pillow, fontTools, the player's library, the app's screens."""
    import importlib.util
    import os
    roots, extra = [], []
    for name in ("av", "PIL", "fontTools", "numpy", "cv2"):
        try:
            spec = importlib.util.find_spec(name)            # (where it is – it isn't loaded)
        except (ImportError, ValueError):
            spec = None
        if spec is None or not spec.origin or name in sys.modules:
            continue
        roots.append(os.path.dirname(spec.origin))
        libs = os.path.join(os.path.dirname(os.path.dirname(spec.origin)), f"{name}.libs")
        if os.path.isdir(libs):
            roots.append(libs)
    here = os.path.dirname(os.path.abspath(__file__))
    roots += [os.path.join(here, "__pycache__"), os.path.join(os.path.dirname(here), "__pycache__")]
    try:
        from .. import mpv_setup
        extra.append(mpv_setup.dll_path())
    except Exception:  # noqa: BLE001 – (no player library: nothing to read)
        pass
    return WarmFiles(roots, extra, PAGE_PARTS)


class IdleBuilder(QObject):
    """steps: callables returning True when they did some work (False: nothing left for that step). `warm`: a
    WarmFiles that reads the pages' parts first (Phase 128)."""

    def __init__(self, steps, parent=None, warm: WarmFiles | None = None):
        super().__init__(parent)
        self.steps = list(steps)
        self.warm = warm
        if warm is not None:
            warm.start()
        self.last_input = time.monotonic()
        self.done: list[str] = []
        theme.install_app_filter(self, (QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel, QEvent.TouchBegin))
        self.timer = QTimer(self, singleShot=True, interval=400)
        self.timer.timeout.connect(self._step)
        QTimer.singleShot(FIRST_DELAY_MS, self.timer.start)

    def stop(self):
        """No more idle work (the app is closing)."""
        self.steps = []
        self.timer.stop()
        if self.warm is not None:
            self.warm.halt.set()
        try:
            theme.remove_app_filter(self)
        except RuntimeError:
            pass

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.MouseButtonPress, QEvent.KeyPress, QEvent.Wheel, QEvent.TouchBegin):
            self.last_input = time.monotonic()
        return False

    def _busy(self) -> bool:
        app = QApplication.instance()
        return bool(time.monotonic() - self.last_input < QUIET_S or app.activeModalWidget() is not None
                    or app.activePopupWidget() is not None or app.mouseButtons())

    def _step(self):
        if not self.steps:
            theme.remove_app_filter(self)
            return
        if self._busy() or (self.warm is not None and self.warm.busy()):
            self.timer.start(400)
            return
        name, fn = self.steps[0]
        more = False
        try:
            more = fn()
        except Exception:  # noqa: BLE001 – a page that can't be made now is made when it is opened, as before
            more = False
        if not more:
            self.steps.pop(0)
        else:
            self.done.append(name)
        self.timer.start(MORE_MS if more else 400)             # (Phase 140: the rest of a page follows soon)


def stack_of(thread_id: int, limit: int = 14) -> traceback.StackSummary:
    """Where another thread is in the code now – without keeping anything of it. Phase 140b: a frame that is held keeps every
    object its function was using (a painter in the middle of a paint, a widget), and they are then freed in the thread that
    held them, much later – a crash at a random place. So the places are only written down, in one go (far shorter than
    Python's turn of 5 ms, which begins with the sleep), and the frames let go before the other thread runs on."""
    time.sleep(0.001)
    places = []
    frame = sys._current_frames().get(thread_id)
    while frame is not None and len(places) < limit:
        places.append((frame.f_code, frame.f_lineno))
        frame = frame.f_back
    del frame
    return traceback.StackSummary.from_list([(c.co_filename, line, c.co_name, None) for c, line in reversed(places)])


class FreezeWatch:
    """Notices a window that stopped answering (see the module's text)."""

    LIMIT_S = 1.0
    KEEP = 60

    def __init__(self, limit_s: float | None = None, log_path=None):
        self.limit = limit_s or self.LIMIT_S
        self.log_path = log_path or (paths.data_dir() / "freezes.log")
        self.beat = time.monotonic()
        self._main = threading.main_thread().ident
        self._stop = threading.Event()
        self.reported = 0
        self.timer = QTimer()
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._alive)
        self.timer.start()
        self.thread = threading.Thread(target=self._watch, name="freeze-watch", daemon=True)
        self.thread.start()

    def _alive(self):
        self.beat = time.monotonic()

    def stop(self):
        self._stop.set()
        self.timer.stop()

    def _watch(self):
        frozen_since = None
        while not self._stop.wait(0.5):
            late = time.monotonic() - self.beat
            if late < self.limit:
                frozen_since = None
                continue
            if frozen_since is not None:               # (one report per freeze)
                continue
            frozen_since = self.beat
            stack = stack_of(self._main)
            where = "".join(traceback.format_list(stack)) if stack else "(unknown)\n"
            if stack and stack[-1].name in ("main", "<module>") and stack[-1].line and "exec(" in stack[-1].line:
                # Phase 95 (the owner's freezes.log: 10–14 s "in app.exec()"): the app's own code wasn't running –
                # Windows or Qt held the window (moving or resizing it, a Windows dialog or menu, the PC asleep or
                # very busy). Said so, so such a line isn't taken for a slow tool.
                where = ("(the app's own code was idle – Windows or Qt held the window: moving or resizing it, a "
                         "Windows dialog or menu, the screen or the PC asleep, or the PC very busy)\n" + where)
            self.write(late, where)

    def write(self, late: float, where: str):
        self.reported += 1
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        entry = f"=== {stamp} – the window didn't answer for {late:.1f} s; it was here:\n{where}\n"
        try:
            old = self.log_path.read_text(encoding="utf-8") if self.log_path.exists() else ""
        except OSError:
            old = ""
        parts = [p for p in old.split("=== ") if p.strip()][-(self.KEEP - 1):]
        try:
            self.log_path.write_text("".join("=== " + p for p in parts) + entry, encoding="utf-8")
        except OSError:
            pass
