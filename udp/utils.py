"""Small helpers: filenames, categories, formatting, URL extraction."""
from __future__ import annotations

import contextlib
import mimetypes
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

# ----------------------------------------------------------------- the start
@contextlib.contextmanager
def leaving_out(*modules: str):
    """Phase 132: while a package is imported, optional modules it would load "just in case" count as not installed (the
    package has its own way on without them). For parts Rangvo never uses – they were read from the disk at every start.
    A module that is loaded already stays; afterwards all of them can be imported as usual."""
    out = [m for m in modules if m not in sys.modules]
    for m in out:
        sys.modules[m] = None
    try:
        yield
    finally:
        for m in out:
            if sys.modules.get(m, 0) is None:
                del sys.modules[m]


# ----------------------------------------------------------------- filenames
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_NAME = 180


# Phase 102 (the owner: "strip social-media noise like '36K views · 12K reactions |' and excessive hashtags from
# downloaded filenames while preserving Bengali/Hindi/English titles")
_STAT_WORDS = ("views", "view", "reactions", "reaction", "comments", "comment", "shares", "share", "likes", "like",
               "plays", "watching", "ভিউ", "ভিউস", "প্রতিক্রিয়া", "রিঅ্যাকশন", "মন্তব্য", "শেয়ার", "লাইক",
               "व्यूज़", "व्यूज", "व्यू", "प्रतिक्रियाएं", "प्रतिक्रियाएँ", "प्रतिक्रिया", "टिप्पणियां", "टिप्पणी",
               "शेयर", "लाइक")
_NUM = r"[\d০-৯०-९]+(?:[.,][\d০-৯०-९]+)?\s*(?:[KkMmBb]|হাজার|লাখ|লক্ষ|কোটি|हज़ार|हजार|लाख|करोड़)?"


def _is_stats(seg: str) -> bool:
    """ "36K views · 12K reactions", "১২ হাজার ভিউ · ৩ হাজার প্রতিক্রিয়া", "1.2M views" – counts and nothing else."""
    parts = [p.strip() for p in re.split(r"\s*[·•]\s*", seg.strip()) if p.strip()]
    if not parts:
        return False
    words = "|".join(re.escape(w) for w in _STAT_WORDS)
    return all(re.fullmatch(rf"{_NUM}\s+(?:{words})", p, re.I) for p in parts)


def tidy_title(title: str) -> str:
    """A video's title without the counts and tags social sites add: a leading "36K views · 12K reactions |" (and
    then the page's name after the last "|"), and a run of three or more hashtags. Words in any script stay; a
    title that is nothing but hashtags stays as it is."""
    t = (title or "").strip()
    if not t:
        return title
    segs = [x.strip() for x in t.split("|")]
    if len(segs) >= 2 and _is_stats(segs[0]):
        segs = segs[1:]
        if len(segs) >= 2:
            segs = segs[:-1]                          # ("stats | title | Page name" – Facebook's way)
    segs = [x for x in segs if x and not _is_stats(x)]
    t = " | ".join(segs)
    tags = re.findall(r"(?<!\w)#[^\s#]+", t)
    if len(tags) >= 3:
        rest = re.sub(r"(?<!\w)#[^\s#]+", " ", t)
        rest = re.sub(r"\s{2,}", " ", rest).strip(" |·-–—,")
        if rest:
            t = rest
    t = re.sub(r"\s{2,}", " ", t).strip(" |·")
    return t or title


def sanitize_filename(name: str, fallback: str = "download") -> str:
    """Make a filename safe on Windows (and everywhere else)."""
    name = unquote(name or "").strip()
    name = name.replace("/", "_").replace("\\", "_")
    name = _BAD_CHARS.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = fallback
    stem, ext = os.path.splitext(name)
    if stem.upper() in _WIN_RESERVED:
        stem = f"_{stem}"
    if len(ext) > 16:          # not a real extension
        stem, ext = stem + ext, ""
    if len(stem) + len(ext) > MAX_NAME:
        stem = stem[: MAX_NAME - len(ext)].rstrip(" .")
    return stem + ext


def parse_content_disposition(value: str | None) -> str | None:
    """Filename from a Content-Disposition header (supports RFC 5987 filename*=)."""
    if not value:
        return None
    m = re.search(r"filename\*\s*=\s*([^']*)'[^']*'([^;]+)", value, re.I)
    if m:
        enc = (m.group(1) or "utf-8").strip() or "utf-8"
        raw = m.group(2).strip().strip('"')
        try:
            return unquote(raw, encoding=enc, errors="replace")
        except LookupError:
            return unquote(raw)
    m = re.search(r'filename\s*=\s*"((?:[^"\\]|\\.)*)"', value, re.I)
    if m:
        return m.group(1).replace('\\"', '"')
    m = re.search(r"filename\s*=\s*([^;]+)", value, re.I)
    if m:
        return m.group(1).strip().strip("'\"")
    return None


def filename_from_url(url: str) -> str | None:
    path = urlparse(url).path
    base = unquote(os.path.basename(path.rstrip("/")))
    return base or None


def ext_for_content_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    ctype = content_type.split(";")[0].strip().lower()
    if ctype in ("application/octet-stream", "text/plain", ""):
        return "" if ctype != "text/plain" else ".txt"
    overrides = {"video/mp4": ".mp4", "audio/mpeg": ".mp3", "image/jpeg": ".jpg",
                 "application/zip": ".zip", "application/x-7z-compressed": ".7z",
                 "application/vnd.rar": ".rar", "application/x-rar-compressed": ".rar",
                 "text/html": ".html", "application/pdf": ".pdf"}
    return overrides.get(ctype) or mimetypes.guess_extension(ctype) or ""


def choose_filename(url: str, content_disposition: str | None = None,
                    content_type: str | None = None) -> str:
    """Best filename: Content-Disposition > URL path > 'download' + ext from type."""
    name = parse_content_disposition(content_disposition) or filename_from_url(url) or ""
    name = sanitize_filename(name, fallback="download")
    if not os.path.splitext(name)[1]:
        name += ext_for_content_type(content_type)
    return name


PART_EXT = ".udpart"


def unique_path(folder: str | os.PathLike, filename: str) -> Path:
    """folder/filename, or 'name (1).ext' ... if it (or its partial file) already exists."""
    folder = Path(folder)
    stem, ext = os.path.splitext(filename)
    candidate = folder / filename
    i = 1
    while candidate.exists() or Path(str(candidate) + PART_EXT).exists():
        candidate = folder / f"{stem} ({i}){ext}"
        i += 1
    return candidate


# ---------------------------------------------------------------- categories
CATEGORIES: dict[str, set[str]] = {
    "Video": {".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv", ".m4v", ".mpg",
              ".mpeg", ".3gp", ".ts", ".m2ts", ".vob"},
    "Music": {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma", ".alac",
              ".aiff", ".mka"},
    "Compressed": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".zst",
                   ".cab", ".iso"},
    "Programs": {".exe", ".msi", ".msix", ".apk", ".appx", ".dmg", ".deb", ".rpm", ".bat",
                 ".jar"},
    "eBooks": {".epub", ".mobi", ".azw", ".azw3", ".kfx", ".fb2", ".djvu", ".djv", ".cbz", ".cbr",
               ".cb7", ".lit", ".pdb", ".ibooks"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".rtf",
                  ".odt", ".ods", ".odp", ".csv", ".md", ".ps", ".tex", ".bib", ".ris"},
    "Torrents": {".torrent"},
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".tif", ".tiff",
               ".heic", ".heif", ".ico", ".avif", ".jxl", ".raw", ".cr2", ".nef", ".dng", ".psd"},
}
CATEGORY_NAMES = list(CATEGORIES) + ["Other"]


def category_for(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    for cat, exts in CATEGORIES.items():
        if ext in exts:
            return cat
    return "Other"


DOWNLOADABLE_EXTS = set().union(*CATEGORIES.values()) - {".html", ".md", ".txt", ".csv"}


# ---------------------------------------------------------------- formatting
def human_size(n: int | float | None) -> str:
    if n is None or n < 0:
        return "?"
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(n)
    i = 0
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        i += 1
    return f"{size:.0f} {units[i]}" if i == 0 else f"{size:.2f} {units[i]}"


def human_speed(bps: float | None) -> str:
    if not bps:
        return ""
    return human_size(bps) + "/s"


def human_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return ""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


# ------------------------------------------------------------------ URLs
_URL_RE = re.compile(
    r"""(?:https?|ftp)://[^\s<>"'`]+"""                                  # web links
    r"""|magnet:\?[^\s<>"'`]+"""                                        # magnet links
    r"""|file:///[^\s<>"'`]+?\.torrent\b"""                             # local .torrent file
    r"""|(?<![\w/.])(?:doi:\s?)?10\.\d{4,9}/[^\s"<>]+"""                  # bare DOI
    r"""|\barXiv:\s?\d{4}\.\d{4,5}(?:v\d+)?""", re.I)                     # arXiv id


def _normalise_found(raw: str) -> str:
    raw = raw.rstrip(".,;:!?)]}'\"")
    low = raw.lower()
    if low.startswith("arxiv:"):
        return "https://arxiv.org/abs/" + raw.split(":", 1)[1].strip()
    if low.startswith("doi:"):
        return "https://doi.org/" + raw.split(":", 1)[1].strip()
    if low.startswith("10."):
        return "https://doi.org/" + raw
    return raw


# Phase 62: a torrent's info hash on a line of its own – 40 hex characters or 32 base32 ones (BitTorrent v1),
# 64 hex characters (v2) – optionally after "btih:", "urn:btih:", "info hash:" or "infohash:".
_HASH_LINE = re.compile(r"^[ \t]*(?:(?:urn:)?bti?h:|info[ _-]?hash[ \t]*[:=]?)?[ \t]*"
                        r"([0-9a-f]{64}|[0-9a-f]{40}|[a-z2-7]{32})[ \t]*$", re.I | re.M)


def magnet_from_hash(text: str) -> str:
    """The magnet link for a bare info hash ("" if the text isn't one). The rest – the name, the files, where to
    get them – comes from the other computers sharing the torrent (DHT) once it starts. A 32-character code made
    only of hex digits is taken for an MD5 checksum, not a hash in base32."""
    m = _HASH_LINE.fullmatch((text or "").strip())
    if not m:
        return ""
    h = m.group(1)
    if len(h) == 32:
        if re.fullmatch(r"[0-9a-f]{32}", h, re.I):
            return ""                                     # (an MD5 checksum, not an info hash)
        return "magnet:?xt=urn:btih:" + h.upper()
    if len(h) == 64:
        return "magnet:?xt=urn:btmh:1220" + h.lower()     # (v2: the multihash of a SHA-256)
    return "magnet:?xt=urn:btih:" + h.lower()


def extract_urls(text: str, hashes: bool = True) -> list[str]:
    """All links in a block of text (http/https/ftp, magnet, .torrent files, DOIs, arXiv ids),
    de-duplicated, order kept. DOIs/arXiv ids become https links. Phase 62: `hashes` – a line that is only a
    torrent's info hash becomes its magnet link (off for text the app reads by itself, like the clipboard
    watcher: a checksum or a commit id copied somewhere isn't a download)."""
    seen: set[str] = set()
    found: list[tuple[int, str]] = []
    for m in _URL_RE.finditer(text or ""):
        found.append((m.start(), _normalise_found(m.group(0))))
    if hashes:
        for m in _HASH_LINE.finditer(text or ""):
            mag = magnet_from_hash(m.group(0))
            if mag:
                found.append((m.start(), mag))
    out: list[str] = []
    for _pos, url in sorted(found, key=lambda x: x[0]):
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def looks_like_file_url(url: str) -> bool:
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    return ext in DOWNLOADABLE_EXTS


# ------------------------------------------------------------------ sites (Phase 26)
# Endings under which anybody can register a name ("public suffixes" with two parts). A cookie must never be
# scoped to one of these – e.g. ".co.in" would send an irctc.co.in login to every other .co.in site.
_TWO_PART_SUFFIXES = {
    "co.in", "net.in", "org.in", "gov.in", "ac.in", "edu.in", "res.in", "nic.in", "gen.in", "firm.in", "ind.in",
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "ltd.uk", "plc.uk", "net.uk", "sch.uk", "nhs.uk",
    "com.au", "net.au", "org.au", "edu.au", "gov.au", "co.nz", "org.nz", "govt.nz", "ac.nz",
    "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp", "co.kr", "or.kr", "ac.kr", "go.kr",
    "com.br", "net.br", "org.br", "gov.br", "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
    "com.hk", "com.tw", "com.sg", "edu.sg", "gov.sg", "com.my", "com.pk", "edu.pk", "gov.pk",
    "com.bd", "edu.bd", "gov.bd", "com.np", "com.lk", "com.mx", "com.ar", "com.tr", "com.ua", "com.ru",
    "co.za", "org.za", "gov.za", "ac.za", "co.id", "or.id", "ac.id", "co.th", "ac.th", "com.vn", "com.ph",
    "com.eg", "com.sa", "com.ng", "co.ke", "co.il", "ac.il", "com.co", "com.pe", "com.pl", "co.at",
    "github.io", "gitlab.io", "blogspot.com", "herokuapp.com", "appspot.com", "pages.dev", "netlify.app",
    "vercel.app", "web.app", "firebaseapp.com", "azurewebsites.net", "cloudfront.net", "s3.amazonaws.com",
}


def host_of(url: str) -> str:
    try:
        return (urlparse(url or "").hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def site_key(host_or_url: str) -> str:
    """The registrable site of a host ("www.irctc.co.in" -> "irctc.co.in", "cdn.example.com" -> "example.com").
    IP addresses and one-word hosts (localhost) are their own site."""
    host = host_of(host_or_url) if "://" in (host_or_url or "") else (host_or_url or "").lower().rstrip(".")
    if not host:
        return ""
    import ipaddress
    try:
        ipaddress.ip_address(host.strip("[]"))
        return host
    except ValueError:
        pass
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    if ".".join(parts[-2:]) in _TWO_PART_SUFFIXES:
        return ".".join(parts[-3:])
    if len(parts) >= 3 and ".".join(parts[-3:]) in _TWO_PART_SUFFIXES:     # e.g. s3.amazonaws.com
        return ".".join(parts[-4:]) if len(parts) >= 4 else host
    return ".".join(parts[-2:])


def same_site(a: str, b: str) -> bool:
    """Do two addresses belong to the same website (so a login for one may go to the other)?"""
    ka, kb = site_key(a), site_key(b)
    return bool(ka) and ka == kb


def redact_url(url: str) -> str:
    """A link for the log: no user name/password and no query (signed links carry their keys there)."""
    try:
        p = urlparse(url or "")
    except ValueError:
        return "(bad link)"
    if not p.scheme or not p.netloc:
        return (url or "")[:120]
    host = p.hostname or ""
    if p.port:
        host += f":{p.port}"
    return f"{p.scheme}://{host}{p.path[:200]}" + ("?…" if p.query else "")
