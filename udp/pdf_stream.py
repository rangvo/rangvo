"""Reading and changing the drawing commands of a PDF page (Phase 68).

A page's content is a list of commands: "move to, line to, curve to … fill", "show this picture", "write this
text". PyMuPDF lists the drawings of a page (`page.get_drawings()`), but it can't remove one of them on its own:
its redaction either keeps every drawing, or removes everything a rectangle touches (a page-sized background
and every border crossing it go too).

This module reads the page's own command list – standard library only – and can:

* list every painted path with its box on the page (`paths`), in the order they are painted, every form
  (`Do` of a group of commands) with its box (`forms`) and every inline picture (`BI … EI`, `inline`);
* find them again by their boxes after the page was normalised (`match`);
* change them in one step (`change`): a hidden path's painting command becomes "n" (end the path without
  painting it), so nothing else in the page changes – colours, the drawings before and after it, text and
  pictures stay byte for byte; a dropped form or inline picture is cut out of the command list.

It works on the page's own content only; paths inside a form are reported as part of that form. Before any
change the page is normalised once with `page.clean_contents()` (one content stream, the same clean-up MuPDF
does for every redaction).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import pymupdf as fitz  # (Phase 79: PyMuPDF retires the old name "fitz")

DELIM = b"()<>[]{}/%"
WS = b" \t\r\n\x0c\x00"
PAINT = {b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"}
BUILD = {b"m", b"l", b"c", b"v", b"y", b"h", b"re"}


@dataclass
class Path:
    n: int                      # number among the painted paths of the page's own content (0, 1, 2 …)
    rect: fitz.Rect             # its box on the page (PyMuPDF coordinates: unrotated, y downwards)
    op: str                     # the painting command (f, S, B …)
    start: int                  # where the painting command sits in the content stream (bytes)
    end: int
    curved: bool = False        # has curves (a logo, a circle …)
    only_rects: bool = False    # made of rectangles only ("re")
    straight: bool = True       # every line is horizontal or vertical
    soft: bool = False          # Phase 94: painted through a soft mask (a web page's blurred shadow: see-through)
    alpha: float = 1.0          # Phase 94: how solid its paint is (1 = solid; web pages paint faint boxes at 0.04)


@dataclass
class Form:
    name: str                   # its name in the page's resources (/Fm0 …)
    xref: int
    rect: fitz.Rect
    start: int                  # the "/Fm0 Do" command in the content stream (bytes)
    end: int
    ours: bool = False          # made by the editor when a drawing was moved (marked /UDPShape)


@dataclass
class Inline:
    rect: fitz.Rect             # an inline picture (BI … ID … EI) and where it is drawn
    start: int
    end: int


@dataclass
class Content:
    xref: int                   # the page's (single) content stream
    data: bytes
    paths: list = field(default_factory=list)
    forms: list = field(default_factory=list)
    inline: list = field(default_factory=list)
    pictures: list = field(default_factory=list)   # "/Im0 Do" of picture objects: Placed(rect, start, end, xref)


@dataclass
class Placed:
    rect: fitz.Rect             # a picture object shown by the page ("/Im0 Do") and where
    start: int
    end: int
    xref: int
    ctm: tuple = ()             # 30 Dec 2026: how it is placed (PDF user space), for place()
    clipped: bool = False       # … seen through a cut-out (a clipping path): it can't simply go elsewhere


# ------------------------------------------------------------------ tokens
def _tokens(data: bytes):
    """(kind, value, start, end) for every token: kind is "num", "name", "str", "arr", "dict", "op"."""
    i, n = 0, len(data)
    while i < n:
        c = data[i]
        if c in WS:
            i += 1
            continue
        if c == 0x25:                                   # % comment
            while i < n and data[i] not in b"\r\n":
                i += 1
            continue
        s = i
        if c == 0x28:                                   # ( string ) with nesting and escapes
            depth, i = 1, i + 1
            while i < n and depth:
                if data[i] == 0x5C:
                    i += 2
                    continue
                if data[i] == 0x28:
                    depth += 1
                elif data[i] == 0x29:
                    depth -= 1
                i += 1
            yield "str", data[s:i], s, i
            continue
        if c == 0x3C:                                   # <hex> or << dict >>
            if i + 1 < n and data[i + 1] == 0x3C:
                depth, i = 1, i + 2
                while i < n and depth:
                    if data[i:i + 2] == b"<<":
                        depth += 1
                        i += 2
                    elif data[i:i + 2] == b">>":
                        depth -= 1
                        i += 2
                    elif data[i] == 0x28:               # a string inside the dict
                        for _k, _v, _s, e in _tokens(data[i:]):
                            i += e
                            break
                    else:
                        i += 1
                yield "dict", data[s:i], s, i
                continue
            j = data.find(b">", i)
            i = n if j < 0 else j + 1
            yield "str", data[s:i], s, i
            continue
        if c == 0x5B:                                   # [ array ] (TJ arrays, dash patterns)
            depth, i = 1, i + 1
            while i < n and depth:
                if data[i] == 0x28:
                    for _k, _v, _s, e in _tokens(data[i:]):
                        i += e
                        break
                    continue
                if data[i] == 0x5B:
                    depth += 1
                elif data[i] == 0x5D:
                    depth -= 1
                i += 1
            yield "arr", data[s:i], s, i
            continue
        if c == 0x2F:                                   # /Name
            i += 1
            while i < n and data[i] not in WS and data[i] not in DELIM:
                i += 1
            yield "name", data[s + 1:i], s, i
            continue
        while i < n and data[i] not in WS and data[i] not in DELIM:
            i += 1
        if i == s:                                      # a stray delimiter: skip it
            i += 1
            continue
        word = data[s:i]
        if re.fullmatch(rb"[+-]?(\d+\.?\d*|\.\d+)", word):
            yield "num", float(word), s, i
            continue
        yield "op", word, s, i
        if word == b"ID":                               # inline picture: binary data up to "EI"
            j = i + 1
            while True:
                k = data.find(b"EI", j)
                if k < 0:
                    i = n
                    break
                after = data[k + 2:k + 3]
                if data[k - 1:k] in WS and (not after or after in WS):
                    i = k + 2
                    yield "op", b"EI", k, i
                    break
                j = k + 2


def _mul(a, b):
    """PDF matrices [a b c d e f]: a × b."""
    return (a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5])


def _apply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def _forms_of(page: fitz.Page) -> dict[str, int]:
    """Name → xref of the forms in the page's resources."""
    doc = page.parent
    out = {}
    try:
        for xref, name, invoker, *_rest in page.get_xobjects():
            if not invoker and doc.xref_get_key(xref, "Subtype")[1] == "/Form":    # (the page's own, not nested)
                out[name] = xref
    except Exception:  # noqa: BLE001
        pass
    return out


def _pictures_of(page: fitz.Page) -> dict[str, int]:
    """Name → xref of the picture objects the page uses itself."""
    out = {}
    try:
        for img in page.get_images(full=True):
            if not img[-1]:                                 # (referenced by the page, not inside a form)
                out[img[7]] = img[0]
    except Exception:  # noqa: BLE001
        pass
    return out


def _looks_of(page: fitz.Page) -> dict[bytes, tuple[bool | None, float | None]]:
    """Phase 94: name → (soft mask on?, fill alpha) of the page's graphics states ("/G52 gs"). None = not set by
    that state (the one before stays). A browser's "Save as PDF" paints every shadow as a black box seen through a
    soft mask – without knowing that, a shadow looked like a picture, couldn't be deleted, and turned into black
    blocks in Word."""
    doc = page.parent
    out: dict[bytes, tuple[bool | None, float | None]] = {}
    try:
        kind, val = doc.xref_get_key(page.xref, "Resources/ExtGState")
        if kind == "xref":
            val = doc.xref_object(int(val.split()[0]), compressed=True)
            kind = "dict"
        if kind != "dict":
            return out
        for name, ref in re.findall(r"/([^\s/<>\[\]()]+)\s*(\d+\s+0\s+R|<<.*?>>)", val):
            body = doc.xref_object(int(ref.split()[0]), compressed=True) if ref.endswith("R") else ref
            soft = None
            if "/SMask" in body:
                soft = not re.search(r"/SMask\s*/None", body)
            m = re.search(r"/ca\s+([-+]?\d*\.?\d+)", body)
            out[name.encode("latin-1")] = (soft, float(m.group(1)) if m else None)
    except Exception:  # noqa: BLE001
        pass
    return out


def _box(pts, to_page) -> fitz.Rect:
    """Phase 72: the box around points, in page coordinates – plain numbers (PyMuPDF's Rect |= Point for every
    point was half the time of reading a page full of drawings)."""
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    a, b, c, d, e, f = to_page
    cx = [x0 * a + y0 * c + e, x1 * a + y0 * c + e, x0 * a + y1 * c + e, x1 * a + y1 * c + e]
    cy = [x0 * b + y0 * d + f, x1 * b + y0 * d + f, x0 * b + y1 * d + f, x1 * b + y1 * d + f]
    return fitz.Rect(min(cx), min(cy), max(cx), max(cy))


READ_CACHE = 6                 # Phase 72: the last pages read, per document (a change gives new data – a new entry)


def read(page: fitz.Page, clean: bool = True) -> Content | None:
    """The painted paths, forms and inline pictures of the page's own content (None = it can't be read safely).
    `clean` – normalise the page first (needed before changing it: one content stream, so the positions are
    real); without it (just looking) several content streams are read one after the other."""
    doc = page.parent
    if clean:
        try:
            page.clean_contents()
        except Exception:  # noqa: BLE001
            return None
    conts = page.get_contents()
    if not conts or (clean and len(conts) != 1):
        return None
    xref = conts[0] if len(conts) == 1 else 0
    data = b"\n".join(doc.xref_stream(x) or b"" for x in conts)
    to_page = tuple(page.transformation_matrix)         # PDF user space → PyMuPDF page coordinates
    forms = _forms_of(page)
    pics = _pictures_of(page)
    import hashlib
    key = (page.xref, xref, hashlib.blake2b(data, digest_size=16).digest(), to_page, repr(sorted(forms.items())),
           repr(sorted(pics.items())))
    cache = getattr(doc, "_udp_reads", None)
    if cache is None:
        cache = {}
        try:
            doc._udp_reads = cache
        except AttributeError:
            pass
    if key in cache:                                    # (read already: the same commands, the same result)
        c = cache[key]
        return Content(c.xref, c.data, list(c.paths), list(c.forms), list(c.inline), list(c.pictures))
    out = Content(xref, data)
    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    looks = _looks_of(page) if b" gs" in data or b"\ngs" in data else {}
    soft, alpha, clip = False, 1.0, False
    stack = []
    nums: list[float] = []
    names: list[bytes] = []
    pts: list[tuple[float, float]] = []
    count = 0
    in_text = False
    curved, rects, other, straight = False, False, False, True
    bi = None
    for kind, val, s, e in _tokens(data):
        if kind == "num":
            nums.append(val)
            continue
        if kind == "name":
            names.append(val)
            continue
        if kind != "op":
            continue
        op = val
        if op == b"BT":
            in_text = True
        elif op == b"ET":
            in_text = False
        elif op == b"q":
            stack.append((ctm, soft, alpha, clip))
        elif op == b"Q":
            if stack:
                ctm, soft, alpha, clip = stack.pop()
        elif op == b"gs" and names:
            sm, ca = looks.get(names[-1], (None, None))
            if sm is not None:
                soft = sm
            if ca is not None:
                alpha = ca
        elif op in (b"W", b"W*"):
            clip = True
        elif op == b"cm" and len(nums) >= 6:
            ctm = _mul(tuple(nums[-6:]), ctm)
        elif op == b"BI":
            bi = (s, ctm)
        elif op == b"EI" and bi is not None:
            m = bi[1]
            r = _box([_apply(m, 0, 0), _apply(m, 1, 1), _apply(m, 1, 0), _apply(m, 0, 1)], to_page)
            out.inline.append(Inline(r, bi[0], e))
            bi = None
        elif op in BUILD and not in_text:
            if op in (b"c", b"v", b"y"):
                curved = True
            elif op == b"re":
                rects = True
            elif op in (b"l",) and len(nums) >= 2 and pts:
                a_, b_ = pts[-1], _apply(ctm, *nums[-2:])
                if abs(a_[0] - b_[0]) > 0.5 and abs(a_[1] - b_[1]) > 0.5:
                    straight = False
                other = True
            if op == b"re" and len(nums) >= 4:
                x, y, w, h = nums[-4:]
                pts += [_apply(ctm, x, y), _apply(ctm, x + w, y + h), _apply(ctm, x + w, y), _apply(ctm, x, y + h)]
            elif op in (b"m", b"l") and len(nums) >= 2:
                pts.append(_apply(ctm, *nums[-2:]))
            elif op in (b"c",) and len(nums) >= 6:
                v = nums[-6:]
                pts += [_apply(ctm, v[0], v[1]), _apply(ctm, v[2], v[3]), _apply(ctm, v[4], v[5])]
            elif op in (b"v", b"y") and len(nums) >= 4:
                v = nums[-4:]
                pts += [_apply(ctm, v[0], v[1]), _apply(ctm, v[2], v[3])]
        elif op in PAINT and not in_text:
            if pts:
                r = _box(pts, to_page)
                out.paths.append(Path(count, r, op.decode(), s, e, curved, rects and not other and not curved,
                                      straight and not curved, soft, alpha))
                count += 1
            pts = []
            curved, rects, other, straight = False, False, False, True
        elif op == b"n":
            pts = []                                     # (a clipping path, or a path ended unpainted)
            curved, rects, other, straight = False, False, False, True
        elif op == b"Do" and names and names[-1].decode("latin-1") in pics:
            m = ctm
            r = _box([_apply(m, 0, 0), _apply(m, 1, 1), _apply(m, 1, 0), _apply(m, 0, 1)], to_page)
            start = data.rfind(b"/" + names[-1], 0, s)
            out.pictures.append(Placed(r, start if start >= 0 else s, e, pics[names[-1].decode("latin-1")],
                                       tuple(ctm), clip))
        elif op == b"Do" and names:
            name = names[-1].decode("latin-1")
            fx = forms.get(name)
            if fx:
                try:
                    bbox = [float(v) for v in re.findall(r"[-+]?\d*\.?\d+", doc.xref_get_key(fx, "BBox")[1])]
                    mat = doc.xref_get_key(fx, "Matrix")
                    fm = tuple(float(v) for v in re.findall(r"[-+]?\d*\.?\d+", mat[1])) if mat[0] == "array" \
                        else (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                    m = _mul(fm, ctm)
                    r = _box([_apply(m, bbox[0], bbox[1]), _apply(m, bbox[2], bbox[3]),
                              _apply(m, bbox[2], bbox[1]), _apply(m, bbox[0], bbox[3])], to_page)
                    ours = doc.xref_get_key(fx, "UDPShape")[0] != "null"
                    start = data.rfind(b"/" + names[-1], 0, s)
                    out.forms.append(Form(name, fx, r, start if start >= 0 else s, e, ours))
                except Exception:  # noqa: BLE001
                    pass
        if op not in (b"BI", b"ID"):
            nums = []
            names = []
    cache[key] = out
    while len(cache) > READ_CACHE:
        cache.pop(next(iter(cache)))
    return Content(out.xref, out.data, list(out.paths), list(out.forms), list(out.inline), list(out.pictures))


def _splice(data: bytes, cuts: list[tuple[int, int, bytes]]) -> bytes:
    for s, e, new in sorted(cuts, reverse=True):
        data = data[:s] + new + data[e:]
    return data


def _close(a: fitz.Rect, b: fitz.Rect, tol: float = 0.6) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def match(found: list, rects) -> list | None:
    """The entries of `found` (paths, forms or inline pictures) at these boxes – one each, in order; None when
    any of them isn't there (the page changed, or it lies inside a form)."""
    out, used = [], set()
    for r in rects:
        r = fitz.Rect(r)
        hit = next((i for i, f in enumerate(found) if i not in used and _close(f.rect, r)), None)
        if hit is None:
            return None
        used.add(hit)
        out.append(found[hit])
    return out


def change(page: fitz.Page, content: Content, hide=(), drop=()) -> int:
    """One change of the page's content: the paths in `hide` paint nothing (their painting command becomes "n"
    – the path's colours and everything around it stay as they were), the forms / inline pictures in `drop`
    are taken out. Returns how many commands changed."""
    if not content.xref:
        raise ValueError("this page's content can't be changed here")
    cuts = [(p.start, p.end, b"n") for p in hide] + [(d.start, d.end, b"") for d in drop]
    if cuts:
        page.parent.update_stream(content.xref, _splice(content.data, cuts))
    return len(cuts)


def place(page: fitz.Page, content: Content, item: Placed, new) -> bool:
    """30 Dec 2026: a picture put into another box without leaving its place in the pile – what lay over it still does. (Taken
    out and placed again it came to lie on top of everything.) Its pixels stay the very same object. False: not possible here."""
    new, old = fitz.Rect(new), fitz.Rect(item.rect)
    if not content.xref or item.clipped or len(item.ctm) != 6 or old.is_empty or new.is_empty:
        return False
    page_m = fitz.Matrix(page.transformation_matrix)
    kx, ky = new.width / old.width, new.height / old.height
    go = page_m * fitz.Matrix(kx, 0, 0, ky, new.x0 - old.x0 * kx, new.y0 - old.y0 * ky) * ~page_m
    was = fitz.Matrix(*item.ctm)
    if abs(was.a * was.d - was.b * was.c) < 1e-9:
        return False
    m = was * go * ~was
    show = content.data[item.start:item.end]
    wrap = b"q " + b" ".join(fine(v) for v in m) + b" cm " + show + b" Q"
    page.parent.update_stream(content.xref, _splice(content.data, [(item.start, item.end, wrap)]))
    return True


def only_drawings(doc: fitz.Document, xref: int, depth: int = 0) -> bool:
    """A form that draws lines and fills only – no text, no pictures (also in the forms it uses)."""
    if depth > 4:
        return False
    try:
        body = doc.xref_stream(xref) or b""
    except Exception:  # noqa: BLE001
        return False
    if b"BT" in body or b"BI" in body:
        return False
    if b"Do" in body:
        res = doc.xref_get_key(xref, "Resources/XObject")
        text = res[1] if res[0] == "dict" else ""
        if res[0] == "xref":
            text = doc.xref_object(int(res[1].split()[0]))
        refs = [int(x) for x in re.findall(r"/[^\s/<>\[\]()]+\s+(\d+)\s+0\s+R", text)]
        if not refs:
            return False
        for r in refs:
            if doc.xref_get_key(r, "Subtype")[1] != "/Form" or not only_drawings(doc, r, depth + 1):
                return False
    return True


def mark_ours(doc: fitz.Document, xref: int) -> None:
    """A form the editor placed (a moved drawing): it is shown as one drawing from now on."""
    doc.xref_set_key(xref, "UDPShape", "true")


SEE_THROUGH = 0.35             # Phase 94: paint less solid than this is a shadow / see-through box (page_objects too)


def see_through(content: Content) -> list:
    """Phase 94: the filled boxes painted through a soft mask or almost see-through – a web page's shadows."""
    return [p for p in content.paths if p.op not in ("S", "s") and (p.soft or p.alpha < SEE_THROUGH)]


def hide_see_through(doc: fitz.Document, pages=None) -> int:
    """Phase 94: the shadows of a web page saved as PDF paint nothing any more – for programs that don't
    understand see-through paint (Word got a black block behind every paragraph). Returns how many."""
    n = 0
    for pno in (pages if pages is not None else range(doc.page_count)):
        page = doc[pno]
        try:
            look = read(page, clean=False)
            if look is None or not see_through(look):
                continue
            content = read(page, clean=True)
            if content is None:
                continue
            n += change(page, content, hide=see_through(content))
        except Exception:  # noqa: BLE001 – a page that can't be read stays as it is
            continue
    return n


# ------------------------------------------------------------------ Phase 97: text, by its own commands
SHOW = {b"Tj", b"TJ", b"'", b'"'}


@dataclass
class TextGroup:
    start: int                  # BT
    end: int                    # end of ET
    shows: list = field(default_factory=list)     # (start of the operands, end of the operator, operator)


def text_groups(data: bytes) -> list[TextGroup]:
    """The page's text objects (BT … ET), each with its show commands – in the order they are drawn."""
    out: list[TextGroup] = []
    cur = None
    arg = None
    for kind, val, s, e in _tokens(data):
        if kind != "op":
            if arg is None:
                arg = s
            continue
        if val == b"BT":
            cur = TextGroup(s, e)
        elif val == b"ET" and cur is not None:
            cur.end = e
            out.append(cur)
            cur = None
        elif val in SHOW and cur is not None:
            cur.shows.append((arg if arg is not None else s, e, val))
        arg = None
    return out


def cut_text(page: fitz.Page, owned) -> bool:
    """Phase 97: the text drawn by the page's text objects number `owned` (in drawing order, counting only those
    that show text) taken out of the page's commands – only their show commands, so the font, spacing and
    position settings stay for the text after them. Everything else on the page stays byte for byte. False (and
    nothing changed) when the page can't be read that way."""
    doc = page.parent
    try:
        page.clean_contents()
    except Exception:  # noqa: BLE001
        return False
    conts = page.get_contents()
    if len(conts) != 1:
        return False
    data = doc.xref_stream(conts[0]) or b""
    groups = [g for g in text_groups(data) if g.shows]
    want = sorted(set(owned))
    if not want or want[-1] >= len(groups):
        return False
    cuts = []
    for i in want:
        for a, b, op in groups[i].shows:
            if op in (b"'", b'"'):
                cuts.append((a, b, b"T*"))         # (these also move to the next line: that part stays)
            else:
                cuts.append((a, b, b""))
    doc.update_stream(conts[0], _splice(data, cuts))
    return True


def drawn_text_groups(page: fitz.Page) -> int:
    """How many text objects of the page show text (after clean_contents)."""
    conts = page.get_contents()
    if len(conts) != 1:
        return -1
    return sum(1 for g in text_groups(page.parent.xref_stream(conts[0]) or b"") if g.shows)


# ------------------------------------------------------------------ Phase 103: forms unpacked into the page
RES_KINDS = ("Font", "XObject", "ExtGState", "ColorSpace", "Pattern", "Shading", "Properties")


def _dict_entries(doc: fitz.Document, xref: int, key: str) -> dict[str, str]:
    """The entries of a small resource dictionary – {name: value as PDF source ("5 0 R", "<<…>>", "[…]")}."""
    kind, val = doc.xref_get_key(xref, key)
    if kind == "xref":                                   # the dictionary itself is an object of its own
        try:
            inner = int(val.split()[0])
        except (ValueError, IndexError):
            return {}
        return {k: doc.xref_get_key(inner, k)[1] for k in doc.xref_get_keys(inner)}
    if kind != "dict":
        return {}
    out, toks = {}, list(_tokens(val.encode("latin-1")[2:-2]))
    i = 0
    while i + 1 < len(toks):
        k, v = toks[i], toks[i + 1]
        if k[0] != "name":
            i += 1
            continue
        if v[0] == "num" and i + 3 < len(toks) and toks[i + 2][0] == "num" and toks[i + 3][1] == b"R":
            out[k[1].decode("latin-1")] = f"{int(v[1])} {int(toks[i + 2][1])} R"
            i += 4
            continue
        out[k[1].decode("latin-1")] = val.encode("latin-1")[2:-2][v[2]:v[3]].decode("latin-1")
        i += 2
    return out


def _has_text(doc: fitz.Document, xref: int, depth: int = 0) -> bool:
    """Does this form draw text – itself or through a form inside it?"""
    if depth > 4:
        return False
    data = doc.xref_stream(xref) or b""
    if any(g.shows for g in text_groups(data)):
        return True
    for name, val in _dict_entries(doc, xref, "Resources/XObject").items():
        try:
            inner = int(val.split()[0])
        except (ValueError, IndexError):
            continue
        if doc.xref_get_key(inner, "Subtype")[1] == "/Form" and _has_text(doc, inner, depth + 1):
            return True
    return False


def _num_list(src: str, n: int) -> list[float] | None:
    vals = re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)", src or "")
    return [float(v) for v in vals[:n]] if len(vals) >= n else None


def fine(v: float) -> bytes:
    """A number of a matrix with all the places it needs (a picture is one unit wide: 0.000001 of it is seen at 3 m)."""
    return (b"%.10f" % v).rstrip(b"0").rstrip(b".") or b"0"


def _fmt(v: float) -> bytes:
    return (b"%.6f" % v).rstrip(b"0").rstrip(b".") or b"0"


def unpack_text_forms(page: fitz.Page, passes: int = 4) -> int:
    """Phase 103 (the owner's plan: "every PDF opens up"): the forms of the page that draw text – the containers
    InDesign, Ghostscript and stamping tools wrap a page in – put into the page's own commands, so each text
    object there is a layer of its own (`cut_text`) and text printed across other text inside them can be
    changed alone. Each form becomes `q <its matrix> cm <its box> re W n <its commands> Q` – the same place, the
    same clip; its fonts, pictures and other resources are added to the page under new names (`Fx12_F1`), so
    nothing clashes. A form other pages also use is left as it is for them (its commands are copied here).
    Forms inside forms are unpacked in further passes. Returns how many were unpacked."""
    doc = page.parent
    done = 0
    for _ in range(passes):
        try:
            page.clean_contents()
        except Exception:  # noqa: BLE001
            return done
        conts = page.get_contents()
        if len(conts) != 1:
            return done
        data = doc.xref_stream(conts[0]) or b""
        forms = {n: x for n, x in _forms_of(page).items() if _has_text(doc, x)}
        if not forms:
            return done
        toks = list(_tokens(data))
        cuts = []
        for i, (kind, val, s, e) in enumerate(toks):
            if kind != "op" or val != b"Do" or i == 0 or toks[i - 1][0] != "name":
                continue
            name = toks[i - 1][1].decode("latin-1")
            xref = forms.get(name)
            if xref is None:
                continue
            body = _renamed_body(doc, page, xref)
            if body is None:
                continue
            m = _num_list(doc.xref_get_key(xref, "Matrix")[1], 6) or [1, 0, 0, 1, 0, 0]
            bb = _num_list(doc.xref_get_key(xref, "BBox")[1], 4)
            head = b"q " + b" ".join(fine(v) for v in m) + b" cm "
            if bb:
                x0, y0, x1, y1 = bb
                head += b" ".join(_fmt(v) for v in (min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0))) + \
                    b" re W n "
            cuts.append((toks[i - 1][2], e, head + b"\n" + body + b"\nQ"))
        if not cuts:
            return done
        doc.update_stream(conts[0], _splice(data, cuts))
        done += len(cuts)
    return done


def _renamed_body(doc: fitz.Document, page: fitz.Page, xref: int) -> bytes | None:
    """The form's commands with its resource names made unique, its resources added to the page."""
    data = doc.xref_stream(xref)
    if data is None:
        return None
    rename: dict[bytes, bytes] = {}
    own = any(doc.xref_get_key(xref, f"Resources/{k}")[0] != "null" for k in RES_KINDS)
    if own:
        for kind in RES_KINDS:
            for name, val in _dict_entries(doc, xref, f"Resources/{kind}").items():
                new = f"Fx{xref}_{name}"
                rename[name.encode("latin-1")] = new.encode("latin-1")
                _add_resource(doc, page, kind, new, val)
    if not rename:
        return data
    cuts = [(s, e, b"/" + rename[v]) for kind, v, s, e in _tokens(data) if kind == "name" and v in rename]
    return _splice(data, cuts)


def _add_resource(doc: fitz.Document, page: fitz.Page, kind: str, name: str, val: str) -> None:
    """One resource entry added to the page's /Resources (made the page's own first when inherited)."""
    rkind, rval = doc.xref_get_key(page.xref, "Resources")
    if rkind == "null":                                   # (inherited or none: the page gets its own)
        doc.xref_set_key(page.xref, "Resources", "<<>>")
        rkind, rval = "dict", "<<>>"
    target = page.xref
    path = f"Resources/{kind}"
    if rkind == "xref":
        target = int(rval.split()[0])
        path = kind
    sub_kind, sub_val = doc.xref_get_key(target, path)
    if sub_kind == "xref":
        target, path = int(sub_val.split()[0]), ""
    elif sub_kind == "null":
        doc.xref_set_key(target, path, "<<>>")
    doc.xref_set_key(target, f"{path}/{name}" if path else name, val)
