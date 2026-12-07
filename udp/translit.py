"""Indian-language help for Find Files (Phase 40).

Most of the open sources the app searches (OpenAlex, Internet Archive, Gutenberg…) index titles in English
letters, so a search typed in Bengali or Hindi finds very little on its own. This turns one such search into a
few, so the same book is found whatever script its title is written in:

    query_variants("গীতা")  ->  ["গীতা", "गीता", "gita"]

Two deterministic, dependency-free conversions are used:
  * romanize() – Bengali or Devanagari letters to plain English letters (no accents), so "গীতা" also reaches a
    source that lists the book as "Gita". It aims to match catalogue titles, not to be a strict IAST/ITRANS
    scheme.
  * other_indic() – Bengali <-> Devanagari by the matching code points of the two Unicode blocks (they line up,
    both laid out from ISCII). It is an approximation: a few letters have no exact twin and are left as they are.

Nothing here reaches the network, writes a file or runs a program; it only rewrites the words the user typed.
Latin text is returned unchanged – guessing the native spelling of an English word is unreliable, so the app
does not do it.
"""
from __future__ import annotations

# ---- Unicode blocks -------------------------------------------------------------------------------------------
_BENGALI = (0x0980, 0x09FF)
_DEVANAGARI = (0x0900, 0x097F)
_OFFSET = _BENGALI[0] - _DEVANAGARI[0]      # 0x80: add to go Devanagari -> Bengali, subtract for the reverse

# Bengali-only code points that have no aligned Devanagari twin (left unchanged when mapping across) and the few
# Devanagari-only ones, so a clean round-trip is not forced where the scripts genuinely differ.
_BENGALI_ONLY = {0x09CE, 0x09DC, 0x09DD, 0x09DF, 0x09F0, 0x09F1}     # khanda-ta, rra, rha, yya, assamese ra/va
_DEVA_ONLY = {0x0950, 0x0933, 0x0934, 0x0958, 0x0959, 0x095A, 0x095B, 0x095C, 0x095D, 0x095E, 0x095F}


def _in(cp: int, block: tuple[int, int]) -> bool:
    return block[0] <= cp <= block[1]


def has_bengali(text: str) -> bool:
    return any(_in(ord(c), _BENGALI) for c in text)


def has_devanagari(text: str) -> bool:
    return any(_in(ord(c), _DEVANAGARI) for c in text)


def has_indic(text: str) -> bool:
    return has_bengali(text) or has_devanagari(text)


def other_indic(text: str) -> str:
    """Bengali text in Devanagari, or Devanagari text in Bengali (whichever the text is), by the matching code
    points of the two blocks. Approximate: letters without a twin are kept as they are."""
    out = []
    for c in text:
        cp = ord(c)
        if _in(cp, _BENGALI) and cp not in _BENGALI_ONLY:
            twin = cp - _OFFSET
            out.append(chr(twin) if twin not in _DEVA_ONLY else c)
        elif _in(cp, _DEVANAGARI) and cp not in _DEVA_ONLY:
            twin = cp + _OFFSET
            out.append(chr(twin) if twin not in _BENGALI_ONLY else c)
        else:
            out.append(c)
    return "".join(out)


# ---- romanisation ---------------------------------------------------------------------------------------------
# Independent vowels (same key in both scripts after other_indic normalises to Devanagari first).
_VOWEL = {
    "अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ऋ": "ri", "ॠ": "ri",
    "ऌ": "li", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऍ": "e", "ऑ": "o",
}
# Consonants -> their sound without the built-in "a".
_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f", "य़": "y",
}
# Dependent vowel signs (matras) -> the vowel they put on the consonant before them.
_MATRA = {
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri", "ॄ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॅ": "e", "ॉ": "o",
}
_VIRAMA = "्"           # hasant / halant: drops the built-in "a"
_ANUSVARA = {"ं": "n", "ः": "h", "ँ": "n", "ॐ": "om"}
_NUKTA = "़"
_DIGITS = {cp: str(cp - base) for base in (0x0966, 0x09E6) for cp in range(base, base + 10)}


def romanize(text: str) -> str:
    """Bengali or Devanagari letters as plain English letters (no accents). Other characters pass through."""
    s = other_indic(text) if has_bengali(text) else text          # work in one script (Devanagari)
    s = s.translate(_DIGITS)
    out: list[str] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        nxt = s[i + 1] if i + 1 < n else ""
        pair = ch + nxt
        if pair in _CONS:                      # consonant carrying a nukta (क़, ज़…)
            cons, step = _CONS[pair], 2
        elif ch in _CONS:
            cons, step = _CONS[ch], 1
        else:
            cons = None
            step = 1
        if cons is not None:
            i += step
            follow = s[i] if i < n else ""
            follow2 = s[i + 1] if i + 1 < n else ""
            if follow == _NUKTA:               # a bare nukta we didn't fold in: skip it
                i += 1
                follow, follow2 = (s[i] if i < n else ""), (s[i + 1] if i + 1 < n else "")
            if follow == _VIRAMA:
                out.append(cons)               # no vowel – joined to the next consonant
                i += 1
            elif follow in _MATRA:
                out.append(cons + _MATRA[follow])
                i += 1
            elif follow in _ANUSVARA and follow2 == "":
                out.append(cons + "a" + _ANUSVARA[follow])
                i += 1
            else:
                out.append(cons + "a")         # the built-in short "a"
            continue
        if ch in _VOWEL:
            out.append(_VOWEL[ch])
        elif ch in _ANUSVARA:
            out.append(_ANUSVARA[ch])
        elif ch in _MATRA or ch == _VIRAMA or ch == _NUKTA:
            pass                               # a stray sign with no consonant: drop it
        else:
            out.append(ch)                     # spaces, Latin letters, punctuation
        i += 1
    return "".join(out)


def query_variants(text: str, limit: int = 3) -> list[str]:
    """The search as typed, plus the same words in the other Indian script and in English letters. The first
    item is always the original. Latin-only text is returned unchanged (one item)."""
    text = (text or "").strip()
    if not text:
        return []
    out = [text]

    def add(v: str) -> None:
        v = (v or "").strip()
        if v and v not in out:
            out.append(v)

    if has_bengali(text) or has_devanagari(text):
        add(other_indic(text))
        add(romanize(text))
    return out[:max(1, limit)]
