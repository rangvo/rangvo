"""Phase 145b: the words of a song – from an .lrc file beside it, or from the song's own tag – as lines with their times, the
same as a film's subtitles (spoken.py), so that the same list follows them and a click goes there."""
from __future__ import annotations

import os
import re

from . import vsubs

_TIME = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_WORD = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")                  # ("enhanced" .lrc: a time before each word)
_TAG = re.compile(r"^\[([a-zA-Z#]+):(.*)\]\s*$")
LONGEST = 12.0                                                           # a line stays at most so long (a solo follows)


def parse(text: str) -> list[tuple[float, float, str]]:
    """[(start, end, words)] in the order of time; a text without times gives [] (see `plain`)."""
    shift, found = 0.0, []
    for ln in text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        ln = ln.strip()
        tag = _TAG.match(ln)
        if tag and not _TIME.match(ln):
            if tag.group(1).lower() == "offset":
                try:
                    shift = -float(tag.group(2)) / 1000.0                  # (+ = earlier)
                except ValueError:
                    pass
            continue
        times, at = [], 0
        while (m := _TIME.match(ln, at)) is not None:                      # (one line sung several times)
            times.append(int(m.group(1)) * 60 + int(m.group(2)) + (float("0." + m.group(3)) if m.group(3) else 0.0))
            at = m.end()
            while at < len(ln) and ln[at] == " ":
                at += 1
        words = _WORD.sub("", ln[at:]).strip()
        found += [(t, re.sub(r"\s+", " ", words)) for t in times]
    found = sorted((max(0.0, t + shift), w) for t, w in found)
    out = []
    for i, (t, w) in enumerate(found):
        end = next((u for u, _w in found[i + 1:] if u > t), t + LONGEST)
        if w:                                                             # (an empty line ends the one before it)
            out.append((t, min(end, t + LONGEST), w))
    return out


def plain(text: str) -> list[str]:
    """The lines of words without times."""
    return [ln.strip() for ln in text.replace("\r", "\n").split("\n") if ln.strip() and not _TAG.match(ln.strip())]


def beside(song: str) -> str:
    """The .lrc of this song: the same name in the same folder ("" = none)."""
    p = os.path.splitext(song)[0]
    return next((p + e for e in (".lrc", ".LRC") if os.path.isfile(p + e)), "")


def of(song: str, tag: str = "") -> tuple[list[tuple[float, float, str]], list[str]]:
    """(lines with times, or lines without) of a song: its .lrc, else the words in its own tag."""
    text = ""
    path = beside(song)
    if path:
        try:
            text = vsubs.read_text(path)
        except (OSError, UnicodeError):
            text = ""
    for t in (text, tag or ""):
        if t.strip():
            cues = parse(t)
            return cues, ([] if cues else plain(t))
    return [], []
