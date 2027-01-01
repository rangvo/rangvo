"""Bookshelf: every book/document you read, with author, tags, favourites, reading position,
bookmarks and notes – synced across PCs through a cloud folder (OneDrive / Dropbox / Google Drive
desktop folder) and/or a WebDAV server (Nextcloud, many NAS boxes).

Phase 46: each book also keeps what it says about itself (description, series, language, publisher, year, ISBN,
subjects – `book_meta.extract`), when it was finished, and a **reading history** (`sessions` table: which book, which
day, how long, from which page to which) for the reading calendar, the streak and "minutes today". The history stays
on this PC (it is not part of the sync file).
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import os
import re
import random
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import paths
from .formats import BOOK_EXTS

log = logging.getLogger(__name__)
SYNC_FILE = "UniversalDownloaderPro-library.json"
META_V = 4                 # bump to re-read every book's details once (Library.backfill_meta); 2 = Phase 48 titles,
#                            3 = Phase 49 (word count, own cover, opening lines without legal notices),
#                            4 = Phase 107 (catalogue names split and cleaned – udp/book_names.py)
READ_DAY_MIN_S = 60        # a day counts as "read" (streak, calendar dot) from one minute of reading


# Phase 102: author names that only say "nobody known" – the PDF's or e-book's maker filled in a placeholder, the
# program's name or the PC's user (English, Bengali, Hindi)
_NO_AUTHOR = {
    "unknown", "unknown author", "author unknown", "not known", "author not known", "anonymous", "anon", "anonym",
    "n a", "na", "none", "nil", "null", "author", "authors",
    "admin", "administrator", "user", "owner", "default", "guest", "windows user", "microsoft office user",
    "microsoft word", "microsoft", "adobe", "acrobat", "pdf", "test", "untitled", "no author",
    "অজ্ঞাত", "অজানা", "লেখক অজানা", "अज्ञात", "लेखक अज्ञात", "अनाम",
}


def unknown_author(name: str) -> bool:
    """True for "Unknown", "Anonymous", "Microsoft Office User", "admin", "—", "?" and the like."""
    import unicodedata                       # (punctuation and symbols out; Bengali / Hindi vowel signs stay)
    n = "".join(" " if unicodedata.category(c)[0] in "PSZC" else c for c in (name or "").casefold())
    n = " ".join(n.split())
    return not n or n in _NO_AUTHOR or bool(re.fullmatch(r"(user|admin|pc|lenovo|dell|hp|asus|acer)\s?\d*", n))


@dataclass
class Book:
    path: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    title: str = ""
    author: str = ""
    fmt: str = ""
    pages: int = 0
    tags: list[str] = field(default_factory=list)
    favorite: bool = False
    added: float = field(default_factory=time.time)
    last_opened: float = 0.0
    page: int = 0
    progress: float = 0.0
    font_size: float = 11.0
    theme: str = ""
    bookmarks: list[dict] = field(default_factory=list)      # {"page": n, "label": str}
    notes: list[dict] = field(default_factory=list)          # {"page": n, "text": str} (non-PDF notes)
    updated: float = field(default_factory=time.time)
    # Phase 46 – what the file says about itself (book_meta.extract), and when you finished it
    description: str = ""
    series: str = ""
    series_index: float = 0.0
    language: str = ""
    publisher: str = ""
    year: str = ""
    isbn: str = ""
    subjects: list[str] = field(default_factory=list)
    finished: float = 0.0
    meta_v: int = 0
    # Phase 48
    title_from: str = ""          # where the title came from: meta (the file's own) | file (its name) | user | online
    fp: str = ""                  # book_meta.fingerprint – finds the file again after a rename / move
    desc_source: str = ""         # file | openlibrary | wikipedia | googlebooks | opening (its first pages) | user
    online_key: str = ""          # the Open Library work it was matched to ("" = none)
    online_checked: float = 0.0   # when the internet was last asked about it
    # Phase 49 – the complete overview
    subtitle: str = ""
    isbn10: str = ""
    edition: str = ""             # "2nd revised edition"
    maturity: str = ""            # Google Books' "General audience" / "Mature content" (only when known)
    rating: float = 0.0           # Open Library readers' average …
    rating_count: int = 0         # … and how many rated it
    author_key: str = ""          # Open Library author ("OL…A")
    online_cover: int = 0         # Open Library cover id (used when the file has no cover picture)
    own_cover: int = -1           # the file carries a cover picture: 1 yes, 0 no, -1 unknown
    words: int = 0                # estimated from the text (0 = not counted / a scan)

    @property
    def unread(self) -> bool:
        return not self.finished and self.progress < 2 and not self.last_opened

    @property
    def done(self) -> bool:
        return bool(self.finished) or self.progress >= 99

    @property
    def key(self) -> str:
        """Same book on another PC: file name + size (paths differ between PCs)."""
        try:
            size = os.path.getsize(self.path)
        except OSError:
            size = 0
        return f"{os.path.basename(self.path).lower()}|{size}"

    def twin(self) -> Book:
        """An independent copy (Phase 143: ten times quicker than reading the row again)."""
        b = Book.__new__(Book)
        b.__dict__.update(self.__dict__)
        for k in ("tags", "bookmarks", "notes", "subjects"):
            v = getattr(self, k)
            setattr(b, k, copy.deepcopy(v) if v else [])
        return b

    @classmethod
    def from_dict(cls, d: dict) -> "Book":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


SYNCED_FIELDS = ("page", "progress", "bookmarks", "notes", "tags", "favorite", "font_size", "theme",
                 "last_opened", "finished")


class Library:
    def __init__(self, db_path: str | Path | None = None):
        self.path = str(db_path or (paths.data_dir() / "library.db"))
        self._lock = threading.RLock()
        self._writes = 0                             # (Phase 143, see all())
        self._read: tuple | None = None
        self._c = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        # 30 Dec 2026: every small change (the page a book was left at, a minute read) waited for the disk several times – a book
        # closed with 600 on the shelf took 0.96 s on the owner's PC. The way the downloads' database works (db.py): each
        # change is added to a log at once; nothing can be damaged by a power cut, at most the last moment is lost.
        try:
            self._c.execute("PRAGMA journal_mode=WAL")
            self._c.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:                        # (a folder that doesn't allow it: as before)
            log.debug("ignored error", exc_info=True)
        self._c.execute("CREATE TABLE IF NOT EXISTS books (id TEXT PRIMARY KEY, path TEXT UNIQUE, data TEXT)")
        self._c.execute("CREATE TABLE IF NOT EXISTS sessions (book_id TEXT, title TEXT, day TEXT, start REAL, "
                        "seconds REAL, page_from INTEGER, page_to INTEGER)")
        self._c.execute("CREATE INDEX IF NOT EXISTS sessions_day ON sessions(day)")
        cols = {r[1] for r in self._c.execute("PRAGMA table_info(sessions)").fetchall()}
        if "read_pages" not in cols:                 # Phase 103: pages read one after another (NULL in older rows)
            self._c.execute("ALTER TABLE sessions ADD COLUMN read_pages INTEGER")
        self._c.execute("CREATE TABLE IF NOT EXISTS wishlist (key TEXT PRIMARY KEY, data TEXT, added REAL)")
        self._c.execute("CREATE TABLE IF NOT EXISTS authors (name TEXT PRIMARY KEY, data TEXT)")      # Phase 49

    # -------------------------------------------------------------- basics
    def _save(self, b: Book) -> None:
        with self._lock:
            known = self._read is not None and self._read[0] == self._stamp()
            self._writes += 1
            data = json.dumps(asdict(b))
            self._c.execute("INSERT INTO books(id, path, data) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE "
                            "SET path=excluded.path, data=excluded.data", (b.id, b.path, data))
            if known:                                # (30 Dec: one book changed – the other 600 needn't be read again)
                books = self._read[1]
                at = next((i for i, x in enumerate(books) if x.id == b.id), -1)
                new = Book.from_dict(json.loads(data))
                self._read = (self._stamp(), [*books[:at], new, *books[at + 1:]] if at >= 0 else [*books, new])

    def _stamp(self) -> tuple:
        return self._writes, self._c.execute("PRAGMA data_version").fetchone()[0]

    def all(self) -> list[Book]:
        """Every book – each call its own copies, so a changed one isn't kept until update()."""
        with self._lock:
            # Phase 143: the Library's pages ask for all books ten times to be drawn once (500 books: 0.15 s of reading the
            # same rows). Read again only when something was written – here, or by another connection (data_version).
            stamp = self._stamp()
            if self._read is None or self._read[0] != stamp:
                rows = self._c.execute("SELECT data FROM books").fetchall()
                self._read = (stamp, [Book.from_dict(json.loads(r[0])) for r in rows])
            books = self._read[1]
        return [b.twin() for b in books]

    def get(self, book_id: str) -> Book | None:
        with self._lock:
            r = self._c.execute("SELECT data FROM books WHERE id=?", (book_id,)).fetchone()
        return Book.from_dict(json.loads(r[0])) if r else None

    def by_path(self, path: str) -> Book | None:
        with self._lock:
            r = self._c.execute("SELECT data FROM books WHERE path=?", (os.path.abspath(path),)).fetchone()
        return Book.from_dict(json.loads(r[0])) if r else None

    def update(self, b: Book, touch: bool = True) -> None:
        if touch:
            b.updated = time.time()
        self._save(b)

    def remove(self, book_id: str) -> None:
        with self._lock:
            self._writes += 1
            self._c.execute("DELETE FROM books WHERE id=?", (book_id,))

    # -------------------------------------------------------------- adding
    def add(self, path: str) -> Book | None:
        path = os.path.abspath(path)
        if os.path.splitext(path)[1].lower() not in BOOK_EXTS or not os.path.isfile(path):
            return None
        existing = self.by_path(path)
        if existing:
            return existing
        # updated=0: nothing changed on this PC yet, so synced positions/bookmarks win
        b = Book(path=path, fmt=os.path.splitext(path)[1].lstrip(".").upper(), updated=0.0)
        try:
            from . import reader_formats as rf
            if rf.converted(path):                       # (Phase 64: Word / DjVu – without converting it now)
                meta = rf.metadata(path)
                b.title, b.author, b.pages = meta["title"], meta["author"], meta["pages"]
            else:
                import pymupdf
                with pymupdf.open(path) as d:
                    meta = d.metadata or {}
                    b.title = (meta.get("title") or "").strip()
                    b.author = (meta.get("author") or "").strip()
                    b.pages = d.page_count
        except Exception:  # noqa: BLE001 - still add it; the reader will show the error
            log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
        self._apply_meta(b)
        self._fix_names(b)
        self._save(b)
        if not getattr(self, "_bulk", False):          # (a whole folder: tidied once at the end)
            try:
                self.tidy_authors()                     # (Phase 107: the same spelling as your other books by them)
                b = self.get(b.id) or b
            except Exception:  # noqa: BLE001
                log.debug("ignored error", exc_info=True)
        return b

    @staticmethod
    def _fix_names(b: Book) -> None:
        """Phase 48: a title a design / office tool wrote ("Untitled (1080 × 1920 px)") is replaced by the file's name;
        so is a computer account written as the author ("Administrator"). Phase 107: catalogue names read field by
        field ("Title -- Surname, Name -- 2016 -- Publisher -- isbn13 … -- checksum"), titles in capitals and
        "(Bengali Edition)" tidied, "Surname, Name, 1924-1988" written as people write it; the year, publisher, ISBN
        and language the name gives fill only empty fields."""
        from .book_meta import clean_meta_title, fingerprint, is_junk_author, is_junk_title
        from .book_names import clean_author, clean_title, parse_file_name
        named = parse_file_name(b.path)
        if b.title_from != "user":
            if b.title and not is_junk_title(b.title) and b.title_from != "file":
                b.title, lang = clean_title(clean_meta_title(b.title))
                b.title_from = b.title_from or "meta"
                if lang and not b.language:
                    b.language = lang
            elif b.title_from != "online" or not b.title:
                b.title, b.title_from = named["title"] or b.title, "file"
        if b.author and is_junk_author(b.author):
            b.author = ""
        if b.author:
            b.author = clean_author(b.author)              # ("Author Unknown", "None" → no author)
        if not b.author and named["author"]:
            b.author = named["author"]
        for k in ("year", "publisher", "isbn", "language"):
            if named[k] and not getattr(b, k):
                setattr(b, k, named[k])
        if not b.fp:
            b.fp = fingerprint(b.path)
        if not b.words:                                       # Phase 49: length in words → reading time
            from .book_meta import count_words, has_cover
            b.words = count_words(b.path)
            if b.own_cover < 0:
                b.own_cover = has_cover(b.path)

    @staticmethod
    def _apply_meta(b: Book) -> None:
        """Phase 46: fill the book's details from the file (only empty fields – your own edits stay)."""
        from .book_meta import extract
        m = extract(b.path)
        for k, v in m.items():
            if k in ("title", "author"):
                if not getattr(b, k):
                    setattr(b, k, v)
            elif not getattr(b, k):
                setattr(b, k, v)
                if k == "description":
                    b.desc_source = "file"
        b.meta_v = META_V

    def backfill_meta(self, limit: int = 200) -> int:
        """Books added before Phase 46: read their details once (in the background). Returns how many."""
        n = 0
        for b in self.all():
            if n >= limit:
                break
            if b.meta_v < META_V and os.path.isfile(b.path):
                old_default = os.path.splitext(os.path.basename(b.path))[0].replace("_", " ")
                if not b.title_from and b.title == old_default:
                    b.title_from = "file"                      # (titles made from the file name before Phase 48)
                self._apply_meta(b)
                self._fix_names(b)
                if b.desc_source == "opening":                 # Phase 49: first lines without legal notices
                    from .book_meta import opening_text
                    b.description = opening_text(b.path)
                    if not b.description:
                        b.desc_source = ""
                if b.title_from == "file":                     # the file may have been renamed meanwhile
                    from .book_names import parse_file_name
                    b.title = parse_file_name(b.path)["title"] or b.title
                self.update(b, touch=False)
                n += 1
        if n:
            self.tidy_authors()
        return n

    # ---------------------------------------------------------------- Phase 107: one name per person
    def tidy_authors(self) -> int:
        """Names that are the same person written another way ("Basu, Samaresh" / "SAMARESH BASU" / "Samaresh
        Basu") become one – the spelling to show is the one written most often, not in capitals. Returns how many
        books changed."""
        from .book_names import author_key, best_spelling
        groups: dict[str, list[Book]] = {}
        for b in self.all():
            if b.author and not unknown_author(b.author):
                groups.setdefault(author_key(b.author), []).append(b)
        n = 0
        for books in groups.values():
            spellings = {b.author for b in books}
            if len(spellings) < 2:
                continue
            best = best_spelling([b.author for b in books])
            n += self.merge_authors(sorted(spellings), best)
        # a book with no author whose title starts with the full name of an author you have – "Samaresh Basu
        # Rachanabali Vol. VII" beside other books by Samaresh Basu – is theirs (collected works carry the name)
        from .book_names import _fold
        known = {}
        for b in self.all():
            if b.author and not unknown_author(b.author) and len(b.author.split()) >= 2:
                known.setdefault(_fold(b.author), b.author)
        for b in self.all():
            if b.author and not unknown_author(b.author):
                continue
            t = _fold(b.title)
            for k, name in known.items():
                if t.startswith(k + " ") and len(t) > len(k) + 3:
                    b.author = name
                    self.update(b, touch=False)
                    n += 1
                    break
        return n

    def merge_authors(self, names, into: str) -> int:
        """Every book by one of `names` gets the author `into` (what the app knows about each name – photo, life –
        is kept under `into` when it has none). Returns how many books changed."""
        names = {x for x in names if x and x != into}
        if not names or not into:
            return 0
        n = 0
        for b in self.all():
            if b.author in names:
                b.author = into
                self.update(b, touch=False)
                n += 1
        if not self.get_author(into):
            for x in names:
                d = self.get_author(x)
                if d:
                    self.set_author(into, d)
                    break
        return n

    def near_authors(self, not_same=()) -> list[tuple[str, str]]:
        """Pairs of names that are probably one person written two ways – offered, never merged by themselves."""
        from .book_names import near_authors
        return near_authors([b.author for b in self.all() if b.author and not unknown_author(b.author)],
                            set(not_same or ()))

    def relink_missing(self, extra_folders=()) -> int:
        """Phase 48: books whose file was renamed or moved (within its folder, or into one of `extra_folders`) are
        found again by their fingerprint; a title made from the file name follows the new name. Returns how many."""
        from .book_meta import filename_title_author, fingerprint
        n = 0
        for b in self.all():
            if os.path.exists(b.path) or not b.fp:
                continue
            size = b.fp.split(":", 1)[0]
            folders = [os.path.dirname(b.path)] + [f for f in extra_folders if f]
            found = ""
            for folder in folders:
                try:
                    names = os.listdir(folder)
                except OSError:
                    continue
                for name in names:
                    p = os.path.join(folder, name)
                    try:
                        if str(os.path.getsize(p)) != size or not os.path.isfile(p):
                            continue
                    except OSError:
                        continue
                    if fingerprint(p) == b.fp:
                        found = p
                        break
                if found:
                    break
            if not found:
                continue
            dup = self.by_path(found)
            if dup and dup.id != b.id:
                if dup.progress or dup.bookmarks or dup.notes:
                    continue                                   # both have reading data: leave them to you
                self.remove(dup.id)                            # the renamed file was added again: keep the old record
            b.path = os.path.abspath(found)
            if b.title_from == "file":
                b.title = filename_title_author(found)[0]
            self.update(b)
            n += 1
        return n

    def add_folder(self, folder: str, seen=None) -> list[Book]:
        """`seen(n)`: called after each book, n = how many so far (Phase 143: from the thread that adds them)."""
        from .formats import DOCUMENT_EXTS
        added = []
        self._bulk = True
        try:
            for dp, _d, files in os.walk(folder):
                for f in files:
                    if os.path.splitext(f)[1].lower() in DOCUMENT_EXTS:
                        continue                         # (Phase 64: Word files only when you open them)
                    b = self.add(os.path.join(dp, f))
                    if b:
                        added.append(b)
                        if seen is not None:
                            seen(len(added))
        finally:
            self._bulk = False
        if added:
            try:
                self.tidy_authors()
                added = [self.get(b.id) or b for b in added]
            except Exception:  # noqa: BLE001
                log.debug("ignored error", exc_info=True)
        return added

    # ------------------------------------------------------------ browsing
    def query(self, shelf: str = "all", text: str = "") -> list[Book]:
        """shelf: all | favorites | recent | author:<name> | tag:<name> | format:<EXT>"""
        books = self.all()
        if shelf == "favorites":
            books = [b for b in books if b.favorite]
        elif shelf == "recent":
            books = sorted([b for b in books if b.last_opened], key=lambda b: -b.last_opened)[:30]
        elif shelf.startswith("author:"):
            books = [b for b in books if (b.author or "Unknown") == shelf[7:]]
        elif shelf.startswith("tag:"):
            books = [b for b in books if shelf[4:] in b.tags]
        elif shelf.startswith("format:"):
            books = [b for b in books if b.fmt == shelf[7:]]
        elif shelf.startswith("series:"):
            books = sorted([b for b in books if b.series == shelf[7:]], key=lambda b: (b.series_index, b.title))
        if text:
            t = text.lower()
            books = [b for b in books if t in f"{b.title} {b.author} {b.series} {' '.join(b.tags)}".lower()]
        if shelf != "recent" and not shelf.startswith("series:"):
            books.sort(key=lambda b: (b.title or "").lower())
        return books

    def series(self) -> list[tuple[str, int]]:
        """[(series, how many books)] for series with at least one book here."""
        counts: dict[str, int] = {}
        for b in self.all():
            if b.series:
                counts[b.series] = counts.get(b.series, 0) + 1
        return sorted(counts.items(), key=lambda t: t[0].lower())

    def formats(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for b in self.all():
            counts[b.fmt] = counts.get(b.fmt, 0) + 1
        return sorted(counts.items())

    def current(self, hidden: dict | None = None) -> Book | None:
        """The book to continue: the last one opened that isn't finished. `hidden` (Phase 102, the × on the card):
        book id -> the time it was taken off; the book comes back when it is opened again after that."""
        hidden = hidden or {}
        books = [b for b in self.all() if b.last_opened and not b.done and os.path.exists(b.path)
                 and b.last_opened > float(hidden.get(b.id, 0) or 0)]
        return max(books, key=lambda b: b.last_opened) if books else None

    def newest(self, limit: int = 24) -> list[Book]:
        return sorted(self.all(), key=lambda b: -b.added)[:limit]

    # ------------------------------------------------------- reading history (Phase 46)
    @staticmethod
    def day_of(ts: float) -> str:
        return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

    def add_session(self, book: Book, start: float, seconds: float, page_from: int, page_to: int,
                    read_pages: int | None = None) -> None:
        if seconds < 1:
            return
        with self._lock:
            self._c.execute("INSERT INTO sessions (book_id, title, day, start, seconds, page_from, page_to, "
                            "read_pages) VALUES (?,?,?,?,?,?,?,?)",
                            (book.id, book.title, self.day_of(start), start, float(seconds), int(page_from),
                             int(page_to), None if read_pages is None else int(read_pages)))

    def reading_by_day(self, first: str, last: str) -> dict[str, float]:
        """{"2026-10-27": seconds} for the days in [first, last] that have any reading."""
        with self._lock:
            rows = self._c.execute("SELECT day, SUM(seconds) FROM sessions WHERE day BETWEEN ? AND ? GROUP BY day",
                                   (first, last)).fetchall()
        return {d: float(s) for d, s in rows}

    def day_detail(self, day: str) -> list[dict]:
        """What was read on one day: [{book_id, title, seconds, page_from, page_to}], longest first."""
        with self._lock:
            rows = self._c.execute("SELECT book_id, MAX(title), SUM(seconds), MIN(page_from), MAX(page_to) "
                                   "FROM sessions WHERE day=? GROUP BY book_id ORDER BY SUM(seconds) DESC",
                                   (day,)).fetchall()
        out = []
        for bid, title, secs, pf, pt in rows:
            b = self.get(bid)
            out.append({"book_id": bid, "title": b.title if b else (title or "A removed book"),
                        "seconds": float(secs), "page_from": int(pf), "page_to": int(pt), "exists": bool(b)})
        return out

    def seconds_on(self, day: str) -> float:
        return self.reading_by_day(day, day).get(day, 0.0)

    def book_seconds(self, book_id: str) -> float:
        with self._lock:
            r = self._c.execute("SELECT SUM(seconds) FROM sessions WHERE book_id=?", (book_id,)).fetchone()
        return float(r[0] or 0)

    def streak(self, today: dt.date | None = None) -> int:
        """Days in a row with reading, up to today (today not read yet doesn't break it until it's over)."""
        today = today or dt.date.today()
        start = today - dt.timedelta(days=400)
        days = {d for d, s in self.reading_by_day(start.isoformat(), today.isoformat()).items()
                if s >= READ_DAY_MIN_S}
        d = today if today.isoformat() in days else today - dt.timedelta(days=1)
        n = 0
        while d.isoformat() in days:
            n += 1
            d -= dt.timedelta(days=1)
        return n

    # ------------------------------------------------------- authors (Phase 49: photo, life, other books)
    def get_author(self, name: str) -> dict:
        with self._lock:
            r = self._c.execute("SELECT data FROM authors WHERE name=?", ((name or "").strip(),)).fetchone()
        try:
            return json.loads(r[0]) if r else {}
        except ValueError:
            return {}

    def set_author(self, name: str, data: dict) -> None:
        with self._lock:
            self._c.execute("INSERT OR REPLACE INTO authors VALUES (?,?)",
                            ((name or "").strip(), json.dumps(data)[:60000]))

    def author_photo(self, name: str) -> str:
        p = self.get_author((name or "").split(",")[0].strip()).get("photo", "")
        return p if p and os.path.isfile(p) else ""

    MIN_S_PER_PAGE = 8.0      # Phase 103: faster than this isn't reading (a page jump, flicking through)

    def pace(self) -> float:
        """Your reading speed in minutes per page (from your own reading history; 0 = not enough yet). Phase 103:
        only pages turned one after another count (`read_pages`); older sessions, which have no such count, only
        when their pages-per-time is a believable reading speed – a jump from page 1 to 201 is left out."""
        with self._lock:
            rows = self._c.execute("SELECT seconds, page_from, page_to, read_pages FROM sessions "
                                   "WHERE page_to > page_from OR read_pages > 0").fetchall()
        secs = pages = 0.0
        for s, pf, pt, rp in rows:
            n = rp if rp is not None else (pt - pf)
            if n <= 0 or s / n < self.MIN_S_PER_PAGE:
                continue
            secs += s
            pages += n
        if pages < 10 or secs < 300:
            return 0.0
        return max(0.1, min(20.0, secs / 60 / pages))

    # ------------------------------------------------------- Want to read (Phase 47 – books you don't have yet)
    def add_wish(self, key: str, data: dict) -> None:
        """A book from Popular Now (an Open Library work: key "/works/OL…W" + its short record)."""
        with self._lock:
            self._c.execute("INSERT OR REPLACE INTO wishlist VALUES (?,?,?)",
                            (key, json.dumps(data)[:20000], time.time()))

    def remove_wish(self, key: str) -> None:
        with self._lock:
            self._c.execute("DELETE FROM wishlist WHERE key=?", (key,))

    def is_wished(self, key: str) -> bool:
        with self._lock:
            return self._c.execute("SELECT 1 FROM wishlist WHERE key=?", (key,)).fetchone() is not None

    def wishes(self) -> list[dict]:
        with self._lock:
            rows = self._c.execute("SELECT data FROM wishlist ORDER BY added DESC").fetchall()
        out = []
        for (d,) in rows:
            try:
                out.append(json.loads(d))
            except ValueError:
                continue
        return out

    # ------------------------------------------------------- "what to read next" (Phase 46)
    def suggestions(self, rng: random.Random | None = None) -> list[tuple[str, Book]]:
        """Up to three picks from your own shelf, each with why: the next book of a series you finished, the
        newest book you haven't opened, and the shortest one (a quick win)."""
        books = [b for b in self.all() if os.path.exists(b.path)]
        unread = [b for b in books if b.unread and self._in_order(b, books)]
        picks: list[tuple[str, Book]] = []
        seen: set[str] = set()

        def pick(reason, b):
            if b and b.id not in seen:
                seen.add(b.id)
                picks.append((reason, b))
        finished = sorted([b for b in books if b.done and b.series], key=lambda b: -(b.finished or b.last_opened))
        for f in finished:
            nxt = sorted([b for b in books if b.series == f.series and b.series_index > f.series_index
                          and not b.done], key=lambda b: b.series_index)
            if nxt:
                pick(f"Next in {f.series} – you finished “{f.title}”", nxt[0])
                break
        if unread:
            pick("Newest on your shelf", max(unread, key=lambda b: b.added))
            short = [b for b in unread if b.pages > 0 and b.id not in seen]
            if short:
                b = min(short, key=lambda b: b.pages)
                pick(f"A short read – {b.pages} pages", b)
        return picks[:3]

    @staticmethod
    def _in_order(b: Book, books: list[Book]) -> bool:
        """A series book is only suggested when it's the next one to read (never volume 3 before volume 2)."""
        if not b.series or not b.series_index:
            return True
        earlier = [x for x in books if x.series == b.series and 0 < x.series_index < b.series_index]
        return all(x.done for x in earlier)

    def surprise(self, rng: random.Random | None = None) -> Book | None:
        rng = rng or random.Random()
        books = [b for b in self.all() if os.path.exists(b.path)]
        pool = ([b for b in books if b.unread and self._in_order(b, books)] or [b for b in books if not b.done]
                or books)
        return rng.choice(pool) if pool else None

    def authors(self) -> list[str]:
        return sorted({b.author or "Unknown" for b in self.all()}, key=str.lower)

    def authors_split(self) -> tuple[list[str], list[str]]:
        """Phase 102 (the owner: "Author not known" sat in the middle of the list): (real authors, look-alikes of
        "not known" – "Unknown", "Anonymous", "Microsoft Office User", "admin" … – which the Library lists last)."""
        names = self.authors()
        return [a for a in names if not unknown_author(a)], [a for a in names if unknown_author(a)]

    def tags(self) -> list[str]:
        return sorted({t for b in self.all() for t in b.tags}, key=str.lower)

    # ---------------------------------------------------------------- sync
    def _export(self) -> dict:
        return {b.key: {k: getattr(b, k) for k in SYNCED_FIELDS} | {"updated": b.updated, "title": b.title}
                for b in self.all()}

    def _merge(self, remote: dict) -> int:
        """Newest change wins per book. Returns how many local books changed."""
        changed = 0
        for b in self.all():
            r = remote.get(b.key)
            if r and r.get("updated", 0) > b.updated:
                for k in SYNCED_FIELDS:
                    if k in r:
                        setattr(b, k, r[k])
                b.updated = r["updated"]
                self.update(b, touch=False)
                changed += 1
        return changed

    @staticmethod
    def _combine(a: dict, b: dict) -> dict:
        out = dict(a)
        for k, v in b.items():
            if k not in out or v.get("updated", 0) > out[k].get("updated", 0):
                out[k] = v
        return out

    def sync_folder(self, folder: str) -> int:
        """Two-way sync through a file in a cloud-synced folder."""
        os.makedirs(folder, exist_ok=True)
        f = os.path.join(folder, SYNC_FILE)
        remote = {}
        if os.path.exists(f):
            try:
                remote = json.loads(Path(f).read_text(encoding="utf-8")).get("books", {})
            except Exception:  # noqa: BLE001
                log.warning("sync file unreadable, it will be rewritten")
        changed = self._merge(remote)
        merged = self._combine(remote, self._export())
        tmp = f + ".tmp"
        Path(tmp).write_text(json.dumps({"version": 1, "books": merged}, indent=1), encoding="utf-8")
        os.replace(tmp, f)
        return changed

    def sync_webdav(self, url: str, user: str = "", password: str = "", timeout: float = 20) -> int:
        """Two-way sync through one file on a WebDAV server (Nextcloud, a NAS…).
        Phase 26: the password is never sent over plain http:// to the internet (only to a home-network address),
        and two PCs syncing at once can't overwrite each other's changes – the upload only succeeds if the file is
        still the version that was read (ETag / If-Match); otherwise it is read and merged again."""
        import httpx
        from urllib.parse import urlsplit
        target = url.rstrip("/") + "/" + SYNC_FILE
        parts = urlsplit(target)
        if parts.scheme not in ("http", "https"):
            raise ValueError("The WebDAV address must start with https://")
        if parts.scheme == "http" and user:
            from .dlna import is_home_address
            if not is_home_address(parts.hostname or ""):
                raise ValueError("Use an https:// address – over http:// your WebDAV password would travel "
                                 "unencrypted over the internet.")
        auth = (user, password) if user else None
        changed = 0
        with httpx.Client(auth=auth, timeout=timeout, follow_redirects=True) as c:
            for _attempt in range(3):
                r = c.get(target)
                if r.status_code not in (200, 404):
                    r.raise_for_status()
                remote = r.json().get("books", {}) if r.status_code == 200 else {}
                etag = r.headers.get("ETag", "") if r.status_code == 200 else ""
                changed += self._merge(remote)
                merged = self._combine(remote, self._export())
                headers = {"Content-Type": "application/json"}
                if etag:
                    headers["If-Match"] = etag
                elif r.status_code == 404:
                    headers["If-None-Match"] = "*"
                w = c.put(target, content=json.dumps({"version": 1, "books": merged}).encode(), headers=headers)
                if w.status_code == 412:                 # another PC synced in between: read and merge again
                    continue
                w.raise_for_status()
                return changed
        raise RuntimeError("Another device kept changing the sync file – try again in a moment")

    def close(self) -> None:
        with self._lock:
            self._c.close()
