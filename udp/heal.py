"""Phase 134 (step 4 of the self-healing downloader) – yt-dlp repairs itself when a website has changed.

A video site changes its page, yt-dlp inside Rangvo can't read it any more ("Cannot parse data", "Unable to extract").
yt-dlp's makers usually publish a corrected build within a day or two. Then, for a site yt-dlp knows:

1. `get()` fetches yt-dlp's newest official build (its "nightly" releases on GitHub, which hold every correction so far),
   compares it with the release's own SHA-256 list and starts it once to see that it works and is newer;
2. the failed download runs once more with it, in a process of its own – the yt-dlp inside the app stays as it is, so
   nothing has to be restarted and no other site is affected;
3. it helped → the build stays and that website uses it from now on. It didn't → it is deleted again.

At most one look every 12 hours; never with the engine rule "Only when I ask"; never for a login, a removed video, a
limit or a protected (DRM) video – the failure doctor (doctor.py) decides. As soon as the app's own yt-dlp is as new, the
separate build is dropped by itself.

The other process: `python -m udp.heal <job file>` (the .exe: `Rangvo.exe --ytdlp-repair <job file>`). It answers in
lines of JSON; "stop" on its input ends it (a paused download – yt-dlp's .part files stay for resuming)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path

log = logging.getLogger(__name__)

RELEASE = "https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/latest/download/"
EVERY_S = 12 * 3600
_LOCK = threading.Lock()
_RUNNING = 0                      # processes at work (tests look at it)
_IN_CHILD = False                 # this IS the repaired reader's process: it never starts another one


class RepairedError(Exception):
    """What the repaired reader answered instead of the file."""

    def __init__(self, text: str, warnings=()):
        super().__init__(text)
        self.warnings = list(warnings)


# ------------------------------------------------------------------ the store
def folder() -> Path:
    from . import paths
    d = paths.data_dir() / "yt-dlp-repair"
    d.mkdir(parents=True, exist_ok=True)
    return d


def zip_path() -> Path:
    return folder() / "yt-dlp.zip"


def state() -> dict:
    try:
        st = json.loads((folder() / "state.json").read_text(encoding="utf-8"))
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(st: dict) -> None:
    tmp = folder() / "state.json.tmp"
    tmp.write_text(json.dumps(st), encoding="utf-8")
    os.replace(tmp, folder() / "state.json")


def _site(url: str) -> str:
    from .utils import host_of, site_key
    return site_key(host_of(url)) or host_of(url)


def _drop() -> None:
    st = state()
    try:
        zip_path().unlink(missing_ok=True)
    except OSError:                                    # (still read by a process that is ending: next time)
        log.info("the separate yt-dlp couldn't be deleted yet")
    _write({"tried": st["tried"]} if st.get("tried") else {})


def ready() -> bool:
    """A separate build is here, unchanged since it was checked, and newer than the app's own yt-dlp."""
    from .engine.media_engine import ytdlp_version
    from .engines import _newer
    st, z = state(), zip_path()
    if not st.get("version") or not z.exists():
        return False
    if not _newer(st["version"], ytdlp_version()):     # (yt-dlp was updated meanwhile: not needed any more)
        _drop()
        return False
    if hashlib.sha256(z.read_bytes()).hexdigest() != st.get("sha256"):
        log.warning("the separate yt-dlp was changed on disk – not used")
        return False
    return True


def knows(url: str) -> bool:
    """This website is read by the repaired yt-dlp."""
    return not _IN_CHILD and _site(url) in (state().get("sites") or []) and ready()


def note() -> str:
    """For Settings → Features & engines."""
    st = state()
    sites = st.get("sites") or []
    if not sites or not ready():
        return ""
    return f"repaired build {st['version']} in use for {', '.join(sites[:4])}" + (" …" if len(sites) > 4 else "")


# ------------------------------------------------------------------ getting a newer build
def may_help(url: str, settings) -> bool:
    from .engine import media_engine
    return not _IN_CHILD and getattr(settings, "engine_updates", "notify") != "manual" and media_engine._dedicated(url)


def _get(name: str) -> bytes:
    import urllib.request
    from .engine.media_engine import _UA
    req = urllib.request.Request(RELEASE + name, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=60) as r:          # noqa: S310 (fixed https address)
        return r.read(60_000_000)


def get(settings) -> bool:
    """True when a newer build than the app's own is ready to try – one that is here already, or a new one (fetched at
    most once in 12 hours)."""
    from .engine.media_engine import _zip_version, ytdlp_version
    from .engines import _newer
    with _LOCK:
        st = state()
        if 0 <= time.time() - float(st.get("tried") or 0) < EVERY_S:
            return ready()
        try:
            sums = _get("SHA2-256SUMS").decode("utf-8", "replace")
            want = next((ln.split()[0].lower() for ln in sums.splitlines()
                         if len(ln.split()) == 2 and ln.split()[1].lstrip("*") == "yt-dlp"), "")
            if ready() and want == st.get("sha256"):
                _write({**st, "tried": time.time()})
                return True
            data = _get("yt-dlp") if re.fullmatch(r"[0-9a-f]{64}", want) else b""
        except OSError as e:                            # (offline, GitHub not reachable: not the try of the day)
            log.info("no newer yt-dlp could be fetched: %s", e)
            return ready()
        st = {**st, "tried": time.time()}
        _write(st)
        if not data or hashlib.sha256(data).hexdigest() != want:
            log.warning("the newer yt-dlp doesn't match its release's checksum – not used")
            return ready()
        tmp = folder() / "new.zip"
        tmp.write_bytes(data)
        try:
            version = _zip_version(str(tmp))
            if not version or not _newer(version, ytdlp_version()):
                log.info("yt-dlp %s is not newer than the app's own", version or "?")
                return ready()
            try:
                answer = _run({"do": "check", "zip": str(tmp)}, timeout=90)
            except (RepairedError, OSError) as e:
                log.warning("the newer yt-dlp doesn't start: %s", e)
                return ready()
            if answer.get("version") != version:
                return ready()
            try:
                os.replace(tmp, zip_path())
            except OSError as e:                       # (Windows: another download is reading the old one right now)
                log.info("the newer yt-dlp can't take its place yet: %s", e)
                _write({k: v for k, v in st.items() if k != "tried"})
                return ready()
            _write({**st, "version": version, "sha256": want, "sites": st.get("sites") or []})
            log.info("yt-dlp %s fetched and checked for a site that changed", version)
            return True
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:                            # (written over next time)
                pass


def keep(url: str) -> None:
    """It helped: this website uses it from now on."""
    with _LOCK:
        st = state()
        if st.get("version"):
            st["sites"] = list(dict.fromkeys([*(st.get("sites") or []), _site(url)]))[-200:]
            _write(st)


def no_help(url: str) -> None:
    """It didn't help: this website doesn't use it, and without any other website it is deleted again."""
    with _LOCK:
        st = state()
        st["sites"] = [s for s in st.get("sites") or [] if s != _site(url)]
        if st["sites"]:
            _write(st)
        elif _RUNNING == 0:
            _drop()


# ------------------------------------------------------------------ the process that uses it
def _command(job_file: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--ytdlp-repair", job_file]
    return [sys.executable, "-m", "udp.heal", job_file]


def _write_job(job: dict) -> str:
    fd, path = tempfile.mkstemp(prefix="udp_ytdlp_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(job, f)
    return path


def _run(job: dict, on_event=None, stop: threading.Event | None = None, timeout: float = 0) -> dict:
    """Start the process, pass on what it says, and return its last answer."""
    global _RUNNING
    from .system import NO_WINDOW
    from .tools import app_root
    path = _write_job(job)
    p = None
    _RUNNING += 1
    try:
        p = subprocess.Popen(_command(path), stdin=subprocess.PIPE, stdout=subprocess.PIPE,      # noqa: S603
                             stderr=subprocess.DEVNULL, cwd=str(app_root()), creationflags=NO_WINDOW)
        done = threading.Event()

        def watch():                                    # (pause / remove, or it hangs)
            end = time.monotonic() + timeout if timeout else None
            while not done.wait(0.2):
                if (stop is not None and stop.is_set()) or (end and time.monotonic() > end):
                    try:
                        p.stdin.write(b"stop\n")
                        p.stdin.flush()
                    except OSError:
                        pass
                    if not done.wait(6):
                        p.kill()
                    return
        threading.Thread(target=watch, daemon=True, name="ytdlp-repair").start()
        last: dict = {}
        try:
            for line in p.stdout:
                try:
                    msg = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if "progress" in msg:
                    if on_event is not None:
                        on_event(msg["progress"])
                else:
                    last = msg
            p.wait(10)
        finally:
            done.set()
        if "error" in last:
            raise RepairedError(last["error"], last.get("warnings") or ())
        if not last and not (stop is not None and stop.is_set()):
            raise RepairedError("the separate yt-dlp stopped without an answer")
        return last
    finally:
        _RUNNING -= 1
        if p is not None:
            if p.poll() is None:
                p.kill()
            for s in (p.stdin, p.stdout):
                try:
                    s.close()
                except OSError:
                    pass
        try:
            os.remove(path)
        except OSError:
            pass


def _plain_settings(settings) -> dict:
    """The settings the process needs – never a password or key."""
    from .config import SECRET_FIELDS
    return {k: v for k, v in asdict(settings).items() if k not in SECRET_FIELDS and k != "iptv_sources"}


def download(item, settings, preset: str, url: str, cookiefile: str | None, stop: threading.Event,
             on_progress, kbps: int = 0) -> str:
    """One download with the repaired reader. Returns the file; RepairedError when it failed; "" when stopped."""
    job = {"do": "download", "zip": str(zip_path()), "settings": _plain_settings(settings), "preset": preset, "url": url,
           "cookiefile": cookiefile or "", "kbps": int(kbps or 0),
           "item": {k: getattr(item, k) for k in ("url", "kind", "filename", "filename_locked", "save_dir", "referer",
                                                  "user_agent", "media_format", "stream_headers", "part_path")}}
    job["item"]["user_agent"] = item.request_user_agent
    return str(_run(job, on_progress, stop).get("path") or "")


def info(url: str, settings, cookiefile: str | None) -> dict:
    return _run({"do": "info", "zip": str(zip_path()), "settings": _plain_settings(settings), "url": url,
                 "cookiefile": cookiefile or ""}, timeout=180)["info"]


def main(job_file: str) -> int:
    """The process itself."""
    global _IN_CHILD
    _IN_CHILD = True
    with open(job_file, encoding="utf-8") as f:
        job = json.load(f)
    try:
        os.remove(job_file)                            # (read once)
    except OSError:
        pass
    from .vhelper_child import _stdio
    fin, fout = _stdio()
    lock, stop = threading.Lock(), threading.Event()

    def say(msg: dict) -> None:
        with lock:
            try:
                fout.write(json.dumps(msg).encode("utf-8") + b"\n")
            except OSError:                            # (Rangvo is gone)
                stop.set()

    def listen():
        for line in fin:
            if line.strip() == b"stop":
                break
        stop.set()                                     # ("stop", or Rangvo closed)
    threading.Thread(target=listen, daemon=True).start()
    from .engine import media_engine as me
    sys.meta_path.insert(0, me._ZipFirst(job["zip"]))
    logger = None
    try:
        if job["do"] == "check":
            import yt_dlp
            yt_dlp.YoutubeDL({"quiet": True, "logger": me._YdlLogger()}).close()
            say({"version": me.ytdlp_version()})
            return 0
        from .config import Settings
        from .engine.ratelimit import TokenBucket
        from .models import DownloadItem
        known = Settings().__dict__.keys()
        s = Settings(**{k: v for k, v in job["settings"].items() if k in known})
        if job["do"] == "info":
            say({"info": asdict(me.get_info(job["url"], s, job["cookiefile"] or None))})
            return 0
        item = DownloadItem.from_dict(job["item"])
        dl = me.MediaDownloader(item, s, TokenBucket(job["kbps"] * 1024), stop)
        opts = dl._options(job["preset"])
        logger = opts["logger"]
        if job["cookiefile"]:
            opts["cookiefile"] = job["cookiefile"]
        ended = threading.Event()

        def now() -> dict:
            return {"downloaded": item.downloaded, "size": item.size, "title": item.media_title,
                    "filename": item.filename, "part_path": item.part_path, "duration": item.duration,
                    "width": item.width, "height": item.height, "thumb_url": item.thumb_url}

        def tell():
            while not ended.wait(0.4):
                say({"progress": now()})
        threading.Thread(target=tell, daemon=True).start()
        try:
            path = dl._attempt(opts, job["url"])
        finally:
            ended.set()
        say({"progress": now()})
        say({"path": path})
        return 0
    except BaseException as e:  # noqa: BLE001 - every end is said, Rangvo's failure doctor reads it
        if not stop.is_set():
            say({"error": str(e) or e.__class__.__name__, "warnings": list(getattr(logger, "warnings", []))})
        return 1
    finally:
        fout.close()


if __name__ == "__main__":
    # (the module itself, not this "__main__" copy: media_engine asks udp.heal whether it is in the process)
    from udp import heal as _heal
    code = _heal.main(sys.argv[1])
    sys.stdout = sys.stderr = None
    os._exit(code)
