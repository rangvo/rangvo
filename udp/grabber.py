"""Link grabber (JDownloader-style): paste a page URL or a block of text and get every
downloadable file / video on it, with names and sizes, then pick what to download."""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import logging
import os
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import unquote, urldefrag, urljoin, urlparse

import httpx

from .config import Settings
from .engine.http_engine import DownloadError, add_cookies, build_client, probe
from .detect import is_stream_url
from .engine.gallery_engine import is_gallery_url
from .engine.media_engine import BROWSER_HEADERS, get_info, is_media_url
from .engine.torrent_engine import is_torrent_link
from .resolvers import doi_of
from .models import Kind
from .utils import (DOWNLOADABLE_EXTS, category_for, extract_urls, filename_from_url,
                    looks_like_file_url, sanitize_filename)

log = logging.getLogger(__name__)

MEDIA_IN_SCRIPT = re.compile(
    r"""https?://[^\s"'<>\\]+?\.(?:mp4|m4v|webm|mkv|mov|mp3|m4a|flac|m3u8|zip|rar|7z|pdf|exe|msi|apk|iso)"""
    r"""(?:\?[^\s"'<>\\]*)?""", re.I)
# Phase 37: documents named inside a page's data (e-paper viewers, news apps): JSON with escaped slashes
# ("https:\/\/…\/page1.pdf") and site-relative paths in quotes ("/epaper/2026/10/21/page1.pdf")
DOC_IN_DATA = re.compile(r"""["'](https?:\\?/\\?/[^"'\s<>]+?|\\?/[^"'\s<>/][^"'\s<>]*?)"""
                         r"""\.(pdf|epub|docx?|xlsx?|pptx?)((?:\?[^"'\s<>]*)?)["']""", re.I)


@dataclass
class GrabbedLink:
    url: str
    name: str
    category: str
    kind: str                 # http | media
    source: str               # a | img | video | audio | source | iframe | script | text | playlist
    size: int | None = None
    checked: bool = True
    width: int | None = None          # images: pixel size and format (for filters/preview)
    height: int | None = None
    fmt: str = ""
    playlist: dict = field(default_factory=dict)      # Phase 142: {"title", "url", "index", "duration", "thumb"}


def playlist_fields(link: GrabbedLink, folder: str, quality: str) -> dict:
    """Phase 142: what a download remembers of its playlist (DownloadItem fields; {} for any other link). The same playlist
    added again to the same folder in the same quality joins the row that is there."""
    p = link.playlist
    if link.source != "playlist" or not p.get("title"):
        return {}
    key = hashlib.sha1("|".join((p.get("url") or "", folder, quality)).encode("utf-8", "replace")).hexdigest()
    return {"playlist_id": key, "playlist_title": p["title"], "playlist_url": p.get("url") or "",
            "playlist_index": int(p.get("index") or 0), "media_title": "" if link.name == link.url else link.name,
            "duration": float(p.get("duration") or 0), "thumb_url": p.get("thumb") or ""}


class _LinkParser(HTMLParser):
    ATTRS = {"a": "href", "img": "src", "video": "src", "audio": "src", "source": "src",
             "iframe": "src", "embed": "src", "track": "src"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str, str]] = []   # (url, tag, text)
        self._a_href: str | None = None
        self._a_text: list[str] = []
        self.base: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "base" and a.get("href"):
            self.base = a["href"]
        attr = self.ATTRS.get(tag)
        if attr and a.get(attr):
            if tag == "a":
                self._a_href = a[attr]
                self._a_text = []
                if a.get("download"):
                    self.found.append((a[attr], "a-download", a.get("download") or ""))
                    self._a_href = None
            else:
                self.found.append((a[attr], tag, a.get("title") or a.get("alt") or ""))
        if tag in ("img", "source") and a.get("srcset"):
            best = a["srcset"].split(",")[-1].strip().split(" ")[0]
            if best:
                self.found.append((best, tag, ""))
        for k in ("data-src", "data-url", "data-href", "data-file"):
            if a.get(k):
                self.found.append((a[k], tag, ""))

    def handle_data(self, data):
        if self._a_href is not None:
            self._a_text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._a_href is not None:
            self.found.append((self._a_href, "a", " ".join("".join(self._a_text).split())))
            self._a_href = None


def _classify(url: str, source: str, text: str = "") -> GrabbedLink | None:
    low = url.lower()
    if low.startswith("magnet:?"):
        name = _magnet_name(url) or text or "magnet link"
        return GrabbedLink(url, name, "Torrents", Kind.TORRENT.value, source)
    if not low.startswith(("http://", "https://", "ftp://")):
        return None
    if is_torrent_link(url):
        name = sanitize_filename(filename_from_url(url) or text or "download.torrent")
        return GrabbedLink(url, name, "Torrents", Kind.TORRENT.value, source)
    if re.search(r"/wiki/File:", url, re.I) and is_gallery_url(url):     # (Phase 139: the page about a picture, not the .jpg)
        return GrabbedLink(url, text or url, "Images", Kind.GALLERY.value, source)
    if looks_like_file_url(url) or source == "a-download":
        name = sanitize_filename(filename_from_url(url) or text or "download")
        if source == "a-download" and text:
            name = sanitize_filename(text)
        return GrabbedLink(url, name, category_for(name), Kind.HTTP.value,
                           "a (download)" if source == "a-download" else source)
    if is_stream_url(url) or is_media_url(url):
        name = text or (filename_from_url(url) if is_stream_url(url) else "") or url
        return GrabbedLink(url, name, "Video", Kind.MEDIA.value, source)
    if doi_of(url) or "arxiv.org/abs/" in low or "arxiv.org/pdf/" in low:
        return GrabbedLink(url, text or url, "Documents", Kind.HTTP.value, source)
    if is_gallery_url(url):
        return GrabbedLink(url, text or url, "Images", Kind.GALLERY.value, source)
    return None


# Phase 139: a wiki's own pages (help, talk, recent changes, "edit") – never something to download
_WIKI_OWN = re.compile(r"/wiki/(?:Main_Page$|Special:|Help:|Commons:|Wikipedia:|Project:|User:|Template:|MediaWiki:|Portal:"
                       r"|[^/:]*[_ ]talk:|Talk:)|/w/index\.php", re.I)


def _nice_name(url: str) -> str:
    """The last part of a page's address as words ("File:Kingfisher_(2019).jpg" → "Kingfisher (2019).jpg")."""
    last = unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]).replace("_", " ").strip()
    return re.sub(r"^(?:File|Category|Gallery):", "", last) or url


def _own_gallery(links: list[GrabbedLink], page_url: str) -> list[GrabbedLink]:
    """Phase 139: a page that is a gallery itself (a photo site, Wikimedia) links to dozens of others: its menu, the
    neighbours. They were all ticked – one click would have downloaded them all. Now the page itself is the first
    line, ticked, and the others wait for yours. An album linked from another site's page stays ticked."""
    links = [l for l in links if not (l.kind == Kind.GALLERY.value and _WIKI_OWN.search(l.url))]
    for l in links:
        if l.kind == Kind.GALLERY.value and l.name == l.url:
            l.name = _nice_name(l.url)
    host = urlparse(page_url).netloc.lower()
    if not host or not is_gallery_url(page_url) or not any(l.kind == Kind.GALLERY.value for l in links):
        return links
    for l in links:
        if l.kind == Kind.GALLERY.value and urlparse(l.url).netloc.lower() == host:
            l.checked = False
    return [GrabbedLink(page_url, "All pictures on this page", "Images", Kind.GALLERY.value, "page"), *links]


def _magnet_name(url: str) -> str:
    from urllib.parse import parse_qs, unquote_plus
    try:
        dn = parse_qs(url.split("?", 1)[1]).get("dn", [""])[0]
        return unquote_plus(dn)
    except Exception:  # noqa: BLE001
        return ""


def links_from_list(urls: list[str], page_url: str, include_images: bool = False) -> list[GrabbedLink]:
    """Links collected by the browser extension from the *rendered* page (JavaScript pages,
    logged-in pages). Same rules as for HTML."""
    out: list[GrabbedLink] = []
    seen: set[str] = set()
    for raw in urls:
        if not isinstance(raw, str):
            continue
        url = urldefrag(raw.strip())[0]
        if not url or url in seen or url == page_url:
            continue
        seen.add(url)
        link = _classify(url, "page")
        if not link:
            continue
        if link.category == "Images" and link.kind == Kind.HTTP.value and not include_images:
            continue
        out.append(link)
    return _own_gallery(out, page_url)


def links_from_html(html: str, page_url: str, include_images: bool = False) -> list[GrabbedLink]:
    parser = _LinkParser()
    try:
        parser.feed(html)
    except Exception:  # noqa: BLE001 - broken HTML: keep what we got
        log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
    base = urljoin(page_url, parser.base) if parser.base else page_url
    candidates = [(urljoin(base, u.strip()), tag, text) for u, tag, text in parser.found]
    candidates += [(m.group(0), "script", "") for m in MEDIA_IN_SCRIPT.finditer(html)]
    for m in DOC_IN_DATA.finditer(html):
        u = (m.group(1) + "." + m.group(2) + m.group(3)).replace("\\/", "/")
        candidates.append((urljoin(base, u), "script", ""))
    candidates += [(m.group(0).replace("&amp;", "&"), "a", "")
                   for m in re.finditer(r"magnet:\?xt=urn:[^\s\"'<>]+", html)]
    out: list[GrabbedLink] = []
    seen: set[str] = set()
    for url, tag, text in candidates:
        url = urldefrag(url)[0].replace("&amp;", "&")
        if url in seen or url == page_url:
            continue
        seen.add(url)
        link = _classify(url, tag, text)
        if not link:
            continue
        if link.category == "Images" and not include_images and tag in ("img", "source"):
            continue
        out.append(link)
    return _own_gallery(out, page_url)


def links_from_text(text: str) -> list[GrabbedLink]:
    """Every URL in pasted text. Unknown pages are kept as HTTP downloads (the user pasted them)."""
    out = []
    for url in extract_urls(text):
        link = _classify(url, "text")
        if link is None:
            name = sanitize_filename(filename_from_url(url) or urlparse(url).netloc)
            link = GrabbedLink(url, name, category_for(name), Kind.HTTP.value, "text")
        out.append(link)
    return out


class GrabError(Exception):
    """Readable message for the user. `kind` "refused": the site didn't let the app read the page (Phase 139: the
    person's browser may be asked instead – never for an "are you a person?" check)."""
    kind = ""


def _media_links(page_url: str, settings: Settings) -> list[GrabbedLink]:
    info = get_info(page_url, settings)
    if info.is_playlist:
        facts = info.entry_facts if len(info.entry_facts) == len(info.entries) else [{}] * len(info.entries)
        return [GrabbedLink(u, t, "Video", Kind.MEDIA.value, "playlist",
                            playlist={"title": info.title, "url": page_url, "index": n, **f})
                for n, ((u, t), f) in enumerate(zip(info.entries, facts), 1)]
    return [GrabbedLink(page_url, info.title, "Video", Kind.MEDIA.value, "page")]


MAX_PAGE = 8_000_000      # bytes of a page that are read (Phase 26: a huge "page" can't fill the memory)


def _read_page(client, url: str, limit: int = MAX_PAGE):
    """(response, text) – a page's body, read up to `limit` bytes (a file that isn't a page isn't read at all)."""
    with client.stream("GET", url) as r:
        chunks, size = [], 0
        ctype = r.headers.get("Content-Type", "")
        is_page = r.status_code >= 400 or "html" in ctype or "text" in ctype
        for chunk in (r.iter_bytes() if is_page else ()):
            chunks.append(chunk)
            size += len(chunk)
            if size > limit:
                break
        body = b"".join(chunks)
    return r, body.decode(r.encoding or "utf-8", errors="replace")


def grab_page(page_url: str, settings: Settings, include_images: bool = False,
              cookies: str = "", cookie_url: str = "") -> list[GrabbedLink]:
    """Fetch a page and return all downloadable links on it.

    Video/playlist pages (YouTube, Facebook reels and share links, Instagram...) are handed to
    yt-dlp. If a site refuses the normal page request, yt-dlp gets a chance too before a
    readable error is shown."""
    from .site_rules import closed_reason
    reason = closed_reason(page_url)
    if reason:
        raise GrabError(reason)
    if is_media_url(page_url):
        try:
            return _media_links(page_url, settings)
        except DownloadError as e:
            raise GrabError(str(e)) from e
    if looks_like_file_url(page_url):
        name = sanitize_filename(filename_from_url(page_url) or "download")
        return [GrabbedLink(page_url, name, category_for(name), Kind.HTTP.value, "text")]
    client = build_client(settings)
    client.headers.update(BROWSER_HEADERS)          # look like a normal browser visit
    add_cookies(client, cookies, cookie_url or page_url)     # (only ever sent to the page's own website)
    host = urlparse(page_url).netloc or page_url
    page_error = ""
    links: list[GrabbedLink] = []
    try:
        r, text = _read_page(client, page_url)
        if r.status_code in (403, 429) and not cookies:
            # Phase 139: Wikipedia's sites refuse a program that calls itself a browser and let one in that says who
            # it is – so the page is asked for once more under Rangvo's own name
            from . import HOME_PAGE, __version__
            from .article import is_bot_wall as _wall
            if not _wall(text, r.status_code):
                client.headers["User-Agent"] = f"Rangvo/{__version__} (+{HOME_PAGE})"
                r2, text2 = _read_page(client, page_url)
                if r2.status_code < 400:
                    r, text = r2, text2
        ctype = r.headers.get("Content-Type", "")
        if r.status_code < 400 and "html" not in ctype and "text" not in ctype:
            name = sanitize_filename(filename_from_url(str(r.url)) or "download")
            return [GrabbedLink(page_url, name, category_for(name), Kind.HTTP.value, "text")]
        from .article import is_bot_wall
        if is_bot_wall(text, r.status_code):
            # (Phase 37: a "verify you are human" page – the browser gets past it, the app shouldn't try)
            raise GrabError(f"{host} shows programs a \"verify you are human\" check instead of the page. Open it "
                            "in your browser and right-click → \"Grab all links on this page (Link Grabber)\" – the "
                            "extension sends the links the browser sees.")
        if r.status_code >= 400:
            page_error = f"{host} refused the request (HTTP {r.status_code})"
        else:
            links = links_from_html(text, str(r.url), include_images)
            if is_media_url(str(r.url)) and str(r.url) != page_url:     # redirected to a video page
                try:
                    return _media_links(str(r.url), settings)
                except DownloadError:
                    pass
    except httpx.HTTPError as e:
        page_error = f"Could not open {host}: {e.__class__.__name__}"
    finally:
        client.close()

    if page_error:
        # Many sites block plain page requests but still work through yt-dlp.
        try:
            return _media_links(page_url, settings)
        except DownloadError as e:
            err = GrabError(
                f"{page_error}. yt-dlp could not read it either: {e}\n"
                "If this is a private or login-only page, turn on Settings → Video sites → "
                "'Use cookies from browser', or use the browser extension's "
                "'Grab all links on this page'.")
            err.kind = "refused" if " refused the request (HTTP 40" in page_error or "(HTTP 429)" in page_error else ""
            raise err from e
    # A page with no direct files may still have a video yt-dlp's generic extractor finds.
    if not any(l.kind == Kind.MEDIA.value for l in links):
        links.append(GrabbedLink(page_url, "Video on this page (if any)", "Video",
                                 Kind.MEDIA.value, "page", checked=False))
    return links


def _register_image_plugins() -> None:
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception:  # noqa: BLE001
        log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)


def image_dimensions(data: bytes) -> tuple[int | None, int | None, str]:
    """Width, height and format from the first bytes of an image (no full download)."""
    from PIL import ImageFile
    _register_image_plugins()
    p = ImageFile.Parser()
    try:
        p.feed(data)
        if p.image is not None:
            return p.image.size[0], p.image.size[1], (p.image.format or "").upper()
    except Exception:  # noqa: BLE001
        log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            return im.size[0], im.size[1], (im.format or "").upper()
    except Exception:  # noqa: BLE001
        log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
    m = re.search(rb'<svg[^>]*\swidth="(\d+)[^"]*"[^>]*\sheight="(\d+)', data[:4000])
    if m:
        return int(m.group(1)), int(m.group(2)), "SVG"
    return None, None, ""


def fill_sizes(links: list[GrabbedLink], settings: Settings, workers: int = 8,
               cookies: str = "", cookie_url: str = "") -> None:
    """Probe HTTP links in parallel to show real names and sizes (like JDownloader's check).
    Images also get their pixel size and format (for the min-size filter), reading only the
    first 128 KB of each."""
    http_links = [l for l in links if l.kind == Kind.HTTP.value]
    if not http_links:
        return
    client = build_client(settings, max_connections=workers)
    if cookies and cookie_url:                       # (scoped: links on other websites don't get the login)
        add_cookies(client, cookies, cookie_url)

    def one(link: GrabbedLink):
        try:
            info = probe(client, link.url)
            link.size = info.size
            if info.filename and os.path.splitext(info.filename)[1]:
                link.name = info.filename
                link.category = category_for(info.filename)
        except Exception:  # noqa: BLE001 - leave size unknown
            log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
        if link.category == "Images" and link.width is None:
            try:
                with client.stream("GET", link.url, headers={"Range": "bytes=0-131071"}) as r:
                    data = b""
                    for chunk in r.iter_raw():
                        data += chunk
                        if len(data) >= 131072:
                            break
                link.width, link.height, link.fmt = image_dimensions(data)
            except Exception:  # noqa: BLE001
                log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)

    try:
        with cf.ThreadPoolExecutor(workers) as ex:
            list(ex.map(one, http_links))
    finally:
        client.close()


__all__ = ["GrabbedLink", "grab_page", "links_from_html", "links_from_text", "fill_sizes",
           "DOWNLOADABLE_EXTS", "httpx"]


def fetch_preview(url: str, settings: Settings, cookies: str = "", limit: int = 15_000_000,
                  cookie_url: str = "") -> bytes:
    """Bytes of an image for the preview pane (capped)."""
    client = build_client(settings)
    if cookies and cookie_url:
        add_cookies(client, cookies, cookie_url)
    try:
        with client.stream("GET", url) as r:
            r.raise_for_status()
            out = bytearray()
            for chunk in r.iter_bytes():
                out += chunk
                if len(out) > limit:
                    break
            return bytes(out)
    finally:
        client.close()


def links_from_file(path: str) -> list[GrabbedLink]:
    """Import a .txt / .csv / .html list of links (one per line or anywhere in the text)."""
    with open(path, encoding="utf-8", errors="replace") as f:
        return links_from_text(f.read())


def text_filter(pattern: str):
    """The Link Grabber's text filter -> a test for "name + link" text.
    "pdf report" = must contain every word · "-thumb -icon" = must contain none of these ·
    "re:\\.(jpe?g|png)$" = a regular expression (case doesn't matter). An invalid expression matches literally."""
    import re
    pattern = (pattern or "").strip()
    if not pattern:
        return lambda text: True
    if pattern.lower().startswith("re:"):
        try:
            rx = re.compile(pattern[3:].strip(), re.I)
        except re.error:
            rx = re.compile(re.escape(pattern[3:].strip()), re.I)
        return lambda text: bool(rx.search(text or ""))
    words = pattern.lower().split()
    need = [w for w in words if not w.startswith("-")]
    avoid = [w[1:] for w in words if w.startswith("-") and len(w) > 1]

    def test(text: str) -> bool:
        t = (text or "").lower()
        return all(w in t for w in need) and not any(w in t for w in avoid)
    return test

