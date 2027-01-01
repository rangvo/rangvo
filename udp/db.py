"""SQLite persistence for downloads and converter jobs (survives restarts)."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from pathlib import Path

from . import paths, secret_store
from .models import DownloadItem

# Phase 26: logins and archive passwords are stored encrypted (Windows DPAPI, like the settings) – and cleared
# altogether once a download has finished (manager.py)
SECRET_ITEM_FIELDS = ("cookies", "archive_password")


def _seal(d: dict) -> dict:
    if any(d.get(k) for k in SECRET_ITEM_FIELDS):
        d = dict(d)
        for k in SECRET_ITEM_FIELDS:
            if isinstance(d.get(k), str) and d[k]:
                d[k] = secret_store.protect(d[k])
    return d


def _unseal(d: dict) -> dict:
    for k in SECRET_ITEM_FIELDS:
        if isinstance(d.get(k), str) and d[k]:
            d[k] = secret_store.unprotect(d[k])
    return d


class Database:
    def __init__(self, path: str | Path | None = None):
        self.path = str(path or paths.db_file())
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS downloads (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, data TEXT NOT NULL)")

    # ------------------------------------------------------------ downloads
    def save(self, item: DownloadItem) -> None:
        self.save_raw(item.id, item.to_dict())

    def save_raw(self, item_id: str, data_dict: dict) -> None:
        data = json.dumps(_seal(data_dict))
        with self._lock:
            self._conn.execute(
                "INSERT INTO downloads(id, data) VALUES(?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data=excluded.data", (item_id, data))

    @contextlib.contextmanager
    def together(self):
        """Phase 140: many saves written to the disk as one (hundreds of links added at once held the window for 1.3 s on a
        USB disk: each was a write of its own)."""
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            self._conn.execute("BEGIN")
            try:
                yield
            finally:
                self._conn.execute("COMMIT")

    def save_many(self, items: list[DownloadItem]) -> None:
        rows = [(i.id, json.dumps(_seal(i.to_dict()))) for i in items]
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.executemany(
                    "INSERT INTO downloads(id, data) VALUES(?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET data=excluded.data", rows)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def delete(self, item_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM downloads WHERE id=?", (item_id,))

    def load_all(self) -> list[DownloadItem]:
        with self._lock:
            rows = self._conn.execute("SELECT data FROM downloads").fetchall()
        items = []
        for (data,) in rows:
            try:
                items.append(DownloadItem.from_dict(_unseal(json.loads(data))))
            except Exception:
                continue
        items.sort(key=lambda i: (i.position, i.created_at))
        return items

    def drop_test_leftovers(self) -> int:
        """Phase 61: downloads a test run left in the real list before Phase 61 (saved in a test's temporary folder,
        which is gone) are removed – called once when the app starts, never by the tests' own lists."""
        from .paths import is_test_leftover
        junk = [i.id for i in self.load_all() if is_test_leftover(i.save_dir)]
        for i in junk:
            self.delete(i)
        return len(junk)

    # ----------------------------------------------------------------- jobs
    def save_job(self, job_id: str, data: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO jobs(id, data) VALUES(?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data=excluded.data", (job_id, json.dumps(data)))

    def delete_job(self, job_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))

    def load_jobs(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT data FROM jobs").fetchall()
        out = []
        for (data,) in rows:
            try:
                out.append(json.loads(data))
            except Exception:
                pass
        return out

    def close(self) -> None:
        with self._lock:
            self._conn.close()
