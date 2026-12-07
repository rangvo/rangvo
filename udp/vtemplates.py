"""Project templates and saved presets for the video editor (Phase 59). No widgets here.

* Templates – a new project already set up: its size and frame rate, named tracks, the mixer (track effects, the
  master's limiter), and sometimes a few clips (an intro title, a subtitles track). Built-in ones, and your own: any
  project saved as a template (with or without its clips) in the editor's data folder.
* Presets – your own sound chains, colour grades, title styles and motion, saved under a name and offered again
  wherever they fit; kept in one file (presets.json) that can be exported and imported (another PC, a friend).
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading

from . import vaudio
from . import vedit as ve
from . import vgrade
from . import vtitles

BASE = ""                                  # the editor's data folder (set by the screen); else the temp folder
KINDS = {"sound": "Sound chains", "colour": "Colour looks", "title": "Title styles", "motion": "Motion"}
MAX_NAME = 60
_lock = threading.Lock()


def _base() -> str:
    return BASE or os.path.join(tempfile.gettempdir(), "udp_video_editor")


def templates_dir() -> str:
    return os.path.join(_base(), "templates")


def presets_file() -> str:
    return os.path.join(_base(), "presets.json")


def _safe(name: str) -> str:
    name = re.sub(r"[\x00-\x1f]", "", (name or "").strip())[:MAX_NAME]
    return name


def _file_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", _safe(name)).strip(" .") or "Template"


# ------------------------------------------------------------------ built-in templates
def _tracks(p: ve.Project, video: list[str], audio: list[str]) -> None:
    """Tracks named top video first (V…), then audio."""
    p.tracks = [ve.Track(ve._id(), "video", n) for n in video] + [ve.Track(ve._id(), "audio", n) for n in audio]


def _yt(p):
    p.width, p.height, p.fps = 1920, 1080, 30.0
    _tracks(p, ["Titles", "V1"], ["Voice", "Music", "Effects"])
    voice, music = p.tracks_of("audio")[:2]
    voice.fx = vaudio.preset("podcast")
    music.fx = vaudio.preset("under")
    music.volume_db = -8.0
    p.master_fx = vaudio.preset("master")


def _intro(p):
    _yt(p)
    p.add_generated("title", {"text": "My video", "size": 0.12, "shadow": True, "in": "pop", "out": "fade"},
                    p.tracks_of("video")[0].id, 0.0, 4.0)
    p.add_generated("color", {"color": "#101418"}, p.tracks_of("video")[1].id, 0.0, 4.0)


def _shorts(p):
    p.width, p.height, p.fps = 1080, 1920, 30.0
    _tracks(p, ["Subtitles", "Titles", "V1"], ["Voice", "Music"])
    p.tracks[0].role = "subtitles"
    voice, music = p.tracks_of("audio")
    voice.fx = vaudio.preset("podcast")
    music.fx = vaudio.preset("under")
    music.volume_db = -10.0
    p.master_fx = vaudio.preset("master")


def _podcast(p):
    p.width, p.height, p.fps = 1920, 1080, 30.0
    _tracks(p, ["Lower thirds", "Camera 2", "Camera 1"], ["Host", "Guest", "Music"])
    host, guest, music = p.tracks_of("audio")
    host.fx = vaudio.preset("podcast")
    guest.fx = vaudio.preset("podcast")
    host.pan, guest.pan = -0.15, 0.15
    music.fx = vaudio.preset("under")
    music.volume_db = -12.0
    p.master_fx = [vaudio.default("leveler") | {"strength": 3}] + vaudio.preset("master")


def _square(p):
    p.width, p.height, p.fps = 1080, 1080, 30.0
    _tracks(p, ["Titles", "V1"], ["A1", "Music"])
    p.master_fx = vaudio.preset("master")


def _cinema(p):
    p.width, p.height, p.fps = 3840, 2160, 25.0
    _tracks(p, ["V3", "V2", "V1"], ["Dialogue", "Music", "Effects", "Ambience"])
    p.master_fx = vaudio.preset("master")


def _slides(p):
    p.width, p.height, p.fps = 1920, 1080, 25.0
    _tracks(p, ["Titles", "Photos"], ["Music"])
    p.tracks_of("audio")[0].fx = []
    p.master_fx = vaudio.preset("master")
    p.add_generated("title", {"text": "Our photos", "size": 0.11, "in": "fade", "out": "fade"},
                    p.tracks_of("video")[0].id, 0.0, 4.0)


BUILTIN = {
    "youtube": ("YouTube video – 1920 × 1080, 30 fps", "Voice, music and effects tracks; the voice chain on the voice, "
                "the music made room for the voice, a limiter on the master", _yt),
    "intro": ("YouTube video with an intro title", "As the YouTube video, with a 4-second title on a dark background "
              "at the start", _intro),
    "shorts": ("Reels / Shorts / TikTok – 1080 × 1920", "Tall frame, a Subtitles track ready for Text & captions → captions "
               "from speech, voice and music tracks", _shorts),
    "podcast": ("Video podcast – two cameras, two voices", "Camera and lower-third tracks; host and guest voice chains "
                "a little left and right; music; the master evened out and limited", _podcast),
    "square": ("Square – 1080 × 1080 (Instagram feed)", "Square frame, titles track, music track", _square),
    "cinema": ("Film – 4K, 25 fps", "3840 × 2160 at 25 fps, three video tracks, dialogue / music / effects / ambience",
               _cinema),
    "slides": ("Photo slideshow with music", "Photos, a title at the start and a music track", _slides),
}


def builtin(key: str) -> ve.Project:
    p = ve.Project.new()
    BUILTIN[key][2](p)
    p.profile_set = True
    return p


# ------------------------------------------------------------------ your templates
def list_templates() -> list[tuple[str, str]]:
    """Your templates: [(name, file)] by name."""
    d = templates_dir()
    out = []
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.lower().endswith(".udpvideo"):
            out.append((os.path.splitext(f)[0], os.path.join(d, f)))
    return out


def save_template(p: ve.Project, name: str, keep_clips: bool = True) -> str:
    """The project's set-up (and its clips, if asked) as a template under this name (an existing one is replaced)."""
    name = _safe(name)
    if not name:
        raise ValueError("Give the template a name")
    q = p.copy()
    q.zone = None
    if not keep_clips:
        q.clips = []
        q.media = {}
    os.makedirs(templates_dir(), exist_ok=True)
    return ve.save(q, os.path.join(templates_dir(), _file_name(name) + ".udpvideo"))


def load_template(path: str) -> ve.Project:
    """A new project from a template file (not tied to it: saving asks for a new name)."""
    p = ve.load(path)
    p.path = ""
    p.profile_set = True
    return p


def delete_template(path: str) -> None:
    if os.path.dirname(os.path.abspath(path)) == os.path.abspath(templates_dir()) and os.path.isfile(path):
        os.remove(path)


# ------------------------------------------------------------------ presets
def _clean_grade(g) -> dict:
    if not isinstance(g, dict):
        return {}
    out = {}
    for k, v in g.items():
        if k not in vgrade.DEFAULTS:
            continue
        if k in vgrade.RANGES:
            try:
                lo, hi = vgrade.RANGES[k]
                out[k] = max(lo, min(hi, float(v)))
            except (TypeError, ValueError):
                continue
        elif k in ("lift", "gamma", "gain"):
            try:
                out[k] = [max(-1.0, min(1.0, float(x))) for x in list(v)[:4]]
            except (TypeError, ValueError):
                continue
        elif k == "curves" and isinstance(v, dict):
            cur = {}
            for ch, pts in v.items():
                if ch in ("m", "r", "g", "b") and isinstance(pts, list):
                    try:
                        cur[ch] = [[max(0.0, min(1.0, float(a))), max(0.0, min(1.0, float(b)))] for a, b in pts[:16]]
                    except (TypeError, ValueError):
                        pass
            out[k] = cur
        elif k == "look":
            out[k] = v if v in vgrade.LOOKS else ""
        elif k == "lut":
            out[k] = str(v) if isinstance(v, str) else ""
    return out


def _clean_title(kind: str, g) -> dict:
    if not isinstance(g, dict) or kind not in vtitles.DEFAULTS:
        return {}
    known = vtitles.DEFAULTS[kind]
    out = {}
    for k, v in g.items():
        if k in known and k not in ("text", "text2") and isinstance(v, (str, int, float, bool)):
            out[k] = v
    return out


def _clean_motion(m) -> dict:
    if not isinstance(m, dict):
        return {}
    out = {"fit": m.get("fit") if m.get("fit") in ve.FITS else "fit"}
    out["props"] = {n: ve._clamp(n, v) for n, v in (m.get("props") or {}).items()
                    if n in ve.PROPS and isinstance(v, (int, float))}
    keys = {}
    for n, ks in (m.get("keys") or {}).items():
        if n in ve.PROPS and isinstance(ks, list):
            try:
                keys[n] = [[float(k[0]), ve._clamp(n, k[1]), k[2] if len(k) > 2 and k[2] in ve.EASES else "linear"]
                           for k in ks[:200]]
            except (TypeError, ValueError, IndexError):
                pass
    out["keys"] = keys
    out["inp"] = 0.0
    return out


def clean_preset(kind: str, value):
    if kind == "sound":
        return vaudio.clean_fx(value)
    if kind == "colour":
        return _clean_grade(value)
    if kind == "title":
        if not isinstance(value, dict):
            return {}
        k = value.get("kind") if value.get("kind") in vtitles.DEFAULTS else "title"
        return {"kind": k, "look": _clean_title(k, value.get("look"))}
    if kind == "motion":
        return _clean_motion(value)
    raise ValueError(kind)


def load_presets() -> dict:
    """{kind: {name: value}} – cleaned (a damaged file gives what can be read)."""
    out = {k: {} for k in KINDS}
    try:
        with open(presets_file(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return out
    for kind in KINDS:
        for name, v in ((d.get(kind) or {}) if isinstance(d, dict) else {}).items():
            name = _safe(str(name))
            if name:
                try:
                    out[kind][name] = clean_preset(kind, v)
                except Exception:  # noqa: BLE001
                    pass
    return out


def _write(d: dict) -> None:
    os.makedirs(_base(), exist_ok=True)
    tmp = presets_file() + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"format": "udp-editor-presets", "version": 1, **d}, f, indent=1)
    os.replace(tmp, presets_file())


def save_preset(kind: str, name: str, value) -> str:
    name = _safe(name)
    if not name:
        raise ValueError("Give the preset a name")
    with _lock:
        d = load_presets()
        d[kind][name] = clean_preset(kind, copy.deepcopy(value))
        _write(d)
    return name


def delete_preset(kind: str, name: str) -> None:
    with _lock:
        d = load_presets()
        d[kind].pop(name, None)
        _write(d)


def export_presets(path: str) -> int:
    d = load_presets()
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"format": "udp-editor-presets", "version": 1, **d}, f, indent=1)
    return sum(len(v) for v in d.values())


def import_presets(path: str) -> int:
    """Add another file's presets to yours (a name already there is replaced); how many were added."""
    try:
        with open(path, encoding="utf-8") as f:
            new = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError(f"Not a presets file: {e}") from None
    if not isinstance(new, dict) or new.get("format") != "udp-editor-presets":
        raise ValueError("Not a presets file of this app")
    n = 0
    with _lock:
        d = load_presets()
        for kind in KINDS:
            for name, v in (new.get(kind) or {}).items():
                name = _safe(str(name))
                if name:
                    try:
                        d[kind][name] = clean_preset(kind, v)
                        n += 1
                    except Exception:  # noqa: BLE001
                        pass
        _write(d)
    return n
