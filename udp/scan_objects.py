"""Phase 133A – stamps, seals and emblems of a scanned page as objects (the owner: "stamps can be dragged elsewhere like
lines of text").

A scan is one flat picture: a stamp is only pixels in it. Until now the editor knew just photo-like areas (a dense
rectangle), and moving one carried a rectangle of paper along. Here:

* `find()` – the things on a page that are neither text nor its border: **framed** ones (a closed outline in one ink
  colour – a stamp, a round seal, an emblem with its ribbon) and **solid** ones (a filled drawing or photo – the lion inside
  the seal). A rule that only runs through a stamp has another colour and isn't part of it.
* `cut()` – the pixels of one thing with a soft see-through mask: of a stamp only its ink (the paper shows between the
  letters wherever it is put), of a solid thing its whole silhouette; of an area dragged with the mouse whatever ink
  lies in it, without rules that only pass through.
* `heal()` – the hole it leaves: bare paper (scan_fill.paint_paper), and lines the thing lay on are drawn on through
  the hole (`_join_lines`).

NumPy / OpenCV on the processor only; nothing here touches the PDF (page_objects does).
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from . import scan_fill

MARGIN = 6                       # how far round a part its neighbours are remembered (pixels of that copy)
SIDE = 1100                      # the long side of the copy things are looked for on
FRAMED, SOLID, AREA, PART = "framed", "solid", "area", "part"
COOL, RED, WARM, GREEN = 1, 2, 3, 4          # ink colours told apart (black and navy count as one: COOL)


class Thing:
    """One thing found: its box and its mask, in the pixels of the picture it was looked for in."""

    def __init__(self, kind: str, box, mask, colour: int = 0, body=None, other=None):
        self.kind, self.box, self.mask, self.colour = kind, box, mask, colour
        self.body = body                 # the part that is solid (nothing shows through it) – None: none / all of it
        self.other = other               # the parts of a framed thing in another ink than its outline
        self.name = ""                   # what a PART is: Border, Frame, Line, Ornament
        self.kept = None
        self.beside = None               # a PART: the ink of its neighbours in its box – never taken along
        # 31 Dec 2026 (scan_parts): a part whose mask is its own pixels, one by one, in the scan's own size
        self.exact = False
        self.what = ""                   # border, ring, ribbon, picture, stamp, box, line, divider, ornament
        self.solid = None                # where nothing shows through it (as large as `mask`)
        self.z = 0                       # how high it lies
        self.path: tuple = ()            # the groups it lies in, from the outside in
        self.fills: list = []            # what of it lies behind others (scan_parts.Fill)
        self.above: tuple = ()           # the parts that lie on it
        self.under: list = []            # [(a lower part, its Fill)] – what shows again when this one goes
        self.at = (0.0, 0.0)             # where the scan begins, in display coordinates times the scale
        self.uid = ""
        self.edge = None                 # how much of each pixel is its own, 0 … 255, scan_parts.RIM pixels larger than the box all round
        self.ends: list = []             # the lines round its ends, where their shape is known (a border at a seal)
        self.clear = None                # a seal's own light ring: (x, y, to this radius, from this one)
        self.core = None                 # … and the seal without it, as `solid`


def _colours(rgb):
    """Each pixel's ink colour family (only meaningful where there is ink)."""
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    h, s, v = hsv[:, :, 0].astype(np.int16) * 2, hsv[:, :, 1].astype(np.int16), hsv[:, :, 2].astype(np.int16)
    out = np.full(rgb.shape[:2], COOL, np.uint8)
    lively = (s * v > 60 * 90) & (s > 60)
    out[lively & ((h < 16) | (h >= 320))] = RED
    out[lively & (h >= 16) & (h < 75)] = WARM
    out[lively & (h >= 75) & (h < 170)] = GREEN
    return out


def _spread(cls, ink, strong):
    """The soft edge of a stroke takes the colour family of the stroke it belongs to."""
    out = np.where(strong, cls, 0).astype(np.uint8)
    for _ in range(3):
        grown = cv2.dilate(out, np.ones((3, 3), np.uint8))
        out = np.where((out == 0) & ink, grown, out)
    return np.where((out == 0) & ink, cls, out).astype(np.uint8)


def look(rgb, near=None, clear: bool = False):
    """(ink mask, colour families, the paper) of a picture. `clear`: only clear ink, without the faint halo round it."""
    paper = scan_fill.paper_of(rgb, near)
    ink, fam = _look(rgb, paper, clear)
    return ink, fam, paper


class Seen:
    """Phase 140: the page at the size it is searched in and its ink, worked out once for find() and parts() (the paper
    behind the ink was worked out three times: half of the time the search took)."""

    def __init__(self, rgb):
        k = scale_of(rgb)
        self.k = k
        self.small = cv2.resize(rgb, (max(8, round(rgb.shape[1] * k)), max(8, round(rgb.shape[0] * k))),
                                interpolation=cv2.INTER_AREA) if k < 1 else rgb
        self.paper = scan_fill.paper_of(self.small)
        self._looks: dict = {}

    def look(self, clear: bool):
        """As look(small, clear=…); the masks are copies (the callers change them)."""
        if clear not in self._looks:
            self._looks[clear] = _look(self.small, self.paper, clear)
        ink, fam = self._looks[clear]
        return ink.copy(), fam.copy(), self.paper


def _look(rgb, paper, clear: bool):
    ink = paper[1] > max(26.0, 6 * paper[2]) if clear else scan_fill.ink_mask(rgb, paper=paper)
    return ink, _spread(_colours(rgb), ink, ink & (paper[1] > 70))


def _filled(mask):
    """A mask with its holes filled: everything its outer outline encloses."""
    m = cv2.copyMakeBorder(mask.astype(np.uint8), 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    ff = m.copy()
    cv2.floodFill(ff, None, (0, 0), 2)
    return (ff[1:-1, 1:-1] != 2)


def find(rgb, text=(), seen: Seen | None = None) -> list[Thing]:
    """The stamps, seals, emblems and solid drawings of a page (`rgb`: the page, any size; `text`: boxes of its
    recognised straight lines in the same pixels). Masks are in the pixels of `rgb` scaled to `SIDE`: see `scale_of`."""
    seen = seen or Seen(rgb)
    k, small = seen.k, seen.small
    H, W = small.shape[:2]
    ink, fam, paper = seen.look(True)
    if ink.mean() > 0.6:
        return []                                           # a photo all over, not a page
    lines = np.zeros((H, W), np.uint8)
    for x0, y0, x1, y1 in text:
        lines[max(0, int(y0 * k)):int(math.ceil(y1 * k)), max(0, int(x0 * k)):int(math.ceil(x1 * k))] = 1
    out: list[Thing] = []
    page = W * H

    # solid things: what survives losing its thin strokes, with the outline that belongs to it
    r = max(3, round(0.0065 * W))
    big = 2 * r + 1
    free = (ink & (lines == 0)).astype(np.uint8)
    core = cv2.morphologyEx(free, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2))
    n, lab, st, _c = cv2.connectedComponentsWithStats(core, connectivity=8)
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        if a < 0.004 * page or w < 0.04 * W or h < 0.03 * H or w * h > 0.6 * page or max(w / h, h / w) > 6:
            continue
        pad = 3 * big
        x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(W, x + w + pad), min(H, y + h + pad)
        # its heart: a line or letters it touches are thinner than it is
        heart = cv2.morphologyEx((lab[y0:y1, x0:x1] == i).astype(np.uint8), cv2.MORPH_OPEN,
                                 cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * big + 1,) * 2))
        m, l2, s2, _ = cv2.connectedComponentsWithStats(heart, connectivity=8)
        if m < 2:
            continue
        heart = (l2 == 1 + int(np.argmax(s2[1:, 4]))).astype(np.uint8)
        if heart.sum() < 0.4 * a:
            continue                                        # (an ornament's branches, not a solid thing)
        out.append(_thing(SOLID, _outline(heart, ink[y0:y1, x0:x1], fam[y0:y1, x0:x1], r, big), x0, y0, H, W, 0))

    # framed things: a closed outline of one ink colour
    for colour in (RED, COOL, GREEN, WARM):
        m = ((fam == colour) & ink).astype(np.uint8)
        if m.sum() < 60:
            continue
        gap = max(1, round(0.0018 * W))
        joined = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((2 * gap + 1, 2 * gap + 1), np.uint8))
        n, lab, st, _c = cv2.connectedComponentsWithStats(joined, connectivity=8)
        for i in range(1, n):
            x, y, w, h, a = (int(v) for v in st[i])
            if w < 0.06 * W or h < 0.035 * H or w * h > 0.35 * page or w * h < 0.004 * page:
                continue
            comp = lab[y:y + h, x:x + w] == i
            inside = _filled(comp)
            # what only hangs on by a thin stroke (a laurel twig touching the ring) isn't part of it
            t0 = max(3, round(0.011 * W))
            main = cv2.morphologyEx(cv2.copyMakeBorder(inside.astype(np.uint8), t0, t0, t0, t0, cv2.BORDER_CONSTANT, value=0),
                                    cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * t0 + 1,) * 2))
            main = cv2.dilate(main, np.ones((5, 5), np.uint8))[t0:-t0, t0:-t0] > 0
            # (a pointed end – a ribbon's tip – is thin too, but short: it stays)
            nt, lt, tt, _ = cv2.connectedComponentsWithStats((inside & ~main).astype(np.uint8), connectivity=8)
            close = cv2.dilate(main.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=round(1.2 * t0)) > 0
            short = np.bincount(lt[~close], minlength=nt) <= 0.05 * tt[:, 4]
            short[0] = False
            main |= short[lt]
            if main.sum() > 0.5 * inside.sum():
                ys, xs = np.nonzero(inside & main)
                x2, y2 = int(xs.min()), int(ys.min())
                w, h = int(xs.max()) + 1 - x2, int(ys.max()) + 1 - y2
                comp = (comp & main)[y2:y2 + h, x2:x2 + w]
                inside = (inside & main)[y2:y2 + h, x2:x2 + w]
                x, y = x + x2, y + y2
            pts = cv2.findNonZero(inside.astype(np.uint8))
            (_ctr, (rw, rh), _ang) = cv2.minAreaRect(pts)
            if inside.sum() < 0.42 * max(1.0, rw * rh) or inside.sum() < 1.6 * comp.sum() and \
                    not any(_share(inside, x, y, t) > 0.3 for t in out):
                continue                                    # (not an outline round something)
            t = lines[y:y + h, x:x + w][inside].mean() if lines.any() else 0.0
            if t > 0.35 or _ruled_box(comp, inside, colour):
                continue                                    # a frame round straight text, a table: not a stamp
            every = ink[y:y + h, x:x + w]
            other = every & ~(fam[y:y + h, x:x + w] == colour)
            # things of another colour count when they lie wholly inside – a rule running through doesn't
            keep = comp & every
            more = np.zeros_like(keep)
            no, lo, so, _ = cv2.connectedComponentsWithStats((other & cv2.dilate(inside.astype(np.uint8),
                                                             np.ones((3, 3), np.uint8)).astype(bool)).astype(np.uint8),
                                                             connectivity=8)
            edge = cv2.dilate((~inside).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
            out_px = np.bincount(lo[edge], minlength=no)
            for j in range(1, no):
                if out_px[j] <= 0.12 * so[j][4] or not _reaches_out(ink & (fam != colour), lo == j, x, y):
                    more |= lo == j
            keep |= every & inside & (fam[y:y + h, x:x + w] == colour)
            if comp.sum() > 0.62 * inside.sum():            # (filled nearly all over: solid – found above)
                continue
            body = np.zeros_like(keep)
            for t in out:                                   # (a solid thing inside an emblem belongs to it, solid)
                if t.kind == SOLID and _inside_of(inside, x, y, t) > 0.8:
                    a0, b0 = max(0, t.box[0] - x), max(0, t.box[1] - y)
                    a1, b1 = min(w, t.box[2] - x), min(h, t.box[3] - y)
                    body[b0:b1, a0:a1] |= t.mask[b0 + y - t.box[1]:b1 + y - t.box[1], a0 + x - t.box[0]:a1 + x - t.box[0]]
            out.append(_thing(FRAMED, keep | more | body, x, y, H, W, colour, body, more & ~keep))
    return _tidy(out)


def parts(rgb, things, text=(), read: bool = True, seen: Seen | None = None) -> list[Thing]:
    """All other ink of a page as things of their own (the owner: "everything which is not text must be selectable and
    moveable"): the page's border, frames round text, ruled lines, ornaments. `things`: what find() gave, `text`: the boxes of the
    texts. A page that wasn't read yet (`read` False) gives only what can't be a line of text."""
    seen = seen or Seen(rgb)
    k, small = seen.k, seen.small
    H, W = small.shape[:2]
    ink, fam, _paper = seen.look(True)
    if ink.mean() > 0.5:
        return []
    kern = np.ones((3, 3), np.uint8)
    for t in things:
        x0, y0, x1, y1 = t.box
        a, b, c, d = max(0, x0 - 4), max(0, y0 - 4), min(W, x1 + 4), min(H, y1 + 4)
        m = np.zeros((d - b, c - a), np.uint8)
        m[y0 - b:y1 - b, x0 - a:x1 - a] = t.mask
        ink[b:d, a:c] &= cv2.dilate(m, kern, iterations=3) == 0
    words = np.zeros((H, W), bool)
    for x0, y0, x1, y1 in text:
        words[max(0, int(y0 * k) - 1):int(math.ceil(y1 * k)) + 1, max(0, int(x0 * k) - 1):int(math.ceil(x1 * k)) + 1] = True
    if text:                                                # (a letter reaching out of its line's box is text all the same)
        n, lab = cv2.connectedComponents(ink.astype(np.uint8), connectivity=8)
        size = np.maximum(1, np.bincount(lab.ravel(), minlength=n))
        gone = np.bincount(lab[words], minlength=n) > 0.4 * size
        gone[0] = False
        letters = gone[lab]
    else:
        letters = np.zeros((H, W), bool)
    out: list[Thing] = []
    whole = seen.look(False)[0]

    def add(mask, x, y, name):
        t = _thing(PART, mask, x, y, H, W, 0)
        t.name = name
        if name == "Line":
            x0, y0, x1, y1 = t.box
            t.colour = int(np.argmax(np.bincount(fam[y0:y1, x0:x1][t.mask], minlength=5)))
        out.append(t)

    # a frame round text: an outline in one ink with a text inside
    if text:
        for colour in (COOL, RED, WARM, GREEN):
            m = (ink & (fam == colour)).astype(np.uint8)
            n, lab, st, _c = cv2.connectedComponentsWithStats(cv2.morphologyEx(m, cv2.MORPH_CLOSE, kern), connectivity=8)
            for i in range(1, n):
                x, y, w, h, a = (int(v) for v in st[i])
                if w < 0.06 * W or h < 0.012 * H or w * h > 0.35 * W * H:
                    continue
                comp = lab[y:y + h, x:x + w] == i
                inside = _filled(comp)
                if a > 0.45 * inside.sum() or words[y:y + h, x:x + w][inside].mean() < 0.3:
                    continue
                r = max(3, round(0.008 * W))                # (not the outline of an ornament that touches it)
                body = cv2.morphologyEx(cv2.copyMakeBorder(inside.astype(np.uint8), r, r, r, r, cv2.BORDER_CONSTANT), cv2.MORPH_OPEN,
                                        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2))
                tight = body[r:-r, r:-r] > 0
                body = cv2.dilate(body, kern)[r:-r, r:-r] > 0
                beyond = cv2.dilate((ink[y:y + h, x:x + w] & ~body).astype(np.uint8), kern) > 0
                body &= tight | ~beyond                     # (the tip of an ornament that comes down on its edge isn't its own)
                comp &= ink[y:y + h, x:x + w] & ~words[y:y + h, x:x + w] & body
                n2, l2, s2, _c = cv2.connectedComponentsWithStats(comp.astype(np.uint8), connectivity=8)
                whole_ = np.maximum(s2[:, 2], s2[:, 3]) > 0.1 * max(w, h)      # (a tip that only touches it isn't the frame's)
                whole_[0] = False
                comp = whole_[l2]
                if comp.sum() < 40:
                    continue
                add(comp, x, y, "Frame")
                ink[y:y + h, x:x + w] &= cv2.dilate(comp.astype(np.uint8), kern) == 0
    ink &= ~words & ~letters
    # the border: what runs along the page
    n, lab, st, _c = cv2.connectedComponentsWithStats(cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_CLOSE, kern), connectivity=8)
    edge = [i for i in range(1, n) if st[i, 3] > 0.5 * H or (st[i, 2] > 0.5 * W and st[i, 3] > 0.04 * H and
                                                           (st[i, 1] < 0.12 * H or st[i, 1] + st[i, 3] > 0.93 * H)) or
            (st[i, 2] > 0.5 * W and (st[i, 1] + st[i, 3] < 0.1 * H or st[i, 1] > 0.9 * H))]
    if edge:
        m = np.isin(lab, edge) & ink
        # its bands: the columns and rows that are full of it – an ornament in a corner that touches it is one of its own
        cols, rows = m.sum(axis=0) > 0.45 * H, m.sum(axis=1) > 0.3 * W
        if cols.any():                                      # (a band that is broken off soon – a frame lies over it – starts
            tight = cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))      # full at the sides)
            at, far = np.nonzero(cols)[0], round(0.08 * W)
            lo_, hi_ = at[at < W / 2], at[at >= W / 2]
            more = np.zeros(H, bool)
            if len(lo_):
                more |= tight[:, lo_.max() + 1:lo_.max() + 1 + far].mean(axis=1) > 0.9
            if len(hi_):
                more |= tight[:, max(0, hi_.min() - far):hi_.min()].mean(axis=1) > 0.9
            for half in (slice(0, H // 2), slice(H // 2, H)):
                if not rows[half].any():
                    rows[half] = more[half]
        if cols.any() or rows.any():
            band = np.zeros((H, W), bool)
            xs, ys = np.nonzero(cols)[0], np.nonzero(rows)[0]
            left, right = xs[xs < W / 2], xs[xs >= W / 2]
            up_, low = ys[ys < H / 2], ys[ys >= H / 2]
            for part, side in ((left, 0), (right, 0), (up_, 1), (low, 1)):
                if len(part):
                    a, b = max(0, int(part.min()) - 2), int(part.max()) + 3
                    band[(slice(None), slice(a, b)) if side == 0 else (slice(a, b), slice(None))] = True
            rest = m & ~band
            lies = _over_line(m, cols, rows) | _over_line(m.T, rows, cols).T
            m &= band
            # (right beside an ornament the band is no wider than its own full columns and rows)
            m &= ~(cv2.dilate(rest.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0) | cols[None, :] | rows[:, None]
            by = cv2.dilate(rest.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
            for colour in (COOL, RED, WARM, GREEN):         # (the tips of an ornament that reach into it stay the ornament's)
                n2, l2, s2, _c = cv2.connectedComponentsWithStats((m & (fam == colour)).astype(np.uint8), connectivity=8)
                tip = np.zeros(n2, bool)
                tip[np.unique(l2[by])] = True
                tip &= (s2[:, 4] < 0.00015 * W * H) & (np.maximum(s2[:, 2], s2[:, 3]) < 0.03 * W)
                tip[0] = False
                m &= ~tip[l2]
            m &= ~lies
        if not (len(edge) == 1 and st[edge[0], 2] < 0.02 * W):                    # (one upright line is a line)
            add(m, 0, 0, "Border")
            ink &= cv2.dilate(m.astype(np.uint8), kern) == 0
    # ornaments and lines: pieces that lie close together are one
    g = max(2, round(0.005 * W))
    if not read:                                            # what is surely no text, and the small pieces close to it
        n, lab, st, _c = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
        w_, h_ = st[:, 2], st[:, 3]
        thin = (h_ <= max(5, 0.006 * W)) & (w_ > 0.06 * W)
        sure = (h_ > 0.045 * H) & (w_ > 0.03 * W) | (w_ > 0.25 * W) & (h_ < 0.03 * H) & ~thin
        thin[0] = sure[0] = False
        keep = sure[lab]
        for _ in range(4):
            by = cv2.dilate(keep.astype(np.uint8), np.ones((2 * g + 3, 2 * g + 3), np.uint8)) > 0
            keep = np.isin(lab, np.unique(lab[by & ink])) & ink & ~thin[lab]
        ink = keep | thin[lab]
    near = cv2.dilate(ink.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * g + 1,) * 2))
    n, lab, st, _c = cv2.connectedComponentsWithStats(near, connectivity=8)
    for i in range(1, n):
        x, y, w, h = (int(v) for v in st[i, :4])
        m = (lab[y:y + h, x:x + w] == i) & ink[y:y + h, x:x + w]
        ys, xs = np.nonzero(m)
        if len(ys) < 25:
            continue                                        # (dust)
        w, h = int(np.ptp(xs)) + 1, int(np.ptp(ys)) + 1
        if max(w, h) < 0.013 * W:
            continue
        line = min(w, h) <= max(5, 0.006 * W) and max(w, h) >= 5 * min(w, h)
        add(m, x, y, "Line" if line else "Ornament")
    # a line that runs on behind a stamp is one line
    held = np.zeros((H, W), bool)
    for t in things:
        held[max(0, t.box[1]):t.box[3], max(0, t.box[0]):t.box[2]] = True
    lines = sorted((t for t in out if t.name == "Line" and t.box[2] - t.box[0] > t.box[3] - t.box[1]), key=lambda t: t.box[0])
    for a in lines:
        for b in lines:
            if a is b or a not in out or b not in out or b.box[0] < a.box[2] or abs(a.box[1] - b.box[1]) > 3 or \
                    abs(a.box[3] - b.box[3]) > 3:
                continue
            gap = held[min(a.box[1], b.box[1]):max(a.box[3], b.box[3]), a.box[2]:b.box[0]]
            if gap.size and gap.mean() < 0.7:
                continue
            m = np.zeros((H, W), bool)
            for t in (a, b):
                m[t.box[1]:t.box[3], t.box[0]:t.box[2]] |= t.mask
            m[min(a.box[1], b.box[1]):max(a.box[3], b.box[3]), a.box[2]:b.box[0]] = True      # (its ink under the stamp, too)
            out.remove(b)
            one = _thing(PART, m, 0, 0, H, W, 0)
            a.box, a.mask = one.box, one.mask
    who = np.zeros((H, W), np.int32)
    for i, t in enumerate([*things, *out], 1):
        x0, y0, x1, y1 = t.box
        who[max(0, y0):y1, max(0, x0):x1][t.mask[max(0, -y0):, max(0, -x0):][:H - max(0, y0), :W - max(0, x0)]] = i
    for i, t in enumerate(out, len(things) + 1):
        x0, y0, x1, y1 = t.box                              # (with a margin: a line can run just outside the box)
        a, b, c, d_ = (slice(max(0, y0 - MARGIN), y1 + MARGIN), slice(max(0, x0 - MARGIN), x1 + MARGIN),
                       max(0, MARGIN - y0), max(0, MARGIN - x0))
        own = np.pad(t.mask, MARGIN).astype(np.uint8)
        near, dark = np.zeros(own.shape, np.int32), np.zeros(own.shape, bool)
        h, w = who[a, b].shape
        near[c:c + h, d_:d_ + w], dark[c:c + h, d_:d_ + w] = who[a, b], whole[a, b]
        t.beside = (near > 0) & (near != i) | dark & (near == 0) & (cv2.dilate(own, kern) == 0)
    return out


def _inner_line(cols, side: int):
    """A border's innermost upright line at one side (0: left, 1: right): (its first, its last column, whether it is thin)."""
    W = len(cols)
    at = np.nonzero(cols)[0]
    at = at[at < W / 2] if side == 0 else at[at >= W / 2][::-1]
    if not len(at):
        return None
    step = 1 if side == 0 else -1                           # (towards the middle of the page)
    first = last = int(at[-1])
    while 0 <= first - step < W and cols[first - step]:
        first -= step
    return first, last, abs(first - last) < 0.012 * W


def _over_line(ink, cols, rows):
    """Where an ornament stands in the track of a border's innermost upright line (`cols`, `rows`: those full of the border):
    the line ends there, and that ink is the ornament's."""
    H, W = ink.shape
    out = np.zeros((H, W), bool)
    own = np.zeros(H, bool)                                 # (where the border's own bands cross the line)
    for side in (0, 1):
        got = _inner_line(rows, side)
        if got:
            to = got[0] - 2 if side == 0 and got[2] else got[0] + 2 if got[2] else got[1]
            own[(slice(0, max(0, to + 1)) if side == 0 else slice(max(0, to), H))] = True
    for side in (0, 1):
        got = _inner_line(cols, side)
        if not got or not got[2] or not 4 < got[1] < W - 5:
            continue                                        # (a broad band, not a line)
        first, last, _t = got
        step = 1 if side == 0 else -1
        a, b = min(first, last) - 2, max(first, last) + 3
        over = ink[:, [last + step * i for i in (1, 2, 3)]].all(axis=1) & ~own
        if not over.any():
            continue
        strip = ink[:, a:b] & ~over[:, None] & ~own[:, None]
        n, lab, st, _c = cv2.connectedComponentsWithStats(strip.astype(np.uint8), connectivity=8)
        r = round(0.02 * H)
        near = cv2.dilate(over.astype(np.uint8)[:, None], np.ones((2 * r + 1, 1), np.uint8))[:, 0] > 0
        bit = np.zeros(n, bool)
        for i in range(1, n):
            y, h = int(st[i, 1]), int(st[i, 3])
            bit[i] = h < 0.05 * H and near[y:y + h].any()
        out[:, a:b] |= ink[:, a:b] & over[:, None] | bit[lab]
    return out


def touches(t: Thing, x: float, y: float, slack: float = 0) -> bool:
    """Whether a point (in the pixels the thing was found in) lies on a thing's ink, or within `slack` pixels of it."""
    x0, y0, _x1, _y1 = t.box
    s = int(math.ceil(slack))
    a, b = int(x) - x0, int(y) - y0
    h, w = t.mask.shape
    piece = t.mask[max(0, b - s):max(0, min(h, b + s + 1)), max(0, a - s):max(0, min(w, a + s + 1))]
    return bool(piece.any())


def scale_of(rgb) -> float:
    return min(1.0, SIDE / max(rgb.shape[:2]))


def _share(inside, x, y, t: Thing) -> float:
    """How much of a solid thing lies inside an outline."""
    bx0, by0, bx1, by1 = t.box
    h, w = inside.shape
    a0, b0, a1, b1 = max(bx0, x), max(by0, y), min(bx1, x + w), min(by1, y + h)
    if a1 <= a0 or b1 <= b0:
        return 0.0
    m = t.mask[b0 - by0:b1 - by0, a0 - bx0:a1 - bx0] & inside[b0 - y:b1 - y, a0 - x:a1 - x]
    return float(m.sum()) / max(1, inside.sum())


def _inside_of(inside, x, y, t: Thing) -> float:
    return _share(inside, x, y, t) * inside.sum() / max(1, t.mask.sum())


def _reaches_out(ink, part, x, y) -> bool:
    """Whether a piece of ink inside an outline goes on outside it (the page's whole ink given)."""
    h, w = part.shape
    H, W = ink.shape
    x0, y0, x1, y1 = max(0, x - 6), max(0, y - 6), min(W, x + w + 6), min(H, y + h + 6)
    big = np.zeros((y1 - y0, x1 - x0), np.uint8)
    big[y - y0:y - y0 + h, x - x0:x - x0 + w] = part
    ring = np.ones_like(big, bool)
    ring[max(0, y - y0 - 1):y - y0 + h + 1, max(0, x - x0 - 1):x - x0 + w + 1] = False
    around = ink[y0:y1, x0:x1]
    n, lab = cv2.connectedComponents((around | (big > 0)).astype(np.uint8), connectivity=8)
    mine = np.unique(lab[big > 0])
    return bool(np.isin(lab[ring & around], mine[mine > 0]).any())


def _ruled_box(comp, inside, colour: int) -> bool:
    """A frame of straight upright lines in the page's own dark ink: a box or a table, not a stamp (a stamp stands at an
    angle, is round, or has a colour of its own)."""
    h, w = comp.shape
    if colour != COOL or inside.mean() < 0.93:
        return False
    rows, cols = comp.mean(axis=1) > 0.8, comp.mean(axis=0) > 0.8
    return bool(rows[:max(2, h // 8)].any() and rows[-max(2, h // 8):].any() and
                cols[:max(2, w // 8)].any() and cols[-max(2, w // 8):].any())


def _outline(heart, ink, fam, r: int, big: int):
    """The whole silhouette of a solid thing from its heart: on through its own colour (tufts of hair), then the drawn
    outline round it, and everything enclosed – not a line of another drawing that only touches it."""
    kern = np.ones((3, 3), np.uint8)
    own = np.bincount(fam[heart > 0], minlength=5)
    mine = np.isin(fam, [c for c in range(1, 5) if own[c] >= 0.75 * own.max()]) & ink
    cur = heart.copy()
    for _ in range(3 * big):
        nxt = cv2.dilate(cur, kern) & (mine | (cur > 0)).astype(np.uint8)
        if (nxt == cur).all():
            break
        cur = nxt
    for _ in range(max(2, round(0.5 * r))):
        cur = cv2.dilate(cur, kern) & (ink | (cur > 0)).astype(np.uint8)
    # a thin tail that leaves the thing (a line it touches) goes again – before holes are filled, or the paper between the
    # thing and that line would count as a hole; its own points stay, with their drawn edge
    back = cv2.morphologyEx(cur, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * max(2, r // 2) + 1,) * 2))
    n, lab, st, _c = cv2.connectedComponentsWithStats(back, connectivity=8)
    if n > 1:
        back = (lab == 1 + int(np.argmax(st[1:, 4]))).astype(np.uint8)
    back = _filled(back).astype(np.uint8)
    for _ in range(3 * r):
        back = cv2.dilate(back, kern) & (cur & mine.astype(np.uint8) | back)
    back = cv2.dilate(back, kern) & (cur | back)
    n, lab, st, _c = cv2.connectedComponentsWithStats(back, connectivity=8)
    if n > 1:
        back = lab == 1 + int(np.argmax(st[1:, 4]))
    return back.astype(bool)


def _thing(kind, mask, x, y, H, W, colour, body=None, other=None) -> Thing:
    ys, xs = np.nonzero(mask)
    if not len(ys):
        return Thing(kind, (x, y, x + 1, y + 1), np.zeros((1, 1), bool), colour)
    a, b, c, d = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    part = [None if m is None or not m.any() else np.asarray(m[b:d, a:c], bool) for m in (body, other)]
    return Thing(kind, (x + a, y + b, x + c, y + d), np.asarray(mask[b:d, a:c], bool), colour, *part)


def _tidy(things: list[Thing]) -> list[Thing]:
    """The same thing found twice counts once; a thing inside another stays a thing of its own."""
    out: list[Thing] = []
    for t in sorted(things, key=lambda t: -(t.box[2] - t.box[0]) * (t.box[3] - t.box[1])):
        if t.mask.sum() < 40:
            continue
        for o in out:
            ix = min(t.box[2], o.box[2]) - max(t.box[0], o.box[0])
            iy = min(t.box[3], o.box[3]) - max(t.box[1], o.box[1])
            both = max(0, ix) * max(0, iy)
            if both > 0.8 * (o.box[2] - o.box[0]) * (o.box[3] - o.box[1]):
                break
            if t.kind == o.kind == FRAMED and t.colour == o.colour and _part_of(t, o):
                break                                       # (the inner ring of a seal, the ribbon of an emblem)
        else:
            out.append(t)
    return out


def _part_of(t: Thing, o: Thing) -> bool:
    """Whether the ink of one thing is all ink of another."""
    x0, y0 = t.box[0] - o.box[0], t.box[1] - o.box[1]
    h, w = t.mask.shape
    H, W = o.mask.shape
    a0, b0, a1, b1 = max(0, x0), max(0, y0), min(W, x0 + w), min(H, y0 + h)
    if a1 <= a0 or b1 <= b0:
        return False
    near = cv2.dilate(o.mask[b0:b1, a0:a1].astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    return float((t.mask[b0 - y0:b1 - y0, a0 - x0:a1 - x0] & near).sum()) > 0.85 * float(t.mask.sum())


# ------------------------------------------------------------------ taking one out
def area_mask(rgb, here):
    """The ink of an area dragged with the mouse (`here`: a mask) that is meant: everything in it, without straight thin
    rules that only run through it, and with the last pixels of a letter just outside the box."""
    ink, fam, paper = look(rgb, here)
    goes = scan_fill._whole_things(ink, here)
    for colour in np.unique(fam[goes]) if goes.any() else ():
        m = (ink & (fam == colour)).astype(np.uint8)
        n, lab, st, _c = cv2.connectedComponentsWithStats(m, connectivity=8)
        inside = np.bincount(lab[here], minlength=n)
        for i in range(1, n):
            x, y, w, h, a = (int(v) for v in st[i])
            if inside[i] and inside[i] < 0.97 * a and max(w, h) > 12 * min(w, h) and a > 0.4 * w * h:
                goes &= lab != i
    return goes, ink, paper


def bridge(own, alpha):
    """A lifted line that ran on behind a stamp: the piece that was hidden, drawn on from its ends."""
    flat = alpha.shape[1] >= alpha.shape[0]
    a, c = (alpha, own) if flat else (alpha.T, own.transpose(1, 0, 2))
    full = a.max(axis=0) > 110
    there = np.nonzero(full)[0]
    if len(there) < 4:
        return own, alpha
    a, c = a.copy(), c.copy()
    for x in np.nonzero(~full)[0]:
        if there[0] < x < there[-1]:
            k = there[np.argmin(np.abs(there - x))]
            a[:, x], c[:, x] = a[:, k], c[:, k]
    return (c, a) if flat else (c.transpose(1, 0, 2), a.T)


def solid_parts(mask):
    """The parts of a dragged area's ink that are filled all over (a drawing, not letters): nothing shows through them."""
    r = max(3, int(0.03 * max(mask.shape)))
    core = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2))
    if core.sum() < 0.12 * mask.size:
        return None
    return _filled(cv2.dilate(core, np.ones((2 * r + 1, 2 * r + 1), np.uint8)).astype(bool) & mask)


def cut(rgb, mask, body=None, paper=None):
    """The pixels of a thing: (its own colours, its see-through mask 0–255), the size of `rgb`. At a stroke's soft edge
    paper and ink are mixed; they are taken apart, so no paper is carried along. `body`: where it is solid."""
    paper = paper if paper is not None else scan_fill.paper_of(rgb)
    smooth, off, spread = paper
    kern = np.ones((3, 3), np.uint8)
    wide = cv2.dilate(mask.astype(np.uint8), kern) > 0
    floor = max(4.0, 1.6 * spread)
    d = np.clip(off - floor, 0, None)
    top = cv2.dilate(np.where(wide, d, 0).astype(np.float32), np.ones((5, 5), np.uint8))
    top = np.maximum(cv2.GaussianBlur(top, (0, 0), 1.2), 24.0)
    alpha = (np.clip(d / (0.86 * top), 0, 1) * wide).astype(np.float32)
    f = rgb.astype(np.float32)
    full = (alpha > 0.93).astype(np.float32)                  # (an edge pixel has the colour of the full ink beside it)
    w = cv2.GaussianBlur(full, (0, 0), 1.6)
    near = cv2.GaussianBlur(f * full[:, :, None], (0, 0), 1.6) / np.maximum(w, 1e-4)[:, :, None]
    own = np.where(((w > 0.02) & (full == 0))[:, :, None], near, f)
    alpha[(w <= 0.02) & (full == 0)] = 0                      # (a speck with no ink near it)
    if body is not None and body.any():
        inner = cv2.erode(body.astype(np.uint8), kern, iterations=2) > 0
        soft = np.clip(cv2.GaussianBlur(mask.astype(np.float32), (0, 0), 0.8) * 1.4, 0, 1)
        alpha = np.where(inner, 1.0, np.minimum(alpha, soft))
        own = np.where(inner[:, :, None], f, own)
    return np.clip(own, 0, 255).astype(np.uint8), (alpha * 255 + 0.5).astype(np.uint8)


def full_mask(rgb, thing: Thing, k: float, x0: int, y0: int):
    """A found thing in the pixels of a piece `rgb` of the full-size picture that starts at (x0, y0); the thing was found on a
    copy `k` times the size. Returns (mask, body, paper)."""
    H, W = rgb.shape[:2]
    ink, fam, paper = look(rgb)

    def up(m, at: float = 0.35, pad: int = 0):
        if m is None:
            return np.zeros((H, W), bool)
        big = np.zeros((m.shape[0] + 2, m.shape[1] + 2), np.float32)
        big[1:-1, 1:-1] = m
        a = np.float32([[1 / k, 0, (thing.box[0] - pad - 0.5) / k - x0 - 0.5],
                        [0, 1 / k, (thing.box[1] - pad - 0.5) / k - y0 - 0.5]])
        return cv2.warpAffine(big, a, (W, H), flags=cv2.INTER_LINEAR) > at
    g = max(1, int(round(1.3 / k)))
    kern = np.ones((2 * g + 1, 2 * g + 1), np.uint8)
    if thing.kind == SOLID:
        body = up(thing.mask, 0.5)
        near = cv2.dilate(body.astype(np.uint8), kern) > 0
        mask = body | (near & (paper[1] > max(16.0, 4 * paper[2])) & _touching(near & ink, body))
        return mask | _tips(rgb, mask, ink, body), body, paper
    if thing.kind == PART:
        mask = cv2.dilate(up(thing.mask).astype(np.uint8), kern).astype(bool) & ink
        if thing.colour:
            mask &= fam == thing.colour
        thing.kept = None
        if thing.beside is not None:                        # (what is nearer to a neighbour's ink is the neighbour's)
            other, own = up(thing.beside, 0.5, MARGIN), up(thing.mask, 0.5)
            if other.any() and own.any():
                far = cv2.distanceTransform((~own).astype(np.uint8), cv2.DIST_L2, 3)
                close = cv2.distanceTransform((~other).astype(np.uint8), cv2.DIST_L2, 3)
                mask &= far <= close
                thing.kept = (close < far) & (close < 2.5 / k) & (paper[1] > max(6.0, 2 * paper[2]))
        # (a leaf with a dark outline: its lighter filling is as solid as the outline. A thin line has no inside: none)
        return mask, _filled(cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)) > 0) & mask, paper
    body = up(thing.body, 0.5)
    mask = cv2.dilate(up(thing.mask).astype(np.uint8), kern).astype(bool) & ink & (fam == thing.colour)
    if thing.other is not None:
        mask |= cv2.dilate(up(thing.other).astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool) & ink
    mask = _no_loose_ends(mask | body)
    if filled_out(mask, body):
        mask = _its_own(rgb, mask, body)
        mask |= _tips(rgb, mask, ink, body)
    return mask, body, paper


def filled_out(mask, body) -> bool:
    """A thing that is solid nearly all over (a lion with a mane, found by its outline)."""
    return body is not None and body.sum() > 0.5 * _filled(mask).sum()


def _line_colour(rgb, mask):
    """The colour of a solid thing's outline (None: it has none)."""
    f = rgb.astype(np.float32)
    rim = mask & ~(cv2.erode(_filled(mask).astype(np.uint8), np.ones((3, 3), np.uint8), iterations=4) > 0)
    if not rim.any():
        return None
    light = f.sum(axis=2)
    rim &= light <= np.percentile(light[rim], 50)
    return np.median(f[rim], axis=0), np.median(f[::7, ::7].reshape(-1, 3), axis=0)              # (… and of the paper)


def _other_colour(px, line) -> bool:
    """These pixels are drawn in another ink than an outline of colour `line` (their core counts, not their soft edge)."""
    if line is None or not len(px):
        return False
    px = px.astype(np.float32)
    px = px[px.sum(axis=1) <= np.percentile(px.sum(axis=1), 40)]
    ink, paper = line
    d, c = np.median(px, axis=0) - paper, ink - paper                # (half ink, half paper is still that ink)
    return bool(np.abs(d - c * np.clip(np.dot(d, c) / max(1.0, float(np.dot(c, c))), 0, 1)).max() > 20)


def _its_own(rgb, mask, body):
    """Without what only touches a solid thing and has another colour than its outline (a bit of the ring it stands in)."""
    line = _line_colour(rgb, mask)
    beyond = mask & ~(cv2.dilate(body.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0)
    n, lab, st, _c = cv2.connectedComponentsWithStats(beyond.astype(np.uint8), connectivity=8)
    for i in range(1, n):
        if st[i, 4] >= 12:
            x, y, w, h = (int(v) for v in st[i, :4])
            own = lab[y:y + h, x:x + w] == i
            if _other_colour(rgb[y:y + h, x:x + w][own], line):
                mask = mask.copy()
                mask[y:y + h, x:x + w] &= ~own
    return mask


def _tips(rgb, mask, ink, body):
    """The points of a mane, the ends of its outline: small ink that hangs on a solid thing and on nothing else. Left behind,
    they stood as specks round an empty place (the owner's recording of 30 Dec)."""
    rest = (ink & ~mask).astype(np.uint8)
    n, lab, st, _c = cv2.connectedComponentsWithStats(rest, connectivity=8)
    if n < 2:
        return np.zeros(mask.shape, bool)
    size = math.sqrt(max(1.0, float(body.sum())))
    on = np.zeros(n, bool)
    on[np.unique(lab[(cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0) & (rest > 0)])] = True
    small = (np.maximum(st[:, 2], st[:, 3]) < 0.16 * size) & (st[:, 4] < 0.004 * size * size)
    edge = (st[:, 0] == 0) | (st[:, 1] == 0) | (st[:, 0] + st[:, 2] == mask.shape[1]) | (st[:, 1] + st[:, 3] == mask.shape[0])
    ok = on & small & ~edge
    ok[0] = False
    f = rgb.astype(np.float32)
    for i in np.flatnonzero(ok):                             # (a bit of the ring it touches has the ring's colour)
        x, y, w, h = (int(v) for v in st[i, :4])
        box = np.s_[max(0, y - 4):y + h + 4, max(0, x - 4):x + w + 4]
        own, by = lab[box] == i, mask[box] & ink[box]
        if by.any() and np.abs(np.median(f[box][own], axis=0) - np.median(f[box][by], axis=0)).max() > 60:
            ok[i] = False
    return ok[lab]


def neighbours(rgb, mask, ink):
    """The ink close to a solid thing that is somebody else's – the ring its points touch: it stays when the thing goes. Small
    bits in the colour of its own outline are its own crumbs."""
    line = _line_colour(rgb, mask)
    n, lab, st, _c = cv2.connectedComponentsWithStats((ink & ~mask).astype(np.uint8), connectivity=8)
    keep = np.maximum(st[:, 2], st[:, 3]) > 0.16 * math.sqrt(max(1.0, float(mask.sum())))
    for i in np.flatnonzero(~keep & (st[:, 4] >= 10)):
        x, y, w, h = (int(v) for v in st[i, :4])
        keep[i] = _other_colour(rgb[y:y + h, x:x + w][lab[y:y + h, x:x + w] == i], line)
    keep[0] = False
    return keep[lab]


def _no_loose_ends(mask):
    """Small pieces outside the outline that touch nothing of it: the end of a border beside a seal isn't the seal's."""
    n, lab, st, _c = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    if n < 3:
        return mask
    main = 1 + int(np.argmax(st[1:, 2] * st[1:, 3].astype(np.int64)))
    inside = _filled(lab == main)
    if inside.sum() < 0.4 * st[main, 2] * float(st[main, 3]):         # (a worn stamp, its outline open: nothing is guessed)
        return mask
    loose = (np.bincount(lab[inside], minlength=n) == 0) & (st[:, 4] < 0.02 * st[main, 4])
    loose[0] = False
    return mask & ~loose[lab]


def _touching(m, body):
    n, lab = cv2.connectedComponents(m.astype(np.uint8), connectivity=8)
    ok = np.zeros(n, bool)
    ok[np.unique(lab[body])] = True
    ok[0] = False
    return ok[lab]


def heal(rgb, mask, paper=None, join: bool = True, solid: bool = False, kept=None):
    """The picture without the thing: bare paper in its place, the lines it lay on drawn on through the gap. `kept`: ink of
    others close beside it that stays as it is."""
    paper = paper if paper is not None else scan_fill.paper_of(rgb)
    ink = scan_fill.ink_mask(rgb, paper=paper)
    r = max(2, int(round(max(rgb.shape[:2]) / 500)))
    gone = cv2.dilate(mask.astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8)) > 0
    # the thing's faint leftovers (worn ink, the halo of a stroke) that touch nothing else go with it
    n, lab = cv2.connectedComponents(((paper[1] > max(4.0, 1.8 * paper[2])) & ~gone).astype(np.uint8), connectivity=8)
    strong = np.zeros(n, bool)
    strong[np.unique(lab[ink & ~gone])] = True
    close = cv2.dilate(gone.astype(np.uint8), np.ones((4 * r + 3, 4 * r + 3), np.uint8)) > 0
    gone |= close & (lab > 0) & ~strong[lab]
    n, lab, st, _c = cv2.connectedComponentsWithStats((ink & ~gone).astype(np.uint8), connectivity=8)
    crumb = (st[:, 4] < 12 * r * r) & (np.bincount(lab[close], minlength=n) > 0.5 * st[:, 4])
    crumb[0] = False
    gone |= cv2.dilate(crumb[lab].astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    if kept is not None and solid:                          # (30 Dec: the ring its points touch, to the last bit)
        gone &= ~kept
    elif kept is not None:                                  # (what stays belongs to a neighbour: no loose crumb of this thing)
        dark = paper[1] > max(6.0, 2 * paper[2])
        n, lab, st, _c = cv2.connectedComponentsWithStats((dark & (~gone | kept)).astype(np.uint8), connectivity=8)
        loose = (st[:, 4] < 20 * r * r) & (np.bincount(lab[close], minlength=n) > 0.5 * st[:, 4])
        loose[0] = False
        gone &= ~(kept & ~loose[lab])
    out = scan_fill.paint_paper(rgb, gone, paper)
    if join:
        try:
            out = _join_lines(rgb, out, gone, (paper[1] > max(22.0, 5 * paper[2])) & ~gone, paper[1],
                              paper[0], _spread(_colours(rgb), ink, ink & (paper[1] > 70)), solid)
        except Exception:  # noqa: BLE001 – (the clean hole is still right)
            pass
    return out


class _End:
    """A line cut off by the hole: where, which way it was heading, how thick, its colour, how clearly it is a line."""

    def __init__(self, at, way, thick, colour, clear, bend: float = 0.0):
        self.at, self.way, self.thick, self.colour, self.clear, self.bend = at, way, thick, colour, clear, bend


def _stubs(rgb, gone, stay, off, fam) -> list[_End]:
    """The cut ends of lines all round the hole, each ink colour on its own (two lines side by side stay two)."""
    out = []
    for c in np.unique(fam[stay]) if stay.any() else ():
        out += _stubs_in(rgb, gone, stay & (fam == c), off)
    return sorted(out, key=lambda e: -e.clear)


def _stubs_in(rgb, gone, stay, off) -> list[_End]:
    H, W = gone.shape
    ring = (cv2.dilate(gone.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0) & ~gone & stay
    n, lab, st, ctr = cv2.connectedComponentsWithStats(ring.astype(np.uint8), connectivity=8)
    out = []
    for i in range(1, n):
        cx, cy = ctr[i]
        best = None
        for reach in (120, 60, 28, 13):
            got = _end_of(rgb, stay, off, lab == i, float(cx), float(cy), reach)
            if got is not None and (best is None or got.clear > 1.25 * best.clear):
                best = got
            if best is not None and best.clear >= 9:
                break                                           # (a long clear piece tells the direction best)
        if best is not None:
            out.append(best)
    return out


def _end_of(rgb, stay, off, at, cx: float, cy: float, reach: int) -> _End | None:
    H, W = stay.shape
    x0, y0, x1, y1 = max(0, int(cx) - reach), max(0, int(cy) - reach), min(W, int(cx) + reach + 1), \
        min(H, int(cy) + reach + 1)
    _m, l2 = cv2.connectedComponents(stay[y0:y1, x0:x1].astype(np.uint8), connectivity=8)
    ids = np.unique(l2[at[y0:y1, x0:x1]])
    ids = ids[ids > 0]
    if not len(ids):
        return None
    mine = l2 == ids[0]
    ys, xs = np.nonzero(mine)
    if len(ys) < 1.2 * reach:
        return None                                             # a speck, not a line
    px = np.stack([xs + x0, ys + y0], 1).astype(np.float32)
    far = np.hypot(px[:, 0] - cx, px[:, 1] - cy) > 5
    px = px[far] if far.sum() > 0.6 * len(px) else px           # (the last pixels before the hole lean into it)
    mean = px.mean(axis=0)
    _u, s, vt = np.linalg.svd(px - mean, full_matrices=False)
    sx, sy = s / math.sqrt(len(px))
    if sx < 2.2 * max(sy, 0.3):
        return None                                             # a blob, not a line
    for _ in range(3):                                          # (specks of the thing left beside the line don't count)
        side = np.abs((px - mean) @ vt[1])
        ok = side <= max(1.3, 2.2 * float(np.median(side)))
        if ok.all() or ok.sum() < 10:
            break
        px = px[ok]
        o = off[px[:, 1].astype(int), px[:, 0].astype(int)][:, None]
        mean = (px * o).sum(axis=0) / o.sum()
        _u, s, vt = np.linalg.svd((px - mean) * np.sqrt(o / o.mean()), full_matrices=False)
        sx, sy = s / math.sqrt(len(px))
    way = vt[0] * (1 if np.dot(vt[0], np.array([cx, cy]) - mean) > 0 else -1)
    along = (px - mean) @ way
    end = mean + way * float(along.max())
    # near the hole a bent line has turned a little: a parabola through its middle says where it was going, and how it bends
    bend = 0.0
    if sx < 25 * sy and len(px) > 24:
        n = np.array([-way[1], way[0]], np.float32)
        t, u = (px - end) @ way, (px - end) @ n
        A = np.stack([np.ones_like(t), t, t * t], 1)
        c0, c1, c2 = np.linalg.lstsq(A, u, rcond=None)[0]
        if abs(c1) < 0.6:
            end = end + n * float(c0)
            way = way + n * float(c1)
            way = way / float(np.hypot(*way))
            bend = float(c2)
    o = off[px[:, 1].astype(int), px[:, 0].astype(int)]         # (how thick: its ink, soft edges counted in part)
    thick = float(np.clip(o / max(1.0, np.percentile(o, 85)), 0, 1).sum() / max(1.0, np.ptp(along) + 1))
    core = rgb[px[:, 1].astype(int), px[:, 0].astype(int)].astype(np.float32)
    lum = core.mean(axis=1)
    colour = np.median(core[lum <= np.percentile(lum, 45)], axis=0)
    return _End(end, way, max(1.0, thick), colour, sx / max(sy, 0.3), bend)


def _section(diff, e: _End, half: int):
    """What a line looks like across (its difference from the paper, soft edges and all), averaged over its last stretch."""
    k = np.arange(4, 14 if e.clear > 25 else 9, 1.0, np.float32)   # (a bent line only a little way back)
    o = np.arange(-half, half + 0.01, 0.25, np.float32)
    n = np.array([-e.way[1], e.way[0]])
    X = e.at[0] - e.way[0] * k[:, None] + n[0] * o[None, :]
    Y = e.at[1] - e.way[1] * k[:, None] + n[1] * o[None, :]
    got = cv2.remap(diff, X.astype(np.float32), Y.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    m = np.median(got, axis=0)
    m *= np.clip((half - np.abs(o)) / 1.5, 0, 1)[:, None]       # (nothing of a neighbour at its sides)
    mid = np.abs(m).max(axis=1)
    lone = mid > 0.25 * mid.max()                               # only the line itself, not another one next to it
    c = len(o) // 2
    lo = hi = c if lone[c] else int(np.argmin(np.where(lone, np.abs(o), 99)))
    while lo > 0 and mid[lo - 1] <= mid[lo] * 1.3 + 2 and mid[lo - 1] > 0.02 * mid.max():
        lo -= 1
    while hi < len(o) - 1 and mid[hi + 1] <= mid[hi] * 1.3 + 2 and mid[hi + 1] > 0.02 * mid.max():
        hi += 1
    m[:lo] = 0
    m[hi + 1:] = 0
    m *= np.clip((np.abs(m).max(axis=1) / max(1e-3, float(mid.max())) - 0.10) / 0.12, 0, 1)[:, None]    # (no ghost beside it)
    return o, m


def _curve(p, d, q, e, dist: float):
    s = np.linspace(0, 1, max(8, int(2 * dist)))[:, None]
    return (2 * s**3 - 3 * s**2 + 1) * p + (s**3 - 2 * s**2 + s) * d * dist + (-2 * s**3 + 3 * s**2) * q + \
        (s**3 - s**2) * (-e) * dist


def _draw(res, gone, pts, one, two, light):
    """A line drawn along `pts` with the look of its two ends (`_section`), only where the hole is."""
    H, W = gone.shape
    o, m1 = one
    m2 = two[1]
    half = int(o[-1]) + 1
    band = np.zeros((H, W), np.uint8)
    cv2.polylines(band, [np.round(pts).astype(np.int32)], False, 1, 2 * half + 1)
    ys, xs = np.nonzero(band & cv2.dilate(gone.astype(np.uint8), np.ones((5, 5), np.uint8)))
    if not len(ys):
        return
    way = np.gradient(pts, axis=0)
    way /= np.maximum(np.hypot(way[:, 0], way[:, 1]), 1e-6)[:, None]
    P = np.stack([xs, ys], 1).astype(np.float32)
    near = np.empty(len(P), np.int64)
    for a in range(0, len(P), 4000):
        near[a:a + 4000] = ((P[a:a + 4000, None, 0] - pts[None, :, 0]) ** 2 +
                            (P[a:a + 4000, None, 1] - pts[None, :, 1]) ** 2).argmin(axis=1)
    v = P - pts[near]
    side = v[:, 1] * way[near, 0] - v[:, 0] * way[near, 1]
    ok = np.abs(np.hypot(v[:, 0], v[:, 1]) - np.abs(side)) < 1.0       # (beside the line, not beyond its end)
    t = (near / max(1, len(pts) - 1))[:, None]
    look = np.stack([np.interp(side, o, m1[:, c]) for c in range(3)], 1) * (1 - t) + \
        np.stack([np.interp(side, o, m2[:, c]) for c in range(3)], 1) * t
    look[~ok] = 0
    fresh = light[ys, xs] + look
    was = res[ys, xs]
    darker = np.abs(look).max(axis=1) > np.abs(was - light[ys, xs]).max(axis=1)      # (never over what is there)
    res[ys[darker], xs[darker]] = fresh[darker]


def _turn(a, b) -> float:
    return float(a[0] * b[1] - a[1] * b[0])


def _join_lines(rgb, out, gone, stay, off, light, fam, solid: bool = True):
    """Lines that ended at the hole on two sides, facing each other in the same colour and thickness, are drawn on
    through it (a signature line under a stamp, the edge of a ribbon under the lion)."""
    ends = _stubs(rgb, gone, stay, off, fam)
    pairs = []
    size = max(gone.shape)
    for i, a in enumerate(ends):
        for j in range(i + 1, len(ends)):
            b = ends[j]
            v = b.at - a.at
            dist = float(np.hypot(*v))
            if dist < 3:
                continue
            v = v / dist
            fa, fb = float(np.dot(a.way, v)), float(np.dot(b.way, -v))
            if min(fa, fb) < 0.8 or abs(a.colour - b.colour).max() > 45 or not 0.55 < a.thick / b.thick < 1.8:
                continue
            if min(fa, fb) < 0.985:                             # a curve: between two clear lines, bending evenly
                if not solid or dist > 0.6 * size or min(a.clear, b.clear) < 4 or abs(fa - fb) > 0.12 or \
                        _turn(a.way, v) * _turn(-b.way, v) > 0:
                    continue
            elif abs(_turn((a.way - b.way) / 2, v)) * dist > max(4.0, 2.0 * max(a.thick, b.thick), 0.04 * dist):
                continue                                        # (straight, but beside each other: two lines of a border)
            pairs.append((2 - fa - fb + 0.2 * dist / size + abs(a.colour - b.colour).max() / 400, i, j, dist))
    used = set()

    def done(k):                                                # (one line can have been met twice: both are done)
        used.update(m for m, o in enumerate(ends) if np.hypot(*(o.at - ends[k].at)) < 16 and
                    float(np.dot(o.way, ends[k].way)) > 0.85 and abs(o.colour - ends[k].colour).max() < 45)
    res = out.astype(np.float32)
    diff = (rgb.astype(np.float32) - light).astype(np.float32)
    for _cost, i, j, dist in sorted(pairs):
        if i in used or j in used:
            continue
        a, b = ends[i], ends[j]
        v = (b.at - a.at) / dist
        d, e = (v, -v) if float(np.dot(a.way, v)) > 0.985 and float(np.dot(b.way, -v)) > 0.985 else (a.way, b.way)
        half = int(max(a.thick, b.thick) + 3)
        way = _curve(a.at - 6 * d, d, b.at - 6 * e, e, dist + 12)
        at = np.clip(np.round(way[12:-12] if len(way) > 40 else way).astype(int), 0, (gone.shape[1] - 1, gone.shape[0] - 1))
        if gone[at[:, 1], at[:, 0]].mean() < 0.6:
            continue                                            # (two lines beside the hole, not one through it)
        done(i)
        done(j)
        _draw(res, gone, way, _section(diff, a, half), _section(diff, b, half), light)
    # a line whose other end is hidden for good (the ring behind the ribbon) goes on, bending as it did, until it meets one
    for i, a in enumerate(ends):
        if not solid or i in used or a.clear < 5:
            continue
        there = np.abs(res - light).max(axis=2) > 40
        n = np.array([-a.way[1], a.way[0]])
        k = np.arange(-4.0, 0.35 * size, 0.5)
        way = a.at + a.way * k[:, None] + n * (a.bend * k * k)[:, None]
        at = np.round(way).astype(int)
        inside = (at[:, 0] >= 0) & (at[:, 1] >= 0) & (at[:, 0] < gone.shape[1]) & (at[:, 1] < gone.shape[0])
        at = at[:len(at) if inside.all() else int(np.argmin(inside))]
        hole, busy = gone[at[:, 1], at[:, 0]], there[at[:, 1], at[:, 0]]
        into = np.flatnonzero(hole[:80] & ~busy[:80])           # (where the line itself really ends)
        if not len(into):
            continue
        met = into[0] + 8 + np.flatnonzero(busy[into[0] + 8:])
        if not len(met) or hole[into[0]:met[0]].mean() < 0.7:
            continue
        look = _section(diff, a, int(a.thick + 3))
        _draw(res, gone, way[:met[0] + 1], look, look, light)
        done(i)
    return np.clip(res + 0.5, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------ what a thing hides (30 Dec 2026)
class Hidden:
    """What stops at a thing and goes on behind it: `rows` – pieces of a border or rule to draw on ((y0, y1, gap left, gap right,
    turned)), `reach` – how far round its outline the thing keeps the page clear (the paper ring between a seal and a border)."""

    def __init__(self, bands, reach: float):
        self.bands, self.reach = bands, reach


def hidden_behind(rgb, mask, paper, limit: float = 0.045) -> Hidden | None:
    """The owner, 30 Dec: a seal that stands ON a border left a wedge without a border when it was moved, and the border
    showed through it when it was put back. A border or rule that comes to the thing on both sides at the same height,
    with nothing of it to be seen in between, goes on behind it – and then the thing is no print on the paper but lies on it:
    nothing shows through it. (A rule that runs through a rubber stamp is seen in it: not hidden.) None: hides nothing."""
    sil = _filled(cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)) > 0)
    if not sil.any():
        return None
    ink = paper[1] > max(14.0, 4 * paper[2])
    near = cv2.dilate(mask.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    far = cv2.distanceTransform((~sil).astype(np.uint8), cv2.DIST_L2, 5)
    most = max(12.0, limit * max(np.ptp(np.nonzero(sil)[0]), np.ptp(np.nonzero(sil)[1])))
    bands, reach = [], []
    for turned in (False, True):
        f = (lambda a: a.T) if turned else (lambda a: a)
        for y0, y1, gl, gr, d in _bands(f(sil), f(ink & ~near), f(ink), f(far), most):
            bands.append((y0, y1, gl, gr, turned))
            reach += d
    return Hidden(bands, float(np.percentile(reach, 70))) if bands else None


def whole(rgb, own, alpha, mask, paper, hidden: Hidden):
    """A thing that hides what is behind it: solid inside its outline and in the ring of clear paper round it. Ink of others
    that reaches into that ring stays where it is."""
    sil = _filled(cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)) > 0)
    far = cv2.distanceTransform((~sil).astype(np.uint8), cv2.DIST_L2, 5)
    near = cv2.dilate(mask.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    faint = (paper[1] > max(6.0, 2 * paper[2])) & ~near & ~sil
    n, lab, st, _c = cv2.connectedComponentsWithStats((faint & (paper[1] > max(22.0, 5 * paper[2]))).astype(np.uint8), connectivity=8)
    big = st[:, 4] > 40
    big[0] = False
    solid = np.where(big[lab], 0, np.clip(hidden.reach + 1.0 - far, 0, 1))
    pix = np.where(solid[:, :, None] > 0.5, rgb.astype(np.float32), own.astype(np.float32))
    pix = np.where((faint & (solid > 0))[:, :, None], paper[0].astype(np.float32), pix)      # (the soft end of the border: paper)
    a = np.maximum(alpha.astype(np.float32) / 255, solid)
    return np.clip(pix + 0.5, 0, 255).astype(np.uint8), (a * 255 + 0.5).astype(np.uint8)


def _bands(sil, other, ink, far, most: float) -> list:
    H, W = sil.shape
    ys, xs = np.nonzero(sil)
    a, b = max(0, int(ys.min() - most)), min(H, int(ys.max() + most) + 1)
    run = max(40, int(0.12 * (xs.max() - xs.min())))
    ends = {}
    for y in range(a, b):
        here = np.flatnonzero(far[y] <= most)
        if not len(here):
            continue
        # from the middle of the thing outwards: the first ink of others on either side
        dist = far[y]
        mid = int(here[np.argmin(dist[here])]) if not sil[y].any() else int(np.flatnonzero(sil[y]).mean())
        left, right = np.flatnonzero(other[y, :mid]), np.flatnonzero(other[y, mid:])
        if not len(left) or not len(right):
            continue
        gl, gr = int(left[-1]) + 1, int(right[0]) + mid               # the gap: gl … gr - 1
        if gr - gl < 6 or dist[gl - 1] > most or dist[gr] > most or gl < run or gr + run > W:
            continue
        if ink[y, gl:gr].mean() > 0.6:                               # (its own line fills the row: nothing is hidden there)
            continue
        wide_l, wide_r = other[y, max(0, gl - 3 * run):gl], other[y, gr:gr + 3 * run]
        if min(other[y, gl - run:gl].mean(), other[y, gr:gr + run].mean()) < 0.6 or min(wide_l.mean(), wide_r.mean()) < 0.55:
            continue
        ends[y] = (gl, gr)
    out, rows = [], sorted(ends)
    while rows:
        n = 1
        while n < len(rows) and rows[n] - rows[n - 1] <= 3:
            n += 1
        part, rows = rows[:n], rows[n:]
        y0, y1 = part[0], part[-1] + 1
        if y1 - y0 < 2 or y1 - y0 > 0.3 * H:
            continue
        gl, gr = np.array([ends[y][0] for y in part]), np.array([ends[y][1] for y in part])
        out.append((y0, y1, np.interp(np.arange(y0, y1), part, gl), np.interp(np.arange(y0, y1), part, gr),
                    [float(far[y, x]) for y, x in [(y, ends[y][0] - 1) for y in part] + [(y, ends[y][1]) for y in part]]))
    return out


def _period(strip) -> int:
    """After how many columns a pattern comes again (0: it doesn't; 1: it is the same all along)."""
    s = strip.astype(np.float32)
    n = s.shape[1]
    if float(np.abs(s - s.mean(axis=1, keepdims=True)).mean()) < 5.0:
        return 1
    top = n // 2
    if top < 6:
        return 0
    base = float(np.abs(s - s.mean(axis=1, keepdims=True)).mean())
    err = np.array([np.inf] * 4 + [float(np.abs(s[:, p:] - s[:, :-p]).mean()) for p in range(4, top)])
    best = float(err[4:].min())
    if best > 0.75 * base:
        return 0
    for p in range(5, top - 1):                                      # (the shortest one that is about as good as the best)
        if err[p] <= err[p - 1] and err[p] <= err[p + 1] and err[p] < best + 0.12 * base:
            return p
    return int(np.argmin(err))


def draw_on(out, rgb, hidden: Hidden):
    """The borders and rules that went on behind a thing, drawn through the hole from both sides with their own
    pattern: a woven border keeps its stitches, a rule its thickness, a page scanned a little askew its slant."""
    for y0, y1, gl, gr, turned in hidden.bands:
        o, src = (out.transpose(1, 0, 2), rgb.transpose(1, 0, 2)) if turned else (out, rgb)
        o = _draw_band(np.ascontiguousarray(o), np.ascontiguousarray(src), y0, y1, gl, gr)
        out = np.ascontiguousarray(o.transpose(1, 0, 2)) if turned else o
    return out


def _draw_band(out, src, y0: int, y1: int, gl, gr):
    H, W = src.shape[:2]
    soft = 3                                                         # (the last pixels before the gap are half paper)
    top, bottom = max(0, y0 - soft), min(H, y1 + soft)
    # the gap, row by row – with all that was painted out beside it
    from0, to0 = np.empty(bottom - top, int), np.empty(bottom - top, int)
    new_px = np.abs(out[top:bottom].astype(np.int16) - src[top:bottom].astype(np.int16)).max(axis=2) > 2
    for y in range(bottom - top):
        i = min(max(y + top - y0, 0), y1 - y0 - 1)
        g0, g1 = int(gl[i]), int(gr[i])
        k = np.flatnonzero(new_px[y, max(0, g0 - 14):g1 + 14]) + max(0, g0 - 14)
        from0[y], to0[y] = (min(g0, int(k[0])), max(g1, int(k[-1]) + 1)) if len(k) else (g0, g1)
    a, b = int(from0.min()) - soft, int(to0.max()) + soft            # clean border left of a and right of b
    if a < 12 or b > W - 12:
        return out
    long = max(24, min(int(1.2 * (b - a)), 400))

    def side(x0, x1, at_end):
        """The nearest stretch of the border that is one and the same (a red piece ends, a blue one begins)."""
        s = src[top:bottom, max(0, x0):min(W, x1)].astype(np.float32)
        col = cv2.blur(s.mean(axis=0)[None], (9, 1))[0]
        ref = np.median(col[-24:] if at_end else col[:24], axis=0)
        off = np.abs(col - ref).max(axis=1) > 45
        k = np.flatnonzero(off)
        if len(k):
            s = s[:, k[-1] + 5:] if at_end else s[:, :max(0, k[0] - 5)]
        return s
    L, R = side(a - long, a, True), side(b, b + long, False)
    if min(L.shape[1], R.shape[1]) < 8:
        return out
    # a page scanned askew: how much lower the right side stands than the left one
    pl, pr = L[:, -min(60, L.shape[1]):].mean(axis=(1, 2)), R[:, :min(60, R.shape[1])].mean(axis=(1, 2))
    shifts = range(-min(8, len(pl) // 3), min(8, len(pl) // 3) + 1)
    lower = min(shifts, key=lambda s: (float(np.abs(pl[max(0, -s):len(pl) - max(0, s)] - pr[max(0, s):len(pr) - max(0, -s)]).mean()),
                                       abs(s)))
    slope = lower / max(1.0, b - a + 60)
    x = np.arange(a, b, dtype=np.float32)

    def fill(s, at_end):
        n = s.shape[1]
        p = _period(s)
        i = x - a if at_end else b - 1 - x                           # how far into the gap
        if p >= 4:
            k = np.mod(i, p)
            col = (n - p + k) if at_end else (p - 1 - k)
            back = i + (p - k)
        else:                                                        # (no pattern: mirrored, so nothing jumps)
            k = np.mod(i, 2 * n)
            k = np.where(k < n, k, 2 * n - 1 - k)
            col = (n - 1 - k) if at_end else k
            back = i + k + 1
        rise = slope * back * (1 if at_end else -1)
        yy = np.arange(s.shape[0], dtype=np.float32)[:, None] - rise[None, :]
        return cv2.remap(s, np.repeat(col[None].astype(np.float32), s.shape[0], 0), yy.astype(np.float32), cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_REPLICATE)
    fl, fr = fill(L, True), fill(R, False)
    # the seam: in the middle, where the two sides differ least
    w = b - a
    m0, m1 = int(0.3 * w), max(int(0.3 * w) + 1, int(0.7 * w))
    diff = cv2.blur(np.abs(fl - fr).mean(axis=(0, 2))[None], (5, 1))[0]
    seam = m0 + int(np.argmin(diff[m0:m1] + 0.02 * np.abs(np.arange(m0, m1) - w / 2)))
    t = np.clip((np.arange(w) - seam) / 3.0 + 0.5, 0, 1)[None, :, None]
    new = fl * (1 - t) + fr * t
    here = np.zeros((bottom - top, w), np.float32)
    for y in range(top, bottom):
        here[y - top, max(0, from0[y - top] - soft - a):to0[y - top] + soft - a] = 1
    here = cv2.GaussianBlur(here, (0, 0), 0.7)[:, :, None]
    old = out[top:bottom, a:b].astype(np.float32)
    out = out.copy()
    out[top:bottom, a:b] = np.clip(old * (1 - here) + new * here + 0.5, 0, 255).astype(np.uint8)
    return out
