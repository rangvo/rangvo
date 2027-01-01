"""Download manager: queue, parallel slots, pause/resume/cancel, scheduler, persistence.

Thread model
- One background "loop" thread ticks every 0.5 s: starts queued downloads when a slot is
  free, measures speed, saves progress, and runs the scheduler.
- Each running download has its own worker thread (and the HTTP engine opens one thread per
  connection).
- The GUI never touches engine internals; it reads `items` and listens to events.
"""
from __future__ import annotations

import collections
import contextlib
import datetime as dt
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from . import row_pics, streams, system
from .config import Settings
from .db import Database
from .engine.article_engine import ArticleDownloader, forget_snapshot
from .engine.ftp_engine import FtpDownloader, is_ftp_url
from .engine.gallery_engine import GalleryDownloader, is_gallery_url
from .engine.http_engine import DownloadError, DownloadStopped, HttpDownloader, PersonCheckError, WebPageError, same_file
from .engine.media_engine import AlreadyHere, MediaDownloader, video_key
from .engine.torrent_engine import TorrentDownloader
from .detect import detect_kind
from .engine.ratelimit import TokenBucket
from .models import DownloadItem, Kind, Status
from .postprocess import ChecksumError
from .utils import category_for, filename_from_url, host_of, redact_url, same_site, sanitize_filename, site_key

log = logging.getLogger(__name__)

EventCallback = Callable[[str, DownloadItem | None], None]


class SpeedMeter:
    def __init__(self, window: float = 3.0):
        self.window = window
        self.samples: collections.deque[tuple[float, int]] = collections.deque()

    def add(self, downloaded: int) -> float:
        now = time.monotonic()
        self.samples.append((now, downloaded))
        while self.samples and now - self.samples[0][0] > self.window:
            self.samples.popleft()
        if len(self.samples) < 2:
            return 0.0
        (t0, d0), (t1, d1) = self.samples[0], self.samples[-1]
        return max(0.0, (d1 - d0) / (t1 - t0)) if t1 > t0 else 0.0


@dataclass
class Job:
    item: DownloadItem
    thread: threading.Thread | None = None
    stop_event: threading.Event = field(default_factory=threading.Event)
    reason: str = ""            # pause | remove | shutdown | schedule
    engine: object | None = None
    meter: SpeedMeter = field(default_factory=SpeedMeter)
    speed: float = 0.0
    last_save: float = 0.0


_COUNTDOWN = re.compile(r"\bwait\b[^<>]{0,40}(?:<[^>]*>[^<>]{0,40}){0,4}\b\d{1,3}\s*sec", re.I)


def wants_a_person(html: str, status: int) -> bool:
    """Phase 134: a page with an "are you a person?" check, or a file host's countdown."""
    from .article import is_bot_wall
    head = (html or "")[:200_000]
    return is_bot_wall(html, status) or ("download" in head.lower() and bool(_COUNTDOWN.search(head)))


def run_message(done: list[str], failed: list[tuple[str, str]], person: list[str], paused: list[str]
                ) -> tuple[str, str] | None:
    """Phase 134 – the message when the queue has nothing left to do: what really happened, (title, text). None when
    there is nothing new to say (one download alone has said it already; you paused them yourself)."""
    n, total = len(done), len(done) + len(failed) + len(person)
    if not total or total + len(paused) == 1:
        return None

    def names(xs: list[str]) -> str:
        return ", ".join(xs[:3]) + (f" and {len(xs) - 3} more" if len(xs) > 3 else "")
    still = f"{len(paused)} {'is' if len(paused) == 1 else 'are'} paused." if paused else ""
    if n == total:
        if not paused:
            return "All downloads finished", f"{n} files are ready."
        return f"{n} download{'s' if n != 1 else ''} finished", still
    lines = [f"Waiting for you: {names(person)}" if person else "",
             f"Not finished: {names([f'{f} ({why})' if why else f for f, why in failed])}" if failed else "", still]
    title = f"{n} of {total} downloads finished" if n or person else \
        f"{total} download{'s' if total != 1 else ''} didn't finish"
    return title, "\n".join(x for x in lines if x)


class DownloadManager:
    SAVE_EVERY = 2.0
    RETRY_AFTER = (60.0, 300.0, 900.0)    # Phase 134: a short problem is tried again after these seconds
    CHECK_WAIT_S = 60 * 60                # Phase 134: how long a download waits for you to pass its page's check
    WAIT_LINK_S = 20 * 60          # Phase 134: how long a download waits for its new link from the browser

    def __init__(self, settings: Settings, db: Database, autostart_loop: bool = True):
        self.settings = settings
        self.db = db
        self.lock = threading.RLock()
        self.items: dict[str, DownloadItem] = {}
        self.jobs: dict[str, Job] = {}
        self.forced: set[str] = set()
        self.in_turn: set[str] = set()       # Phase 142: videos of a playlist started together – not all 24 at once
        self._run: dict[str, str] = {}                   # Phase 134: item id -> how it ended in this run of the queue
        self._asked = ""                                 # Phase 134: the download whose check page is open
        self.browser_linked: Callable[[], bool] = lambda: False       # is a browser with the extension connected?
        self._waiting: dict[str, float] = {}             # Phase 134: item id -> until when it waits for a new link
        self.listeners: list[EventCallback] = []
        self.limiter = TokenBucket(settings.speed_limit_kbps * 1024)
        self.engines: dict[str, type] = {Kind.HTTP.value: HttpDownloader,
                                         Kind.MEDIA.value: MediaDownloader,
                                         Kind.GALLERY.value: GalleryDownloader,
                                         Kind.TORRENT.value: TorrentDownloader,
                                         Kind.ARTICLE.value: ArticleDownloader}
        self.kind_detector: Callable[[str], str] | None = detect_kind
        self.postprocessors: list[Callable[[DownloadItem, str, Settings], None]] = []
        # called with the paths about to be deleted (e.g. the Player lets go of a file it is playing –
        # Windows can't delete a file that is open)
        self.release_hooks: list[Callable[[list[str]], None]] = []
        # url -> (cookies, user agent) from the browser, for downloads that have none (udp/browser_link.py)
        self.cookie_source: Callable[[str], tuple[str, str]] | None = None
        # page -> the video streams the browser's player loaded there (Phase 134, udp/streams.py)
        self.stream_source: Callable[[str], list[dict]] | None = None
        self.queue_running = not settings.scheduler.enabled      # the main queue
        self.busy = ""                       # why downloads hold back right now (udp/busy.py), "" = not busy
        self._busy_checked = 0.0
        self._busy_paused: set[str] = set()
        self._queue_had_work = False
        self._ending = 0                     # Phase 142: downloads that ended but haven't said so yet
        self._run_completed = 0              # downloads finished since the queue last became busy (Phase 26)
        self._run_interrupted = False        # …and whether the user paused one / one failed meanwhile
        self._sched_fired: set[tuple[str, str]] = set()
        self._sched_last: dt.datetime | None = None
        self._power_cancel = threading.Event()
        self._stop_loop = threading.Event()
        self._wake = threading.Event()
        self._load()
        self._loop_thread = threading.Thread(target=self._loop, daemon=True, name="udp-manager")
        if autostart_loop:
            self._loop_thread.start()

    # ================================================================ events
    def subscribe(self, cb: EventCallback) -> None:
        self.listeners.append(cb)

    def _emit(self, event: str, item: DownloadItem | None = None) -> None:
        for cb in list(self.listeners):
            try:
                cb(event, item)
            except Exception:  # noqa: BLE001
                log.exception("listener failed")

    # ============================================================ persistence
    def _load(self) -> None:
        for item in self.db.load_all():
            if item.status in (Status.DOWNLOADING.value, Status.PROCESSING.value):
                item.status = Status.QUEUED.value     # was running when the app closed
            self.items[item.id] = item

    def _persist(self, item: DownloadItem) -> None:
        job = self.jobs.get(item.id)
        eng_lock = getattr(job.engine, "lock", None) if job else None
        try:
            if eng_lock is not None:
                with eng_lock:
                    data = item.to_dict()
            else:
                data = item.to_dict()
            self.db.save_raw(item.id, data)
        except Exception:  # noqa: BLE001
            log.exception("could not save %s", item.id)

    # ======================================================= moved / renamed folders
    def missing_files(self) -> list[DownloadItem]:
        """Finished downloads whose file isn't where the list says (a folder renamed or moved, a file moved)."""
        with self.lock:
            items = list(self.items.values())
        return [i for i in items if i.status == Status.COMPLETED.value and i.kind != Kind.GALLERY.value
                and i.filename and not os.path.exists(i.path)]

    def relocate_missing(self, roots: list[str], stop: threading.Event | None = None) -> tuple[int, int]:
        """2.45.1: find the files of finished downloads again after their folder was renamed or moved – nothing is
        moved or changed on disk, only where the list looks.

        For each missing file, in each of `roots` (the download folder, or a folder the user picks):
        1. the same place under the new folder – the file's own last folders kept (…\\Old name\\Video\\a.mp4 →
           <root>\\Video\\a.mp4, <root>\\a.mp4, <root>\\Old name\\Video\\a.mp4 …);
        2. otherwise a file of the same name anywhere below the folder (4 levels deep).
        A file counts when its size is the download's size; when the size isn't known, or the file was converted /
        joined after the download (so its size differs), only a single file of that name counts.
        Returns (found, still missing)."""
        missing = self.missing_files()
        if not missing:
            return 0, 0
        roots = [os.path.abspath(r) for r in roots if r and os.path.isdir(r)]
        index: dict[str, list[str]] | None = None

        def build_index() -> dict[str, list[str]]:
            idx: dict[str, list[str]] = {}
            seen = 0
            for root in roots:
                base_depth = root.rstrip("\\/").count(os.sep)
                for dp, dirs, files in os.walk(root):
                    if stop is not None and stop.is_set():
                        return idx
                    if dp.count(os.sep) - base_depth >= 4:
                        dirs[:] = []
                    for f in files:
                        idx.setdefault(f.lower(), []).append(os.path.join(dp, f))
                        seen += 1
                    if seen > 300_000:
                        return idx
            return idx

        def size_ok(it: DownloadItem, p: str, single: bool) -> bool:
            try:
                n = os.path.getsize(p)
            except OSError:
                return False
            want = it.size or it.downloaded or 0
            return (want > 0 and n == want) or (single and (not want or abs(n - want) <= max(0.06 * want, 2048)))

        def near(it: DownloadItem, p: str) -> bool:
            """The same name in the same place under the new folder: taken unless its size is far off (another
            file), so a file tagged / joined after the download still counts. A folder (a torrent) counts."""
            if os.path.isdir(p):
                return it.kind == Kind.TORRENT.value
            try:
                n = os.path.getsize(p)
            except OSError:
                return False
            want = it.size or it.downloaded or 0
            return not want or 0.5 * want <= n <= 2 * want

        found = 0
        for it in missing:
            if stop is not None and stop.is_set():
                break
            hit = ""
            parts = [p for p in os.path.normpath(it.save_dir or "").replace("\\", "/").split("/") if p]
            for root in roots:
                for k in range(0, min(4, len(parts)) + 1):
                    cand = os.path.join(root, *parts[len(parts) - k:], it.filename) if k else \
                        os.path.join(root, it.filename)
                    if near(it, cand):              # (the same name in the same place: it – even if tagged later)
                        hit = cand
                        break
                if hit:
                    break
            if not hit and roots:
                if index is None:
                    index = build_index()
                cands = index.get(it.filename.lower(), [])
                same = [c for c in cands if size_ok(it, c, False)]
                if len(same) >= 1:
                    hit = same[0]
                elif len(cands) == 1 and size_ok(it, cands[0], True):
                    hit = cands[0]
            if hit:
                with self.lock:
                    it.save_dir = os.path.dirname(os.path.abspath(hit))
                    it.filename = os.path.basename(hit)
                self._persist(it)
                self._emit("changed", it)
                found += 1
        if found:
            log.info("found %d moved download(s) again in %s", found, roots)
        return found, len(missing) - found

    def locate_file(self, item_id: str, path: str) -> bool:
        """A finished download's file, pointed out by the user (it was moved or renamed)."""
        if not path or not os.path.isfile(path):
            return False
        with self.lock:
            it = self.items.get(item_id)
            if not it:
                return False
            it.save_dir = os.path.dirname(os.path.abspath(path))
            it.filename = os.path.basename(path)
        self._persist(it)
        self._emit("changed", it)
        return True

    # ================================================================ queries
    def list_items(self) -> list[DownloadItem]:
        with self.lock:
            return sorted(self.items.values(), key=lambda i: (i.position, i.created_at))

    def get(self, item_id: str) -> DownloadItem | None:
        with self.lock:
            return self.items.get(item_id)

    def playable_path(self, item_id: str) -> str:
        """A file the Player can open for an unfinished download ("Play while downloading"):
        torrents - the biggest video in it (pieces are then fetched in order);
        direct links - the partial .udpart file (the start is written first);
        video sites - the biggest yt-dlp .part file."""
        item = self.items.get(item_id)
        if not item:
            return ""
        if item.status == Status.COMPLETED.value:
            return item.path if item.path and os.path.exists(item.path) else ""
        if item.kind == Kind.TORRENT.value:
            if not item.stream:
                item.stream = True
                self._persist(item)
            return item.preview_path if item.preview_path and os.path.exists(item.preview_path) else ""
        if item.kind == Kind.HTTP.value:
            return item.part_path if item.part_path and os.path.exists(item.part_path) else ""
        if item.part_path and os.path.isdir(os.path.dirname(item.part_path) or "."):
            folder, stem = os.path.dirname(item.part_path), os.path.splitext(os.path.basename(item.part_path))[0]
            best, size = "", 0
            try:
                for n in os.listdir(folder):
                    if n.startswith(stem) and n.endswith(".part"):
                        p = os.path.join(folder, n)
                        if os.path.getsize(p) > size:
                            best, size = p, os.path.getsize(p)
            except OSError:
                pass
            return best
        return ""

    def speed_of(self, item_id: str) -> float:
        job = self.jobs.get(item_id)
        return job.speed if job else 0.0

    def eta_of(self, item_id: str) -> float | None:
        item = self.items.get(item_id)
        sp = self.speed_of(item_id)
        if not item or not item.size or sp <= 0:
            return None
        return max(0.0, (item.size - item.downloaded) / sp)

    def total_speed(self) -> float:
        return sum(j.speed for j in list(self.jobs.values()))

    def active_count(self) -> int:
        return len(self.jobs)

    def find_by_url(self, url: str) -> DownloadItem | None:
        with self.lock:                                   # (worker threads add and remove items meanwhile)
            for i in self.items.values():
                if i.url == url and i.status != Status.COMPLETED.value:
                    return i
        return None

    def find_same(self, url: str) -> DownloadItem | None:
        """Phase 134: a download of this link – or, for a video, by any other link to it – that is unfinished, or
        finished with its file still there."""
        hit, key = self.find_by_url(url), video_key(url)
        if hit:
            return hit
        with self.lock:
            items = list(self.items.values())
        for i in items:
            same = url in (i.url, i.page_url) or bool(key) and key in (video_key(i.url), video_key(i.final_url))
            if same and i.status != Status.FAILED.value and (i.status != Status.COMPLETED.value or
                                                             os.path.exists(i.path)):
                return i
        return None

    def _same_video(self, item: DownloadItem, url: str) -> DownloadItem | None:
        """The download that has this video already, in the same quality: finished (its file is there) or started
        before this one."""
        key = "" if item.again else video_key(url)
        if not key:
            return None

        def quality(i: DownloadItem) -> str:
            return i.media_format or self.settings.media_format or "best"
        with self.lock:
            others = [i for i in self.items.values() if i is not item and i.kind == Kind.MEDIA.value and
                      quality(i) == quality(item) and key in (video_key(i.url), video_key(i.final_url))]
            for i in others:
                if i.status == Status.COMPLETED.value and os.path.exists(i.path) or \
                        i.id in self.jobs and (i.created_at, i.id) < (item.created_at, item.id):
                    return i
        return None

    # ================================================================ actions
    def detect_kind(self, url: str) -> str:
        if self.kind_detector:
            try:
                return self.kind_detector(url)
            except Exception:  # noqa: BLE001
                log.exception("kind detection failed")
        return Kind.HTTP.value

    def add(self, url: str, *, start_now: bool = True, kind: str | None = None,
            **fields) -> DownloadItem:
        """Add a download. `fields` are DownloadItem attributes (filename, save_dir, referer...)."""
        item = DownloadItem(url=url.strip(), kind=kind or self.detect_kind(url.strip()))
        for k, v in fields.items():
            if hasattr(item, k) and v is not None:
                setattr(item, k, v)
        mine = next((s for s in item.streams if s["url"] == item.url), None)
        if mine:                                        # (Phase 134: a stream picked in the extension's list)
            item.page_url, item.streams = item.page_url or item.referer, []
            streams.apply(item, mine)
        if item.cookies and not item.cookie_url:
            item.cookie_url = item.url                  # (whose login it is – it goes to that website only)
        if item.filename:
            # a file name only, never a path (names can come from the browser API or the phone remote)
            item.filename = sanitize_filename(os.path.basename(item.filename.replace("\\", "/")))
            item.filename_locked = True
            item.category = category_for(item.filename)
        elif item.kind == Kind.MEDIA.value:
            item.category = "Music" if (item.media_format or "").startswith("audio") else "Video"
        elif item.kind == Kind.TORRENT.value:
            item.category = "Torrents"
        elif item.kind == Kind.GALLERY.value:
            item.category = "Images"
        elif item.kind == Kind.ARTICLE.value:
            fmt = item.article_format or self.settings.article_format
            item.category = "eBooks" if fmt == "epub" else "Documents"
        else:
            item.category = category_for(filename_from_url(item.url) or "")
        if item.kind == Kind.TORRENT.value and "choose_files" not in fields:     # Phase 51
            item.choose_files = bool(getattr(self.settings, "torrent_choose_files", True))
        return self.add_item(item, start_now=start_now)

    def add_item(self, item: DownloadItem, start_now: bool = True) -> DownloadItem:
        with self.lock:
            item.position = max((i.position for i in self.items.values()), default=0) + 1
            item.status = Status.QUEUED.value
            self.items[item.id] = item
            if start_now:
                self.forced.add(item.id)
                if item.playlist_id:
                    self.in_turn.add(item.id)
        self._persist(item)
        self._emit("added", item)
        self._wake.set()
        return item

    def start(self, item_id: str, in_turn: bool = False) -> None:
        """Start / resume now (ignores the queue limit, like IDM's 'Resume'). `in_turn`: see start_many."""
        with self.lock:
            item = self.items.get(item_id)
            if not item or item_id in self.jobs or item.status == Status.COMPLETED.value:
                return
            if self._waiting.pop(item_id, None) is not None:       # (Phase 134: started – no longer waiting)
                item.waiting_link, item.needs_person, item.note = False, False, ""
            item.retry_at, item.retries = 0.0, 0
            item.status = Status.QUEUED.value
            item.error = ""
            self.forced.add(item_id)
            (self.in_turn.add if in_turn else self.in_turn.discard)(item_id)     # (one alone, asked for by name: now)
        self._persist(item)
        self._emit("changed", item)
        self._wake.set()

    def start_many(self, item_ids: list[str]) -> None:
        """Phase 142: several at once. Videos of the same playlist go in turn, as many side by side as Settings allows."""
        from collections import Counter
        with self.lock:
            lists = Counter(i.playlist_id for i in map(self.items.get, item_ids) if i is not None and i.playlist_id)
            turn = {x for x in item_ids if x in self.items and lists.get(self.items[x].playlist_id, 0) > 1}
        for x in item_ids:
            self.start(x, x in turn)

    def set_facts(self, item_id: str, facts: dict) -> None:
        """Phase 142: length and picture size of a finished video, read from its file."""
        item = self.get(item_id)
        if item is None or not facts:
            return
        for k in ("duration", "width", "height"):
            if facts.get(k):
                setattr(item, k, facts[k])
        self._persist(item)

    def choose_files(self, item_id: str, wanted: list) -> None:
        """Phase 51: which files of a torrent to download (a bool per file). A torrent that is running takes the
        new choice at once; a finished one whose choice now has more files carries on downloading them. Files you
        untick are not deleted – they are just not fetched (any more)."""
        with self.lock:
            item = self.items.get(item_id)
            if not item or item.kind != "torrent" or not item.torrent_files:
                return
            files = item.torrent_files
            wanted = [bool(w) and not f.get("pad") for w, f in zip(wanted, files)]   # (padding: never)
            if len(wanted) != len(files) or not any(wanted):
                return
            before = list(item.file_wanted) or [not f.get("pad") for f in files]
            item.file_wanted = wanted
            item.files_pending = False
            more = any(w and not b for w, b in zip(wanted, before))
            restart = item.status == Status.COMPLETED.value and more and item_id not in self.jobs
            if restart:
                item.status = Status.QUEUED.value
                item.finished_at = None
                self.forced.add(item_id)
        self._persist(item)
        self._emit("changed", item)
        if restart:
            self._wake.set()

    def enqueue(self, item_id: str) -> None:
        """Put back in the queue without forcing it to start."""
        with self.lock:
            item = self.items.get(item_id)
            if not item or item_id in self.jobs or item.status == Status.COMPLETED.value:
                return
            item.status = Status.QUEUED.value
            item.error = ""
        self._persist(item)
        self._emit("changed", item)
        self._wake.set()

    def pause(self, item_id: str) -> None:
        with self.lock:
            item = self.items.get(item_id)
            if not item:
                return
            self.forced.discard(item_id)
            job = self.jobs.get(item_id)
            if job:
                job.reason = "pause"
                job.stop_event.set()
                return
            if item.status == Status.QUEUED.value:
                item.status = Status.PAUSED.value
                if item.retry_at:                          # (Phase 134: it was going to be tried again)
                    item.retry_at, item.retries, item.note = 0.0, 0, ""
        self._persist(item)
        self._emit("changed", item)

    def pause_all(self) -> None:
        for item in self.list_items():
            if item.status in (Status.QUEUED.value, Status.DOWNLOADING.value):
                self.pause(item.id)

    def resume_all(self) -> None:
        for item in self.list_items():
            if item.status in (Status.PAUSED.value, Status.FAILED.value):
                self.enqueue(item.id)
        self.start_queue()

    def remove(self, item_id: str, delete_file: bool = False) -> None:
        with self.lock:
            item = self.items.get(item_id)
            if not item:
                return
            self.forced.discard(item_id)
            self._waiting.pop(item_id, None)
            job = self.jobs.get(item_id)
            if job:
                job.reason = "remove_delete" if delete_file else "remove"
                job.stop_event.set()
                return      # the worker thread finishes the removal
        self._finalize_remove(item, delete_file)

    def _finalize_remove(self, item: DownloadItem, delete_file: bool) -> None:
        import shutil
        with self.lock:
            self.items.pop(item.id, None)
        done = item.status == Status.COMPLETED.value
        leftovers: list[str] = []
        if item.kind == Kind.HTTP.value:
            leftovers.append(item.part_path)
        elif item.kind == Kind.MEDIA.value:
            from .engine.media_engine import cleanup_leftovers
            cleanup_leftovers(item)
        elif item.kind == Kind.ARTICLE.value:
            forget_snapshot(item)                      # (the page from the browser, if not saved yet)
        elif item.kind == Kind.TORRENT.value:
            from .engine.torrent_engine import forget
            forget(item)
            if not done and item.filename:
                leftovers.append(item.path)            # unfinished torrent data
        targets = list(leftovers)
        if delete_file:
            with self.lock:                                # (Phase 134: a file that another row shows stays)
                shared = bool(item.filename) and any(
                    i.filename and i.status == Status.COMPLETED.value and
                    os.path.normcase(i.path) == os.path.normcase(item.path) for i in self.items.values())
            if shared:
                log.info("the file of this row belongs to another download too – kept")
            elif done and item.kind != Kind.GALLERY.value:
                targets.append(item.path)
            targets += list(item.output_files)           # extracted folders / gallery images
        base = os.path.abspath(item.save_dir or self.settings.download_dir)
        for hook in self.release_hooks:
            try:
                hook([t for t in targets if t] + ([item.preview_path] if item.preview_path else []))
            except Exception:  # noqa: BLE001
                log.exception("release hook failed")
        for p in targets:
            if not p or not os.path.exists(p):
                continue
            try:
                if os.path.isdir(p):
                    ap = os.path.abspath(p)
                    # only ever delete a folder that belongs to this download
                    if ap not in (base, os.path.abspath(self.settings.download_dir)) and len(ap) > 3:
                        shutil.rmtree(ap, ignore_errors=True)
                else:
                    os.remove(p)
            except OSError:
                log.warning("could not delete %s", p)
        if delete_file and item.kind == Kind.GALLERY.value:
            # tidy up empty gallery folders, but never the download folder or its category folders
            from .utils import CATEGORY_NAMES
            root = os.path.abspath(self.settings.download_dir)
            keep = {root} | {os.path.join(root, c) for c in CATEGORY_NAMES}
            for d in sorted({os.path.dirname(os.path.abspath(f)) for f in item.output_files},
                            key=len, reverse=True):
                while d.startswith(root + os.sep) and d not in keep:
                    try:
                        os.rmdir(d)                       # only succeeds when empty
                    except OSError:
                        break
                    d = os.path.dirname(d)
        self.db.delete(item.id)
        self.in_turn.discard(item.id)
        row_pics.forget(item.id)                           # (Phase 142: its small picture)
        self._emit("removed", item)

    def redownload(self, item_id: str) -> None:
        with self.lock:
            item = self.items.get(item_id)
            if not item or item_id in self.jobs:
                return
            if item.part_path and os.path.exists(item.part_path):
                try:
                    os.remove(item.part_path)
                except OSError:
                    pass
            item.part_path = ""
            item.segments = []
            item.downloaded = 0
            item.again = True                     # (you asked for it: another copy of the video doesn't stop it)
            streams.back_to_page(item)            # (Phase 134: a stream's link is long expired)
            item.finished_at = None
            item.error = ""
            item.output_files = []
            item.checksum_ok = None
            if not item.filename_locked:
                item.filename = ""
            item.status = Status.QUEUED.value     # (start() ignores finished downloads)
        self.start(item_id)

    def save_as_article(self, item_id: str, fmt: str = "") -> bool:
        """Phase 37: a link that turned out to be a web page (news article) – save its article as PDF / EPUB
        instead. The same entry is reused."""
        with self.lock:
            item = self.items.get(item_id)
            if not item or item_id in self.jobs or item.status == Status.COMPLETED.value:
                return False
            item.url = item.page_url or item.url
            item.kind = Kind.ARTICLE.value
            item.article_format = fmt or item.article_format
            item.part_path, item.segments, item.downloaded, item.size = "", [], 0, None
            item.error, item.note, item.final_url = "", "", ""
            if not item.filename_locked:
                item.filename = ""
            item.save_dir = ""
            fmt = item.article_format or self.settings.article_format
            item.category = "eBooks" if fmt == "epub" else "Documents"
            item.status = Status.QUEUED.value
            self._persist(item)
        self._emit("changed", item)
        self.start(item_id)
        return True

    # ------------------------------------------------ Phase 134: the new link from the page (IDM: "Refresh address")
    def wait_for_link(self, item_id: str, seconds: float | None = None) -> str:
        """The next download of this file that the browser hands over continues this one. Returns the page to open
        ("" when none is known)."""
        from .sources import origin
        with self.lock:
            item = self.items.get(item_id)
            if not item or item.status == Status.COMPLETED.value:
                return ""
            running = item_id in self.jobs
            self.forced.discard(item_id)
            item.retry_at = 0.0
            self._waiting[item_id] = time.monotonic() + (self.WAIT_LINK_S if seconds is None else seconds)
            item.waiting_link = True
            item.note = "Waiting for the new link – start the download on the page"
            if not running:
                item.status = Status.PAUSED.value
        if running:
            self.pause(item_id)                            # (it goes on with the new link)
        self._persist(item)
        self._emit("changed", item)
        return origin(item).url

    def stop_waiting(self, item_id: str) -> None:
        with self.lock:
            item = self.items.get(item_id)
            if self._waiting.pop(item_id, None) is None or item is None:
                return
            item.waiting_link = item.needs_person = False
            item.note = ""
        self._emit("changed", item)

    def next_check(self) -> tuple[DownloadItem, str] | None:
        """Phase 134: the next page to open for you – one at a time, so that every file finds its own download."""
        from .sources import origin
        if self.busy or not self.settings.open_check_pages:
            return None
        waiting = [i for i in self._waiting_items() if i.needs_person]
        with self.lock:
            if any(i.id == self._asked for i in waiting):
                return None
            self._asked = waiting[0].id if waiting else ""
        return (waiting[0], origin(waiting[0]).url) if waiting else None

    def _whose(self, wanted: list[DownloadItem], req: dict) -> list[DownloadItem]:
        """Downloads with nothing to compare (no size yet): only the one it clearly belongs to – its own page sent the
        link, its page is the one that was opened, or it is the only one."""
        from .sources import origin
        known, blind = [i for i in wanted if i.size], [i for i in wanted if not i.size]

        def plain(u: str) -> str:
            return u.split("#")[0].rstrip("/")
        own = [i for i in blind if req.get("referer") and plain(origin(i).url) == plain(req["referer"])]
        asked = [i for i in blind if i.id == self._asked]
        return known + (own[:1] or asked or (blind if len(blind) == 1 else []))

    def _waiting_items(self) -> list[DownloadItem]:
        now = time.monotonic()
        for i in [i for i, until in list(self._waiting.items()) if until < now]:
            self.stop_waiting(i)
        with self.lock:
            return [self.items[i] for i in self._waiting if i in self.items]

    @staticmethod
    def _may_be_for(item: DownloadItem, req: dict) -> bool:
        """Worth a look? With bytes or a size to compare: always (same_file decides). Without: only a download that
        comes from the page's own website."""
        if item.size:
            return True
        ours = [u for u in (item.page_url, item.referer, item.url) if u.lower().startswith(("http://", "https://"))]
        theirs = [u for u in (req["urls"][0], req.get("referer") or "") if u]
        return any(same_site(a, b) for a in ours for b in theirs)

    def offer_link(self, req: dict, back: Callable[[dict], None]) -> bool:
        """A link the browser hands over. True: a waiting download takes it, once it is checked (in a thread) that it
        is the same file; if it isn't, `back(req)` gets it for the usual "Add download". False: nobody waits for it."""
        urls = req.get("urls") or []
        if len(urls) != 1 or req.get("kind") == Kind.MEDIA.value or \
                not str(urls[0]).lower().startswith(("http://", "https://")):
            return False
        wanted = self._whose([i for i in self._waiting_items() if self._may_be_for(i, req)], req)
        if not wanted:
            return False

        def look():
            for item in wanted:
                new = DownloadItem(url=urls[0], referer=req.get("referer") or "", cookies=req.get("cookies") or "",
                                   cookie_url=req.get("cookie_url") or urls[0], user_agent=req.get("user_agent") or "",
                                   public_only=item.public_only)
                try:
                    if same_file(item, new, self.settings) is not False and self._take_link(item, new, req):
                        return
                except Exception:  # noqa: BLE001 - never lose the link the person just clicked
                    log.exception("checking a new link failed")
            back(req)
        threading.Thread(target=look, daemon=True, name="new-link").start()
        return True

    def _take_link(self, item: DownloadItem, new: DownloadItem, req: dict) -> bool:
        with self.lock:
            if item.id not in self._waiting or item.id in self.jobs:
                return False                               # (stopped waiting meanwhile)
            item.url, item.referer = new.url, new.referer or item.referer
            item.cookies, item.cookie_url, item.user_agent = new.cookies, new.cookie_url, new.user_agent
            item.kind = Kind.HTTP.value
            item.final_url = item.page_url = item.etag = item.last_modified = ""   # (the bytes were compared)
            item.resolved = True
            if req.get("filename") and not item.segments and not item.filename_locked:
                item.filename = sanitize_filename(os.path.basename(str(req["filename"]).replace("\\", "/")))
                item.filename_locked = True
                item.category = category_for(item.filename)
        self.start(item.id)
        return True

    def refresh_link(self, item_id: str, new_url: str) -> None:
        """Replace an expired link and continue from where it stopped (if the file matches)."""
        with self.lock:
            item = self.items.get(item_id)
            if not item or item_id in self.jobs:
                return
            item.url = new_url.strip()
            item.final_url = ""
            item.page_url = ""
            item.resolved = False
        self.start(item_id)

    def change_folder(self, item_id: str, folder: str) -> bool:
        """Phase 83: a download that stopped for lack of room, permission or a too-long path carries on in another
        folder. A normal download's part file moves along (what was downloaded is kept); if it can't be moved, or
        for a video-site download, it starts again there (the leftovers in the old folder are removed). Not for
        torrents (their files are placed by the torrent) or a download that is running or finished.
        Moving a big part file takes a while on another drive – call this from a worker thread."""
        import shutil
        with self.lock:
            item = self.items.get(item_id)
            if (not item or item_id in self.jobs or item.status == Status.COMPLETED.value
                    or item.kind == Kind.TORRENT.value or not folder):
                return False
            old_part = item.part_path
        os.makedirs(folder, exist_ok=True)
        new_part = ""
        if item.kind == Kind.HTTP.value and old_part and os.path.exists(old_part):
            target = os.path.join(folder, os.path.basename(old_part))
            try:
                if not os.path.exists(target):
                    shutil.move(old_part, target)
                    new_part = target
            except OSError as e:
                log.warning("change_folder: couldn't move %s: %s", old_part, e)
            if not new_part:
                try:
                    os.remove(old_part)
                except OSError:
                    pass
        elif item.kind == Kind.MEDIA.value:
            from .engine.media_engine import cleanup_leftovers
            try:
                cleanup_leftovers(item)
            except Exception:  # noqa: BLE001  (leftovers are only tidied – never a reason to stop)
                log.exception("change_folder: leftovers")
        with self.lock:
            item.save_dir = folder
            item.part_path = new_part
            if not new_part:
                item.segments, item.downloaded = [], 0
            self._persist(item)
        self.start(item_id)
        return True

    @contextlib.contextmanager
    def together(self):
        """Many changes written to the disk as one (Database.together). Phase 140b: this lock first, as everywhere else –
        the Link Grabber took the database's first; a download moved to another folder at that moment could hang the app."""
        with self.lock, self.db.together():
            yield

    def move(self, item_id: str, delta: int) -> None:
        with self.lock:
            ordered = self.list_items()
            idx = next((n for n, i in enumerate(ordered) if i.id == item_id), None)
            if idx is None:
                return
            new = max(0, min(len(ordered) - 1, idx + delta))
            ordered.insert(new, ordered.pop(idx))
            for n, it in enumerate(ordered):
                it.position = n + 1
            self.db.save_many(ordered)
        self._emit("reordered", None)

    def set_speed_limit(self, kbps: int) -> None:
        self.settings.speed_limit_kbps = max(0, int(kbps))
        self._apply_speed_rules(force=True)

    def active_speed_rule(self, now: dt.datetime | None = None) -> dict | None:
        """The time-of-day speed rule in force right now (first match wins)."""
        now = now or dt.datetime.now()
        hm = now.strftime("%H:%M")
        for rule in self.settings.speed_rules or []:
            try:
                start, end = rule.get("start", ""), rule.get("end", "")
                days = rule.get("days", list(range(7)))
                if not start or not end:
                    continue
                if start <= end:
                    inside = start <= hm < end and now.weekday() in days
                else:                                   # overnight, e.g. 22:00 -> 06:00
                    yesterday = (now.weekday() - 1) % 7
                    inside = (hm >= start and now.weekday() in days) or (hm < end and yesterday in days)
                if inside:
                    return rule
            except Exception:  # noqa: BLE001 - a broken rule must not stop downloads
                continue
        return None

    def effective_limit_kbps(self) -> int:
        rule = self.active_speed_rule()
        kbps = int(rule.get("kbps", 0)) if rule else int(self.settings.speed_limit_kbps)
        if self.busy and self.settings.busy_action == "slow":
            slow = max(1, int(self.settings.busy_kbps or 1))
            kbps = min(kbps, slow) if kbps else slow
        return kbps

    # ------------------------------------------------------------ the PC is busy (game, full screen, a program)
    def _check_busy(self) -> None:
        from .busy import busy_reason
        try:
            reason = busy_reason(self.settings)
        except Exception:  # noqa: BLE001
            log.exception("busy check failed")
            reason = ""
        if reason == self.busy:
            return
        was, self.busy = self.busy, reason
        if reason and not was:
            log.info("holding downloads back: %s", reason)
            if self.settings.busy_action != "slow":
                with self.lock:
                    for job in self.jobs.values():
                        job.reason = "busy"
                        job.stop_event.set()
                        self._busy_paused.add(job.item.id)
        elif not reason:
            log.info("the PC is free again – downloads continue")
            with self.lock:
                for iid in self._busy_paused:             # (they were running: run them again, queue or not)
                    item = self.items.get(iid)
                    if item and item.status == Status.QUEUED.value:
                        self.forced.add(iid)
                self._busy_paused.clear()
        self._emit("busy", None)

    def _apply_speed_rules(self, force: bool = False) -> None:
        rate = self.effective_limit_kbps() * 1024
        if force or rate != self.limiter.rate:
            self.limiter.set_rate(rate)

    def start_queue(self) -> None:
        self.queue_running = True
        self._emit("queue", None)
        self._wake.set()

    def stop_queue(self, pause_running: bool = False) -> None:
        self.queue_running = False
        if pause_running:
            with self.lock:
                for job in self.jobs.values():
                    job.reason = "schedule"
                    job.stop_event.set()
        self._emit("queue", None)

    # ------------------------------------------------------------ named queues
    def queue_names(self) -> list[str]:
        return [q.get("name", "") for q in self.settings.queues or [] if q.get("name")]

    def queue_conf(self, name: str) -> dict | None:
        if not name:
            return None
        return next((q for q in self.settings.queues or [] if q.get("name") == name), None)

    def queue_running_for(self, name: str) -> bool:
        q = self.queue_conf(name)
        return self.queue_running if q is None else not q.get("stopped", False)

    def set_queue(self, item_ids: list[str], name: str) -> None:
        """Move downloads to a queue ("" = main). An unknown name means the main queue."""
        name = name if self.queue_conf(name) else ""
        for iid in item_ids:
            item = self.items.get(iid)
            if item and item.queue != name:
                item.queue = name
                self._persist(item)
                self._emit("changed", item)
        self._wake.set()

    def set_queue_running(self, name: str, running: bool, pause_running: bool = False) -> None:
        q = self.queue_conf(name)
        if q is None:
            self.start_queue() if running else self.stop_queue(pause_running)
            return
        q["stopped"] = not running
        if not running and pause_running:
            with self.lock:
                for job in self.jobs.values():
                    if job.item.queue == name:
                        job.reason = "schedule"
                        job.stop_event.set()
        self._emit("queue", None)
        self._wake.set()

    def remove_queue(self, name: str) -> None:
        """Its downloads go back to the main queue."""
        self.settings.queues = [q for q in self.settings.queues or [] if q.get("name") != name]
        self.set_queue([i.id for i in self.list_items() if i.queue == name], "")

    def clear_completed(self) -> None:
        for item in self.list_items():
            if item.status == Status.COMPLETED.value:
                self._finalize_remove(item, delete_file=False)

    def shutdown(self, timeout: float = 10.0) -> None:
        """Stop everything; running downloads go back to the queue and resume next launch."""
        self._stop_loop.set()
        self._wake.set()
        with self.lock:
            jobs = list(self.jobs.values())
            for job in jobs:
                job.reason = "shutdown"
                job.stop_event.set()
        end = time.monotonic() + timeout
        for job in jobs:
            if job.thread:
                job.thread.join(max(0.1, end - time.monotonic()))
        for item in self.list_items():
            self._persist(item)

    # ================================================================== loop
    def _loop(self) -> None:
        while not self._stop_loop.is_set():
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                log.exception("manager tick failed")
            self._wake.wait(0.5)
            self._wake.clear()

    def _tick(self) -> None:
        now = time.monotonic()
        # progress, speed, periodic save
        for job in list(self.jobs.values()):
            job.speed = job.meter.add(job.item.downloaded)
            if now - job.last_save > self.SAVE_EVERY:
                job.last_save = now
                self._persist(job.item)
        self._run_scheduler()
        if now - self._busy_checked > 3:
            self._busy_checked = now
            self._check_busy()
        self._apply_speed_rules()
        self._start_waiting()
        self._check_queue_done()

    def _start_waiting(self) -> None:
        """Main queue: `max_parallel` at once while it runs. Each named queue: its own number at once while it runs
        (like IDM's queues, they run side by side). A download the user started himself always starts."""
        hold = bool(self.busy) and self.settings.busy_action != "slow"
        with self.lock:
            running: dict[str, int] = {}
            for job in self.jobs.values():
                q = job.item.queue if self.queue_conf(job.item.queue) else ""
                running[q] = running.get(q, 0) + 1
            waiting = [i for i in self.list_items()
                       if i.status == Status.QUEUED.value and i.id not in self.jobs]
            for item in waiting:
                forced = item.id in self.forced
                if forced and item.id in self.in_turn:      # (Phase 142: a playlist's videos, a few side by side)
                    side = sum(j.item.playlist_id == item.playlist_id for j in self.jobs.values())
                    if side >= max(1, self.settings.max_parallel):
                        continue
                if item.retry_at and not forced:            # (Phase 134: tried again when its time has come)
                    if time.time() < item.retry_at:
                        continue
                    forced = item.retry_forced and not hold
                conf = self.queue_conf(item.queue)
                q = item.queue if conf else ""
                limit = max(1, int(conf.get("max_parallel") or 1)) if conf else max(1, self.settings.max_parallel)
                has_slot = running.get(q, 0) < limit
                if forced or (not hold and self.queue_running_for(q) and has_slot):
                    self.forced.discard(item.id)
                    self.in_turn.discard(item.id)
                    item.retry_forced = forced
                    self._launch(item)
                    running[q] = running.get(q, 0) + 1

    def _mark_from_web(self, item: DownloadItem, path: str, job: Job) -> None:
        """Windows "Mark of the Web" on what was downloaded, like a browser does, so SmartScreen and Office's
        Protected View warn before a downloaded program or document runs (Phase 26)."""
        files = [path] if os.path.isfile(path) else list(getattr(job.engine, "files", []) or [])
        if not files and os.path.isdir(path):
            for dp, _d, fs in os.walk(path):
                files += [os.path.join(dp, f) for f in fs]
                if len(files) > 5000:
                    break
        for f in files[:5000]:
            system.mark_from_web(f, item.page_url or item.url, item.referer)

    def _launch(self, item: DownloadItem) -> None:
        job = Job(item=item)
        item.status = Status.DOWNLOADING.value
        item.error = ""
        if item.retry_at:
            item.retry_at, item.note = 0.0, ""
        job.thread = threading.Thread(target=self._worker, args=(job,), daemon=True,
                                      name=f"dl-{item.id[:6]}")
        self.jobs[item.id] = job
        if not self._queue_had_work:                     # a new run of the queue begins
            self._run_completed, self._run_interrupted = 0, False
            self._run = {}
        self._queue_had_work = True
        job.thread.start()
        self._emit("started", item)

    def _browser_login(self, item: DownloadItem) -> None:
        """Ask the browser for the cookies of the address about to be fetched (only that address – asked again
        whenever the address changes, so one site's login never goes to another). Kept in memory only."""
        item.session_cookies = item.session_user_agent = item.session_cookie_url = ""
        if self.cookie_source is None or not self.settings.browser_logins:
            return
        if item.cookies and same_site(item.cookie_url or item.page_url or item.url, item.url):
            return                                    # (it already has its own login for this website)
        if item.source == "remote":
            # a link typed on the phone never borrows the browser's logins: whoever has the PIN must not be able
            # to make this PC fetch things as you (Phase 26)
            return
        try:
            item.session_cookies, item.session_user_agent = self.cookie_source(item.url)
            item.session_cookie_url = item.url
        except Exception:  # noqa: BLE001 - a login is a bonus, never a reason to fail
            log.exception("asking the browser for cookies failed")
        if item.session_cookies:
            log.info("using the browser's login for %s", redact_url(item.url))

    def _run_engine(self, job: Job, kind: str) -> str:
        job.item.kind = kind
        self._browser_login(job.item)
        cls = self.engines.get(kind) or HttpDownloader
        if kind == Kind.HTTP.value and cls is HttpDownloader and is_ftp_url(job.item.url):
            cls = FtpDownloader                          # ftp:// links (Phase 26)
        engine = cls(job.item, self.settings, self.limiter, job.stop_event)
        if isinstance(engine, MediaDownloader):
            engine.same_video = lambda url: self._same_video(job.item, url)     # (Phase 134)
        job.engine = engine
        return engine.run()

    def _resolve(self, item: DownloadItem) -> None:
        """Cloud shares, DOIs, arXiv… -> the real file (once per download)."""
        from .resolvers import NoOpenAccess, resolve
        if item.resolved or item.kind != Kind.HTTP.value:
            item.resolved = True
            return
        try:
            res = resolve(item, self.settings)
        except NoOpenAccess as e:
            raise DownloadError(str(e)) from e
        except Exception as e:  # noqa: BLE001 - resolvers are best-effort
            log.info("resolver failed for %s: %s", redact_url(item.url), e)
            res = None
        item.resolved = True
        if res and res.url != item.url:
            item.page_url = item.page_url or item.url
            item.url = res.url
            item.kind = res.kind
            item.note = res.note
            if res.filename and not item.filename_locked:
                item.filename = res.filename
                item.filename_locked = True
                item.category = category_for(res.filename)

    def _download(self, job: Job) -> str:
        """Run the right engine, with smart fallbacks:
        web page -> PDF it advertises -> video on it -> image gallery -> clear error;
        video site without a video (photo post) -> image gallery."""
        item = job.item
        from .site_rules import closed_reason
        reason = closed_reason(item.page_url or item.url)          # (Phase 37: e.g. Scribd – with the why)
        if reason:
            raise DownloadError(reason)
        if not item.resolved:
            self._browser_login(item)
        self._resolve(item)
        kind = item.kind
        try:
            return self._run_engine(job, kind)
        except WebPageError as e:
            if item.browser_stream:
                streams.back_to_page(item)               # (expired: the next try reads the page again)
                raise
            if item.mirrors:
                return self._next_mirror(job, e)
            return self._web_page_fallback(job, e.url)
        except DownloadError as e:
            if item.browser_stream:
                streams.back_to_page(item)
                raise
            if kind == Kind.HTTP.value and item.mirrors:
                return self._next_mirror(job, e)
            # e.g. an Instagram/X/Reddit/Pinterest post with photos instead of a video
            if kind == Kind.MEDIA.value and is_gallery_url(item.page_url or item.url):
                item.note = "No video – trying images…"
                item.url = item.page_url or item.url
                try:
                    return self._run_engine(job, Kind.GALLERY.value)
                except DownloadStopped:
                    raise
                except DownloadError as ge:
                    item.kind = Kind.MEDIA.value
                    raise DownloadError(f"{e}  ·  Images: {ge}") from None
            if kind == Kind.MEDIA.value:
                return self._browser_stream(job, e, e)
            raise

    # ---------------------------------------------- Phase 134: the stream the browser's player loaded (streams.py)
    def _browser_stream(self, job: Job, why: DownloadError, say: DownloadError) -> str:
        """The last way for a page nothing else could read. One video there → it is downloaded; several → the list is
        kept and the person chooses. Never for protected (DRM) videos or links typed on the phone. `say`: the error when
        there is nothing."""
        item = job.item
        if why.kind == "drm" or item.source == "remote" or item.public_only or job.stop_event.is_set():
            raise say
        page = item.page_url or item.url
        found = item.streams
        if not found and self.stream_source is not None and self.settings.browser_logins:
            try:
                found = self.stream_source(page) or []
            except Exception:  # noqa: BLE001 - only a bonus
                log.exception("asking the browser for its streams failed")
        found = streams.candidates(found, self.settings) if found else []
        item.streams = found
        if not found:
            raise say
        if len(found) > 1:
            raise DownloadError(f"Your browser plays {len(found)} videos on this page – right-click this download → "
                                "\"Choose the video…\"") from None
        before = (item.url, item.kind, item.filename, item.filename_locked, item.page_url, item.user_agent)
        item.page_url = page
        streams.apply(item, found[0])
        item.note = "The stream your browser plays – its link expires soon"
        self._emit("changed", item)
        log.info("using the stream the browser loaded for %s", redact_url(page))
        try:
            return self._run_engine(job, item.kind)
        except DownloadStopped:
            raise
        except DownloadError as e:
            log.info("the browser's stream failed too: %s", e)
            (item.url, item.kind, item.filename, item.filename_locked, item.page_url, item.user_agent) = before
            item.stream_headers, item.browser_stream, item.final_url, item.note, item.segments = {}, False, "", "", []
            raise say from None

    def use_stream(self, item_id: str, stream: dict) -> None:
        """The video the person chose from `item.streams`."""
        with self.lock:
            item = self.items.get(item_id)
            if not item or item_id in self.jobs:
                return
            item.page_url = item.page_url or item.url
            streams.apply(item, stream)
            item.segments, item.part_path, item.downloaded, item.size = [], "", 0, None
        self.start(item_id)

    def _next_mirror(self, job: Job, first: DownloadError) -> str:
        """Phase 134: the same file at another address (JDownloader: mirrors). Each one is compared with what is
        already here, then continues it; the address you gave stays when none of them works."""
        item = job.item
        own = (item.url, item.final_url, item.etag, item.last_modified, item.note)
        tried = 0
        for url in item.mirrors:
            if job.stop_event.is_set():
                break
            tried += 1
            new = DownloadItem(url=url, referer=item.referer, cookies=item.cookies,
                               cookie_url=item.cookie_url or own[0], public_only=item.public_only)
            if same_file(item, new, self.settings) is False:
                continue
            item.url, item.final_url, item.etag, item.last_modified = url, "", "", ""
            item.note = f"Going on from {site_key(host_of(url)) or 'the next address'}"
            self._emit("changed", item)
            try:
                return self._run_engine(job, Kind.HTTP.value)
            except DownloadStopped:
                raise
            except DownloadError as e:
                log.info("the mirror %s failed too: %s", redact_url(url), e)
        item.url, item.final_url, item.etag, item.last_modified, item.note = own
        if job.stop_event.is_set():
            raise DownloadStopped()
        raise DownloadError(f"{first}  ·  {tried} other address{'es' if tried != 1 else ''} tried too") from None

    def _web_page_fallback(self, job: Job, page: str) -> str:
        from .resolvers import fetch_page, pdf_in_html
        item = job.item
        # 1) scholarly / document pages that point at their PDF
        try:
            final, html, status = fetch_page(page, self.settings, item)
            pdf = pdf_in_html(html, final) if status < 400 else None
            person = wants_a_person(html, status)          # (Phase 134: said only when nothing else worked)
        except Exception:  # noqa: BLE001
            pdf, person = None, False
        if pdf and pdf != page:
            item.page_url = item.page_url or page
            item.url, item.final_url, item.segments, item.part_path = pdf, "", [], ""
            item.note = "PDF found on page"
            try:
                return self._run_engine(job, Kind.HTTP.value)
            except WebPageError:
                raise DownloadError("The page links a PDF, but it opens another web page – you probably "
                                    "need to be logged in. Open it in your browser and click the PDF; the "
                                    "extension will pass your login.") from None
        # 2) a video on the page (yt-dlp: embedded players, HTML5 video, HLS…)
        item.page_url = item.page_url or page
        item.url = page
        item.note = "Looking for a video on the page…"
        try:
            return self._run_engine(job, Kind.MEDIA.value)
        except DownloadStopped:
            raise
        except DownloadError as media_err:
            # 3) an image gallery module for this site
            if is_gallery_url(page):
                item.note = "Looking for images…"
                return self._run_engine(job, Kind.GALLERY.value)
            item.kind = Kind.HTTP.value
            item.note = ""
            return self._browser_stream(job, media_err, PersonCheckError() if person else DownloadError(
                "This link opens a web page, not a file, and no video or document was found on it. "
                "A news story? Right-click it → \"Save as article (PDF / EPUB)\". For the files on the page "
                "use the Link Grabber"
                + (f" (video check: {str(media_err)[:160]})" if str(media_err) else "")))

    def _worker(self, job: Job) -> None:
        item = job.item
        event = "completed"
        try:
            free = system.disk_free(item.save_dir or self.settings.download_dir)
            if free is not None and item.size:
                # (what the other running downloads still need is spoken for already – Phase 26)
                with self.lock:
                    others = sum(max(0, (j.item.size or 0) - j.item.downloaded)
                                 for j in self.jobs.values() if j is not job)
                if item.size - item.downloaded > free - others:
                    raise DownloadError("Not enough disk space (counting the other running downloads)")
            path = self._download(job)
            if self.settings.mark_of_web:
                self._mark_from_web(item, path, job)
            item.filename = os.path.basename(path)
            item.save_dir = os.path.dirname(path)
            if item.kind == Kind.TORRENT.value:
                item.category = "Torrents"
            elif item.kind == Kind.GALLERY.value:
                item.category = "Images"
                item.output_files = list(getattr(job.engine, "files", []) or [])
            else:
                item.category = category_for(item.filename)
            if self.postprocessors:
                item.status = Status.PROCESSING.value
                self._emit("changed", item)
                for pp in self.postprocessors:
                    if job.stop_event.is_set():
                        break
                    try:
                        pp(item, path, self.settings)
                    except ChecksumError:
                        raise                                 # a wrong file is a failed download (Phase 26)
                    except Exception as e:  # noqa: BLE001 - download itself succeeded
                        log.exception("post-processing failed")
                        item.error = f"Post-processing: {e}"
                if job.stop_event.is_set() and job.reason.startswith("remove"):
                    raise DownloadStopped()          # removed while extracting / converting: really remove it
            item.status = Status.COMPLETED.value
            item.finished_at = time.time()
            # the login it was given isn't needed any more – don't keep it in udp.db (Phase 26)
            item.cookies = item.session_cookies = ""
            item.streams = []
            item.archive_password = ""
        except ChecksumError as e:
            item.status = Status.FAILED.value
            item.error = str(e)
            event = "failed"
        except AlreadyHere as e:                       # (Phase 134: the same video by another link)
            event, other = "already_here", e.item
        except DownloadStopped:
            if job.reason.startswith("remove"):
                event = "removed"
            elif job.reason in ("shutdown", "schedule", "busy"):
                item.status = Status.QUEUED.value
                event = "changed"
            else:
                item.status = Status.PAUSED.value
                event = "paused"
        except DownloadError as e:
            item.error = str(e)
            if e.kind == "person_check" and self.browser_linked() and item.source != "remote" and not item.public_only:
                item.status, event = Status.PAUSED.value, "needs_person"
            elif self._try_later(item, e):
                item.status, event = Status.QUEUED.value, "changed"
            else:
                item.status, event = Status.FAILED.value, "failed"
        except Exception as e:  # noqa: BLE001
            log.exception("download crashed")
            item.status = Status.FAILED.value
            item.error = f"{e.__class__.__name__}: {e}"
            event = "failed"
        finally:
            job.speed = 0.0
            with self.lock:
                self.jobs.pop(item.id, None)
                self._ending += 1
                self.forced.discard(item.id)
                if event in ("completed", "already_here"):
                    self._run_completed += 1
                elif event in ("paused", "failed", "removed", "needs_person"):
                    self._run_interrupted = True
                self._run.pop(item.id, None)
                if event in ("completed", "failed", "paused", "needs_person"):
                    self._run[item.id] = event
                if event == "completed":
                    item.retries = 0
            try:
                if event == "removed":
                    self._finalize_remove(item, job.reason == "remove_delete")
                elif event == "already_here":
                    self._finalize_remove(item, False)
                    self._emit(event, other)
                else:
                    if event == "needs_person":
                        item.needs_person = True
                        self.wait_for_link(item.id, self.CHECK_WAIT_S)
                    self._persist(item)
                    self._emit(event, item)
            finally:
                with self.lock:
                    self._ending -= 1
                self._wake.set()

    def _try_later(self, item: DownloadItem, e: DownloadError) -> bool:
        """Phase 134: a problem that usually goes away (no connection, a busy server) isn't a failure yet: the download
        waits and is tried again, `RETRY_AFTER`."""
        from . import explain
        if not self.settings.auto_retry or item.kind not in (Kind.HTTP.value, Kind.MEDIA.value, Kind.GALLERY.value) or \
                item.retries >= len(self.RETRY_AFTER):
            return False
        h = explain.explain(str(e), kind=item.kind)
        if not (e.kind in ("network", "rate_limited") or (h is not None and h.key in ("offline", "rate_limited")) or
                re.search(r"\bHTTP(?: Error)? 5\d\d\b", str(e), re.I)):
            return False
        item.retry_at = time.time() + self.RETRY_AFTER[item.retries]
        item.retries += 1
        item.note = f"{h.title if h else 'The server is busy'} – trying again by itself ({item.retries} of " \
                    f"{len(self.RETRY_AFTER)})"
        log.info("%s – trying again in %d s", redact_url(item.url), item.retry_at - time.time())
        return True

    def run_summary(self) -> tuple[str, str] | None:
        """What the last run of the queue really did (run_message)."""
        from . import explain
        with self.lock:
            ended = [(self.items[i], how) for i, how in self._run.items() if i in self.items]

        def name(i: DownloadItem) -> str:
            return i.filename or filename_from_url(i.url) or i.url

        def of(how: str) -> list[DownloadItem]:
            return [i for i, h in ended if h == how]
        return run_message([name(i) for i in of("completed")],
                           [(name(i), explain.short(i.error, kind=i.kind)) for i in of("failed")],
                           [name(i) for i in of("needs_person")], [name(i) for i in of("paused")])

    # ============================================================= scheduler
    POWER_DELAY = 60                    # seconds to cancel "shut down / sleep when done"

    def cancel_power_action(self) -> None:
        """The window's Cancel button for "shut down / sleep when the queue is done"."""
        self._power_cancel.set()
        system.cancel_shutdown()

    CATCH_UP = dt.timedelta(hours=2)    # a start/stop time missed while the PC slept still fires within this

    def _due(self, hhmm: str, now: dt.datetime, days=None) -> str | None:
        """The day ("YYYY-MM-DD") whose `hhmm` passed since the last check – or None. Unlike comparing the clock
        with one exact minute, a time missed while the PC was asleep or busy still fires on wake-up (if it was
        less than CATCH_UP ago) – Phase 26."""
        try:
            h, m = (int(x) for x in hhmm.split(":"))
        except (ValueError, AttributeError):
            return None
        last = self._sched_last or (now - dt.timedelta(seconds=1))
        for day in (now.date(), now.date() - dt.timedelta(days=1)):
            at = dt.datetime.combine(day, dt.time(h, m))
            due = (last < at <= now and now - at <= self.CATCH_UP) or at <= now < at + dt.timedelta(minutes=1)
            if due and (days is None or at.weekday() in days):
                return day.strftime("%Y-%m-%d")
        return None

    def _run_scheduler(self) -> None:
        sch = self.settings.scheduler
        now = dt.datetime.now()
        if self._sched_last is None:
            self._sched_last = now - dt.timedelta(seconds=1)
        try:
            self._run_queue_schedules(now)
            if not sch.enabled:
                return
            day = self._due(sch.start_time, now, sch.days) if sch.start_time else None
            if day and ("start", day) not in self._sched_fired:
                self._sched_fired.add(("start", day))
                log.info("scheduler: starting queue")
                self.start_queue()
                self._emit("schedule_start", None)
            day = self._due(sch.stop_time, now, sch.days) if sch.stop_time else None
            if day and ("stop", day) not in self._sched_fired:
                self._sched_fired.add(("stop", day))
                log.info("scheduler: stopping queue")
                self.stop_queue(pause_running=True)
                self._emit("schedule_stop", None)
        finally:
            self._sched_last = now

    def _run_queue_schedules(self, now: dt.datetime) -> None:
        """Named queues: start / stop at their own time every day."""
        for q in list(self.settings.queues or []):
            name = q.get("name")
            for what in ("start", "stop"):
                day = self._due(q.get(what) or "", now) if name and q.get(what) else None
                if day and (f"{what}:{name}", day) not in self._sched_fired:
                    self._sched_fired.add((f"{what}:{name}", day))
                    log.info("queue %r: %s (schedule)", name, what)
                    self.set_queue_running(name, what == "start", pause_running=True)

    def _check_queue_done(self) -> None:
        if not self._queue_had_work or self.jobs or self._ending:    # (Phase 142: "all finished" came before the last "complete")
            return
        with self.lock:                           # (downloads waiting in a stopped named queue don't count)
            waiting = any(i.status == Status.QUEUED.value and (not self.queue_conf(i.queue) or
                                                                self.queue_running_for(i.queue))
                          for i in self.items.values())
        if waiting:
            return
        self._queue_had_work = False
        self._emit("queue_done", None)
        action = self.settings.scheduler.after_queue_done if self.settings.scheduler.enabled else "none"
        if action != "none" and (self._run_interrupted or not self._run_completed):
            # Phase 26: "when done" means the downloads finished – not that you paused them, removed them or that
            # they failed (e.g. the internet went down). Then the PC stays on.
            log.info("queue stopped without finishing (%s completed, interrupted=%s) – no %s",
                     self._run_completed, self._run_interrupted, action)
            return
        if action in ("shutdown", "sleep"):
            self._emit("power_action", None)           # (the window shows a Cancel button)
        if action == "shutdown":
            system.shutdown_pc(self.POWER_DELAY)
        elif action == "sleep":
            self._power_cancel.clear()

            def later():                                 # (60 s to cancel, like the shutdown – Phase 26)
                if not self._power_cancel.wait(self.POWER_DELAY):
                    system.sleep_pc()
            threading.Thread(target=later, daemon=True, name="udp-sleep").start()
        elif action == "exit":
            self._emit("request_exit", None)
