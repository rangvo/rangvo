"""Smart editing for the video editor (Phase 56) – everything runs on this PC, nothing is uploaded:

* **Quiet parts** – the sound's loudness every 20 ms; long stretches below a level (found from the clip's own noise
  floor, or set by you) are cut out, keeping a little air round the words (as auto-editor does).
* **No voice** – Silero voice detection (bundled with faster-whisper, a 2 MB model in the package): what isn't
  speech is cut out, music and noise included.
* **Speech to text** – Whisper (faster-whisper / CTranslate2, int8 on the processor): subtitles timed word by word,
  optionally translated to English; "um", "uh" … can be cut out from the word times. The model is downloaded once
  from Hugging Face (Systran's faster-whisper conversions of OpenAI's Whisper, MIT licence) into the AI folder.
* **Scene changes** – how much the picture changes from frame to frame (small frames, colour difference); a jump
  well above the recent level is a cut.
* **Auto reframe** – where the subject is (faces with OpenCV's face finder, else what moves) a few times a second,
  smoothed, as position keyframes on a clip that fills a vertical or square frame.

All times here are seconds in the clip's file (from `fsrc`); the editor turns them into timeline times. No widgets."""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading

from .tools import ffmpeg_exe

log = logging.getLogger(__name__)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
RATE = 16000                                     # sound for analysis: 16 kHz mono
PAUSE_PAD = 0.2      # Phase 90: the sound kept either side of a cut pause (0.15 clipped a soft first sound in a
#                      noisy room on the test talk; 0.2 clipped nothing – compared with auto-editor, see PHASES)

WHISPER_MODELS = {                               # key: (name, Hugging Face repository, download size in MB)
    "tiny": ("Fast – tiny (75 MB)", "Systran/faster-whisper-tiny", 75),
    "base": ("Balanced – base (145 MB)", "Systran/faster-whisper-base", 145),
    "small": ("Accurate – small (480 MB)", "Systran/faster-whisper-small", 484),
    "medium": ("Most accurate – medium (1.5 GB, slow)", "Systran/faster-whisper-medium", 1530),
}
WHISPER_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")
LANGUAGES = {"": "Find it by itself", "en": "English", "hi": "Hindi", "bn": "Bengali", "ta": "Tamil",
             "te": "Telugu", "mr": "Marathi", "gu": "Gujarati", "kn": "Kannada", "ml": "Malayalam", "pa": "Punjabi",
             "ur": "Urdu", "ne": "Nepali", "ar": "Arabic", "fr": "French", "de": "German", "es": "Spanish",
             "pt": "Portuguese", "it": "Italian", "ru": "Russian", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
             "id": "Indonesian"}
FILLERS = {"um", "umm", "ummm", "uh", "uhh", "uhm", "er", "erm", "ah", "ahh", "hmm", "hm", "mm", "mmm", "eh"}


class SmartError(RuntimeError):
    """Something that can't be done, said in plain words."""


class Stopped(Exception):
    pass


# ------------------------------------------------------------------ sound
def _sound_blocks(path: str, fsrc: float, fspan: float, stop=None, progress=None):
    """The file's sound from fsrc for fspan seconds as 16 kHz mono float32, ten seconds at a time – so a film's sound can be
    stopped in the middle and says how far it is (30 Dec 2026: Stop did nothing until a whole film was read)."""
    import tempfile

    import numpy as np
    exe = ffmpeg_exe()
    if not exe:
        raise SmartError("FFmpeg not found – run setup.bat again")
    err = tempfile.TemporaryFile()
    proc = subprocess.Popen([exe, "-hide_banner", "-v", "error", "-nostdin", "-ss", f"{max(0.0, fsrc):.6f}", "-t",
                             f"{fspan:.6f}", "-i", path, "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"],
                            stdout=subprocess.PIPE, stderr=err, creationflags=NO_WINDOW)
    size, got, whole = RATE * 4 * 10, 0, max(1.0, fspan * RATE * 4)
    try:
        while True:
            if stop is not None and stop.is_set():
                raise Stopped()
            data = proc.stdout.read(size)
            if not data:
                break
            got += len(data)
            if progress:
                progress(min(1.0, got / whole))
            yield np.frombuffer(data[: len(data) // 4 * 4], np.float32)
        if proc.wait() != 0:
            err.seek(0)
            raise SmartError(err.read().decode("utf-8", "replace").strip()[-300:] or "the sound couldn't be read")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        err.close()


def read_sound(path: str, fsrc: float, fspan: float, stop=None, progress=None):
    """The file's sound from fsrc for fspan seconds as 16 kHz mono float32 (numpy)."""
    import numpy as np
    blocks = list(_sound_blocks(path, fsrc, fspan, stop, progress))
    return np.concatenate(blocks) if blocks else np.zeros(0, np.float32)


def quiet_in(path: str, fsrc: float, fspan: float, min_len: float = 0.5, pad: float = 0.15, stop=None, progress=None):
    """quiet_ranges() of a file's sound, only its levels kept: a two-hour film needs a few MB, not its whole sound (1 GB)."""
    import numpy as np
    lv, n = [], 0
    for x in _sound_blocks(path, fsrc, fspan, stop, progress):
        lv.append(levels(x))
        n += len(x)
    return _quiet(np.concatenate(lv) if lv else np.zeros(0, np.float32), n / RATE, None, min_len, pad, 0.02)


def levels(audio, step: float = 0.02):
    """Loudness (dBFS, RMS) every `step` seconds."""
    import numpy as np
    n = int(RATE * step)
    k = len(audio) // n
    if k == 0:
        return np.zeros(0, np.float32)
    x = audio[: k * n].reshape(k, n)
    rms = np.sqrt(np.mean(x * x, axis=1) + 1e-12)
    return (20 * np.log10(rms)).astype(np.float32)


def auto_threshold(lv) -> float:
    """A level just above the clip's own background noise: the quietest tenth plus 8 dB, between −60 and −25."""
    import numpy as np
    if len(lv) == 0:
        return -40.0
    floor = float(np.percentile(lv, 10))
    return max(-60.0, min(-25.0, floor + 8.0))


def _runs(mask, step: float):
    """(start, end) seconds of each run of True."""
    out, start = [], None
    for i, m in enumerate(mask):
        if m and start is None:
            start = i
        elif not m and start is not None:
            out.append((start * step, i * step))
            start = None
    if start is not None:
        out.append((start * step, len(mask) * step))
    return out


def _shrink(ranges, total: float, min_len: float, pad: float):
    """Keep `pad` seconds of air at each side (none at the clip's own ends) and drop what is shorter than min_len."""
    out = []
    for a, b in ranges:
        if b - a < min_len:
            continue
        a2 = a + (pad if a > 1e-6 else 0.0)
        b2 = b - (pad if b < total - 1e-6 else 0.0)
        if b2 - a2 >= 0.05:
            out.append((round(a2, 4), round(b2, 4)))
    return out


def quiet_ranges(audio, threshold_db: float | None = None, min_len: float = 0.5, pad: float = 0.15,
                 step: float = 0.02):
    """Stretches quieter than the threshold (None = found by itself), as (start, end) seconds from the start."""
    return _quiet(levels(audio, step), len(audio) / RATE, threshold_db, min_len, pad, step)


def _quiet(lv, total: float, threshold_db, min_len: float, pad: float, step: float):
    thr = auto_threshold(lv) if threshold_db is None else float(threshold_db)
    return _shrink(_runs(lv < thr, step), total, min_len, pad), thr


def speech_spans(audio, threshold: float = 0.5, min_silence: float = 0.3):
    """Where someone speaks (Silero voice detection): [(start, end)] seconds."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
    except ImportError:
        raise SmartError("Voice detection needs the faster-whisper package – run setup.bat again") from None
    ts = get_speech_timestamps(audio, VadOptions(threshold=threshold, min_silence_duration_ms=int(min_silence * 1000),
                                                 speech_pad_ms=80))
    return [(t["start"] / RATE, t["end"] / RATE) for t in ts]


def no_voice_ranges(audio, min_len: float = 0.5, pad: float = 0.15, threshold: float = 0.5):
    """The parts where nobody speaks (the gaps between speech)."""
    total = len(audio) / RATE
    gaps, pos = [], 0.0
    for a, b in speech_spans(audio, threshold):
        if a > pos:
            gaps.append((pos, a))
        pos = max(pos, b)
    if total > pos:
        gaps.append((pos, total))
    return _shrink(gaps, total, min_len, pad)


# ------------------------------------------------------------------ Whisper
_models: dict = {}
_model_lock = threading.Lock()


def available() -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except (ImportError, ValueError):
        return False


def model_dir(key: str) -> str:
    from .vlm import ai_dir
    return str(ai_dir() / "whisper" / key)


def have_model(key: str) -> bool:
    d = model_dir(key)
    return all(os.path.isfile(os.path.join(d, f)) for f in WHISPER_FILES)


def get_model(key: str, progress=None, stop=None) -> str:
    """Download a Whisper model once (resumes; the big file is checked against Hugging Face's SHA-256)."""
    from . import vlm
    if key not in WHISPER_MODELS:
        raise SmartError(f"Unknown speech model: {key}")
    name, repo, size_mb = WHISPER_MODELS[key]
    d = model_dir(key)
    os.makedirs(d, exist_ok=True)
    done_before = 0
    for f in WHISPER_FILES:
        dest = os.path.join(d, f)
        if os.path.isfile(dest):
            continue
        url = vlm._HF.format(repo=repo, rev="main", file=f)
        sha, _size = vlm._expected(url) if f == "model.bin" else ("", 0)

        def cb(done, total, base=done_before):
            if progress:
                progress(base + done, max(size_mb * 1_000_000, base + total))
        try:
            vlm._download(url, dest, cb, stop, f"{name} ({f})", sha)
        except vlm.VlmError as e:
            raise SmartError(str(e)) from None
        done_before += os.path.getsize(dest)
    return d


def load_model(key: str):
    with _model_lock:
        m = _models.get(key)
        if m is None:
            from faster_whisper import WhisperModel
            m = WhisperModel(model_dir(key), device="cpu", compute_type="int8",
                             cpu_threads=max(1, (os.cpu_count() or 2) - 1))
            _models.clear()                              # (one model in memory at a time)
            _models[key] = m
        return m


ISOLATE = True          # Phase 74: speech to text in the helper process (tests may run it here)
_IN_HELPER = False


def _use_helper() -> bool:
    if _IN_HELPER or not ISOLATE:
        return False
    try:
        from . import config
        return bool(getattr(config.load(), "heavy_in_helper", True))
    except Exception:  # noqa: BLE001
        return True


def transcribe(audio, key: str = "base", language: str = "", translate: bool = False, progress=None,
               stop=None) -> tuple[list[dict], str]:
    """Speech to text: ([{start, end, text, words: [(start, end, word)]}], language found). Phase 74: in the helper
    process (pdf_jobs "transcribe") – the speech engine (CTranslate2) is native code with a big model in memory; a
    crash or running out of memory there ends the helper, not the app, and Stop ends it at once."""
    if not available():
        raise SmartError("Speech to text needs the faster-whisper package – run setup.bat again")
    if not have_model(key):
        raise SmartError("The speech model isn't downloaded yet")
    if _use_helper():
        return _in_helper(audio, key, language, translate, progress, stop)
    model = load_model(key)
    total = max(0.01, len(audio) / RATE)
    segs, info = model.transcribe(audio, language=language or None, task="translate" if translate else "transcribe",
                                  word_timestamps=True, vad_filter=True, beam_size=5,
                                  condition_on_previous_text=False)
    out = []
    for s in segs:
        if stop is not None and stop.is_set():
            raise Stopped()
        words = [(float(w.start), float(w.end), w.word) for w in (s.words or [])]
        out.append({"start": float(s.start), "end": float(s.end), "text": s.text.strip(), "words": words})
        if progress:
            progress(min(1.0, s.end / total))
    return out, getattr(info, "language", language or "")


def _in_helper(audio, key, language, translate, progress, stop):
    import shutil
    import tempfile

    import numpy as np

    from . import pdf_jobs
    tmp = tempfile.mkdtemp(prefix="udp_speech_")
    try:
        path = os.path.join(tmp, "audio.npy")
        np.save(path, np.asarray(audio, dtype=np.float32))
        try:
            segs, lang = pdf_jobs.run("transcribe", progress=progress, stop=stop, audio_path=path, key=key,
                                      language=language, translate=bool(translate))
        except InterruptedError:
            raise Stopped() from None
        except Exception as e:  # noqa: BLE001  (PdfError from the helper: say it as this module's error)
            raise SmartError(f"Speech to text failed: {e}") from None
        for s in segs:
            s["words"] = [tuple(w) for w in s.get("words") or []]
        return segs, lang
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def transcribe_job(audio_path: str, key: str = "base", language: str = "", translate: bool = False,
                   progress=None) -> list:
    """(In the helper process.) The audio from the file the app wrote – returns [segments, language]."""
    global _IN_HELPER
    import numpy as np
    _IN_HELPER = True
    audio = np.load(audio_path)
    segs, lang = transcribe(audio, key, language, translate, progress)
    return [segs, lang]


def cues(segments: list[dict], max_chars: int = 42, max_lines: int = 2, max_dur: float = 6.0,
         min_dur: float = 0.8) -> list[tuple[float, float, str]]:
    """Subtitle cues from the words: at most two lines of 42 characters and 6 seconds, broken after a sentence
    where possible – the usual subtitle rules (Netflix / BBC style)."""
    limit = max_chars * max_lines
    words = []
    for s in segments:
        ws = s.get("words") or [(s["start"], s["end"], " " + s["text"])]
        words += [(a, b, w.strip()) for a, b, w in ws if w.strip()]
    out, cur = [], []

    def flush():
        if cur:
            text = " ".join(w for _a, _b, w in cur)
            out.append((cur[0][0], max(cur[-1][1], cur[0][0] + min_dur), _wrap(text, max_chars, max_lines)))
            cur.clear()
    for a, b, w in words:
        if cur:
            text = " ".join(x for _a, _b, x in cur) + " " + w
            if len(text) > limit or b - cur[0][0] > max_dur or a - cur[-1][1] > 1.2:
                flush()
        cur.append((a, b, w))
        if re.search(r"[.!?।]$", w) and (b - cur[0][0]) > 1.5:
            flush()
    flush()
    fixed = []                                       # (no overlaps: a cue ends where the next begins)
    for i, (a, b, t) in enumerate(out):
        if i + 1 < len(out):
            b = min(b, out[i + 1][0])
        fixed.append((round(a, 3), round(max(a + 0.2, b), 3), t))
    return fixed


def _wrap(text: str, width: int, lines: int) -> str:
    if len(text) <= width:
        return text
    words, out, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width and len(out) < lines - 1:
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    out.append(cur)
    if len(out) == 2 and abs(len(out[0]) - len(out[1])) > 12:          # (balance two lines)
        allw = text.split()
        best = min(range(1, len(allw)), key=lambda k: abs(len(" ".join(allw[:k])) - len(" ".join(allw[k:]))))
        out = [" ".join(allw[:best]), " ".join(allw[best:])]
    return "\n".join(out)


def filler_ranges(segments: list[dict], pad: float = 0.04) -> list[tuple[float, float]]:
    """The time of each "um", "uh", "er", "hmm" … (merged when they touch)."""
    found = []
    for s in segments:
        for a, b, w in s.get("words") or []:
            if re.sub(r"[^\w-]", "", w.lower()) in FILLERS:
                found.append((max(0.0, a - pad), b + pad))
    found.sort()
    merged = []
    for a, b in found:
        if merged and a <= merged[-1][1] + 0.05:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return [(round(a, 4), round(b, 4)) for a, b in merged]


def srt(cue_list: list[tuple[float, float, str]]) -> str:
    def ts(t):
        ms = int(round(max(0.0, t) * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    return "\n".join(f"{i}\n{ts(a)} --> {ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(cue_list, 1))


# ------------------------------------------------------------------ the picture
def _frames(path: str, fsrc: float, fspan: float, width: int, fmt: str, every: float = 0.0, stop=None,
            progress=None):
    """(file time, numpy picture) for the frames from fsrc to fsrc + fspan – all of them, or one every `every` s.
    Phase 137: decoded in a helper process (udp/vhelper.py) – a file that crashes the decoder doesn't end Rangvo."""
    from . import vhelper
    if vhelper.enabled():
        yield from vhelper.stream("frames", {"path": path, "fsrc": fsrc, "fspan": fspan, "width": width, "fmt": fmt,
                                             "every": every, "tell": progress is not None}, stop, progress)
        return
    from . import vcomp
    from .vcache import open_shared
    safe = path in vcomp.SAFE
    if vcomp.TRACE:
        vcomp.TRACE(path)
    c, fh = open_shared(path, safe)
    try:
        s = c.streams.video[0]
        s.thread_type = "NONE" if safe else "AUTO"
        if safe:
            s.codec_context.thread_count = 1
        tb = float(s.time_base)
        t0 = float(s.start_time * s.time_base) if s.start_time is not None else 0.0
        h = max(2, int(round(width * s.codec_context.height / max(1, s.codec_context.width) / 2)) * 2)
        if fsrc > 0.5:
            c.seek(int((fsrc + t0) / tb), stream=s, backward=True)
        nxt = fsrc
        for f in c.decode(s):
            if stop is not None and stop.is_set():
                raise Stopped()
            t = (f.pts * tb if f.pts is not None else float(f.time or 0)) - t0
            if t < fsrc - 1e-3:
                continue
            if t > fsrc + fspan:
                break
            if every and t + 1e-6 < nxt:
                continue
            nxt = t + every
            if progress:
                progress(min(1.0, (t - fsrc) / max(0.01, fspan)))
            yield t, f.reformat(width=width, height=h, format=fmt, threads=1).to_ndarray()
    finally:
        c.close()
        if fh is not None:
            fh.close()
        if vcomp.TRACE:
            vcomp.TRACE("")


def video_info(path: str) -> dict:
    """What the file says about its picture: {"fps", "duration", "width", "frames", "has_audio"} (Phase 137: read in the
    helper process)."""
    from . import vhelper
    if vhelper.enabled():
        return vhelper.run_job("info", {"path": path})
    from . import vcomp
    from .vcache import open_shared
    if vcomp.TRACE:
        vcomp.TRACE(path)
    c, fh = open_shared(path, path in vcomp.SAFE)
    try:
        s = c.streams.video[0]
        return {"fps": float(s.average_rate or s.guessed_rate or 30), "width": s.codec_context.width,
                "duration": float(s.duration * s.time_base) if s.duration else float(c.duration or 0) / 1e6,
                "frames": int(s.frames or 0), "has_audio": bool(c.streams.audio)}
    finally:
        c.close()
        if fh is not None:
            fh.close()
        if vcomp.TRACE:
            vcomp.TRACE("")


def scene_cuts(path: str, fsrc: float, fspan: float, threshold: float = 27.0, min_scene: float = 0.6,
               progress=None, stop=None) -> list[float]:
    """File times where the picture cuts to another shot."""
    import numpy as np
    cuts, prev, hist, last = [], None, [], fsrc
    for t, img in _frames(path, fsrc, fspan, 64, "rgb24", 0.0, stop, progress):
        x = img.astype(np.int16)
        if prev is not None:
            d = float(np.mean(np.abs(x - prev)))
            recent = float(np.mean(hist[-12:])) if hist else 0.0
            if d > threshold and d > 2.5 * recent + 4 and t - last >= min_scene:
                cuts.append(round(t, 4))
                last = t
            hist.append(d)
        prev = x
    return cuts


def subject_track(path: str, fsrc: float, fspan: float, every: float = 0.2, progress=None,
                  stop=None) -> tuple[list[tuple[float, float]], str]:
    """Where the subject is across the picture (0 = left edge, 1 = right), every `every` seconds, smoothed:
    ([(file time, x)], how it was found)."""
    import numpy as np
    try:
        import cv2
        face = cv2.CascadeClassifier(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
    except Exception:  # noqa: BLE001
        cv2, face = None, None
    pts, faces, moves, prev, cur = [], 0, 0, None, 0.5
    w = 320
    for t, g in _frames(path, fsrc, fspan, w, "gray", every, stop, progress):
        x = None
        if face is not None and not face.empty():
            found = face.detectMultiScale(g, scaleFactor=1.1, minNeighbors=5, minSize=(max(12, w // 24),) * 2)
            if len(found):
                # the biggest face, preferring one near where we were
                best = max(found, key=lambda r: r[2] * r[3] / (1 + 4 * abs((r[0] + r[2] / 2) / w - cur)))
                x = (best[0] + best[2] / 2) / w
                faces += 1
        if x is None and prev is not None:
            diff = np.abs(g.astype(np.int16) - prev)
            mask = diff > 25
            if mask.mean() > 0.004:
                cols = mask.sum(axis=0).astype(np.float64)
                x = float((cols * np.arange(len(cols))).sum() / cols.sum()) / g.shape[1]
                moves += 1
        prev = g.astype(np.int16)
        cur = cur if x is None else x
        pts.append((t, cur))
    if not pts:
        return [], "nothing"
    xs = np.array([p[1] for p in pts])
    k = 5                                                 # (a median of five removes single wrong finds)
    med = np.array([np.median(xs[max(0, i - k // 2): i + k // 2 + 1]) for i in range(len(xs))])
    sm, out = med[0], []
    for (t, _x), m in zip(pts, med):
        sm = sm + 0.35 * (m - sm)                         # (then eased, like a camera operator)
        out.append((round(t, 4), round(float(sm), 4)))
    how = "faces" if faces >= max(1, len(pts) // 4) else "movement" if moves else "the centre (nothing found)"
    return out, how


def keyframes(track: list[tuple[float, float]], min_gap: float = 0.5, dead: float = 0.02):
    """Fewer points: one where the subject has moved more than `dead` since the last kept one (and at least every
    `min_gap` s apart), plus the last."""
    if not track:
        return []
    out = [track[0]]
    for t, x in track[1:]:
        if t - out[-1][0] >= min_gap and abs(x - out[-1][1]) > dead:
            out.append((t, x))
    if track[-1][0] - out[-1][0] > 1e-6:
        out.append(track[-1])
    return out
