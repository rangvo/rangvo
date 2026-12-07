"""Data model for a download item."""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from enum import Enum


class Status(str, Enum):
    QUEUED = "queued"            # waiting for a free slot
    DOWNLOADING = "downloading"
    PAUSED = "paused"            # stopped by the user, resumable
    PROCESSING = "processing"    # post-processing (extract / convert / merge)
    COMPLETED = "completed"
    FAILED = "failed"

    @property
    def label(self) -> str:
        return self.value.capitalize()


ACTIVE = {Status.DOWNLOADING, Status.PROCESSING}


class Kind(str, Enum):
    HTTP = "http"          # direct file link (own segmented engine)
    MEDIA = "media"        # video/audio site (yt-dlp)
    GALLERY = "gallery"    # image galleries / photo posts (gallery-dl)
    TORRENT = "torrent"    # magnet links and .torrent files (libtorrent)
    ARTICLE = "article"    # a web page's article saved as PDF / EPUB (udp/article.py – Phase 37)


@dataclass
class DownloadItem:
    url: str
    kind: str = Kind.HTTP.value
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    filename: str = ""               # final file name (may be empty until probed)
    filename_locked: bool = False    # user chose the name - don't overwrite from server
    save_dir: str = ""
    category: str = "Other"
    size: int | None = None
    downloaded: int = 0
    status: str = Status.QUEUED.value
    error: str = ""
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    position: int = 0                # order in the queue
    queue: str = ""                  # named queue ("" = the main queue) – Phase 24
    # request details (from browser extension / advanced add dialog)
    referer: str = ""
    cookies: str = ""                # raw Cookie header value
    cookie_url: str = ""             # the address `cookies` belong to (Phase 26: only sent to that website)
    source: str = ""                 # where the link came from: "" (app/extension) | "remote" (phone) – Phase 26
    #                                  | "finder" (Find Files, Phase 30)
    public_only: bool = False        # Phase 30: connect only to public addresses, pinned (finder._SafeBackend) –
    #                                  set for files from Find Files, so no redirect or DNS trick reaches your network
    user_agent: str = ""
    headers: dict = field(default_factory=dict)
    connections: int = 0             # 0 = use settings
    speed_limit_kbps: int = 0        # per-download limit, 0 = none
    # smart links
    page_url: str = ""               # the link the user gave, when `url` was resolved from it
    resolved: bool = False           # resolvers already ran
    allow_html: bool = False         # save web pages as .html instead of looking for a video/PDF
    article_format: str = ""         # Phase 37: "pdf" / "epub" for an article ("" = Settings → article_format)
    snapshot: str = ""               # Phase 37: the page as the browser showed it (a file in <data>/articles/)
    note: str = ""                   # live detail shown in the Status column (peers, files, source)
    stream: bool = False             # "play while downloading": torrents fetch pieces in order
    preview_path: str = ""           # file inside a torrent to play while it downloads
    # engine state (for resume)
    final_url: str = ""
    resumable: bool = False
    etag: str = ""                   # the server's version of the file, to check it is unchanged on resume (Phase 26)
    last_modified: str = ""
    segments: list = field(default_factory=list)   # [{"start","end","pos"}]
    part_path: str = ""
    # media (yt-dlp)
    media_format: str = ""           # preset key
    media_title: str = ""
    # post-processing options
    auto_extract: bool | None = None  # None = follow settings
    archive_password: str = ""
    convert_preset: str = ""          # run converter after download
    expected_checksum: str = ""       # "sha256:abcd..." / "md5:..."
    checksum_ok: bool | None = None
    output_files: list = field(default_factory=list)  # extracted / converted outputs
    # Phase 51: torrents – the files inside and which of them to fetch
    torrent_files: list = field(default_factory=list)  # [{"path": str, "size": int}] once the metadata is known
    file_wanted: list = field(default_factory=list)    # [bool] per file of torrent_files ([] = every file)
    choose_files: bool = False       # ask which files to fetch before downloading (a torrent with several files)
    files_pending: bool = False      # the torrent waits for that choice (the Downloads list asks)

    # ---------------------------------------------------------------- helpers
    @property
    def status_enum(self) -> Status:
        return Status(self.status)

    @property
    def path(self) -> str:
        import os
        return os.path.join(self.save_dir, self.filename) if self.filename else ""

    # Logins asked from the browser for this run only (Phase 24): plain attributes, not dataclass fields, so they
    # are never written to udp.db. The cookies/user agent saved with the download win.
    session_cookies = ""
    session_user_agent = ""
    session_cookie_url = ""          # the address the browser was asked about

    @property
    def request_cookies(self) -> str:
        return self.cookies or self.session_cookies

    def cookie_sets(self) -> list[tuple[str, str]]:
        """[(raw Cookie header, address it belongs to)] – Phase 26: every login only goes to its own website."""
        out = []
        if self.cookies:
            out.append((self.cookies, self.cookie_url or self.page_url or self.url))
        if self.session_cookies:
            out.append((self.session_cookies, self.session_cookie_url or self.url))
        return out

    def cookies_for(self, url: str) -> str:
        """The cookies that may be sent to this address ("" when the login belongs to another website)."""
        from .utils import same_site
        return "; ".join(c for c, owner in self.cookie_sets() if same_site(owner, url))

    @property
    def request_user_agent(self) -> str:
        return self.user_agent or (self.session_user_agent if self.session_cookies and not self.cookies else "")

    @property
    def progress(self) -> float:
        if self.status == Status.COMPLETED.value:
            return 100.0
        if self.size:
            return min(100.0, self.downloaded * 100.0 / self.size)
        return 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "DownloadItem":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})
