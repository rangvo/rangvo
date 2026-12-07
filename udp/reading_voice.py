"""A natural reading voice (Phase 91) – Kokoro, on the CPU, offline after one download.

The Reader read aloud with the PC's own voice (QTextToSpeech – flat and robotic on most Windows PCs). Kokoro-82M
(Apache-2.0, by hexgrad) is a small open speech model that sounds like a person reading; kokoro-onnx (MIT) runs it
with ONNX Runtime, espeak-ng (GPL-3.0, through phonemizer and espeakng-loader) turns the words into sounds first.

What makes it sound read *well*, not just clearly – the text is planned before it is spoken (`plan`):
* **pauses where a reader takes them** – a breath after a sentence, longer after a paragraph, longer still after a
  heading or a trailing "…" / "—";
* **dialogue apart from the telling** – words in quotes are spoken a little livelier, and in a second voice if
  you choose one;
* **pace that follows the text** – long, winding sentences a touch slower, headings slow and clear, short
  exclamations quicker;
* **the language of each piece** – Hindi (Devanagari) in a Hindi voice, English in the English one; Bengali and
  other languages Kokoro doesn't speak are left to the PC's own voice;
* line-end hyphens joined ("exam-/ple"), page furniture (a lone page number) skipped.

Emotions (sad, excited…) come later (the owner: "natural voice now, emotions later").

The model (325 MB, the full-precision one – twice as quick on a CPU as the 88 MB int8 one, measured) and the voices
(28 MB) are downloaded once into the app's data folder, checked by SHA-256. Pieces are made in a background thread a
few ahead of the one playing, so the window never waits; `speed_ratio` tells how quickly this PC makes them.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass

from . import paths

log = logging.getLogger(__name__)

RATE = 24000
RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {"model": ("kokoro-v1.0.onnx", "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5", 325532387),
         "voices": ("voices-v1.0.bin", "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d", 28214398)}
MB = 354

# (id, name shown, language) – a short list of the best of Kokoro's voices
VOICES = [("af_heart", "Heart (US, woman)", "en-us"), ("af_bella", "Bella (US, woman)", "en-us"),
          ("am_michael", "Michael (US, man)", "en-us"), ("am_fenrir", "Fenrir (US, man)", "en-us"),
          ("bf_emma", "Emma (UK, woman)", "en-gb"), ("bm_george", "George (UK, man)", "en-gb"),
          ("bm_fable", "Fable (UK, man)", "en-gb"), ("hf_alpha", "Alpha (Hindi, woman)", "hi"),
          ("hm_omega", "Omega (Hindi, man)", "hi")]
VOICE_LANG = {v: lang for v, _n, lang in VOICES}
HINDI_VOICE = {"woman": "hf_alpha", "man": "hm_omega"}

PAUSE = {"sentence": 0.32, "question": 0.38, "trail": 0.5, "paragraph": 0.7, "heading": 0.85, "clause": 0.06}
LONG = 22                   # (a sentence longer than this many words is spoken in parts, at its commas)
ABBREV = {"mr", "mrs", "ms", "dr", "st", "prof", "sr", "jr", "vs", "etc", "e.g", "i.e", "no", "fig", "vol", "ch",
          "p", "pp", "approx", "dept", "mt", "lt", "col", "gen", "rev", "u.s", "u.k"}


@dataclass
class Piece:
    text: str
    kind: str = "say"           # "say" | "dialogue" | "heading"
    lang: str = "en"            # "en" | "hi" | "other" (spoken by the PC's own voice)
    speed: float = 1.0          # × the speed you chose
    pause: float = 0.0          # seconds of quiet after it
    start: int = 0              # where it is in the planned text (to show what is being read)
    page: int = -1              # the book's page it is on (the Reader turns to it as it is heard)


# ------------------------------------------------------------------ the parts
def folder():
    d = paths.data_dir() / "voices" / "kokoro"
    d.mkdir(parents=True, exist_ok=True)
    return d


def have_engine() -> bool:
    """kokoro-onnx and its helpers are installed (a part of the app's Python packages)."""
    import importlib.util
    try:
        return all(importlib.util.find_spec(m) is not None for m in ("kokoro_onnx", "onnxruntime",
                                                                       "espeakng_loader"))
    except (ImportError, ValueError):
        return False


def have_model() -> bool:
    return all((folder() / name).is_file() for name, _s, _b in FILES.values())


def available() -> bool:
    return have_engine() and have_model()


def download(progress=None, stop: threading.Event | None = None) -> None:
    """The model and the voices, once – each checked against its SHA-256 (a wrong file is never kept)."""
    import hashlib
    import urllib.request
    total = sum(b for _n, _s, b in FILES.values())
    done = 0
    for name, sha, size in FILES.values():
        dest = folder() / name
        if dest.is_file():
            done += size
            continue
        tmp = str(dest) + ".part"
        h = hashlib.sha256()
        try:
            req = urllib.request.Request(RELEASE + name, headers={"User-Agent": "Rangvo"})
            with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:   # noqa: S310 (fixed address)
                while True:
                    if stop is not None and stop.is_set():
                        raise InterruptedError("Stopped")
                    chunk = r.read(512 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    done += len(chunk)
                    if progress:
                        progress(min(0.999, done / total))
            if h.hexdigest() != sha:
                raise RuntimeError("The voice download isn't the expected file (its SHA-256 differs) – nothing "
                                   "was kept")
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    if progress:
        progress(1.0)


def remove() -> int:
    """Free the space (the voice is downloaded again when it is chosen again)."""
    freed = 0
    for name, _s, _b in FILES.values():
        p = folder() / name
        if p.is_file():
            freed += p.stat().st_size
            p.unlink()
    return freed


# ------------------------------------------------------------------ planning the reading
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_OTHER_SCRIPT = re.compile(r"[ঀ-෿؀-ۿЀ-ӿ一-鿿぀-ヿ가-힯]")
_LATIN = re.compile(r"[A-Za-z]")
_QUOTE = re.compile(r"“[^”]{1,600}”|\"[^\"]{1,600}\"|‘[^’]{2,600}’(?=[\s,.!?;:—–-]|$)")


def language_of(text: str) -> str:
    dev, other, lat = (len(r.findall(text)) for r in (_DEVANAGARI, _OTHER_SCRIPT, _LATIN))
    if dev and dev >= max(other, lat):
        return "hi"
    if other and other >= lat:
        return "other"
    return "en"


def tidy(text: str) -> str:
    """A page's text as a reader would say it: hyphens at line ends joined, lines of a paragraph run together,
    lone page numbers and running heads dropped, paragraphs kept (a blank line)."""
    text = text.replace("\r", "").replace("­", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    paras = []
    for para in re.split(r"\n\s*\n", text):
        lines = [ln.strip() for ln in para.split("\n") if ln.strip()]
        lines = [ln for ln in lines if not re.fullmatch(r"[\divxlcIVXLC\s.\-–—]{1,8}", ln)]   # (page numbers)
        if not lines:
            continue
        joined = ""
        for ln in lines:
            if joined and (_is_heading(joined) and not joined.endswith((",", ";"))) and len(lines) > 1 \
                    and ln[:1].isupper() and joined == lines[0]:
                paras.append(joined)                       # (a heading on its own line, the text right under it)
                joined = ln
            else:
                joined = f"{joined} {ln}" if joined else ln
        paras.append(joined)
    return "\n\n".join(paras)


def _is_heading(para: str) -> bool:
    words = para.split()
    return 0 < len(words) <= 8 and not re.search(r"[.!?,;:…”\"]$", para) and para[:1].isupper() or \
        bool(re.fullmatch(r"(chapter|part|book|section|prologue|epilogue)\b.{0,40}", para, re.I))


def _sentences(para: str):
    """(start, end) of each sentence of a paragraph – not split after Mr. / e.g. / an initial."""
    out, start = [], 0
    for m in re.finditer(r"[.!?…]+[”\"’)]*(?=\s+[“\"‘(]?[A-Z0-9ऀ-ॿ])|[।॥]\s*", para):
        end = m.end()
        before = para[start:m.start()].split()
        last = before[-1].lower().rstrip(".") if before else ""
        if m.group().startswith(".") and (last in ABBREV or (len(last) == 1 and last.isalpha())):
            continue
        out.append((start, end))
        start = end
        while start < len(para) and para[start].isspace():
            start += 1
    if start < len(para):
        out.append((start, len(para)))
    return out


def _clauses(text: str, kind: str, start: int):
    """A long sentence in parts at its commas / semicolons / dashes (each at least 7 words), so the first part
    is spoken while the rest is still being made – the parts follow each other with only a breath between."""
    if len(text.split()) <= LONG:
        return [(text, kind, start)]
    out, a = [], 0
    for m in re.finditer(r"[,;:]\s+|\s+[—–]\s+", text):
        if len(text[a:m.start()].split()) >= 7 and len(text[m.end():].split()) >= 7:
            out.append((text[a:m.end()].strip(), kind, start + a))
            a = m.end()
    out.append((text[a:].strip(), kind, start + a))
    return out


def plan(text: str) -> list[Piece]:
    """The pieces to speak, with their pauses and pace."""
    pieces: list[Piece] = []
    text = tidy(text)
    pos = 0
    for para in text.split("\n\n"):
        base = text.find(para, pos)
        pos = base + len(para)
        if _is_heading(para):
            pieces.append(Piece(para, "heading", language_of(para), 0.92, PAUSE["heading"], base))
            continue
        for a, b in _sentences(para):
            sent = para[a:b].strip()
            if not sent:
                continue
            words = len(sent.split())
            end = sent.rstrip("”\"’) ")
            if end.endswith(("…", "...", "—", "–")):
                pause = PAUSE["trail"]
            elif end.endswith("?"):
                pause = PAUSE["question"]
            else:
                pause = PAUSE["sentence"]
            pace = 0.95 if words > 28 else (1.04 if end.endswith("!") and words <= 8 else 1.0)
            # dialogue in quotes apart from the telling around it
            parts, last = [], 0
            for m in _QUOTE.finditer(sent):
                if m.start() > last:
                    parts.append((sent[last:m.start()], "say", last))
                parts.append((m.group(), "dialogue", m.start()))
                last = m.end()
            if last < len(sent):
                parts.append((sent[last:], "say", last))
            parts = [(t.strip(" ,"), k, s) for t, k, s in parts if re.search(r"\w", t)]
            parts = [q for t, k, s in parts for q in _clauses(t, k, s)]
            for i, (t, kind, s) in enumerate(parts):
                tail = pause if i == len(parts) - 1 else (PAUSE["clause"] if parts[i + 1][1] == kind else 0.12)
                pieces.append(Piece(t, kind, language_of(t), pace * (1.04 if kind == "dialogue" else 1.0), tail,
                                    base + a + s))
        if pieces:
            pieces[-1].pause = max(pieces[-1].pause, PAUSE["paragraph"])
    return pieces


# ------------------------------------------------------------------ speaking
class Narrator:
    """Kokoro with the chosen voices (loaded once – about a second – in a background thread)."""

    def __init__(self, voice: str = "af_heart", dialogue_voice: str = "", hindi_voice: str = "hf_alpha"):
        self.voice = voice if voice in VOICE_LANG else "af_heart"
        self.dialogue_voice = dialogue_voice if dialogue_voice in VOICE_LANG else ""
        self.hindi_voice = hindi_voice
        self._k = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._k is None:
                import onnxruntime as ort
                from kokoro_onnx import Kokoro
                so = ort.SessionOptions()
                so.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 2) - 1))   # (one core left for you)
                sess = ort.InferenceSession(str(folder() / FILES["model"][0]), so,
                                            providers=["CPUExecutionProvider"])
                self._k = Kokoro.from_session(sess, str(folder() / FILES["voices"][0]))
        return self._k

    def voice_for(self, piece: Piece) -> tuple[str, str]:
        if piece.lang == "hi":
            return self.hindi_voice, "hi"
        v = self.dialogue_voice if piece.kind == "dialogue" and self.dialogue_voice else self.voice
        lang = VOICE_LANG.get(v, "en-us")
        if lang == "hi":                                  # (a Hindi voice chosen, English text: an English voice)
            v, lang = "af_heart", "en-us"
        return v, lang

    def render(self, piece: Piece, speed: float = 1.0):
        """The piece as 24 kHz mono float32 samples, its pause after it included."""
        import numpy as np
        k = self.load()
        v, lang = self.voice_for(piece)
        sp = max(0.5, min(2.0, speed * piece.speed))
        samples, _sr = k.create(piece.text, voice=v, speed=sp, lang=lang, trim=True)
        quiet = np.zeros(int(RATE * piece.pause / max(0.6, speed)), np.float32)
        return np.concatenate([np.asarray(samples, np.float32), quiet])


class Reading:
    """Makes the pieces a few ahead of the one playing (a background thread); `next()` hands them over in order:
    (index, piece, samples) – samples None for a piece the PC's own voice must say (another language) – then None
    at the end. More pieces can be added while it reads (`add` – the next pages), `close()` says there are no more.
    `speed_ratio`: seconds to make one second of speech here (above 1: this PC can't keep up)."""

    AHEAD = 3

    def __init__(self, pieces: list[Piece], narrator: Narrator, speed: float = 1.0, render=None,
                 closed: bool = True):
        self.pieces = list(pieces)
        self.narrator = narrator
        self.speed = speed
        self._render = render or narrator.render
        self.q: queue.Queue = queue.Queue(self.AHEAD)
        self.stop_event = threading.Event()
        self.closed = closed
        self.error = ""
        self._made = 0.0
        self._took = 0.0
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    @property
    def speed_ratio(self) -> float:
        return self._took / self._made if self._made else 0.0

    def add(self, pieces: list[Piece]) -> None:
        self.pieces.extend(pieces)          # (list.extend is atomic – the reading thread only reads the list)

    def close(self) -> None:
        self.closed = True

    def _put(self, item):
        while not self.stop_event.is_set():
            try:
                self.q.put(item, timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    def _run(self):
        i = 0
        try:
            while not self.stop_event.is_set():
                if i >= len(self.pieces):
                    if self.closed:
                        break
                    time.sleep(0.05)
                    continue
                p = self.pieces[i]
                if p.lang == "other":
                    item = (i, p, None)
                else:
                    t = time.perf_counter()
                    samples = self._render(p, self.speed)
                    self._took += time.perf_counter() - t
                    self._made += len(samples) / RATE
                    item = (i, p, samples)
                if not self._put(item):
                    return
                i += 1
        except Exception as e:  # noqa: BLE001
            log.exception("reading voice")
            self.error = str(e) or e.__class__.__name__
        if not self.stop_event.is_set():
            self._put(None)

    def next(self, timeout: float = 0.0):
        """The next made piece, or "wait" when it isn't made yet."""
        try:
            return self.q.get(timeout=timeout) if timeout else self.q.get_nowait()
        except queue.Empty:
            return "wait"

    def stop(self):
        self.stop_event.set()
