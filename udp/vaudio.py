"""The editor's sound studio (Phase 57): effects, the mixer's filters, loudness, ducking, sync by sound, voice-over.

No widgets here (udp/gui/video_editor.py is the screen) and no timeline edits (udp/vedit.py makes those – it builds
its preview and export sound from the filter text made here).

* Effects – an effect is a dict {"type", "on", <its settings>}; a chain is a list of them, on a clip, a track or
  the master. Each becomes FFmpeg filters (equalizer, compressor, limiter, gate, noise reduction, de-esser, hum
  removal, leveller, reverb, echo, pitch, chorus, voice characters, stereo width, repair, gain) – the same text plays
  in the preview (mpv runs FFmpeg's filters) and renders in the export, so they sound the same.
* Volume keyframes ("rubber band") – [[file time, dB], …] on a clip, as an FFmpeg volume expression.
* Loudness – EBU R128 (LUFS, true peak, range) measured by FFmpeg's loudnorm; normalising a clip, and the export's
  loudness target (two passes: measure the mix, then a linear gain to the target).
* Ducking – music made quieter under speech: volume keyframes from where the voice is.
* Sync by sound – the offset between two recordings of the same moment (camera and a separate recorder) found by
  cross-correlating their sound.
* Voice-over – a WAV writer for what the microphone gives.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import wave

from .tools import ffmpeg_exe

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class SoundError(RuntimeError):
    """Something that can't be done, said in plain words."""


# ------------------------------------------------------------------ effects
# a setting: (name, label, lowest, highest, default, step, unit) – or (name, label, "choice", {value: label}, default)
EFFECTS: dict[str, dict] = {
    "eq": {"label": "Equalizer", "icon": "tune-vertical", "hint": "Make ranges of the sound louder or quieter – cut "
           "rumble below the voice, add clarity, tame harshness.",
           "params": [("hp", "Low cut", 0, 1000, 0, 10, " Hz"),
                      ("low_g", "Bass", -24, 24, 0, 0.5, " dB"), ("low_f", "  at", 20, 500, 100, 5, " Hz"),
                      ("m1_g", "Low mids", -24, 24, 0, 0.5, " dB"), ("m1_f", "  at", 100, 8000, 400, 10, " Hz"),
                      ("m1_q", "  width (Q)", 0.1, 10, 1.0, 0.1, ""),
                      ("m2_g", "High mids", -24, 24, 0, 0.5, " dB"), ("m2_f", "  at", 200, 16000, 3000, 50, " Hz"),
                      ("m2_q", "  width (Q)", 0.1, 10, 1.0, 0.1, ""),
                      ("high_g", "Treble", -24, 24, 0, 0.5, " dB"), ("high_f", "  at", 1000, 20000, 8000, 100, " Hz"),
                      ("lp", "High cut", 0, 20000, 0, 100, " Hz")]},
    "comp": {"label": "Compressor", "icon": "arrow-collapse-vertical", "hint": "Evens out loud and quiet words – "
             "louder than the threshold is turned down by the ratio.",
             "params": [("threshold", "Threshold", -60, 0, -20, 1, " dB"), ("ratio", "Ratio", 1, 20, 3, 0.5, ":1"),
                        ("attack", "Attack", 0.1, 200, 10, 1, " ms"), ("release", "Release", 10, 2000, 150, 10, " ms"),
                        ("makeup", "Make-up gain", 0, 24, 3, 0.5, " dB")]},
    "limiter": {"label": "Limiter", "icon": "format-vertical-align-top", "hint": "Never louder than the ceiling – "
                "keeps the peaks from clipping.",
                "params": [("ceiling", "Ceiling", -24, 0, -1, 0.5, " dB"),
                           ("release", "Release", 1, 1000, 50, 5, " ms")]},
    "gate": {"label": "Noise gate", "icon": "gate", "hint": "Turns the sound down between words (when it is quieter "
             "than the threshold).",
             "params": [("threshold", "Threshold", -80, -10, -45, 1, " dB"), ("range", "Turn down by", -80, 0, -30, 1,
                                                                             " dB"),
                        ("attack", "Attack", 0.1, 200, 10, 1, " ms"), ("release", "Release", 10, 2000, 200, 10, " ms")]},
    "denoise": {"label": "Noise reduction", "icon": "waveform", "hint": "Takes out steady background noise (fans, "
                "hiss, air conditioning). Measure sets the noise level from the clip's quietest parts.",
                "params": [("amount", "Reduce by", 1, 40, 12, 1, " dB"), ("floor", "Noise level", -80, -20, -50, 1,
                                                                         " dB")]},
    "dehum": {"label": "Remove hum", "icon": "sine-wave", "hint": "Takes out mains hum (50 Hz in India and Europe, "
              "60 Hz in America) and its overtones.",
              "params": [("freq", "Mains", "choice", {50: "50 Hz", 60: "60 Hz"}, 50),
                         ("harmonics", "Overtones", 1, 8, 4, 1, "")]},
    "deess": {"label": "De-esser", "icon": "alpha-s-circle-outline", "hint": "Softens sharp “s” and “sh” sounds.",
              "params": [("amount", "Amount", 0, 100, 50, 5, " %"), ("freq", "Brightness", 0, 100, 50, 5, " %")]},
    "leveler": {"label": "Even out loudness", "icon": "chart-line-variant", "hint": "Brings quiet passages up and "
                "loud ones down slowly (a gentle automatic volume).",
                "params": [("strength", "Strength", 1, 10, 5, 1, "")]},
    "reverb": {"label": "Reverb", "icon": "home-sound-out-outline", "hint": "The sound of a room around it.",
               "params": [("room", "Room", "choice", {"room": "Small room", "hall": "Hall", "church": "Church"},
                           "room"), ("mix", "Amount", 0, 100, 35, 5, " %")]},
    "echo": {"label": "Echo", "icon": "repeat", "hint": "Repeats of the sound, fading away.",
             "params": [("delay", "Delay", 20, 2000, 350, 10, " ms"), ("feedback", "Repeats", 0, 90, 40, 5, " %"),
                        ("mix", "Amount", 0, 100, 50, 5, " %")]},
    "pitch": {"label": "Pitch", "icon": "music-note", "hint": "Higher or lower voice, same speed.",
              "params": [("semitones", "Semitones", -12, 12, 0, 0.5, "")]},
    "chorus": {"label": "Chorus", "icon": "account-multiple-outline", "hint": "A thicker, doubled sound.",
               "params": [("depth", "Amount", 0, 100, 50, 5, " %")]},
    "character": {"label": "Voice character", "icon": "account-voice", "hint": "Make it sound like a phone call, an "
                  "old radio, a megaphone …",
                  "params": [("mode", "Sound like", "choice", {"phone": "A phone call", "radio": "An old radio",
                                                               "megaphone": "A megaphone",
                                                               "underwater": "Under water", "speaker": "A small speaker"},
                              "phone")]},
    "width": {"label": "Stereo width", "icon": "arrow-expand-horizontal", "hint": "0 % = mono, 100 % = as it is, more "
              "= wider.", "params": [("width", "Width", 0, 250, 100, 5, " %")]},
    "repair": {"label": "Repair clicks and clipping", "icon": "auto-fix", "hint": "Takes out clicks and crackle, and "
               "rebuilds the tops of clipped (distorted) peaks. Slow on long clips.",
               "params": [("clicks", "Clicks", "choice", {1: "Remove", 0: "Leave"}, 1),
                          ("clipping", "Clipping", "choice", {1: "Repair", 0: "Leave"}, 1)]},
    "gain": {"label": "Gain", "icon": "volume-plus", "hint": "Louder or quieter at this point of the chain.",
             "params": [("db", "Gain", -36, 36, 0, 0.5, " dB")]},
}

# ready-made chains (clip, track or master)
PRESETS: dict[str, tuple[str, list]] = {
    "podcast": ("Voice – podcast / YouTube talk", [
        {"type": "eq", "hp": 80, "low_g": -2, "low_f": 200, "m2_g": 3, "m2_f": 3500, "m2_q": 0.9},
        {"type": "deess", "amount": 40},
        {"type": "comp", "threshold": -22, "ratio": 3, "attack": 8, "release": 150, "makeup": 5},
        {"type": "limiter", "ceiling": -1}]),
    "clean": ("Voice – clean up a noisy recording", [
        {"type": "denoise", "amount": 15, "floor": -50}, {"type": "eq", "hp": 100},
        {"type": "gate", "threshold": -50, "range": -18}]),
    "phone": ("Voice – on the phone", [{"type": "character", "mode": "phone"}]),
    "rumble": ("Remove rumble and hum", [{"type": "eq", "hp": 80}, {"type": "dehum", "freq": 50, "harmonics": 4}]),
    "under": ("Music – under speech (room for the voice)", [
        {"type": "eq", "m2_g": -5, "m2_f": 2500, "m2_q": 0.7, "m1_g": -2, "m1_f": 500, "m1_q": 0.8}]),
    "punchy": ("Loud and punchy", [{"type": "comp", "threshold": -18, "ratio": 4, "attack": 5, "release": 120,
                                    "makeup": 6}, {"type": "limiter", "ceiling": -1}]),
    "hall": ("Big hall", [{"type": "reverb", "room": "hall", "mix": 45}]),
    "master": ("Master – safe peaks (limiter at −1 dB)", [{"type": "limiter", "ceiling": -1, "release": 50}]),
}

ROOMS = {"room": ([13, 29, 43, 61, 79], [0.5, 0.4, 0.32, 0.25, 0.18]),
         "hall": ([41, 73, 109, 151, 199, 251], [0.45, 0.38, 0.3, 0.24, 0.18, 0.13]),
         "church": ([83, 149, 223, 307, 401, 503, 613], [0.5, 0.42, 0.36, 0.3, 0.25, 0.2, 0.15])}
CHARACTERS = {
    "phone": "highpass=f=300:p=2,highpass=f=300:p=2,lowpass=f=3400:p=2,lowpass=f=3400:p=2,"
             "acompressor=threshold=0.1:ratio=4:makeup=2",
    "radio": "highpass=f=200:p=2,lowpass=f=5000:p=2,equalizer=f=1500:t=q:w=1:g=6,"
             "acompressor=threshold=0.125:ratio=6:makeup=2",
    "megaphone": "highpass=f=500:p=2,lowpass=f=4000:p=2,equalizer=f=2000:t=q:w=0.7:g=9,volume=6dB,"
                 "asoftclip=type=tanh,volume=-6dB",
    "underwater": "lowpass=f=500:p=2,lowpass=f=500:p=2,aecho=1:0.7:40|70:0.3|0.2",
    "speaker": "highpass=f=600:p=2,lowpass=f=7000:p=2,equalizer=f=1200:t=q:w=1:g=4",
}

CHANNELS = {"stereo": "As recorded", "mono": "Mono (both sides mixed)", "left": "Left side only (on both)",
            "right": "Right side only (on both)", "swap": "Swap left and right"}

LOUDNESS = {"": ("As mixed (no change)", None), "stream": ("YouTube, Instagram, Spotify – −14 LUFS", -14.0),
            "podcast": ("Podcasts, Apple – −16 LUFS", -16.0), "web": ("Quieter web video – −18 LUFS", -18.0),
            "broadcast": ("TV broadcast (EBU R128) – −23 LUFS", -23.0), "film": ("Film / US TV – −24 LUFS", -24.0)}
TRUE_PEAK = -1.0                                 # dBTP the loudness targets keep under

DB_MIN, DB_MAX = -60.0, 12.0                     # volume keyframes and faders


def params(kind: str) -> list:
    return EFFECTS[kind]["params"]


def default(kind: str) -> dict:
    """A new effect of this kind with its default settings."""
    if kind not in EFFECTS:
        raise ValueError(kind)
    e = {"type": kind, "on": True}
    for p in params(kind):
        e[p[0]] = p[4]
    return e


def clean_effect(e) -> dict | None:
    """An effect as stored: a known kind, every setting present and within its range (unknown keys dropped)."""
    if not isinstance(e, dict) or e.get("type") not in EFFECTS:
        return None
    out = default(e["type"])
    out["on"] = bool(e.get("on", True))
    for p in params(e["type"]):
        name = p[0]
        if name not in e:
            continue
        v = e[name]
        if p[2] == "choice":
            keys = list(p[3])
            match = next((k for k in keys if str(k) == str(v)), None)
            out[name] = match if match is not None else p[4]
        else:
            try:
                out[name] = max(float(p[2]), min(float(p[3]), float(v)))
            except (TypeError, ValueError):
                pass
    return out


def clean_fx(chain) -> list:
    if not isinstance(chain, list):
        return []
    return [c for c in (clean_effect(e) for e in chain[:24]) if c is not None]


def preset(key: str) -> list:
    return clean_fx(PRESETS[key][1])


def _lin(db: float) -> float:
    return 10 ** (db / 20)


def _n(v: float) -> str:
    """A number for filter text (no needless digits)."""
    return f"{float(v):.6g}"


def effect_filter(e: dict, sr: int = 48000) -> str:
    """One effect as FFmpeg filter text ('' when it changes nothing or is switched off)."""
    if not e.get("on", True):
        return ""
    k = e["type"]
    if k == "eq":
        out = []
        if e["hp"] > 0:
            out.append(f"highpass=f={_n(e['hp'])}:p=2")
        if abs(e["low_g"]) > 0.01:
            out.append(f"lowshelf=f={_n(e['low_f'])}:g={_n(e['low_g'])}")
        for b in ("m1", "m2"):
            if abs(e[b + "_g"]) > 0.01:
                out.append(f"equalizer=f={_n(e[b + '_f'])}:t=q:w={_n(e[b + '_q'])}:g={_n(e[b + '_g'])}")
        if abs(e["high_g"]) > 0.01:
            out.append(f"highshelf=f={_n(e['high_f'])}:g={_n(e['high_g'])}")
        if e["lp"] > 0:
            out.append(f"lowpass=f={_n(e['lp'])}:p=2")
        return ",".join(out)
    if k == "comp":
        return (f"acompressor=threshold={max(0.000976563, _lin(e['threshold'])):.6f}:ratio={_n(e['ratio'])}:"
                f"attack={_n(e['attack'])}:release={_n(e['release'])}:makeup={min(64.0, _lin(e['makeup'])):.5f}:"
                f"knee=2.8")
    if k == "limiter":
        return (f"alimiter=limit={max(0.0625, _lin(e['ceiling'])):.6f}:attack=5:release={_n(e['release'])}:"
                f"level=0:latency=1")
    if k == "gate":
        return (f"agate=threshold={_lin(e['threshold']):.6f}:range={_lin(e['range']):.6f}:ratio=3:"
                f"attack={_n(e['attack'])}:release={_n(e['release'])}:knee=2.8")
    if k == "denoise":
        return f"afftdn=nr={_n(e['amount'])}:nf={_n(e['floor'])}:tn=1"
    if k == "dehum":
        f0 = int(e["freq"])
        return ",".join(f"equalizer=f={f0 * h}:t=q:w=30:g={-40 if h == 1 else -30}"
                        for h in range(1, int(e["harmonics"]) + 1) if f0 * h < sr / 2 - 100)
    if k == "deess":
        if e["amount"] <= 0:
            return ""
        return f"deesser=i={e['amount'] / 100:.3f}:m=0.5:f={e['freq'] / 100:.3f}:s=o"
    if k == "leveler":
        return f"dynaudnorm=f=250:g=15:p=0.9:m={1 + 2 * e['strength']:.1f}"
    if k == "reverb":
        delays, decays = ROOMS[e["room"]]
        mix = e["mix"] / 100
        if mix <= 0:
            return ""
        d = [x * mix for x in decays]
        out_gain = max(0.3, 1 / (1 + 0.5 * sum(d)))
        return (f"aecho=1:{out_gain:.3f}:{'|'.join(str(x) for x in delays)}:"
                f"{'|'.join(f'{x:.3f}' for x in d)}")
    if k == "echo":
        mix, fb = e["mix"] / 100, e["feedback"] / 100
        if mix <= 0:
            return ""
        n = 1 + int(min(6, max(0, math.log(0.05) / math.log(fb)) if 0.01 < fb < 1 else 0))
        delays = [int(e["delay"] * (i + 1)) for i in range(n)]
        decays = [max(0.001, mix * fb ** i) for i in range(n)]
        out_gain = max(0.3, 1 / (1 + 0.5 * sum(decays)))
        return (f"aecho=1:{out_gain:.3f}:{'|'.join(str(x) for x in delays)}:"
                f"{'|'.join(f'{x:.3f}' for x in decays)}")
    if k == "pitch":
        s = float(e["semitones"])
        if abs(s) < 0.01:
            return ""
        r = 2 ** (s / 12)
        return f"asetrate={int(round(sr * r))},aresample={sr},atempo={1 / r:.6f}"
    if k == "chorus":
        d = e["depth"] / 100
        if d <= 0:
            return ""
        return (f"chorus=0.7:0.9:45|60|38:{0.4 * d:.3f}|{0.32 * d:.3f}|{0.3 * d:.3f}:0.25|0.4|0.3:2|2.3|1.3")
    if k == "character":
        return CHARACTERS[e["mode"]]
    if k == "width":
        if abs(e["width"] - 100) < 0.5:
            return ""
        return f"extrastereo=m={e['width'] / 100:.3f}:c=0"
    if k == "repair":
        return ",".join(f for f, on in (("adeclick", e["clicks"]), ("adeclip", e["clipping"])) if int(on))
    if k == "gain":
        return f"volume={_n(e['db'])}dB" if abs(e["db"]) > 0.01 else ""
    raise ValueError(k)


def chain(fx, sr: int = 48000) -> str:
    """A chain of effects as FFmpeg filter text ('' when nothing changes the sound)."""
    return ",".join(t for t in (effect_filter(e, sr) for e in clean_fx(fx)) if t)


def describe(fx) -> str:
    """The chain in a few words, e.g. 'Equalizer, Compressor'."""
    return ", ".join(EFFECTS[e["type"]]["label"] for e in clean_fx(fx) if e.get("on", True))


def channels_filter(mode: str) -> str:
    return {"stereo": "", "mono": "pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1", "left": "pan=stereo|c0=c0|c1=c0",
            "right": "pan=stereo|c0=c1|c1=c1", "swap": "pan=stereo|c0=c1|c1=c0"}.get(mode or "stereo", "")


def pan_filter(pan: float) -> str:
    """Balance −1 (left) … +1 (right): the other side is turned down ('' in the middle)."""
    pan = max(-1.0, min(1.0, float(pan or 0.0)))
    if abs(pan) < 1e-3:
        return ""
    left, right = min(1.0, 1.0 - pan), min(1.0, 1.0 + pan)
    return f"pan=stereo|c0={left:.4f}*c0|c1={right:.4f}*c1"


# ------------------------------------------------------------------ the equalizer's curve (for the screen)
def _biquad(kind: str, f0: float, g: float, q: float, sr: float):
    """Coefficients (b, a) after the Audio EQ Cookbook (as FFmpeg's biquad filters)."""
    A = 10 ** (g / 40)
    w0 = 2 * math.pi * f0 / sr
    cw, sw = math.cos(w0), math.sin(w0)
    alpha = sw / (2 * q)
    if kind == "peak":
        b = (1 + alpha * A, -2 * cw, 1 - alpha * A)
        a = (1 + alpha / A, -2 * cw, 1 - alpha / A)
    elif kind == "lowshelf":
        sa = 2 * math.sqrt(A) * alpha
        b = (A * ((A + 1) - (A - 1) * cw + sa), 2 * A * ((A - 1) - (A + 1) * cw), A * ((A + 1) - (A - 1) * cw - sa))
        a = ((A + 1) + (A - 1) * cw + sa, -2 * ((A - 1) + (A + 1) * cw), (A + 1) + (A - 1) * cw - sa)
    elif kind == "highshelf":
        sa = 2 * math.sqrt(A) * alpha
        b = (A * ((A + 1) + (A - 1) * cw + sa), -2 * A * ((A - 1) + (A + 1) * cw), A * ((A + 1) + (A - 1) * cw - sa))
        a = ((A + 1) - (A - 1) * cw + sa, 2 * ((A - 1) - (A + 1) * cw), (A + 1) - (A - 1) * cw - sa)
    elif kind == "highpass":
        b = ((1 + cw) / 2, -(1 + cw), (1 + cw) / 2)
        a = (1 + alpha, -2 * cw, 1 - alpha)
    else:                                                       # lowpass
        b = ((1 - cw) / 2, 1 - cw, (1 - cw) / 2)
        a = (1 + alpha, -2 * cw, 1 - alpha)
    return b, a


def eq_bands(e: dict) -> list:
    """The equalizer's filters as (kind, frequency, gain, Q)."""
    out = []
    if e.get("hp", 0) > 0:
        out.append(("highpass", e["hp"], 0.0, 0.7071))
    if abs(e.get("low_g", 0)) > 0.01:
        out.append(("lowshelf", e["low_f"], e["low_g"], 0.5))       # (FFmpeg's shelf default: width 0.5, as Q)
    for b in ("m1", "m2"):
        if abs(e.get(b + "_g", 0)) > 0.01:
            out.append(("peak", e[b + "_f"], e[b + "_g"], e[b + "_q"]))
    if abs(e.get("high_g", 0)) > 0.01:
        out.append(("highshelf", e["high_f"], e["high_g"], 0.5))
    if e.get("lp", 0) > 0:
        out.append(("lowpass", e["lp"], 0.0, 0.7071))
    return out


def eq_response(e: dict, freqs, sr: float = 48000) -> list:
    """The equalizer's gain (dB) at each frequency."""
    e = clean_effect(e) or default("eq")
    bands = [(_biquad(k, min(f, sr / 2 * 0.99), g, q, sr)) for k, f, g, q in eq_bands(e)]
    out = []
    for f in freqs:
        w = 2 * math.pi * f / sr
        z1 = complex(math.cos(-w), math.sin(-w))
        z2 = z1 * z1
        total = 0.0
        for b, a in bands:
            h = (b[0] + b[1] * z1 + b[2] * z2) / (a[0] + a[1] * z1 + a[2] * z2)
            total += 20 * math.log10(max(1e-9, abs(h)))
        out.append(total)
    return out


# ------------------------------------------------------------------ volume keyframes
def vol_value(keys: list, f: float, base: float = 0.0) -> float:
    """The keyframed volume (dB, plus `base`) at file time f – straight lines between keyframes, held at the ends."""
    if not keys:
        return base
    if f <= keys[0][0]:
        return base + keys[0][1]
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if f <= t1:
            u = (f - t0) / (t1 - t0) if t1 > t0 else 1.0
            return base + v0 + (v1 - v0) * u
    return base + keys[-1][1]


def vol_expr(points: list, t0: float = 0.0) -> str:
    """Volume (dB) breakpoints [(time, dB)] in time order as an FFmpeg expression of t (seconds from t0) giving the
    gain factor – straight lines in dB between them, held before the first and after the last."""
    if not points:
        return "1"
    pts = [(round(t - t0, 6), float(v)) for t, v in points]

    def seg(i: int) -> str:
        (ta, va), (tb, vb) = pts[i], pts[i + 1]
        if tb - ta < 1e-6:
            return f"{vb:.4f}"
        return f"({va:.4f}+(t-{ta:.6f})*({(vb - va) / (tb - ta):.6f}))"

    # a balanced tree of if()s keeps it shallow even with hundreds of keyframes
    def tree(lo: int, hi: int) -> str:              # segments lo … hi-1
        if hi - lo == 1:
            return seg(lo)
        mid = (lo + hi) // 2
        return f"if(lt(t,{pts[mid][0]:.6f}),{tree(lo, mid)},{tree(mid, hi)})"
    if len(pts) == 1:
        body = f"{pts[0][1]:.4f}"
    else:
        body = (f"if(lt(t,{pts[0][0]:.6f}),{pts[0][1]:.4f},if(gte(t,{pts[-1][0]:.6f}),{pts[-1][1]:.4f},"
                f"{tree(0, len(pts) - 1)}))")
    return f"pow(10,({body})/20)"


# ------------------------------------------------------------------ loudness
def parse_loudnorm(text: str) -> dict:
    """The JSON loudnorm prints (print_format=json) – input_i, input_tp, input_lra, input_thresh, target_offset."""
    m = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", text or "", re.S)
    if not m:
        raise SoundError("The loudness couldn't be measured")
    d = json.loads(m[-1])
    out = {}
    for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset"):
        try:
            v = float(d.get(k))
        except (TypeError, ValueError):
            v = float("-inf")
        out[k] = v if math.isfinite(v) else -99.0
    return out


def loudnorm_measure() -> str:
    return "loudnorm=I=-16:TP=-1:LRA=11:print_format=json"


def loudnorm_apply(target: float, m: dict, sr: int = 48000) -> str:
    """The second pass: a linear gain to `target` LUFS with the measured values (true peak under TRUE_PEAK)."""
    return (f"loudnorm=I={target:.1f}:TP={TRUE_PEAK:.1f}:LRA=50:measured_I={m['input_i']:.2f}:"
            f"measured_TP={m['input_tp']:.2f}:measured_LRA={m['input_lra']:.2f}:"
            f"measured_thresh={m['input_thresh']:.2f}:offset={m['target_offset']:.2f}:linear=true:"
            f"print_format=summary,aresample={sr}")


def run_measure(cmd: list[str], stop=None, timeout: float = 4 * 3600, progress=None, total: float = 0.0) -> dict:
    """Run an FFmpeg command whose sound ends in loudnorm=…print_format=json (to the null output); the values."""
    import threading
    exe = cmd[0]
    if not exe:
        raise SoundError("FFmpeg not found – run setup.bat again")
    tell = progress is not None and total > 0
    if tell:
        cmd = [exe, "-nostats", "-progress", "pipe:1", *cmd[1:]]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE if tell else subprocess.DEVNULL, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    buf: list[bytes] = []
    t = threading.Thread(target=lambda: buf.append(proc.stderr.read()), daemon=True)
    t.start()

    def follow():
        for line in proc.stdout:
            if line.startswith(b"out_time_us="):
                try:
                    progress(max(0.0, min(1.0, int(line.split(b"=", 1)[1]) / 1e6 / total)))
                except ValueError:
                    pass
    if tell:
        threading.Thread(target=follow, daemon=True).start()
    import time
    end = time.time() + timeout
    while proc.poll() is None:
        if (stop is not None and stop.is_set()) or time.time() > end:
            proc.kill()
            proc.wait()
            raise InterruptedError("Stopped")
        time.sleep(0.05)
    t.join(5)
    text = b"".join(buf).decode("utf-8", "replace")
    if proc.returncode != 0:
        raise SoundError(text.strip()[-300:] or "the loudness couldn't be measured")
    return parse_loudnorm(text)


def measure_file(path: str, fsrc: float = 0.0, fspan: float | None = None, af: str = "", stop=None) -> dict:
    """Loudness of a file's sound (from fsrc for fspan seconds, after the filters af)."""
    exe = ffmpeg_exe()
    cmd = [exe, "-hide_banner", "-nostdin", "-ss", f"{max(0.0, fsrc):.6f}"]
    if fspan is not None:
        cmd += ["-t", f"{fspan:.6f}"]
    cmd += ["-i", path, "-vn", "-af", (af + "," if af else "") + loudnorm_measure(), "-f", "null", "-"]
    return run_measure(cmd, stop)


def gain_to(measured: dict, target: float) -> tuple[float, float]:
    """The gain (dB) that brings this to `target` LUFS, and the true peak it would then have."""
    i = measured["input_i"]
    if i <= -70:
        raise SoundError("It is silent – there is nothing to make louder")
    g = target - i
    return g, measured["input_tp"] + g


# ------------------------------------------------------------------ ducking
def merge_spans(spans, gap: float) -> list:
    """Spans closer than `gap` joined into one."""
    out: list[list[float]] = []
    for a, b in sorted(spans):
        if out and a - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def duck_points(speech, start: float, end: float, depth: float = -12.0, attack: float = 0.3,
                release: float = 0.6, gap: float = 0.8) -> list:
    """Volume breakpoints [(timeline time, dB)] for a clip from start to end that is turned down by `depth` dB
    while there is speech: down over `attack` seconds before each spoken part, back up over `release` after it."""
    pts: list[tuple[float, float]] = []
    for a, b in merge_spans(speech, gap + attack + release):
        if b < start - release or a > end + attack:
            continue
        down0, down1 = a - attack, a
        up0, up1 = b, b + release
        for t, v in ((down0, 0.0), (down1, depth), (up0, depth), (up1, 0.0)):
            pts.append((t, v))
    # (only what falls inside the clip; a ramp cut by the clip's edge starts / ends at its value there)
    out: list[tuple[float, float]] = []

    def at(t: float) -> float:
        if not pts or t <= pts[0][0] or t >= pts[-1][0]:
            return 0.0
        for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
            if t0 <= t <= t1:
                return v0 + (v1 - v0) * ((t - t0) / (t1 - t0) if t1 > t0 else 1.0)
        return 0.0
    inside = [(t, v) for t, v in pts if start < t < end]
    if inside:
        out.append((start, at(start)))
        out += inside
        out.append((end, at(end)))
    elif pts and at((start + end) / 2) != 0.0:
        out = [(start, at(start)), (end, at(end))]
    # drop points that change nothing (a straight line through them)
    slim: list[tuple[float, float]] = []
    for p in out:
        if slim and abs(p[0] - slim[-1][0]) < 1e-6:
            slim[-1] = p
            continue
        if len(slim) >= 2 and abs(slim[-1][1] - p[1]) < 1e-6 and abs(slim[-2][1] - p[1]) < 1e-6:
            slim[-1] = p
            continue
        slim.append(p)
    return slim


def voice_spans(audio, rate: int, how: str = "voice", threshold_db: float | None = None) -> list:
    """Where the voice track is speaking: Silero voice detection ("voice") or simply where it is louder than its
    own background ("level")."""
    from . import vsmart
    if how == "voice":
        try:
            return vsmart.speech_spans(audio)
        except vsmart.SmartError:
            pass                                           # (no faster-whisper: by loudness)
    lv = vsmart.levels(audio, 0.05)
    thr = vsmart.auto_threshold(lv) + 4 if threshold_db is None else threshold_db
    return [(a, b) for a, b in vsmart._runs(lv > thr, 0.05) if b - a >= 0.15]


# ------------------------------------------------------------------ sync by sound
SYNC_RATE = 2000                                 # Hz – the sound's outline is compared, not the sound itself


def envelope(audio, rate: int):
    """The sound's loudness outline at SYNC_RATE (what claps, words and beats have in common across microphones)."""
    import numpy as np
    step = max(1, rate // SYNC_RATE)
    n = len(audio) // step
    if n == 0:
        return np.zeros(0, np.float32)
    x = np.abs(audio[: n * step]).reshape(n, step).max(axis=1)
    x = np.log1p(200 * x)                       # (quiet and loud recordings alike)
    d = np.diff(x, prepend=x[0])                # (onsets: where it gets louder)
    d[d < 0] = 0
    return (d - d.mean()).astype(np.float32)


def sync_offset(ref, other, rate: int, max_shift: float | None = None) -> tuple[float, float]:
    """How many seconds later `other`'s sound starts compared with `ref`'s for the two to line up (negative: other
    must move earlier), and how sure that is (0–1: the peak against the next best)."""
    import numpy as np
    a, b = envelope(ref, rate), envelope(other, rate)
    if len(a) < SYNC_RATE // 2 or len(b) < SYNC_RATE // 2:
        raise SoundError("The clips are too short to line up by their sound")
    n = 1
    while n < len(a) + len(b):
        n *= 2
    fa, fb = np.fft.rfft(a, n), np.fft.rfft(b, n)
    xc = np.fft.irfft(fa * np.conj(fb), n)
    # xc[k] (k ≥ 0): ref at k lines up with other at 0 – other starts k samples later; negative k from the end
    lags = np.concatenate([np.arange(0, len(a)), np.arange(-(len(b) - 1), 0)])
    vals = np.concatenate([xc[: len(a)], xc[n - (len(b) - 1):]])
    if max_shift is not None:
        keep = np.abs(lags) <= max_shift * SYNC_RATE
        lags, vals = lags[keep], vals[keep]
    if not len(vals):
        raise SoundError("No match was found")
    i = int(np.argmax(vals))
    best = float(vals[i])
    if best <= 0:
        raise SoundError("The sound of the two clips doesn't match")
    far = np.abs(lags - lags[i]) > SYNC_RATE * 0.05
    second = float(vals[far].max()) if far.any() else 0.0
    sure = max(0.0, min(1.0, 1 - max(0.0, second) / best))
    return float(lags[i]) / SYNC_RATE, sure


# ------------------------------------------------------------------ meters
def meter_levels(meta: dict) -> dict:
    """mpv's af-metadata of the meter (astats + ebur128) as {peak: [L, R] dB, rms: [L, R], momentary, short}."""
    def num(k, d=-120.0):
        try:
            v = float(meta.get(k, d))
        except (TypeError, ValueError):
            return d
        return v if math.isfinite(v) else d
    peak = [num("lavfi.astats.1.Peak_level"), num("lavfi.astats.2.Peak_level", num("lavfi.astats.1.Peak_level"))]
    rms = [num("lavfi.astats.1.RMS_level"), num("lavfi.astats.2.RMS_level", num("lavfi.astats.1.RMS_level"))]
    return {"peak": peak, "rms": rms, "momentary": num("lavfi.r128.M"), "short": num("lavfi.r128.S")}


METER_AF = ("@udpmeter:lavfi=[astats=metadata=1:reset=1:measure_perchannel=Peak_level+RMS_level:"
            "measure_overall=none,ebur128=metadata=1]")


# ------------------------------------------------------------------ voice-over
class WavWriter:
    """What the microphone gives (16-bit PCM) written to a WAV file as it comes; the level of the last block."""

    def __init__(self, path: str, rate: int = 48000, channels: int = 1):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path, self.rate, self.channels = path, rate, channels
        self._w = wave.open(path, "wb")
        self._w.setnchannels(channels)
        self._w.setsampwidth(2)
        self._w.setframerate(rate)
        self.frames = 0
        self.level = -120.0                     # dBFS peak of the last block
        self.clipped = False

    def write(self, data: bytes) -> None:
        import numpy as np
        if not data:
            return
        data = data[: len(data) - len(data) % (2 * self.channels)]
        self._w.writeframes(data)
        x = np.frombuffer(data, np.int16)
        self.frames += len(x) // self.channels
        if len(x):
            pk = int(np.abs(x.astype(np.int32)).max())
            self.level = 20 * math.log10(max(1, pk) / 32768)
            self.clipped = self.clipped or pk >= 32700

    @property
    def seconds(self) -> float:
        return self.frames / self.rate

    def close(self) -> str:
        if self._w is not None:
            self._w.close()
            self._w = None
        return self.path
