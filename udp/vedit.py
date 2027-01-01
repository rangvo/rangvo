"""Video editor core (Phase 36): a multi-track project – tracks, clips, edits – and how it is played and rendered.

No widgets here (udp/gui/video_editor.py is the screen). Modelled on Kdenlive's timeline (the Reference folder):
video tracks stacked above audio tracks, a video file placed on the timeline brings its sound along as a linked clip
on an audio track, clips never overlap on a track, every change is checked first and then applied in one piece (the
screen keeps snapshots for Undo).

* Preview: the timeline is turned into mpv "EDL" cut lists – one for the picture (at every moment the clip on the
  highest visible video track), one per audio track – and mpv mixes the audio tracks live. Nothing is rendered, so
  playback starts at once after every edit.
* Export: one FFmpeg run – the same picture plan cut and joined, every audio clip delayed to its place and mixed
  (clip and track volume), encoded with the chosen preset (GPU encoders when there are any).
* Interchange: OpenTimelineIO (.otio) – Kdenlive, DaVinci Resolve and others open it.
* Motion (Phase 53): every picture clip has a position, size, rotation, opacity and crop, and each of them can change
  over time (keyframes, kept in the file's own time so they stay with the picture when the clip is moved, trimmed or
  cut). All visible video tracks are layered bottom to top (picture-in-picture, overlays). The monitor shows this
  through the compositor (udp/vcomp.py); the export uses the same compositor whenever the timeline needs layering,
  and the plain FFmpeg cut-and-join when it doesn't (faster, and the same picture).
* Transitions and titles (Phase 54): a clip can start with a transition from the clip before it on its track
  (cross-dissolve, dips, wipes, push, cover, iris, clock, zoom – centred on the cut, the edge frames held when a
  file has nothing more), sound clips cross-fade at such a cut and have fade-in / fade-out handles; generated clips –
  titles (text with outline, shadow, box, animated in / out), lower thirds, shapes, colour mattes and gradients –
  need no file (their picture comes from udp/vtitles.py).
* Speed and colour (Phase 55): a clip plays at any speed (5 % – 2000 %), backwards, or along a speed ramp; the
  content is kept and the clip gets longer or shorter (the clips after it move along). Its sound follows at the same
  speed with its pitch kept. Every picture clip can be graded – exposure, white balance, lift / gamma / gain wheels,
  contrast, saturation, curves, a built-in look or your own .cube LUT (udp/vgrade.py).
* Smart editing (Phase 56, udp/vsmart.py finds; the edits are here): cut out time ranges of a clip and close the
  gaps (silences, "um"s), split at scene changes, a subtitles track of title clips from speech (and .srt files),
  position keyframes that follow the subject for a vertical / square frame. Phase 78 (udp/vauto.py finds): captions
  carrying each word's time (the title lights the spoken word up), a montage cut to the music's beats.
* Sound studio (Phase 57, the filters are made in udp/vaudio.py): every sound clip has a balance (pan), channel
  choice, an effects chain and volume keyframes; every audio track a fader, balance, solo and its own effects; the
  master a fader and effects. The preview mixes track by track as the export does (clip effects are made once into a
  small sound file for the preview, like speed); the export can bring the mix to a loudness target.

Times are seconds on a frame grid (the project frame rate), so cuts always fall on frames."""
from __future__ import annotations

import copy
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import uuid
from dataclasses import dataclass, field

from . import vaudio, vcaptions
from .tools import ffmpeg_exe, ffprobe_exe
from .vkeep import into_place

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
FORMAT = "udp-video-project"
VERSION = 6                              # 2: motion (53) · 3: transitions, titles (54) · 4: speed, colour (55)
#                                          5: sound studio (57) · 6: proxies, render cache, optical flow (58)
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v", ".ts", ".mts", ".m2ts", ".3gp",
              ".mpg", ".mpeg", ".gif"}
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma", ".aiff", ".aif"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
IMAGE_SECONDS = 5.0                      # a picture placed on the timeline (can be stretched as long as you like)
GEN_KINDS = ("title", "shape", "color", "adjust")   # clips made by the app, no file (Phase 54; 137: adjustment clips –
#                                          their colour is put on everything under them)
MARKER_COLOURS = {"blue": "#4f8cff", "green": "#3ec27a", "yellow": "#f1c40f", "red": "#e5534b", "purple": "#a970ff",
                  "white": "#e8e8ee"}
STILL_KINDS = ("image",) + GEN_KINDS     # no length of their own
SAMPLE_RATE = 48000


class EditError(Exception):
    """A change that can't be made (another clip is in the way, the track is locked …) – said in plain words."""


def _id() -> str:
    return uuid.uuid4().hex[:10]


def _own(v):
    """A copy of a setting that shares nothing with it (Phase 137: numbers and words need none, an empty list or dict a new
    one – copy.deepcopy looked at everything and took ten times as long with 500 clips)."""
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if not v and type(v) in (list, dict):
        return type(v)()
    return copy.deepcopy(v)


def _twin(o):
    """The same media / track / clip once more."""
    n = object.__new__(type(o))
    n.__dict__.update({k: _own(v) for k, v in o.__dict__.items()})
    return n


def _fields(o) -> dict:
    """dataclasses.asdict for media, tracks and clips (Phase 137: quicker – they hold only plain values)."""
    d = o.__dict__
    return {k: _own(d[k]) for k in type(o).__dataclass_fields__}


# ------------------------------------------------------------------ media
@dataclass
class Media:
    id: str
    path: str
    kind: str = "video"                  # video | audio | image
    duration: float = 0.0                # 0 for pictures (no length of their own)
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    has_video: bool = False
    name: str = ""
    rotate: int = 0                      # a phone video's turn (clockwise degrees) – width/height are as shown

    @property
    def label(self) -> str:
        return self.name or os.path.basename(self.path)

    @property
    def generated(self) -> bool:
        """A title, shape or colour – made by the app, not read from a file."""
        return self.kind in GEN_KINDS

    @property
    def still(self) -> bool:
        """No length of its own (a picture or a generated clip): as long as you like."""
        return self.kind in STILL_KINDS


def _rate(text: str) -> float:
    try:
        a, _, b = (text or "0/1").partition("/")
        return float(a) / float(b or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _turn(stream: dict) -> int:
    """How far a video is turned when shown (clockwise degrees, 0/90/180/270): the display matrix phones write, or
    the older "rotate" tag."""
    deg = None
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                deg = -float(sd["rotation"])               # (the matrix says counter-clockwise)
            except (TypeError, ValueError):
                pass
    if deg is None:
        try:
            deg = float((stream.get("tags") or {}).get("rotate", 0) or 0)
        except (TypeError, ValueError):
            deg = 0.0
    return int(round(deg / 90.0)) % 4 * 90


def _exif_turn(path: str) -> int:
    try:
        from PIL import Image
        with Image.open(path) as im:
            o = im.getexif().get(274, 1)
    except Exception:  # noqa: BLE001
        return 0
    return {3: 180, 4: 180, 5: 90, 6: 90, 7: 270, 8: 270}.get(o, 0)


def look_inside(path: str) -> dict:
    """What FFprobe would say about the file, as far as probe() needs it – read by PyAV (runs in the video helper)."""
    import av

    from . import vcomp
    if vcomp.TRACE:
        vcomp.TRACE(path)
    try:
        with av.open(path) as c:
            streams = []
            for s in c.streams:
                d = {"codec_type": s.type, "duration": float(s.duration * s.time_base) if s.duration and s.time_base else 0,
                     "tags": {k.lower(): v for k, v in (s.metadata or {}).items()}}
                if s.type == "video":
                    cc = s.codec_context
                    d.update(width=cc.width, height=cc.height, codec_name=cc.name, avg_frame_rate=str(s.average_rate or 0),
                             r_frame_rate=str(s.base_rate or 0), disposition={"attached_pic": int("attached_pic" in str(
                                 getattr(s.disposition, "name", "") or s.disposition))})
                streams.append(d)
            pic = next((i for i, d in enumerate(streams) if d["codec_type"] == "video" and
                        not d["disposition"]["attached_pic"]), None)
            if pic is not None and os.path.splitext(path)[1].lower() not in IMAGE_EXTS:      # (a photo's turn: _exif_turn)
                f = next(c.decode(c.streams[pic]))          # (how a phone's video is turned is written beside its first picture)
                streams[pic]["side_data_list"] = [{"rotation": f.rotation}] if f.rotation else []
            return {"streams": streams, "format": {"duration": (c.duration or 0) / 1e6}}
    finally:
        if vcomp.TRACE:
            vcomp.TRACE("")


def _quick_look(path: str) -> dict | None:
    """30 Dec 2026 – the same facts from the video helper's process: on his PC every start of ffprobe.exe took 0.6 to 13.5 s,
    the reading itself 0.03. None: ask FFprobe as before (it also words the errors)."""
    from . import vhelper
    if not vhelper.enabled():
        return None
    try:
        info = vhelper.run_job("look", {"path": os.path.abspath(path)})
    except Exception:  # noqa: BLE001 – (a kind PyAV can't read, a helper that can't start: the old way)
        return None
    kinds = [d for d in info["streams"] if d["codec_type"] in ("video", "audio")]
    return info if kinds and all(d["codec_type"] == "audio" or d["width"] and d["height"] for d in kinds) else None


def probe(path: str) -> Media:
    """What a file holds (FFprobe): kind, length, picture size, frame rate, sound."""
    ext = os.path.splitext(path)[1].lower()
    info = _quick_look(path)
    exe = ffprobe_exe() if info is None else None
    if info is not None:
        pass
    elif exe:
        r = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                           timeout=60)
        if r.returncode != 0:
            raise ValueError(f"{os.path.basename(path)}: not a video, sound or picture file FFmpeg can read")
        info = json.loads(r.stdout or "{}")
    else:                                                   # (no ffprobe: the converter's simpler probe)
        from .converter import probe_media
        p = probe_media(path)
        info = {"format": {"duration": p.duration},
                "streams": ([{"codec_type": "video", "width": p.width, "height": p.height, "codec_name": p.vcodec}]
                            if p.has_video else []) + ([{"codec_type": "audio"}] if p.has_audio else [])}
    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur = 0.0
    for src in (info.get("format") or {}, v or {}, a or {}):
        try:
            dur = max(dur, float(src.get("duration") or 0))
        except (TypeError, ValueError):
            pass
    m = Media(id=_id(), path=os.path.abspath(path), name=os.path.basename(path), has_audio=a is not None,
              has_video=v is not None)
    if v is not None:
        m.width, m.height = int(v.get("width") or 0), int(v.get("height") or 0)
        m.fps = _rate(v.get("avg_frame_rate")) or _rate(v.get("r_frame_rate"))
        m.rotate = _turn(v)
        if m.rotate in (90, 270):                           # (shown upright, as players and FFmpeg show it)
            m.width, m.height = m.height, m.width
    still = v is not None and (ext in IMAGE_EXTS or (v.get("codec_name") in ("mjpeg", "png", "webp", "bmp", "tiff")
                                                     and dur <= 0.05 and a is None))
    if still:
        m.kind, m.duration, m.has_audio = "image", 0.0, False
        m.rotate = _exif_turn(path)                         # (a photo is shown upright, as viewers show it)
        if m.rotate in (90, 270):
            m.width, m.height = m.height, m.width
    elif v is not None:
        m.kind, m.duration = "video", dur
    elif a is not None:
        m.kind, m.duration = "audio", dur
    else:
        raise ValueError(f"{os.path.basename(path)}: no picture or sound in it")
    if m.kind != "image" and m.duration <= 0:
        raise ValueError(f"{os.path.basename(path)}: its length can't be read")
    return m


# ------------------------------------------------------------------ project
@dataclass
class Track:
    id: str
    kind: str                            # video | audio
    name: str
    muted: bool = False                  # audio: silent · video: hidden
    locked: bool = False
    volume_db: float = 0.0               # audio tracks
    role: str = ""                       # "subtitles": the track the speech-to-text subtitles go on (Phase 56)
    pan: float = 0.0                     # Phase 57 – audio tracks: balance −1 (left) … +1 (right)
    solo: bool = False                   # only the solo tracks are heard (in the preview – the export mixes all)
    fx: list = field(default_factory=list)      # the track's effects (vaudio), after its clips are mixed


@dataclass
class Clip:
    id: str
    media: str                           # Media.id
    track: str                           # Track.id
    start: float                         # where it sits on the timeline (s)
    inp: float                           # where it starts in the file (s)
    dur: float                           # how long (s)
    gain_db: float = 0.0                 # sound: louder / quieter
    link: str = ""                       # clips with the same link move, trim, cut and go together (video + its sound)
    fit: str = "fit"                     # picture: how it fills the frame at 100 % – fit | fill | stretch
    props: dict = field(default_factory=dict)   # picture: motion values that differ from the defaults (PROPS)
    keys: dict = field(default_factory=dict)    # picture: name -> [[file time, value, ease], …] (animated ones)
    trans: dict = field(default_factory=dict)   # the transition into this clip from the one before it (Phase 54):
    #                                             {type, dur, dir, soft, ease} – sound clips: {type: "crossfade", dur}
    gen: dict = field(default_factory=dict)     # a generated clip's look (title text, shape, colour …) – Phase 54
    fade_in: float = 0.0                 # sound: seconds of fade-in at the start / fade-out at the end (Phase 54)
    fade_out: float = 0.0
    speed: float = 1.0                   # Phase 55: 0.5 = half speed (twice as long) … 2 = double speed
    reverse: bool = False                # played backwards
    ramp: list = field(default_factory=list)    # a speed ramp: [[part of the clip 0–1, speed], …] (picture clips)
    blend: bool = False                  # slow motion: blend neighbouring frames (smoother than repeating them)
    keep_pitch: bool = True              # sound at another speed keeps its pitch
    grade: dict = field(default_factory=dict)   # colour (vgrade.DEFAULTS keys) – picture clips
    look_group: str = ""                 # 30 Dec 2026: the clips with this letter share Project.grades[letter]
    pan: float = 0.0                     # Phase 57 – sound: balance −1 … +1
    channels: str = "stereo"             # sound: stereo | mono | left | right | swap (vaudio.CHANNELS)
    afx: list = field(default_factory=list)     # sound: the clip's effects (vaudio)
    vol_keys: list = field(default_factory=list)  # sound: volume keyframes [[file time, dB], …] (the rubber band)
    flow: bool = False                   # Phase 58 – slow motion: new in-between frames by optical flow
    fixes: dict = field(default_factory=dict)   # Phase 86: the one-click fixes on it (vfix) – colour, steady, voice …

    @property
    def end(self) -> float:
        return self.start + self.dur

    # ---- sound (Phase 57)
    def tl_time(self, f: float) -> float:
        """Where file time f is on the timeline (the inverse of src; ramps by their average speed)."""
        r = self.rate() or 1.0
        if self.reverse:
            return self.start + (self.inp + self.span() - f) / r
        return self.start + (f - self.inp) / r

    def vol_db(self, t: float) -> float:
        """The volume at timeline time t: the clip's gain and its keyframes (dB)."""
        return vaudio.vol_value(self.vol_keys, self.src(t), self.gain_db)

    def vol_points(self) -> list[tuple[float, float]]:
        """The volume keyframes on the timeline [(time, dB)], in time order (the gain not included)."""
        return sorted((self.tl_time(k[0]), float(k[1])) for k in self.vol_keys)

    def sound_chain(self) -> str:
        """The clip's own sound filters that don't change over time: channels, effects, balance."""
        return ",".join(x for x in (vaudio.channels_filter(self.channels), vaudio.chain(self.afx, SAMPLE_RATE),
                                    vaudio.pan_filter(self.pan)) if x)

    # ---- motion (Phase 53)
    def src(self, t: float) -> float:
        """Timeline time t as a time in the clip's file (where keyframes live) – with its speed, ramp and direction
        (Phase 55)."""
        off = self.offset(t - self.start)
        return self.inp + (self.span() - off if self.reverse else off)

    # ---- speed (Phase 55)
    def rate(self) -> float:
        """How many seconds of the file one second of the clip shows, on average."""
        if self.ramp:
            pts = self.ramp
            return sum((u1 - u0) * (v0 + v1) / 2 for (u0, v0), (u1, v1) in zip(pts, pts[1:])) or 1.0
        return self.speed

    def span(self) -> float:
        """How much of the file the clip shows (seconds)."""
        return self.dur * self.rate()

    def offset(self, local: float) -> float:
        """File seconds shown from the clip's start up to `local` seconds into it (in playing order)."""
        if not self.ramp:
            return local * self.speed
        if self.dur <= 0:
            return 0.0
        u = max(0.0, min(1.0, local / self.dur))
        acc = 0.0
        for (u0, v0), (u1, v1) in zip(self.ramp, self.ramp[1:]):
            if u <= u0:
                break
            b = min(u, u1)
            vb = v0 + (v1 - v0) * ((b - u0) / (u1 - u0) if u1 > u0 else 0.0)
            acc += (b - u0) * (v0 + vb) / 2
        extra = max(0.0, local - self.dur) * self.ramp[-1][1]          # (past its end – a transition's tail)
        return acc * self.dur + extra + min(0.0, local) * self.ramp[0][1]

    def speed_at(self, local: float) -> float:
        if not self.ramp:
            return self.speed
        u = max(0.0, min(1.0, local / self.dur if self.dur > 0 else 0.0))
        for (u0, v0), (u1, v1) in zip(self.ramp, self.ramp[1:]):
            if u0 <= u <= u1:
                return v0 + (v1 - v0) * ((u - u0) / (u1 - u0) if u1 > u0 else 0.0)
        return self.ramp[-1][1]

    def retimed(self) -> bool:
        return bool(self.ramp) or self.reverse or abs(self.speed - 1.0) > 1e-9

    def value(self, name: str, t: float) -> float:
        """The property's value at timeline time t (keyframes in between are blended by their ease)."""
        k = self.keys.get(name)
        if k:
            return _interp(k, self.src(t))
        return float(self.props.get(name, PROPS[name][0]))

    def animated(self, name: str) -> bool:
        return bool(self.keys.get(name))

    def plain(self) -> bool:
        """Shown as placed – centred, fitted, nothing changed (the export can then simply cut and join)."""
        return self.fit == "fit" and not any(self.keys.values()) and all(
            abs(float(v) - PROPS[n][0]) < 1e-9 for n, v in self.props.items() if n in PROPS)

    def key_times(self) -> list[float]:
        """Timeline times of this clip's keyframes (inside the clip), every property together."""
        out = set()
        for ks in self.keys.values():
            for k in ks:
                t = self.start + (k[0] - self.inp)
                if self.start - 1e-6 <= t <= self.end + 1e-6:
                    out.add(round(t, 6))
        return sorted(out)


# ------------------------------------------------------------------ motion properties (Phase 53)
# name: (default, lowest, highest) – position in frame widths / heights from the centre, scale 1 = as placed,
# rotation in degrees (clockwise), opacity 0–1, crop as a part of the picture taken off each side
PROPS = {
    "x": (0.0, -4.0, 4.0), "y": (0.0, -4.0, 4.0), "scale": (1.0, 0.01, 20.0), "rotation": (0.0, -3600.0, 3600.0),
    "opacity": (1.0, 0.0, 1.0),
    "crop_l": (0.0, 0.0, 0.95), "crop_t": (0.0, 0.0, 0.95), "crop_r": (0.0, 0.0, 0.95), "crop_b": (0.0, 0.0, 0.95),
}
CROPS = ("crop_l", "crop_t", "crop_r", "crop_b")
FITS = {"fit": "Fit inside (whole picture)", "fill": "Fill the frame (edges cut off)",
        "stretch": "Stretch to the frame"}
EASES = {"linear": "Linear", "smooth": "Smooth (ease in and out)", "in": "Ease in (starts slowly)",
         "out": "Ease out (stops slowly)", "hold": "Hold (jump at the next keyframe)"}


# ---- transitions (Phase 54)
TRANSITIONS = {"dissolve": "Cross-dissolve", "dip_black": "Dip to black", "dip_white": "Dip to white",
               "wipe": "Wipe", "push": "Push", "cover": "Slide over", "iris": "Iris (circle)",
               "clock": "Clock wipe", "zoom": "Cross zoom", "blinds": "Blinds"}
DIRS = {"left": "From the right, to the left", "right": "From the left, to the right", "up": "Upwards",
        "down": "Downwards"}
DIRECTED = ("wipe", "push", "cover", "blinds")
TRANS_EASES = ("linear", "smooth")
DEFAULT_TRANS = {"type": "dissolve", "dur": 1.0, "dir": "left", "soft": 0.1, "ease": "smooth"}


def clean_trans(spec, audio: bool = False) -> dict:
    """A transition as stored: known type, a duration of at least two frames' worth (0.04 s) and at most 30 s."""
    if not spec:
        return {}
    try:
        dur = max(0.04, min(30.0, float(spec.get("dur", 1.0))))
    except (TypeError, ValueError):
        dur = 1.0
    if audio:
        return {"type": "crossfade", "dur": dur}
    t = spec.get("type") if spec.get("type") in TRANSITIONS else "dissolve"
    d = spec.get("dir") if spec.get("dir") in DIRS else "left"
    try:
        soft = max(0.0, min(1.0, float(spec.get("soft", 0.1))))
    except (TypeError, ValueError):
        soft = 0.1
    return {"type": t, "dur": dur, "dir": d, "soft": soft,
            "ease": spec.get("ease") if spec.get("ease") in TRANS_EASES else "smooth"}


# ---- speed (Phase 55)
SPEED_MIN, SPEED_MAX = 0.05, 20.0
RAMPS = {
    "slow_middle": ("Slow motion in the middle", [[0, 1], [0.3, 1], [0.4, 0.3], [0.6, 0.3], [0.7, 1], [1, 1]]),
    "fast_middle": ("Fast in the middle (time-lapse)", [[0, 1], [0.25, 1], [0.4, 4], [0.6, 4], [0.75, 1], [1, 1]]),
    "speed_up": ("Speed up (1× → 3×)", [[0, 1], [1, 3]]),
    "slow_down": ("Slow down (1× → 0.25×)", [[0, 1], [1, 0.25]]),
    "ease_in": ("Start slow, then normal", [[0, 0.3], [0.5, 1], [1, 1]]),
}


SUBTITLE_LOOK = {"safe": 1, "size": 0.055, "bold": True, "anchor": "bc", "box": True, "box_opacity": 0.55, "shadow": False,
                 "in": "none", "out": "none", "margin": 0.08}


def clean_ramp(points) -> list:
    """A speed ramp as stored: at least two points, from 0 to 1, in order, speeds in range – or [] for none."""
    try:
        pts = sorted(([max(0.0, min(1.0, float(u))), max(SPEED_MIN, min(SPEED_MAX, float(v)))]
                      for u, v in (points or [])), key=lambda p: p[0])
    except (TypeError, ValueError):
        return []
    if len(pts) < 2:
        return []
    pts[0][0], pts[-1][0] = 0.0, 1.0
    return pts


def _clamp(name: str, v: float) -> float:
    _d, lo, hi = PROPS[name]
    return max(lo, min(hi, float(v)))


def _interp(keys: list, s: float) -> float:
    """The value at file time s from keyframes [[time, value, ease], …] (sorted); before the first / after the
    last one it stays put."""
    if s <= keys[0][0]:
        return float(keys[0][1])
    if s >= keys[-1][0]:
        return float(keys[-1][1])
    for (t0, v0, e0), (t1, v1, _e1) in zip(keys, keys[1:]):
        if t0 <= s <= t1:
            if e0 == "hold" or t1 - t0 < 1e-9:
                return float(v0) if s < t1 else float(v1)
            u = (s - t0) / (t1 - t0)
            if e0 == "smooth":
                u = u * u * (3 - 2 * u)
            elif e0 == "in":
                u = u * u
            elif e0 == "out":
                u = 1 - (1 - u) * (1 - u)
            return float(v0) + (float(v1) - float(v0)) * u
    return float(keys[-1][1])


@dataclass
class Layer:
    """Where a picture clip is drawn at one moment, in project pixels: the file's picture (w × h as shown) scaled by
    sx / sy about its centre (cx, cy), turned by rot degrees, with opacity and the crop (parts off each side)."""
    clip: Clip
    media: Media
    w: float
    h: float
    sx: float
    sy: float
    cx: float
    cy: float
    rot: float
    opacity: float
    crop: tuple

    def corners(self) -> list[tuple[float, float]]:
        """The four corners of what is seen (after the crop), clockwise from the top left."""
        import math
        l, t, r, b = self.crop
        hw, hh = self.w * self.sx / 2, self.h * self.sy / 2
        x0, x1 = -hw + l * 2 * hw, hw - r * 2 * hw
        y0, y1 = -hh + t * 2 * hh, hh - b * 2 * hh
        a = math.radians(self.rot)
        ca, sa = math.cos(a), math.sin(a)
        return [(self.cx + x * ca - y * sa, self.cy + x * sa + y * ca) for x, y in ((x0, y0), (x1, y0), (x1, y1),
                                                                                    (x0, y1))]

    def local(self, x: float, y: float) -> tuple[float, float]:
        """Project pixels → where that is on the clip's own picture, 0–1 across and down (Phase 88)."""
        import math
        a = math.radians(-self.rot)
        dx, dy = x - self.cx, y - self.cy
        lx, ly = dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)
        return (lx / max(1e-9, self.w * self.sx) + 0.5, ly / max(1e-9, self.h * self.sy) + 0.5)

    def contains(self, x: float, y: float) -> bool:
        pts = self.corners()
        sign = 0
        for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
            cross = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
            if abs(cross) < 1e-9:
                continue
            s = 1 if cross > 0 else -1
            if sign and s != sign:
                return False
            sign = s
        return True


@dataclass
class Project:
    width: int = 1920
    height: int = 1080
    fps: float = 30.0
    profile_set: bool = False            # the first video clip sets size and frame rate (unless you chose them)
    media: dict = field(default_factory=dict)            # id -> Media
    tracks: list = field(default_factory=list)           # top to bottom: video tracks (V2 above V1), audio tracks
    clips: list = field(default_factory=list)
    waiting: list = field(default_factory=list)          # captions of parts cut out of the video (vcaptions.follow)
    zone: list | None = None             # [in, out] – the part to export / play (I / O)
    path: str = ""                       # the project file (not stored inside it)
    master_db: float = 0.0               # Phase 57: the master fader
    master_fx: list = field(default_factory=list)       # the master's effects (vaudio), last before the file
    proxy_on: bool = True                # Phase 58: the monitor reads a video's proxy when one has been made
    proxy_height: int = 540              # proxies: lines on the short side (360 / 540 / 720)
    proxy_auto: bool = False             # make proxies for big videos as they are added (on in a new project)
    render_cache: bool = True            # the monitor plays rendered parts from the render cache
    quick: dict = field(default_factory=dict)   # Phase 88: how Quick edit made it (files, purpose, steps, music, loud)
    grades: dict = field(default_factory=dict)       # 30 Dec 2026: colour on top of the clips': {"film": …, "A": …}
    markers: list = field(default_factory=list)      # Phase 137: [{"id", "t", "name", "color"}] in time order

    # ---- creating
    @classmethod
    def new(cls) -> "Project":
        p = cls()
        p.proxy_auto = True                                  # (Phase 137: 4K plays smoothly without being asked)
        p.tracks = [Track(_id(), "video", "V2"), Track(_id(), "video", "V1"), Track(_id(), "audio", "A1"),
                    Track(_id(), "audio", "A2")]
        return p

    # ---- frames
    def q(self, t: float) -> float:
        """t on the frame grid."""
        return round(float(t) * self.fps) / self.fps

    def frame(self) -> float:
        return 1.0 / self.fps

    # ---- lookups
    def track(self, tid: str) -> Track:
        for t in self.tracks:
            if t.id == tid:
                return t
        raise EditError("That track doesn't exist any more")

    def clip(self, cid: str) -> Clip:
        for c in self.clips:
            if c.id == cid:
                return c
        raise EditError("That clip doesn't exist any more")

    def media_of(self, c: Clip) -> Media:
        return self.media[c.media]

    def tracks_of(self, kind: str) -> list[Track]:
        return [t for t in self.tracks if t.kind == kind]

    def on_track(self, tid: str) -> list[Clip]:
        return sorted((c for c in self.clips if c.track == tid), key=lambda c: c.start)

    def linked(self, ids) -> set[str]:
        """These clips and every clip linked to them."""
        ids = set(ids)
        links = {self.clip(i).link for i in ids if self.clip(i).link}
        return ids | {c.id for c in self.clips if c.link and c.link in links}

    def duration(self) -> float:
        return max((c.end for c in self.clips), default=0.0)

    def edit_points(self) -> list[float]:
        pts = {0.0}
        for c in self.clips:
            pts.add(round(c.start, 6))
            pts.add(round(c.end, 6))
        return sorted(pts)

    def _free(self, tid: str, start: float, end: float, ignore=()) -> bool:
        eps = 1e-6
        return all(c.end <= start + eps or c.start >= end - eps
                   for c in self.clips if c.track == tid and c.id not in ignore)

    def _check_locked(self, tids) -> None:
        for tid in tids:
            t = self.track(tid)
            if t.locked:
                raise EditError(f"Track {t.name} is locked – unlock it first (the padlock in its header)")

    # ---- media
    def add_media(self, path: str) -> Media:
        for m in self.media.values():
            if os.path.normcase(m.path) == os.path.normcase(os.path.abspath(path)):
                return m
        m = probe(path)
        self.media[m.id] = m
        if not self.profile_set and m.kind == "video" and m.width and m.height:
            self.width, self.height = m.width + m.width % 2, m.height + m.height % 2
            self.fps = round(m.fps, 3) if 5 <= m.fps <= 120 else 30.0
            self.profile_set = True
        return m

    # ---- placing
    def place(self, media_id: str, tid: str, start: float, inp: float = 0.0, dur: float | None = None) -> list[str]:
        """Put a file on a track at `start` (a video's sound goes on a free audio track, linked). Returns the new
        clip ids."""
        m = self.media[media_id]
        t = self.track(tid)
        if m.kind == "audio" and t.kind != "audio":
            raise EditError("Sound files go on an audio track (A1, A2 …)")
        if m.kind != "audio" and t.kind != "video":
            if m.kind == "video" and m.has_audio:            # only its sound, on the audio track
                return self._place_one(m, t, start, inp, dur, link="")
            raise EditError("Pictures and titles go on a video track (V1, V2 …)")
        if m.kind == "video" and not m.has_video:
            raise EditError("This file has no picture")
        new = self._place_one(m, t, start, inp, dur, link="")
        if m.kind == "video" and m.has_audio:
            c = self.clip(new[0])
            audio = next((a for a in self.tracks_of("audio") if not a.locked and self._free(a.id, c.start, c.end)),
                         None)
            if audio is None:
                audio = self.add_track("audio")
            link = _id()
            c.link = link
            self.clips.append(Clip(_id(), m.id, audio.id, c.start, c.inp, c.dur, link=link))
            new.append(self.clips[-1].id)
        return new

    def _place_one(self, m: Media, t: Track, start: float, inp: float, dur: float | None, link: str) -> list[str]:
        self._check_locked([t.id])
        start, inp = self.q(max(0.0, start)), self.q(max(0.0, inp))
        if m.still:
            dur = self.q(dur or IMAGE_SECONDS)
        else:
            dur = self.q(min(dur or m.duration, m.duration - inp))
        if dur < self.frame():
            raise EditError("Nothing left of the clip to place")
        if not self._free(t.id, start, start + dur):
            raise EditError(f"There's already a clip on {t.name} there – put it somewhere free")
        c = Clip(_id(), m.id, t.id, start, inp, dur, link=link)
        self.clips.append(c)
        return [c.id]

    # ---- moving
    def move(self, ids, dt: float, dtrack: int = 0, anchor: str = "") -> None:
        """Move clips by dt seconds; the clips of the dragged kind (the `anchor` clip's: video or audio) also by
        dtrack tracks of that kind (up = negative). Linked clips go along in time and keep their tracks. Nothing
        moves if anything would end up on top of another clip."""
        sel = set(ids)
        if not sel:
            return
        allc = self.linked(sel)
        dt = self.q(dt)
        chosen = [self.clip(i) for i in allc]
        if min(c.start for c in chosen) + dt < -1e-6:
            dt = -min(c.start for c in chosen)
        kind = self.track(self.clip(anchor or next(iter(sel))).track).kind
        plan = {}
        for c in chosen:
            tid = c.track
            if dtrack and self.track(c.track).kind == kind:
                same = self.tracks_of(kind)
                i = [t.id for t in same].index(c.track) + dtrack
                if not 0 <= i < len(same):
                    raise EditError("There's no track further that way")
                tid = same[i].id
            plan[c.id] = (tid, self.q(c.start + dt))
        self._check_locked({tid for tid, _s in plan.values()} | {c.track for c in chosen})
        for c in chosen:
            tid, s = plan[c.id]
            if not self._free(tid, s, s + c.dur, ignore=allc):
                raise EditError(f"There's another clip on {self.track(tid).name} there")
        for c in chosen:
            c.track, c.start = plan[c.id]

    # ---- trimming
    def trim(self, cid: str, edge: str, t: float) -> None:
        """Move the clip's start ("in") or end ("out") edge to timeline time t (its linked clips too)."""
        c = self.clip(cid)
        group = [self.clip(i) for i in self.linked([cid])]
        group = [g for g in group if abs(g.start - c.start) < 1e-6 and abs(g.end - c.end) < 1e-6] or [c]
        self._check_locked({g.track for g in group})
        t = self.q(t)
        m = self.media_of(c)
        f = self.frame()
        rate = c.rate()
        # (Phase 55: how much file is left before / after what the clip shows, in timeline seconds at its speed;
        # a backwards clip shows the file's end first)
        spare_before = (c.inp if not c.reverse else m.duration - c.inp - c.span()) / rate
        spare_after = (m.duration - c.inp - c.span() if not c.reverse else c.inp) / rate
        if edge == "in":
            t = min(t, c.end - f)
            if not m.still:
                t = max(t, c.start - spare_before - 1e-9)    # not before the file's beginning
            t = max(t, 0.0)
            for g in group:                                  # not into the clip before
                prev = [o.end for o in self.on_track(g.track) if o.id != g.id and o.end <= g.start + 1e-6]
                if prev:
                    t = max(t, max(prev))
            delta = t - c.start
            for g in group:
                r = g.rate()
                if not g.reverse:
                    g.inp = self.q(g.inp + delta) if abs(r - 1) < 1e-9 and not g.ramp else round(g.inp + delta * r, 6)
                g.start, g.dur = self.q(g.start + delta), self.q(g.dur - delta)
        elif edge == "out":
            t = max(t, c.start + f)
            if not m.still:
                t = min(t, c.end + spare_after + 1e-9)       # not past the file's end
            for g in group:
                nxt = [o.start for o in self.on_track(g.track) if o.id != g.id and o.start >= g.end - 1e-6]
                if nxt:
                    t = min(t, min(nxt))
            for g in group:
                new = self.q(t - g.start)
                if g.reverse:
                    g.inp = max(0.0, round(g.inp - (new - g.dur) * g.rate(), 6))
                g.dur = new
        else:
            raise ValueError(edge)

    # ---- trimming with the neighbours (Phase 137): ripple, roll, slip, slide
    def _spare(self, c: Clip) -> tuple[float, float]:
        """How much more of its file there is before and after what the clip shows (timeline seconds at its speed)."""
        m = self.media_of(c)
        if m.still:
            return math.inf, math.inf
        r = c.rate() or 1.0
        before, after = max(0.0, c.inp) / r, max(0.0, m.duration - c.inp - c.span()) / r
        return (after, before) if c.reverse else (before, after)

    def _same_edges(self, c: Clip, start: bool = True, end: bool = True) -> list[Clip]:
        """The clip and the ones linked to it that begin / end with it (its sound)."""
        return [g for g in (self.clip(i) for i in self.linked([c.id])) if g.id == c.id or (
            (not start or abs(g.start - c.start) < 1e-6) and (not end or abs(g.end - c.end) < 1e-6))]

    def _head(self, g: Clip, d: float) -> None:
        """Take d seconds off its beginning (d < 0: show more); its place on the timeline is the caller's."""
        r = g.rate()
        if not g.reverse:
            g.inp = max(0.0, self.q(g.inp + d) if abs(r - 1) < 1e-9 and not g.ramp else round(g.inp + d * r, 6))
        g.dur = self.q(g.dur - d)

    def _tail(self, g: Clip, d: float) -> None:
        """Make its end d seconds later (d < 0: earlier)."""
        if g.reverse:
            g.inp = max(0.0, round(g.inp - d * g.rate(), 6))
        g.dur = self.q(g.dur + d)

    @staticmethod
    def _between(d: float, low: float, high: float) -> float:
        return max(low, min(high, d))

    def _whole(self, d: float) -> float:
        """d on the frame grid, towards 0 (never past a limit it was held to)."""
        n = d * self.fps
        return (math.floor(n + 1e-6) if n >= 0 else math.ceil(n - 1e-6)) / self.fps

    def ripple_trim(self, cid: str, edge: str, t: float) -> float:
        """Move the clip's start or end to t, and everything after it on its tracks (with the clips linked to that) moves
        along: no gap, nothing covered. Returns how much longer the clip became."""
        c = self.clip(cid)
        group = self._same_edges(c)
        f = self.frame()
        if edge == "out":
            d = self._between(t - c.end, max(f - g.dur for g in group), min(self._spare(g)[1] for g in group))
        elif edge == "in":
            d = self._between(c.start - t, max(f - g.dur for g in group), min(self._spare(g)[0] for g in group))
        else:
            raise ValueError(edge)
        d = self._whole(d)
        tracks = {g.track for g in group}
        mine = {g.id for g in group}
        after = {o.id for o in self.clips if o.track in tracks and o.id not in mine and o.start >= c.end - 1e-6}
        after = (self.linked(after) if after else set()) - mine
        self._check_locked(tracks | {self.clip(i).track for i in after})
        if abs(d) < 1e-9:
            return 0.0
        moved = [self.clip(i) for i in after]
        if d < 0 and any(o.start + d < -1e-6 for o in moved):
            raise EditError("A clip linked to one after this is in the way")
        for g in group:
            self._tail(g, d) if edge == "out" else self._head(g, -d)
        for o in moved:
            o.start = self.q(o.start + d)
        for o in moved + group:
            if not self._free(o.track, o.start, o.end, ignore={o.id}):
                raise EditError(f"There's another clip on {self.track(o.track).name} in the way")
        return d

    def cut_after(self, c: Clip) -> Clip | None:
        """The clip that begins where c ends, on its track."""
        return self.next_adjacent(c)

    def roll(self, cid: str, t: float) -> float:
        """Move the cut between this clip and the next one to t: one gets longer by what the other gets shorter. Returns
        how far it moved."""
        a = self.clip(cid)
        b = self.next_adjacent(a)
        if b is None:
            raise EditError("There's no clip right after this one")
        left, right = self._same_edges(a, start=False), self._same_edges(b, end=False)
        self._check_locked({g.track for g in left + right})
        f = self.frame()
        d = self._between(t - a.end, max([f - g.dur for g in left] + [-self._spare(g)[0] for g in right]),
                          min([self._spare(g)[1] for g in left] + [g.dur - f for g in right]))
        d = self._whole(d)
        tracks_l, tracks_r = {g.track: g for g in left}, {g.track: g for g in right}
        for tid in set(tracks_l) ^ set(tracks_r):            # (sound on one side only: it must have room)
            g = tracks_l.get(tid) or tracks_r.get(tid)
            lo, hi = (g.end, g.end + d) if tid in tracks_l else (g.start + d, g.start)
            if lo < hi - 1e-6 and not self._free(tid, lo, hi, ignore={g.id}):
                raise EditError(f"There's another clip on {self.track(tid).name} in the way")
        for g in left:
            self._tail(g, d)
        for g in right:
            self._head(g, d)
            g.start = self.q(g.start + d)
        return d

    def slip(self, cid: str, d: float) -> float:
        """Show another part of the file in the same place on the timeline: d seconds later in it (d < 0: earlier).
        Returns how far."""
        c = self.clip(cid)
        group = [g for g in self._same_edges(c) if not self.media_of(g).still]
        if self.media_of(c).still or not group:
            raise EditError("Pictures and titles have nothing more to show")
        self._check_locked({g.track for g in group})
        room = [(self._spare(g)[::-1] if g.reverse else self._spare(g)) for g in group]   # (in the file's direction)
        d = self._whole(self._between(d, -min(x[0] for x in room), min(x[1] for x in room)))
        for g in group:
            r = g.rate()
            g.inp = max(0.0, self.q(g.inp + d) if abs(r - 1) < 1e-9 and not g.ramp else round(g.inp + d * r, 6))
        return d

    def slide(self, cid: str, d: float) -> float:
        """Move the clip between its neighbours: the one before gets longer or shorter, the one after makes up for it.
        Returns how far."""
        c = self.clip(cid)
        group = self._same_edges(c)
        f = self.frame()
        low, high = -c.start, math.inf
        befores, afters = [], []
        for g in group:
            a, b = self.prev_adjacent(g), self.next_adjacent(g)
            if a is not None:
                befores.append(a)
                low, high = max(low, f - a.dur), min(high, self._spare(a)[1])
            else:
                low = max(low, max((o.end for o in self.on_track(g.track) if o.end <= g.start + 1e-6), default=0.0)
                          - g.start)
            if b is not None:
                afters.append(b)
                low, high = max(low, -self._spare(b)[0]), min(high, b.dur - f)
            else:
                nxt = min((o.start for o in self.on_track(g.track) if o.id != g.id and o.start >= g.end - 1e-6),
                          default=math.inf)
                high = min(high, nxt - g.end)
        if not befores and not afters:
            raise EditError("There's no clip right before or after this one")
        self._check_locked({g.track for g in group + befores + afters})
        d = self._whole(self._between(d, low, high))
        for a in befores:
            self._tail(a, d)
        for g in group:
            g.start = self.q(g.start + d)
        for b in afters:
            self._head(b, d)
            b.start = self.q(b.start + d)
        return d

    # ---- markers (Phase 137)
    def add_marker(self, t: float, name: str = "", color: str = "blue") -> dict:
        t = self.q(max(0.0, t))
        for k in self.markers:
            if abs(k["t"] - t) < self.frame() / 2:
                raise EditError("There's a marker here already – double-click it to name it")
        k = {"id": _id(), "t": t, "name": str(name)[:80], "color": color if color in MARKER_COLOURS else "blue"}
        self.markers = sorted([*self.markers, k], key=lambda x: x["t"])
        return k

    def marker(self, mid: str) -> dict:
        for k in self.markers:
            if k["id"] == mid:
                return k
        raise EditError("That marker doesn't exist any more")

    def set_marker(self, mid: str, t: float | None = None, name: str | None = None, color: str | None = None) -> None:
        k = self.marker(mid)
        if t is not None:
            k["t"] = self.q(max(0.0, t))
        if name is not None:
            k["name"] = str(name)[:80]
        if color in MARKER_COLOURS:
            k["color"] = color
        self.markers.sort(key=lambda x: x["t"])

    def remove_marker(self, mid: str) -> None:
        self.marker(mid)
        self.markers = [k for k in self.markers if k["id"] != mid]

    # ---- chosen settings from another clip (Phase 137)
    ATTRIBUTES = {"colour": "Colour", "motion": "Position, size, turn, opacity, crop", "speed": "Speed and direction",
                  "volume": "Volume and its keyframes", "fades": "Fades", "effects": "Sound effects",
                  "balance": "Balance and channels"}

    @staticmethod
    def attributes_of(c: Clip, audio: bool) -> list[str]:
        """What this clip has to give (only what differs from an untouched clip)."""
        has = {"volume": bool(c.vol_keys) or abs(c.gain_db) > 0.01, "fades": c.fade_in > 0 or c.fade_out > 0,
               "effects": bool(c.afx), "balance": abs(c.pan) > 1e-3 or c.channels != "stereo"} if audio else {
            "colour": bool(c.grade), "motion": c.fit != "fit" or bool(c.props) or any(c.keys.values()),
            "speed": c.retimed()}
        return [k for k, v in has.items() if v]

    def paste_attributes(self, ids, sources: list[Clip], what) -> None:
        """Give these clips the chosen settings of the copied ones – picture settings to picture clips, sound settings to
        sound clips (each from the first copied clip of its kind that has them)."""
        group = [self.clip(i) for i in ids]
        self._check_locked({c.track for c in group})
        done = 0
        for k in what:
            audio = k in ("volume", "fades", "effects", "balance")
            to = [c for c in group if (self.track(c.track).kind == "audio") == audio]
            src = next((s for s in sources if k in self.attributes_of(s, audio)), None)
            if src is None or not to:
                continue
            if k == "colour":
                to = [c for c in to if self.gradable(c)]
                for c in to:
                    c.grade = copy.deepcopy(src.grade)
            elif k == "motion":
                self.paste_motion([c.id for c in to], {"fit": src.fit, "props": src.props, "keys": src.keys,
                                                       "inp": src.inp})
            elif k == "speed":
                to = [c for c in to if not self.media_of(c).still]
                for c in to:
                    if src.ramp:
                        self.set_ramp([c.id], src.ramp)
                    else:
                        self.set_speed([c.id], src.speed, src.reverse, keep_pitch=src.keep_pitch, blend=src.blend,
                                       flow=src.flow)
            for c in to:
                if k == "volume":
                    c.gain_db = src.gain_db
                    shift = c.inp - src.inp
                    c.vol_keys = [[round(x[0] + shift, 6), x[1]] for x in src.vol_keys]
                elif k == "fades":
                    c.fade_in, c.fade_out = min(src.fade_in, c.dur), min(src.fade_out, c.dur)
                elif k == "effects":
                    c.afx = copy.deepcopy(src.afx)
                elif k == "balance":
                    c.pan, c.channels = src.pan, src.channels
            done += len(to)
        if not done:
            raise EditError("Nothing on the copied clip fits the selected ones")

    # ---- cutting
    def split(self, at: float, ids=None) -> list[str]:
        """Cut clips at timeline time `at`: the given ones (and their linked clips), or every clip under it on
        unlocked tracks. Returns the ids of the new right-hand pieces."""
        at = self.q(at)
        targets = [self.clip(i) for i in self.linked(ids)] if ids else list(self.clips)
        targets = [c for c in targets if c.start + 1e-6 < at < c.end - 1e-6 and not self.track(c.track).locked]
        if not targets:
            return []
        relink = {}
        new = []
        for c in targets:
            local = at - c.start
            off, span = c.offset(local), c.span()
            if c.reverse:                                        # (the left piece shows the file's later part)
                r_inp, l_inp = c.inp, c.inp + span - off
            else:
                r_inp, l_inp = c.inp + off, c.inp
            if not c.retimed():
                r_inp = self.q(r_inp)
            right = Clip(_id(), c.media, c.track, at, round(r_inp, 6), self.q(c.end - at), c.gain_db,
                         fit=c.fit, props=dict(c.props), keys=copy.deepcopy(c.keys), gen=copy.deepcopy(c.gen),
                         fade_out=c.fade_out, speed=c.speed, reverse=c.reverse, blend=c.blend,
                         keep_pitch=c.keep_pitch, grade=copy.deepcopy(c.grade), look_group=c.look_group, pan=c.pan, channels=c.channels,
                         afx=copy.deepcopy(c.afx), vol_keys=copy.deepcopy(c.vol_keys), flow=c.flow,
                         fixes=copy.deepcopy(c.fixes))
            if c.ramp:                                           # (each piece keeps its part of the ramp)
                u0 = local / c.dur
                mid = [u0, c.speed_at(local)]
                left = [p for p in c.ramp if p[0] < u0] + [mid]
                rgt = [mid] + [p for p in c.ramp if p[0] > u0]
                c_ramp = [[p[0] / u0, p[1]] for p in left]
                right.ramp = clean_ramp([[(p[0] - u0) / (1 - u0), p[1]] for p in rgt])
                c.ramp = clean_ramp(c_ramp)
            c.inp = round(l_inp, 6)
            c.fade_out = 0.0                                     # (the fade-out goes with the end)
            if c.link:
                right.link = relink.setdefault(c.link, _id())
            c.dur = self.q(at - c.start)
            self.clips.append(right)
            new.append(right.id)
        return new

    # ---- deleting
    def delete(self, ids, ripple: bool = False) -> None:
        """Take clips out (linked ones too). Ripple: everything after them on their tracks closes the gap."""
        ids = self.linked(ids)
        gone = [self.clip(i) for i in ids]
        self._check_locked({c.track for c in gone})
        if ripple:
            by_track: dict[str, list[Clip]] = {}
            for c in gone:
                by_track.setdefault(c.track, []).append(c)
            shifts = []
            for tid, cs in by_track.items():
                for c in sorted(cs, key=lambda x: -x.start):
                    shifts.append((tid, c.end, c.dur))
            self.clips = [c for c in self.clips if c.id not in ids]
            for tid, after, dur in shifts:
                for o in self.clips:
                    if o.track == tid and o.start >= after - 1e-6:
                        o.start = self.q(o.start - dur)
        else:
            self.clips = [c for c in self.clips if c.id not in ids]

    def remove_gap(self, tid: str, at: float) -> float:
        """Close the empty space at `at` on a track: the clips after it (and their linked clips) move left.
        Returns how long the gap was."""
        self._check_locked([tid])
        cs = self.on_track(tid)
        if any(c.start <= at < c.end for c in cs):
            raise EditError("There's a clip there, not a gap")
        before = max((c.end for c in cs if c.end <= at), default=0.0)
        after = [c for c in cs if c.start > at]
        if not after:
            raise EditError("Nothing after this gap to move")
        gap = self.q(min(c.start for c in after) - before)
        self.move([c.id for c in after], -gap)
        return gap

    # ---- links, tracks, sound
    def unlink(self, ids) -> None:
        for i in self.linked(ids):
            self.clip(i).link = ""

    def link(self, ids) -> None:
        cs = [self.clip(i) for i in ids]
        if len(cs) < 2:
            raise EditError("Select a video clip and an audio clip to link")
        lk = _id()
        for c in cs:
            c.link = lk

    def add_track(self, kind: str) -> Track:
        n = len(self.tracks_of(kind)) + 1
        t = Track(_id(), kind, f"{'V' if kind == 'video' else 'A'}{n}")
        if kind == "video":
            self.tracks.insert(0, t)                         # new video tracks go on top
        else:
            self.tracks.append(t)
        return t

    def remove_track(self, tid: str) -> None:
        t = self.track(tid)
        if len(self.tracks_of(t.kind)) <= 1:
            raise EditError("A project keeps at least one video and one audio track")
        if any(c.track == tid for c in self.clips):
            raise EditError(f"{t.name} still has clips – delete them first")
        self.tracks = [x for x in self.tracks if x.id != tid]

    def set_gain(self, ids, db: float) -> None:
        for i in ids:
            self.clip(i).gain_db = max(-60.0, min(24.0, float(db)))

    # ---- sound studio (Phase 57)
    def sounds(self, ids) -> list[Clip]:
        """The sound clips among these and their linked sound (a video clip stands for the sound it brought)."""
        out, seen = [], set()
        for i in self.linked(ids) if ids else []:
            c = self.clip(i)
            if self.track(c.track).kind == "audio" and c.id not in seen:
                out.append(c)
                seen.add(c.id)
        return sorted(out, key=lambda c: (c.start, c.track))

    def _sounds_or_fail(self, ids) -> list[Clip]:
        cs = self.sounds(ids)
        if not cs:
            raise EditError("Select a sound clip (or a video clip with its sound) first")
        self._check_locked({c.track for c in cs})
        return cs

    def set_sound(self, ids, pan: float | None = None, channels: str | None = None) -> None:
        for c in self._sounds_or_fail(ids):
            if pan is not None:
                c.pan = round(max(-1.0, min(1.0, float(pan))), 3)
            if channels is not None:
                if channels not in vaudio.CHANNELS:
                    raise ValueError(channels)
                c.channels = channels

    def set_afx(self, ids, fx: list) -> None:
        """The effects chain of the sound clips (replaced as a whole)."""
        clean = vaudio.clean_fx(fx)
        for c in self._sounds_or_fail(ids):
            c.afx = copy.deepcopy(clean)

    def set_vol_key(self, cid: str, t: float, db: float | None = None, index: int | None = None) -> int:
        """A volume keyframe at timeline time t (in the clip) – a new one, or keyframe `index` moved there; db None =
        the volume the line has there now. Returns its index."""
        c = self.clip(cid)
        if self.track(c.track).kind != "audio":
            raise EditError("Volume keyframes go on sound clips")
        self._check_locked([c.track])
        t = max(c.start, min(c.end, float(t)))
        f = round(c.src(t), 6)
        if db is None:
            db = vaudio.vol_value(c.vol_keys, f)
        db = round(max(vaudio.DB_MIN, min(vaudio.DB_MAX, float(db))), 2)
        keys = [list(k) for k in c.vol_keys]
        if index is not None and 0 <= index < len(keys):
            keys.pop(index)
        tol = 0.25 / self.fps
        keys = [k for k in keys if abs(k[0] - f) > tol]
        keys.append([f, db])
        keys.sort(key=lambda k: k[0])
        c.vol_keys = keys
        return next(i for i, k in enumerate(keys) if k[0] == f)

    def remove_vol_key(self, cid: str, index: int) -> None:
        c = self.clip(cid)
        self._check_locked([c.track])
        if 0 <= index < len(c.vol_keys):
            c.vol_keys = [k for i, k in enumerate(c.vol_keys) if i != index]

    def clear_vol_keys(self, ids) -> None:
        for c in self._sounds_or_fail(ids):
            c.vol_keys = []

    def set_vol_points(self, cid: str, points) -> None:
        """Replace a sound clip's volume keyframes with these timeline breakpoints [(time, dB)] (ducking)."""
        c = self.clip(cid)
        self._check_locked([c.track])
        keys = sorted([round(c.src(max(c.start, min(c.end, t))), 6),
                       round(max(vaudio.DB_MIN, min(vaudio.DB_MAX, float(v))), 2)] for t, v in points)
        out: list = []
        for k in keys:
            if out and abs(out[-1][0] - k[0]) < 1e-5:
                out[-1] = k
            else:
                out.append(k)
        c.vol_keys = out

    def set_track_sound(self, tid: str, volume_db: float | None = None, pan: float | None = None,
                        solo: bool | None = None, muted: bool | None = None, fx: list | None = None) -> None:
        t = self.track(tid)
        if t.kind != "audio":
            raise EditError("That is a video track")
        if volume_db is not None:
            t.volume_db = round(max(vaudio.DB_MIN, min(vaudio.DB_MAX, float(volume_db))), 2)
        if pan is not None:
            t.pan = round(max(-1.0, min(1.0, float(pan))), 3)
        if solo is not None:
            t.solo = bool(solo)
        if muted is not None:
            t.muted = bool(muted)
        if fx is not None:
            t.fx = vaudio.clean_fx(fx)

    def set_master(self, volume_db: float | None = None, fx: list | None = None) -> None:
        if volume_db is not None:
            self.master_db = round(max(vaudio.DB_MIN, min(vaudio.DB_MAX, float(volume_db))), 2)
        if fx is not None:
            self.master_fx = vaudio.clean_fx(fx)

    def sound_level(self, tid: str, t: float, peaks) -> float:
        """About how loud an audio track is at timeline time t (dBFS peak, for the mixer's meters): the loudness
        outline of its files (peaks(path) -> array or None) with the clips' gain, keyframes, fades and the track's
        fader. (The effects are not counted – the master meter, measured by the player, includes everything.)"""
        tr = self.track(tid)
        best = -120.0
        for sp in self.audio_spans(tid):
            if not (sp["s"] <= t < sp["e"]):
                continue
            c = sp["clip"]
            pk = peaks(self.media_of(c).path)
            if pk is None or not len(pk):
                continue
            i = int(c.src(t) * PEAKS_PER_SECOND)
            v = float(pk[max(0, min(len(pk) - 1, i)):max(0, min(len(pk), i + 5))].max(initial=0.0))
            if v <= 1e-6:
                continue
            db = 20 * math.log10(v) + c.vol_db(t) + tr.volume_db
            for a, b, kind, _curve in sp["fades"]:
                if a <= t <= b:
                    u = (t - a) / max(1e-6, b - a)
                    g = u if kind == "in" else 1 - u
                    db += 20 * math.log10(max(1e-4, g))
            best = max(best, db)
        return best

    # ---- motion (Phase 53)
    def pictures(self, ids) -> list[Clip]:
        """The picture clips among these (motion has no meaning for sound)."""
        out = [self.clip(i) for i in ids]
        return [c for c in out if self.track(c.track).kind == "video"]

    def _key_index(self, ks: list, s: float) -> int:
        tol = 0.5 / self.fps
        for i, k in enumerate(ks):
            if abs(k[0] - s) <= tol:
                return i
        return -1

    def _inside(self, c: Clip, at: float) -> None:
        if not (c.start - 1e-6 <= at <= c.end + 1e-6):
            raise EditError("Move the playhead over the clip to set a keyframe there")

    def set_props(self, ids, values: dict, at: float | None = None) -> None:
        """Set motion values on the picture clips. A property that is animated gets a keyframe at timeline time
        `at` (the playhead) – a new one, or the one already there changed; the others simply take the value."""
        cs = self.pictures(ids)
        if not cs:
            raise EditError("Select a picture clip (on a video track) first")
        for c in cs:
            self._check_locked([c.track])
            for name, v in values.items():
                if name not in PROPS:
                    raise ValueError(name)
                v = _clamp(name, v)
                ks = c.keys.get(name)
                if ks:
                    if at is None:
                        raise EditError("This property is animated – set it at the playhead")
                    self._inside(c, at)
                    s = round(c.src(self.q(at)), 6)
                    i = self._key_index(ks, s)
                    if i >= 0:
                        ks[i][1] = v
                    else:
                        ks.append([s, v, ks[-1][2] if ks else "linear"])
                        ks.sort(key=lambda k: k[0])
                elif abs(v - PROPS[name][0]) < 1e-9:
                    c.props.pop(name, None)
                else:
                    c.props[name] = v

    def animate(self, ids, names, on: bool, at: float) -> None:
        """Turn animation on (a first keyframe at the playhead, with the value there) or off (the value at the
        playhead stays, the keyframes go) for these properties."""
        if isinstance(names, str):
            names = [names]
        cs = self.pictures(ids)
        if not cs:
            raise EditError("Select a picture clip (on a video track) first")
        for c in cs:
            self._check_locked([c.track])
            t = min(max(self.q(at), c.start), c.end - self.frame())
            for name in names:
                v = c.value(name, t)
                if on:
                    if not c.keys.get(name):
                        c.keys[name] = [[round(c.src(t), 6), v, "linear"]]
                        c.props.pop(name, None)
                else:
                    c.keys.pop(name, None)
                    if abs(v - PROPS[name][0]) < 1e-9:
                        c.props.pop(name, None)
                    else:
                        c.props[name] = v

    def key_at(self, c: Clip, at: float, names=None) -> bool:
        s = c.src(self.q(at))
        return any(self._key_index(c.keys.get(n) or [], s) >= 0 for n in (names or list(c.keys)))

    def toggle_key(self, ids, at: float, names=None) -> bool:
        """Add a keyframe at the playhead for every animated property (of `names`), or take away the ones there.
        Returns True when keyframes were added."""
        cs = self.pictures(ids)
        live = [(c, [n for n in (names or PROPS) if c.keys.get(n)]) for c in cs]
        live = [(c, ns) for c, ns in live if ns]
        if not live:
            raise EditError("Turn on animation for a property first (its ⏱ button) – then keyframes can be added")
        adding = not any(self.key_at(c, at, ns) for c, ns in live)
        for c, ns in live:
            self._check_locked([c.track])
            self._inside(c, at)
            s = round(c.src(self.q(at)), 6)
            for n in ns:
                ks = c.keys[n]
                i = self._key_index(ks, s)
                if adding and i < 0:
                    ks.append([s, c.value(n, at), ks[-1][2]])
                    ks.sort(key=lambda k: k[0])
                elif not adding and i >= 0:
                    v = ks[i][1]
                    del ks[i]
                    if not ks:                                   # (the last one: the property stays at its value)
                        c.keys.pop(n)
                        if abs(v - PROPS[n][0]) > 1e-9:
                            c.props[n] = v
        return adding

    def set_ease(self, ids, ease: str, at: float | None = None) -> None:
        """How the value travels from a keyframe to the next: the keyframes at the playhead, or (when there are
        none there) every keyframe of the clips."""
        if ease not in EASES:
            raise ValueError(ease)
        for c in self.pictures(ids):
            here = at is not None and self.key_at(c, at)
            s = c.src(self.q(at)) if here else None
            for ks in c.keys.values():
                for k in ks:
                    if s is None or abs(k[0] - s) <= 0.5 / self.fps:
                        k[2] = ease

    def set_fit(self, ids, fit: str) -> None:
        if fit not in FITS:
            raise ValueError(fit)
        for c in self.pictures(ids):
            self._check_locked([c.track])
            c.fit = fit

    def reset_motion(self, ids, names=None) -> None:
        for c in self.pictures(ids):
            self._check_locked([c.track])
            for n in (names or list(PROPS)):
                c.props.pop(n, None)
                c.keys.pop(n, None)
            if names is None:
                c.fit = "fit"

    def preset(self, ids, name: str) -> None:
        """Ready-made motion: "pip_tl" / "pip_tr" / "pip_bl" / "pip_br" (a third of the frame in a corner),
        "left" / "right" (side by side), "zoom_in" / "zoom_out" (a slow zoom over the clip), "fade_in" /
        "fade_out" (opacity over a second), "full" (as placed)."""
        cs = self.pictures(ids)
        if not cs:
            raise EditError("Select a picture clip (on a video track) first")
        W, H = float(self.width), float(self.height)
        for c in cs:
            self._check_locked([c.track])
            if name == "full":
                self.reset_motion([c.id])
                continue
            if name.startswith("pip_") or name in ("left", "right"):
                for n in ("x", "y", "scale"):
                    c.keys.pop(n, None)
                base = self.layer(c, c.start)                     # (its size at 100 %)
                bw, bh = base.w * base.sx / max(1e-9, c.value("scale", c.start)), \
                    base.h * base.sy / max(1e-9, c.value("scale", c.start))
                if name in ("left", "right"):
                    sc = min(W / 2 / bw, H / bh)
                    c.props.update(scale=sc, x=(-0.25 if name == "left" else 0.25), y=0.0)
                else:
                    sc = min(W / 3 / bw, H / 3 / bh)
                    mx, my = 0.04 * W, 0.04 * W
                    cx = (mx + bw * sc / 2) if name[-1] == "l" else (W - mx - bw * sc / 2)
                    cy = (my + bh * sc / 2) if name[-2] == "t" else (H - my - bh * sc / 2)
                    c.props.update(scale=sc, x=(cx - W / 2) / W, y=(cy - H / 2) / H)
                continue
            if name in ("zoom_in", "zoom_out"):
                a, b = (1.0, 1.15) if name == "zoom_in" else (1.15, 1.0)
                c.props.pop("scale", None)
                c.keys["scale"] = [[round(c.inp, 6), a, "smooth"], [round(c.inp + c.dur, 6), b, "smooth"]]
                continue
            if name in ("fade_in", "fade_out"):
                d = min(1.0, c.dur / 2)
                old = c.keys.get("opacity") or []
                top = 1.0 if old else c.value("opacity", c.start)
                top = top if top > 0.01 else 1.0
                a0, a1 = c.inp, c.inp + c.dur
                if name == "fade_in":
                    keep = [k for k in old if k[0] > a0 + d + 1e-6]
                    new = [[round(a0, 6), 0.0, "linear"], [round(a0 + d, 6), top, "linear"]]
                else:
                    keep = [k for k in old if k[0] < a1 - d - 1e-6]
                    new = [[round(a1 - d, 6), top, "linear"], [round(a1, 6), 0.0, "linear"]]
                c.keys["opacity"] = sorted(keep + new, key=lambda k: k[0])
                c.props.pop("opacity", None)
                continue
            raise ValueError(name)

    def paste_motion(self, ids, motion: dict) -> None:
        """Give these picture clips another clip's motion ({fit, props, keys, inp}) – its keyframes at the same
        distance from each clip's start."""
        cs = self.pictures(ids)
        if not cs:
            raise EditError("Select a picture clip (on a video track) first")
        for c in cs:
            self._check_locked([c.track])
            c.fit = motion.get("fit", "fit") if motion.get("fit") in FITS else "fit"
            c.props = {n: _clamp(n, v) for n, v in (motion.get("props") or {}).items() if n in PROPS}
            shift = c.inp - float(motion.get("inp", 0.0))
            c.keys = {n: [[round(k[0] + shift, 6), _clamp(n, k[1]), k[2] if k[2] in EASES else "linear"] for k in ks]
                      for n, ks in (motion.get("keys") or {}).items() if n in PROPS and ks}

    # ---- generated clips (Phase 54)
    def gen_media(self, kind: str) -> Media:
        """The one media entry every clip of this kind shares (a generated clip keeps its look in Clip.gen)."""
        if kind not in GEN_KINDS:
            raise ValueError(kind)
        mid = f"gen_{kind}"
        if mid not in self.media:
            self.media[mid] = Media(mid, "", kind, 0.0, 0, 0, 0.0, False, True,
                                    {"title": "Title", "shape": "Shape", "color": "Colour",
                                     "adjust": "Adjustment"}[kind])
        return self.media[mid]

    def add_generated(self, kind: str, gen: dict, tid: str | None = None, start: float = 0.0,
                      dur: float | None = None) -> str:
        """Put a title / shape / colour on a video track at `start` – on `tid`, or on the lowest video track that is
        free there above every picture already there (a new track on top when none is). Returns the clip id."""
        m = self.gen_media(kind)
        dur = self.q(dur or IMAGE_SECONDS)
        start = self.q(max(0.0, start))
        if tid is None:
            vids = self.tracks_of("video")                       # (top first)
            busy = [i for i, t in enumerate(vids) if not self._free(t.id, start, start + dur)]
            top_busy = min(busy) if busy else len(vids)
            free = [t for i, t in enumerate(vids) if i < top_busy and not t.locked and
                    self._free(t.id, start, start + dur)]
            tid = free[-1].id if free else self.add_track("video").id
        new = self._place_one(m, self.track(tid), start, 0.0, dur, link="")
        self.clip(new[0]).gen = copy.deepcopy(gen)
        return new[0]

    def set_gen(self, ids, values: dict) -> None:
        """Change generated clips' look (only keys given; None removes one)."""
        cs = [c for c in (self.clip(i) for i in ids) if self.media_of(c).generated]
        if not cs:
            raise EditError("Select a title, shape or colour clip first")
        for c in cs:
            self._check_locked([c.track])
            for k, v in values.items():
                if v is None:
                    c.gen.pop(k, None)
                else:
                    c.gen[k] = copy.deepcopy(v)

    # ---- transitions (Phase 54)
    def prev_adjacent(self, c: Clip) -> Clip | None:
        """The clip just before c on its track, ending where c starts."""
        for o in self.clips:
            if o.track == c.track and o.id != c.id and abs(o.end - c.start) < 1e-6:
                return o
        return None

    def next_adjacent(self, c: Clip) -> Clip | None:
        for o in self.clips:
            if o.track == c.track and o.id != c.id and abs(o.start - c.end) < 1e-6:
                return o
        return None

    def trans_span(self, c: Clip):
        """Where c's transition plays: (from, to, the clip before or None) – centred on the cut when a clip comes
        before (no longer than either clip), from c's start otherwise (it comes in over the tracks below). None when
        c has no transition."""
        if not c.trans:
            return None
        d = float(c.trans.get("dur", 1.0))
        a = self.prev_adjacent(c)
        if a is not None:
            d = min(d, a.dur, c.dur)
            return c.start - d / 2, c.start + d / 2, a
        d = min(d, c.dur)
        return c.start, c.start + d, None

    def set_transition(self, ids, spec: dict | None, sound: bool = True) -> None:
        """Give these clips a transition from the clip before them (None / {} takes it away). A picture clip's
        linked sound that starts at the same cut gets a cross-fade of the same length (sound=True)."""
        cs = [self.clip(i) for i in ids]
        if not cs:
            raise EditError("Select a clip first")
        for c in cs:
            self._check_locked([c.track])
            audio = self.track(c.track).kind == "audio"
            c.trans = clean_trans(spec, audio=audio)
            if sound and not audio and c.link:
                for o in self.clips:
                    if o.link == c.link and o.id != c.id and self.track(o.track).kind == "audio" and \
                            abs(o.start - c.start) < 1e-6:
                        o.trans = clean_trans(spec, audio=True)

    def cut_near(self, tid: str, t: float, within: float) -> Clip | None:
        """The clip starting at the cut (or clip start) on track tid nearest to t, if it is within `within`
        seconds."""
        best, bd = None, within
        for c in self.clips:
            if c.track == tid and abs(c.start - t) <= bd:
                best, bd = c, abs(c.start - t)
        return best

    def track_items(self, tid: str, t: float) -> list:
        """What a video track shows at t: [(clip, None)] – or, inside a transition, [(clip before or None, None),
        (clip after, (progress 0–1, transition))]."""
        here = None
        for c in self.clips:
            if c.track == tid and c.start - 1e-9 <= t < c.end - 1e-9:
                here = c
                break
        if here is not None:
            sp = self.trans_span(here)
            if sp and sp[0] - 1e-9 <= t < sp[1] - 1e-9:
                return [(sp[2], None), (here, ((t - sp[0]) / max(1e-9, sp[1] - sp[0]), here.trans))]
            nxt = self.next_adjacent(here)
            sp = self.trans_span(nxt) if nxt is not None else None
            if sp and sp[0] - 1e-9 <= t < sp[1] - 1e-9:
                return [(here, None), (nxt, ((t - sp[0]) / max(1e-9, sp[1] - sp[0]), nxt.trans))]
            return [(here, None)]
        return []

    # ---- sound: fades and cross-fades (Phase 54)
    def audio_spans(self, tid: str) -> list[dict]:
        """How each clip of an audio track sounds: {clip, s, e (timeline), src (file time at s), fades: [(from, to,
        "in" | "out", "lin" | "qsin")]}. A cross-fade at a cut lets the clip before play on past its end and the clip
        after start early (as far as their files have sound – otherwise the fade happens inside the clip)."""
        out = []
        cs = self.on_track(tid)                              # (in order: a clip's neighbours are beside it)
        for i, c in enumerate(cs):
            m = self.media_of(c)
            s, e, src = c.start, c.end, c.inp
            fades = []
            if c.trans:
                a = cs[i - 1] if i and abs(cs[i - 1].end - c.start) < 1e-6 else None
                if a is not None:
                    d = min(float(c.trans.get("dur", 1.0)), a.dur, c.dur)
                    pre = min(d / 2, c.inp) if not c.retimed() else 0.0
                    s, src = c.start - pre, c.inp - pre
                    fades.append((s, c.start + d / 2, "in", "qsin"))
                else:
                    d = min(float(c.trans.get("dur", 1.0)), c.dur)
                    fades.append((c.start, c.start + d, "in", "qsin"))
            nxt = cs[i + 1] if i + 1 < len(cs) and abs(cs[i + 1].start - c.end) < 1e-6 else None
            if nxt is not None and nxt.trans:
                d = min(float(nxt.trans.get("dur", 1.0)), c.dur, nxt.dur)
                left = (m.duration - (c.inp + c.dur)) if m.duration > 0 and not c.retimed() else 0.0
                post = max(0.0, min(d / 2, left))
                e = c.end + post
                fades.append((c.end - d / 2, e, "out", "qsin"))
            if c.fade_in > 1e-4 and not any(f[2] == "in" for f in fades):
                fades.append((c.start, c.start + min(c.fade_in, c.dur), "in", "lin"))
            if c.fade_out > 1e-4 and not any(f[2] == "out" for f in fades):
                fades.append((c.end - min(c.fade_out, c.dur), c.end, "out", "lin"))
            # (Phase 55: the part of the file read – a clip at another speed or backwards is read as a whole and
            # changed to the timeline's length: rate, reverse)
            fsrc, fspan = (c.inp, c.span()) if c.retimed() else (src, e - s)
            out.append({"clip": c, "s": s, "e": e, "src": src, "fades": fades, "fsrc": fsrc, "fspan": fspan,
                        "rate": c.rate(), "reverse": c.reverse, "keep_pitch": c.keep_pitch})
        return out

    def set_fades(self, ids, fade_in: float | None = None, fade_out: float | None = None) -> None:
        cs = [c for c in (self.clip(i) for i in ids) if self.track(c.track).kind == "audio"]
        if not cs:
            raise EditError("Select a sound clip (on an audio track) first")
        for c in cs:
            self._check_locked([c.track])
            if fade_in is not None:
                c.fade_in = round(max(0.0, min(float(fade_in), c.dur)), 4)          # (sound: not on the frame grid)
            if fade_out is not None:
                c.fade_out = round(max(0.0, min(float(fade_out), c.dur)), 4)

    # ---- speed (Phase 55)
    def _ripple(self, changes: list[tuple[Clip, float]], ripple: bool) -> None:
        """Clips got longer / shorter by d seconds (clip, old end): move what comes after them on their tracks
        (ripple) – or refuse when it would run into the next clip."""
        moved: set = set()
        for c, old_end in sorted(changes, key=lambda x: -x[1]):
            d = c.end - old_end
            if abs(d) < 1e-9:
                continue
            after = [o for o in self.clips if o.track == c.track and o.id != c.id and o.start >= old_end - 1e-6
                     and o.id not in moved]
            if not ripple:
                if d > 0 and any(o.start < c.end - 1e-6 for o in after):
                    raise EditError(f"There's another clip on {self.track(c.track).name} in the way – tick "
                                    "\"Move the clips after it\", or make room first")
                continue
            for o in after:
                o.start = self.q(o.start + d)
                moved.add(o.id)

    def set_speed(self, ids, speed: float | None = None, reverse: bool | None = None, ripple: bool = True,
                  keep_pitch: bool | None = None, blend: bool | None = None, flow: bool | None = None) -> None:
        """Play clips (and their linked sound / picture) at another speed or backwards. What they show stays the
        same, so they get longer or shorter."""
        group = [self.clip(i) for i in self.linked(ids)]
        if not group:
            raise EditError("Select a clip first")
        if any(self.media_of(c).still for c in group) and speed is not None:
            raise EditError("Pictures and titles have no speed – drag their end to make them longer")
        self._check_locked({c.track for c in group})
        changes = []
        for c in group:
            old_end, span = c.end, c.span()
            if speed is not None:
                c.speed = max(SPEED_MIN, min(SPEED_MAX, float(speed)))
                c.ramp = []
                c.dur = self.q(max(self.frame(), span / c.speed))
            if reverse is not None:
                c.reverse = bool(reverse)
            if keep_pitch is not None:
                c.keep_pitch = bool(keep_pitch)
            if blend is not None:
                c.blend = bool(blend)
            if flow is not None:
                c.flow = bool(flow) and self.track(c.track).kind == "video"
            changes.append((c, old_end))
        self._ripple(changes, ripple)

    def set_ramp(self, ids, points, ripple: bool = True) -> None:
        """A speed ramp on picture clips (a name from RAMPS or [[part 0–1, speed], …]; None / [] = none). The clip
        keeps showing the same part of its file; its linked sound plays at the ramp's average speed."""
        if isinstance(points, str):
            points = RAMPS[points][1]
        pts = clean_ramp(points)
        cs = self.pictures(ids)
        if not cs:
            raise EditError("Speed ramps are for picture clips (on a video track)")
        if any(self.media_of(c).still for c in cs):
            raise EditError("Pictures and titles have no speed")
        changes = []
        for c in cs:
            self._check_locked([c.track])
            for g in [self.clip(i) for i in self.linked([c.id])]:
                old_end, span = g.end, g.span()
                if g.id == c.id:
                    g.ramp = copy.deepcopy(pts)
                    if not pts:
                        g.speed = max(SPEED_MIN, min(SPEED_MAX, g.speed))
                else:                                              # (the sound: the ramp's average speed)
                    g.ramp = []
                    probe_clip = Clip("", "", "", 0, 0, 1, ramp=pts) if pts else None
                    g.speed = probe_clip.rate() if probe_clip else c.speed
                rate = g.rate()
                g.dur = self.q(max(self.frame(), span / rate))
                changes.append((g, old_end))
        self._ripple(changes, ripple)

    def set_grade(self, ids, values: dict | None, scope: str = "clip") -> None:
        """Colour of picture clips: the keys given (None removes one); values=None resets the grade. scope "group": the
        colour the first clip's group shares (made now if it has none) · "film": the colour over the whole film."""
        cs = [c for c in self.pictures(ids) if self.gradable(c)]
        if not cs:
            raise EditError("Select a video or picture clip first")
        if scope == "clip":
            self._check_locked([c.track for c in cs])
            grades = [c.grade for c in cs]
        else:
            name = "film" if scope == "film" else cs[0].look_group or (self._make_group(cs[0]) if values else "")
            grades = [self.grades.setdefault(name, {})] if name else []
        for g in grades:
            if values is None:
                g.clear()
                continue
            for k, v in values.items():
                if v is None:
                    g.pop(k, None)
                else:
                    g[k] = copy.deepcopy(v)
        self.grades = {k: g for k, g in self.grades.items() if g}

    def scope_grade(self, cid: str, scope: str = "clip") -> dict:
        """The colour set at this place for a clip: its own, its group's or the whole film's."""
        c = self.clip(cid)
        return c.grade if scope == "clip" else self.grades.get("film" if scope == "film" else c.look_group or "-", {})

    def grade_of(self, c: Clip) -> dict:
        """What a clip is painted with: its own colour, then its group's, then the film's (an adjustment clip only its
        own – what lies under it has them already; titles and shapes none)."""
        if not self.grades or self.media_of(c).generated:
            return c.grade
        from . import vgrade
        return vgrade.chain(c.grade, self.grades.get(c.look_group) if c.look_group else None, self.grades.get("film"))

    def colour_group(self, cid: str) -> list[str]:
        """The clips that share a group's colour with this one. None yet: the pieces of the same video – the group that
        the first change makes."""
        c = self.clip(cid)
        same = [o for o in self.clips if self.track(o.track).kind == "video" and not self.media_of(o).generated and
                (o.look_group == c.look_group if c.look_group else o.media == c.media and not o.look_group)]
        return [o.id for o in same] or [cid]

    def _make_group(self, c: Clip) -> str:
        used = {o.look_group for o in self.clips} | set(self.grades)
        name = next(x for x in (a + b for a in ("", *"ABCDEFGH") for b in "ABCDEFGHIJKLMNOPQRSTUVWXYZ") if x not in used)
        for i in self.colour_group(c.id):
            self.clip(i).look_group = name
        return name

    def toggle_in_group(self, cid: str, other: str) -> bool:
        """Clip `other` into this clip's group, or out of it. True: it is in now."""
        c, o = self.clip(cid), self.clip(other)
        if self.media_of(o).generated or self.track(o.track).kind != "video":
            raise EditError("Titles and shapes have no group colour")
        name = c.look_group or self._make_group(c)
        o.look_group = "" if o.look_group == name else name
        return bool(o.look_group)

    def plain_colour(self, ids) -> None:
        """These clips without any colour (to compare with)."""
        for i in ids:
            self.clip(i).grade = {}
        self.grades = {}

    def gradable(self, c: Clip) -> bool:
        """Its colour can be changed: a file's picture, or an adjustment clip (Phase 137: it colours what is under it)."""
        m = self.media_of(c)
        return not m.generated or m.kind == "adjust"

    # ---- smart editing (Phase 56)
    def file_to_timeline(self, c: Clip, f: float) -> float:
        """Where file time f of clip c is on the timeline (clips at normal speed)."""
        return c.start + (f - c.inp)

    def _plain_speed(self, c: Clip) -> None:
        if c.retimed():
            raise EditError("This works on clips at normal speed – set the clip's speed back to 100 % first")

    def remove_ranges(self, cid: str, ranges, ripple: bool = True) -> float:
        """Cut timeline ranges out of a clip (its linked clips too) and close the gaps (ripple). Returns the seconds
        taken out."""
        c = self.clip(cid)
        self._plain_speed(c)
        mine = set(self.linked([cid]))
        self._check_locked({self.clip(i).track for i in mine})
        eps, f = 1e-6, self.frame()
        done = 0.0
        todo = sorted(((self.q(a), self.q(b)) for a, b in ranges), reverse=True)
        # (30 Dec 2026: a film with 720 pauses took 21 s with the window frozen – every cut looked at every piece. What
        # lies behind a cut is only moved by the cuts before it: it is laid aside and moved once, at the end.)
        apart = all(b2 <= a1 + eps for (a1, _b1), (_a2, b2) in zip(todo, todo[1:]))
        tracks = {self.clip(i).track for i in mine}
        aside, moved = [], dict.fromkeys(tracks, 0.0)
        for a, b in todo:
            here = [self.clip(i) for i in mine if any(x.id == i for x in self.clips)]
            lo = min((x.start for x in here), default=0.0)
            hi = max((x.end for x in here), default=0.0)
            a, b = max(a, lo), min(b, hi)
            if b - a < f - eps:
                continue
            for at in (a, b):
                cover = [x.id for x in self.clips if x.id in mine and x.start + eps < at < x.end - eps]
                if cover:
                    mine |= set(self.split(at, cover))
            inside = [x.id for x in self.clips if x.id in mine and x.start >= a - eps and x.end <= b + eps]
            if inside:
                if ripple:
                    for i in self.linked(inside):
                        moved[self.clip(i).track] = moved.get(self.clip(i).track, 0.0) + self.clip(i).dur
                self.delete(inside, ripple=ripple)
                mine -= set(inside)
                done += b - a
            if apart:
                rest = [x for x in self.clips if x.track not in tracks or x.start < a - eps]
                links = {x.link for x in rest if x.link}
                back = [x for x in self.clips if x.track in tracks and x.start >= a - eps]
                if not any(x.link in links for x in back) and all(x.end <= a + eps for x in rest if x.track in tracks):
                    aside += [(x, moved[x.track]) for x in back]
                    self.clips = rest
                    mine -= {x.id for x in back}
        for x, before in aside:
            if moved[x.track] != before:
                x.start = self.q(x.start - (moved[x.track] - before))
            self.clips.append(x)
        return done

    def split_at(self, cid: str, times) -> list[str]:
        """Cut a clip (and its linked clips) at these timeline times. Returns the new pieces' ids."""
        mine = set(self.linked([cid]))
        new = []
        for at in sorted(times):
            cover = [x.id for x in self.clips if x.id in mine and x.start + 1e-6 < at < x.end - 1e-6]
            if cover:
                got = self.split(at, cover)
                mine |= set(got)
                new += got
        return new

    def subtitles_track(self) -> Track | None:
        return next((t for t in self.tracks if t.role == "subtitles"), None)

    def add_subtitles(self, cue_list, look: dict | None = None) -> str:
        """Put subtitle cues [(start, end, text)] (timeline seconds) on the subtitles track – a new video track on
        top, named "Subtitles" – as caption title clips; cues already there in that time span are replaced."""
        if not cue_list:
            raise EditError("No speech was found to make subtitles from")
        tr = self.subtitles_track()
        if tr is None:
            tr = self.add_track("video")
            tr.name, tr.role = "Subtitles", "subtitles"
        self._check_locked([tr.id])
        a0, b0 = min(c[0] for c in cue_list), max(c[1] for c in cue_list)
        self.clips = [c for c in self.clips if not (c.track == tr.id and c.start < b0 - 1e-6 and c.end > a0 + 1e-6)]
        m = self.gen_media("title")
        style = dict(look or {})
        f = self.frame()
        for cue in sorted(cue_list, key=lambda x: (x[0], x[1])):
            a, b, text = cue[0], cue[1], cue[2]
            words = cue[3] if len(cue) > 3 else None       # Phase 78: each word's time, from the cue's start
            shift = a - self.q(max(0.0, a))
            a, b = self.q(max(0.0, a)), self.q(b)
            if b - a < f:
                b = a + f
            if not self._free(tr.id, a, b):
                prev = [c for c in self.clips if c.track == tr.id and c.start < b and c.end > a]
                for c in prev:                                   # (touching cues: the earlier one ends here)
                    if c.start < a:
                        c.dur = self.q(a - c.start)
                if not self._free(tr.id, a, b):
                    continue
            c = Clip(_id(), m.id, tr.id, a, 0.0, self.q(b - a))
            c.gen = {**SUBTITLE_LOOK, **style, "text": text}
            if words:
                c.gen["words"] = [[round(max(0.0, float(x) + shift), 3), round(max(0.0, float(y) + shift), 3), str(w)]
                                  for x, y, w in words]
            self.clips.append(c)
            vcaptions.tie(self, c)                           # 30 Dec 2026: it goes where its moment of the video goes
        return tr.id

    def place_montage(self, items: list[dict], tid: str | None = None) -> str:
        """Phase 78 – a montage: items [{media, start, inp, dur}] (timeline seconds, the picture only) put one after
        another on `tid`, or on a free video track (a new one named "Montage" when none is free); pictures get a
        slow zoom, in and out in turn. Cut points are the frames nearest the given times. Returns the track id."""
        if not items:
            raise EditError("Nothing to put in the montage")
        a0 = self.q(min(i["start"] for i in items))
        b0 = self.q(max(i["start"] + i["dur"] for i in items))
        if tid is None:
            tid = next((t.id for t in reversed(self.tracks_of("video")) if not t.locked and t.role != "subtitles"
                        and self._free(t.id, a0, b0)), None)
            if tid is None:
                t = self.add_track("video")
                t.name = "Montage"
                tid = t.id
        tr = self.track(tid)
        if tr.kind != "video":
            raise EditError("A montage goes on a video track")
        zoom = 0
        for it in sorted(items, key=lambda x: x["start"]):
            m = self.media[it["media"]]
            a = self.q(it["start"])
            b = self.q(it["start"] + it["dur"])
            if b - a < self.frame() - 1e-6:
                continue
            new = self._place_one(m, tr, a, 0.0 if m.still else it["inp"], b - a, link="")
            if m.kind == "image":
                self.preset(new, "zoom_in" if zoom % 2 == 0 else "zoom_out")
                zoom += 1
        return tid

    def subtitle_cues(self, tid: str | None = None) -> list[tuple[float, float, str]]:
        """The subtitles track's cues (for an .srt file)."""
        tr = self.track(tid) if tid else self.subtitles_track()
        if tr is None:
            return []
        out = []
        for c in self.on_track(tr.id):
            if self.media_of(c).kind == "title":
                out.append((c.start, c.end, str(c.gen.get("text", ""))))
        return out

    def apply_reframe(self, cid: str, track: list[tuple[float, float]]) -> None:
        """Follow the subject: the clip fills the frame and its position follows `track` [(file time, subject x
        0–1)] as smooth keyframes (never showing past the picture's edge)."""
        c = self.clip(cid)
        if self.track(c.track).kind != "video":
            raise EditError("Reframing is for picture clips")
        self._check_locked([c.track])
        m = self.media_of(c)
        w, h = float(m.width or self.width), float(m.height or self.height)
        W, H = float(self.width), float(self.height)
        c.fit = "fill"
        sc = c.value("scale", c.start)
        disp_w = w * max(W / w, H / h) * sc
        room = max(0.0, (disp_w - W) / 2) / W
        c.props.pop("x", None)
        if not track:
            c.keys.pop("x", None)
            return
        c.keys["x"] = [[round(t, 6), max(-room, min(room, -(u - 0.5) * disp_w / W)), "smooth"] for t, u in track]

    def set_aspect(self, aw: int, ah: int) -> None:
        """A new frame shape (9:16 vertical, 1:1 square, 4:5 …) at the project's height of detail: 1080 wide for
        vertical and square, the long side kept otherwise."""
        long_side = max(self.width, self.height)
        if aw < ah:
            w = 1080
            h = int(round(w * ah / aw / 2)) * 2
        elif aw == ah:
            w = h = 1080
        else:
            w = long_side
            h = int(round(w * ah / aw / 2)) * 2
        self.width, self.height, self.profile_set = w, h, True

    def layer(self, c: Clip, t: float) -> Layer:
        """Where clip c is drawn at timeline time t (project pixels)."""
        m = self.media_of(c)
        w = float(m.width or self.width)
        h = float(m.height or self.height)
        W, H = float(self.width), float(self.height)
        if c.fit == "stretch":
            sx, sy = W / w, H / h
        else:
            k = max(W / w, H / h) if c.fit == "fill" else min(W / w, H / h)
            sx = sy = k
        sc = c.value("scale", t)
        crop = tuple(c.value(n, t) for n in CROPS)
        crop = (crop[0], crop[1], min(crop[2], 0.99 - crop[0]), min(crop[3], 0.99 - crop[1]))
        return Layer(c, m, w, h, sx * sc, sy * sc, W / 2 + c.value("x", t) * W, H / 2 + c.value("y", t) * H,
                     c.value("rotation", t), c.value("opacity", t), crop)

    def layers_at(self, t: float) -> list[Clip]:
        """The picture clips seen at timeline time t, bottom track first (the order they are painted in)."""
        out = []
        for tr in reversed(self.tracks_of("video")):
            if tr.muted:
                continue
            for c in self.clips:
                if c.track == tr.id and c.start - 1e-9 <= t < c.end - 1e-9:
                    out.append(c)
                    break
        return out

    def needs_layering(self, a: float = 0.0, b: float | None = None) -> bool:
        """True when the picture from a to b is more than one plain clip at a time: a clip with motion, opacity or
        crop, or two pictures on top of each other (the lower one shows round a smaller upper one)."""
        b = self.duration() if b is None else b
        vis = [c for c in self.clips if self.track(c.track).kind == "video" and not self.track(c.track).muted
               and c.end > a + 1e-6 and c.start < b - 1e-6]
        if any(not c.plain() or (self.media_of(c).kind == "image" and self.media_of(c).rotate) or
               self.media_of(c).generated or c.trans or c.retimed() or self.grade_of(c) for c in vis):
            return True
        for i, c in enumerate(vis):
            for o in vis[i + 1:]:
                if o.track != c.track and o.start < c.end - 1e-6 and c.start < o.end - 1e-6:
                    return True
        return False

    # ---- what plays when
    def video_plan(self, a: float = 0.0, b: float | None = None) -> list[dict]:
        """The picture from a to b: [{t, dur, clip | None}] – at every moment the clip on the highest visible video
        track (empty stretches: None = black)."""
        b = self.duration() if b is None else b
        order = {t.id: i for i, t in enumerate(self.tracks)}
        vis = [c for c in self.clips if self.track(c.track).kind == "video" and not self.track(c.track).muted]
        cuts = sorted({a, b} | {x for c in vis for x in (c.start, c.end) if a < x < b})
        out: list[dict] = []
        for x, y in zip(cuts, cuts[1:]):
            if y - x < 1e-6:
                continue
            mid = (x + y) / 2
            under = [c for c in vis if c.start <= mid < c.end]
            top = min(under, key=lambda c: order[c.track]) if under else None
            if out and out[-1]["clip"] is top and abs(out[-1]["t"] + out[-1]["dur"] - x) < 1e-6:
                out[-1]["dur"] += y - x                       # (one clip spanning several cut points)
            else:
                out.append({"t": x, "dur": y - x, "clip": top})
        return out

    def audio_plan(self, listen: bool = False) -> list[tuple[Track, list[Clip]]]:
        """The audio tracks that are heard, each with its clips in order. listen=True (the preview): when tracks
        are on solo, only those (Phase 57)."""
        heard = [t for t in self.tracks_of("audio") if not t.muted]
        if listen and any(t.solo for t in heard):
            heard = [t for t in heard if t.solo]
        return [(t, self.on_track(t.id)) for t in heard]

    # ---- saving
    def to_dict(self) -> dict:
        return {"format": FORMAT, "version": VERSION, "width": self.width, "height": self.height, "fps": self.fps,
                "profile_set": self.profile_set, "zone": self.zone, "master_db": self.master_db,
                "master_fx": self.master_fx, "proxy_on": self.proxy_on, "proxy_height": self.proxy_height,
                "proxy_auto": self.proxy_auto, "render_cache": self.render_cache, "quick": self.quick,
                "markers": _own(self.markers), "grades": _own(self.grades),
                "media": [_fields(m) for m in self.media.values()],
                "tracks": [_fields(t) for t in self.tracks], "clips": [_fields(c) for c in self.clips],
                "waiting": [_fields(c) for c in self.waiting]}

    @classmethod
    def from_dict(cls, d: dict) -> "Project":
        if d.get("format") != FORMAT:
            raise ValueError("Not a video project of this app")
        p = cls(width=int(d.get("width") or 1920), height=int(d.get("height") or 1080),
                fps=float(d.get("fps") or 30.0), profile_set=bool(d.get("profile_set")), zone=d.get("zone"))
        try:
            p.master_db = max(vaudio.DB_MIN, min(vaudio.DB_MAX, float(d.get("master_db") or 0.0)))
        except (TypeError, ValueError):
            p.master_db = 0.0
        p.master_fx = vaudio.clean_fx(d.get("master_fx"))
        p.proxy_on = bool(d.get("proxy_on", True))                     # (Phase 58)
        p.proxy_height = d.get("proxy_height") if d.get("proxy_height") in (360, 540, 720) else 540
        p.proxy_auto = bool(d.get("proxy_auto", False))
        p.render_cache = bool(d.get("render_cache", True))
        p.quick = d.get("quick") if isinstance(d.get("quick"), dict) else {}
        p.grades = {str(k): _own(v) for k, v in (d.get("grades") if isinstance(d.get("grades"), dict) else {}).items()
                    if isinstance(v, dict) and v}
        for k in d.get("markers") if isinstance(d.get("markers"), list) else []:
            try:
                p.markers.append({"id": str(k.get("id") or _id()), "t": max(0.0, float(k["t"])),
                                  "name": str(k.get("name") or "")[:80],
                                  "color": k.get("color") if k.get("color") in MARKER_COLOURS else "blue"})
            except (TypeError, ValueError, KeyError, AttributeError):
                pass
        p.markers.sort(key=lambda k: k["t"])
        fields_m = set(Media.__dataclass_fields__)
        fields_t = set(Track.__dataclass_fields__)
        fields_c = set(Clip.__dataclass_fields__)
        for m in d.get("media") or []:
            mm = Media(**{k: v for k, v in m.items() if k in fields_m})
            p.media[mm.id] = mm
        p.tracks = [Track(**{k: v for k, v in t.items() if k in fields_t}) for t in d.get("tracks") or []]
        p.clips = [Clip(**{k: v for k, v in c.items() if k in fields_c}) for c in d.get("clips") or []]
        try:                                                    # (30 Dec 2026: captions of a part cut out)
            p.waiting = [Clip(**{k: _own(v) for k, v in c.items() if k in fields_c}) for c in d.get("waiting") or []
                         if isinstance(c.get("gen"), dict) and isinstance(c["gen"].get("of"), dict)]
        except (TypeError, AttributeError):
            p.waiting = []
        for c in p.clips:                                       # (motion: only known properties, keyframes sorted)
            c.fit = c.fit if c.fit in FITS else "fit"
            c.props = {n: _clamp(n, v) for n, v in (c.props or {}).items() if n in PROPS}
            keys = {}
            for n, ks in (c.keys or {}).items():
                if n in PROPS and ks:
                    keys[n] = sorted(([float(k[0]), _clamp(n, k[1]), k[2] if len(k) > 2 and k[2] in EASES
                                       else "linear"] for k in ks), key=lambda k: k[0])
            c.keys = keys
            audio = any(t.id == c.track and t.kind == "audio" for t in p.tracks)
            c.trans = clean_trans(c.trans, audio=audio) if isinstance(c.trans, dict) and c.trans else {}
            c.gen = c.gen if isinstance(c.gen, dict) else {}
            try:
                c.fade_in, c.fade_out = max(0.0, float(c.fade_in or 0)), max(0.0, float(c.fade_out or 0))
            except (TypeError, ValueError):
                c.fade_in = c.fade_out = 0.0
            try:
                c.speed = max(SPEED_MIN, min(SPEED_MAX, float(c.speed or 1.0)))
            except (TypeError, ValueError):
                c.speed = 1.0
            c.reverse, c.blend, c.keep_pitch = bool(c.reverse), bool(c.blend), bool(c.keep_pitch)
            c.ramp = clean_ramp(c.ramp) if not audio else []
            c.grade = c.grade if isinstance(c.grade, dict) and not audio else {}
            c.look_group = c.look_group if isinstance(c.look_group, str) and not audio else ""
            try:                                                # (Phase 57: sound)
                c.pan = max(-1.0, min(1.0, float(c.pan or 0.0)))
            except (TypeError, ValueError):
                c.pan = 0.0
            c.channels = c.channels if c.channels in vaudio.CHANNELS else "stereo"
            c.afx = vaudio.clean_fx(c.afx) if audio else []
            vk = []
            for k in (c.vol_keys or []) if audio and isinstance(c.vol_keys, list) else []:
                try:
                    vk.append([float(k[0]), max(vaudio.DB_MIN, min(vaudio.DB_MAX, float(k[1])))])
                except (TypeError, ValueError, IndexError):
                    pass
            c.vol_keys = sorted(vk, key=lambda k: k[0])
            c.flow = bool(c.flow) and not audio
        for t in p.tracks:
            try:
                t.pan = max(-1.0, min(1.0, float(t.pan or 0.0)))
                t.volume_db = max(vaudio.DB_MIN, min(24.0, float(t.volume_db or 0.0)))
            except (TypeError, ValueError):
                t.pan, t.volume_db = 0.0, 0.0
            t.solo = bool(t.solo) and t.kind == "audio"
            t.fx = vaudio.clean_fx(t.fx) if t.kind == "audio" else []
        if not p.tracks_of("video"):
            p.tracks.insert(0, Track(_id(), "video", "V1"))
        if not p.tracks_of("audio"):
            p.tracks.append(Track(_id(), "audio", "A1"))
        known = {t.id for t in p.tracks}
        p.clips = [c for c in p.clips if c.track in known and c.media in p.media]
        return p

    def copy(self) -> "Project":
        q = object.__new__(Project)
        for k, v in self.__dict__.items():
            if k == "media":
                q.media = {i: _twin(m) for i, m in v.items()}
            elif k in ("tracks", "clips", "waiting"):
                q.__dict__[k] = [_twin(x) for x in v]
            else:
                q.__dict__[k] = _own(v)
        return q

    def missing(self) -> list[Media]:
        return [m for m in self.media.values() if not m.generated and not os.path.exists(m.path)]


def save(project: Project, path: str) -> str:
    """Save the project (JSON). Each file is stored with its full path and its path relative to the project, so a
    folder moved with its project still opens."""
    d = project.to_dict()
    base = os.path.dirname(os.path.abspath(path))
    for m in d["media"]:
        try:
            m["relative"] = os.path.relpath(m["path"], base)
        except ValueError:                                   # (another drive)
            m["relative"] = ""
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    into_place(tmp, path)
    project.path = path
    return path


def load(path: str) -> Project:
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    base = os.path.dirname(os.path.abspath(path))
    for m in d.get("media") or []:
        rel = m.get("relative")
        if not os.path.exists(m.get("path", "")) and rel and os.path.exists(os.path.join(base, rel)):
            m["path"] = os.path.normpath(os.path.join(base, rel))
    p = Project.from_dict(d)
    p.path = path
    return p


# ------------------------------------------------------------------ preview (mpv cut lists)
def _edl_entry(path: str, start: float, length: float) -> str:
    p = path.replace("\\", "/")
    return f"%{len(p.encode('utf-8'))}%{p},{start:.6f},{length:.6f}"


_PROXY_SECONDS = 60.0
_proxy_lock = threading.Lock()


def _ffmpeg(args: list[str], timeout: float = 300) -> None:
    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError("FFmpeg not found – run setup.bat again")
    r = subprocess.run([exe, "-hide_banner", "-v", "error", "-y", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "FFmpeg failed").strip()[-400:])


def filler(cache: str, kind: str) -> str:
    """A minute of black picture (kind "black") or silence ("silence") for the gaps in the preview – made once."""
    os.makedirs(cache, exist_ok=True)
    out = os.path.join(cache, "black.mkv" if kind == "black" else "silence.flac")
    with _proxy_lock:
        if not os.path.exists(out):
            tmp = out + ".part" + os.path.splitext(out)[1]
            if kind == "black":
                _ffmpeg(["-f", "lavfi", "-i", "color=c=black:s=64x36:r=1", "-t", str(_PROXY_SECONDS), "-c:v",
                         "libx264", "-preset", "ultrafast", "-g", "5", "-pix_fmt", "yuv420p", tmp])
            else:
                _ffmpeg(["-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo", "-t", str(_PROXY_SECONDS),
                         "-c:a", "flac", tmp])
            into_place(tmp, out)
    return out


def still_proxy(cache: str, path: str) -> str:
    """A picture as a minute of video (1 frame a second) – mpv plays it like any clip in the cut list."""
    import hashlib
    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime}".encode()).hexdigest()[:16]
    out = os.path.join(cache, f"still_{key}.mkv")
    with _proxy_lock:
        if not os.path.exists(out):
            os.makedirs(cache, exist_ok=True)
            tmp = out + ".part.mkv"
            _ffmpeg(["-loop", "1", "-framerate", "1", "-i", path, "-t", str(_PROXY_SECONDS), "-vf",
                     "scale='min(1920,iw)':-2,format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
                     "-tune", "stillimage", tmp])
            into_place(tmp, out)
    return out


def _segments(src: str, inp: float, dur: float, loop: float | None = None) -> list[str]:
    """Cut-list lines for dur seconds of src from inp; a looping filler / still is repeated (it is a minute long)."""
    out = []
    if loop is None:
        if dur > 1e-4:
            out.append(_edl_entry(src, inp, dur))
        return out
    left = dur
    while left > 1e-4:
        n = min(left, loop)
        out.append(_edl_entry(src, 0.0, n))
        left -= n
    return out


@dataclass
class Preview:
    """What mpv plays: the picture cut list (main file), one cut list per audio "lane" (audio files) with its volume
    filter (the clips' gain, keyframes and fades as ffmpeg filter text with time ranges); each audio track's own
    filters (effects, balance, fader) and the master's – mixed as the export mixes them (Phase 57)."""
    main: str
    audio: list                          # [(cut list path, track id, volume filter text)]
    duration: float
    picture: bool = True                 # False: the compositor paints the picture, mpv only plays the sound and
    #                                      keeps the time (main is then silence as long as the timeline)
    tracks: dict = field(default_factory=dict)      # track id -> its filters after its lanes are mixed
    master: str = ""                     # the master's filters
    pending: list = field(default_factory=list)     # clip effect sounds not made yet: [audio_proxy arguments]
    sig: str = ""                        # what the cut lists say (the same: only the mix changed – no reload)


def _playable(p: Project) -> Project:
    """The project without the clips whose file is missing (moved or deleted): they play / export as black and
    silence, so the rest of the timeline still works."""
    gone = {m.id for m in p.missing()}
    if not gone:
        return p
    q = p.copy()
    q.clips = [c for c in q.clips if c.media not in gone]
    return q


def _tempo(rate: float, reverse: bool, keep_pitch: bool) -> str:
    """FFmpeg filters that play sound at `rate` (backwards too) – keeping its pitch (atempo, chained for very slow
    speeds) or not (a changed sample rate, like a record) – Phase 55."""
    out = ["areverse"] if reverse else []
    if abs(rate - 1.0) > 1e-6:
        if keep_pitch:
            r = rate
            while r < 0.5 - 1e-9:
                out.append("atempo=0.5")
                r /= 0.5
            while r > 100.0:
                out.append("atempo=100")
                r /= 100.0
            out.append(f"atempo={r:.6f}")
        else:
            out.append(f"asetrate={int(round(SAMPLE_RATE * rate))},aresample={SAMPLE_RATE}")
    return ",".join(out)


def audio_proxy(cache: str, path: str, fsrc: float, fspan: float, rate: float, reverse: bool,
                keep_pitch: bool, chain: str = "", make: bool = True) -> str | None:
    """The sound of a clip at another speed or backwards, or with its effects (Phase 57: `chain`), made once as a
    file for the preview (mpv's cut lists can't change speed, and the effects are worked out once rather than live
    for every clip). make=False: only if it is made already (else None)."""
    import hashlib
    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime}|{fsrc:.6f}|{fspan:.6f}|{rate:.6f}|{reverse}|"
                       f"{keep_pitch}|{chain}".encode()).hexdigest()[:20]
    out = os.path.join(cache, f"{'speed' if not chain else 'fx'}_{key}.flac")
    if not make:
        return out if os.path.exists(out) else None
    with _proxy_lock:
        if not os.path.exists(out):
            os.makedirs(cache, exist_ok=True)
            tmp = out + ".part.flac"
            af = ",".join(x for x in (f"aresample={SAMPLE_RATE},aformat=channel_layouts=stereo",
                                      _tempo(rate, reverse, keep_pitch) if (abs(rate - 1) > 1e-6 or reverse) else "",
                                      chain) if x)
            _ffmpeg(["-ss", f"{fsrc:.6f}", "-t", f"{fspan:.6f}", "-i", path, "-vn", "-af", af,
                     "-c:a", "flac", tmp], timeout=1800)
            into_place(tmp, out)
    return out


def _clip_volume(c: Clip, s: float, e: float, t0: float = 0.0) -> list[str]:
    """The volume filters of a clip's sound from timeline s to e – gain, keyframes (Phase 57) – with t counted
    from t0 (the preview: the timeline's start; the export: the clip's own start)."""
    out = []
    rng = f":enable='between(t,{s - t0:.4f},{e - t0:.4f})'" if t0 == 0.0 else ""
    if abs(c.gain_db) > 0.01:
        out.append(f"volume=volume={c.gain_db:.2f}dB{rng}")
    if c.vol_keys:
        out.append(f"volume=volume='{vaudio.vol_expr(c.vol_points(), t0)}':eval=frame{rng}")
    return out


def track_chain(t: Track) -> str:
    """An audio track's own filters, after its clips are mixed: effects, balance, fader."""
    return ",".join(x for x in (vaudio.chain(t.fx, SAMPLE_RATE), vaudio.pan_filter(t.pan),
                                f"volume={t.volume_db:.2f}dB" if abs(t.volume_db) > 0.01 else "") if x)


def master_chain(p: Project) -> str:
    return ",".join(x for x in (f"volume={p.master_db:.2f}dB" if abs(p.master_db) > 0.01 else "",
                                vaudio.chain(p.master_fx, SAMPLE_RATE)) if x)


def build_preview(p: Project, cache: str, picture: bool = True) -> Preview | None:
    """Write the cut lists for the current timeline (None when it's empty). picture=False: no picture cut list –
    the main file is silence as long as the timeline (the compositor paints the picture, Phase 53)."""
    total = p.duration()
    if total <= 0:
        return None
    p = _playable(p)
    os.makedirs(cache, exist_ok=True)
    if not picture:
        main = os.path.join(cache, "timeline_clock.edl")
        _write(main, ["# mpv EDL v0"] + _segments(filler(cache, "silence"), 0, total, _PROXY_SECONDS))
    black = filler(cache, "black") if picture else ""
    lines = ["# mpv EDL v0"]
    for seg in (p.video_plan(0, total) if picture else []):
        c = seg["clip"]
        if c is None:
            lines += _segments(black, 0, seg["dur"], _PROXY_SECONDS)
            continue
        m = p.media_of(c)
        off = c.inp + (seg["t"] - c.start)
        if m.generated:                                      # (titles need the compositor – black here)
            lines += _segments(black, 0, seg["dur"], _PROXY_SECONDS)
        elif m.kind == "image":
            lines += _segments(still_proxy(cache, m.path), 0, seg["dur"], _PROXY_SECONDS)
        else:
            lines += _segments(m.path, off, seg["dur"])
    if picture:
        main = os.path.join(cache, "timeline_video.edl")
        _write(main, lines)
    silence = filler(cache, "silence")
    audio = []
    tracks: dict = {}
    pending: list = []
    for t, cs in p.audio_plan(listen=True):
        if not cs:
            continue
        tracks[t.id] = track_chain(t)
        # (Phase 54: clips that overlap in a cross-fade go on separate "lanes" – one cut list each, mixed by mpv)
        lanes: list[list[dict]] = []
        for sp in sorted(p.audio_spans(t.id), key=lambda x: x["s"]):
            lane = next((ln for ln in lanes if ln[-1]["e"] <= sp["s"] + 1e-4), None)
            if lane is None:
                lanes.append([sp])
            else:
                lane.append(sp)
        for k, lane in enumerate(lanes):
            lines = ["# mpv EDL v0"]
            pos = 0.0
            vol = []
            for sp in lane:
                c = sp["clip"]
                if sp["s"] > pos + 1e-4:
                    lines += _segments(silence, 0, sp["s"] - pos, _PROXY_SECONDS)
                fx = c.sound_chain()
                args = (cache, p.media_of(c).path, sp["fsrc"], sp["fspan"], sp["rate"], sp["reverse"],
                        sp["keep_pitch"], fx)
                if c.retimed():                                # (Phase 55: made at its speed, once)
                    lines += _segments(audio_proxy(*args), 0, sp["e"] - sp["s"])
                elif fx:                                       # (Phase 57: its effects – made in the background;
                    made = audio_proxy(*args, make=False)       # meanwhile the clip plays without them)
                    if made:
                        lines += _segments(made, 0, sp["e"] - sp["s"])
                    else:
                        pending.append(args)
                        lines += _segments(p.media_of(c).path, sp["src"], sp["e"] - sp["s"])
                else:
                    lines += _segments(p.media_of(c).path, sp["src"], sp["e"] - sp["s"])
                vol += _clip_volume(c, sp["s"], sp["e"])
                for a, b, kind, curve in sp["fades"]:
                    vol.append(f"volume=volume='{_fade_expr(a, b, kind, curve)}':eval=frame:"
                               f"enable='between(t,{a:.4f},{b:.4f})'")
                pos = sp["e"]
            if total > pos + 1e-4:
                lines += _segments(silence, 0, total - pos, _PROXY_SECONDS)
            path = os.path.join(cache, f"timeline_audio_{t.id}{f'_{k}' if k else ''}.edl")
            _write(path, lines)
            audio.append((path, t.id, ",".join(vol)))
    import hashlib
    h = hashlib.sha1()
    for path in [main] + [a[0] for a in audio]:
        with open(path, "rb") as f:
            h.update(path.encode("utf-8", "replace") + b"\0" + f.read())
    return Preview(main, audio, total, picture, tracks, master_chain(p), pending, h.hexdigest())


def _fade_expr(a: float, b: float, kind: str, curve: str) -> str:
    """The gain of a fade as an FFmpeg expression of the timeline time t (the preview's volume filter)."""
    u = f"(t-{a:.4f})/{max(1e-4, b - a):.4f}"
    if kind == "out":
        u = f"(1-{u})"
    u = f"clip({u},0,1)"
    return f"sin(PI/2*{u})" if curve == "qsin" else u


def mix_filter(prev: Preview, ids: dict, width: int, height: int, fps: float) -> str:
    """mpv's lavfi-complex for the preview: the picture fitted into the project frame (as it will be exported),
    the audio tracks (their mpv track ids in `ids`, by cut-list path) each with its volumes, mixed."""
    v = (f"[vid1]scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:"
         f"(oh-ih)/2,setsar=1,format=yuv420p[vo]")
    if not prev.picture:
        v = ""
    parts = []
    by_track: dict[str, list[str]] = {}
    for i, (path, tid, vol) in enumerate(prev.audio):
        aid = ids.get(path)
        if aid is None:
            continue
        lab = f"a{i}"
        parts.append(f"[aid{aid}]aresample={SAMPLE_RATE},aformat=channel_layouts=stereo"
                     f"{',' + vol if vol else ''}[{lab}]")
        by_track.setdefault(tid, []).append(f"[{lab}]")
    if not by_track:
        return v
    # (Phase 57: each track's lanes mixed, then the track's effects / balance / fader, then the master)
    labels = []
    for k, (tid, labs) in enumerate(by_track.items()):
        chain = prev.tracks.get(tid, "")
        if len(labs) == 1 and not chain:
            labels.append(labs[0])
            continue
        mixed = labs[0] if len(labs) == 1 else f"{''.join(labs)}amix=inputs={len(labs)}:normalize=0:dropout_transition=0"
        if len(labs) == 1:
            parts.append(f"{mixed}{chain}[t{k}]")
        else:
            parts.append(f"{mixed}{',' + chain if chain else ''}[t{k}]")
        labels.append(f"[t{k}]")
    tail = f",{prev.master}" if prev.master else ""
    if len(labels) == 1:
        mix = f"{labels[0]}{prev.master or 'anull'}[ao]"
    else:
        mix = f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:dropout_transition=0{tail}[ao]"
    return ";".join(parts + [mix] + ([v] if v else []))


def _write(path: str, lines: list[str]) -> None:
    tmp = f"{path}.{threading.get_ident()}.part"          # (two preview builds at once never share a file)
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    into_place(tmp, path)


# ------------------------------------------------------------------ export
PRESETS = {
    "mp4_h264": ("MP4 – H.264 (plays everywhere)", ".mp4"),
    "mp4_h265": ("MP4 – H.265 / HEVC (half the size)", ".mp4"),
    "webm_vp9": ("WebM – VP9 (web)", ".webm"),
    "mov_prores": ("MOV – ProRes 422 (for further editing)", ".mov"),
    "mp3": ("MP3 – sound only", ".mp3"),
    "wav": ("WAV – sound only, lossless", ".wav"),
}
QUALITY = {"high": 18, "good": 21, "small": 26}


def _ff_version() -> int:
    exe = ffmpeg_exe()
    try:
        r = subprocess.run([exe, "-version"], capture_output=True, text=True, creationflags=NO_WINDOW, timeout=20)
        m = re.search(r"version n?(\d+)", r.stdout or "")
        return int(m.group(1)) if m else 6
    except Exception:  # noqa: BLE001
        return 6


def export_plan(p: Project, out: str, preset: str = "mp4_h264", quality: str = "good", size: tuple | None = None,
                fps: float | None = None, gpu: bool = False, zone: tuple | None = None,
                script_dir: str | None = None, piped: bool = False, loudness: dict | None = None,
                master_tail: str = "") -> tuple[list[str], float]:
    """The FFmpeg command that renders the timeline (or the zone) into `out`; returns (command, seconds).
    piped=True: the picture comes in on FFmpeg's input as raw frames from the compositor (layers, motion – Phase
    53), FFmpeg only encodes it and mixes the sound. loudness={"target": LUFS, "measured": loudnorm's values}: the
    mix brought to that loudness (Phase 57); master_tail: filters after the master (measuring)."""
    if preset not in PRESETS:
        raise ValueError(preset)
    a, b = (zone or (0.0, p.duration()))
    a, b = max(0.0, float(a)), float(b)
    total = b - a
    if total <= 0:
        raise EditError("The timeline is empty")
    p = _playable(p)
    w, h = size or (p.width, p.height)
    w, h = int(w) + int(w) % 2, int(h) + int(h) % 2
    fr = fps or p.fps
    sound_only = preset in ("mp3", "wav")
    inputs: list[str] = []
    graph: list[str] = []
    n_in = 0

    def add_input(args: list[str]) -> int:
        nonlocal n_in
        inputs.extend(args)
        n_in += 1
        return n_in - 1

    # ---- picture: the same plan as the preview, cut from the files and joined
    vlabels = []
    if piped and not sound_only:
        i = add_input(["-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{w}x{h}", "-framerate", f"{fr}", "-i", "pipe:0"])
        fmt = "yuv422p10le" if preset == "mov_prores" else "yuv420p"
        graph.append(f"[{i}:v]scale=in_range=pc:out_range=tv:out_color_matrix=bt709,format={fmt},setsar=1[vout]")
    elif not sound_only:
        for k, seg in enumerate(p.video_plan(a, b)):
            c, d = seg["clip"], seg["dur"]
            lab = f"v{k}"
            if c is None:
                graph.append(f"color=c=black:s={w}x{h}:r={fr}:d={d:.6f},format=yuv420p,setsar=1[{lab}]")
            else:
                m = p.media_of(c)
                off = c.inp + (seg["t"] - c.start)
                if m.generated:
                    graph.append(f"color=c=black:s={w}x{h}:r={fr}:d={d:.6f},format=yuv420p,setsar=1[{lab}]")
                    vlabels.append(f"[{lab}]")
                    continue
                if m.kind == "image":
                    i = add_input(["-loop", "1", "-framerate", f"{fr}", "-t", f"{d:.6f}", "-i", m.path])
                else:
                    i = add_input(["-ss", f"{off:.6f}", "-t", f"{d:.6f}", "-i", m.path])
                graph.append(f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:"
                             f"(oh-ih)/2:color=black,setsar=1,fps={fr},format=yuv420p,trim=duration={d:.6f},"
                             f"setpts=PTS-STARTPTS[{lab}]")
            vlabels.append(f"[{lab}]")
        graph.append(f"{''.join(vlabels)}concat=n={len(vlabels)}:v=1:a=0[vout]")

    # ---- sound: every clip delayed to its place with its own filters, each track mixed with its filters, then
    # the master (Phase 57)
    tlabels = []
    for t, cs in p.audio_plan():
        alabels = []
        for sp in p.audio_spans(t.id):
            c = sp["clip"]
            s, e = max(sp["s"], a), min(sp["e"], b)
            if e - s < 1e-4:
                continue
            m = p.media_of(c)
            i = add_input(["-ss", f"{sp['fsrc']:.6f}", "-t", f"{sp['fspan']:.6f}", "-i", m.path])
            tempo = _tempo(sp["rate"], sp["reverse"], sp["keep_pitch"]) if c.retimed() else ""
            own = c.sound_chain()
            lab = f"a{t.id}_{len(alabels)}"
            vol = ",".join(_clip_volume(c, sp["s"], sp["e"], t0=sp["s"]))
            # (Phase 54: the fades are applied to the whole clip first – times from its own start – and only then
            # is it cut to the zone, so a fade that began before the zone carries on correctly)
            fades = "".join(f"afade=t={kind}:st={max(0.0, fa - sp['s']):.6f}:d={max(1e-3, fb - max(fa, sp['s'])):.6f}"
                            f":curve={'qsin' if curve == 'qsin' else 'tri'}," for fa, fb, kind, curve in sp["fades"])
            graph.append(f"[{i}:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                         f"{tempo + ',' if tempo else ''}{own + ',' if own else ''}"
                         f"asetpts=PTS-STARTPTS,{vol + ',' if vol else ''}{fades}"
                         f"atrim=start={s - sp['s']:.6f}:duration={e - s:.6f},asetpts=PTS-STARTPTS,"
                         f"adelay={int(round((s - a) * 1000))}:all=1[{lab}]")
            alabels.append(f"[{lab}]")
        if not alabels:
            continue
        tch = track_chain(t)
        if len(alabels) == 1 and not tch:
            tlabels.append(alabels[0])
            continue
        mixed = (f"{''.join(alabels)}amix=inputs={len(alabels)}:normalize=0:dropout_transition=0"
                 if len(alabels) > 1 else f"{alabels[0]}anull")
        graph.append(f"{mixed}{',' + tch if tch else ''}[t{t.id}]")
        tlabels.append(f"[t{t.id}]")
    mch = master_chain(p)
    if loudness:
        mch = ",".join(x for x in (mch, vaudio.loudnorm_apply(float(loudness["target"]), loudness["measured"],
                                                               SAMPLE_RATE)) if x)
    if master_tail:
        mch = ",".join(x for x in (mch, master_tail) if x)
    if tlabels:
        mix = (f"{''.join(tlabels)}amix=inputs={len(tlabels)}:normalize=0:dropout_transition=0" if len(tlabels) > 1
               else f"{tlabels[0]}anull")
        # (Phase 137: the silence at the end has a length and times of its own. A plain "apad" took its times from the end
        # of the mix, which FFmpeg 8 now and then gives none – then the silence never ended and the export hung for good)
        graph.append(f"{mix},apad=whole_dur={total:.6f},asetpts=N/SR/TB,atrim=duration={total:.6f}"
                     f"{',' + mch if mch else ''}[aout]")
    else:
        graph.append(f"anullsrc=r={SAMPLE_RATE}:cl=stereo,atrim=duration={total:.6f}"
                     f"{',' + mch if mch else ''}[aout]")

    text = ";\n".join(graph)
    fd, script = tempfile.mkstemp(prefix="udp_edit_", suffix=".txt", dir=script_dir)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    flag = ["-/filter_complex", script] if _ff_version() >= 7 else ["-filter_complex_script", script]
    cmd = [ffmpeg_exe() or "ffmpeg", "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-nostats",
           *inputs, *flag]
    if not sound_only:
        cmd += ["-map", "[vout]"]
    cmd += ["-map", "[aout]"]
    crf = QUALITY.get(quality, 21)
    if preset == "mp4_h264":
        from .converter import _video_encoder
        cmd += _video_encoder("h264", gpu, crf) + ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                                                  "-movflags", "+faststart"]
    elif preset == "mp4_h265":
        from .converter import _video_encoder
        cmd += _video_encoder("hevc", gpu, crf) + ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                                                  "-movflags", "+faststart"]
    elif preset == "webm_vp9":
        cmd += ["-c:v", "libvpx-vp9", "-crf", str(crf + 10), "-b:v", "0", "-row-mt", "1", "-deadline", "good",
                "-cpu-used", "4", "-c:a", "libopus", "-b:a", "160k"]
    elif preset == "mov_prores":
        cmd += ["-c:v", "prores_ks", "-profile:v", "2", "-pix_fmt", "yuv422p10le", "-c:a", "pcm_s16le"]
    elif preset == "mp3":
        cmd += ["-c:a", "libmp3lame", "-q:a", "2"]
    else:
        cmd += ["-c:a", "pcm_s16le"]
    if not sound_only:
        cmd += ["-r", f"{fr}"]
        if piped:
            cmd += ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
    cmd += ["-t", f"{total:.6f}", out]
    return cmd, total


def measure_mix(p: Project, zone: tuple | None = None, stop: threading.Event | None = None, progress=None) -> dict:
    """The loudness of the timeline's mix (or the zone) – loudnorm's values (input_i LUFS, input_tp dBTP …)."""
    cmd, total = export_plan(p, os.devnull, preset="wav", zone=zone, master_tail=vaudio.loudnorm_measure())
    script = cmd[cmd.index("-/filter_complex") + 1] if "-/filter_complex" in cmd else \
        cmd[cmd.index("-filter_complex_script") + 1]
    cmd = [x for x in cmd[:-1] if x not in ("-progress", "pipe:1")] + ["-f", "null", "-"]
    try:
        return vaudio.run_measure(cmd, stop, progress=progress, total=total)
    finally:
        try:
            os.remove(script)
        except OSError:
            pass


def export(p: Project, out: str, progress=None, stop: threading.Event | None = None, **opts) -> str:
    """Render the timeline (opts: see export_plan; loudness: a LUFS target – the mix is measured first, Phase 57).
    A temporary file first; `out` appears only when finished. on_step(1 | 2): the loudness is being measured | the file is
    being written – each counts its progress from 0."""
    from .converter import JobCanceled, _run_ffmpeg
    target = opts.pop("loudness", None)
    on_step = opts.pop("on_step", None) or (lambda _n: None)
    if target is not None and not isinstance(target, dict):
        on_step(1)
        try:
            measured = measure_mix(_playable(p), opts.get("zone"), stop, progress)
        except InterruptedError:
            raise InterruptedError("Stopped") from None
        except vaudio.SoundError as e:
            raise EditError(f"The loudness couldn't be measured: {e}") from None
        if measured["input_i"] > -70:
            opts["loudness"] = {"target": float(target), "measured": measured}
    elif isinstance(target, dict):
        opts["loudness"] = target
    folder = os.path.dirname(os.path.abspath(out))
    os.makedirs(folder, exist_ok=True)
    base, ext = os.path.splitext(out)
    tmp = base + ".rendering" + ext
    zone = opts.get("zone")
    a, b = zone or (0.0, p.duration())
    piped = opts.get("preset", "mp4_h264") not in ("mp3", "wav") and p.needs_layering(a, b)
    if piped:
        from . import vcomp
        if not vcomp.available():
            raise EditError("This timeline has layered or moved pictures – the compositor needs the PyAV package "
                            "(run setup.bat again)")
    cmd, total = export_plan(p, tmp, piped=piped, **opts)
    script = cmd[cmd.index("-/filter_complex") + 1] if "-/filter_complex" in cmd else \
        cmd[cmd.index("-filter_complex_script") + 1]
    on_step(2)
    try:
        if piped:
            w, h = opts.get("size") or (p.width, p.height)
            w, h = int(w) + int(w) % 2, int(h) + int(h) % 2
            vcomp.render_to(cmd, _playable(p), max(0.0, float(a)), total, w, h, opts.get("fps") or p.fps,
                            stop or threading.Event(), progress or (lambda f: None))
        else:
            _run_ffmpeg(cmd, total, stop or threading.Event(), progress or (lambda f: None))
        into_place(tmp, out)
    except (JobCanceled, InterruptedError):
        raise InterruptedError("Stopped") from None
    finally:
        for f in (tmp, script):
            try:
                os.remove(f)
            except OSError:
                pass
    return out


# ------------------------------------------------------------------ OpenTimelineIO
def _rt(seconds: float, rate: float) -> dict:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": rate, "value": round(seconds * rate)}


def _range(start: float, dur: float, rate: float) -> dict:
    return {"OTIO_SCHEMA": "TimeRange.1", "duration": _rt(dur, rate), "start_time": _rt(start, rate)}


def to_otio(p: Project, name: str = "Timeline") -> dict:
    """The timeline as OpenTimelineIO (bottom track first, as OTIO stacks them) – files referenced by their plain
    path, as Kdenlive's own OTIO export does (Reference/kdenlive-master/src/otio)."""
    rate = p.fps
    tracks = []
    for t in list(reversed(p.tracks_of("video"))) + p.tracks_of("audio"):
        children = []
        pos = 0.0
        for c in p.on_track(t.id):
            if c.start > pos + 1e-6:
                children.append({"OTIO_SCHEMA": "Gap.1", "name": "", "metadata": {}, "effects": [], "markers": [],
                                 "enabled": True, "source_range": _range(0, c.start - pos, rate)})
            m = p.media_of(c)
            avail = _range(0, m.duration if not m.still else c.inp + c.dur, rate)
            sp = p.trans_span(c)
            if sp and sp[2] is not None and children and children[-1]["OTIO_SCHEMA"] == "Clip.2":
                half = (sp[1] - sp[0]) / 2                     # (Phase 54: a transition centred on the cut)
                children.append({"OTIO_SCHEMA": "Transition.1", "name": TRANSITIONS.get(c.trans.get("type"), ""),
                                 "metadata": {"udp": dict(c.trans)},
                                 "transition_type": "SMPTE_Dissolve" if c.trans.get("type") in
                                 ("dissolve", "crossfade") else "Custom_Transition",
                                 "in_offset": _rt(half, rate), "out_offset": _rt(half, rate)})
            if m.generated:
                ref = {"OTIO_SCHEMA": "GeneratorReference.1", "name": m.label, "metadata": {},
                       "available_range": avail, "available_image_bounds": None, "generator_kind": m.kind,
                       "parameters": copy.deepcopy(c.gen)}
            else:
                ref = {"OTIO_SCHEMA": "ExternalReference.1", "name": m.label, "metadata": {},
                       "available_range": avail, "available_image_bounds": None,
                       # a plain path (forward slashes), as Kdenlive writes and reads it (its importer takes the
                       # text as a file name – a file:// address would not be found)
                       "target_url": os.path.abspath(m.path).replace("\\", "/")}
            children.append({
                "OTIO_SCHEMA": "Clip.2", "name": m.label,
                "metadata": {"udp": {"gain_db": c.gain_db, "link": c.link, "fit": c.fit, "props": c.props,
                                     "keys": c.keys, "trans": c.trans, "gen": c.gen, "fade_in": c.fade_in,
                                     "fade_out": c.fade_out, "speed": c.speed, "reverse": c.reverse,
                                     "ramp": c.ramp, "grade": c.grade, "look_group": c.look_group, "pan": c.pan, "channels": c.channels,
                                     "afx": c.afx, "vol_keys": c.vol_keys, "flow": c.flow}},
                "effects": ([{"OTIO_SCHEMA": "LinearTimeWarp.1", "name": "", "effect_name": "LinearTimeWarp",
                              "metadata": {"udp": {"ramp": c.ramp}},
                              "time_scalar": c.rate() * (-1 if c.reverse else 1)}] if c.retimed() else []),
                "markers": [], "enabled": True, "source_range": _range(c.inp, c.dur, rate),
                "active_media_reference_key": "DEFAULT_MEDIA",
                "media_references": {"DEFAULT_MEDIA": ref}})
            pos = c.end
        meta = {"udp": {"volume_db": t.volume_db, "pan": t.pan, "fx": t.fx}} if t.kind == "audio" else {}
        tracks.append({"OTIO_SCHEMA": "Track.1", "name": t.name, "metadata": meta, "effects": [], "markers": [],
                       "enabled": not t.muted, "source_range": None,
                       "kind": "Video" if t.kind == "video" else "Audio", "children": children})
    return {"OTIO_SCHEMA": "Timeline.1", "name": name, "metadata": {"udp": {"width": p.width, "height": p.height,
                                                                            "master_db": p.master_db,
                                                                            "master_fx": p.master_fx,
                                                                            "grades": p.grades}},
            "global_start_time": None,
            "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "metadata": {}, "effects": [], "markers": [],
                       "enabled": True, "source_range": None, "children": tracks}}


def save_otio(p: Project, path: str) -> str:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(to_otio(p, os.path.splitext(os.path.basename(path))[0]), f, indent=2)
    return path


# ------------------------------------------------------------------ pictures for the screen
def thumbnail(path: str, at: float = 0.0, height: int = 72) -> bytes:
    """A small picture of a video at `at` seconds (or of a picture file) – PNG bytes."""
    exe = ffmpeg_exe()
    args = [exe, "-hide_banner", "-v", "error"]
    if at > 0:
        args += ["-ss", f"{at:.3f}"]
    args += ["-i", path, "-frames:v", "1", "-vf", f"scale=-2:{height}", "-f", "image2pipe", "-vcodec", "png", "-"]
    r = subprocess.run(args, capture_output=True, creationflags=NO_WINDOW, timeout=60)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("no picture")
    return r.stdout


PEAKS_PER_SECOND = 100


def peaks(path: str, cache: str | None = None):
    """The loudness outline of a file's sound (PEAKS_PER_SECOND values 0–1 a second) for the waveform – kept in
    the cache folder so it is read only once."""
    import hashlib

    import numpy as np
    st = os.stat(path)
    key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime}".encode()).hexdigest()[:16]
    if cache:
        f = os.path.join(cache, f"peaks_{key}.npy")
        if os.path.exists(f):
            try:
                return np.load(f)
            except Exception:  # noqa: BLE001
                pass
    exe = ffmpeg_exe()
    rate = 4000
    r = subprocess.run([exe, "-hide_banner", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(rate), "-f",
                        "s16le", "-"], capture_output=True, creationflags=NO_WINDOW, timeout=600)
    data = np.frombuffer(r.stdout, dtype=np.int16)
    step = rate // PEAKS_PER_SECOND
    n = len(data) // step
    if n == 0:
        out = np.zeros(1, np.float32)
    else:
        out = (np.abs(data[: n * step].reshape(n, step)).max(axis=1) / 32768.0).astype(np.float32)
    if cache:
        os.makedirs(cache, exist_ok=True)
        try:
            np.save(os.path.join(cache, f"peaks_{key}.npy"), out)
        except OSError:
            pass
    return out


def timecode(t: float, fps: float) -> str:
    """hh:mm:ss:ff"""
    f = int(max(0.0, t) * fps + 1e-6)                    # (the frame being shown: whole frames only)
    fr = int(round(fps)) or 30
    s, ff = divmod(f, fr)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{ff:02d}"
