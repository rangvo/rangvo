"""Phase 145b: the next part of a series, found by its file's name in the same folder ("Show S01E04 …", "Show 1x04",
"Show Episode 4", "Show - 04") – only when the name says so, never just the next file."""
from __future__ import annotations

import os
import re

_NUMBERED = (
    re.compile(r"^(?P<show>.*?)\bs(?P<season>\d{1,2})[ ._-]*e(?P<ep>\d{1,3})\b", re.I),
    re.compile(r"^(?P<show>.*?)\b(?P<season>\d{1,2})x(?P<ep>\d{2,3})\b", re.I),
    re.compile(r"^(?P<show>.*?)\b(?:episode|ep|part|lecture|lesson|class|chapter|পর্ব|भाग)[ ._-]*(?P<ep>\d{1,4})\b", re.I),
    re.compile(r"^(?P<show>.+?)[ ._]-[ ._](?P<ep>\d{1,3})\b(?![ ._]*(?:p|k)\b)", re.I),
)


def parse(name: str) -> tuple[str, int, int] | None:
    """(show, season, episode) – or None when the name has no episode in it."""
    stem = os.path.splitext(os.path.basename(name))[0]
    for rx in _NUMBERED:
        m = rx.search(stem)
        if m:
            show = re.sub(r"[\W_]+", " ", re.sub(r"\[[^\]]*\]", " ", m.group("show"))).strip().casefold()
            return show, int(m.groupdict().get("season") or 0), int(m.group("ep"))
    return None


def next_of(path: str, exts) -> str:
    """The file with the next episode ("" = none): the next number, or the first of the next season."""
    here = parse(path)
    if here is None:
        return ""
    folder = os.path.dirname(os.path.abspath(path))
    later = []
    try:
        names = os.listdir(folder)
    except OSError:
        return ""
    for n in names:
        if os.path.splitext(n)[1].lower() not in exts:
            continue
        got = parse(n)
        if got and got[0] == here[0] and got[1:] > here[1:]:
            later.append((got[1:], n))
    if not later:
        return ""
    (season, ep), n = min(later)
    if (season == here[1] and ep == here[2] + 1) or (season == here[1] + 1 and ep <= 1):
        return os.path.join(folder, n)
    return ""                                               # (one is missing between them: better to stop than to jump)
