"""Site spider (IDM "Site Grabber"): crawl a website to a chosen depth and collect every file of the
chosen types (all PDFs, all images, all videos, …).

Polite by default: same site only, obeys robots.txt, small delay between pages, page limit.
It collects links; downloading is done by the normal download engine.
"""
from __future__ import annotations

import logging
import threading
import time
import urllib.robotparser
from collections import deque
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urldefrag, urljoin, urlparse

from .config import Settings
from .grabber import GrabbedLink, _LinkParser, links_from_html, links_from_list
from .resolvers import BROWSER_HEADERS
from .utils import redact_url

log = logging.getLogger(__name__)

PAGE_EXTS = {"", ".html", ".htm", ".php", ".asp", ".aspx", ".jsp", ".shtml", ".xhtml", ".cfm"}


@dataclass
class SpiderOptions:
    max_depth: int = 2                  # 0 = only the start page
    max_pages: int = 200
    same_site: bool = True              # stay on the start host (and its subdomains)
    path_prefix: bool = False           # stay below the start folder (e.g. /docs/)
    respect_robots: bool = True
    delay: float = 0.25                 # seconds between page requests
    categories: set[str] = field(default_factory=set)   # empty = all file types
    include_images: bool = True


@dataclass
class SpiderResult:
    links: list[GrabbedLink]
    pages_visited: int
    pages_skipped_robots: int = 0
    errors: int = 0
    pages: list = field(default_factory=list)   # Phase 79: the web pages visited, in order (for web capture)


def _host_ok(start: str, url: str) -> bool:
    a = urlparse(start).hostname or ""
    b = urlparse(url).hostname or ""
    base = a[4:] if a.startswith("www.") else a
    return b == a or b == base or b.endswith("." + base)


def _is_page(url: str) -> bool:
    import os
    path = urlparse(url).path
    return os.path.splitext(path)[1].lower() in PAGE_EXTS


def _keep(found: dict, links: list[GrabbedLink], opts: SpiderOptions) -> None:
    for link in links:
        if opts.categories and link.category not in opts.categories and \
                not (link.kind == "media" and "Video" in opts.categories):
            continue
        found.setdefault(link.url, link)


def _a_file(client, url: str) -> bool:
    """An address without an ending that hands over a file: never opened in the browser (it would start to download)."""
    try:
        r = client.head(url)
    except Exception:  # noqa: BLE001
        return False
    kind = r.headers.get("Content-Type", "")
    return r.status_code < 400 and (bool(kind) and "html" not in kind or
                                    "attachment" in r.headers.get("Content-Disposition", "").lower())


def crawl(start_url: str, settings: Settings, opts: SpiderOptions | None = None,
          stop_event: threading.Event | None = None,
          progress: Callable[[int, int, str], None] | None = None,
          cookies: str = "", cookie_url: str = "",
          read: Callable[[str], dict | None] | None = None) -> SpiderResult:
    """`read` (Phase 142): asks the person's browser for a page as it shows it ({"links", "url"}, `BrowserLinks.read_page`) –
    pages built by scripts or behind a login. None as its answer: that page is read directly, as without a browser."""
    import httpx
    opts = opts or SpiderOptions()
    stop_event = stop_event or threading.Event()
    headers = dict(BROWSER_HEADERS)
    headers["User-Agent"] = settings.user_agent
    kw = dict(headers=headers, follow_redirects=True, timeout=min(20, settings.timeout),
              verify=settings.verify_ssl)
    if settings.proxy:
        kw["proxy"] = settings.proxy

    robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
    prefix = urlparse(start_url).path.rsplit("/", 1)[0] + "/"
    queue: deque[tuple[str, int]] = deque([(urldefrag(start_url)[0], 0)])
    seen_pages: set[str] = {urldefrag(start_url)[0]}
    found: dict[str, GrabbedLink] = {}
    pages: list[str] = []
    visited = skipped = errors = 0

    with httpx.Client(**kw) as client:
        from .engine.http_engine import add_cookies
        # the login of the start page goes to that website only – also when "same site" is off (Phase 26)
        add_cookies(client, cookies, cookie_url or start_url)

        def allowed(url: str) -> bool:
            if not opts.respect_robots:
                return True
            p = urlparse(url)
            key = f"{p.scheme}://{p.netloc}"
            if key not in robots:
                rp = urllib.robotparser.RobotFileParser()
                try:
                    r = client.get(key + "/robots.txt")
                    rp.parse(r.text.splitlines() if r.status_code == 200 else [])
                except Exception:  # noqa: BLE001
                    rp.parse([])
                robots[key] = rp
            rp = robots[key]
            return rp is None or rp.can_fetch(settings.user_agent, url)

        def follow(links, base: str, depth: int) -> None:
            """The pages a page links to join the line, by the person's limits."""
            for href, tag, _text in links:
                if tag not in ("a", "iframe"):
                    continue
                nxt = urldefrag(urljoin(base, href.strip()))[0]
                if not nxt.startswith(("http://", "https://")) or nxt in seen_pages:
                    continue
                if not _is_page(nxt):
                    continue
                if opts.same_site and not _host_ok(start_url, nxt):
                    continue
                if opts.path_prefix and not urlparse(nxt).path.startswith(prefix):
                    continue
                seen_pages.add(nxt)
                queue.append((nxt, depth + 1))

        while queue and visited < opts.max_pages and not stop_event.is_set():
            url, depth = queue.popleft()
            if not allowed(url):
                skipped += 1
                continue
            if read is not None and not _a_file(client, url):
                got = read(url)
                if got:
                    visited += 1
                    final = got.get("url") or url
                    if final not in pages:
                        pages.append(final)
                    _keep(found, links_from_list(got["links"], final, include_images=opts.include_images), opts)
                    if progress:
                        progress(visited, len(found), final)
                    if depth < opts.max_depth:
                        follow(((u, "a", "") for u in got["links"]), final, depth)
                    if opts.delay:
                        stop_event.wait(opts.delay)
                    continue
                if stop_event.is_set():
                    break
            try:
                with client.stream("GET", url) as r:          # (at most 8 MB of a page – Phase 26)
                    ctype = r.headers.get("Content-Type", "")
                    body = b""
                    if r.status_code < 400 and "html" in ctype:
                        for chunk in r.iter_bytes():
                            body += chunk
                            if len(body) > 8_000_000:
                                break
            except Exception as e:  # noqa: BLE001
                errors += 1
                log.info("spider: %s: %s", redact_url(url), e)
                continue
            visited += 1
            if r.status_code >= 400 or "html" not in ctype:
                continue
            html = body.decode(r.encoding or "utf-8", errors="replace")
            final = str(r.url)
            if final not in pages:
                pages.append(final)
            _keep(found, [x for x in links_from_html(html, final, include_images=opts.include_images)
                          if x.source != "page"], opts)       # ("page": the "video on this page" placeholder)
            if progress:
                progress(visited, len(found), final)
            if depth >= opts.max_depth:
                if opts.delay:
                    time.sleep(opts.delay)
                continue
            parser = _LinkParser()
            try:
                parser.feed(html)
            except Exception:  # noqa: BLE001
                log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
            base = urljoin(final, parser.base) if parser.base else final
            follow(parser.found, base, depth)
            if opts.delay:
                time.sleep(opts.delay)
    return SpiderResult(list(found.values()), visited, skipped, errors, pages)
