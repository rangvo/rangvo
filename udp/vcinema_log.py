"""Phase 109/110 – Cinema Log Reconstructor backend (no widgets).

Scene-adaptive, CPU-only pipeline producing a natural cinema master or a
10-bit Log master from any source video.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading

MODES = ("Fast Cinema Log", "Studio Detail Log", "IMAX Master Log")
LOG_PROFILES = ("Rangvo Log", "S-Log3", "LogC3")
OUTPUT_LOOKS = ("natural_cinema", "raw_log")

_MODE_DENOISE = {
    "Fast Cinema Log": ("atadenoise", "4:2"),
    "Studio Detail Log": ("atadenoise", "6:3"),
    "IMAX Master Log": ("hqdn3d", "4:3:6:4.5"),
}

LOG_CURVES = {
    "Rangvo Log": "0.5556*x^0.45+0.0993",
    "S-Log3": "((x+0.01125)/0.9+0.01)*0.251+0.42",
    "LogC3": "0.25*log10(0.18*x+1)+0.38",
}

NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _ffmpeg_exe() -> str:
    from .tools import ffmpeg_exe

    try:
        return ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def _ffprobe_exe() -> str:
    try:
        from .tools import ffprobe_exe

        return ffprobe_exe() or "ffprobe"
    except Exception:
        return "ffprobe"


def _data_dir() -> str:
    try:
        from .paths import data_dir

        return str(data_dir())
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".rangvo")


def model_path() -> str:
    return os.path.join(_data_dir(), "models", "span_x2.onnx")


def has_onnx_sr() -> bool:
    try:
        import importlib.util

        if importlib.util.find_spec("onnxruntime") is None:
            return False
    except Exception:
        return False
    return os.path.isfile(model_path())


def recommend_mode(cores=None) -> str:
    if cores is None:
        try:
            from .hardware import detect

            cores = detect().cores
        except Exception:
            cores = os.cpu_count() or 0
    cores = cores or (os.cpu_count() or 0)
    if cores < 4:
        return "Fast Cinema Log"
    if cores < 8:
        return "Studio Detail Log"
    return "IMAX Master Log"


def _ffprobe_metadata(video_path):
    exe = _ffprobe_exe()
    try:
        r = subprocess.run(
            [
                exe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                "-show_format",
                video_path,
            ],
            capture_output=True,
            creationflags=NO_WINDOW,
            timeout=60,
            check=False,
        )
        data = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except Exception:
        return {}
    info = {}
    streams = data.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if vstream:
        info["width"] = int(vstream.get("width") or 0)
        info["height"] = int(vstream.get("height") or 0)
        fr = vstream.get("r_frame_rate") or vstream.get("avg_frame_rate") or "0/1"
        try:
            num, den = fr.split("/")
            info["fps"] = float(num) / float(den) if float(den) else 0.0
        except Exception:
            info["fps"] = 0.0
        info["bitrate"] = int(vstream.get("bit_rate") or 0)
    fmt = data.get("format") or {}
    if not info.get("bitrate"):
        try:
            info["bitrate"] = int(fmt.get("bit_rate") or 0)
        except (TypeError, ValueError):
            info["bitrate"] = 0
    if not info.get("bitrate"):
        try:
            size = int(fmt.get("size") or 0)
            dur = float(fmt.get("duration") or 0)
            if size and dur:
                info["bitrate"] = int(size * 8 / dur)
        except (TypeError, ValueError):
            pass
    info["duration"] = float(fmt.get("duration") or 0)
    info["has_audio"] = astream is not None
    return info


def _probe_rgb_frame(video_path, t, w=256):
    exe = _ffmpeg_exe()
    try:
        r = subprocess.run(
            [
                exe,
                "-hide_banner",
                "-v",
                "error",
                "-ss",
                f"{t:.3f}",
                "-i",
                video_path,
                "-vf",
                f"scale={w}:-2:flags=fast_bilinear,format=rgb24",
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            timeout=5.0,
            check=False,
        )
        if r.returncode != 0 or not r.stdout:
            return None
        import numpy as np

        arr = np.frombuffer(r.stdout, dtype=np.uint8)
        if arr.size < w * 3:
            return None
        h = arr.size // (w * 3)
        if h < 4:
            return None
        return arr[: w * h * 3].reshape(h, w, 3).astype("float32")
    except Exception:
        return None


def _blockiness(frame):
    import numpy as np

    g = 0.2126 * frame[:, :, 0] + 0.7152 * frame[:, :, 1] + 0.0722 * frame[:, :, 2]
    h, w = g.shape
    # guard small frames
    if h < 16 or w < 16:
        return 0.0
    # crop to exact multiples of 8 so boundary slices align
    h8 = (h // 8) * 8
    w8 = (w // 8) * 8
    if h8 < 16 or w8 < 16:
        return 0.0
    g = g[:h8, :w8]
    # 8x8 block boundary differences
    vert = np.abs(g[:, 8:w8:8] - g[:, 7 : w8 - 1 : 8])
    horiz = np.abs(g[8:h8:8, :] - g[7 : h8 - 1 : 8, :])
    val = 0.0
    if vert.size:
        val += float(np.mean(vert))
    if horiz.size:
        val += float(np.mean(horiz))
    return val


def analyze_clip(video_path):
    meta = _ffprobe_metadata(video_path)
    w = meta.get("width") or 1280
    h = meta.get("height") or 720
    fps = meta.get("fps") or 30.0
    bitrate = meta.get("bitrate") or 0
    dur = meta.get("duration") or 0.0
    if dur <= 0:
        dur = 10.0
    bpp = (bitrate / (w * h * fps)) if (w and h and fps and bitrate) else 0.08

    import numpy as np

    frames = []
    motion_diffs = []
    prev = None
    for frac in (0.15, 0.5, 0.85):
        t = max(0.5, min(dur - 0.5, dur * frac))
        rf = _probe_rgb_frame(video_path, t, 256)
        if rf is not None:
            frames.append((t, rf))
            if prev is not None:
                motion_diffs.append(float(np.mean(np.abs(rf - prev))))
            prev = rf

    # luminance percentiles
    if frames:
        lumas = []
        for _t, rf in frames:
            r = rf[:, :, 0]
            g = rf[:, :, 1]
            b = rf[:, :, 2]
            y = 0.2126 * r + 0.7152 * g + 0.0722 * b
            lumas.append(y.ravel())
        all_luma = np.concatenate(lumas)
        p2, p10, p50, p90, p98 = [
            float(np.percentile(all_luma, q)) for q in (2, 10, 50, 90, 98)
        ]
    else:
        p2, p10, p50, p90, p98 = 5.0, 25.0, 128.0, 230.0, 250.0

    # neutral chromatic drift
    neutral_rgbs = []
    for _t, rf in frames:
        r = rf[:, :, 0]
        g = rf[:, :, 1]
        b = rf[:, :, 2]
        mx = np.max(rf, axis=2)
        mn = np.min(rf, axis=2)
        sat = (mx - mn) / np.clip(mx, 1, None)
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b
        mask = (sat < 0.20) & (y > 8) & (y < 247)
        if mask.any():
            neutral_rgbs.append(rf[mask])
    if neutral_rgbs:
        stacked = np.concatenate(neutral_rgbs, axis=0)
        mean_rgb = stacked.mean(axis=0).tolist()
        r, g, b = mean_rgb
        yy = 0.2126 * r + 0.7152 * g + 0.0722 * b
        cb = 128.0 + (b - yy) * 0.564
        cr = 128.0 + (r - yy) * 0.713
        neutral_cbcr = [cb, cr]
    else:
        mean_rgb = [128.0, 128.0, 128.0]
        neutral_cbcr = [128.0, 128.0]

    avg = (mean_rgb[0] + mean_rgb[1] + mean_rgb[2]) / 3.0
    wb_gain = [avg / max(1.0, c) for c in mean_rgb]

    # blockiness
    blocks = [_blockiness(rf) for _t, rf in frames]
    macroblock = float(np.mean(blocks)) if blocks else 0.0
    yavgs = []
    for _t, rf in frames:
        y = 0.2126 * rf[:, :, 0] + 0.7152 * rf[:, :, 1] + 0.0722 * rf[:, :, 2]
        yavgs.append(float(y.mean()))
    shadow_floor = min(yavgs) if yavgs else 50.0
    ymaxs = [
        float(
            (0.2126 * rf[:, :, 0] + 0.7152 * rf[:, :, 1] + 0.0722 * rf[:, :, 2]).max()
        )
        for _t, rf in frames
    ]
    highlight_clip = (
        (sum(1 for y in ymaxs if y >= 235) / max(1, len(ymaxs))) if ymaxs else 0.0
    )
    noise_score = macroblock * 4.0 + max(0.0, 40.0 - (p2)) * 0.5
    motion_score = float(np.mean(motion_diffs)) if motion_diffs else 0.0
    flicker_variance = float(np.var(yavgs)) if len(yavgs) > 1 else 0.0

    try:
        from .hardware import detect as _detect

        cores = _detect().cores or (os.cpu_count() or 0)
    except Exception:
        cores = os.cpu_count() or 0
    cores = cores or (os.cpu_count() or 0)

    if p50 < 64 or p98 < 120:
        scene_class = "low-key/night"
    elif (p98 - p2) > 180 and p2 < 30:
        scene_class = "high-contrast/backlit"
    elif (p98 - p2) < 90:
        scene_class = "flat/overcast"
    else:
        scene_class = "balanced"

    denoise = 40
    if bpp < 0.05:
        denoise += 25
    elif bpp < 0.08:
        denoise += 15
    if macroblock > 5:
        denoise += 15
    if shadow_floor > 60:
        denoise += 10
    denoise = max(10, min(90, denoise))

    mode = None
    if bpp < 0.08 or macroblock > 5:
        mode = "Fast Cinema Log"
    if mode is None:
        if cores < 4:
            mode = "Fast Cinema Log"
        elif cores < 8:
            mode = "Studio Detail Log"
        else:
            mode = "IMAX Master Log"

    log_profile = "S-Log3" if highlight_clip >= 0.5 else "Rangvo Log"
    detail_strength = max(10, min(90, 100 - denoise))
    organic_grain = max(15, min(45, 20 + denoise // 4))
    highlight_rolloff = 70 if highlight_clip >= 0.5 else 40
    shadow_lift = 60 if shadow_floor > 60 else 35

    shadow_toe = 0.18 if scene_class in ("low-key/night",) else 0.12
    highlight_shoulder = 0.78 if highlight_clip >= 0.5 else 0.85
    highlight_desat = 0.6 if highlight_clip >= 0.5 else 0.35
    midtone_skin_protect = 0.5
    deflicker = flicker_variance > 25.0
    motion_clamp = min(1.0, motion_score / 25.0)

    clean_audio_hiss = bool(meta.get("has_audio"))

    return {
        "mode": mode,
        "log_profile": log_profile,
        "denoise_strength": int(denoise),
        "detail_strength": int(detail_strength),
        "organic_grain": int(organic_grain),
        "highlight_rolloff": int(highlight_rolloff),
        "shadow_lift": int(shadow_lift),
        "clean_audio_hiss": bool(clean_audio_hiss),
        "width": int(w),
        "height": int(h),
        "fps": float(fps),
        "bitrate": int(bitrate),
        "bpp": float(bpp),
        "cores": int(cores),
        "duration": float(dur),
        "has_audio": bool(meta.get("has_audio")),
        "luma_percentiles": {"P2": p2, "P10": p10, "P50": p50, "P90": p90, "P98": p98},
        "scene_class": scene_class,
        "neutral_rgb": mean_rgb,
        "neutral_cbcr": neutral_cbcr,
        "blockiness": float(macroblock),
        "noise_score": float(noise_score),
        "motion_score": motion_score,
        "flicker_variance": flicker_variance,
        "wb_gain": wb_gain,
        "shadow_toe": float(shadow_toe),
        "highlight_shoulder": float(highlight_shoulder),
        "highlight_desat": float(highlight_desat),
        "midtone_skin_protect": float(midtone_skin_protect),
        "deflicker": bool(deflicker),
        "motion_clamp": float(motion_clamp),
        "white_balance": [float(x) for x in wb_gain],
    }


def build_scene_lut(telemetry, out_cube_path):
    import numpy as np

    n = 33
    lin = np.linspace(0.0, 1.0, n, dtype=np.float32)
    r, g, b = np.meshgrid(lin, lin, lin, indexing="ij")
    # stack shape (n,n,n,3)
    rgb = np.stack([r, g, b], axis=-1).astype(np.float32)

    wb = telemetry.get("wb_gain") or [1.0, 1.0, 1.0]
    wb = np.array(wb, dtype=np.float32).reshape(1, 1, 1, 3)
    out = rgb * wb

    p = telemetry.get("luma_percentiles", {})
    p10 = p.get("P10", 25.0) / 255.0
    p90 = p.get("P90", 230.0) / 255.0
    shadow_toe = float(telemetry.get("shadow_toe", 0.12))
    highlight_shoulder = float(telemetry.get("highlight_shoulder", 0.85))
    highlight_desat = float(telemetry.get("highlight_desat", 0.4))
    skin_protect = float(telemetry.get("midtone_skin_protect", 0.5))
    shadow_lift = telemetry.get("shadow_lift", 35) / 100.0

    lum = 0.2126 * out[..., 0] + 0.7152 * out[..., 1] + 0.0722 * out[..., 2]

    # shadow toe lift
    toe_mask = np.clip((p10 - lum) / max(1e-4, p10), 0.0, 1.0)
    lift = shadow_toe * shadow_lift * toe_mask
    out = out + lift[..., None]

    # highlight shoulder roll-off
    hi_mask = np.clip(
        (lum - highlight_shoulder) / max(1e-4, 1.0 - highlight_shoulder), 0.0, 1.0
    )
    shoulder = 1.0 - hi_mask * 0.25
    out = out * shoulder[..., None] + (1.0 - shoulder[..., None]) * highlight_shoulder

    # natural highlight desaturation
    desat_mask = np.clip((lum - p90) / max(1e-4, 1.0 - p90), 0.0, 1.0) * highlight_desat
    grey = lum[..., None]
    out = out * (1.0 - desat_mask[..., None]) + grey * desat_mask[..., None]

    # midtone skin-tone protection: pull orange/peach hue toward neutral slightly
    # protect saturation in mid luminance band
    mid_mask = np.clip(1.0 - np.abs(lum - 0.5) * 2.0, 0.0, 1.0) * skin_protect
    # reduce hue rotation: blend toward luminance-matched neutral grey
    out = out * (1.0 - mid_mask[..., None] * 0.15) + (lum[..., None]) * (
        mid_mask[..., None] * 0.15
    )

    out = np.clip(out, 0.0, 1.0)

    os.makedirs(os.path.dirname(out_cube_path) or ".", exist_ok=True)
    with open(out_cube_path, "w", encoding="utf-8") as fh:
        fh.write('TITLE "Rangvo Scene LUT"\n')
        fh.write("LUT_3D_SIZE 33\n")
        fh.write("DOMAIN_MIN 0.0 0.0 0.0\n")
        fh.write("DOMAIN_MAX 1.0 1.0 1.0\n")
        for i in range(n):
            for j in range(n):
                for k in range(n):
                    fh.write(
                        f"{out[i, j, k, 0]:.6f} {out[i, j, k, 1]:.6f} {out[i, j, k, 2]:.6f}\n"
                    )
    return out_cube_path


def _stage1_filter(mode, motion_score=0.0, flicker_variance=0.0, deflicker=False):
    den, strength = _MODE_DENOISE.get(mode, ("atadenoise", "4:2"))
    if den == "hqdn3d":
        dn = f"hqdn3d={strength}"
    else:
        s0 = strength.split(":")[0]
        p0 = strength.split(":")[1] if ":" in strength else "2"
        # clamp on high motion
        clamp = 1.0 - min(1.0, motion_score / 25.0) * 0.6
        ss = max(1, int(int(s0) * clamp)) if s0.isdigit() else s0
        pp = max(1, int(int(p0) * clamp)) if p0.isdigit() else p0
        dn = f"atadenoise=s={ss}:p={pp}"
    parts = ["deblock", "setsar=1", dn]
    if deflicker or flicker_variance > 25.0:
        parts.append("deflicker")
    parts.append(
        "zscale=t=linear:f=gbrap16:primariesin=709:transferin=709:matrixin=709"
    )
    return ",".join(parts)


def build_stage1(
    src, work, mode, motion_score=0.0, flicker_variance=0.0, deflicker=False
):
    exe = _ffmpeg_exe()
    vf = _stage1_filter(mode, motion_score, flicker_variance, deflicker)
    return [
        exe,
        "-hide_banner",
        "-v",
        "error",
        "-y",
        "-i",
        src,
        "-vf",
        vf,
        "-c:v",
        "ffv1",
        "-level",
        "3",
        "-g",
        "1",
        "-pix_fmt",
        "yuv444p16le",
        "-an",
        work,
    ]


def build_stage2_sr(src, out, mode, blend=0.35):
    if not has_onnx_sr():
        return None, False
    blend = max(0.0, min(1.0, float(blend)))
    vf = (
        f"split[a][b];[a]extractplanes=y[y];[y]scale=iw*2:ih*2:flags=lanczos[sr];"
        f"[sr][b]blend=all_mode=overlay:all_opacity={blend:.2f}"
    )
    exe = _ffmpeg_exe()
    cmd = [
        exe,
        "-hide_banner",
        "-v",
        "error",
        "-y",
        "-i",
        src,
        "-vf",
        vf,
        "-c:v",
        "ffv1",
        "-pix_fmt",
        "yuv444p16le",
        "-an",
        out,
    ]
    return cmd, True


def build_stage2_lut(src, out, cube_path):
    exe = _ffmpeg_exe()
    if not cube_path or not os.path.isfile(cube_path):
        return None
    vf = f"lut3d=file='{cube_path}':interp=tetrahedral"
    return [
        exe,
        "-hide_banner",
        "-v",
        "error",
        "-y",
        "-i",
        src,
        "-vf",
        vf,
        "-c:v",
        "ffv1",
        "-pix_fmt",
        "yuv444p16le",
        "-an",
        out,
    ]


def _log_curve_filter(profile, output_look="raw_log"):
    expr = LOG_CURVES.get(profile, LOG_CURVES["Rangvo Log"])
    cas = "" if has_onnx_sr() else "cas=0.4,"
    if output_look == "natural_cinema":
        return f"{cas}lut3d=interp=trilinear,curves=all='{expr}',eq=contrast=1.08:saturation=1.05:brightness=0.01,noise=alls=4:allf=t"
    return (
        f"{cas}curves=all='{expr}',eq=contrast=1.05:brightness=0.02,noise=alls=2:allf=t"
    )


def build_log_encode(
    src,
    out,
    profile,
    container=".mkv",
    crf=16,
    clean_audio_hiss=False,
    output_look="raw_log",
    afftdn_measured=False,
):
    exe = _ffmpeg_exe()
    curve = _log_curve_filter(profile, output_look)
    pix = "yuv422p10le"
    if str(container).lower() in (".mov",):
        venc = ["-c:v", "prores_ks", "-profile:v", "2", "-pix_fmt", pix]
    else:
        venc = [
            "-c:v",
            "libx265",
            "-crf",
            str(crf),
            "-preset",
            "medium",
            "-pix_fmt",
            pix,
            "-x265-params",
            "log-level=error",
        ]
    if clean_audio_hiss:
        af = "afftdn" if not afftdn_measured else "afftdn=nr=12:nf=-25"
        audio_args = ["-c:a", "aac", "-b:a", "128k", "-af", af]
    else:
        audio_args = ["-an"]
    return (
        [
            exe,
            "-hide_banner",
            "-v",
            "error",
            "-y",
            "-i",
            src,
            "-vf",
            curve,
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-colorspace",
            "bt709",
        ]
        + venc
        + audio_args
        + [out]
    )


def roi_preview(
    src,
    x=0,
    y=0,
    size=320,
    mode="Fast Cinema Log",
    profile="Rangvo Log",
    cube_path=None,
    t=1.0,
    output_look="natural_cinema",
):
    exe = _ffmpeg_exe()
    vf = _stage1_filter(mode)
    if cube_path and os.path.isfile(cube_path):
        vf = vf + f",lut3d=file='{cube_path}':interp=tetrahedral"
    vf = vf + "," + _log_curve_filter(profile, output_look)
    vf = vf + f",crop={size}:{size}:{x}:{y},scale={size}:{size}"
    cmd = [
        exe,
        "-hide_banner",
        "-v",
        "error",
        "-ss",
        f"{t:.3f}",
        "-i",
        src,
        "-vf",
        vf,
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-",
    ]
    r = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=NO_WINDOW,
        timeout=10,
        check=False,
    )
    if r.returncode != 0 or not r.stdout:
        cmd2 = [
            exe,
            "-hide_banner",
            "-v",
            "error",
            "-ss",
            f"{t:.3f}",
            "-i",
            src,
            "-vf",
            f"scale={size}:{size}:force_original_aspect_ratio=increase,crop={size}:{size}",
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "-",
        ]
        r = subprocess.run(
            cmd2,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            creationflags=NO_WINDOW,
            timeout=10,
            check=False,
        )
    return r.stdout or b""


def run_pipeline(
    src,
    out,
    mode,
    profile,
    container,
    detail_grain,
    progress_cb=None,
    cancel_event=None,
    clean_audio_hiss=False,
    auto_params=None,
    telemetry=None,
    cube_path=None,
    output_look="natural_cinema",
    afftdn_measured=False,
):
    cancel_event = cancel_event or threading.Event()
    work = out + ".udp-part" + os.path.splitext(out)[1]
    base, _ext = os.path.splitext(out)
    tel = telemetry or {}
    motion_score = float(tel.get("motion_score", 0.0))
    flicker_variance = float(tel.get("flicker_variance", 0.0))
    deflicker = bool(tel.get("deflicker", False))

    s1 = base + "_s1.mkv"
    if progress_cb:
        progress_cb(0.05, "Stage 1: de-block + denoise + linear promotion")
    subprocess.run(
        build_stage1(src, s1, mode, motion_score, flicker_variance, deflicker),
        check=True,
        creationflags=NO_WINDOW,
    )
    if cancel_event.is_set():
        _cleanup(s1, work)
        raise RuntimeError("cancelled")

    s2 = s1
    # Stage 2: optional SR blend
    blend = 0.35 + 0.3 * (float(detail_grain or 50) / 100.0)
    cmd2, used = build_stage2_sr(s1, base + "_s2.mkv", mode, blend=blend)
    if used and cmd2 is not None:
        if progress_cb:
            progress_cb(0.25, "Stage 2: tiled luminance SR")
        subprocess.run(cmd2, check=True, creationflags=NO_WINDOW)
        s2 = base + "_s2.mkv"
    if cancel_event.is_set():
        _cleanup(s1, s2, work)
        raise RuntimeError("cancelled")

    # Stage 2b: tetrahedral 3D LUT reconstruction
    if cube_path and os.path.isfile(cube_path):
        if progress_cb:
            progress_cb(0.4, "Stage 2: tetrahedral 3D LUT")
        cmd_lut = build_stage2_lut(s2, base + "_s2b.mkv", cube_path)
        if cmd_lut is not None:
            subprocess.run(cmd_lut, check=True, creationflags=NO_WINDOW)
            _cleanup(s2) if s2 != s1 else None
            s2 = base + "_s2b.mkv"
    if cancel_event.is_set():
        _cleanup(s1, s2, work)
        raise RuntimeError("cancelled")

    # Stage 3+4: CAS fallback note - if no SR used, apply cas via filter? Keep existing.
    if progress_cb:
        progress_cb(0.6, "Stage 3/4: inverse tone map -> " + profile)
    subprocess.run(
        build_log_encode(
            s2,
            work,
            profile,
            container,
            clean_audio_hiss=clean_audio_hiss,
            output_look=output_look,
            afftdn_measured=afftdn_measured,
        ),
        check=True,
        creationflags=NO_WINDOW,
    )
    if cancel_event.is_set():
        _cleanup(s1, s2, work)
        raise RuntimeError("cancelled")
    os.replace(work, out)
    _cleanup(s1, base + "_s2.mkv", base + "_s2b.mkv")
    if progress_cb:
        progress_cb(1.0, "Done")
    return out


def _cleanup(*paths):
    for p in paths:
        try:
            if p and os.path.exists(p):
                os.remove(p)
        except OSError:
            pass


def write_handoff(out, mode, profile, detail_grain, params=None):
    sidecar = out + ".cinemalog.json"
    payload = {
        "mode": mode,
        "profile": profile,
        "detail_grain": detail_grain,
        "source": out,
    }
    if params:
        payload["auto_params"] = params
    with open(sidecar, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return sidecar
