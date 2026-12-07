"""Spelling that understands what you meant (Phase 91) – offline, on the CPU, free word lists.

People spell the way a word *sounds* to them ("fone", "definately", "becuase"), slip onto the key next door
("thw"), or type a real word that is wrong in its sentence ("I want to by a book"). A plain dictionary only finds
words a letter or two away and ranks them by how common they are. Here every suggestion is weighed four ways:

* **how it sounds** – a sounds-like key (ph = f, c before e/i = s, silent k / w / gh, vowels after the first letter
  dropped …): "fone" and "phone" share it, so "phone" comes first even though "fine" is one letter closer;
* **the keys** – a letter swapped for its neighbour on the keyboard, or two letters swapped, costs less than a
  random change;
* **the sentence** – how often the word follows the word before it and comes before the word after it (pairs of
  words counted in Google Books): "to by a" → "to buy a";
* **how common it is** – among equals, the everyday word.

Real words that are wrong in their sentence are found for the usual mix-ups (by / buy, their / there, your /
you're, then / than, lose / loose …): one is flagged (in blue) only when the other is far more usual between the
same two words.

The word lists are SymSpell's (MIT): ~82,800 English words with how often they are used (Google Books Ngram,
CC BY 3.0, checked against SCOWL) and ~243,000 word pairs. They are downloaded once (6 MB, checked by SHA-256)
into the app's data folder; until then pyspellchecker's list (already installed) finds the misspelt words and
the sounds-like and keyboard ranking still work. Your own words (Add to dictionary) are kept in my_words.txt.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import threading
import urllib.request

from . import paths

log = logging.getLogger(__name__)

BASE = "https://raw.githubusercontent.com/wolfgarbe/SymSpell/master/SymSpell/"
FILES = {"words": ("frequency_dictionary_en_82_765.txt",
                   "c604e1121e398ae7c7fbf777f11e0a0f2fa66eda932cb9fba1321466cf3acd7b"),
         "pairs": ("frequency_bigramdictionary_en_243_342.txt",
                   "fd892a160184101dd7ae807ac5a302d01fcea1c47304181a8ed7ed9c94545bcd")}
WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’]*[A-Za-z]|[A-Za-z]")

# real words people mix up – only these are judged by their sentence (anything else would flag good English)
CONFUSED = [("by", "buy", "bye"), ("their", "there", "they're"), ("your", "you're"), ("its", "it's"),
            ("to", "too", "two"), ("then", "than"), ("know", "no"), ("hear", "here"), ("write", "right"),
            ("weather", "whether"), ("peace", "piece"), ("lose", "loose"), ("affect", "effect"),
            ("accept", "except"), ("advice", "advise"), ("whose", "who's"), ("were", "where", "we're"),
            ("quite", "quiet"), ("brake", "break"), ("passed", "past"), ("principal", "principle"),
            ("stationary", "stationery"), ("desert", "dessert"), ("cite", "site", "sight"), ("sell", "cell"),
            ("week", "weak"), ("meet", "meat"), ("buy", "by"), ("our", "are"), ("of", "off"), ("form", "from")]
CONFUSION = {}
for _set in CONFUSED:
    for _w in _set:
        CONFUSION.setdefault(_w, set()).update(x for x in _set if x != _w)

# a contraction is judged as its two words (the word pairs have no apostrophes)
EXPAND = {"it's": ("it", "is"), "you're": ("you", "are"), "they're": ("they", "are"), "we're": ("we", "are"),
          "who's": ("who", "is")}
MARGIN = 10          # (the other word must fit this many times better between the same neighbours)

_ROWS = ["qwertyuiop", "asdfghjkl", "zxcvbnm"]
NEAR = {}
for _r, _row in enumerate(_ROWS):
    for _c, _ch in enumerate(_row):
        near = set()
        for dr in (-1, 0, 1):
            rr = _r + dr
            if 0 <= rr < len(_ROWS):
                for dc in (-1, 0, 1):
                    cc = _c + dc + (0 if dr == 0 else (0 if dr > 0 else 0))
                    if 0 <= cc < len(_ROWS[rr]) and (rr, cc) != (_r, _c):
                        near.add(_ROWS[rr][cc])
        NEAR[_ch] = near


def folder():
    d = paths.data_dir() / "spelling"
    d.mkdir(parents=True, exist_ok=True)
    return d


def have_lists() -> bool:
    return all((folder() / name).exists() for name, _sha in FILES.values())


def download(progress=None, timeout: float = 60) -> None:
    """The two word lists, once (checked against their SHA-256; a wrong file is never kept)."""
    for k, (name, sha) in enumerate(FILES.values()):
        dest = folder() / name
        if dest.exists():
            continue
        tmp = str(dest) + ".part"
        h = hashlib.sha256()
        req = urllib.request.Request(BASE + name, headers={"User-Agent": "Rangvo"})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:   # noqa: S310 (fixed address)
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
        if h.hexdigest() != sha:
            os.remove(tmp)
            raise RuntimeError("The word list isn't the expected file (its SHA-256 differs) – nothing was kept")
        os.replace(tmp, dest)
        if progress:
            progress((k + 1) / len(FILES))


# ------------------------------------------------------------------ how a word sounds
_SOUND_RULES = [(r"^kn", "n"), (r"^wr", "r"), (r"^ps", "s"), (r"^x", "s"), (r"^wh", "w"), (r"ph", "f"),
                (r"gh(?=[^aeiouy]|$)", ""), (r"tch", "ch"), (r"dge", "j"), (r"sch", "sk"), (r"ck", "k"),
                (r"th", "0"), (r"sh", "%"), (r"ch", "&"), (r"c(?=[eiy])", "s"), (r"c", "k"), (r"q", "k"),
                (r"x", "ks"), (r"z", "s"), (r"(?<=.)[aeiouy]+", ""), (r"(.)\1+", r"\1")]
_SOUND_RE = [(re.compile(p), r) for p, r in _SOUND_RULES]          # (Phase 92: compiled once – 2× quicker)
_NOT_AZ = re.compile(r"[^a-z]")
_VOWELS = re.compile(r"[aeiouy]")
SOUND_VERSION = 4                    # (the sounds-like key changed: the saved index is made again)


def sound(word: str) -> str:
    """A sounds-like key: words that sound alike share it ("phone" and "fone" → "fn")."""
    w = _NOT_AZ.sub("", word.lower())
    if not w:
        return ""
    for pat, rep in _SOUND_RE:
        w = pat.sub(rep, w)
    return w[:1] + _VOWELS.sub("", w[1:])


def typing_distance(a: str, b: str) -> float:
    """How far one spelling is from another, counting the slips people make as cheaper: a neighbouring key
    (0.6), two letters swapped (0.7), a doubled or missing double letter (0.5); other changes cost 1."""
    a, b = a.lower(), b.lower()
    n, m = len(a), len(b)
    d = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = float(i)
    for j in range(m + 1):
        d[0][j] = float(j)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            ca, cb = a[i - 1], b[j - 1]
            if ca == cb:
                sub = 0.0
            elif cb in NEAR.get(ca, ()):
                sub = 0.6
            else:
                sub = 1.0
            dele = 0.5 if i > 1 and a[i - 2] == ca else 1.0                 # (a doubled letter typed once more)
            ins = 0.5 if j > 1 and b[j - 2] == cb else 1.0                  # (a double letter typed once)
            v = min(d[i - 1][j] + dele, d[i][j - 1] + ins, d[i - 1][j - 1] + sub)
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                v = min(v, d[i - 2][j - 2] + 0.7)
            d[i][j] = v
    return d[n][m]


class Speller:
    """One per app; made in the background the first time it is needed (`get()`)."""

    def __init__(self):
        self.counts: dict[str, int] = {}
        self.pairs: dict[str, int] = {}
        self.sounds: dict[str, list[str]] = {}
        self.mine: set[str] = set()
        self.ignored: set[str] = set()
        self.full = False
        self._load()

    # ---- loading
    def _load(self):
        d = folder()
        words = d / FILES["words"][0]
        if words.exists():
            with open(words, encoding="utf-8-sig") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) == 2 and parts[1].isdigit():
                        self.counts[parts[0].lower()] = int(parts[1])
            self.full = True
        else:                                     # (until the lists are here: pyspellchecker's, already installed)
            try:
                from spellchecker import SpellChecker
                sc = SpellChecker()
                self.counts = {w: int(c) for w, c in sc.word_frequency.dictionary.items() if w.isalpha()}
            except Exception:  # noqa: BLE001
                self.counts = {}
        pairs = d / FILES["pairs"][0]
        if pairs.exists():
            with open(pairs, encoding="utf-8-sig") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) == 3 and parts[2].isdigit():
                        self.pairs[f"{parts[0].lower()} {parts[1].lower()}"] = int(parts[2])
        self._n1 = float(sum(self.counts.values()) or 1)
        self._n2 = float(sum(self.pairs.values()) or 1)
        self.sounds = self._sounds_index(d)
        mine = d / "my_words.txt"
        if mine.exists():
            self.mine = {w.strip().lower() for w in mine.read_text(encoding="utf-8").splitlines() if w.strip()}

    def _sounds_index(self, d) -> dict:
        """The sounds-like index (key → words) – made once and kept in the data folder (Phase 92: making it took
        about a second of the processor each time the PDF tool opened)."""
        import json
        stamp = f"{SOUND_VERSION}:{'full' if self.full else 'basic'}:{len(self.counts)}"
        cache = d / "sounds-index.json"
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data.get("stamp") == stamp and isinstance(data.get("index"), dict):
                return data["index"]
        except (OSError, ValueError):
            pass
        index: dict[str, list[str]] = {}
        for w in self.counts:
            index.setdefault(sound(w), []).append(w)
        try:
            tmp = cache.with_suffix(".part")
            tmp.write_text(json.dumps({"stamp": stamp, "index": index}, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, cache)
        except OSError:
            pass
        return index

    def add_word(self, word: str) -> None:
        w = word.strip().lower()
        if not w or w in self.mine:
            return
        self.mine.add(w)
        with open(folder() / "my_words.txt", "a", encoding="utf-8") as f:
            f.write(w + "\n")

    def ignore(self, word: str) -> None:
        self.ignored.add(word.lower())

    # ---- checking
    def known(self, word: str) -> bool:
        w = word.lower().replace("’", "'")
        if w in self.counts or w in self.mine or w in self.ignored:
            return True
        if "'" in w:                                     # (don't / it's / James's)
            base = w.split("'")[0]
            return base in self.counts or w.endswith("'s") and base in self.counts
        return False

    def _pair(self, a: str, b: str) -> int:
        return self.pairs.get(f"{a.lower()} {b.lower()}", 0)

    def context(self, word: str, prev: str = "", nxt: str = "") -> float:
        """How well a word fits between its neighbours (log of the pair counts; 0 = no evidence)."""
        s = 0.0
        if prev:
            s += math.log1p(self._pair(prev, word))
        if nxt:
            s += math.log1p(self._pair(word, nxt))
        return s

    def candidates(self, word: str) -> set[str]:
        w = word.lower()
        letters = "abcdefghijklmnopqrstuvwxyz'"
        splits = [(w[:i], w[i:]) for i in range(len(w) + 1)]
        e1 = {a + b[1:] for a, b in splits if b} | {a + b[1] + b[0] + b[2:] for a, b in splits if len(b) > 1} | \
             {a + c + b[1:] for a, b in splits if b for c in letters} | {a + c + b for a, b in splits for c in letters}
        out = {x for x in e1 if x in self.counts}
        if len(w) <= 12:
            for x in e1:
                if len(x) < 2:
                    continue
                xs = [(x[:i], x[i:]) for i in range(len(x) + 1)]
                for a, b in xs:
                    for y in ([a + b[1:]] if b else []) + ([a + b[1] + b[0] + b[2:]] if len(b) > 1 else []):
                        if y in self.counts:
                            out.add(y)
                    if b:
                        for c in letters:
                            y = a + c + b[1:]
                            if y in self.counts:
                                out.add(y)
                    for c in letters:
                        y = a + c + b
                        if y in self.counts:
                            out.add(y)
        key = sound(w)
        out.update(self.sounds.get(key, ())[:200])
        return out

    def suggest(self, word: str, prev: str = "", nxt: str = "", n: int = 6) -> list[str]:
        """The best spellings for `word`, its neighbours considered – in the case it was typed in."""
        w = word.lower()
        key = sound(w)
        scored = []
        for c in self.candidates(w):
            if c == w:
                continue
            dist = typing_distance(w, c)
            same_sound = sound(c) == key
            if dist > 2.6 and not same_sound:
                continue
            score = -2.2 * dist + 0.22 * math.log1p(self.counts.get(c, 0)) + 0.45 * self.context(c, prev, nxt)
            if same_sound:
                score += 1.8
            scored.append((score, c))
        scored.sort(reverse=True)
        return [_case_like(word, c) for _s, c in scored[:n]]

    def fit(self, word: str, prev: str, nxt: str) -> float | None:
        """How likely a word is between its two neighbours – log P(prev word) · P(word next) / P(word), from the
        counts (a contraction as its two words: "it's" as "it is"); None when there is no evidence at all."""
        parts = EXPAND.get(word.lower(), (word.lower(),))
        first, last = parts[0], parts[-1]
        p = self._pair(prev, first) if prev else None
        q = self._pair(last, nxt) if nxt else None
        if not p and not q:
            return None
        n1, n2 = self._n1, self._n2
        s = 0.0                                          # (the chance of the words together, prev · word · next)
        if p is not None:
            s += math.log((p + 1) / n2)
        if q is not None:
            s += math.log((q + 1) / n2)
        if p is not None and q is not None:                           # (the word itself counted once)
            s -= math.log((self.counts.get(first, 0) + 1) / n1)
        if len(parts) == 2:                                          # (the pair inside: "it is")
            s += math.log((self._pair(first, last) + 1) / n2)
            if q is not None:
                s -= math.log((self.counts.get(last, 0) + 1) / n1)
            if p is not None and q is None:
                s -= math.log((self.counts.get(first, 0) + 1) / n1)
        return s

    def confusion(self, word: str, prev: str, nxt: str) -> str | None:
        """A real word that is wrong in its sentence: the usual mix-up that fits at least MARGIN times better between
        the same two words – or None. Only the known mix-ups are judged (anything else would flag good English)."""
        w = word.lower()
        alts = CONFUSION.get(w)
        if not alts or not self.pairs or not (prev or nxt):
            return None
        here = self.fit(w, prev, nxt)
        best, best_alt = None, None
        for a in alts:
            there = self.fit(a, prev, nxt)
            if there is None:
                continue
            if (here is None or there - here > math.log(MARGIN)) and (best is None or there > best):
                best, best_alt = there, a
        return _case_like(word, best_alt) if best_alt else None

    def check(self, text: str) -> list[tuple[int, int, str, str]]:
        """(start, end, word, "spelling" | "sentence") for each doubtful word of a text."""
        found = []
        words = [(m.start(), m.end(), m.group()) for m in WORD_RE.finditer(text)]
        for i, (a, b, w) in enumerate(words):
            if len(w) == 1 or w.isupper() and len(w) <= 5:              # (I, a, abbreviations)
                continue
            if not self.known(w):
                if w[:1].isupper() and i and text[max(0, a - 2):a].strip() not in (".", "!", "?", ""):
                    continue                                          # (a name in the middle of a sentence)
                found.append((a, b, w, "spelling"))
                continue
            prev = words[i - 1][2] if i and _same_sentence(text, words[i - 1][1], a) else ""
            nxt = words[i + 1][2] if i + 1 < len(words) and _same_sentence(text, b, words[i + 1][0]) else ""
            if self.confusion(w, prev, nxt):
                found.append((a, b, w, "sentence"))
        return found

    def neighbours(self, text: str, start: int, end: int) -> tuple[str, str]:
        """The words before and after a word of a text (within its sentence)."""
        before = [m for m in WORD_RE.finditer(text[:start])]
        after = WORD_RE.search(text, end)
        prev = before[-1].group() if before and _same_sentence(text, before[-1].end(), start) else ""
        nxt = after.group() if after and _same_sentence(text, end, after.start()) else ""
        return prev, nxt


def _same_sentence(text: str, a: int, b: int) -> bool:
    return not re.search(r"[.!?;:\n]", text[a:b])


def _case_like(model: str, word: str) -> str:
    if model.isupper() and len(model) > 1:
        return word.upper()
    if model[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


_speller: Speller | None = None
_lock = threading.Lock()


def get(wait: bool = True) -> Speller | None:
    """The app's speller (made once; with wait=False None until it is ready – made in the background)."""
    global _speller
    if _speller is not None:
        return _speller
    if not wait:
        if not _lock.locked():
            threading.Thread(target=get, daemon=True).start()
        return None
    with _lock:
        if _speller is None:
            _speller = Speller()
    return _speller


def reload() -> None:
    """After the word lists arrived."""
    global _speller
    with _lock:
        _speller = Speller()
