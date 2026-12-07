"""Decide which engine a link needs – instant, no network access (safe on the GUI thread)."""
from __future__ import annotations

import re
from urllib.parse import urlparse

from .engine.gallery_engine import is_gallery_url
from .engine.media_engine import is_media_url
from .engine.torrent_engine import is_torrent_link
from .models import Kind

_STREAM_RE = re.compile(r"\.(m3u8|mpd|f4m|ism/manifest)$", re.I)


def is_stream_url(url: str) -> bool:
    try:
        return bool(_STREAM_RE.search(urlparse(url).path))
    except ValueError:
        return False


def detect_kind(url: str) -> str:
    """torrent > video (yt-dlp sites, share links, HLS/DASH streams) > image gallery > file."""
    url = (url or "").strip()
    if is_torrent_link(url):
        return Kind.TORRENT.value
    if is_stream_url(url) or is_media_url(url):
        return Kind.MEDIA.value
    if is_gallery_url(url):
        return Kind.GALLERY.value
    return Kind.HTTP.value
