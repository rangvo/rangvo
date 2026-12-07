"""Video / audio site downloads through yt-dlp (YouTube, Instagram, Facebook, X, Vimeo,
SoundCloud, Dailymotion, ~1800 sites) plus any page with an HTML5 <video>.

Integrates with the manager exactly like the HTTP engine: pause (stop_event), resume
(yt-dlp .part files), global speed limit (token bucket inside the progress hook),
progress/size reporting and cookies from the browser extension or the browser itself.
"""
from __future__ import annotations

import functools
import re
import logging
import os
import tempfile
import threading
from dataclasses import dataclass, field
from urllib.parse import urlparse

from ..config import Settings
from ..models import DownloadItem, Kind
from ..tools import ffmpeg_location_for_ytdlp
from ..utils import looks_like_file_url, redact_url as _redact, same_site, sanitize_filename
from .http_engine import DownloadError, DownloadStopped
from .ratelimit import TokenBucket
from .. import __version__ as _V
_UA = f"Rangvo/{_V}"          # (106.1: the name the app gives servers – was the old name)

log = logging.getLogger(__name__)

# key -> (label, is_audio, max_height)
FORMAT_PRESETS: dict[str, tuple[str, bool, int | None]] = {
    "best": ("Best quality (MP4 when possible)", False, None),
    "2160": ("4K 2160p", False, 2160),
    "1440": ("1440p", False, 1440),
    "1080": ("1080p Full HD", False, 1080),
    "720": ("720p HD", False, 720),
    "480": ("480p", False, 480),
    "360": ("360p (small)", False, 360),
    "audio_mp3": ("Audio only – MP3 (320 kbps)", True, None),
    "audio_m4a": ("Audio only – M4A (AAC)", True, None),
    "audio_best": ("Audio only – original (no re-encode)", True, None),
}


def is_audio_preset(key: str) -> bool:
    return FORMAT_PRESETS.get(key, ("", False, None))[1]


_IGNORED_IES = {"Generic", "CommonMistakes", "UnicodeBOM", "GenericIE"}

# Share / short links that yt-dlp has no extractor for, but that redirect to a real video page
# (e.g. the "Copy link" button on a Facebook reel gives facebook.com/share/r/<code>/).
SHARE_LINK_RE = re.compile(r"""^https?://(?:
      (?:[\w-]+\.)?facebook\.com/(?:share/(?:r|v|p|reel)/|watch/?\?|story\.php)
    | (?:www\.)?fb\.watch/
    | (?:[\w-]+\.)?instagram\.com/share/
    | l\.facebook\.com/l\.php
    | l\.instagram\.com/
)""", re.X | re.I)

BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


@functools.lru_cache(maxsize=1)
def _extractors():
    from yt_dlp.extractor import gen_extractor_classes
    return [ie for ie in gen_extractor_classes() if ie.ie_key() not in _IGNORED_IES]


def _unwrap(url: str) -> str:
    """l.facebook.com/l.php?u=<real url> -> <real url>"""
    from urllib.parse import parse_qs
    p = urlparse(url)
    if p.netloc.lower() in ("l.facebook.com", "lm.facebook.com", "l.instagram.com"):
        target = parse_qs(p.query).get("u", [""])[0]
        if target.startswith("http"):
            return target
    return url


def is_share_link(url: str) -> bool:
    return bool(SHARE_LINK_RE.match(url or ""))


def _dedicated(url: str) -> bool:
    """True when yt-dlp has a *dedicated* (non-generic) extractor for this exact URL
    (e.g. facebook.com/reel/<id>, /watch/?v=<id>, instagram.com/reel/<code>). The share/short
    links do NOT match here – that is the whole point: they must be resolved to one of these first."""
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return False
    for ie in _extractors():
        try:
            if ie.suitable(url):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


@functools.lru_cache(maxsize=2048)
def is_media_url(url: str) -> bool:
    """True when a dedicated yt-dlp extractor handles this URL (YouTube, Instagram...),
    or it is a share/short link of a video site that redirects to one."""
    if not url.lower().startswith(("http://", "https://")):
        return False
    if is_share_link(url):
        return True
    if looks_like_file_url(url):
        return False
    return _dedicated(url)


def detect_kind(url: str) -> str:
    return Kind.MEDIA.value if is_media_url(url) else Kind.HTTP.value


# --------------------------------------------------------------------- options
class _YdlLogger:
    """Send yt-dlp output to our log file instead of the console."""

    def debug(self, msg):
        if not msg.startswith("[debug]"):
            log.debug(msg)

    def info(self, msg):
        log.debug(msg)

    def warning(self, msg):
        log.info("yt-dlp: %s", msg)

    def error(self, msg):
        log.warning("yt-dlp: %s", msg)


def ytdlp_version() -> str:
    try:
        from yt_dlp.version import __version__
        return __version__
    except Exception:  # noqa: BLE001
        return "?"


def update_ytdlp() -> tuple[bool, str]:
    """Update yt-dlp (sites change often).
    From source: pip installs the newest yt-dlp into the app's environment.
    The packaged .exe (Phase 26): the newest official yt-dlp release is downloaded from GitHub, checked against the
    release's own SHA-256 list (the same check `yt-dlp -U` does) and used from the next start on – instead of the
    copy inside the .exe, which could only be updated by rebuilding the app."""
    import subprocess
    import sys
    if getattr(sys, "frozen", False):
        return _update_frozen_ytdlp()
    from ..system import pip_upgrade                  # (Phase 95: no pip warning shown as the result)
    ok, msg = pip_upgrade("yt-dlp")
    return ok, msg + (" Restart the app to use it." if ok and "updated to" in msg else "")


# ---------------------------------------------------------------- a newer yt-dlp for the .exe (Phase 26)
YTDLP_RELEASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"


def ytdlp_override_dir():
    import sys
    from pathlib import Path
    from .. import APP_ID, paths
    base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" and not os.environ.get("UDP_DATA_DIR") else ""
    d = (Path(base) / APP_ID if base else paths.data_dir()) / "yt-dlp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _zip_version(path: str) -> str:
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            text = z.read("yt_dlp/version.py").decode("utf-8", "replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return ""
    m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)", text)
    return m.group(1) if m else ""


def _exe_stamp() -> str:
    import sys
    try:
        st = os.stat(sys.executable)
        return f"{st.st_size}:{int(st.st_mtime)}"
    except OSError:
        return ""


def _update_frozen_ytdlp(timeout: float = 120) -> tuple[bool, str]:
    import hashlib
    import json
    import urllib.request
    folder = ytdlp_override_dir()
    try:
        def get(name: str) -> bytes:
            req = urllib.request.Request(YTDLP_RELEASE + name, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:     # noqa: S310 (fixed https address)
                return r.read()
        sums = get("SHA2-256SUMS").decode("utf-8", "replace")
        want = next((ln.split()[0].lower() for ln in sums.splitlines()
                     if len(ln.split()) == 2 and ln.split()[1] == "yt-dlp"), "")
        if not re.fullmatch(r"[0-9a-f]{64}", want):
            return False, "Update failed: the release's checksum list has no entry for yt-dlp."
        data = get("yt-dlp")
        if hashlib.sha256(data).hexdigest() != want:
            return False, "Update failed: the download doesn't match the release's checksum – nothing was changed."
        tmp = folder / "yt-dlp.zip.tmp"
        tmp.write_bytes(data)
        new = _zip_version(str(tmp))
        if not new:
            tmp.unlink(missing_ok=True)
            return False, "Update failed: the download isn't a yt-dlp package."
        if new == ytdlp_version():
            tmp.unlink(missing_ok=True)
            return True, f"yt-dlp {new} is already the newest version."
        os.replace(tmp, folder / "yt-dlp.zip")
        (folder / "state.json").write_text(json.dumps({"version": new, "sha256": want, "exe": _exe_stamp()}))
        return True, f"yt-dlp {new} downloaded and checked – restart the app to use it."
    except OSError as e:
        return False, f"Update failed: {e}"


class _ZipFirst:
    """Loads yt_dlp (and its sub-modules) from the downloaded zip before the copy inside the .exe."""

    def __init__(self, archive: str):
        self.archive = archive

    def find_spec(self, fullname, path=None, target=None):
        if fullname != "yt_dlp" and not fullname.startswith("yt_dlp."):
            return None
        import zipimport
        parts = fullname.split(".")
        try:
            return zipimport.zipimporter(os.path.join(self.archive, *parts[:-1])).find_spec(fullname)
        except (zipimport.ZipImportError, OSError):
            return None


def use_updated_ytdlp() -> str:
    """Called at start-up (packaged app only): use the yt-dlp from "Update yt-dlp" if it was checked and is meant
    for this build of the app. Returns its version ("" = the built-in copy is used)."""
    import hashlib
    import json
    import sys
    if not getattr(sys, "frozen", False) and not os.environ.get("UDP_YTDLP_OVERRIDE_TEST"):
        return ""
    try:
        folder = ytdlp_override_dir()
        archive = folder / "yt-dlp.zip"
        if not archive.exists():
            return ""
        state = json.loads((folder / "state.json").read_text())
        if state.get("exe") != _exe_stamp():
            # the app was rebuilt (with a fresh yt-dlp inside): the old download is not needed any more
            archive.unlink(missing_ok=True)
            (folder / "state.json").unlink(missing_ok=True)
            return ""
        if hashlib.sha256(archive.read_bytes()).hexdigest() != state.get("sha256"):
            log.warning("the downloaded yt-dlp was changed on disk – using the built-in one")
            return ""
        if "yt_dlp" in sys.modules:
            return ""
        sys.meta_path.insert(0, _ZipFirst(str(archive)))
        return state.get("version", "")
    except (OSError, ValueError):
        return ""


def _cookie_file(cookies: str, url: str) -> str | None:
    """Turn a raw 'a=b; c=d' Cookie header into a Netscape cookie file for yt-dlp – for the website of `url` only
    (Phase 26: "www.irctc.co.in" -> ".irctc.co.in", never ".co.in", which would reach every other .co.in site)."""
    if not cookies:
        return None
    from ..utils import site_key
    host = urlparse(url).hostname or ""
    site = site_key(host)
    domain = "." + site if site and "." in site and not site.replace(".", "").isdigit() else host
    lines = ["# Netscape HTTP Cookie File"]
    for pair in cookies.split(";"):
        if "=" not in pair:
            continue
        name, value = pair.strip().split("=", 1)
        lines.append("\t".join([domain, "TRUE", "/", "FALSE", "0", name.strip(), value.strip()]))
    fd, path = tempfile.mkstemp(prefix="udp_cookies_", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def base_options(settings: Settings, item: DownloadItem | None = None) -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _YdlLogger(),
        "socket_timeout": settings.timeout,
        "retries": settings.max_retries,
        "fragment_retries": settings.max_retries,
        "concurrent_fragment_downloads": max(1, min(16, settings.connections)),
        "windowsfilenames": True,
        "noplaylist": True,
        "http_headers": {"User-Agent": settings.user_agent},
    }
    ff = ffmpeg_location_for_ytdlp()
    if ff:
        opts["ffmpeg_location"] = ff
    if settings.proxy:
        opts["proxy"] = settings.proxy
    if not settings.verify_ssl:
        opts["nocheckcertificate"] = True
    if settings.cookies_from_browser:
        opts["cookiesfrombrowser"] = (settings.cookies_from_browser,)
    if item:
        if item.request_user_agent:
            opts["http_headers"]["User-Agent"] = item.request_user_agent
        if item.referer:
            opts["http_headers"]["Referer"] = item.referer
    return opts


def format_options(preset: str) -> dict:
    label, audio, height = FORMAT_PRESETS.get(preset, FORMAT_PRESETS["best"])
    if audio:
        if preset == "audio_mp3":
            return {"format": "ba/b", "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "320"}]}
        if preset == "audio_m4a":
            return {"format": "ba[ext=m4a]/ba/b", "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "m4a", "preferredquality": "0"}]}
        return {"format": "ba/b"}
    sort = ["vcodec:h264", "acodec:aac", "ext:mp4:m4a"]
    if height:
        sort = [f"res:{height}"] + sort
    return {"format": "bv*+ba/b", "format_sort": sort, "merge_output_format": "mp4"}


def _dedicated_or_target(u: str, source: str) -> str | None:
    """A URL that yt-dlp has a dedicated extractor for (the real video page), or that carries one in a
    login/redirect parameter (facebook.com/login/?next=<video url>). None if `u` is not usable yet."""
    from urllib.parse import parse_qs
    if not u:
        return None
    u = _unwrap(u)
    if u != source and _dedicated(u):
        return u
    q = parse_qs(urlparse(u).query)
    for key in ("next", "u", "continue", "redirect_url"):
        for v in q.get(key, []):
            v = _unwrap(v)
            if v.startswith("http") and _dedicated(v):
                return v
    return None


# the real numeric id of a Facebook video / reel, wherever it appears (URL, login-redirect, page HTML, JSON)
_FB_REEL = re.compile(r"facebook\.com/reel/(\d+)", re.I)
_FB_VIDEOS = re.compile(r"facebook\.com/(?:[^/]+/)?videos/(\d+)", re.I)
_FB_WATCH = re.compile(r"facebook\.com/watch/?\?(?:[^#]*&)?v=(\d+)", re.I)
_FB_FBURL = re.compile(r"fb://(reel|video|story)/\??(?:id=)?(\d+)", re.I)
_FB_JSON = re.compile(r'"(?:video_id|videoId|reelId)"\s*:\s*"?(\d{6,})', re.I)
_META_URL = re.compile(
    r'(?:rel=["\']canonical["\'][^>]+href|'
    r'property=["\']og:url["\'][^>]+content|'
    r'property=["\']al:(?:android|ios):url["\'][^>]+content)=["\']([^"\']+)', re.I)


def _fb_build(vid: str, reel: bool) -> str:
    return f"https://www.facebook.com/reel/{vid}" if reel else f"https://www.facebook.com/watch/?v={vid}"


def _canonical(source: str, candidate: str | None = None, html: str | None = None) -> str | None:
    """Turn a share/short link into a URL yt-dlp can really download. `candidate` is a redirect target or the
    page URL; `html` is the page body (a logged-out share page still embeds the real id). Returns a facebook.com
    /reel/<id> or /watch/?v=<id> (or any other site's dedicated URL), or None."""
    reel_hint = bool(re.search(r"/share/r/|/reel/", source or "", re.I))
    for cand in filter(None, ([candidate] if candidate else []) + ([] if not html else _META_URL.findall(html))):
        cand = _unwrap(cand.replace("&amp;", "&"))
        hit = _dedicated_or_target(cand, source)
        if hit:
            return hit
        m = _FB_REEL.search(cand) or _FB_VIDEOS.search(cand) or _FB_WATCH.search(cand)
        if m:
            return _fb_build(m.group(1), reel_hint or "/reel/" in cand.lower())
    if html:
        m = _FB_FBURL.search(html)
        if m:
            return _fb_build(m.group(2), m.group(1).lower() == "reel" or reel_hint)
        m = _FB_JSON.search(html)
        if m:
            return _fb_build(m.group(1), reel_hint)
    return None


_BROWSER_COOKIES: dict = {}


def _fb_browser_cookies(browser: str):
    """Facebook / Instagram cookies from the chosen browser (yt-dlp's own extractor), cached ~60 s so pasting
    several links doesn't read the browser's cookie database every time. Best-effort: [] if it can't."""
    import time
    ent = _BROWSER_COOKIES.get(browser)
    if ent and time.time() - ent[0] < 60:
        return ent[1]
    out = []
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
        for c in extract_cookies_from_browser(browser):
            dom = (c.domain or "").lower()
            if "facebook" in dom or "instagram" in dom:
                out.append(c)
    except Exception as e:  # noqa: BLE001 - browser locked / not installed / unsupported: resolve without them
        log.info("browser cookies for resolving not available: %s", e)
    _BROWSER_COOKIES[browser] = (time.time(), out)
    return out


def _resolver_cookies(url: str, settings: Settings, item: DownloadItem | None):
    """Cookies for the redirect-following request: a login the extension passed for this site, and – for
    Facebook / Instagram share links – the chosen browser's cookies, so the site shows the real redirect
    instead of a login wall. None when there are none."""
    import httpx
    from ..utils import site_key
    jar = httpx.Cookies()
    if item is not None:
        for raw, owner in item.cookie_sets():
            if not same_site(owner, url):
                continue
            site = site_key(urlparse(owner).hostname or "")
            dom = ("." + site) if site and "." in site else (urlparse(owner).hostname or "")
            for pair in raw.split(";"):
                if "=" in pair:
                    k, v = pair.strip().split("=", 1)
                    try:
                        jar.set(k.strip(), v.strip(), domain=dom)
                    except Exception:  # noqa: BLE001
                        pass
    host = (urlparse(_unwrap(url)).hostname or "").lower()
    if settings.cookies_from_browser and any(s in host for s in ("facebook", "instagram", "fb.")):
        for c in _fb_browser_cookies(settings.cookies_from_browser):
            try:
                jar.jar.set_cookie(c)
            except Exception:  # noqa: BLE001
                pass
    return jar if len(jar.jar) else None


def follow_to_media(url: str, settings: Settings, item: DownloadItem | None = None, max_hops: int = 8) -> str | None:
    """Follow a share/short link (one hop at a time, browser-like, with the user's cookies when available) until a
    URL yt-dlp has a real extractor for – Facebook /reel/ or /watch/, Instagram /reel/ or /p/, etc. None if it
    can't be resolved (yt-dlp then gets the original link and may still follow it itself)."""
    import httpx
    from urllib.parse import urljoin
    headers = dict(BROWSER_HEADERS)
    headers["User-Agent"] = (item.request_user_agent if item and item.request_user_agent else settings.user_agent)
    kwargs = dict(headers=headers, follow_redirects=False, timeout=min(15, settings.timeout),
                  verify=settings.verify_ssl)
    if settings.proxy:
        kwargs["proxy"] = settings.proxy
    cookies = _resolver_cookies(url, settings, item)
    if cookies is not None:
        kwargs["cookies"] = cookies
    source = url
    current = _unwrap(url)
    try:
        with httpx.Client(**kwargs) as client:
            for _ in range(max_hops):
                hit = _canonical(source, current if current != source else None)
                if hit:
                    return hit
                r = client.get(current)
                loc = r.headers.get("Location")
                if r.is_redirect and loc:
                    nxt = urljoin(current, loc)
                    hit = _canonical(source, nxt)
                    if hit:
                        return hit
                    current = _unwrap(nxt)
                    continue
                hit = _canonical(source, None, r.text)
                if hit:
                    return hit
                return None
    except Exception as e:  # noqa: BLE001 - yt-dlp gets the original link instead
        log.info("could not resolve %s: %s", _redact(url), e)
    return None


def prepare_url(url: str, settings: Settings, item: DownloadItem | None = None) -> str:
    """A share / short link -> the real video URL yt-dlp can download; any URL that already has a dedicated
    extractor is left as it is; everything else is returned unchanged."""
    url = _unwrap(url)
    if _dedicated(url):
        return url
    if is_share_link(url):
        return follow_to_media(url, settings, item) or url
    return url

# ------------------------------------------------------------------- info
@dataclass
class MediaInfo:
    url: str
    title: str
    is_playlist: bool = False
    duration: float | None = None
    thumbnail: str | None = None
    uploader: str | None = None
    heights: list[int] = field(default_factory=list)
    entries: list[tuple[str, str]] = field(default_factory=list)   # (url, title)
    size: int | None = None               # Phase 102: about how big the best quality is (bytes), when known


def get_info(url: str, settings: Settings) -> MediaInfo:
    """Title, available qualities, playlist entries (flat, fast)."""
    import yt_dlp
    opts = base_options(settings)
    opts.update({"skip_download": True, "extract_flat": "in_playlist", "noplaylist": False})
    url = prepare_url(url, settings)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:  # noqa: BLE001
        raise DownloadError(_clean_error(e, url)) from e
    if info.get("_type") in ("playlist", "multi_video") or info.get("entries"):
        entries = []
        for e in info.get("entries") or []:
            if not e:
                continue
            u = e.get("webpage_url") or e.get("url")
            if u and not u.startswith("http") and e.get("ie_key") == "Youtube":
                u = f"https://www.youtube.com/watch?v={u}"
            if u:
                entries.append((u, e.get("title") or u))
        return MediaInfo(url, info.get("title") or "Playlist", True, entries=entries,
                         uploader=info.get("uploader"))
    heights = sorted({f.get("height") for f in info.get("formats") or [] if f.get("height")},
                     reverse=True)
    return MediaInfo(url, info.get("title") or url, False, info.get("duration"),
                     info.get("thumbnail"), info.get("uploader"), heights, size=estimated_size(info))


def estimated_size(info: dict) -> int | None:
    """Phase 102: about how big the download is at the best quality – the site's own number, else the biggest
    picture-and-sound (or picture plus the biggest sound alone). None when the site says nothing."""
    exact = info.get("filesize") or info.get("filesize_approx")
    if exact:
        return int(exact)
    fmts = info.get("formats") or []

    def size(f):
        return f.get("filesize") or f.get("filesize_approx") or 0
    video = [size(f) for f in fmts if (f.get("vcodec") or "none") != "none"]
    audio = [size(f) for f in fmts if (f.get("vcodec") or "none") == "none" and (f.get("acodec") or "none") != "none"]
    best_v = max(video, default=0)
    with_sound = max((size(f) for f in fmts if (f.get("vcodec") or "none") != "none"
                      and (f.get("acodec") or "none") != "none"), default=0)
    total = max(with_sound, best_v + (max(audio, default=0) if best_v and best_v != with_sound else 0))
    return int(total) or None


def _clean_error(e: BaseException, url: str = "") -> str:
    msg = str(e).replace("ERROR: ", "").strip()
    msg = re.sub(r";? ?please report this issue on\s+https://github\.com/yt-dlp\S*.*$", "", msg,
                 flags=re.S | re.I).strip()
    low = msg.lower()
    host = (urlparse(url).hostname or "").lower()
    is_fb = (any(s in host for s in ("facebook", "fb.watch", "instagram"))
             or "facebook" in low or "instagram" in low)
    needs_login = any(s in low for s in ("sign in", "log in", "login", "cookies", "private", "registered users",
                      "not available", "cannot parse", "unable to extract", "no video", "rate limit",
                      "restricted", "requested content is not available", "age"))
    # Facebook / Instagram almost always need the viewer's login now – say exactly what to do.
    if is_fb and (needs_login or "unsupported url" in low or "no suitable" in low):
        return ("Facebook / Instagram needs your login to fetch this video. Turn on "
                "Settings → Video sites → 'Use cookies from browser' and pick the browser you watch Facebook in, "
                "then try the link again — or open the video in that browser and use the extension's right-click "
                "→ Download (it passes your login). Public reels usually work once cookies are on.")[:500]
    if needs_login:
        msg += "  (Tip: Settings → Video sites → 'Use cookies from browser', then try again)"
    elif "unsupported url" in low:
        msg += "  (This page has no downloadable video yt-dlp can find. Try updating yt-dlp in Settings.)"
    return msg[:500]


class _Stop(Exception):
    pass


# ------------------------------------------------------------------ engine
class MediaDownloader:
    def __init__(self, item: DownloadItem, settings: Settings,
                 global_limiter: TokenBucket | None = None,
                 stop_event: threading.Event | None = None):
        self.item = item
        self.settings = settings
        self.global_limiter = global_limiter or TokenBucket(0)
        self.item_limiter = TokenBucket((item.speed_limit_kbps or 0) * 1024)
        self.stop_event = stop_event or threading.Event()
        self.lock = threading.Lock()
        self._files: dict[str, tuple[int, int]] = {}
        self._last: dict[str, int] = {}

    def snapshot_segments(self) -> list[dict]:
        return []

    def _hook(self, d: dict) -> None:
        if self.stop_event.is_set():
            raise _Stop()
        fn = d.get("tmpfilename") or d.get("filename") or "?"
        done = int(d.get("downloaded_bytes") or 0)
        total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
        delta = done - self._last.get(fn, 0)
        self._last[fn] = done
        if delta > 0:
            self.global_limiter.consume(delta, self.stop_event)
            self.item_limiter.consume(delta, self.stop_event)
        with self.lock:
            self._files[fn] = (done, total or done)
            self.item.downloaded = sum(v[0] for v in self._files.values())
            total_all = sum(v[1] for v in self._files.values())
            self.item.size = total_all or None

    def run(self) -> str:
        import yt_dlp
        item, s = self.item, self.settings
        preset = item.media_format or s.media_format or "best"
        if not item.save_dir:
            base = s.download_dir
            if s.use_categories:
                base = os.path.join(base, "Music" if is_audio_preset(preset) else "Video")
            item.save_dir = base
        os.makedirs(item.save_dir, exist_ok=True)

        opts = base_options(s, item)
        opts.update(format_options(preset))
        if s.media_subtitles and not is_audio_preset(preset):
            opts.update({"writesubtitles": True, "subtitleslangs": ["en.*", "en"]})
            opts.setdefault("postprocessors", []).append(
                {"key": "FFmpegEmbedSubtitle", "already_have_subtitle": False})
        if item.filename_locked and item.filename:
            stem = os.path.splitext(sanitize_filename(item.filename))[0]
            template = stem.replace("%", "%%") + ".%(ext)s"
        else:
            template = "%(title).150B.%(ext)s"
        opts["outtmpl"] = {"default": os.path.join(item.save_dir, template)}
        opts["paths"] = {"home": item.save_dir}
        opts["continuedl"] = True
        opts["progress_hooks"] = [self._hook]
        cookie_file = None
        if not s.cookies_from_browser:
            # only the logins that belong to this video's website (Phase 26)
            target = item.final_url or item.url
            sets = [(c, owner) for c, owner in item.cookie_sets() if same_site(owner, target)]
            if sets:
                cookie_file = _cookie_file("; ".join(c for c, _o in sets), sets[0][1])
                opts["cookiefile"] = cookie_file
        try:
            url = item.final_url or prepare_url(item.url, s, item)
            if url != item.url:
                item.final_url = url          # resolved share link (kept for resume)
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if info.get("_type") in ("playlist", "multi_video"):
                    raise DownloadError("This is a playlist – add it through the Link Grabber "
                                        "to choose the videos")
                title = info.get("title") or ""
                if info.get("extractor_key") in ("Generic", "HTML5MediaEmbed") and title.endswith(" (1)"):
                    info["title"] = title = title[:-4]   # yt-dlp numbers HTML5 videos on pages
                if getattr(s, "tidy_names", True) and not item.filename_locked:
                    from ..utils import tidy_title   # Phase 102: no "36K views · 12K reactions |", hashtag rows
                    info["title"] = title = tidy_title(title)
                item.media_title = title
                planned = ydl.prepare_filename(info)
                item.filename = os.path.basename(planned)
                item.part_path = planned              # used to clean leftovers on remove
                info = ydl.process_ie_result(info, download=True)
            if self.stop_event.is_set():
                raise DownloadStopped()
            path = self._final_path(info, planned)
            if not path or not os.path.exists(path):
                raise DownloadError("Download finished but the output file was not found")
            with self.lock:
                size = os.path.getsize(path)
                item.size = size
                item.downloaded = size
            item.part_path = ""
            return path
        except (DownloadStopped, DownloadError):
            raise
        except _Stop:
            raise DownloadStopped() from None
        except Exception as e:  # noqa: BLE001
            if self.stop_event.is_set():
                raise DownloadStopped() from None
            raise DownloadError(_clean_error(e, item.url)) from e
        finally:
            if cookie_file:
                try:
                    os.remove(cookie_file)
                except OSError:
                    pass

    @staticmethod
    def _final_path(info: dict, planned: str) -> str | None:
        for d in reversed(info.get("requested_downloads") or []):
            p = d.get("filepath") or d.get("_filename")
            if p and os.path.exists(p):
                return p
        p = info.get("filepath")
        if p and os.path.exists(p):
            return p
        # post-processor changed the extension (e.g. mp3)
        stem = os.path.splitext(planned)[0]
        folder = os.path.dirname(planned) or "."
        for name in os.listdir(folder):
            full = os.path.join(folder, name)
            if full.startswith(stem + ".") and not name.endswith((".part", ".ytdl", ".temp")):
                return full
        return None


def cleanup_leftovers(item: DownloadItem) -> None:
    """Delete yt-dlp partial files (*.part, *.ytdl, *.fNNN.* intermediates) of an
    unfinished media item. Never touches a finished file."""
    import re
    planned = item.part_path
    if not planned:
        return
    stem = os.path.splitext(os.path.basename(planned))[0]
    folder = os.path.dirname(planned)
    if not os.path.isdir(folder):
        return
    pat = re.compile(re.escape(stem) + r"(\.f[\w-]+)?\.[\w-]+(\.part(-Frag\d+)?|\.ytdl|\.temp)?$")
    for name in os.listdir(folder):
        m = pat.match(name)
        if not m:
            continue
        leftover = m.group(1) or m.group(2)
        if leftover:
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass
