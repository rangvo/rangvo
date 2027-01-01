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
    """Send yt-dlp output to our log file instead of the console. Phase 126: keeps the warnings – the failure doctor
    reads them (e.g. "No supported JavaScript runtime could be found")."""

    def __init__(self):
        self.warnings: list[str] = []

    def debug(self, msg):
        if not msg.startswith("[debug]"):
            log.debug(msg)

    def info(self, msg):
        log.debug(msg)

    def warning(self, msg):
        log.info("yt-dlp: %s", msg)
        if len(self.warnings) < 50:
            self.warnings.append(str(msg))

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
    import sys
    if getattr(sys, "frozen", False):
        return _update_frozen_ytdlp()
    from .. import system                             # (Phase 95: no pip warning shown as the result)
    ok, msg = system.pip_upgrade("yt-dlp")
    if ok:                                            # (Phase 126: YouTube's solver scripts match yt-dlp's version)
        ok_ejs, msg_ejs = system.pip_upgrade("yt-dlp-ejs")
        if not ok_ejs:
            log.info("yt-dlp-ejs: %s", msg_ejs)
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
        top = fullname.split(".", 1)[0]
        if top not in ("yt_dlp", "yt_dlp_ejs"):        # (Phase 126: the official zip carries yt-dlp-ejs too)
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
        sub = "TRUE" if domain.startswith(".") else "FALSE"   # (Phase 126: 127.0.0.1 / LAN hosts – yt-dlp refused
        lines.append("\t".join([domain, sub, "/", "FALSE", "0", name.strip(), value.strip()]))   # "TRUE" there)
    fd, path = tempfile.mkstemp(prefix="udp_cookies_", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


# ------------------------------------------------------------------ Phase 126: the cookie ladder
_BROWSER_DB: dict = {}           # browser -> (time, jar or None, error) – read at most once a minute
BROWSER_DB_SECONDS = 60


@dataclass
class CookieChoice:
    file: str | None = None      # a Netscape cookie file for yt-dlp (this site's cookies only), or None
    source: str = "none"         # "extension" | "browser" | "none"
    note: str = ""               # why there are none (shown in the Status column)

    def close(self) -> None:
        if self.file:
            try:
                os.remove(self.file)
            except OSError:
                pass


class _QuietCookieLog:
    def debug(self, msg):
        log.debug("cookies: %s", msg)

    info = debug

    def warning(self, msg, only_once=False):
        log.info("cookies: %s", msg)

    def error(self, msg):
        log.info("cookies: %s", msg)


def _browser_db(browser: str):
    """(jar, "") or (None, error) – the browser's cookie database through yt-dlp's own reader, cached a minute so a
    batch of links reads it once. A locked database (Brave / Chrome / Edge open) is an answer, not a crash."""
    import time
    ent = _BROWSER_DB.get(browser)
    if ent and time.time() - ent[0] < BROWSER_DB_SECONDS:
        return ent[1], ent[2]
    jar, err = None, ""
    try:
        from yt_dlp import cookies as ycookies
        jar = ycookies.extract_cookies_from_browser(browser, logger=_QuietCookieLog())
    except Exception as e:  # noqa: BLE001 - locked, can't decrypt, not installed: the next rung
        err = str(e) or e.__class__.__name__
        log.info("cookies from %s not available: %s", browser, err)
    _BROWSER_DB[browser] = (time.time(), jar, err)
    return jar, err


def _site_cookie_file(jar, url: str) -> str | None:
    """Only the cookies of `url`'s website (Phase 26 rule) – written to a temporary cookie file."""
    from yt_dlp.cookies import YoutubeDLCookieJar
    out = YoutubeDLCookieJar()
    for c in jar:
        dom = (c.domain or "").lstrip(".")
        if dom and same_site("https://" + dom, url):
            out.set_cookie(c)
    if not len(out):
        return None
    fd, path = tempfile.mkstemp(prefix="udp_cookies_", suffix=".txt")
    os.close(fd)
    out.save(path)
    return path


def cookie_ladder(settings: Settings, url: str, item: DownloadItem | None = None,
                  use_browser: bool = True) -> CookieChoice:
    """Phase 126 – the cookies for one download, best first, never a reason to fail:
    1. the extension's – passed with the link, or asked through the native port (manager._browser_login);
    2. the browser's database (Settings → Video sites → cookies from browser), this site's cookies only;
    3. none (the note says why when the database couldn't be read)."""
    if item is not None:
        sets = [(c, owner) for c, owner in item.cookie_sets() if same_site(owner, url)]
        if sets:
            return CookieChoice(_cookie_file("; ".join(c for c, _o in sets), sets[0][1]), "extension")
    browser = (settings.cookies_from_browser or "").strip()
    if item is not None and item.source == "remote":
        browser = ""                    # (a link typed on the phone never borrows this PC's logins – Phase 26)
    if browser and use_browser:
        jar, err = _browser_db(browser)
        if jar is not None:
            f = _site_cookie_file(jar, url)
            return CookieChoice(f, "browser") if f else CookieChoice()
        why = "it's open" if "could not copy" in err.lower() or "permission" in err.lower() else "it refused"
        return CookieChoice(note=f"{browser.capitalize()}'s cookies couldn't be read ({why}) – trying without them")
    return CookieChoice()


# ------------------------------------------------------------------ Phase 126: Deno for YouTube
_YOUTUBE = ("youtube.com", "youtu.be", "youtube-nocookie.com")


def needs_js(url: str) -> bool:
    """YouTube: yt-dlp ≥ 2025.11.12 solves the player's challenges with a JavaScript runtime (Deno)."""
    host = (urlparse(url or "").hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in _YOUTUBE)


def deno_path() -> str:
    """Deno: the tested build in the engine store (engines.py), else one installed on the PC; "" if none."""
    try:
        from ..engines import ENGINES, engine_file
        p = engine_file("deno", ENGINES["deno"].main_file)
        if p is not None:
            return str(p)
    except Exception:  # noqa: BLE001 - a damaged store: look on the PC
        log.debug("engine store not readable", exc_info=True)
    import shutil
    return shutil.which("deno") or ""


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
    # (Phase 126: no "cookiesfrombrowser" here any more – a locked database failed the whole download; the cookie
    #  ladder reads it first and passes a cookie file, or nothing)
    deno = deno_path()
    if deno:
        opts["js_runtimes"] = {"deno": {"path": deno}}
    opts["remote_components"] = ["ejs:github"]   # yt-dlp's official, hash-checked solver script, only if yt-dlp-ejs
    #                                              doesn't match this yt-dlp
    if item:
        if item.request_user_agent:
            opts["http_headers"]["User-Agent"] = item.request_user_agent
        if item.referer:
            opts["http_headers"]["Referer"] = item.referer
        opts["http_headers"].update(item.stream_headers or {})   # (Phase 134: what the browser's player sent)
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
    entry_facts: list[dict] = field(default_factory=list)          # Phase 142: {"duration", "thumb"}, one per entry


def _repaired_info(url: str, settings: Settings, cookiefile: str | None) -> MediaInfo | None:
    """Phase 134: the same through the repaired yt-dlp (udp/heal.py); None when it couldn't either."""
    from .. import heal
    try:
        d = heal.info(url, settings, cookiefile)
        return MediaInfo(**{**d, "entries": [tuple(e) for e in d.get("entries") or []]})
    except (heal.RepairedError, OSError, KeyError, TypeError) as e:
        log.info("the repaired yt-dlp gave no information: %s", e)
        return None


def get_info(url: str, settings: Settings, cookiefile: str | None = None) -> MediaInfo:
    """Title, available qualities, playlist entries (flat, fast). `cookiefile`: a ready one (the repaired yt-dlp's
    process gets it from Rangvo)."""
    import yt_dlp

    from .. import heal
    opts = base_options(settings)
    opts.update({"skip_download": True, "extract_flat": "in_playlist", "noplaylist": False})
    url = prepare_url(url, settings)
    choice = CookieChoice() if cookiefile else cookie_ladder(settings, url)     # (Phase 126: never fails on cookies)
    if cookiefile or choice.file:
        opts["cookiefile"] = cookiefile or choice.file
    try:
        if heal.knows(url):                               # (Phase 134: this site is read by the repaired yt-dlp)
            got = _repaired_info(url, settings, choice.file)
            if got is not None:
                return got
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:  # noqa: BLE001
        from .. import doctor
        if heal._IN_CHILD:
            raise                                         # (Rangvo's own process reads the words)
        d = doctor.diagnose(e, url, opts["logger"].warnings)
        if d.kind == "site_changed" and heal.may_help(url, settings) and heal.get(settings):
            got = _repaired_info(url, settings, choice.file)
            if got is not None:
                heal.keep(url)
                return got
            heal.no_help(url)
        err = DownloadError(d.line)
        err.kind = d.kind
        raise err from e
    finally:
        choice.close()
    if info.get("_type") in ("playlist", "multi_video") or info.get("entries"):
        entries, facts = [], []
        for e in info.get("entries") or []:
            if not e:
                continue
            u = e.get("webpage_url") or e.get("url")
            if u and not u.startswith("http") and e.get("ie_key") == "Youtube":
                u = f"https://www.youtube.com/watch?v={u}"
            if u:
                entries.append((u, e.get("title") or u))
                facts.append({"duration": float(e.get("duration") or 0), "thumb": thumb_of(e)})
        return MediaInfo(url, info.get("title") or "Playlist", True, entries=entries,
                         uploader=info.get("uploader"), entry_facts=facts)
    heights = sorted({f.get("height") for f in info.get("formats") or [] if f.get("height")},
                     reverse=True)
    return MediaInfo(url, info.get("title") or url, False, info.get("duration"),
                     info.get("thumbnail"), info.get("uploader"), heights, size=estimated_size(info))


def thumb_of(info: dict) -> str:
    """Phase 142: the address of a video's small picture – one about 480 px wide when the site lists several."""
    many = [t for t in info.get("thumbnails") or [] if t.get("url")]
    sized = sorted((t for t in many if (t.get("width") or 0) >= 320), key=lambda t: t["width"])
    return str((sized[0]["url"] if sized else info.get("thumbnail") or (many[-1]["url"] if many else "")) or "")


def note_facts(item, info: dict) -> None:
    """Phase 142: length, picture size and small picture, for the Downloads list."""
    got = info.get("requested_formats") or [info]
    item.duration = float(info.get("duration") or 0) or item.duration
    item.width = max((int(f.get("width") or 0) for f in got), default=0) or item.width
    item.height = max((int(f.get("height") or 0) for f in got), default=0) or item.height
    item.thumb_url = thumb_of(info) or item.thumb_url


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


def _clean_error(e: BaseException, url: str = "", warnings=()) -> str:
    """One plain line for a yt-dlp error – Phase 126: the failure doctor (udp/doctor.py) decides the type and words."""
    from .. import doctor
    return doctor.diagnose(e, url, warnings).line


class _Stop(Exception):
    pass


class AlreadyHere(Exception):
    """Phase 134: this video is in the list already, by another link; `item` is that download."""

    def __init__(self, item: DownloadItem):
        super().__init__(item.filename)
        self.item = item


# ------------------------------------------------------------------ Phase 134: no video is lost over its name
_NAMES: dict[str, str] = {}           # folder/name without its ending (lower case) -> the download that uses it now
_NAMES_LOCK = threading.Lock()


def _take_name(folder: str, stem: str, item_id: str) -> str:
    """A file name nobody uses – no file, no unfinished part, no other running download: "name", "name (1)" … yt-dlp
    takes a file of that name for the finished video: a second video titled "Facebook" was never downloaded."""
    with _NAMES_LOCK:
        try:
            there = [n.lower() for n in os.listdir(folder)]
        except OSError:
            there = []
        n, name = 0, stem
        while True:
            key = os.path.normcase(os.path.join(folder, name)).lower()
            low = name.lower() + "."
            if _NAMES.get(key, item_id) == item_id and not any(f.startswith(low) for f in there):
                _NAMES[key] = item_id
                return name
            n += 1
            name = f"{stem} ({n})"


def _free_names(item_id: str) -> None:
    with _NAMES_LOCK:
        for k in [k for k, v in _NAMES.items() if v == item_id]:
            del _NAMES[k]


@functools.lru_cache(maxsize=4096)
def video_key(url: str) -> str:
    """"website:video id" – the same for every link to one video (reel / watch / short link); "" when unknown."""
    from urllib.parse import parse_qs
    from ..utils import site_key
    url = _unwrap(url or "")
    if not url.lower().startswith(("http://", "https://")) or is_share_link(url) and not _dedicated(url):
        return ""
    p = urlparse(url)
    site = site_key(p.hostname or "")
    site = {"youtu.be": "youtube.com", "youtube-nocookie.com": "youtube.com"}.get(site, site)
    if site == "youtube.com" and p.path.rstrip("/") == "/watch":        # (a video opened from a list is that video)
        vid = parse_qs(p.query).get("v", [""])[0]
        return f"{site}:{vid}" if vid else ""
    for ie in _extractors():
        try:
            if ie.suitable(url):
                vid = ie.get_temp_id(url)
                return f"{site}:{vid}" if vid else ""
        except Exception:  # noqa: BLE001 - a site without an id in its links
            return ""
    return ""


_NO_NAME = {"facebook", "instagram", "tiktok", "x", "twitter", "video", "reel", "reels", "watch", "youtube", "untitled",
            "facebook watch", "instagram video"}


def good_title(info: dict) -> str:
    """The video's title – or, when a site gives only its own name ("Facebook"), its text, its page or its number."""
    from ..utils import tidy_title
    title = " ".join(str(info.get("title") or "").split())
    if title.lower() not in _NO_NAME:
        return title
    for line in str(info.get("description") or "").splitlines():
        line = tidy_title(re.sub(r"(?<!\w)#[^\s#]+", " ", line)).strip(" .·|")
        if len(line) >= 3:
            return line[:100].rstrip()
    vid, who = str(info.get("id") or ""), " ".join(str(info.get("uploader") or info.get("channel") or "").split())
    if who and who.lower() not in _NO_NAME:
        return f"{who} – {vid}" if vid else who
    return f"{title or 'Video'} video {vid}".strip() if vid else title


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
        self.same_video = None              # Phase 134: link -> the download that has this video already (manager)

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
        item, s = self.item, self.settings
        preset = item.media_format or s.media_format or "best"
        if not item.save_dir:
            base = s.download_dir
            if s.use_categories:
                base = os.path.join(base, "Music" if is_audio_preset(preset) else "Video")
            item.save_dir = base
        os.makedirs(item.save_dir, exist_ok=True)

        url = item.final_url or prepare_url(item.url, s, item)
        if url != item.url:
            item.final_url = url          # resolved share link (kept for resume)
        other = self.same_video(url) if self.same_video is not None else None
        if other is not None:
            raise AlreadyHere(other)
        no_js = needs_js(url) and not deno_path()
        if no_js:
            from .. import doctor             # (Phase 126: YouTube needs Deno – the tested build, once)
            if doctor.install_tool("deno", s):
                no_js = not deno_path()
        from .. import heal
        fixed: set[str] = set()
        failed_build = None                   # (a repaired yt-dlp that already failed for this download)
        use_browser = use_cookies = True
        while True:                           # (Phase 126: one retry per automatic fix of the failure doctor)
            opts = self._options(preset)
            logger = opts["logger"]
            if no_js:
                logger.warnings.append("No supported JavaScript runtime could be found (Deno isn't installed)")
            choice = cookie_ladder(s, url, item, use_browser) if use_cookies else CookieChoice()
            if choice.file:
                opts["cookiefile"] = choice.file
            if choice.note:
                item.note = choice.note
            try:
                if "known" not in fixed and heal.knows(url):   # (Phase 134: this site uses the repaired yt-dlp)
                    fixed.add("known")
                    failed_build = heal.state().get("version")
                    try:
                        return self._repaired(preset, url, choice.file)
                    except heal.RepairedError as e:
                        log.info("the repaired yt-dlp failed, trying the app's own: %s", e)
                return self._attempt(opts, url)
            except (DownloadStopped, DownloadError):
                raise
            except _Stop:
                raise DownloadStopped() from None
            except Exception as e:  # noqa: BLE001
                if self.stop_event.is_set():
                    raise DownloadStopped() from None
                from .. import doctor
                d = doctor.diagnose(e, item.url, logger.warnings)
                log.info("download failed (%s): %s", d.kind, _redact(item.url))
                if d.fix == "no_cookies" and "cookies" not in fixed and choice.source != "none":
                    fixed.add("cookies")                 # (never a failed download over cookies alone)
                    use_browser = False
                    use_cookies = choice.source == "browser"   # (a broken login file: none at all)
                    item.note = "The cookies didn't work – trying without them"
                    continue
                if d.fix == "install_tool" and d.tool not in fixed:
                    fixed.add(d.tool)
                    if doctor.install_tool(d.tool, s):
                        item.note = f"{'FFmpeg' if d.tool == 'ffmpeg' else 'Deno'} installed – trying again"
                        if d.tool == "deno":
                            no_js = not deno_path()
                        continue
                if "416" in str(e) and "part" not in fixed and item.part_path:
                    fixed.add("part")                    # (paused in its last moment: fetched once more, whole)
                    cleanup_leftovers(item)
                    continue
                if d.kind == "site_changed" and "repair" not in fixed and heal.may_help(url, s):
                    fixed.add("repair")
                    item.note = "The website changed – looking for a repaired yt-dlp…"
                    if heal.get(s):
                        try:
                            if heal.state().get("version") == failed_build:    # (no newer one than the one that failed)
                                raise heal.RepairedError(str(e), logger.warnings)
                            path = self._repaired(preset, url, choice.file)
                            heal.keep(url)
                            item.note = "Read with a repaired yt-dlp"
                            return path
                        except heal.RepairedError as e2:
                            d = doctor.diagnose(e2, item.url, e2.warnings)
                            if d.kind == "site_changed":
                                heal.no_help(url)
                                d = doctor.still_changed(item.url)
                    item.note = ""
                err = DownloadError(d.line)
                err.kind = d.kind
                raise err from e
            finally:
                choice.close()

    def _repaired(self, preset: str, url: str, cookiefile: str | None) -> str:
        """Phase 134: this download in the repaired yt-dlp's own process (udp/heal.py), its progress shown here."""
        from .. import heal
        item = self.item

        def progress(p: dict) -> None:
            with self.lock:
                item.downloaded, item.size = int(p.get("downloaded") or 0), p.get("size") or None
            item.media_title = p.get("title") or item.media_title
            for k in ("duration", "width", "height", "thumb_url"):     # (Phase 142)
                setattr(item, k, p.get(k) or getattr(item, k))
            item.filename = p.get("filename") or item.filename
            item.part_path = p.get("part_path") or item.part_path
        limits = [x for x in (item.speed_limit_kbps, int(self.global_limiter.rate / 1024)) if x]
        path = heal.download(item, self.settings, preset, url, cookiefile, self.stop_event, progress,
                             min(limits, default=0))
        if self.stop_event.is_set() or not path:
            raise DownloadStopped()
        with self.lock:
            item.size = item.downloaded = os.path.getsize(path)
        item.part_path = ""
        return path

    def _options(self, preset: str) -> dict:
        item, s = self.item, self.settings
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
        return opts

    def _attempt(self, opts: dict, url: str) -> str:
        try:
            return self._fetch(opts, url)
        finally:
            _free_names(self.item.id)

    def _own_name(self, opts: dict, planned: str) -> str:
        """Phase 134: the file this download may write – its own unfinished one, else a name nobody uses."""
        from ..utils import PART_EXT
        item = self.item
        folder, stem = os.path.dirname(planned), os.path.splitext(os.path.basename(planned))[0]
        own = item.part_path if item.part_path and not item.part_path.endswith(PART_EXT) else ""
        if own and os.path.normcase(os.path.dirname(own)) == os.path.normcase(folder) and not os.path.exists(own):
            name = os.path.splitext(os.path.basename(own))[0]
            with _NAMES_LOCK:
                key = os.path.normcase(os.path.join(folder, name)).lower()
                mine = _NAMES.setdefault(key, item.id) == item.id
            if not mine:
                name = _take_name(folder, stem, item.id)
        else:
            name = _take_name(folder, stem, item.id)
        opts["outtmpl"]["default"] = os.path.join(folder, name).replace("%", "%%") + ".%(ext)s"
        return os.path.join(folder, name) + os.path.splitext(planned)[1]

    def _fetch(self, opts: dict, url: str) -> str:
        import yt_dlp
        item, s = self.item, self.settings
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("_type") in ("playlist", "multi_video"):
                raise DownloadError("This is a playlist – add it through the Link Grabber "
                                    "to choose the videos")
            title = info.get("title") or ""
            if info.get("extractor_key") in ("Generic", "HTML5MediaEmbed") and title.endswith(" (1)"):
                info["title"] = title = title[:-4]   # yt-dlp numbers HTML5 videos on pages
            if not item.filename_locked:             # (Phase 134: never just "Facebook")
                info["title"] = title = good_title(info)
            if getattr(s, "tidy_names", True) and not item.filename_locked:
                from ..utils import tidy_title   # Phase 102: no "36K views · 12K reactions |", hashtag rows
                info["title"] = title = tidy_title(title)
            item.media_title = title
            note_facts(item, info)
            planned = self._own_name(opts, ydl.prepare_filename(info))   # (yt-dlp works on this very `opts`)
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
