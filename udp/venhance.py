"""Phase 108 – automatic professional enhancement: one click turns a clip – Log, HDR from a phone, or an ordinary
video – into finished, corrected, cleaner footage. Everything on the processor (FFmpeg and numpy), nothing uploaded,
no AI model, no new package. No widgets: the screens call `analyse`, `plan`, `preview` and `enhance` from a worker
thread (each takes `stop`, an Event, and most `progress`, a 0–1 callback).

How a clip is worked out (`analyse`):
1. **What the file says** (`probe`, ffprobe): HDR curves are tagged (HLG – iPhone and most Android phones; PQ –
   HDR10), the bit depth, the colour matrix and range, the camera's maker.
2. **What the picture says** (`sample`): eight moments, each read at 16 bits a colour with the file's own matrix
   (`colour frames`) plus two full-size neighbouring frames from the middle of the picture (`noise frames` – noise
   can't be measured on a shrunken picture).
3. **Which kind** (`classify`): *hdr* when tagged; *log* when the picture is flat in the way Log is (blacks lifted,
   whites held down, little colour – scored, plus 10-bit and the maker as hints) **and** something says it can be
   Log (10-bit, ProRes, a Log profile, or a maker whose cameras record Log – `LOG_MAKERS`); else *sdr* (phones,
   ordinary cameras; a washed-out 8-bit clip stays here). A Log clip's curve comes from the maker (vlog.MAKERS);
   an unknown maker gets the plain curve fitted to the clip (vlog.generic_from). The screen lets the owner pick
   another (`opts["profile"]`).
4. **The noise** (`noise_of`): luma and colour noise in 8-bit steps, measured two ways and the lower kept – from the
   frame's fine texture in its flattest parts (Immerkær's method) and from what changes between two neighbouring
   frames in the stillest flat parts. Noise that Log or a dark shot hides is counted as it will look *after* the
   correction (the correction's own slope at the picture's middle).

What it does (`plan` → `enhance`):
* **Colour** – one 33-point 3D LUT (`build_cube`): the Log / HDR curve decoded to scene light, the camera's colour
  space brought to Rec.709, colours a screen can't show pulled in, the exposure set (only when the shot is clearly
  off: half of what's beyond ±0.6 stop), a film-like tone curve; then the gentle "auto colour" Quick edit already
  uses (vquick.grade_for: white balance, middle brightness, a little colour for a dull shot, never more clipping).
  Applied by FFmpeg at 16 bits a colour (lut3d, tetrahedral) – no banding from 10-bit Log. The same .cube can sit on
  an Editor clip as its LUT (`editor_grade`).
* **Noise** – before the colour (noise is smaller there): *fast* = hqdn3d (≈ 38 frames/s at 1080p on 2 cores in the
  Phase 108 test), *best* = fftdnoiz looking one frame back and ahead (≈ 5 frames/s, and on a noisy test clip
  43.9 dB against hqdn3d's best 42.5 dB). nlmeans and bm3d were tried and not taken: 8-bit only / 20–25× slower.
  Colour noise is cleaned harder than luma (phones in low light).
* **For the Editor and Quick edit** – `enhanced_copy` keeps one enhanced copy per clip and plan in the app's data
  folder (like the steadied copies); enhancement runs *before* steadying, while the clip still has its 10 bits and
  its HDR tags.
* **The file** – H.264 (yuv420p, tagged Rec.709 so every player shows the same colours), the original sound kept
  (copied when MP4 can hold it, else AAC), turned upright, never written over the original; a stopped run leaves
  nothing behind. `max_height` (1080 / 720) shrinks first – a 4K clip cleaned at 1080p costs a quarter."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
import time

import numpy as np

from . import vlog, vnatural
from .tools import ffmpeg_exe, ffprobe_exe

log = logging.getLogger(__name__)

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CUBE_SIZE = 33
NOISE_LEVELS = ("off", "light", "medium", "strong")
NOISE_STEPS = (1.0, 2.0, 3.5)            # 8-bit steps of noise (as it will look) where light / medium / strong start
NOISE_FACTOR = {"off": 0.0, "light": 0.7, "medium": 1.0, "strong": 1.35}
MODES = ("fast", "best")
LOG_SCORE = 0.6                          # (a flat picture scoring this or more is taken as Log …)
LOG_MAKERS = (*vlog.MAKERS, "dji", "gopro", "samsung", "blackmagic", "z cam", "zcam", "red", "arri")   # (first word)
# (… but only with a sign that it can be Log: 10 bits, ProRes, a Log profile, or a maker whose cameras record Log.
#  An 8-bit clip from anything else that merely looks flat – haze, a washed-out phone video – is ordinary footage
#  and gets the gentle auto colour; turning it into Log would overdo it. Found by the Phase 85 test video.)
MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "alac", "opus"}
DEFAULTS = {"profile": "auto", "exposure": None, "noise": "auto", "mode": "fast", "colour": True,
            "strength": 1.0, "max_height": 0, "quality": "fast", "look": "natural", "sharpen": "auto"}
SHARPEN = {"sdr": 0.5, "log": 0.35, "hdr": 0.4}   # (AMD's contrast-adaptive sharpening, FFmpeg's cas: phone video
#  is smoothed by the phone's own noise reduction and compression – it gets a little more)


class EnhanceError(Exception):
    """Something the owner should read (FFmpeg missing, not a video, …)."""


def _stopped():
    from .vsmart import Stopped
    return Stopped()


# ============================================================================================== reading the file
def probe(path: str) -> dict:
    """The facts the enhancement needs, from ffprobe (none of the picture is read)."""
    exe = ffprobe_exe()
    if not exe:
        raise EnhanceError("FFprobe is missing – run setup.bat")
    try:
        r = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
                            os.path.abspath(path)], capture_output=True, text=True, timeout=60, check=False,
                           encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        info = json.loads(r.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise EnhanceError(f"Can't read this file ({e})") from e
    streams = info.get("streams") or []
    vs = [s for s in streams if s.get("codec_type") == "video"
          and not (s.get("disposition") or {}).get("attached_pic")]
    if not vs:
        raise EnhanceError("This file has no video")
    v = vs[0]
    fmt = info.get("format") or {}
    tags = {str(k).lower(): str(val) for k, val in {**(fmt.get("tags") or {}), **(v.get("tags") or {})}.items()}
    make = ""
    for k in ("com.apple.quicktime.make", "com.android.manufacturer", "make", "manufacturer"):
        if tags.get(k):
            make = tags[k].strip().lower()
            break
    if not make:
        enc = (tags.get("encoder", "") + " " + tags.get("handler_name", "")).lower()
        for m in ("sony", "panasonic", "canon", "fujifilm", "nikon", "dji", "gopro", "apple", "samsung"):
            if m in enc:
                make = m
                break
    rot = 0
    for sd in v.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(float(sd["rotation"]))
            except (TypeError, ValueError):
                pass
    pix = v.get("pix_fmt") or ""
    bits = int(v.get("bits_per_raw_sample") or (10 if "10" in pix else 12 if "12" in pix else 8))
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    if abs(rot) % 180 == 90:
        w, h = h, w
    try:
        dur = float(v.get("duration") or fmt.get("duration") or 0)
    except ValueError:
        dur = 0.0
    try:
        num, den = (v.get("avg_frame_rate") or v.get("r_frame_rate") or "30/1").split("/")
        fps = float(num) / float(den) if float(den) else 30.0
    except (ValueError, ZeroDivisionError):
        fps = 30.0
    audio = [s.get("codec_name") or "" for s in streams if s.get("codec_type") == "audio"]
    return {"width": w, "height": h, "duration": dur, "fps": fps, "codec": v.get("codec_name") or "",
            "profile": v.get("profile") or "", "pix_fmt": pix, "bits": bits,
            "transfer": v.get("color_transfer") or "", "primaries": v.get("color_primaries") or "",
            "matrix": v.get("color_space") or "", "range": v.get("color_range") or "", "rotation": rot,
            "make": make, "model": tags.get("com.apple.quicktime.model") or tags.get("com.android.model")
            or tags.get("model", ""), "audio": audio, "dolby_vision": any(
                "dovi" in str(sd.get("side_data_type", "")).lower() for sd in v.get("side_data_list") or [])}


def matrix_of(meta: dict) -> tuple[str, str]:
    """(in_color_matrix, in_range) for FFmpeg's scale – the file's own, or what such a file uses when untagged."""
    m = meta.get("matrix", "")
    if m in ("bt2020nc", "bt2020c", "bt2020_ncl", "bt2020_cl"):
        cm = "bt2020"
    elif m in ("bt709", "smpte170m", "bt470bg", "smpte240m", "fcc"):
        cm = {"bt470bg": "bt601", "smpte170m": "bt601"}.get(m, m)
    elif meta.get("transfer") in ("smpte2084", "arib-std-b67") or meta.get("primaries") == "bt2020":
        cm = "bt2020"
    else:
        cm = "bt709" if meta.get("height", 0) >= 600 or meta.get("width", 0) >= 1000 else "bt601"
    rng = "pc" if meta.get("range") in ("pc", "jpeg") or meta.get("pix_fmt", "").startswith("yuvj") else "tv"
    return cm, rng


def _rgb_in(meta: dict) -> str:
    cm, rng = matrix_of(meta)
    return f"in_color_matrix={cm}:in_range={rng}:out_range=pc"


def sample(path: str, meta: dict, n: int = 8, width: int = 480, crop: int = 512, stop=None, progress=None) -> dict:
    """n moments spread over the clip: 'frames' – the picture at `width` (RGB, 0–1 floats, 16-bit precise);
    'noise' – (Y, U, V) of two neighbouring full-size frames from the middle (crop × crop, 0–255 floats; the colour
    planes repeated pixel for pixel from their own half-size planes, not smoothed)."""
    import cv2
    exe = ffmpeg_exe()
    if not exe:
        raise EnhanceError("FFmpeg is missing – run setup.bat")
    dur = max(0.0, float(meta.get("duration") or 0))
    times = [dur * (i + 0.5) / n for i in range(n)] if dur > 0.5 else [0.0]
    c = max(16, min(crop, meta.get("width") or crop, meta.get("height") or crop) // 2 * 2)
    frames, noise = [], []
    work = tempfile.mkdtemp(prefix="enh-sample-")
    try:
        for i, t in enumerate(times):
            if stop is not None and stop.is_set():
                raise _stopped()
            a, b = os.path.join(work, f"a{i}.png"), os.path.join(work, f"b{i}.raw")
            graph = (f"[0:v]split[a][b];[a]scale={width}:-2:flags=area:{_rgb_in(meta)},format=rgb48be[A];"
                     f"[b]crop={c}:{c},scale=flags=neighbor,format=yuv444p16le[B]")
            cmd = [exe, "-v", "error", "-y", "-ss", f"{max(0.0, t - 0.02):.3f}", "-i", os.path.abspath(path),
                   "-filter_complex", graph, "-map", "[A]", "-frames:v", "1", a,
                   "-map", "[B]", "-frames:v", "2", "-fps_mode", "passthrough", "-f", "rawvideo", b]
            try:
                subprocess.run(cmd, capture_output=True, timeout=120, check=False, creationflags=NO_WINDOW)
            except (OSError, subprocess.SubprocessError) as e:
                raise EnhanceError(f"FFmpeg couldn't read the video ({e})") from e
            img = cv2.imread(a, cv2.IMREAD_UNCHANGED) if os.path.exists(a) else None
            if img is not None and img.ndim == 3:
                frames.append(img[:, :, ::-1].astype(np.float32) / (65535.0 if img.dtype == np.uint16 else 255.0))
            if os.path.exists(b):
                raw = np.fromfile(b, dtype="<u2")
                per = c * c * 3
                if raw.size >= 2 * per:
                    pair = raw[: 2 * per].reshape(2, 3, c, c).astype(np.float32) / 257.0
                    noise.append(pair)
            if progress:
                progress((i + 1) / len(times))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not frames:
        raise EnhanceError("Couldn't read pictures from this video")
    return {"frames": frames, "noise": noise}


# ============================================================================================== looking at it
def stats_of(frames) -> dict:
    px = np.concatenate([f.reshape(-1, 3) for f in frames]).astype(np.float64)
    luma = px @ np.array([0.2126, 0.7152, 0.0722])
    mx, mn = px.max(1), px.min(1)
    sat = np.where(mx > 1e-3, (mx - mn) / np.maximum(mx, 1e-3), 0.0)
    mid = (luma > 0.15) & (luma < 0.85)
    return {"p02": float(np.percentile(luma, 0.2)), "p05": float(np.percentile(luma, 0.5)),
            "p50": float(np.percentile(luma, 50)), "p995": float(np.percentile(luma, 99.5)),
            "sat": float(sat[mid].mean()) if mid.any() else float(sat.mean())}


def flat_score(st: dict, meta: dict) -> float:
    """0–1: how much the picture looks like Log (lifted blacks, held-down whites, little colour)."""
    s_black = min(1.0, max(0.0, (st["p05"] - 0.02) / 0.04))   # (video levels: S-Log3's black is 0.035)
    s_white = min(1.0, max(0.0, (0.95 - st["p995"]) / 0.17))
    s_sat = min(1.0, max(0.0, (0.32 - st["sat"]) / 0.17))
    score = 0.45 * s_black + 0.2 * s_white + 0.35 * s_sat
    if s_black < 0.3:                        # (true black in the picture: not Log, whatever else)
        score *= 0.5
    if st["sat"] > 0.45:                     # (strong colour everywhere: not Log either)
        score *= 0.6
    if meta.get("bits", 8) >= 10:
        score += 0.1
    if meta.get("codec") == "prores" or "log" in (meta.get("profile") or "").lower():
        score += 0.05
    return round(min(1.0, score), 3)


def classify(meta: dict, st: dict) -> dict:
    """{"kind": hdr | log | sdr, "profile": a vlog key or 'rec709', "confidence", "why": [short reasons]}."""
    trc = meta.get("transfer", "")
    if trc in ("arib-std-b67", "smpte2084"):
        key = "hlg" if trc == "arib-std-b67" else "pq"
        return {"kind": "hdr", "profile": key, "confidence": 0.95, "why": [f"tagged {vlog.name(key)}"]}
    score = flat_score(st, meta)
    make = meta.get("make", "")
    brand = "z cam" if make.startswith("z cam") else (make.replace("-", " ").split() or [""])[0]
    hinted = meta.get("bits", 8) >= 10 or meta.get("codec") == "prores" or \
        "log" in (meta.get("profile") or "").lower() or brand in LOG_MAKERS
    if score >= LOG_SCORE and hinted:
        key = vlog.MAKERS.get(brand, "generic")
        why = [f"flat picture ({score:.2f})"] + ([f"made by {make.title()}"] if key != "generic" else [])
        return {"kind": "log", "profile": key, "confidence": score, "why": why}
    return {"kind": "sdr", "profile": "rec709", "confidence": round(1 - score, 3),
            "why": [f"normal contrast ({score:.2f})"]}


def _immerkaer(y) -> tuple[float, float]:
    """(noise σ from the fine texture of the flattest half of the picture, how flat that half is)."""
    k = (y[:-2, :-2] - 2 * y[:-2, 1:-1] + y[:-2, 2:] - 2 * y[1:-1, :-2] + 4 * y[1:-1, 1:-1] - 2 * y[1:-1, 2:]
         + y[2:, :-2] - 2 * y[2:, 1:-1] + y[2:, 2:])
    gx = np.abs(y[1:-1, 2:] - y[1:-1, :-2])
    gy = np.abs(y[2:, 1:-1] - y[:-2, 1:-1])
    g = gx + gy
    flat = g <= np.percentile(g, 40)
    if flat.sum() < 100:
        return 0.0, 0.0
    return float(math.sqrt(math.pi / 2) / 6 * np.abs(k[flat]).mean()), float(g[flat].mean())


def _temporal(a, b, block: int = 16) -> float:
    """Noise σ from what changes between two neighbouring frames, in the stillest 15 % of small blocks (those the
    video copied unchanged left out)."""
    d = b - a
    h, w = d.shape[0] // block * block, d.shape[1] // block * block
    if h < block or w < block:
        return float(d.std() / math.sqrt(2))
    blocks = d[:h, :w].reshape(h // block, block, w // block, block).transpose(0, 2, 1, 3).reshape(-1, block * block)
    m = blocks.mean(1, keepdims=True)
    sd = np.sqrt(((blocks - m) ** 2).mean(1))
    sd = sd[sd > 0.05]                    # (blocks the video simply copied from the frame before tell nothing)
    if sd.size < 8:
        return 0.0
    return float(np.percentile(sd, 15) / math.sqrt(2))


def noise_of(pairs) -> dict:
    """{"luma", "chroma"}: noise σ in 8-bit steps, the lower of the spatial and the temporal measure, the median
    over the moments read."""
    if not pairs:
        return {"luma": 0.0, "chroma": 0.0}
    ls, cs = [], []
    for p in pairs:
        per = []
        for ch in range(3):
            a, b = (p[0, ch], p[1, ch]) if ch == 0 else (p[0, ch, ::2, ::2], p[1, ch, ::2, ::2])
            sp, _flat = _immerkaer(a)                     # (colour is stored at half size in most videos:
            tp = _temporal(a, b, 16 if ch == 0 else 8)    #  read one pixel of each of its own)
            per.append(min(sp, tp) if sp > 0.05 and tp > 0.05 else max(sp, tp))
        ls.append(per[0])
        cs.append((per[1] + per[2]) / 2)
    return {"luma": round(float(np.median(ls)), 3), "chroma": round(float(np.median(cs)), 3)}


def analyse(path: str, stop=None, progress=None) -> dict:
    """Everything the plan needs: {"meta", "stats", "class", "noise", "frames"} (frames: the small pictures, for
    the plan and the preview's numbers)."""
    meta = probe(path)
    s = sample(path, meta, stop=stop, progress=progress)
    st = stats_of(s["frames"])
    return {"path": os.path.abspath(path), "meta": meta, "stats": st, "class": classify(meta, st),
            "noise": noise_of(s["noise"]), "frames": s["frames"]}


_SEEN: dict = {}


def analyse_cached(path: str, stop=None, progress=None) -> dict:
    """analyse, remembered while the app runs for the same file (same size and time) – making the video again
    with other choices doesn't look at it again."""
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), st.st_size, int(st.st_mtime))
    except OSError:
        return analyse(path, stop, progress)
    if key not in _SEEN:
        if len(_SEEN) > 64:
            _SEEN.clear()
        _SEEN[key] = analyse(path, stop, progress)
    elif progress:
        progress(1.0)
    return _SEEN[key]


# ============================================================================================== the plan
def _exposure_for(frames, key: str, generic: dict | None, full: bool = False) -> float:
    """Stops to add in scene light – only when the shot is clearly off (half of what's beyond ±0.6 stop, at most
    ±2): a night shot stays a night shot."""
    if key in ("", "rec709"):
        return 0.0
    px = np.concatenate([f.reshape(-1, 3) for f in frames]).astype(np.float64)
    lin = vlog.decode(key, vlog.code_from_signal(key, px, full), generic) @ vlog.gamut_matrix(vlog.PROFILES[key][1]).T
    y = np.maximum(lin @ np.array([0.2126, 0.7152, 0.0722]), 1e-5)
    key_lum = float(np.exp(np.log(y).mean()))          # (the shot's "key": the average in stops)
    off = vlog.stops(key_lum, 0.14)
    if abs(off) <= 0.6:
        return 0.0
    return round(max(-2.0, min(2.0, (off - math.copysign(0.6, off)) * 0.5)), 3)


def _transform(px, plan: dict):
    """N×3 code values → after the curve and exposure, the natural correction and the look (the LUT's content)."""
    from . import vgrade
    out = vlog.to_display(px, plan["profile"], plan["exposure"], plan.get("generic"), plan.get("full_range", False))
    if plan.get("natural"):
        out = vnatural.correct(out, plan["natural"])
    if plan.get("look", "natural") != "natural":
        out = vnatural.look(out, plan["look"])
    if plan.get("grade"):                              # (an old plan's grade: still honoured)
        out = vgrade.apply_np(out.astype(np.float32), plan["grade"], keep=False).astype(np.float64)
    s = float(plan.get("strength", 1.0))
    if s < 0.999:
        out = np.asarray(px, dtype=np.float64) * (1 - s) + out * s
    return np.clip(out, 0, 1)


def _slope(plan: dict, st: dict) -> float:
    """How much the colour change stretches the picture's middle (noise grows by this much)."""
    mid = min(0.9, max(0.1, st["p50"]))
    a = _transform(np.array([[mid - 0.03] * 3]), plan)[0].mean()
    b = _transform(np.array([[mid + 0.03] * 3]), plan)[0].mean()
    return max(0.3, min(6.0, float((b - a) / 0.06)))


def noise_filter(level: str, mode: str, luma: float, chroma: float) -> str:
    """The FFmpeg denoiser for a level ('' for off). Strengths are 8-bit steps; FFmpeg scales them for 10 bits."""
    if level not in NOISE_FACTOR or level == "off":
        return ""
    f = NOISE_FACTOR[level]
    if mode == "best":
        s = round(max(1.0, min(12.0, (max(luma, chroma * 0.8) * 1.6 + 1.0) * f)), 2)
        return f"fftdnoiz=sigma={s}:prev=1:next=1"
    ls = round(max(0.5, min(7.0, (luma * 1.1 + 0.5) * f)), 2)
    cs = round(max(0.5, min(9.0, (chroma * 1.4 + 0.5) * f)), 2)
    return f"hqdn3d={ls}:{cs}:{round(ls * 1.5, 2)}:{round(cs * 1.5, 2)}"


def plan(an: dict, opts: dict | None = None) -> dict:
    """What `enhance` will do with this clip – every choice written down, so the screen can show it and the owner
    can change any of it (opts: DEFAULTS' keys)."""
    o = {**DEFAULTS, **(opts or {})}
    cls, st, meta = an["class"], an["stats"], an["meta"]
    key = cls["profile"] if o["profile"] in ("", "auto", None) else str(o["profile"])
    if key not in vlog.PROFILES and key != "rec709":
        raise EnhanceError(f"Unknown source: {key}")
    kind = "hdr" if key in ("hlg", "pq") else "sdr" if key == "rec709" else "log"
    generic = vlog.generic_from(st["p50"], st["p02"]) if key == "generic" else None
    full = matrix_of(meta)[1] == "pc"
    look = str(o["look"] or "natural")
    if look not in vnatural.LOOKS:
        raise EnhanceError(f"Unknown look: {look}")
    p = {"kind": kind, "profile": key, "profile_name": vlog.name(key), "generic": generic, "exposure": 0.0,
         "grade": {}, "natural": {}, "look": look, "strength": max(0.0, min(1.0, float(o["strength"]))),
         "colour": bool(o["colour"]), "full_range": full, "warning": ""}
    if kind != "sdr" and cls["kind"] == "sdr" and meta.get("bits", 8) < 10 and \
            meta.get("transfer") in ("bt709", "smpte170m", "bt470bg", "iec61966-2-1"):
        # (the owner picked a Log / HDR curve for what is plainly ordinary video – it would ruin the colours)
        p["warning"] = f"This clip looks like ordinary video, not {vlog.name(key)} – the colours will be wrong. " \
                       f"Choose Auto."
    if p["colour"]:
        p["exposure"] = _exposure_for(an["frames"], key, generic, full) if o["exposure"] is None \
            else float(o["exposure"])
        shown = [np.clip(vlog.to_display(f.reshape(-1, 3), key, p["exposure"], generic, full), 0, 1).reshape(f.shape)
                 for f in an["frames"]]
        p["natural"] = vnatural.measure(shown)
    else:
        p["strength"] = 0.0
    sh = o["sharpen"]
    p["sharpen"] = SHARPEN[kind] if sh in ("auto", None, True) else 0.0 if sh in ("off", False) else \
        max(0.0, min(1.0, float(sh)))
    p["film"] = look == "film"                         # (grain and highlight glow – FFmpeg, in filter_chain)
    slope = _slope(p, st) if p["colour"] else 1.0
    seen = an["noise"]["luma"] * slope, an["noise"]["chroma"] * slope
    if o["noise"] in ("", "auto", None):
        worst = max(seen[0], seen[1] * 0.7)
        level = "off" if worst < NOISE_STEPS[0] else "light" if worst < NOISE_STEPS[1] else \
            "medium" if worst < NOISE_STEPS[2] else "strong"
    else:
        level = str(o["noise"])
        if level not in NOISE_LEVELS:
            raise EnhanceError(f"Unknown noise level: {level}")
    mode = o["mode"] if o["mode"] in MODES else "fast"
    p["noise"] = {"level": level, "mode": mode, "seen": [round(seen[0], 2), round(seen[1], 2)],
                  "filter": noise_filter(level, mode, an["noise"]["luma"], an["noise"]["chroma"])}
    mh = int(o["max_height"] or 0)
    p["height"] = mh if 0 < mh < meta.get("height", 0) else 0
    p["quality"] = o["quality"] if o["quality"] in ("fast", "best") else "fast"
    p["changes_colour"] = p["colour"] and p["strength"] > 0 and \
        (kind != "sdr" or p["natural"] != vnatural.NEUTRAL or look != "natural")
    return p


def colour_lines(p: dict) -> list[str]:
    """What the colour part did, in words."""
    out = []
    n = p.get("natural") or {}
    if not p["colour"] or not n:
        return out
    if n.get("wb_confidence", 0) > 0 and max(abs(g - 1) for g in n["gains"]) > 0.03:
        out.append("White balance – whites made white (some warmth kept)")
    if abs(p["exposure"]) > 0.01 or abs(n["exposure"]) > 0.01:
        out.append(f"Exposure {p['exposure'] + n['exposure']:+.1f} stop")
    if n["black"] > 0 or abs(n["scale"] - 1) > 0.02 or abs(n["contrast"] - 1) > 0.02:
        out.append("Light & contrast balanced (true black, soft highlights)")
    if n["vibrance"] > 0.02:
        out.append("A little more colour in dull tones (skin left alone)")
    if p.get("look", "natural") != "natural":
        out.append(f"Look: {vnatural.LOOKS[p['look']]}")
    return out


def summary(p: dict) -> list[str]:
    """Short lines for the screen's list of what was done ("Log → Rec.709 (Sony S-Log3)", …)."""
    out = []
    if p["kind"] == "log":
        out.append(f"Log → Rec.709 ({p['profile_name']})")
    elif p["kind"] == "hdr":
        out.append(f"HDR → SDR ({p['profile_name']})")
    out += colour_lines(p)
    if p["noise"]["level"] != "off":
        out.append(f"Noise cleaned ({p['noise']['level']}, {p['noise']['mode']})")
    if p.get("film"):
        out.append("Film grain and highlight glow")
    if p.get("sharpen", 0) > 0:
        out.append("Sharpened – crisper detail")
    if p["height"]:
        out.append(f"Made {p['height']}p")
    return out or ["Nothing needed – the clip already looks right"]


# ============================================================================================== the LUT
def build_cube(p: dict, size: int = CUBE_SIZE) -> str:
    """The .cube text of the plan's colour change (the identity when the colour is off)."""
    g = vlog.grid(size)
    out = _transform(g, p) if p["colour"] else g
    return vlog.cube_text(out, size, f"Rangvo {p['profile_name']}")


KEEP_DAYS = 30


def _cache_dir() -> str:
    """<data>/enhance – the LUTs and enhanced copies; ones not used for KEEP_DAYS are removed."""
    from .paths import data_dir
    d = os.path.join(str(data_dir()), "enhance")
    os.makedirs(d, exist_ok=True)
    now = time.time()
    for f in os.listdir(d):
        full = os.path.join(d, f)
        try:
            if os.path.isfile(full) and now - os.path.getmtime(full) > KEEP_DAYS * 86400:
                os.remove(full)
        except OSError:
            pass
    return d


def cube_name(src: str, p: dict) -> str:
    """Where the plan's LUT is kept (the app's data folder → enhance), named by the clip and the plan's colour."""
    return os.path.join(_cache_dir(), f"{_key(src, p, False)}.cube")


def copy_name(src: str, p: dict) -> str:
    """Where the enhanced copy of a clip is kept for the Editor and Quick edit: "<plan key> <the clip's own file
    name>" – it ends as the original does, so whatever finds a clip by its file name still finds it (the file is
    always MP4 inside, whatever its ending says)."""
    return os.path.join(_cache_dir(), f"{_key(src, p, True)} {os.path.basename(src)}")


def _key(src: str, p: dict, whole: bool) -> str:
    try:
        st = os.stat(src)
        who = f"{os.path.abspath(src)}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        who = os.path.abspath(src)
    keys = ["profile", "generic", "exposure", "grade", "natural", "look", "strength", "colour", "full_range"]
    body = {k: p.get(k) for k in keys}
    if whole:
        body.update(noise=p["noise"]["filter"], height=p.get("height"), quality=p.get("quality"),
                    sharpen=p.get("sharpen"), film=p.get("film"))
    return hashlib.sha1((who + json.dumps(body, sort_keys=True)).encode()).hexdigest()[:14]


def enhanced_copy(src: str, p: dict, progress=None, stop=None) -> str:
    """The enhanced copy of `src` for the Editor / Quick edit – made once, reused while it is kept ("" when the plan
    changes nothing). The original is never touched."""
    out = copy_name(src, p)
    if os.path.exists(out):
        os.utime(out)                                         # (used again: kept another KEEP_DAYS)
        return out
    r = enhance(src, out, p, progress=progress, stop=stop)
    return "" if r["skipped"] else out


def editor_grade(src: str, p: dict) -> dict:
    """The plan's colour as an Editor clip grade (vgrade): the LUT, full strength. The clip's own grade numbers
    stay free for the owner (they work before the LUT, as in every grading app). {} when there's no colour change."""
    if not p["changes_colour"]:
        return {}
    path = cube_name(src, p)
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(build_cube(p))
    return {"lut": path, "lut_mix": 1.0}


# ============================================================================================== making the file
def filter_chain(meta: dict, p: dict, cube: str = "look.cube") -> str:
    """The FFmpeg -vf for a plan: shrink → clean → to 16-bit RGB with the file's own matrix → the LUT → Rec.709
    YUV. `cube` is a name in FFmpeg's working folder (a Windows drive letter can't be written in a filter)."""
    parts = []
    if p.get("height"):
        parts.append(f"scale=-2:{int(p['height'])}:flags=lanczos")
    if p["noise"]["filter"]:
        parts.append(p["noise"]["filter"])
    film = bool(p.get("film"))
    if p["changes_colour"] or film:
        parts.append(f"scale={_rgb_in(meta)},format=gbrp16le")
        if p["changes_colour"]:
            parts.append(f"lut3d=file={cube}:interp=tetrahedral")
        if film:
            parts.append(HALATION)
        parts.append("scale=out_color_matrix=bt709:out_range=tv,format=yuv420p")
    else:
        cm, rng = matrix_of(meta)
        parts.append(f"scale=in_color_matrix={cm}:in_range={rng}:out_color_matrix=bt709:out_range=tv,"
                     "format=yuv420p")
    if p.get("sharpen", 0) > 0:
        parts.append(f"cas={p['sharpen']:.2f}")
    if film:
        h = int(p.get("height") or meta.get("height") or 1080)
        parts.append(f"noise=c0s={max(3, min(9, round(5 * min(h, 2160) / 1080)))}:c0f=t+u")   # (fine film grain)
    parts.append(REC709_TAGS)
    return ",".join(parts)


# Film's highlight glow ("halation"): the brightest parts, blurred and tinted red-orange, laid over with screen
# (worked in 32-bit float: at 16 bits FFmpeg's colorlevels / blend wrapped bright skin round to green and purple –
#  seen on the owner's clip, 5 Dec 2026)
HALATION = ("format=gbrpf32le,split[fa][fb];[fb]colorlevels=rimin=0.72:gimin=0.72:bimin=0.72,gblur=sigma=14,"
            "colorchannelmixer=rr=1:gg=0.45:bb=0.22[fh];[fa][fh]blend=all_mode=screen:all_opacity=0.2")


# The pictures themselves say "Rec.709" – FFmpeg 9 takes a frame's own colour tags over -color_trc and friends,
# so without this the file came out with no transfer tag on the owner's FFmpeg (Phase 108 test run, 5 Dec 2026).
REC709_TAGS = "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.exists(b) and os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def enhance(path: str, out: str, p: dict | None = None, opts: dict | None = None, progress=None,
            stop=None) -> dict:
    """Write the enhanced clip to `out` (MP4). p: a plan (else analysed and planned here with opts).
    Returns {"out", "plan", "done": [summary lines], "skipped"}; skipped (nothing written) when the plan changes
    nothing. Raises EnhanceError, or vsmart.Stopped when stopped (nothing left behind)."""
    from . import vquick
    exe = ffmpeg_exe()
    if not exe:
        raise EnhanceError("FFmpeg is missing – run setup.bat")
    if _same_file(path, out):
        raise EnhanceError("Choose another name – the original is never written over")

    def part(a, b):
        return (lambda f: progress(a + (b - a) * f)) if progress else None
    if p is None:
        an = analyse(path, stop, part(0.0, 0.1))
        p = plan(an, opts)
        meta = an["meta"]
        start = 0.1
    else:
        meta = probe(path)
        start = 0.0
    if not p["changes_colour"] and p["noise"]["level"] == "off" and not p["height"] and \
            not p.get("sharpen") and not p.get("film"):
        return {"out": "", "plan": p, "done": summary(p), "skipped": True}
    work = tempfile.mkdtemp(prefix="enhance-")
    tmp = out + ".part.mp4"
    try:
        if p["changes_colour"]:
            with open(os.path.join(work, "look.cube"), "w", encoding="utf-8") as fh:
                fh.write(build_cube(p))
        acodec = (meta.get("audio") or [""])[0]
        audio = [] if not meta.get("audio") else (["-map", "0:a:0", "-c:a", "copy"] if acodec in MP4_AUDIO
                                                   else ["-map", "0:a:0", "-c:a", "aac", "-b:a", "256k"])
        cmd = [exe, "-v", "error", "-nostats", "-progress", "pipe:1", "-y", "-i", os.path.abspath(path),
               "-map", "0:v:0", "-vf", filter_chain(meta, p), "-c:v", "libx264",
               "-preset", "veryfast" if p["quality"] == "fast" else "medium", "-crf", "18",
               "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
               *audio, "-map_metadata", "0", "-movflags", "+faststart", "-f", "mp4", os.path.abspath(tmp)]
        try:
            vquick._ffmpeg_run(cmd, float(meta.get("duration") or 0), part(start, 1.0), stop, work)
        except vquick.QuickError as e:
            raise EnhanceError(str(e)) from e
        if stop is not None and stop.is_set():
            raise _stopped()
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)
    if progress:
        progress(1.0)
    return {"out": out, "plan": p, "done": summary(p), "skipped": False}


def preview(path: str, t: float, p: dict, width: int = 640) -> tuple:
    """(before, after) – RGB uint8 pictures of the moment t, the after one made exactly as `enhance` makes it
    (the denoiser given the frames around it)."""
    import cv2
    exe = ffmpeg_exe()
    if not exe:
        raise EnhanceError("FFmpeg is missing – run setup.bat")
    meta = probe(path)
    cm, rng = matrix_of(meta)
    work = tempfile.mkdtemp(prefix="enh-prev-")
    try:
        if p["changes_colour"]:
            with open(os.path.join(work, "look.cube"), "w", encoding="utf-8") as fh:
                fh.write(build_cube(p))
        t0 = max(0.0, t - 0.12)
        outs = {}
        for name, chain in (("before", f"scale={width}:-2:in_color_matrix={cm}:in_range={rng},format=rgb24"),
                            ("after", filter_chain(meta, p) + f",scale={width}:-2,format=rgb24")):
            f = os.path.join(work, name + "%02d.png")
            subprocess.run([exe, "-v", "error", "-y", "-ss", f"{t0:.3f}", "-i", os.path.abspath(path), "-vf", chain,
                            "-frames:v", "4", f], capture_output=True, timeout=120, cwd=work, check=False,
                           creationflags=NO_WINDOW)
            got = sorted(x for x in os.listdir(work) if x.startswith(name) and x.endswith(".png"))
            if not got:
                raise EnhanceError("Couldn't make the preview")
            img = cv2.imread(os.path.join(work, got[-1]), cv2.IMREAD_COLOR)
            outs[name] = img[:, :, ::-1].copy()
        return outs["before"], outs["after"]
    finally:
        shutil.rmtree(work, ignore_errors=True)
