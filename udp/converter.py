"""Media converter (the UniConverter part), built on FFmpeg.

Operations: convert (format/device presets), compress (quality level or exact target size,
2-pass), trim (instant stream-copy or frame-accurate), merge, extract audio, resize, GIF,
mute, image format conversion. GPU encoders (NVIDIA NVENC, Intel QSV, AMD AMF) are
detected automatically and used for H.264/H.265 when enabled.
Jobs run one at a time in a background queue (FFmpeg already uses every CPU core).
"""
from __future__ import annotations

import functools
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Callable

from .config import Settings
from .system import NO_WINDOW
from .tools import ffmpeg_exe
from .utils import unique_path

log = logging.getLogger(__name__)

# ------------------------------------------------------------------ presets
# key: (label, extension, kind) kind: video | audio | image | gif | remux
PRESETS: dict[str, tuple[str, str, str]] = {
    "mp4_h264": ("MP4 – H.264/AAC (plays everywhere)", ".mp4", "video"),
    "mp4_h265": ("MP4 – H.265/HEVC (half the size, keeps 10-bit/HDR)", ".mp4", "video"),
    "mp4_av1": ("MP4 – AV1 (smallest, newest devices, keeps 10-bit)", ".mp4", "video"),
    "mp4_copy": ("MP4 – remux, no re-encode (instant)", ".mp4", "remux"),
    "mkv_copy": ("MKV – remux, no re-encode (instant)", ".mkv", "remux"),
    "webm": ("WebM – VP9/Opus (web)", ".webm", "video"),
    "mov": ("MOV – H.264/AAC (Apple/editing)", ".mov", "video"),
    "avi": ("AVI – MPEG-4/MP3 (old players)", ".avi", "video"),
    "whatsapp": ("WhatsApp / Telegram – 720p small", ".mp4", "video"),
    "mobile_1080": ("Phone / Tablet – 1080p", ".mp4", "video"),
    "youtube_1080": ("YouTube upload – 1080p high quality", ".mp4", "video"),
    "mp3": ("MP3 audio (320 kbps)", ".mp3", "audio"),
    "m4a": ("M4A / AAC audio (256 kbps)", ".m4a", "audio"),
    "wav": ("WAV audio (lossless, big)", ".wav", "audio"),
    "flac": ("FLAC audio (lossless)", ".flac", "audio"),
    "opus": ("Opus audio (small, great quality)", ".opus", "audio"),
    "gif": ("Animated GIF (480px, 12 fps)", ".gif", "gif"),
    "jpg": ("Image – JPG", ".jpg", "image"),
    "png": ("Image – PNG", ".png", "image"),
    "webp": ("Image – WebP", ".webp", "image"),
}

OPERATIONS = {
    "convert": "Convert format",
    "compress": "Compress",
    "trim": "Trim / cut",
    "merge": "Merge files",
    "extract_audio": "Extract audio",
    "edit": "Edit (crop, rotate, speed, watermark, filters)",
    "resize": "Resize",
    "gif": "Make GIF",
    "mute": "Remove audio",
    "subtitles": "Burn in subtitles",          # Phase 66 (udp/vsubs.py)
}

# jobs made by the after-download rules (Phase 24) that don't use FFmpeg
AUTO_OPERATIONS = {"image": "Convert picture", "pdf_word": "PDF → Word"}

QUALITY_CRF = {"high": 20, "medium": 24, "small": 28, "tiny": 32}


# -------------------------------------------------------------------- probe
@dataclass
class MediaProbe:
    duration: float = 0.0
    has_video: bool = False
    has_audio: bool = False
    width: int = 0
    height: int = 0
    vcodec: str = ""
    acodec: str = ""
    is_image: bool = False
    pix_fmt: str = ""

    @property
    def ten_bit(self) -> bool:
        return "10" in self.pix_fmt or "12" in self.pix_fmt


def _ff() -> str:
    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError("FFmpeg not found – run setup.bat again")
    return exe


def probe_media(path: str) -> MediaProbe:
    r = subprocess.run([_ff(), "-hide_banner", "-i", path], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    err = r.stderr
    p = MediaProbe()
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    if m:
        p.duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for line in err.splitlines():
        if "Stream #" not in line:
            continue
        if "Video:" in line and "attached pic" not in line:
            p.has_video = True
            p.vcodec = line.split("Video:")[1].strip().split()[0].strip(",")
            pm = re.search(r"Video: [^,]+?(?:\([^)]*\))?, (\w+)", line)
            if pm:
                p.pix_fmt = pm.group(1)
            sm = re.search(r", (\d{2,5})x(\d{2,5})", line)
            if sm:
                p.width, p.height = int(sm.group(1)), int(sm.group(2))
            if p.vcodec in ("mjpeg", "png", "webp", "bmp", "tiff", "gif") and p.duration <= 0.05:
                p.is_image = True
        elif "Audio:" in line:
            p.has_audio = True
            p.acodec = line.split("Audio:")[1].strip().split()[0].strip(",")
    if not p.has_video and not p.has_audio and "Invalid data" in err:
        raise ValueError("Not a media file FFmpeg can read")
    return p


# ---------------------------------------------------------------------- GPU
_GPU_CANDIDATES = ["h264_nvenc", "hevc_nvenc", "av1_nvenc", "h264_qsv", "hevc_qsv", "av1_qsv",
                   "h264_amf", "hevc_amf", "av1_amf"]


@functools.lru_cache(maxsize=1)
def ffmpeg_encoders() -> frozenset[str]:
    try:
        out = subprocess.run([_ff(), "-hide_banner", "-encoders"], capture_output=True, text=True,
                             creationflags=NO_WINDOW).stdout
    except Exception:  # noqa: BLE001
        return frozenset()
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return frozenset(names)


@functools.lru_cache(maxsize=1)
def gpu_report() -> dict:
    """Phase 95 (the owner: "GPU acceleration is ticked in Settings, but About says it is not available – please be
    transparent"): which graphics-card encoders really work here (each tried with a tiny encode) and, when none
    does, why – the FFmpeg message of the first one that failed ("the driver is too old" …)."""
    try:
        listing = subprocess.run([_ff(), "-hide_banner", "-encoders"], capture_output=True,
                                 text=True, creationflags=NO_WINDOW).stdout
    except Exception:  # noqa: BLE001
        return {"encoders": (), "reason": "FFmpeg couldn't be run"}
    ok, why = [], ""
    for enc in _GPU_CANDIDATES:
        if enc not in listing:
            continue
        try:
            r = subprocess.run([_ff(), "-hide_banner", "-v", "error", "-f", "lavfi", "-i",
                                "color=black:s=320x240:d=0.2", "-c:v", enc, "-f", "null", "-"],
                               capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            ok.append(enc)
        elif not why:
            lines = [ln.strip() for ln in (r.stderr or "").splitlines() if ln.strip()]
            why = next((ln for ln in lines if "driver" in ln.lower() or "api" in ln.lower()),
                       lines[0] if lines else "")
            why = why.split("] ", 1)[-1][:160]
    if not ok and not why:
        why = "no graphics-card video encoder was found on this PC"
    return {"encoders": tuple(ok), "reason": "" if ok else why}


def available_gpu_encoders() -> tuple[str, ...]:
    """Encoders that actually work on this PC (tested with a tiny encode, once per run)."""
    return gpu_report()["encoders"]


def gpu_known() -> tuple[str, ...] | None:
    """The encoders if they were tried already this run (None: not yet – asking would take seconds)."""
    return gpu_report()["encoders"] if gpu_report.cache_info().currsize else None


def gpu_summary(encs: tuple | None = None, reason: str = "") -> str:
    """One honest line: "NVIDIA – H.264, HEVC" or "Not available on this PC – <why>; the processor is used"."""
    if encs is None:
        rep = gpu_report()
        encs, reason = rep["encoders"], rep["reason"]
    if not encs:
        return "Not available on this PC" + (f" – {reason}" if reason else "") + "; the processor does the work"
    vendors = {"nvenc": "NVIDIA", "qsv": "Intel", "amf": "AMD"}
    by: dict[str, list[str]] = {}
    for e in encs:
        codec, _, v = e.partition("_")
        by.setdefault(vendors.get(v, v), []).append({"h264": "H.264", "hevc": "HEVC", "av1": "AV1"}.get(codec, codec))
    return " · ".join(f"{v} – {', '.join(c)}" for v, c in by.items())


def _video_encoder(codec: str, use_gpu: bool, crf: int) -> list[str]:
    """codec: h264 | hevc | av1. Returns encoder args at roughly the given CRF quality."""
    if use_gpu:
        gpus = available_gpu_encoders()
        for vendor in ("nvenc", "qsv", "amf"):
            enc = f"{codec}_{vendor}"
            if enc in gpus:
                if vendor == "nvenc":
                    return ["-c:v", enc, "-preset", "p5", "-rc", "vbr", "-cq", str(crf), "-b:v", "0"]
                if vendor == "qsv":
                    return ["-c:v", enc, "-global_quality", str(crf), "-preset", "medium"]
                return ["-c:v", enc, "-rc", "cqp", "-qp_i", str(crf), "-qp_p", str(crf + 2)]
    if codec == "hevc":
        return ["-c:v", "libx265", "-preset", "medium", "-crf", str(crf + 4), "-tag:v", "hvc1"]
    if codec == "av1":
        encs = ffmpeg_encoders()
        if "libsvtav1" in encs:
            return ["-c:v", "libsvtav1", "-preset", "8", "-crf", str(crf + 10)]
        if "libaom-av1" in encs:
            return ["-c:v", "libaom-av1", "-crf", str(crf + 10), "-b:v", "0", "-cpu-used", "6",
                    "-row-mt", "1"]
        raise ValueError("This FFmpeg has no AV1 encoder – run setup.bat to get the full FFmpeg")
    return ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf)]


# ---------------------------------------------------------------------- job
@dataclass
class ConvertJob:
    inputs: list[str]
    operation: str = "convert"
    preset: str = "mp4_h264"
    options: dict = field(default_factory=dict)
    # options: quality (high|medium|small|tiny), target_mb, start, end, accurate (bool),
    #          height, audio_format, fps, width
    output_dir: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "queued"          # queued | running | completed | failed | canceled
    progress: float = 0.0
    error: str = ""
    output: str = ""
    created_at: float = field(default_factory=time.time)
    source_download: str = ""       # download item id when created by auto-convert

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ConvertJob":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})

    @property
    def title(self) -> str:
        name = os.path.basename(self.inputs[0]) if self.inputs else "?"
        more = f" +{len(self.inputs) - 1}" if len(self.inputs) > 1 else ""
        names = {**OPERATIONS, **AUTO_OPERATIONS}
        return f"{names.get(self.operation, self.operation)}: {name}{more}"


def parse_time(value) -> float | None:
    """'90', '1:30', '00:01:30.5' -> seconds."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    parts = str(value).strip().split(":")
    try:
        secs = 0.0
        for p in parts:
            secs = secs * 60 + float(p)
        return secs
    except ValueError:
        raise ValueError(f"Bad time: {value!r} (use seconds or hh:mm:ss)") from None


def _out_ext(job: ConvertJob, probe: MediaProbe) -> str:
    op = job.operation
    if op == "extract_audio":
        return PRESETS.get(job.options.get("audio_format", "mp3"), PRESETS["mp3"])[1]
    if op == "gif":
        return ".gif"
    if op in ("edit", "subtitles"):
        ext = os.path.splitext(job.inputs[0])[1].lower()
        return ext if ext in (".mp4", ".mkv", ".mov") else ".mp4"
    if op in ("trim", "mute", "compress", "resize", "merge") and not job.options.get("format"):
        ext = os.path.splitext(job.inputs[0])[1].lower()
        if op == "compress" or op == "resize":
            return ".mp4" if probe.has_video else ext
        return ext or ".mp4"
    return PRESETS.get(job.preset, PRESETS["mp4_h264"])[1]


def plan_output(job: ConvertJob, probe: MediaProbe, settings: Settings) -> str:
    src = job.inputs[0]
    folder = job.output_dir or settings.converter_output_dir or os.path.dirname(src)
    os.makedirs(folder, exist_ok=True)
    stem = os.path.splitext(os.path.basename(src))[0]
    suffix = {"convert": "", "compress": "_compressed", "trim": "_trimmed", "merge": "_merged",
              "extract_audio": "", "resize": f"_{job.options.get('height', 720)}p",
              "gif": "", "mute": "_muted", "edit": "_edited",
              "subtitles": "_subtitled"}.get(job.operation, "_out")
    ext = _out_ext(job, probe)
    name = f"{stem}{suffix}{ext}"
    if os.path.normcase(os.path.join(folder, name)) == os.path.normcase(src):
        name = f"{stem}_converted{ext}"
    return str(unique_path(folder, name))


def build_commands(job: ConvertJob, probe: MediaProbe, output: str, settings: Settings,
                   passlog: str = "") -> list[list[str]]:
    """FFmpeg command line(s) for a job. More than one command = multi-pass."""
    ff = _ff()
    head = [ff, "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-nostats"]
    src = job.inputs[0]
    o = job.options
    gpu = settings.use_gpu
    op = job.operation
    audio_aac = ["-c:a", "aac", "-b:a", "192k"]

    if op == "convert":
        label, ext, kind = PRESETS[job.preset]
        if kind == "remux":
            return [head + ["-i", src, "-map", "0", "-c", "copy"] +
                    (["-movflags", "+faststart"] if ext == ".mp4" else []) + [output]]
        if kind == "audio":
            return [head + ["-i", src, "-vn"] + _audio_args(job.preset) + [output]]
        if kind == "image":
            q = ["-q:v", "2"] if ext == ".jpg" else (["-quality", "90"] if ext == ".webp" else [])
            return [head + ["-i", src, "-frames:v", "1"] + q + [output]]
        if kind == "gif":
            import dataclasses
            return build_commands(dataclasses.replace(job, operation="gif"), probe, output,
                                  settings, passlog)
        vf: list[str] = []
        if job.preset == "whatsapp":
            vf.append("scale=-2:'min(720,ih)'")
            return [head + ["-i", src] + ["-vf", ",".join(vf)] +
                    _video_encoder("h264", gpu, 28) + ["-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", output]]
        if job.preset == "mobile_1080":
            return [head + ["-i", src, "-vf", "scale=-2:'min(1080,ih)'"] +
                    _video_encoder("h264", gpu, 23) + ["-pix_fmt", "yuv420p"] + audio_aac +
                    ["-movflags", "+faststart", output]]
        if job.preset == "youtube_1080":
            return [head + ["-i", src, "-vf", "scale=-2:'min(1080,ih)'"] +
                    _video_encoder("h264", gpu, 18) + ["-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-b:a", "320k", "-movflags", "+faststart", output]]
        if job.preset in ("mp4_h265", "mp4_av1"):
            codec = "hevc" if job.preset == "mp4_h265" else "av1"
            pix = "yuv420p10le" if probe.ten_bit else "yuv420p"     # keep 10-bit / HDR sources
            if pix == "yuv420p10le" and any(g in _video_encoder(codec, gpu, 24) for g in ("h264_nvenc",)):
                pix = "yuv420p"
            return [head + ["-i", src] + _video_encoder(codec, gpu, 24) +
                    ["-pix_fmt", pix] + audio_aac + ["-movflags", "+faststart", output]]
        if job.preset == "webm":
            return [head + ["-i", src, "-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0",
                            "-row-mt", "1", "-deadline", "good", "-cpu-used", "4",
                            "-c:a", "libopus", "-b:a", "128k", output]]
        if job.preset == "avi":
            return [head + ["-i", src, "-c:v", "mpeg4", "-q:v", "4", "-c:a", "libmp3lame",
                            "-b:a", "192k", output]]
        # mp4_h264 / mov
        return [head + ["-i", src] + _video_encoder("h264", gpu, 21) + ["-pix_fmt", "yuv420p"]
                + audio_aac + (["-movflags", "+faststart"] if output.endswith(".mp4") else [])
                + [output]]

    if op == "edit":
        img = o.get("wm_image") or ""
        graph, afilter = edit_filtergraph(o, probe, bool(img))
        inputs = ["-i", src] + (["-loop", "1", "-i", img] if img else [])
        crf = QUALITY_CRF.get(o.get("quality", "high"), 20)
        cmd = head + inputs + ["-filter_complex", graph, "-map", "[vout]"]
        if probe.has_audio and not o.get("mute"):
            cmd += ["-map", "0:a:0?"] + (["-af", afilter] if afilter else []) + audio_aac
        else:
            cmd += ["-an"]
        cmd += _video_encoder("h264", gpu, crf) + ["-pix_fmt", "yuv420p", "-shortest"]
        if output.endswith(".mp4"):
            cmd += ["-movflags", "+faststart"]
        return [cmd + [output]]

    if op == "subtitles":                        # Phase 66: o["_burn"] = the prepared subtitles (run_job)
        from .vsubs import filter_for
        burn = o.get("_burn") or {}
        if not burn:
            raise ValueError("Choose the subtitles first")
        vf, complex_ = filter_for(burn)
        crf = QUALITY_CRF.get(o.get("quality", "high"), 20)
        cmd = head + ["-i", src]
        if complex_:
            cmd += ["-filter_complex", vf + ",format=yuv420p[vout]", "-map", "[vout]"]
        else:
            cmd += ["-map", "0:v:0", "-vf", vf + ",scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p"]
        if probe.has_audio:
            cmd += ["-map", "0:a?", "-c:a", "copy" if output.endswith((".mkv", ".mov")) or
                    probe.acodec in ("aac", "mp3") else "aac"]
        cmd += _video_encoder("h264", gpu, crf) + ["-sn"]
        if output.endswith(".mp4"):
            cmd += ["-movflags", "+faststart"]
        return [cmd + [output]]

    if op == "extract_audio":
        fmt = o.get("audio_format", "mp3")
        return [head + ["-i", src, "-vn"] + _audio_args(fmt) + [output]]

    if op == "mute":
        return [head + ["-i", src, "-map", "0:v?", "-c", "copy", "-an", output]]

    if op == "trim":
        start = parse_time(o.get("start")) or 0.0
        end = parse_time(o.get("end"))
        if end is not None and end <= start:
            raise ValueError("End time must be after start time")
        dur = ["-t", f"{end - start:.3f}"] if end is not None else []
        if o.get("accurate"):
            enc = (_video_encoder("h264", gpu, 20) + ["-pix_fmt", "yuv420p"]) if probe.has_video else []
            return [head + ["-ss", f"{start:.3f}", "-i", src] + dur + enc +
                    (audio_aac if probe.has_audio else []) + [output]]
        # instant cut on keyframes, no quality loss
        return [head + ["-ss", f"{start:.3f}", "-i", src] + dur +
                ["-map", "0", "-c", "copy", "-avoid_negative_ts", "make_zero", output]]

    if op == "resize":
        h = int(o.get("height", 720))
        return [head + ["-i", src, "-vf", f"scale=-2:{h}"] + _video_encoder("h264", gpu, 22) +
                ["-pix_fmt", "yuv420p"] + audio_aac + ["-movflags", "+faststart", output]]

    if op == "gif":
        fps = int(o.get("fps", 12))
        width = int(o.get("width", 480))
        start = parse_time(o.get("start"))
        end = parse_time(o.get("end"))
        cut = (["-ss", f"{start:.3f}"] if start else [])
        dur = (["-t", f"{end - (start or 0):.3f}"] if end else [])
        filt = (f"fps={fps},scale={width}:-1:flags=lanczos,split[a][b];"
                f"[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5")
        return [head + cut + ["-i", src] + dur + ["-filter_complex", filt, "-loop", "0", output]]

    if op == "compress":
        target_mb = o.get("target_mb")
        if target_mb:
            if probe.duration <= 0:
                raise ValueError("Unknown duration – use a quality level instead")
            audio_kbps = 128 if probe.has_audio else 0
            total_kbps = float(target_mb) * 8 * 1024 / probe.duration * 0.97   # container overhead
            v_kbps = int(total_kbps - audio_kbps)
            if v_kbps < 100:
                raise ValueError(f"{target_mb} MB is too small for {probe.duration:.0f} s of video")
            scale = []
            if o.get("height"):
                scale = ["-vf", f"scale=-2:'min({int(o['height'])},ih)'"]
            common = ["-c:v", "libx264", "-preset", "medium", "-b:v", f"{v_kbps}k",
                      "-pix_fmt", "yuv420p", "-passlogfile", passlog]
            p1 = head + ["-i", src] + scale + common + ["-pass", "1", "-an", "-f", "null",
                                                        os.devnull]
            p2 = head + ["-i", src] + scale + common + ["-pass", "2"] + \
                (["-c:a", "aac", "-b:a", f"{audio_kbps}k"] if audio_kbps else ["-an"]) + \
                ["-movflags", "+faststart", output]
            return [p1, p2]
        crf = QUALITY_CRF.get(o.get("quality", "medium"), 24)
        codec = "hevc" if o.get("hevc") else "h264"
        scale = []
        if o.get("height"):
            scale = ["-vf", f"scale=-2:'min({int(o['height'])},ih)'"]
        return [head + ["-i", src] + scale + _video_encoder(codec, gpu, crf) +
                ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                 "-movflags", "+faststart", output]]

    if op == "merge":
        if len(job.inputs) < 2:
            raise ValueError("Pick at least two files to merge")
        if o.get("fast"):
            listfile = passlog + "_list.txt"
            with open(listfile, "w", encoding="utf-8") as f:
                for p in job.inputs:
                    f.write("file '" + p.replace("\\", "/").replace("'", "'\\''") + "'\n")
            return [head + ["-f", "concat", "-safe", "0", "-i", listfile, "-c", "copy", output]]
        # re-encode: works with different sizes/codecs
        ins: list[str] = []
        for p in job.inputs:
            ins += ["-i", p]
        n = len(job.inputs)
        h = int(o.get("height", 0)) or max(probe.height, 360) or 720
        h -= h % 2
        audio = bool(o.get("_all_audio", True))
        w = int(h * 16 / 9)
        w -= w % 2
        parts = []
        for i in range(n):
            parts.append(f"[{i}:v:0]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                         f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p[v{i}]")
            if audio:
                parts.append(f"[{i}:a:0]aformat=sample_rates=48000:channel_layouts=stereo[a{i}]")
        pads = "".join(f"[v{i}][a{i}]" if audio else f"[v{i}]" for i in range(n))
        concat = pads + f"concat=n={n}:v=1:a={1 if audio else 0}" + ("[v][a]" if audio else "[v]")
        filt = ";".join(parts) + ";" + concat
        maps = ["-map", "[v]"] + (["-map", "[a]"] if audio else [])
        return [head + ins + ["-filter_complex", filt] + maps +
                _video_encoder("h264", gpu, 21) + (audio_aac if audio else []) +
                ["-movflags", "+faststart", output]]

    raise ValueError(f"Unknown operation {op}")


# ------------------------------------------------------------------ editor
ASPECTS = {"16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1.0, "4:3": 4 / 3, "3:4": 3 / 4, "4:5": 0.8,
           "21:9": 21 / 9, "2:1": 2.0}
POSITIONS = {  # (text x, text y, overlay x, overlay y)
    "top-left": ("24", "24", "24", "24"),
    "top-right": ("w-tw-24", "24", "W-w-24", "24"),
    "bottom-left": ("24", "h-th-24", "24", "H-h-24"),
    "bottom-right": ("w-tw-24", "h-th-24", "W-w-24", "H-h-24"),
    "center": ("(w-tw)/2", "(h-th)/2", "(W-w)/2", "(H-h)/2"),
}
SEPIA = "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131"


def find_font() -> str | None:
    for f in (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Helvetica.ttc",
              "/Library/Fonts/Arial.ttf"):
        if os.path.exists(f):
            return f
    return None


def _ff_path(p: str) -> str:
    """A file path usable inside an FFmpeg filter argument."""
    return "'" + p.replace("\\", "/").replace("'", r"'\''").replace(":", r"\:") + "'"


def _atempo_chain(speed: float) -> str:
    parts = []
    while speed > 2.0:
        parts.append("atempo=2.0")
        speed /= 2.0
    while speed < 0.5:
        parts.append("atempo=0.5")
        speed /= 0.5
    parts.append(f"atempo={speed:.4f}")
    return ",".join(parts)


def edit_filtergraph(o: dict, probe: MediaProbe, has_image: bool) -> tuple[str, str]:
    """(filter_complex for video -> [vout], audio filter) for the editor options:
    crop / crop_w,crop_h,crop_x,crop_y · rotate (90/180/270) · flip_h · flip_v · height ·
    pad_aspect · grayscale · sepia · brightness · contrast · saturation · sharpen · blur ·
    vignette · wm_text,wm_size,wm_color,wm_opacity,wm_pos · wm_image,wm_scale · speed"""
    f: list[str] = []
    crop = o.get("crop") or ""
    if crop == "custom":
        w, h = int(o.get("crop_w", 0)), int(o.get("crop_h", 0))
        if w <= 0 or h <= 0:
            raise ValueError("Custom crop needs a width and height")
        f.append(f"crop={w}:{h}:{int(o.get('crop_x', 0))}:{int(o.get('crop_y', 0))}")
    elif crop in ASPECTS:
        a = ASPECTS[crop]
        f.append(f"crop='min(iw,ih*{a:.6f})':'min(ih,iw/{a:.6f})'")
    rot = int(o.get("rotate", 0) or 0) % 360
    if rot == 90:
        f.append("transpose=1")
    elif rot == 180:
        f.append("hflip,vflip")
    elif rot == 270:
        f.append("transpose=2")
    if o.get("flip_h"):
        f.append("hflip")
    if o.get("flip_v"):
        f.append("vflip")
    if o.get("height"):
        f.append(f"scale=-2:{int(o['height'])}")
    pad = o.get("pad_aspect") or ""
    if pad in ASPECTS:
        a = ASPECTS[pad]
        f.append(f"pad='max(iw,ih*{a:.6f})':'max(ih,iw/{a:.6f})':(ow-iw)/2:(oh-ih)/2:black")
    if o.get("grayscale"):
        f.append("hue=s=0")
    if o.get("sepia"):
        f.append(SEPIA)
    b, c, sat = float(o.get("brightness", 0)), float(o.get("contrast", 1)), float(o.get("saturation", 1))
    if (b, c, sat) != (0.0, 1.0, 1.0):
        f.append(f"eq=brightness={b:.3f}:contrast={c:.3f}:saturation={sat:.3f}")
    if o.get("sharpen"):
        f.append("unsharp=5:5:1.0:5:5:0.0")
    if o.get("blur"):
        f.append("boxblur=6:1")
    if o.get("vignette"):
        f.append("vignette=PI/5")
    text = (o.get("wm_text") or "").strip()
    pos = POSITIONS.get(o.get("wm_pos", "bottom-right"), POSITIONS["bottom-right"])
    opacity = max(0.05, min(1.0, float(o.get("wm_opacity", 0.8))))
    if text:
        import tempfile
        fd, tpath = tempfile.mkstemp(prefix="udp_wm_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        font = find_font()
        size = int(o.get("wm_size", 36))
        color = (o.get("wm_color") or "white").lstrip("#")
        color = f"0x{color}" if re.fullmatch(r"[0-9a-fA-F]{6}", color) else color
        dt = [f"textfile={_ff_path(tpath)}", f"fontsize={size}", f"fontcolor={color}@{opacity:.2f}",
              f"x={pos[0]}", f"y={pos[1]}", "borderw=2", f"bordercolor=black@{opacity * 0.6:.2f}",
              "expansion=none"]         # Phase 132: the text as typed – "50% off" is no FFmpeg code (it failed the job)
        if font:
            dt.insert(0, f"fontfile={_ff_path(font)}")
        f.append("drawtext=" + ":".join(dt))
    speed = float(o.get("speed", 1.0) or 1.0)
    if not 0.25 <= speed <= 4.0:
        raise ValueError("Speed must be between 0.25x and 4x")
    if speed != 1.0:
        f.append(f"setpts=PTS/{speed:.4f}")
    f.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")        # encoders need even sizes
    chain = ",".join(f)
    if has_image:
        scale = max(0.02, min(1.0, float(o.get("wm_scale", 0.18))))
        graph = (f"[0:v]{chain}[base];[1:v]format=rgba,colorchannelmixer=aa={opacity:.2f}[wmraw];"
                 f"[wmraw][base]scale2ref=w=main_w*{scale:.3f}:h=ow*ih/iw[wm][base2];"
                 f"[base2][wm]overlay={pos[2]}:{pos[3]}:shortest=1[vout]")
    else:
        graph = f"[0:v]{chain}[vout]"
    afilter = _atempo_chain(speed) if speed != 1.0 else ""
    return graph, afilter


def preview_frame(src: str, options: dict, at: float = 1.0, max_width: int = 960) -> bytes:
    """PNG of one frame with the editor settings applied (for the live preview)."""
    probe = probe_media(src)
    img = options.get("wm_image") or ""
    opts = dict(options)
    opts["speed"] = 1.0
    graph, _ = edit_filtergraph(opts, probe, bool(img))
    graph = graph.replace("[vout]", f"[pv];[pv]scale='min({max_width},iw)':-2[vout]")
    at = max(0.0, min(at, max(0.0, probe.duration - 0.1)))
    cmd = [_ff(), "-hide_banner", "-v", "error", "-ss", f"{at:.3f}", "-i", src]
    if img:
        cmd += ["-loop", "1", "-i", img]
    cmd += ["-filter_complex", graph, "-map", "[vout]", "-frames:v", "1", "-f", "image2pipe",
            "-vcodec", "png", "-"]
    r = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW, timeout=60)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("Preview failed: " + r.stderr.decode(errors="replace")[-300:])
    return r.stdout


def _audio_args(fmt: str) -> list[str]:
    return {
        "mp3": ["-c:a", "libmp3lame", "-b:a", "320k"],
        "m4a": ["-c:a", "aac", "-b:a", "256k"],
        "wav": ["-c:a", "pcm_s16le"],
        "flac": ["-c:a", "flac"],
        "opus": ["-c:a", "libopus", "-b:a", "160k"],
    }.get(fmt, ["-c:a", "libmp3lame", "-b:a", "320k"])


# -------------------------------------------------------------------- runner
class JobCanceled(Exception):
    pass


PART_TAG = ".udp-part"     # Phase 45: an unfinished output carries this before its extension ("clip.udp-part.mp4")


def part_name(final: str) -> str:
    """Where FFmpeg writes while it works: the final name with PART_TAG before the extension (FFmpeg picks the
    container from the extension, so it must stay). Renamed to the final name only when the job succeeds – a crash
    or power cut can never leave a half-written file that looks finished."""
    stem, ext = os.path.splitext(final)
    return f"{stem}{PART_TAG}{ext}"


def run_job(job: ConvertJob, settings: Settings, stop_event: threading.Event | None = None,
            on_progress: Callable[[float], None] | None = None) -> str:
    """Run one job synchronously. Returns output path."""
    stop_event = stop_event or threading.Event()
    for p in job.inputs:
        if not os.path.exists(p):
            raise FileNotFoundError(p)
    if job.operation in AUTO_OPERATIONS:
        return _run_other(job, settings, stop_event, on_progress)
    probe = probe_media(job.inputs[0])
    total = probe.duration
    if job.operation == "merge":
        probes = [probe_media(p) for p in job.inputs]
        total = sum(p.duration for p in probes)
        job.options["_all_audio"] = all(p.has_audio for p in probes)
    if job.operation == "trim":
        s = parse_time(job.options.get("start")) or 0
        e = parse_time(job.options.get("end"))
        total = (e if e is not None else probe.duration) - s
    output = plan_output(job, probe, settings)
    job.output = output
    work = part_name(output)          # Phase 45: written here, renamed to `output` only when complete
    tmpdir = tempfile.mkdtemp(prefix="udp_ff_")
    passlog = os.path.join(tmpdir, "pass")
    first = 0.0                       # (Phase 66: the part of the bar used before FFmpeg – speech to text)
    try:
        if job.operation == "subtitles":
            first = _prepare_subtitles(job, probe, tmpdir, stop_event, on_progress)
        cmds = build_commands(job, probe, work, settings, passlog)
        for n, cmd in enumerate(cmds):
            base, span = first + (1 - first) * n / len(cmds), (1 - first) / len(cmds)
            _run_ffmpeg(cmd, total, stop_event,
                        lambda f, base=base, span=span: on_progress and on_progress(min(99.9, (base + f * span) * 100)))
        if not os.path.exists(work) or os.path.getsize(work) == 0:
            raise RuntimeError("FFmpeg produced no output")
        os.replace(work, output)
        if on_progress:
            on_progress(100.0)
        return output
    except BaseException:
        if os.path.exists(work):          # only the unfinished file goes; a finished one is never touched
            try:
                os.remove(work)
            except OSError:
                pass
        raise
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


def _prepare_subtitles(job: ConvertJob, probe: MediaProbe, tmpdir: str, stop_event: threading.Event,
                       on_progress) -> float:
    """Burn in subtitles (Phase 66): make the styled ASS file in `tmpdir` (from a file, a track inside the video,
    or the speech – written down first, kept next to the video as an .srt). Returns the part of the progress bar
    used."""
    from . import vsubs
    o = job.options
    style = {k: o[k] for k in vsubs.STYLE if k in o}
    aspect = (probe.width / probe.height) if probe.width and probe.height else 16 / 9
    src = job.inputs[0]
    kind = o.get("sub_source", "file")
    used = 0.0
    if kind == "track":
        tracks = vsubs.tracks(src)
        n = int(o.get("track", 0))
        t = next((x for x in tracks if x["index"] == n), None)
        if t is None:
            raise ValueError("That subtitle track isn't in the video")
        if t["picture"]:
            o["_burn"] = {"track": n, "picture": True}
            return 0.0
        path = vsubs.extract_track(src, t, tmpdir)
    elif kind == "speech":
        stem = os.path.splitext(src)[0]
        path = stem + ".srt"
        if os.path.exists(path):
            path = str(unique_path(os.path.dirname(src), os.path.basename(stem) + " (speech).srt"))

        def prog(f):
            if stop_event.is_set():
                raise JobCanceled()
            if on_progress:
                on_progress(min(49.0, f * 50))
        from .vsmart import Stopped
        try:
            path, _lang, _n = vsubs.from_speech(src, path, o.get("speech_model") or "base", o.get("speech_lang") or "",
                                                bool(o.get("translate")), prog, stop_event)
        except Stopped:
            raise JobCanceled() from None
        o["made_srt"] = path
        used = 0.5
    elif kind == "sidecar":
        found = vsubs.sidecar_files(src)
        if not found:
            raise ValueError(f"No subtitle file next to {os.path.basename(src)} (a .srt / .vtt / .ass with the "
                             "same name)")
        path = found[0]
    else:
        path = o.get("sub_file") or ""
        if not path or not os.path.exists(path):
            raise ValueError("Choose a subtitle file (.srt, .vtt, .ass)")
    ass, _n = vsubs.make_ass(path, tmpdir, style, float(o.get("shift", 0) or 0), aspect)
    o["_burn"] = {"ass": ass}
    return used


def _run_other(job: ConvertJob, settings: Settings, stop_event: threading.Event,
               on_progress: Callable[[float], None] | None) -> str:
    """Pictures with the image converter (Pillow – HEIC, RAW, AVIF… which FFmpeg can't read well) and PDF → Word
    in the PDF helper process."""
    src = job.inputs[0]
    folder = job.output_dir or settings.converter_output_dir or os.path.dirname(src)
    if job.operation == "image":
        from .images import OUTPUTS, ImageOptions, convert_file
        if job.preset not in OUTPUTS:
            raise ValueError(f"Unknown picture format: {job.preset}")
        output = convert_file(src, ImageOptions(fmt=job.preset, output_dir=folder))[0]
    else:
        from . import pdf_jobs
        from .utils import unique_path
        os.makedirs(folder, exist_ok=True)
        output = str(unique_path(folder, os.path.splitext(os.path.basename(src))[0] + ".docx"))
        try:
            pdf_jobs.run("pdf_to_docx", stop=stop_event, path=src, out=output)
        except InterruptedError:
            raise JobCanceled() from None
    job.output = output
    if on_progress:
        on_progress(100.0)
    return output


# what FFmpeg 8 writes after any failure – true, but never the cause
_AFTERMATH = re.compile(r"^frame=|^size=|^Conversion failed|Task finished with error|Terminating thread|"
                        r"Nothing was written into output|Qavg:|^\s*$")


def ffmpeg_reason(err_lines: list[str]) -> str:
    """The lines that say why FFmpeg failed. Phase 132: its last six lines can all be aftermath ("Conversion
    failed!"), with the cause just above them."""
    told = [ln for ln in err_lines if not _AFTERMATH.search(ln)]
    return "".join((told or err_lines)[-6:]).strip()


def _run_ffmpeg(cmd: list[str], total: float, stop_event: threading.Event,
                progress: Callable[[float], None]) -> None:
    log.debug("ffmpeg: %s", " ".join(cmd[1:]))          # (debug only: paths can be private – Phase 26)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace",
                            creationflags=NO_WINDOW)
    err_lines: list[str] = []

    def read_err():
        for line in proc.stderr:  # type: ignore[union-attr]
            err_lines.append(line)
            if len(err_lines) > 60:
                del err_lines[:20]

    t = threading.Thread(target=read_err, daemon=True)
    t.start()
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            if stop_event.is_set():
                raise JobCanceled()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                if total > 0:
                    progress(max(0.0, min(1.0, us / 1e6 / total)))
        proc.wait()
        t.join(2)
        if stop_event.is_set():
            raise JobCanceled()
        if proc.returncode != 0:
            msg = ffmpeg_reason(err_lines) or f"exit code {proc.returncode}"
            raise RuntimeError(f"FFmpeg failed: {msg[-500:]}")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()


class ConverterQueue:
    """Background queue; one FFmpeg job at a time. Jobs persist in the database."""

    def __init__(self, settings: Settings, db=None):
        self.settings = settings
        self.db = db
        self.jobs: dict[str, ConvertJob] = {}
        self.lock = threading.RLock()
        self.listeners: list[Callable[[str, ConvertJob], None]] = []
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._current: tuple[ConvertJob, threading.Event] | None = None
        if db is not None:
            for d in db.load_jobs():
                j = ConvertJob.from_dict(d)
                if j.status == "running":
                    j.status = "queued"
                    j.progress = 0
                self.jobs[j.id] = j
        self._thread = threading.Thread(target=self._loop, daemon=True, name="udp-converter")
        self._thread.start()

    def subscribe(self, cb) -> None:
        self.listeners.append(cb)

    def _emit(self, ev: str, job: ConvertJob) -> None:
        for cb in list(self.listeners):
            try:
                cb(ev, job)
            except Exception:  # noqa: BLE001
                log.exception("listener failed")

    def _save(self, job: ConvertJob) -> None:
        if self.db is not None:
            self.db.save_job(job.id, job.to_dict())

    def list_jobs(self) -> list[ConvertJob]:
        with self.lock:
            return sorted(self.jobs.values(), key=lambda j: j.created_at)

    def add(self, job: ConvertJob) -> ConvertJob:
        with self.lock:
            self.jobs[job.id] = job
        self._save(job)
        self._emit("added", job)
        self._wake.set()
        return job

    def add_batch(self, files: list[str], operation: str, preset: str = "mp4_h264",
                  options: dict | None = None, output_dir: str = "") -> list[ConvertJob]:
        if operation == "merge":
            return [self.add(ConvertJob(list(files), operation, preset, dict(options or {}),
                                        output_dir))]
        return [self.add(ConvertJob([f], operation, preset, dict(options or {}), output_dir))
                for f in files]

    def cancel(self, job_id: str) -> None:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                return
            if self._current and self._current[0].id == job_id:
                self._current[1].set()
            elif job.status == "queued":
                job.status = "canceled"
                self._save(job)
                self._emit("changed", job)

    def retry(self, job_id: str) -> None:
        with self.lock:
            job = self.jobs.get(job_id)
            if job and job.status in ("failed", "canceled"):
                job.status, job.error, job.progress = "queued", "", 0.0
                self._save(job)
                self._emit("changed", job)
        self._wake.set()

    def remove(self, job_id: str) -> None:
        with self.lock:
            running = bool(self._current and self._current[0].id == job_id)
        self.cancel(job_id)
        with self.lock:
            job = self.jobs.pop(job_id, None)
        if self.db is not None:
            self.db.delete_job(job_id)
        if job and not running and job.output:
            # Phase 45: an unfinished output left by a crash goes with the job (a running job cleans up its own)
            frag = part_name(job.output)
            try:
                if os.path.isfile(frag) and not os.path.islink(frag):
                    os.remove(frag)
            except OSError:
                pass
        if job:
            self._emit("removed", job)

    def clear_finished(self) -> None:
        for j in self.list_jobs():
            if j.status in ("completed", "canceled"):
                self.remove(j.id)

    def wait_idle(self, timeout: float = 120) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                busy = self._current is not None or any(j.status == "queued" for j in self.jobs.values())
            if not busy:
                return True
            time.sleep(0.1)
        return False

    def shutdown(self) -> None:
        self._stop.set()
        with self.lock:
            if self._current:
                self._current[1].set()
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            job = None
            with self.lock:
                for j in self.list_jobs():
                    if j.status == "queued":
                        job = j
                        break
                if job:
                    ev = threading.Event()
                    self._current = (job, ev)
                    job.status = "running"
                    job.progress = 0.0
            if not job:
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            self._save(job)
            self._emit("started", job)
            try:
                def prog(p, job=job):
                    job.progress = p
                run_job(job, self.settings, ev, prog)
                job.status = "completed"
                job.progress = 100.0
                if job.options.get("delete_source") and job.output and os.path.exists(job.output):
                    for src in job.inputs:                  # (an after-download rule asked for it)
                        try:
                            os.remove(src)
                        except OSError:
                            log.warning("could not delete %s after converting", src)
            except JobCanceled:
                job.status = "canceled"
                if self._stop.is_set():
                    job.status = "queued"       # app closing -> redo next launch
            except Exception as e:  # noqa: BLE001
                log.exception("conversion failed")
                job.status = "failed"
                job.error = str(e)
            finally:
                with self.lock:
                    self._current = None
                    removed = job.id not in self.jobs     # removed while running: don't bring it back
                if not removed:
                    self._save(job)
                    self._emit(job.status, job)
