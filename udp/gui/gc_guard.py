"""Phase 109 – Python's garbage collector runs on the GUI thread only, from the event loop.

Python frees most objects at once; objects that point at each other (a cycle – a widget and a lambda connected to
it, a closure kept by a timer) wait for the garbage collector. Python starts that collector on its own, in whichever
thread happens to make the next object: a download or painter thread, or the GUI thread in the middle of a paint, an
event filter or the Windows-message hook. A Qt object freed there is destroyed while Qt is still using it, or on the
wrong thread – Windows ends the app with an access violation at a random place. Three crash reports (27 Nov
`theme.eventFilter`, 28 Nov the hotkey filter, 4 Dec an icon being drawn) stopped in exactly such places.

So the automatic collector is switched off and a timer on the GUI thread runs it instead, with Python's own limits
(the same amount of collecting, only at a safe moment: between two events, never inside one). The pattern is the
one pyqtgraph uses for the same reason."""
from __future__ import annotations

import gc
import threading

from PySide6.QtCore import QObject, QTimer

INTERVAL_MS = 250


class _Collector(QObject):
    def __init__(self, parent=None, interval_ms: int = INTERVAL_MS):
        super().__init__(parent)
        self.threshold = gc.get_threshold()
        self.runs = 0
        self.timer = QTimer(self)
        self.timer.setInterval(int(interval_ms))
        self.timer.timeout.connect(self.check)
        self.timer.start()

    def check(self) -> int:
        """Collect what Python would have collected by now (the youngest objects first, older ones less often)."""
        if threading.current_thread() is not threading.main_thread():
            return 0
        l0, l1, l2 = gc.get_count()
        t0, t1, t2 = self.threshold
        found = 0
        if l0 > t0:
            self.runs += 1
            found = gc.collect(0)
            if l1 > t1:
                found += gc.collect(1)
                if l2 > t2:
                    found += gc.collect(2)
        return found


_collector: _Collector | None = None


def install(app) -> bool:
    """Switch Python's own collector off and collect from `app`'s event loop instead (GUI thread; once)."""
    global _collector
    if _collector is not None or app is None:
        return False
    if threading.current_thread() is not threading.main_thread():
        return False
    _collector = _Collector(app)
    gc.disable()
    return True


def settle() -> None:
    """Phase 140: what the app keeps for good (its modules, the 1,800 video sites, its pages: 170,000 objects) is set aside:
    every full collection looked through all of it, 50–100 ms on the GUI thread. Called in a quiet moment after the start."""
    if threading.current_thread() is threading.main_thread():
        gc.collect()
        gc.freeze()


def installed() -> bool:
    return _collector is not None


def collect_if_due() -> int:
    """Run the check now (the GUI thread, outside any Qt event – e.g. between two tests)."""
    return _collector.check() if _collector is not None else 0


def uninstall() -> None:
    """Back to Python's own collector (tests)."""
    global _collector
    if _collector is not None:
        try:
            _collector.timer.stop()
            _collector.deleteLater()
        except RuntimeError:                      # (its Qt side already gone with the app)
            pass
        _collector = None
    gc.enable()
