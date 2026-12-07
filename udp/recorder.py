"""Screen recorder (FFmpeg): full screen, a selected area or one window, with microphone,
system audio ("Stereo Mix" or a virtual cable) and an optional webcam picture-in-picture.

Recording goes to a crash-safe .mkv first; Stop finishes it cleanly and turns it into an .mp4.
Windows capture uses GDI grab (works everywhere, typical up to 60 fps; 120 fps needs a fast PC).

Phase 66 – **click highlights**: while recording, the mouse buttons are watched (polled every 10 ms – no hook into
other programs, nothing typed is seen); on Stop a ring that grows and fades is drawn where each click was (yellow =
left, blue = right, green = middle) while the .mkv becomes the .mp4 (that needs one encoding pass – the GPU when
there is one). If that pass fails, the recording is kept without the rings.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

from .config import Settings
from .converter import _video_encoder, available_gpu_encoders
from .system import NO_WINDOW
from .tools import ffmpeg_exe
from .utils import unique_path

log = logging.getLogger(__name__)
IS_WIN = sys.platform == "win32"


@dataclass
class RecordOptions:
    area: str = "screen"                      # screen | region | window
    region: tuple[int, int, int, int] | None = None     # x, y, w, h (physical pixels)
    window_title: str = ""
    fps: int = 30
    show_cursor: bool = True
    mic: str = ""                             # DirectShow audio device name
    system_audio: str = ""                    # e.g. "Stereo Mix (Realtek(R) Audio)"
    webcam: str = ""                          # DirectShow video device name
    quality: str = "high"                     # high | medium | small
    output_dir: str = ""
    click_highlights: bool = False            # Phase 66: rings where the mouse is clicked
    test_source: list[str] = field(default_factory=list)   # tests: replaces the screen input


def list_devices() -> tuple[list[str], list[str]]:
    """(video devices, audio devices) that FFmpeg can record on Windows (DirectShow)."""
    if not IS_WIN or not ffmpeg_exe():
        return [], []
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=NO_WINDOW)
    video, audio = [], []
    for line in r.stderr.splitlines():
        m = re.search(r'"([^"]+)"\s+\((video|audio)\)', line)
        if m:
            (video if m.group(2) == "video" else audio).append(m.group(1))
    return video, audio


def list_windows() -> list[str]:
    """Titles of visible top-level windows (Windows only)."""
    if not IS_WIN:
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    titles: list[str] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                t = buf.value.strip()
                if t and t not in titles and t not in ("Program Manager",):
                    titles.append(t)
        return True

    user32.EnumWindows(cb, 0)
    return titles


def build_command(o: RecordOptions, out_path: str, settings: Settings) -> list[str]:
    ff = ffmpeg_exe()
    if not ff:
        raise RuntimeError("FFmpeg not found – run setup.bat")
    cmd = [ff, "-hide_banner", "-y", "-loglevel", "error", "-thread_queue_size", "1024"]
    # video source
    if o.test_source:
        cmd += o.test_source
    elif IS_WIN:
        cmd += ["-f", "gdigrab", "-framerate", str(o.fps), "-draw_mouse", "1" if o.show_cursor else "0"]
        if o.area == "region" and o.region:
            x, y, w, h = o.region
            w, h = w - w % 2, h - h % 2
            cmd += ["-offset_x", str(x), "-offset_y", str(y), "-video_size", f"{w}x{h}", "-i", "desktop"]
        elif o.area == "window" and o.window_title:
            cmd += ["-i", f"title={o.window_title}"]
        else:
            cmd += ["-i", "desktop"]
    else:
        raise RuntimeError("Screen recording is available on Windows")
    n_inputs = 1
    audio_inputs = []
    for dev in (o.mic, o.system_audio):
        if dev:
            cmd += ["-thread_queue_size", "1024", "-f", "dshow", "-i", f"audio={dev}"]
            audio_inputs.append(n_inputs)
            n_inputs += 1
    cam_index = None
    if o.webcam:
        cmd += ["-thread_queue_size", "1024", "-f", "dshow", "-i", f"video={o.webcam}"]
        cam_index = n_inputs
        n_inputs += 1
    # filters
    graph = ["[0:v]scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[scr]"]
    vlabel = "[scr]"
    if cam_index is not None:
        graph.append(f"[{cam_index}:v]scale=iw*0.22:-2[cam]")
        graph.append("[scr][cam]overlay=W-w-24:H-h-24[vid]")
        vlabel = "[vid]"
    if len(audio_inputs) == 2:
        graph.append(f"[{audio_inputs[0]}:a][{audio_inputs[1]}:a]amix=inputs=2:duration=longest[aud]")
    cmd += ["-filter_complex", ";".join(graph), "-map", vlabel]
    if len(audio_inputs) == 2:
        cmd += ["-map", "[aud]"]
    elif len(audio_inputs) == 1:
        cmd += ["-map", f"{audio_inputs[0]}:a"]
    crf = {"high": 20, "medium": 24, "small": 28}.get(o.quality, 20)
    enc = _video_encoder("h264", settings.use_gpu, crf)
    if enc[1] == "libx264":                      # live capture: favour speed over size
        enc = ["-c:v", "libx264", "-preset", "ultrafast" if o.fps > 45 else "veryfast", "-crf", str(crf)]
    cmd += enc + ["-r", str(o.fps)]
    if audio_inputs:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += [out_path]
    return cmd


class ClickWatcher(threading.Thread):
    """Mouse clicks while recording (Phase 66): (seconds since `t0`, x, y, button) in the recording's own pixels.
    Windows only – it reads the buttons' state (GetAsyncKeyState) and the pointer (GetCursorPos) every 10 ms."""

    BUTTONS = ((0x01, "left"), (0x02, "right"), (0x04, "middle"))

    def __init__(self, options: RecordOptions, t0: float):
        super().__init__(daemon=True, name="udp-clicks")
        self.o = options
        self.t0 = t0
        self.clicks: list[tuple[float, int, int, str]] = []
        self._stop = threading.Event()
        self._origin = self._origin_fn()

    def _origin_fn(self):
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        if self.o.area == "region" and self.o.region:
            x, y = self.o.region[0], self.o.region[1]
            return lambda: (x, y)
        if self.o.area == "window" and self.o.window_title:
            title = self.o.window_title

            def win():
                hwnd = user32.FindWindowW(None, title)
                if not hwnd:
                    return None
                pt = wintypes.POINT(0, 0)
                user32.ClientToScreen(hwnd, ctypes.byref(pt))         # (GDI grab records the window's inside)
                return pt.x, pt.y
            return win
        vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)   # the whole desktop's top-left
        return lambda: (vx, vy)

    def run(self):
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        down = {vk: False for vk, _n in self.BUTTONS}
        pt = wintypes.POINT()
        while not self._stop.wait(0.01):
            for vk, name in self.BUTTONS:
                now = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                if now and not down[vk] and user32.GetCursorPos(ctypes.byref(pt)):
                    origin = self._origin()
                    if origin:
                        self.clicks.append((time.monotonic() - self.t0, pt.x - origin[0], pt.y - origin[1], name))
                down[vk] = now

    def stop(self):
        self._stop.set()


class Recorder:
    def __init__(self, options: RecordOptions, settings: Settings):
        self.o = options
        self.settings = settings
        self.proc: subprocess.Popen | None = None
        self.started = 0.0
        self.tmp_path = ""
        self.final_path = ""
        self.error = ""
        self.clicks: list[tuple[float, int, int, str]] = []      # (also filled by tests)
        self.watcher: ClickWatcher | None = None
        self.note = ""                                           # said after Stop (e.g. rings not added)

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started if self.proc else 0.0

    def start(self) -> None:
        folder = self.o.output_dir or os.path.join(self.settings.download_dir, "Recordings")
        os.makedirs(folder, exist_ok=True)
        name = time.strftime("Screen recording %Y-%m-%d %H-%M-%S")
        self.final_path = str(unique_path(folder, name + ".mp4"))
        self.tmp_path = str(unique_path(folder, name + ".recording.mkv"))
        cmd = build_command(self.o, self.tmp_path, self.settings)
        log.debug("recording: %s", " ".join(cmd[1:]))      # (debug only – Phase 26)
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        self.started = time.monotonic()
        if self.o.click_highlights and IS_WIN and not self.o.test_source:
            try:
                self.watcher = ClickWatcher(self.o, self.started)
                self.watcher.start()
            except Exception as e:  # noqa: BLE001  (recording goes on without the rings)
                log.warning("click watcher: %s", e)
                self.watcher = None
        time.sleep(0.8)
        if self.proc.poll() is not None:
            err = self.proc.stderr.read().decode(errors="replace") if self.proc.stderr else ""
            self.proc = None
            raise RuntimeError("Recording could not start: " + (err.strip()[-400:] or "unknown error"))

    def stop(self, progress=None) -> str:
        """Finish the recording and return the .mp4 path. progress(fraction) while click rings are drawn."""
        if not self.proc:
            raise RuntimeError("Not recording")
        proc, self.proc = self.proc, None
        if self.watcher:
            self.watcher.stop()
            self.watcher.join(1)
            self.clicks += self.watcher.clicks
            self.watcher = None
        try:
            proc.stdin.write(b"q")               # graceful stop: FFmpeg finalises the file
            proc.stdin.flush()
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(5)
        if not os.path.exists(self.tmp_path) or os.path.getsize(self.tmp_path) == 0:
            raise RuntimeError("Nothing was recorded")
        if self.o.click_highlights and self.clicks:
            try:
                self._with_rings(progress)
                os.remove(self.tmp_path)
                return self.final_path
            except Exception as e:  # noqa: BLE001  (never lose the recording over the rings)
                log.warning("click rings not added: %s", e)
                self.note = f"The click rings couldn't be added ({str(e)[:120]}) – the recording is saved without them."
                for p in (self.final_path,):
                    if os.path.exists(p):
                        os.remove(p)
        r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-v", "error", "-y", "-i", self.tmp_path,
                            "-c", "copy", "-movflags", "+faststart", self.final_path],
                           capture_output=True, creationflags=NO_WINDOW)
        if r.returncode == 0 and os.path.exists(self.final_path):
            os.remove(self.tmp_path)
            return self.final_path
        log.warning("remux failed, keeping mkv: %s", r.stderr[-300:])
        return self.tmp_path


    def _with_rings(self, progress=None) -> None:
        """The .mkv → the .mp4 with a ring at every click (one encoding pass)."""
        import shutil
        import tempfile
        from .converter import QUALITY_CRF, _run_ffmpeg, probe_media
        from .vsubs import _esc, clicks_ass
        pr = probe_media(self.tmp_path)
        if not pr.width or not pr.height:
            raise RuntimeError("the recording's size is unknown")
        tmp = tempfile.mkdtemp(prefix="udp_rings_")
        try:
            ass = os.path.join(tmp, "clicks.ass")
            with open(ass, "w", encoding="utf-8") as f:
                f.write(clicks_ass(self.clicks, pr.width, pr.height))
            crf = QUALITY_CRF.get(self.o.quality, 20)
            enc = _video_encoder("h264", self.settings.use_gpu, crf)
            if enc[1] == "libx264":
                enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf)]
            cmd = [ffmpeg_exe(), "-hide_banner", "-y", "-nostdin", "-progress", "pipe:1", "-nostats",
                   "-i", self.tmp_path, "-map", "0:v:0", "-map", "0:a?",
                   "-vf", f"ass=filename='{_esc(ass)}',format=yuv420p"] + enc + \
                ["-c:a", "copy", "-movflags", "+faststart", self.final_path]
            _run_ffmpeg(cmd, pr.duration, threading.Event(), progress or (lambda _f: None))
            if not os.path.exists(self.final_path) or os.path.getsize(self.final_path) == 0:
                raise RuntimeError("no output")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def gpu_note() -> str:
    g = [e for e in available_gpu_encoders() if e.startswith("h264")]
    return f"GPU encoder: {g[0]}" if g else "CPU encoder (x264)"


__all__ = ["RecordOptions", "Recorder", "ClickWatcher", "list_devices", "list_windows", "build_command", "gpu_note",
           "threading"]
