"""31 Dec 2026 – the parts of a page as a tree: which group each lies in, what it is called, whether it is locked or hidden.

What the app found by itself (scan_parts) stands in the things; what a user changed is written into the PDF – so Undo takes it
back, and it is still there when the file is opened again:

* a part still in the scan – in the page's own notes (`RangvoTree`: a small text object of its own, never shown);
* a part that is a picture of its own (moved, turned …) – at that picture: `RangvoName`, `RangvoPath` (its groups, from the outside
  in), `RangvoPart` (what it was in the scan), `RangvoLock`.

Hiding, as in Illustrator, Photoshop and Figma: the thing isn't drawn and isn't clicked, its row stays and brings it back. In the
PDF the picture gets a see-through layer that lets nothing show (every viewer and printer obeys it; a layer of the PDF that is
switched off is not obeyed by all, and MuPDF read it only when the file was opened again); its own waits beside it (`RangvoMask`).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pymupdf as fitz

NOTES = "RangvoTree"


# ------------------------------------------------------------------ notes of the page
def _notes_xref(doc, pno: int) -> int:
    kind, v = doc.xref_get_key(doc.page_xref(pno), NOTES)
    try:
        return int(v.split()[0]) if kind == "xref" else 0
    except ValueError:
        return 0


def notes(doc: fitz.Document, pno: int) -> dict:
    """{number of a part in the scan: {"n": name, "p": [groups], "l": locked}} – only what a user changed."""
    x = _notes_xref(doc, pno)
    if not x:
        return {}
    try:
        return json.loads(doc.xref_stream(x) or b"{}")
    except Exception:  # noqa: BLE001 – (a damaged note: as the app found it)
        return {}


def _write(doc: fitz.Document, pno: int, d: dict) -> None:
    x = _notes_xref(doc, pno)
    if not x:
        x = doc.get_new_xref()
        doc.update_object(x, "<<>>")
        doc.xref_set_key(doc.page_xref(pno), NOTES, f"{x} 0 R")
    doc.update_stream(x, json.dumps(d, ensure_ascii=False).encode("utf-8"), new=True)


def entry(known: dict, item) -> dict:
    """What was written down about a part. When the file is opened again its parts are looked for again, and an edge can lie a pixel
    or two elsewhere: then the one that lies there."""
    if not known:
        return {}
    uid = item.thing.uid
    if uid in known:
        return known[uid]
    kept = getattr(item.thing, "_entry", None)
    if kept is not None and kept[0] == len(known) and kept[1] in known:
        return known[kept[1]]
    x0, y0, x1, y1 = item.thing.box
    best, share = "", 0.85
    for k in known:
        v = k.split(" ")
        if len(v) != 5:
            continue
        a0, b0, a1, b1 = (int(n) for n in v[1:])
        both = max(0, min(x1, a1) - max(x0, a0)) * max(0, min(y1, b1) - max(y0, b0))
        q = both / max(1, (x1 - x0) * (y1 - y0) + (a1 - a0) * (b1 - b0) - both)
        if q > share:
            best, share = k, q
    if best:
        item.thing._entry = len(known), best
    return known.get(best, {})


def keep_names(doc, pno: int, things: list) -> None:
    """A part leaves the scan: the names and groups of all the others are written down as they are – without it the app would call
    them something else when the file is opened again (a laurel with no second one beside it)."""
    d = notes(doc, pno)
    now = dict(d)
    for t in things:
        now[t.uid] = {"n": t.name, "p": list(t.path), **entry(d, SimpleNamespace(thing=t))}
    if now != d:
        _write(doc, pno, now)


def _note(doc, item, **new) -> None:
    d = notes(doc, item.page)
    e = d[item.thing.uid] = dict(entry(d, item))
    for k, v in new.items():
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    _write(doc, item.page, d)


# ------------------------------------------------------------------ asking
def _kind(item) -> str:
    from .page_objects import _exact
    from .pdf_edit import ImageItem
    return "scan" if _exact(item) else "picture" if isinstance(item, ImageItem) and item.xref else ""


def path_of(doc, item, known: dict | None = None) -> tuple:
    """The groups a thing lies in, from the outside in."""
    k = _kind(item)
    if k == "scan":
        e = entry(notes(doc, item.page) if known is None else known, item)
        return tuple(e["p"]) if "p" in e else tuple(item.thing.path)
    return tuple(item.path) if k == "picture" else ()


def name_of(doc, item, known: dict | None = None) -> str:
    from . import page_objects as po
    if _kind(item) == "scan":
        return entry(notes(doc, item.page) if known is None else known, item).get("n") or item.thing.name
    return po.label(item)


def locked(doc, item, known: dict | None = None) -> bool:
    k = _kind(item)
    if k == "scan":
        return bool(entry(notes(doc, item.page) if known is None else known, item).get("l"))
    return bool(k == "picture" and item.locked)


def can(item) -> bool:
    """Whether a thing can be renamed, locked, hidden and put into groups."""
    return bool(_kind(item))


# ------------------------------------------------------------------ changing
def _set(doc, xref: int, key: str, value) -> None:
    doc.xref_set_key(xref, key, "null" if value in (None, "", ()) else fitz.get_pdf_str(value if isinstance(value, str) else
                                                                                        json.dumps(value, ensure_ascii=False)))


def rename(doc, item, name: str) -> None:
    name = " ".join(name.split())[:80]
    if not name:
        return
    if _kind(item) == "scan":
        _note(doc, item, n=name)
    elif _kind(item) == "picture":
        _set(doc, item.xref, "RangvoName", name)
    _changed(doc)


def put_in(doc, items: list, path: tuple) -> None:
    """These things into a group (`path` from the outside in; (): in none)."""
    for it in items:
        if _kind(it) == "scan":
            _note(doc, it, p=list(path))
        elif _kind(it) == "picture":
            _set(doc, it.xref, "RangvoPath", list(path) or None)
    _changed(doc)


def rename_group(doc, items: list, path: tuple, name: str) -> tuple:
    """A group gets another name: `items` are all that lie in it, on any level. Returns its new path."""
    name = " ".join(name.split())[:80]
    if not name or not path:
        return path
    new = (*path[:-1], name)
    known: dict = {}
    for it in items:
        have = path_of(doc, it, known.setdefault(it.page, notes(doc, it.page)))
        put_in(doc, [it], (*new, *have[len(path):]))
    return new


def lock(doc, items: list, on: bool) -> None:
    for it in items:
        if _kind(it) == "scan":
            _note(doc, it, l=1 if on else None)
        elif _kind(it) == "picture":
            doc.xref_set_key(it.xref, "RangvoLock", "true" if on else "null")
    _changed(doc)


def lifted(doc, item, xref: int, copy: bool = False) -> None:
    """A part of the scan became the picture `xref`: name, groups and lock go along."""
    known = notes(doc, item.page)
    path = path_of(doc, item, known)
    _set(doc, xref, "RangvoName", name_of(doc, item, known))
    if path and not copy:
        _set(doc, xref, "RangvoPath", list(path))
    _set(doc, xref, "RangvoPart", item.thing.uid)
    if locked(doc, item, known) and not copy:
        doc.xref_set_key(xref, "RangvoLock", "true")
    if not copy:
        keep_names(doc, item.page, item.thing.kin)


def set_path(doc, xref: int, path: tuple) -> None:
    _set(doc, xref, "RangvoPath", list(path) or None)


def copied_group(doc, pno: int, paths: list) -> tuple | None:
    """The copy of a group: (its name – one that is not there yet –, how many names of each path it stands for)."""
    if not paths or not all(paths):
        return None
    n = 0
    while all(len(p) > n and p[n] == paths[0][n] for p in paths):
        n += 1
    if not n:
        return None
    from .page_objects import objects
    known = notes(doc, pno)
    taken = {path_of(doc, o, known)[0] for o in objects(doc, pno) + hidden(doc, pno) if can(o) and path_of(doc, o, known)}
    first = paths[0][n - 1]
    name, k = first, 1
    while name in taken:
        k += 1
        name = f"{first} {k}"
    return name, n


# ------------------------------------------------------------------ hiding
def _nothing(doc) -> int:
    """A see-through layer of one pixel that lets nothing show: made once for each PDF."""
    kept = getattr(doc, "_udp_nothing", 0)
    try:
        if kept and doc.xref_get_key(kept, "RangvoNothing")[1] == "true":
            return kept
    except Exception:  # noqa: BLE001
        pass
    x = doc.get_new_xref()
    doc.update_object(x, "<</Type/XObject/Subtype/Image/Width 1/Height 1/BitsPerComponent 8/ColorSpace/DeviceGray/RangvoNothing true>>")
    doc.update_stream(x, b"\0", new=True)
    doc._udp_nothing = x
    return x


def hide(doc, items: list, on: bool) -> None:
    """Pictures that aren't drawn (or drawn again). A part still in the scan is lifted out of it first (page_objects.lift_here)."""
    for it in items:
        if _kind(it) != "picture":
            continue
        kind, had = doc.xref_get_key(it.xref, "RangvoMask")
        if on and kind == "null":
            kind, mask = doc.xref_get_key(it.xref, "SMask")
            doc.xref_set_key(it.xref, "RangvoMask", mask if kind == "xref" else "/None")
            doc.xref_set_key(it.xref, "SMask", f"{_nothing(doc)} 0 R")
        elif not on and kind != "null":
            doc.xref_set_key(it.xref, "SMask", had if kind == "xref" else "null")
            doc.xref_set_key(it.xref, "RangvoMask", "null")
    fitz.TOOLS.store_shrink(100)                             # (MuPDF keeps pictures as they were drawn last)
    _changed(doc, True)


def is_hidden(doc, xref: int) -> bool:
    return doc.xref_get_key(xref, "RangvoMask")[0] != "null"


def hidden(doc, pno: int) -> list:
    """The hidden pictures of a page, from the bottom up."""
    if not any(is_hidden(doc, i[0]) for i in doc[pno].get_images(full=False)):
        return []
    from .pdf_edit import images
    return [i for i in images(doc, pno, True) if i.hidden]


def _changed(doc, drawn: bool = False) -> None:
    """The kept lists of things are made anew (`drawn`: the page looks different, too)."""
    if drawn:
        doc._udp_gen = getattr(doc, "_udp_gen", 0) + 1
    for kept in (getattr(doc, "_udp_memo", None) or {}).values():
        kept[1].pop("objects", None)


# ------------------------------------------------------------------ the tree itself
class Node:
    """A row: a thing (`item`) or a group (`path`, `rows`)."""

    def __init__(self, name: str, item=None, path: tuple = ()):
        self.name, self.item, self.path, self.rows = name, item, path, []

    def things(self) -> list:
        return [self.item] if self.item is not None else [t for r in self.rows for t in r.things()]


def tree(doc, pno: int, things: list, on: dict | None = None) -> list[Node]:
    """The rows for these things (the top one first, as given): a group stands where its topmost thing lies. `on`: {id of a thing:
    the thing it lies on} – the text of a ribbon stands right under the ribbon, in its group."""
    on = on or {}
    known = notes(doc, pno)
    top: list[Node] = []
    groups: dict = {}
    for it in things:
        own = on.get(id(it), it)
        path = path_of(doc, own, known) if can(own) else ()
        rows = top
        for n in range(1, len(path) + 1):
            g = groups.get(path[:n])
            if g is None:
                g = groups[path[:n]] = Node(path[n - 1], None, path[:n])
                rows.append(g)
            rows = g.rows
        rows.append(Node("", it))
    order = {"Frame": -1}
    for g in groups.values():                                # (31 Dec, the owner: "which one is above or below": the row above lies above)
        if all(r.item is None or can(on.get(id(r.item), r.item)) for r in g.rows):
            g.rows.sort(key=lambda r: (*_rank(doc, r if r.item is None else Node("", on.get(id(r.item), r.item)), known, order),
                                       r.item is not None and id(r.item) in on))
    return top


def _rank(doc, r: Node, known: dict, order: dict) -> tuple:
    if r.item is None:
        return 99, 0, 0
    name = name_of(doc, r.item, known)
    uid = r.item.thing.uid if _kind(r.item) == "scan" else r.item.part
    word = uid.split(" ")[0]
    what = word.rstrip("0123456789.")                        # ("shape2.1": how high it lies is written behind it)
    z = float(word[len(what):] or {"border": 9, "ribbon": 3, "shape": 2, "picture": 2, "ring": 1, "frame": 1, "stamp": 1}.get(what, 0))
    first = 10 - z
    y, x = r.item.rect[1], r.item.rect[0]
    if what == "ornament" and "corner" in name:
        return first, round(y / 200), x
    return first, "right" in name.lower(), y
