"""Global search of your own files (Phase 43).

One place to find anything you already have — your download history (kept in `udp.db`) and your Library — without
remembering which page it is on. Pure, offline and testable: it is handed the records and returns ranked hits; the
palette (`gui/global_search.py`) shows them with the same "Act on this file" verbs as everywhere else. It reads
nothing from the network and only checks whether a path still exists on disk.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass


@dataclass
class Hit:
    title: str
    subtitle: str          # author, the link, or the folder – whatever helps tell two files apart
    path: str              # the local file ("" if the download has no file yet)
    source: str            # "Library" or "Download"
    status: str = ""       # a download's status (so an unfinished one is shown as such)
    ref: str = ""          # the Library book id or the download id (to select it on its page)
    score: float = 0.0
    exists: bool = False


def _hay(*parts: str) -> str:
    return " ".join(p for p in parts if p).lower()


def find(query: str, downloads, books, limit: int = 40) -> list[Hit]:
    """Rank the user's own files against the words. `downloads` are DownloadItem-like (path, filename, url,
    page_url, category, status, id); `books` are Book-like (path, title, author, tags, id). All words must appear;
    a word in the name/title counts double, a title that starts with or equals the query ranks higher. A file that
    is both a download and a Library book is shown once (the Library entry wins)."""
    q = (query or "").strip().lower()
    tokens = [t for t in re.split(r"\s+", q) if t]
    if not tokens:
        return []
    hits: dict[str, Hit] = {}

    def consider(key, title, subtitle, path, source, status, ref, hay):
        if not all(t in hay for t in tokens):
            return
        name = (title or os.path.basename(path or "")).lower()
        score = float(sum(2 if t in name else 1 for t in tokens))
        if name.startswith(tokens[0]):
            score += 2
        if name == q:
            score += 5
        prev = hits.get(key)
        if prev is None or score > prev.score:
            exists = False
            if path:
                try:
                    exists = os.path.exists(path)
                except OSError:
                    exists = False
            hits[key] = Hit(title or os.path.basename(path or "") or "(untitled)", subtitle, path or "",
                            source, status, ref, score, exists)

    for b in books:
        path = getattr(b, "path", "") or ""
        key = os.path.normcase(path) if path else "lib:" + getattr(b, "id", "")
        consider(key, getattr(b, "title", ""),
                 getattr(b, "author", "") or (os.path.dirname(path) if path else ""),
                 path, "Library", "", getattr(b, "id", ""),
                 _hay(getattr(b, "title", ""), getattr(b, "author", ""),
                      " ".join(getattr(b, "tags", None) or []), os.path.basename(path)))

    for it in downloads:
        path = getattr(it, "path", "") or ""
        key = os.path.normcase(path) if path else "dl:" + getattr(it, "id", "")
        if key in hits:                                  # already a Library book at this path – keep that entry
            continue
        name = getattr(it, "filename", "") or os.path.basename(path)
        url = getattr(it, "url", "") or getattr(it, "page_url", "")
        consider(key, name, url or getattr(it, "save_dir", "") or "", path, "Download",
                 getattr(it, "status", ""), getattr(it, "id", ""),
                 _hay(name, getattr(it, "url", ""), getattr(it, "page_url", ""), getattr(it, "category", "")))

    return sorted(hits.values(), key=lambda h: (-h.score, h.title.lower()))[:limit]
