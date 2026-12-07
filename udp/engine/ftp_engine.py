"""FTP downloads (Phase 26) – ftp:// links were accepted everywhere but the HTTP engine can't fetch them.

One connection per download (FTP servers usually allow only a few per user), resumable with REST, the same speed
limit, pause and progress as the HTTP engine. Logins come from the link (ftp://user:password@host/path) and are
never written to the log; without one, the anonymous login is used. Passive mode, like every browser and IDM.
"""
from __future__ import annotations

import ftplib
import logging
import os
import socket
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..config import Settings
from ..models import DownloadItem
from ..utils import PART_EXT, category_for, redact_url, sanitize_filename, unique_path
from .http_engine import DownloadError, DownloadStopped
from .ratelimit import TokenBucket

log = logging.getLogger(__name__)
CHUNK = 64 * 1024


def is_ftp_url(url: str) -> bool:
    return (url or "").lower().startswith("ftp://")


class FtpDownloader:
    def __init__(self, item: DownloadItem, settings: Settings,
                 global_limiter: TokenBucket | None = None,
                 stop_event: threading.Event | None = None):
        self.item = item
        self.settings = settings
        self.global_limiter = global_limiter or TokenBucket(0)
        self.item_limiter = TokenBucket((item.speed_limit_kbps or 0) * 1024)
        self.stop_event = stop_event or threading.Event()
        self.lock = threading.Lock()

    def snapshot_segments(self) -> list[dict]:
        return []

    # ------------------------------------------------------------------ helpers
    def _parts(self):
        u = urlsplit(self.item.url)
        if not u.hostname:
            raise DownloadError("This FTP link has no server name")
        path = unquote(u.path or "/")
        if not path or path.endswith("/"):
            raise DownloadError("This FTP link points to a folder, not a file – use the Link Grabber on it")
        return u.hostname, u.port or 21, unquote(u.username or "anonymous"), \
            unquote(u.password or ("anonymous@" if not u.username else "")), path

    def _connect(self) -> ftplib.FTP:
        host, port, user, password, _path = self._parts()
        ftp = ftplib.FTP(timeout=self.settings.timeout)
        try:
            ftp.connect(host, port)
            ftp.login(user, password)
            ftp.set_pasv(True)
            ftp.voidcmd("TYPE I")                      # binary
        except ftplib.error_perm as e:
            ftp.close()
            raise DownloadError(f"The FTP server refused the login: {str(e)[:150]}") from None
        return ftp

    def _sleep(self, attempt: int) -> None:
        end = time.monotonic() + min(30.0, 2.0 ** (attempt - 1))
        while time.monotonic() < end:
            if self.stop_event.is_set():
                raise DownloadStopped()
            time.sleep(0.1)

    # ---------------------------------------------------------------------- run
    def run(self) -> str:
        item, s = self.item, self.settings
        _host, _port, _user, _pw, path = self._parts()
        if not item.filename_locked or not item.filename:
            item.filename = sanitize_filename(os.path.basename(path), "download")
        item.category = category_for(item.filename)
        if not item.save_dir:
            base = s.download_dir
            if s.use_categories:
                base = os.path.join(base, item.category)
            item.save_dir = base
        os.makedirs(item.save_dir, exist_ok=True)
        part = Path(item.part_path) if item.part_path else None
        if not (part and part.exists()):
            final = unique_path(item.save_dir, item.filename)
            item.filename = final.name
            part = Path(str(final) + PART_EXT)
            item.part_path = str(part)
            part.write_bytes(b"")
            item.downloaded = 0
        attempt = 0
        while True:
            if self.stop_event.is_set():
                raise DownloadStopped()
            try:
                self._transfer(path, part)
                break
            except (DownloadStopped, DownloadError):
                raise
            except (OSError, EOFError, ftplib.error_temp, ftplib.error_reply, socket.timeout) as e:
                attempt += 1
                if attempt > s.max_retries:
                    raise DownloadError(f"FTP failed after {attempt - 1} retries: {str(e)[:150]}") from e
                log.info("ftp %s: retry %s (%s)", redact_url(item.url), attempt, e.__class__.__name__)
                self._sleep(attempt)
            except ftplib.error_perm as e:
                raise DownloadError(f"The FTP server refused the file: {str(e)[:150]}") from None
        final = Path(item.save_dir) / item.filename
        if final.exists():
            final = unique_path(item.save_dir, item.filename)
            item.filename = final.name
        os.replace(part, final)
        item.part_path = ""
        return str(final)

    def _transfer(self, path: str, part: Path) -> None:
        item = self.item
        ftp = self._connect()
        try:
            try:
                item.size = ftp.size(path)
                item.resumable = True
            except ftplib.error_perm:
                item.size = None                       # (some servers don't answer SIZE)
            have = part.stat().st_size
            if item.size is not None and have > item.size:
                have = 0
                part.write_bytes(b"")
            if item.size is not None and have == item.size and have > 0:
                item.downloaded = have
                return
            item.downloaded = have
            with open(part, "r+b" if have else "wb") as f:
                f.seek(have)
                conn = ftp.transfercmd(f"RETR {path}", rest=have or None)
                conn.settimeout(self.settings.timeout)
                try:
                    while True:
                        if self.stop_event.is_set():
                            raise DownloadStopped()
                        chunk = conn.recv(CHUNK)
                        if not chunk:
                            break
                        self.global_limiter.consume(len(chunk), self.stop_event)
                        self.item_limiter.consume(len(chunk), self.stop_event)
                        f.write(chunk)
                        with self.lock:
                            item.downloaded += len(chunk)
                finally:
                    conn.close()
            try:
                ftp.voidresp()
            except (ftplib.error_temp, ftplib.error_reply, OSError, EOFError):
                pass                                   # (after a stop the server may answer 426 – fine)
            if item.size is not None and part.stat().st_size < item.size:
                raise EOFError("the connection closed before the whole file arrived")
            if item.size is None:
                item.size = part.stat().st_size
        finally:
            try:
                ftp.close()
            except OSError:
                pass
