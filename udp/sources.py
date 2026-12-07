"""Where a download came from (Phase 51): the website a reader would name – "YouTube", "Internet Archive",
"example.com" – worked out from what the app already keeps for every download (no network, no favicons fetched).

Which address counts: the page you gave or were on (`page_url`), else the page the browser sent the link from
(`referer`), else the file's own address. A file served from a site's content network (googlevideo.com, fbcdn.net …)
is credited to the site. Torrents: a magnet link → "Magnet link" (or the page it came from), a .torrent file on this
PC → "Torrent file". Links sent from your phone and files found with Find Files say so too.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from urllib.parse import urlparse

# site (registrable domain, or a longer host) → the name people know it by
KNOWN = {
    "youtube.com": "YouTube", "youtu.be": "YouTube", "youtube-nocookie.com": "YouTube",
    "facebook.com": "Facebook", "fb.watch": "Facebook", "fb.com": "Facebook",
    "instagram.com": "Instagram", "threads.net": "Threads",
    "x.com": "X (Twitter)", "twitter.com": "X (Twitter)", "t.co": "X (Twitter)",
    "tiktok.com": "TikTok", "vimeo.com": "Vimeo", "dailymotion.com": "Dailymotion", "twitch.tv": "Twitch",
    "reddit.com": "Reddit", "redd.it": "Reddit", "pinterest.com": "Pinterest", "linkedin.com": "LinkedIn",
    "soundcloud.com": "SoundCloud", "bandcamp.com": "Bandcamp", "mixcloud.com": "Mixcloud",
    "bilibili.com": "Bilibili", "t.me": "Telegram", "telegram.org": "Telegram", "tumblr.com": "Tumblr",
    "archive.org": "Internet Archive", "gutenberg.org": "Project Gutenberg", "openlibrary.org": "Open Library",
    "standardebooks.org": "Standard Ebooks", "wikipedia.org": "Wikipedia", "wikimedia.org": "Wikimedia Commons",
    "arxiv.org": "arXiv", "zenodo.org": "Zenodo", "core.ac.uk": "CORE", "openverse.org": "Openverse",
    "scribd.com": "Scribd", "europepmc.org": "Europe PMC", "doabooks.org": "DOAB", "oapen.org": "OAPEN",
    "drive.google.com": "Google Drive", "docs.google.com": "Google Docs", "dropbox.com": "Dropbox",
    "onedrive.live.com": "OneDrive", "1drv.ms": "OneDrive", "mega.nz": "MEGA", "mediafire.com": "MediaFire",
    "github.com": "GitHub", "gitlab.com": "GitLab", "sourceforge.net": "SourceForge",
    "microsoft.com": "Microsoft", "apple.com": "Apple", "mozilla.org": "Mozilla", "python.org": "Python",
    "videolan.org": "VideoLAN", "bbc.co.uk": "BBC", "bbc.com": "BBC", "theguardian.com": "The Guardian",
    "nytimes.com": "The New York Times", "ndtv.com": "NDTV", "thehindu.com": "The Hindu",
}
# content networks → the site they serve
CDN = {
    "googlevideo.com": "youtube.com", "ytimg.com": "youtube.com", "ggpht.com": "youtube.com",
    "fbcdn.net": "facebook.com", "cdninstagram.com": "instagram.com", "twimg.com": "x.com",
    "tiktokcdn.com": "tiktok.com", "tiktokv.com": "tiktok.com", "vimeocdn.com": "vimeo.com",
    "dmcdn.net": "dailymotion.com", "sndcdn.com": "soundcloud.com", "redditmedia.com": "reddit.com",
    "pinimg.com": "pinterest.com", "licdn.com": "linkedin.com", "githubusercontent.com": "github.com",
    "dropboxusercontent.com": "dropbox.com", "ttvnw.net": "twitch.tv", "bcbits.com": "bandcamp.com",
}
_SECOND = {"co", "com", "org", "net", "ac", "gov", "edu", "gob", "nic", "res"}


@dataclass
class Origin:
    name: str           # what the list shows: "YouTube", "example.com", "Magnet link" …
    site: str           # the site's domain ("" for magnet links / local files) – for filtering and colours
    url: str            # the page to open ("" when there is none)
    via: str = ""       # the host the file itself came from, when it is another one ("rr3.googlevideo.com")
    how: str = ""       # "phone" | "finder" | "" – how the link reached the app


def site_of(host: str) -> str:
    """The registrable part of a host: "www.bbc.co.uk" → "bbc.co.uk", "m.youtube.com" → "youtube.com"."""
    host = (host or "").lower().strip(".").split(":")[0]
    if not host or host.replace(".", "").isdigit() or host.startswith("["):
        return host                                    # an IP address stays as it is
    for long in KNOWN:                                 # longer known hosts first (drive.google.com …)
        if long.count(".") >= 2 and (host == long or host.endswith("." + long)):
            return long
    parts = host.split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _SECOND:
        base = ".".join(parts[-3:])
    else:
        base = ".".join(parts[-2:])
    return CDN.get(base, base)


def _web(url: str) -> str:
    u = (url or "").strip()
    return u if u.lower().startswith(("http://", "https://")) else ""


def origin(item) -> Origin:
    """Where `item` (a DownloadItem) came from."""
    page = _web(getattr(item, "page_url", "")) or _web(getattr(item, "referer", ""))
    file_url = (getattr(item, "url", "") or "").strip()
    how = {"remote": "phone", "finder": "finder"}.get(getattr(item, "source", "") or "", "")
    main = page or _web(file_url)
    if not main:
        if file_url.lower().startswith("magnet:"):
            return Origin("Magnet link", "", "", how=how)
        if file_url.lower().endswith(".torrent") or file_url.lower().startswith("file:"):
            return Origin("Torrent file" if file_url.lower().endswith(".torrent") else "This PC", "", "", how=how)
        return Origin("Unknown", "", "", how=how)
    site = site_of(urlparse(main).hostname or "")
    name = KNOWN.get(site, site)
    via = ""
    if page and _web(file_url):                       # the file itself came from another host (a content network)
        fh = (urlparse(file_url).hostname or "").lower()
        ph = (urlparse(page).hostname or "").lower()
        if fh and fh != ph and not fh.endswith("." + ph.removeprefix("www.")):
            via = fh
    return Origin(name, site, main, via=via, how=how)


def badge_color(site: str) -> str:
    """A steady colour for a site's letter badge (the same site always gets the same colour)."""
    palette = ["#c0392b", "#d35400", "#b9770e", "#27ae60", "#16a085", "#2980b9", "#8e44ad", "#2c3e50",
               "#c2185b", "#00838f", "#6d4c41", "#5d6d7e"]
    special = {"youtube.com": "#e62117", "facebook.com": "#1877f2", "instagram.com": "#c13584",
               "x.com": "#14171a", "twitter.com": "#14171a", "tiktok.com": "#111111", "vimeo.com": "#1ab7ea",
               "reddit.com": "#ff4500", "soundcloud.com": "#ff5500", "archive.org": "#333333",
               "github.com": "#24292f", "drive.google.com": "#1a73e8", "dropbox.com": "#0061fe",
               "gutenberg.org": "#7b4b2a", "wikipedia.org": "#555555", "wikimedia.org": "#3366cc",
               "telegram.org": "#229ed9", "t.me": "#229ed9", "twitch.tv": "#9146ff"}
    if site in special:
        return special[site]
    if not site:
        return "#7f8c8d"
    return palette[int(hashlib.md5(site.encode()).hexdigest(), 16) % len(palette)]


def badge_letter(name: str) -> str:
    for ch in name:
        if ch.isalnum():
            return ch.upper()
    return "?"
