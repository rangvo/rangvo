"""Phase 107 – the Library's names, cleaned.

Book files arrive with names and inner details written for catalogues, not for people:

* catalogue file names – ``Kishore Sahitya Samagra -- Bandyopadhyaya, Bibhutibhushan -- 2016 -- Parul Prakashani --
  isbn13 9789386186584 -- 9be78e131c97…``: the title, the authors (";" between several), a year or edition, the
  publisher, the ISBN, a checksum and the site's name, with ":" and "." written as "_" ("All Ages_ An …",
  "Manly P_ Hall", "Vol_ VII");
* library-catalogue authors – ``Basu, Samareśa, 1924-1988`` (surname first, the years of life);
* ``SAMARESH BASU RACHANABALI (10)`` in capitals, ``[PDF]``, ``(Bengali Edition)``, "Author Unknown", "None".

`parse_file_name` reads such a name; `clean_title` / `clean_author` tidy what a file or a catalogue says;
`author_key` is the same for the same person however the name is written ("Basu, Samareśa, 1924-1988" and
"Samaresa Basu"), and `near_authors` finds names that are probably one person written two ways ("Samaresa Basu" /
"Samaresh Basu") – those are only offered ("Same person? Merge"), never merged by themselves.
"""
from __future__ import annotations

import functools
import os
import re
import unicodedata
from difflib import SequenceMatcher

_HASH = re.compile(r"^[0-9a-f]{6,64}$", re.I)
_ISBN = re.compile(r"^isbn(?:1[03])?\s*([0-9Xx-]{10,17})$", re.I)
_MONTHS = {"jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "january",
           "february", "march", "april", "june", "july", "august", "september", "october", "november", "december"}


def _yearish(p: str) -> bool:
    """A catalogue's date / edition field: "2016", "null, null, 2024", "3rd, PS, 2014", "Jan 01, 2014", "None"."""
    toks = [t for t in re.split(r"[,\s]+", p.strip()) if t]
    if not toks:
        return False
    for t in toks:
        tl = t.lower().rstrip(".")
        if tl in ("null", "none", "rev", "revised", "ed", "edition", "reprint") or tl in _MONTHS or \
                re.fullmatch(r"\d+(st|nd|rd|th)", tl) or re.fullmatch(r"\d{1,2}|1[5-9]\d\d|20\d\d", tl) or \
                re.fullmatch(r"[A-Z]{1,3}", t):
            continue
        return False
    return True


_SITES = re.compile(r"^(anna[’'`s]*\s*archive|anna[’'`s]*\s*archi.*|z-?lib(rary)?(\.org)?|libgen(\.\w+)?|pdfdrive"
                    r"(\.com)?|www\.\S+|\S+\.(com|org|net|in))$", re.I)
_NO_ONE = re.compile(r"^(author\s+unknown|unknown\s+author|none|null|n/?a|-+|\?)$", re.I)   # (a catalogue's blanks;
#                     "Unknown", "Anonymous" stay as written – the Library lists such names last, Phase 102)
_LIFE = re.compile(r",?\s*\(?\b(?:b\.|d\.|fl\.|born|died)?\s*\d{3,4}\s*[-–]\s*(?:\d{3,4})?\)?\.?\s*$|"
                   r",?\s*\(?\b(?:b\.|d\.|fl\.)\s*\d{3,4}\)?\.?\s*$", re.I)
_EDITION = re.compile(r"\s*[(\[]\s*(bengali|bangla|hindi|english|urdu|tamil|telugu|marathi|gujarati|kannada|"
                      r"malayalam|odia|punjabi|assamese|sanskrit)\s+edition\s*[)\]]", re.I)
_TAGS = re.compile(r"\s*[\[(]\s*(pdf|epub|mobi|azw3|ebook|e-book|scan(ned)?|ocr|retail|true pdf|z-?lib(\.org)?|"
                   r"libgen|pdfdrive|www\.[^)\]]+|[^)\]\s]+\.(com|org|net|in))\s*[\])]", re.I)
_KEEP_CAPS = {"I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII", "UK", "USA", "US", "UN",
              "AI", "PDF", "DNA", "BBC", "NASA", "IIT", "ISRO", "CBSE", "ICSE", "UPSC", "WB", "WBCS", "SSC", "GK"}
_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with", "v."}


def _space(s: str) -> str:
    return " ".join((s or "").split())


def _underscores(s: str) -> str:
    """The "_" a catalogue wrote for ":" or "." – "Ages_ An Outline" → "Ages: An Outline", "Manly P_ Hall" →
    "Manly P. Hall", "Vol_ VII" → "Vol. VII"; other "_" are spaces."""
    s = re.sub(r"\b([A-Z])_(?=\s)", r"\1.", s)                                 # an initial
    s = re.sub(r"\b(Vol|Vols|No|Nos|Pt|Ch|Ed|Eds|Dr|Mr|Mrs|St|Jr|Sr|Prof|Rev|Bk)_(?=\s)", r"\1.", s, flags=re.I)
    s = re.sub(r"(?<=\w)_(?=\s)", ":", s)                                      # "Ages_ An" → "Ages: An"
    s = s.replace("_", " ")
    return _space(s)


def _title_case(s: str) -> str:
    words = s.split()
    out = []
    for i, w in enumerate(words):
        core = re.sub(r"\W", "", w)
        if core.upper() in _KEEP_CAPS and core.isupper():
            out.append(w)
        elif i and w.lower() in _SMALL:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:].lower())
    return " ".join(out)


def _shouting(s: str) -> bool:
    letters = [c for c in s if c.isalpha() and c.isascii()]
    return len(letters) >= 6 and all(c.isupper() for c in letters)


def clean_title(t: str) -> tuple[str, str]:
    """(the title tidied, a language its "(Bengali Edition)" named – "" when none)."""
    t = _space(t)
    lang = ""
    m = _EDITION.search(t)
    if m:
        lang = m.group(1).capitalize().replace("Bangla", "Bengali")
        t = _EDITION.sub("", t)
    t = _TAGS.sub("", t)
    t = _space(t).strip(" -–—_.,;")
    if _shouting(t):
        t = _title_case(t)
    return t, lang


@functools.lru_cache(maxsize=20_000)        # (Phase 143: the Library asks for the same names again and again)
def clean_author(a: str) -> str:
    """One person's name as people write it: "Basu, Samareśa, 1924-1988" → "Samareśa Basu"; "SAMARESH BASU" →
    "Samaresh Basu"; "Author Unknown", "None" → "". Several names ("A; B", "A and B") → the first."""
    a = _space(_underscores(a or ""))
    a = re.split(r"\s*;\s*|\s+&\s+|\s+and\s+(?=[A-Z])", a)[0] if a else ""
    a = _LIFE.sub("", a).strip(" ,.;")
    if not a or _NO_ONE.match(a):
        return ""
    parts = [p.strip() for p in a.split(",") if p.strip()]
    if len(parts) >= 2 and len(parts[0].split()) >= 2 and len(parts[1].split()) >= 2:
        parts = [parts[0]]                                                     # "Manly P. Hall, Mario Lampić": two people
        a = parts[0]
    if len(parts) == 2 and not re.search(r"\b(jr|sr|ii|iii|phd|md)\.?$", parts[1], re.I) and \
            len(parts[0].split()) <= 3 and len(parts[1].split()) <= 4:
        a = f"{parts[1]} {parts[0]}"                                           # "Basu, Samareśa" → "Samareśa Basu"
    elif len(parts) > 2:
        a = f"{parts[1]} {parts[0]}"
    if _shouting(a):
        a = _title_case(a)
    return _space(a)


def parse_file_name(path: str) -> dict:
    """What a book file's name says: {"title", "author", "authors", "year", "publisher", "isbn", "language"}
    (empty strings for what it doesn't say). Catalogue names ("Title -- Author -- … -- checksum -- site") are read
    field by field; "Title - Author" and "Title by Author" are split when the second part looks like a name."""
    stem = os.path.splitext(os.path.basename(path or ""))[0]
    out = {"title": "", "author": "", "authors": [], "year": "", "publisher": "", "isbn": "", "language": ""}
    if " -- " in stem:
        parts = [_space(p) for p in stem.split(" -- ")]
        title = parts[0]
        rest = parts[1:]
        if rest:
            names = [clean_author(x) for x in re.split(r"\s*;\s*", rest[0])]
            names = [n for i, n in enumerate(names) if n and n.lower() not in [m.lower() for m in names[:i]]]
            if names or _NO_ONE.match(rest[0].strip()):
                out["authors"] = names
                rest = rest[1:]
        for p in rest:
            m = _ISBN.match(p)
            if m:
                out["isbn"] = re.sub(r"[^0-9X]", "", m.group(1).upper())
                continue
            if _HASH.match(p) or _SITES.match(p) or _NO_ONE.match(p):
                continue
            if _yearish(p):
                y = re.search(r"(1[5-9]\d\d|20\d\d)", p)
                if y and not out["year"]:
                    out["year"] = y.group(1)
                continue
            if not out["publisher"]:
                names = [_space(x).strip(" ,") for x in p.split(";") if x.strip()]
                out["publisher"] = next((x for x in names if re.search(r"publish|prakash|press|books|house|"
                                                                        r"prokash|bhar[ao]ti|pābali", x, re.I)),
                                        names[-1] if names else "")
        title = _underscores(title)
    else:
        from .book_meta import filename_title_author
        stem2 = re.sub(r"\s+_\s+", " -- ", stem)                               # (a browser's "|" in a page title)
        title, author = filename_title_author(os.path.join(os.path.dirname(path or ""),
                                                           _TAGS.sub("", stem2) + os.path.splitext(path or "")[1]))
        if author:
            out["authors"] = [clean_author(author)]
    title, lang = clean_title(title)
    if title and (title.islower()):
        title = _title_case(title)
    out["title"], out["language"] = title, lang
    out["author"] = out["authors"][0] if out["authors"] else ""
    return out


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^\w\s]", " ", s.casefold())
    return " ".join(s.split())


@functools.lru_cache(maxsize=20_000)
def author_key(a: str) -> str:
    """The same for the same name however it is written: order ("Basu, Samaresa"), case, accents, the years of
    life, dots of initials. "" for no name."""
    return _fold(clean_author(a))


def _parts(a: str) -> tuple[str, list[str]]:
    w = author_key(a).split()
    return (w[-1], w[:-1]) if w else ("", [])


def same_person(a: str, b: str) -> bool:
    """Probably one person written two ways: the same surname and first names alike ("Samaresa" / "Samaresh",
    "Manly P. Hall" / "Manly Hall", "R. Tagore" / "Rabindranath Tagore" is NOT assumed – an initial alone is too
    little)."""
    ka, kb = author_key(a), author_key(b)
    if not ka or not kb or ka == kb:
        return False
    la, fa = _parts(a)
    lb, fb = _parts(b)
    if not fa or not fb:
        return False
    if la != lb and SequenceMatcher(None, la, lb).ratio() < 0.85:
        return False
    full_a = [x for x in fa if len(x) > 1]
    full_b = [x for x in fb if len(x) > 1]
    if not full_a or not full_b:
        return False
    if full_a == full_b:                                   # only an initial differs ("Manly P. Hall")
        return True
    return SequenceMatcher(None, " ".join(full_a), " ".join(full_b)).ratio() >= 0.8 and \
        full_a[0][:3] == full_b[0][:3]


def best_spelling(names: list[str]) -> str:
    """Of several spellings of one name, the one to show: not in capitals, written most often, then the longest."""
    from collections import Counter
    c = Counter(clean_author(n) for n in names if clean_author(n))
    if not c:
        return ""
    return max(c, key=lambda n: (not _shouting(n), "," not in n, c[n], len(n)))


def near_authors(names: list[str], not_same: set | None = None) -> list[tuple[str, str]]:
    """Pairs of different names that are probably one person – to offer, never to merge by themselves. `not_same`:
    pairs you said are two people ("a|b" of their keys, sorted)."""
    return list(_near(tuple(sorted({n for n in names if n}, key=str.lower)), frozenset(not_same or ())))


@functools.lru_cache(maxsize=4)
def _near(uniq: tuple, not_same: frozenset) -> tuple:
    # Phase 143: a pair can only be one person when the first full first names begin alike (or are the same) – see same_person().
    # Looked at first, so that a library with many authors doesn't compare every name with every other letter by letter.
    begins = [(full[0][:3] if (full := [x for x in _parts(a)[1] if len(x) > 1]) else "") for a in uniq]
    out = []
    for i, a in enumerate(uniq):
        if not begins[i]:
            continue
        for k in range(i + 1, len(uniq)):
            if begins[k] == begins[i] and same_person(a, uniq[k]) and pair_id(a, uniq[k]) not in not_same:
                out.append((a, uniq[k]))
    return tuple(out)


def pair_id(a: str, b: str) -> str:
    return "|".join(sorted((author_key(a), author_key(b))))
