"""Image galleries and photo posts through gallery-dl (~1,000 site modules): Instagram photos &
carousels, Pinterest, X/Twitter images, Reddit & Imgur galleries, Flickr, DeviantArt, Tumblr,
ArtStation, Pixiv, Danbooru-style boards, and many more.

Phase 37: gallery-dl runs as a **separate program** (`gallery_runner/gdl_main.py`, built into its own
gallery-dl.exe) and is never loaded into the app. Its licence (GPL-2.0 only) can't be combined into one program with
the app's (AGPL-3.0, because of PyMuPDF); two programs that only talk through a command line can be shipped side by
side. The app gives it a command line and reads the lines it prints:
  UDP-FILE <path> – a picture was saved · UDP-SKIP <path> – it was there already (resume) · [..][error] … on stderr.
Links are recognised with gallery-dl's own URL patterns, which the separate program prints once
(`--udp-patterns`) and the app keeps in `<data>/gallery-dl/patterns.json` (made again when gallery-dl changes).

Works like the other engines: pause/cancel (the program is stopped; files already saved are skipped on resume),
progress as files arrive, speed limit, cookies from the browser or the extension.
"""
from __future__ import annotations

import functools
import hashlib
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

from ..config import Settings
from ..models import DownloadItem
from ..system import NO_WINDOW
from ..tools import app_root
from .http_engine import DownloadError, DownloadStopped
from .ratelimit import TokenBucket
from .. import __version__ as _V
_UA = f"Rangvo/{_V}"          # (106.1: the name the app gives servers – was the old name)

log = logging.getLogger(__name__)

_IGNORED = {"directlink", "generic", "recursive", "noop", "test", "ytdl", "oauth", "update"}
PYPI_JSON = "https://pypi.org/pypi/gallery-dl/json"
_ERROR_RE = re.compile(r"^\[[^\]]*\]\[error\]\s*(.+)$")
_WARN_RE = re.compile(r"^\[[^\]]*\]\[warning\]\s*(.+)$")


# ---------------------------------------------------------------- the separate program
def runner_command() -> list[str] | None:
    """How to start gallery-dl: the packaged app's own gallery-dl\\gallery-dl.exe, or (run from source) this
    Python with gallery_runner/gdl_main.py. None = not installed."""
    if getattr(sys, "frozen", False):
        exe = app_root() / "gallery-dl" / ("gallery-dl.exe" if sys.platform == "win32" else "gallery-dl")
        return [str(exe)] if exe.exists() else None
    script = app_root() / "gallery_runner" / "gdl_main.py"
    if script.exists() and importlib.util.find_spec("gallery_dl") is not None:
        return [sys.executable, str(script)]
    return None


def available() -> bool:
    return runner_command() is not None


def override_dir() -> Path:
    """Where "Update gallery-dl" keeps a newer version for the packaged app (like yt-dlp's)."""
    from .. import APP_ID, paths
    base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" and not os.environ.get("UDP_DATA_DIR") else ""
    d = (Path(base) / APP_ID if base else paths.data_dir()) / "gallery-dl"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _runner_stamp() -> str:
    """Changes when the built-in gallery-dl changes (a rebuilt app / another package version)."""
    cmd = runner_command()
    if not cmd:
        return ""
    if getattr(sys, "frozen", False):
        try:
            st = os.stat(cmd[0])
            return f"exe:{st.st_size}:{int(st.st_mtime)}"
        except OSError:
            return ""
    try:
        from importlib.metadata import version
        return "pkg:" + version("gallery-dl")
    except Exception:  # noqa: BLE001
        return "pkg:?"


def _sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def updated_wheel() -> tuple[str, str]:
    """(path, version) of a checked newer gallery-dl from "Update gallery-dl" – only for the packaged app, only for
    this build of it, and only while the file is still exactly what was checked. ("", "") = the built-in one."""
    if not getattr(sys, "frozen", False) and not os.environ.get("UDP_GDL_OVERRIDE_TEST"):
        return "", ""
    try:
        d = override_dir()
        state = json.loads((d / "state.json").read_text())
        wheel = d / state.get("file", "")
        if not wheel.is_file() or state.get("runner") != _runner_stamp():
            return "", ""
        if _sha256_file(wheel) != state.get("sha256"):
            log.warning("the downloaded gallery-dl was changed on disk – using the built-in one")
            return "", ""
        return str(wheel), state.get("version", "")
    except (OSError, ValueError):
        return "", ""


def _env() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("UDP_GDL_WHEEL", None)
    wheel, _v = updated_wheel()
    if wheel:
        env["UDP_GDL_WHEEL"] = wheel
    return env


def _run(args: list[str], timeout: float = 60) -> subprocess.CompletedProcess:
    cmd = runner_command()
    if not cmd:
        raise DownloadError("Image gallery support (gallery-dl) is missing – run setup.bat")
    return subprocess.run(cmd + args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=_env(), creationflags=NO_WINDOW)


@functools.lru_cache(maxsize=1)
def version() -> str:
    try:
        r = _run(["--udp-version"], 60)
        return r.stdout.strip() or "?"
    except Exception:  # noqa: BLE001
        return "?"


# ---------------------------------------------------------------- recognising gallery links
_patterns: list | None = None
_patterns_lock = threading.Lock()


def _patterns_file() -> Path:
    from .. import paths
    d = paths.data_dir() / "gallery-dl"
    d.mkdir(parents=True, exist_ok=True)
    return d / "patterns.json"


def _load_patterns() -> list:
    """gallery-dl's URL patterns [(category, compiled)], in its own order – from the kept file, or asked from the
    separate program once (about half a second) when gallery-dl changed."""
    global _patterns
    with _patterns_lock:
        if _patterns is not None:
            return _patterns
        stamp = _runner_stamp() + "|" + updated_wheel()[1]
        raw = None
        f = _patterns_file()
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if data.get("stamp") == stamp and data.get("patterns"):
                raw = data["patterns"]
        except (OSError, ValueError):
            pass
        if raw is None and runner_command():
            try:
                r = _run(["--udp-patterns"], 120)
                data = json.loads(r.stdout)
                raw = data["patterns"]
                tmp = f.with_suffix(".tmp")
                tmp.write_text(json.dumps({"stamp": stamp, "version": data.get("version", ""), "patterns": raw}),
                               encoding="utf-8")
                os.replace(tmp, f)
            except Exception as e:  # noqa: BLE001
                log.warning("gallery-dl patterns not available: %s", e)
                raw = None
        out = []
        for entry in raw or []:
            try:
                cat, pat = entry[0], entry[1]
                flags = int(entry[2]) if len(entry) > 2 else 0
                out.append((cat, re.compile(pat, flags & (re.I | re.M | re.S | re.X))))
            except (re.error, ValueError, IndexError, TypeError):
                continue
        if raw is not None:            # (when gallery-dl is missing, try again next time instead of keeping "none")
            _patterns = out
        return out


def warm_up() -> None:
    """At start-up, in the background: have the patterns ready before the first link is added."""
    threading.Thread(target=_load_patterns, name="gallery-patterns", daemon=True).start()


def reset_patterns() -> None:
    global _patterns
    with _patterns_lock:
        _patterns = None
    is_gallery_url.cache_clear()


@functools.lru_cache(maxsize=2048)
def is_gallery_url(url: str) -> bool:
    """True when gallery-dl has a dedicated module for this site/page (not only its generic ones)."""
    if not url.lower().startswith(("http://", "https://")):
        return False
    for cat, rx in _load_patterns():
        if rx.match(url):
            return cat not in _IGNORED
    return False


# ---------------------------------------------------------------- updating
def update_gallery_dl() -> tuple[bool, str]:
    """Galleries change often. From source: pip installs the newest gallery-dl. The packaged app: the newest wheel
    from PyPI, checked against PyPI's SHA-256 for it, used from the next download on (by the separate program)."""
    if not getattr(sys, "frozen", False) and not os.environ.get("UDP_GDL_OVERRIDE_TEST"):
        from ..system import pip_upgrade              # (Phase 95: no pip warning shown as the result)
        ok, msg = pip_upgrade("gallery-dl")
        reset_patterns()
        version.cache_clear()
        return ok, msg
    return _update_wheel()


def _update_wheel(index_url: str = PYPI_JSON, timeout: float = 120) -> tuple[bool, str]:
    import urllib.request
    d = override_dir()
    try:
        req = urllib.request.Request(index_url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:          # noqa: S310 (fixed https address)
            info = json.load(r)
        new = str(info.get("info", {}).get("version", ""))
        wheel = next((u for u in info.get("urls", []) if u.get("packagetype") == "bdist_wheel"
                      and str(u.get("filename", "")).endswith("-py3-none-any.whl")), None)
        want = str((wheel or {}).get("digests", {}).get("sha256", "")).lower()
        if not wheel or not re.fullmatch(r"[0-9a-f]{64}", want) or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", new):
            return False, "Update failed: PyPI doesn't list a gallery-dl wheel with a checksum."
        if new == version():
            return True, f"gallery-dl {new} is already the newest version."
        url = str(wheel.get("url", ""))
        if not url.startswith("https://files.pythonhosted.org/"):
            return False, "Update failed: unexpected download address."
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:          # noqa: S310
            data = r.read()
        if hashlib.sha256(data).hexdigest() != want:
            return False, "Update failed: the download doesn't match PyPI's checksum – nothing was changed."
        name = f"gallery_dl-{new}-py3-none-any.whl"
        tmp = d / (name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, d / name)
        for old in d.glob("gallery_dl-*.whl"):
            if old.name != name:
                old.unlink(missing_ok=True)
        (d / "state.json").write_text(json.dumps({"version": new, "file": name, "sha256": want,
                                                  "runner": _runner_stamp()}))
        reset_patterns()
        version.cache_clear()
        return True, f"gallery-dl {new} downloaded and checked – it is used from the next download on."
    except (OSError, ValueError) as e:
        return False, f"Update failed: {e}"


# ---------------------------------------------------------------- downloading
class GalleryDownloader:
    def __init__(self, item: DownloadItem, settings: Settings,
                 global_limiter: TokenBucket | None = None,
                 stop_event: threading.Event | None = None):
        self.item = item
        self.settings = settings
        self.global_limiter = global_limiter or TokenBucket(0)
        self.stop_event = stop_event or threading.Event()
        self.lock = threading.Lock()
        self.files: list[str] = []
        self.errors: list[str] = []

    def snapshot_segments(self) -> list[dict]:
        return []

    def _args(self, save_dir: str) -> tuple[list[str], str | None]:
        """gallery-dl's command line for this item, and a temporary cookie file to delete afterwards."""
        s, item = self.settings, self.item
        args = ["--config-ignore", "--no-colors", "-d", save_dir,
                "-a", item.request_user_agent or s.user_agent,
                "--http-timeout", str(float(s.timeout)), "-R", str(int(s.max_retries)),
                "--Print", "after:UDP-FILE {_path}", "--Print", "skip:UDP-SKIP {_path}"]
        if not s.verify_ssl:
            args.append("--no-check-certificate")
        if s.proxy:
            args += ["--proxy", s.proxy]
        cookie_file = None
        if s.cookies_from_browser:
            args += ["--cookies-from-browser", s.cookies_from_browser]
        elif item.cookies_for(item.url):              # (only a login of this gallery's own website – Phase 26)
            from .media_engine import _cookie_file
            cookie_file = _cookie_file(item.cookies_for(item.url), item.url)
            if cookie_file:
                args += ["-C", cookie_file]
        limit = self.global_limiter.rate or (item.speed_limit_kbps * 1024)
        if limit:
            args += ["-r", str(int(limit))]
        return args + ["--", item.url], cookie_file

    def run(self) -> str:
        cmd = runner_command()
        if not cmd:
            raise DownloadError("Image gallery support needs gallery-dl – run setup.bat")
        item, s = self.item, self.settings
        if not item.save_dir:
            base = s.download_dir
            if s.use_categories:
                base = os.path.join(base, "Images")
            item.save_dir = base
        os.makedirs(item.save_dir, exist_ok=True)
        args, cookie_file = self._args(os.path.abspath(item.save_dir))
        item.note = "Collecting images…"
        try:
            proc = subprocess.Popen(cmd + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    encoding="utf-8", errors="replace", env=_env(), creationflags=NO_WINDOW)
        except OSError as e:
            if cookie_file:
                os.unlink(cookie_file)
            raise DownloadError(f"gallery-dl couldn't start: {e}") from None
        stderr_lines: list[str] = []

        def read_err():
            for line in proc.stderr:
                line = line.rstrip()
                stderr_lines.append(line)
                m = _ERROR_RE.match(line)
                if m:
                    self.errors.append(m.group(1))

        def watch_stop():
            while proc.poll() is None:
                if self.stop_event.wait(0.2):
                    proc.terminate()
                    return
        t_err = threading.Thread(target=read_err, daemon=True)
        t_stop = threading.Thread(target=watch_stop, daemon=True)
        t_err.start()
        t_stop.start()
        try:
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                if line.startswith(("UDP-FILE ", "UDP-SKIP ")):
                    self._count(line[9:])
            code = proc.wait()
        finally:
            t_err.join(5)
            if proc.poll() is None:
                proc.kill()
            if cookie_file:
                try:
                    os.unlink(cookie_file)
                except OSError:
                    pass
        if self.stop_event.is_set():
            raise DownloadStopped()
        if code == 64 and not self.files:            # gallery-dl: "no extractor for this URL"
            raise DownloadError("No image gallery found for this link")
        if not self.files:
            detail = self.errors[-1] if self.errors else next(
                (m.group(1) for ln in reversed(stderr_lines) if (m := _WARN_RE.match(ln))), "nothing was found")
            hint = ""
            low = detail.lower()
            if any(w in low for w in ("login", "authoriz", "401", "403", "cookies", "private")):
                hint = "  (Tip: Settings → Video sites → 'Use cookies from browser')"
            raise DownloadError(f"No images downloaded – {detail}{hint}")
        folder = os.path.commonpath(self.files) if len(self.files) > 1 else os.path.dirname(self.files[0])
        if os.path.isfile(folder):
            folder = os.path.dirname(folder)
        item.note = f"{len(self.files)} files"
        if self.errors:
            item.error = f"{len(self.errors)} file(s) failed: {self.errors[-1]}"[:300]
        return folder

    def _count(self, path: str) -> None:
        path = os.path.abspath(path.strip())
        if not path or not os.path.exists(path):
            return
        with self.lock:
            if path in self.files:
                return
            self.files.append(path)
            size = os.path.getsize(path)
            self.item.downloaded += size
            self.item.size = self.item.downloaded
            self.item.note = f"{len(self.files)} files"

