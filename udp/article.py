"""News articles saved for reading offline – as a PDF or an EPUB (Phase 37).

Two ways in:
  * from the browser extension ("Save this article"): the page **as the browser shows it to you** (with your login
    to the site, after its scripts ran). Parts that the page hides from you (display:none, visibility:hidden,
    blurred, transparent, or a subscriber-only section cut off by the page) are taken out in the browser already –
    so a subscriber gets the whole article and anyone else exactly what they can read.
  * from the app (Add → "Save web pages as articles", or right-click a page that failed → "Save as article"): the
    app reads the page itself. A section the page marks as subscriber-only (the schema.org
    `isAccessibleForFree: false` markup news sites publish for search engines) is **not** saved this way – the app
    can't know whether you subscribe; the extension route saves what you can see.
What is never done: getting round a paywall (no removing overlays, no pretending to be a search engine's crawler,
no archive mirrors), and no reading past a "verify you are human" check – the app says to use the browser instead.

The article text is found with readability (the same idea as the browsers' reader view: the block of the page with
the most running text), cleaned (no scripts, ads, forms, frames, tracking pixels), its pictures downloaded (public
addresses only, at most 40 pictures / 80 MB), and written with PyMuPDF's Story layout (A4, Bengali / Devanagari
shaped by MuPDF's Noto fonts) or as an EPUB 3 book."""
from __future__ import annotations

import datetime as dt
import html as htmllib
import io
import ipaddress
import json
import logging
import os
import re
import socket
import tempfile
import threading
import uuid
import zipfile
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

log = logging.getLogger(__name__)

FORMATS = {"pdf": ("PDF (prints and reads everywhere)", ".pdf"), "epub": ("EPUB e-book (text adapts to the screen)",
                                                                         ".epub")}
MAX_IMAGES = 40
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMAGES_TOTAL = 80 * 1024 * 1024
MIN_WORDS = 60

# pages that are a "prove you are a person" check, not the page itself (Cloudflare, Akamai, Imperva, PerimeterX,
# DataDome, DDoS-Guard, Kasada …)
_WALL_TITLES = ("just a moment", "attention required", "access denied", "client challenge", "are you a robot",
                "verify you are human", "verifying you are human", "pardon our interruption", "ddos-guard",
                "security check", "please wait while we verify", "one more step")
_WALL_MARKS = ("cf-browser-verification", "/cdn-cgi/challenge-platform", "_incapsula_resource", "px-captcha",
               "captcha-delivery.com", "geo.captcha-delivery", "ddos-guard.net", "/_sec/cp_challenge",
               "challenges.cloudflare.com", "kpsdk", "window._pxappid")


class ArticleError(Exception):
    """Shown to the user as it is."""


@dataclass
class Article:
    url: str
    title: str
    html: str                                 # the article body (clean HTML fragment, absolute links)
    byline: str = ""
    site: str = ""
    published: str = ""
    lead_image: str = ""
    words: int = 0
    held_back: str = ""                       # what was left out on purpose (subscriber-only part), for the user
    images: list = field(default_factory=list)


# ---------------------------------------------------------------- checks
def is_bot_wall(html: str, status: int = 200) -> bool:
    """True when the page is a "verify you are human" check instead of the page."""
    head = (html or "")[:60000].lower()
    m = re.search(r"<title[^>]*>(.*?)</title>", head, re.S)
    title = htmllib.unescape(m.group(1)).strip() if m else ""
    if any(t in title for t in _WALL_TITLES):
        return True
    if status in (403, 429, 503) and any(k in head for k in _WALL_MARKS):
        return True
    return any(k in head for k in _WALL_MARKS[:5]) and len(re.sub(r"<[^>]+>", " ", head).split()) < 400


BOT_WALL_MESSAGE = ("This website shows programs a \"verify you are human\" check instead of the page. Open the "
                    "page in your browser and use the extension: right-click → \"Save this article (PDF / e-book)\" – or "
                    "\"Grab all links on this page\" for its files.")


def _jsonld(doc) -> list:
    out = []
    for s in doc.xpath('//script[@type="application/ld+json"]'):
        try:
            data = json.loads(s.text_content() or "")
        except ValueError:
            continue
        stack = [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                out.append(d)
                if isinstance(d.get("@graph"), list):
                    stack.extend(d["@graph"])
    return out


def _false(v) -> bool:
    return v is False or (isinstance(v, str) and v.strip().lower() == "false")


def paywall_markup(doc) -> tuple[bool, list[str]]:
    """(the page says the article isn't free, CSS selectors of its subscriber-only parts) – schema.org markup."""
    flagged, selectors = False, []
    for d in _jsonld(doc):
        if _false(d.get("isAccessibleForFree")):
            flagged = True
        parts = d.get("hasPart")
        for p in parts if isinstance(parts, list) else [parts] if isinstance(parts, dict) else []:
            if isinstance(p, dict) and _false(p.get("isAccessibleForFree")):
                flagged = True
                sel = p.get("cssSelector")
                for s in sel if isinstance(sel, list) else [sel]:
                    if isinstance(s, str) and s.strip():
                        selectors.append(s.strip())
    return flagged, selectors


# ---------------------------------------------------------------- reading the page
def _meta(doc, *names) -> str:
    for n in names:
        for attr in ("property", "name", "itemprop"):
            v = doc.xpath(f'//meta[@{attr}="{n}"]/@content')
            if v and v[0].strip():
                return v[0].strip()
    return ""


def _author(doc, ld: list) -> str:
    for d in ld:
        a = d.get("author")
        names = []
        for x in a if isinstance(a, list) else [a]:
            if isinstance(x, dict) and isinstance(x.get("name"), str):
                names.append(x["name"].strip())
            elif isinstance(x, str):
                names.append(x.strip())
        names = [n for n in names if n and not n.startswith("http")]
        if names:
            return ", ".join(dict.fromkeys(names))[:200]
    return _meta(doc, "author", "article:author", "byl", "dc.creator")[:200]


def _published(doc, ld: list) -> str:
    for d in ld:
        for k in ("datePublished", "dateCreated"):
            if isinstance(d.get(k), str):
                return d[k]
    return _meta(doc, "article:published_time", "datePublished", "pubdate", "date")


def _nice_date(s: str) -> str:
    try:
        return dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00")).strftime("%d %b %Y")
    except ValueError:
        return s[:40]


_LAZY = ("data-src", "data-original", "data-lazy-src", "data-lazy", "data-url", "data-hi-res-src", "data-full-src")


def _prepare(doc, base: str) -> None:
    """Pictures that load late (data-src …) get their real address; scripts and styles go; addresses made absolute."""
    for noscript in doc.xpath("//noscript"):
        # lazy-loading pages put the real <img> inside <noscript>
        inner = noscript.text or ""
        if "<img" in inner.lower():
            try:
                import lxml.html
                frag = lxml.html.fragment_fromstring(inner, create_parent="div")
                noscript.addprevious(frag)
            except Exception:  # noqa: BLE001
                pass
        noscript.drop_tree()
    for img in doc.xpath("//img"):
        w, h = (img.get("width") or "").strip(), (img.get("height") or "").strip()
        if (w.isdigit() and int(w) < 50) or (h.isdigit() and int(h) < 50):
            img.drop_tree()                                   # (tracking pixels, icons)
            continue
        src = img.get("src") or ""
        if not src or src.startswith("data:") or "placeholder" in src.lower() or "blank" in src.lower():
            for a in _LAZY:
                if img.get(a):
                    src = img.get(a)
                    break
        if not src or src.startswith("data:"):
            srcset = img.get("srcset") or img.get("data-srcset") or ""
            if srcset:
                src = srcset.split(",")[-1].strip().split(" ")[0]
        if src:
            img.set("src", urljoin(base, src.strip()))
        for a in ("srcset", "data-srcset", "sizes", "loading", *_LAZY):
            if a in img.attrib:
                del img.attrib[a]
    for el in doc.xpath('//script[not(@type="application/ld+json")] | //style | //template | //iframe | //form | '
                        '//button | //input | //select | //textarea | //svg'):
        el.drop_tree()
    for a in doc.xpath("//a[@href]"):
        a.set("href", urljoin(base, a.get("href")))


def _clean_body(fragment: str, base: str) -> str:
    import lxml.html
    from lxml_html_clean import Cleaner
    cleaner = Cleaner(scripts=True, javascript=True, comments=True, style=True, inline_style=True, links=True,
                      meta=True, page_structure=True, processing_instructions=True, embedded=True, frames=True,
                      forms=True, annoying_tags=True, remove_unknown_tags=False, safe_attrs_only=True,
                      safe_attrs=frozenset({"src", "alt", "href", "title", "colspan", "rowspan", "width", "height"}))
    root = lxml.html.fragment_fromstring(cleaner.clean_html(fragment), create_parent="div")
    for img in root.xpath("//img"):
        src = img.get("src") or ""
        w, h = img.get("width") or "", img.get("height") or ""
        if (not src.startswith(("http://", "https://")) or (w.isdigit() and int(w) < 50)
                or (h.isdigit() and int(h) < 50)):
            img.drop_tree()
            continue
        for a in ("width", "height"):
            img.attrib.pop(a, None)
    for a in root.xpath("//a"):
        href = a.get("href") or ""
        if not href.startswith(("http://", "https://", "mailto:")):
            a.attrib.pop("href", None)
    for el in root.xpath("//*[not(node()) and not(self::img) and not(self::br) and not(self::hr)]"):
        if el.getparent() is not None:
            el.drop_tree()
    return "".join(lxml.html.tostring(c, encoding="unicode") for c in root)


def _norm_text(t: str) -> str:
    return re.sub(r"\W+", " ", t or "").strip().lower()


def _drop_repeats(body: str, title: str, byline: str) -> str:
    """The article's own heading and "By …" line repeat what is printed above it – taken out (first few blocks)."""
    import lxml.html
    root = lxml.html.fragment_fromstring(body or "<div></div>", create_parent="div")
    t, b = _norm_text(title), _norm_text(byline)
    for n, el in enumerate(root.iter("h1", "h2", "p", "div", "span", "header")):
        if n > 25:
            break
        txt = _norm_text(el.text_content())
        if not txt or el.getparent() is None:
            continue
        if (el.tag in ("h1", "h2") and t and (txt == t or (len(txt) > 15 and txt in t))) or \
                (b and len(txt) < len(b) + 12 and txt.removeprefix("by ").strip() == b):
            el.drop_tree()
    return "".join(lxml.html.tostring(c, encoding="unicode") for c in root)


def from_html(html: str, url: str, as_seen: bool = False) -> Article:
    """The article on this page. `as_seen` = the page came from the browser, as the reader saw it (hidden parts
    already taken out there); otherwise subscriber-only parts marked by the page are left out here."""
    import lxml.html
    from readability import Document
    if not html or not html.strip():
        raise ArticleError("The page is empty.")
    if is_bot_wall(html):
        raise ArticleError(BOT_WALL_MESSAGE)
    doc = lxml.html.document_fromstring(html)
    base = url
    b = doc.xpath("//base/@href")
    if b:
        base = urljoin(url, b[0])
    ld = _jsonld(doc)
    title = (_meta(doc, "og:title", "twitter:title") or (doc.findtext(".//title") or "")).strip()
    site = _meta(doc, "og:site_name", "application-name") or (urlparse(url).hostname or "").removeprefix("www.")
    held_back = ""
    flagged, selectors = paywall_markup(doc)
    if flagged and not as_seen:
        removed = 0
        for sel in selectors:
            try:
                for el in doc.cssselect(sel):
                    if el.getparent() is not None:
                        el.drop_tree()
                        removed += 1
            except Exception:  # noqa: BLE001  (a selector cssselect doesn't understand)
                continue
        if not removed:
            raise ArticleError("This article is for the site's subscribers. If you subscribe, open it in your browser "
                               "(logged in) and use the extension: right-click → \"Save this article (PDF / "
                               "e-book)\" – it saves exactly what you can read.")
        held_back = ("The subscriber-only part of this article was left out (the app can't tell whether you "
                     "subscribe). If you do, save it from your browser with the extension.")
    _prepare(doc, base)
    raw = lxml.html.tostring(doc, encoding="unicode")
    rd = Document(raw, url=base)
    body = _clean_body(rd.summary(html_partial=True), base)
    if not title:
        title = rd.short_title() or rd.title() or site or "Article"
    text = re.sub(r"\s+", " ", lxml.html.fragment_fromstring(body or "<div></div>",
                                                             create_parent="div").text_content()).strip()
    words = len(text.split())
    if words < MIN_WORDS:
        raise ArticleError("No article text was found on this page (it may be a list of headlines, a video, or a "
                           "page that needs a login). Open the article itself and try again"
                           + (" – or save it from your browser with the extension." if not as_seen else "."))
    byline = _author(doc, ld)
    body = _drop_repeats(body, title, byline)
    lead = _meta(doc, "og:image", "twitter:image")
    return Article(url=url, title=title[:300], html=body, byline=byline, site=site[:120],
                   published=_nice_date(_published(doc, ld)) if _published(doc, ld) else "",
                   lead_image=urljoin(base, lead) if lead else "", words=words, held_back=held_back)


def fetch(url: str, settings, item=None) -> Article:
    """The app reads the page itself (your login to this site goes with it when the extension shares it)."""
    from .resolvers import fetch_page
    try:
        final, html, status = fetch_page(url, settings, item, limit=8_000_000)
    except Exception as e:  # noqa: BLE001
        err = ArticleError(f"The page couldn't be opened: {e}")
        err.no_answer = True                       # 30 Dec 2026: (no connection, or the site is down – not a page without text)
        raise err from None
    if is_bot_wall(html, status):
        raise ArticleError(BOT_WALL_MESSAGE)
    if status >= 400:
        raise ArticleError(f"The website answered {status} – the page isn't available (or needs a login).")
    return from_html(html, final, as_seen=False)


# ---------------------------------------------------------------- pictures
def _public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def _fetch_images(art: Article, folder: str, settings, item=None, stop: threading.Event | None = None) -> dict:
    """{address: local file name} – pictures of the article (JPEG / PNG), from public addresses only."""
    import lxml.html
    from PIL import Image
    from .resolvers import _client
    root = lxml.html.fragment_fromstring(art.html or "<div></div>", create_parent="div")
    urls = list(dict.fromkeys([i.get("src") for i in root.xpath("//img") if i.get("src")]))
    if art.lead_image and art.lead_image not in urls and not urls:
        urls.insert(0, art.lead_image)
    page_host = urlparse(art.url).hostname or ""
    out, total = {}, 0
    ok_hosts: dict[str, bool] = {}
    with _client(settings, item) as c:
        c.headers["Referer"] = art.url
        c.headers["Accept"] = "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8"
        for n, u in enumerate(urls[:MAX_IMAGES]):
            if stop is not None and stop.is_set():
                break
            host = urlparse(u).hostname or ""
            if host not in ok_hosts:
                ok_hosts[host] = host == page_host or _public_host(host)
            if not ok_hosts[host]:
                continue
            try:
                data = b""
                with c.stream("GET", u) as r:
                    if r.status_code >= 400:
                        continue
                    for chunk in r.iter_bytes():
                        data += chunk
                        if len(data) > MAX_IMAGE_BYTES:
                            break
                if len(data) > MAX_IMAGE_BYTES or total + len(data) > MAX_IMAGES_TOTAL:
                    continue
                with Image.open(io.BytesIO(data)) as im:
                    im.load()
                    if im.width < 60 or im.height < 60:
                        continue
                    im.thumbnail((1600, 1600))
                    alpha = im.mode in ("RGBA", "LA", "P") and "transparency" in im.info or im.mode in ("RGBA", "LA")
                    name = f"img{n:02d}.png" if alpha else f"img{n:02d}.jpg"
                    if alpha:
                        im.convert("RGBA").save(os.path.join(folder, name))
                    else:
                        im.convert("RGB").save(os.path.join(folder, name), quality=85)
                total += len(data)
                out[u] = name
            except Exception:  # noqa: BLE001  (a picture that can't be read is left out)
                continue
    return out


def _with_local_images(body: str, names: dict) -> str:
    import lxml.html
    root = lxml.html.fragment_fromstring(body or "<div></div>", create_parent="div")
    for img in root.xpath("//img"):
        name = names.get(img.get("src") or "")
        if name:
            img.set("src", name)
        else:
            img.drop_tree()
    return "".join(lxml.html.tostring(c, encoding="unicode") for c in root)


def _header_html(art: Article) -> str:
    e = htmllib.escape
    info = " · ".join(x for x in (art.byline, art.site, art.published) if x)
    return (f"<h1>{e(art.title)}</h1>" + (f'<p class="info">{e(info)}</p>' if info else "")
            + (f'<p class="note">{e(art.held_back)}</p>' if art.held_back else ""))


def _footer_html(art: Article) -> str:
    e = htmllib.escape
    return (f'<p class="source">Saved {dt.date.today().strftime("%d %b %Y")} from '
            f'<a href="{e(art.url)}">{e(art.url)}</a></p>')


CSS = """
body { font-family: sans-serif; font-size: 11pt; line-height: 1.5; color: #111; }
h1 { font-size: 19pt; line-height: 1.25; margin: 0 0 6pt 0; }
h2 { font-size: 14pt; margin: 12pt 0 4pt 0; } h3, h4 { font-size: 12pt; margin: 10pt 0 3pt 0; }
p { margin: 0 0 7pt 0; text-align: justify; }
p.info { color: #555; font-size: 9.5pt; margin-bottom: 12pt; text-align: left; }
p.note { color: #8a5a00; font-size: 9.5pt; text-align: left; }
p.source { color: #777; font-size: 8.5pt; margin-top: 16pt; text-align: left; }
img { width: 100%; margin: 6pt 0 2pt 0; }
figcaption { color: #555; font-size: 9pt; margin-bottom: 8pt; }
blockquote { margin: 6pt 18pt; font-style: italic; color: #333; }
a { color: #1a55b5; text-decoration: none; }
table { border-collapse: collapse; } td, th { border: 0.5pt solid #999; padding: 2pt 4pt; font-size: 9.5pt; }
"""


# ---------------------------------------------------------------- writing
def _save_pdf(art: Article, folder: str, names: dict, out: str) -> None:
    import pymupdf
    body = _with_local_images(art.html, names)
    html = f"<body>{_header_html(art)}{body}{_footer_html(art)}</body>"
    story = pymupdf.Story(html=html, user_css=CSS, archive=pymupdf.Archive(folder))
    media = pymupdf.paper_rect("a4")
    where = media + (54, 54, -54, -54)

    def rectfn(rect_num, filled):
        return media, where, None
    doc = story.write_with_links(rectfn)
    doc.set_metadata({"title": art.title, "author": art.byline, "subject": art.url,
                      "keywords": art.site, "creator": "Rangvo", "producer": "PyMuPDF"})
    for i, page in enumerate(doc):
        page.insert_text((54, media.height - 30), f"{i + 1} / {doc.page_count}", fontsize=8, color=(0.5, 0.5, 0.5))
    doc.save(out, garbage=3, deflate=True)
    doc.close()


def _xhtml(fragment: str) -> str:
    """An HTML fragment as well-formed XHTML (EPUB readers are strict)."""
    import lxml.etree as et
    import lxml.html
    root = lxml.html.fragment_fromstring(fragment or "<div></div>", create_parent="div")
    return "".join(et.tostring(c, method="xml", encoding="unicode") for c in root)


def _save_epub(art: Article, folder: str, names: dict, out: str) -> None:
    e = htmllib.escape
    body = _xhtml(_header_html(art) + _with_local_images(art.html, names).replace('src="img', 'src="images/img')
                  + _footer_html(art))
    lang = "en"
    if re.search(r"[ঀ-৿]", art.title + art.html[:2000]):
        lang = "bn"
    elif re.search(r"[ऀ-ॿ]", art.title + art.html[:2000]):
        lang = "hi"
    uid = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, art.url)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    chapter = ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
               f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
               f'lang="{lang}" xml:lang="{lang}"><head><meta charset="utf-8"/><title>{e(art.title)}</title>'
               f'<link rel="stylesheet" type="text/css" href="style.css"/></head><body>{body}</body></html>')
    nav = ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
           '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
           f'<head><title>{e(art.title)}</title></head><body><nav epub:type="toc" id="toc"><ol>'
           f'<li><a href="article.xhtml">{e(art.title)}</a></li></ol></nav></body></html>')
    items = "".join(f'<item id="i{n}" href="images/{name}" media-type="image/{"png" if name.endswith(".png") else "jpeg"}"/>'
                    for n, name in enumerate(sorted(set(names.values()))))
    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f'<dc:identifier id="uid">{uid}</dc:identifier><dc:title>{e(art.title)}</dc:title>'
           f'<dc:language>{lang}</dc:language>'
           + (f"<dc:creator>{e(art.byline)}</dc:creator>" if art.byline else "")
           + (f"<dc:publisher>{e(art.site)}</dc:publisher>" if art.site else "")
           + f'<dc:source>{e(art.url)}</dc:source><meta property="dcterms:modified">{now}</meta></metadata>'
           '<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
           '<item id="css" href="style.css" media-type="text/css"/>'
           f'<item id="art" href="article.xhtml" media-type="application/xhtml+xml"/>{items}</manifest>'
           '<spine><itemref idref="art"/></spine></package>')
    container = ('<?xml version="1.0" encoding="utf-8"?>\n<container version="1.0" '
                 'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                 '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                 '</rootfiles></container>')
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", CSS.replace("font-family: sans-serif;", ""), compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/article.xhtml", chapter, compress_type=zipfile.ZIP_DEFLATED)
        for name in sorted(set(names.values())):
            z.write(os.path.join(folder, name), f"OEBPS/images/{name}", compress_type=zipfile.ZIP_STORED)


def file_name(art: Article, fmt: str) -> str:
    from .utils import sanitize_filename
    stem = sanitize_filename(art.title or art.site or "Article")[:120].strip(" .") or "Article"
    return stem + FORMATS.get(fmt, FORMATS["pdf"])[1]


def save(art: Article, folder: str, fmt: str = "pdf", settings=None, item=None,
         stop: threading.Event | None = None, name: str = "") -> str:
    """Write the article (with its pictures) into `folder` as PDF or EPUB; never overwrites. Returns the path."""
    from .utils import unique_path
    fmt = fmt if fmt in FORMATS else "pdf"
    os.makedirs(folder, exist_ok=True)
    target = str(unique_path(folder, name or file_name(art, fmt)))
    with tempfile.TemporaryDirectory(prefix="udp_article_") as tmp:
        names = _fetch_images(art, tmp, settings, item, stop) if settings is not None else {}
        art.images = list(names.values())
        if stop is not None and stop.is_set():
            raise InterruptedError("Stopped")
        part = target + ".part"
        try:
            (_save_epub if fmt == "epub" else _save_pdf)(art, tmp, names, part)
            os.replace(part, target)
        finally:
            if os.path.exists(part):
                os.remove(part)
    return target


# ---------------------------------------------------------------- Phase 95: a page printed as the browser shows it
_PRINT_WORTH = ("No article text was found", "The page is empty")
_WALL_TEXT = ("verify you are human", "checking your browser", "just a moment", "enable javascript and cookies",
              "access denied", "attention required", "are you a robot", "unusual traffic", "please complete the security check")


def worth_printing(message: str) -> bool:
    """An article that couldn't be found in the page as sent – the browser may build it (not a login or a wall)."""
    return any(m in message for m in _PRINT_WORTH)


def page_file_name(url: str) -> str:
    from .utils import sanitize_filename
    p = urlparse(url)
    tail = [x for x in p.path.split("/") if x]
    base = (tail[-1] if tail else p.hostname or "page").rsplit(".", 1)[0]
    base = re.sub(r"[-_]+", " ", base).strip() or "page"
    return sanitize_filename(f"{base[:80]} – {(p.hostname or '').removeprefix('www.')}.pdf")


def printed_wall(pdf_path: str) -> bool:
    """The printed page is a "prove you are a person" check, not the page (little text, a known phrase)."""
    try:
        import pymupdf
        with pymupdf.open(pdf_path) as d:
            text = " ".join(d[i].get_text() for i in range(min(d.page_count, 2))).lower()
            pages = d.page_count
    except Exception:  # noqa: BLE001
        return False
    return pages <= 2 and len(text.split()) < 120 and any(w in text for w in _WALL_TEXT)
