"""Auto-edit for the video editor (Phase 78) – everything on this PC, nothing uploaded, no graphics card needed:

* **The beat** – where the beats of a piece of music fall: how much the sound's spectrum rises from one moment to the
  next (spectral flux), the tempo from how that repeats (autocorrelation, with a preference round 120 BPM), then the
  beats themselves by dynamic programming (D. Ellis, "Beat tracking by dynamic programming", 2007 – the method
  librosa uses), in numpy only. "Every N beats" picks the phase where the strongest beats fall (the bar's one).
* **Cut on the beat** – a clip cut at every N beats; a **music montage** – the chosen clips and pictures cut to the
  music, N beats each, the start / the middle / the liveliest part of each (how much the picture changes).
* **Word-by-word captions** – short captions (a few words, broken at pauses and sentence ends) carrying each word's
  time, so the title painter (udp/vtitles.py) can light up the word being said: highlight, pop, karaoke, a box behind
  the word, or one word at a time.
* **Recipes** – one click for the usual jobs: a talking video made into a Short (tall frame, quiet parts and
  "um"s cut, word captions, the speaker kept in the frame), a talk cleaned up, a montage to music. The finding is
  done once on the clip's own file time; the cuts, captions and reframe are then applied together (one Undo step).

Times here are seconds; the editor turns file times into timeline times. No widgets."""
from __future__ import annotations

import math
import re

from . import vsmart

RATE = vsmart.RATE                              # 16 kHz mono (vsmart.read_sound)
HOP = 256                                       # 16 ms between analysis frames
N_FFT = 1024

EVERY = {1: "Every beat", 2: "Every 2 beats", 4: "Every 4 beats (a bar)", 8: "Every 8 beats (two bars)"}
PICKS = {"start": "From the start of each clip", "middle": "The middle of each clip",
         "lively": "The liveliest part (most movement)"}

# caption looks offered by Auto edit / Word captions: (label, title look)
CAPTION_LOOKS = {
    "bold": ("Bold, spoken word lit (Shorts style)",
             {"size": 0.075, "bold": True, "outline": 0.09, "outline_color": "#000000", "shadow": True,
              "box": False, "anchor": "cc", "margin": 0.12, "word_style": "highlight", "hl_color": "#ffd400",
              "in": "none", "out": "none"}),
    "pop": ("Pop – the spoken word grows",
            {"size": 0.075, "bold": True, "outline": 0.09, "outline_color": "#000000", "shadow": True,
             "box": False, "anchor": "cc", "margin": 0.12, "word_style": "pop", "hl_color": "#4ade80",
             "in": "none", "out": "none"}),
    "boxed": ("A coloured box behind the word",
              {"size": 0.07, "bold": True, "outline": 0.0, "shadow": False, "box": False, "anchor": "bc",
               "margin": 0.2, "word_style": "box", "hl_color": "#7c3aed", "in": "none", "out": "none"}),
    "karaoke": ("Karaoke – words fill as they are said",
                {"size": 0.065, "bold": True, "outline": 0.07, "outline_color": "#000000", "shadow": False,
                 "box": False, "anchor": "bc", "margin": 0.1, "word_style": "karaoke", "hl_color": "#38bdf8",
                 "color": "#ffffff", "in": "none", "out": "none"}),
    "one": ("One big word at a time",
            {"size": 0.12, "bold": True, "outline": 0.1, "outline_color": "#000000", "shadow": True, "box": False,
             "anchor": "cc", "word_style": "one", "hl_color": "#ffffff", "in": "none", "out": "none"}),
    "subtitle": ("Plain subtitles on a band (no word effect)",
                 {"size": 0.055, "bold": True, "anchor": "bc", "box": True, "box_opacity": 0.55, "shadow": False,
                  "word_style": "none", "in": "none", "out": "none", "margin": 0.08}),
}

RECIPES = {
    "short": ("Talking video → Short",
              "A tall 9:16 video for Reels, Shorts and TikTok from a talking clip: the quiet parts and the “um”s "
              "cut out, captions that light up each word, and the speaker kept in the frame."),
    "clean": ("Clean up a talk",
              "The same frame as now: the quiet parts and the “um”s cut out, and word-by-word captions."),
    "montage": ("Music montage",
                "The selected clips and pictures cut to the music – a few beats each, on the beat – in their "
                "place (a new Montage track when no video track is free). Select the music clip too (or it uses "
                "the first music on an audio track)."),
}


class AutoError(RuntimeError):
    """Something that can't be done, said in plain words."""


# ------------------------------------------------------------------ the beat
def onset_envelope(audio, rate: int = RATE, hop: int = HOP, n_fft: int = N_FFT):
    """How strongly something starts at each moment (spectral flux on a log spectrum), normalised; (env, fps)."""
    import numpy as np
    x = np.asarray(audio, dtype=np.float32)
    fps = rate / hop
    if len(x) < n_fft * 2:
        return np.zeros(0, dtype=np.float32), fps
    win = np.hanning(n_fft).astype(np.float32)
    n = 1 + (len(x) - n_fft) // hop
    prev, flux = None, np.zeros(n, dtype=np.float32)
    view = np.lib.stride_tricks.sliding_window_view(x, n_fft)[::hop]
    step = 2048                                        # (a few thousand frames at a time: small memory)
    for i in range(0, n, step):
        spec = np.abs(np.fft.rfft(view[i:i + step] * win, axis=1)).astype(np.float32)
        s = np.log1p(100.0 * spec[:, : n_fft // 4])    # (up to rate / 4: where beats are heard)
        if prev is not None:
            s_all = np.vstack([prev[None, :], s])
        else:
            s_all = np.vstack([s[:1], s])
        d = np.maximum(0.0, np.diff(s_all, axis=0)).mean(axis=1)
        flux[i:i + len(d)] = d
        prev = s[-1]
    k = max(1, int(round(fps * 0.4)))                  # (minus the local average: steady loud music isn't a beat)
    pad = np.pad(flux, (k // 2, k - 1 - k // 2), mode="reflect") if len(flux) > k else flux
    avg = np.convolve(pad, np.ones(k) / k, mode="valid") if len(flux) > k else np.full_like(flux, flux.mean())
    env = np.maximum(0.0, flux - avg)
    sd = float(env.std())
    return (env / sd if sd > 1e-9 else env), fps


def tempo(env, fps: float, lo: float = 60.0, hi: float = 200.0, prefer: float = 120.0) -> float:
    """Beats per minute from how the onsets repeat (autocorrelation weighted towards `prefer`)."""
    import numpy as np
    if len(env) < fps * 4:
        raise AutoError("The music is too short to find its beat (at least 4 seconds)")
    e = env - env.mean()
    n = len(e)
    spec = np.fft.rfft(e, 2 * n)
    ac = np.fft.irfft(spec * np.conj(spec))[:n]
    lags = np.arange(n, dtype=np.float64)
    lag_lo, lag_hi = int(fps * 60 / hi), int(math.ceil(fps * 60 / lo))
    lag_hi = min(lag_hi, n - 2)
    if lag_hi <= lag_lo + 2:
        raise AutoError("The music is too short to find its beat")
    seg = ac[lag_lo:lag_hi + 1] / max(1e-9, ac[0])
    bpm = 60.0 * fps / np.maximum(lags[lag_lo:lag_hi + 1], 1)
    weight = np.exp(-0.5 * (np.log2(bpm / prefer) / 0.9) ** 2)
    score = seg * weight
    i = int(np.argmax(score))
    lag = float(lag_lo + i)
    if 0 < i < len(score) - 1:                          # (between frames: a parabola through the peak)
        a, b, c = score[i - 1], score[i], score[i + 1]
        den = a - 2 * b + c
        if abs(den) > 1e-12:
            lag += 0.5 * (a - c) / den
    return 60.0 * fps / lag


def track_beats(env, fps: float, bpm: float, tightness: float = 100.0):
    """The beat frames: each beat as strong as possible and close to one period after the last (Ellis 2007)."""
    import numpy as np
    n = len(env)
    period = fps * 60.0 / bpm
    score = env.astype(np.float64).copy()
    back = np.full(n, -1, dtype=np.int64)
    lo, hi = int(round(period / 2)), int(round(period * 2))
    offs = np.arange(-hi, -lo + 1)                      # (how far back the previous beat may be)
    penalty = -tightness * np.log(-offs / period) ** 2
    for t in range(n):
        idx = t + offs
        ok = idx >= 0
        if not ok.any():
            continue
        cand = score[idx[ok]] + penalty[ok]
        j = int(np.argmax(cand))
        score[t] = env[t] + cand[j]
        back[t] = idx[ok][j]
    # the last beat: the best score in the last period, then follow the links back
    tail = max(0, n - int(round(period)))
    t = tail + int(np.argmax(score[tail:])) if n else -1
    beats = []
    while t >= 0:
        beats.append(t)
        t = int(back[t])
    beats.reverse()
    if not beats:
        return []
    # weak beats at the very start / end (silence, a fade, the edge of the sound) are dropped
    vals = [float(env[max(0, b - 1):b + 2].max()) for b in beats]
    strong = 0.3 * float(np.median(vals))

    def weak(i):
        return vals[i] < strong or beats[i] < 2 or beats[i] > n - 3
    first, last = 0, len(beats)
    while first < last and weak(first):
        first += 1
    while last > first and weak(last - 1):
        last -= 1
    return beats[first:last]


def beats(audio, rate: int = RATE) -> tuple[float, list[float], list[float]]:
    """(tempo in BPM, beat times in seconds from the sound's start, each beat's strength)."""
    import numpy as np
    env, fps = onset_envelope(audio, rate)
    if not len(env) or float(env.max()) <= 0:
        raise AutoError("No beat was found – is this music?")
    bpm = tempo(env, fps)
    frames = track_beats(env, fps, bpm)
    if len(frames) < 4:
        raise AutoError("No steady beat was found in this music")
    off = (N_FFT / 2) / rate                           # (an analysis frame is centred half a window in)
    times = [round(f / fps + off, 4) for f in frames]
    x = np.asarray(audio, dtype=np.float32)
    strength = []                                      # (how loud each beat hits: the bar's one is usually loudest)
    for t in times:
        a, b = max(0, int((t - 0.02) * rate)), int((t + 0.1) * rate)
        seg = x[a:b]
        strength.append(float(np.sqrt(np.mean(seg ** 2))) if len(seg) else 0.0)
    return round(bpm, 1), times, strength


def every_n(times: list[float], strength: list[float], n: int) -> list[float]:
    """Every n-th beat – starting where the strongest beats fall (the first beat of a bar for n = 4)."""
    n = max(1, int(n))
    if n == 1 or len(times) <= n:
        return list(times)
    best = max(range(n), key=lambda k: sum(strength[k::n]) / max(1, len(strength[k::n])))
    return list(times[best::n])


def snap(t: float, grid: list[float], within: float) -> float:
    """t moved to the nearest grid time when one is within `within` seconds."""
    if not grid:
        return t
    g = min(grid, key=lambda x: abs(x - t))
    return g if abs(g - t) <= within else t


# ------------------------------------------------------------------ montage
def liveliness(path: str, fsrc: float, fspan: float, every: float = 0.25, stop=None) -> list[tuple[float, float]]:
    """How much the picture changes, every `every` seconds: [(file time, change)]."""
    import numpy as np
    out, prev = [], None
    for t, g in vsmart._frames(path, fsrc, fspan, 64, "gray", every, stop):
        x = g.astype(np.int16)
        out.append((t, 0.0 if prev is None else float(np.mean(np.abs(x - prev)))))
        prev = x
    return out


def best_window(curve: list[tuple[float, float]], lo: float, hi: float, length: float,
                taken: list[tuple[float, float]] | None = None) -> float:
    """The start (between lo and hi - length) of the window with the most change, avoiding `taken` windows."""
    if hi - lo <= length + 1e-6:
        return lo
    taken = taken or []
    step = max(0.1, length / 4)
    best, best_s = lo, -1.0
    s = lo
    while s + length <= hi + 1e-6:
        if not any(s < b - 1e-6 and s + length > a + 1e-6 for a, b in taken):
            v = sum(c for t, c in curve if s <= t < s + length)
            if v > best_s:
                best, best_s = s, v
        s += step
    return best


def plan_montage(sources: list[dict], cuts: list[float], pick: str = "middle", curves: dict | None = None
                 ) -> tuple[list[dict], float]:
    """sources: [{key, still (bool), lo, hi}] (a still has no length of its own; lo / hi = the part of the file to
    use); cuts: the timeline times of the cuts, first = where the montage starts, last = where it ends.
    Returns ([{key, start, inp, dur}], where it really ends) – the sources in turn, a part as long as each gap
    between cuts, never the same part twice; a source too short for a gap is passed over (a picture fits any)."""
    if not sources:
        raise AutoError("Select the clips and pictures to cut to the music")
    if len(cuts) < 2:
        raise AutoError("The music is too short for a cut")
    curves = curves or {}
    used: dict[str, list[tuple[float, float]]] = {}
    out, k = [], 0
    end = cuts[0]
    for a, b in zip(cuts, cuts[1:]):
        need = b - a
        chosen = None
        for j in range(len(sources)):
            s = sources[(k + j) % len(sources)]
            if s["still"]:
                chosen = (s, 0.0)
                k = (k + j) % len(sources)
                break
            free = _free_spans(s["lo"], s["hi"], used.get(s["key"], []))
            spans = [(x, y) for x, y in free if y - x >= need - 1e-6]
            if not spans:
                continue
            if pick == "lively" and s["key"] in curves:
                starts = [best_window(curves[s["key"]], x, y, need, used.get(s["key"], [])) for x, y in spans]
                vals = [sum(c for t, c in curves[s["key"]] if st <= t < st + need) for st in starts]
                inp = starts[max(range(len(starts)), key=lambda i: vals[i])]
            elif pick == "start":
                inp = spans[0][0]
            else:                                      # middle: the middle of the biggest free part
                x, y = max(spans, key=lambda sp: sp[1] - sp[0])
                inp = x + (y - x - need) / 2
            chosen = (s, inp)
            k = (k + j) % len(sources)
            break
        if chosen is None:
            break                                      # (nothing long enough is left – the montage ends here)
        s, inp = chosen
        if not s["still"]:
            used.setdefault(s["key"], []).append((inp, inp + need))
        out.append({"key": s["key"], "start": a, "inp": inp, "dur": need})
        end = b
        k += 1
    if not out:
        raise AutoError("The clips are shorter than one cut – choose fewer beats per cut")
    return out, end


def _free_spans(lo: float, hi: float, taken: list[tuple[float, float]]) -> list[tuple[float, float]]:
    spans, cur = [], lo
    for a, b in sorted(taken):
        if a > cur + 1e-6:
            spans.append((cur, min(a, hi)))
        cur = max(cur, b)
    if hi > cur + 1e-6:
        spans.append((cur, hi))
    return [(a, b) for a, b in spans if b - a > 1e-6]


# ------------------------------------------------------------------ word captions
def _words(segments: list[dict]) -> list[tuple[float, float, str]]:
    out = []
    for s in segments:
        ws = s.get("words") or [(s["start"], s["end"], " " + s.get("text", ""))]
        out += [(float(a), float(b), w.strip()) for a, b, w in ws if w and w.strip()]
    return out


def caption_chunks(segments: list[dict], max_words: int = 4, max_chars: int = 26, max_dur: float = 2.6,
                   gap: float = 0.6, line_chars: int = 0) -> list[tuple[float, float, str, list]]:
    """Short captions for social video: at most `max_words` words / `max_chars` characters / `max_dur` seconds,
    broken after a sentence end and at pauses (`line_chars`: put on two lines when longer – a tall frame). Each:
    (start, end, text, [[start, end, word] from the caption's start]) – times in the sound's own seconds."""
    words = _words(segments)
    out, cur = [], []

    def flush():
        if cur:
            a, b = cur[0][0], max(cur[-1][1], cur[0][0] + 0.3)
            text = " ".join(w for _a, _b, w in cur)
            if line_chars and len(text) > line_chars:
                text = vsmart._wrap(text, line_chars, 2)
            out.append([a, b, text,
                        [[round(x - a, 3), round(max(y, x + 0.05) - a, 3), w] for x, y, w in cur]])
            cur.clear()
    for a, b, w in words:
        if cur:
            text = " ".join(x for _a, _b, x in cur) + " " + w
            if (len(cur) >= max_words or len(text) > max_chars or b - cur[0][0] > max_dur
                    or a - cur[-1][1] > gap):
                flush()
        cur.append((a, b, w))
        if re.search(r"[.!?।,;:]$", w):
            flush()
    flush()
    for i in range(len(out) - 1):                       # (no overlaps; a short pause is held by the caption)
        nxt = out[i + 1][0]
        out[i][1] = min(max(out[i][1], min(nxt, out[i][1] + 0.4)), nxt)
    return [(round(a, 3), round(b, 3), t, ws) for a, b, t, ws in out]


def map_to_pieces(chunks, pieces: list[tuple[float, float, float]], line_chars: int = 0):
    """Captions in file time → timeline time after cutting: pieces = [(timeline start, file in, length)] of what is
    left of the clip. Words in a removed part go; a caption whose words are all gone goes; the rest keep their
    order (a caption that spans a cut is kept with its words' new times)."""
    def where(f: float):
        for start, inp, dur in pieces:
            if inp - 1e-6 <= f <= inp + dur + 1e-6:
                return start + (f - inp), start
        return None, None
    out = []
    for a, _b, _t, ws in chunks:
        kept = []
        for x, y, w in ws:
            fa, fb = a + x, a + y
            ta, _s = where(fa)
            tb, piece_start = where(fb)
            if ta is None and tb is not None:          # (its start was cut with the pause before it: from the cut)
                ta = max(piece_start, tb - (y - x))
            if ta is None:
                continue
            if tb is None or tb < ta:
                tb = ta + max(0.05, min(y - x, 0.5))
            kept.append((ta, tb, w))
        if not kept:
            continue
        s, e = kept[0][0], max(k[1] for k in kept)
        text = " ".join(k[2] for k in kept)
        if line_chars and len(text) > line_chars:
            text = vsmart._wrap(text, line_chars, 2)
        out.append((round(s, 4), round(e, 4), text,
                    [[round(ka - s, 3), round(kb - s, 3), w] for ka, kb, w in kept]))
    for i in range(len(out) - 1):
        if out[i][1] > out[i + 1][0]:
            a, _b, t, ws = out[i]
            out[i] = (a, out[i + 1][0], t, ws)
    return out


def merge_ranges(*lists, gap: float = 0.05) -> list[tuple[float, float]]:
    rs = sorted((a, b) for lst in lists for a, b in lst if b > a)
    out: list[tuple[float, float]] = []
    for a, b in rs:
        if out and a <= out[-1][1] + gap:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


# ------------------------------------------------------------------ finding for the editor (any thread)
MODES = ("short", "clean", "captions", "beats", "montage")


def _sound_clip(p, cid: str):
    """The clip whose sound is used: the clip itself on an audio track, else its linked sound."""
    c = p.clip(cid)
    m = p.media_of(c)
    snd = c if p.track(c.track).kind == "audio" else next(
        (p.clip(i) for i in p.linked([c.id]) if p.track(p.clip(i).track).kind == "audio"), None)
    if snd is None and not m.has_audio:
        raise AutoError("This clip has no sound")
    c = snd or c
    if c.retimed():
        raise AutoError("This works on clips at normal speed – set the clip's speed back to 100 % first")
    return c


def _picture_of(p, c):
    """The picture clip that goes with sound clip c (itself if it is on a video track)."""
    if p.track(c.track).kind == "video":
        return c
    return next((p.clip(i) for i in p.linked([c.id]) if p.track(p.clip(i).track).kind == "video"
                 and p.media_of(p.clip(i)).kind == "video"), None)


def _speech(audio, o: dict, say, stop, base: float, span: float):
    key = o.get("model") or "base"
    if not vsmart.have_model(key):
        say(f"Downloading the speech model ({vsmart.WHISPER_MODELS[key][2]} MB, once)…", base)
        vsmart.get_model(key, lambda d, t: say(None, base + 0.3 * span * d / max(1, t)), stop)
    say("Writing down the speech…", base + 0.3 * span)
    return vsmart.transcribe(audio, key, o.get("lang") or "", bool(o.get("translate")),
                             lambda f: say(None, base + 0.3 * span + 0.7 * span * f), stop)


def _chunk_options(tall: bool, o: dict) -> dict:
    n = int(o.get("words") or (4 if tall else 6))
    return {"max_words": n, "max_chars": 26 if tall else 42, "line_chars": 16 if tall else 0}


def _caption_look(o: dict) -> dict:
    key = o.get("look") or "bold"
    return {**CAPTION_LOOKS.get(key, CAPTION_LOOKS["bold"])[1], "safe": 1}      # (30 Dec: clear of the apps' buttons)


def _music(p, chosen: list[str], exclude: set):
    """The music: a selected sound clip that isn't one of the pictures' own sound, else the first sound clip on an
    audio track that isn't."""
    for i in chosen:
        c = p.clip(i)
        if p.track(c.track).kind == "audio" and c.id not in exclude:
            return c
    for t in p.tracks_of("audio"):
        for c in sorted(p.on_track(t.id), key=lambda x: x.start):
            if c.id not in exclude:
                return c
    raise AutoError("Select the music too (a sound clip on an audio track) – or put it on an audio track")


def find(mode: str, p, clip_ids: list, o: dict, say, stop) -> dict:
    """Do the finding for one of MODES on a copy of the project: {"ok", "summary", "edit" (fn(project)), "done"}."""
    if mode in ("short", "clean", "captions"):
        return _find_speech(mode, p, clip_ids, o, say, stop)
    return _find_music(mode, p, clip_ids, o, say, stop)


def _find_speech(mode, p, clip_ids, o, say, stop):
    if not clip_ids:
        raise AutoError("Select the talking clip on the timeline first")
    c = _sound_clip(p, clip_ids[0])
    m = p.media_of(c)
    v = _picture_of(p, c)
    say("Reading the sound…", 0.0)
    audio = vsmart.read_sound(m.path, c.inp, c.dur, stop, lambda f: say(None, 0.05 * f))
    tall = (mode == "short") or p.height > p.width
    cut_quiet = mode != "captions" and o.get("quiet", True)
    cut_fillers = mode != "captions" and o.get("fillers", True)
    reframe = mode == "short" and o.get("reframe", True) and v is not None
    quiet = []
    if cut_quiet:
        say("Finding the quiet parts…", 0.05)
        quiet, _thr = vsmart.quiet_ranges(audio, None, 0.6, vsmart.PAUSE_PAD)
    segs, lang = _speech(audio, o, say, stop, 0.08, 0.62 if reframe else 0.9)
    language = vsmart.LANGUAGES.get(lang, lang)
    fillers = vsmart.filler_ranges(segs) if cut_fillers else []
    local = merge_ranges(quiet, fillers)                 # (seconds from the clip's start)
    q = p.q
    tl_ranges = [(q(c.start + a), q(c.start + b)) for a, b in local]
    tl_ranges = [(a, b) for a, b in tl_ranges if b - a >= p.frame() - 1e-6]
    kept, cur = [], c.start                               # what is left, in timeline time before the cut
    for a, b in tl_ranges:
        if a > cur:
            kept.append((cur, a))
        cur = max(cur, b)
    if c.end > cur:
        kept.append((cur, c.end))
    pieces, acc = [], 0.0
    for a, b in kept:
        pieces.append((c.start + acc, c.inp + (a - c.start), b - a))
        acc += b - a
    copt = _chunk_options(tall, o)
    chunks = caption_chunks(segs, **copt)
    in_file = [(a + c.inp, b + c.inp, t, ws) for a, b, t, ws in chunks]
    cues = map_to_pieces(in_file, pieces, copt["line_chars"])
    look = _caption_look(o)
    kf, how = [], ""
    if reframe:
        tr, how = vsmart.subject_track(p.media_of(v).path, v.inp, v.dur, 0.2,
                                       lambda f: say("Following the speaker…", 0.7 + 0.28 * f), stop)
        kf = vsmart.keyframes(tr)
    cid, vid, vmedia, vtrack, start = c.id, (v.id if v else ""), (v.media if v else ""), (v.track if v else ""), \
        c.start
    removed_total = sum(b - a for a, b in tl_ranges)
    end_after = c.end - removed_total

    def edit(qp):
        if mode == "short":
            qp.set_aspect(9, 16)
        if tl_ranges:
            qp.remove_ranges(cid, tl_ranges)
        if kf and vid:
            for x in qp.clips:
                if x.track == vtrack and x.media == vmedia and start - 1e-6 <= x.start < end_after - 1e-6:
                    qp.apply_reframe(x.id, kf)
        if cues:
            qp.add_subtitles(cues, look)
    words = sum(len(ws) for *_x, ws in cues)
    parts = []
    if mode == "short":
        parts.append("a 9:16 frame")
    if tl_ranges:
        parts.append(f"{len(tl_ranges)} quiet parts / “um”s cut ({removed_total:.1f} s)")
    if cues:
        parts.append(f"{len(cues)} captions ({words} words, {language})")
    if kf:
        parts.append(f"the speaker followed ({how})")
    ok = bool(cues or tl_ranges or kf or mode == "short")
    title = RECIPES[mode][0] if mode in RECIPES else "Word-by-word captions"
    return {"ok": ok, "edit": edit, "done": f"{title}: done",
            "summary": (f"{title}: " + ", ".join(parts) + ". Apply makes these changes (one Undo step)."
                        if parts else "No speech was found in this clip.")}


def _find_music(mode, p, clip_ids, o, say, stop):
    pics = [p.clip(i) for i in clip_ids if p.track(p.clip(i).track).kind == "video"
            and p.media_of(p.clip(i)).kind in ("video", "image")]
    if not pics:
        raise AutoError("Select the clips to cut (and the music)" if mode == "montage" else
                        "Select the video clip to cut on the beat")
    own = set(p.linked([c.id for c in pics]))
    mc = _music(p, clip_ids, own)
    if mc.retimed():
        raise AutoError("The music is at another speed – set it back to 100 % first")
    say("Listening to the music…", 0.05)
    audio = vsmart.read_sound(p.media_of(mc).path, mc.inp, mc.dur, stop, lambda f: say(None, 0.05 + 0.4 * f))
    bpm, times, strength = beats(audio)
    n = int(o.get("every") or 4)
    grid = [mc.start + t for t in every_n(times, strength, n)]
    if mode == "beats":
        plan = {}
        for c in pics:
            at = [t for t in grid if c.start + 0.1 < t < c.end - 0.1]
            if at:
                plan[c.id] = at

        def edit(qp):
            for cid, at in plan.items():
                qp.split_at(cid, at)
        cuts = sum(len(a) for a in plan.values())
        return {"ok": bool(plan), "edit": edit, "done": f"Cut on the beat: {cuts} cuts",
                "summary": (f"The music is at {bpm:.0f} BPM. {cuts} cuts {EVERY.get(n, '').lower()} – Apply cuts "
                            f"the clip(s) there." if plan else
                            f"The music is at {bpm:.0f} BPM, but no beat falls inside the selected clip(s) – put the "
                            "music under them.")}
    # montage
    first = mc.start
    period = 60.0 / max(1.0, bpm) * n
    cuts = [first] + [t for t in grid if t > first + 0.5 * period] + [mc.end]
    sources, curves = [], {}
    pics.sort(key=lambda x: (x.start, x.track))
    for k, c in enumerate(pics):
        m = p.media_of(c)
        sources.append({"key": c.id, "still": m.still, "lo": c.inp, "hi": c.inp + c.dur, "media": m.id})
        if o.get("pick") == "lively" and not m.still:
            say(f"Looking for the lively parts… clip {k + 1} of {len(pics)}", 0.2 + 0.7 * k / len(pics))
            curves[c.id] = liveliness(m.path, c.inp, c.dur, 0.25, stop)
    plan, end = plan_montage(sources, cuts, o.get("pick") or "middle", curves)
    media = {s["key"]: s["media"] for s in sources}
    items = [{"media": media[x["key"]], "start": x["start"], "inp": x["inp"], "dur": x["dur"]} for x in plan]
    src_ids, mid = [c.id for c in pics], mc.id
    short = end < mc.end - 0.05

    def edit(qp):
        qp.delete(src_ids)
        qp.place_montage(items)
        if short:
            qp.trim(mid, "out", end)
        qp.set_fades([mid], fade_out=min(1.5, max(0.0, end - first) / 3))
    return {"ok": True, "edit": edit, "done": f"Music montage: {len(items)} cuts",
            "summary": f"The music is at {bpm:.0f} BPM. {len(items)} parts, {EVERY.get(n, '').lower()}, "
                       f"{end - first:.1f} s" + (" (the clips ran out before the music – it is shortened and faded)"
                                                 if short else ", faded out at the end") +
                       ". Apply replaces the selected clips with the montage on a video track."}
