"""Phase 133A – typed words that look like the printed ones (the owner: "typed text doesn't grow beyond its box").

A scan has no font: a line's size used to be estimated once, for Arial. On a page set in a narrow face the typed words came
out up to half as wide again, and Bengali – drawn in some other font Windows picked – too small or too large. Now each line
knows, for each script in it, the font to type in, its size and how wide its letters are drawn, measured on the ink itself:
the line's own words are laid out in the font and compared with the page – their height gives the size, their width the
stretch. The typing box and the page use the same numbers and the same font files (Bengali and Hindi: the Noto fonts that come
with the app), so what is typed is what is seen, on every PC.

`fit(lines, …)` fills in line["look"] = {"l": [font family, size, stretch, weight], "b": [size, stretch, weight], "d": […]}
– l: Latin and everything else, b: Bengali, d: Hindi / Devanagari; weight = how much more ink the print has than the font.
"""
from __future__ import annotations

import functools
import math
import re
import statistics

import pymupdf as fitz

EM = 60.0                                  # the size the words are laid out at for comparing
SHRINK, GROW = 0.62, 1.45                  # the stretch stays believable
NARROW = {"helv": ("Arial Narrow", "Liberation Sans Narrow")}
_FILES = {"b": "NotoSansBengali.ttf", "d": "NotoSansDevanagari.ttf"}
NAMES = {"b": "Noto Sans Bengali", "d": "Noto Sans Devanagari"}


def script(t: str) -> str:
    """"b" Bengali, "d" Devanagari, "l" everything else – of a word."""
    if any("\u0980" <= c <= "\u09ff" for c in t):
        return "b"
    if any("\u0900" <= c <= "\u097f" and c not in "\u0964\u0965" for c in t):
        return "d"
    return "l"


@functools.lru_cache(maxsize=4)
def file_of(s: str) -> str:
    """The app's own font file of a script ("" – not there)."""
    from .tools import resource_path
    try:
        p = resource_path("assets/fonts") / _FILES[s]
        return str(p) if p.is_file() else ""
    except Exception:  # noqa: BLE001
        return ""


def choice_of(s: str):
    """The font a Bengali / Hindi word is written in (pdf_edit.FontChoice), None when the app's file isn't there."""
    from .pdf_edit import FontChoice
    path = file_of(s)
    return FontChoice(NAMES[s], path, exact=True) if path else None


def _ink_boxes(words: tuple, path: str, base14: str, shaped: bool) -> dict:
    """How the ink of each word lies in a font, in ems: {word: (left, top above the baseline, right, bottom below it, how
    much ink there is)}."""
    import numpy as np
    out: dict = {}
    todo = list(dict.fromkeys(words))
    step = 2.4 * EM
    for a in range(0, len(todo), 40):
        some = todo[a:a + 40]
        doc = fitz.open()
        try:
            wide = max(len(w) for w in some) * EM * 1.3 + 200
            pg = doc.new_page(width=wide, height=step * (len(some) + 1))
            bases = []
            if shaped:
                from .pdf_edit import _css, FontChoice
                css, arch = _css(FontChoice("x", path), EM, "#000000", False, False, "left")
                import html
                for k, w in enumerate(some):
                    r = fitz.Rect(60, step * k + 10, wide - 10, step * (k + 1) + 60)
                    pg.insert_htmlbox(r, f"<p>{html.escape(w)}</p>", css=css, archive=arch)
                    got = [sp["origin"][1] for b in pg.get_text("dict", clip=r)["blocks"] for ln in b.get("lines", [])
                           for sp in ln["spans"] if sp["text"].strip() and step * k < sp["origin"][1] < step * (k + 1) + 10]
                    bases.append(got[0] if got else None)
            else:
                name = "f0" if path else base14
                if path:
                    from .pdf_edit import font_data
                    pg.insert_font(fontname=name, fontbuffer=font_data(path))
                for k, w in enumerate(some):
                    y = step * k + 1.5 * EM
                    pg.insert_text(fitz.Point(60, y), w, fontname=name, fontsize=EM)
                    bases.append(y)
            pix = pg.get_pixmap(colorspace=fitz.csGRAY, alpha=False)
            g = 255 - np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
            for k, (w, y) in enumerate(zip(some, bases)):
                if y is None:
                    continue
                y0, y1 = max(0, int(y - 1.25 * EM)), min(g.shape[0], int(y + 0.75 * EM))
                m = g[y0:y1] > 110
                ys, xs = np.flatnonzero(m.any(axis=1)), np.flatnonzero(m.any(axis=0))
                if len(ys) and len(xs):
                    out[w] = ((xs[0] - 60) / EM, (y - (y0 + ys[0])) / EM, (xs[-1] + 1 - 60) / EM,
                              (y0 + ys[-1] + 1 - y) / EM, float(g[y0:y1].sum()) / 255 / EM / EM)
        finally:
            doc.close()
    return out


def _printed(gray, w: dict, ln: dict, z: float, ox: float, oy: float):
    """The ink of a printed word: (width, height, how much of it) in points; only from its own rows."""
    import numpy as np
    lo, hi = ln.get("lim") or (None, None)
    pad = 0.35 * (ln["base"] - ln["top"])
    top = ln["top"] - pad if lo is None else max(lo, ln["top"] - pad)
    bot = ln["base"] + max(pad, ln["bottom"] - ln["base"]) if hi is None else min(hi, ln["bottom"] + pad)
    x0, x1 = int((w["x"][0] - ox) * z), int(math.ceil((w["x"][1] - ox) * z))
    y0, y1 = max(0, int((top - oy) * z)), min(gray.shape[0], int(math.ceil((bot - oy) * z)))
    if x1 - x0 < 3 or y1 - y0 < 4:
        return None
    part = gray[y0:y1, max(0, x0):x1].astype(np.float32)
    paper, ink = float(ln["paperv"]), float(ln["inkv"])
    m = (part < (paper + ink) / 2) if ink < paper else (part > (paper + ink) / 2)
    rows = m.any(axis=1)
    at = min(len(rows) - 1, max(0, int((ln["base"] - 0.35 * (ln["base"] - ln["top"]) - oy) * z) - y0))
    if not rows[at]:
        near = np.flatnonzero(rows)
        if not len(near):
            return None
        at = int(near[np.argmin(abs(near - at))])
    # (from the middle of the letters outwards; a gap of more than a hair ends the word – the next line is not its own)
    gap = max(2, int(0.16 * (ln["base"] - ln["top"]) * z))
    a = b = at
    while a > 0 and rows[max(0, a - gap):a].any():
        a -= 1
    while b < len(rows) - 1 and rows[b + 1:b + 1 + gap].any():
        b += 1
    cover = np.clip((paper - part[a:b + 1]) / (paper - ink), 0, 1) if abs(paper - ink) > 1 else m[a:b + 1]
    return w["x"][1] - w["x"][0], (b - a + 1) / z, float(cover.sum()) / z / z


def trim(lines: list[dict]) -> list[dict]:
    """Words read into a border or an ornament at the end of a line go: their letters would have to be far wider or narrower
    than the page's own. A row of nothing else goes whole."""
    mid: dict = {}
    for ln in lines:
        for w in ln["words"]:
            s = script(w["t"])
            if w.get("_fit") and ln.get("look"):
                mid.setdefault(s, []).append((w["_fit"] / ln["look"][s][1 if s == "l" else 0], len(w["t"])))
    mid = {s: _median(v) for s, v in mid.items()}
    out = []
    for ln in lines:
        def odd(w):
            s = script(w["t"])
            if not w.get("_fit") or not ln.get("look") or len(w["t"]) < 2:
                return False
            sx = w["_fit"] / ln["look"][s][1 if s == "l" else 0] / mid[s]
            digits = sum(c.isdigit() for c in w["t"]) >= 0.8 * len(w["t"])
            return not 0.72 < sx < 1.4 and (digits or s != main)
        n: dict = {}
        for w in ln["words"]:
            n[script(w["t"])] = n.get(script(w["t"]), 0) + (0 if all(c.isdigit() for c in w["t"]) else len(w["t"]))
        main = max(n, key=n.get)
        ws = list(ln["words"])
        cut = False
        while ws and odd(ws[0]):
            ws, cut = ws[1:], True
        while ws and (odd(ws[-1]) or cut and len(ws[-1]["t"]) <= 2 and script(ws[-1]["t"]) != main):
            ws, cut = ws[:-1], True
        small = sum(len(w["t"]) for w in ws) <= 16
        if not ws or ln["size"] > 2.6 * max(1.0, ln["base"] - ln["top"]) or \
                small and len(ws) > 1 and ln.get("even", 0) > 0.3:
            continue
        if cut:
            ln["words"] = ws
            ln["rect"] = [ws[0]["x"][0], ln["rect"][1], max(w["x"][1] for w in ws), ln["rect"][3]]
        out.append(ln)
    for ln in out:
        for w in ln["words"]:
            w.pop("_fit", None)
    return out


def _median(pairs):
    pairs = sorted(pairs)
    half, acc = sum(w for _v, w in pairs) / 2, 0.0
    for v, w in pairs:
        acc += w
        if acc >= half:
            return v
    return 0.0


def untangle(ln: dict) -> bool:
    """Tesseract sometimes gives the end of a Bengali word to the next one ("আমা তোর কে" for "আমাকে তোর") – with a box lying on
    its neighbour's. Such a piece goes back to the word whose print is too wide for its letters. True: put right."""
    ws, done = ln["words"], False
    n = 1
    while n < len(ws):
        a, b = ws[n - 1], ws[n]
        on = min(a["x"][1], b["x"][1]) - max(a["x"][0], b["x"][0])
        if on < 0.6 * min(a["x"][1] - a["x"][0], b["x"][1] - b["x"][0]) or script(b["t"]) == "l" or len(b["t"]) > 4:
            n += 1
            continue
        ch = choice_of(script(b["t"]))
        if ch is None:
            return done

        def wide(w, t=None, ch=ch):
            box = ink_of(t or w["t"], ch, bool(w.get("b")), shaped=True)
            return (w["x"][1] - w["x"][0]) / max(0.05, box[2] - box[0]) if box else 0.0

        rest = [wide(w) for i, w in enumerate(ws) if abs(i - n) > 2 and script(w["t"]) == script(b["t"])]
        if len(rest) < 2:
            n += 1
            continue
        mid = statistics.median(rest)
        ways = []
        for i in (n - 2, n - 1):
            if i >= 0:
                cost = sum(abs(math.log(max(0.05, wide(ws[k], ws[k]["t"] + b["t"] if k == i else None)) / mid))
                           for k in (n - 2, n - 1) if k >= 0)
                ways.append((cost, i))
        cost, i = min(ways)
        if cost > 0.35 * len(ways):
            n += 1
            continue
        ws[i]["t"] += b["t"]
        a["x"] = [min(a["x"][0], b["x"][0]), max(a["x"][1], b["x"][1])]
        del ws[n]
        done = True
    return _shift(ws) or done


_SIGN = "\u0900-\u0903\u093c\u093e-\u094d\u0981-\u0983\u09bc\u09be-\u09cd\u09d7"
_LAST = re.compile(rf"(?:[^\s{_SIGN}][\u094d\u09cd])*[^\s{_SIGN}][{_SIGN}]*$")
_FIRST = re.compile(rf"^(?:[^\s{_SIGN}][\u094d\u09cd])*[^\s{_SIGN}][{_SIGN}]*")


def _shift(ws: list[dict]) -> bool:
    """A letter on the wrong side of a gap ("আমিচ রম" for "আমি চরম"): one word printed much too narrow for its letters beside one
    much too wide. Moved only when both fit well afterwards."""
    done = False
    for a, b in zip(ws, ws[1:]):
        s = script(a["t"])
        if s == "l" or script(b["t"]) != s or choice_of(s) is None:
            continue

        def wide(w, t, ch=choice_of(s)):
            box = ink_of(t, ch, bool(w.get("b")), shaped=True)
            return (w["x"][1] - w["x"][0]) / max(0.05, box[2] - box[0]) if box else 0.0

        rest = [wide(w, w["t"]) for w in ws if w is not a and w is not b and script(w["t"]) == s and len(w["t"]) > 2]
        if len(rest) < 3:
            continue
        mid = statistics.median(rest)

        def off(ta, tb, a=a, b=b, mid=mid, wide=wide):
            return [math.log(max(0.05, r) / mid) for r in (wide(a, ta), wide(b, tb))]

        ra, rb = off(a["t"], b["t"])
        if ra < -0.12 and rb > 0.12:
            m = _LAST.search(a["t"])
            if not m or not m.start():
                continue
            ta, tb = a["t"][:m.start()], m.group() + b["t"]
        elif ra > 0.12 and rb < -0.12:
            m = _FIRST.search(b["t"])
            if not m or m.end() >= len(b["t"]):
                continue
            ta, tb = a["t"] + m.group(), b["t"][m.end():]
        else:
            continue
        na, nb = off(ta, tb)
        if max(abs(na), abs(nb)) < 0.13 and abs(na) + abs(nb) < 0.5 * (abs(ra) + abs(rb)):
            a["t"], b["t"], done = ta, tb, True
    return done


def fit(lines: list[dict], gray, z: float, ox: float, oy: float) -> None:
    """Measure the look of recognised lines (`gray`: the page's pixels at `z` a point, starting at ox / oy)."""
    for ln in lines:
        if untangle(ln) and "text" in ln:
            ln["text"] = " ".join(w["t"] for w in ln["words"])
    _fit(lines, gray, z, ox, oy)
    if _bold_again(lines):
        for ln in lines:
            ln.pop("look", None)
        _fit(lines, gray, z, ox, oy)


def _bold_again(lines) -> bool:
    """Which words are bold, told from the strokes against the size of the letters, each script for itself (Bengali strokes
    beside English ones made ordinary words count as bold). True: something changed."""
    rel: dict = {}
    for ln in lines:
        for w in ln["words"]:
            if w.get("sw") and w.get("k", "img") == "img" and len(w["t"]) >= 3 and ln.get("look"):
                s = script(w["t"])
                size = ln["look"][s][1 if s == "l" else 0]
                rel.setdefault(s, []).append((w["sw"] / max(1.0, size), ln, w))
    changed = False
    for s, items in rel.items():
        if len(items) < 6:
            continue
        mid = statistics.median(v for v, _l, _w in items)
        by: dict = {}
        for v, ln, w in items:
            by.setdefault(id(ln), (ln, []))[1].append((v / mid, w))
        for ln, ws in by.values():
            whole = statistics.median(v for v, _w in ws) >= 1.28        # (most of the line is)
            now = {id(w): int(v >= (1.12 if whole else 1.33)) for v, w in ws}
            for w in ln["words"]:
                b = now.get(id(w), int(whole) if script(w["t"]) == s else None)
                if b is not None and b != int(bool(w.get("b"))):
                    w["b"] = b
                    changed = True
    return changed


def _fit(lines: list[dict], gray, z: float, ox: float, oy: float) -> None:
    from .pdf_edit import match_font
    from .scan_edit import _STYLE
    todo = [ln for ln in lines if not ln.get("path") and ln["words"]]
    if not todo:
        return
    for s in ("b", "d"):
        words = [(ln, w) for ln in todo for w in ln["words"] if w.get("k", "img") == "img" and script(w["t"]) == s]
        path = file_of(s)
        if not words or not path:
            continue
        ref = _ink_boxes(tuple(w["t"] for _l, w in words), path, "", True)
        _fit_script(s, words, ref, gray, z, ox, oy)
    # Latin: the font the line was named, a narrow cut of it, and the page's usual one – the one whose words fit best
    words = [(ln, w) for ln in todo for w in ln["words"] if w.get("k", "img") == "img" and script(w["t"]) == "l" and
             sum(c.isalnum() for c in w["t"]) >= 2]
    usual = statistics.mode([ln["font"] for ln in todo])
    fams = {}
    for ln in todo:
        # (Arial always stands beside a typewriter guess: narrow capitals on a stamp look like Courier at first sight)
        for f in (ln["font"], usual, *(("Arial",) if ln.get("mono") else ()), *NARROW["helv"]):
            fams.setdefault(f, None)
    refs = {}
    for f in fams:
        for bold in (False, True):
            texts = tuple(w["t"] for _l, w in words if bool(w.get("b")) == bold)
            if not texts:
                continue
            ch = match_font(f, bold, False, family=f)
            if f in NARROW["helv"] and ch.name.lower() != f.lower():
                continue                                        # (not on this PC)
            base = {"Times": "tiro", "Courier": "cour"}.get(ch.name, "helv")
            refs.setdefault(f, {}).update({(t, bold): v for t, v in
                                           _ink_boxes(texts, ch.path, _STYLE[base][int(bold)], False).items()})
    seen, total = {}, {}
    for ln in todo:
        mine = [w for l2, w in words if l2 is ln]
        n = sum(len(w["t"]) for w in mine)
        for f, ref in refs.items() if mine else ():
            if ln.get("serif") and f in NARROW["helv"]:
                continue
            got = _measure(ln, mine, {w["t"]: ref.get((w["t"], bool(w.get("b")))) for w in mine}, gray, z, ox, oy)
            if got is None:
                continue
            size, sx, spread, heavy = got
            cost = spread + 0.35 * abs(math.log(sx))
            seen.setdefault(id(ln), {})[f] = (cost, size, sx, heavy, spread)
            c = total.setdefault(f, [0.0, 0])
            c[0] += cost * n
            c[1] += n
    most = max((c[1] for c in total.values()), default=0)
    main = min((f for f in total if total[f][1] >= 0.8 * most), key=lambda f: total[f][0] / total[f][1], default=None)
    for ln in todo:                                             # (one text, one font – unless a line is clearly in another)
        have = seen.get(id(ln))
        if not have:
            if ln.get("mono"):                                  # (no Latin word that says so)
                ln["font"], ln["mono"] = "Arial", False
            continue
        real = {f: v for f, v in have.items() if not f.startswith("Courier") or 0.88 < v[2] < 1.14}
        have = real or have                                     # (a typewriter's letters aren't narrow)
        own = min(have, key=lambda f: have[f][0])
        long_ = sum(len(w["t"]) for l2, w in words if l2 is ln) >= 24
        f = own if main not in have or (long_ and have[own][0] < have[main][0] - 0.08) else main
        ln.setdefault("look", {})["l"] = [f, round(float(have[f][1]), 2), round(float(have[f][2]), 3),
                                            round(float(have[f][3]), 2)]
        ln["even"] = round(float(have[f][4]), 3)
        if ln.get("mono") and f in ("Arial", *NARROW["helv"]):      # (its words aren't as wide as a typewriter's)
            ln["font"], ln["mono"], ln["serif"] = f, False, False
    _same_sizes(todo)
    _lend(todo)


def _fit_script(s, words, ref, gray, z, ox, oy):
    by: dict = {}
    for ln, w in words:
        by.setdefault(id(ln), (ln, []))[1].append(w)
    for ln, ws in by.values():
        got = _measure(ln, ws, {w["t"]: ref.get(w["t"]) for w in ws}, gray, z, ox, oy)
        if got is not None:
            ln.setdefault("look", {})[s] = [round(float(got[0]), 2), round(float(got[1]), 3), round(float(got[3]), 2)]
            ln["even"] = min(round(float(got[2]), 3), ln.get("even", 9))


def _measure(ln, ws, ref, gray, z, ox, oy):
    """(size, stretch, how unequal the words' widths are, how much more ink the print has than the font) of the words of
    one line in one font."""
    tall, wide, much = [], [], []
    for w in ws:
        r = ref.get(w["t"])
        p = _printed(gray, w, ln, z, ox, oy) if r else None
        if p is None or r[2] - r[0] < 0.05 or r[1] + r[3] < 0.1:
            continue
        n = max(1, len(w["t"]))
        tall.append((p[1] / (r[1] + r[3]), n))
        wide.append((p[0] / (r[2] - r[0]), n))
        much.append((p[2] / max(1e-4, r[4]), n))
        w["_fit"] = p[0] / (r[2] - r[0])
    if not tall:
        return None
    size = _median(tall)
    if size < 2:
        return None
    sx = _median(wide) / size
    if not SHRINK <= sx <= GROW:                                # (misread words, or a wrong height: the width counts)
        size *= sx / min(GROW, max(SHRINK, sx))
        sx = min(GROW, max(SHRINK, sx))
    m = _median(wide)
    heavy = min(1.7, max(0.7, _median(much) / (size * size * sx)))
    return size, sx, sum(abs(math.log(v / m)) * n for v, n in wide) / sum(n for _v, n in wide), heavy


def _same_sizes(lines) -> None:
    """Lines of one text measure within a few per cent of each other: they get one size (each keeps its own width)."""
    for s in ("l", "b", "d"):
        k = 1 if s == "l" else 0
        have = sorted((ln["look"][s][k], sum(len(w["t"]) for w in ln["words"] if script(w["t"]) == s), id(ln))
                      for ln in lines if s in ln.get("look", {}))
        groups: list = []
        for e in have:
            if groups and e[0] <= groups[-1][0][0] * 1.07 and e[0] <= groups[-1][-1][0] * 1.045:
                groups[-1].append(e)
            else:
                groups.append([e])
        want = {}
        for g in groups:
            v = _median([(a, max(1, n)) for a, n, _i in g])
            want.update({i: v for _a, _n, i in g})
        for ln in lines:
            if s in ln.get("look", {}) and id(ln) in want:
                old = ln["look"][s]
                new = want[id(ln)]
                old[k + 1] = round(float(min(GROW, max(SHRINK, old[k + 1] * old[k] / new))), 3)
                old[k] = round(float(new), 2)
        for g in groups:                                        # (a short or misread line can't tell its width: the others do)
            of = [(ln, sum(len(w["t"]) for w in ln["words"] if script(w["t"]) == s)) for ln in lines
                  if s in ln.get("look", {}) and any(i == id(ln) for _a, _n, i in g)]
            mid = _median([(ln["look"][s][k + 1], max(1, n)) for ln, n in of])
            for ln, n in of:
                if n < 16 and abs(math.log(ln["look"][s][k + 1] / mid)) > 0.08:
                    ln["look"][s][k + 1] = round(float(mid), 3)


def _lend(lines) -> None:
    """A script a line doesn't have yet (Bengali typed into an English line): sized as the page sets the two side by side –
    or, on a page without the pair, so that its letters are as tall as the line's."""
    pairs: dict = {}
    for ln in lines:
        lk = ln.get("look", {})
        if "l" in lk:
            for s in ("b", "d"):
                if s in lk:
                    pairs.setdefault(s, []).append((lk[s][0] / lk["l"][1], lk[s][1], lk["l"][2], lk["l"][0],
                                                        lk[s][2], lk["l"][3]))
    for ln in lines:
        lk = ln.setdefault("look", {})
        for s in ("b", "d"):
            if s in lk:
                continue
            if pairs.get(s) and "l" in lk:
                lk[s] = [round(lk["l"][1] * statistics.median(p[0] for p in pairs[s]), 2),
                         round(statistics.median(p[1] for p in pairs[s]), 3),
                         round(statistics.median(p[4] for p in pairs[s]), 2)]
            else:
                size = lk["l"][1] if "l" in lk else lk[{"b": "d", "d": "b"}[s]][0] if {"b": "d", "d": "b"}[s] in lk \
                    else float(ln["size"])
                lk[s] = [round(size, 2), 1.0, 1.0]
        if "l" not in lk:
            s = script("".join(w["t"] for w in ln["words"]))
            s = s if s != "l" else "b"
            if pairs.get(s):
                p = pairs[s]
                fams = [q[3] for q in p]
                lk["l"] = [statistics.mode(fams), round(lk[s][0] / statistics.median(q[0] for q in p), 2),
                           round(statistics.median(q[2] for q in p), 3), round(statistics.median(q[5] for q in p), 2)]
            else:
                lk["l"] = [ln["font"], round(lk[s][0], 2), 1.0, 1.0]


def ink_of(text: str, choice, bold: bool = False, shaped: bool = False):
    """How the ink of a text lies in a font, in ems (left, top above the baseline, right, bottom below it) – None: empty."""
    from .scan_edit import _STYLE
    base = {"Times": "tiro", "Courier": "cour"}.get(choice.name, "helv")
    return _one_box(text, choice.path, _STYLE[base][int(bold)], shaped)


@functools.lru_cache(maxsize=600)
def _one_box(text: str, path: str, base14: str, shaped: bool):
    return _ink_boxes((text,), path, base14, shaped).get(text)


def space_of(ta: str, tb: str, choice, bold: bool, size: float, sx: float) -> float:
    """The space from ink to ink that a font has between two typed words (0: not known – a script whose letters join, a font of the PDF)."""
    a, b = ta[-1:], tb[:1]
    if not a or not b or choice is None or script(a) != "l" or script(b) != "l":
        return 0.0
    try:
        one, two, both = (ink_of(t, choice, bold) for t in (a, b, f"{a} {b}"))
    except Exception:  # noqa: BLE001 – (a font without these letters)
        return 0.0
    if None in (one, two, both):
        return 0.0
    return max(0.0, (both[2] - both[0]) - (one[2] - one[0]) - (two[2] - two[0])) * size * sx


def of_line(doc, pno: int, ln: dict) -> dict:
    """The look of one line – measured now when it was recognised before Phase 133A (kept with the line)."""
    if ln.get("look"):
        return ln["look"]
    from . import scan_edit
    page = doc[pno]
    r = fitz.Rect(ln["rect"]) + (-4, -0.6 * ln["size"], 4, 0.6 * ln["size"])
    r &= page.rect
    z = max(2.0, min(float(ln.get("z") or 300 / 72), 6.0))
    try:
        rgb = scan_edit._render(page, r, z)
        fit([ln], scan_edit._gray(rgb), z, r.x0, r.y0)
    except Exception:  # noqa: BLE001 – (as before Phase 133A then)
        pass
    if not ln.get("look"):
        ln["look"] = {"l": [ln["font"], float(ln["size"]), 1.0, 1.0], "b": [float(ln["size"]), 1.0, 1.0],
                      "d": [float(ln["size"]), 1.0, 1.0]}
    return ln["look"]


def for_word(look: dict, t: str) -> tuple:
    """(font family or None for the app's own font of the script, size, stretch, how heavy, script) a word is typed in."""
    s = script(t)
    if s != "l" and file_of(s) and s in look:
        return None, look[s][0], look[s][1], look[s][2], s
    fam, size, sx, heavy = look["l"]
    return fam, size, sx, heavy, "l"
