"""Phase 142 – "Take exactly this": the one file or video the person pointed at in the browser (browser_extension/pick.js).

`clean` checks what the extension sent (never trusted), `choose` says which address is fetched and how. The order for a
video: its own page when Rangvo knows that site (best quality, the right name), else the video file its player shows, else its
page. Several videos on one page: the player's own streams come along, and the download asks instead of guessing."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import streams
from .models import Kind
from .utils import host_of, sanitize_filename

KINDS = ("file", "image", "video")
VIDEO_EXT = (".mp4", ".m4v", ".webm", ".mov", ".mkv", ".mp3", ".m4a", ".ogg")


@dataclass
class Taken:
    url: str
    kind: str                    # models.Kind
    name: str                    # shown in the list
    filename: str | None = None  # the file's name, when it is known for sure
    fields: dict = field(default_factory=dict)     # for DownloadManager.add
    picture: str = ""


def _web(v) -> str:
    v = v.strip() if isinstance(v, str) else ""
    return v if len(v) <= 8000 and v.isprintable() and v.lower().startswith(("http://", "https://")) and host_of(v) else ""


def _line(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n] if isinstance(v, str) else ""


def clean(msg: dict) -> dict | None:
    """What the extension sent, checked. None: nothing in it can be fetched."""
    kind = msg.get("kind") if msg.get("kind") in KINDS else "file"
    url = msg.get("url") if isinstance(msg.get("url"), str) else ""
    url = url.strip()[:8000] if url.strip().lower().startswith("magnet:?") else _web(url)
    out = {"kind": kind, "url": url, "page": _web(msg.get("page")), "src": _web(msg.get("src")),
           "picture": _web(msg.get("picture")), "referer": _web(msg.get("referer")), "cookie_url": _web(msg.get("cookie_url")),
           "name": _line(msg.get("name"), 200), "title": _line(msg.get("title"), 300), "clock": _line(msg.get("clock"), 12),
           "browser": _line(msg.get("browser"), 40), "token": _line(msg.get("token"), 80),
           "cookies": msg["cookies"][:20000] if isinstance(msg.get("cookies"), str) else "",
           "user_agent": _line(msg.get("user_agent"), 1000),
           "more": msg.get("more") is True, "from_app": msg.get("from_app") is True,
           "streams": streams.clean(msg.get("streams"))}
    for k in ("size", "length"):
        v = msg.get(k)
        out[k] = int(v) if isinstance(v, (int, float)) and 0 < v < 1 << 50 else 0
    return out if out["url"] or out["page"] or out["src"] else None


def _name(url: str) -> str:
    return unquote(os.path.basename(urlparse(url).path.rstrip("/")))[:200] or host_of(url)


def _with_ext(name: str, url: str, fallback: str) -> str:
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    return (sanitize_filename(name)[:150].rstrip(" .") or "video") + (ext if ext in VIDEO_EXT else fallback)


def _one_video(page: str) -> str:
    """A YouTube link out of a playlist or mix names the list too: only this video is meant."""
    p = urlparse(page)
    v = parse_qs(p.query).get("v", [""])[0]
    if (p.hostname or "").lower().endswith("youtube.com") and p.path == "/watch" and v:
        return f"{p.scheme}://{p.hostname}/watch?v={quote(v)}"
    return page


def choose(req: dict, detect) -> Taken:
    """`detect`: DownloadManager.detect_kind (instant, no network)."""
    base = {"referer": req["referer"], "user_agent": req["user_agent"]}
    if req["cookies"]:
        base.update(cookies=req["cookies"], cookie_url=req["cookie_url"] or req["page"] or req["url"] or req["src"])
    if req["kind"] != "video":
        url = req["url"] or req["src"] or req["page"]
        kind = detect(url)
        if kind == Kind.MEDIA.value and req["kind"] == "image":      # (a picture on a video site stays a picture)
            kind = Kind.HTTP.value
        if kind == Kind.TORRENT.value:
            base = {}
        return Taken(url, kind, req["name"] or _name(url), None, base, url if req["kind"] == "image" else "")
    page, src = _one_video(req["page"]), req["src"]
    known = bool(page) and detect(page) == Kind.MEDIA.value
    title = req["name"] or req["title"]
    if page and (known or not src):
        return Taken(page, Kind.MEDIA.value, title or _name(page), None, {**base, "streams": req["streams"]}, req["picture"])
    url = src or req["url"]
    kind = detect(url)
    if kind == Kind.MEDIA.value:
        mine = [s for s in req["streams"] if s["url"] == url]
        return Taken(url, kind, title or _name(url), None, {**base, "streams": mine}, req["picture"])
    name = _with_ext(title, url, ".mp4") if title else None
    return Taken(url, Kind.HTTP.value, title or _name(url), name, base, req["picture"])
