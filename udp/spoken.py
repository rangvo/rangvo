"""Phase 145b: what is said in a film – read from its subtitles, or written down from the speech on this PC – so that the
Player can show it while it is being made, find a word in it and jump there.

Nothing leaves the PC. The speech is written down by the same engine as the Editor's captions (vsmart), a minute at a time,
beginning where you are watching: the first lines are there while the rest of the film is still being listened to."""
from __future__ import annotations

import bisect
import logging
import os
import re
import tempfile
import threading

from . import paths, vsmart, vsubs

log = logging.getLogger(__name__)
PIECE = 60.0                 # seconds of sound listened to at once
FIRST = 24.0                 # the first piece is short: something to read soon
MARK = ".speech"             # Film.speech.srt: made by Rangvo from the speech

_TAG = re.compile(r"<[^>]*>|\{[^}]*\}")


def cues_of(path: str) -> list[tuple[float, float, str]]:
    """The lines of a text subtitle file: [(start, end, text)] in the order of time."""
    text = vsubs.read_text(path).replace("\r\n", "\n").replace("\r", "\n")
    ext = os.path.splitext(path)[1].lower()
    out = []
    if ext in (".ass", ".ssa"):
        for ln in text.split("\n"):
            if not ln.startswith("Dialogue:"):
                continue
            f = ln.split(":", 1)[1].split(",", 9)
            if len(f) == 10:
                a, b = _secs(f[1]), _secs(f[2])
                words = _TAG.sub("", f[9]).replace(r"\N", " ").replace(r"\n", " ").replace(r"\h", " ").strip()
                if a is not None and b is not None and words:
                    out.append((a, b, words))
    else:
        if ext == ".vtt" or text.lstrip("\ufeff").startswith("WEBVTT"):
            text = vsubs.vtt_to_srt(text)
        for block in re.split(r"\n\s*\n", text):
            lines = block.strip().split("\n")
            i = next((k for k, ln in enumerate(lines) if "-->" in ln), -1)
            if i < 0:
                continue
            a, _s, b = lines[i].partition("-->")
            a, b = _secs(a), _secs(b.strip().split(" ")[0])
            words = " ".join(_TAG.sub("", ln).strip() for ln in lines[i + 1:]).strip()
            if a is not None and b is not None and words:
                out.append((a, b, words))
    out.sort(key=lambda c: c[0])
    return out


def _secs(t: str) -> float | None:
    m = re.search(r"(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?", t)
    if not m:
        return None
    return int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + (float("0." + m.group(4)) if m.group(4) else 0.0)


def line_at(cues: list, t: float) -> int:
    """The line spoken at `t` – or the last one before it (-1: none yet)."""
    return bisect.bisect_right(cues, (t + 0.05, float("inf"), "")) - 1


def find(cues: list, words: str) -> list[int]:
    """The lines that contain these words (each of them, in any order; also over the end of a line)."""
    want = words.casefold().split()
    if not want:
        return []
    low = [c[2].casefold() for c in cues]
    out = []
    for i, ln in enumerate(low):
        if all(w in ln for w in want):
            out.append(i)
        elif len(want) > 1 and i + 1 < len(low) and " ".join(want) in f"{ln} {low[i + 1]}" and \
                " ".join(want) not in low[i + 1]:
            out.append(i)
    return out


def speech_file(video: str, english: bool = False) -> str:
    """Where the lines made from the speech are kept: beside the film; where nothing may be written, in Rangvo's own folder."""
    end = MARK + (".en" if english else "") + ".srt"
    beside = os.path.splitext(video)[0] + end
    if os.path.exists(beside) or _writable(os.path.dirname(beside) or "."):
        return beside
    import hashlib
    d = paths.data_dir() / "speech"
    d.mkdir(parents=True, exist_ok=True)
    return str(d / (hashlib.sha1(os.path.normcase(os.path.abspath(video)).encode("utf-8")).hexdigest()[:20] + end))


def _writable(folder: str) -> bool:
    try:
        fd, p = tempfile.mkstemp(dir=folder, prefix=".rangvo")
        os.close(fd)
        os.remove(p)
        return True
    except OSError:
        return False


def _quiet_end(audio, earliest: float) -> float:
    """Where to end this piece: the quietest place after `earliest`, so that no word is cut in two."""
    lv = vsmart.levels(audio, 0.05)
    k = int(earliest / 0.05)
    if k >= len(lv) - 6:
        return len(audio) / vsmart.RATE
    best, at = None, len(lv)
    for i in range(k, len(lv) - 5):
        loud = float(lv[i:i + 5].mean())
        if best is None or loud < best:
            best, at = loud, i + 2
    return at * 0.05


class SpeechLines(threading.Thread):
    """Writes down what is said in `video`, from `begin` to the end, then what comes before. After each piece the file is
    written again and `told("lines", cues)` is called; at the end `told("done", language)` or `told("failed", words)`.
    (All from this thread.)"""

    def __init__(self, video: str, out: str, dur: float, begin: float = 0.0, model: str = "base", language: str = "",
                 translate: bool = False, told=None):
        super().__init__(daemon=True, name="speech-lines")
        self.video, self.out, self.dur, self.begin = video, out, float(dur), max(0.0, min(begin, dur))
        self.model, self.language, self.translate = model, language, translate
        self.told = told or (lambda *_a: None)
        self.halt = threading.Event()
        self.cues: list[tuple[float, float, str]] = []
        self.heard = 0.0                              # seconds of the film listened to so far

    def cancel(self) -> None:
        self.halt.set()

    def run(self) -> None:
        try:
            if not vsmart.available():
                raise vsmart.SmartError("Subtitles from the speech need the speech engine – Settings → Features & engines")
            if not vsmart.have_model(self.model):
                vsmart.get_model(self.model, lambda d, t: self.told("getting", d / max(1, t)), self.halt)
            start = max(0.0, self.begin - 2.0)
            spans = [(start, self.dur)] + ([(0.0, start)] if start > 1.0 else [])
            piece = FIRST
            for a, end in spans:
                while a < end - 0.2:
                    if self.halt.is_set():
                        raise vsmart.Stopped()
                    a = self._piece(a, min(end, a + piece), end)
                    piece = PIECE
            if not self.cues:
                raise vsmart.SmartError("No speech was heard in this film")
            self.told("done", self.language)
        except vsmart.Stopped:
            self.told("stopped", None)
        except Exception as e:  # noqa: BLE001 – (said in the panel)
            log.warning("speech lines: %s", e, exc_info=not isinstance(e, vsmart.SmartError))
            self.told("failed", str(e))

    def _piece(self, a: float, b: float, end: float) -> float:
        audio = vsmart.read_sound(self.video, a, b - a)
        if not len(audio):
            return end                                                     # (the sound ends before the picture)
        long = len(audio) / vsmart.RATE
        if b < end - 0.2:
            long = _quiet_end(audio, long * 0.75)
            audio = audio[:int(long * vsmart.RATE)]
        segs, lang = vsmart.transcribe(audio, self.model, self.language, self.translate, None, self.halt)
        self.language = self.language or (lang if segs else "")            # (heard once: the same for the whole film)
        new = [(round(a + x, 3), round(a + y, 3), t) for x, y, t in vsmart.cues(segs)]
        self.heard += long
        if new:
            self.cues = sorted(self.cues + new)
            self._write()
        self.told("lines", list(self.cues))
        return a + max(long, 1.0)

    def _write(self) -> None:
        part = self.out + ".part"
        with open(part, "w", encoding="utf-8", newline="\n") as f:
            f.write(vsmart.srt(self.cues))
        os.replace(part, self.out)
