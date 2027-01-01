"""Rangvo follows the PC's sound (30 Dec 2026, the owner: a video is playing, the speaker is switched on, and nothing is
heard until you stop and play again). One place for everything that plays or records:

- every mpv player goes on without a sound card (`audio-fallback-to-null`) instead of giving its sound up for good;
- a speaker, headphones or a Bluetooth device that comes, goes or becomes Windows' choice: the players open the sound again
  where they are, the film goes on;
- while a player has no sound card although Windows has one, it is tried again by itself (a Bluetooth speaker is often
  announced a moment before it can be used).

Nothing here waits in the window's thread. `follow()` is called when the first player is made; `changed` and `mics` tell the
parts that don't use mpv (Qt's player, the reading voice, the microphone lists)."""
from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QTimer, Signal

from .. import mpv_setup

log = logging.getLogger(__name__)
SETTLE = 700             # ms after Windows' word: one device comes as several messages
AGAIN = (2000, 2000, 4000, 8000, 15000)      # ms between tries while a player is still without a sound card


class SoundOut(QObject):
    changed = Signal()           # another way out for the sound
    mics = Signal()              # a microphone came or went

    def __init__(self, parent=None, devices=None):
        super().__init__(parent)
        if devices is None:
            from PySide6.QtMultimedia import QMediaDevices
            devices = QMediaDevices(self)
        self.dev = devices
        self.seen = self._outputs()
        self.heard = self._inputs()
        self.tries = 0
        self.settle = QTimer(self, singleShot=True, interval=SETTLE)
        self.settle.timeout.connect(self._look)
        self.again = QTimer(self, singleShot=True, interval=AGAIN[0])
        self.again.timeout.connect(self._missing)
        self.dev.audioOutputsChanged.connect(self._told)
        self.dev.audioInputsChanged.connect(self._inputs_told)
        self.again.start()

    def _told(self) -> None:
        self.settle.start()

    def _outputs(self) -> tuple:
        try:
            return (bytes(self.dev.defaultAudioOutput().id()), tuple(sorted(bytes(d.id()) for d in self.dev.audioOutputs())))
        except Exception:  # noqa: BLE001
            return (b"", ())

    def _inputs(self) -> tuple:
        try:
            return tuple(sorted(bytes(d.id()) for d in self.dev.audioInputs()))
        except Exception:  # noqa: BLE001
            return ()

    def _inputs_told(self) -> None:
        now = self._inputs()
        if now != self.heard:
            self.heard = now
            self.mics.emit()

    def _look(self) -> None:
        """What Windows has now. Its choice is another one, or there was none: open the sound again everywhere."""
        now, was = self._outputs(), self.seen
        self.seen = now
        self.tries = 0
        self.again.start(AGAIN[0])
        if not now[0]:
            return                                           # (none at all: mpv goes on silently by itself)
        if now[0] != was[0] or not was[1]:
            log.info("the sound goes another way now")
            mpv_setup.sound_again()
            self.changed.emit()
        else:
            mpv_setup.sound_again(only_missing=True)

    def _missing(self) -> None:
        """A player still without a sound card while Windows has one: once more, less and less often."""
        lost = bool(self.seen[0]) and mpv_setup.sound_again(only_missing=True)
        self.tries = min(self.tries + 1, len(AGAIN) - 1) if lost else 0
        self.again.start(AGAIN[self.tries])


_one: SoundOut | None = None


def follow() -> SoundOut | None:
    """The one follower, made on first use (window's thread). None where Qt has no sound part."""
    global _one
    if _one is None:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None:
            return None
        try:
            _one = SoundOut(app)
            _one.destroyed.connect(_gone)
        except Exception as e:  # noqa: BLE001 – (the players still work, as before)
            log.info("the sound devices can't be followed: %s", e)
    return _one


def _gone() -> None:
    global _one
    _one = None
