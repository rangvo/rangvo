"""Multi-connection, resumable HTTP(S) download engine.

How it works (the same idea IDM uses):
1. Probe the URL with a `Range: bytes=0-0` GET (many servers reject HEAD).
   206 + Content-Range  -> size known and resumable -> split into segments.
   200                  -> single stream (restart from zero if it breaks).
2. Each worker thread downloads one byte range and writes it at its offset in
   `<name>.udpart` (pre-allocated to full size).
3. When a worker finishes, it *steals work*: it splits the biggest remaining
   segment in half and downloads the second half (dynamic segmentation), so all
   connections stay busy until the very end.
4. Segment positions are saved regularly, so a download survives pause, app
   restart or a power cut, and continues where it stopped.
5. Every read goes through the global/per-download token bucket (speed limit).
6. Phase 134: a server that refuses some of the connections keeps the ones it accepts – the others hand their part
   back and stop; the number is remembered for that server (HOST_LIMITS) for a few hours.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from urllib.parse import urlparse

from ..utils import leaving_out

with leaving_out("click", "pygments"):            # (Phase 132: only httpx's own command line needs them)
    import httpx

from ..config import Settings
from ..models import DownloadItem
from ..utils import PART_EXT, category_for, choose_filename, host_of, same_site, site_key, unique_path
from .ratelimit import TokenBucket

log = logging.getLogger(__name__)

CHUNK = 64 * 1024
MIN_SEGMENT = 1024 * 1024          # don't create segments smaller than 1 MB
MIN_STEAL = 2 * 1024 * 1024        # only split a segment with >= 2 MB left
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
REFUSED_STATUS = {403, 429, 503, 509}   # Phase 134: how servers say "too many connections" (403 also: expired)
HOST_LIMITS: dict[str, tuple[int, float]] = {}   # server -> (connections it accepted, when) – this run only
HOST_LIMIT_S = 6 * 3600
SAMPLE = 64 * 1024                 # Phase 134: bytes compared before another address continues a file


class DownloadStopped(Exception):
    """Pause / cancel requested."""


class DownloadError(Exception):
    """Permanent failure (after retries)."""
    kind = ""                           # Phase 134: the failure doctor's type, when it looked at this error


class WebPageError(DownloadError):
    """The link opened a web page, not a file (the manager then looks for a video/PDF on it)."""

    def __init__(self, url: str):
        super().__init__(f"This link is a web page, not a file: {url}")
        self.url = url


class _Refused(Exception):
    """Phase 134: the server refused this connection (REFUSED_STATUS); `error` is what it means if it was the only
    one."""

    def __init__(self, error: Exception):
        super().__init__(str(error))
        self.error = error


class PersonCheckError(DownloadError):
    """Phase 134: the website wants a person – a check or a countdown on its page. Rangvo never answers it."""
    kind = "person_check"

    def __init__(self):
        super().__init__("The website wants to check that you're a person (or shows a countdown). Pass it in your browser "
                         "and start the download there – Rangvo takes the file over.")


HTML_EXTS = {".html", ".htm", ".xhtml", ".shtml", ".mhtml", ".mht"}


@dataclass
class ProbeResult:
    final_url: str
    size: int | None
    resumable: bool
    filename: str
    content_type: str
    decode: bool = False   # server insists on Content-Encoding -> decode, no resume
    disposition: bool = False   # server sent Content-Disposition (it *is* a download)
    etag: str = ""         # the file's version on the server (Phase 26: resume only the same file)
    last_modified: str = ""

    @property
    def is_web_page(self) -> bool:
        ctype = self.content_type.lower()
        if "text/html" not in ctype and "application/xhtml" not in ctype:
            return False
        if self.disposition:
            return False
        ext = os.path.splitext(urlparse(self.final_url).path)[1].lower()
        return ext not in HTML_EXTS


def _cookie_domain(owner_url: str) -> str:
    """The cookie-jar domain for a login that belongs to `owner_url`: its whole website (".example.com"), so the
    login reaches download.example.com too – but never another website."""
    host = host_of(owner_url) if "://" in owner_url else owner_url.lower()
    site = site_key(host)
    if not site:
        return ""
    if "." not in site:                         # localhost: the cookie jar calls it "localhost.local"
        return site + ".local"
    if site.replace(".", "").isdigit() or ":" in site:
        return site                             # an IP address: exactly that address
    return "." + site


def add_cookies(client: httpx.Client, raw: str, owner_url: str) -> None:
    """Put a raw "a=1; b=2" Cookie header into the client's cookie jar, scoped to the website it belongs to.
    httpx then sends it to that website only – on redirects too – and never to a CDN or another site."""
    domain = _cookie_domain(owner_url)
    if not raw or not domain:
        return
    for pair in raw.split(";"):
        if "=" not in pair:
            continue
        name, value = pair.strip().split("=", 1)
        if name.strip():
            client.cookies.set(name.strip(), value.strip(), domain=domain, path="/")


def request_headers(item: DownloadItem | None, url: str) -> dict:
    """Per-request headers (Phase 26): the item's own headers only for its own website; the Referer in full for
    the same website and only as an origin for another one (like a browser's default referrer policy)."""
    if item is None:
        return {}
    out: dict = {}
    origin = item.page_url or item.url
    if item.referer:
        if same_site(item.referer, url) or same_site(origin, url):
            out["Referer"] = item.referer
        else:
            p = urlparse(item.referer)
            if p.scheme in ("http", "https") and p.netloc:
                out["Referer"] = f"{p.scheme}://{p.netloc}/"
    if item.stream_headers and same_site(item.url, url):         # (Phase 134: what the browser's player sent there)
        out.update(item.stream_headers)
    if item.headers and same_site(origin, url):
        for k, v in item.headers.items():
            out[str(k)] = str(v)
    return out


def build_client(settings: Settings, item: DownloadItem | None = None,
                 max_connections: int = 16) -> httpx.Client:
    headers = {
        "User-Agent": (item.request_user_agent if item and item.request_user_agent else settings.user_agent),
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    timeout = httpx.Timeout(connect=settings.timeout, read=settings.timeout,
                            write=settings.timeout, pool=settings.timeout * 2)
    kwargs = dict(headers=headers, follow_redirects=True, timeout=timeout,
                  verify=settings.verify_ssl,
                  limits=httpx.Limits(max_connections=max_connections,
                                      max_keepalive_connections=max_connections))
    if settings.proxy:
        kwargs["proxy"] = settings.proxy
    if item is not None and item.public_only and not settings.proxy:
        # Phase 30 (files from Find Files): every connection – also after a redirect – only to a public address,
        # exactly the one that was checked (see finder._SafeBackend)
        from ..finder import _SafeBackend
        transport = httpx.HTTPTransport(verify=settings.verify_ssl, retries=0,
                                        limits=kwargs.pop("limits"))
        if hasattr(transport, "_pool") and hasattr(transport._pool, "_network_backend"):
            transport._pool._network_backend = _SafeBackend()
        kwargs.pop("verify", None)
        kwargs["transport"] = transport
    client = httpx.Client(**kwargs)
    if item:
        for raw, owner in item.cookie_sets():
            add_cookies(client, raw, owner)
    return client


_CR_RE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.I)
_CR_EMPTY = re.compile(r"bytes\s+\*/(\d+)", re.I)


MAX_REDIRECTS = 20


def _stream_following(client: httpx.Client, url: str, headers_for, extra: dict):
    """GET that follows redirects itself, so every hop gets the headers meant for *its* website (Phase 26: the
    item's own headers and full Referer never ride along to another site on a redirect). Cookies come from the
    client's jar, which scopes them by website anyway. Returns an open streaming response (close it)."""
    current = url
    for _hop in range(MAX_REDIRECTS + 1):
        req = client.build_request("GET", current, headers={**(headers_for(current) if headers_for else {}),
                                                            **extra})
        r = client.send(req, stream=True, follow_redirects=False)
        loc = r.headers.get("Location")
        if r.is_redirect and loc:
            r.close()
            from urllib.parse import urljoin
            current = urljoin(str(r.url), loc)
            continue
        return r
    raise DownloadError("Too many redirects")


def probe(client: httpx.Client, url: str, headers: dict | None = None, headers_for=None) -> ProbeResult:
    """Find final URL, size, resume support and filename with one tiny request."""
    if headers_for is None:
        fixed = dict(headers or {})
        headers_for = lambda _u: fixed  # noqa: E731
    import contextlib
    r = _stream_following(client, url, headers_for, {"Range": "bytes=0-0"})
    with contextlib.closing(r):
        final_url = str(r.url)
        ctype = r.headers.get("Content-Type", "")
        cd = r.headers.get("Content-Disposition")
        encoding = r.headers.get("Content-Encoding", "identity").lower()
        name = choose_filename(final_url if not cd else url, cd, ctype)
        if not cd and final_url != url:
            # redirect targets (CDN links) usually have the better name
            name = choose_filename(final_url, None, ctype)
        etag, modified = r.headers.get("ETag", ""), r.headers.get("Last-Modified", "")
        if r.status_code == 206:
            m = _CR_RE.search(r.headers.get("Content-Range", ""))
            size = int(m.group(3)) if m and m.group(3) != "*" else None
            return ProbeResult(final_url, size, size is not None, name, ctype, disposition=bool(cd),
                               etag=etag, last_modified=modified)
        if r.status_code == 416:   # empty file
            m = _CR_EMPTY.search(r.headers.get("Content-Range", ""))
            return ProbeResult(final_url, int(m.group(1)) if m else 0, False, name, ctype)
        if r.status_code == 200:
            size = None
            decode = encoding not in ("identity", "")
            if not decode:
                try:
                    size = int(r.headers.get("Content-Length", ""))
                except ValueError:
                    size = None
            return ProbeResult(final_url, size, False, name, ctype, decode, disposition=bool(cd),
                               etag=etag, last_modified=modified)
        if r.headers.get("cf-mitigated", "").lower() == "challenge":
            raise PersonCheckError()
        _raise_for_status(r)
        raise DownloadError(f"Unexpected HTTP status {r.status_code}")


def _raise_for_status(r: httpx.Response) -> None:
    if r.status_code in RETRYABLE_STATUS:
        raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
    if r.status_code >= 400:
        hint = {401: "login required", 403: "access denied or link expired - try 'Refresh link'",
                404: "file not found", 410: "link expired - try 'Refresh link'"}.get(
            r.status_code, r.reason_phrase)
        raise DownloadError(f"HTTP {r.status_code}: {hint}")


class HttpDownloader:
    """Downloads one DownloadItem. Mutates item fields (size, downloaded, segments...)."""

    def __init__(self, item: DownloadItem, settings: Settings,
                 global_limiter: TokenBucket | None = None,
                 stop_event: threading.Event | None = None):
        self.item = item
        self.settings = settings
        self.global_limiter = global_limiter or TokenBucket(0)
        self.item_limiter = TokenBucket((item.speed_limit_kbps or 0) * 1024)
        self.stop_event = stop_event or threading.Event()   # set by the manager (pause/cancel)
        self._abort = threading.Event()                     # set internally on a fatal error
        self.lock = threading.Lock()
        self._assigned: set[int] = set()
        self._errors: list[BaseException] = []
        self.client: httpx.Client | None = None
        self.decode = False
        self._live = 0                  # Phase 134: connections still at work (under self.lock)
        self._accepted = 0              # … how many were left after the server refused one (0 = it refused none)

    # ------------------------------------------------------------------ API
    def snapshot_segments(self) -> list[dict]:
        with self.lock:
            return [dict(s) for s in self.item.segments]

    def run(self) -> str:
        """Blocking. Returns the final file path. Raises DownloadStopped / DownloadError."""
        item = self.item
        conns = max(1, min(32, item.connections or self.settings.connections))
        self.client = build_client(self.settings, item, max_connections=conns + 2)
        try:
            self._prepare(conns)
            self._run_workers(self._allowed(conns))
            return self._finish()
        finally:
            self.client.close()

    # -------------------------------------------------------------- prepare
    def _prepare(self, conns: int) -> None:
        item = self.item
        part = Path(item.part_path) if item.part_path else None
        can_resume = bool(part and part.exists() and item.segments and item.resumable)

        if can_resume:
            # Make sure the server still serves the same file.
            info = self._probe()
            changed = ((item.etag and info.etag and info.etag != item.etag) or
                       (item.last_modified and info.last_modified and info.last_modified != item.last_modified))
            if not info.resumable or (item.size and info.size != item.size) or changed:
                log.warning("resume impossible for %s (%s), restarting", _redact(item.url),
                            "the file changed on the server" if changed else "no resume support or other size")
                can_resume = False
            else:
                item.final_url = info.final_url

        if not can_resume:
            info = self._probe()
            if info.is_web_page and not item.allow_html:
                raise WebPageError(info.final_url)
            item.final_url = info.final_url
            item.size = info.size
            item.resumable = info.resumable
            item.etag, item.last_modified = info.etag, info.last_modified
            self.decode = info.decode
            if not item.filename_locked or not item.filename:
                item.filename = info.filename
            if not item.save_dir:
                base = self.settings.download_dir
                if self.settings.use_categories:
                    base = os.path.join(base, category_for(item.filename))
                item.save_dir = base
            item.category = category_for(item.filename)
            os.makedirs(item.save_dir, exist_ok=True)
            if part and part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass
            final = unique_path(item.save_dir, item.filename)
            item.filename = final.name
            part = Path(str(final) + PART_EXT)
            item.part_path = str(part)
            with open(part, "wb") as f:
                if item.size:
                    f.truncate(item.size)          # pre-allocate
            item.downloaded = 0
            item.segments = self._plan_segments(item.size, item.resumable, conns)
        else:
            item.downloaded = sum(s["pos"] - s["start"] for s in item.segments)

    def _probe(self) -> ProbeResult:
        attempt = 0
        while True:
            self._check_stop()
            try:
                return probe(self.client, self.item.url,
                             headers_for=lambda u: request_headers(self.item, u))
            except DownloadError:
                raise
            except httpx.UnsupportedProtocol as e:       # (never retry: it can't work – Phase 26)
                raise DownloadError(f"This kind of link isn't supported: {_short(e)}") from e
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                attempt += 1
                if attempt > self.settings.max_retries:
                    raise DownloadError(f"Cannot connect: {_short(e)}") from e
                self._sleep_backoff(attempt)

    @staticmethod
    def _plan_segments(size: int | None, resumable: bool, conns: int) -> list[dict]:
        if size is None:
            return [{"start": 0, "end": None, "pos": 0}]
        if size == 0:
            return []
        if not resumable or size < 2 * MIN_SEGMENT or conns == 1:
            return [{"start": 0, "end": size - 1, "pos": 0}]
        n = max(1, min(conns, size // MIN_SEGMENT))
        step = size // n
        segs = []
        for i in range(n):
            start = i * step
            end = size - 1 if i == n - 1 else (i + 1) * step - 1
            segs.append({"start": start, "end": end, "pos": start})
        return segs

    # -------------------------------------------------------------- workers
    def _run_workers(self, conns: int) -> None:
        if not self.item.segments:
            return
        n = conns if self.item.resumable else 1
        self._live, self._accepted = n, 0
        threads = [threading.Thread(target=self._worker, daemon=True, name=f"seg-{i}")
                   for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        fatal = [e for e in self._errors if not isinstance(e, DownloadStopped)]
        if fatal:
            raise fatal[0]
        self._check_stop()
        if self._accepted:                     # (finished with fewer: the next file of this server starts with that)
            HOST_LIMITS[self._server()] = (self._accepted, time.monotonic())
        # unknown-size stream: cut the file to what actually arrived
        for s in self.item.segments:
            if s["end"] is None and s.get("finished"):
                with open(self.item.part_path, "r+b") as f:
                    f.truncate(s["pos"])

    def _worker(self) -> None:
        try:
            while not self._should_stop():
                idx = self._next_segment()
                if idx is None:
                    return
                gave_back = False
                try:
                    gave_back = self._download_segment(idx)
                finally:
                    if not gave_back:              # (given back: another connection may have it already)
                        with self.lock:
                            self._assigned.discard(idx)
                if gave_back:
                    return
        except BaseException as e:  # noqa: BLE001 - surfaced to run()
            with self.lock:
                self._errors.append(e)
            if not isinstance(e, DownloadStopped):
                self._abort.set()        # stop the other connections too

    @staticmethod
    def _done(seg: dict) -> bool:
        return seg["end"] is not None and seg["pos"] > seg["end"]

    def _next_segment(self) -> int | None:
        with self.lock:
            segs = self.item.segments
            for i, s in enumerate(segs):
                if i not in self._assigned and not self._done(s):
                    if s["end"] is None and s.get("finished"):
                        continue
                    self._assigned.add(i)
                    return i
            if not self.item.resumable:
                self._live -= 1
                return None
            # work stealing: split the biggest active segment
            best, best_left = None, 0
            for i in self._assigned:
                s = segs[i]
                if s["end"] is None:
                    continue
                left = s["end"] - s["pos"] + 1
                if left > best_left:
                    best, best_left = i, left
            if best is None or best_left < MIN_STEAL:
                self._live -= 1
                return None
            s = segs[best]
            mid = s["pos"] + best_left // 2
            new = {"start": mid, "end": s["end"], "pos": mid}
            s["end"] = mid - 1
            segs.append(new)
            idx = len(segs) - 1
            self._assigned.add(idx)
            return idx

    # ---------------------------------------------- Phase 134: servers that allow only a few connections
    def _server(self) -> str:
        return urlparse(self.item.final_url or self.item.url).netloc.lower()

    def _allowed(self, conns: int) -> int:
        """The connections to open: what this server accepted last time – a number you chose for this download wins."""
        hit = HOST_LIMITS.get(self._server())
        if self.item.connections or not hit or time.monotonic() - hit[1] > HOST_LIMIT_S:
            return conns
        return max(1, min(conns, hit[0]))

    def _give_back(self, idx: int, refused: bool) -> bool:
        """Stop this connection and leave its part to the others. False when it is the last one still at work."""
        with self.lock:
            if self._live <= 1:
                return False
            self._live -= 1
            if refused:
                self._accepted = self._live
            self._assigned.discard(idx)
        return True

    def _download_segment(self, idx: int) -> bool:
        """Fetch one part. True: this connection stops and gave the part back (Phase 134)."""
        item = self.item
        attempt = refusals = 0
        while True:
            self._check_stop()
            with self.lock:
                seg = item.segments[idx]
                if self._done(seg) or (seg["end"] is None and seg.get("finished")):
                    return False
                pos, end = seg["pos"], seg["end"]
            url = item.final_url or item.url
            headers = request_headers(item, url)
            if item.resumable:
                headers["Range"] = f"bytes={pos}-{end}"
                validator = item.etag if item.etag and not item.etag.startswith("W/") else item.last_modified
                if validator:
                    headers["If-Range"] = validator          # (a changed file comes back whole: 200)
            elif pos:
                # server can't resume: start this (single) stream again from 0
                with self.lock:
                    item.downloaded -= pos
                    seg["pos"] = pos = 0
            try:
                progressed = self._stream(idx, url, headers, pos)
                if progressed:
                    attempt = 0
                with self.lock:
                    seg = item.segments[idx]
                    if self._done(seg):
                        return False
                    if seg["end"] is None and seg.get("finished"):
                        return False
                # stream ended early -> retry from current position
                raise httpx.ReadError("connection closed before the range was complete")
            except (DownloadStopped, DownloadError):
                raise
            except (_Refused, ConnectionError, TimeoutError, httpx.TransportError,
                    httpx.HTTPStatusError) as e:
                if isinstance(e, _Refused):
                    if self._give_back(idx, True):
                        log.info("%s refused a connection (%s) – going on with fewer", self._server(), _short(e))
                        return True
                    e = e.error
                    if isinstance(e, DownloadError):    # (403: the refused ones may still count there – ask again)
                        refusals += 1
                        if not self._accepted or refusals > 2:
                            raise e from None
                        self._sleep_backoff(refusals)
                        continue
                attempt += 1
                if attempt > self.settings.max_retries:
                    if self._give_back(idx, False):     # (the other connections still work: they finish it)
                        return True
                    raise DownloadError(f"Failed after {attempt - 1} retries: {_short(e)}") from e
                log.info("segment %s retry %s: %s", idx, attempt, _short(e))
                self._sleep_backoff(attempt)

    def _stream(self, idx: int, url: str, headers: dict, pos: int) -> bool:
        """Download from `pos` into the part file. Returns True if any bytes arrived."""
        item = self.item
        got_any = False
        with self.client.stream("GET", url, headers=headers) as r:
            if item.resumable:
                if r.status_code == 200:
                    if "If-Range" in headers:
                        raise DownloadError("The file on the server changed while it was downloading – "
                                            "use Redownload to get the new version")
                    raise DownloadError("Server stopped supporting resume (sent the whole file)")
                if r.status_code in REFUSED_STATUS:
                    try:
                        _raise_for_status(r)
                    except (DownloadError, httpx.HTTPStatusError) as e:
                        raise _Refused(e) from None
                if r.status_code != 206:
                    _raise_for_status(r)
            elif r.status_code != 200:
                _raise_for_status(r)
                raise DownloadError(f"Unexpected HTTP status {r.status_code}")
            iterator = r.iter_bytes(CHUNK) if self.decode else r.iter_raw(CHUNK)
            with open(item.part_path, "r+b") as f:
                f.seek(pos)
                for chunk in iterator:
                    if self._should_stop():
                        raise DownloadStopped()
                    with self.lock:
                        seg = item.segments[idx]
                        end = seg["end"]
                        cur = seg["pos"]
                    if end is not None:
                        allowed = end - cur + 1
                        if allowed <= 0:
                            break
                        if len(chunk) > allowed:
                            chunk = chunk[:allowed]
                    self.global_limiter.consume(len(chunk), self.stop_event)
                    self.item_limiter.consume(len(chunk), self.stop_event)
                    f.write(chunk)
                    got_any = True
                    with self.lock:
                        seg["pos"] += len(chunk)
                        item.downloaded += len(chunk)
                        if seg["end"] is not None and seg["pos"] > seg["end"]:
                            break
                else:
                    # stream finished normally
                    with self.lock:
                        seg = item.segments[idx]
                        if seg["end"] is None:
                            seg["finished"] = True
                            item.size = seg["pos"]
        return got_any

    # --------------------------------------------------------------- finish
    def _finish(self) -> str:
        item = self.item
        part = Path(item.part_path)
        if item.size is not None and item.size > 0:
            # every byte range must really have arrived (the part file was pre-allocated, so its size alone
            # proves nothing – Phase 26)
            with self.lock:
                missing = [s for s in item.segments if s["end"] is not None and s["pos"] <= s["end"]]
            if missing:
                raise DownloadError(f"Download incomplete: {len(missing)} part(s) missing – press Resume")
            # unknown-size streams were truncated to their real length already
            actual = part.stat().st_size
            if actual != item.size:
                raise DownloadError(f"Size mismatch: expected {item.size}, got {actual}")
            if item.downloaded < item.size:
                item.downloaded = item.size
        final = Path(item.save_dir) / item.filename
        if final.exists():
            final = unique_path(item.save_dir, item.filename)
            item.filename = final.name
        os.replace(part, final)
        item.part_path = ""
        item.segments = []
        return str(final)

    # -------------------------------------------------------------- helpers
    def _should_stop(self) -> bool:
        return self.stop_event.is_set() or self._abort.is_set()

    def _check_stop(self) -> None:
        if self._should_stop():
            raise DownloadStopped()

    def _sleep_backoff(self, attempt: int) -> None:
        delay = min(30.0, 1.0 * (2 ** (attempt - 1)))
        end = time.monotonic() + delay
        while time.monotonic() < end:
            self._check_stop()
            time.sleep(0.1)


def same_file(item: DownloadItem, new: DownloadItem, settings: Settings) -> bool | None:
    """Phase 134 – may `new` (another address) continue the file of `item`? True: the size fits and the bytes already
    here are the same there; False: another file, a web page, or it can't be reached; None: nothing to compare yet.
    Two files joined by mistake would look finished and be broken, so the bytes are looked at, not only the size."""
    client = build_client(settings, new, max_connections=2)
    try:
        info = probe(client, new.url, headers_for=lambda u: request_headers(new, u))
        if info.is_web_page:
            return False
        if item.size and info.size != item.size:
            return False
        part = Path(item.part_path) if item.part_path else None
        best = max((s for s in item.segments if s["pos"] > s["start"]), key=lambda s: s["pos"] - s["start"],
                   default=None)
        if best is None or part is None or not part.exists() or not info.resumable:
            return True if item.size else None
        n = min(SAMPLE, best["pos"] - best["start"])
        a = best["pos"] - n
        with open(part, "rb") as f:
            f.seek(a)
            have = f.read(n)
        r = _stream_following(client, info.final_url, lambda u: request_headers(new, u),
                              {"Range": f"bytes={a}-{a + n - 1}"})
        try:
            return r.status_code == 206 and r.read() == have
        finally:
            r.close()
    except (DownloadError, httpx.HTTPError, OSError, ValueError) as e:
        log.info("%s can't continue the file: %s", _redact(new.url), _short(e))
        return False
    finally:
        client.close()


def _redact(url: str) -> str:
    from ..utils import redact_url
    return redact_url(url)


def _short(e: BaseException) -> str:
    s = str(e) or e.__class__.__name__
    return s if len(s) < 200 else s[:200] + "..."
