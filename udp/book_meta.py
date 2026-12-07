"""What a book says about itself (Phase 46): description, series, language, publisher, year, ISBN, subjects.

Read straight from the file, offline – nothing is looked up online:

* **EPUB** – the package file (OPF): Dublin Core fields, Calibre's `calibre:series` / `series_index`, and EPUB 3's
  `belongs-to-collection` + `group-position`.
* **FB2** – `title-info` / `publish-info` (annotation, genres, `sequence name=… number=…`).
* **MOBI / AZW / AZW3** – the EXTH header records (description, publisher, ISBN, subjects, date, language).
* **CBZ** – `ComicInfo.xml` (Series, Number, Summary, Writer, Year …).
* **PDF / XPS / others** – the document info (title, author, subject, keywords, creation date).

Books are untrusted files: XML is parsed with entity expansion and network access off, every read is size-capped,
binary headers are bounds-checked, and any problem just means "no details" – never an error for the caller.
Also: a series guessed from a title such as "The Way of Kings (The Stormlight Archive #1)".
"""
from __future__ import annotations

import html
import os
import re
import struct
import zipfile

MAX_XML = 2 * 1024 * 1024
MAX_DESC = 4000

FIELDS = ("title", "author", "description", "series", "series_index", "language", "publisher", "year", "isbn",
          "subjects")

_LANGS = {"en": "English", "eng": "English", "bn": "Bengali", "ben": "Bengali", "hi": "Hindi", "hin": "Hindi",
          "fr": "French", "fre": "French", "fra": "French", "de": "German", "ger": "German", "deu": "German",
          "es": "Spanish", "spa": "Spanish", "it": "Italian", "ita": "Italian", "pt": "Portuguese",
          "por": "Portuguese", "ru": "Russian", "rus": "Russian", "ja": "Japanese", "jpn": "Japanese",
          "zh": "Chinese", "chi": "Chinese", "zho": "Chinese", "ar": "Arabic", "ara": "Arabic", "ur": "Urdu",
          "urd": "Urdu", "ta": "Tamil", "tam": "Tamil", "te": "Telugu", "tel": "Telugu", "mr": "Marathi",
          "mar": "Marathi", "nl": "Dutch", "dut": "Dutch", "nld": "Dutch", "ko": "Korean", "kor": "Korean",
          "sa": "Sanskrit", "san": "Sanskrit", "pl": "Polish", "pol": "Polish", "tr": "Turkish", "tur": "Turkish"}


def language_name(code: str) -> str:
    c = (code or "").strip()
    if not c:
        return ""
    base = c.lower().replace("_", "-").split("-")[0]
    return _LANGS.get(base, c if len(c) > 3 else c.upper())


def _clean_text(s: str) -> str:
    """Book descriptions are often HTML: keep the words, drop the tags, tidy the spaces."""
    if not s:
        return ""
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", s)
    s = re.sub(r"(?i)<\s*(br|/p|/div|/li|/h\d)\s*/?>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\s*\n\s*", "\n", s).strip()
    s = re.sub(r"\n{3,}", "\n\n", s)
    if len(s) > MAX_DESC:
        s = s[:MAX_DESC].rsplit(" ", 1)[0] + "…"
    return s


def _isbn(s: str) -> str:
    t = re.sub(r"(?i)^urn:isbn:|^isbn[:\s]*", "", (s or "").strip())
    digits = re.sub(r"[\s-]", "", t).upper()
    if re.fullmatch(r"97[89]\d{10}", digits) or re.fullmatch(r"\d{9}[\dX]", digits):
        return digits
    return ""


def _year(s: str) -> str:
    m = re.search(r"(1[5-9]\d\d|20\d\d)", s or "")
    return m.group(1) if m else ""


def _num(s) -> float:
    try:
        v = float(str(s).strip())
        return v if 0 <= v < 100000 else 0.0
    except (TypeError, ValueError):
        return 0.0


def _xml(data: bytes):
    from lxml import etree
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, recover=True)
    return etree.fromstring(data[:MAX_XML], parser)


def _local(root, name: str) -> list:
    return root.xpath(f"//*[local-name()='{name}']")


def _text(el) -> str:
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


# ------------------------------------------------------------------ EPUB
def _epub(path: str) -> dict:
    out: dict = {}
    with zipfile.ZipFile(path) as z:
        try:
            cont = _xml(z.read("META-INF/container.xml"))
            opf_path = cont.xpath("//*[local-name()='rootfile']/@full-path")[0]
        except (KeyError, IndexError):
            opf_path = next((n for n in z.namelist() if n.lower().endswith(".opf")), "")
        if not opf_path:
            return out
        info = z.getinfo(opf_path)
        if info.file_size > MAX_XML:
            return out
        root = _xml(z.read(opf_path))
    md = (_local(root, "metadata") or [root])[0]

    def dc(name):
        return [el for el in md.iter() if isinstance(el.tag, str) and el.tag.rsplit("}", 1)[-1] == name]
    titles = dc("title")
    out["title"] = _text(titles[0]) if titles else ""
    out["author"] = ", ".join(t for t in (_text(e) for e in dc("creator")[:4]) if t)
    d = dc("description")
    out["description"] = _clean_text("".join(d[0].itertext())) if d else ""
    lang = dc("language")
    out["language"] = language_name(_text(lang[0])) if lang else ""
    pub = dc("publisher")
    out["publisher"] = _text(pub[0]) if pub else ""
    date = dc("date")
    out["year"] = _year(_text(date[0])) if date else ""
    for ident in dc("identifier"):
        scheme = " ".join(v for k, v in ident.attrib.items() if k.endswith("scheme"))
        val = _text(ident)
        isbn = _isbn(val) if ("isbn" in scheme.lower() or "isbn" in val.lower() or val[:3] in ("978", "979")
                              or re.fullmatch(r"[\d-]{10,17}X?", val)) else ""
        if isbn:
            out["isbn"] = isbn
            break
    out["subjects"] = [s for s in (_text(e) for e in dc("subject")[:12]) if s and len(s) < 80]
    metas = [el for el in md.iter() if isinstance(el.tag, str) and el.tag.rsplit("}", 1)[-1] == "meta"]
    by_name = {m.get("name"): m.get("content", "") for m in metas if m.get("name")}
    if by_name.get("calibre:series"):
        out["series"] = by_name["calibre:series"].strip()
        out["series_index"] = _num(by_name.get("calibre:series_index", 0))
    else:                                           # EPUB 3: <meta property="belongs-to-collection" id="c1">
        for m in metas:
            if m.get("property") == "belongs-to-collection" and _text(m):
                out["series"] = _text(m)
                mid = m.get("id")
                for r in metas:
                    if r.get("refines") == f"#{mid}" and r.get("property") == "group-position":
                        out["series_index"] = _num(_text(r))
                break
    return out


# ------------------------------------------------------------------ FB2
def _fb2(path: str) -> dict:
    with open(path, "rb") as f:
        root = _xml(f.read(MAX_XML))
    out: dict = {}
    ti = (_local(root, "title-info") or [None])[0]
    if ti is None:
        return out

    def first(parent, name):
        r = parent.xpath(f".//*[local-name()='{name}']")
        return r[0] if r else None
    out["title"] = _text(first(ti, "book-title"))
    authors = []
    for a in ti.xpath("./*[local-name()='author']")[:4]:
        authors.append(" ".join(_text(first(a, n)) for n in ("first-name", "middle-name", "last-name")
                                if first(a, n) is not None).strip())
    out["author"] = ", ".join(a for a in authors if a)
    ann = first(ti, "annotation")
    out["description"] = _clean_text("\n".join(_text(p) for p in ann.iter() if isinstance(p.tag, str)
                                               and p.tag.rsplit("}", 1)[-1] == "p")) if ann is not None else ""
    out["language"] = language_name(_text(first(ti, "lang")))
    out["subjects"] = [g.replace("_", " ") for g in (_text(e) for e in ti.xpath("./*[local-name()='genre']")[:12])
                       if g]
    seq = first(ti, "sequence")
    if seq is not None and seq.get("name"):
        out["series"] = seq.get("name").strip()
        out["series_index"] = _num(seq.get("number", 0))
    pi = (_local(root, "publish-info") or [None])[0]
    if pi is not None:
        out["publisher"] = _text(first(pi, "publisher"))
        out["year"] = _year(_text(first(pi, "year")))
        out["isbn"] = _isbn(_text(first(pi, "isbn")))
    if not out.get("year"):
        out["year"] = _year(_text(first(ti, "date")))
    return out


# ------------------------------------------------------------------ MOBI / AZW / AZW3 (EXTH records)
def _mobi(path: str) -> dict:
    with open(path, "rb") as f:
        head = f.read(78 + 8 * 2)
        if len(head) < 94:
            return {}
        n_rec = struct.unpack(">H", head[76:78])[0]
        if n_rec < 1:
            return {}
        rec0 = struct.unpack(">I", head[78:82])[0]
        rec1 = struct.unpack(">I", head[86:90])[0] if n_rec > 1 else rec0 + 65536
        size = max(0, min(rec1 - rec0, 262144))
        f.seek(rec0)
        r = f.read(size)
    if len(r) < 0x84 or r[16:20] != b"MOBI":
        return {}
    mobi_len = struct.unpack(">I", r[20:24])[0]
    flags = struct.unpack(">I", r[0x80:0x84])[0]
    if not flags & 0x40:
        return {}
    pos = 16 + mobi_len
    if r[pos:pos + 4] != b"EXTH":
        return {}
    count = struct.unpack(">I", r[pos + 8:pos + 12])[0]
    pos += 12
    recs: dict[int, list[str]] = {}
    for _ in range(min(count, 500)):
        if pos + 8 > len(r):
            break
        typ, ln = struct.unpack(">II", r[pos:pos + 8])
        if ln < 8 or pos + ln > len(r):
            break
        recs.setdefault(typ, []).append(r[pos + 8:pos + ln].decode("utf-8", "replace").strip())
        pos += ln

    def one(t):
        return (recs.get(t) or [""])[0]
    return {"author": ", ".join(recs.get(100, [])[:4]), "publisher": one(101),
            "description": _clean_text(one(103)), "isbn": _isbn(one(104)),
            "subjects": [s for s in recs.get(105, [])[:12] if s and len(s) < 80], "year": _year(one(106)),
            "title": one(503), "language": language_name(one(524))}


# ------------------------------------------------------------------ CBZ (ComicInfo.xml)
def _cbz(path: str) -> dict:
    with zipfile.ZipFile(path) as z:
        name = next((n for n in z.namelist() if n.lower().endswith("comicinfo.xml")), "")
        if not name or z.getinfo(name).file_size > MAX_XML:
            return {}
        root = _xml(z.read(name))

    def t(tag):
        r = root.xpath(f"//*[local-name()='{tag}']")
        return _text(r[0]) if r else ""
    return {"title": t("Title"), "author": t("Writer"), "description": _clean_text(t("Summary")),
            "series": t("Series"), "series_index": _num(t("Number")), "year": _year(t("Year")),
            "publisher": t("Publisher"), "language": language_name(t("LanguageISO")),
            "subjects": [g.strip() for g in t("Genre").split(",") if g.strip()][:12]}


def _readable(path: str) -> str:
    """Phase 64: a Word / DjVu book is read through its converted copy (when it has one)."""
    from .reader_formats import readable_path
    return readable_path(path)


# ------------------------------------------------------------------ PDF and the rest (MuPDF document info)
def _info(path: str) -> dict:
    import pymupdf
    with pymupdf.open(_readable(path)) as d:
        m = d.metadata or {}
    subject = (m.get("subject") or "").strip()
    kw = [k.strip() for k in re.split(r"[;,]", m.get("keywords") or "") if 1 < len(k.strip()) < 60][:12]
    return {"title": (m.get("title") or "").strip(), "author": (m.get("author") or "").strip(),
            "description": _clean_text(subject) if len(subject) > 40 else "",
            "subjects": kw or ([subject] if 0 < len(subject) <= 40 else []),
            "year": _year(m.get("creationDate") or "")}


_SERIES_RE = [re.compile(r"^(?P<t>.+?)\s*\((?P<s>[^()#]{2,80}?)[,\s]*#\s*(?P<n>\d+(?:\.\d+)?)\)\s*$"),
              re.compile(r"^(?P<s>.{2,80}?)[\s,:-]+(?:Book|Vol\.?|Volume|Part)\s+(?P<n>\d+(?:\.\d+)?)\b(?P<t>.*)$",
                         re.I)]


def guess_series(title: str) -> tuple[str, float]:
    """("The Stormlight Archive", 1.0) from "The Way of Kings (The Stormlight Archive #1)"; ("", 0) otherwise."""
    for rx in _SERIES_RE:
        m = rx.match((title or "").strip())
        if m:
            s = m.group("s").strip(" ,:-")
            if s and not s.isdigit():
                return s, float(m.group("n"))
    return "", 0.0


def extract(path: str) -> dict:
    """Every field we can find, as {field: value} (missing ones left out). Never raises."""
    ext = os.path.splitext(path)[1].lower()
    fn = {".epub": _epub, ".fb2": _fb2, ".mobi": _mobi, ".azw": _mobi, ".azw3": _mobi, ".cbz": _cbz,
          ".pdf": _info, ".xps": _info, ".oxps": _info}.get(ext)
    out: dict = {}
    if fn:
        try:
            out = fn(path) or {}
        except Exception:  # noqa: BLE001 - a damaged or odd file simply has no details
            out = {}
    out = {k: v for k, v in out.items() if k in FIELDS and v not in ("", None, [], 0, 0.0)}
    if "series" not in out:
        s, n = guess_series(out.get("title", "") or os.path.splitext(os.path.basename(path))[0])
        if s:
            out["series"], out["series_index"] = s, n
    return out


# ------------------------------------------------------------------ Phase 48: titles that aren't titles
_JUNK_TITLE = re.compile(
    r"^(untitled( document| design| presentation)?|document\s*\d*|new document|title|pdf|e-?book|book|scan(ned)?"
    r"( document)?|image|img|unknown|slide\s*\d+|powerpoint presentation|presentation\d*|print|untitled-\d+|"
    r"microsoft word|word document|adobe acrobat|layout\s*\d*|artboard\s*\d*|copy|draft|final|output|export|"
    r"page\s*\d+|cover|front ?cover)$", re.I)
_DIMENSIONS = re.compile(r"\d+(\.\d+)?\s*[x×*]\s*\d+(\.\d+)?\s*(px|cm|mm|in|inch|pt)\b|\b\d{3,5}\s*[x×]\s*\d{3,5}\b", re.I)
_FILE_EXT = re.compile(r"\.(pdf|docx?|odt|rtf|txt|indd|ai|psd|pptx?|xlsx?|epub|mobi|azw3?|jpe?g|png|tiff?)$", re.I)
_JUNK_AUTHOR = re.compile(r"^(admin(istrator)?|user|owner|unknown|windows user|microsoft office user|"
                          r"office user|canva|author|me|pc|hp|dell|lenovo|acer|asus|default|guest|\W*)$", re.I)


def clean_meta_title(t: str) -> str:
    """A title as tools write it, tidied ("Microsoft Word - Thesis.docx" → "Thesis")."""
    t = " ".join((t or "").split())
    t = re.sub(r"^(microsoft (word|powerpoint|excel)|word|powerpoint)\s*-\s*", "", t, flags=re.I)
    return _FILE_EXT.sub("", t).strip(" -_")


def is_junk_title(t: str) -> bool:
    """True for what design and office tools write instead of a title: "Untitled (1080 × 1920 px) (21 × 29.7 cm)",
    "Untitled design", "Document1", "Microsoft Word - …", a bare file name, a camera / scanner number…"""
    t = clean_meta_title(t)
    if not t or len(re.sub(r"[^A-Za-zঀ-৿ऀ-ॿЀ-ӿ]", "", t)) < 3:
        return True
    if _DIMENSIONS.search(t) or _JUNK_TITLE.match(t):
        return True
    base = re.sub(r"\s*\(.*?\)\s*", " ", t).strip()               # "Untitled (…)" → "Untitled"
    if not base or _JUNK_TITLE.match(base):
        return True
    if re.fullmatch(r"(img|dsc|scan|doc|file|pdf)?[\s_-]*\d[\d\s_-]*", t, re.I):
        return True                                                # IMG_2041, 20240101, scan-003
    if re.fullmatch(r"[0-9a-f]{16,}|[0-9a-f-]{32,}", t, re.I):    # an id, not a title
        return True
    return False


def is_junk_author(a: str) -> bool:
    return bool(_JUNK_AUTHOR.match((a or "").strip()))


_SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with"}


def title_from_filename(path: str) -> str:
    """A readable title from a file name: "the_book-of-wisdom (z-lib.org) (1).pdf" → "The Book of Wisdom"."""
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = re.sub(r"\s*[\[(](z-?lib(\.org)?|libgen|pdfdrive|ebook|e-book|epub|pdf|www\.[^)\]]+|[^)\]]*\.(com|org|net"
                  r"|in))[)\]]", " ", stem, flags=re.I)
    stem = re.sub(r"\s*\(\d{1,2}\)$", "", stem)                       # "(1)" of a second download
    stem = re.sub(r"\s+-{2,}\s+", " – ", stem)                       # "Title -- Author"
    stem = re.sub(r"[_]+|(?<=\w)\.(?=\w)|\s-\s|-(?=\S)(?<=\S-)", lambda m: " " if m.group(0) != " - " else " – ", stem)
    stem = " ".join(stem.replace("_", " ").split()).strip(" -–")
    if stem and (stem.islower() or stem.isupper()):
        words = stem.lower().split()
        stem = " ".join(w if (i and w in _SMALL) else w[:1].upper() + w[1:] for i, w in enumerate(words))
    return stem or os.path.basename(path)


def fingerprint(path: str) -> str:
    """Size + a hash of the first 256 KB – finds a book again after it was renamed or moved."""
    import hashlib
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(262144)
    except OSError:
        return ""
    return f"{size}:{hashlib.sha1(head).hexdigest()[:20]}"


_LEGAL = re.compile(r"all rights reserved|without (the )?(prior )?(written )?(consent|permission)|copyright|"
                    r"reproduc(e|ed|tion)|re-?sale|legal (action|protection)|trademark|disclaimer|isbn|"
                    r"printed in|published by|no part of this", re.I)


def opening_text(path: str, limit: int = 900) -> str:
    """The first real paragraphs of the book itself (skipping the cover, contents and copyright pages) – the last
    resort for a description when nothing about the book exists online (self-published, private documents)."""
    try:
        import pymupdf
        with pymupdf.open(_readable(path)) as d:
            n = min(d.page_count, 14)
            paras: list[str] = []
            for i in range(n):
                text = d[i].get_text("text") or ""
                low = text.lower()
                if any(k in low for k in ("all rights reserved", "isbn", "copyright ©", "table of contents",
                                          "contents\n", "printed in")):
                    continue
                for block in re.split(r"\n\s*\n|(?<=[.!?…»\"”])\n(?=[A-Zঀ-৿ऀ-ॿ])", text):
                    b = " ".join(block.split())
                    if len(b) < 120 or re.search(r"(\.\s?){4,}|\s\d{1,3}\s*$", b):
                        continue                                       # headings, dotted contents lines
                    if sum(c.isalpha() for c in b) < len(b) * 0.6:
                        continue
                    letters = [c for c in b if c.isalpha()]
                    if letters and sum(c.isupper() for c in letters) > len(letters) * 0.5:
                        continue                                       # a notice in CAPITALS, not the text
                    if _LEGAL.search(b):
                        continue
                    paras.append(b)
                    if sum(map(len, paras)) >= limit:
                        break
                if sum(map(len, paras)) >= limit:
                    break
    except Exception:  # noqa: BLE001
        return ""
    out = "\n".join(paras)
    if len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0] + "…"
    return out


def filename_title_author(path: str) -> tuple[str, str]:
    """("Atomic Habits", "James Clear") from "Atomic Habits - James Clear.epub"; the author is "" when the second
    part doesn't look like a person's name."""
    t = title_from_filename(path)
    parts = re.split(r"\s(?:-{1,2}|–|—)\s|\s+by\s+", t, maxsplit=1)
    if len(parts) == 2:
        a, b = parts[0].strip(), parts[1].strip()
        name = lambda s: 1 < len(s.split()) <= 4 and all(w[:1].isupper() or w[:1] in ".'" for w in s.split())  # noqa: E731
        if name(b) and not name(a) and len(a) >= 3:
            return a, b
        # both (or neither) look like a name ("Atomic Habits - James Clear"): the online look-up decides later
    return t, ""


# ------------------------------------------------------------------ Phase 49: length and cover
def count_words(path: str, samples: int = 24) -> int:
    """About how many words the book has: a sample of pages counted, scaled to the whole (0 for a scan / no text)."""
    try:
        import pymupdf
        with pymupdf.open(_readable(path)) as d:
            n = d.page_count
            if n == 0:
                return 0
            idx = sorted({int(i * (n - 1) / max(1, samples - 1)) for i in range(min(samples, n))})
            words = [len((d[i].get_text("text") or "").split()) for i in idx]
    except Exception:  # noqa: BLE001
        return 0
    avg = sum(words) / max(1, len(words))
    if avg < 15:                                   # pictures only (a scan, a comic)
        return 0
    return int(round(avg * n, -2 if avg * n > 1000 else 0))


def has_cover(path: str) -> int:
    """1 when the file carries a cover picture (EPUB cover image, FB2 coverpage, PDF / comics: their first page),
    0 when it has none (its first page is text), -1 when unknown."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".pdf", ".cbz", ".cbr", ".xps", ".oxps"):
            return 1
        if ext == ".epub":
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
                opf = next((n for n in names if n.lower().endswith(".opf")), "")
                data = z.read(opf)[:MAX_XML].decode("utf-8", "replace") if opf else ""
            return 1 if re.search(r'properties="[^"]*cover-image|name="cover"', data) else 0
        if ext == ".fb2":
            with open(path, "rb") as f:
                return 1 if b"coverpage" in f.read(MAX_XML) else 0
        if ext in (".txt", ".md", ".html", ".htm", ".xhtml"):
            return 0
    except Exception:  # noqa: BLE001
        return -1
    return -1


def reading_time(words: int, pages: int, minutes_per_page: float = 0.0) -> str:
    """"about 6 h 10 min" (240 words a minute; a scan: 1.5 min a page; or your own pace)."""
    if minutes_per_page and pages:
        m = minutes_per_page * pages
    elif words:
        m = words / 240
    elif pages:
        m = pages * 1.5
    else:
        return ""
    m = int(round(m))
    if m < 60:
        return f"about {max(1, m)} min"
    h, mm = divmod(m, 60)
    return f"about {h} h" + (f" {mm:02d} min" if mm and h < 10 else "")
