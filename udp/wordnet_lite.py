"""Phase 110 – an offline English dictionary: Princeton WordNet 3.0, read straight from its plain-text files.

WordNet is free to use and share (its own licence, a short BSD-style one: keep the notice – `legal/WordNet-LICENSE.txt`).
It is downloaded ONCE, on the owner's click, from Princeton's own site (about 12 MB packed, 35 MB unpacked) into the
app's data folder; after that a word is looked up in a few milliseconds with no internet. Nothing is added to the app
or to Git, and nothing is installed – no `nltk`, no `wn`.

The files are sorted text: the index (`index.noun` …) says which "synsets" a word belongs to, the data files
(`data.noun` …) hold each synset at a known byte offset, with its definition after a "|". A word in an inflected form
("running", "mice", "better") is found through WordNet's own exception lists and its standard suffix rules (morphy).
"""
from __future__ import annotations

import io
import os
import re
import tarfile
import threading
from pathlib import Path

from . import paths

URL = "https://wordnetcode.princeton.edu/3.0/WordNet-3.0.tar.gz"
POS = {"n": "noun", "v": "verb", "a": "adj", "r": "adv"}
POS_LABEL = {"noun": "noun", "verb": "verb", "adj": "adjective", "adv": "adverb"}
_NEEDED = [f"{k}.{p}" for k in ("index", "data") for p in POS.values()] + [f"{p}.exc" for p in POS.values()]
MAX_SIZE = 80 * 1024 * 1024            # the packed file is ~12 MB; far more than this is not WordNet

# WordNet's own suffix rules (morphy): (suffix, replacement)
_RULES = {
    "noun": [("s", ""), ("ses", "s"), ("xes", "x"), ("zes", "z"), ("ches", "ch"), ("shes", "sh"), ("men", "man"),
             ("ies", "y")],
    "verb": [("s", ""), ("ies", "y"), ("es", "e"), ("es", ""), ("ed", "e"), ("ed", ""), ("ing", "e"), ("ing", "")],
    "adj": [("er", ""), ("est", ""), ("er", "e"), ("est", "e")],
    "adv": [],
}


def dict_dir() -> Path:
    return paths.data_dir() / "wordnet" / "dict"


def installed(d: Path | None = None) -> bool:
    d = d or dict_dir()
    return all((d / n).is_file() and (d / n).stat().st_size > 0 for n in _NEEDED)


def install_from_tar(fileobj, dest: Path | None = None) -> int:
    """Unpack only the dictionary files out of WordNet's tarball, each by its plain file name (so nothing in the
    archive can write anywhere else). Returns how many files were written; raises ValueError for a wrong archive."""
    dest = dest or dict_dir()
    dest.mkdir(parents=True, exist_ok=True)
    got = 0
    with tarfile.open(fileobj=fileobj, mode="r:*") as tar:
        for m in tar:
            name = os.path.basename(m.name)
            if not m.isfile() or name not in _NEEDED or "dict" not in Path(m.name).parts:
                continue
            if m.size > MAX_SIZE:
                raise ValueError("the archive holds a file that is far too big for WordNet")
            f = tar.extractfile(m)
            if f is None:
                continue
            tmp = dest / (name + ".part")
            with open(tmp, "wb") as out:
                out.write(f.read())
            os.replace(tmp, dest / name)
            got += 1
    if got < len(_NEEDED):
        raise ValueError(f"this is not WordNet's dictionary ({got} of {len(_NEEDED)} files found)")
    return got


def download(progress=None, timeout: float = 60.0) -> int:
    """Fetch WordNet 3.0 once from Princeton and unpack it. `progress(fraction)` is called while it comes in."""
    import httpx
    buf = io.BytesIO()
    with httpx.stream("GET", URL, timeout=timeout, follow_redirects=True) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        for chunk in r.iter_bytes(64 * 1024):
            buf.write(chunk)
            if buf.tell() > MAX_SIZE:
                raise ValueError("the download is far bigger than WordNet")
            if progress and total:
                progress(min(1.0, buf.tell() / total))
    buf.seek(0)
    return install_from_tar(buf)


def _find(buf: bytes, key: bytes) -> bytes | None:
    """The line of a sorted WordNet file that starts with `key` + a space (binary search by byte position; the
    licence lines at the top start with two spaces and count as "before everything")."""
    lo, hi = 0, len(buf)
    while lo < hi:
        mid = (lo + hi) // 2
        ls = buf.rfind(b"\n", 0, mid) + 1
        le = buf.find(b"\n", ls)
        if le < 0:
            le = len(buf)
        line = buf[ls:le]
        if line.startswith(b" "):
            lo = le + 1
            continue
        k = line.split(b" ", 1)[0]
        if k == key:
            return line
        if k < key:
            lo = le + 1
        else:
            hi = ls
    return None


class WordNet:
    """Lookups in an unpacked WordNet `dict` folder. Files are read on first use and kept."""

    def __init__(self, d: Path | None = None):
        self.dir = Path(d) if d else dict_dir()
        self._files: dict[str, bytes] = {}
        self._exc: dict[str, dict[str, list[str]]] = {}
        self._lock = threading.Lock()

    def _file(self, name: str) -> bytes:
        with self._lock:
            if name not in self._files:
                self._files[name] = (self.dir / name).read_bytes()
            return self._files[name]

    def _exceptions(self, pos: str) -> dict[str, list[str]]:
        if pos not in self._exc:
            ex: dict[str, list[str]] = {}
            for line in self._file(f"{pos}.exc").decode("utf-8", "replace").splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    ex[parts[0]] = parts[1:]
            self._exc[pos] = ex
        return self._exc[pos]

    def _in_index(self, word: str, pos: str) -> bool:
        return _find(self._file(f"index.{pos}"), word.encode()) is not None

    def forms(self, word: str, pos: str) -> list[str]:
        """The dictionary forms a word can be of one kind (WordNet's morphy): itself, an irregular form's base, or the
        word with a suffix rule applied – only forms that really are in the index."""
        word = word.lower().strip().replace(" ", "_")
        if not word:
            return []
        found: list[str] = []

        def add(w: str):
            if w and w not in found and self._in_index(w, pos):
                found.append(w)

        add(word)
        for base in self._exceptions(pos).get(word, []):
            add(base)
        for suffix, repl in _RULES[pos]:
            if word.endswith(suffix) and len(word) > len(suffix):
                add(word[: -len(suffix)] + repl)
        return found

    def _gloss(self, pos: str, offset: int) -> tuple[list[str], str, list[str]]:
        """(the words of the synset, its definition, its examples)."""
        buf = self._file(f"data.{pos}")
        end = buf.find(b"\n", offset)
        line = buf[offset: end if end >= 0 else len(buf)].decode("utf-8", "replace")
        head, _, gloss = line.partition("|")
        f = head.split()
        n = int(f[3], 16)                                   # the number of words (two hex digits)
        words = [f[4 + 2 * i].replace("_", " ") for i in range(n)]
        words = [w.rsplit("(", 1)[0] if w.endswith(")") else w for w in words]   # (adjective markers: "big(a)")
        m = re.search(r';\s+"', gloss)
        definition = (gloss[: m.start()] if m else gloss).strip()
        examples = re.findall(r'"([^"]*)"', gloss[m.start():]) if m else []
        return words, definition, examples

    def senses(self, word: str, limit: int = 4) -> list[tuple[str, str, list[str], list[str]]]:
        """[(kind, definition, synonyms, examples)] – the most common senses first, `limit` per kind."""
        out = []
        for pos in POS.values():
            if not (self.dir / f"index.{pos}").is_file():
                continue
            for base in self.forms(word, pos):
                line = _find(self._file(f"index.{pos}"), base.encode())
                if not line:
                    continue
                f = line.decode("utf-8", "replace").split()
                synset_cnt, ptr_cnt = int(f[2]), int(f[3])
                offsets = [int(x) for x in f[6 + ptr_cnt: 6 + ptr_cnt + synset_cnt]]
                for off in offsets[:limit]:
                    words, definition, examples = self._gloss(pos, off)
                    syn = [w for w in words if w.lower() != base.replace("_", " ")]
                    out.append((POS_LABEL[pos], definition, syn[:5], examples[:1]))
                break                                         # (the first form that is a word of this kind)
        return out

    def define(self, word: str, limit: int = 4) -> list[str]:
        """Lines for the look-up window, the same shape as the online dictionary's: "(noun) a definition"."""
        lines = []
        for kind, definition, syn, ex in self.senses(word, limit):
            line = f"({kind}) {definition}"
            if syn:
                line += f"  –  also: {', '.join(syn)}"
            if ex:
                line += f"  – “{ex[0]}”"
            lines.append(line)
        return lines[:10]


_default: WordNet | None = None


def get() -> WordNet | None:
    """The shared WordNet over the downloaded files, or None while it isn't downloaded."""
    global _default
    if not installed():
        return None
    if _default is None or _default.dir != dict_dir():
        _default = WordNet()
    return _default


def define(word: str) -> list[str]:
    wn = get()
    return wn.define(word) if wn is not None else []
