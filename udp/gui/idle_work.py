"""Phase 92 – smooth on an ordinary CPU.

* **IdleBuilder** – the heavy pages (Video & Audio and its Editor, PDF Tools, Library, Player …) are made while
  you aren't using the app: one at a time, only after 1.2 s without a key or a click, never while a window or
  menu is open over it. A page made like that opens at once when you click it. (Measured on a 2-core test PC:
  Video & Audio's first open 1.9 s → under 0.1 s; PDF Tools 3.7 s → under 0.1 s.)
* **FreezeWatch** – a small thread checks every half second that the window is still answering. When it hasn't
  answered for 2 seconds, what it was doing is written to `freezes.log` in the app's data folder (the place in
  the code, not your files or text) – so a freeze you see can be fixed, not guessed at. Nothing is sent anywhere;
  the log keeps the last 20 freezes.
"""
from __future__ import annotations

import sys
import threading
import time
import traceback

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication

from . import theme

from .. import paths

QUIET_S = 1.2                 # seconds without input before idle work goes on
FIRST_DELAY_MS = 2500         # (after the window opens: its own first work first)


class IdleBuilder(QObject):
    """steps: callables returning True when they did some work (False: nothing left for that step)."""

    def __init__(self, steps, parent=None):
        super().__init__(parent)
        self.steps = list(steps)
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
        if self._busy():
            self.timer.start()
            return
        name, fn = self.steps[0]
        try:
            more = fn()
        except Exception:  # noqa: BLE001 – a page that can't be made now is made when it is opened, as before
            more = False
        if not more:
            self.steps.pop(0)
        else:
            self.done.append(name)
        self.timer.start()


class FreezeWatch:
    """Notices a window that stopped answering (see the module's text)."""

    LIMIT_S = 2.0
    KEEP = 20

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
            frame = sys._current_frames().get(self._main)
            stack = traceback.extract_stack(frame, limit=14) if frame is not None else []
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
