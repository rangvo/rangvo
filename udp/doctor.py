"""Phase 126 – the failure doctor: every download error sorted into one type, one plain line, and the automatic fix
where one exists.

`diagnose(error, url, warnings)` reads yt-dlp's error text (and the warnings it printed on the way – e.g. "No supported
JavaScript runtime could be found") and returns a `Diagnosis`:

| kind          | automatic fix (Diagnosis.fix)                      | never                                   |
|---------------|----------------------------------------------------|-----------------------------------------|
| cookies       | "no_cookies" – try again without browser cookies   |                                         |
| login         | – (the extension passes the user's own login)      | no account is made, no check is solved  |
| site_changed  | a newer yt-dlp, once per 12 h (heal.py, Phase 134) |                                         |
| rate_limited  | – (wait; the site asked for it)                    | no rotation of addresses or identities  |
| network       | –                                                  |                                         |
| missing_tool  | "install_tool" – the tested FFmpeg / Deno build    |                                         |
| not_media     | the stream the browser saw (streams.py, Phase 134) |                                         |
| drm           | –                                                  | DRM, paywalls and CAPTCHAs are never bypassed |
| gone          | –                                                  |                                         |
| other         | – (yt-dlp's own words, cleaned)                    |                                         |

`install_tool(tool, settings)` installs a tested engine build (engines.py – SHA-256 checked) unless the engine rule
is "Only when I ask". The doctor itself never touches the network.
"""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from urllib.parse import urlparse

log = logging.getLogger(__name__)

KINDS = ("cookies", "login", "site_changed", "rate_limited", "network", "missing_tool", "not_media", "drm", "gone",
         "other")
MAX_LINE = 220


@dataclass(frozen=True)
class Diagnosis:
    kind: str
    line: str                 # one plain line for the Status column / the Link Grabber
    fix: str = ""             # "" | "no_cookies" | "install_tool"
    tool: str = ""            # missing_tool: "ffmpeg" | "deno"


def _rx(*parts: str) -> re.Pattern:
    return re.compile("|".join(parts), re.I)


COOKIES = _rx(r"cookies? database", r"could not copy chrome cookie", r"failed to decrypt", r"unsupported browser",
              r"\bdpapi\b", r"app.bound encryption", r"failed to load cookies", r"invalid netscape format", r"cookies? (?:file|jar) .*(?:invalid|"
              r"not|error)", r"keyring")
FFMPEG = _rx(r"ffmpeg (?:is )?not (?:installed|found)", r"ffprobe and ffmpeg not found",
             r"ffmpeg-location .* does not exist", r"ffprobe not found")
JS = _rx(r"no supported javascript runtime", r"javascript runtime", r"\bjs runtime", r"challenge solving failed",
         r"no usable challenge solver")
DRM = _rx(r"\bdrm\b", r"widevine", r"members[- ]only", r"channel's members", r"premium (?:members|only|content)",
          r"requires? (?:a )?(?:payment|purchase|subscription)", r"paid (?:content|video)", r"purchase (?:this|the)",
          r"paywall", r"\brent(?:al)? (?:this|the) ")
RATE = _rx(r"http error 429", r"too many requests", r"rate[- ]?limit", r"temporarily blocked", r"try again later")
LOGIN = _rx(r"sign in", r"\blog ?in\b", r"\blogin\b", r"private video", r"this video is private", r"registered users",
            r"age[- ]restricted", r"confirm your age", r"inappropriate", r"--cookies", r"authenticat",
            r"account required")
GONE = _rx(r"http error (?:404|410)", r"video unavailable", r"has been removed", r"no longer available",
           r"does not exist", r"account (?:has been )?terminated", r"been deleted", r"\bnot found\b")
SITE_CHANGED = _rx(r"cannot parse data", r"unable to extract", r"no video formats found", r"failed to parse json",
                   r"unable to parse", r"(?:nsig|signature) extraction failed", r"unexpected response")
NOT_MEDIA = _rx(r"unsupported url", r"no video could be found", r"no media found", r"is not a valid url",
                r"no suitable (?:info )?extractor", r"opens a web page, not a file")
NETWORK = _rx(r"unable to download (?:webpage|json|api|video data)", r"timed out", r"\btimeout\b", r"getaddrinfo",
              r"name resolution", r"network is unreachable", r"connection (?:reset|refused|aborted)",
              r"remote end closed", r"\bssl\b", r"certificate", r"proxy", r"urlopen error", r"read operation",
              r"temporary failure")


def _site(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    return host or "The site"


def _is_fb(url: str, low: str) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return any(s in host for s in ("facebook", "fb.watch", "instagram")) or "[facebook]" in low or \
        "[instagram]" in low


def _plain(text: str) -> str:
    """yt-dlp's own words without its noise: "ERROR:", "[site] id:", the "please report" tail, extra lines."""
    msg = re.sub(r";? ?please report this issue on\s+https://github\.com/yt-dlp\S*.*$", "", text, flags=re.S | re.I)
    msg = re.sub(r"\bERROR:\s*", "", msg)
    msg = re.sub(r"^\s*\[[\w:.-]+\]\s*[\w.-]*:\s*", "", msg)
    msg = " ".join(msg.split())
    return msg


def _short(line: str) -> str:
    line = " ".join(line.split())
    return line if len(line) <= MAX_LINE else line[:MAX_LINE - 1].rstrip() + "…"


FB_LINE = ("Facebook / Instagram didn't give this video (the page changed or it needs your login). Use the "
           "extension's Download in your browser, or Settings → Video sites → 'Use cookies from browser'.")


def diagnose(error, url: str = "", warnings=()) -> Diagnosis:
    """One type, one line and the fix for a download error (an exception or its text)."""
    text = str(error or "")
    low = text.lower()
    warn = " ".join(str(w) for w in (warnings or ())).lower()
    site = _site(url)
    fb = _is_fb(url, low)

    if COOKIES.search(low):
        return Diagnosis("cookies", _short("Your browser's cookies couldn't be read (a Chromium browser locks them "
                                           "while it's open) – trying without them; for a login use the "
                                           "extension's Download."), "no_cookies")
    if FFMPEG.search(low):
        return Diagnosis("missing_tool", _short("FFmpeg is missing (it joins video and sound) – install it in "
                                                "Settings → Features & engines."), "install_tool", "ffmpeg")
    if JS.search(low):
        return _deno()
    if DRM.search(low):
        return Diagnosis("drm", _short(f"{site} protects this video (DRM, paid or members-only) – Rangvo doesn't "
                                       "download protected content."))
    if RATE.search(low):
        return Diagnosis("rate_limited", _short(f"{site} is limiting downloads right now – try again in a few "
                                                "minutes."))
    if LOGIN.search(low) and not SITE_CHANGED.search(low):
        if fb:
            return Diagnosis("login", FB_LINE)
        return Diagnosis("login", _short(f"{site} needs your login for this – open it in your browser and use the "
                                         "extension's Download (it passes your login)."))
    if GONE.search(low):
        code = re.search(r"http error (\d{3})", low)
        why = f"HTTP {code.group(1)} – " if code else ""
        return Diagnosis("gone", _short(f"This is gone ({why}removed, private or a wrong address)."))
    if JS.search(warn) and "youtu" in (url or "").lower():
        return _deno()
    if SITE_CHANGED.search(low):
        if fb:
            return Diagnosis("site_changed", FB_LINE)
        return Diagnosis("site_changed", _short(f"{site} changed its page and yt-dlp can't read it yet – update "
                                                "yt-dlp in Settings → Features & engines, then try again."))
    if NOT_MEDIA.search(low):
        if fb:
            return Diagnosis("not_media", FB_LINE)
        return Diagnosis("not_media", _short("This link is a web page, not a file or video – use the Link Grabber "
                                             "for its files, or right-click → \"Save as article\"."))
    refused = re.search(r"http error (4\d\d)", low)
    if refused:                                            # (Phase 134: the site answered – it isn't the connection)
        return Diagnosis("other", _short(f"{site} refused this (HTTP {refused.group(1)}) – the link may have expired, or "
                                         "the site wants you signed in: open the page in your browser and use the "
                                         "extension's Download."))
    if NETWORK.search(low):
        return Diagnosis("network", _short(f"Couldn't reach {site} – check the connection (or the proxy) and try "
                                           "again."))
    return Diagnosis("other", _short(_plain(text) or "The download failed."))


def still_changed(url: str) -> Diagnosis:
    """Phase 134: the newest yt-dlp was tried and can't read the site either."""
    return Diagnosis("site_changed", _short(f"{_site(url)} changed its page and the newest yt-dlp can't read it yet – "
                                            "try again tomorrow, or play the video in your browser and use the "
                                            "extension's Download."))


def _deno() -> Diagnosis:
    return Diagnosis("missing_tool", _short("YouTube needs Deno, the JavaScript engine yt-dlp uses – install it in "
                                            "Settings → Features & engines."), "install_tool", "deno")


# ------------------------------------------------------------------ the automatic fix: a missing tool
_INSTALL = threading.Lock()


def install_tool(tool: str, settings) -> bool:
    """Install the tested build of a missing engine ("ffmpeg", "deno") – once, in the download's own thread. False
    when the engine rule is "Only when I ask" or the install didn't work (the doctor's line then says where)."""
    if getattr(settings, "engine_updates", "notify") == "manual":
        return False
    from . import engines
    with _INSTALL:
        try:
            msg = engines.install(tool)
            engines.refresh()
            log.info("doctor: %s", msg)
            return True
        except Exception as e:  # noqa: BLE001 - offline, not for this system …: the line says what to do
            log.info("doctor: couldn't install %s: %s", tool, e)
            return False
