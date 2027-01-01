"""Phase 83 – clear errors: the most common things that go wrong, said in plain words, with a button that helps.

`explain(err)` takes an exception or the error text the app already has (a download's `error`, a conversion's
`error`, a PDF tool's message – they all travel as text) and returns a `Help`:

    title    2–5 words for a status column ("Disk full")
    text     what happened and what to do next, in plain words
    actions  the buttons that help, (action id, label) – the first one is the main one
    raw      the original message (shown under "Details", kept in the log)

or None when it isn't one of the known cases – then the original message is shown as before.

Action ids (the window decides which it can offer where – see gui/fixes.py):
    retry · refresh_link · choose_folder · redownload · open_page · update_ytdlp · report
    settings:<section>   opens Settings at that section
    open:<uri>           a Windows settings page or a web page (ms-settings:…, windowsdefender:…, https://…)

Nothing here is sent anywhere; it only reads the message text. The list is in the order it is checked: the specific
cases first (a disk-full error can also mention the connection), the broad ones last."""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Help:
    key: str
    title: str
    text: str
    actions: tuple = field(default_factory=tuple)      # ((id, label), …)
    raw: str = ""

    @property
    def line(self) -> str:
        """One line for a result bar or a status bar."""
        return f"{self.title} – {self.text}"


@dataclass(frozen=True)
class _Rule:
    key: str
    pattern: re.Pattern
    title: str
    text: str
    actions: tuple = ()
    when: object = None            # extra check: (low text, context) -> bool


def _r(*parts: str) -> re.Pattern:
    return re.compile("|".join(parts), re.I | re.S)


def _media(_low: str, ctx: dict) -> bool:
    return ctx.get("kind") == "media"


def _not_ftp(low: str, _ctx: dict) -> bool:
    return "ftp" not in low


RETRY = ("retry", "Try again")
FOLDER = ("choose_folder", "Choose another folder…")

RULES: tuple[_Rule, ...] = (
    _Rule("ssl", _r(r"certificate[ _]verify[ _]failed", r"\bssl\b.*certificate", r"certificate has expired",
                    r"self[- ]signed certificate", r"unable to get local issuer certificate", r"sslerror",
                    r"\[ssl"),
          "Secure connection failed",
          "The website's secure connection couldn't be checked. Most often the PC's date and time are wrong, or an "
          "antivirus or a company network is inspecting web traffic. Check the date and time, then try again.",
          (("open:ms-settings:dateandtime", "Date & time settings"), RETRY)),
    _Rule("proxy", _r(r"unable to connect to proxy", r"proxyerror", r"tunnel connection failed",
                      r"proxy authentication required", r"\b407\b.*proxy", r"cannot connect to proxy"),
          "Proxy or VPN blocked it",
          "The connection goes through a proxy (a company or school network, or a VPN app) and it didn't let this "
          "through. Try again without the VPN, on another network, or check the proxy in Windows' network "
          "settings.",
          (RETRY, ("open:ms-settings:network-proxy", "Proxy settings"))),
    _Rule("download_failed", _r(r"couldn't download", r"could not download", r"can't download the"),
          "Download failed",
          "Something Rangvo fetches for this (the speech model, an engine) couldn't be downloaded – the site "
          "refused it or the connection dropped. Check the connection and try again; it continues where it "
          "stopped.",
          (RETRY,)),
    _Rule("antivirus", _r(r"winerror 225", r"contains a virus", r"potentially unwanted software",
                          r"defender found a threat", r"found a threat", r"quarantin", r"blocked by (?:your |the )?"
                          r"antivirus"),
          "Blocked by antivirus",
          "Windows Security (or another antivirus) stopped this file and may have put it in quarantine. If you trust "
          "where it came from, look at Protection history in Windows Security; if not, leave it deleted – Rangvo "
          "never switches the antivirus off.",
          (("open:windowsdefender://threat/", "Protection history"),)),
    _Rule("disk_full", _r(r"errno 28\b", r"no space left", r"not enough (?:disk )?space", r"disk (?:is )?full",
                          r"winerror 112\b", r"there is not enough space", r"enospc"),
          "Disk full",
          "The drive is full, so the file couldn't be written. Free some space (empty the Recycle Bin, remove old "
          "downloads or videos), or carry on in a folder on another drive.",
          (FOLDER, ("open:ms-settings:storagesense", "Free up space"))),
    _Rule("file_in_use", _r(r"winerror 32\b", r"being used by another process", r"open in another program",
                            r"the process cannot access the file", r"sharing violation", r"errno 16\b",
                            r"resource busy"),
          "Open in another program",
          "Another program has this file open – a video player, Word, Acrobat, or a sync app like OneDrive – so "
          "Windows won't let it be changed. Close it there, then try again.",
          (RETRY,)),
    _Rule("no_permission", _r(r"errno 13\b", r"permission denied", r"access is denied", r"winerror 5\b",
                              r"operation not permitted", r"read-only file system", r"errno 30\b",
                              r"can't write", r"cannot write"),
          "Can't save here",
          "Windows didn't let Rangvo save in this folder: it is protected (like Program Files), read-only, or "
          "Windows Security's “Controlled folder access” is guarding it. Choose another folder such as Downloads – "
          "or allow Rangvo in Windows Security → Ransomware protection.",
          (FOLDER, ("open:windowsdefender://ransomwareprotection/", "Windows Security"))),
    _Rule("path_too_long", _r(r"winerror 206\b", r"filename or extension is too long", r"file ?name too long",
                              r"errno 36\b", r"enametoolong", r"path (?:is )?too long", r"winerror 3\b",
                              r"cannot find the path specified"),
          "Path too long",
          "Windows couldn't use this file path: it is too long (over 260 characters), or a folder in it no longer "
          "exists (a USB drive removed, a folder renamed). Choose a folder close to the top of a drive, like "
          "D:\\Downloads.",
          (FOLDER,)),
    _Rule("out_of_memory", _r(r"memoryerror", r"out of memory", r"(?:cannot|unable to) allocate", r"bad_alloc",
                              r"bad allocation", r"not enough memory", r"insufficient memory", r"errno 12\b",
                              r"^memory ?error$"),
          "Not enough memory",
          "The PC ran out of memory for this job. Close other big programs (a browser with many tabs, games), then "
          "try again. For scans and OCR, a lower resolution (300 dpi) or fewer pages at a time also helps.",
          (RETRY,)),
    _Rule("ffmpeg_missing", _r(r"ffmpeg not found", r"ffprobe not found", r"ffmpeg (?:is )?not installed",
                               r"ffmpeg (?:and ffprobe )?(?:are|is) missing", r"needs ffmpeg"),
          "FFmpeg is missing",
          "Converting, joining video and sound, and the editor's export need FFmpeg – a free video tool Rangvo "
          "adds for you (about 100 MB, once): Settings → Features & engines.",
          (("settings:Features & engines", "Get FFmpeg…"),)),
    _Rule("office_missing", _r(r"need microsoft office or the free libreoffice", r"libreoffice (?:is )?not found",
                               r"needs? (?:microsoft )?office or libreoffice"),
          "LibreOffice needed",
          "Turning Word, Excel and PowerPoint files into PDFs needs Microsoft Office or the free LibreOffice. "
          "Install LibreOffice (free, from libreoffice.org), then try again – Rangvo finds it by itself.",
          (("open:https://www.libreoffice.org/download/download-libreoffice/", "Get LibreOffice (free)"),)),
    _Rule("drm", _r(r"\bdrm\b", r"widevine", r"playready", r"digital rights management"),
          "Copy-protected (DRM)",
          "This video is copy-protected (DRM): streaming services such as Netflix or Prime Video lock their videos "
          "so that only their own players can show them. Rangvo doesn't break copy protection, so it can't be "
          "downloaded – use the service's own app (many have an offline download)."),
    _Rule("geo_blocked", _r(r"(?:not|n't)\b.{0,40}available in your (?:country|region|location)", r"geo[- ]?restrict",
                            r"blocked in your (?:country|region)", r"not available from your location"),
          "Blocked in your country",
          "The website offers this only in some countries and decides by your internet address. Rangvo can't "
          "change that – it doesn't route downloads through other countries.",
          (("open_page", "Open the page"),)),
    _Rule("rate_limited", _r(r"\bhttp(?: error)? ?429\b", r"too many requests", r"rate[- ]?limit"),
          "Too many requests",
          "The website is slowing you down because of too many downloads or requests in a short time. Wait 10–15 "
          "minutes and try again; fewer downloads at once (Settings → Connection) also helps.",
          (RETRY,),
          when=lambda low, _ctx: "free limit" not in low),             # (the AI reader says its own words)
    _Rule("site_changed", _r(r"unsupported url", r"unable to extract", r"\bnsig\b", r"signature extraction failed",
                             r"no video formats found", r"requested format is not available",
                             r"please update yt-dlp", r"update (?:to )?the latest version", r"yt-dlp is out of date",
                             r"\bhttp error 403\b"),
          "Website changed",
          "Video sites change how their pages work every few weeks, and the part of Rangvo that reads them (yt-dlp) "
          "needs an update to keep up. Update it (a few seconds), restart Rangvo and try again. If it still fails, "
          "the page may have no video Rangvo can find.",
          (("update_ytdlp", "Update yt-dlp"),),
          when=lambda low, ctx: ctx.get("kind") == "media" or "403" not in low),
    _Rule("login_needed", _r(r"\bhttp(?: error)? ?401\b", r"login required", r"sign in to", r"log ?in to",
                             r"private video", r"video is private", r"members[- ]only", r"registered users",
                             r"--cookies", r"cookies from browser", r"age[- ]restricted", r"confirm your age",
                             r"requires authentication", r"needs your login", r"join this channel"),
          "Login needed",
          "This needs you to be signed in on the website (a private, members-only or age-checked video). Let "
          "Rangvo use the login of your browser: Settings → Video sites → Use cookies from browser – pick the "
          "browser you're signed in with, then try again.",
          (("settings:Video sites", "Use my browser's login…"), RETRY),
          when=lambda low, ctx: _not_ftp(low, ctx) and "refused the" not in low),
    _Rule("link_expired", _r(r"\bhttp(?: error)? ?40[3]\b", r"\bhttp(?: error)? ?410\b", r"link expired",
                             r"\bforbidden\b", r"signature (?:has )?expired", r"request has expired",
                             r"accessdenied", r"access denied"),
          "Link expired",
          "The website refused this link – links from video and file sites often work only for a few hours. Copy "
          "the link again from the page (or click the download there again) and use Refresh link; the download "
          "continues where it stopped.",
          (("refresh_link", "Refresh link…"), ("open_page", "Open the page"))),
    _Rule("not_found", _r(r"\bhttp(?: error)? ?404\b", r"404 not found", r"video unavailable",
                          r"has been removed", r"no longer available", r"this video (?:does not exist|isn't "
                          r"available)", r"this content isn't available"),
          "Gone from the website",
          "The file or video isn't at this address any more – it was removed or renamed, or the link has a typo. "
          "Open the page to check; if it moved, copy the new link and use Refresh link.",
          (("open_page", "Open the page"), ("refresh_link", "Refresh link…"))),
    _Rule("password", _r(r"password[- ]protected", r"wrong (?:or missing )?(?:\w+ )?password",
                         r"incorrect password", r"needs? a password", r"password (?:is )?required"),
          "Password needed",
          "This file is locked with a password (a protected PDF or archive). Enter its password and try again – "
          "Rangvo keeps a PDF's password in memory only, until the app closes. Without it the file can't be "
          "opened: there's no way around a strong password.",
          (), when=lambda low, _ctx: "certificate" not in low and "already signed" not in low),
    _Rule("pdf_damaged", _r(r"damaged or isn't really", r"cannot open broken document", r"broken document",
                            r"\bcode=2\b", r"format error", r"no objects found", r"xref", r"not a pdf",
                            r"failed to open (?:the )?(?:pdf|document)"),
          "PDF damaged",
          "This PDF is damaged – often a download that was cut off, or a file saved by a faulty program. If it came "
          "from Downloads, download it again. Otherwise open it in a web browser (Edge or Chrome): if it shows "
          "there, print it to “Microsoft Print to PDF” for a repaired copy.",
          (("redownload", "Download again"),)),
    _Rule("media_damaged", _r(r"invalid data found when processing input", r"moov atom not found",
                              r"could not find codec parameters", r"error while decoding", r"\bcorrupt",
                              r"\btruncated\b", r"invalid nal unit", r"end of file"),
          "File damaged",
          "This file can't be read to the end – its download was probably cut off, or it is damaged. If it came "
          "from Downloads, download it again; otherwise try another copy of it.",
          (("redownload", "Download again"),),
          when=lambda low, _ctx: "checksum" not in low),               # (a wrong checksum says it plainly)
    _Rule("offline", _r(r"cannot connect", r"getaddrinfo", r"name or service not known", r"nodename nor servname",
                        r"temporary failure in name resolution", r"failed to resolve", r"no address associated",
                        r"network is unreachable", r"connection refused", r"connecterror",
                        r"failed to establish a new connection", r"winerror 100(?:51|60|61|65)\b",
                        r"winerror 1100[14]\b", r"errno 1100[14]\b", r"connection (?:was )?reset",
                        r"connection aborted", r"remote end closed", r"closed before the range was complete",
                        r"\btimed out\b", r"timeouterror", r"read ?timeout", r"connect ?timeout", r"urlopen error"),
          "No connection",
          "Rangvo couldn't reach the website: the internet seems to be off, or the site is down right now. Check "
          "the connection (Wi-Fi, cable or hotspot) and try again – a download continues where it stopped.",
          (RETRY, ("open:ms-settings:network-status", "Network settings"))),
    _Rule("stopped", _r(r"helper stopped unexpectedly", r"pdf helper failed", r"stopped unexpectedly"),
          "Stopped unexpectedly",
          "The work stopped before it was finished – nothing of yours was changed. Try again; if it happens again, "
          "make a report for the developer (Settings → Updates & health): it holds no personal files.",
          (RETRY, ("report", "Make a report…"))),
)

# Phase 134: looked at first – the message ends with yt-dlp's own words, which the list above would take for a changed
# website ("update yt-dlp"). Apart from RULES, whose twenty cases are tested as they are.
FIRST: tuple[_Rule, ...] = (
    _Rule("person_check", _r(r"wants to check that you're a person"),
          "Your turn",
          "The website wants to see a person: a check or a countdown on its page. Pass it in your browser and start the "
          "download there – Rangvo takes the file over and goes on by itself (needs the Rangvo extension).",
          (("refresh_link", "Get the file from the page…"), ("open_page", "Open the page"))),
    _Rule("web_page", _r(r"this link opens a web page, not a file"),              # Phase 134
          "A page, not a file",
          "The link opens a web page. If the file is behind a button, a countdown or a check that you're a person: open "
          "the page, do that yourself in your browser and start the download there – Rangvo takes the file over. For a "
          "news story use “Save as article”, for all files on the page the Link Grabber.",
          (("refresh_link", "Get the file from the page…"), ("open_page", "Open the page"))),
)


def _text(err) -> str:
    if isinstance(err, BaseException):
        parts = [err.__class__.__name__, str(err)]
        for attr in ("errno", "winerror"):
            v = getattr(err, attr, None)
            if v:
                parts.append(f"{'WinError' if attr == 'winerror' else 'Errno'} {v}")
        return " ".join(p for p in parts if p)
    return str(err or "")


def explain(err, **ctx) -> Help | None:
    """The plain-words version of an error (an exception or its text), or None for one that isn't on the list.
    ctx: kind="media" for a video-site download (a 403 there means yt-dlp needs updating, not an expired link)."""
    raw = _text(err).strip()
    if not raw:
        return None
    low = re.sub(r"\s*\(tip:[^)]*\)", "", raw.lower())         # (the app's own tips added to a message)
    for rule in FIRST + RULES:
        if rule.pattern.search(low) and (rule.when is None or rule.when(low, ctx)):
            return Help(rule.key, rule.title, rule.text, tuple(rule.actions), raw)
    return None


def plain(err, **ctx) -> str:
    """One line: the plain words when known, else the message as it was."""
    h = explain(err, **ctx)
    return h.line if h else _message(err)


def short(err, **ctx) -> str:
    """A few words for a status column ("Disk full"), else the first line of the message."""
    h = explain(err, **ctx)
    if h:
        return h.title
    s = _message(err).strip()
    return s.splitlines()[0][:80] if s else ""


def _message(err) -> str:
    if isinstance(err, BaseException):
        return str(err) or err.__class__.__name__
    return str(err or "")
