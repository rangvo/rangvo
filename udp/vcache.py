"""Speed for the video editor (Phase 58): proxy clips, the render cache, graphics-card decoding and optical-flow
slow motion. No widgets here (udp/gui/video_editor.py is the screen; udp/vcomp.py paints with what is here).

* Proxies – a small copy of a big video (H.264, 360 / 540 / 720 lines, a keyframe every 12 frames so jumping
  around is quick, no sound) made once into the editor's data folder. With "Use proxies" on, the monitor reads the
  copy; the export always reads the original, so nothing is lost.
* Render cache – parts of the timeline that are heavy to paint (layers, colour, transitions, titles, speed) are
  painted once into short video files, 2 seconds each, named by a fingerprint of everything that is in them. The
  monitor plays such a part from its file; any change to what is in a part gives it a new fingerprint, so an old
  file is simply not used again (the oldest are deleted when the cache grows past its limit).
* Graphics card – PyAV decodes with D3D11VA / CUDA / DXVA2 / QSV … when this PC has one that works (it is tried on a
  small video first; otherwise the processor decodes, as before).
* Optical flow – slow motion with new in-between frames: the motion between two frames is measured (OpenCV's DIS
  optical flow, on a smaller copy) and both frames are moved part of the way along it and mixed.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import asdict

from . import vedit as ve
from .tools import ffmpeg_exe
from .vkeep import into_place

log = logging.getLogger(__name__)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

BASE = ""                                  # the editor's data folder (set by the screen); else the temp folder
PROXY_SIZES = {360: "360 lines (smallest, fastest)", 540: "540 lines", 720: "720 lines (sharper)"}
AUTO_PROXY_ABOVE = 1080                    # "make proxies for big videos": the short side bigger than this
SEG_SECONDS = 2.0                          # render cache: one file per 2 seconds of timeline
CACHE_HEIGHT = 720                         # render cache: pictures this tall at most
CACHE_LIMIT = 6 * 1024 ** 3                # render cache: the oldest files go when it is bigger than this
CACHE_VERSION = 1                          # (changes when the way parts are painted changes)
HW_PREFERRED = ("d3d11va", "cuda", "dxva2", "qsv", "videotoolbox", "vaapi")
READ_BLOCK = 256 * 1024                    # (Phase 137) read from the file in pieces of this size
HW = ""                                    # graphics-card decoding in use ("" = the processor)


class Stopped(Exception):
    pass


def _spawn(cmd: list[str], **kw):
    """subprocess.Popen without a console window, the garbage collector off while the child starts (decoders may
    be open in this process – see tools.popen). Phase 137: below everything else in priority – a proxy or a render being
    made never makes the playing picture stumble."""
    import gc
    was = gc.isenabled()
    gc.disable()
    try:
        return subprocess.Popen(cmd, creationflags=NO_WINDOW | (0x00004000 if os.name == "nt" else 0), **kw)
    finally:
        if was:
            gc.enable()


def _base() -> str:
    return BASE or os.path.join(tempfile.gettempdir(), "udp_video_editor")


def proxy_dir() -> str:
    return os.path.join(_base(), "proxies")


def render_dir() -> str:
    return os.path.join(_base(), "render")


def _ident(path: str) -> str:
    """The file as it is now (path, size, time) – a changed file gets a new proxy."""
    st = os.stat(path)
    return hashlib.sha1(f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", "replace")
                        ).hexdigest()[:20]


# ------------------------------------------------------------------ proxies
def stored_size(m: ve.Media) -> tuple[int, int]:
    """The picture's size as stored in the file (a phone video's width / height are kept as shown, turned)."""
    w, h = int(m.width or 0), int(m.height or 0)
    return (h, w) if m.rotate in (90, 270) else (w, h)


def needs_proxy(m: ve.Media, height: int) -> bool:
    """A video whose short side is bigger than the proxy size (smaller ones are quick enough as they are)."""
    if m.kind != "video" or not m.has_video or m.generated:
        return False
    w, h = stored_size(m)
    return min(w, h) > height


def proxy_target(m: ve.Media, height: int) -> tuple[int, int]:
    """The proxy's size: its short side `height` lines, the shape kept, both even."""
    w, h = stored_size(m)
    if w <= 0 or h <= 0:
        return (0, height)
    k = height / min(w, h)
    return max(2, int(round(w * k / 2)) * 2), max(2, int(round(h * k / 2)) * 2)


def proxy_path(path: str, height: int) -> str:
    return os.path.join(proxy_dir(), f"{_ident(path)}_{int(height)}.mp4")


_have: dict = {}


def have_proxy(path: str, height: int) -> str | None:
    """The proxy made for this file at this size, if there is one."""
    try:
        p = proxy_path(path, height)
    except OSError:
        return None
    hit = _have.get(p)
    if hit and os.path.exists(p):
        return p
    if os.path.exists(p):
        _have[p] = True
        return p
    _have.pop(p, None)
    return None


def _run_ffmpeg(args: list[str], total: float, progress, stop) -> None:
    """FFmpeg with its progress read (out_time) – progress(0…1); stop: a threading.Event."""
    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError("FFmpeg not found – run setup.bat again")
    proc = _spawn([exe, "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", *args],
                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    err: list[bytes] = []
    t = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)
    t.start()
    try:
        for line in proc.stdout:
            if stop is not None and stop.is_set():
                proc.kill()
                raise Stopped()
            m = re.match(rb"out_time_us=(\d+)", line)
            if m and total > 0 and progress:
                progress(min(1.0, int(m.group(1)) / 1e6 / total))
        proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    t.join(5)
    if proc.returncode != 0:
        if stop is not None and stop.is_set():
            raise Stopped()
        raise RuntimeError((b"".join(err).decode("utf-8", "replace").strip().splitlines() or ["FFmpeg failed"])[-1])


def make_proxy(m: ve.Media, height: int, progress=None, stop=None) -> str:
    """Make the proxy (if it isn't there): the stored picture (not turned – the editor turns it, as the original),
    `height` lines on its short side, the frames at their own times."""
    out = proxy_path(m.path, height)
    if os.path.exists(out):
        return out
    os.makedirs(proxy_dir(), exist_ok=True)
    w, h = proxy_target(m, height)
    tmp = out[:-4] + f".{os.getpid()}.{threading.get_ident()}.part.mp4"
    try:
        _run_ffmpeg(["-noautorotate", "-i", m.path, "-map", "0:v:0", "-an", "-sn", "-dn",
                     "-vf", f"scale={w}:{h}:flags=bicubic,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                     "-crf", "26", "-g", "12", "-bf", "0", "-fps_mode", "passthrough", "-movflags", "+faststart",
                     tmp], m.duration, progress, stop)
        into_place(tmp, out)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    _have[out] = True
    return out


def delete_proxy(path: str) -> int:
    """Delete this file's proxies (every size); how many."""
    n = 0
    try:
        ident = _ident(path)
    except OSError:
        return 0
    d = proxy_dir()
    _let_go(d)
    for f in os.listdir(d) if os.path.isdir(d) else []:
        if f.startswith(ident + "_"):
            try:
                os.remove(os.path.join(d, f))
                n += 1
            except OSError:
                pass
    _have.clear()
    return n


# ------------------------------------------------------------------ disk use
def folder_size(d: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(d):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def clear_folder(d: str) -> int:
    """Delete the folder's files (the folder stays); how many bytes were freed."""
    freed = 0
    if not os.path.isdir(d):
        return 0
    _let_go(d)
    for f in os.listdir(d):
        p = os.path.join(d, f)
        try:
            if os.path.isfile(p):
                freed += os.path.getsize(p)
                os.remove(p)
        except OSError:
            pass
    _have.clear()
    return freed


def _let_go(folder: str) -> None:
    """Phase 137: nobody in Rangvo (the monitor, a painter) keeps a file in this folder open – Windows doesn't delete an
    open file (deleting a proxy or the cache said "0 deleted")."""
    from . import vcomp
    vcomp.release(folder)


def human(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


# ------------------------------------------------------------------ the render cache
def seg_frames(fps: float) -> int:
    """Frames in one part of the cache."""
    return max(1, int(round(SEG_SECONDS * fps)))


def seg_of(p: ve.Project, t: float) -> int:
    """The part of the timeline time t is in (by the frame on screen at t)."""
    return int(math.floor(max(0.0, t) * p.fps + 1e-6)) // seg_frames(p.fps)


def seg_span(p: ve.Project, i: int) -> tuple[float, float, int, int]:
    """(start, end, first frame, frames) of part i – cut at the timeline's end."""
    n = seg_frames(p.fps)
    k0 = i * n
    last = int(math.ceil(p.duration() * p.fps - 1e-6))
    k1 = min(k0 + n, max(k0, last))
    return k0 / p.fps, k1 / p.fps, k0, k1 - k0


def cache_size(p: ve.Project) -> tuple[int, int]:
    """The size parts are painted at: the project's shape, at most CACHE_HEIGHT lines."""
    h = min(p.height, CACHE_HEIGHT)
    w = int(round(p.width * h / max(1, p.height)))
    return w + w % 2, h + h % 2


def _media_sig(m: ve.Media) -> dict:
    d = {"path": m.path, "kind": m.kind, "rotate": m.rotate, "w": m.width, "h": m.height}
    if not m.generated:
        try:
            st = os.stat(m.path)
            d["file"] = [st.st_size, st.st_mtime_ns]
        except OSError:
            d["file"] = None
    return d


def _contributes(p: ve.Project, c: ve.Clip, a: float, b: float, longest: float | None = None) -> bool:
    pre = float(c.trans.get("dur", 0.0)) if c.trans else 0.0
    if longest is not None:                          # (Phase 137: the clip after is looked for only where it matters)
        if c.start - pre >= b + 1e-6 or c.end + longest <= a - 1e-6:
            return False
        if c.end > a - 1e-6:
            return True
    nxt = p.next_adjacent(c)
    post = float(nxt.trans.get("dur", 0.0)) if nxt is not None and nxt.trans else 0.0
    return c.start - pre < b + 1e-6 and c.end + post > a - 1e-6


def seg_key(p: ve.Project, i: int) -> str:
    """The fingerprint of everything that is painted in part i: the clips that show in it (all their settings and
    their files as they are now), the tracks they are on, the project's size and rate."""
    a, b, k0, n = seg_span(p, i)
    tracks = [(t.id, t.muted) for t in p.tracks_of("video")]
    clips = []
    shown = {t.id for t in p.tracks if t.kind == "video" and not t.muted}
    longest = max((float(c.trans.get("dur", 0.0)) for c in p.clips if c.trans), default=0.0)
    for c in p.clips:
        if c.track not in shown or not _contributes(p, c, a, b, longest):
            continue
        cd = asdict(c)
        cd.pop("id", None)
        cd.pop("link", None)
        cd.pop("gain_db", None)
        for k in ("pan", "channels", "afx", "vol_keys", "fade_in", "fade_out", "keep_pitch"):
            cd.pop(k, None)                          # (sound only – they don't change the picture)
        cd.pop("look_group", None)
        cd["grade"] = g = p.grade_of(c)              # (with its group's and the film's colour)
        for lut in [x["lut"] for x in g.get("steps") or [g] if x.get("lut")]:
            try:
                cd["lut_file"] = [*cd.get("lut_file", []), os.path.getsize(lut), os.stat(lut).st_mtime_ns]
            except OSError:
                cd["lut_file"] = [*cd.get("lut_file", []), None]
        cd["media"] = _media_sig(p.media_of(c))
        clips.append(cd)
    clips.sort(key=lambda d: (d["track"], d["start"]))
    body = json.dumps({"v": CACHE_VERSION, "size": [p.width, p.height], "fps": p.fps, "cache": cache_size(p),
                       "tracks": tracks, "frames": [k0, n], "clips": clips}, sort_keys=True, default=str)
    return hashlib.sha1(body.encode("utf-8", "replace")).hexdigest()[:24]


def seg_path(key: str) -> str:
    return os.path.join(render_dir(), f"{key}.mp4")


def heavy(p: ve.Project, i: int) -> bool:
    """Part i needs the compositor's work (layers, colour, titles, transitions, speed …)."""
    a, b, _k0, n = seg_span(p, i)
    return n > 0 and p.needs_layering(a, b)


def segments(p: ve.Project, a: float = 0.0, b: float | None = None) -> list[int]:
    b = p.duration() if b is None else b
    if b <= a:
        return []
    return list(range(seg_of(p, a), seg_of(p, max(a, b - 1e-6)) + 1))


def cached(p: ve.Project, i: int) -> str | None:
    f = seg_path(seg_key(p, i))
    return f if os.path.exists(f) else None


def render_segments(p: ve.Project, idxs: list[int], stop=None, progress=None) -> int:
    """Paint these parts into the cache (the ones not there yet); how many were made. progress(done, total)."""
    from . import vcomp
    todo = []
    for i in idxs:
        if seg_span(p, i)[3] > 0 and not cached(p, i):
            todo.append(i)
    if not todo:
        return 0
    from . import vhelper
    if vhelper.enabled():                                    # (Phase 137: a decoder's crash doesn't reach Rangvo)
        return vhelper.run_job("render_segments", {"p": p, "idxs": todo}, stop, progress)
    os.makedirs(render_dir(), exist_ok=True)
    w, h = cache_size(p)
    comp = vcomp.Compositor()
    exe = ffmpeg_exe()
    made = 0
    try:
        for n_done, i in enumerate(todo):
            if stop is not None and stop.is_set():
                raise Stopped()
            a, _b, k0, n = seg_span(p, i)
            out = seg_path(seg_key(p, i))
            tmp = out[:-4] + f".{os.getpid()}.{threading.get_ident()}.part.mp4"   # (one per job)
            proc = _spawn([exe, "-hide_banner", "-nostdin", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgra",
                          "-s", f"{w}x{h}", "-framerate", f"{p.fps}", "-i", "pipe:0",
                          "-vf", "scale=in_range=pc:out_range=tv:out_color_matrix=bt709,format=yuv420p",
                          "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-g", "15", "-bf", "0",
                          "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                           "-color_range", "tv", tmp], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            ok = False
            try:
                for j in range(n):
                    if stop is not None and stop.is_set():
                        raise Stopped()
                    img = comp.render(p, (k0 + j) / p.fps, w, h, best=True)
                    proc.stdin.write(img.constBits())
                    if progress:
                        progress(n_done + (j + 1) / n, len(todo))
                proc.stdin.close()
                proc.wait()
                ok = proc.returncode == 0
                if not ok:
                    log.warning("render cache: %s", proc.stderr.read().decode("utf-8", "replace")[-300:])
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                if ok:
                    into_place(tmp, out)
                    made += 1
                elif os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
    finally:
        comp.close()
        trim_cache()
    return made


def trim_cache(limit: int = CACHE_LIMIT) -> int:
    """Delete the oldest render-cache files while it is bigger than `limit`; bytes freed."""
    d = render_dir()
    if not os.path.isdir(d):
        return 0
    files = []
    for f in os.listdir(d):
        path = os.path.join(d, f)
        try:
            st = os.stat(path)
            files.append((st.st_atime if st.st_atime > st.st_mtime else st.st_mtime, st.st_size, path))
        except OSError:
            pass
    total = sum(s for _t, s, _p in files)
    freed = 0
    if total > limit:
        _let_go(d)
    for _t, size, path in sorted(files):
        if total <= limit:
            break
        try:
            os.remove(path)
            total -= size
            freed += size
        except OSError:
            pass
    return freed


# ------------------------------------------------------------------ graphics-card decoding
def hw_types() -> list[str]:
    """The decoding devices PyAV's FFmpeg knows (in the order they are tried)."""
    try:
        from av.codec.hwaccel import hwdevices_available
        have = set(hwdevices_available())
    except Exception:  # noqa: BLE001
        return []
    return [t for t in HW_PREFERRED if t in have]


_probe: dict = {}


def hw_probe(sample: str | None = None) -> str:
    """The first device type that really decodes on this PC ("" = none) – tried on a small H.264 video."""
    if "result" in _probe:
        return _probe["result"]
    from . import vhelper
    if vhelper.enabled() and sample is None:                 # (Phase 137: a graphics driver can crash too)
        try:
            _probe["result"] = vhelper.run_job("hw_probe", {})
        except Exception as e:  # noqa: BLE001
            log.info("hw probe: %s", e)
            _probe["result"] = ""
        return _probe["result"]
    types = hw_types()
    found = ""
    if types:
        tmp = None
        try:
            if sample is None:
                fd, tmp = tempfile.mkstemp(suffix=".mp4")
                os.close(fd)
                r = subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i",
                                    "testsrc2=s=640x360:r=25:d=0.4", "-c:v", "libx264", "-pix_fmt", "yuv420p", tmp],
                                   capture_output=True, creationflags=NO_WINDOW, timeout=60)
                if r.returncode != 0:
                    raise RuntimeError("no sample")
                sample = tmp
            import av
            from av.codec.hwaccel import HWAccel
            for t in types:
                try:
                    c = av.open(sample, hwaccel=HWAccel(t, allow_software_fallback=False))
                    try:
                        s = c.streams.video[0]
                        f = next(c.decode(s))
                        if f is not None and getattr(s.codec_context, "is_hwaccel", False):
                            found = t
                    finally:
                        c.close()
                except Exception as e:  # noqa: BLE001
                    log.debug("hw %s: %s", t, e)
                if found:
                    break
        except Exception as e:  # noqa: BLE001
            log.debug("hw probe: %s", e)
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    _probe["result"] = found
    return found


def shared_file(path: str):
    """The file opened for reading so that it can still be moved, renamed or deleted meanwhile (Phase 137). FFmpeg opens
    files without that permission, and Windows then refuses: "the file is in use"."""
    if os.name != "nt":
        return os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb", buffering=0)
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE)
    full = os.path.abspath(path)
    if len(full) > 240 and not full.startswith("\\\\"):
        full = "\\\\?\\" + full
    # GENERIC_READ, FILE_SHARE_READ | WRITE | DELETE, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    h = k32.CreateFileW(full, 0x80000000, 0x7, None, 3, 0x80, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY), "rb", buffering=0)


def open_shared(path: str, safe: bool = False):
    """(the video, the file it reads from) – the file stays free to be moved or deleted (Phase 137), decoded with the
    graphics card when that is switched on. safe: the plainest way, for a file that has crashed a decoder."""
    import av
    f = None
    try:
        f = shared_file(path)
        if HW and not safe:
            try:
                from av.codec.hwaccel import HWAccel
                return av.open(f, hwaccel=HWAccel(HW, allow_software_fallback=True), buffer_size=READ_BLOCK), f
            except Exception as e:  # noqa: BLE001
                log.debug("hw open %s: %s", HW, e)
                f.seek(0)
        return av.open(f, buffer_size=READ_BLOCK), f
    except Exception as e:  # noqa: BLE001  (a kind of file FFmpeg must open itself – by its name, as before)
        log.debug("shared open: %s", e)
        if f is not None:
            f.close()
    return (av.open(path) if safe else open_video(path)), None


def open_video(path: str):
    """av.open with graphics-card decoding when it is switched on (HW) – falling back to the processor."""
    import av
    if HW:
        try:
            from av.codec.hwaccel import HWAccel
            return av.open(path, hwaccel=HWAccel(HW, allow_software_fallback=True))
        except Exception as e:  # noqa: BLE001
            log.debug("hw open %s: %s", HW, e)
    return av.open(path)


# ------------------------------------------------------------------ optical flow
class FlowMemo:
    """The motion between the last pair of frames (both ways) and the pixel grid, kept while the same pair is used."""

    def __init__(self):
        self.key = None
        self.flows = None
        self.grid = None
        self._dis = None

    def dis(self):
        if self._dis is None:
            import cv2
            self._dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        return self._dis


def qimage_array(img):
    """A QImage (32-bit) as a numpy array h × w × 4 (BGRA, a copy)."""
    import numpy as np
    from PySide6.QtGui import QImage
    if img.format() not in (QImage.Format_RGB32, QImage.Format_ARGB32, QImage.Format_ARGB32_Premultiplied):
        img = img.convertToFormat(QImage.Format_RGB32)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    a = np.frombuffer(img.constBits(), np.uint8, count=bpl * h).reshape(h, bpl)[:, : w * 4]
    return a.reshape(h, w, 4).copy()


def array_qimage(a):
    from PySide6.QtGui import QImage
    import numpy as np
    a = np.ascontiguousarray(a)
    h, w = a.shape[:2]
    return QImage(a.data, w, h, w * 4, QImage.Format_RGB32).copy()


FLOW_WIDTH = 640                         # the motion is measured on a copy this wide (then scaled up)


def interpolate(img0, img1, frac: float, memo: FlowMemo, key) -> object:
    """The picture `frac` (0–1) of the way from img0 to img1, by their motion (optical flow): each pixel is fetched
    from where it was in img0 and where it will be in img1, and the two are mixed."""
    import cv2
    import numpy as np
    a0, a1 = qimage_array(img0), qimage_array(img1)
    h, w = a0.shape[:2]
    if a1.shape != a0.shape:
        a1 = cv2.resize(a1, (w, h))
    if memo.key != key or memo.flows is None:
        sc = min(1.0, FLOW_WIDTH / max(1, w))
        sw, sh = max(8, int(w * sc)), max(8, int(h * sc))
        g0 = cv2.cvtColor(cv2.resize(a0, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGRA2GRAY)
        g1 = cv2.cvtColor(cv2.resize(a1, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGRA2GRAY)
        dis = memo.dis()
        f01 = dis.calc(g0, g1, None)
        f10 = dis.calc(g1, g0, None)
        if (sw, sh) != (w, h):
            f01 = cv2.resize(f01, (w, h), interpolation=cv2.INTER_LINEAR) * np.float32(w / sw)
            f10 = cv2.resize(f10, (w, h), interpolation=cv2.INTER_LINEAR) * np.float32(w / sw)
        memo.key, memo.flows = key, (f01, f10)
    f01, f10 = memo.flows
    if memo.grid is None or memo.grid[0].shape != (h, w):
        gx, gy = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
        memo.grid = (gx, gy)
    gx, gy = memo.grid
    t = np.float32(frac)
    w0 = cv2.remap(a0, gx - t * f01[..., 0], gy - t * f01[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    w1 = cv2.remap(a1, gx - (1 - t) * f10[..., 0], gy - (1 - t) * f10[..., 1], cv2.INTER_LINEAR,
                   borderMode=cv2.BORDER_REPLICATE)
    out = cv2.addWeighted(w0, float(1 - frac), w1, float(frac), 0)
    out[..., 3] = 255
    return array_qimage(out)


def flow_available() -> bool:
    try:
        import cv2
        return hasattr(cv2, "DISOpticalFlow_create")
    except Exception:  # noqa: BLE001
        return False


def touch(path: str) -> None:
    """Mark a cache file as just used (the oldest unused ones go first)."""
    try:
        now = time.time()
        os.utime(path, (now, os.stat(path).st_mtime))
    except OSError:
        pass
