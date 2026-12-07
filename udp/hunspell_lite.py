"""Phase 96 – a small reader for Hunspell dictionaries (the owner: *"whatever the improvement … same effective for
other languages, especially for Bengali and Hindi"*): enough of the format to say whether a word is a real word of
the language – the stems of the .dic file and the suffix / prefix rules of the .aff file, applied the way Hunspell
applies them (one suffix, one prefix, the two combined when both allow it).

The dictionaries are LibreOffice's (GPL-2.0-or-later): Hindi `hi_IN` (Red Hat / the Indic community), Bengali
`bn_BD` (Ankur Bangla). They are not shipped with the app – downloaded once, on demand, into the app's data
folder with their licence text (`spelling/<code>/`), like the English word lists of Phase 91.

(spylls, MPL-2.0, was tried first: it could not read bn_BD.aff – its rule groups are written "SFX X Y 2$".)"""
from __future__ import annotations

import os
import re
import threading
import unicodedata
import urllib.request

BASE = "https://raw.githubusercontent.com/LibreOffice/dictionaries/master/{code}/{name}"
LANGS = {"hin": "hi_IN", "ben": "bn_BD"}


class Dictionary:
    def __init__(self, aff: str, dic: str):
        self.stems: dict[str, str] = {}
        self.sfx: dict[str, list] = {}                   # (the added ending → rules)
        self.pfx: dict[str, list] = {}
        self.cross: dict[str, bool] = {}
        self._read_aff(aff)
        self._read_dic(dic)
        self.sfx_lens = sorted({len(k) for k in self.sfx}, reverse=True)
        self.pfx_lens = sorted({len(k) for k in self.pfx}, reverse=True)

    # ------------------------------------------------------------------ files
    def _read_aff(self, path: str) -> None:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                parts = norm(raw).split("#", 1)[0].split()         # (one way of writing য়, ड़ … everywhere)
                if len(parts) < 4 or parts[0] not in ("SFX", "PFX"):
                    continue
                kind, flag = parts[0], parts[1]
                if re.fullmatch(r"[YN]", parts[2]) and re.match(r"\d", parts[3]):
                    self.cross[flag] = parts[2] == "Y"           # (the group's head: "SFX X Y 2")
                    continue
                strip = "" if parts[2] == "0" else parts[2]
                add, _sl, more = parts[3].partition("/")       # ("ের/i": the ending, then the flags of
                add = "" if add == "0" else add                 #  the endings that may follow it)
                cond = parts[4] if len(parts) > 4 else "."
                try:
                    rx = re.compile((cond + "$") if kind == "SFX" else ("^" + cond))
                except re.error:
                    rx = re.compile(".")
                table = self.sfx if kind == "SFX" else self.pfx
                table.setdefault(add, []).append((flag, strip, rx, more))

    def _read_dic(self, path: str) -> None:
        with open(path, encoding="utf-8", errors="replace") as fh:
            first = True
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                if first and line.isdigit():
                    first = False
                    continue
                first = False
                word, _sl, flags = line.partition("/")
                word = norm(word.strip())
                if word and " " not in word:                     # (two-word entries are not single words)
                    flags = flags.split()[0] if flags.split() else ""
                    self.stems[word] = self.stems.get(word, "") + flags

    # ------------------------------------------------------------------ lookup
    def _stem_with(self, stem: str, flag: str) -> bool:
        return flag in self.stems.get(stem, "\0")

    def _suffix_ok(self, word: str, need_cross: bool = False, outer: str = "") -> bool:
        """`word` = a stem + one ending (+ a second ending on top of it: Hunspell's two-fold suffixes – the first
        ending's flags say which may follow). With `outer`, only endings that allow that outer ending count."""
        for n in self.sfx_lens:
            if n > len(word):
                continue
            end = word[len(word) - n:] if n else ""
            for flag, strip, rx, more in self.sfx.get(end, ()):
                if need_cross and not self.cross.get(flag, False):
                    continue
                if outer and outer not in more:
                    continue
                stem = word[:len(word) - n] + strip
                if not stem or not rx.search(stem):
                    continue
                if self._stem_with(stem, flag):
                    return True
                if not outer and stem != word and self._suffix_ok(stem, need_cross, outer=flag):
                    return True
        return False

    def known(self, word: str) -> bool:
        w = norm(word)
        if not w:
            return False
        if w in self.stems:
            return True
        if self._suffix_ok(w):
            return True
        for n in self.pfx_lens:                           # (a prefix – alone, or with a suffix)
            if n > len(w):
                continue
            start = w[:n]
            for flag, strip, rx, _more in self.pfx.get(start, ()):
                rest = strip + w[n:]
                if not rest or not rx.search(rest):
                    continue
                if self._stem_with(rest, flag):
                    return True
                if self.cross.get(flag, False) and self._suffix_ok(rest, need_cross=True):
                    return True
        return False


def norm(word: str) -> str:
    return unicodedata.normalize("NFC", word or "")


# ------------------------------------------------------------------ on demand, once
_LOCK = threading.Lock()
_LOADED: dict[str, Dictionary | None] = {}


def folder(code: str) -> str:
    from .spelling import folder as base
    return os.path.join(base(), LANGS.get(code, code))


def have(code: str) -> bool:
    name = LANGS.get(code)
    return bool(name) and all(os.path.exists(os.path.join(folder(code), name + ext)) for ext in (".aff", ".dic"))


def download(code: str, progress=None) -> str:
    """Fetch the language's dictionary (with its licence text) into the app's data folder."""
    name = LANGS[code]
    out = folder(code)
    os.makedirs(out, exist_ok=True)
    files = [name + ".aff", name + ".dic", "COPYING"]
    for i, f in enumerate(files):
        target = os.path.join(out, f)
        if os.path.exists(target) and os.path.getsize(target) > 0:
            continue
        tmp = target + ".part"
        with urllib.request.urlopen(BASE.format(code=name, name=f), timeout=60) as r, open(tmp, "wb") as fh:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                fh.write(chunk)
        os.replace(tmp, target)
        if progress:
            progress((i + 1) / len(files))
    return out


def get(code: str, fetch: bool = False) -> Dictionary | None:
    """The language's dictionary (None when it isn't downloaded and `fetch` is False, or when it can't be)."""
    with _LOCK:
        if code in _LOADED:
            return _LOADED[code]
        name = LANGS.get(code)
        if not name:
            return None
        if not have(code):
            if not fetch:
                return None
            try:
                download(code)
            except OSError:
                _LOADED[code] = None
                return None
        try:
            d = Dictionary(os.path.join(folder(code), name + ".aff"), os.path.join(folder(code), name + ".dic"))
        except OSError:
            d = None
        _LOADED[code] = d
        return d
