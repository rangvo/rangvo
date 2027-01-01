"""Plays the natural reading voice (Phase 91): the pieces `reading_voice.Reading` makes in the background go to the
sound card as they come (Qt's QAudioSink, fed a little at a time by a timer – the window never waits). A piece in a
language Kokoro doesn't speak (Bengali …) is said by the PC's own voice, then the reading goes on."""
from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal

from .. import reading_voice as rv


class _Sink:
    """The sound card (24 kHz, mono, 16-bit). `None` from open() when there is no sound output."""

    def __init__(self, parent):
        from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
        dev = QMediaDevices.defaultAudioOutput()
        self.ok = not dev.isNull()
        if not self.ok:
            return
        f = QAudioFormat()
        f.setSampleRate(rv.RATE)
        f.setChannelCount(1)
        f.setSampleFormat(QAudioFormat.Int16)
        self.sink = QAudioSink(dev, f, parent)
        self.sink.setBufferSize(rv.RATE * 2 // 2)          # (half a second ahead in the sound card)
        self.io = self.sink.start()
        self.ok = self.io is not None

    def free(self) -> int:
        return self.sink.bytesFree()

    def write(self, data: bytes) -> int:
        return int(self.io.write(data))

    def queued(self) -> float:
        """Seconds of sound still to be heard in the card's buffer."""
        return max(0, self.sink.bufferSize() - self.sink.bytesFree()) / (rv.RATE * 2)

    def pause(self, on: bool):
        (self.sink.suspend if on else self.sink.resume)()

    def close(self):
        self.sink.stop()


class VoicePlayer(QObject):
    piece_started = Signal(int, object)     # (index, the Piece) – as it starts to be heard
    finished = Signal()                     # (the end reached)
    failed = Signal(str)
    slow = Signal(float)                    # this PC makes the voice slower than it is spoken (the ratio)

    TICK = 30

    def __init__(self, parent=None, sink_factory=None):
        super().__init__(parent)
        self._factory = sink_factory or _Sink
        self.reading: rv.Reading | None = None
        self.narrator: rv.Narrator | None = None
        self.sink = None
        self._buf = b""
        self._pending = []              # [(bytes position when it starts to be heard, index, piece)]
        self._written = 0
        self._ended = False
        self._paused = False
        self._told_slow = False
        self._system = None             # the PC's own voice, for the other languages
        self._system_busy = False
        self._held = None
        self._sent = b""                # (what went to the sound card last: given again to another one)
        if sink_factory is None:
            from . import sound_out
            out = sound_out.follow()
            if out is not None:
                out.changed.connect(self.other_card)
        self.timer = QTimer(self)
        self.timer.setInterval(self.TICK)
        self.timer.timeout.connect(self._tick)

    @property
    def playing(self) -> bool:
        return self.reading is not None

    def start(self, pieces, narrator: rv.Narrator, speed: float = 1.0, more: bool = False) -> bool:
        """Read the pieces (more=True: more will be added – `add`, then `close`)."""
        self.stop()
        if not pieces and not more:
            self.finished.emit()
            return False
        self.sink = self._factory(self)
        if not getattr(self.sink, "ok", False):
            self.sink = None
            self.failed.emit("There is no sound output on this PC.")
            return False
        self.narrator = narrator
        self.reading = rv.Reading(pieces, narrator, speed, closed=not more)
        self._buf, self._pending, self._written = b"", [], 0
        self._ended = self._paused = self._told_slow = False
        self._held = None
        self.timer.start()
        return True

    def add(self, pieces):
        if self.reading:
            self.reading.add(pieces)

    def close(self):
        if self.reading:
            self.reading.close()

    def other_card(self) -> None:
        """A speaker or headphones came (30 Dec 2026): the reading goes on there, with the words not yet heard."""
        if self.reading is None or self.sink is None:
            return
        new = self._factory(self)
        if not getattr(new, "ok", False):
            return
        left = int(self.sink.queued() * rv.RATE) * 2
        old, self.sink = self.sink, new
        old.close()
        if left:
            self._written -= left
            self._buf = self._sent[-left:] + self._buf
        self._sent = b""
        if self._paused:
            self.sink.pause(True)

    def pause(self, on: bool = True):
        self._paused = on
        if self.sink:
            self.sink.pause(on)

    def stop(self):
        self.timer.stop()
        if self.reading:
            self.reading.stop()
        self.reading = None
        if self.sink:
            self.sink.close()
        self.sink = None
        if self._system is not None:
            self._system.stop()
        self._system_busy = False

    # ------------------------------------------------------------- feeding the sound card
    def _tick(self):
        if self.reading is None or self._paused or self._system_busy:
            return
        heard = self._written - int(self.sink.queued() * rv.RATE * 2)
        while self._pending and self._pending[0][0] <= heard:
            _at, i, piece = self._pending.pop(0)
            self.piece_started.emit(i, piece)
        if self._held is not None and not self._buf and self.sink.queued() <= 0.01:
            while self._pending:                                  # (what was before it has been heard)
                _at, i, piece = self._pending.pop(0)
                self.piece_started.emit(i, piece)
            i, piece, _s = self._held
            self._held = None
            self._say_system(i, piece)
            return
        while len(self._buf) < rv.RATE and not self._ended and self._held is None:   # (half a second at hand)
            item = self.reading.next()
            if item == "wait":
                break
            if item is None:
                self._ended = True
                break
            i, piece, samples = item
            if samples is None:                    # (another language: the PC's own voice, once this is heard)
                self._held = item
                break
            import numpy as np
            pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
            self._pending.append((self._written + len(self._buf), i, piece))
            self._buf += pcm
        if self._buf:
            n = min(len(self._buf), self.sink.free())
            n -= n % 2
            if n > 0:
                w = self.sink.write(self._buf[:n])
                self._written += w
                self._sent = (self._sent + self._buf[:w])[-rv.RATE * 2:]
                self._buf = self._buf[w:]
        r = self.reading.speed_ratio
        if r > 1.05 and not self._told_slow and self.reading._made > 6:
            self._told_slow = True
            self.slow.emit(r)
        if self.reading.error:
            msg = self.reading.error
            self.stop()
            self.failed.emit(msg)
            return
        if self._ended and not self._buf and self._held is None and self.sink.queued() <= 0.01:
            while self._pending:
                _at, i, piece = self._pending.pop(0)
                self.piece_started.emit(i, piece)
            self.stop()
            self.finished.emit()

    def _say_system(self, i, piece):
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
        except Exception:  # noqa: BLE001
            return                                                # (skipped: nothing can say it)
        if self._system is None:
            self._system = QTextToSpeech(self)
            self._system.stateChanged.connect(self._system_state)
        self._system_busy = True
        self.piece_started.emit(i, piece)
        self._system.say(piece.text)

    def _system_state(self, state):
        from PySide6.QtTextToSpeech import QTextToSpeech
        if state in (QTextToSpeech.Ready, QTextToSpeech.Error) and self._system_busy:
            self._system_busy = False
