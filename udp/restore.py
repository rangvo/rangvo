"""Phase 96 – honest recovery of words the reader couldn't read cleanly (the owner, 24 Nov: *"make the app capable
enough to generate or identify the unreadable texts that are either crooked or missing or got hidden due to black
spot but should not add any self made gibberish text that was never part of the document"*).

Every word the reader returns ends up in one of four states, and the state travels with the word:

* **read** – a dictionary word, a number, a name-like word, a code: kept as it is;
* **restored** – the reader got some letters wrong ("compenseted", "tne", "nis"), and the letters it *did* see,
  the dictionary and the two neighbouring words leave **one clear answer** ("compensated", "the", "his"). The
  change is marked (the word it was read as is kept beside it) – nothing is changed silently;
* **doubtful** – not a dictionary word and no single clear answer: the reading is kept as it is, marked, with the
  best guess offered as a suggestion only;
* **unreadable** – what came out is not text at all ("|", "ie x", "mO eon nlk" – the reader's noise from a stain,
  a fold or a shadow): it is **not** passed on as text. A plain-text copy says "[unreadable]" in its place; a
  searchable PDF simply has no text there.

Words **hidden under a black spot** (a stain, a redaction, a thumb): the spot is found in the picture; a word only
partly covered is restored only when its visible letters and its neighbours point to one word; a word fully
covered is never guessed – "[hidden]" stands in its place.

"One clear answer" means: the candidate differs from the reading only by letters a reader confuses (e ↔ c ↔ o,
rn ↔ m, l ↔ 1 ↔ I …) or by one more slip; and it fits its neighbours at least ten times better than the next
candidate (the word-pair counts of Google Books, Phase 91). Without the word-pair counts (not downloaded yet) the
bar is higher: only near-certain look-alike fixes.

Bullets: the reader turns a bullet into "e", "©", "°", "®", "«", "*" – often on a line of its own. These are
written as "•" (hollow ones – "o", "°" – as "◦") at the start of the line they belong to.

**Hindi and Bengali** (the owner, 25 Nov: *"same effective for other languages, especially for Bengali and
Hindi"*) are judged by the same four states with their own evidence – the language's Hunspell dictionary
(hunspell_lite.py, downloaded with the language) and the way the script is written:

* a word that *cannot* be written that way – starting with a vowel sign or a halant, two vowel signs in a row,
  Bengali and Devanagari letters mixed in one word – is the reader's slip: repaired when dropping the stray mark
  leaves a dictionary word, otherwise doubtful (or unreadable when nothing but marks is left);
* words the reader ran together (it left out a space: "ভাগকরাহয়") are cut apart only when one cut alone turns
  the run into real words – and not when a short word ("না", "को") could stand at a boundary instead ("পারবেনা"
  may be পারবে না: kept as read);
* a word not in the dictionary is restored only when **exactly one** dictionary word lies one slip away – a
  chandrabindu, anusvara or nukta the reader lost or added (বাটোয়ারা → বাঁটোয়ারা), a short / long vowel sign
  swapped (ি ↔ ী, ु ↔ ू), or one of the letters the reader confuses (ব ↔ র, ब ↔ व, घ ↔ ध …) – and no other word is
  as near. Otherwise it is kept exactly as read and marked doubtful (the dictionaries don't list every verb form:
  a word is never changed only because it is missing from a list)."""
from __future__ import annotations

import math
import re

EDGE = "\"'“”‘’()[]{}<>.,;:!?–—-।॥"
STRAY = "\\|/_~^`¦"                                     # (marks a stain or a fold leaves stuck to a word)
_SIM_GROUPS = ["ceoa", "il1|!I", "o0OQD", "s5S", "z2Z", "b6", "gq9", "B8", "a8", "uv", "nh", "tf", "tl", "ti", "rn", "kx", "hb",
               "yv", "cC", "oO", "wW", "vV", "sS", "xX", "zZ", "pP", "kK"]
SIMILAR: set[tuple[str, str]] = set()
for _g in _SIM_GROUPS:
    for _a in _g:
        for _b in _g:
            if _a != _b:
                SIMILAR.add((_a, _b))
MULTI = {("rn", "m"), ("m", "rn"), ("cl", "d"), ("d", "cl"), ("vv", "w"), ("w", "vv"), ("ri", "n"), ("n", "ri"),
         ("ii", "n"), ("n", "ii"), ("il", "u"), ("li", "n"),
         ("li", "h"), ("h", "li"), ("in", "m"), ("ii", "u"), ("u", "ii"), ("nn", "m"), ("lI", "U")}
FILLED = {"e", "©", "®", "«", "»", "•", "·", "*", "¢", "@", "€", "°e"}
HOLLOW = {"o", "O", "0", "°", "◦", "ο"}
UNREADABLE = "[unreadable]"
HIDDEN = "[hidden]"


def visual_distance(a: str, b: str) -> float:
    """How far apart two spellings are for a reader of print: a letter it confuses with another (e/c, l/1, rn/m)
    costs 0.35, two letters swapped 0.6 (a typing slip – offered, never put in by itself), any other change 1."""
    a, b = a or "", b or ""
    n, m = len(a), len(b)
    d = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        d[i][0] = float(i)
    for j in range(1, m + 1):
        d[0][j] = float(j)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            x, y = a[i - 1], b[j - 1]
            sub = 0.0 if x == y else 0.15 if x.lower() == y.lower() else 0.35 if (x, y) in SIMILAR else 1.0
            best = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + sub)
            for p, q in MULTI:                                  # rn → m, cl → d …
                lp, lq = len(p), len(q)
                if i >= lp and j >= lq and a[i - lp:i] == p and b[j - lq:j] == q:
                    best = min(best, d[i - lp][j - lq] + 0.4)
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y and x != y:
                best = min(best, d[i - 2][j - 2] + 0.6)          # (two letters swapped: "recieved")
            d[i][j] = best
    return d[n][m]


def _swapped(a: str, b: str) -> bool:
    """b is a with two neighbouring letters swapped (and nothing else)."""
    if len(a) != len(b) or a == b:
        return False
    diff = [i for i in range(len(a)) if a[i] != b[i]]
    return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]


def _variants(w: str) -> set[str]:
    """Spellings one or two look-alike letters away (the reader's usual slips) – before the dictionary filters."""
    out = {w}
    for _round in range(2):
        nxt = set()
        for v in out:
            for i, ch in enumerate(v):
                for a, b in SIMILAR:
                    if a == ch:
                        nxt.add(v[:i] + b + v[i + 1:])
            for p, q in MULTI:
                start = v.find(p)
                while start >= 0:
                    nxt.add(v[:start] + q + v[start + len(p):])
                    start = v.find(p, start + 1)
        out |= nxt
        if len(out) > 4000:
            break
    return {v.lower() for v in out}


def _split(token: str) -> tuple[str, str, str]:
    i, j = 0, len(token)
    while i < j and token[i] in EDGE:
        i += 1
    while j > i and token[j - 1] in EDGE:
        j -= 1
    return token[:i], token[i:j], token[j:]


def _case_like(model: str, word: str) -> str:
    if model.isupper() and len(model) > 1:
        return word.upper()
    if model[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


SYMBOLS = set("&%$₹€£#§+=×÷/@*°–—-")


def is_junk(token: str) -> bool:
    """Noise, not text: no letters or digits, mostly symbols, or a run of letters no language writes."""
    if token in SYMBOLS or token in ("&", "...", "…", "--"):
        return False                                      # ("&", "%", "₹" – real text)
    rest = "".join(c for c in token if c not in SYMBOLS and c not in "()[]{}.,;:")
    if rest and rest.isalnum() and len(rest) <= 4 and any(c in token for c in "()&"):
        return False                                      # ("&(e)", "94(c)", "(iii)" – references)
    core = _split(token)[1] or token
    if not core:
        return not any(c.isalnum() for c in token)
    alnum = sum(c.isalnum() for c in core)
    if alnum == 0:
        return True
    if alnum / len(core) < 0.5:
        return True
    if not core.isascii():
        return False                                      # (other scripts: judged by their own reader)
    letters = [c for c in core.lower() if c.isalpha()]
    if len(letters) >= 4 and not any(c in "aeiouy" for c in letters):
        return True                                       # (no vowel at all: "nlk", "xkcd" style noise)
    if core.isalnum() and len(core) >= 4:
        kinds = ["d" if c.isdigit() else "a" for c in core]
        flips = sum(1 for x, y in zip(kinds, kinds[1:]) if x != y)
        if flips >= 3:
            return True                                   # ("x3e8k" – but "A4", "94(c)", "21st", "B2B" are fine)
    return False


class Restorer:
    """Judges words with the app's speller (spelling.Speller – the word list and the word pairs)."""

    def __init__(self, speller=None):
        if speller is None:
            from . import spelling
            speller = spelling.get(wait=True)
        self.sp = speller
        self.pairs = bool(getattr(speller, "pairs", None))

    def known(self, core: str) -> bool:
        return bool(self.sp) and self.sp.known(core)

    def _skip(self, core: str) -> bool:
        """Not judged: numbers, codes, abbreviations, other scripts, single letters."""
        return (len(core) < 2 or not core.isascii() or any(c.isdigit() for c in core) or "(" in core or
                "&" in core or re.search(r"[\\/:@_=#]|\w\.\w", core) is not None or   # (paths, addresses, files)
                (core.isupper() and len(core) <= 6) or bool(re.fullmatch(r"[IVXLCDM]+", core)))

    def judge(self, token: str, prev: str = "", nxt: str = "") -> dict:
        """{"text", "status": read | restored | doubtful | unreadable, "was", "suggestion"}"""
        lead, core, trail = _split(token)
        out = {"text": token, "status": "read", "was": "", "suggestion": ""}
        bare = core.strip(STRAY)
        if bare != core and bare and self.sp is not None:
            if self.known(bare) or self._skip(bare):
                out.update(status="restored", was=token, text=lead + bare + trail)      # ("\Irreparable")
                return out
            if core[0] in STRAY:                            # ("\rreparable": the mark is the first letter)
                for first in "Iil":
                    if self.known(first + bare):
                        out.update(status="restored", was=token, text=lead + _case_like(core[1:] or "x", first +
                                                                                         bare) + trail)
                        if first == "I":
                            out["text"] = lead + "I" + bare + trail
                        return out
        if len(core) == 1 and core in "8@" and self.pairs:                  # ("such 8" – a lone "a" misread)
            p, n_ = _split(prev)[1].lower(), _split(nxt)[1].lower()
            if (p and self.sp._pair(p, "a") > 10000) or (n_ and self.sp._pair("a", n_) > 10000):
                out.update(status="restored", was=token, text=lead + "a" + trail)
            return out
        if is_junk(token):
            if core.isalpha() and self.sp is not None and len(core) >= 3:     # ("thts": letters – maybe "this")
                best = self.best(core, _split(prev)[1], _split(nxt)[1])
                if best is not None and best[1]:
                    out.update(status="restored", was=token, text=lead + _case_like(core, best[0]) + trail)
                    return out
            out.update(status="unreadable", was=token, text="")
            return out
        if not core or self._skip(core) or self.sp is None:
            return out
        parts = [p for p in re.split(r"[-–]", core) if p]
        if all(self.known(p) for p in parts):
            return out
        two = self.split_two(core)
        if two:
            out.update(status="restored", was=token, text=lead + two + trail)          # ("suitin" → "suit in")
            return out
        best = self.best(core, _split(prev)[1], _split(nxt)[1])
        if best is None:
            out.update(status="doubtful", suggestion="")
            return out
        word, sure = best
        word = _case_like(core, word)
        if sure:
            out.update(status="restored", was=token, text=lead + word + trail)
        else:
            out.update(status="doubtful", suggestion=lead + word + trail)
        return out

    def split_two(self, core: str) -> str | None:
        """Two words the reader ran together ("suitin", "Whatis"): both real, and seen together often (the word
        pairs) – the one split that fits clearly better than any other."""
        if not self.pairs or not core.isalpha() or len(core) < 4:
            return None
        low = core.lower()
        tries = []
        for i in range(1, len(low)):
            a, b = low[:i], low[i:]
            if (len(a) < 2 and a not in ("a", "i")) or (len(b) < 2 and b not in ("a", "i")):
                continue
            if self.known(a) and self.known(b):
                tries.append((self.sp._pair(a, b), a, b, i))
        tries.sort(reverse=True)
        if not tries or tries[0][0] < 1000 or (len(tries) > 1 and tries[1][0] * 10 > tries[0][0]):
            return None
        _n, _a, _b, i = tries[0]
        return core[:i] + " " + core[i:]

    def best(self, core: str, prev: str, nxt: str, pattern: str | None = None) -> tuple[str, bool] | None:
        """(the best spelling, whether it is the one clear answer) – None when nothing comes close.
        `pattern`: a regular expression the word must match (letters seen next to a black spot)."""
        w = core.lower()
        cands = {c for c in self.sp.candidates(w) if self.sp.known(c)}
        cands |= {v for v in _variants(w) if self.sp.known(v)}
        if pattern is not None:
            cands = {c for c in cands if re.fullmatch(pattern, c)}
        allowed = 0.75 if len(w) <= 4 else 1.5 if len(w) <= 8 else 2.2
        scored = []
        for c in cands:
            if c == w:
                continue
            d = visual_distance(w, c) if pattern is None else 0.0
            if d > allowed:
                continue
            ctx = self.sp.context(c, prev, nxt) if self.pairs else 0.0
            freq = math.log1p(self.sp.counts.get(c, 0))
            scored.append((-3.0 * d + 0.25 * freq + 0.9 * ctx, d, ctx, c))
        if not scored:
            return None
        scored.sort(reverse=True)
        top = scored[0]
        margin = (top[0] - scored[1][0]) if len(scored) > 1 else 99.0
        common = self.sp.counts.get(top[3], 0) >= 1e8          # ("and", "the", "his" – the commonest words)
        if _swapped(w, top[3]):
            return top[3], False                    # (the writer's own typing slip is the document's text: offered)
        if self.pairs:
            sure = (margin >= 2.0 and (top[2] > 0 or top[1] <= 0.4)) or (margin >= 1.5 and common and top[1] <= 0.4)
        else:
            sure = margin >= 3.0 and top[1] <= 0.4                # (no sentence evidence: look-alike fixes only)
        return top[3], sure

    def complete(self, seen: str, at_start: bool, letters: int, prev: str, nxt: str) -> str | None:
        """A word partly under a black spot: `seen` its visible letters (at its start or its end), `letters` about
        how many it has in all. The word only when exactly one fits clearly; None otherwise."""
        if self.sp is None or not seen.isalpha() or len(seen) < 3 or not self.pairs:
            return None
        lo, hi = max(len(seen) + 1, letters - 2), letters + 2
        pat = (re.escape(seen.lower()) + "[a-z]{%d,%d}" % (max(1, lo - len(seen)), max(1, hi - len(seen)))) \
            if at_start else ("[a-z]{%d,%d}" % (max(1, lo - len(seen)), max(1, hi - len(seen))) +
                              re.escape(seen.lower()))
        cands = [c for c in self.sp.counts if len(c) <= hi and re.fullmatch(pat, c)]
        scored = sorted(((0.9 * self.sp.context(c, prev, nxt) + 0.15 * math.log1p(self.sp.counts.get(c, 0)), c)
                         for c in cands), reverse=True)
        if not scored or self.sp.context(scored[0][1], prev, nxt) <= 0:
            return None
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 2.0:
            return None
        return _case_like(seen, scored[0][1])


# ------------------------------------------------------------------ Hindi, Bengali (Phase 96)
SCRIPTS = {"deva": (0x0900, 0x097F), "beng": (0x0980, 0x09FF)}
DICT_OF = {"deva": "hin", "beng": "ben"}
_VOWEL_SIGNS = {"deva": set(range(0x093A, 0x094D)) | {0x094E, 0x094F, 0x0955, 0x0956, 0x0957} - {0x093C, 0x093D},
                "beng": set(range(0x09BE, 0x09CD)) | {0x09D7}}
_HALANT = {"deva": "्", "beng": "্"}
_MARKS = {"deva": "ँंः़", "beng": "ঁংঃ়"}       # (ँ ं ः ़ / ঁ ং ঃ ়)
_DROPPED = {"deva": "ँं़", "beng": "ঁং়"}                # (lost or added by a reader)
_SWAPS = {"deva": ["िी", "ुू", "ेै", "ोौ", "ँं", "बव", "घध", "मभ",
                   "पष", "थय", "उऊ"],
          "beng": ["িী", "ুূ", "েৈ", "োৌ", "ঁং", "বর", "ঘষ", "মস",
                   "ইঈ", "উঊ"]}


def script_of(core: str) -> str | None:
    """"deva" / "beng" when the word is written mostly in that script, else None."""
    counts = {k: sum(lo <= ord(c) <= hi for c in core) for k, (lo, hi) in SCRIPTS.items()}
    k = max(counts, key=counts.get)
    return k if counts[k] and counts[k] >= 0.5 * sum(not c.isdigit() for c in core) else None


def _is_digit_word(core: str) -> bool:
    return all(c.isdigit() or c in ".,/-" for c in core)


def indic_slip(core: str, script: str) -> str | None:
    """Why the word cannot be written so (None: it can). """
    lo, hi = SCRIPTS[script]
    other = [k for k in SCRIPTS if k != script]
    if any(SCRIPTS[o][0] <= ord(c) <= SCRIPTS[o][1] for o in other for c in core):
        return "mixed"                                      # (Bengali and Devanagari letters in one word)
    if any(c.isascii() and c.isalpha() for c in core):
        return "latin"
    signs, halant, marks = _VOWEL_SIGNS[script], _HALANT[script], _MARKS[script]
    if ord(core[0]) in signs or core[0] == halant or core[0] in marks:
        return "start"                                      # (a vowel sign / halant with no letter before it)
    for a, b in zip(core, core[1:]):
        if ord(a) in signs and ord(b) in signs:
            return "signs"
        if a == halant and (ord(b) in signs or b == halant or b in marks):
            return "halant"
    return None


_SIGNS_LIST = {"deva": "\u093e\u093f\u0940\u0941\u0942\u0943\u0947\u0948\u094b\u094c\u0949",
               "beng": "\u09be\u09bf\u09c0\u09c1\u09c2\u09c3\u09c7\u09c8\u09cb\u09cc"}


def _rivals(w: str, script: str) -> set[str]:
    """Words one vowel sign away (added, dropped or changed) – not offered as fixes, but a fix is only made when
    none of these is a dictionary word too ("विभजन": विभंजन is one mark away, but विभाजन one vowel sign away –
    no single answer)."""
    signs = _SIGNS_LIST[script]
    out: set[str] = set()
    for i, c in enumerate(w):
        if c in signs:
            out.add(w[:i] + w[i + 1:])
            out |= {w[:i] + o + w[i + 1:] for o in signs if o != c}
    for i in range(1, len(w) + 1):
        if w[i - 1] not in signs and w[i - 1] != _HALANT[script]:
            out |= {w[:i] + o + w[i:] for o in signs}
    return out


def indic_candidates(core: str, script: str, dic, rivals: bool = False) -> list[str]:
    """The dictionary words one reader's slip away (see the module's text); with `rivals`, also those one vowel
    sign away."""
    from .hunspell_lite import norm
    w = norm(core)
    out: set[str] = _rivals(w, script) if rivals else set()
    for i, c in enumerate(w):                               # a mark the reader added
        if c in _DROPPED[script]:
            out.add(w[:i] + w[i + 1:])
    for i in range(1, len(w) + 1):                          # a mark it lost
        for m in _DROPPED[script]:
            out.add(w[:i] + m + w[i:])
    for pair in _SWAPS[script]:                             # look-alikes
        a, b = pair[0], pair[1]
        for i, c in enumerate(w):
            if c == a:
                out.add(w[:i] + b + w[i + 1:])
            elif c == b:
                out.add(w[:i] + a + w[i + 1:])
    out = {norm(x) for x in out if x and x != w}
    return sorted(x for x in out if indic_slip(x, script) is None and dic.known(x))


SHORT = {"deva": {"का", "की", "के", "को", "है", "हैं", "में", "से", "ने", "पर", "भी", "ही", "तो", "न", "व", "या", "जो",
                  "वह", "यह", "एक", "हो", "था", "थी", "थे", "दे", "ले", "कर"},
         "beng": {"না", "ও", "এ", "ই", "যে", "কে", "তা", "সে", "বা", "এক", "হয়", "হবে", "করে", "দেয়", "নয়", "যা",
                  "তার", "এই", "সব", "আর"}}


def split_indic(core: str, script: str, dic, most: int = 8) -> str | None:
    """Words the reader ran together (a space it left out): the one way to cut the run into the fewest real
    words – each piece a dictionary word of three letters or more, or one of the language's short words. None
    when there is no such cut, or more than one."""
    from .hunspell_lite import norm
    w = norm(core)
    n = len(w)
    if n < 5 or n > 48:
        return None
    signs, halant, marks = _VOWEL_SIGNS[script], _HALANT[script], _MARKS[script]

    def can_start(i):                                       # (a word can't begin on a vowel sign, halant, mark)
        return i == n or not (ord(w[i]) in signs or w[i] == halant or w[i] in marks)

    def ok(piece):
        return piece in SHORT[script] or (len(piece) >= 3 and dic.known(piece))
    best: list = [None] * (n + 1)                           # (fewest pieces, how many cuts give it, a cut)
    best[0] = (0, 1, [])
    for i in range(n):
        if best[i] is None or not can_start(i):
            continue
        for j in range(i + 1, min(n, i + 16) + 1):
            if not can_start(j) or not ok(w[i:j]):
                continue
            cand = (best[i][0] + 1, best[i][1], best[i][2] + [w[i:j]])
            cur = best[j]
            if cur is None or cand[0] < cur[0]:
                best[j] = cand
            elif cand[0] == cur[0]:
                best[j] = (cur[0], cur[1] + cand[1], cur[2])
    end = best[n]
    if end is None or end[0] < 2 or end[0] > most or end[1] != 1:
        return None
    pieces = end[2]
    for a, b in zip(pieces, pieces[1:]):                    # ("পারবেনা": পার + বেনা are words, but so may be
        both = a + b                                        #  পারবে + না – a verb form the list lacks: no cut)
        for i in range(1, len(both)):
            x, y = both[:i], both[i:]
            if (x, y) == (a, b) or not can_start(0) or ord(y[0]) in signs or y[0] == halant or y[0] in marks:
                continue
            if (y in SHORT[script] and len(x) >= 3) or (x in SHORT[script] and len(y) >= 3):
                return None
    return " ".join(pieces)


def judge_indic(token: str, dic=None) -> dict | None:
    """A Hindi / Bengali word judged (None: not such a word)."""
    lead, core, trail = _split(token)
    if not core or _is_digit_word(core):
        return None
    script = script_of(core)
    if script is None:
        return None
    out = {"text": token, "status": "read", "was": "", "suggestion": ""}
    slip = indic_slip(core, script)
    if slip:
        lo, hi = SCRIPTS[script]
        own = "".join(c for c in core if lo <= ord(c) <= hi)
        fixed = own
        while fixed and indic_slip(fixed, script) == "start":
            fixed = fixed[1:]
        if fixed and indic_slip(fixed, script) in ("signs", "halant"):
            signs, halant = _VOWEL_SIGNS[script], _HALANT[script]
            keep = [fixed[0]]
            for c in fixed[1:]:
                if (ord(keep[-1]) in signs and ord(c) in signs) or \
                        (keep[-1] == halant and (ord(c) in signs or c == halant or c in _MARKS[script])):
                    continue
                keep.append(c)
            fixed = "".join(keep)
        if not any(not (ord(c) in _VOWEL_SIGNS[script] or c in _MARKS[script] or c == _HALANT[script])
                   for c in fixed):
            out.update(status="unreadable", was=token, text="")       # (marks only – no letter at all)
            return out
        if dic is not None and len(fixed) >= 2 and dic.known(fixed):
            out.update(status="restored", was=token, text=lead + fixed + trail)
            return out
        out.update(status="doubtful", suggestion=lead + fixed + trail if fixed != core else "")
        return out
    if dic is None:
        return out
    parts = [p for p in re.split(r"[-–]", core) if p]
    if all(dic.known(p) or _is_digit_word(p) for p in parts):
        return out
    if len(core) < 3 or len(parts) > 1:
        return out
    two = split_indic(core, script, dic)
    if two:
        out.update(status="restored", was=token, text=lead + two + trail)          # ("ভাগকরাহয়" → "ভাগ করা হয়")
        return out
    cands = indic_candidates(core, script, dic)
    if len(cands) == 1 and indic_candidates(core, script, dic, rivals=True) != cands:
        cands = cands + ["(a rival)"]                       # (another word is as near: no single answer)
    if len(cands) == 1:
        out.update(status="restored", was=token, text=lead + cands[0] + trail)
    elif cands or len(core) >= 4:
        out.update(status="doubtful", suggestion="")      # (not in the dictionary: kept as read, marked to check)
    return out


_DICTS: dict[str, object] = {}


def indic_dictionaries() -> dict:
    """The downloaded Hindi / Bengali dictionaries ({"deva": …, "beng": …}; a missing one is left out)."""
    from . import hunspell_lite
    out = {}
    for script, code in DICT_OF.items():
        try:
            d = hunspell_lite.get(code)
        except Exception:  # noqa: BLE001 – a damaged file: that language is judged by its writing only
            d = None
        if d is not None:
            out[script] = d
    return out


# ------------------------------------------------------------------ lines
def bullets(lines: list[dict]) -> list[dict]:
    """Bullets the reader turned into letters: "e Where …" → "• Where …"; a bullet alone on its line is put in
    front of the next line."""
    out: list[dict] = []
    pending = ""
    for ln in lines:
        words = list(ln.get("words") or [{"text": t} for t in ln.get("text", "").split()])
        if not words:
            continue
        first = words[0]["text"]
        if len(first) > 1 and first[0] in "•◦▪" and first[1].isalnum():       # ("•Where": the bullet stuck on)
            w0 = words[0]
            box = w0.get("box")
            cut = (box[0] + (box[2] - box[0]) / len(first)) if box else None
            words = [dict(w0, text=first[0], status="bullet", was="",
                          **({"box": (box[0], box[1], cut, box[3])} if box else {})),
                     dict(w0, text=first[1:], **({"box": (cut, box[1], box[2], box[3])} if box else {}))] + words[1:]
            out.append(dict(ln, words=words, text=" ".join(w["text"] for w in words)))
            pending = ""
            continue
        if len(words) == 1 and (first in FILLED or first in HOLLOW or first in {"|"}):
            pending = "◦" if first in HOLLOW else "•" if first != "|" else pending
            continue
        mark = ""
        bulletish = len(first) <= 2 and all(c in "e©®«»•·*¢@€°" for c in first)       # ("@e", "e©" …)
        nxt0 = words[1]["text"][:1] if len(words) > 1 else ""
        if nxt0.isupper() or nxt0.isdigit() or (nxt0.isalpha() and not nxt0.isascii()):   # (Hindi, Bengali)
            if first in FILLED or bulletish:
                mark = "•"
            elif first in HOLLOW:
                mark = "◦"
        if mark:
            words = [dict(words[0], text=mark, status="bullet", was=first)] + words[1:]
        elif pending:
            words = [{"text": pending, "status": "bullet", "was": ""}] + words
        pending = ""
        out.append(dict(ln, words=words, text=" ".join(w["text"] for w in words)))
    return out


def restore_lines(lines: list[dict], restorer: Restorer | None = None, english: bool = True,
                  indic: dict | None = None) -> list[dict]:
    """Every word judged (see the module's text). The lines' "text" are rebuilt from the words: restored words in,
    unreadable runs as one "[unreadable]", a line that is mostly noise as "[unreadable]" alone. Hindi and Bengali
    words are judged by their own dictionaries (`indic`: {"deva": …, "beng": …}; the downloaded ones when None)."""
    lines = bullets(lines)
    if indic is None:
        indic = indic_dictionaries()
    if restorer is None and english:
        try:
            restorer = Restorer()
        except Exception:  # noqa: BLE001 – no speller: only noise and bullets are handled
            restorer = None
    flat = [w for ln in lines for w in ln["words"]]
    texts = [w["text"] for w in flat]
    i = 0
    for ln in lines:
        for w in ln["words"]:
            if w.get("status") in ("bullet", "hidden"):
                i += 1
                continue
            prev = texts[i - 1] if i > 0 else ""
            nxt = texts[i + 1] if i + 1 < len(texts) else ""
            core = _split(w["text"])[1]
            script = script_of(core) if core and not core.isascii() else None
            j = judge_indic(w["text"], indic.get(script)) if script is not None else None
            if j is not None:
                pass                                        # (Hindi / Bengali: judged by their own dictionary)
            elif restorer is not None:
                j = restorer.judge(w["text"], prev, nxt)
            else:
                junk = is_junk(w["text"])
                j = {"text": "" if junk else w["text"], "status": "unreadable" if junk else "read",
                     "was": w["text"] if junk else "", "suggestion": ""}
            w.update(j)
            i += 1
        _line_text(ln, restorer)
    return lines


def _nonsense(words: list[dict], restorer: Restorer | None) -> bool:
    """A line of the reader's noise made of short real words ("s maces mom mO eon nlk"): no two neighbours ever
    seen together in Google Books, and a third or more of its words not words at all."""
    if restorer is None or not restorer.pairs:
        return False
    toks = [(w["text"] or w.get("was") or "") for w in words if w.get("status") != "bullet"]
    if len(toks) < 3 or sum(not t.isascii() for t in toks) * 2 >= len(toks):
        return False                                        # (Hindi / Bengali lines: the English pairs can't judge)
    odd = sum(1 for w in words if w.get("status") in ("unreadable", "doubtful") or
              (len(_split(w["text"])[1]) == 1 and _split(w["text"])[1] not in "aAI&" and
               not _split(w["text"])[1].isdigit()))
    if odd * 3 < len(toks):
        return False
    low = [_split(t)[1].lower() for t in toks]
    low = [t for t in low if t.isalpha()]
    return not any(restorer.sp._pair(a, b) > 0 for a, b in zip(low, low[1:]))


def _line_text(ln: dict, restorer: Restorer | None = None) -> None:
    words = ln["words"]
    bad = sum(len(w.get("was") or "") for w in words if w.get("status") == "unreadable")
    total = sum(len(w.get("was") or w["text"]) for w in words) or 1
    if bad / total >= 0.6 or (bad and not any(w["text"] for w in words if w.get("status") != "bullet")) or \
            _nonsense(words, restorer):
        for w in words:
            if w.get("status") != "bullet":
                w.update(status="unreadable", was=w.get("was") or w["text"], text="")
        ln["text"] = UNREADABLE
        ln["unreadable"] = True
        return
    parts: list[str] = []
    for w in words:
        if w.get("status") == "unreadable":
            if not parts or parts[-1] != UNREADABLE:
                parts.append(UNREADABLE)
        elif w["text"]:
            parts.append(w["text"])
    ln["text"] = " ".join(parts)


def find_bullets(gray, lines: list[dict]) -> list[dict]:
    """Bullets the reader didn't return at all (a small round dot just left of a line's first word, nothing else
    there): put back as "•" – in any language, judged from the picture alone."""
    import cv2
    import numpy as np
    H, W = gray.shape[:2]
    for ln in lines:
        words = ln.get("words") or []
        if not words or not words[0].get("box") or words[0].get("status") == "bullet" or \
                (words[0].get("text") or "")[:1] in "•◦▪":
            continue
        x0, y0, x1, y1 = (int(v) for v in words[0]["box"])
        h = y1 - y0
        if h < 8:
            continue
        a, b = max(0, int(x0 - 2.5 * h)), max(0, int(x0 - 0.15 * h))
        if b - a < 0.3 * h:
            continue
        crop = gray[max(0, y0):min(H, y1), a:b]
        if crop.size == 0:
            continue
        paper = float(np.percentile(crop, 90))
        dark = (crop < paper - max(40.0, 0.35 * paper)).astype(np.uint8)
        n, _lab, st, cen = cv2.connectedComponentsWithStats(dark, 8)
        blobs = [i for i in range(1, n) if st[i, cv2.CC_STAT_AREA] >= 4 and          # (a piece of the first
                 st[i, cv2.CC_STAT_LEFT] + st[i, cv2.CC_STAT_WIDTH] < dark.shape[1] - 1]   #  letter: not counted)
        if len(blobs) != 1:
            continue                                         # (nothing, or other writing there: not a bullet)
        i = blobs[0]
        bw, bh, area = st[i, cv2.CC_STAT_WIDTH], st[i, cv2.CC_STAT_HEIGHT], st[i, cv2.CC_STAT_AREA]
        round_ = 0.12 * h <= bw <= 0.45 * h and 0.12 * h <= bh <= 0.45 * h and 0.7 <= bw / max(1, bh) <= 1.4
        solid = area >= 0.6 * bw * bh
        middle = 0.25 * h <= cen[i][1] <= 0.8 * h
        if round_ and solid and middle:
            bx = a + st[i, cv2.CC_STAT_LEFT]
            by = max(0, y0) + st[i, cv2.CC_STAT_TOP]
            ln["words"] = [{"text": "•", "status": "bullet", "was": "", "score": 1.0,
                            "box": (bx, by, bx + bw, by + bh)}] + words
            ln["text"] = "• " + ln.get("text", "")
    return lines


def blots(gray, ch: float) -> list[tuple[int, int, int, int]]:
    """Black spots on a page (x, y, w, h): solid dark areas bigger than a few letters – a stain, a thumb, a
    redaction – not text, not thin lines."""
    import cv2
    import numpy as np
    if ch <= 0:
        return []
    dark = (gray < 90).astype(np.uint8) * 255
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((max(3, int(ch * 0.4)),) * 2, np.uint8))
    n, _lab, st, _c = cv2.connectedComponentsWithStats(dark, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        if a >= 4 * ch * ch and min(w, h) >= 0.8 * ch and a / float(w * h) >= 0.5:
            out.append((x, y, w, h))
    return out


def mark_hidden(lines: list[dict], spots: list[tuple[int, int, int, int]], restorer: Restorer | None = None,
                char_w: float = 0.0) -> list[dict]:
    """Lines whose words have boxes ("box": (x0, y0, x1, y1), picture pixels) next to or under a black spot.

    The reader sees only what is left of a covered word: its box ends where the spot begins. So a word that is
    not a dictionary word and touches the spot's left edge is the *start* of a word (one touching its right edge,
    the *end*); it is completed only when exactly one word with those letters fits its neighbours (status
    "restored", "hidden": True). Anything else under the spot – whole words the reader never saw – is one
    "[hidden]": never guessed."""
    if not spots:
        return lines
    ends = sorted(max(w["box"][2] for w in ln["words"] if w.get("box")) for ln in lines
                  if any(w.get("box") for w in ln["words"]))
    starts = sorted(min(w["box"][0] for w in ln["words"] if w.get("box")) for ln in lines
                    if any(w.get("box") for w in ln["words"]))
    right = ends[len(ends) // 2] if ends else 0.0           # (where the lines of this text usually end / start)
    left = starts[len(starts) // 2] if starts else 0.0
    for ln in lines:
        words = ln["words"]
        boxed = [w for w in words if w.get("box")]
        if not boxed:
            continue
        y0 = min(w["box"][1] for w in boxed)
        y1 = max(w["box"][3] for w in boxed)
        letters = sum(len(w["text"]) for w in boxed) or 1
        cw = char_w or max(1.0, sum(w["box"][2] - w["box"][0] for w in boxed) / letters)
        mine = [s_ for s_ in spots if min(y1, s_[1] + s_[3]) - max(y0, s_[1]) > 0.4 * (y1 - y0)]
        if not mine:
            continue
        new: list[dict] = []
        placed: set[int] = set()
        for k, w in enumerate(words):
            box = w.get("box")
            if not box:
                new.append(w)
                continue
            x0, _wy0, x1, _wy1 = box
            under = None
            for n_, (sx, _sy, sw, _sh) in enumerate(mine):
                ix = max(0, min(x1, sx + sw) - max(x0, sx))
                if ix > 0.6 * (x1 - x0):
                    under = n_
                    break
            if under is not None:                               # (inside the spot: what the reader made of it)
                if new and new[-1].get("status") == "hidden" and new[-1].get("spot") == under:
                    new[-1]["was"] = (new[-1].get("was", "") + " " + w["text"]).strip()
                else:
                    placed.add(under)
                    new.append(dict(w, text=HIDDEN, status="hidden", was=w["text"], spot=under))
                continue
            done = None
            lead, core, _trail = _split(w["text"])
            if restorer is not None and core.isalpha() and not restorer.known(core):
                for n_, (sx, _sy, sw, _sh) in enumerate(mine):
                    nxt_x = next((v["box"][0] for v in words[k + 1:] if v.get("box")), sx + sw)
                    prv_x = next((v["box"][2] for v in reversed(words[:k]) if v.get("box")), sx)
                    prev = words[k - 1]["text"] if k > 0 else ""
                    nxt = next((v["text"] for v in words[k + 1:] if v.get("box") and v["box"][0] >= sx + sw), "")
                    if abs(sx - x1) <= 1.2 * cw or x0 < sx < x1:  # (the spot begins where the word stops – or in it)
                        total = int(round((min(nxt_x, sx + sw) - x0) / cw)) - 1
                        seen = core if sx >= x1 else core[:max(0, int(len(core) * (sx - x0) / max(1.0, x1 - x0)))]
                        done = restorer.complete(seen, True, max(total, len(seen) + 1), prev, nxt) \
                            if len(seen) >= 3 else None
                    elif abs(x0 - (sx + sw)) <= 1.2 * cw:         # (the spot ends where the word starts)
                        total = int(round((x1 - max(prv_x, sx)) / cw)) - 1
                        prev2 = next((v["text"] for v in reversed(words[:k]) if v.get("box") and
                                      v["box"][2] <= sx), "")
                        done = restorer.complete(core, False, max(total, len(core) + 1), prev2,
                                                 words[k + 1]["text"] if k + 1 < len(words) else "")
                    if done:
                        placed.add(n_)
                        break
            if done:
                new.append(dict(w, text=lead + done + _trail, status="restored", was=w["text"], hidden=True))
                continue
            cut = None                     # (next to the spot and not a word that belongs there: a piece of a word)
            for n_, (sx, _sy, sw, _sh) in enumerate(mine):
                over = max(0, min(x1, sx + sw) - max(x0, sx)) > 0.15 * (x1 - x0)
                before = -cw < sx - x1 < 0.8 * cw or (over and x0 < sx)
                after = -cw < x0 - (sx + sw) < 0.8 * cw or (over and x1 > sx + sw)
                if not (before or after or over):
                    continue
                if over or restorer is None or not core.isalpha() or not restorer.known(core):
                    cut = n_
                elif restorer.pairs:
                    far = (words[k - 1]["text"] if before and k > 0 else
                           words[k + 1]["text"] if after and k + 1 < len(words) else "")
                    far = _split(far)[1].lower()
                    pair = restorer.sp._pair(far, core.lower()) if before else restorer.sp._pair(core.lower(), far)
                    if far and far.isalpha() and pair == 0:
                        cut = n_
                if cut is not None:
                    break
            if cut is None:
                new.append(w)
            elif new and new[-1].get("status") == "hidden" and new[-1].get("spot") == cut:
                new[-1]["was"] = (new[-1].get("was", "") + " " + w["text"]).strip()
            else:                                               # (a piece of a word: part of what is hidden)
                placed.add(cut)
                new.append(dict(w, text=HIDDEN, status="hidden", was=w["text"], spot=cut))
        # a spot between two words that nobody read: whole words hidden there
        for n_, (sx, _sy, sw, _sh) in enumerate(mine):
            if n_ in placed:
                continue
            at = next((i for i, v in enumerate(new) if v.get("box") and v["box"][0] >= sx + sw - cw), len(new))
            new.insert(at, {"text": HIDDEN, "status": "hidden", "was": "", "box": (sx, y0, sx + sw, y1)})
        # a spot after a line's last word (or before its first) hides text only when it reaches where the other
        # lines end (start) – beside a short last line it may cover nothing at all: then nothing is claimed
        real = [i for i, v in enumerate(new) if v.get("status") != "hidden" and v["text"]]
        if real:
            first, last = real[0], real[-1]
            keep = []
            for i, v in enumerate(new):
                if v.get("status") == "hidden" and v.get("box") and (i > last or i < first):
                    bx0, _b0, bx1, _b1 = v["box"]
                    if (i > last and bx1 < right - 2 * cw) or (i < first and bx0 > left + 2 * cw):
                        continue
                keep.append(v)
            new = keep
        ln["words"] = new
        ln["text"] = " ".join(x["text"] for x in new if x["text"])
    return lines


def summary(lines: list[dict]) -> dict:
    """How many words were restored, doubtful, unreadable or hidden – for the status line."""
    c = {"restored": 0, "doubtful": 0, "unreadable": 0, "hidden": 0, "bullet": 0}
    for ln in lines:
        for w in ln["words"]:
            s = w.get("status")
            if s in c:
                c[s] += 1
    return c
