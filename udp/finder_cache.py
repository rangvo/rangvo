"""Find Files – files found before, kept for 7 days on this PC (Phase 105).

A search shows at once the files earlier searches found for the same words (in any order, in either script), while
the sources are asked again; what they answer now replaces them. Nothing is fetched to keep this list fresh – a file
is looked at again when you can see it or download it. Kept in `finder_cache.db` in the app's data folder (SQLite,
with its full-text index), never sent anywhere; Sources… → "Forget them" empties it, and turning it off there keeps
nothing at all.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
import threading
import time
from dataclasses import fields
from pathlib import Path

from . import finder as fd

KEEP_DAYS = 7
MAX_FILES = 5000
_lock = threading.Lock()
_FIELDS = {f.name for f in fields(fd.Found)}


def default_path() -> Path:
    from .paths import data_dir
    return data_dir() / "finder_cache.db"


class Cache:
    def __init__(self, path: str | Path | None = None):
        self.path = str(path or default_path())
        self.fts = True
        with self._db() as db:
            db.execute("create table if not exists files(id integer primary key, url text unique, at real, body text)")
            try:                                     # (letters in threes: Bengali and Hindi words match too)
                db.execute("create virtual table if not exists words using fts5(text, tokenize='trigram')")
            except sqlite3.OperationalError:         # (an SQLite without it: a plain table, searched more slowly)
                self.fts = False
                db.execute("create table if not exists words(rowid integer primary key, text text)")
        self.prune()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:                                 # (one transaction: written whole or not at all)
                yield db
        finally:
            db.close()                               # (never left open: Windows can then delete the file)

    def put(self, files: list[fd.Found]) -> int:
        """Keep these results (newer ones replace older copies of the same address). Returns how many."""
        now = time.time()
        n = 0
        with _lock, self._db() as db:
            for f in files:
                if not f.url or f.cover < fd.WEAK or f.earlier:
                    continue                         # (one shown from before and not found again keeps its date)
                d = f.to_dict()
                d.update(checked="", earlier=False)
                body = json.dumps(d, ensure_ascii=False)
                text = " ".join(x for x in (f.title, f.author, f.name, (f.about or "")[:200]) if x).lower()
                row = db.execute("select id from files where url=?", (f.url,)).fetchone()
                if row:
                    db.execute("update files set at=?, body=? where id=?", (now, body, row[0]))
                    db.execute("update words set text=? where rowid=?", (text, row[0]))
                else:
                    cur = db.execute("insert into files(url, at, body) values(?,?,?)", (f.url, now, body))
                    db.execute("insert into words(rowid, text) values(?,?)", (cur.lastrowid, text))
                n += 1
        return n

    def similar(self, text: str, kind: str = "any", language: str = "", limit: int = 60) -> list[fd.Found]:
        """Files found before that have all your words (fresher than 7 days, of the type you chose), best first."""
        q, kind, exts = fd.parse_query(text, kind)
        try:
            from . import translit
            variants = translit.query_variants(q)
        except Exception:  # noqa: BLE001
            variants = [q]
        since = time.time() - KEEP_DAYS * 86400
        ids: dict[int, None] = {}
        with _lock, self._db() as db:
            for v in variants:
                # (split at spaces and punctuation only – the vowel signs of Bengali and Hindi stay in the word)
                words = [w for w in re.split(r"[\s,.;:!?()\[\]{}\"'/\\|_+*-]+", v.lower()) if w and w not in fd._STOP]
                if not words:
                    continue
                long_ = [w for w in words if len(w) >= 3]
                short = [w for w in words if len(w) < 3]
                if self.fts and long_:
                    sql = "select rowid from words where words match ?"
                    args: list = [" AND ".join('"' + w.replace('"', '""') + '"' for w in long_)]
                else:
                    sql, args = "select rowid from words where 1=1", []
                    short = words
                for w in short:
                    sql += " and text like ?"
                    args.append(f"%{w}%")
                for (rid,) in db.execute(sql + " limit 400", args):
                    ids[rid] = None
            rows = []
            for rid in list(ids)[:400]:
                r = db.execute("select at, body from files where id=? and at>=?", (rid, since)).fetchone()
                if r:
                    rows.append(r)
        out = []
        for at, body in rows:
            try:
                f = fd.Found(**{k: v for k, v in json.loads(body).items() if k in _FIELDS})
            except (TypeError, ValueError):
                continue
            if exts is not None and f.ext not in exts:
                continue
            if language and fd.has_language(f, language) is False:
                continue
            f.match, f.cover, f.why = fd.match_detail(q, f.title, f.author, f.about)
            if f.cover < fd.WEAK:
                continue
            f.earlier = True
            f.note = (f.note + " · " if f.note else "") + "found by an earlier search " + _ago(at)
            out.append(f)
        return fd.arrange(out, language)[:limit]

    def prune(self) -> None:
        """Results older than 7 days go; at most the newest 5,000 are kept."""
        since = time.time() - KEEP_DAYS * 86400
        with _lock, self._db() as db:
            old = [r[0] for r in db.execute("select id from files where at<? or id not in "
                                            "(select id from files order by at desc limit ?)", (since, MAX_FILES))]
            for i in old:
                db.execute("delete from files where id=?", (i,))
                db.execute("delete from words where rowid=?", (i,))

    def clear(self) -> None:
        with _lock, self._db() as db:
            db.execute("delete from files")
            db.execute("delete from words")

    def count(self) -> int:
        with _lock, self._db() as db:
            return int(db.execute("select count(*) from files").fetchone()[0])


def _ago(at: float) -> str:
    days = int((time.time() - at) // 86400)
    return "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"
