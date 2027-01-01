"""Phase 134 (step 5 of the self-healing downloader) – the video streams the browser's own player loaded on a page.

When yt-dlp can't read a page, the browser often plays its video all the same. The extension notes the playlists
(HLS / DASH) and video files the player loads, with the Referer and Origin the player sent; they come with the link, or
Rangvo asks for them. This module only sorts them: `clean` (what the browser sent is checked, never trusted),
`candidates` (one entry per video: a master playlist and its own qualities are the same video), `apply` (a download gets
one of them, with the player's headers and the page's title), `label` (for the list to choose from).

Never for protected videos: a DRM error ends before this is asked, and yt-dlp refuses protected playlists itself."""
from __future__ import annotations

import logging
import os
import re
from urllib.parse import urljoin, urlparse

from .models import DownloadItem, Kind
from .utils import host_of, sanitize_filename

log = logging.getLogger(__name__)
MAX = 25
_HEADER = re.compile(r"[\x21-\x7e]{1,4000}")


def _web(v) -> str:
    v = v.strip() if isinstance(v, str) else ""
    return v if len(v) <= 8000 and v.lower().startswith(("http://", "https://")) and host_of(v) else ""


def clean(raw) -> list[dict]:
    out: dict[str, dict] = {}
    for s in (raw if isinstance(raw, list) else [])[:200]:
        url = _web(s.get("url")) if isinstance(s, dict) else ""
        if not url or url in out:
            continue
        head = {k: (_web(s.get(k)) if _HEADER.fullmatch(str(s.get(k) or "")) else "") for k in ("referer", "origin")}
        try:
            size = max(0, int(s.get("size") or 0))
        except (TypeError, ValueError):
            size = 0
        out[url] = {"url": url, "type": str(s.get("type") or "")[:80], "size": size, **head,
                    "title": " ".join(str(s.get("title") or "").split())[:300],
                    "user_agent": str(s.get("user_agent") or "")[:1000] if str(s.get("user_agent") or "").isprintable()
                    else ""}
    return list(out.values())[:MAX]


def is_playlist(s: dict) -> bool:
    return "stream" in s["type"].lower() or urlparse(s["url"]).path.lower().endswith((".m3u8", ".mpd"))


def headers(s: dict) -> dict:
    return {k: v for k, v in (("Referer", s.get("referer")), ("Origin", s.get("origin"))) if v}


def _plain(url: str) -> str:
    return url.split("#")[0].split("?")[0]


def candidates(found: list[dict], settings) -> list[dict]:
    """One entry per video. An HLS master playlist names its own qualities: those leave the list."""
    from .engine.http_engine import build_client
    lists = [s for s in found if is_playlist(s)]
    if len(lists) < 2:
        return found
    inside: set[str] = set()
    for s in lists:
        if ".mpd" in _plain(s["url"]).lower() or "dash" in s["type"].lower():
            continue
        item = DownloadItem(url=s["url"], user_agent=s.get("user_agent") or "")
        try:
            with build_client(settings, item, max_connections=2) as c:
                r = c.get(s["url"], headers=headers(s))
                text = r.text[:1_000_000] if r.status_code == 200 else ""
        except Exception as e:  # noqa: BLE001 - this one can't be looked at: it stays in the list
            log.info("a playlist couldn't be looked at: %s", e)
            continue
        if "#EXT-X-STREAM-INF" not in text:
            continue
        names = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
        names += re.findall(r'URI="([^"]+)"', text)
        inside |= {_plain(urljoin(s["url"], n)) for n in names} - {_plain(s["url"])}
    return [s for s in found if _plain(s["url"]) not in inside]


def label(s: dict) -> str:
    from .utils import human_size
    name = os.path.basename(urlparse(s["url"]).path) or host_of(s["url"])
    kind = "Video stream" if is_playlist(s) else "Video file"
    parts = [kind, name[:60], human_size(s["size"]) if s["size"] else "", host_of(s["url"])]
    return "  ·  ".join(p for p in parts if p)


def back_to_page(item: DownloadItem) -> None:
    """The stream's link is used up: the next try reads the page again."""
    if item.browser_stream and _web(item.page_url):
        item.url, item.kind = item.page_url, Kind.MEDIA.value
    item.stream_headers, item.browser_stream, item.final_url = {}, False, ""


def apply(item: DownloadItem, s: dict) -> None:
    """This download takes that stream."""
    item.url, item.final_url = s["url"], ""
    item.kind = Kind.MEDIA.value if is_playlist(s) else Kind.HTTP.value
    item.stream_headers, item.browser_stream = headers(s), True
    item.resolved = True
    if s.get("user_agent") and not item.user_agent:
        item.user_agent = s["user_agent"]
    if s.get("title") and not item.filename_locked:
        ext = os.path.splitext(urlparse(s["url"]).path)[1].lower()
        ext = ".mp4" if is_playlist(s) or not re.fullmatch(r"\.[a-z0-9]{2,4}", ext) else ext
        item.filename = sanitize_filename(s["title"])[:150].rstrip(" .") + ext
        item.filename_locked = True
