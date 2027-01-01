"""Player page — VLC-class playback.

Engine: libmpv (the engine of the mpv player, FFmpeg inside) embedded in the window. It plays
practically every format, DVD/Blu-ray (unencrypted), network streams and unfinished downloads, and
gives equalizer, video filters, subtitle/audio tracks and delays, snapshots and Lua/JS scripts.
When libmpv isn't installed the page falls back to Qt Multimedia (basic playback) and offers to
download the full engine.
"""
from __future__ import annotations

import os
import random
import re
import tempfile
import threading
import time

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QInputDialog, QAbstractSlider, QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QKeySequenceEdit, QPlainTextEdit, QTextEdit,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QProgressBar, QPushButton, QScrollArea, QSlider, QSpinBox,
                               QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QToolButton,
                               QVBoxLayout, QWidget)

from shiboken6 import isValid

from .help_tips import moved_to_help  # Phase 88: the explanations live in Settings → Help & tips
from .steps import Stepwise
from .. import mpv_setup, paths
from .. import player_core as pc
from .. import player_keys as pk
from ..config import Settings
from ..utils import CATEGORIES
from . import drops, ready, sound_out, theme
from .bridge import init_ui_relay as init_relay
from .bridge import run_in_thread, ui
from .player_film import FilmParts
from .seek_bar import JumpSlider, SeekBar, clock

MEDIA_EXTS = CATEGORIES["Video"] | CATEGORIES["Music"] | {".m2ts", ".mts", ".vob", ".dat", ".ts", ".ogv",
                                                         ".3gp", ".rm", ".rmvb", ".asf", ".divx", ".f4v",
                                                         ".udpart", ".part"}
PLAYLIST_EXTS = {".m3u", ".m3u8", ".pls"}


_t = clock


def _until_free(path: str, most: float = 2.0) -> None:
    """Windows: wait until nobody has this file open any more (Qt's engine closes it a moment later, in a thread of its own).
    A file that is open can't be renamed, not even to its own name."""
    import sys
    if sys.platform != "win32" or not os.path.isfile(path):
        return
    end = time.monotonic() + most
    while time.monotonic() < end:
        try:
            os.rename(path, path)
            return
        except OSError:
            QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            time.sleep(0.03)


def _is_media_path(p: str) -> bool:
    return os.path.splitext(p)[1].lower() in MEDIA_EXTS or p.lower().endswith(".part")


# Options only newer builds of mpv know: Windows' media keys and its small player over the volume (also while another program
# is in front), and one that plays with the system's own media controls.
NEW_OPTS = {"media_controls": "yes"} if os.name == "nt" else {}


# ====================================================================== engines
class MpvEngine(QObject):
    """libmpv embedded in a native child window."""
    key = Signal(str)                   # key pressed while the video has focus (from mpv's thread)
    started = Signal()                  # Phase 145b: mpv is there (made in a thread)
    full = True

    def __init__(self, mpvmod, settings: Settings):
        super().__init__()
        self.s = settings
        self.widget = QWidget()
        self.widget.setAttribute(Qt.WA_NativeWindow)
        self.widget.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.widget.setStyleSheet("background:black;")
        self.widget.setAttribute(Qt.WA_StyledBackground, True)     # Phase 99: black itself until mpv draws there
        self.widget.setAutoFillBackground(True)
        self.widget.setMinimumSize(320, 200)
        self.conf_dir = paths.data_dir() / "mpv"
        (self.conf_dir / "scripts").mkdir(parents=True, exist_ok=True)
        conf = self.conf_dir / "mpv.conf"
        if not conf.exists():
            conf.write_text("# Your own mpv options (https://mpv.io/manual/stable/). Loaded by the Player.\n"
                            "# Lua/JavaScript scripts go in the 'scripts' folder next to this file.\n",
                            encoding="utf-8")
        self._mpvmod = mpvmod
        self.p = None
        self._starting: threading.Thread | None = None      # Phase 145b: mpv being made
        self._made: tuple = (None, None)                    # (what the thread made, or why not)
        self._late: list[tuple] = []                        # set meanwhile, and the film to play once it is there
        self._then: tuple | None = None
        self.started.connect(self._adopt)
        self.closed = False                      # (Phase 109: set by terminate())
        self.source = ""                         # Phase 145b: what was given to mpv last
        self._live, self._own = False, None      # (its settings for live TV are on; its own ones)
        from ..hardware import _ram_gb
        self.keep_bytes = int(max(128.0, min(1024.0, _ram_gb() * 1024 / 12)) * 2 ** 20)
        self.errors: list[str] = []
        self.version = ""
        self.headless = QGuiApplication.platformName() in ("offscreen", "minimal")
        self.opts = dict(config=True, config_dir=str(self.conf_dir), keep_open="yes", idle="yes",
                    input_default_bindings=True, input_vo_keyboard=True, osc=True, ytdl=False,
                    sub_auto="fuzzy", audio_file_auto="fuzzy", hwdec="auto-safe" if settings.player_hwdec else "no",
                    screenshot_format="png", audio_display="embedded-first", volume_max=settings.player_max_volume,
                    slang=settings.player_sub_lang or "", alang=settings.player_audio_lang or "",
                    force_window="yes", cursor_autohide=1500, script_opts="osc-visibility=never",
                    **mpv_setup.KEEP_SOUND)
        if self.headless:
            self.opts.update(vo="null", ao="null", force_window="no")
        self._decode = mpvmod.lazy_decoder
        self._bindings: dict[str, str] = {}      # mpv key -> player action ("" = do nothing)
        self._registered = {}

    def repaint_surface(self) -> None:
        """Phase 99: the video area is a native window that mpv draws only when a frame changes – paused or idle,
        what the previous page left on screen could stay there. Shown again, the window and the window mpv put
        inside it are asked to paint now (Windows' RedrawWindow – no program is started)."""
        self.widget.update()
        import sys
        if self.headless or sys.platform != "win32":
            return
        try:
            import ctypes
            RDW_INVALIDATE, RDW_ERASE, RDW_ALLCHILDREN, RDW_UPDATENOW, RDW_FRAME = 0x1, 0x4, 0x80, 0x100, 0x400
            ctypes.windll.user32.RedrawWindow(int(self.widget.winId()), None, None,
                                              RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_UPDATENOW | RDW_FRAME)
        except Exception:  # noqa: BLE001
            pass

    def ensure(self):
        """Create mpv on first use - after the video widget sits in its final place in the window,
        so the native window handle (HWND) we give mpv doesn't change afterwards."""
        if self.p is not None:
            return self.p
        if self.closed:                              # (Phase 109: a closed Player never starts mpv again)
            raise RuntimeError("The player has been closed.")
        if self._starting is not None:
            self._starting.join()
        else:
            self._make(self._all_opts())
        self._adopt()
        if self.p is None:
            raise RuntimeError(str(self._made[1]) or "The player engine didn't start.")
        return self.p

    def start(self) -> None:
        """Phase 145b: mpv is made in a thread – loading its library's parts, the graphics card and the sound device held the
        window 0.4 s here and 1.6 s on the owner's PC. What is set or loaded meanwhile is done when it is there."""
        if self.p is None and self._starting is None and not self.closed:
            opts = self._all_opts()
            self._starting = threading.Thread(target=self._make, args=(opts, True), daemon=True, name="player-engine")
            self._starting.start()

    def _all_opts(self) -> dict:
        opts = dict(self.opts)
        if not self.headless:
            opts["wid"] = str(int(self.widget.winId()))
        return opts

    def _make(self, opts: dict, tell: bool = False) -> None:
        try:
            for extra in (NEW_OPTS, {}):                       # (an older mpv doesn't know all of them)
                try:
                    self._made = (self._mpvmod.MPV(log_handler=self._log, loglevel="error", **extra, **opts), None)
                    break
                except (AttributeError, ValueError, TypeError) as e:
                    if not extra:
                        raise
                    self.errors.append(f"option: {e}")
        except Exception as e:  # noqa: BLE001 – (said where the film should be: _start_engine / play)
            self._made = (None, e)
        if tell:
            self.started.emit()

    def _adopt(self) -> None:
        """(In the window's thread.) The new mpv is put to use."""
        if self.p is not None or (self._starting is not None and self._starting.is_alive()):
            return
        made, self._starting = self._made[0], None
        if made is None:
            return
        self._made = (None, None)
        self.p = mpv_setup.track(made, self.headless)
        sound_out.follow()                                     # (a speaker switched on later is heard at once)
        if self.closed:                                        # (closed while it was being made)
            return self.terminate()
        self.errors.clear()
        self.version = str(self.p.mpv_version).replace("mpv ", "")
        for keydef in ("q", "Q", "CLOSE_WIN"):          # mpv's "quit" would shut the engine down
            try:
                self.p.register_key_binding(keydef, "ignore")
            except Exception:  # noqa: BLE001
                pass
        self._registered: dict[str, str] = {}
        self.set_bindings(self._bindings)
        late, self._late = self._late, []
        for prop, value in late:
            self.set(prop, value)
        then, self._then = self._then, None
        if then is not None:
            self.load(*then)

    def _log(self, level, prefix, text):
        self.errors = (self.errors + [f"{prefix}: {text.strip()}"])[-20:]

    # ---------------------------------------------------------------- control
    def load(self, src: str, options: dict | None = None, start: float = 0, audio_files: list | None = None,
             headers: dict | None = None):
        if self.p is None and not self.headless and not self.closed:
            self.start()
            self._then = (src, options, start, audio_files, headers)
            return
        self.ensure()
        options = dict(options or {})
        self._for_live(bool(options.pop("#live", False)))
        for k, v in options.items():
            self.set(k, v)
        self.set("http-header-fields", [f"{k}: {v}" for k, v in (headers or {}).items()])
        self.set("audio-files", list(audio_files or []))      # separate audio stream (web videos)
        file_opts = {}
        if start:
            file_opts["start"] = f"{float(start):.3f}"
        self.errors.clear()
        self.source = src
        self.p.loadfile(src, "replace", **file_opts)
        self.p.pause = False

    def toggle(self):
        self.set("pause", not self._get("pause", True))

    def play(self):
        self.set("pause", False)

    def pause(self):
        self.set("pause", True)

    def stop(self):
        self._then = None
        try:
            if self.p is not None:
                self.p.command("stop")
        except Exception:  # noqa: BLE001
            pass

    def scrub(self, secs: float) -> None:
        """While the knob is dragged: the nearest key frame, at once (the exact place comes when it is let go)."""
        try:
            if self.p is not None:
                self.p.seek(secs, "absolute", "keyframes")
        except Exception:  # noqa: BLE001
            pass

    def chapters(self) -> list[tuple[float, str]]:
        out = []
        for i, c in enumerate(self._get("chapter-list", []) or []):
            try:
                out.append((float(c.get("time") or 0.0), str(c.get("title") or f"Chapter {i + 1}")))
            except (AttributeError, TypeError, ValueError):
                continue
        return out

    def seek(self, secs: float, relative: bool = False):
        try:
            if self.p is not None:
                # "exact": exactly 10 s, not the nearest keyframe (20-30 s away in some videos)
                self.p.seek(secs, "relative" if relative else "absolute", "exact")
        except Exception:  # noqa: BLE001
            pass

    def _get(self, name, default):
        """Live property (python-mpv's p[name] would read the *option* instead)."""
        if self.p is None:
            return default
        try:
            v = self.p._get_property(name, self._decode)
            return default if v is None else v
        except Exception:  # noqa: BLE001
            return default

    def state(self) -> dict:
        g = self._get
        return {"pos": float(g("time-pos", 0.0)), "dur": float(g("duration", 0.0)), "paused": bool(g("pause", True)),
                "idle": bool(g("idle-active", True)), "eof": bool(g("eof-reached", False)),
                "title": str(g("media-title", "")), "volume": g("volume", 0), "muted": bool(g("mute", False)),
                "cache": float(g("demuxer-cache-time", 0.0))}

    def set_volume(self, v: int):
        self.set("volume", v)

    def set_mute(self, m: bool):
        self.set("mute", m)

    def set_speed(self, x: float):
        self.set("speed", x)

    def set(self, prop: str, value):
        if self.p is None:
            self.opts[prop.replace("-", "_")] = value     # applied when mpv starts
            if self._starting is not None:
                self._late.append((prop, value))
            return
        try:
            self.p._set_property(prop, value)
        except Exception as e:  # noqa: BLE001
            self.errors.append(f"{prop}: {e}")

    def tracks(self) -> list[dict]:
        try:
            return list(self._get("track-list", []) or [])
        except Exception:  # noqa: BLE001
            return []

    def set_track(self, kind: str, tid):
        prop = {"audio": "aid", "sub": "sid", "video": "vid", "sub2": "secondary-sid"}[kind]
        self.set(prop, tid if tid not in (None, 0, "") else "no")

    # ---- Phase 145b
    LIVE = {"cache": "yes", "demuxer-seekable-cache": "yes", "demuxer-max-bytes": "", "demuxer-max-back-bytes": ""}

    def _for_live(self, live: bool) -> None:
        """Live TV keeps what was sent in memory (pause, go back); a film gets back what it had before (mpv.conf counts)."""
        if live == self._live:
            return
        if self._own is None:
            self._own = {k: self._get(f"options/{k}", None) for k in self.LIVE}
        self._live = live
        for k, v in self.LIVE.items():
            v = (v or str(self.keep_bytes)) if live else self._own[k]
            if v is not None:
                self.set(k, v)

    def live_range(self) -> tuple[float, float] | None:
        """The part of a live stream that is kept: (from, to) – None: a film that can be moved in freely, or nothing yet."""
        if self._get("seekable", False) and not self._get("partially-seekable", False):
            return None
        got = self._get("demuxer-cache-state", {})
        pos = self._get("time-pos", None)
        for r in (got.get("seekable-ranges") or []) if isinstance(got, dict) and pos is not None else []:
            a, b = float(r.get("start", 0.0)), float(r.get("end", 0.0))
            if a - 2 <= pos <= b + 2:
                return a, b
        return None

    def film_there(self) -> bool:
        """The film given last is open and its tracks are known (just after `load` mpv still tells of the one before)."""
        return bool(self.source) and self._get("path", "") == self.source and self._get("time-pos", None) is not None \
            and bool(self.tracks())

    def track_id(self, kind: str) -> int:
        """The number of the track that is on ("audio", "sub", "sub2"); 0 = none."""
        try:
            return int(self._get(f"current-tracks/{kind}/id", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def metadata(self) -> dict:
        got = self._get("metadata", {})
        return got if isinstance(got, dict) else {}

    def load_subtitle(self, path: str) -> None:
        """Into the list, not shown."""
        try:
            self.ensure().sub_add(path, "auto")
        except Exception as e:  # noqa: BLE001 – (damaged: the film plays without it)
            self.errors.append(f"subtitle: {e}")

    def fresh_subtitle(self, path: str) -> None:
        """A subtitle file that is still being written: read again, at the place (first, second, off) where it was; new = shown."""
        def find():
            return next((t for t in self.tracks() if t.get("type") == "sub" and
                         os.path.normcase(str(t.get("external-filename") or "")) == os.path.normcase(path)), None)
        try:
            old = find()
            if old is None:
                self.ensure().sub_add(path, "select")
                return
            main, second = self.track_id("sub"), self.track_id("sub2")
            self.p.command("sub-remove", old["id"])
            self.p.sub_add(path, "auto")
            new = find()
            if new is not None and main == old["id"]:
                self.set_track("sub", new["id"])
            elif new is not None and second == old["id"]:
                self.set_track("sub2", new["id"])
        except Exception as e:  # noqa: BLE001
            self.errors.append(f"subtitle: {e}")

    def add_subtitle(self, path: str):
        self.ensure().sub_add(path, "select")

    def snapshot(self, path: str) -> bool:
        try:
            self.ensure().screenshot_to_file(path, "subtitles")
            return os.path.exists(path)
        except Exception as e:  # noqa: BLE001
            self.errors.append(str(e))
            return False

    def osc(self, visible: bool):
        if self.p is None:
            return
        try:
            self.p.command("script-message", "osc-visibility", "auto" if visible else "never", "no_osd")
        except Exception:  # noqa: BLE001
            pass

    def set_bindings(self, bindings: dict[str, str]):
        """Keys pressed while the video window has focus: every key of the Player's key map is bound here
        too, so it does the same as in the app window (mpv's own meaning of that key is replaced)."""
        self._bindings = dict(bindings)
        if self.p is None:
            return
        for keydef in [k for k in self._registered if k not in self._bindings]:
            try:
                self.p.unregister_key_binding(keydef)
            except Exception:  # noqa: BLE001
                pass
            self._registered.pop(keydef, None)
        for keydef, action in self._bindings.items():
            if self._registered.get(keydef) == action:
                continue
            try:
                if action:
                    ok = ("d", "p", "r") if action in pk.REPEATABLE else ("d", "p")   # held Space mustn't flicker
                    self.p.register_key_binding(
                        keydef, lambda state, *_a, a=action, ok=ok: state[:1] in ok and self.key.emit(a))
                else:
                    self.p.register_key_binding(keydef, "ignore")
                self._registered[keydef] = action
            except Exception as e:  # noqa: BLE001
                self.errors.append(f"key {keydef}: {e}")

    def press(self, keydef: str):
        """Simulate a key press inside the video window (tests, phone remote)."""
        self.ensure().command("keypress", keydef)

    def show_text(self, text: str, ms: int = 1600):
        if self.p is None or self.headless:
            return
        try:
            self.p.command("show-text", text, str(ms))
        except Exception:  # noqa: BLE001
            pass

    def frame_step(self, back: bool = False):
        try:
            self.ensure().command("frame-back-step" if back else "frame-step")
        except Exception:  # noqa: BLE001
            pass

    def record(self, path: str) -> None:
        """Write the incoming stream to a file as it is (no re-encoding); "" stops."""
        self.set("stream-record", path)

    def set_ab(self, a, b) -> None:
        """Phase 64: mpv's own A-B loop (exact to the frame); None clears a point."""
        self.set("ab-loop-a", "no" if a is None else float(a))
        self.set("ab-loop-b", "no" if b is None else float(b))

    def terminate(self):
        """Phase 109: the engine lets go of mpv *before* stopping it – a later stop / seek / key / text on screen
        finds no player and does nothing (python-mpv's commands on a stopped player crashed the whole app)."""
        self.closed = True
        if self._starting is not None:                         # (Phase 145b: closed while it was starting)
            self._starting.join(10)
            self._starting = None
            if self.p is None and self._made[0] is not None:
                self.p = mpv_setup.track(self._made[0])
        p, self.p = self.p, None
        mpv_setup.stop(p)


class QtEngine(QObject):
    """Fallback: Qt Multimedia (FFmpeg backend). Plays files and streams, tracks and speed;
    no equalizer, video filters, subtitle files, subtitle delay or discs."""
    key = Signal(str)
    full = False
    version = ""

    def __init__(self, settings: Settings):
        super().__init__()
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PySide6.QtMultimediaWidgets import QVideoWidget
        self.QMP = QMediaPlayer
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        out = sound_out.follow()
        if out is not None:                                    # (a speaker switched on later is heard at once)
            out.changed.connect(self._other_card)
        self.widget = QVideoWidget()
        self.widget.setStyleSheet("background:black;")
        self.widget.setMinimumSize(320, 200)
        self.player.setVideoOutput(self.widget)
        if hasattr(self.player, "setPitchCompensation"):
            self.player.setPitchCompensation(True)
        self.errors: list[str] = []
        self.player.errorOccurred.connect(lambda _e, msg: self.errors.append(msg))

    def _other_card(self) -> None:
        from PySide6.QtMultimedia import QMediaDevices
        self.audio.setDevice(QMediaDevices.defaultAudioOutput())

    def load(self, src, options=None, start=0, audio_files=None, headers=None):
        self.errors.clear()
        url = QUrl(src) if "://" in src and not os.path.exists(src) else QUrl.fromLocalFile(src)
        self.player.setSource(url)
        self.player.play()
        if start:
            QTimer.singleShot(400, lambda: self.player.setPosition(int(start * 1000)))

    def toggle(self):
        (self.player.pause if self.player.playbackState() == self.QMP.PlayingState else self.player.play)()

    def play(self):
        self.player.play()

    def pause(self):
        self.player.pause()

    def stop(self):
        self.player.stop()
        self.player.setSource(QUrl())          # let go of the file (Windows can't delete an open file)

    def seek(self, secs, relative=False):
        pos = self.player.position() / 1000 + secs if relative else secs
        self.player.setPosition(int(max(0, pos) * 1000))

    def set_ab(self, a, b) -> None:
        """(the Player page loops by itself with this engine)"""

    def state(self):
        st = self.player.playbackState()
        return {"pos": self.player.position() / 1000, "dur": self.player.duration() / 1000,
                "paused": st != self.QMP.PlayingState, "idle": self.player.source().isEmpty(),
                "eof": self.player.mediaStatus() == self.QMP.EndOfMedia, "title": "",
                "volume": round(self.audio.volume() * 100), "muted": self.audio.isMuted(), "cache": 0.0}

    def set_volume(self, v):
        self.audio.setVolume(min(100, v) / 100)

    def set_mute(self, m):
        self.audio.setMuted(m)

    def set_speed(self, x):
        self.player.setPlaybackRate(x)

    def set(self, prop, value):
        pass

    def tracks(self):
        from PySide6.QtMultimedia import QMediaMetaData
        out = []
        for kind, lst, active in (("audio", self.player.audioTracks(), self.player.activeAudioTrack()),
                                  ("sub", self.player.subtitleTracks(), self.player.activeSubtitleTrack())):
            for i, md in enumerate(lst):
                lang = md.value(QMediaMetaData.Language)
                out.append({"id": i + 1, "type": kind, "title": md.value(QMediaMetaData.Title) or "",
                            "lang": QLocale_name(lang), "selected": i == active})
        return out

    def set_track(self, kind, tid):
        idx = (int(tid) - 1) if tid else -1
        (self.player.setActiveAudioTrack if kind == "audio" else self.player.setActiveSubtitleTrack)(idx)

    def add_subtitle(self, path):
        raise RuntimeError("Loading subtitle files needs the full player engine.")

    def snapshot(self, path):
        try:
            img = self.widget.videoSink().videoFrame().toImage()
            return not img.isNull() and img.save(path)
        except Exception:  # noqa: BLE001
            return False

    def osc(self, visible):
        pass

    def set_bindings(self, bindings):
        pass

    def show_text(self, text, ms=1600):
        pass

    def scrub(self, secs):
        self.seek(secs)

    def chapters(self):
        return []

    def frame_step(self, back=False):
        pass

    def record(self, path):
        raise RuntimeError("Recording needs the full player engine.")

    def terminate(self):
        self.player.stop()


def QLocale_name(lang) -> str:  # noqa: N802
    try:
        from PySide6.QtCore import QLocale
        return QLocale.languageToCode(lang) if lang is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def make_engine(settings: Settings):
    mod = mpv_setup.load()
    if mod is not None:
        try:
            return MpvEngine(mod, settings)
        except Exception as e:  # noqa: BLE001
            mpv_setup._error = str(e)
    return QtEngine(settings)


# ====================================================================== dialogs
class NetworkDialog(QDialog):
    def __init__(self, parent=None, text: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Open network stream")
        self.setMinimumWidth(620)
        self.url = QLineEdit(text, placeholderText="https://…  rtsp://…  rtp://@:1234  mms://…  udp://@:5000")
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Stream address or web page with a video:"))
        lay.addWidget(self.url)
        lay.addWidget(QLabel("Works with direct stream links (HTTP/HTTPS, HLS .m3u8, DASH .mpd, RTSP, RTP, UDP, MMS) "
                             "and with pages on ~1,800 video sites (YouTube, Facebook, Instagram, live streams…).",
                             objectName="hint", wordWrap=True))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Play")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


def resolve_stream(url: str, settings: Settings, separate_audio: bool = True) -> dict:
    """Web pages -> direct stream URLs via yt-dlp; stream links are returned as they are."""
    from ..engine.media_engine import base_options, is_media_url, prepare_url
    low = url.lower()
    if not low.startswith(("http://", "https://")) or not is_media_url(url) or \
            re.search(r"\.(m3u8|mpd|mp4|mkv|webm|mp3|m4a|flv|ts)(\?|$)", low):
        return {"url": url, "title": url}
    from yt_dlp import YoutubeDL
    opts = base_options(settings)
    fmt = "bv*[height<=1080]+ba/b[height<=1080]/b" if separate_audio else "b[height<=1080][acodec!=none]/b"
    opts.update({"skip_download": True, "format": fmt})
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(prepare_url(url, settings), download=False)
    if info.get("_type") in ("playlist", "multi_video") and info.get("entries"):
        info = next(e for e in info["entries"] if e)
    out = {"title": info.get("title") or url, "headers": info.get("http_headers") or {}}
    req = info.get("requested_formats")
    if req and len(req) >= 2:
        out["url"] = req[0]["url"]
        out["audio"] = [f["url"] for f in req[1:]]
        out["headers"] = req[0].get("http_headers") or out["headers"]
    else:
        out["url"] = info.get("url") or url
    return out


class SubtitleDialog(QDialog):
    """Search OpenSubtitles.com and load the chosen subtitle."""

    def __init__(self, settings: Settings, video_path: str, parent=None):
        super().__init__(parent)
        self.s = settings
        self.video = video_path
        self.result_path = ""
        self.setWindowTitle("Find subtitles online")
        self.resize(760, 480)
        self.key = QLineEdit(settings.opensubtitles_key, placeholderText="free API key")
        self.key.setEchoMode(QLineEdit.Password)
        keyrow = QHBoxLayout()
        keyrow.addWidget(QLabel("OpenSubtitles API key"))
        keyrow.addWidget(self.key, 1)
        get = QPushButton("Get a free key…")
        get.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://www.opensubtitles.com/en/consumers")))
        keyrow.addWidget(get)
        self.query = QLineEdit(pc.title_query(video_path) if video_path else "")
        self.lang = QComboBox()
        for name, code in pc.SUB_LANGS:
            self.lang.addItem(name, code)
        i = self.lang.findData(settings.player_sub_lang)
        self.lang.setCurrentIndex(max(0, i))
        search = QPushButton(theme.icon("magnify"), "Search", objectName="primary")
        search.clicked.connect(self._search)
        row = QHBoxLayout()
        row.addWidget(QLabel("Title"))
        row.addWidget(self.query, 1)
        row.addWidget(self.lang)
        row.addWidget(search)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Subtitle", "Language", "Downloads", "Match"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.doubleClicked.connect(self._download)
        self.status = QLabel("“Exact” = made for this very file (matched by its hash).", objectName="hint")
        self.dl = QPushButton(theme.icon("download", "ON_ACCENT"), "Download && load", objectName="primary")
        self.dl.clicked.connect(self._download)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(close)
        bottom.addWidget(self.dl)
        lay = QVBoxLayout(self)
        lay.addLayout(keyrow)
        lay.addLayout(row)
        lay.addWidget(self.table, 1)
        lay.addLayout(bottom)
        self.results: list[dict] = []

    def _client(self):
        self.s.opensubtitles_key = self.key.text().strip()
        self.s.player_sub_lang = self.lang.currentData()
        from .. import config
        config.save(self.s)
        return pc.OpenSubtitles(self.s.opensubtitles_key, self.s.opensubtitles_user, self.s.opensubtitles_password)

    def _search(self):
        try:
            client = self._client()
        except pc.SubtitleError as e:
            self.status.setText(str(e))
            return
        self.status.setText("Searching…")
        q, lang = self.query.text().strip(), self.lang.currentData()
        run_in_thread(lambda: client.search(self.video, q, lang), self._show, lambda e: self.status.setText(e))

    def _show(self, results):
        self.results = results
        self.table.setRowCount(len(results))
        for r, it in enumerate(results):
            for c, v in enumerate((it["name"], it["language"], str(it["downloads"]), "Exact" if it["exact"] else "")):
                self.table.setItem(r, c, QTableWidgetItem(v))
        if results:
            self.table.selectRow(0)
        self.status.setText(f"{len(results)} found." if results else "Nothing found – try a shorter title.")

    def _download(self, *_):
        r = self.table.currentRow()
        if r < 0 or r >= len(self.results):
            return
        try:
            client = self._client()
        except pc.SubtitleError as e:
            self.status.setText(str(e))
            return
        fid, lang = self.results[r]["file_id"], self.results[r]["language"]
        dest = os.path.dirname(self.video) if self.video and os.path.exists(self.video) else \
            str(paths.data_dir() / "subtitles")
        self.status.setText("Downloading…")

        def done(path):
            self.result_path = path
            self.accept()
        run_in_thread(lambda: client.download(fid, dest, self.video, lang), done, lambda e: self.status.setText(e))


class DiscDialog(QDialog):
    """DVD, Blu-ray, Video CD and Audio CD: play, and rip audio."""
    play = Signal(str, dict, str)          # url, mpv options, title
    play_files = Signal(list)

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.s = settings
        self.setWindowTitle("Play a disc")
        self.resize(680, 460)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._selected)
        self.discs: list[pc.Disc] = []
        self._cd_tracks: list = []
        refresh = QPushButton(theme.icon("refresh"), "Look for discs")
        refresh.clicked.connect(self._scan)
        folder = QPushButton(theme.icon("folder-open-outline"), "Disc folder…")
        folder.clicked.connect(self._pick)
        iso = QPushButton(theme.icon("disc"), "ISO file…")
        iso.clicked.connect(self._pick_iso)
        top = QHBoxLayout()
        top.addWidget(refresh)
        top.addWidget(folder)
        top.addWidget(iso)
        top.addStretch()
        self.tracks = QListWidget()
        self.tracks.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tracks.hide()
        self.fmt = QComboBox()
        for label, v in (("MP3", "mp3"), ("FLAC (lossless)", "flac"), ("M4A (AAC)", "m4a"), ("WAV", "wav"),
                         ("Opus", "opus")):
            self.fmt.addItem(label, v)
        self.play_b = QPushButton(theme.icon("play", "ON_ACCENT"), "Play", objectName="primary")
        self.play_b.clicked.connect(self._play)
        self.rip_b = QPushButton(theme.icon("music-box-multiple-outline"), "Rip audio to…")
        self.rip_b.clicked.connect(self._rip)
        self.prog = QProgressBar()
        self.prog.hide()
        self.info = QLabel("", objectName="hint", wordWrap=True)
        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("Format"))
        bottom.addWidget(self.fmt)
        bottom.addWidget(self.rip_b)
        bottom.addStretch()
        bottom.addWidget(self.play_b)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.tracks, 2)
        lay.addWidget(self.info)
        lay.addWidget(self.prog)
        lay.addLayout(bottom)
        lay.addWidget(QLabel("Commercial DVDs and Blu-rays are copy-protected (CSS/AACS); the app does not break "
                             "that protection, so only home-made, unprotected or region-free discs play.",
                             objectName="hint", wordWrap=True))
        self._stop = threading.Event()
        self._scan()

    def _scan(self):
        self.info.setText("Looking for discs…")
        run_in_thread(pc.detect_discs, self._found, lambda e: self.info.setText(e))

    def _found(self, discs):
        self.discs = discs
        self.list.clear()
        for d in discs:
            self.list.addItem(QListWidgetItem(theme.icon("disc"), d.title))
        if discs:
            self.list.setCurrentRow(0)          # -> _selected
            self.info.setText("")
        else:
            self.info.setText("No disc found in the drives. You can also open a DVD/Blu-ray folder or ISO file.")
            self._selected(-1)

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the disc folder (the one with VIDEO_TS, BDMV or MPEGAV)")
        if not d:
            return
        kind = pc.classify_disc(d)
        if kind == "data":
            QMessageBox.information(self, "Disc", "That folder isn't a DVD, Blu-ray or Video CD.")
            return
        self.discs.append(pc.Disc(kind, d, os.path.basename(d)))
        self.list.addItem(QListWidgetItem(theme.icon("disc"), self.discs[-1].title))
        self.list.setCurrentRow(len(self.discs) - 1)

    def _pick_iso(self):
        f, _ = QFileDialog.getOpenFileName(self, "Open a disc image", "", "Disc images (*.iso *.img);;All files (*)")
        if not f:
            return
        kind = "bluray" if QMessageBox.question(self, "Disc image", "Is this a Blu-ray image?\n(No = DVD)") == \
            QMessageBox.Yes else "dvd"
        self.discs.append(pc.Disc(kind, f, os.path.basename(f)))
        self.list.addItem(QListWidgetItem(theme.icon("disc"), self.discs[-1].title))
        self.list.setCurrentRow(len(self.discs) - 1)

    def current(self) -> pc.Disc | None:
        r = self.list.currentRow()
        return self.discs[r] if 0 <= r < len(self.discs) else None

    def _selected(self, _r):
        d = self.current()
        self.tracks.clear()
        self.tracks.setVisible(bool(d and d.kind == "audiocd"))
        self.rip_b.setEnabled(bool(d and d.kind in ("audiocd", "dvd", "vcd")))
        self.play_b.setEnabled(bool(d and d.kind != "data"))
        self._cd_tracks = []
        if d and d.kind == "audiocd":
            self.info.setText("Reading the CD…")
            run_in_thread(lambda: pc.read_toc(d.root[0]), self._show_tracks, lambda e: self.info.setText(e))

    def _show_tracks(self, tracks):
        self._cd_tracks = tracks
        self.tracks.clear()
        for t in tracks:
            self.tracks.addItem(QListWidgetItem(theme.icon("music-note"), f"Track {t.number:02d}   {_t(t.seconds)}"))
        self.tracks.selectAll()
        self.info.setText(f"{len(tracks)} tracks" if tracks else "Couldn't read the CD's track list.")

    def _play(self):
        d = self.current()
        if not d:
            return
        if d.kind == "audiocd":
            if not self._cd_tracks:
                return
            rows = sorted({i.row() for i in self.tracks.selectedIndexes()}) or list(range(len(self._cd_tracks)))
            self._rip_cd([self._cd_tracks[r] for r in rows], tempfile.mkdtemp(prefix="udp_cd_"), "wav", play=True)
            return
        url, opts = pc.disc_source(d)
        if d.kind == "vcd":
            files = pc.vcd_files(d.root)
            if files:
                self.play_files.emit(files)
                self.accept()
                return
        self.play.emit(url, opts, d.title)
        self.accept()

    def _rip(self):
        d = self.current()
        if not d:
            return
        out = QFileDialog.getExistingDirectory(self, "Save the audio to", os.path.join(self.s.download_dir, "Music"))
        if not out:
            return
        fmt = self.fmt.currentData()
        if d.kind == "audiocd":
            if not self._cd_tracks:
                return
            rows = sorted({i.row() for i in self.tracks.selectedIndexes()}) or list(range(len(self._cd_tracks)))
            self._rip_cd([self._cd_tracks[r] for r in rows], out, fmt)
            return
        files = pc.dvd_main_title(d.root) if d.kind == "dvd" else pc.vcd_files(d.root)
        if not files:
            QMessageBox.warning(self, "Rip audio", "No video files found on this disc (it may be protected).")
            return
        target = os.path.join(out, (d.label or "Disc") + "." + fmt)
        self._busy(True)
        run_in_thread(lambda: pc.extract_audio(files, target, fmt, progress=self._progress, stop=self._stop),
                      lambda p: self._done(f"Saved {os.path.basename(p)}", out),
                      lambda e: self._done(f"Failed: {e}"))

    def _rip_cd(self, tracks, out, fmt, play=False):
        letter = self.current().root[0]
        self._busy(True)

        def work():
            files = []
            for n, t in enumerate(tracks, 1):
                wav = os.path.join(out if fmt == "wav" else tempfile.gettempdir(), f"Track {t.number:02d}.wav")
                pc.rip_track(letter, t, wav, progress=lambda d, tot, n=n: self._progress(
                    ((n - 1) + d / max(1, tot)) / len(tracks)), stop=self._stop)
                if fmt != "wav":
                    target = os.path.join(out, f"Track {t.number:02d}.{fmt}")
                    pc.extract_audio([wav], target, fmt)
                    os.remove(wav)
                    wav = target
                files.append(wav)
            return files

        def done(files):
            if play:
                self.play_files.emit(files)
                self.accept()
            else:
                self._done(f"Ripped {len(files)} track(s)", out)
        run_in_thread(work, done, lambda e: self._done(f"Failed: {e}"))

    def _progress(self, frac):
        ui(lambda: self.prog.setValue(int(frac * 100)))

    def _busy(self, on):
        self.prog.setVisible(on)
        self.prog.setValue(0)
        self.play_b.setEnabled(not on)
        self.rip_b.setEnabled(not on)
        self._stop.clear()

    def _done(self, msg, folder=""):
        self._busy(False)
        self.prog.hide()
        self.info.setText(msg)
        if folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def reject(self):
        self._stop.set()
        super().reject()


class CastDialog(QDialog):
    """Pick a TV on the network: Chromecast / Google TV, or a DLNA smart TV (Samsung, LG, Sony…)."""

    def __init__(self, session: pc.CastSession, parent=None):
        super().__init__(parent)
        self.session = session
        self.chosen = None
        self.setWindowTitle("Cast to TV")
        self.resize(460, 320)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda *_: self._ok())
        self.info = QLabel("Looking for TVs on your Wi-Fi (Chromecast, Google TV, DLNA smart TVs)…",
                           objectName="hint", wordWrap=True)
        again = QPushButton(theme.icon("refresh"), "Search again")
        again.clicked.connect(self._scan)
        ok = QPushButton(theme.icon("cast", "ON_ACCENT"), "Cast", objectName="primary")
        ok.clicked.connect(self._ok)
        row = QHBoxLayout()
        row.addWidget(again)
        row.addStretch()
        row.addWidget(ok)
        lay = QVBoxLayout(self)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.info)
        lay.addLayout(row)
        self.casts = []
        self._scan()

    def _scan(self):
        self.list.clear()
        self.info.setText("Looking for TVs on your Wi-Fi (Chromecast, Google TV, DLNA smart TVs)…")
        run_in_thread(lambda: self.session.discover(6), self._found, lambda e: self.info.setText(e))

    def _found(self, casts):
        self.casts = casts
        for c in casts:
            name = getattr(getattr(c, "cast_info", None), "friendly_name", None) or getattr(c, "name", "TV")
            model = getattr(getattr(c, "cast_info", None), "model_name", "") or ""
            self.list.addItem(QListWidgetItem(theme.icon("television"), f"{name}   {model}".strip()))
        if casts:
            self.list.setCurrentRow(0)
            self.info.setText("Your PC must be on the same network as the TV.")
        else:
            self.info.setText("No TV found. Check that the TV is on and on the same Wi-Fi (for DLNA: turn on its "
                              "screen-sharing / DLNA / 'media from other devices' option), and that Windows Firewall "
                              "allows Rangvo on private networks."
                              + ("" if pc.CastSession.chromecast_available() else
                                 " (Chromecast search needs pychromecast – run setup.bat again.)"))

    def _ok(self):
        r = self.list.currentRow()
        if 0 <= r < len(self.casts):
            self.chosen = self.casts[r]
            self.accept()


# ====================================================================== keys
key_text = pk.key_text


class FullscreenBar(QFrame):
    """The app's own controls in full screen: a floating bar at the bottom of the screen that appears when
    the mouse moves and hides again after 3 s. It never takes the keyboard away from the Player."""

    def __init__(self, page: "PlayerPage"):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowDoesNotAcceptFocus)
        self.page = page
        self.setObjectName("card")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.info = QLabel("", objectName="hint")
        self.title = QLabel("")
        self.seek = SeekBar()
        self.seek.setFocusPolicy(Qt.NoFocus)
        self.seek.scrub.connect(page._scrub)
        self.seek.sliderReleased.connect(lambda: page._seek_abs(self.seek.value() / 10))
        self.time = QLabel("0:00 / 0:00", objectName="hint")
        self.vol = JumpSlider(Qt.Horizontal)
        self.vol.setFixedWidth(110)
        self.vol.setFocusPolicy(Qt.NoFocus)
        self.vol.setRange(page.vol.minimum(), page.vol.maximum())
        self.vol.valueChanged.connect(lambda v: page.vol.value() != v and page.vol.setValue(v))

        def btn(icon, tip, action, big=False):
            b = QToolButton(icon=theme.icon(icon))
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.setIconSize(QSize(28, 28) if big else QSize(22, 22))
            b.clicked.connect(lambda: page.do_action(action))
            return b
        self.play = btn("play", "Play / pause", "play_pause", True)
        self.mute = btn("volume-high", "Mute", "mute")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(self.info)
        mid = QHBoxLayout()
        mid.addWidget(self.seek, 1)
        mid.addWidget(self.time)
        row = QHBoxLayout()
        for w in (btn("skip-previous", "Previous", "prev"), btn("rewind-10", "Short jump back", "jump_short_back"),
                  self.play, btn("fast-forward-10", "Short jump forward", "jump_short_fwd"),
                  btn("skip-next", "Next", "next"), btn("stop", "Stop", "stop")):
            row.addWidget(w)
        row.addStretch()
        for w in (btn("subtitles-outline", "Next subtitle track", "sub_cycle"),
                  btn("account-voice", "Next audio track", "audio_cycle"),
                  btn("camera-outline", "Snapshot", "snapshot"), self.mute, self.vol,
                  btn("fullscreen-exit", "Leave full screen", "leave_fullscreen")):
            row.addWidget(w)
        lay.addLayout(top)
        lay.addLayout(mid)
        lay.addLayout(row)

    def place(self):
        win = self.page.window()
        scr = (win.screen() or QGuiApplication.primaryScreen()).geometry()
        w = min(980, scr.width() - 80)
        self.adjustSize()
        h = self.sizeHint().height()
        self.setGeometry(scr.x() + (scr.width() - w) // 2, scr.y() + scr.height() - h - 28, w, h)

    def sync(self, st: dict, title: str):
        self.title.setText(title)
        if not self.seek.isSliderDown():
            self.seek.setRange(0, int(st["dur"] * 10))
            self.seek.setValue(int(st["pos"] * 10))
        self.time.setText(self.page._time_text(st))
        self.play.setIcon(theme.icon("play" if st["paused"] or st["idle"] else "pause"))
        self.mute.setIcon(theme.icon("volume-off" if st["muted"] else "volume-high"))
        if self.vol.value() != self.page.vol.value():
            self.vol.blockSignals(True)
            self.vol.setValue(self.page.vol.value())
            self.vol.blockSignals(False)


# ====================================================================== page
class SideTabs(QTabWidget):
    """Phase 139: the side panel, which tells the page when it gets another width (`PlayerPage._fit_tabs`)."""

    def __init__(self, page):
        super().__init__()
        self._page = page

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._page._fit_tabs()


class PlayerPage(QWidget, Stepwise, FilmParts):
    immersive = Signal(bool, bool)            # (minimal view, full screen) -> main window hides its chrome
    pip_requested = Signal(bool)              # picture-in-picture on / off (the main window's LayoutManager)
    convert_requested = Signal(list)
    edit_requested = Signal(str)
    burn_subs_requested = Signal(str, str)    # Phase 66: video, the subtitle file shown now ("" = choose there)
    remote_cmd = Signal(str, object, object)  # from the phone remote's thread: action, value, playlist check

    def __init__(self, settings: Settings | None = None, parent=None, in_steps: bool = False):
        super().__init__(parent)
        self.start_making(self._make(settings), in_steps)

    def _make(self, settings: Settings | None):
        init_relay()
        from .. import config
        self.s = settings or config.load()
        self.engine = make_engine(self.s)
        yield
        self.engine.key.connect(self._engine_key)
        self.current = ""                   # path or URL playing
        self.current_title = ""
        self.minimal = False
        self.fullscreen = False
        self.pip = False                          # picture-in-picture (Phase 25): only the video, mpv's own controls
        self.afx = pc.AudioFx()
        self.vfx = pc.VideoFx()
        self.cast = pc.CastSession()
        self.cast_srv: pc.CastServer | None = None
        self._ended_handled = False
        self._error_shown = False
        self._remote_state: dict = {}
        self._osd_text = ""
        self._after_removed: int | None = None   # where the playing item was before it was removed
        self._last_kind = "file"                 # file | tv – what Play resumes after Stop
        self._last_channel = None
        self.recording = ""                 # file the current stream is being recorded to
        self.remote_cmd.connect(self._remote_do)
        from ..player_memory import shared as shared_memory     # Phase 64: where you stopped, bookmarks
        self.memory = shared_memory()
        self.ab: list = [None, None]        # Phase 64: the A-B loop's start and end (seconds)
        self._mem_tick = 0.0
        self._resume_at = 0.0

        # ---------------------------------------------------------- top bar
        self.topbar = QWidget()
        tb = QHBoxLayout(self.topbar)
        tb.setContentsMargins(0, 0, 0, 4)
        open_b = self._tbtn("Open", "folder-play-outline", None, "Open")
        om = QMenu(self)
        om.addAction(theme.icon("file-video-outline"), "Files…\tCtrl+O", self._open_files)
        om.addAction(theme.icon("folder-outline"), "Folder…", self._open_folder)
        om.addAction(theme.icon("disc"), "Disc (DVD, Blu-ray, CD, VCD)…", self._open_disc)
        om.addAction(theme.icon("access-point-network"), "Network stream or web video…\tCtrl+L", self._open_network)
        om.addSeparator()
        om.addAction(theme.icon("subtitles-outline"), "Subtitle file…", self._load_subtitle)
        om.addAction(theme.icon("playlist-play"), "Playlist (.m3u)…", self._open_files)
        open_b.setMenu(om)
        open_b.setPopupMode(QToolButton.InstantPopup)
        self.snap_b = self._tbtn("Snapshot", "camera-outline", self.snapshot, "Save the current frame as a picture (S)")
        self.cast_b = self._tbtn("Cast to TV", "cast", self._cast, "Play on a Chromecast / Google TV")
        tools = self._tbtn("Tools", "tools", None, "Convert, subtitles, extensions")
        tm = QMenu(self)
        # Phase 88 (the owner's clutter check): Snapshot and Cast moved in here from the top bar
        self.snap_a = tm.addAction(theme.icon("camera-outline"), "Snapshot\tS", self.snapshot)
        self.cast_a = tm.addAction(theme.icon("cast"), "Cast to TV…", self._cast)
        tm.aboutToShow.connect(lambda: (self.snap_a.setEnabled(bool(self.current)),
                                        self.cast_a.setText(self.cast_b.text() + ("" if self.cast.cast else "…"))))
        tm.addSeparator()
        tm.addAction(theme.icon("swap-horizontal"), "Convert this file…", lambda: self._need_file() and
                     self.convert_requested.emit([self._current_file()]))
        tm.addAction(theme.icon("movie-edit-outline"), "Edit this video…", lambda: self._need_file() and
                     self.edit_requested.emit(self._current_file()))
        tm.addAction(theme.icon("music-note"), "Extract audio (MP3)…", self._extract_audio)
        tm.addSeparator()
        tm.addAction(theme.icon("subtitles-outline"), "Find subtitles online…", self._find_subs)
        tm.addAction(theme.icon("closed-caption-outline"), "Burn subtitles into a copy…", self._burn_subs)
        tm.addSeparator()
        self.scripts_a = tm.addAction(theme.icon("puzzle-outline"), "Extensions: open scripts folder…",
                                      self._open_scripts)
        self.engine_a = tm.addAction("")                    # (Phase 139: the version was on the page all the time)
        self.engine_a.setEnabled(False)
        tools.setMenu(tm)
        tools.setPopupMode(QToolButton.InstantPopup)
        self.engine_label = QLabel(objectName="hint")
        self.get_engine_b = QPushButton(theme.icon("download"), "Get full player engine")
        self.get_engine_b.clicked.connect(self._get_engine)
        self.panel_b = self._tbtn("Panel", "dock-right", self._toggle_panel, "Show / hide the side panel")
        self.panel_b.setCheckable(True)
        self.panel_b.setChecked(True)
        for w in (open_b, self.snap_b, self.cast_b, tools):
            tb.addWidget(w)
        self.snap_b.hide()                                 # (Phase 88: in Tools now – the buttons stay for their state)
        self.cast_b.hide()
        tb.addStretch()
        tb.addWidget(self.engine_label)
        tb.addWidget(self.get_engine_b)
        tb.addWidget(self.panel_b)

        # ---------------------------------------------------------- video + side panel
        self.side = SideTabs(self)
        self.side.setMinimumWidth(420)
        self.side.setUsesScrollButtons(False)
        self.side.setStyleSheet("QTabBar::tab { padding: 7px 9px; }")
        self.side.addTab(self._playlist_tab(), theme.icon("playlist-play"), "Playlist")
        self.side.addTab(self._tracks_tab(), theme.icon("subtitles-outline"), "Tracks")
        yield
        self.side.addTab(self._audio_tab(), theme.icon("equalizer-outline"), "Audio")
        yield
        self.side.addTab(self._video_tab(), theme.icon("tune-variant"), "Video")
        self.side.addTab(self._marks_tab(), theme.icon("bookmark-outline"), "Marks")       # Phase 64
        yield
        self._make_film_parts()
        from .tv_panel import TvPanel
        self.tv = TvPanel(self.s)
        self.tv.play.connect(self.play_channel)
        self.tv.play_film.connect(self.play_tv_film)
        self.tv.said.connect(self._tv_said)
        self.tv.planner.file_wanted.connect(lambda f: self.add([f]))
        self.tv.reconnect.connect(lambda ch: self.play_channel(ch, reconnect=True))
        self.tv.stop_requested.connect(lambda: (self.stop(), setattr(self, "_last_channel", None)))
        self.side.addTab(self.tv, theme.icon("television-classic"), "TV")
        self.side.setIconSize(QSize(16, 16))
        self._side_names = [self.side.tabText(i) for i in range(self.side.count())]     # Phase 139 (_fit_tabs)
        self.side.currentChanged.connect(lambda _i: (self._fit_tabs(), self._load_lines()))
        yield

        self.cast_bar = QFrame(objectName="card")
        cb = QHBoxLayout(self.cast_bar)
        self.cast_label = QLabel("")
        cb.addWidget(QLabel("", pixmap=theme.icon("cast-connected", theme.ACCENT).pixmap(20, 20)))
        cb.addWidget(self.cast_label, 1)
        stop_cast = QPushButton(theme.icon("cast-off"), "Stop casting")
        stop_cast.clicked.connect(self._stop_cast)
        cb.addWidget(stop_cast)
        self.cast_bar.hide()

        stage = QWidget(objectName="mediaRoom")
        stage.setAttribute(Qt.WA_StyledBackground, True)             # (Phase 141: pure grey around the video)
        sl = QVBoxLayout(stage)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(4)
        self.home = self._make_home()                                # Phase 145b: "Continue watching" while nothing plays
        self.stage = QStackedWidget()
        self.stage.addWidget(self.home)
        self.stage.addWidget(self.engine.widget)
        sl.addWidget(self.stage, 1)
        sl.addWidget(self.cast_bar)
        self.split = QSplitter()
        self.split.addWidget(stage)
        self.split.addWidget(self.side)
        self.split.setStretchFactor(0, 1)
        self.split.setSizes([860, 390])
        yield

        # ---------------------------------------------------------- controls
        self.controls = QWidget()
        cl = QVBoxLayout(self.controls)
        cl.setContentsMargins(0, 2, 0, 0)
        cl.setSpacing(2)
        self.now = QLabel("", objectName="hint")
        self.seek_s = SeekBar()
        self.seek_s.scrub.connect(self._scrub)
        self.seek_s.sliderReleased.connect(lambda: self._seek_abs(self.seek_s.value() / 10))
        self.seek_s.sliderMoved.connect(lambda v: self.time.setText(self._time_text({"pos": v / 10, "dur": self._dur})))
        self.time = QLabel("0:00 / 0:00", objectName="hint")
        top = QHBoxLayout()
        top.addWidget(self.seek_s, 1)
        top.addWidget(self.time)
        self.live_b = QToolButton()                        # Phase 145b: live TV that was paused: back to now
        self.live_b.setText("Live")
        self.live_b.setToolTip("Back to now")
        self.live_b.clicked.connect(self.go_live)
        self.live_b.hide()
        top.addWidget(self.live_b)
        row = QHBoxLayout()
        self.play_b = self._cbtn("play", self.toggle, "Play / pause (Space)", big=True)
        prev_b = self._cbtn("skip-previous", lambda: self._step(-1), "Previous (P)")
        back_b = self._cbtn("rewind-10", lambda: self._seek_rel(-10), "Back 10 s (←)")
        fwd_b = self._cbtn("fast-forward-10", lambda: self._seek_rel(10), "Forward 10 s (→)")
        next_b = self._cbtn("skip-next", lambda: self._step(1), "Next (N)")
        stop_b = self._cbtn("stop", self.stop, "Stop")
        for w in (prev_b, back_b, self.play_b, fwd_b, next_b, stop_b):
            row.addWidget(w)
        # Phase 88 – the "not available yet" rule: dimmed until there is something to play, and it says so
        playing = lambda: bool(self.current) or bool(getattr(self.cast, "cast", None))      # noqa: E731
        ready.needs(self.play_b, lambda: playing() or self.playlist.count() > 0 or
                    (self._last_kind == "tv" and getattr(self, "_last_channel", None) is not None),
                    "Open something to play")
        for w in (back_b, fwd_b, stop_b):
            ready.needs(w, playing, "Play something first")
        for w in (prev_b, next_b):
            ready.needs(w, lambda: self.playlist.count() > 1, "Add more to the playlist")
        row.addSpacing(8)
        self.loop = QComboBox()
        for label, v in (("No repeat", "off"), ("Repeat one", "one"), ("Repeat all", "all")):
            self.loop.addItem(label, v)
        self.loop.setToolTip("Repeat")
        self.shuffle = QCheckBox("Shuffle")
        row.addWidget(self.loop)
        row.addWidget(self.shuffle)
        row.addStretch()
        self.mute_b = self._cbtn("volume-high", self._toggle_mute, "Mute (M)")
        self.vol = JumpSlider(Qt.Horizontal)
        self.vol.setRange(0, self.s.player_max_volume if self.engine.full else 100)
        self.vol.setValue(self.s.player_volume)
        self.vol.setFixedWidth(120)
        self.vol.valueChanged.connect(self._vol_changed)
        self.vol_label = QLabel(f"{self.s.player_volume}%", objectName="hint")
        self.vol_label.setMinimumWidth(38)
        self.speed = QComboBox()
        for v in pc.SPEEDS:
            self.speed.addItem(f"{v:g}×", v)
        self.speed.setCurrentIndex(pc.SPEEDS.index(1.0))
        self.speed.setToolTip("Speed (the pitch stays natural)")
        self.speed.currentIndexChanged.connect(lambda: self.engine.set_speed(self.speed.currentData()))
        self.min_b = self._cbtn("arrow-collapse-all", self.toggle_minimal, "Minimal view: only the video (Ctrl+H)")
        self.min_b.setCheckable(True)
        full = self._cbtn("fullscreen", self.toggle_fullscreen, "Full screen (F)")
        self.pip_b = self._cbtn("picture-in-picture-bottom-right", lambda: self.pip_requested.emit(self.pip_b.isChecked()),
                                "Picture in picture")
        self.pip_b.setCheckable(True)
        self.rec_b = self._cbtn("record-rec", self.toggle_record,
                                "Record (Ctrl+R)")
        self.rec_b.setCheckable(True)
        self.ab_b = QToolButton()                          # Phase 64: A-B loop
        self.ab_b.setText("A-B")
        self.ab_b.setCheckable(True)
        self.ab_b.setToolTip("A-B loop (L)")
        self.ab_b.clicked.connect(lambda: (self.ab_b.setChecked(self.ab != [None, None]), self.ab_loop()))
        row.insertWidget(row.count() - 1, self.ab_b)
        # Phase 88 (the owner's clutter check): Repeat, Shuffle, A-B, Record, Minimal view and Picture in picture go
        # into one "More" menu; A-B, Record, Minimal and PiP show on the row only while they are on (to see and stop)
        self.more_b = QToolButton(objectName="more")
        self.more_b.setIcon(theme.icon("dots-horizontal"))
        self.more_b.setToolTip("More")
        self.more_b.setIconSize(QSize(20, 20))
        self.more_b.setPopupMode(QToolButton.InstantPopup)
        self.more_b.setMenu(self._more_menu())
        row.insertWidget(row.count() - 1, self.more_b)
        for w in (self.loop, self.shuffle):
            w.hide()
        ready.needs(self.ab_b, playing, "Play something first")
        ready.needs(self.snap_b, lambda: bool(self.current), "Play a video first")
        for w in (self.rec_b, self.mute_b, self.vol, self.vol_label, self.speed, self.min_b, self.pip_b, full):
            row.addWidget(w)
        for w in (self.ab_b, self.rec_b, self.min_b, self.pip_b):
            w.setVisible(False)                            # (shown while on)
        self.resume_row = QWidget()                        # Phase 64: "continuing where you stopped"
        rr = QHBoxLayout(self.resume_row)
        rr.setContentsMargins(0, 0, 0, 0)
        self.resume_l = QLabel("", objectName="hint")
        self.restart_b = QPushButton(theme.icon("restart"), "Start from the beginning")
        self.restart_b.clicked.connect(self._start_over)
        rr.addWidget(self.resume_l)
        rr.addWidget(self.restart_b)
        rr.addStretch()
        self.resume_row.hide()
        self._resume_hide = QTimer(self, singleShot=True, interval=15000)
        self._resume_hide.timeout.connect(self.resume_row.hide)
        cl.addWidget(self.now)
        cl.addWidget(self.resume_row)
        cl.addWidget(self._make_next_row())
        cl.addLayout(top)
        cl.addLayout(row)
        for w in self.controls.findChildren(QWidget):     # clicking them keeps the keys with the Player
            w.setFocusPolicy(Qt.NoFocus)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        yield
        lay.addWidget(self.topbar)
        lay.addWidget(self.split, 1)
        lay.addWidget(self.controls)
        self.setAcceptDrops(True)
        yield

        # one key map for the app window and the video window (see player_keys.py)
        self.fs_bar = FullscreenBar(self)
        from ..film_peek import Peek                            # Phase 145b: pictures over the seek bar
        self._bars = (self.seek_s, self.fs_bar.seek)
        self.peek = Peek(lambda t, img: [b.seen.emit(t, img) for b in self._bars if isValid(b)])
        for b in self._bars:
            b.peek = self.peek
        self.engine_started()
        self._cursor = None
        self._bar_seen = 0.0
        self.apply_settings()
        self._filtering = False                 # the app-wide key filter is on only while the Player is shown

        self._dur = 0.0
        self._film: tuple = ("", 0)
        self.engine.set_volume(self.s.player_volume)
        self._update_engine_ui()
        self.timer = QTimer(self, interval=250)
        self.timer.timeout.connect(self._poll)
        self.timer.start()

    # ================================================================ building
    def _more_menu(self) -> QMenu:
        """Phase 88: the less used controls of the row, in one menu (their buttons stay, hidden, for their state)."""
        m = QMenu(self)
        rep_m = m.addMenu(theme.icon("repeat"), "Repeat")
        grp = []
        for i in range(self.loop.count()):
            a = rep_m.addAction(self.loop.itemText(i), lambda i=i: self.loop.setCurrentIndex(i))
            a.setCheckable(True)
            grp.append(a)
        shuf = m.addAction(theme.icon("shuffle-variant"), "Shuffle", lambda: self.shuffle.toggle())
        shuf.setCheckable(True)
        nxt = m.addAction(theme.icon("skip-next"), "Next episode by itself",
                          lambda: setattr(self.s, "player_next_episode", not self.s.player_next_episode))
        nxt.setCheckable(True)
        self._sleep_menu(m)
        m.addSeparator()
        ab = m.addAction(theme.icon("ab-testing"), "A-B loop\tL", lambda: self.ab_b.click())
        rec = m.addAction(theme.icon("record-rec"), "Record the stream\tCtrl+R", lambda: self.rec_b.click())
        m.addSeparator()
        mini = m.addAction(theme.icon("arrow-collapse-all"), "Minimal view\tCtrl+H", lambda: self.min_b.click())
        pip = m.addAction(theme.icon("picture-in-picture-bottom-right"), "Picture in picture",
                          lambda: self.pip_b.click())
        for a in (ab, rec, mini, pip):
            a.setCheckable(True)

        def sync():
            for i, a in enumerate(grp):
                a.setChecked(i == self.loop.currentIndex())
            shuf.setChecked(self.shuffle.isChecked())
            nxt.setChecked(self.s.player_next_episode)
            playing = bool(self.current) or bool(getattr(self.cast, "cast", None))
            ab.setEnabled(playing)
            ab.setChecked(self.ab != [None, None])
            rec.setEnabled(playing or bool(self.recording))
            rec.setChecked(bool(self.recording))
            mini.setChecked(self.minimal)
            pip.setChecked(self.pip)
        m.aboutToShow.connect(sync)
        return m

    def _tbtn(self, text, icon, fn, tip):
        b = QToolButton()
        b.setIcon(theme.icon(icon))
        b.setText(text)
        b.setToolTip(tip)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        if fn:
            b.clicked.connect(fn)
        return b

    def _cbtn(self, icon, fn, tip, big=False):
        b = QToolButton()
        b.setIcon(theme.icon(icon))
        b.setToolTip(tip)
        b.setIconSize(QSize(26, 26) if big else QSize(20, 20))
        b.clicked.connect(fn)
        return b

    def _playlist_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.playlist = QListWidget()
        self.playlist.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.playlist.setDragDropMode(QAbstractItemView.InternalMove)
        self.playlist.itemDoubleClicked.connect(lambda it: self.play_item(self.playlist.row(it)))
        lay.addWidget(self.playlist, 1)
        row = QHBoxLayout()
        for text, icon, fn in (("Add", "plus", self._open_files), ("Remove", "minus", self._remove_selected),
                               ("Clear", "playlist-remove", self._clear_playlist), ("Save", "content-save-outline",
                                                                                    self._save_playlist)):
            b = QToolButton(icon=theme.icon(icon))
            b.setText(text)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.clicked.connect(fn)
            row.addWidget(b)
            if text == "Remove":                           # Phase 88: the "not available yet" rule
                ready.needs(b, lambda: bool(self.playlist.selectedItems()), "Select something in the playlist first")
            elif text != "Add":
                ready.needs(b, lambda: self.playlist.count() > 0, "The playlist is empty")
        row.addStretch()
        lay.addLayout(row)
        from .empty_note import EmptyNote
        self.empty_note = EmptyNote(self.playlist, "playlist-play", "Nothing to play yet – drop files here", "Open files…",
                                    self._open_files)
        return w

    def _tracks_tab(self):
        w = QWidget()
        both = QVBoxLayout(w)
        form = QFormLayout()
        both.addLayout(form)
        self.audio_box = QComboBox()
        self.audio_box.activated.connect(lambda: self.engine.set_track("audio", self.audio_box.currentData()))
        self.audio_delay = QDoubleSpinBox(suffix=" s", decimals=2, singleStep=0.05, minimum=-30, maximum=30)
        self.audio_delay.valueChanged.connect(lambda v: self.engine.set("audio-delay", v))
        self.sub_box = QComboBox()
        self.sub_box.activated.connect(lambda: (self.engine.set_track("sub", self.sub_box.currentData()),
                                                QTimer.singleShot(200, self._tracks_chosen)))
        self.sub2_box = QComboBox()                            # Phase 145b: two at once (the second one above)
        self.sub2_box.setToolTip("A second subtitle, shown at the top")
        self.sub2_box.activated.connect(lambda: (self.engine.set_track("sub2", self.sub2_box.currentData()),
                                                 QTimer.singleShot(200, self._tracks_chosen)))
        self.sub_delay = QDoubleSpinBox(suffix=" s", decimals=2, singleStep=0.1, minimum=-120, maximum=120)
        self.sub_delay.valueChanged.connect(lambda v: self.engine.set("sub-delay", v))
        self.sub_delay.setToolTip("Subtitle delay (G / H)")
        self.sub_size = QSlider(Qt.Horizontal)
        self.sub_size.setRange(50, 250)
        self.sub_size.setValue(100)
        self.sub_size.valueChanged.connect(lambda v: self.engine.set("sub-scale", v / 100))
        self.sub_pos = QSlider(Qt.Horizontal)
        self.sub_pos.setRange(50, 100)
        self.sub_pos.setValue(100)
        self.sub_pos.valueChanged.connect(lambda v: self.engine.set("sub-pos", v))
        load = QPushButton(theme.icon("file-document-outline"), "Load subtitle file…")
        load.clicked.connect(self._load_subtitle)
        find = QPushButton(theme.icon("magnify"), "Find online…")
        find.clicked.connect(self._find_subs)
        brow = QHBoxLayout()
        brow.addWidget(load)
        brow.addWidget(find)
        form.addRow(QLabel("<b>Audio</b>"))
        form.addRow("Audio track", self.audio_box)
        form.addRow("Audio delay", self.audio_delay)
        form.addRow(QLabel("<b>Subtitles</b>"))
        form.addRow("Subtitle track", self.sub_box)
        form.addRow("Second subtitle", self.sub2_box)
        form.addRow("Subtitle delay", self.sub_delay)
        form.addRow("Size", self.sub_size)
        form.addRow("Position", self.sub_pos)
        form.addRow(brow)
        both.addWidget(self._make_lines(), 1)
        both.addWidget(moved_to_help())
        self.full_only = [self.audio_delay, self.sub2_box, self.sub_delay, self.sub_size, self.sub_pos, load, find, self.lines]
        self.tracks_tab = self._scroll(w)                      # (on a low window the lines are below, not the window higher)
        return self.tracks_tab

    def _audio_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        self.eq_on = QCheckBox("Equalizer")
        self.eq_on.toggled.connect(self._apply_audio)
        self.eq_preset = QComboBox()
        for name in pc.EQ_PRESETS:
            self.eq_preset.addItem(name)
        self.eq_preset.activated.connect(self._eq_preset)
        top.addWidget(self.eq_on)
        top.addWidget(self.eq_preset, 1)
        lay.addLayout(top)
        grid = QGridLayout()
        grid.setHorizontalSpacing(2)
        self.eq_sliders = []
        self.preamp = self._vslider(-20, 20, 0)
        grid.addWidget(self.preamp, 0, 0, Qt.AlignHCenter)
        grid.addWidget(QLabel("Pre", objectName="hint"), 1, 0, Qt.AlignHCenter)
        for i, label in enumerate(pc.EQ_LABELS, start=1):
            sl = self._vslider(-20, 20, 0)
            self.eq_sliders.append(sl)
            grid.addWidget(sl, 0, i, Qt.AlignHCenter)
            grid.addWidget(QLabel(label, objectName="hint"), 1, i, Qt.AlignHCenter)
        lay.addLayout(grid)
        lay.addWidget(moved_to_help())
        form = QFormLayout()
        self.widen = QSlider(Qt.Horizontal)
        self.widen.setRange(0, 100)
        self.room = QSlider(Qt.Horizontal)
        self.room.setRange(0, 100)
        self.normalize = QCheckBox("Volume normaliser")
        self.normalize.setToolTip("Volume normaliser")
        for s_ in (self.widen, self.room):
            s_.valueChanged.connect(self._apply_audio_later)
        self.normalize.toggled.connect(self._apply_audio)
        form.addRow("Spatializer (width)", self.widen)
        form.addRow("Room / hall", self.room)
        form.addRow(self.normalize)
        lay.addLayout(form)
        reset = QPushButton("Reset audio")
        reset.clicked.connect(self._reset_audio)
        lay.addWidget(reset, 0, Qt.AlignLeft)
        lay.addStretch()
        self._audio_timer = QTimer(self, singleShot=True, interval=150)
        self._audio_timer.timeout.connect(self._apply_audio)
        return self._scroll(w)

    def _vslider(self, lo, hi, v):
        s_ = QSlider(Qt.Vertical)
        s_.setRange(lo, hi)
        s_.setValue(v)
        s_.setMinimumHeight(120)
        s_.setToolTip("0 dB")
        s_.valueChanged.connect(lambda val, sl=s_: (sl.setToolTip(f"{val:+d} dB"), self._apply_audio_later(
            eq=True)))
        return s_

    def _video_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        form = QFormLayout()
        self.adjust = {}
        for key, label in (("brightness", "Brightness"), ("contrast", "Contrast"), ("saturation", "Saturation"),
                           ("hue", "Hue"), ("gamma", "Gamma")):
            s_ = QSlider(Qt.Horizontal)
            s_.setRange(-100, 100)
            s_.valueChanged.connect(lambda v, k=key: self._video_prop(k, v))
            s_.setToolTip("")
            self.adjust[key] = s_
            form.addRow(label, s_)
        self.aspect = QComboBox()
        for label, v in pc.ASPECTS:
            self.aspect.addItem(label, v)
        self.aspect.activated.connect(lambda: self._video_prop("aspect", self.aspect.currentData()))
        self.crop = QComboBox()
        for label, v in pc.CROPS:
            self.crop.addItem(label, v)
        self.crop.activated.connect(lambda: self._video_filter())
        self.trim = QSpinBox(suffix=" %", maximum=20)
        self.trim.setToolTip("Crop edges")
        self.trim.valueChanged.connect(lambda: self._video_filter())
        self.zoom_fill = QCheckBox("Zoom to fill the window")
        self.zoom_fill.toggled.connect(lambda v: self._video_prop("zoom_fill", v))
        rot = QHBoxLayout()
        left = QToolButton(icon=theme.icon("rotate-left"))
        left.setToolTip("Rotate left")
        left.clicked.connect(lambda: self._rotate(-90))
        right = QToolButton(icon=theme.icon("rotate-right"))
        right.setToolTip("Rotate right")
        right.clicked.connect(lambda: self._rotate(90))
        self.rot_label = QLabel("0°", objectName="hint")
        rot.addWidget(left)
        rot.addWidget(right)
        rot.addWidget(self.rot_label)
        rot.addStretch()
        self.deint = QCheckBox("Deinterlace")
        self.deint.setToolTip("Deinterlace")
        self.deint.toggled.connect(lambda v: self._video_prop("deinterlace", v))
        form.addRow("Aspect ratio", self.aspect)
        form.addRow("Crop to", self.crop)
        form.addRow("Trim edges", self.trim)
        form.addRow("", self.zoom_fill)
        form.addRow("Rotate", rot)
        form.addRow("", self.deint)
        lay.addLayout(form)
        lay.addWidget(QLabel("<b>Effects</b>"))
        eg = QGridLayout()
        self.effect_boxes = {}
        for n, (key, label) in enumerate(pc.EFFECT_LABELS.items()):
            cb = QCheckBox(label)
            if key == "motion":
                cb.setToolTip("Motion detection")
            cb.toggled.connect(lambda _v: self._video_filter())
            self.effect_boxes[key] = cb
            eg.addWidget(cb, n // 2, n % 2)
        lay.addLayout(eg)
        reset = QPushButton("Reset video")
        reset.clicked.connect(self._reset_video)
        lay.addWidget(reset, 0, Qt.AlignLeft)
        lay.addStretch()
        return self._scroll(w)

    @staticmethod
    def _scroll(w):
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sa.setWidget(w)
        return sa

    # ---- Phase 139: "Marks" was cut in half and "TV" was off the panel altogether
    def _fit_tabs(self) -> None:
        """All names when they fit; else the open tab in words, the others as icons (their names on hover)."""
        if not hasattr(self, "_side_names"):
            return
        bar, now = self.side.tabBar(), self.side.currentIndex()
        off = {i for i in range(self.side.count()) if not self.side.widget(i).isEnabled()}
        for i, name in enumerate(self._side_names):
            self.side.setTabText(i, name)
        words = bar.sizeHint().width() <= self.side.width()
        for i, name in enumerate(self._side_names):
            if not words and i != now:
                self.side.setTabText(i, "")
            if i not in off:
                self.side.setTabToolTip(i, "" if words or i == now else name)

    def _update_engine_ui(self):
        full = self.engine.full
        self.engine_a.setVisible(bool(full))
        self.engine_a.setText(f"Engine: mpv {self.engine.version}" if full and self.engine.version else "Engine: mpv")
        self.engine_label.setVisible(not full)
        if full:
            self.engine_label.setText(f"Engine: mpv {self.engine.version}" if self.engine.version else "Engine: mpv")
            self.get_engine_b.hide()
        else:
            self.engine_label.setText("Basic engine")
            self.get_engine_b.setVisible(True)
            tip = "Needs the full player engine (button at the top right)"
            for i in (2, 3):
                self.side.widget(i).setEnabled(False)
                self.side.setTabToolTip(i, tip)
            for wdg in self.full_only:
                wdg.setEnabled(False)
                wdg.setToolTip(tip)
            self.snap_b.setToolTip("Save the current frame as a picture")
        self.scripts_a.setEnabled(full)

    # ================================================================ playlist
    def add(self, paths, play: bool = True):
        first = None
        for p in self._expand(paths):
            if not any(self.playlist.item(i).data(Qt.UserRole) == p for i in range(self.playlist.count())):
                name = os.path.basename(p) if os.path.exists(p) else p
                ext = os.path.splitext(p)[1].lower()
                li = QListWidgetItem(theme.icon("music-note" if ext in CATEGORIES["Music"] else "movie-open-outline",
                                                theme.MUTED), name)
                li.setData(Qt.UserRole, p)
                li.setToolTip(p)
                self.playlist.addItem(li)
            first = first or p
        if play and first:
            self.play_path(first)
        return first

    def _expand(self, paths) -> list[str]:
        out = []
        for p in paths:
            if "://" not in p:
                p = os.path.normpath(p)
            if os.path.isdir(p):
                if pc.classify_disc(p) in ("dvd", "bluray"):
                    self.play_disc(pc.Disc(pc.classify_disc(p), p, os.path.basename(p)))
                    continue
                for root, _d, files in os.walk(p):
                    out += [os.path.join(root, f) for f in sorted(files) if _is_media_path(f)]
            elif os.path.splitext(p)[1].lower() in PLAYLIST_EXTS and os.path.isfile(p):
                out += self._read_playlist(p)
            elif pc.is_subtitle(p):
                if self.current:
                    self._add_sub_file(p)
            elif os.path.isfile(p) or "://" in p:        # anything the user picks is tried
                out.append(p)
        return out

    @staticmethod
    def _read_playlist(path) -> list[str]:
        base = os.path.dirname(path)
        out = []
        try:
            lines = open(path, encoding="utf-8-sig", errors="replace").read().splitlines()
        except OSError:
            return out
        for line in lines:
            line = line.strip()
            if line.lower().startswith("file") and "=" in line:          # .pls
                line = line.split("=", 1)[1].strip()
            elif not line or line.startswith(("#", "[")) or "=" in line and "://" not in line:
                continue
            p = line if "://" in line or os.path.isabs(line) else os.path.normpath(os.path.join(base, line))
            out.append(p)
        return out

    def _save_playlist(self):
        if not self.playlist.count():
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save playlist", os.path.join(self.s.download_dir, "Playlist.m3u"),
                                              "Playlist (*.m3u)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n")
                for i in range(self.playlist.count()):
                    f.write(self.playlist.item(i).data(Qt.UserRole) + "\n")

    def _remove_selected(self):
        rows = sorted((self.playlist.row(it) for it in self.playlist.selectedItems()), reverse=True)
        cur = self._current_row()
        for r in rows:
            if r == cur:
                self._stop_removed()             # what's playing leaves the list: it stops (like VLC)
                self._after_removed = r
            self.playlist.takeItem(r)
        if self._after_removed is not None:
            self._after_removed = min(self._after_removed - sum(1 for r in rows if r < self._after_removed),
                                      self.playlist.count())

    def _clear_playlist(self):
        if self._current_row() >= 0:
            self._stop_removed()
        self.playlist.clear()
        self._after_removed = None

    def _current_row(self) -> int:
        """Row of the item that is playing (-1 when it isn't in the list)."""
        if not self.current:
            return -1
        for i in range(self.playlist.count()):
            if self.playlist.item(i).data(Qt.UserRole) == self.current:
                return i
        return -1

    def _stop_removed(self):
        self.stop()
        self.now.setText("Removed from the playlist – stopped.")

    def play_item(self, row: int):
        if 0 <= row < self.playlist.count():
            self.play_path(self.playlist.item(row).data(Qt.UserRole))

    def play_path(self, path: str, options: dict | None = None, title: str = ""):
        """Play a local file (finished or still downloading) or a URL/stream."""
        if path.startswith("file://"):                # e.g. playlists saved by VLC
            path = QUrl(path).toLocalFile() or path
        local = "://" not in path
        if local and not os.path.exists(path) and \
                not os.path.exists(path + ".part") and not os.path.exists(path + ".udpart"):
            for i in range(self.playlist.count()):
                it = self.playlist.item(i)
                if it.data(Qt.UserRole) == path:
                    it.setForeground(QColor(theme.MUTED))
                    it.setToolTip("This file was moved or deleted")
            self.now.setText(f"{os.path.basename(path)} no longer exists – it was moved or deleted.")
            return
        if self.recording:
            self.toggle_record()
        self._remember_now()                     # (Phase 64: the file you leave keeps its place)
        self.tv.stopped()
        self._after_removed = None
        self._last_kind = "file"
        self._item = None
        self.current, self.current_title = path, title or (os.path.basename(path) if os.path.exists(path) else path)
        self._clear_ab(quiet=True)
        self._resume_at = self.memory.resume_pos(path) if getattr(self.s, "player_resume", True) else None
        self._resume_at = self._resume_at or 0.0
        self._ended_handled = False
        self._error_shown = False
        options = self._new_film(options)
        self._show_stage()
        for i in range(self.playlist.count()):   # (before casting, so Next/Previous move on from here)
            if self.playlist.item(i).data(Qt.UserRole) == path:
                self.playlist.setCurrentRow(i)
        if self.cast.cast:
            self._cast_current()
            return
        if "://" in path and not path.startswith(("dvd://", "bd://", "file://")):
            self.now.setText(f"Opening {path} …")
            self.engine.stop()                  # so the finished previous file doesn't count as "ended" again
            self._ended_handled = True
            full = self.engine.full
            run_in_thread(lambda: resolve_stream(path, self.s, full),
                          lambda r, want=path: self._play_resolved(r, want),
                          lambda e, want=path: self.current == want and self.now.setText(f"Can't open the stream: {e}"))
        else:
            self.engine.load(path, options, start=self._resume_at)
            self.now.setText(self.current_title)
            self._show_resume()
        for i in range(self.playlist.count()):
            if self.playlist.item(i).data(Qt.UserRole) == path:
                self.playlist.setCurrentRow(i)
        self._refresh_marks()
        self._reapply_fx()
        QTimer.singleShot(1200, self._refresh_tracks)

    def _play_resolved(self, r: dict, want: str = ""):
        if want and want != self.current:
            return                              # the user picked something else meanwhile
        self._ended_handled = False
        self.current_title = r.get("title") or self.current
        self.engine.load(r["url"], {"aid": "auto", "sid": "auto", "secondary-sid": "no"} if self.engine.full else None,
                         audio_files=r.get("audio"), headers=r.get("headers"), start=self._resume_at)
        self.now.setText(self.current_title)
        self._show_resume()
        QTimer.singleShot(1500, self._refresh_tracks)

    def play_channel(self, ch, reconnect: bool = False):
        """Play an IPTV channel (from the TV tab) with the headers its provider asks for. `reconnect`: the
        same channel again after the stream dropped – a recording carries on in a new part file."""
        keep_recording = reconnect and self.recording
        if self.recording:
            self.engine.record("") if keep_recording else self.toggle_record()
        if not reconnect:
            self._remember_now()
        self._item = None
        self._clear_ab(quiet=True)
        self._resume_at = 0.0
        self.current, self.current_title = ch.url, ch.name
        self._last_kind, self._last_channel = "tv", ch
        self._ended_handled = False
        self._error_shown = False
        options = self._new_film({"#live": True}, remembered=False)
        self._show_stage()
        if self.cast.cast:
            self._cast_current()
            return
        self.engine.load(ch.url, options, headers=ch.headers)
        if keep_recording:
            base, ext = os.path.splitext(self.recording)
            m = re.match(r"(.*) \(part (\d+)\)$", base)
            self.recording = f"{m.group(1)} (part {int(m.group(2)) + 1}){ext}" if m else f"{base} (part 2){ext}"
            self.engine.record(self.recording)
        self.now.setText(("📻 " if ch.kind == "radio" else "📺 ") + self.tv.now_text(ch))
        self.osd(ch.name)
        self._reapply_fx()
        QTimer.singleShot(1500, self._refresh_tracks)

    def play_disc(self, disc: pc.Disc):
        url, opts = pc.disc_source(disc)
        if disc.kind == "vcd":
            self.add(pc.vcd_files(disc.root))
            return
        if not self.engine.full:
            QMessageBox.information(self, "Player", "DVD and Blu-ray playback needs the full player engine.")
            return
        self.play_path(url, opts, disc.title)

    def _play_disc_url(self, url, opts, title):
        if not self.engine.full:
            QMessageBox.information(self, "Player", "DVD and Blu-ray playback needs the full player engine.")
            return
        self.play_path(url, opts, title)

    def _current_file(self) -> str:
        return self.current if self.current and os.path.exists(self.current) else ""

    # ================================================================ transport
    def toggle(self):
        if self.cast.cast:
            run_in_thread(self.cast.toggle, lambda _r: None, lambda e: self.now.setText(e))
            return
        st = self.engine.state()
        if st["idle"] or not self.current:
            if self._last_kind == "tv" and getattr(self, "_last_channel", None) is not None:
                self.tv.play_channel(self._last_channel)
            elif self._last_kind == "tv_film" and self._last_item is not None:
                self.play_tv_film(self._last_item)
            elif self.playlist.count():
                row = self._after_removed if self._after_removed is not None else self.playlist.currentRow()
                self.play_item(min(max(0, row), self.playlist.count() - 1))
            else:
                self.osd("Nothing to play – open a file, a stream or a TV channel")
        else:
            if not st["paused"] and self._live_now is not None:
                self.osd("TV paused – it goes on from here (what is sent meanwhile is kept in memory)")
            self.engine.toggle()

    def stop(self):
        if self.recording:
            self.toggle_record()
        self._remember_now()
        self._clear_ab(quiet=True)
        if self.tv.playing_channel() is not None:
            self._last_channel = self.tv.playing_channel()
        self.tv.stopped()
        if self.cast.cast:
            self._stop_cast(resume=False)
        self.engine.stop()
        self._item = None
        self.current, self.current_title = "", ""          # nothing is loaded any more
        self._ended_handled = True
        self.now.setText("")
        self.resume_row.hide()
        self._refresh_marks()
        for box in (self.audio_box, self.sub_box, self.sub2_box):
            box.clear()
        self._new_film(remembered=False)
        self._show_stage()

    def _seek_rel(self, secs):
        if self.cast.cast:
            pos, _d = self.cast.position()
            self.cast.seek(pos + secs)
        elif self._live_now is not None:
            self._live_seek(self._pos() + secs)
        else:
            self.engine.seek(secs, relative=True)

    def _scrub(self, secs):
        """The knob is being dragged: the film goes along (nearest key frame – exact when it is let go)."""
        if not self.cast.cast and self.current:
            self.engine.scrub(secs + (self._live_now[0] if self._live_now is not None else 0.0))

    def _seek_abs(self, secs):
        if self.cast.cast:
            self.cast.seek(secs)
        elif self._live_now is not None:                       # (the bar shows only the part that is kept)
            self._live_seek(self._live_now[0] + secs)
        else:
            self.engine.seek(secs)

    def _step(self, d):
        n = self.playlist.count()
        if not n:
            return
        cur = self._current_row()
        if cur < 0 and self._after_removed is not None:     # the playing item was removed: go on from its place
            cur = self._after_removed - (1 if d > 0 else 0)
            self._after_removed = None
            if not (0 <= cur + d < n) and self.loop.currentData() != "all":
                return
        elif cur < 0:
            cur = self.playlist.currentRow()
        if self.shuffle.isChecked() and n > 1:
            r = random.choice([i for i in range(n) if i != cur])
        else:
            r = cur + d
            if r >= n or r < 0:
                if self.loop.currentData() != "all":
                    return
                r %= n
        self.play_item(r)

    def _speed_step(self, d):
        i = max(0, min(self.speed.count() - 1, self.speed.currentIndex() + d))
        self.speed.setCurrentIndex(i)

    def _sub_delay_step(self, d):
        self.sub_delay.setValue(round(self.sub_delay.value() + d, 2))

    def _vol_changed(self, v):
        self.s.player_volume = v
        self.vol_label.setText(f"{v}%")
        if self.cast.cast:
            self.cast.volume(v / 100)
        else:
            self.engine.set_volume(v)

    def _toggle_mute(self):
        st = self.engine.state()
        self.engine.set_mute(not st["muted"])

    def _poll(self):
        if self.cast.cast:
            try:
                pos, dur = self.cast.position()
            except Exception:  # noqa: BLE001
                pos, dur = 0.0, 0.0
            st = {"pos": pos, "dur": dur, "paused": False, "idle": False, "eof": False, "title": self.current_title,
                  "volume": self.vol.value(), "muted": False}
        else:
            st = self.engine.state()
        self._live_state(st)
        self._dur = st["dur"]
        if not self.seek_s.isSliderDown():
            self.seek_s.setRange(0, int(st["dur"] * 10))
            self.seek_s.setValue(int(st["pos"] * 10))
            self.time.setText(self._time_text(st))
        self.play_b.setIcon(theme.icon("play" if st["paused"] or st["idle"] else "pause"))
        self.mute_b.setIcon(theme.icon("volume-off" if st["muted"] else "volume-high"))
        if st["eof"] and not self._ended_handled and self.current and self.tv.playing_channel() is not None:
            self._ended_handled = True           # a live stream dropped: reconnect, don't jump in the playlist
            QTimer.singleShot(2000, lambda: self.tv.retry() or (self.tv.playing_channel() is not None and
                                                                self.now.setText("The channel stopped sending.")))
        self._film_changed(st)
        self._poll_film(st)
        self._poll_memory(st)
        if st["eof"] and not self._ended_handled and self.current:
            self._ended_handled = True
            if self._remembered():
                self.memory.remember(self._memkey(), st["dur"], st["dur"], self.current_title)   # (finished: from 0)
            mode = self.loop.currentData()
            if mode == "one":
                self._ended_handled = False
                self.engine.seek(0)
                self.engine.play()
            else:
                self._film_ended()
        errs = [e for e in self.engine.errors if not re.search(r"hwdevice|hwdec|cuda|vaapi|vdpau|d3d11|nvdec",
                                                                 e, re.I)]
        if errs and not st["dur"] and self.current and not self.cast.cast and not self._error_shown:
            self._error_shown = True
            self.now.setText(f"Can't play {self.current_title}: {errs[-1][:160]}")
        self._fullscreen_bar(st)
        self._remote_state = {"title": self.current_title, "pos": round(st["pos"], 1), "dur": round(st["dur"], 1),
                              "paused": st["paused"] or st["idle"], "volume": self.vol.value(),
                              "muted": st["muted"], "casting": bool(self.cast.cast),
                              "playlist": [self.playlist.item(i).text() for i in range(min(200, self.playlist.count()))],
                              "playlist_id": self._playlist_id(), "max_volume": self.vol.maximum(),
                              "index": self.playlist.currentRow()}

    def _film_changed(self, st: dict) -> None:
        """Phase 145b: another film (or none), or its length known now: chapters, bookmarks and pictures for the seek bar."""
        now = (self.current, round(st["dur"]))
        if now != self._film:
            self._film = now
            path = self._current_file() if st["dur"] and not self.cast.cast else ""
            self.peek.open(path)
            self.peek.length(st["dur"])
        self._show_chapters()

    # ================================================================ Phase 64: where you stopped, A-B loop, marks
    def _remembered(self) -> bool:
        """Files and web videos keep their place – TV channels (live) don't."""
        return bool(self.current) and self.tv.playing_channel() is None and not self.cast.cast and \
            not (self._item is not None and self._item.kind == "archive")

    def _remember_now(self):
        if not self._remembered():
            return
        try:
            st = self.engine.state()
        except Exception:  # noqa: BLE001
            return
        if st.get("dur"):
            self.memory.remember(self._memkey(), st["pos"], st["dur"], self.current_title)
        self._keep_tracks()
        self.memory.save()

    def _poll_memory(self, st: dict):
        now = time.monotonic()
        if self._remembered() and st["dur"] and not st["idle"] and now - self._mem_tick >= 5:
            self._mem_tick = now
            self.memory.remember(self._memkey(), st["pos"], st["dur"], self.current_title)
            self._keep_tracks()
            if now - getattr(self, "_mem_saved", 0) >= 30:
                self._mem_saved = now
                self.memory.save()
        a, b = self.ab
        if a is not None and b is not None and not self.engine.full and st["dur"] and not st["paused"]:
            if st["pos"] >= b or st["pos"] < a - 1.0:          # (the Qt engine: the page loops)
                self.engine.seek(a)

    def _show_resume(self):
        if self._resume_at:
            self.resume_l.setText(f"Continuing where you stopped ({_t(self._resume_at)}).")
            self.resume_row.show()
            self._resume_hide.start()
            self.osd(f"Continuing at {_t(self._resume_at)}")
        else:
            self.resume_row.hide()

    def _start_over(self):
        if self.current:
            self.memory.forget_position(self._memkey())
            self.engine.seek(0)
            self.engine.play()
        self._resume_at = 0.0
        self.resume_row.hide()

    def _pos(self) -> float:
        try:
            return float(self.engine.state().get("pos") or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0

    def ab_loop(self):
        """L: the loop's start, then its end (it repeats that part), then off."""
        if not self.current:
            return
        a, b = self.ab
        pos = self._pos()
        if a is None:
            self.ab = [pos, None]
            self.osd(f"A-B loop: start {_t(pos)} – press L at the end")
        elif b is None:
            if pos <= a + 0.3:
                self.osd("A-B loop: the end must come after the start")
                return
            self.ab = [a, pos]
            self.engine.set_ab(a, pos)
            self.osd(f"A-B loop: {_t(a)} → {_t(pos)} (L: off)")
        else:
            self._clear_ab()
            return
        self._ab_look()

    def _clear_ab(self, quiet: bool = False):
        if self.ab != [None, None]:
            self.ab = [None, None]
            self.engine.set_ab(None, None)
            if not quiet:
                self.osd("A-B loop off")
        self._ab_look()

    def _ab_look(self):
        a, b = self.ab
        if not hasattr(self, "ab_b"):
            return
        self.ab_b.setChecked(a is not None)
        self.ab_b.setVisible(a is not None)                # (Phase 88: on the row only while a loop is set)
        self.ab_b.setText("A-B" if a is None else (f"A {_t(a)} →" if b is None else f"{_t(a)}–{_t(b)}"))

    # ---- bookmarks
    def _marks_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.marks_title = QLabel("Play something to set bookmarks in it.", objectName="hint")
        self.marks_title.setWordWrap(True)
        self.marks_list = QListWidget()
        self.marks_list.itemDoubleClicked.connect(lambda it: self._seek_abs(it.data(Qt.UserRole)))
        add = QPushButton(theme.icon("bookmark-plus-outline"), "Add here")
        add.setToolTip("A bookmark at the playhead (Ctrl+B)")
        add.clicked.connect(self.add_bookmark)
        ren = QPushButton(theme.icon("pencil-outline"), "Rename")
        ren.clicked.connect(self._rename_bookmark)
        rem = QPushButton(theme.icon("delete-outline"), "Delete")
        rem.clicked.connect(self._remove_bookmark)
        btns = QHBoxLayout()
        for b in (add, ren, rem):
            b.setFocusPolicy(Qt.NoFocus)
            btns.addWidget(b)
        self._marks_buttons = (add, ren, rem)
        self._chapters: list[tuple[float, str]] = []           # Phase 145b
        self.chapters_l = QLabel("Chapters", objectName="hint")
        self.chapters_list = QListWidget()
        self.chapters_list.itemActivated.connect(lambda it: self._seek_abs(it.data(Qt.UserRole)))
        self.chapters_list.itemClicked.connect(lambda it: self._seek_abs(it.data(Qt.UserRole)))
        for w_ in (self.chapters_l, self.chapters_list):
            w_.hide()
            lay.addWidget(w_, 1 if w_ is self.chapters_list else 0)
        lay.addWidget(self.marks_title)
        lay.addWidget(self.marks_list, 1)
        lay.addLayout(btns)
        lay.addWidget(moved_to_help())
        return w

    def _refresh_marks(self):
        if not hasattr(self, "marks_list"):
            return
        self.marks_list.clear()
        live = not self._remembered()
        for b in self._marks_buttons:
            b.setEnabled(not live)
        if live:
            self.marks_title.setText("Play a file or a web video to set bookmarks in it." if not self.current else
                                     "TV channels are live – no bookmarks there.")
            return
        marks = self.memory.bookmarks(self._memkey())
        self.marks_title.setText(f"Bookmarks in {self.current_title}" if marks else
                                 f"No bookmarks in {self.current_title} yet – Add here (Ctrl+B).")
        for t, name in marks:
            it = QListWidgetItem(f"{_t(t)}   {name}" if name else _t(t))
            it.setData(Qt.UserRole, t)
            self.marks_list.addItem(it)

    # ---- chapters (Phase 145b)
    def _show_chapters(self) -> None:
        """The film's own chapters: in the list over the bookmarks, and as gaps in the seek bar."""
        got = self.engine.chapters() if self.current and not self.cast.cast else []
        if got != self._chapters:
            self._chapters = got
            self.chapters_list.clear()
            for t, name in got:
                it = QListWidgetItem(f"{_t(t)}   {name}")
                it.setData(Qt.UserRole, t)
                self.chapters_list.addItem(it)
            for w in (self.chapters_l, self.chapters_list):
                w.setVisible(bool(got))
        for b in self._bars:
            b.show_film(got, [t for t, _n in self.memory.bookmarks(self._memkey())] if self._remembered() else [], self.ab)

    def jump_chapter(self, d: int) -> None:
        if not self._chapters:
            self.osd("This film has no chapters")
            return
        pos = self._pos()
        at = [t for t, _n in self._chapters]
        i = next((k for k in range(len(at) - 1, -1, -1) if at[k] <= pos + 0.3), 0)
        i = i + 1 if d > 0 else (i if pos - at[i] > 3 else i - 1)      # (back: first to this chapter's start, as on a CD)
        if i >= len(at):
            self.osd("The last chapter")
            return
        i = max(0, i)
        self._seek_abs(at[i])
        self.osd(f"{self._chapters[i][1]}   {_t(at[i])}")

    def add_bookmark(self):
        if not self._remembered():
            self.osd("Bookmarks are for files and web videos")
            return
        pos = self._pos()
        i = self.memory.add_bookmark(self._memkey(), pos)
        self.memory.save()
        self._refresh_marks()
        if i >= 0:
            self.marks_list.setCurrentRow(i)
            self.osd(f"Bookmark at {_t(pos)}")

    def _rename_bookmark(self):
        r = self.marks_list.currentRow()
        if r < 0 or not self.current:
            return
        old = self.memory.bookmarks(self._memkey())[r][1]
        name, ok = QInputDialog.getText(self, "Bookmark", "Name:", text=old)
        if ok:
            self.memory.rename_bookmark(self._memkey(), r, name)
            self.memory.save()
            self._refresh_marks()
            self.marks_list.setCurrentRow(r)

    def _remove_bookmark(self):
        r = self.marks_list.currentRow()
        if r < 0 or not self.current:
            return
        self.memory.remove_bookmark(self._memkey(), r)
        self.memory.save()
        self._refresh_marks()

    def jump_bookmark(self, direction: int):
        if not self._remembered():
            return
        t = self.memory.next_bookmark(self._memkey(), self._pos(), direction)
        if t is None:
            self.osd("No bookmark " + ("after" if direction > 0 else "before") + " this point")
            return
        self._seek_abs(t)
        self.osd(f"Bookmark {_t(t)}")

    # ================================================================ tracks & subtitles
    def _refresh_tracks(self):
        tracks = self.engine.tracks()
        for box, kind, none, which in ((self.audio_box, "audio", "No sound", "audio"), (self.sub_box, "sub", "Subtitles off", "sub"),
                                       (self.sub2_box, "sub", "Off", "sub2")):
            on = self.engine.track_id(which) if self.engine.full else None
            box.blockSignals(True)
            box.clear()
            box.addItem(none, 0)
            sel = 0
            for t in tracks:
                if t.get("type") != kind:
                    continue
                label = " · ".join(x for x in (t.get("title") or "", (t.get("lang") or "").upper(),
                                               t.get("codec") or "", "external" if t.get("external") else "") if x)
                box.addItem(f"{t.get('id')}. {label or 'Track'}", t.get("id"))
                if t.get("id") == on if on is not None else (t.get("selected") and which != "sub2"):
                    sel = box.count() - 1
            box.setCurrentIndex(sel)
            box.blockSignals(False)

    def _tracks_chosen(self) -> None:
        self._refresh_tracks()
        self._keep_tracks()
        self._load_lines()

    def _burn_subs(self):
        """Phase 66: Video & Audio → Converter → Burn in subtitles, with this video and the subtitles shown now."""
        if not self._need_file():
            return
        sub = ""
        try:
            on = self.engine.track_id("sub") if self.engine.full else None        # (Phase 145b: not the second one)
            for t in self.engine.tracks():
                if t.get("type") == "sub" and t.get("selected") and t.get("external-filename") and on in (None, t.get("id")):
                    sub = t["external-filename"]
        except Exception:  # noqa: BLE001
            pass
        self.burn_subs_requested.emit(self._current_file(), sub)

    def _load_subtitle(self):
        exts = " ".join(f"*{e}" for e in sorted(pc.SUB_EXTS))
        path, _ = QFileDialog.getOpenFileName(self, "Load subtitle", os.path.dirname(self._current_file() or ""),
                                              f"Subtitles ({exts});;All files (*)")
        if path:
            self._add_sub_file(path)

    def _add_sub_file(self, path):
        same = next((t for t in self.engine.tracks() if t.get("type") == "sub" and t.get("external-filename")
                     and os.path.normcase(os.path.abspath(t["external-filename"])) ==
                     os.path.normcase(os.path.abspath(path))), None)
        try:
            if same:                                    # already loaded (same name as the video) -> select it
                self.engine.set_track("sub", same.get("id"))
            else:
                self.engine.add_subtitle(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.information(self, "Subtitles", str(e))
            return
        self.now.setText(f"Subtitles: {os.path.basename(path)}")
        QTimer.singleShot(400, self._tracks_chosen)

    def _find_subs(self):
        if not self.engine.full:
            QMessageBox.information(self, "Subtitles", "Loading subtitle files needs the full player engine.")
            return
        dlg = SubtitleDialog(self.s, self._current_file(), self)
        if dlg.exec() and dlg.result_path:
            self._add_sub_file(dlg.result_path)

    # ================================================================ audio / video effects
    def _eq_preset(self):
        gains = pc.EQ_PRESETS[self.eq_preset.currentText()]
        for sl, g in zip(self.eq_sliders, gains):
            sl.blockSignals(True)
            sl.setValue(int(g))
            sl.setToolTip(f"{int(g):+d} dB")
            sl.blockSignals(False)
        self.eq_on.setChecked(True)
        self._apply_audio()

    def _apply_audio_later(self, *_a, eq=False):
        if eq and not self.eq_on.isChecked():
            self.eq_on.blockSignals(True)
            self.eq_on.setChecked(True)
            self.eq_on.blockSignals(False)
        self._audio_timer.start()

    def _apply_audio(self, *_a):
        self.afx = pc.AudioFx(eq_on=self.eq_on.isChecked(), gains=[s_.value() for s_ in self.eq_sliders],
                              preamp=self.preamp.value(), widen=self.widen.value() / 100,
                              room=self.room.value() / 100, normalize=self.normalize.isChecked())
        self.engine.set("af", pc.audio_filter(self.afx))

    def _reset_audio(self):
        for s_ in [self.preamp, *self.eq_sliders, self.widen, self.room]:
            s_.blockSignals(True)
            s_.setValue(0)
            s_.blockSignals(False)
        self.eq_on.setChecked(False)
        self.normalize.setChecked(False)
        self.eq_preset.setCurrentIndex(0)
        self._apply_audio()

    def _video_prop(self, key, value):
        setattr(self.vfx, key, value)
        props = pc.video_properties(self.vfx)
        mpv_key = {"aspect": "video-aspect-override", "zoom_fill": "panscan", "rotate": "video-rotate"}.get(key, key)
        self.engine.set(mpv_key, props[mpv_key])

    def _rotate(self, d):
        self._video_prop("rotate", (self.vfx.rotate + d) % 360)
        self.rot_label.setText(f"{self.vfx.rotate}°")

    def _video_filter(self):
        self.vfx.crop = self.crop.currentData()
        self.vfx.trim = self.trim.value()
        self.vfx.effects = {k for k, cb in self.effect_boxes.items() if cb.isChecked()}
        vf = pc.video_filter(self.vfx)
        if self.s.player_hwdec:             # CPU filters need decoded frames copied back from the GPU
            self.engine.set("hwdec", "auto-copy-safe" if vf else "auto-safe")
        self.engine.set("vf", vf)

    def _reset_video(self):
        for s_ in self.adjust.values():
            s_.setValue(0)
        self.aspect.setCurrentIndex(0)
        self.crop.setCurrentIndex(0)
        self.trim.setValue(0)
        self.zoom_fill.setChecked(False)
        self.deint.setChecked(False)
        for cb in self.effect_boxes.values():
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)
        self.vfx = pc.VideoFx()
        self.rot_label.setText("0°")
        for k, v in pc.video_properties(self.vfx).items():
            self.engine.set(k, v)
        self.engine.set("vf", "")

    def _reapply_fx(self):
        if not self.engine.full:
            return
        af = pc.audio_filter(self.afx)
        vf = pc.video_filter(self.vfx)
        self.engine.set("af", af)
        self.engine.set("vf", vf)
        for k, v in pc.video_properties(self.vfx).items():
            self.engine.set(k, v)

    # ================================================================ snapshot / tools
    def snapshot_dir(self) -> str:
        return self.s.player_snapshot_dir or os.path.join(self.s.download_dir, "Snapshots")

    def snapshot(self) -> str:
        if self.engine.state()["idle"] or not self.current:
            self.osd("Nothing is playing – no snapshot")
            return ""
        folder = self.snapshot_dir()
        os.makedirs(folder, exist_ok=True)
        base = os.path.splitext(self.current_title or "Snapshot")[0][:80]
        base = re.sub(r'[\\/:*?"<>|]+', "_", base)
        path = os.path.join(folder, f"{base} {_t(self.engine.state()['pos']).replace(':', '-')}.png")
        n = 1
        while os.path.exists(path):
            n += 1
            path = path[:-4].rsplit(" (", 1)[0] + f" ({n}).png"
        if self.engine.snapshot(path):
            self.now.setText(f"Snapshot saved: <a href='{QUrl.fromLocalFile(folder).toString()}'>"
                             f"{os.path.basename(path)}</a>")
            self.now.setOpenExternalLinks(True)
            return path
        self.now.setText("Couldn't take a snapshot of this video.")
        return ""

    def _need_file(self) -> bool:
        if self._current_file():
            return True
        QMessageBox.information(self, "Player", "Play a file from your PC first – this works on files, not on "
                                                "streams or TV channels." if not self.current or "://" in self.current
                                else f"{os.path.basename(self.current)} no longer exists.")
        return False

    def _extract_audio(self):
        if not self._need_file():
            return
        f = self._current_file()
        out = os.path.join(self.s.download_dir, "Music", os.path.splitext(os.path.basename(f))[0] + ".mp3")
        self.now.setText("Extracting audio…")
        run_in_thread(lambda: pc.extract_audio([f], out, "mp3"),
                      lambda p: self.now.setText(f"Audio saved: {p}"), lambda e: self.now.setText(e))

    def _open_scripts(self):
        folder = self.engine.conf_dir / "scripts"
        QMessageBox.information(
            self, "Player extensions",
            "The Player runs mpv scripts: put Lua (.lua) or JavaScript (.js) files in the folder that opens next, "
            "then restart the app.\n\nThousands of free community scripts exist (e.g. on github.com/mpv-player/mpv/"
            "wiki/User-Scripts): SponsorBlock, auto-loading a whole folder, A-B loop, stats, thumbnails on the seek "
            "bar and more.\n\nYour own mpv options go in mpv.conf in the parent folder.")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ================================================================ open dialogs
    def _open_files(self):
        exts = " ".join(f"*{e}" for e in sorted(MEDIA_EXTS | PLAYLIST_EXTS))
        paths, _ = QFileDialog.getOpenFileNames(self, "Open media", "", f"Media ({exts});;All files (*)")
        if paths:
            self.add(paths)

    def _open_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Open a folder of videos or music")
        if d:
            self.add([d])

    def _open_disc(self):
        dlg = DiscDialog(self.s, self)
        dlg.play.connect(self._play_disc_url)
        dlg.play_files.connect(self.add)
        dlg.exec()

    def _open_network(self):
        clip = QGuiApplication.clipboard().text().strip()
        dlg = NetworkDialog(self, clip if "://" in clip and len(clip) < 2000 else "")
        if dlg.exec() and dlg.url.text().strip():
            url = dlg.url.text().strip()
            self.add([url])

    def _get_engine(self):
        from ..tools import app_root
        if not os.access(str(app_root()), os.W_OK):
            QMessageBox.warning(self, "Player", f"Can't write to {app_root()}. Run setup.bat instead.")
            return
        self.get_engine_b.setEnabled(False)
        self.get_engine_b.setText("Downloading… 0%")

        def prog(done, total):
            pct = int(done * 100 / total) if total else 0
            ui(lambda: self.get_engine_b.setText(f"Downloading… {pct}%"))

        def ok(_p):
            self.get_engine_b.setText("Restart the app to use it")
            QMessageBox.information(self, "Player", "The full player engine is installed. Restart the app to use it.")

        def fail(e):
            self.get_engine_b.setEnabled(True)
            self.get_engine_b.setText("Get full player engine")
            QMessageBox.warning(self, "Player", f"Download failed: {e}")
        run_in_thread(lambda: mpv_setup.download(prog), ok, fail)

    # ================================================================ views
    def _toggle_panel(self):
        self.side.setVisible(self.panel_b.isChecked())

    def toggle_minimal(self):
        self.minimal = not self.minimal
        self.min_b.setChecked(self.minimal)
        self.min_b.setVisible(self.minimal)                # (Phase 88: shown while on – a click turns it off)
        self._apply_view()

    def set_pip(self, on: bool) -> None:
        """(The main window tells the Player whether it is in picture-in-picture now.)"""
        self.pip = bool(on)
        self.pip_b.setChecked(self.pip)
        self.pip_b.setVisible(self.pip)
        self._apply_view()

    def toggle_fullscreen(self):
        self.fullscreen = not self.fullscreen
        self._apply_view()

    def _apply_view(self):
        hide = self.minimal or self.fullscreen
        self.topbar.setVisible(not hide)
        self.side.setVisible(not hide and self.panel_b.isChecked())
        self.controls.setVisible(not self.fullscreen and not self.pip)
        self.engine.osc((self.fullscreen and self.s.player_fs_osc) or self.pip)
        self.immersive.emit(self.minimal, self.fullscreen)
        if not self.fullscreen:
            self.fs_bar.hide()
        else:
            self._cursor = None                  # show the bar once so you see it's there
            self._bar_seen = time.monotonic()
        self.engine.widget.setFocus()            # keys keep working (the old focus may be hidden now)

    def _engine_key(self, action):
        app = QApplication.instance()
        if app.activeModalWidget() is not None or app.activePopupWidget() is not None:
            return                               # e.g. a queued key while the Open dialog is up
        self.do_action(action)

    # ================================================================ keyboard
    def apply_settings(self):
        """(Re)load the key map, jump lengths and full-screen control choice from Settings."""
        self.keys = pk.keymap(self.s.player_keys)
        self._by_key = pk.by_key(self.keys)
        self.engine.set_bindings(pk.mpv_bindings(self.keys))
        self.engine.osc((self.fullscreen and self.s.player_fs_osc) or self.pip)
        tip = {"play_pause": self.play_b}
        for action, w in tip.items():
            keys = " / ".join(self.keys.get(action, []))
            base = ready.own_tip(w).split(" (")[0]          # (Phase 88: its own tip, not "Open something to play")
            ready.set_tip(w, f"{base} ({keys})" if keys else base)

    def keys_active(self) -> bool:
        """Player keys apply while the Player is on screen and nothing else needs the keyboard."""
        app = QApplication.instance()
        if not self.isVisible() or app.activeModalWidget() is not None or app.activePopupWidget() is not None:
            return False
        if app.activeWindow() not in (self.window(), self.fs_bar):
            return False
        fw = app.focusWidget()
        if isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QKeySequenceEdit)):
            return False                     # typing a search / a delay value
        if isinstance(fw, QComboBox) and fw.isEditable():
            return False
        return True

    NAV_KEYS = {"Up", "Down", "Left", "Right", "PgUp", "PgDown", "Home", "End", "Return", "Enter"}

    def _widget_wants(self, key: str) -> bool:
        """Arrow keys etc. stay with a list, drop-down or slider you clicked in the side panel (TV channels,
        playlist, equalizer…). The controls under the video never take the keyboard (no focus)."""
        fw = QApplication.instance().focusWidget()
        if key not in self.NAV_KEYS or fw is None or not self.side.isAncestorOf(fw):
            return False
        return isinstance(fw, (QAbstractItemView, QComboBox, QAbstractSlider))

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t in (QEvent.KeyPress, QEvent.ShortcutOverride):
            if not self.keys_active():
                return False
            k = key_text(ev)
            action = self._by_key.get(k) or pk.MEDIA_QT.get(k)
            if not action or self._widget_wants(k):
                return False
            if t == QEvent.ShortcutOverride:
                ev.accept()                  # "this key is ours": no app-wide shortcut takes it
                return True
            if ev.isAutoRepeat() and action not in pk.REPEATABLE:
                return True                  # holding Space / F / S doesn't flicker or take 20 snapshots
            self.do_action(action)
            return True
        if t in (QEvent.MouseButtonDblClick, QEvent.Wheel) and not self.engine.full:
            # Qt engine: the picture sits in its own inner window, so test where the mouse is
            w = self.engine.widget
            try:
                inside = w.isVisible() and w.rect().contains(w.mapFromGlobal(ev.globalPosition().toPoint()))
            except AttributeError:
                inside = False
            if inside and self.keys_active_mouse():
                if t == QEvent.MouseButtonDblClick:
                    self.do_action("fullscreen")
                else:
                    self.do_action("vol_up" if ev.angleDelta().y() > 0 else "vol_down")
                return True
        return False

    def keys_active_mouse(self) -> bool:
        app = QApplication.instance()
        return self.isVisible() and app.activeModalWidget() is None and app.activePopupWidget() is None

    def do_action(self, action: str) -> None:
        """Run one Player action (from a key, the video window, the full-screen bar or the phone remote)."""
        short, medium = max(1, self.s.player_jump_short), max(1, self.s.player_jump_medium)
        acts = {
            "play_pause": self.toggle, "stop": self.stop, "fullscreen": self.toggle_fullscreen,
            "leave_fullscreen": self._leave_views, "minimal": self.toggle_minimal,
            "vol_up": lambda: self._vol_step(5), "vol_down": lambda: self._vol_step(-5),
            "mute": self._toggle_mute,
            "jump_short_back": lambda: self._jump(-short), "jump_short_fwd": lambda: self._jump(short),
            "jump_medium_back": lambda: self._jump(-medium), "jump_medium_fwd": lambda: self._jump(medium),
            "frame_next": lambda: self.engine.frame_step(False), "frame_prev": lambda: self.engine.frame_step(True),
            "next": lambda: self._next_go() if self._next_path else self._step(1), "prev": lambda: self._step(-1),
            "channel_next": lambda: self._channel(1), "channel_prev": lambda: self._channel(-1),
            "sub_cycle": self.cycle_subtitles, "audio_cycle": self.cycle_audio,
            "sub_delay_minus": lambda: self._sub_delay_step(-0.1), "sub_delay_plus": lambda: self._sub_delay_step(0.1),
            "channel_last": lambda: self.tv.last() or self.osd("No other channel was watched yet"),
            "tv_guide": self.tv.show_guide, "live": self.go_live,
            "what_said": self.what_said, "find_said": self.find_said,
            "speed_down": lambda: self._speed_step(-1), "speed_up": lambda: self._speed_step(1),
            "speed_normal": lambda: self.speed.setCurrentIndex(pc.SPEEDS.index(1.0)),
            "snapshot": self.snapshot, "record": self.toggle_record, "panel": self._panel_key,
            "open_files": self._open_files, "open_network": self._open_network,
            "ab_loop": self.ab_loop, "bookmark_add": self.add_bookmark,
            "chapter_next": lambda: self.jump_chapter(1), "chapter_prev": lambda: self.jump_chapter(-1),
            "bookmark_next": lambda: self.jump_bookmark(1), "bookmark_prev": lambda: self.jump_bookmark(-1),
        }
        fn = acts.get(action)
        if fn:
            fn()

    def osd(self, text: str):
        """Short message on the picture (and in the status line) – you see what a key did, also in full screen."""
        self.engine.show_text(text)
        self.fs_bar.info.setText(text)
        self._osd_text = text

    def _fullscreen_bar(self, st: dict):
        """Full screen: the app's control bar appears when the mouse moves and hides after 3 s."""
        if not self.fullscreen or self.s.player_fs_osc or not self.isVisible():
            if self.fs_bar.isVisible():
                self.fs_bar.hide()
            return
        if QGuiApplication.applicationState() != Qt.ApplicationActive:
            self.fs_bar.hide()                   # switched to another program: don't float over it
            return
        pos = QCursor.pos()
        now = time.monotonic()
        if pos != self._cursor:
            self._cursor = pos
            self._bar_seen = now
        over = self.fs_bar.isVisible() and self.fs_bar.geometry().contains(pos)
        if now - self._bar_seen < 3 or over or self.fs_bar.seek.isSliderDown():
            self.fs_bar.sync(st, self.current_title)
            if not self.fs_bar.isVisible():
                self.fs_bar.place()
                self.fs_bar.show()
        elif self.fs_bar.isVisible():
            self.fs_bar.hide()

    def release_files(self, paths: list[str]) -> None:
        """A file (or folder) is about to be deleted: stop playing it first, so Windows can delete it.
        Safe to call from any thread."""
        if threading.current_thread() is not threading.main_thread():
            done = threading.Event()

            def run():
                try:
                    self.release_files(paths)
                finally:
                    done.set()
            ui(run)
            done.wait(4)
            return
        self.home.let_go(paths)                                     # (Phase 145b: it takes pictures of the films)
        cur = os.path.normcase(os.path.abspath(self.current)) if self.current and "://" not in self.current else ""
        if not cur:
            return
        for p in paths:
            ap = os.path.normcase(os.path.abspath(p))
            if cur == ap or cur.startswith(ap.rstrip("\\/") + os.sep):
                if self.recording:
                    self.toggle_record()
                self.engine.stop()
                self.peek.let_go()
                end = time.monotonic() + 1.5
                while time.monotonic() < end and not self.engine.state()["idle"]:
                    time.sleep(0.03)
                _until_free(cur)
                self.current = ""
                self._new_film(remembered=False)
                self.now.setText("The file was deleted")
                break
        for i in range(self.playlist.count() - 1, -1, -1):        # deleted files leave the playlist
            ip = self.playlist.item(i).data(Qt.UserRole) or ""
            if "://" in ip:
                continue
            ap = os.path.normcase(os.path.abspath(ip))
            if any(ap == os.path.normcase(os.path.abspath(p)) or
                   ap.startswith(os.path.normcase(os.path.abspath(p)).rstrip("\\/") + os.sep) for p in paths):
                self.playlist.takeItem(i)

    def _leave_views(self):
        if self._next_cancel():                        # (Phase 145b: first the countdown to the next episode)
            return
        if self.fullscreen:
            self.toggle_fullscreen()
        elif self.pip:                                 # Esc in picture-in-picture: back to the normal Player
            self.pip_requested.emit(False)
        elif self.minimal:
            self.toggle_minimal()

    def _panel_key(self):
        self.panel_b.setChecked(not self.panel_b.isChecked())
        self._toggle_panel()

    def _vol_step(self, d):
        self.vol.setValue(max(0, min(self.vol.maximum(), self.vol.value() + d)))
        self.osd(f"Volume {self.vol.value()}%")

    def _jump(self, secs):
        self._seek_rel(secs)
        if self._live_now is not None:
            return self.osd("⏩" if secs > 0 else "⏪")
        st = self.engine.state()
        pos = max(0.0, min(st["dur"] or 1e9, st["pos"] + secs))
        n = f"{abs(secs) // 60} min" if abs(secs) >= 60 and abs(secs) % 60 == 0 else f"{abs(secs)} s"
        self.osd(f"{'⏩' if secs > 0 else '⏪'} {n}   {_t(pos)} / {_t(st['dur'])}")

    def _track_label(self, t: dict) -> str:
        return " · ".join(x for x in (str(t.get("id")), t.get("title") or "", (t.get("lang") or "").upper())
                          if x) or "Track"

    def cycle_subtitles(self):
        """V: next subtitle track; after the last one subtitles go off, then start again."""
        subs = [t for t in self.engine.tracks() if t.get("type") == "sub"]
        if not subs:
            self.osd("No subtitles in this video (Open → Subtitle file… or Tools → Find subtitles online)")
            return
        on = self.engine.track_id("sub") if self.engine.full else None
        cur = next((i for i, t in enumerate(subs) if (t.get("id") == on if on is not None else t.get("selected"))), None)
        nxt = 0 if cur is None else cur + 1
        if nxt >= len(subs):
            self.engine.set_track("sub", None)
            self.osd("Subtitles: off")
        else:
            self.engine.set_track("sub", subs[nxt].get("id"))
            self.osd(f"Subtitles: {self._track_label(subs[nxt])}")
        QTimer.singleShot(200, self._tracks_chosen)

    def cycle_audio(self):
        """B: next audio track (round and round)."""
        auds = [t for t in self.engine.tracks() if t.get("type") == "audio"]
        if not auds:
            self.osd("No audio track")
            return
        cur = next((i for i, t in enumerate(auds) if t.get("selected")), -1)
        t = auds[(cur + 1) % len(auds)]
        self.engine.set_track("audio", t.get("id"))
        self.osd(f"Audio: {self._track_label(t)}" + ("" if len(auds) > 1 else "  (only one track)"))
        QTimer.singleShot(200, self._tracks_chosen)

    def _channel(self, d):
        if self.tv.playing_channel() is not None:
            self.tv.step(d)
        else:
            self._step(d)

    # ================================================================ recording streams
    def toggle_record(self):
        if self.recording:
            self.engine.record("")
            done, self.recording = self.recording, ""
            self.rec_b.setChecked(False)
            self.rec_b.setVisible(False)

            def report():                        # mpv finishes the file a moment later
                if os.path.exists(done) and os.path.getsize(done) > 0:
                    self.osd(f"Recording saved: {os.path.basename(done)}")
                else:
                    self.osd("Nothing was recorded – the stream was already fully loaded (recording is for live "
                             "TV and streams)")
            QTimer.singleShot(1200, report)
            return
        if not self.current:
            self.osd("Play a TV channel or stream first")
            return
        if not self.engine.full:
            QMessageBox.information(self, "Record", "Recording needs the full player engine.")
            return
        folder = self.s.iptv_record_dir or os.path.join(self.s.download_dir, "TV recordings")
        os.makedirs(folder, exist_ok=True)
        import time as _time
        name = re.sub(r'[\\/:*?"<>|]+', "_", self.current_title or "Recording")[:80].strip() or "Recording"
        self.recording = os.path.join(folder, f"{name} {_time.strftime('%Y-%m-%d %H-%M-%S')}.mkv")   # MKV takes any stream as it is
        self.engine.record(self.recording)
        self.rec_b.setChecked(True)
        self.rec_b.setVisible(True)                        # (Phase 88: on the row while recording – click to stop)
        self.osd(f"● Recording to {os.path.basename(self.recording)}")

    # ================================================================ casting
    def _cast(self):
        if self.cast.cast:
            self._stop_cast()
            return
        f = self._current_file() or self._tv_stream()
        if not f:
            QMessageBox.information(self, "Cast", "Play a file from your PC or a TV channel first (web videos can "
                                                  "be cast from their own apps).")
            return
        dlg = CastDialog(self.cast, self)
        if not dlg.exec() or dlg.chosen is None:
            self.cast.stop_discovery()
            return
        self.now.setText("Connecting to the TV…")
        chosen = dlg.chosen
        run_in_thread(lambda: self.cast.connect(chosen), lambda _r: self._cast_current(),
                      lambda e: self.now.setText(f"Couldn't connect: {e}"))

    def _tv_stream(self) -> str:
        return self.current if (self.tv.playing_channel() is not None or self._item is not None) and self.current.startswith("http") else ""

    def _cast_current(self):
        url = self._tv_stream()
        if url:                                 # a TV channel: the TV fetches the stream itself
            ch = self.tv.playing_channel() or self._item
            if re.search(r"/live/[^/]+/[^/]+/\d+\.ts$", url):
                url = url[:-3] + ".m3u8"          # Xtream: TVs play the HLS version, not raw MPEG-TS
            ctype = "application/x-mpegURL" if ".m3u8" in url.lower() else "video/mp2t"
            if self._item is not None and self._item.kind != "archive":          # (Phase 145b: a film of the provider)
                ctype = "video/x-matroska" if url.lower().endswith(".mkv") else "video/mp4"
            name = getattr(getattr(self.cast.cast, "cast_info", None), "friendly_name", "TV")
            self.engine.pause()
            run_in_thread(lambda: self.cast.play(url, ctype, ch.name, None),
                          lambda _r: (self.cast_bar.show(), self.cast_label.setText(f"Casting to {name}: {ch.name}"),
                                      self.cast_b.setText("Stop casting")),
                          lambda e: self.now.setText(f"Cast failed: {e} (some channels only play in the app, "
                                                     "e.g. when the provider needs special headers)"))
            return
        f = self._current_file()
        if not f:
            return

        if pc.CastSession.is_dlna(self.cast.cast):          # DLNA TVs differ a lot: let the TV try the file itself
            self._start_cast(f)
            return

        def check():
            from ..converter import probe_media
            p = probe_media(f)
            return pc.cast_compatibility(f, p.vcodec if p.has_video else "", p.acodec if p.has_audio else "")

        def go(res):
            ok, msg = res
            if not ok:
                if QMessageBox.question(self, "Cast", msg + "\n\nConvert a TV copy now and cast it when it's ready?") \
                        != QMessageBox.Yes:
                    return
                self._convert_then_cast(f)
                return
            self._start_cast(f)
        run_in_thread(check, go, lambda e: self.now.setText(e))

    def _convert_then_cast(self, f):
        from ..converter import ConvertJob, run_job
        out_dir = str(paths.data_dir() / "cast")
        job = ConvertJob(inputs=[f], operation="convert", preset="mp4_h264", output_dir=out_dir)
        self.now.setText("Converting for the TV… 0%")
        token = self._cast_job = object()
        prog = lambda v: ui(lambda: self._cast_job is token and self.now.setText(  # noqa: E731
            f"Converting for the TV… {int(v)}%"))

        def done(path):
            # only if you're still casting this file (not stopped, and nothing else picked meanwhile)
            if self._cast_job is token and self.cast.cast and self.current == f:
                self._start_cast(path)
        run_in_thread(lambda: run_job(job, self.s, on_progress=prog), done,
                      lambda e: self._cast_job is token and self.now.setText(f"Conversion failed: {e}"))

    def _start_cast(self, path):
        import mimetypes
        if not self.cast_srv:
            self.cast_srv = pc.CastServer()
        url = self.cast_srv.share(path)
        subs = None
        sub = next((t for t in self.engine.tracks() if t.get("type") == "sub" and t.get("selected")
                    and t.get("external-filename")), None)
        if sub:
            vtt = os.path.join(str(paths.data_dir() / "cast"), "subs.vtt")
            try:
                import subprocess
                from ..tools import ffmpeg_exe
                os.makedirs(os.path.dirname(vtt), exist_ok=True)
                subprocess.run([ffmpeg_exe(), "-y", "-v", "error", "-i", sub["external-filename"], vtt], check=True,
                               creationflags=0x08000000 if os.name == "nt" else 0)
                subs = self.cast_srv.share(vtt)
            except Exception:  # noqa: BLE001
                subs = None
        pos = self.engine.state()["pos"]
        self.engine.pause()
        ext = os.path.splitext(path)[1].lower()
        ctype = {".mkv": "video/mp4", ".m4v": "video/mp4", ".mp4": "video/mp4", ".webm": "video/webm",
                 ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
                 ".wav": "audio/wav", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg"}.get(
            ext, mimetypes.guess_type(path)[0] or "video/mp4")
        if pc.CastSession.is_dlna(self.cast.cast):
            from ..dlna import mime_of
            ctype = mime_of(path)                       # (DLNA TVs want the real type, e.g. video/x-matroska)
        title = self.current_title

        def play():
            self.cast.play(url, ctype, title, subs)
            if pos > 5:
                self.cast.seek(pos)
        name = getattr(getattr(self.cast.cast, "cast_info", None), "friendly_name", "TV")
        run_in_thread(play, lambda _r: (self.cast_bar.show(), self.cast_label.setText(f"Casting to {name}: {title}"),
                                        self.cast_b.setText("Stop casting")),
                      lambda e: self.now.setText(f"Cast failed: {e}"))

    def _stop_cast(self, resume: bool = True):
        self._cast_job = None                    # a TV copy still being made is no longer wanted
        pos = 0.0
        try:
            pos, _d = self.cast.position()
        except Exception:  # noqa: BLE001
            pass
        run_in_thread(self.cast.stop, lambda _r: None, lambda _e: None)
        self.cast_bar.hide()
        self.cast_b.setText("Cast to TV")
        if pos and resume and self.current:
            self.engine.seek(pos)
            self.engine.play()

    # ================================================================ phone remote
    def remote_state(self) -> dict:
        return dict(self._remote_state)                # safe to call from any thread

    def remote_action(self, action: str, value=None, check=None):
        self.remote_cmd.emit(action, value, check)     # queued to the GUI thread

    def _playlist_id(self) -> int:
        import zlib
        return zlib.crc32("\n".join(self.playlist.item(i).data(Qt.UserRole) or ""
                                     for i in range(self.playlist.count())).encode("utf-8"))

    def _remote_do(self, action, value, check=None):
        if action == "play_index" and check and check != self._playlist_id():
            return                                   # the list changed since the phone showed it
        acts = {"toggle": self.toggle, "next": lambda: self._step(1), "prev": lambda: self._step(-1),
                "back": lambda: self._seek_rel(-10), "fwd": lambda: self._seek_rel(10), "stop": self.stop,
                "mute": self._toggle_mute, "fullscreen": self.toggle_fullscreen, "snapshot": self.snapshot}
        if action in acts:
            acts[action]()
        elif action == "seek" and value is not None:
            self._seek_abs(float(value))
        elif action == "volume" and value is not None:
            self.vol.setValue(int(value))
        elif action == "play_index" and value is not None:
            self.play_item(int(value))

    def showEvent(self, e):
        super().showEvent(e)
        if self.made:
            self._show_stage()
        if not self._filtering:
            theme.install_app_filter(self, (QEvent.KeyPress, QEvent.ShortcutOverride, QEvent.MouseButtonDblClick,
                                                 QEvent.Wheel))
            self._filtering = True
        if isinstance(self.engine, MpvEngine) and self.engine.p is None and not self.engine.closed:
            QTimer.singleShot(0, self._start_engine)         # (Phase 145b: in a thread)
        if isinstance(self.engine, MpvEngine):              # Phase 99: no ghost of the page shown before
            QTimer.singleShot(0, self.engine.repaint_surface)
            QTimer.singleShot(120, self.engine.repaint_surface)   # (and once more after the window settled)

    def hideEvent(self, e):
        super().hideEvent(e)
        if self._filtering and not self.isVisible():
            theme.remove_app_filter(self)
            self._filtering = False

    def _start_engine(self):
        if self.engine.closed:
            return
        self.engine.start()

    def engine_started(self) -> None:
        """Connected once: says the version, or why there is no engine."""
        if not isinstance(self.engine, MpvEngine):
            return

        def told():
            if self.engine.p is not None:
                self.engine_label.setText(f"Engine: mpv {self.engine.version}")
                self.engine_a.setText(self.engine_label.text())
            elif self.engine._made[1] is not None:
                self.now.setText(f"Player engine failed to start: {self.engine._made[1]}")
        self.engine.started.connect(told)

    # ================================================================ drag & drop, shutdown
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    not_here = Signal(list, str)              # 30 Dec 2026: dropped files that can't be played

    def dropEvent(self, e):
        files = drops.files_in(e.mimeData())
        if files:
            self.take_drop(files)
        else:
            self.add([u.toLocalFile() if u.isLocalFile() else u.toString() for u in e.mimeData().urls()])

    def take_drop(self, files: list[str]) -> None:
        """30 Dec 2026: a subtitle file belongs to the film that is on (before: it was "played" and the film was gone); films and
        songs play; a book or a photo is only named."""
        subs = [f for f in files if drops.ext_of(f) in pc.SUB_EXTS]
        films = [f for f in files if f not in subs and drops.usable(f, "player")]
        rest = [f for f in files if f not in subs and f not in films]
        if films:
            self.add(films)
        if subs and (films or self.current):
            QTimer.singleShot(1200 if films else 0, lambda: self._add_sub_file(subs[0]))    # (a film just put on is loading)
        elif subs:
            rest = subs + rest
        if rest:
            self.not_here.emit(rest, "player")

    def shutdown(self):
        self.timer.stop()
        self._remember_now()
        self._close_film_parts()
        self.memory.save()
        if self.recording:
            self.toggle_record()
        self.fs_bar.hide()
        self.peek.stop()
        for b in self._bars:
            b.close_all()
        self.tv.shutdown()
        theme.remove_app_filter(self)
        if self.cast.cast:
            self.cast.stop()
        if self.cast_srv:
            self.cast_srv.stop()
        from .. import config
        config.save(self.s)
        self.engine.terminate()
