"""Find files by keywords (Phases 29–30): type a few words, optionally a file type, and get downloadable files.

Where it looks – free, legal sources with an official, free search interface (no key, no account):

* Internet Archive    books, papers, audio, video, software, images (lending-only books are left out)
* Open Library        books whose full scan is free to download (public domain); books you can only borrow are
                      offered under "Other legal ways" instead
* Wikimedia Commons   pictures, sound, video, PDF / DjVu – all freely licensed
* Openverse           openly licensed pictures and sound
* OpenAlex, Semantic Scholar, Europe PMC, arXiv   open-access research papers (PDF)
* OAPEN               open-access academic books (PDF)
* Project Gutenberg   public-domain eBooks (via the Gutendex index)
* your own sources    (Phase 30) a SearXNG server (the whole web through Google, Bing, DuckDuckGo… – open source),
                      or any website's own search: the app finds its OpenSearch description itself, or you paste a
                      search address. Kept in the settings, used only when ticked.
* found automatically (Phase 30) once a week: public SearXNG servers that allow apps (from searx.space, each one
                      tried first) and the app's source list, which is signed – an entry whose signature doesn't
                      match the key built into the app is ignored. New ones are listed, never switched on by
                      themselves.

What it deliberately does NOT do (and can't be made to do "by hook or by crook"): get past paywalls, logins,
captchas, DRM / copy protection or a site's rules, or search piracy sites. When a book isn't free, the app says
so and lists the legal ways that are left (borrow free from Open Library, find it in a library with WorldCat,
preview / buy on Google Books, a shorter search…).

Results are scored by how well their title / author match the words; weak matches are hidden unless you ask.

Security (OWASP Top 10 reviewed in Phase 30 – SECURITY.md §2.13):

* every connection goes through `_SafeBackend`: the app looks the name up itself, every address must be public
  (not this PC, not the home network, not private / reserved / multicast, not hidden inside IPv6 forms) and it
  connects to exactly the address it checked – so odd spellings like 0x7f.0.0.1 and DNS rebinding can't reach
  your router or another device. Only a source you added yourself and marked "on my own network" may be local;
* TLS certificates are always checked here (even if downloads are set to ignore them); http only on your own
  network; no cookies sent or kept; ≤ 5 redirects, each checked; answers ≤ 4 MB (counted after decompression);
  XML with a DTD / entities is refused; JSON / XML / HTML are only read, never run;
* everything from the internet is shown as plain text; names are cleaned (no paths, no right-to-left tricks);
* programs and scripts (.exe, .msi, .bat, .js, .ps1, macro Office files, disk images…) are marked risky and are
  downloaded only after an explicit "yes"; downloads get the Windows "from the internet" mark (Phase 26);
* before a download starts, the first 2 KB are fetched and checked: a "PDF" that is really a web page, or a
  program disguised as a document, is refused; the download then uses the address that was checked.

Previews (Phase 31): a result's thumbnail from its source (Internet Archive, Commons, Openverse, Gutenberg), the
picture itself (≤ 6 MB), or the front page of a PDF (from its first 2 MB) / an eBook (≤ 12 MB) – fetched through
the same checked connections, decoded with size limits, and the PDF / eBook drawn only in the helper process
(udp/thumbs.py). Nothing is saved to disk except a temporary file that is deleted at once.
"""
from __future__ import annotations

import base64
import html as html_mod
import concurrent.futures as cf
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urljoin, urlparse, urlunparse

import httpcore
import httpx

from . import __version__, translit
from .utils import CATEGORIES, human_size

log = logging.getLogger(__name__)

MAX_BYTES = 4 * 1024 * 1024             # a search answer bigger than this is refused
TIMEOUT = 15.0
SNIFF_BYTES = 2048
WEAK = 0.6                              # a result matching fewer of the words than this is "weak" (hidden)
AUTO_EVERY = 7 * 24 * 3600              # look for new sources once a week

# ------------------------------------------------------------------ what can be searched for
KINDS: list[tuple[str, str, set[str] | None]] = [
    ("any", "Any type", None),
    ("documents", "Documents & PDF", CATEGORIES["Documents"] | {".djvu", ".djv"}),
    ("ebooks", "eBooks", CATEGORIES["eBooks"] | {".pdf"}),
    ("papers", "Research papers", {".pdf"}),
    ("images", "Pictures", CATEGORIES["Images"] | {".svg"}),
    ("audio", "Music & sound", CATEGORIES["Music"] | {".oga", ".mid", ".midi"}),
    ("video", "Video", CATEGORIES["Video"] | {".ogv"}),
    ("archives", "Archives", CATEGORIES["Compressed"]),
    ("programs", "Programs (risky)", CATEGORIES["Programs"] | {".msix", ".appimage"}),
]
KIND_EXTS = {k: e for k, _l, e in KINDS}
_MAIN_EXT = {"documents": "pdf", "papers": "pdf", "ebooks": "epub"}
# Phase 105: the file types a web search asks for ("filetype:…") for each kind – the first one or two
WEB_EXTS = {"any": ["pdf"], "documents": ["pdf", "docx"], "papers": ["pdf"], "ebooks": ["epub", "pdf"],
            "audio": ["mp3", "flac"], "video": ["mp4", "mkv"], "archives": ["zip", "7z"], "programs": ["exe", "msi"],
            "images": ["jpg", "png"]}

# opened or run by Windows as code – never downloaded without an explicit yes
RISKY_EXTS = {".exe", ".msi", ".msix", ".msp", ".bat", ".cmd", ".com", ".scr", ".pif", ".cpl", ".msc", ".vbs",
              ".vbe", ".js", ".jse", ".wsf", ".wsh", ".ps1", ".psm1", ".psd1", ".hta", ".lnk", ".url", ".reg",
              ".dll", ".sys", ".jar", ".apk", ".appx", ".appxbundle", ".iso", ".img", ".vhd", ".vhdx", ".dmg",
              ".pkg", ".deb", ".rpm", ".sh", ".appimage", ".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".pptm",
              ".potm", ".ppam", ".chm", ".application", ".gadget", ".inf", ".scf", ".settingcontent-ms"}
_BIDI = re.compile("[‎‏‪-‮⁦-⁩]")


@dataclass
class Found:
    title: str
    url: str
    name: str                      # the file name it will get
    ext: str                       # ".pdf"
    source: str                    # which service found it
    page: str = ""                 # the page about it (opened with "Open page")
    size: int | None = None
    mime: str = ""
    licence: str = ""
    author: str = ""
    year: str = ""
    risky: bool = False
    note: str = ""
    match: float = 1.0             # how well the result fits the search (0–1) – see match_detail (Phase 33)
    cover: float = 1.0             # the share of your words that were found (results under WEAK are hidden)
    why: str = ""                  # the score in words: "all your words; together; the title has 6 other words"
    thumb: str = ""                # a small picture of it from the source, if the source has one (Phase 31)
    alt: list = field(default_factory=list)   # other addresses of the same file (Phase 32: tried when one refuses)
    doi: str = ""                  # Phase 40: its DOI, when the source gives one (dedup, citation, Unpaywall)
    isbn: str = ""                 # Phase 40: its ISBN, when known (dedup, citation)
    language: str = ""             # Phase 61: the language(s) the source states, in English names; "" = not stated
    about: str = ""                # Phase 61: its description / abstract / subjects (a few lines), as the source has it
    checksum: str = ""             # Phase 105: the publisher's own checksum ("sha256:…", "sha1:…", "md5:…") – the
                                   # download is compared with it when it finishes
    torrent: str = ""              # Phase 105: a torrent of the whole item, when the source offers one (Internet Archive)
    resumable: bool | None = None  # Phase 105: the website can send part of the file (a stopped download resumes)
    checked: str = ""              # Phase 105: what the look at its first bytes found ("ok", "web page", "refused" …)
    earlier: bool = False          # Phase 105: shown from an earlier search (kept for 7 days on this PC)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SearchResult:
    files: list[Found] = field(default_factory=list)
    counts: dict = field(default_factory=dict)           # source -> number of files
    problems: dict = field(default_factory=dict)         # source -> what went wrong
    seconds: float = 0.0
    query: str = ""
    kind: str = "any"
    suggestions: list = field(default_factory=list)      # shorter searches to try
    places: list = field(default_factory=list)           # [(name, url, what)] – legal places to look in the browser
    borrow: list = field(default_factory=list)           # [(title, url)] – books you can borrow free (Open Library)
    keys: dict = field(default_factory=dict)             # source name -> its key in the settings (Phase 32)
    busy: dict = field(default_factory=dict)             # Phase 33: source -> "busy right now" (not a fault)
    needs: dict = field(default_factory=dict)            # Phase 33: source -> what you can add to get more from it
    retire: list = field(default_factory=list)           # Phase 33: your sources that aren't what they claim (403)

    other_language: int = 0                              # Phase 61: results in another language than the one chosen
    timing: dict = field(default_factory=dict)           # Phase 105: source -> seconds it took to answer
    language: str = ""                                   # Phase 61: the language chosen for this search ("" = any)

    @property
    def good(self) -> list[Found]:
        return [f for f in self.files if f.cover >= WEAK]


# ------------------------------------------------------------------ languages (Phase 61)
# (ISO 639-1, other codes the services use, English name, native name). A source's own statement is shown – never a
# guess: a book whose source states no language is shown as "not stated" (with the title's script, a plain fact).
_LANGS = [("en", "eng", "English", "English"), ("bn", "ben", "Bengali", "বাংলা bangla"), ("hi", "hin", "Hindi", "हिन्दी हिंदी"),
          ("sa", "san", "Sanskrit", "संस्कृतम् संस्कृत"), ("as", "asm", "Assamese", "অসমীয়া"), ("or", "ori ory", "Odia", "ଓଡ଼ିଆ oriya"),
          ("ta", "tam", "Tamil", "தமிழ்"), ("te", "tel", "Telugu", "తెలుగు"), ("kn", "kan", "Kannada", "ಕನ್ನಡ"),
          ("ml", "mal", "Malayalam", "മലയാളം"), ("mr", "mar", "Marathi", "मराठी"), ("gu", "guj", "Gujarati", "ગુજરાતી"),
          ("pa", "pan", "Punjabi", "ਪੰਜਾਬੀ panjabi"), ("ur", "urd", "Urdu", "اردو"), ("ne", "nep", "Nepali", "नेपाली"),
          ("si", "sin", "Sinhala", "සිංහල sinhalese"), ("pi", "pli", "Pali", "pāli"), ("fr", "fre fra", "French", "français"),
          ("de", "ger deu", "German", "deutsch"), ("es", "spa", "Spanish", "español castilian"),
          ("pt", "por", "Portuguese", "português"), ("it", "ita", "Italian", "italiano"), ("ru", "rus", "Russian", "русский"),
          ("zh", "chi zho", "Chinese", "中文"), ("ja", "jpn", "Japanese", "日本語"), ("ko", "kor", "Korean", "한국어"),
          ("ar", "ara", "Arabic", "العربية"), ("fa", "per fas", "Persian", "فارسی farsi"), ("tr", "tur", "Turkish", "türkçe"),
          ("nl", "dut nld", "Dutch", "nederlands"), ("sv", "swe", "Swedish", "svenska"), ("pl", "pol", "Polish", "polski"),
          ("el", "gre ell", "Greek", "ελληνικά"), ("la", "lat", "Latin", "latina"), ("he", "heb", "Hebrew", "עברית"),
          ("id", "ind", "Indonesian", "bahasa indonesia"), ("ms", "may msa", "Malay", "bahasa melayu"),
          ("uk", "ukr", "Ukrainian", "українська"), ("cs", "cze ces", "Czech", "čeština"), ("da", "dan", "Danish", "dansk"),
          ("fi", "fin", "Finnish", "suomi"), ("no", "nor nob nno", "Norwegian", "norsk"), ("hu", "hun", "Hungarian", "magyar"),
          ("ro", "rum ron", "Romanian", "română"), ("vi", "vie", "Vietnamese", "tiếng việt"), ("th", "tha", "Thai", "ไทย"),
          ("ca", "cat", "Catalan", "català"), ("eo", "epo", "Esperanto", "esperanto"), ("bo", "tib bod", "Tibetan", "བོད་ཡིག"),
          ("my", "bur mya", "Burmese", "မြန်မာ"), ("sw", "swa", "Swahili", "kiswahili")]
_LANG_BY: dict[str, str] = {}
_LANG_CODES: dict[str, tuple[str, str]] = {}               # English name -> (ISO 639-1, ISO 639-2)
for _two, _others, _name, _native in _LANGS:
    for _k in [_two, *_others.split(), _name, *_native.split()]:
        _LANG_BY.setdefault(_k.lower(), _name)
    _LANG_CODES[_name] = (_two, _others.split()[0])
_LANG_BY.update({"mul": "Several languages", "multiple": "Several languages", "multiple languages": "Several languages"})
_NO_LANG = {"und", "zxx", "mis", "unknown", "undetermined", "n/a", "na", "none", "other", "no linguistic content"}
LANGUAGE_CHOICES = [n for n in ("English", "Bengali", "Hindi", "Sanskrit", "Assamese", "Odia", "Tamil", "Telugu",
                                "Kannada", "Malayalam", "Marathi", "Gujarati", "Punjabi", "Urdu", "Nepali", "Pali",
                                "French", "German", "Spanish", "Portuguese", "Italian", "Russian", "Chinese",
                                "Japanese", "Korean", "Arabic", "Persian", "Latin", "Greek", "Tibetan")]


def language_name(value) -> str:
    """The language(s) a source states, as English names: "eng" / "en-US" / "Bengali" / ["ben", "san"] /
    {"code": "en", "name": "English"} → "English", "Bengali, Sanskrit" …; "" when it states none (never guessed)."""
    if isinstance(value, (list, tuple)):
        vals = list(value)
    elif isinstance(value, dict):
        vals = [value]
    else:
        vals = re.split(r"[;,/|]| and ", str(value or ""))
    out: list[str] = []
    for v in vals[:8]:
        if isinstance(v, dict):
            v = v.get("name") or v.get("code") or ""
        t = clean_text(str(v or ""), 40).strip().lower()
        if not t or t in _NO_LANG:
            continue
        name = _LANG_BY.get(t) or _LANG_BY.get(re.split(r"[-_ ]", t)[0])
        if not name and re.fullmatch(r"[a-z][a-z ()'-]{3,30}", t):
            name = t.title()                                  # a language this list doesn't have: as the source says
        if name and name not in out:
            out.append(name)
    return ", ".join(out[:3])


_SCRIPTS = [(0x0980, 0x09FF, "Bengali–Assamese"), (0x0900, 0x097F, "Devanagari"), (0x0B80, 0x0BFF, "Tamil"),
            (0x0C00, 0x0C7F, "Telugu"), (0x0C80, 0x0CFF, "Kannada"), (0x0D00, 0x0D7F, "Malayalam"),
            (0x0A80, 0x0AFF, "Gujarati"), (0x0A00, 0x0A7F, "Gurmukhi"), (0x0B00, 0x0B7F, "Odia"),
            (0x0600, 0x06FF, "Arabic"), (0x0400, 0x04FF, "Cyrillic"), (0x0370, 0x03FF, "Greek"),
            (0x0590, 0x05FF, "Hebrew"), (0x0E00, 0x0E7F, "Thai"), (0x0F00, 0x0FFF, "Tibetan"),
            (0x3040, 0x30FF, "Japanese kana"), (0x4E00, 0x9FFF, "Chinese (Han)"), (0xAC00, 0xD7AF, "Korean Hangul")]
INDIAN = {"Bengali", "Hindi", "Sanskrit", "Assamese", "Odia", "Tamil", "Telugu", "Kannada", "Malayalam", "Marathi",
          "Gujarati", "Punjabi", "Urdu", "Nepali", "Pali"}                 # Phase 105
INDIAN_SCRIPTS = {"Bengali–Assamese", "Devanagari", "Tamil", "Telugu", "Kannada", "Malayalam", "Gujarati", "Gurmukhi",
                  "Odia"}


def script_of(text: str) -> str:
    """The writing system most of the title's letters are in, when it isn't the Latin alphabet ("" otherwise) – a
    fact about the title, not a guess at the language (Bengali script is also Assamese's)."""
    counts: dict[str, int] = {}
    letters = 0
    for ch in str(text or ""):
        if not ch.isalpha():
            continue
        letters += 1
        o = ord(ch)
        for lo, hi, name in _SCRIPTS:
            if lo <= o <= hi:
                counts[name] = counts.get(name, 0) + 1
                break
    if not counts or not letters:
        return ""
    name, n = max(counts.items(), key=lambda kv: kv[1])
    return name if n >= 0.5 * letters else ""


def language_shown(f: "Found") -> str:
    """What the result list and the details say about the language."""
    if f.language:
        return f.language
    sc = script_of(f.title)
    return "not stated by the source" + (f" (the title is in {sc} script)" if sc else "")


def has_language(f: "Found", name: str) -> bool | None:
    """True / False when the source states the language, None when it doesn't."""
    if not f.language:
        return None
    return name in [x.strip() for x in f.language.split(",")] or f.language == "Several languages"


def _about(*parts, limit: int = 600) -> str:
    """A result's description / abstract / subjects as plain text (HTML tags and entities removed)."""
    out = []
    for p in parts:
        if isinstance(p, (list, tuple)):
            p = "; ".join(str(x.get("display_name") or x.get("name") or "") if isinstance(x, dict) else str(x)
                          for x in p[:12])
        elif isinstance(p, dict):
            p = p.get("display_name") or p.get("name") or ""
        t = html_mod.unescape(re.sub(r"<[^>]{0,400}>", " ", str(p or "")))
        t = clean_text(t, limit)
        if t and t not in out:
            out.append(t)
    return clean_text(" · ".join(out), limit)


def _abstract(inv) -> str:
    """OpenAlex keeps abstracts as {word: [positions]} – the first ~90 words put back in order."""
    if not isinstance(inv, dict):
        return ""
    at: dict[int, str] = {}
    for w, ps in list(inv.items())[:4000]:
        for p in ps if isinstance(ps, list) else []:
            if isinstance(p, int) and 0 <= p < 90:
                at[p] = str(w)
    return " ".join(at[i] for i in sorted(at))


# ------------------------------------------------------------------ cleaning what comes from the internet
def clean_text(s, limit: int = 300) -> str:
    """Plain, single-line text: no HTML tags, no control or direction-changing characters."""
    s = re.sub(r"<[^>]{0,500}>", "", str(s or ""))
    s = (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
         .replace("&#39;", "'").replace("&nbsp;", " "))
    s = _BIDI.sub("", s)
    s = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in s)
    return re.sub(r"\s+", " ", s).strip()[:limit]


def clean_query(q: str) -> str:
    return clean_text(q, 200)


def safe_name(title: str, ext: str, fallback: str = "file") -> str:
    """A file name only (never a path), cleaned of tricks, ending in the real extension."""
    from .utils import sanitize_filename
    base = clean_text(title, 120)
    base = re.sub(r"[\\/:*?\"<>|]+", " ", base).strip(" .") or fallback
    if ext and not base.lower().endswith(ext):
        base = f"{base}{ext}"
    return sanitize_filename(base, fallback + (ext or ""))


def ext_of(name_or_url: str) -> str:
    path = urlparse(name_or_url).path if "://" in (name_or_url or "") else (name_or_url or "")
    path = _BIDI.sub("", path)
    ext = os.path.splitext(path.rstrip("/"))[1].lower()
    return ext if re.fullmatch(r"\.[a-z0-9]{1,12}", ext or "") else ""


def is_risky(name: str) -> bool:
    if _BIDI.search(name or ""):
        return True                              # a name that hides its real ending
    return ext_of(name) in RISKY_EXTS


# ------------------------------------------------------------------ which addresses may be contacted
_BAD_HOSTS = re.compile(r"(^|\.)(localhost|local|localdomain|internal|intranet|lan|home|corp|home\.arpa|test|"
                        r"invalid|example|onion)$")

# Phase 105: shadow libraries and pirate sites are never shown – whichever source (a web search, a SearXNG server,
# an open folder) brings them up. Find Files is for files their owners share.
_SHADOW = re.compile(r"(^|\.)(annas-archive|libgen|library\.lol|z-lib|z-library|zlibrary|zlib|1lib|b-ok|singlelogin|"
                     r"sci-hub|scihub|pdfdrive|oceanofpdf|dokumen\.pub|epdf\.pub|vdoc\.pub|ebin\.pub|pdfcoffee|"
                     r"thepiratebay|piratebay|1337x|rarbg|yts|nyaa|kickass|torrentgalaxy|limetorrents|fitgirl-repacks|"
                     r"igg-games|getintopc|filecr|crackingpatching|softonic-crack|4download)(\.[a-z0-9-]+)+$", re.I)


def shadow_site(url: str) -> bool:
    """Phase 105: a shadow library or a pirate site (by its address)."""
    host = (urlparse(url or "").hostname or "").lower()
    return bool(host) and bool(_SHADOW.search(host))


def _ip_ok(ip: str) -> bool:
    """A public address – also not a private IPv4 address hidden inside an IPv6 one."""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if a.version == 6:
        if a.ipv4_mapped:
            a = a.ipv4_mapped
        elif a.sixtofour:
            return _ip_ok(str(a.sixtofour))
        elif a.teredo:
            return _ip_ok(str(a.teredo[1]))
        elif a in ipaddress.ip_network("64:ff9b::/96") or a in ipaddress.ip_network("64:ff9b:1::/48"):
            return _ip_ok(str(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)))
    return a.is_global and not (a.is_multicast or a.is_reserved)


def _numeric_host(host: str) -> bool:
    """Spellings that the system turns into an IP address although they don't look like one ("0x7f.1",
    "2130706433", "127.1", "017700000001")."""
    labels = host.split(".")
    return bool(labels) and (labels[-1].isdigit() or re.fullmatch(r"0x[0-9a-f]+", labels[-1]) is not None or
                             all(re.fullmatch(r"(0x[0-9a-f]*|[0-9]+)", x or "0") for x in labels))


def safe_link(url: str, allow_host: str = "") -> tuple[bool, str]:
    """Is this a link the app may follow? (http/https to a public address; `allow_host` = a server you added
    yourself as "on my own network")."""
    if not isinstance(url, str) or not url or len(url) > 2048 or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        return False, "not a proper link"
    try:
        u = urlparse(url)
        host = (u.hostname or "").lower().rstrip(".")
        _ = u.port
    except ValueError:
        return False, "not a proper link"
    if u.scheme not in ("http", "https"):
        return False, "not a web link"
    if u.username or u.password or "@" in u.netloc:
        return False, "a link with a hidden login"
    if not host:
        return False, "no website"
    if allow_host and host == allow_host.lower():
        return True, ""
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if literal and not _ip_ok(host):
        return False, "points to this PC or a private network"
    if not literal and ("." not in host or _BAD_HOSTS.search(host) or _numeric_host(host)):
        return False, "points to a local name"
    return True, ""


def resolves_public(host: str) -> bool:
    """Every address the name points to is a public one."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return bool(infos) and all(_ip_ok(i[4][0]) for i in infos)


class NoPreview(Exception):
    """Why a file has no preview, in plain words (Phase 32)."""


class _Busy(Exception):
    def __init__(self, wait: float = 0.0):
        super().__init__("429")
        self.wait = wait


class Refused(Exception):
    """A connection the app won't make (not an OSError, so httpx passes it on unchanged)."""


class _SafeBackend(httpcore.SyncBackend):
    """Opens every connection itself: looks the name up, refuses if any address isn't public, and connects to
    exactly the address it checked (TLS still checks the certificate for the name). So a site can't steer the
    app onto your network – not with a strange spelling of 127.0.0.1, not by changing its DNS answer between
    a check and the connection (DNS rebinding)."""

    def __init__(self, allow_host: str = ""):
        super().__init__()
        self.allow_host = (allow_host or "").lower()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        h = (host.decode() if isinstance(host, bytes) else str(host)).lower().strip("[]")
        if self.allow_host and h == self.allow_host:
            return super().connect_tcp(host, port, timeout, local_address, socket_options)
        try:
            infos = socket.getaddrinfo(h, port, proto=socket.IPPROTO_TCP)
        except OSError as e:
            raise httpcore.ConnectError(f"can't find {h}") from e
        ips = [i[4][0] for i in infos]
        if not ips or not all(_ip_ok(ip) for ip in ips):
            raise Refused("refused: the website's address is on this PC or a private network")
        last = None
        for ip in dict.fromkeys(ips):
            try:
                return super().connect_tcp(ip, port, timeout, local_address, socket_options)
            except httpcore.ConnectError as e:
                last = e
        raise last or httpcore.ConnectError(f"can't connect to {h}")


def user_agent(settings=None, contact: bool = False) -> str:
    """How the app names itself to the search services. Your contact (optional) goes only to the services that
    ask apps for one (Wikimedia) – Phase 32; before, it went to every source."""
    who = clean_text(getattr(settings, "finder_contact", "") or "", 80) if settings is not None and contact else ""
    return (f"Rangvo/{__version__} (Windows desktop download manager; file search"
            f"{'; ' + who if who else ''}) httpx/{httpx.__version__}")


def file_headers(settings=None) -> dict:
    """A result FILE (its first bytes, a preview) is fetched with the same headers as the download itself – the
    browser-like User-Agent of Settings → Downloads. Phase 31 fetched it as "UniversalDownloaderPro/…", which many
    journal websites refuse (403) although they let the real download through."""
    from .config import DEFAULT_UA
    ua = (getattr(settings, "user_agent", "") or DEFAULT_UA) if settings is not None else DEFAULT_UA
    return {"User-Agent": clean_text(ua, 300) or DEFAULT_UA, "Accept": "*/*"}


WIKI_CONTACT = ("answered 403 (refused) – Wikimedia (Wikipedia, Wikisource, Commons) now lets an app in only if it "
                "gives a way to contact its user. Type your e-mail or a web page in Find Files → Sources… → "
                "Your contact (it is sent to Wikimedia only), then try again.")


def _why_403(r, ua: str) -> str:
    """106.1 (the owner: "Wikipedia doesn't work"): checked on his PC – Wikimedia refuses every app whose
    User-Agent has no contact ("Please respect our robot policy"), and lets the same request in with one. Say that,
    instead of a bare "refused"."""
    host = (r.url.host or "").lower()
    if host.endswith((".wikipedia.org", ".wikimedia.org", ".wikisource.org", ".wikidata.org", "wikipedia.org")):
        try:
            head = next(r.iter_bytes(2048), b"").decode("utf-8", "replace").lower()
        except Exception:  # noqa: BLE001
            head = ""
        if "robot policy" in head or "user-agent" in head or "user agent" in head:
            return WIKI_CONTACT if "@" not in ua and "://" not in ua else \
                "answered 403 (refused) even with your contact – Wikimedia is limiting apps; try again later"
    return "answered 403 (refused)"


class Net:
    """One small HTTP client: no cookies, certificates always checked, size limits, every hop checked."""

    def __init__(self, settings=None, allow_host: str = "", stop: threading.Event | None = None,
                 resolve: bool = True, timeout: float = TIMEOUT, allow_http: bool = False, contact: bool = False,
                 as_file: bool = False):
        self.allow_host = (allow_host or "").lower()
        self.allow_http = allow_http                     # only for checking a result file (many are http only)
        self.stop = stop
        proxy = getattr(settings, "proxy", "") if settings is not None else ""
        transport = httpx.HTTPTransport(verify=True, proxy=proxy or None, retries=0)
        self.pinned = False
        if resolve and not proxy and hasattr(transport, "_pool") and hasattr(transport._pool, "_network_backend"):
            transport._pool._network_backend = _SafeBackend(self.allow_host)
            self.pinned = True
        self.resolve = resolve and not self.pinned       # (fallback: look up before each request)
        self.client = httpx.Client(transport=transport, timeout=httpx.Timeout(timeout), follow_redirects=True,
                                   max_redirects=5, event_hooks={"request": [self._check]},
                                   headers=file_headers(settings) if as_file else
                                   {"User-Agent": user_agent(settings, contact),
                                    "Accept": "application/json, application/atom+xml, */*"})

    def _check(self, request: httpx.Request) -> None:
        if self.stop is not None and self.stop.is_set():
            raise InterruptedError("stopped")
        ok, why = safe_link(str(request.url), self.allow_host)
        if not ok:
            raise Refused(f"refused a link that {why}")
        if request.url.scheme == "http" and not self.allow_http and request.url.host.lower() != self.allow_host:
            raise Refused("refused: an unencrypted (http://) website – only allowed on your own network")
        if self.resolve and request.url.host.lower() != self.allow_host and not resolves_public(request.url.host):
            raise Refused("refused: the website's address is on a private network (or can't be found)")
        request.headers.pop("Cookie", None)
        self.client.cookies.clear()                  # nothing remembered between requests

    retries = 0                  # Phase 32: a "too many requests" (429) answer is tried again this many times…
    call_timeout = None          # …and a source can ask for a shorter time limit than TIMEOUT

    def fetch(self, url: str, params=None, limit: int = MAX_BYTES) -> tuple[bytes, str, str]:
        """(body, content type, final address). A 429 answer is tried again `self.retries` times after a short
        wait (what the service's Retry-After asks, at most 5 s)."""
        retries, timeout = self.retries, self.call_timeout
        for attempt in range(retries + 1):
            try:
                return self._fetch(url, params, limit, timeout)
            except _Busy as e:
                if attempt >= retries:
                    raise RuntimeError("busy – too many searches from everyone right now; try again in a minute") \
                        from None
                wait = min(5.0, e.wait or 1.5 * (attempt + 1))
                end = time.monotonic() + wait
                while time.monotonic() < end:
                    if self.stop is not None and self.stop.is_set():
                        raise InterruptedError("stopped") from None
                    time.sleep(0.1)
        raise RuntimeError("busy")

    def _fetch(self, url: str, params, limit: int, timeout) -> tuple[bytes, str, str]:
        kw = {"timeout": httpx.Timeout(timeout)} if timeout else {}
        with self.client.stream("GET", url, params=params, **kw) as r:
            if r.status_code == 429:
                try:
                    wait = float(r.headers.get("Retry-After", "0") or 0)
                except ValueError:
                    wait = 0.0
                raise _Busy(wait)
            if r.status_code == 403:
                raise RuntimeError(_why_403(r, self.client.headers.get("User-Agent", "")))
            if r.status_code >= 400:
                raise RuntimeError(f"answered {r.status_code}")
            try:
                declared = int(r.headers.get("Content-Length") or 0)
            except ValueError:
                declared = 0
            if declared > limit:
                raise RuntimeError("answer too big")
            data = bytearray()
            for chunk in r.iter_bytes():                 # (decompressed – a "zip bomb" stops here too)
                data += chunk
                if len(data) > limit:
                    raise RuntimeError("answer too big")
            return bytes(data), r.headers.get("Content-Type", ""), str(r.url)

    def head(self, url: str, n: int, start: int = 0) -> "Part":
        """n bytes of a file from `start` (asks for just that part; stops reading after n bytes even if the website
        sends everything)."""
        with self.client.stream("GET", url, headers={"Range": f"bytes={start}-{start + n - 1}"}) as r:
            if r.status_code >= 400:
                raise NoPreview(refused_why(r.status_code, url))
            total, ranged = None, False
            m = re.match(r"bytes (\d+)-\d+/(\d+)$", r.headers.get("Content-Range", "").strip())
            if r.status_code == 206 and m:
                total, ranged = int(m.group(2)), int(m.group(1)) == start
            elif r.status_code == 200 and r.headers.get("Content-Length", "").isdigit():
                total = int(r.headers["Content-Length"])
            if start and not ranged:
                raise RuntimeError("the website can't send part of a file")
            data = bytearray()
            for chunk in r.iter_bytes():
                data += chunk
                if len(data) >= n:
                    break
            return Part(bytes(data[:n]), r.headers.get("Content-Type", ""), str(r.url), total, ranged, start, n)

    def get(self, url: str, params=None, limit: int = MAX_BYTES) -> bytes:
        return self.fetch(url, params, limit)[0]

    def json(self, url: str, params=None):
        return json.loads(self.get(url, params).decode("utf-8", "replace"))

    def close(self) -> None:
        self.client.close()


@dataclass
class Part:
    """A piece of a file fetched with Net.head."""
    data: bytes
    ctype: str
    url: str
    total: int | None                  # the file's whole size, if the website said
    ranged: bool                       # the website sent just the part asked for
    start: int = 0
    asked: int = 0

    @property
    def whole(self) -> bool:
        if self.total is not None:
            return self.start == 0 and len(self.data) >= self.total
        return self.start == 0 and len(self.data) < self.asked      # (no size given: it ended before n bytes)


def safe_xml(raw: bytes):
    """Parse XML that came from the internet: no DTDs, no entities (no "billion laughs", no file reading)."""
    import xml.etree.ElementTree as ET
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in raw.upper():
        raise RuntimeError("unexpected answer (XML with a DTD)")
    return ET.fromstring(raw)


def _wanted(ext: str, exts: set[str] | None) -> bool:
    if not ext:
        return False
    return ext in exts if exts else True


def _quiet(fn, *a):
    try:
        return fn(*a)
    except InterruptedError:
        raise
    except Exception as e:  # noqa: BLE001  (one item's details failing doesn't spoil the rest)
        log.info("finder: item skipped (%s)", e.__class__.__name__)
        return []


def _licence_from_url(u: str) -> str:
    m = re.search(r"creativecommons\.org/(licenses|publicdomain)/([a-z-]+)/?([0-9.]*)", u or "")
    if not m:
        return ""
    if m.group(1) == "publicdomain":
        return "Public domain" if m.group(2) in ("mark", "zero") else "CC0"
    return f"CC {m.group(2).upper()} {m.group(3)}".strip()


def _plain_words(q: str) -> str:
    """The words without search-language characters (so typing ( ) : " - can't change what a service does)."""
    return re.sub(r"\s+", " ", re.sub(r"[+\-&|!(){}\[\]^\"~*?:\\/]", " ", q)).strip()


# ------------------------------------------------------------------ the built-in sources
# Internet Archive makes many working files from a scanned book (page scans, OCR in HTML / XML / JSON…). They
# are huge and not "the book" – Phase 31 leaves them out (the screenshot showed a 2 GB zip of page scans and a
# 309 MB "HTML" file at the top for a textbook).
_IA_SKIP_FORMATS = {"Metadata", "Item Tile", "Archive BitTorrent", "Thumbnail", "JPEG Thumb", "hOCR", "chOCR",
                    "Djvu XML", "Scandata", "Page Numbers JSON", "OCR Page Index", "OCR Search Text",
                    "Single Page Processed JP2 ZIP", "Single Page Processed JP2 Tar", "Single Page Original JP2 Tar",
                    "Single Page Raw JP2 ZIP", "Abbyy GZ", "Djvu Txt", "DjVuTXT", "Item Image", "Cloth Cover Detection Log"}
_IA_SKIP_ENDS = ("_meta.xml", "_files.xml", "_meta.sqlite", "_reviews.xml", "_hocr.html", "_chocr.html.gz",
                 "_djvu.xml", "_scandata.xml", "_page_numbers.json", "_hocr_pageindex.json.gz",
                 "_hocr_searchtext.txt.gz", "_jp2.zip", "_jp2.tar", "_abbyy.gz", "_djvu.txt", "_archive.torrent")
_IA_FIRST = {".pdf": 0, ".epub": 1, ".mp4": 0, ".mp3": 0, ".ogg": 2, ".mobi": 2, ".djvu": 3}


def _ia_files(net: Net, ident: str, title: str, author: str, year: str, lic: str, exts, language="",
              about: str = "") -> list[Found]:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", ident or ""):
        return []
    meta = net.json(f"https://archive.org/metadata/{quote(ident)}")
    md = meta.get("metadata") or {}
    if str(md.get("access-restricted-item", "")).lower() == "true" or meta.get("is_dark"):
        return []
    title = title or clean_text(md.get("title") or ident)
    language = language_name(language) or language_name(md.get("language"))          # (Phase 61)
    about = about or _about(md.get("description"), md.get("subject"))
    got = []
    names = {str(f.get("name") or "") for f in meta.get("files") or []}
    torrent = (f"https://archive.org/download/{quote(ident)}/{quote(ident)}_archive.torrent"
               if f"{ident}_archive.torrent" in names else "")                 # (Phase 105: the whole item)
    for f in meta.get("files") or []:
        name = str(f.get("name") or "")
        if not name or name.startswith("__ia_") or str(f.get("private", "")).lower() == "true":
            continue
        fmt = str(f.get("format") or "")
        if fmt in _IA_SKIP_FORMATS or name.lower().endswith(_IA_SKIP_ENDS):
            continue
        ext = ext_of(name)
        if not _wanted(ext, exts) or (not exts and ext in (".xml", ".sqlite", ".txt", ".torrent", ".gz")):
            continue
        try:
            size = int(f.get("size")) if f.get("size") else None
        except (TypeError, ValueError):
            size = None
        shown = os.path.basename(name)
        sha1, md5 = str(f.get("sha1") or ""), str(f.get("md5") or "")          # (Phase 105: the archive's own sums)
        checksum = ("sha1:" + sha1.lower() if re.fullmatch(r"[0-9a-fA-F]{40}", sha1) else
                    "md5:" + md5.lower() if re.fullmatch(r"[0-9a-fA-F]{32}", md5) else "")
        got.append(Found(title=title, url=f"https://archive.org/download/{quote(ident)}/{quote(name)}",
                         name=safe_name(os.path.splitext(shown)[0] if len(shown) > 8 else title, ext),
                         ext=ext, source="Internet Archive", page=f"https://archive.org/details/{quote(ident)}",
                         size=size, licence=lic or "not stated – check the item's page", author=author,
                         year=clean_text(year or md.get("year") or "", 10),
                         thumb=f"https://archive.org/services/img/{quote(ident)}", language=language, about=about,
                         checksum=checksum, torrent=torrent))
    got.sort(key=lambda x: (_IA_FIRST.get(x.ext, 5), -(x.size or 0)))     # the book / the film first
    return got[:3]


def _internet_archive(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    media = {"documents": "texts", "ebooks": "texts", "papers": "texts", "images": "image", "audio": "audio",
             "video": "movies", "programs": "software"}.get(kind)
    words = _plain_words(q)
    if not words:
        return []
    query = f"({words})" + (f" AND mediatype:({media})" if media else "") + \
        " AND -collection:(inlibrary OR printdisabled OR lendinglibrary)"     # lending-only books: not free
    lang = getattr(net, "language", "")
    base = query
    if lang in _LANG_CODES:                                  # Phase 61: only that language (the item says so)
        query += f" AND language:({_LANG_CODES[lang][1]} OR {lang})"
    fields = [("fl[]", "identifier"), ("fl[]", "title"), ("fl[]", "creator"), ("fl[]", "year"),
              ("fl[]", "licenseurl"), ("fl[]", "language"), ("fl[]", "description"), ("fl[]", "subject"),
              ("output", "json")]
    data = net.json("https://archive.org/advancedsearch.php", [("q", query), ("rows", str(min(15, limit)))] + fields)
    docs = (data.get("response") or {}).get("docs") or []
    # Phase 105: the Digital Library of India – thousands of old Bengali, Hindi, Sanskrit … books on the Archive,
    # many without a stated language – asked too when the search is for an Indian language or in an Indian script
    if (lang in INDIAN or (not lang and script_of(q) in INDIAN_SCRIPTS)) and media in (None, "texts"):
        try:
            more = net.json("https://archive.org/advancedsearch.php",
                            [("q", base + " AND collection:(digitallibraryindia)"), ("rows", "8")] + fields)
        except Exception:  # noqa: BLE001  (the main answer is enough)
            more = {}
        seen = {str(d.get("identifier")) for d in docs}
        docs += [d for d in (more.get("response") or {}).get("docs") or [] if str(d.get("identifier")) not in seen]

    def one(doc):
        author = clean_text(doc.get("creator") if isinstance(doc.get("creator"), str) else
                            ", ".join(map(str, doc.get("creator") or []))[:200])
        return _ia_files(net, str(doc.get("identifier") or ""), clean_text(doc.get("title") or ""), author,
                         str(doc.get("year") or ""), _licence_from_url(str(doc.get("licenseurl") or "")), exts,
                         doc.get("language") or "", _about(doc.get("description"), doc.get("subject")))
    out: list[Found] = []
    with cf.ThreadPoolExecutor(4) as pool:
        for got in pool.map(lambda d: _quiet(one, d), docs):
            out += got
    return out[:limit]


def _open_library(net: Net, q: str, kind: str, exts, limit: int, borrow: list | None = None) -> list[Found]:
    if kind not in ("any", "ebooks", "documents"):
        return []
    lang = getattr(net, "language", "")
    data = net.json("https://openlibrary.org/search.json",
                    {"q": _plain_words(q) + (f" language:{_LANG_CODES[lang][1]}" if lang in _LANG_CODES else ""),
                     "limit": "20",
                     "fields": "key,title,author_name,first_publish_year,ia,ebook_access,has_fulltext,language,"
                               "subject,first_sentence"})
    out: list[Found] = []
    free = []
    for d in data.get("docs") or []:
        title = clean_text(d.get("title") or "")
        access = str(d.get("ebook_access") or "")
        key = str(d.get("key") or "")
        page = f"https://openlibrary.org{key}" if re.fullmatch(r"/works/OL\d+W", key) else ""
        if access == "public" and d.get("ia"):
            free.append((d, title))
        elif access in ("borrowable", "printdisabled") and page and borrow is not None:
            borrow.append((title, page))                 # free to borrow with an account – not to download
    def one(item):
        d, title = item
        author = ", ".join(clean_text(a, 60) for a in (d.get("author_name") or [])[:2])
        for ident in (d.get("ia") or [])[:2]:
            got = _ia_files(net, str(ident), title, author, str(d.get("first_publish_year") or ""),
                            "Public domain (Open Library)", exts, d.get("language") or "",
                            _about(d.get("first_sentence"), d.get("subject")))
            if got:
                for f in got:
                    f.source = "Open Library"
                return got
        return []
    with cf.ThreadPoolExecutor(4) as pool:
        for got in pool.map(lambda x: _quiet(one, x), free[:8]):
            out += got
    return out[:limit]


def _commons(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    extra = {"images": " filetype:bitmap", "audio": " filetype:audio", "video": " filetype:video",
             "documents": " filemime:application/pdf", "ebooks": " filemime:application/pdf",
             "papers": " filemime:application/pdf"}.get(kind, "")
    if kind in ("archives", "programs"):
        return []
    data = net.json("https://commons.wikimedia.org/w/api.php",
                    {"action": "query", "format": "json", "formatversion": "2", "generator": "search",
                     "gsrsearch": _plain_words(q) + extra, "gsrnamespace": "6", "gsrlimit": str(min(30, limit)),
                     "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "320",
                     "iiextmetadatafilter": "LicenseShortName|Artist|DateTimeOriginal"})
    out = []
    for p in (data.get("query") or {}).get("pages") or []:
        info = (p.get("imageinfo") or [{}])[0]
        url = str(info.get("url") or "")
        title = re.sub(r"^File:", "", str(p.get("title") or ""))
        ext = ext_of(title) or ext_of(url)
        if not url or not _wanted(ext, exts):
            continue
        em = info.get("extmetadata") or {}
        out.append(Found(title=clean_text(os.path.splitext(title)[0]), url=url,
                         name=safe_name(os.path.splitext(title)[0], ext), ext=ext, source="Wikimedia Commons",
                         page=str(info.get("descriptionurl") or ""), size=info.get("size"),
                         mime=clean_text(info.get("mime"), 80),
                         licence=clean_text((em.get("LicenseShortName") or {}).get("value"), 60),
                         author=clean_text((em.get("Artist") or {}).get("value"), 120),
                         year=clean_text((em.get("DateTimeOriginal") or {}).get("value"), 4),
                         thumb=str(info.get("thumburl") or "")))
    return out[:limit]


def _openverse(net: Net, q: str, kind: str, exts, limit: int, wikimedia: bool = False) -> list[Found]:
    """Openverse; wikimedia=True: only what it holds from Wikimedia Commons (Phase 33 – used for Commons when you
    haven't given Wikimedia a contact: Openverse lets apps search without one)."""
    kinds = {"images": ["images"], "audio": ["audio"], "any": ["images", "audio"]}.get(kind, [])
    out = []
    for k in kinds:
        params = {"q": q, "page_size": str(min(20, limit)), "mature": "false"}
        rows = []
        if wikimedia:
            try:
                rows = net.json(f"https://api.openverse.org/v1/{k}/",
                                {**params, "source": "wikimedia" if k == "images" else "wikimedia_audio"}
                                ).get("results") or []
            except RuntimeError as e:
                if "400" not in str(e):
                    raise
                rows = [r for r in net.json(f"https://api.openverse.org/v1/{k}/", params).get("results") or []
                        if str(r.get("source") or r.get("provider") or "").startswith("wikimedia")]
        else:
            rows = net.json(f"https://api.openverse.org/v1/{k}/", params).get("results") or []
        for r in rows:
            url = str(r.get("url") or "")
            ext = ("." + str(r.get("filetype")).lower()) if r.get("filetype") else ext_of(url)
            if not re.fullmatch(r"\.[a-z0-9]{1,8}", ext or "") or not _wanted(ext, exts):
                continue
            lic = clean_text(f"CC {str(r.get('license') or '').upper()} {r.get('license_version') or ''}", 40)
            if str(r.get("license") or "").lower() in ("cc0", "pdm"):
                lic = "Public domain" if r.get("license") == "pdm" else "CC0"
            title = clean_text(r.get("title") or "untitled")
            out.append(Found(title=title, url=url, name=safe_name(title, ext), ext=ext,
                             source="Wikimedia Commons (via Openverse)" if wikimedia else "Openverse",
                             page=str(r.get("foreign_landing_url") or ""), size=r.get("filesize"),
                             licence=lic, author=clean_text(r.get("creator"), 120),
                             note=clean_text(r.get("provider"), 40), thumb=str(r.get("thumbnail") or "")))
    return out[:limit]


def _pdf_only(kind: str, exts) -> bool:
    return kind in ("any", "documents", "papers", "ebooks") and (not exts or ".pdf" in exts)


def _openalex(net: Net, q: str, kind: str, exts, limit: int, books: bool = False) -> list[Found]:
    if not _pdf_only(kind, exts):
        return []
    source = "OpenAlex (books)" if books else "OpenAlex"
    lang = getattr(net, "language", "")
    params = {"search": _plain_words(q), "per_page": str(min(25, limit)),
              "filter": "open_access.is_oa:true" + (",type:book" if books else "") +
                        (f",language:{_LANG_CODES[lang][0]}" if lang in _LANG_CODES else ""),
              "select": "id,doi,display_name,publication_year,best_oa_location,open_access,authorships,locations,"
                        "language,abstract_inverted_index,keywords,primary_topic"}
    try:                                    # (OpenAlex's search covers titles, abstracts and full texts – Phase 61)
        data = net.json("https://api.openalex.org/works", params)
    except RuntimeError as e:
        if "400" not in str(e):
            raise
        params["select"] = "id,doi,display_name,publication_year,best_oa_location,open_access,authorships,locations"
        data = net.json("https://api.openalex.org/works", params)      # (a field it no longer has: without them)
    out = []
    for w in data.get("results") or []:
        loc = w.get("best_oa_location") or {}
        url = str(loc.get("pdf_url") or "")
        if not url:
            oa = str((w.get("open_access") or {}).get("oa_url") or "")
            url = oa if oa.lower().split("?")[0].endswith(".pdf") else ""
        if not url:
            continue
        title = clean_text(w.get("display_name") or "paper")
        authors = ", ".join(clean_text((a.get("author") or {}).get("display_name"), 60)
                            for a in (w.get("authorships") or [])[:3])
        alt = [str(x.get("pdf_url")) for x in (w.get("locations") or []) if isinstance(x, dict) and x.get("pdf_url")
               and x.get("is_oa", True) and str(x.get("pdf_url")) != url]      # the same paper elsewhere
        out.append(Found(title=title, url=url, name=safe_name(title, ".pdf"), ext=".pdf", source=source,
                         alt=list(dict.fromkeys(alt))[:4],
                         page=str(loc.get("landing_page_url") or w.get("id") or ""),
                         licence=clean_text(loc.get("license") or "open access", 40), author=authors,
                         year=str(w.get("publication_year") or "")[:4],
                         doi=_doi_norm(str(w.get("doi") or "")),
                         note=clean_text(((loc.get("source") or {}) or {}).get("display_name"), 80),
                         language=language_name(w.get("language")),
                         about=_about(_abstract(w.get("abstract_inverted_index")), w.get("primary_topic"),
                                      w.get("keywords"))))
    return out[:limit]


def _semantic_scholar(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    if not _pdf_only(kind, exts):
        return []
    net.retries = 2                                       # its free tier is often busy ("429")
    data = net.json("https://api.semanticscholar.org/graph/v1/paper/search",
                    {"query": _plain_words(q), "limit": str(min(25, limit)),
                     "fields": "title,year,authors,openAccessPdf,url,abstract"})
    out = []
    for p in data.get("data") or []:
        url = str((p.get("openAccessPdf") or {}).get("url") or "")
        if not url:
            continue
        title = clean_text(p.get("title") or "paper")
        out.append(Found(title=title, url=url, name=safe_name(title, ".pdf"), ext=".pdf", source="Semantic Scholar",
                         page=str(p.get("url") or ""), licence="open access",
                         author=", ".join(clean_text(a.get("name"), 60) for a in (p.get("authors") or [])[:3]),
                         year=str(p.get("year") or "")[:4], about=_about(p.get("abstract"))))
    return out[:limit]


def _europe_pmc(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    if not _pdf_only(kind, exts):
        return []
    data = net.json("https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                    {"query": f"({_plain_words(q)}) AND OPEN_ACCESS:y", "format": "json", "resultType": "core",
                     "pageSize": str(min(25, limit))})
    out = []
    for r in (data.get("resultList") or {}).get("result") or []:
        urls = ((r.get("fullTextUrlList") or {}).get("fullTextUrl")) or []
        pdfs = [str(u.get("url")) for u in urls if str(u.get("documentStyle")) == "pdf"
                and str(u.get("availabilityCode")) in ("OA", "F") and u.get("url")]
        if not pdfs:
            continue
        title = clean_text(r.get("title") or "article")
        pmcid = str(r.get("pmcid") or "")
        if re.fullmatch(r"PMC\d+", pmcid):                 # Europe PMC's own copy – it lets apps fetch it
            pdfs.append(f"https://europepmc.org/articles/{pmcid}?pdf=render")
        pdf, alt = pdfs[0], list(dict.fromkeys(pdfs[1:]))[:4]
        out.append(Found(title=title, url=str(pdf), name=safe_name(title, ".pdf"), ext=".pdf", source="Europe PMC",
                         alt=alt,
                         page=f"https://europepmc.org/article/PMC/{pmcid}" if re.fullmatch(r"PMC\d+", pmcid) else "",
                         licence=clean_text(r.get("license") or "open access", 40),
                         author=clean_text(r.get("authorString"), 120), year=str(r.get("pubYear") or "")[:4],
                         language=language_name(r.get("language")),
                         about=_about(r.get("abstractText"), (r.get("keywordList") or {}).get("keyword")
                                      if isinstance(r.get("keywordList"), dict) else "")))
    return out[:limit]


def _oapen(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    if kind not in ("any", "documents", "ebooks") or (exts and ".pdf" not in exts and ".epub" not in exts):
        return []
    try:
        data = net.json("https://library.oapen.org/rest/search",
                        {"query": _plain_words(q), "expand": "metadata,bitstreams", "limit": str(min(20, limit))})
    except RuntimeError as e:
        if "403" not in str(e):
            raise
        # OAPEN blocks automated searches since AI bots overloaded it (2025). Its open-access books are listed in
        # OpenAlex too, so the books are looked up there instead (Phase 32) – no getting around OAPEN's block.
        books = _openalex(net, q, "ebooks" if kind == "ebooks" else "documents", exts or {".pdf"}, limit, books=True)
        for f in books:
            f.note = "OAPEN refuses apps – found through OpenAlex"
        return books
    out = []
    for item in data if isinstance(data, list) else []:
        meta = {m.get("key"): m.get("value") for m in item.get("metadata") or [] if isinstance(m, dict)}
        title = clean_text(meta.get("dc.title") or item.get("name") or "book")
        handle = str(item.get("handle") or "")
        for b in item.get("bitstreams") or []:
            name = str(b.get("name") or "")
            ext = ext_of(name)
            link = str(b.get("retrieveLink") or "")
            if str(b.get("bundleName") or "ORIGINAL") != "ORIGINAL" or not link.startswith("/") or \
                    not _wanted(ext, exts or {".pdf", ".epub"}):
                continue
            out.append(Found(title=title, url="https://library.oapen.org" + link, name=safe_name(title, ext), ext=ext,
                             source="OAPEN", page=f"https://library.oapen.org/handle/{handle}" if
                             re.fullmatch(r"\d+/\d+", handle) else "", size=b.get("sizeBytes"),
                             licence=clean_text(meta.get("dc.rights") or "open access", 40),
                             author=clean_text(meta.get("dc.contributor.author"), 120),
                             year=clean_text(meta.get("dc.date.issued"), 4),
                             language=language_name(meta.get("dc.language") or meta.get("dc.language.iso")),
                             about=_about(meta.get("dc.description.abstract"), meta.get("dc.subject.other"))))
            break
    return out[:limit]


def _arxiv(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    if kind not in ("any", "documents", "papers") or (exts and ".pdf" not in exts):
        return []
    words = re.findall(r"[\w-]{2,}", q)[:8]
    if not words:
        return []
    raw = net.get("https://export.arxiv.org/api/query",
                  {"search_query": " AND ".join(f"all:{w}" for w in words), "max_results": str(min(20, limit))})
    root = safe_xml(raw)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in root.findall("a:entry", ns):
        page = (e.findtext("a:id", "", ns) or "").strip()
        pdf = next((ln.get("href") for ln in e.findall("a:link", ns) if ln.get("title") == "pdf"), "")
        if not pdf:
            continue
        pdf = pdf.replace("http://", "https://", 1)
        title = clean_text(e.findtext("a:title", "", ns))
        authors = ", ".join(clean_text(a.findtext("a:name", "", ns), 60) for a in e.findall("a:author", ns)[:3])
        out.append(Found(title=title, url=pdf, name=safe_name(title, ".pdf"), ext=".pdf", source="arXiv",
                         page=page.replace("http://", "https://", 1), licence="arXiv (see the paper's licence)",
                         author=authors, year=(e.findtext("a:published", "", ns) or "")[:4],
                         about=_about(e.findtext("a:summary", "", ns))))
    return out[:limit]


_GUTEN_PICK = [("application/epub+zip", ".epub"), ("application/x-mobipocket-ebook", ".mobi"),
               ("application/pdf", ".pdf"), ("text/plain; charset=utf-8", ".txt"), ("text/plain", ".txt")]


def _gutenberg_opds(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    """Project Gutenberg's own catalogue for reading apps (OPDS) – used when the Gutendex index is too slow."""
    net.call_timeout = 12
    raw = net.get("https://www.gutenberg.org/ebooks/search.opds/", {"query": _plain_words(q)})
    root = safe_xml(raw)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out, seen = [], set()
    for e in root.findall("a:entry", ns):
        hrefs = [e.findtext("a:id", "", ns)] + [ln.get("href") or "" for ln in e.findall("a:link", ns)]
        m = next((re.search(r"/ebooks/(\d{1,7})(?:\.opds|/|$)", h) for h in hrefs
                  if re.search(r"/ebooks/(\d{1,7})(?:\.opds|/|$)", h)), None)
        if not m or m.group(1) in seen:
            continue                                      # (sorting / navigation entries have no book number)
        bid = int(m.group(1))
        seen.add(m.group(1))
        title = clean_text(e.findtext("a:title", "", ns) or "book")
        author = clean_text(e.findtext("a:author/a:name", "", ns) or e.findtext("a:content", "", ns), 120)
        for ext, url in ((".epub", f"https://www.gutenberg.org/ebooks/{bid}.epub3.images"),
                         (".txt", f"https://www.gutenberg.org/ebooks/{bid}.txt.utf-8")):
            if _wanted(ext, exts):
                out.append(Found(title=title, url=url, name=safe_name(title, ext), ext=ext, source="Project Gutenberg",
                                 page=f"https://www.gutenberg.org/ebooks/{bid}",
                                 licence="Public domain in the USA – check your country", author=author,
                                 thumb=f"https://www.gutenberg.org/cache/epub/{bid}/pg{bid}.cover.medium.jpg"))
                break
        if len(out) >= limit:
            break
    return out


def _gutenberg(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    if kind not in ("any", "ebooks", "documents"):
        return []
    net.call_timeout = 8
    lang = getattr(net, "language", "")
    try:
        data = net.json("https://gutendex.com/books",
                        {"search": q, **({"languages": _LANG_CODES[lang][0]} if lang in _LANG_CODES else {})})
    except (httpx.TimeoutException, httpx.HTTPError, RuntimeError, ValueError):
        return _gutenberg_opds(net, q, kind, exts, limit)      # Gutendex is often slow – Gutenberg's own catalogue
    out = []
    for b in (data.get("results") or [])[:limit]:
        if b.get("copyright") is not False:
            continue                                      # only books free of copyright
        fm = b.get("formats") or {}
        title = clean_text(b.get("title") or "book")
        author = ", ".join(clean_text(a.get("name"), 60) for a in (b.get("authors") or [])[:2])
        for mime, ext in _GUTEN_PICK:
            url = fm.get(mime)
            if url and _wanted(ext, exts) and not str(url).endswith(".zip"):
                out.append(Found(title=title, url=str(url), name=safe_name(title, ext), ext=ext,
                                 source="Project Gutenberg",
                                 page=f"https://www.gutenberg.org/ebooks/{int(b.get('id') or 0)}",
                                 mime=mime, licence="Public domain (USA)", author=author,
                                 thumb=str(fm.get("image/jpeg") or ""), language=language_name(b.get("languages")),
                                 about=_about((b.get("summaries") or [""])[0] if isinstance(b.get("summaries"), list)
                                              else "", b.get("subjects"), b.get("bookshelves"))))
                break
    return out[:limit]


# ------------------------------------------------------------------ more free sources (Phase 41)
def _zenodo(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    """Zenodo (CERN): open papers, datasets, software, images, audio and video – each with a DOI."""
    if kind == "programs":
        return []                                         # it isn't a place for Windows installers
    data = net.json("https://zenodo.org/api/records",
                    {"q": _plain_words(q), "size": str(min(25, limit)), "sort": "bestmatch"})
    out: list[Found] = []
    for hit in ((data.get("hits") or {}).get("hits") or []):
        md = hit.get("metadata") or {}
        title = clean_text(md.get("title") or "record")
        authors = ", ".join(clean_text(c.get("name") or "", 60) for c in (md.get("creators") or [])[:3])
        year = str(md.get("publication_date") or "")[:4]
        lic = md.get("license")
        lic = lic.get("id") if isinstance(lic, dict) else (lic if isinstance(lic, str) else "")
        doi = _doi_norm(str(hit.get("doi") or md.get("doi") or ""))
        page = str((hit.get("links") or {}).get("html") or hit.get("doi_url") or "")
        picked = 0
        for f in hit.get("files") or []:
            name = str(f.get("key") or "")
            ext = ext_of(name)
            if not name or not _wanted(ext, exts) or (not exts and ext in (".xml", ".json", ".md5", ".txt")):
                continue
            links = f.get("links") or {}
            url = str(links.get("self") or links.get("download") or "")
            if not url:
                continue
            try:
                size = int(f.get("size")) if f.get("size") else None
            except (TypeError, ValueError):
                size = None
            ck = str(f.get("checksum") or "")              # (Phase 105: "md5:…" – Zenodo's own)
            out.append(Found(title=title, url=url, name=safe_name(os.path.splitext(name)[0] or title, ext),
                             ext=ext, source="Zenodo", page=page, size=size,
                             checksum=ck.lower() if re.fullmatch(r"(md5|sha1|sha256):[0-9a-fA-F]+", ck) else "",
                             licence=clean_text(lic or "see the record", 40), author=authors, year=year, doi=doi,
                             language=language_name(md.get("language")),
                             about=_about(md.get("description"), md.get("keywords"))))
            picked += 1
            if picked >= 2:                               # at most two files per record (the main ones)
                break
        if len(out) >= limit:
            break
    return out[:limit]


_SE_CACHE: dict = {"at": 0.0, "entries": []}              # Standard Ebooks catalogue, refreshed about every 15 min


def _standard_ebooks(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    """Standard Ebooks: carefully typeset, public-domain eBooks (EPUB). Its whole catalogue is one small OPDS feed,
    fetched once and kept ~15 min, then the words are matched against it here (it has no search endpoint)."""
    if kind not in ("any", "ebooks", "documents") or not (exts is None or ".epub" in exts):
        return []
    now = time.monotonic()
    entries = _SE_CACHE["entries"]
    if not entries or now - _SE_CACHE["at"] > 900:
        net.call_timeout = 15
        raw = net.get("https://standardebooks.org/feeds/opds/all", limit=6 * 1024 * 1024)
        root = safe_xml(raw)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entries = []
        for e in root.findall("a:entry", ns):
            title = clean_text(e.findtext("a:title", "", ns) or "")
            author = clean_text(e.findtext("a:author/a:name", "", ns), 120)
            epub = next((ln.get("href") or "" for ln in e.findall("a:link", ns)
                         if "epub+zip" in (ln.get("type") or "") or (ln.get("href") or "").endswith(".epub")), "")
            page = next((ln.get("href") or "" for ln in e.findall("a:link", ns)
                         if (ln.get("type") or "").startswith("text/html")), "")
            if title and epub:
                entries.append((title, author, epub, page))
        if entries:
            _SE_CACHE["entries"], _SE_CACHE["at"] = entries, now
    out = []
    for title, author, epub, page in entries:
        if match_detail(q, title, author)[1] < WEAK:      # keep only the ones the words actually match
            continue
        url = epub if epub.startswith("http") else urljoin("https://standardebooks.org/", epub)
        out.append(Found(title=title, url=url, name=safe_name(title, ".epub"), ext=".epub",
                         source="Standard Ebooks",
                         page=(page if page.startswith("http") else urljoin("https://standardebooks.org/", page))
                         or "https://standardebooks.org/",
                         licence="Public domain (CC0 for this edition)", author=author,
                         language="English"))             # (Standard Ebooks publishes English books only)
    out.sort(key=lambda f: -match_detail(q, f.title, f.author)[0])
    return out[:limit]


def _core(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    """CORE: the largest aggregator of open-access research full texts (PDF). Needs a free key, which the search
    sets as an Authorization header before calling this (see `search`)."""
    if not _pdf_only(kind, exts):
        return []
    data = net.json("https://api.core.ac.uk/v3/search/works",
                    {"q": _plain_words(q), "limit": str(min(20, limit))})
    out = []
    for w in (data.get("results") or []):
        url = str(w.get("downloadUrl") or "")
        if not url:
            continue
        title = clean_text(w.get("title") or "paper")
        doi = _doi_norm(str(w.get("doi") or ""))
        out.append(Found(title=title, url=url, name=safe_name(title, ".pdf"), ext=".pdf", source="CORE",
                         page=(f"https://doi.org/{doi}" if doi else ""),
                         licence="open access",
                         author=", ".join(clean_text(a.get("name") or "", 60) for a in (w.get("authors") or [])[:3]),
                         year=str(w.get("yearPublished") or "")[:4], doi=doi,
                         language=language_name(w.get("language")), about=_about(w.get("abstract"))))
    return out[:limit]


# ------------------------------------------------------------------ identifiers, URL cleaning, citations (Phase 40)
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", re.I)
_HASH_RE = re.compile(r"\b([a-f0-9]{32}|[a-f0-9]{40}|[a-f0-9]{64})\b", re.I)
_HASH_NAME = {32: "md5", 40: "sha1", 64: "sha256"}
# query parameters that only track you – safe to drop from any address (functional tokens are never in this list)
_TRACK = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id", "utm_name",
          "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ref_src", "spm", "_hsenc",
          "_hsmi", "yclid", "wt_mc", "cmpid", "ga_source", "scrlybrkr", "_ga"}


def _doi_norm(s: str) -> str:
    """The bare DOI from a DOI, a "doi:…" or a https://doi.org/… address; "" when there isn't one."""
    s = str(s or "").strip()
    s = re.sub(r"^\s*doi:\s*", "", s, flags=re.I)
    s = re.sub(r"^https?://(dx\.)?doi\.org/", "", s, flags=re.I)
    m = _DOI_RE.search(s)
    return m.group(0).rstrip(".").lower() if m else ""


def _isbn_norm(s: str) -> str:
    """A valid ISBN-10 or ISBN-13 (digits only, no hyphens), or "" – the check digit must be right so ordinary
    numbers aren't mistaken for one."""
    raw = re.sub(r"[^0-9Xx]", "", re.sub(r"^\s*isbn[:\s-]*", "", str(s or ""), flags=re.I))
    if len(raw) == 13 and raw.isdigit() and raw[:3] in ("978", "979"):
        if (10 - sum((1 if i % 2 == 0 else 3) * int(d) for i, d in enumerate(raw[:12])) % 10) % 10 == int(raw[12]):
            return raw
    if len(raw) == 10:
        body, chk = raw[:9], raw[9].upper()
        if body.isdigit():
            total = sum((10 - i) * int(d) for i, d in enumerate(body)) + (10 if chk == "X" else int(chk) if chk.isdigit() else -99)
            if total % 11 == 0:
                return raw.upper()
    return ""


def detect_identifier(text: str) -> tuple[str, str] | None:
    """If the whole search is really one exact identifier, which kind and its value: ("doi"|"isbn"|<hash>, value).
    Only when the identifier is the search itself, so a title that happens to contain a number isn't caught."""
    t = (text or "").strip()
    doi = _doi_norm(t)
    if doi and len(re.sub(r"\s", "", t)) - len(doi) <= len("https://doi.org/") + 5:
        return "doi", doi
    isbn = _isbn_norm(t)
    if isbn and len(re.sub(r"[^0-9Xx]", "", t)) <= 17:
        return "isbn", isbn
    m = _HASH_RE.fullmatch(t) or (_HASH_RE.match(t) if re.fullmatch(r"[a-f0-9]{32,64}", t, re.I) else None)
    if m:
        return _HASH_NAME.get(len(m.group(1)), "hash"), m.group(1).lower()
    return None


def _clean_url(url: str) -> str:
    """The same address with only tracking parameters removed (utm_*, fbclid…). Functional tokens are kept, so a
    signed download link still works."""
    try:
        p = urlparse(url)
        if not p.query:
            return url
        kept = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                if k.lower() not in _TRACK and not k.lower().startswith("utm_")]
        return urlunparse(p._replace(query=urlencode(kept)))
    except ValueError:
        return url


def _wayback(net: "Net", url: str) -> str:
    """The Internet Archive's saved copy of a dead link (the file itself, not the wrapped page), or ""."""
    try:
        data = net.json("https://archive.org/wayback/available", {"url": url})
    except Exception:  # noqa: BLE001
        return ""
    snap = ((data or {}).get("archived_snapshots") or {}).get("closest") or {}
    u = str(snap.get("url") or "")
    if snap.get("available") and u:
        u = u.replace("http://", "https://", 1)
        u = re.sub(r"(/web/\d+)/", r"\1id_/", u, count=1)      # id_ = the original bytes, not the archive's frame
        if safe_link(u)[0] and u.startswith("https://"):
            return u
    return ""


def _authors_list(author: str) -> list[str]:
    return [a.strip() for a in re.split(r"[,;]| and ", author or "") if a.strip()][:20]


def _year_num(y) -> int:
    m = re.search(r"\d{4}", str(y or ""))
    return int(m.group()) if m else 0


def _lic_rank(lic: str) -> int:
    """A rough "how freely can I use it" score, for ranking: clearer, freer licences first."""
    low = (lic or "").lower()
    if any(w in low for w in ("public domain", "cc0", "cc-0", "pdm")):
        return 3
    if "cc" in low or "creative commons" in low:
        return 2
    if "open" in low or any(w in low for w in ("mit", "gpl", "apache", "bsd")):
        return 1
    return 0


def citation(f: "Found", style: str = "bibtex") -> str:
    """A ready-to-paste citation for a found paper or book. style: "bibtex" or "apa"."""
    authors = _authors_list(f.author)
    year = (f.year or "n.d.")
    title = clean_text(f.title, 300)
    src = clean_text(f.source, 80)
    doi = f.doi or ""
    if style == "apa":
        if len(authors) > 1:
            who = ", ".join(authors[:-1]) + ", & " + authors[-1]
        else:
            who = authors[0] if authors else src
        tail = f" https://doi.org/{doi}" if doi else (f" {f.page or f.url}" if (f.page or f.url) else "")
        isbn = f" ISBN {f.isbn}." if f.isbn else ""
        return f"{who} ({year}). {title}. {src}.{isbn}{tail}".strip()
    # BibTeX
    kind = "book" if f.ext in (".epub", ".mobi", ".azw") or f.isbn else "article"
    first = re.sub(r"[^A-Za-z]", "", (authors[0].split()[-1] if authors else src.split()[0] if src else "ref")).lower()
    key = f"{first or 'ref'}{re.sub(r'[^0-9]', '', year) or 'nd'}"
    rows = [f"  title = {{{title}}}"]
    if authors:
        rows.append("  author = {" + " and ".join(authors) + "}")
    if re.sub(r"[^0-9]", "", year):
        rows.append(f"  year = {{{re.sub(r'[^0-9]', '', year)}}}")
    if doi:
        rows.append(f"  doi = {{{doi}}}")
    if f.isbn:
        rows.append(f"  isbn = {{{f.isbn}}}")
    rows.append(f"  note = {{found via {src}}}")
    url = f.page or f.url
    if url:
        rows.append(f"  url = {{{url}}}")
    return f"@{kind}{{{key},\n" + ",\n".join(rows) + "\n}"


def _unpaywall(net: "Net", q: str, kind: str, exts, limit: int, email: str = "") -> list[Found]:
    """The free, legal copy of a paywalled paper, looked up by its DOI (Unpaywall). Works only when the search is
    a DOI and a contact e-mail is set (Unpaywall requires one)."""
    if not _pdf_only(kind, exts):
        return []
    ident = detect_identifier(q)
    if not ident or ident[0] != "doi":
        return []
    if not email:
        raise Refused("needs your contact e-mail (Details) – Unpaywall asks every app for one")
    data = net.json(f"https://api.unpaywall.org/v2/{quote(ident[1])}", {"email": email})
    if not isinstance(data, dict) or not data.get("doi"):
        return []
    title = clean_text(data.get("title") or "paper")
    authors = ", ".join(clean_text(f"{a.get('given', '')} {a.get('family', '')}".strip(), 60)
                        for a in (data.get("z_authors") or [])[:3] if isinstance(a, dict))
    year = str(data.get("year") or "")[:4]
    doi = _doi_norm(str(data.get("doi") or ""))
    out = []
    seen = set()
    for loc in [data.get("best_oa_location") or {}] + list(data.get("oa_locations") or []):
        if not isinstance(loc, dict):
            continue
        url = str(loc.get("url_for_pdf") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(Found(title=title, url=url, name=safe_name(title, ".pdf"), ext=".pdf", source="Unpaywall",
                         page=str(loc.get("url_for_landing_page") or data.get("doi_url") or ""),
                         licence=clean_text(loc.get("license") or "open access", 40), author=authors,
                         year=year, doi=doi, note=clean_text(loc.get("host_type") or "", 40)))
        if len(out) >= limit:
            break
    if len(out) > 1:                                   # one paper, several hosts: keep one, the rest as fallbacks
        out[0].alt = [f.url for f in out[1:]][:4]
        out = out[:1]
    return out


# ------------------------------------------------------------------ Phase 93: more free, legal sources
_WS_LANGS = {"Bengali": "bn", "Hindi": "hi", "Sanskrit": "sa", "Tamil": "ta", "Telugu": "te", "Kannada": "kn",
             "Malayalam": "ml", "Marathi": "mr", "Gujarati": "gu", "Punjabi": "pa", "Odia": "or", "Assamese": "as",
             "Urdu": "ur", "Nepali": "ne", "English": "en", "French": "fr", "German": "de", "Spanish": "es",
             "Italian": "it", "Portuguese": "pt", "Russian": "ru", "Chinese": "zh"}


def _wikisource(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    """Wikisource – books and texts out of copyright (or freely licensed), in many languages – Bengali and Hindi
    among them (the language you search in picks the Wikisource). Each work is fetched as an EPUB (or a PDF for
    "Documents") by Wikimedia's own WS Export service."""
    if kind not in ("any", "ebooks", "documents"):
        return []
    words = _plain_words(q)
    if not words:
        return []
    lang = getattr(net, "language", "")
    wiki = _WS_LANGS.get(lang, "en")
    if not lang and script_of(q) == "Bengali–Assamese":
        wiki = "bn"
    elif not lang and script_of(q) == "Devanagari":
        wiki = "hi"
    fmt, ext = ("pdf-a4", ".pdf") if kind == "documents" else ("epub", ".epub")
    if not _wanted(ext, exts):
        return []
    data = net.json(f"https://{wiki}.wikisource.org/w/api.php",
                    {"action": "query", "format": "json", "formatversion": "2", "list": "search",
                     "srsearch": words, "srnamespace": "0", "srlimit": str(min(20, limit * 2)),
                     "srprop": "snippet|size"})
    out = []
    for hit in (data.get("query") or {}).get("search") or []:
        title = str(hit.get("title") or "")
        if not title or "/" in title:                     # (a chapter of a work: the work itself is wanted)
            continue
        url = "https://ws-export.wmcloud.org/?" + urlencode({"format": fmt, "lang": wiki, "page": title})
        snippet = re.sub(r"<[^>]+>", "", str(hit.get("snippet") or ""))
        out.append(Found(title=clean_text(title), url=url, name=safe_name(title, ext), ext=ext,
                         source="Wikisource", page=f"https://{wiki}.wikisource.org/wiki/" + quote(title.replace(" ", "_")),
                         licence="Public domain / free licence (Wikisource)",
                         language=lang or {"bn": "Bengali", "hi": "Hindi"}.get(wiki, ""),
                         about=clean_text(snippet, 300), note=f"Made into {ext[1:].upper()} by Wikisource"))
        if len(out) >= limit:
            break
    return out


def _librivox(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    """LibriVox – public-domain books read aloud by volunteers (the whole book's MP3s in one .zip)."""
    if kind not in ("any", "audio"):
        return []
    words = _plain_words(q)
    if not words:
        return []
    books: list = []
    for params in ({"title": words, "format": "json", "limit": str(min(25, limit)), "extended": "0"},
                   {"author": words.split()[-1], "format": "json", "limit": str(min(25, limit)), "extended": "0"}):
        try:
            data = net.json("https://librivox.org/api/feed/audiobooks/", params)
        except Exception:  # noqa: BLE001 – (LibriVox answers "no books" with an error)
            continue
        books += [b for b in (data.get("books") or []) if isinstance(b, dict)]
        if len(books) >= limit:
            break
    out, seen = [], set()
    for b in books:
        url = str(b.get("url_zip_file") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        title = clean_text(b.get("title") or "")
        authors = ", ".join(clean_text(f"{a.get('first_name', '')} {a.get('last_name', '')}".strip())
                            for a in (b.get("authors") or []) if isinstance(a, dict))
        length = str(b.get("totaltime") or "")
        out.append(Found(title=title, url=url, name=safe_name(f"{title} (audiobook)", ".zip"), ext=".zip",
                         source="LibriVox", page=str(b.get("url_librivox") or ""), licence="Public domain",
                         author=authors, year=str(b.get("copyright_year") or "")[:4],
                         language=language_name(b.get("language") or ""),
                         about=_about(b.get("description")),
                         note="Audiobook – the MP3s in a .zip" + (f", {length} long" if length else "")))
    return out[:limit]


def _nasa(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    """NASA Image and Video Library – photos, videos and sound from NASA (public domain in the US; NASA's logo
    and people's likeness have rules of their own)."""
    media = {"any": "image,video,audio", "images": "image", "video": "video", "audio": "audio"}.get(kind)
    if not media:
        return []
    words = _plain_words(q)
    if not words:
        return []
    data = net.json("https://images-api.nasa.gov/search", {"q": words, "media_type": media,
                                                           "page_size": str(min(30, limit))})
    items = ((data.get("collection") or {}).get("items") or [])[:limit]

    def one(it):
        meta = (it.get("data") or [{}])[0]
        nid = str(meta.get("nasa_id") or "")
        mtype = str(meta.get("media_type") or "")
        links = it.get("links") or []
        thumb = next((str(lk.get("href") or "") for lk in links if lk.get("rel") == "preview"), "")
        files = net.json(str(it.get("href") or ""))           # (the item's files: ~orig, ~large, ~medium …)
        files = [str(f) for f in files if isinstance(f, str)]
        if mtype == "image":
            order = ("~orig.", "~large.", "~medium.")
        elif mtype == "video":
            order = ("~large.mp4", "~medium.mp4", "~orig.mp4", "~orig.mov")
        else:
            order = ("~orig.mp3", "~128k.mp3", "~orig.wav", "~orig.m4a")
        url = next((f for key in order for f in files if key in f and not f.endswith((".json", ".srt", ".vtt"))),
                   "")
        if not url:
            return []
        url = url.replace("http://", "https://", 1)
        ext = ext_of(url)
        if not _wanted(ext, exts):
            return []
        title = clean_text(meta.get("title") or nid)
        return [Found(title=title, url=url, name=safe_name(title, ext), ext=ext, source="NASA",
                      page="https://images.nasa.gov/details/" + quote(nid), licence="Public domain (NASA)",
                      author=clean_text(meta.get("photographer") or meta.get("center") or "", 80),
                      year=str(meta.get("date_created") or "")[:4], thumb=thumb,
                      about=_about(meta.get("description"), " ".join(map(str, (meta.get("keywords") or [])[:8]))))]
    out: list[Found] = []
    with cf.ThreadPoolExecutor(4) as pool:
        for got in pool.map(lambda d: _quiet(one, d), items):
            out += got
    return out[:limit]


_WIN_FIRST = re.compile(r"win|windows|x64|amd64|\.exe$|\.msi$|setup|portable", re.I)


def _github(net: Net, q: str, kind: str, exts, limit: int) -> list[Found]:
    """Phase 105: GitHub Releases – the files open-source projects publish (installers, portable programs, archives,
    fonts, data …), each with GitHub's own SHA-256 when it has one. The three best-matching projects are asked for
    their latest release. (GitHub lets an app without a key ask 60 times an hour – a search uses up to four.)"""
    if kind not in ("any", "programs", "archives", "documents"):
        return []
    words = _plain_words(q)
    if not words:
        return []
    data = net.json("https://api.github.com/search/repositories", {"q": words, "per_page": "5"})
    from .utils import DOWNLOADABLE_EXTS
    out: list[Found] = []
    for repo in (data.get("items") or [])[:3]:
        full = str(repo.get("full_name") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", full):
            continue
        try:
            rel = net.json(f"https://api.github.com/repos/{full}/releases/latest")
        except RuntimeError as e:
            if "404" in str(e):                            # (a project without releases)
                continue
            raise
        lic = repo.get("license") if isinstance(repo.get("license"), dict) else {}
        licence = clean_text(lic.get("spdx_id") or lic.get("name") or "see the project", 40)
        if licence == "NOASSERTION":
            licence = "see the project"
        tag = clean_text(rel.get("tag_name") or rel.get("name") or "", 40)
        assets = [a for a in rel.get("assets") or [] if isinstance(a, dict)]
        assets.sort(key=lambda a: (not _WIN_FIRST.search(str(a.get("name") or "")), -(a.get("download_count") or 0)))
        picked = 0
        for a in assets:
            name = str(a.get("name") or "")
            url = str(a.get("browser_download_url") or "")
            ext = ext_of(name)
            if not name or not url.startswith("https://github.com/") or not _wanted(ext, exts) or \
                    (not exts and ext not in DOWNLOADABLE_EXTS) or ext in (".sig", ".asc", ".sha256", ".txt"):
                continue
            digest = str(a.get("digest") or "")
            try:
                size = int(a.get("size")) if a.get("size") else None
            except (TypeError, ValueError):
                size = None
            title = clean_text(f"{repo.get('name') or full} {tag}".strip())
            out.append(Found(title=title, url=url, name=safe_name(os.path.splitext(name)[0], ext), ext=ext,
                             source="GitHub Releases", page=str(rel.get("html_url") or repo.get("html_url") or ""),
                             size=size, licence=licence, author=clean_text(full.split("/")[0], 60),
                             year=str(rel.get("published_at") or "")[:4],
                             checksum=digest.lower() if re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest) else "",
                             about=_about(repo.get("description"), " ".join(str(t) for t in (repo.get("topics") or [])[:8]))))
            picked += 1
            if picked >= 4:
                break
    return out[:limit]


SOURCES = {   # key: (label, function, what it is good for)
    "archive": ("Internet Archive", _internet_archive, "books, papers, audio, video, software, images"),
    "openlibrary": ("Open Library", _open_library, "free scanned books (and which ones you can borrow)"),
    "commons": ("Wikimedia Commons", _commons, "free pictures, sound, video, PDF"),
    "openverse": ("Openverse", _openverse, "openly licensed pictures and sound"),
    "openalex": ("OpenAlex", _openalex, "open-access research papers"),
    "unpaywall": ("Unpaywall", _unpaywall, "the free legal copy of a paper from its DOI"),
    "semanticscholar": ("Semantic Scholar", _semantic_scholar, "open-access research papers"),
    "core": ("CORE", _core, "the largest collection of open-access papers (needs a free key)"),
    "europepmc": ("Europe PMC", _europe_pmc, "open-access medical and life-science papers"),
    "oapen": ("OAPEN", _oapen, "open-access academic books"),
    "arxiv": ("arXiv", _arxiv, "research papers (physics, maths, computing…)"),
    "zenodo": ("Zenodo", _zenodo, "open papers, datasets, software and media (CERN) – each with a DOI"),
    "gutenberg": ("Project Gutenberg", _gutenberg, "public-domain eBooks"),
    "standardebooks": ("Standard Ebooks", _standard_ebooks, "carefully typeset public-domain eBooks (EPUB)"),
    "wikisource": ("Wikisource", _wikisource, "out-of-copyright books in many languages – Bengali, Hindi … (EPUB)"),
    "librivox": ("LibriVox", _librivox, "public-domain audiobooks read by volunteers"),
    "nasa": ("NASA", _nasa, "public-domain space photos, videos and sound"),
    "github": ("GitHub Releases", _github, "open-source programs and their files – with GitHub's checksum"),
}
KEY_SOURCES = {"core": "finder_core_key"}      # Phase 105: ticked only when its free key is in Details
START_OFF = {"core"}                           # built-in sources that don't start ticked (the personal list adds)
PERSONAL_KEYS: set[str] = set()                # Phase 105: sources from finder_personal.py (left out of a release)
try:                                           # Phase 105: the owner's personal-use sources – not in a public release
    from .finder_personal import PERSONAL, PERSONAL_OFF
except ImportError:                            # (a public release leaves the file out – everything else works)
    PERSONAL, PERSONAL_OFF = {}, set()
SOURCES.update(PERSONAL)
PERSONAL_KEYS = set(PERSONAL)
START_OFF |= set(PERSONAL_OFF)
DEFAULT_SOURCES = [k for k in SOURCES if k not in START_OFF]


# ------------------------------------------------------------------ how well a result matches the words
_STOP = {"the", "of", "and", "a", "an", "in", "on", "for", "to", "by", "with", "from", "at", "or", "is", "ed",
         "edn", "edition", "international", "intl", "revised", "vol", "volume", "part", "book", "books", "pdf",
         "free", "download", "new", "latest", "full", "complete", "version", "copy", "ebook", "file", "st", "nd",
         "rd", "th"}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def words_of(text: str) -> list[str]:
    return [w for w in re.findall(r"[^\W_]+", _norm(text)) if w not in _STOP and not re.fullmatch(r"\d+(st|nd|rd|th)", w)]


def _plural(w: str) -> str:
    """The singular of an English plural (legends → legend, studies → study); other words as they are."""
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ches", "shes", "sses", "xes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def _related(a: str, b: str) -> bool:
    """Two forms of one word ("surgical" ~ "surgery", "marketing" ~ "market"): a long shared beginning."""
    if len(a) < 6 or len(b) < 6:
        return False
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n >= max(4, int(0.55 * min(len(a), len(b))))


def _sound(w: str) -> str:
    """One spelling for the usual ways an Indian word is written in English letters (Phase 61): geeta/gita,
    bhagwat/bhagavat, shri/sri, krishnaa/krishna – long vowels, aspirates and doubled letters made plain."""
    if len(w) < 4 or not w.isascii():
        return w
    for a, b in (("ee", "i"), ("oo", "u"), ("aa", "a"), ("ii", "i"), ("uu", "u"), ("sh", "s"), ("ph", "f"),
                 ("w", "v"), ("bh", "b"), ("dh", "d"), ("th", "t"), ("gh", "g"), ("kh", "k"), ("jh", "j"),
                 ("chh", "c"), ("ch", "c"), ("ksh", "ks"), ("q", "k"), ("z", "j")):
        w = w.replace(a, b)
    w = re.sub(r"(.)\1+", r"\1", w)
    return w.rstrip("ah") or w


def match_detail(query: str, title: str, author: str = "", about: str = "") -> tuple[float, float, str]:
    """How well a result fits the search (Phase 33) – (score 0–1, share of your words found 0–1, why in words).

    100 % only for the title itself (your words, nothing else, in your order). Otherwise the score is built from
      · which of your words are in the title (a word in another form – surgical/surgery – counts 85 %; a word
        found only in the author counts 90 % – "rabindranath tagore poems" → Gitanjali by Tagore),
      · whether they stand together in your order ("legends … marketing" next to each other; "marketing legends"
        – the other way round – counts 75 %),
      · how much else the title is about (2 of your words in a 9-word title is a looser fit than in a 3-word one).
    Before Phase 33 every title holding all the words scored 100 %, wherever they stood – so "Step back in time
    and live the legend: experiential marketing…" was "100 %" for "legends in marketing". Words, not meaning:
    "League of Legends" (a game) still contains "legends" – telling them apart would need a language model.
    Phase 61: a word found only in the result's description / abstract / subjects (`about`) counts 80 % – the
    services search those (and full texts), and a book that is what you want often has another title; a word in
    another common spelling (geeta / gita) counts 85 %; one word written as two ("bhagavadgita" / "bhagavad gita")
    counts fully."""
    shown = {}
    for w in words_of(query):
        if len(w) > 1:
            shown.setdefault(_plural(w), w)                 # (the word as you typed it, for the explanation)
    qw = list(shown)
    tw = [_plural(w) for w in words_of(title) if len(w) > 1]
    aw = {_plural(w) for w in words_of(author) if len(w) > 1}
    bw = {_plural(w) for w in words_of(about[:4000]) if len(w) > 1} if about else set()
    if not qw:
        return 1.0, 1.0, ""
    if not tw and not aw and not bw:
        return 0.0, 0.0, "no title"
    if tw == qw or "".join(tw) == "".join(qw) and len(tw) != len(qw) and len("".join(tw)) >= 6:
        return 1.0, 1.0, "the title is exactly your words"
    joined_t = {tw[i] + tw[i + 1]: i for i in range(len(tw) - 1)}     # "bhagavad gita" read as "bhagavadgita"
    sounds_t = [_sound(t) for t in tw]
    pos: dict[str, list[int]] = {}
    credit = []
    in_about = False
    for n, q in enumerate(qw):
        exact = [i for i, t in enumerate(tw) if t == q]
        if not exact and q in joined_t:
            exact = [joined_t[q]]
        if not exact:                                      # "bhagavad gita" against a title's "bhagavadgita"
            for i, t in enumerate(tw):
                if (n + 1 < len(qw) and t == q + qw[n + 1]) or (n > 0 and t == qw[n - 1] + q):
                    exact = [i]
                    break
        near = [i for i, t in enumerate(tw) if t != q and (_related(q, t) or (len(q) >= 4 and _sound(q) == sounds_t[i]))]
        if exact:
            pos[q] = exact
            credit.append(1.0)
        elif near:
            pos[q] = near
            credit.append(0.85)
        elif q in aw or any(_related(q, a) for a in aw):
            credit.append(0.9)
        elif q in bw or (len(q) >= 4 and any(_sound(q) == _sound(b) for b in bw)):
            credit.append(0.8)
            in_about = True
        else:
            credit.append(0.0)
    cover = sum(credit) / len(qw)
    pairs = []
    for a, b in zip(qw, qw[1:]):
        if a not in pos or b not in pos:
            pairs.append(0.0)
            continue
        gaps = [j - i for i in pos[a] for j in pos[b]]
        if 1 in gaps or 0 in gaps:
            pairs.append(1.0)
        elif -1 in gaps:
            pairs.append(0.75)
        elif any(0 < g <= 3 for g in gaps):
            pairs.append(0.5)
        else:
            pairs.append(0.2 if any(g > 0 for g in gaps) else 0.1)
    together = sum(pairs) / len(pairs) if pairs else (1.0 if pos else 0.0)
    found_in_title = sum(1 for t in tw if t in pos or any(t in [tw[i] for i in v] for v in pos.values()))
    focus = min(1.0, found_in_title / len(tw)) if tw else 0.0
    score = round(min(0.99, cover * (0.62 + 0.23 * together + 0.15 * focus)), 2)
    missing = [q for q, c in zip(qw, credit) if c == 0]
    if missing:
        why = f"{len(qw) - len(missing)} of your {len(qw)} words (missing: {', '.join(shown[m] for m in missing[:4])})"
    else:
        why = "all your words"
    if len(qw) > 1 and pos:
        why += ("; together, in your order" if together >= 0.99 else
                "; together" if together >= 0.7 else "; close together" if together >= 0.45 else
                "; far apart in the title")
    if tw and any(c == 0.9 for c in credit):
        why += "; partly in the author's name"
    if in_about:
        why += ("; found in its description / subjects, not in the title" if not pos else
                "; partly in its description / subjects")
    other = len(tw) - found_in_title
    if other > 0 and pos:
        why += f"; the title has {other} other word{'s' if other != 1 else ''}"
    return score, round(cover, 2), why


def match_score(query: str, title: str, author: str = "") -> float:
    return match_detail(query, title, author)[0]


def simpler_searches(text: str) -> list[str]:
    """Shorter searches that often find what a very exact one misses ("Sabiston Textbook of Surgery (22nd Ed.
    International Edition)" → "Sabiston Textbook of Surgery")."""
    q = clean_query(text)
    out = []
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", q)
    s = re.sub(r"\b\d{1,2}(st|nd|rd|th)?\s*(ed\.?|edn\.?|edition)\b", " ", s, flags=re.I)
    s = re.sub(r"\b(international|indian|revised|student|global|south asian?|asian|economy|low[- ]price)\s+"
               r"(edition|ed\.?)\b", " ", s, flags=re.I)
    s = re.sub(r"\b(97[89][- ]?)?\d{1,5}[- ]?\d{1,7}[- ]?\d{1,7}[- ]?[\dX]\b", " ", s)   # ISBNs
    s = re.sub(r"\b(filetype|ext|type):\S+", " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" .,;:-")
    if s and s.lower() != q.lower():
        out.append(s)
    sig = [w for w in re.findall(r"[^\W_]+", s or q) if _norm(w) not in _STOP]
    if len(sig) > 3:
        out.append(" ".join(sig[:3]))
    return [x for x in dict.fromkeys(out) if len(x) >= 3][:3]


# ------------------------------------------------------------------ legal places to look in the browser
# (name, address with {q} = the words and {ft} = " filetype:pdf" when a type is chosen, what, kinds or [] = all)
PLACES = [
    ("Open Library – borrow free", "https://openlibrary.org/search?q={q}&mode=everything",
     "read or borrow books online with a free account", ["any", "ebooks", "documents"]),
    ("Internet Archive – all items", "https://archive.org/search?query={q}",
     "everything, including books you can borrow", []),
    ("WorldCat – in a library near you", "https://search.worldcat.org/search?q={q}",
     "which libraries (college, city) have it", ["any", "ebooks", "documents", "papers"]),
    ("Google Books", "https://www.google.com/search?tbm=bks&q={q}", "preview pages, or buy the eBook",
     ["any", "ebooks", "documents"]),
    ("Google Scholar", "https://scholar.google.com/scholar?q={q}", "papers – [PDF] links are free copies",
     ["any", "papers", "documents"]),
    ("PubMed", "https://pubmed.ncbi.nlm.nih.gov/?term={q}", "medicine – look for 'Free full text'",
     ["any", "papers", "documents"]),
    ("DOAB – open-access books", "https://directory.doabooks.org/discover?query={q}", "free academic books",
     ["any", "ebooks", "documents"]),
    ("Wikisource – free source texts", "https://en.wikisource.org/w/index.php?search={q}",
     "out-of-copyright books, documents and translations", ["any", "ebooks", "documents"]),
    ("Marginalia – the small, non-commercial web", "https://search.marginalia.nu/search?query={q}",
     "indie sites and old-web pages the big engines miss", []),
    ("Smithsonian Open Access", "https://www.si.edu/search?edan_q={q}",
     "millions of free-to-use (CC0) museum images and records", ["any", "images", "documents"]),
    ("NASA Image and Video Library", "https://images.nasa.gov/search?q={q}",
     "public-domain space images and video", ["any", "images", "video"]),
    ("NCERT textbooks", "https://ncert.nic.in/textbook.php",
     "India's school textbooks, free to download – choose the class and subject there", ["any", "ebooks", "documents"]),
    ("National Digital Library of India", "https://www.ndl.gov.in/",
     "books, papers, lectures – free with a free account (search there)", ["any", "ebooks", "documents", "papers"]),
    ("Shodhganga – Indian theses", "https://shodhganga.inflibnet.ac.in/",
     "PhD theses of Indian universities, open access (search there)", ["any", "papers", "documents"]),
    ("Internet Archive – feature films", "https://archive.org/details/feature_films?query={q}",
     "public-domain films", ["any", "video"]),
    ("Free Music Archive", "https://freemusicarchive.org/search?quicksearch={q}",
     "free music under Creative Commons – check each track's licence", ["any", "audio"]),
    ("Jamendo Music", "https://www.jamendo.com/search?q={q}",
     "independent music, free to listen and download for personal use", ["any", "audio"]),
    ("Google – files on the web", "https://www.google.com/search?q={q}{ft}",
     "the whole web – check each website before you trust a file", []),
]


def fill(template: str, q: str, kind: str = "any") -> str:
    """A search address with the words put in safely (URL-encoded, only where {q} / {ft} stand); the website
    itself can never be changed by the words."""
    ext = _MAIN_EXT.get(kind, "")
    out = template.replace("{q}", quote_plus(q)).replace("{ft}", quote_plus(f" filetype:{ext}") if ext else "")
    if (urlparse(out).hostname or "") != (urlparse(template.replace("{q}", "x").replace("{ft}", "")).hostname or ""):
        raise Refused("refused: the search words changed the website")
    return out


def places_for(q: str, kind: str, extra: list | None = None) -> list[tuple[str, str, str]]:
    out = []
    for name, tpl, what, kinds in list(PLACES) + list(extra or []):
        if kinds and kind not in kinds:
            continue
        try:
            url = fill(tpl, q, kind)
        except Refused:
            continue
        if safe_link(url)[0] and url.startswith("https://"):
            out.append((name, url, what))
    return out


# ------------------------------------------------------------------ your own sources (Phase 30)
SOURCE_KINDS = ("searxng", "site", "browser")     # SearXNG server · a website's search (fetched) · browser link


def check_source(src: dict) -> tuple[bool, str, dict]:
    """Validate a source you add (or one that comes from the signed list). Returns (ok, why, cleaned)."""
    if not isinstance(src, dict):
        return False, "not a source", {}
    kind = src.get("kind")
    name = clean_text(src.get("name") or "", 40)
    url = str(src.get("url") or "").strip()
    lan = bool(src.get("lan"))
    if kind not in SOURCE_KINDS:
        return False, "unknown kind of source", {}
    if not name:
        return False, "give it a name", {}
    if len(url) > 500 or re.search(r"[\s\x00-\x1f\x7f\\]", url):
        return False, "the address is too long or has spaces", {}
    test = url.replace("{q}", "test").replace("{ft}", "")
    try:
        u = urlparse(test)
        host = (u.hostname or "").lower()
        _ = u.port
    except ValueError:
        return False, "not a proper address", {}
    if kind in ("site", "browser") and "{q}" not in url:
        return False, "the address must contain {q} where the search words go", {}
    if "{q}" in (u.netloc + urlparse(url).netloc) or "{" in urlparse(url.split("?")[0]).netloc:
        return False, "{q} can't be part of the website's name", {}
    if u.scheme not in ("http", "https") or not host or u.username or u.password or "@" in u.netloc:
        return False, "the address must be a normal http(s) web address", {}
    if kind == "browser":
        lan = False
    public_ok = safe_link(test)[0]
    if not public_ok and not lan:
        return False, "it points to this PC or your own network – tick 'on my own network' if that is intended", {}
    if u.scheme == "http" and not lan:
        return False, "a website on the internet must use https://", {}
    sid = re.sub(r"[^a-z0-9]+", "-", f"{kind}-{host}-{name}".lower()).strip("-")[:60]
    return True, "", {"id": str(src.get("id") or sid)[:60], "name": name, "kind": kind, "url": url, "lan": lan,
                      "on": bool(src.get("on", True)), "what": clean_text(src.get("what") or "", 120),
                      "auto": bool(src.get("auto")), "types": [t for t in (src.get("types") or []) if t in KIND_EXTS]}


def from_browser_address(address: str, word: str) -> str:
    """Turn the address of a search you did in your browser into a template: the word you searched for
    becomes {q} (only in the query part or the path, never the website's name)."""
    word = (word or "").strip()
    if not word:
        raise ValueError("type the word you searched for")
    u = urlparse(address.strip())
    enc = {word, quote_plus(word), quote(word)}
    q = [(k, "{q}" if v in enc or v == word else v) for k, v in parse_qsl(u.query, keep_blank_values=True)]
    path = u.path
    for e in enc:
        path = path.replace(e, "{q}")
    if not any(v == "{q}" for _k, v in q) and "{q}" not in path:
        raise ValueError(f"“{word}” isn't in that address – search the site for it first, then copy the address")
    query = urlencode(q, safe="{}")
    return urlunparse((u.scheme, u.netloc, path, "", query, ""))


def discover_site(address: str, settings=None, allow_lan: bool = False) -> dict:
    """Find a website's own search (OpenSearch description) from its address. Returns a source dict."""
    if "://" not in address:
        address = "https://" + address.strip()
    ok, why = safe_link(address, (urlparse(address).hostname or "") if allow_lan else "")
    if not ok:
        raise Refused(f"refused: the address {why}")
    net = Net(settings, allow_host=(urlparse(address).hostname or "") if allow_lan else "", timeout=10)
    try:
        body, ctype, final = net.fetch(address, limit=2 * 1024 * 1024)
        href = None
        from html.parser import HTMLParser

        class P(HTMLParser):
            def handle_starttag(self, tag, attrs):
                nonlocal href
                a = {k.lower(): (v or "") for k, v in attrs}
                if tag == "link" and "search" in a.get("rel", "").lower().split() and \
                        "opensearchdescription" in a.get("type", "").lower() and href is None:
                    href = a.get("href")
        P().feed(body[:2 * 1024 * 1024].decode("utf-8", "replace"))
        if not href:
            raise ValueError("this website doesn't describe its search for apps (no OpenSearch) – use "
                             "“paste a search address” instead")
        desc_url = urljoin(final, href)
        root = safe_xml(net.get(desc_url, limit=256 * 1024))
        ns = "{http://a9.com/-/spec/opensearch/1.1/}"
        name = clean_text(root.findtext(f"{ns}ShortName") or urlparse(final).hostname or "website", 40)
        best = None
        rank = {"application/rss+xml": 0, "application/atom+xml": 1, "text/html": 2}
        for u in root.findall(f"{ns}Url"):
            t = (u.get("type") or "").lower()
            tpl = u.get("template") or ""
            if t in rank and "{searchTerms}" in tpl and (best is None or rank[t] < best[0]):
                best = (rank[t], tpl)
        if not best:
            raise ValueError("the website's search description has no usable search address")
        tpl = best[1].replace("{searchTerms}", "{q}")
        tpl = re.sub(r"\{count\??\}", "20", tpl)
        tpl = re.sub(r"\{start(Index|Page)\??\}", "1", tpl)
        tpl = re.sub(r"\{[^{}q]*\?\}", "", tpl)
        if re.search(r"\{(?!q\})[^}]*\}", tpl):
            raise ValueError("the website's search needs settings this app doesn't know")
        tpl = urljoin(final, tpl)
        ok, why, src = check_source({"name": name, "kind": "site", "url": tpl, "lan": allow_lan})
        if not ok:
            raise ValueError(why)
        return src
    finally:
        net.close()


def _links_in(body: bytes, ctype: str, base: str) -> list[tuple[str, str]]:
    """(address, title) of the links in a search answer – RSS / Atom / JSON / HTML, never executed."""
    text_start = body[:200].lstrip().lower()
    out: list[tuple[str, str]] = []
    if "json" in ctype or text_start.startswith((b"{", b"[")):
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            data = None
        stack, seen = [data], 0
        while stack and seen < 20000:
            o = stack.pop()
            seen += 1
            if isinstance(o, dict):
                link = next((o[k] for k in ("url", "link", "href", "download", "download_url", "pdf_url", "file")
                             if isinstance(o.get(k), str)), None)
                if link:
                    out.append((link, str(o.get("title") or o.get("name") or "")))
                stack += [v for v in o.values() if isinstance(v, (dict, list))]
            elif isinstance(o, list):
                stack += o[:500]
    elif "xml" in ctype or text_start.startswith(b"<?xml") or b"<rss" in text_start or b"<feed" in text_start:
        root = safe_xml(body)
        for el in root.iter():
            tag = el.tag.split("}")[-1]
            if tag == "enclosure" and el.get("url"):
                out.append((el.get("url"), ""))
            elif tag == "link":
                href = el.get("href") or (el.text or "").strip()
                if href:
                    out.append((href, ""))
            elif tag in ("item", "entry"):
                t = next((c.text for c in el if c.tag.split("}")[-1] == "title"), "") or ""
                for c in el:
                    if c.tag.split("}")[-1] in ("link", "enclosure"):
                        h = c.get("url") or c.get("href") or (c.text or "").strip()
                        if h:
                            out.append((h, t))
    else:
        from .grabber import _LinkParser
        p = _LinkParser()
        p.feed(body.decode("utf-8", "replace"))
        base = urljoin(base, p.base) if p.base else base
        out = [(u, t) for u, _tag, t in p.found]
    return [(urljoin(base, u), clean_text(t, 200)) for u, t in out[:5000] if isinstance(u, str)]


def _custom(net: Net, src: dict, q: str, kind: str, exts, limit: int) -> list[Found]:
    from .utils import DOWNLOADABLE_EXTS
    if src["kind"] == "searxng":
        # Phase 105: the file type words for every kind (pictures: the server's own picture search)
        hint = (" filetype:" + WEB_EXTS[kind][0]) if kind in WEB_EXTS and kind not in ("any", "images") else ""
        params = {"q": q + hint, "format": "json", "safesearch": "1"}
        if kind == "images":
            params["categories"] = "images"
        data = net.json(src["url"].rstrip("/") + "/search", params)
        pairs = [(str(r.get("img_src") if kind == "images" and r.get("img_src") else r.get("url") or ""),
                  str(r.get("title") or ""),
                  str(r.get("thumbnail") or r.get("thumbnail_src") or r.get("img_src") or ""))
                 for r in data.get("results") or [] if isinstance(r, dict)]
        base = src["url"]
    else:
        body, ctype, base = net.fetch(fill(src["url"], q, kind))
        pairs = [(u, t, "") for u, t in _links_in(body, ctype.lower(), base)]
    out, seen = [], set()
    for url, title, thumb in pairs:
        ext = ext_of(url)
        if not ext or url in seen or not _wanted(ext, exts) or (not exts and ext not in DOWNLOADABLE_EXTS):
            continue                                     # only links that are files themselves
        seen.add(url)
        name = os.path.basename(urlparse(url).path) or "file"
        t = clean_text(title or os.path.splitext(name)[0])
        out.append(Found(title=t, url=url, name=safe_name(os.path.splitext(name)[0] or t, ext), ext=ext,
                         source=src["name"], page=base if src["kind"] == "site" else url,
                         licence="unknown – check the website", thumb=thumb))
    return out[:limit]


# ------------------------------------------------------------------ finding new sources by itself (Phase 30)
# The app's own list of sources is signed with Ed25519; only a list whose signature matches this key is used.
# The private key stays with the app's owner (scripts/sign_finder_catalog.py signs a new list).
CATALOG_KEY = "8eyqQjs9nm/9dvSEFGZS4U7nxdrpVQSm2OPx4ucGANE="
SEARX_LIST = "https://searx.space/data/instances.json"


def verify_catalog(data: bytes, sig_b64: str, key_b64: str = "") -> dict:
    """The catalogue, if its Ed25519 signature is right – else ValueError."""
    from Cryptodome.Signature import eddsa
    key = eddsa.import_public_key(base64.b64decode(key_b64 or CATALOG_KEY))
    try:
        eddsa.new(key, "rfc8032").verify(data, base64.b64decode(sig_b64.strip()))
    except (ValueError, TypeError):
        raise ValueError("the source list's signature doesn't match – ignored") from None
    cat = json.loads(data.decode("utf-8"))
    if not isinstance(cat, dict) or cat.get("v") != 1:
        raise ValueError("unknown source-list format")
    return cat


def _catalog_sources(cat: dict) -> list[dict]:
    out = []
    for s in (cat.get("sources") or [])[:200]:
        if not isinstance(s, dict):
            continue
        ok, _why, clean = check_source({**s, "lan": False, "on": s.get("kind") == "browser", "auto": True})
        if ok and clean["url"].startswith("https://"):                 # (links to open: shown; searches: off)
            out.append(clean)
    return out


def bundled_catalog() -> list[dict]:
    from .tools import resource_path
    try:
        p = resource_path("assets/finder_catalog.json")
        data = p.read_bytes()
        sig = (p.parent / "finder_catalog.json.sig").read_text(encoding="ascii")
        return _catalog_sources(verify_catalog(data, sig))
    except Exception as e:  # noqa: BLE001  (a missing or changed file: no extra sources)
        log.warning("finder: bundled source list not used (%s)", e)
        return []


def online_catalog(url: str, settings=None) -> list[dict]:
    if not url:
        return []
    net = Net(settings, timeout=10)
    try:
        data = net.get(url, limit=256 * 1024)
        sig = net.get(url + ".sig", limit=1024).decode("ascii", "replace")
    finally:
        net.close()
    return _catalog_sources(verify_catalog(data, sig))


def discover_searx(settings=None, stop: threading.Event | None = None, keep: int = 4) -> list[dict]:
    """Public SearXNG servers that let apps search (JSON switched on): taken from searx.space, then each one is
    tried with a harmless search; only those that answer properly are listed (switched off until you tick them)."""
    net = Net(settings, timeout=10, stop=stop)
    try:
        data = net.json(SEARX_LIST)
    finally:
        net.close()
    cands = []
    for url, info in (data.get("instances") or {}).items() if isinstance(data, dict) else []:
        if not isinstance(info, dict) or not isinstance(url, str) or not url.startswith("https://"):
            continue
        if info.get("network_type", "normal") != "normal" or (info.get("http") or {}).get("status_code", 200) != 200:
            continue
        median = (((info.get("timing") or {}).get("search") or {}).get("all") or {}).get("median") or 9
        cands.append((float(median) if isinstance(median, (int, float)) else 9.0, url.rstrip("/")))
    cands.sort()
    found = []
    for _t, url in cands[:15]:
        if stop is not None and stop.is_set() or len(found) >= keep:
            break
        ok, _why, src = check_source({"name": urlparse(url).hostname or url, "kind": "searxng", "url": url,
                                      "on": False, "auto": True, "what": "public SearXNG server (found automatically)"})
        if not ok:
            continue
        probe = Net(settings, timeout=6, stop=stop)
        try:
            ans = probe.json(url + "/search", {"q": "wikipedia", "format": "json"})
            if isinstance(ans, dict) and isinstance(ans.get("results"), list):
                found.append(src)
        except Exception:  # noqa: BLE001  (most public servers don't allow apps – skipped)
            pass
        finally:
            probe.close()
    return found


def test_searxng(src: dict, settings=None) -> tuple[bool, str]:
    """Phase 32: is this address really a SearXNG server that answers apps? (Checked before it is added, so a
    website that isn't one – or one with its JSON output off – isn't kept as a source that only ever says 403.)"""
    host = (urlparse(src["url"]).hostname or "") if src.get("lan") else ""
    net = Net(settings, allow_host=host, timeout=10)
    try:
        ans = net.json(src["url"].rstrip("/") + "/search", {"q": "wikipedia", "format": "json"})
    except RuntimeError as e:
        if "403" in str(e):
            return False, ("it refuses apps (403) – it isn't a SearXNG server, or its JSON output is switched off "
                           "(in settings.yml: search → formats: json)")
        return False, f"it didn't answer like a SearXNG server ({clean_text(str(e), 80)})"
    except Refused as e:
        return False, str(e)
    except (httpx.HTTPError, OSError, ValueError) as e:
        return False, f"it couldn't be reached or didn't answer in JSON ({e.__class__.__name__})"
    finally:
        net.close()
    if isinstance(ans, dict) and isinstance(ans.get("results"), list):
        return True, ""
    return False, "it answered, but not like a SearXNG server"


def refresh_found(settings, stop: threading.Event | None = None, force: bool = False) -> tuple[list[dict], list[str]]:
    """Look for new sources (at most once a week unless forced). Returns (all found sources, names of new ones)
    and stores them in the settings; nothing found before is switched on or off here."""
    now = time.time()
    if not force and (not getattr(settings, "finder_auto", True) or
                      now - float(getattr(settings, "finder_checked", 0) or 0) < AUTO_EVERY):
        return list(settings.finder_found or []), []
    fresh = bundled_catalog()
    for fn in (lambda: online_catalog(getattr(settings, "finder_catalog_url", ""), settings),
               lambda: discover_searx(settings, stop)):
        try:
            fresh += fn()
        except Exception as e:  # noqa: BLE001  (one way failing doesn't stop the others)
            log.info("finder: looking for sources: %s", e.__class__.__name__)
    old = {s.get("id"): s for s in settings.finder_found or [] if isinstance(s, dict)}
    merged, new = [], []
    for s in fresh:
        if s["id"] in old:
            s["on"] = bool(old[s["id"]].get("on"))
        else:
            new.append(s["name"])
        merged.append(s)
    settings.finder_found = merged[:50]
    settings.finder_checked = now
    return settings.finder_found, new


# ------------------------------------------------------------------ the search
def parse_query(text: str, kind: str = "any") -> tuple[str, str, set[str] | None]:
    """Keywords, kind and wanted extensions. "filetype:pdf" / "ext:epub" / "type:mp3" in the text pick the
    file type too (so choosing it in the list is optional)."""
    q = clean_query(text)
    picked = set()
    for m in re.finditer(r"\b(?:filetype|ext|type):\.?([a-z0-9]{1,10})\b", q, re.I):
        picked.add("." + m.group(1).lower())
    q = re.sub(r"\b(?:filetype|ext|type):\.?[a-z0-9]{1,10}\b", " ", q, flags=re.I)
    q = re.sub(r"\s+", " ", q).strip()
    exts = KIND_EXTS.get(kind) if kind in KIND_EXTS else None
    if picked:
        exts = picked
        if kind == "any":
            kind = next((k for k, _l, e in KINDS if e and picked <= e), "any")
    return q, kind, (set(exts) if exts else None)


def user_sources(settings) -> list[dict]:
    """Your own sources and the ones found automatically, cleaned again (settings.json may have been edited)."""
    out = []
    for s in list(getattr(settings, "finder_custom", []) or []) + list(getattr(settings, "finder_found", []) or []):
        ok, _why, clean = check_source(s)
        if ok:
            out.append(clean)
    return out


def _name_key(f: Found) -> str:
    """Phase 105: the file's name without case, spaces, punctuation or a "(1)" – with its size it finds the same
    file under two addresses."""
    base = os.path.splitext(f.name or os.path.basename(urlparse(f.url).path))[0]
    base = re.sub(r"\(\d+\)$", "", base.strip())
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", base).lower()) + (f.ext or "").lower()


def arrange(files: list[Found], language: str = "") -> list[Found]:
    """Tidy the addresses, merge the same file found in several places into one (same DOI, same ISBN, the same
    address – Phase 40 – or, Phase 105, the same name and the same exact size), keeping the others as fall-back
    addresses, and put the best first. Used for the finished list and for the list growing while sources answer."""
    for f in files:
        f.url = _clean_url(f.url)
        if f.page:
            f.page = _clean_url(f.page)
        f.alt = [_clean_url(u) for u in (f.alt or [])]
    merged: dict = {}
    unique = []
    for f in files:
        keys = [("doi", f.doi) if f.doi else (("isbn", f.isbn, f.ext) if f.isbn else ("url", f.url))]
        if f.size and f.size > 0:
            keys.append(("name+size", _name_key(f), f.size))
        keep = next((merged[k] for k in keys if k in merged), None)
        if keep is None:
            for k in keys:
                merged[k] = f
            unique.append(f)
            continue
        for k in keys:                                # a duplicate: fold its addresses into the one we keep
            merged.setdefault(k, keep)
        for u in [f.url] + list(f.alt or []):
            if u and u != keep.url and u not in keep.alt and len(keep.alt) < 4:
                keep.alt.append(u)
        keep.checksum = keep.checksum or f.checksum
        keep.torrent = keep.torrent or f.torrent
        if keep.earlier and not f.earlier:            # (found again now: no longer "from an earlier search")
            keep.earlier = False
    # best first: wanted files, strong matches, (Phase 105) the language you chose stated by the source, newer
    # year, clearer licence, encrypted link, then by source name
    unique.sort(key=lambda f: (f.risky, f.cover < WEAK, -f.match,
                               bool(language) and has_language(f, language) is not True, -_year_num(f.year),
                               -_lic_rank(f.licence), f.url.startswith("http://"), f.source))
    return unique


def search(text: str, kind: str = "any", sources: list[str] | None = None, settings=None, limit: int = 25,
           stop: threading.Event | None = None, language: str = "", on_found=None) -> SearchResult:
    """Ask every chosen source at the same time; one failing never stops the others. Phase 61: `language` (an
    English name from LANGUAGE_CHOICES, "" = any): the services that can are asked for books in it, results that
    state another language are left out (counted), results that state none stay – marked "not stated". Phase 105:
    `on_found(source, files)` is called (in the search's thread) as each source answers, so the list can grow
    while the slower ones are still busy."""
    started = time.monotonic()
    q, kind, exts = parse_query(text, kind)
    language = language if language in LANGUAGE_CHOICES else ""
    res = SearchResult(query=q, kind=kind, language=language)
    if len(q) < 2:
        res.problems["search"] = "type at least two letters"
        return res
    mine = {f"my:{s['id']}": s for s in user_sources(settings)} if settings is not None else {}
    wanted = [s for s in (sources if sources is not None else DEFAULT_SOURCES) if s in SOURCES or s in mine]
    # Phase 40: a pasted DOI / ISBN is an exact lookup – make sure the source that can do it exactly runs, even
    # if it wasn't ticked; a file hash can't be searched on open catalogues (it's only used to merge duplicates).
    ident = detect_identifier(text)
    if ident and ident[0] == "doi":
        wanted += [k for k in ("unpaywall", "openalex") if k not in wanted]
    elif ident and ident[0] == "isbn":
        wanted += [k for k in ("openlibrary", "archive") if k not in wanted]
    elif ident:
        res.problems["Search by hash"] = ("open catalogues can't look a file up by its hash – the hash is still "
                                           "used to merge the same file found twice")
    # Phase 40: search Bengali/Hindi words in English letters and the other Indian script too, so "গীতা" also
    # finds "Gita" and "गीता". Latin text is left as one query (guessing a native spelling is unreliable).
    queries = translit.query_variants(q) if getattr(settings, "finder_translit", True) else [q]
    extra_places = [(s["name"], s["url"], s.get("what") or "your link", s.get("types") or [])
                    for s in mine.values() if s["kind"] == "browser" and s.get("on")]
    borrow: list = []

    def run(key):
        if key in SOURCES:
            label, fn, _what = SOURCES[key]
            net = Net(settings, stop=stop, contact=key == "commons")     # your contact: only to Wikimedia
            net.language = language                                    # (Phase 61: sources that can filter by it)
            net.settings = settings                                    # (Phase 105: your SearXNG servers, proxy)
            try:
                if key == "unpaywall":                       # a DOI lookup – one call, the words aren't varied
                    email = getattr(settings, "finder_contact", "")
                    if not email and detect_identifier(q) and detect_identifier(q)[0] == "doi":
                        res.needs[label] = "add your contact e-mail in Details – Unpaywall requires one"
                        return label, []
                    return label, fn(net, q, kind, exts, limit, email)
                if key == "semanticscholar" and getattr(settings, "finder_s2_key", ""):
                    net.client.headers["x-api-key"] = clean_text(settings.finder_s2_key, 100)   # your own quota
                if key == "core":                            # Phase 41: CORE needs a free key of your own
                    ck = getattr(settings, "finder_core_key", "")
                    if not ck:
                        if _pdf_only(kind, exts):
                            res.needs[label] = "add a free CORE key in Details – core.ac.uk/services/api"
                        return label, []
                    net.client.headers["Authorization"] = f"Bearer {clean_text(ck, 120)}"   # sent only to CORE
                files: list = []
                for qq in queries:                           # Phase 40: the word in each script it was expanded to
                    if key == "openlibrary":
                        files += fn(net, qq, kind, exts, limit, borrow)
                    elif key == "commons" and not getattr(settings, "finder_contact", ""):
                        # Wikimedia refuses apps without a contact (403) – its pictures and sound are also in
                        # Openverse, which doesn't ask: searched there instead (Phase 33)
                        if kind in ("any", "documents", "papers", "ebooks", "video"):
                            res.needs[label] = ("its PDFs and videos need your contact (pictures and sound came "
                                                "through Openverse) – add one in Details")
                        files += _openverse(net, qq, kind, exts, limit, wikimedia=True)
                    else:
                        files += fn(net, qq, kind, exts, limit)
                return label, files
            finally:
                net.close()
        src = mine[key]
        if src["kind"] == "browser":
            return src["name"], []
        net = Net(settings, allow_host=(urlparse(src["url"]).hostname or "") if src["lan"] else "", stop=stop)
        try:
            files = []
            for qq in queries:
                files += _custom(net, src, qq, kind, exts, limit)
            return src["name"], files
        finally:
            net.close()

    labels = {k: (SOURCES[k][0] if k in SOURCES else mine[k]["name"]) for k in wanted}
    res.keys = {v: k for k, v in labels.items()}

    def timed(key):
        t0 = time.monotonic()
        try:
            return run(key)
        finally:
            res.timing[labels[key]] = round(time.monotonic() - t0, 1)

    with cf.ThreadPoolExecutor(max(1, min(12, len(wanted)))) as pool:
        futs = {pool.submit(timed, k): labels[k] for k in wanted}
        for fut in cf.as_completed(futs):
            label = futs[fut]
            try:
                _l, files = fut.result()
            except InterruptedError:
                res.problems[label] = "stopped"
                continue
            except Refused as e:
                res.problems[label] = str(e)
                continue
            except (httpx.TimeoutException, TimeoutError):
                res.problems[label] = "didn't answer in time"
                continue
            except httpx.HTTPError as e:
                res.problems[label] = f"couldn't be reached ({e.__class__.__name__})"
                continue
            except Exception as e:  # noqa: BLE001  (a source changed its answer…)
                msg = clean_text(str(e) or e.__class__.__name__, 120)
                key = res.keys.get(label, "")
                if msg.startswith("busy – ") and key in PERSONAL_KEYS:    # (Phase 105: in its own words)
                    res.busy[label] = msg[len("busy – "):]
                    continue
                if msg.startswith("busy"):                # a shared free service: not a fault of the app or yours
                    res.busy[label] = ("busy for everyone right now – try again in a minute" +
                                       ("; a free key of your own (Details) avoids this"
                                        if key == "semanticscholar" and not getattr(settings, "finder_s2_key", "")
                                        else ""))
                    continue
                if "403" in msg and key == "github":   # (Phase 105: its hourly allowance for apps without a key)
                    res.busy[label] = "GitHub's hourly allowance for apps is used up – try again in an hour"
                    continue
                if "403" in msg:
                    if key in mine and mine[key]["kind"] == "searxng":
                        res.retire.append(key)            # (switched off by the page – see Details)
                        msg = "refused (403) – it isn't a SearXNG server that lets apps search; switched off"
                    elif msg == WIKI_CONTACT:
                        msg = "refused (403) – Wikimedia asks apps for a contact: type yours in Details"
                    elif key == "commons":
                        msg = "refused (403) even with your contact – try again later"
                    elif key == "semanticscholar" and getattr(settings, "finder_s2_key", ""):
                        msg = "refused (403) – your Semantic Scholar key isn't accepted; check it in Details"
                    else:
                        msg = "refused (403) – it doesn't let apps search right now"
                res.problems[label] = msg
                continue
            # Phase 40: a source that answers with results that all have blank titles has most likely changed its
            # format (our reader broke), which is different from "nothing found" – say so instead of a silent list.
            if files and not any(clean_text(getattr(f, "title", "")).strip() for f in files):
                res.problems.setdefault(label, "its format may have changed – results came back without titles")
            kept = []
            for f in files:                           # every result is checked, whoever sent it
                if not safe_link(f.url)[0] or shadow_site(f.url) or shadow_site(f.page):
                    continue
                if f.page and not safe_link(f.page)[0]:
                    f.page = ""
                f.alt = [u for u in (f.alt or []) if isinstance(u, str) and len(u) <= 2000 and safe_link(u)[0]
                         and u != f.url][:4]
                f.thumb = f.thumb.replace("http://", "https://", 1) if f.thumb else ""
                if f.thumb and (len(f.thumb) > 2000 or not safe_link(f.thumb)[0]):
                    f.thumb = ""
                f.risky = is_risky(f.name) or is_risky(f.url)
                f.language = language_name(f.language) if f.language not in ("", "English") else f.language
                f.about = _about(f.about) if f.about else ""
                f.match, f.cover, f.why = match_detail(q, f.title, f.author, f.about)
                if language and has_language(f, language) is False:
                    res.other_language += 1                # (another language than the one you chose)
                    continue
                if f.url.startswith("http://"):
                    f.note = (f.note + " · " if f.note else "") + "unencrypted link (http)"
                kept.append(f)
            res.counts[label] = len(kept)
            res.files += kept
            if on_found is not None and kept:
                try:
                    on_found(label, [Found(**f.to_dict()) for f in kept])     # (copies: the list keeps its own)
                except Exception:  # noqa: BLE001  (showing early must never break the search)
                    log.debug("on_found failed", exc_info=True)
    res.files = arrange(res.files, language)
    res.borrow = [(clean_text(t, 120), u) for t, u in borrow if safe_link(u)[0] and match_detail(q, t)[1] >= WEAK][:8]
    if len(res.good) < 3:
        res.suggestions = simpler_searches(text)
    res.places = places_for(q, kind, extra_places)
    res.seconds = round(time.monotonic() - started, 1)
    return res


# ------------------------------------------------------------------ checking a file before it is downloaded
MAGIC = [((".pdf",), [(0, b"%PDF")]),
         ((".epub", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".zip", ".cbz", ".jar", ".apk", ".kmz"),
          [(0, b"PK\x03\x04"), (0, b"PK\x05\x06")]),
         ((".png",), [(0, b"\x89PNG")]), ((".jpg", ".jpeg", ".jpe", ".jfif"), [(0, b"\xff\xd8\xff")]),
         ((".gif",), [(0, b"GIF8")]), ((".webp",), [(8, b"WEBP")]), ((".wav",), [(8, b"WAVE")]),
         ((".avi",), [(8, b"AVI ")]), ((".tif", ".tiff"), [(0, b"II*\x00"), (0, b"MM\x00*")]),
         ((".mp3",), [(0, b"ID3"), (0, b"\xff\xfb"), (0, b"\xff\xf3"), (0, b"\xff\xf2"), (0, b"\xff\xfa")]),
         ((".ogg", ".oga", ".ogv", ".opus"), [(0, b"OggS")]), ((".flac",), [(0, b"fLaC")]),
         ((".mp4", ".m4a", ".m4v", ".mov", ".3gp"), [(4, b"ftyp")]),
         ((".webm", ".mkv", ".mka"), [(0, b"\x1a\x45\xdf\xa3")]), ((".djvu", ".djv"), [(0, b"AT&TFORM")]),
         ((".7z",), [(0, b"7z\xbc\xaf\x27\x1c")]), ((".rar",), [(0, b"Rar!")]), ((".gz", ".tgz"), [(0, b"\x1f\x8b")]),
         ((".doc", ".xls", ".ppt", ".msi"), [(0, b"\xd0\xcf\x11\xe0")]), ((".mobi", ".azw"), [(60, b"BOOKMOBI")]),
         ((".exe", ".dll", ".scr"), [(0, b"MZ")])]


def sniff(head: bytes, ext: str, content_type: str = "") -> tuple[str, str]:
    """('ok' | 'web page' | 'disguised' | 'mismatch' | 'unchecked', message) for the first bytes of a file."""
    h = head.lstrip()[:300].lower()
    if head[:2] == b"MZ" and ext not in (".exe", ".dll", ".scr", ".sys", ".com", ".cpl", ".msi"):
        return "disguised", "this is a Windows program pretending to be a " + (ext or "file")
    if h.startswith((b"<!doctype html", b"<html", b"<head", b"<?php")) or \
            ("text/html" in content_type.lower() and ext not in (".html", ".htm", ".txt", ".svg")):
        if ext not in (".html", ".htm"):
            return "web page", "the link opens a web page, not the file (it may need a login or a click there)"
    if ext == ".pdf" and b"%PDF-" in head[:1024]:
        return "ok", ""                               # (Phase 105: a PDF may start a little later – the PDF rule)
    for exts, sigs in MAGIC:
        if ext in exts:
            if any(head[off:off + len(sig)] == sig for off, sig in sigs):
                return "ok", ""
            return "mismatch", f"the file doesn't look like a {ext} file"
    return "unchecked", ""


def refused_why(status: int, url: str) -> str:
    """A website's "no" in plain words (Phase 32)."""
    host = urlparse(url).hostname or "the website"
    if status in (401, 403):
        return f"{host} doesn't let apps fetch this file (it answered {status}) – Open page shows it in your browser"
    if status == 404:
        return f"{host} doesn't have this file any more (404)"
    if status == 429:
        return f"{host} is busy (too many requests) – try again in a minute"
    return f"{host} answered {status}"


def peek(found: Found, settings=None) -> tuple[str, str, int | None, str, dict]:
    """Phase 105: the quick look at a result you can see in the list – its own address only (no other copies, no
    Wayback Machine – that is for the download), the first 2 KB, never more. (verdict, message, size, final address,
    {resumable, filename, ms})."""
    extra: dict = {}
    verdict, msg, size, final = _check_one(found.url, found.ext, settings, extra)
    return verdict, msg, size, final, extra


def check(found: Found, settings=None) -> tuple[str, str, int | None, str]:
    """Fetch the first 2 KB of a result (every hop: a public address, connected to exactly the address that was
    checked) and say whether it is what it claims to be. Returns (verdict, message, size if known, the final
    address – the download uses that one, so it doesn't follow the redirects again). Phase 32: fetched with the
    download's own headers, and when one address refuses, the same file's other addresses are tried."""
    first = None
    for url in [found.url] + list(found.alt or [])[:4]:
        got = _check_one(url, found.ext, settings)
        if got[0] in ("ok", "unchecked"):
            return got
        first = first or got
    # Phase 40: every address is dead – try the Internet Archive's saved copy of the original link, once.
    net = Net(settings, allow_http=True)
    try:
        snap = _wayback(net, found.url)
    except Exception:  # noqa: BLE001
        snap = ""
    finally:
        net.close()
    if snap:
        got = _check_one(snap, found.ext, settings)
        if got[0] in ("ok", "unchecked"):
            verdict, msg, size, final = got
            return verdict, (msg + " · " if msg else "") + "from the Internet Archive (Wayback Machine)", size, final
    return first


def _disposition_name(value: str) -> str:
    """The file name a website gives in Content-Disposition ("" when none) – a plain name, never a path."""
    m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", value or "")
    if m:
        from urllib.parse import unquote
        name = unquote(m.group(1).strip().strip('"'))
    else:
        m = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;]+)', value or "")
        name = (m.group(1) or m.group(2) or "").strip() if m else ""
    name = os.path.basename(name.replace("\\", "/"))
    return clean_text(name, 180) if name not in (".", "..") else ""


def _check_one(url: str, ext: str, settings=None, extra: dict | None = None) -> tuple[str, str, int | None, str]:
    """Phase 105: `extra` (a dict) gets what the answer also tells – "resumable" (the website sends parts of the
    file), "filename" (the name it gives the file) and "ms" (how long the first bytes took)."""
    started = time.monotonic()
    ok, why = safe_link(url)
    if not ok:
        return "refused", f"refused: the link {why}", None, ""
    net = Net(settings, allow_http=True, as_file=True)
    found = Found(title="", url=url, name="", ext=ext, source="")
    try:
        with net.client.stream("GET", found.url, headers={"Range": f"bytes=0-{SNIFF_BYTES - 1}"}) as r:
            if r.status_code >= 400:
                return "unreachable", refused_why(r.status_code, url), None, ""
            size = None
            m = re.search(r"/(\d+)$", r.headers.get("Content-Range", ""))
            if m:
                size = int(m.group(1))
            elif r.status_code == 200 and r.headers.get("Content-Length", "").isdigit():
                size = int(r.headers["Content-Length"])
            head = b""
            for chunk in r.iter_bytes():
                head += chunk
                if len(head) >= SNIFF_BYTES:
                    break                                # (the rest is never read – the connection closes here)
            if extra is not None:
                extra["resumable"] = r.status_code == 206 or r.headers.get("Accept-Ranges", "").lower() == "bytes"
                extra["filename"] = _disposition_name(r.headers.get("Content-Disposition", ""))
                extra["ms"] = int((time.monotonic() - started) * 1000)
            verdict, msg = sniff(head[:SNIFF_BYTES], found.ext, r.headers.get("Content-Type", ""))
            final = str(r.url)
            return verdict, msg, size, final if safe_link(final)[0] else found.url
    except Refused as e:
        return "refused", str(e), None, ""
    except (httpx.HTTPError, OSError) as e:
        return "unreachable", f"couldn't reach it ({e.__class__.__name__})", None, ""
    finally:
        net.close()


def describe(res: SearchResult, shown: int | None = None) -> str:
    good = len(res.good)
    parts = [f"{good} good match(es)" + (f", {len(res.files) - good} weak hidden" if len(res.files) > good and
                                          shown is not None and shown < len(res.files) else
                                          f" + {len(res.files) - good} weak" if len(res.files) > good else "")
             + f" in {res.seconds:g} s"]
    parts += [f"{k}: {v}" for k, v in sorted(res.counts.items()) if v]
    if res.problems:
        parts.append("not answered – " + "; ".join(f"{k}: {v}" for k, v in res.problems.items()))
    return " · ".join(parts)


def summary(res: SearchResult, shown: int) -> str:
    """The short line under the results (Phase 31) – the details of sources that didn't answer are behind a
    button (problems_text), instead of one long line."""
    good = len(res.good)
    text = f"{good} good match{'es' if good != 1 else ''}"
    weak = len(res.files) - good
    if weak > 0:
        text += f" · {weak} weak hidden" if shown < len(res.files) else f" · {weak} weak shown"
    if res.language:                                       # Phase 61
        unstated = sum(1 for f in res.files if not f.language)
        text += f" · in {res.language}" + (f" ({res.other_language} in other languages left out" +
                                           (f", {unstated} don't state theirs" if unstated else "") + ")"
                                           if res.other_language or unstated else "")
    return text + f" · {res.seconds:g} s · {sum(1 for v in res.counts.values() if v)} source(s) had results"


def problems_text(res: SearchResult) -> str:
    lines = [f"{k}: {v}" for k, v in sorted(res.counts.items()) if v]
    out = ("Results from:\n" + "\n".join(f"  • {x} file(s)" for x in lines)) if lines else "No source had results."
    for title, d in (("Busy right now (not a fault – they work again later)", res.busy),
                     ("You can get more from", res.needs), ("Didn't answer", res.problems)):
        if d:
            out += f"\n\n{title}:\n" + "\n".join(f"  • {k}: {v}" for k, v in sorted(d.items()))
    return out


# ------------------------------------------------------------------ previews (Phase 31)
PREVIEW_THUMB = 2 * 1024 * 1024        # a source's thumbnail
PREVIEW_PICTURE = 6 * 1024 * 1024      # a picture result is shown itself up to this size
PREVIEW_PDF_PART = 2 * 1024 * 1024     # the front page of a PDF is drawn from its first part…
PREVIEW_PDF_WHOLE = 10 * 1024 * 1024   # …or, if that isn't enough and the PDF is small, from all of it
PREVIEW_BOOK = 12 * 1024 * 1024        # an eBook (EPUB…) has to be read whole – only up to this size
PREVIEW_TIMEOUT = 40.0
PREVIEW_MEMORY_MB = 1536               # the helper drawing a page from the internet may use at most this
_PICTURES = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff"}


def preview_kind(f: Found) -> str:
    """'thumb' | 'picture' | 'page' | '' – what preview a result can have (the window shows a type icon for '')."""
    from .thumbs import DOC_TYPES
    if f.thumb:
        return "thumb"
    if f.ext in _PICTURES and (not f.size or f.size <= PREVIEW_PICTURE):
        return "picture"
    if f.ext == ".pdf" or (f.ext in DOC_TYPES and (not f.size or f.size <= PREVIEW_BOOK)):
        return "page"
    return ""


def preview(f: Found, settings=None, stop: threading.Event | None = None) -> tuple[bytes | None, str]:
    """A small PNG of a result and a word about what it is: (png or None, 'cover' / 'the picture' / 'page 1 of
    the PDF' / why there is none). Everything goes through the checked connections (Net)."""
    from . import thumbs
    kind = preview_kind(f)
    if not kind or not safe_link(f.url)[0]:
        return None, ""
    net = Net(settings, stop=stop, allow_http=True, timeout=TIMEOUT, as_file=True)
    try:
        if kind == "thumb":
            try:
                data, _c, _u = net.fetch(f.thumb, limit=PREVIEW_THUMB)
                return thumbs.image_png(data), "picture from " + f.source
            except InterruptedError:
                raise
            except Exception as e:  # noqa: BLE001  (no thumbnail after all – try the file itself)
                log.info("finder: thumbnail failed (%s)", e.__class__.__name__)
                f = Found(**{**f.to_dict(), "thumb": ""})
                kind = preview_kind(f)
                if not kind:
                    return None, ""
        why = ""
        for url in [f.url] + list(f.alt or [])[:4]:          # Phase 32: the same file's other addresses too
            try:
                return _preview_file(net, url, f, kind, stop)
            except (InterruptedError, Refused):
                raise
            except NoPreview as e:
                why = why or str(e)
            except (httpx.HTTPError, OSError, RuntimeError) as e:
                why = why or f"{urlparse(url).hostname or 'the website'} couldn't be reached ({e.__class__.__name__})"
        return None, why
    finally:
        net.close()


def _preview_file(net: Net, url: str, f: Found, kind: str, stop) -> tuple[bytes, str]:
    from . import thumbs
    if kind == "picture":
        got = net.head(url, PREVIEW_PICTURE)
        verdict, msg = sniff(got.data[:SNIFF_BYTES], f.ext, got.ctype)
        if verdict in ("web page", "disguised", "mismatch"):
            raise NoPreview(msg)
        if not got.whole:
            raise NoPreview("too big for a preview")
        return thumbs.image_png(got.data), "the picture itself"
    doc_type = thumbs.DOC_TYPES[f.ext]
    got = net.head(url, PREVIEW_PDF_PART if f.ext == ".pdf" else PREVIEW_BOOK)
    verdict, msg = sniff(got.data[:SNIFF_BYTES], f.ext, got.ctype)
    if verdict == "web page":
        raise NoPreview(f"{urlparse(url).hostname or 'the website'} shows a web page instead of the file (a login or "
                        "a \"are you human?\" check) – Open page shows it in your browser")
    if verdict in ("disguised", "mismatch"):
        raise NoPreview(msg)
    if f.ext != ".pdf" and not got.whole:
        raise NoPreview("too big for a preview")
    try:
        return _draw_first_page(got.data, f.ext, doc_type, got.whole, stop)
    except (InterruptedError, Refused):
        raise
    except Exception:  # noqa: BLE001  (page 1 wasn't in the first part)
        if got.whole or not got.ranged or not got.total or got.total > PREVIEW_PDF_WHOLE:
            raise NoPreview("page 1 isn't at the start of this big PDF – no preview without downloading it") \
                from None
    rest = net.head(got.url, got.total - len(got.data), start=len(got.data))   # a small PDF: the rest of it
    return _draw_first_page(got.data + rest.data, f.ext, doc_type, True, stop)


def _draw_first_page(data: bytes, ext: str, doc_type: str, whole: bool, stop) -> tuple[bytes, str]:
    """Page 1, drawn by the helper process (a hostile file can only hurt the helper, which has a time limit)."""
    import shutil
    import tempfile
    from . import pdf_jobs
    tmp = tempfile.mkdtemp(prefix="udp_prev_")
    try:
        src, out = os.path.join(tmp, "file" + ext), os.path.join(tmp, "page.png")
        with open(src, "wb") as fh:
            fh.write(data)
        info = pdf_jobs.run("first_page", stop=stop, timeout=PREVIEW_TIMEOUT, memory_mb=PREVIEW_MEMORY_MB,
                            path=src, out=out, kind=doc_type)
        with open(out, "rb") as fh:
            png = fh.read(PREVIEW_PICTURE)
        if png[:8] != b"\x89PNG\r\n\x1a\n":
            raise RuntimeError("no picture")
        pages = int((info or {}).get("pages") or 0)
        what = "page 1" + (f" of {pages}" if pages and whole else "") + ("" if whole else
                                                                         " (from the start of the file)")
        return png, what
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def size_text(f: Found) -> str:
    return human_size(f.size) if isinstance(f.size, int) and f.size > 0 else ""


if __name__ == "__main__":       # a live check on your PC:  python -m udp.finder "bhagavad gita" ebooks
    import sys
    r = search(sys.argv[1] if len(sys.argv) > 1 else "solar energy", sys.argv[2] if len(sys.argv) > 2 else "any")
    for f in r.files[:40]:
        print(f"{f.source:18} {f.ext:6} {size_text(f):>9} {int(f.match * 100):3d}%  {f.title[:60]}"
              f"  {'⚠ RISKY' if f.risky else ''}")
    print(describe(r))
    for s in r.suggestions:
        print("try:", s)
    for t, u in r.borrow:
        print("borrow free:", t, u)
