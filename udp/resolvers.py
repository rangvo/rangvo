"""Turn "page" links into the real file behind them.

- Cloud shares: Google Drive / Docs / Sheets / Slides, Dropbox, OneDrive & SharePoint, MediaFire,
  GitHub / GitLab "blob" pages.
- Research papers: DOI (link, `doi:` or bare `10.xxxx/...`), arXiv, and any journal page that
  publishes the standard `citation_pdf_url` tag (PubMed Central, bioRxiv, PLOS, MDPI,
  Frontiers, Springer/Nature open access, IEEE/ACM/Elsevier when you are logged in, ...).
  Only legal open-access copies are looked up (OpenAlex); paywalled papers work when your own
  institution/subscription login is passed in by the browser extension.

Everything here is best-effort: when a resolver can't help, the original link is used.
"""
from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import httpx

from .config import Settings
from .models import DownloadItem, Kind
from .utils import sanitize_filename

log = logging.getLogger(__name__)

OPENALEX = "https://api.openalex.org"          # tests point this at a local server
ARXIV_API = "https://export.arxiv.org/api/query"

BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
}


@dataclass
class Resolved:
    url: str
    filename: str = ""          # suggested name (e.g. paper title)
    kind: str = Kind.HTTP.value
    note: str = ""


class NoOpenAccess(Exception):
    """A paper with no legal free copy."""


def _client(settings: Settings, item: DownloadItem | None = None) -> httpx.Client:
    headers = dict(BROWSER_HEADERS)
    headers["User-Agent"] = (item.request_user_agent if item and item.request_user_agent else settings.user_agent)
    if item and item.referer:
        headers["Referer"] = item.referer
    kw = dict(headers=headers, follow_redirects=True, timeout=min(30, settings.timeout),
              verify=settings.verify_ssl)
    if settings.proxy:
        kw["proxy"] = settings.proxy
    client = httpx.Client(**kw)
    if item:                                       # (each login only to its own website – Phase 26)
        from .engine.http_engine import add_cookies
        for raw, owner in item.cookie_sets():
            add_cookies(client, raw, owner)
    return client


# ------------------------------------------------------------------ cloud shares
_GDRIVE_ID = [
    re.compile(r"drive\.google\.com/file/d/([\w-]{10,})"),
    re.compile(r"drive\.google\.com/(?:open|uc)\?(?:.*&)?id=([\w-]{10,})"),
    re.compile(r"drive\.usercontent\.google\.com/.*[?&]id=([\w-]{10,})"),
]
_GDOCS = re.compile(r"docs\.google\.com/(document|spreadsheets|presentation|drawings)/d/([\w-]{10,})")
_GDOCS_EXPORT = {"document": "pdf", "spreadsheets": "xlsx", "presentation": "pdf", "drawings": "pdf"}


def cloud_direct_url(url: str) -> str | None:
    """Direct-download URL for common share links, without any network access."""
    p = urlparse(url)
    host = p.netloc.lower()
    for rx in _GDRIVE_ID:
        m = rx.search(url)
        if m:
            return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
    m = _GDOCS.search(url)
    if m:
        kind, doc_id = m.groups()
        return f"https://docs.google.com/{kind}/d/{doc_id}/export?format={_GDOCS_EXPORT[kind]}"
    if host.endswith("dropbox.com") and ("/s/" in p.path or "/scl/" in p.path or "/sh/" in p.path):
        q = parse_qs(p.query, keep_blank_values=True)
        q.pop("dl", None)
        q.pop("raw", None)
        q["dl"] = ["1"]
        query = "&".join(f"{k}={quote(v[0], safe='')}" for k, v in q.items())
        return p._replace(query=query).geturl()
    if host in ("1drv.ms", "onedrive.live.com") and "download" not in p.path:
        token = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        return f"https://api.onedrive.com/v1.0/shares/u!{token}/root/content"
    if host.endswith(".sharepoint.com") and "download=1" not in p.query:
        sep = "&" if p.query else "?"
        return url + sep + "download=1"
    if host == "github.com" and "/blob/" in p.path:
        return p._replace(path=p.path.replace("/blob/", "/raw/", 1), query="").geturl()
    if host.startswith("gitlab.") and "/-/blob/" in p.path:
        return p._replace(path=p.path.replace("/-/blob/", "/-/raw/", 1)).geturl()
    return None


def _mediafire(url: str, settings: Settings, item: DownloadItem | None) -> str | None:
    with _client(settings, item) as c:
        html = c.get(url).text
    m = (re.search(r'id="downloadButton"[^>]*href="([^"]+)"', html)
         or re.search(r'href="(https?://download\d*\.mediafire\.com/[^"]+)"', html))
    return unescape(m.group(1)) if m else None


# --------------------------------------------------------------------- papers
_DOI_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d{4,9}/\S+)$", re.I)
_ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf|html)/([\w.\-/]+?\d)(?:v(\d+))?(?:\.pdf)?/?$", re.I)


def doi_of(url: str) -> str | None:
    m = _DOI_RE.match(url.strip())
    return unquote(m.group(1)).rstrip(".") if m else None


def _paper_name(title: str, suffix: str = "") -> str:
    title = re.sub(r"<[^>]+>", "", title or "").strip()
    title = re.sub(r"\s+", " ", title)
    if not title:
        return ""
    if len(title) > 150:
        title = title[:150].rsplit(" ", 1)[0]
    return sanitize_filename(f"{title}{suffix}.pdf")


def resolve_arxiv(url: str, settings: Settings) -> Resolved | None:
    m = _ARXIV_RE.search(url)
    if not m:
        return None
    aid, ver = m.group(1), m.group(2)
    full = aid + (f"v{ver}" if ver else "")
    pdf = f"https://arxiv.org/pdf/{full}"
    name = ""
    try:
        with _client(settings) as c:
            xml = c.get(ARXIV_API, params={"id_list": aid}).text
        titles = re.findall(r"<title[^>]*>(.*?)</title>", xml, re.S)
        if len(titles) >= 2:
            name = _paper_name(unescape(titles[1]), f" (arXiv {aid})")
    except Exception as e:  # noqa: BLE001
        log.info("arXiv title lookup failed: %s", e)
    return Resolved(pdf, name or sanitize_filename(f"arXiv {aid}.pdf"), note="arXiv")


def resolve_doi(doi: str, settings: Settings, item: DownloadItem | None = None) -> Resolved:
    """Legal open-access PDF for a DOI via OpenAlex; otherwise try the publisher page
    (works for open journals, or with your own login cookies)."""
    title = ""
    try:
        with _client(settings) as c:
            r = c.get(f"{OPENALEX}/works/doi:{quote(doi, safe='/')}")
        if r.status_code == 200:
            w = r.json()
            title = w.get("title") or w.get("display_name") or ""
            candidates = []
            best = w.get("best_oa_location") or {}
            candidates.append(best.get("pdf_url"))
            for loc in w.get("locations") or []:
                candidates.append((loc or {}).get("pdf_url"))
            oa_url = (w.get("open_access") or {}).get("oa_url")
            for u in candidates:
                if u:
                    return Resolved(u, _paper_name(title), note="open access")
            if oa_url:
                return Resolved(oa_url, _paper_name(title), note="open access (landing page)")
    except Exception as e:  # noqa: BLE001
        log.info("OpenAlex lookup failed for %s: %s", doi, e)
    # Publisher landing page (citation_pdf_url) – works for OA journals or with your login.
    landing = f"https://doi.org/{doi}"
    try:
        pdf = pdf_from_page(landing, settings, item)
        if pdf:
            return Resolved(pdf, _paper_name(title), note="publisher")
    except Exception as e:  # noqa: BLE001
        log.info("publisher page failed for %s: %s", doi, e)
    raise NoOpenAccess(
        "No free, legal copy of this paper was found (checked OpenAlex and the publisher page). "
        "If your university or company has access, open the paper in your browser while logged in "
        "and click the PDF link – the browser extension passes your login to the app.")


_PDF_META = [
    re.compile(r'<meta[^>]+name=["\'](?:citation_pdf_url|bepress_citation_pdf_url|eprints\.document_url)["\'][^>]+content=["\']([^"\']+)', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\'](?:citation_pdf_url|bepress_citation_pdf_url)["\']', re.I),
    re.compile(r'<link[^>]+type=["\']application/pdf["\'][^>]+href=["\']([^"\']+)', re.I),
    re.compile(r'<link[^>]+href=["\']([^"\']+)["\'][^>]+type=["\']application/pdf["\']', re.I),
]


def pdf_in_html(html: str, base: str) -> str | None:
    """The PDF a scholarly page advertises (Google Scholar `citation_pdf_url` tag etc.)."""
    head = html[:400_000]
    for rx in _PDF_META:
        m = rx.search(head)
        if m:
            return urljoin(base, unescape(m.group(1)))
    return None


def pdf_from_page(url: str, settings: Settings, item: DownloadItem | None = None) -> str | None:
    with _client(settings, item) as c:
        r = c.get(url)
        ctype = r.headers.get("Content-Type", "")
        if "pdf" in ctype:
            return str(r.url)
        if r.status_code >= 400 or "html" not in ctype:
            return None
        return pdf_in_html(r.text, str(r.url))


def fetch_page(url: str, settings: Settings, item: DownloadItem | None = None,
               limit: int = 3_000_000) -> tuple[str, str, int]:
    """(final_url, html, status) of a page, reading at most `limit` bytes."""
    with _client(settings, item) as c, c.stream("GET", url) as r:
        chunks, size = [], 0
        for chunk in r.iter_bytes():
            chunks.append(chunk)
            size += len(chunk)
            if size > limit:
                break
        enc = r.encoding or "utf-8"
        return str(r.url), b"".join(chunks).decode(enc, errors="replace"), r.status_code


# ---------------------------------------------------------------------- main
def resolve(item: DownloadItem, settings: Settings) -> Resolved | None:
    """Called once per download (in the worker thread) before the engine starts."""
    url = item.url
    direct = cloud_direct_url(url)
    if direct:
        return Resolved(direct, note="cloud share")
    host = urlparse(url).netloc.lower()
    if host.endswith("mediafire.com") and "/file" in url:
        link = _mediafire(url, settings, item)
        if link:
            return Resolved(link, note="MediaFire")
    arx = resolve_arxiv(url, settings) if "arxiv.org/" in url else None
    if arx:
        return arx
    doi = doi_of(url)
    if doi:
        return resolve_doi(doi, settings, item)
    return None
