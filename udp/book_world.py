"""The Library's online half (Phase 47): what the world is reading, book news, and the stories behind your books.

* **Popular Now** – Open Library's trending list (`/trending/daily|weekly|monthly.json`: what people add to their
  reading logs on openlibrary.org), cached on this PC (6 h / 1 day / 2 days) and shown from the cache when offline.
* **Details of a world book** – the Open Library work (description, subjects), its real **ratings** and reading-log
  counts, a typical page count / ISBN / publisher from its editions; covers by cover ID from covers.openlibrary.org.
* **Book World → News** – the books sections of free public feeds (The Guardian, Literary Hub, Open Culture, NPR):
  headline, source, date and a short snippet; the full article is read on demand with the app's article reader
  (`article.fetch`, as when saving a news article) and always credited with a link to the original.
* **Book World → Behind your books** – Wikipedia's article about the books you're reading (search + summary; the full
  text on demand), credited (CC BY-SA 4.0).

Privacy: these requests carry nothing about you – the app's name, and your optional contact (Settings → Find Files)
only to Open Library and Wikipedia, which ask apps for one. The one exception is "Behind your books": the titles
(and authors) of the books you're reading are sent to Wikipedia as search words; it has its own switch. Each part
has a switch in Settings → Library.

Security: every request goes through finder.Net (https only, public addresses only – checked at connect time –, no
cookies, size limits, redirects re-checked); feeds are parsed by lxml with entities and network off; text shown in
the app is plain (tags stripped) or the article reader's cleaned HTML with pictures, scripts and frames removed.
"""
from __future__ import annotations

import difflib
import hashlib
import html
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, urlparse

OL = "https://openlibrary.org"
COVERS = "https://covers.openlibrary.org"
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_PAGE = "https://en.wikipedia.org/wiki/"
PERIODS = {"daily": "Today", "weekly": "This week", "monthly": "This month"}
PERIOD_AGE = {"daily": 6 * 3600, "weekly": 24 * 3600, "monthly": 48 * 3600}
NEWS_AGE = 3 * 3600
WORK_AGE = 7 * 86400
STORY_AGE = 7 * 86400                   # Phase 107: a week (was a month)
NO_STORY_AGE = 7 * 86400
MAX_COVERS = 400
FEEDS = [("The Guardian", "https://www.theguardian.com/books/rss"),
         ("Literary Hub", "https://lithub.com/feed/"),
         ("Open Culture", "https://www.openculture.com/feed"),
         ("NPR Books", "https://feeds.npr.org/1032/rss.xml")]
ACCESS = {"public": "Free to read – public domain, on Open Library / Internet Archive",
          "borrowable": "Free to borrow with a free Open Library account",
          "printdisabled": "On Open Library only for print-disabled readers",
          "no_ebook": "No e-book on Open Library"}


class WorldError(Exception):
    """Shown to the user as it is."""


# ------------------------------------------------------------------ records
@dataclass
class WorldBook:
    key: str                                   # "/works/OL17930368W"
    title: str
    authors: list[str] = field(default_factory=list)
    year: int = 0
    cover_id: int = 0
    editions: int = 0
    access: str = ""                           # public | borrowable | printdisabled | no_ebook
    languages: list[str] = field(default_factory=list)
    period: str = ""
    # Phase 107: Popular now from a wider pool – where each book came from, and (Project Gutenberg) its own page,
    # cover and subjects
    source: str = ""                           # "Trending on Open Library" | "Because you read …" | "Project Gutenberg …"
    link: str = ""
    cover_url: str = ""
    subjects: list[str] = field(default_factory=list)
    downloads: int = 0

    @property
    def url(self) -> str:
        return self.link or OL + self.key

    @property
    def gutenberg(self) -> bool:
        return self.key.startswith("gutenberg:")

    @property
    def author(self) -> str:
        return ", ".join(self.authors[:3])

    @classmethod
    def from_dict(cls, d: dict) -> "WorldBook":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class WorldDetails:
    book: WorldBook
    description: str = ""
    subjects: list[str] = field(default_factory=list)
    rating: float = 0.0
    rating_count: int = 0
    want_to_read: int = 0
    reading: int = 0
    have_read: int = 0
    pages: int = 0
    isbn: str = ""
    publisher: str = ""
    edition: str = ""                         # Phase 49: "2nd revised edition" (from an edition record)
    subtitle: str = ""
    downloads: int = 0                        # Phase 107: Project Gutenberg – downloads in the last 30 days


@dataclass
class NewsItem:
    title: str
    link: str
    source: str
    published: float = 0.0
    summary: str = ""


@dataclass
class Story:
    book_id: str
    book_title: str
    wiki_title: str
    extract: str
    url: str
    kind: str = "book"                         # book | author (Phase 48: the author's article when the book has none)


# ------------------------------------------------------------------ helpers
def _dir() -> Path:
    from . import paths
    d = paths.data_dir() / "book_world"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_cache(name: str, max_age: float | None):
    p = _dir() / name
    try:
        if max_age is not None and time.time() - p.stat().st_mtime > max_age:
            return None
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_cache(name: str, obj) -> None:
    p = _dir() / name
    tmp = p.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(obj), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def _net(settings, contact: bool = True):
    from .finder import Net
    return Net(settings, contact=contact, timeout=20)


def plain(s, limit: int = 0) -> str:
    """HTML / markup → tidy plain text."""
    s = str(s or "")
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", s)
    s = re.sub(r"(?i)<\s*(br|/p|/div|/li)\s*/?>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    if re.search(r"&(?:amp|quot|apos|nbsp|#\d{2,5}|[lr]squo|[lr]dquo|[mn]dash|hellip);", s):
        s = html.unescape(s)                            # (Phase 139: some feeds write "&amp;amp;")
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r" ([.,;:!?])", r"\1", s)
    s = re.sub(r"\s*\n\s*", "\n", s).strip()
    if limit and len(s) > limit:
        s = s[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return s


def snippet(s: str, limit: int = 220) -> str:
    """The first sentence or two – a teaser, never the article."""
    raw = re.sub(r"\s+", " ", html.unescape(str(s or "")) if "&lt;" in str(s or "") else str(s or ""))
    text = plain(raw).split("\n")[0]                    # (line breaks inside a paragraph don't end it)
    return plain(text, limit)


def _desc(v) -> str:
    if isinstance(v, dict):
        v = v.get("value", "")
    text = plain(v, 6000)
    text = re.sub(r"\(\[source\]\[\d+\]\)|\[\d+\]:\s*\S+", "", text)       # Open Library's markdown footnotes
    return re.sub(r"-{5,}.*", "", text, flags=re.S).strip()


def _clean_key(key: str) -> str:
    key = str(key or "")
    if not re.fullmatch(r"/works/OL\d{1,12}W", key):
        raise WorldError("Not an Open Library book")
    return key


# ------------------------------------------------------------------ Popular Now
def parse_trending(data: dict, period: str = "") -> list[WorldBook]:
    out = []
    for w in (data or {}).get("works", [])[:60]:
        try:
            key = _clean_key(w.get("key"))
        except WorldError:
            continue
        title = plain(w.get("title"), 200)
        if not title:
            continue
        out.append(WorldBook(key=key, title=title, authors=[plain(a, 80) for a in (w.get("author_name") or [])[:4]],
                             year=int(w.get("first_publish_year") or 0), cover_id=int(w.get("cover_i") or 0),
                             editions=int(w.get("edition_count") or 0),
                             access=str(w.get("ebook_access") or "") if w.get("ebook_access") in ACCESS else "",
                             languages=[str(x)[:3] for x in (w.get("language") or [])[:12]], period=period))
    return out


def trending(period: str = "daily", settings=None, limit: int = 24, force: bool = False) -> tuple[list[WorldBook], bool]:
    """(books, fresh). From the cache when it's young enough; on a network problem the last list is used (fresh =
    False) – only with nothing cached at all is it an error."""
    if period not in PERIODS:
        period = "daily"
    name = f"trending_{period}.json"
    if not force:
        cached = _read_cache(name, PERIOD_AGE[period])
        if cached is not None:
            return parse_trending(cached, period)[:limit], True
    net = _net(settings)
    try:
        data = json.loads(net.get(f"{OL}/trending/{period}.json", params={"limit": max(limit, 24)},
                                  limit=4_000_000).decode("utf-8", "replace"))
        if not isinstance(data, dict) or "works" not in data:
            raise ValueError("unexpected answer")
        _write_cache(name, data)
        return parse_trending(data, period)[:limit], True
    except Exception as e:  # noqa: BLE001
        stale = _read_cache(name, None)
        if stale is not None:
            return parse_trending(stale, period)[:limit], False
        raise WorldError(f"Open Library couldn't be reached ({str(e)[:80]}).") from None
    finally:
        net.close()


# ------------------------------------------------------------------ Phase 107: Popular now from a wider pool
GUTENDEX = "https://gutendex.com/books/"
SUBJECT_AGE = 2 * 86400
GUTENBERG_AGE = 86400
BATCH = 24


def subject_slug(subject: str) -> str:
    s = re.sub(r"\s*--.*$", "", (subject or "").strip().lower())         # "Fiction -- History" → "fiction"
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return "_".join(s.split())[:60]


def parse_subject(data: dict, label: str) -> list[WorldBook]:
    out = []
    for w in (data or {}).get("works", [])[:40]:
        try:
            key = _clean_key(w.get("key"))
        except WorldError:
            continue
        title = plain(w.get("title"), 200)
        if not title:
            continue
        av = w.get("availability") or {}
        access = "public" if (w.get("public_scan") or av.get("is_readable")) else \
            "borrowable" if (w.get("has_fulltext") or av.get("is_lendable")) else ""
        out.append(WorldBook(key=key, title=title, authors=[plain(a.get("name"), 80) for a in (w.get("authors") or [])[:4]
                                                            if isinstance(a, dict)],
                             year=int(w.get("first_publish_year") or 0), cover_id=int(w.get("cover_id") or 0),
                             editions=int(w.get("edition_count") or 0), access=access, source=label))
    return out


def subject_books(subject: str, settings=None) -> list[WorldBook]:
    """Open Library's well-read books on a subject of your shelves (cached two days)."""
    slug = subject_slug(subject)
    if len(slug) < 3:
        return []
    label = f"Because you read {subject.split('--')[0].strip().lower()}"
    name = f"subject_{slug}.json"
    cached = _read_cache(name, SUBJECT_AGE)
    if cached is None:
        net = _net(settings, contact=False)
        try:
            cached = json.loads(net.get(f"{OL}/subjects/{slug}.json", params={"limit": 30},
                                        limit=4_000_000).decode("utf-8", "replace"))
            _write_cache(name, cached)
        except Exception:  # noqa: BLE001 - this part of the pool is simply missing today
            cached = _read_cache(name, None) or {}
        finally:
            net.close()
    return parse_subject(cached, label)


def parse_gutendex(data: dict) -> list[WorldBook]:
    out = []
    for r in (data or {}).get("results", [])[:40]:
        try:
            bid = int(r.get("id"))
        except (TypeError, ValueError):
            continue
        title = plain(r.get("title"), 200)
        if not title or bid <= 0:
            continue
        names = []
        for a in (r.get("authors") or [])[:3]:
            from .book_names import clean_author
            n = clean_author(str((a or {}).get("name") or ""))
            if n:
                names.append(n)
        out.append(WorldBook(key=f"gutenberg:{bid}", title=title, authors=names, access="public",
                             languages=[str(x)[:3] for x in (r.get("languages") or [])[:6]],
                             source="Most downloaded on Project Gutenberg",
                             link=f"https://www.gutenberg.org/ebooks/{bid}",
                             cover_url=f"https://www.gutenberg.org/cache/epub/{bid}/pg{bid}.cover.medium.jpg",
                             subjects=[plain(x, 60) for x in (r.get("subjects") or [])[:10] if isinstance(x, str)],
                             downloads=int(r.get("download_count") or 0)))
    return out


def gutenberg_popular(settings=None) -> list[WorldBook]:
    """Project Gutenberg's most downloaded free e-books (through Gutendex, its free catalogue; cached a day)."""
    name = "gutenberg_popular.json"
    cached = _read_cache(name, GUTENBERG_AGE)
    if cached is None:
        net = _net(settings, contact=False)
        try:
            cached = json.loads(net.get(GUTENDEX, params={"sort": "popular"}, limit=4_000_000)
                                .decode("utf-8", "replace"))
            _write_cache(name, cached)
        except Exception:  # noqa: BLE001
            cached = _read_cache(name, None) or {}
        finally:
            net.close()
    return parse_gutendex(cached)


def shelf_subjects(books, limit: int = 3) -> list[str]:
    """The subjects your books share most (Open Library's subject names – what the details look-up found)."""
    from collections import Counter
    c = Counter()
    for b in books:
        for x in (getattr(b, "subjects", None) or [])[:8]:
            x = str(x).split("--")[0].strip()
            if 3 <= len(x) <= 40 and x.isascii() and not re.search(r"\d|accessible|protected|lending|overdrive|"
                                                                     r"in library|reading level", x, re.I):
                c[x.lower()] += 1
    return [s for s, _n in c.most_common(limit)]


def popular(period: str, settings=None, books=(), force: bool = False) -> tuple[list[WorldBook], bool]:
    """Phase 107: the pool for Popular now – Open Library's trending list, the well-read books on the subjects of
    your shelves and Project Gutenberg's most downloaded; one copy of each book (by title). (pool, fresh)."""
    trend, fresh = trending(period, settings, 60, force)
    for b in trend:
        b.source = b.source or f"Trending on Open Library · {PERIODS.get(period, 'Today').lower()}"
    pool = list(trend)
    with ThreadPoolExecutor(max_workers=4) as ex:
        parts = list(ex.map(lambda f: f(), [lambda: gutenberg_popular(settings)] +
                            [lambda x=x: subject_books(x, settings) for x in shelf_subjects(books)]))
    for part in parts:
        pool += part
    out, seen = [], set()
    for b in pool:
        k = _norm(b.title)
        if k and k not in seen:
            seen.add(k)
            out.append(b)
    return out, fresh


def batch(pool: list[WorldBook], seen: list[str], lib=None, day: str = "", size: int = BATCH) -> tuple[list[WorldBook], list[str]]:
    """Today's next batch: the pool in today's order (a new order every day), books you have left out, the ones
    already shown today skipped – Refresh shows the next unseen batch; when all were seen it starts again.
    The sources take turns, so one batch mixes them. Returns (the batch, the new list of seen keys)."""
    import datetime as _dt
    import random as _random
    day = day or _dt.date.today().isoformat()
    if lib is not None:                             # (the Library read once, not once per book)
        have = lib.all()
        lib = type("_Have", (), {"all": lambda self: have})()
    mine = [b for b in pool if not (lib is not None and owned(lib, b))]
    by_src: dict[str, list[WorldBook]] = {}
    for b in mine:
        by_src.setdefault(b.source.split(" · ")[0], []).append(b)
    rng = _random.Random(day)
    for lst in by_src.values():
        rng.shuffle(lst)
    order = []
    lists = [by_src[k] for k in sorted(by_src)]
    while any(lists):
        for lst in lists:
            if lst:
                order.append(lst.pop(0))
    seen_today = [k for k in seen if k.startswith(day + "|")]
    shown = {k.split("|", 1)[1] for k in seen_today}
    fresh = [b for b in order if b.key not in shown]
    if not fresh:                                   # all shown today: from the start again
        seen_today, fresh = [], order
    got = fresh[:size]
    return got, seen_today + [f"{day}|{b.key}" for b in got]


def cover_file(cover_id: int, size: str = "M", settings=None) -> str:
    """The cover picture kept on this PC (fetched once by its cover ID), or "" if there is none."""
    if not cover_id or size not in ("S", "M", "L"):
        return ""
    folder = _dir() / "covers"
    folder.mkdir(exist_ok=True)
    p = folder / f"{int(cover_id)}-{size}.jpg"
    if p.exists() and p.stat().st_size > 0:
        return str(p)
    net = _net(settings, contact=False)
    try:
        data = net.get(f"{COVERS}/b/id/{int(cover_id)}-{size}.jpg", params={"default": "false"}, limit=3_000_000)
    except Exception:  # noqa: BLE001 - no cover is fine
        return ""
    finally:
        net.close()
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n") or len(data) < 600:
        return ""                                      # not a picture (or Open Library's 1×1 "no cover")
    tmp = p.with_suffix(".part")
    tmp.write_bytes(data)
    os.replace(tmp, p)
    _prune(folder)
    return str(p)


def _prune(folder: Path) -> None:
    try:
        files = sorted(folder.glob("*.jpg"), key=lambda f: f.stat().st_mtime)
        for f in files[:max(0, len(files) - MAX_COVERS)]:
            f.unlink()
    except OSError:
        pass


def cover_url_file(url: str, settings=None) -> str:
    """Phase 107: a cover given by its address (Project Gutenberg's) – kept on this PC like the others."""
    if not url.startswith("https://www.gutenberg.org/cache/epub/"):
        return ""
    folder = _dir() / "covers"
    folder.mkdir(exist_ok=True)
    p = folder / ("pg-" + hashlib.sha1(url.encode()).hexdigest()[:16] + ".jpg")
    if p.exists() and p.stat().st_size > 0:
        return str(p)
    net = _net(settings, contact=False)
    try:
        data = net.get(url, limit=3_000_000)
    except Exception:  # noqa: BLE001 - no cover is fine
        return ""
    finally:
        net.close()
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n") or len(data) < 600:
        return ""
    tmp = p.with_suffix(".part")
    tmp.write_bytes(data)
    os.replace(tmp, p)
    _prune(folder)
    return str(p)


def book_cover(b: WorldBook, size: str = "M", settings=None) -> str:
    return cover_file(b.cover_id, size, settings) if b.cover_id else cover_url_file(b.cover_url, settings)


def covers(books: list[WorldBook], settings=None, size: str = "M") -> dict[str, str]:
    """{work key: cover file} for many books, a few at a time."""
    todo = [b for b in books if b.cover_id or b.cover_url]
    with ThreadPoolExecutor(max_workers=4) as pool:
        files = list(pool.map(lambda b: book_cover(b, size, settings), todo))
    return {b.key: f for b, f in zip(todo, files) if f}


# ------------------------------------------------------------------ a world book's details
def details(book: WorldBook, settings=None) -> WorldDetails:
    if book.gutenberg:                         # Phase 107: everything came with the list
        return WorldDetails(book=book, subjects=book.subjects[:14], downloads=book.downloads,
                            description=("A free e-book from Project Gutenberg – out of copyright, yours to download "
                                         "and keep (EPUB, Kindle or plain text) from its page."))
    key = _clean_key(book.key)
    name = f"work_{key.rsplit('/', 1)[-1]}.json"
    cached = _read_cache(name, WORK_AGE)
    if cached is None:
        net = _net(settings)
        try:
            def get(path, **params):
                try:
                    return json.loads(net.get(f"{OL}{path}", params=params or None,
                                              limit=4_000_000).decode("utf-8", "replace"))
                except Exception:  # noqa: BLE001 - one missing part doesn't spoil the rest
                    return {}
            work = get(f"{key}.json")
            if not work:
                raise WorldError("Open Library couldn't be reached – try again in a moment.")
            cached = {"work": work, "ratings": get(f"{key}/ratings.json"),
                      "shelves": get(f"{key}/bookshelves.json"), "editions": get(f"{key}/editions.json", limit=20)}
            _write_cache(name, cached)
        finally:
            net.close()
    return parse_details(book, cached)


def parse_details(book: WorldBook, d: dict) -> WorldDetails:
    work = d.get("work") or {}
    r = (d.get("ratings") or {}).get("summary") or {}
    shelves = (d.get("shelves") or {}).get("counts") or {}
    eds = (d.get("editions") or {}).get("entries") or []
    pages = sorted(int(e["number_of_pages"]) for e in eds
                   if isinstance(e.get("number_of_pages"), int) and 0 < e["number_of_pages"] < 20000)
    isbn = ""
    publisher = ""
    edition = next((plain(e["edition_name"], 80) for e in eds if e.get("edition_name")), "")
    subtitle = plain(work.get("subtitle", ""), 200) or next((plain(e["subtitle"], 200) for e in eds
                                                             if e.get("subtitle") and _ascii_share(e["subtitle"])), "")
    for e in eds:
        cand = (e.get("isbn_13") or []) + (e.get("isbn_10") or [])
        if cand and not isbn:
            isbn = re.sub(r"[^0-9X]", "", str(cand[0]))[:13]
        if e.get("publishers") and not publisher:
            publisher = plain(e["publishers"][0], 80)
    try:
        rating = round(float(r.get("average") or 0), 2)
    except (TypeError, ValueError):
        rating = 0.0
    return WorldDetails(book=book, description=_desc(work.get("description")),
                        subjects=[plain(s, 60) for s in (work.get("subjects") or [])[:14] if isinstance(s, str)],
                        rating=rating, rating_count=int(r.get("count") or 0),
                        want_to_read=int(shelves.get("want_to_read") or 0),
                        reading=int(shelves.get("currently_reading") or 0),
                        have_read=int(shelves.get("already_read") or 0),
                        pages=pages[len(pages) // 2] if pages else 0, isbn=isbn, publisher=publisher,
                        edition=edition, subtitle=subtitle)


def _ascii_share(s: str) -> bool:
    """Most of it in Latin letters (so a Spanish edition's subtitle isn't shown for an English book)."""
    s = str(s or "")
    return bool(s) and sum(c.isascii() for c in s) / len(s) > 0.9


def _norm(s: str) -> str:
    s = re.split(r"[:(\[]", (s or "").lower())[0]
    return " ".join(re.sub(r"[^\w\s]", " ", s).split())


def owned(lib, book: WorldBook):
    """The same book in your Library (title matches, and the author's last name when both are known), or None."""
    t = _norm(book.title)
    last = (book.authors[0].split()[-1].lower() if book.authors and book.authors[0].split() else "")
    for b in lib.all():
        if _norm(b.title) == t and t and (not last or not b.author or last in b.author.lower()):
            return b
    return None


def free_copy_query(book: WorldBook) -> str:
    return f"{_norm(book.title)} {book.authors[0] if book.authors else ''}".strip()


# ------------------------------------------------------------------ news
_ATOM = "{http://www.w3.org/2005/Atom}"


def _when(s: str) -> float:
    s = (s or "").strip()
    if not s:
        return 0.0
    try:
        return parsedate_to_datetime(s).timestamp()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        import datetime as dt
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def parse_feed(data: bytes, source: str) -> list[NewsItem]:
    from lxml import etree
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, recover=True)
    root = etree.fromstring(data[:5_000_000], parser)
    if root is None:
        return []
    out = []
    items = root.findall(".//item") or root.findall(f".//{_ATOM}entry")
    for it in items[:40]:
        def t(*names):
            for n in names:
                el = it.find(n)
                if el is not None and (el.text or "").strip():
                    return el.text.strip()
            return ""
        link = t("link")
        if not link:
            for el in it.findall(f"{_ATOM}link"):
                if el.get("rel", "alternate") == "alternate" and el.get("href"):
                    link = el.get("href")
                    break
        link = (link or "").strip()
        if urlparse(link).scheme != "https":
            continue                                       # https links only
        title = plain(t("title", f"{_ATOM}title"), 220)
        if not title:
            continue
        summary = snippet(t("description", f"{_ATOM}summary", f"{_ATOM}content",
                            "{http://purl.org/rss/1.0/modules/content/}encoded"))
        out.append(NewsItem(title=title, link=link, source=source,
                            published=_when(t("pubDate", f"{_ATOM}updated", f"{_ATOM}published",
                                              "{http://purl.org/dc/elements/1.1/}date")),
                            summary=summary))
    return out


def news(settings=None, force: bool = False, feeds=None) -> tuple[list[NewsItem], list[str]]:
    """(newest first, problems). Each feed on its own: one that's down doesn't stop the others."""
    feeds = feeds or FEEDS
    if not force:
        cached = _read_cache("news.json", NEWS_AGE)
        if cached is not None:
            return [NewsItem(**x) for x in cached.get("items", [])], []

    def one(src):
        name, url = src
        net = _net(settings, contact=False)
        try:
            return parse_feed(net.get(url, limit=5_000_000), name), ""
        except Exception as e:  # noqa: BLE001
            return [], f"{name}: {str(e)[:60]}"
        finally:
            net.close()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one, feeds))
    items, problems, seen = [], [p for _i, p in results if p], set()
    for its, _p in results:
        for it in its:
            if it.link not in seen:
                seen.add(it.link)
                items.append(it)
    items.sort(key=lambda x: -x.published)
    items = items[:60]
    if items:
        _write_cache("news.json", {"items": [asdict(x) for x in items]})
    elif not force or len(problems) == len(feeds):
        stale = _read_cache("news.json", None)
        if stale:
            return [NewsItem(**x) for x in stale.get("items", [])], problems
    return items, problems


def opens_outside(url: str) -> bool:
    """30 Dec 2026: a link that can only be read in the browser. Google News gives no address of the article itself, only its own
    page that sends a browser on – read here it has no text, so every such story opened empty."""
    return (urlparse(url).hostname or "").lower() == "news.google.com"


def news_article(url: str, settings=None):
    """The full article for reading in the app (the article reader of Phase 37). Raises article.ArticleError."""
    from . import article
    from .finder import safe_link
    ok, why = safe_link(url)
    if not ok or urlparse(url).scheme != "https":
        raise article.ArticleError(f"That link {why or 'is not https'}.")
    return article.fetch(url, settings)


def reader_html(fragment: str) -> str:
    """The article reader's HTML made safe to show here: no pictures (they'd be fetched from the site), scripts,
    frames, forms or styles; links stay (they open in your browser)."""
    from lxml import html as lh
    if not fragment:
        return ""
    root = lh.fragment_fromstring(fragment, create_parent="div")
    for el in root.xpath("//script|//style|//iframe|//frame|//object|//embed|//form|//img|//picture|//video|"
                         "//audio|//source|//svg|//noscript|//button|//input"):
        el.drop_tree()
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for a in list(el.attrib):
            if a not in ("href",):
                del el.attrib[a]
        if el.get("href") and not el.get("href", "").startswith(("https://", "http://")):
            del el.attrib["href"]
    return lh.tostring(root, encoding="unicode")


# ------------------------------------------------------------------ the stories behind your books (Wikipedia)
def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _wiki_search(net, q: str) -> list[str]:
    s = json.loads(net.get(WIKI_API, params={"action": "query", "list": "search", "srsearch": q, "srlimit": 6,
                                             "format": "json", "formatversion": 2},
                           limit=1_000_000).decode("utf-8", "replace"))
    return [str(h.get("title", "")) for h in (s.get("query") or {}).get("search", [])]


def _wiki_intro(net, title: str) -> tuple[str, str]:
    e = json.loads(net.get(WIKI_API, params={"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1,
                                             "redirects": 1, "titles": title, "format": "json", "formatversion": 2},
                           limit=1_000_000).decode("utf-8", "replace"))
    pages = (e.get("query") or {}).get("pages") or []
    if not pages:
        return "", title
    return plain(pages[0].get("extract", ""), 1400), pages[0].get("title", title)


def story_for(book, settings=None, authors: bool = True) -> Story | None:
    """Wikipedia's article about this book – or, when the book has none (a small press, a self-published book), about
    its author (Phase 48). Only clear matches. Cached a week (Phase 107; a "nothing" for a week too)."""
    from .book_meta import is_junk_author, is_junk_title
    title = (book.title or "").strip()
    if len(_norm(title)) < 3 or is_junk_title(title):
        return None
    author = "" if is_junk_author(book.author) else (book.author or "").split(",")[0].strip()
    key = hashlib.sha1(f"v2|{title}|{author}|{authors}".lower().encode()).hexdigest()[:16]
    name = f"story_{key}.json"
    cached = _read_cache(name, STORY_AGE)
    if cached is not None:
        if cached.get("none"):
            if time.time() - cached.get("at", 0) < NO_STORY_AGE:
                return None
        else:
            return Story(book_id=book.id, book_title=book.title, wiki_title=cached["wiki_title"],
                         extract=cached["extract"], url=cached["url"], kind=cached.get("kind", "book"))
    net = _net(settings)
    try:
        found = None
        for q in (f"{_norm(title)} {_last_name(author)} book".strip(), _norm(title)):
            for wt in _wiki_search(net, q):
                if _similar(re.sub(r"\s*\(.*\)$", "", wt), title) >= 0.75 and \
                        (not author or _similar(wt, author) < 0.85):
                    found = (wt, "book")
                    break
            if found:
                break
        if not found and authors and author and len(author.split()) >= 2:
            for wt in _wiki_search(net, author):
                if _similar(re.sub(r"\s*\(.*\)$", "", wt), author) >= 0.85:
                    found = (wt, "author")
                    break
        extract, wt = _wiki_intro(net, found[0]) if found else ("", "")
        if not found or len(extract) < 80:
            _write_cache(name, {"none": True, "at": time.time()})
            return None
        url = WIKI_PAGE + quote(wt.replace(" ", "_"))
        _write_cache(name, {"wiki_title": wt, "extract": extract, "url": url, "kind": found[1]})
        return Story(book_id=book.id, book_title=book.title, wiki_title=wt, extract=extract, url=url, kind=found[1])
    finally:
        net.close()


LAST_STORY_FAILURES = [0, 0]           # (failed, asked) of the last stories() – "couldn't reach" vs "nothing found"
LAST_STORY_WHY = [""]                  # 106.1: what the last failure said (Wikimedia wanting a contact, say)


def stories(books: list, settings=None) -> list[Story]:
    out, seen = [], set()
    failed = 0
    LAST_STORY_WHY[0] = ""
    for b in books[:8]:
        try:
            s = story_for(b, settings)
        except Exception as e:  # noqa: BLE001 - one book's search failing doesn't hide the others
            s = None
            failed += 1
            LAST_STORY_WHY[0] = str(e)
        if s and s.wiki_title not in seen:                 # one author's article once, however many books
            seen.add(s.wiki_title)
            out.append(s)
    LAST_STORY_FAILURES[:] = [failed, min(len(books), 8)]
    return out


def wiki_article(wiki_title: str, settings=None) -> tuple[str, str]:
    """(plain text of the whole Wikipedia article, its address)."""
    net = _net(settings)
    try:
        e = json.loads(net.get(WIKI_API, params={"action": "query", "prop": "extracts", "explaintext": 1,
                                                 "redirects": 1, "titles": wiki_title, "format": "json",
                                                 "formatversion": 2}, limit=4_000_000).decode("utf-8", "replace"))
    finally:
        net.close()
    pages = (e.get("query") or {}).get("pages") or []
    if not pages or not pages[0].get("extract"):
        raise WorldError("Wikipedia didn't send the article – try again, or open it in your browser.")
    return plain(pages[0]["extract"], 200_000), WIKI_PAGE + quote(pages[0].get("title", wiki_title).replace(" ", "_"))


# ------------------------------------------------------------------ Phase 48: details for YOUR books
GBOOKS = "https://www.googleapis.com/books/v1/volumes"
RECHECK_AFTER = 14 * 86400           # a book nothing was found for is asked about again after two weeks


def _last_name(a: str) -> str:
    words = [w for w in re.split(r"[\s,.]+", (a or "").split(",")[0]) if len(w) > 1]
    return words[-1].lower() if words else ""


def _match(book, cand_title: str, cand_authors: list[str], via_isbn: bool = False) -> bool:
    """Only a safe match: a wrong description is worse than none."""
    from .book_meta import is_junk_author
    if via_isbn:
        return True
    ours, theirs = _norm(book.title), _norm(cand_title)
    if not ours or not theirs:
        return False
    ratio = difflib.SequenceMatcher(None, ours, theirs).ratio()
    from_file = getattr(book, "title_from", "") == "file"
    title_ok = ratio >= 0.85 or (from_file and len(theirs) >= 6 and f" {theirs} " in f" {ours} ")
    if not title_ok:
        return False
    names = " ".join(cand_authors).lower()
    author = "" if is_junk_author(book.author) else book.author
    if author:
        last = _last_name(author)
        return bool(last) and last in names
    if from_file:                     # "Atomic Habits – James Clear" (name in the file name)
        return any(_last_name(a) and _last_name(a) in ours for a in cand_authors) or \
            (ratio >= 0.95 and len(theirs.split()) >= 3)
    return ratio >= 0.95 and len(theirs.split()) >= 3


def _ol_search(net, params: dict) -> list[dict]:
    params = dict(params, limit=6, fields="key,title,subtitle,author_name,author_key,first_publish_year,isbn,"
                                          "subject,publisher,language,cover_i,ratings_average,ratings_count,"
                                          "number_of_pages_median,publish_date")
    try:
        data = json.loads(net.get(f"{OL}/search.json", params=params, limit=3_000_000).decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return []
    return [d for d in (data.get("docs") or []) if isinstance(d, dict)]


def _gb_blocked() -> bool:
    c = _read_cache("gbooks_blocked.json", 86400)
    return bool(c and c.get("blocked"))


def _gbooks(net, book, key: str = "") -> dict:
    """Google Books (a fallback for the description). Without your key Google often refuses ("quota 0") – then it
    isn't asked again for a day."""
    if not key and _gb_blocked():
        return {}
    q = f'intitle:"{_norm(book.title)[:80]}"'
    if book.author:
        q += f' inauthor:"{_last_name(book.author)}"'
    params = {"q": q, "maxResults": 5, "printType": "books"}
    if key:
        params["key"] = key
    try:
        data = json.loads(net.get(GBOOKS, params=params, limit=3_000_000).decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        if not key and ("429" in str(e) or "403" in str(e)):
            _write_cache("gbooks_blocked.json", {"blocked": True})
        return {}
    for it in (data.get("items") or [])[:5]:
        v = it.get("volumeInfo") or {}
        if not _match(book, v.get("title", ""), v.get("authors") or []):
            continue
        isbn = next((x.get("identifier", "") for x in v.get("industryIdentifiers") or []
                     if x.get("type") in ("ISBN_13", "ISBN_10")), "")
        return {"description": plain(v.get("description", ""), 4000), "publisher": plain(v.get("publisher", ""), 80),
                "year": (re.match(r"\d{4}", v.get("publishedDate", "") or "") or [""])[0] if v.get("publishedDate")
                else "", "subjects": [plain(c, 60) for c in (v.get("categories") or [])[:6]],
                "isbn": re.sub(r"[^0-9X]", "", isbn), "language": v.get("language", ""),
                "title": plain(v.get("title", ""), 200), "authors": [plain(a, 80) for a in v.get("authors") or []],
                "subtitle": plain(v.get("subtitle", ""), 200),
                "maturity": {"MATURE": "Mature content", "NOT_MATURE": "General audience"}.get(
                    v.get("maturityRating", ""), "")}
    return {}


def lookup_book(book, settings=None) -> dict:
    """What the internet knows about one of YOUR books: {title, authors, description, subjects, year, publisher,
    isbn, language, key, desc_source}. {} when there is no safe match. Asks Open Library first (ISBN, then title +
    author, then the whole file name), then Wikipedia for a description, then Google Books."""
    from .book_meta import is_junk_author, language_name
    net = _net(settings)
    try:
        cand = None
        if getattr(book, "isbn", ""):                  # the same ISBN is the same book – no title check needed
            docs = _ol_search(net, {"q": f"isbn:{book.isbn}"})
            if docs:
                cand = docs[0]
        if cand is None:
            params = {"title": _norm(book.title)[:120]}
            if book.author and not is_junk_author(book.author):
                params["author"] = _last_name(book.author)
            docs = _ol_search(net, params)
            if not docs and getattr(book, "title_from", "") == "file":
                docs = _ol_search(net, {"q": _norm(book.title)[:150]})
            cand = next((d for d in docs if _match(book, d.get("title", ""), d.get("author_name") or [])), None)
        out: dict = {}
        if cand is not None:
            try:
                key = _clean_key(cand.get("key"))
            except WorldError:
                key = ""
            isbns = [re.sub(r"[^0-9X]", "", str(x)) for x in (cand.get("isbn") or [])]
            out = {"key": key, "title": plain(cand.get("title", ""), 200),
                   "subtitle": plain(cand.get("subtitle", ""), 200),
                   "authors": [plain(a, 80) for a in (cand.get("author_name") or [])[:3]],
                   "author_keys": [str(k) for k in (cand.get("author_key") or [])[:3]
                                   if re.fullmatch(r"OL\d{1,10}A", str(k))],
                   "year": str(cand.get("first_publish_year") or ""),
                   "isbn": next((x for x in isbns if len(x) == 13), ""),
                   "isbn10": next((x for x in isbns if len(x) == 10), ""),
                   "publisher": plain((cand.get("publisher") or [""])[0], 80),
                   "subjects": [plain(x, 60) for x in (cand.get("subject") or [])[:8]],
                   "language": language_name((cand.get("language") or [""])[0]) if cand.get("language") else "",
                   "rating": round(float(cand.get("ratings_average") or 0), 2),
                   "rating_count": int(cand.get("ratings_count") or 0),
                   "cover_id": int(cand.get("cover_i") or 0),
                   "typical_pages": int(cand.get("number_of_pages_median") or 0)}
            if key:
                try:
                    wb = WorldBook(key=key, title=out["title"], authors=out["authors"])
                    d = details(wb, settings)
                    if d.description:
                        out["description"], out["desc_source"] = d.description, "openlibrary"
                    if d.subjects:
                        out["subjects"] = d.subjects[:8]
                    if d.publisher and not out["publisher"]:
                        out["publisher"] = d.publisher
                    if d.edition:
                        out["edition"] = d.edition
                    if d.subtitle and not out["subtitle"]:
                        out["subtitle"] = d.subtitle
                except Exception:  # noqa: BLE001
                    pass
        if not out.get("description"):
            try:
                st = story_for(book, settings, authors=False)
            except Exception:  # noqa: BLE001
                st = None
            if st and st.kind == "book":
                out["description"], out["desc_source"] = st.extract, "wikipedia"
        if not out.get("description"):
            gb = _gbooks(net, book, getattr(settings, "google_books_key", "") if settings is not None else "")
            if gb.get("description"):
                for k, v in gb.items():
                    if v and not out.get(k):
                        out[k] = v
                out["description"], out["desc_source"] = gb["description"], "googlebooks"
            elif gb.get("maturity") and not out.get("maturity"):
                out["maturity"] = gb["maturity"]
        return out
    finally:
        net.close()


def apply_details(lib, book, info: dict, now: float | None = None, asked: bool = True) -> bool:
    """Fill the book's EMPTY fields from a look-up (your own edits and the file's own details stay); a description
    found online replaces only one taken from the book's first pages. Returns True if anything changed."""
    from .book_meta import opening_text
    before = json.dumps([book.title, book.author, book.description, book.subjects, book.year, book.publisher,
                         book.isbn, book.language])
    if info:
        if book.title_from == "file" and info.get("title"):
            book.title = info["title"]
            book.title_from = "online"
        if not book.author and info.get("authors"):
            book.author = ", ".join(info["authors"][:2])
        desc = info.get("description", "")
        if desc and (not book.description or book.desc_source in ("", "opening")) and book.desc_source != "user":
            book.description, book.desc_source = desc[:4000], info.get("desc_source", "openlibrary")
        for f in ("year", "publisher", "isbn", "language", "subtitle", "isbn10", "edition", "maturity"):
            if info.get(f) and not getattr(book, f, ""):
                setattr(book, f, info[f])
        if info.get("rating_count"):
            book.rating, book.rating_count = info.get("rating", 0.0), info["rating_count"]
        if info.get("author_keys") and not book.author_key:
            book.author_key = info["author_keys"][0]
        if info.get("cover_id"):
            book.online_cover = info["cover_id"]
        if info.get("subjects") and not book.subjects:
            book.subjects = info["subjects"][:8]
        book.online_key = info.get("key", "") or book.online_key
    if not book.description and os.path.isfile(book.path):
        t = opening_text(book.path)
        if t:
            book.description, book.desc_source = t, "opening"
    if asked:
        book.online_checked = now or time.time()
    changed = before != json.dumps([book.title, book.author, book.description, book.subjects, book.year,
                                    book.publisher, book.isbn, book.language])
    lib.update(book, touch=False)
    return changed


def needs_details(book, now: float | None = None) -> bool:
    now = now or time.time()
    missing = not book.description or book.desc_source == "opening" or not book.subjects
    return missing and now - (book.online_checked or 0) > RECHECK_AFTER


def fill_details(lib, settings=None, limit: int = 12, pause: float = 0.6, stop=None) -> int:
    """In the background: look up the books that lack a description (a few per start, politely spaced)."""
    online = bool(getattr(settings, "library_details_online", True)) if settings is not None else True
    n = 0
    for b in sorted(lib.all(), key=lambda x: -(x.last_opened or x.added)):
        if n >= limit or (stop is not None and stop.is_set()):
            break
        if not needs_details(b) or not os.path.isfile(b.path):
            continue
        try:
            info = lookup_book(b, settings) if online else {}
        except Exception:  # noqa: BLE001
            info = {}
        if apply_details(lib, b, info, asked=online):
            n += 1
        time.sleep(pause)
    return n


# ------------------------------------------------------------------ Phase 49: authors – photo, life, other books
AUTHOR_AGE = 30 * 86400


def cached_cover(cover_id: int, size: str = "L") -> str:
    """The cover file if it was fetched already (never goes online – safe on the window thread)."""
    if not cover_id:
        return ""
    p = _dir() / "covers" / f"{int(cover_id)}-{size}.jpg"
    return str(p) if p.exists() and p.stat().st_size > 0 else ""


def _picture(net, url: str, name: str) -> str:
    """Fetch a picture once into <data>/book_world/authors (JPEG/PNG only)."""
    folder = _dir() / "authors"
    folder.mkdir(exist_ok=True)
    p = folder / name
    if p.exists() and p.stat().st_size > 0:
        return str(p)
    try:
        data = net.get(url, limit=3_000_000)
    except Exception:  # noqa: BLE001
        return ""
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n") or len(data) < 600:
        return ""
    tmp = p.with_suffix(".part")
    tmp.write_bytes(data)
    os.replace(tmp, p)
    return str(p)


def _name_similar(a: str, b: str) -> float:
    na = " ".join(re.sub(r"[^\w\s]", " ", (a or "").lower()).split())
    nb = " ".join(re.sub(r"[^\w\s]", " ", (b or "").lower()).split())
    return difflib.SequenceMatcher(None, na, nb).ratio()


def author_info(name: str, key: str = "", settings=None) -> dict:
    """Who wrote it: {name, key, bio, born, died, photo (a local file), wiki_url, works: [{key, title, cover_id,
    year}], source}. Open Library first (its author record and photo), Wikipedia for the life story and picture when
    Open Library has none. {} when the author can't be identified safely."""
    from .book_meta import is_junk_author
    name = (name or "").split(",")[0].strip()
    if not name or is_junk_author(name) or len(name) < 3:
        return {}
    net = _net(settings)
    try:
        out = {"name": name, "key": "", "bio": "", "born": "", "died": "", "photo": "", "wiki_url": "",
               "works": [], "source": ""}
        if not re.fullmatch(r"OL\d{1,10}A", key or ""):
            key = ""
            try:
                docs = json.loads(net.get(f"{OL}/search/authors.json", params={"q": name, "limit": 5},
                                          limit=2_000_000).decode("utf-8", "replace")).get("docs") or []
            except Exception:  # noqa: BLE001
                docs = []
            best = sorted((d for d in docs if _name_similar(d.get("name", ""), name) >= 0.9),
                          key=lambda d: -int(d.get("work_count") or 0))
            if best and re.fullmatch(r"OL\d{1,10}A", str(best[0].get("key", ""))):
                key = best[0]["key"]
        if key:
            out["key"] = key
            try:
                a = json.loads(net.get(f"{OL}/authors/{key}.json", limit=2_000_000).decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                a = {}
            if a:
                out["name"] = plain(a.get("name", name), 120) or name
                out["bio"] = _desc(a.get("bio"))[:3000]
                out["born"] = plain(a.get("birth_date", ""), 40)
                out["died"] = plain(a.get("death_date", ""), 40)
                wiki = str(a.get("wikipedia", "") or "")
                out["wiki_url"] = wiki if wiki.startswith("https://") else ""
                photo = next((int(x) for x in (a.get("photos") or []) if isinstance(x, int) and x > 0), 0)
                if photo:
                    out["photo"] = _picture(net, f"{COVERS}/a/id/{photo}-M.jpg", f"ol{photo}.jpg")
                out["source"] = "openlibrary"
            try:
                w = json.loads(net.get(f"{OL}/search.json", params={
                    "author_key": key, "sort": "editions", "limit": 14,
                    "fields": "key,title,cover_i,first_publish_year"}, limit=2_000_000).decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                w = {}
            seen = set()
            for d in w.get("docs") or []:
                t = plain(d.get("title", ""), 160)
                nt = _norm(t)
                if not t or nt in seen or not re.fullmatch(r"/works/OL\d{1,12}W", str(d.get("key", ""))):
                    continue
                seen.add(nt)
                out["works"].append({"key": d["key"], "title": t, "cover_id": int(d.get("cover_i") or 0),
                                     "year": int(d.get("first_publish_year") or 0)})
                if len(out["works"]) >= 8:
                    break
        if not out["bio"] or not out["photo"]:            # Wikipedia: the life story and a picture
            try:
                for wt in _wiki_search(net, name)[:4]:
                    if _name_similar(re.sub(r"\s*\(.*\)$", "", wt), name) < 0.88:
                        continue
                    e = json.loads(net.get(WIKI_API, params={
                        "action": "query", "prop": "extracts|pageimages", "exintro": 1, "explaintext": 1,
                        "piprop": "thumbnail", "pithumbsize": 320, "redirects": 1, "titles": wt, "format": "json",
                        "formatversion": 2}, limit=1_000_000).decode("utf-8", "replace"))
                    pg = ((e.get("query") or {}).get("pages") or [{}])[0]
                    if not out["bio"] and len(pg.get("extract", "")) > 80:
                        out["bio"] = plain(pg["extract"], 3000)
                        out["source"] = out["source"] or "wikipedia"
                    thumb = str((pg.get("thumbnail") or {}).get("source", ""))
                    if not out["photo"] and thumb.startswith("https://upload.wikimedia.org/"):
                        out["photo"] = _picture(net, thumb, "wp" + hashlib.sha1(thumb.encode()).hexdigest()[:16]
                                                + (".png" if thumb.lower().endswith(".png") else ".jpg"))
                    out["wiki_url"] = out["wiki_url"] or WIKI_PAGE + quote(pg.get("title", wt).replace(" ", "_"))
                    break
            except Exception:  # noqa: BLE001
                pass
        if not (out["key"] or out["bio"] or out["photo"]):
            return {}
        return out
    finally:
        net.close()


def fill_authors(lib, settings=None, limit: int = 10, pause: float = 0.5) -> int:
    """In the background: photos and life stories of the authors on your shelf (each asked once a month)."""
    from .book_meta import is_junk_author
    if settings is not None and not getattr(settings, "library_details_online", True):
        return 0
    n, done = 0, set()
    for b in sorted(lib.all(), key=lambda x: -(x.last_opened or x.added)):
        name = (b.author or "").split(",")[0].strip()
        if n >= limit or not name or name in done or is_junk_author(name):
            continue
        done.add(name)
        known = lib.get_author(name)
        if known and time.time() - known.get("checked", 0) < AUTHOR_AGE:
            continue
        try:
            info = author_info(name, getattr(b, "author_key", ""), settings)
        except Exception:  # noqa: BLE001
            info = {}
        info["checked"] = time.time()
        lib.set_author(name, info)
        n += 1
        time.sleep(pause)
    return n


def fetch_online_cover(book, settings=None) -> str:
    """For a book whose file has no cover picture (many EPUB / MOBI / FB2 / text files): Open Library's cover."""
    cid = int(getattr(book, "online_cover", 0) or 0)
    return cover_file(cid, "L", settings) if cid else ""
