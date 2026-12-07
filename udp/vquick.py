"""Phase 85 – the engines behind Quick edit (udp/gui/quick_edit.py). Everything on this PC, on the processor; nothing
is uploaded. No widgets – the screen calls `build` in a worker thread.

* **Fix colour & light** (`auto_grade`) – a dozen frames looked at small: the light's colour from the near-grey
  parts (all of the picture when there are few), the middle brightness, how far the darks and lights reach, how much
  colour there is. The answer is an ordinary clip grade (vgrade: white balance, exposure, contrast, lift, saturation)
  – the Editor's Colour panel shows it and every value can be changed. It is checked on the same frames before it is
  used and made gentler while it would clip the lights.
* **Steady the shake** (`steady`, Phase 90) – FFmpeg's vid.stab in two passes: the camera's movement measured from
  many small areas of the picture (those moving on their own – a person – outvoted), then each frame moved back and
  zoomed in only as much as the moves need. Remove tremble (the default: the fast shake only, little zoom), Smooth
  motion (a slow glide), Tripod lock (the shot held still – a shot that moves too much for that is followed smoothly
  instead). Written as a new file in the app's cache with the original sound (the original file is never changed).
  `shake_of` (corner points followed with OpenCV optical flow) says whether a shot shakes at all.
* **Handheld feel** (`handheld_keys`) – a gentle, never-repeating camera sway (a few slow waves with random phases):
  position and turn keyframes and a slight zoom on the clip (Breathing, Walking, Action).
* **Clear voice** – the clip's sound effects (VOICE_FX: rumble cut, hum removal, noise reduction, de-esser, gentle
  compressor, limiter) – the Editor shows them in the clip's Sound effects.
* **Cut pauses and “um”s**, **Captions**, **Fit to 9:16** – the Smart tools of Phases 56 / 78 (vsmart, vauto): quiet
  parts by the sound's own level; "um"s and captions from speech to text (the speech model is downloaded once);
  the speaker followed in a tall frame.
* **Music under speech** – your music on its own track, repeated to the end, turned down while someone talks (volume
  keyframes, as Sound → Turn the music down under speech).
* **Even loudness** – the export brings the mix to −14 LUFS (YouTube, Instagram, Spotify).

`build(files, purpose, steps, o, say, stop)` → {"project": the timeline, "report": [what was done], "loudness",
"preset", "notes": [what couldn't be done]}. Times are seconds."""
from __future__ import annotations

import hashlib
import logging
import math
import os
import random
import re
import subprocess
import tempfile

from . import vaudio, vauto, venhance, vsmart
from . import vedit as ve
from .tools import ffmpeg_exe

log = logging.getLogger(__name__)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class QuickError(Exception):
    pass


Stopped = vsmart.Stopped

STEP_KEYS = ("colour", "steady", "voice", "loud", "cut", "captions", "tall", "music", "handheld")

VOICE_FX = [                                                  # (the chain; voice_fx() fits it to the recording)
    {"type": "eq", "hp": 80},
    {"type": "dehum", "freq": 50, "harmonics": 3},
    {"type": "comp", "threshold": -20, "ratio": 1.8, "attack": 10, "release": 160, "makeup": 0},
    {"type": "denoise", "amount": 12, "floor": -50},          # (after the compressor: it cleans what that raised)
    {"type": "deess", "amount": 25},
    {"type": "limiter", "ceiling": -1},
]


def voice_fx(audio) -> list:
    """Clear voice fitted to this recording: the noise level and the speech level are measured (the quietest and
    the loudest 20 ms moments); the noise reduction is set to the noise, a gentle gate turns the pauses down when the
    speech stands clear of the noise, and the compressor starts below the speech – so the pauses get quieter, not
    louder."""
    np = _np()
    fx = [dict(e) for e in VOICE_FX]
    lv = np.asarray(vsmart.levels(audio), dtype=float) if audio is not None and len(audio) else np.array([])
    if lv.size < 10:
        return fx
    noise = float(np.percentile(lv, 10))
    speech = float(np.percentile(lv, 90))
    gap = speech - noise
    for e in fx:
        if e["type"] == "denoise":
            e["floor"] = round(max(-80.0, min(-20.0, noise + 2.0)), 1)
            e["amount"] = round(max(8.0, min(28.0, 8.0 + gap * 0.5)), 1)
        elif e["type"] == "comp":
            e["threshold"] = round(max(-50.0, min(-6.0, speech - 8.0)), 1)
    if gap >= 12:
        i = next(k for k, e in enumerate(fx) if e["type"] == "deess")
        fx.insert(i, {"type": "gate", "threshold": round(noise + gap * 0.35, 1), "range": -15, "attack": 5,
                      "release": 200})
    return fx
LOUD_TARGET = -14.0
# Phase 90: FFmpeg's vid.stab (it beat the stabiliser written by hand in Phase 86 four times over on the test clips,
# also with a person moving in front – see PHASES.md, Phase 90). Seconds of smoothing either side; None = tripod.
STEADY = {"Remove tremble": 0.33, "Smooth motion": 1.0, "Tripod lock": None}
STEADY_OLD = {"Gentle": "Remove tremble", "Strong": "Smooth motion"}   # (the names before Phase 90, in old projects)
STEADY_SHORT = {"Remove tremble": "tremble", "Smooth motion": "smooth", "Tripod lock": "tripod"}   # (on a button)
STEADY_MAX_ZOOM = 1.15          # a tripod lock that would crop more than this follows the camera smoothly instead
HANDHELD = {                                                  # waves (Hz) and how far (part of the frame, degrees)
    "Breathing": {"freqs": (0.18, 0.31, 0.47), "move": 0.006, "turn": 0.25},
    "Walking": {"freqs": (0.9, 1.8, 0.37), "move": 0.012, "turn": 0.6},
    "Action": {"freqs": (1.7, 2.9, 4.3), "move": 0.02, "turn": 1.1},
}
CAPTION_LANGS = {"Find the language": "", "Bengali": "bn", "Hindi": "hi", "English": "en"}


def _np():
    import numpy as np
    return np


def _upright(np, img, rotate: int):
    """A phone video's picture turned as it is shown (its turn is in the file, not in the pixels)."""
    k = {90: 3, 180: 2, 270: 1}.get(int(rotate or 0) % 360, 0)          # (clockwise turn → rot90 counter-clockwise)
    return np.ascontiguousarray(np.rot90(img, k)) if k else img


# ====================================================================== colour & light
def sample_frames(path: str, inp: float, dur: float, n: int = 12, width: int = 320, rotate: int = 0) -> list:
    """About n pictures spread over the part (RGB, uint8)."""
    np = _np()
    every = max(0.04, dur / max(1, n))
    out = []
    for _t, img in vsmart._frames(path, inp, dur, width, "rgb24", every):
        out.append(_upright(np, img, rotate))
        if len(out) >= n:
            break
    return out


def _measure(px) -> dict:
    """Numbers the grade is judged by – px: N×3 floats 0–1."""
    np = _np()
    luma = 0.2126 * px[:, 0] + 0.7152 * px[:, 1] + 0.0722 * px[:, 2]
    mx, mn = px.max(1), px.min(1)
    sat = np.where(mx > 1e-3, (mx - mn) / np.maximum(mx, 1e-3), 0.0)
    mid = (luma > 0.12) & (luma < 0.92)
    neutral = mid & (sat < 0.22)
    use = neutral if neutral.mean() > 0.04 else mid if mid.mean() > 0.04 else np.ones_like(mid)
    means = px[use].mean(0) if use.any() else px.mean(0)
    return {"p2": float(np.percentile(luma, 2)), "p50": float(np.percentile(luma, 50)),
            "p98": float(np.percentile(luma, 98)), "p995": float(np.percentile(luma, 99.5)),
            "clip": float((px.min(1) > 0.99).mean()), "sat": float(sat[mid].mean()) if mid.any() else 0.0,
            "means": [float(x) for x in means], "neutral": float(neutral.mean())}


def _apply_np(px, grade: dict):
    """The grade on N×3 pixels – the same table the compositor uses (vgrade), so the check is exact."""
    np = _np()
    from . import vgrade
    t = vgrade.table(grade)
    if t is None:
        return px
    q = np.clip(np.round(px * 255), 0, 255).astype(np.uint32)
    idx = ((q[:, 0] >> 1) << 14) | ((q[:, 1] >> 1) << 7) | (q[:, 2] >> 1)
    v = t[idx]
    return np.stack([(v >> 16) & 255, (v >> 8) & 255, v & 255], 1).astype(np.float32) / 255.0


def grade_for(frames) -> dict:
    """The grade that evens out these frames – the classic "auto colour" of photo editors, done gently:
    1. each colour's darkest and brightest (0.4 % kept aside as stray pixels) stretched towards black and white – a
       colour cast in the darks or the lights and a washed-out picture are mended together (as the clip's lift and
       gain per colour, so the Colour wheels show it);
    2. the middle brightness brought into a normal range (gamma – the whites stay where they are);
    3. near-grey middle tones made grey (only when the picture has enough of them – a sunset stays a sunset);
    4. a dull picture gets a little more colour.
    A picture that is already fine is left alone: every step starts only past a threshold, and it is never allowed
    to clip more of the lights than the original."""
    np = _np()
    if not frames:
        return {}
    px = np.concatenate([f.reshape(-1, 3) for f in frames]).astype(np.float32) / 255.0
    if len(px) > 400_000:
        px = px[np.random.default_rng(1).choice(len(px), 400_000, replace=False)]
    m0 = _measure(px)
    grade: dict = {}
    lift, gain, gamma = [0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]
    los = [float(np.percentile(px[:, ch], 0.4)) for ch in range(3)]
    his = [float(np.percentile(px[:, ch], 99.6)) for ch in range(3)]
    b0, w0 = min(los), max(his)
    # the same black and white for every colour (a washed-out or dim picture) – gently: towards 0 / 0.95
    cb = (b0 - 0.02) * 0.8 if b0 > 0.08 else 0.0             # (only milky blacks …)
    cw = w0 + (0.93 - w0) * 0.5 if w0 < 0.8 else 1.0         # (… and clearly greyed whites are stretched)
    # a colour cast: each colour's own black and white – only when the darkest / brightest parts are near grey
    luma0 = 0.2126 * px[:, 0] + 0.7152 * px[:, 1] + 0.0722 * px[:, 2]

    def greyish(sel):
        if sel.sum() < 20:
            return False
        q = px[sel]
        mx, mn = q.max(1), q.min(1)
        return float(np.median((mx - mn) / np.maximum(mx, 1e-3))) < 0.45   # (a strong cast still counts)
    top = greyish(luma0 >= np.percentile(luma0, 98.5))
    bottom = greyish((luma0 <= np.percentile(luma0, 1.5)) & (luma0 > 0.02))
    # how sure: the lights' tint and the near-grey middle tones' tint pointing the same way = a real cast
    wt = np.array(his) / max(1e-3, max(his))
    mx0, mn0 = px.max(1), px.min(1)
    s0 = np.where(mx0 > 1e-3, (mx0 - mn0) / np.maximum(mx0, 1e-3), 0.0)
    mids = (luma0 > 0.2) & (luma0 < 0.8) & (s0 < 0.35)
    k_white = 0.35
    if top and mids.mean() > 0.05:
        mt = px[mids].mean(0)
        mt = mt / max(1e-3, mt.max())
        u, v = 1 - wt, 1 - mt
        if np.linalg.norm(u) > 0.03 and np.linalg.norm(v) > 0.03 and \
                float(u @ v) / (np.linalg.norm(u) * np.linalg.norm(v)) > 0.9:
            k_white = 0.7
    for ch in range(3):
        b = cb + ((los[ch] - b0) * 0.4 if bottom else 0.0)     # (only where that end is near grey)
        w = cw * (1 - (w0 - his[ch]) / max(0.05, w0) * k_white) if top else cw
        if w - b < 0.45:                                    # (never stretch more than about 2×)
            mid = (w + b) / 2
            b, w = max(0.0, mid - 0.225), min(1.0, mid + 0.225)
        if b > 0.004 or w < 0.996:
            lift[ch + 1] = round(-b / (1 - b), 4)
            gain[ch + 1] = round((1 - b) / (w - b) - 1, 4)
    if any(lift) or any(gain):
        grade["lift"], grade["gain"] = lift, gain
    m1 = _measure(_apply_np(px, grade))
    mid = max(0.02, min(0.98, m1["p50"]))
    want = 0.26 if mid < 0.22 else 0.64 if mid > 0.72 else mid
    if abs(want - mid) > 0.005:
        gm = math.log(want) / math.log(mid)                  # (v ** gm moves the middle there)
        gm = 1 + (gm - 1) * 0.8
        gamma[0] = round(max(-1.0, min(1.0, -math.log2(gm))), 4)
    if any(gamma):
        grade["gamma"] = list(gamma)
    m2 = _measure(_apply_np(px, grade))
    work = _apply_np(px, grade)
    luma = 0.2126 * work[:, 0] + 0.7152 * work[:, 1] + 0.0722 * work[:, 2]
    mx, mn = work.max(1), work.min(1)
    sat = np.where(mx > 1e-3, (mx - mn) / np.maximum(mx, 1e-3), 0.0)
    grey = (sat < 0.15) & (luma > 0.25) & (luma < 0.75)
    if grey.mean() > 0.03:
        means = work[grey].mean(0)
        target = float(means.mean())
        for ch in range(3):
            c = float(means[ch])
            if abs(c - target) > 0.03 and 0.05 < c < 0.95:
                g = math.log(target) / math.log(c)
                gamma[ch + 1] = round(max(-0.1, min(0.1, -math.log2(g) * 0.35)), 4)
        if any(gamma[1:]):
            grade["gamma"] = list(gamma)
    m3 = _measure(_apply_np(px, grade))
    if m3["sat"] < 0.18:                                   # (dull: a little more colour)
        grade["saturation"] = round(min(1.3, 0.22 / max(0.05, m3["sat"])), 3)
    for _i in range(6):                                    # (never clip more of the lights than before, +1 %)
        mm = _measure(_apply_np(px, grade))
        if mm["clip"] <= m0["clip"] + 0.01:
            break
        g2 = grade.get("gain", [0.0] * 4)
        grade["gain"] = [g2[0] - 0.05] + list(g2[1:])
    del m2
    return grade


def auto_grade(path: str, inp: float, dur: float, rotate: int = 0) -> dict:
    return grade_for(sample_frames(path, inp, dur, 12, 320, rotate))


def colour_report(frames, grade: dict) -> dict:
    """Before / after numbers (for the tests and the report): grey error, middle brightness, colour."""
    np = _np()
    px = np.concatenate([f.reshape(-1, 3) for f in frames]).astype(np.float32) / 255.0
    a, b = _measure(px), _measure(_apply_np(px, grade))

    def cast(mm):
        r, g, bl = mm["means"]
        avg = (r + g + bl) / 3
        return max(abs(r - avg), abs(g - avg), abs(bl - avg)) / max(1e-3, avg)
    return {"cast_before": cast(a), "cast_after": cast(b), "mid_before": a["p50"], "mid_after": b["p50"],
            "sat_before": a["sat"], "sat_after": b["sat"], "clip_before": a["clip"], "clip_after": b["clip"]}


# ====================================================================== steady the shake
def camera_path(path: str, rotate: int = 0, width: int = 480, progress=None, stop=None):
    """The camera's movement between frames: [(dx, dy, da)] in full-size pixels and radians, and the frame rate."""
    import av
    import cv2
    np = _np()
    with av.open(path) as c:
        s = c.streams.video[0]
        fps = float(s.average_rate or s.guessed_rate or 30)
        full_w = s.codec_context.width
        dur = float(s.duration * s.time_base) if s.duration else float(c.duration or 0) / 1e6
    del full_w
    moves, prev, img = [], None, None
    for t, img in vsmart._frames(path, 0.0, dur + 1.0, width, "gray", 0.0, stop):
        img = _upright(np, img, rotate)
        if prev is not None:
            dx = dy = da = 0.0
            pts = cv2.goodFeaturesToTrack(prev, maxCorners=220, qualityLevel=0.01, minDistance=18, blockSize=3)
            if pts is not None and len(pts) >= 8:
                nxt, st, _err = cv2.calcOpticalFlowPyrLK(prev, img, pts, None, winSize=(21, 21), maxLevel=3)
                good = st.reshape(-1) == 1
                if good.sum() >= 8:
                    m, _inl = cv2.estimateAffinePartial2D(pts[good], nxt[good], method=cv2.RANSAC,
                                                          ransacReprojThreshold=3.0)
                    if m is not None:
                        dx, dy, da = float(m[0, 2]), float(m[1, 2]), math.atan2(float(m[1, 0]), float(m[0, 0]))
            moves.append((dx, dy, da))
        prev = img
        if progress and dur:
            progress(min(1.0, t / dur))
    return moves, fps, (img.shape[1] if img is not None else width)


def steady_mode(name: str | None) -> str:
    """A stabiliser setting by its name now (old projects say "Gentle" / "Strong")."""
    name = STEADY_OLD.get(name or "", name or "")
    return name if name in STEADY else "Remove tremble"


def steady_info(out: str) -> dict:
    """What a steadied copy was made with: {"zoom", "mode"} ({} when unknown)."""
    try:
        import json
        with open(out + ".json", encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def zoom_text(zoom: float) -> str:
    return f"zoomed in {max(1, round((zoom - 1) * 100))} %" if zoom > 1.0005 else "no zoom needed"


def _vidstab_ok(exe: str) -> bool:
    try:
        r = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=20,
                           creationflags=NO_WINDOW)
        return "vidstabdetect" in r.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def _ffmpeg_run(cmd, total: float, progress, stop, cwd: str | None = None) -> str:
    """Run FFmpeg with -progress on stdout; progress(0..1) from its out_time; stop (an Event) ends it. Returns its
    error output. (cwd: the work folder – vid.stab's file named without a drive letter, which a filter can't take
    unescaped.)"""
    import threading
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd,
                            encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    err: list[str] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    try:
        for line in proc.stdout:
            if stop is not None and stop.is_set():
                raise Stopped()
            if progress and line.startswith("out_time_us=") and total > 0:
                try:
                    progress(min(1.0, int(line.split("=", 1)[1]) / 1e6 / total))
                except ValueError:
                    pass
        if proc.wait() != 0:
            raise QuickError("FFmpeg failed: " + "".join(err)[-300:].strip())
    except BaseException:
        try:
            proc.kill()
        except OSError:
            pass
        raise
    t.join(2)
    return "".join(err)


def steady(path: str, out: str, strength: str = "Remove tremble", rotate: int = 0, progress=None,
           stop=None) -> dict:
    """Write a steadied copy of `path` to `out` (with the original sound) – FFmpeg's vid.stab in two passes: the
    camera's movement is measured from the whole picture (many small areas, the ones moving on their own outvoted –
    so it follows the camera, not a person walking through), then the picture is moved back by the shake and zoomed
    in only as much as the moves need. Returns {"zoom", "frames", "shake_px", "mode"}; {"skipped": True} for a shot
    that doesn't shake. The picture comes out upright (FFmpeg turns phone videos itself; `rotate` is for the
    shake measure)."""
    import av
    exe = ffmpeg_exe()
    if not exe:
        raise QuickError("FFmpeg is missing")
    if not _vidstab_ok(exe):
        raise QuickError("This copy of FFmpeg has no stabiliser (vid.stab) – run setup.bat to get the full one")
    mode = steady_mode(strength)

    def part(a, b):
        return (lambda f: progress(a + (b - a) * f)) if progress else None
    shake = shake_of(path, rotate, part(0.0, 0.15), stop)
    if shake < 0.15:
        return {"skipped": True, "zoom": 1.0, "frames": 0, "shake_px": shake, "mode": mode}   # (a tripod shot)
    with av.open(path) as c:
        s = c.streams.video[0]
        fps = float(s.average_rate or s.guessed_rate or 30)
        dur = float(s.duration * s.time_base) if s.duration else float(c.duration or 0) / 1e6
        has_audio = bool(c.streams.audio)
    work = tempfile.mkdtemp(prefix="steady-")
    tmp = out + ".part.mp4"
    try:
        def run(tripod: bool, smooth_s: float, a: float, b: float) -> float:
            _ffmpeg_run([exe, "-v", "error", "-nostats", "-progress", "pipe:1", "-y", "-i", os.path.abspath(path),
                         "-an", "-vf",
                         f"vidstabdetect=shakiness=8:accuracy=15:stepsize=6:mincontrast=0.25"
                         f"{':tripod=1' if tripod else ''}:result=moves.trf", "-f", "null", "-"],
                        dur, part(a, a + (b - a) * 0.45), stop, work)
            smooth = 0 if tripod else max(1, int(round(smooth_s * fps)))
            err = _ffmpeg_run([exe, "-v", "info", "-nostats", "-progress", "pipe:1", "-y", "-i", os.path.abspath(path),
                               "-vf",
                               f"vidstabtransform=input=moves.trf:smoothing={smooth}:optzoom=1:interpol=bicubic"
                               f"{':tripod=1' if tripod else ''},unsharp=5:5:0.35:3:3:0,format=yuv420p",
                               "-map", "0:v:0"] + (["-map", "0:a:0?", "-c:a", "aac", "-b:a", "192k"] if has_audio
                                                   else []) +
                              ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-movflags", "+faststart",
                               os.path.abspath(tmp)], dur, part(a + (b - a) * 0.45, b), stop, work)
            m = re.findall(r"Final zoom:\s*([-0-9.]+)", err)
            return 1.0 + max(0.0, float(m[-1])) / 100.0 if m else 1.0
        if mode == "Tripod lock":
            zoom = run(True, 0.0, 0.15, 0.6)
            if zoom > STEADY_MAX_ZOOM:                     # (the shot moves too much to hold still: follow it)
                mode = "Smooth motion"
                zoom = run(False, STEADY[mode], 0.6, 1.0)
        else:
            zoom = run(False, STEADY[mode], 0.15, 1.0)
        os.replace(tmp, out)
        try:                                              # (what it did, read back when the copy is used again)
            import json
            with open(out + ".json", "w", encoding="utf-8") as fh:
                json.dump({"zoom": round(zoom, 4), "mode": mode}, fh)
        except OSError:
            pass
    finally:
        for f in (tmp,):
            if os.path.exists(f):
                try:
                    os.remove(f)
                except OSError:
                    pass
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    with av.open(out) as c:
        frames = c.streams.video[0].frames or int(round(dur * fps))
    return {"zoom": round(zoom, 4), "frames": int(frames), "shake_px": shake, "mode": mode}


def shake_of(path: str, rotate: int = 0, progress=None, stop=None) -> float:
    """How much the picture jitters: the mean frame-to-frame change of the camera's movement (pixels at 480 wide) –
    slow pans hardly count, shaking does."""
    np = _np()
    moves, _fps, _w = camera_path(path, rotate, 480, progress, stop)
    if len(moves) < 3:
        return 0.0
    a = np.array(moves)[:, :2]
    return float(np.mean(np.hypot(*np.diff(a, axis=0).T)))


# ====================================================================== handheld feel
def handheld_keys(inp: float, span: float, style: str = "Breathing", seed: int = 7, x: bool = True) -> dict:
    """Keyframes (file time) for a gentle sway: {"x": […], "y": […], "rotation": […]} and the zoom that hides the
    edges ("scale")."""
    spec = HANDHELD.get(style, HANDHELD["Breathing"])
    rnd = random.Random(seed)
    waves = {k: [(f * rnd.uniform(0.85, 1.15), rnd.uniform(0, 2 * math.pi), rnd.uniform(0.6, 1.0))
                 for f in spec["freqs"]] for k in ("x", "y", "rotation")}
    step = 1 / 8 if max(spec["freqs"]) < 2 else 1 / 12
    keys: dict = {k: [] for k in waves}
    n = max(2, int(math.ceil(span / step)) + 1)
    for i in range(n):
        t = min(span, i * step)
        for k, ws in waves.items():
            v = sum(a * math.sin(2 * math.pi * f * t + ph) for f, ph, a in ws) / sum(a for _f, _p, a in ws)
            amp = spec["turn"] if k == "rotation" else spec["move"]
            keys[k].append([round(inp + t, 4), round(v * amp, 5), "smooth"])
    if not x:
        keys.pop("x")
    keys["scale"] = round(1.0 + 2.4 * spec["move"] + math.radians(spec["turn"]) * 1.2, 4)
    return keys


# ====================================================================== the whole quick edit
KEEP_DAYS = 30


def _cache_dir() -> str:
    """<data>/quick_edit – the steadied copies; ones not used for KEEP_DAYS are removed."""
    import time
    from .paths import data_dir
    d = os.path.join(str(data_dir()), "quick_edit")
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


def steady_name(path: str, strength: str) -> str:
    st = os.stat(path)
    h = hashlib.sha1(f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}|{strength}".encode()).hexdigest()[:12]
    base = os.path.splitext(os.path.basename(path))[0][:40]
    return os.path.join(_cache_dir(), f"{base} (steady {strength.lower()}) {h}.mp4")


def _voice_spans(p, c) -> list[tuple[float, float]]:
    m = p.media_of(c)
    audio = vsmart.read_sound(m.path, c.inp, c.dur)
    out = []
    spans = vaudio.voice_spans(audio, vsmart.RATE, "voice") or vaudio.voice_spans(audio, vsmart.RATE, "level")
    for a, b in spans:                                   # (no speech heard: where it is louder than its background)
        ta, tb = max(c.start, c.start + a), min(c.end, c.start + b)
        if tb - ta > 0.05:
            out.append((ta, tb))
    return out


SOURCE_KEYS = ("rec709", "slog3", "vlog", "clog3", "flog", "flog2", "nlog", "applelog", "hlg", "pq", "generic")
NOISE_CHOICES = ("auto", "off", "light", "medium", "strong")


def enhance_opts(choice, look=None) -> dict:
    """The "Fix colour & light" step's value → venhance.plan options. True (the old callers) means all automatic;
    a dict {"source": "auto" | a SOURCE_KEYS key, "noise": a NOISE_CHOICES one, "best": bool} the owner's picks.
    look: the Look step's choice – a vnatural.LOOKS key or its shown name ("Cinematic warm")."""
    from . import vnatural
    out = {}
    if isinstance(choice, dict):
        src = str(choice.get("source") or "auto")
        noise = str(choice.get("noise") or "auto")
        out = {"profile": src if src in SOURCE_KEYS else "auto",
               "noise": noise if noise in NOISE_CHOICES else "auto", "mode": "best" if choice.get("best") else "fast"}
    if look:
        names = {v: k for k, v in vnatural.LOOKS.items()}
        key = look if look in vnatural.LOOKS else names.get(str(look), "natural")
        if key != "natural":
            out["look"] = key
    return out


def build(files: list[str], purpose: str, steps: dict, o: dict | None = None, say=None, stop=None) -> dict:
    """The quick edit (see the module's note). steps: {key: True or its choice} for the ticked ones; o: {"music":
    path, "model": speech model key}."""
    o = dict(o or {})
    say = say or (lambda *_a: None)
    report, notes = [], []
    if not files:
        raise QuickError("Add a video first")
    say("Reading the videos…", 0.01)
    p = ve.Project.new()
    v1 = p.tracks_of("video")[-1].id
    t = 0.0
    sources = []                                   # (video clip id, audio clip id or "")
    for f in files:
        m = ve.probe(f)
        if m.kind != "video":
            notes.append(f"{os.path.basename(f)} isn't a video – left out")
            continue
        p.media[m.id] = m
        if not p.profile_set and m.width and m.height:
            p.width, p.height = m.width + m.width % 2, m.height + m.height % 2
            p.fps = round(m.fps, 3) if 5 <= m.fps <= 120 else 30.0
            p.profile_set = True
        ids = p.place(m.id, v1, t)
        vid = next(i for i in ids if p.track(p.clip(i).track).kind == "video")
        aid = next((i for i in ids if p.track(p.clip(i).track).kind == "audio"), "")
        sources.append((vid, aid))
        t = max(p.clip(i).end for i in ids)
    if not sources:
        raise QuickError("None of these is a video")
    n = len(sources)

    def part(k, a, b):
        return lambda text, frac=None: say(text, None if frac is None else (k + a + (b - a) * frac) / n)

    # 0 enhance (Phase 108) – Log / HDR turned into finished Rec.709 and grain cleaned, in a copy of each video;
    # before steadying, while the clip still has its 10 bits and its HDR tags. Ordinary clean clips go on to the
    # gentle grade of step 2 as before; a noisy ordinary clip gets a cleaned copy and still its editable grade.
    # Phase 108, second round: an ordinary clip gets the natural correction (and the look) as its own editable
    # grade – a LUT the Editor's Colour panel shows – and its copy carries what can't be a grade: sharpening, grain
    # cleaning, film grain and glow. A Log / HDR clip has everything in its copy (16 bits a colour there).
    enhanced, natural = set(), {}
    if steps.get("colour"):
        opts = enhance_opts(steps["colour"], steps.get("style"))
        done = []
        for k, (vid, _aid) in enumerate(sources):
            if stop is not None and stop.is_set():
                raise Stopped()
            c = p.clip(vid)
            m = p.media_of(c)
            say(f"Looking at {m.label}…", 0.1 * k / n)
            try:
                an = venhance.analyse_cached(m.path, stop)
                pl = venhance.plan(an, opts)
                lines = venhance.summary(pl)
                if pl["warning"]:
                    notes.append(f"{m.label}: {pl['warning']}")
                if pl["kind"] == "sdr":
                    natural[vid] = venhance.editor_grade(m.path, pl)
                    pl = venhance.plan(an, {**opts, "colour": False})
                say(f"Enhancing {m.label}…", 0.1 * k / n)
                out = venhance.enhanced_copy(m.path, pl, lambda f, k=k: say(None, (k + f) / n * 0.1), stop)
            except venhance.EnhanceError as e:
                notes.append(f"{m.label}: {e}")
                continue
            for line in lines:
                if line not in done:
                    done.append(line)
            if not out:
                continue
            em = ve.probe(out)
            em.name = f"{m.label} (enhanced)"
            p.media[em.id] = em
            c.fixes.update(enhance_orig=c.media, enhance=lines)
            c.media = em.id
            c.dur = min(c.dur, max(0.04, em.duration - c.inp))
            if pl["kind"] != "sdr":
                enhanced.add(vid)
        report.extend(done)
    # 1 steady – a steadied copy of each video, used instead of the original
    if steps.get("steady"):
        strength = steady_mode(steps["steady"])
        still, zooms = 0, []
        for k, (vid, _aid) in enumerate(sources):
            c = p.clip(vid)
            m = p.media_of(c)
            out = steady_name(m.path, strength)
            if os.path.exists(out):
                os.utime(out)                                # (used again: kept another KEEP_DAYS)
                zooms.append(steady_info(out).get("zoom", 0.0))
            else:
                say(f"Steadying {m.label}…", k / n * 0.3)
                info = steady(m.path, out, strength, m.rotate, lambda f, k=k: say(None, (k + f) / n * 0.3), stop)
                if info.get("skipped"):
                    still += 1
                    continue
                zooms.append(info.get("zoom", 0.0))
            sm = ve.probe(out)
            sm.name = f"{m.label} (steady)"
            p.media[sm.id] = sm
            c.fixes.update(orig=c.media, steady=strength)          # (Phase 86: the Editor's buttons show it)
            c.media = sm.id
            c.dur = min(c.dur, max(0.04, sm.duration - c.inp))
        if still < n:
            zoom = max(zooms) if zooms else 0.0
            report.append(f"Steadied ({strength.lower()}{', ' + zoom_text(zoom) if zoom else ''})" +
                          (f" – {still} already steady, left as they were" if still else ""))
        else:
            report.append("Already steady – left as it was")
    # 2 colour – a grade per clip, from its own frames
    if steps.get("colour"):
        for k, (vid, _aid) in enumerate(sources):
            if stop is not None and stop.is_set():
                raise Stopped()
            c = p.clip(vid)
            m = p.media_of(c)
            c.fixes["colour"] = True
            if vid in enhanced:                         # (its colour is already in the enhanced copy)
                continue
            if vid in natural:                          # (Phase 108: the natural correction, an editable LUT grade)
                if natural[vid]:
                    p.set_grade([vid], natural[vid])
                continue
            say(f"Looking at the colour of {m.label}…", 0.3 + 0.05 * k / n)
            g = auto_grade(m.path, c.inp, c.dur, 0 if m.name.endswith(("(steady)", "(enhanced)")) else m.rotate)
            if g:
                p.set_grade([vid], g)
        if len(enhanced) < n:
            report.append("Colour and light evened out")
    # 3 voice
    sound_ids = [a for _v, a in sources if a]
    if steps.get("voice") and sound_ids:
        say("Listening to the voice…", 0.36)
        for aid in sound_ids:
            c = p.clip(aid)
            try:
                audio = vsmart.read_sound(p.media_of(c).path, c.inp, min(c.dur, 120.0))
            except Exception:  # noqa: BLE001  (unreadable: the plain chain)
                audio = None
            p.set_afx([aid], vaudio.clean_fx(voice_fx(audio)))
            c.fixes.update(voice=True, afx_before=[])
        report.append("Voice cleaned (noise, hum, rumble, harsh “s”, even level)")
    # 4 cuts, captions, tall frame – the Smart tools, clip by clip (the timeline closes up after each)
    cut, caps, tall = bool(steps.get("cut")), bool(steps.get("captions")), bool(steps.get("tall"))
    if tall:
        p.set_aspect(9, 16)
    lang = CAPTION_LANGS.get(str(steps.get("captions") or ""), "")
    removed = 0.0
    for k, (vid, aid) in enumerate(sources):
        if stop is not None and stop.is_set():
            raise Stopped()
        sid = aid or vid
        if not any(c.id == sid for c in p.clips):
            continue
        if caps:
            mode = "short" if tall else ("clean" if cut else "captions")
            try:
                res = vauto.find(mode, p.copy(), [sid], {"quiet": cut, "fillers": cut, "reframe": tall,
                                                         "lang": lang, "look": "bold",
                                                         "model": o.get("model") or "base"},
                                 part(k, 0.4, 0.95), stop)
            except (vsmart.SmartError, vauto.AutoError, ve.EditError) as e:
                # (no captions this time – the rest is still done; why is said in the notes)
                notes.append(f"Captions couldn't be made: {e}")
                caps = False
            else:
                if res.get("ok"):
                    before = p.duration()
                    res["edit"](p)
                    removed += max(0.0, before - p.duration())
                continue
        if cut and aid:
            c = p.clip(aid)
            say("Finding the pauses…", (k + 0.45) / n)
            audio = vsmart.read_sound(p.media_of(c).path, c.inp, c.dur)
            found, _thr = vsmart.quiet_ranges(audio, None, 0.6, vsmart.PAUSE_PAD)
            total = sum(b - a for a, b in found)
            if found and total < 0.9 * c.dur:
                removed += p.remove_ranges(aid, [(c.start + a, c.start + b) for a, b in found]) or total
        if tall:
            c = p.clip(vid)
            m = p.media_of(c)
            say("Following the speaker…", (k + 0.7) / n)
            tr, _how = vsmart.subject_track(m.path, c.inp, c.dur, 0.2, None, stop)
            kf = vsmart.keyframes(tr)
            for x in p.clips:
                if x.media == c.media and p.track(x.track).kind == "video":
                    p.apply_reframe(x.id, kf)
    if cut:
        report.append(f"Pauses cut ({removed:.1f} s)" + (" and “um”s" if caps else ""))
    if caps:
        captions = len(p.subtitle_cues())
        report.append(f"{captions} captions" if captions else "No speech found for captions")
    if tall:
        report.append("A 9:16 frame following the speaker")
    # 5 music under speech
    music = o.get("music") or ""
    if steps.get("music") and music and os.path.isfile(music):
        mm = ve.probe(music)
        if mm.kind in ("audio", "video") and mm.duration > 0.5:
            p.media[mm.id] = mm
            a2 = next((tr for tr in p.tracks_of("audio") if not p.on_track(tr.id) and tr.role != "subtitles"), None)
            a2 = a2 or p.add_track("audio")
            total, at, music_ids = p.duration(), 0.0, []
            while at < total - 0.05:
                ids = p.place(mm.id, a2.id, at, dur=min(mm.duration, total - at))
                pics = [i for i in ids if p.track(p.clip(i).track).kind == "video"]
                snd = [i for i in ids if i not in pics]
                if pics:                                     # (a music video: only its sound is wanted)
                    for i in ids:
                        p.clip(i).link = ""
                    p.delete(pics)
                if not snd:
                    break
                music_ids += snd
                at = max(p.clip(i).end for i in snd)
            say("Listening for speech, for the music…", 0.96)
            voice_tracks = {p.clip(a).track for _v, a in sources if a and any(x.id == a for x in p.clips)} or \
                {p.tracks_of("audio")[0].id}
            spans = []
            for c in [x for x in p.clips if x.track in voice_tracks]:
                spans += _voice_spans(p, c)
            spans = vaudio.merge_spans(spans, 0.05)
            p.set_gain(music_ids, -6.0)
            for cid in music_ids:
                c = p.clip(cid)
                pts = vaudio.duck_points(spans, c.start, c.end, -12.0, 0.3, 0.6)
                if pts:
                    p.set_vol_points(cid, pts)
            report.append("Music added, quieter under speech")
        else:
            notes.append("The music file couldn't be read")
    elif steps.get("music"):
        notes.append("Music under speech: choose a music file first")
    # 6 handheld feel
    if steps.get("handheld"):
        style = steps["handheld"] if steps["handheld"] in HANDHELD else "Breathing"
        for c in [x for x in p.clips if p.track(x.track).kind == "video" and not p.media_of(x).generated]:
            keys = handheld_keys(c.inp, c.span() if hasattr(c, "span") else c.dur, style,
                                 seed=abs(hash(c.media)) % 1000, x=not tall)
            scale = keys.pop("scale")
            c.fixes.update(handheld=style, hh_scale=scale,
                           hh_before={k: c.keys[k] for k in ("x", "y", "rotation") if k in c.keys})
            for name, ks in keys.items():
                c.keys[name] = ks
            c.props["scale"] = round(float(c.props.get("scale", 1.0)) * scale, 4)
        report.append(f"Handheld feel ({style.lower()})")
    loud = LOUD_TARGET if steps.get("loud") else None
    if loud is not None:
        report.append("Even loudness (−14 LUFS) when saved")
    p.quick = {"files": list(files), "purpose": purpose, "steps": dict(steps), "music": music if steps.get("music")
               else "", "loud": loud}                     # (Phase 88: the Editor's "Quick edit choices")
    say("Done", 1.0)
    return {"project": p, "report": report, "notes": notes, "loudness": loud, "preset": "mp4_h264",
            "sources": sources}
