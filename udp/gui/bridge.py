"""Thread-safe bridge: manager/converter events (worker threads) -> Qt signals (GUI thread).

Signals emitted from a worker thread are delivered through a queued connection to slots of
QObjects living in the GUI thread, so widgets are only ever touched by the GUI thread.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal, Slot


class Bridge(QObject):
    download_event = Signal(str, object)     # event, DownloadItem | None
    convert_event = Signal(str, object)      # event, ConvertJob
    add_request = Signal(object)             # dict from browser extension / second instance
    grab_request = Signal(object)            # page url (str) or {url, cookies} for the grabber
    take_request = Signal(object)            # Phase 142: the one thing pointed at in the browser (udp/take.py)
    show_window = Signal()


class _Worker(QObject):
    _done = Signal(object)
    _failed = Signal(str)

    def __init__(self, on_done, on_error):
        super().__init__()
        self.on_done = on_done
        self.on_error = on_error
        self._done.connect(self._deliver_done)       # bound slot -> queued to GUI thread
        self._failed.connect(self._deliver_failed)

    @Slot(object)
    def _deliver_done(self, res):
        try:
            if self.on_done:
                self.on_done(res)
        finally:
            _alive.discard(self)

    @Slot(str)
    def _deliver_failed(self, msg):
        try:
            if self.on_error:
                self.on_error(msg)
        finally:
            _alive.discard(self)


_alive: set[_Worker] = set()


def run_in_thread(fn, on_done=None, on_error=None) -> None:
    """Run fn() in a background thread; call on_done(result) / on_error(msg) in the GUI thread.
    Must be called from the GUI thread."""
    w = _Worker(on_done, on_error)
    _alive.add(w)

    def target():
        try:
            res = fn()
        except Exception as e:  # noqa: BLE001
            w._failed.emit(str(e) or e.__class__.__name__)
        else:
            w._done.emit(res)

    threading.Thread(target=target, daemon=True).start()


class _Relay(QObject):
    call = Signal(object)

    @Slot(object)
    def run(self, fn):
        fn()


_relay: _Relay | None = None


def init_ui_relay() -> None:
    """Create the relay on the GUI thread (pages call this in their constructor)."""
    global _relay
    if _relay is None:
        _relay = _Relay()
        _relay.call.connect(_relay.run)          # bound slot of a GUI-thread object -> queued delivery


def ui(fn) -> None:
    """Run fn() on the GUI thread; safe to call from any worker thread (e.g. progress updates)."""
    _relay.call.emit(fn)
