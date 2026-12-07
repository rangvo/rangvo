"""Player logic that doesn't need a window (unit-tested):

* audio: 10-band equalizer with presets, pre-amp, stereo widening, room reverb, loudness normaliser
  -> an mpv/FFmpeg audio-filter string
* video: live adjustments, aspect ratio, crop, rotation, mirror and effects -> mpv properties + filter
* subtitles: file types, OpenSubtitles hash, OpenSubtitles.com search/download
* discs: DVD / Blu-ray / VCD / Audio CD detection, mpv URLs, Audio CD ripping (Windows)
* casting: a small HTTP server with byte ranges that a Chromecast can stream from, codec check
"""
from __future__ import annotations

import ctypes
import http.server
import json
import mimetypes
import os
import re
import secrets
import socket
import socketserver
import struct
import sys
import threading
import urllib.parse
import urllib.request
import wave
from dataclasses import dataclass, field
from . import __version__ as _V
_UA = f"Rangvo/{_V}"          # (106.1: the name the app gives servers – was the old name)

# ================================================================= audio
EQ_BANDS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)       # Hz, same as VLC
EQ_LABELS = ("31", "62", "125", "250", "500", "1K", "2K", "4K", "8K", "16K")
EQ_PRESETS: dict[str, tuple[float, ...]] = {
    "Flat":            (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "Bass boost":      (7, 6, 5, 3, 1, 0, 0, 0, 0, 0),
    "Treble boost":    (0, 0, 0, 0, 0, 1, 3, 5, 6, 7),
    "Bass & treble":   (6, 5, 3, 0, -2, -2, 0, 3, 5, 6),
    "Vocal / speech":  (-3, -2, -1, 1, 4, 5, 4, 2, 0, -2),
    "Rock":            (5, 4, 2, -1, -2, -1, 2, 4, 5, 5),
    "Pop":             (-1, 1, 3, 4, 3, 0, -1, -1, 0, 1),
    "Classical":       (0, 0, 0, 0, 0, 0, -2, -3, -3, -4),
    "Jazz":            (3, 2, 1, 2, -1, -1, 0, 1, 2, 3),
    "Dance / club":    (6, 5, 2, 0, 0, -1, -2, -2, 0, 0),
    "Reggae":          (0, 0, -1, -3, 0, 3, 3, 0, 0, 0),
    "Headphones":      (3, 5, 3, -1, -2, 0, 2, 4, 5, 6),
    "Large hall":      (6, 6, 3, 3, 0, -2, -2, -2, 0, 0),
    "Live":            (-3, 0, 2, 3, 3, 3, 2, 1, 1, 1),
    "Soft":            (3, 1, 0, -1, 0, 2, 4, 5, 6, 7),
    "Night (quiet bass)": (-6, -5, -3, -1, 0, 1, 1, 0, -1, -2),
}


@dataclass
class AudioFx:
    eq_on: bool = False
    gains: list = field(default_factory=lambda: [0.0] * 10)   # dB, -20..+20
    preamp: float = 0.0                                       # dB
    widen: float = 0.0                                        # 0..1 stereo widening ("spatializer")
    room: float = 0.0                                         # 0..1 room reverb
    normalize: bool = False                                   # even out loud/quiet parts


def audio_filter(fx: AudioFx) -> str:
    """mpv `af` value. Empty string = no filtering (bit-perfect)."""
    parts: list[str] = []
    if fx.eq_on:
        if fx.preamp:
            parts.append(f"volume={fx.preamp:g}dB")
        for f, g in zip(EQ_BANDS, fx.gains):
            if abs(g) >= 0.05:
                # octave-wide peaking filters centred on the VLC bands
                parts.append(f"equalizer=f={f}:t=o:w=1:g={max(-20.0, min(20.0, float(g))):g}")
    if fx.widen > 0:
        parts.append(f"extrastereo=m={1 + 1.5 * min(1.0, fx.widen):.2f}")
    if fx.room > 0:
        r = min(1.0, fx.room)
        parts.append(f"aecho=0.8:{0.5 + 0.3 * r:.2f}:{int(30 + 50 * r)}|{int(60 + 90 * r)}:"
                     f"{0.15 + 0.25 * r:.2f}|{0.08 + 0.17 * r:.2f}")
    if fx.normalize:
        parts.append("dynaudnorm=f=250:g=15")
    if fx.eq_on and any(g > 0 for g in fx.gains):
        parts.append("alimiter=limit=0.97")                   # boosts never clip
    return "lavfi=[" + ",".join(parts) + "]" if parts else ""


# ================================================================= video
ASPECTS = (("Auto", "-1"), ("16:9", "16:9"), ("4:3", "4:3"), ("21:9 / 2.35:1", "2.35:1"),
           ("16:10", "16:10"), ("5:4", "5:4"), ("1:1", "1:1"), ("9:16 (portrait)", "9:16"))
CROPS = (("None", ""), ("To 16:9", "16/9"), ("To 4:3", "4/3"), ("To 21:9", "2.35"), ("To 1:1", "1"),
         ("To 9:16", "9/16"))
EFFECTS = {
    # (card 109.2: boxblur, two passes ≈ a Gaussian of sigma 5–6. FFmpeg's gblur inside the shipped libmpv crashed the
    #  whole app on pictures 450 pixels wide – e.g. after Trim + the 4:3 crop of a 640 × 360 video; 448 and 640 were fine)
    "blur": "boxblur=luma_radius=6:luma_power=2",
    "sharpen": "unsharp=5:5:1.2",
    "grayscale": "hue=s=0",
    "sepia": "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131",
    "negative": "negate",
    "mirror": "hflip",
    "flip": "vflip",
    "motion": "tblend=all_mode=difference,eq=brightness=0.05:contrast=4",   # shows only what moves
    "edges": "edgedetect=mode=colormix",
    "vignette": "vignette",
    "denoise": "hqdn3d",
}
EFFECT_LABELS = {"blur": "Blur", "sharpen": "Sharpen", "grayscale": "Black && white", "sepia": "Sepia",
                 "negative": "Negative", "mirror": "Mirror", "flip": "Upside down",
                 "motion": "Motion detection", "edges": "Edge detection",
                 "vignette": "Vignette", "denoise": "Reduce noise"}


@dataclass
class VideoFx:
    brightness: int = 0        # -100..100 (mpv properties, applied in real time)
    contrast: int = 0
    saturation: int = 0
    hue: int = 0
    gamma: int = 0
    aspect: str = "-1"
    crop: str = ""             # target ratio expression, "" = none
    trim: int = 0              # % cut from every edge (removes black bars / logos)
    zoom_fill: bool = False    # fill the window, cutting edges (pan & scan)
    rotate: int = 0            # 0/90/180/270
    effects: set = field(default_factory=set)
    deinterlace: bool = False


def video_properties(fx: VideoFx) -> dict:
    return {"brightness": fx.brightness, "contrast": fx.contrast, "saturation": fx.saturation,
            "hue": fx.hue, "gamma": fx.gamma, "video-aspect-override": fx.aspect,
            "panscan": 1.0 if fx.zoom_fill else 0.0, "video-rotate": fx.rotate % 360,
            "deinterlace": "yes" if fx.deinterlace else "no"}


def video_filter(fx: VideoFx) -> str:
    """mpv `vf` value for the effects that aren't simple properties."""
    parts: list[str] = []
    if fx.trim:
        k = max(0, min(40, fx.trim)) / 100
        parts.append(f"crop=trunc(iw*{1 - 2 * k:.3f}/2)*2:trunc(ih*{1 - 2 * k:.3f}/2)*2")
    if fx.crop:
        r = fx.crop
        parts.append(f"crop=trunc(min(iw\\,ih*{r})/2)*2:trunc(min(ih\\,iw/({r}))/2)*2")
    for key in ("mirror", "flip", "blur", "sharpen", "denoise", "grayscale", "sepia", "negative",
                "edges", "motion", "vignette"):
        if key in fx.effects:
            parts.append(EFFECTS[key])
    return "lavfi=[" + ",".join(parts) + "]" if parts else ""


SPEEDS = (0.25, 0.5, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 3.0, 4.0)

# ============================================================= subtitles
SUB_EXTS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".smi", ".sami", ".sup", ".txt", ".lrc",
            ".mpl", ".pjs", ".rt", ".stl", ".ttml", ".dfxp", ".jss", ".usf"}
SUB_LANGS = (("English", "en"), ("Hindi", "hi"), ("Bengali", "bn"), ("Tamil", "ta"), ("Telugu", "te"),
             ("Malayalam", "ml"), ("Kannada", "kn"), ("Marathi", "mr"), ("Urdu", "ur"),
             ("Spanish", "es"), ("French", "fr"), ("German", "de"), ("Italian", "it"),
             ("Portuguese", "pt-PT"), ("Portuguese (Brazil)", "pt-BR"), ("Russian", "ru"),
             ("Arabic", "ar"), ("Chinese (simplified)", "zh-CN"), ("Japanese", "ja"), ("Korean", "ko"),
             ("Indonesian", "id"), ("Turkish", "tr"), ("Dutch", "nl"), ("Polish", "pl"))


def is_subtitle(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in SUB_EXTS


def opensubtitles_hash(path: str) -> str:
    """The 64-bit hash OpenSubtitles uses to match the exact video file (size + first/last 64 KB)."""
    block = 65536
    size = os.path.getsize(path)
    if size < block * 2:
        raise ValueError("file too small for a subtitle hash")
    h = size
    with open(path, "rb") as f:
        for offset in (0, size - block):
            f.seek(offset)
            buf = f.read(block)
            for (v,) in struct.iter_unpack("<Q", buf):
                h = (h + v) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def title_query(path: str) -> str:
    """'The.Movie.2019.1080p.BluRay.x264-GRP.mkv' -> 'The Movie 2019'."""
    name = os.path.splitext(os.path.basename(path))[0]
    name = re.sub(r"[._]+", " ", name)
    m = re.search(r"\b(S\d{1,2}E\d{1,3})\b", name, re.I)
    if m:
        return name[:m.end()].strip()
    m = re.search(r"\b(19|20)\d{2}\b", name)
    if m:
        return name[:m.end()].strip(" -([")
    name = re.split(r"\b(480p|720p|1080p|2160p|4k|bluray|web-?dl|webrip|hdrip|x264|x265|hevc|dvdrip)\b",
                    name, flags=re.I)[0]
    return name.strip(" -([")


class SubtitleError(Exception):
    pass


class OpenSubtitles:
    """Client for the OpenSubtitles.com REST API (the old .org XML-RPC API was shut down).
    Needs a free API key (opensubtitles.com -> Profile -> API consumers). Signing in with a free
    account raises the daily download limit."""
    BASE = "https://api.opensubtitles.com/api/v1"
    UA = f"Rangvo v{_V}"         # (OpenSubtitles asks for "AppName vX.Y")

    def __init__(self, api_key: str, username: str = "", password: str = "", base: str | None = None,
                 timeout: float = 20):
        if not api_key:
            raise SubtitleError("Add your free OpenSubtitles API key in Settings → Player first.")
        self.api_key, self.username, self.password = api_key, username, password
        self.base = (base or self.BASE).rstrip("/")
        self.timeout = timeout
        self.token = ""

    def _req(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(sorted((k, v) for k, v in params.items() if v not in ("", None)))
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Api-Key", self.api_key)
        req.add_header("User-Agent", self.UA)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read() or b"{}").get("message") or e.reason
            except Exception:  # noqa: BLE001
                msg = e.reason
            if e.code == 401:
                raise SubtitleError("OpenSubtitles rejected the API key or login.") from None
            if e.code == 406 or "quota" in str(msg).lower() or "allowed" in str(msg).lower():
                raise SubtitleError(f"OpenSubtitles download limit reached: {msg}. Sign in with a free "
                                    "account in Settings → Player for more downloads.") from None
            raise SubtitleError(f"OpenSubtitles: {msg} (HTTP {e.code})") from None
        except OSError as e:
            raise SubtitleError(f"Could not reach OpenSubtitles: {e}") from None

    def login(self) -> None:
        if self.token or not self.username:
            return
        r = self._req("POST", "/login", body={"username": self.username, "password": self.password})
        self.token = r.get("token", "")
        if r.get("base_url"):
            host = r["base_url"]
            self.base = (host if host.startswith("http") else "https://" + host).rstrip("/") + \
                ("" if host.rstrip("/").endswith("/api/v1") else "/api/v1")

    def search(self, video_path: str = "", query: str = "", languages: str = "en") -> list[dict]:
        params = {"languages": ",".join(sorted(languages.split(","))) if languages else ""}
        hash_ = ""
        if video_path and os.path.exists(video_path):
            try:
                hash_ = opensubtitles_hash(video_path)
                params["moviehash"] = hash_
            except (OSError, ValueError):
                pass
        params["query"] = (query or (title_query(video_path) if video_path else "")).lower()
        r = self._req("GET", "/subtitles", params=params)
        out = []
        for d in r.get("data", []):
            a = d.get("attributes", {})
            for f in a.get("files", [])[:1]:
                out.append({"file_id": f.get("file_id"), "name": f.get("file_name") or a.get("release", ""),
                            "language": a.get("language", ""), "downloads": a.get("download_count", 0),
                            "exact": bool(a.get("moviehash_match")), "release": a.get("release", ""),
                            "hearing_impaired": bool(a.get("hearing_impaired"))})
        out.sort(key=lambda x: (not x["exact"], -int(x["downloads"] or 0)))
        return out

    def download(self, file_id: int, dest_dir: str, video_path: str = "", language: str = "") -> str:
        self.login()
        r = self._req("POST", "/download", body={"file_id": int(file_id)})
        link = r.get("link")
        if not link:
            raise SubtitleError(r.get("message") or "OpenSubtitles didn't return a download link")
        from .utils import sanitize_filename
        # (a name from the internet: a file name only, never a path – Phase 26, G6)
        name = sanitize_filename(os.path.basename(str(r.get("file_name") or "").replace("\\", "/")),
                                 f"{int(file_id)}.srt")
        ext = os.path.splitext(name)[1] or ".srt"
        if video_path:          # same name as the video -> the player loads it automatically next time
            base = os.path.splitext(os.path.basename(video_path))[0]
            lang = re.sub(r"[^\w-]", "", language or str(r.get("language", "") or ""))
            name = f"{base}.{lang}{ext}" if lang else base + ext
        os.makedirs(dest_dir, exist_ok=True)
        target = os.path.join(dest_dir, name)
        stem, ext2 = os.path.splitext(target)
        n = 2
        while os.path.exists(target):                     # never overwrite a subtitle the user already has
            target = f"{stem}.{n}{ext2}"
            n += 1
        req = urllib.request.Request(link, headers={"User-Agent": self.UA})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp, open(target, "wb") as fh:
            fh.write(resp.read())
        return target


# ================================================================= discs
@dataclass
class Disc:
    kind: str          # dvd | bluray | vcd | audiocd | data
    root: str          # drive ("D:\\") or folder / ISO path
    label: str = ""

    @property
    def title(self) -> str:
        names = {"dvd": "DVD video", "bluray": "Blu-ray", "vcd": "Video CD", "audiocd": "Audio CD",
                 "data": "Data disc"}
        return f"{names.get(self.kind, self.kind)} ({self.root.rstrip(os.sep)}" + \
            (f" – {self.label})" if self.label else ")")


def classify_disc(root: str) -> str:
    """What kind of video disc a drive, folder or ISO is."""
    low = root.lower()
    if os.path.isfile(root):
        return "bluray" if "bluray" in low or "bdmv" in low else "dvd" if low.endswith((".iso", ".img")) else "data"
    def has(*parts):
        return os.path.exists(os.path.join(root, *parts))
    if has("VIDEO_TS") or has("video_ts") or os.path.basename(root.rstrip("\\/")).upper() == "VIDEO_TS":
        return "dvd"
    if has("BDMV") or has("bdmv") or os.path.basename(root.rstrip("\\/")).upper() == "BDMV":
        return "bluray"
    if has("MPEGAV") or has("MPEG2") or has("mpegav"):
        return "vcd"
    try:
        if any(n.lower().endswith(".cda") for n in os.listdir(root)):
            return "audiocd"
    except OSError:
        pass
    return "data"


def vcd_files(root: str) -> list[str]:
    out = []
    for sub in ("MPEGAV", "MPEG2", "mpegav", "mpeg2"):
        d = os.path.join(root, sub)
        if os.path.isdir(d):
            out += sorted(os.path.join(d, n) for n in os.listdir(d)
                          if n.lower().endswith((".dat", ".mpg", ".mpeg")))
    return out


def disc_source(disc: Disc) -> tuple[str, dict]:
    """(url, extra mpv options) to play a disc."""
    root = disc.root
    if disc.kind == "dvd":
        dev = root[:-len("VIDEO_TS")] if root.upper().rstrip("\\/").endswith("VIDEO_TS") else root
        return "dvd://", {"dvd-device": dev.rstrip("\\/") or dev}
    if disc.kind == "bluray":
        dev = root[:-len("BDMV")] if root.upper().rstrip("\\/").endswith("BDMV") else root
        return "bd://", {"bluray-device": dev.rstrip("\\/") or dev}
    if disc.kind == "vcd":
        files = vcd_files(root)
        return (files[0] if files else root), {}
    return root, {}


def dvd_main_title(root: str) -> list[str]:
    """VOB files of the longest title set on an (unencrypted) DVD: VTS_xx_1.VOB, VTS_xx_2.VOB…
    (VTS_xx_0.VOB is the menu)."""
    folder = root
    for cand in (os.path.join(root, "VIDEO_TS"), os.path.join(root, "video_ts")):
        if os.path.isdir(cand):
            folder = cand
            break
    sets: dict[str, list[str]] = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for n in names:
        m = re.match(r"(?i)^VTS_(\d\d)_(\d)\.VOB$", n)
        if m and m.group(2) != "0":
            sets.setdefault(m.group(1), []).append(os.path.join(folder, n))
    if not sets:
        return []
    best = max(sets.values(), key=lambda fs: sum(os.path.getsize(f) for f in fs))
    return sorted(best)


AUDIO_OUT = {"mp3": ["-c:a", "libmp3lame", "-q:a", "2"], "flac": ["-c:a", "flac"],
             "m4a": ["-c:a", "aac", "-b:a", "192k"], "wav": ["-c:a", "pcm_s16le"],
             "opus": ["-c:a", "libopus", "-b:a", "160k"]}


def extract_audio(inputs: list[str], out_path: str, fmt: str = "mp3", progress=None,
                  stop: threading.Event | None = None, duration: float = 0.0) -> str:
    """Rip the first audio track of a DVD title (VOBs joined) or any file to MP3/FLAC/M4A/WAV/Opus."""
    import subprocess
    from .tools import ffmpeg_exe
    ff = ffmpeg_exe()
    if not ff:
        raise RuntimeError("FFmpeg not found – run setup.bat again")
    src = inputs[0] if len(inputs) == 1 else "concat:" + "|".join(inputs)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    cmd = [ff, "-hide_banner", "-y", "-i", src, "-map", "0:a:0", "-vn", *AUDIO_OUT.get(fmt, AUDIO_OUT["mp3"]),
           out_path]
    flags = 0x08000000 if sys.platform == "win32" else 0
    proc = subprocess.Popen(cmd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True,
                            encoding="utf-8", errors="replace", creationflags=flags)
    tail = []
    for line in proc.stderr:
        tail = (tail + [line])[-15:]
        if stop and stop.is_set():
            proc.kill()
            raise InterruptedError("stopped")
        if not duration:
            m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", line)
            if m:
                duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        m = re.search(r"time=(\d+):(\d+):([\d.]+)", line)
        if m and duration and progress:
            t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            progress(min(1.0, t / duration))
    if proc.wait() != 0:
        raise RuntimeError("FFmpeg failed: " + "".join(tail[-3:]).strip())
    return out_path


def list_optical_drives() -> list[str]:
    if sys.platform != "win32":
        return []
    out = []
    k32 = ctypes.windll.kernel32
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if mask & (1 << i):
            root = f"{chr(65 + i)}:\\"
            if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 5:        # DRIVE_CDROM
                out.append(root)
    return out


def detect_discs() -> list[Disc]:
    discs = []
    for root in list_optical_drives():
        if not os.path.exists(root):
            continue                                   # empty drive
        kind = classify_disc(root)
        if kind == "data" and read_toc(root[0]):
            kind = "audiocd"
        label = ""
        try:
            buf = ctypes.create_unicode_buffer(261)
            ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), buf, 261,
                                                        None, None, None, None, 0)
            label = buf.value
        except Exception:  # noqa: BLE001
            pass
        discs.append(Disc(kind, root, label))
    return discs


# ----------------------------------------------------------- Audio CD (Windows)
FRAMES_PER_SEC = 75
RAW_SECTOR = 2352


@dataclass
class CdTrack:
    number: int
    start: int          # LBA sector
    length: int         # sectors
    audio: bool = True

    @property
    def seconds(self) -> float:
        return self.length / FRAMES_PER_SEC


def parse_toc(data: bytes) -> list[CdTrack]:
    """Parse a Windows CDROM_TOC structure (IOCTL_CDROM_READ_TOC)."""
    if len(data) < 4:
        return []
    first, last = data[2], data[3]
    entries = []
    for i in range(last - first + 2):                        # + lead-out
        off = 4 + i * 8
        if off + 8 > len(data):
            break
        _res, ctrl_adr, num, _r1, a0, m, s, f = data[off:off + 8]
        control = ctrl_adr & 0x0F
        lba = (m * 60 + s) * FRAMES_PER_SEC + f - 150
        entries.append((num, lba, control))
    tracks = []
    for (num, lba, control), (_n2, nxt, _c) in zip(entries, entries[1:]):
        if num == 0xAA:
            break
        tracks.append(CdTrack(num, lba, max(0, nxt - lba), audio=not (control & 0x4)))
    return tracks


def _k32():
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                    ctypes.c_void_p]
    k32.DeviceIoControl.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _open_cd(letter: str):
    h = _k32().CreateFileW(f"\\\\.\\{letter}:", 0x80000000, 0x1 | 0x2, None, 3, 0, None)
    if not h or h == ctypes.c_void_p(-1).value:
        raise OSError(f"Can't open drive {letter}:")
    return h


def read_toc(letter: str) -> list[CdTrack]:
    if sys.platform != "win32":
        return []
    try:
        h = _open_cd(letter)
    except OSError:
        return []
    k32 = _k32()
    try:
        from ctypes import wintypes
        buf = ctypes.create_string_buffer(804)
        got = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(h, 0x00024000, None, 0, buf, 804, ctypes.byref(got), None)   # READ_TOC
        return [t for t in parse_toc(buf.raw[:got.value]) if t.audio] if ok else []
    finally:
        k32.CloseHandle(h)


def rip_track(letter: str, track: CdTrack, out_path: str, progress=None, stop: threading.Event | None = None) -> str:
    """Read an audio track digitally (IOCTL_CDROM_RAW_READ) into a 44.1 kHz stereo WAV."""
    if sys.platform != "win32":
        raise OSError("Audio CDs can be read on Windows only")

    class RawReadInfo(ctypes.Structure):
        _fields_ = [("DiskOffset", ctypes.c_longlong), ("SectorCount", ctypes.c_ulong),
                    ("TrackMode", ctypes.c_int)]
    from ctypes import wintypes
    h = _open_cd(letter)
    k32 = _k32()
    chunk = 20
    buf = ctypes.create_string_buffer(RAW_SECTOR * chunk)
    got = wintypes.DWORD(0)
    try:
        with wave.open(out_path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(44100)
            done = 0
            while done < track.length:
                if stop and stop.is_set():
                    raise InterruptedError("stopped")
                n = min(chunk, track.length - done)
                info = RawReadInfo((track.start + done) * 2048, n, 2)          # CDDA
                ok = k32.DeviceIoControl(h, 0x0002403E, ctypes.byref(info), ctypes.sizeof(info),
                                         buf, RAW_SECTOR * n, ctypes.byref(got), None)
                if not ok:
                    data = b"\0" * (RAW_SECTOR * n)                          # unreadable (scratch)
                else:
                    data = buf.raw[:got.value]
                w.writeframes(data)
                done += n
                if progress:
                    progress(done, track.length)
    finally:
        k32.CloseHandle(h)
    return out_path


# ================================================================ casting
CAST_VIDEO = {"h264", "vp8", "vp9", "hevc", "av1"}
CAST_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac", "pcm_s16le", "pcm_s24le"}
CAST_CONTAINERS = {".mp4", ".m4v", ".m4a", ".webm", ".mkv", ".mp3", ".ogg", ".oga", ".opus", ".flac",
                   ".wav", ".aac"}


def cast_compatibility(path: str, video_codec: str, audio_codec: str) -> tuple[bool, str]:
    """Can a Chromecast play this file directly? (HEVC/AV1 need a Chromecast with Google TV / Ultra.)"""
    ext = os.path.splitext(path)[1].lower()
    problems = []
    if ext not in CAST_CONTAINERS:
        problems.append(f"the {ext or 'file'} container")
    if video_codec and video_codec not in CAST_VIDEO:
        problems.append(f"{video_codec} video")
    if audio_codec and audio_codec not in CAST_AUDIO:
        problems.append(f"{audio_codec} audio")
    if problems:
        return False, "Chromecast can't play " + " and ".join(problems) + \
            ". Convert it for the TV first (MP4 · H.264 · AAC)."
    note = " (needs a Chromecast with Google TV or Ultra)" if video_codec in ("hevc", "av1") else ""
    return True, "Plays directly" + note


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def host_header_ok(handler) -> bool:
    """Phase 26 – against DNS rebinding: a request must name this PC by an IP address or its own name. A web page
    whose own name was switched to point at this PC ("rebinding") still sends that web site's name and is refused."""
    import ipaddress
    host = (handler.headers.get("Host") or "").strip()
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    else:
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    host = host.lower().rstrip(".")
    if not host:
        return True                                   # (HTTP/1.0 TVs that send no Host at all)
    me = socket.gethostname().lower()
    if host in ("localhost", me, me + ".local", me + ".lan", me + ".home"):
        return True
    try:
        ipaddress.ip_address(host.split("%")[0])
        return True
    except ValueError:
        return False


class _MediaHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "CastServer._Srv"
    cors = True               # Chromecast fetches subtitles with CORS; the DLNA server switches this off (Phase 26)

    def log_message(self, *a):  # noqa: D401
        pass

    def _allowed(self) -> bool:
        """Only devices on the home network, and only requests that name this PC (Phase 26)."""
        from .dlna import is_home_address
        if is_home_address(self.client_address[0]) and host_header_ok(self):
            return True
        self.send_error(403)
        return False

    def _file(self):
        parts = urllib.parse.unquote(self.path).split("/")
        if len(parts) < 3 or parts[1] not in self.server.files:
            return None
        return self.server.files[parts[1]]

    def do_HEAD(self):
        self.do_GET(head=True)

    def do_GET(self, head: bool = False):  # noqa: N802
        if not self._allowed():
            return
        path = self._file()
        if not path or not os.path.exists(path):
            self.send_error(404)
            return
        size = os.path.getsize(path)
        start, end = 0, size - 1
        rng = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        status = 200
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if path.lower().endswith(".vtt"):
            ctype = "text/vtt"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        if self.cors:
            self.send_header("Access-Control-Allow-Origin", "*")    # Chromecast loads subtitles via CORS
        self.send_header("transferMode.dlna.org", "Streaming")       # DLNA TVs (Samsung, LG…) want these two
        self.send_header("contentFeatures.dlna.org",
                         "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if head:
            return
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (ConnectionError, OSError):
                pass


class CastServer:
    """Serves the files being cast to the TV on the home network. Each file gets an unguessable
    token, so only the Chromecast that was given the link can fetch it."""

    class _Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        allow_reuse_address = True
        files: dict

    def __init__(self, host: str = "0.0.0.0", port: int = 0):
        self.srv = self._Srv((host, port), _MediaHandler)
        self.srv.files = {}
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True, name="cast-http")
        self.thread.start()

    @property
    def port(self) -> int:
        return self.srv.server_address[1]

    def share(self, path: str, host: str | None = None) -> str:
        token = secrets.token_urlsafe(16)
        self.srv.files[token] = path
        name = urllib.parse.quote(os.path.basename(path))
        return f"http://{host or lan_ip()}:{self.port}/{token}/{name}"

    def stop(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


class CastSession:
    """Casting to a TV: Chromecast / Google TV through pychromecast, and DLNA smart TVs through udp/dlna.py
    (Phase 24). Discovery finds both; the controls go to whichever kind was picked."""

    def __init__(self):
        self.cast = None
        self.browser = None

    @staticmethod
    def chromecast_available() -> bool:
        try:
            import pychromecast  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def available() -> bool:
        return True                                    # (DLNA needs nothing extra)

    @staticmethod
    def is_dlna(device) -> bool:
        from .dlna import Renderer
        return isinstance(device, Renderer)

    def discover(self, timeout: float = 6) -> list:
        from . import dlna
        self.stop_discovery()
        found = {"dlna": []}
        t = threading.Thread(target=lambda: found.__setitem__("dlna", dlna.discover(min(4.0, timeout))), daemon=True)
        t.start()
        casts = []
        if self.chromecast_available():
            import pychromecast
            casts, self.browser = pychromecast.get_chromecasts(timeout=timeout)
        t.join(timeout + 6)
        return list(casts) + list(found["dlna"])

    def stop_discovery(self) -> None:
        b, self.browser = self.browser, None
        if b:
            try:
                b.stop_discovery()
            except Exception:  # noqa: BLE001
                pass

    def connect(self, cast) -> None:
        if self.is_dlna(cast):
            cast.connect()
        else:
            cast.wait(timeout=10)
        self.cast = cast

    def play(self, url: str, content_type: str, title: str, subtitles: str | None = None) -> None:
        if self.is_dlna(self.cast):
            self.cast.play(url, content_type, title)         # (DLNA: subtitles stay off)
            return
        mc = self.cast.media_controller
        kw = {"title": title}
        if subtitles:
            kw.update(subtitles=subtitles, subtitles_lang="en", subtitles_mime="text/vtt")
        mc.play_media(url, content_type, **kw)
        mc.block_until_active(timeout=15)
        if subtitles:
            try:
                mc.enable_subtitle(1)
            except Exception:  # noqa: BLE001
                pass

    # every control reads self.cast once: stop() may clear it from another thread
    def toggle(self) -> None:
        c = self.cast
        if c and self.is_dlna(c):
            c.toggle()
        elif c:
            mc = c.media_controller
            (mc.pause if mc.status.player_is_playing else mc.play)()

    def seek(self, secs: float) -> None:
        c = self.cast
        if c and self.is_dlna(c):
            c.seek(secs)
        elif c:
            c.media_controller.seek(max(0.0, secs))

    def position(self) -> tuple[float, float]:
        c = self.cast
        if not c:
            return 0.0, 0.0
        if self.is_dlna(c):
            return c.position()
        st = c.media_controller.status
        return float(st.adjusted_current_time or st.current_time or 0), float(st.duration or 0)

    def volume(self, v: float) -> None:
        c = self.cast
        if c and self.is_dlna(c):
            c.volume(v)
        elif c:
            c.set_volume(max(0.0, min(1.0, v)))

    def stop(self) -> None:
        c, self.cast = self.cast, None
        try:
            if c and self.is_dlna(c):
                c.stop()
            elif c:
                c.media_controller.stop()
                c.disconnect()
        finally:
            self.stop_discovery()
