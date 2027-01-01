"""Phase 145b: reminders and timed recordings of TV programmes – what is planned (kept in <data>/tv_plan.json, so it is still
there after a restart) and the recorder.

A recording is FFmpeg copying the stream as it comes: the picture isn't made anew, so it needs hardly any processor and the Player
is free for something else. The channel is kept by its name, never its link (the provider's password is in it)."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field

from . import paths

log = logging.getLogger(__name__)
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
BEFORE, AFTER = 60.0, 180.0              # a recording begins a minute early and ends three late (programmes are never on time)
REMIND = 60.0                            # a reminder comes a minute before
LEAST_FREE = 2_000_000_000


@dataclass
class Plan:
    kind: str                            # "remind" | "record"
    key: str                             # Channel.key
    name: str                            # the channel's name
    title: str
    start: float
    stop: float
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    state: str = "waiting"               # waiting | on | done | missed | failed
    files: list = field(default_factory=list)
    note: str = ""

    @property
    def begins(self) -> float:
        return self.start - (BEFORE if self.kind == "record" else REMIND)

    @property
    def ends(self) -> float:
        return self.stop + (AFTER if self.kind == "record" else 0.0)


class Plans:
    def __init__(self, path=None):
        self.path = str(path or paths.data_dir() / "tv_plan.json")
        self.lock = threading.RLock()
        self.all: list[Plan] = []
        try:
            with open(self.path, encoding="utf-8") as f:
                self.all = [Plan(**d) for d in json.load(f)]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            log.warning("tv plans unreadable – starting empty")
        for p in self.all:
            if p.state == "on":                             # (the app was closed meanwhile: it goes on if there is time)
                p.state = "waiting"

    def save(self) -> None:
        with self.lock:
            tmp = self.path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump([asdict(p) for p in self.all], f, ensure_ascii=False)
                os.replace(tmp, self.path)
            except OSError as e:
                log.warning("tv plans not saved: %s", e)

    def add(self, p: Plan) -> Plan:
        with self.lock:
            same = self.find(p.kind, p.key, p.start)
            if same is not None and same.state in ("waiting", "on"):
                return same
            self.all.append(p)
            old = [x for x in self.all if x.state not in ("waiting", "on")]
            for x in sorted(old, key=lambda x: x.start)[:-50]:              # (what is over: the last fifty)
                self.all.remove(x)
            self.save()
            return p

    def remove(self, p: Plan) -> None:
        with self.lock:
            self.all = [x for x in self.all if x.id != p.id]
            self.save()

    def find(self, kind: str, key: str, start: float) -> Plan | None:
        return next((p for p in self.all if p.kind == kind and p.key == key and abs(p.start - start) < 1), None)

    def due(self, now: float | None = None) -> list[Plan]:
        """What begins now. What is over already is marked "missed"."""
        now = time.time() if now is None else now
        out, changed = [], False
        with self.lock:
            for p in self.all:
                if p.state != "waiting":
                    continue
                if now >= p.ends:
                    p.state, changed = ("done" if p.files else "missed"), True
                    p.note = p.note or ("" if p.files else "Rangvo was not open then")
                elif now >= p.begins:
                    out.append(p)
        if changed:
            self.save()
        return out

    def clash(self, p: Plan) -> list[Plan]:
        """Other recordings at the same time."""
        return [x for x in self.all if x.id != p.id and x.kind == "record" and x.state in ("waiting", "on") and
                x.begins < p.ends and p.begins < x.ends]


def file_name(folder: str, p: Plan) -> str:
    words = f"{p.name} - {p.title}" if p.title and p.title != p.name else p.name
    words = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", words)[:100].strip(" .") or "Recording"
    base = os.path.join(folder, f"{words} {time.strftime('%Y-%m-%d %H-%M', time.localtime(p.start))}")
    out, n = base + ".mkv", 2
    while os.path.exists(out):                                  # (it dropped and began again, or the app was started again)
        out, n = f"{base} (part {n}).mkv", n + 1
    return out


def command(exe: str, url: str, headers: dict, out: str) -> list[str]:
    a = [exe, "-hide_banner", "-loglevel", "error", "-fflags", "+genpts"]
    if url.lower().startswith(("http://", "https://")):
        h = {k.lower(): v for k, v in headers.items()}
        if h.get("user-agent"):
            a += ["-user_agent", h.pop("user-agent")]
        if h:
            a += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items() if k.lower() != "user-agent" and
                                     "\n" not in f"{k}{v}" and "\r" not in f"{k}{v}")]
        a += ["-rw_timeout", "20000000", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "10"]
    return a + ["-i", url, "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-n", out]


class Recorder(threading.Thread):
    """One recording, until `plan.ends`. A stream that drops is taken up again in a new part. `told(plan)` from this thread:
    at the beginning, at each new part, at the end."""

    def __init__(self, plan: Plan, url: str, headers: dict, folder: str, told=None, exe: str | None = None):
        super().__init__(daemon=True, name="tv-recorder")
        self.plan, self.url, self.headers, self.folder = plan, url, dict(headers or {}), folder
        self.told = told or (lambda _p: None)
        self.halt = threading.Event()
        self.closing = False                                    # the app is being closed: it goes on after a restart
        self.exe = exe
        self.p: subprocess.Popen | None = None

    def run(self) -> None:
        p = self.plan
        try:
            self._awake(True)
            self._record()
            size = sum(os.path.getsize(f) for f in p.files if os.path.exists(f))
            if self.closing and time.time() < p.ends - 30:
                p.state = "waiting"
            elif size:
                p.state = "done"
            else:
                p.state = "failed"
                p.note = p.note or "The channel sent nothing"
        except Exception as e:  # noqa: BLE001 – (said in the list)
            log.warning("tv recording: %s", type(e).__name__)
            p.state, p.note = "failed", self._clean(str(e))
        finally:
            self._awake(False)
            self.told(p)

    def _clean(self, words: str) -> str:
        """No link in a message: it has the login in it."""
        return re.sub(r"\w+://\S+", "the channel", words.replace(self.url, "the channel")).strip()[:200]

    def _record(self) -> None:
        from .tools import ffmpeg_exe
        p, exe = self.plan, self.exe or ffmpeg_exe()
        if not exe:
            raise RuntimeError("FFmpeg is missing (Settings → Features & engines)")
        os.makedirs(self.folder, exist_ok=True)
        if shutil.disk_usage(self.folder).free < LEAST_FREE:
            p.note = "Less than 2 GB were free on this disk"
        wait = 2.0
        while not self.halt.is_set() and time.time() < p.ends:
            out = file_name(self.folder, p)
            began = time.monotonic()
            self.p = subprocess.Popen(command(exe, self.url, self.headers, out), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            words: list[bytes] = []
            err = threading.Thread(target=lambda q=self.p, w=words: w.append(q.stderr.read()[-2000:]), daemon=True)
            err.start()
            p.files.append(out)
            p.state = "on"
            self.told(p)
            while self.p.poll() is None and not self.halt.is_set() and time.time() < p.ends:
                self.halt.wait(0.5)
            self._end()
            err.join(5)
            if not (os.path.exists(out) and os.path.getsize(out) > 4096):     # (less: only the beginning of a file)
                p.files.remove(out)
                if os.path.exists(out):
                    os.remove(out)                              # (nothing in it)
                last = (words[0] if words else b"").decode("utf-8", "replace").strip().split("\n")[-1]
                p.note = self._clean(last) or p.note
            wait = 2.0 if time.monotonic() - began > 60 else min(60.0, wait * 2)
            self.halt.wait(min(wait, max(0.0, p.ends - time.time())))

    def _end(self) -> None:
        """FFmpeg finishes its file when it is asked to ("q"); only if it doesn't it is stopped."""
        q = self.p
        if q is None or q.poll() is not None:
            return
        try:
            q.stdin.write(b"q")
            q.stdin.close()
        except OSError:
            pass
        try:
            q.wait(8)
        except subprocess.TimeoutExpired:
            q.kill()
            q.wait(5)

    def stop(self, closing: bool = False) -> None:
        self.closing = closing
        self.halt.set()

    @staticmethod
    def _awake(on: bool) -> None:
        """The PC doesn't go to sleep meanwhile (the screen may)."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x1 if on else 0))
        except Exception:  # noqa: BLE001
            pass
