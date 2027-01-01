"""31 Dec 2026 – the parts of a scanned page with exact edges, and which of them belong together.

The owner: "the border breaks at random places … the lion takes pieces of the circle … the app does not know which parts belong
together". `scan_objects` looked at a small copy (1100 pixels) in four ink colours; here the page is looked at in its own pixels
and each pixel belongs to one part only:

1. `Look`    – the paper, the ink, and the ink's own colours (as many as the page has).
2. `_border` – the bands and lines that run round the page, also on a page scanned askew, each with its place on all four sides:
               a band keeps its colours (red, blue, stars) and is one thing; where a seal lies on it, it goes on behind it.
3. `_framed` – what an outline of one ink encloses: stamps, seals, boxes, emblems. `_split` takes an emblem apart: the ring by
               its circles, the drawing inside it, the ribbon across it – by the paper each of them encloses, so a line two of
               them share goes to the upper one, to the pixel.
4. `_loose`  – everything else, pieces in the same style that lie close together as one.
5. `_tree`   – the groups and the names.

NumPy / OpenCV on the processor only; nothing here touches the PDF (page_objects does).
"""
from __future__ import annotations

import contextlib
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import cv2
import numpy as np

from . import edges, scan_fill
from .scan_objects import FRAMED, PART, SOLID, Thing, _filled

K3 = np.ones((3, 3), np.uint8)
MOST = 3000                      # the long side of the picture the parts are looked for in (a bigger scan is made smaller)


def _disk(r: int):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def _u8(m):
    return m.astype(np.uint8)


def _grow(m, r: int = 1):
    return cv2.dilate(_u8(m), K3 if r == 1 else _disk(r)) > 0


def _comps(m, conn: int = 8):
    n, lab, st, _c = cv2.connectedComponentsWithStats(_u8(m), connectivity=conn)
    return n, lab, st


# ------------------------------------------------------------------ 1. the ink and its colours
def _screen(rgb) -> float:
    """How far apart the dots of a printed picture lie, in pixels (0: none seen). Print is made of dots (halftone); a scanner sees them,
    the eye doesn't: looked at one by one they break a soft shade into crumbs."""
    H, W = rgb.shape[:2]
    n = 128
    if min(H, W) < 2 * n:
        return 0.0
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    fine = g - cv2.GaussianBlur(g, (0, 0), 6)
    win = np.outer(np.hanning(n), np.hanning(n)).astype(np.float32)
    fy, fx = np.meshgrid(np.fft.fftfreq(n), np.fft.rfftfreq(n), indexing="ij")
    f, way = np.hypot(fy, fx), np.arctan2(fy, fx)
    room = (f > 1 / 11.5) & (f < 0.62)
    got, even = [], 0
    for y in range(0, H - n + 1, n):
        for x in range(0, W - n + 1, n):
            t = fine[y:y + n, x:x + n]
            if t.std() < 4:
                continue
            bits = t.reshape(4, 32, 4, 32).std(axis=(1, 3))
            if bits.min() < 0.5 * bits.max():                # (letters, lines, an edge: not the same all over)
                continue
            even += 1
            # dots: one sharp tone, and another as strong and as fine across it – a ruled line has only the one
            a = np.where(room, np.abs(np.fft.rfft2(t * win)) ** 2, 0).astype(np.float32)
            i = np.unravel_index(int(a.argmax()), a.shape)
            c = cv2.boxFilter(a, -1, (3, 3), normalize=False)
            turn = np.abs((way - way[i] + math.pi / 2) % math.pi - math.pi / 2)
            other = np.where((np.abs(f - f[i]) < 0.035) & (turn > math.radians(60)), c, 0).max()
            if c[i] > 0.1 * a.sum() and other > 0.7 * c[i]:
                got.append(1 / float(f[i]))
    if len(got) < 3:
        return 0.0
    mid = float(np.median(got))
    same = sum(abs(v - mid) < 0.12 * mid for v in got)
    return mid if same >= max(3, 0.25 * even) else 0.0


class Look:
    """What is on the page: `ink` (with the soft edges of the strokes), `clear` ink only, `cls`: which of the page's own ink
    colours each pixel has (1 …), `lab`: those colours."""

    def __init__(self, rgb):
        self.rgb = rgb
        self.H, self.W = rgb.shape[:2]
        self.unit = max(self.W, self.H) / 2304.0             # (sizes below are given for a page of 2304 pixels)
        self.paper = scan_fill.paper_of(rgb)
        off, spread = self.paper[1], self.paper[2]
        self.ink = scan_fill.ink_mask(rgb, paper=self.paper)
        self.clear = off > max(26.0, 6 * spread)
        self.cls, self.lab = self._colours(off)
        self.soft = rgb
        self._strong = None

    @property
    def strong(self):
        """How much of each pixel is ink, 0 … 1 (edges.strength): half is where the colour turns."""
        if self._strong is None:
            self._strong = edges.strength(self.rgb, self.paper[0], self.clear)
        return self._strong

    def _colours(self, off):
        """The page's ink colours: found among the full pixels of the strokes, given to their soft edges too."""
        full = self.clear & (off >= 0.8 * cv2.dilate(off, np.ones((5, 5), np.uint8)))
        lab = cv2.cvtColor(self.rgb, cv2.COLOR_RGB2LAB)
        px = lab[full].astype(np.float32)
        if len(px) < 30:
            return _u8(self.ink), np.zeros((1, 3), np.float32)
        some = px[np.linspace(0, len(px) - 1, min(len(px), 24000)).astype(int)]
        cv2.setRNGSeed(7)                                    # (the same page gives the same parts, always)
        k = min(10, len(some))
        _e, _l, mid = cv2.kmeans(some, k, None, (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5), 2, cv2.KMEANS_PP_CENTERS)
        size = np.bincount(_l.ravel(), minlength=k).astype(float)
        mid, size = list(mid), list(size)
        while len(mid) > 1:                                  # (two shades of one ink are one)
            d = [(float(np.linalg.norm((a - b) * (0.6, 1, 1))), i, j) for i, a in enumerate(mid) for j, b in enumerate(mid) if i < j]
            best, i, j = min(d)
            if best > 17:
                break
            mid[i] = (mid[i] * size[i] + mid[j] * size[j]) / max(1.0, size[i] + size[j])
            size[i] += size[j]
            del mid[j], size[j]
        mid = np.array(mid, np.float32)
        near = np.empty(len(px), np.uint8)
        for a in range(0, len(px), 200000):
            near[a:a + 200000] = 1 + ((px[a:a + 200000, None] - mid[None]) ** 2 * np.float32([0.36, 1, 1])).sum(axis=2).argmin(axis=1)
        seed = np.zeros(full.shape, np.uint8)
        seed[full] = near
        seed = _spread_labels(seed)
        return np.where(self.ink, seed, 0).astype(np.uint8), mid


def _spread_labels(seed):
    """Every pixel takes the number of the nearest one that has one."""
    if not seed.any():
        return seed
    _d, idx = cv2.distanceTransformWithLabels(_u8(seed == 0), cv2.DIST_L2, 3, labelType=cv2.DIST_LABEL_PIXEL)
    table = np.zeros(int(idx.max()) + 1, seed.dtype)
    table[idx[seed > 0]] = seed[seed > 0]
    return table[idx]


# ------------------------------------------------------------------ 2. the border of the page
class Track:
    """One band or line of a page border: for each side (0 left, 1 top, 2 right, 3 bottom) where it runs (from, to, in the
    page's own upright directions) or None, and along that side the stretches where it can be seen."""

    def __init__(self, sides, thin: bool):
        self.sides, self.thin = sides, thin
        self.seen: list = [None] * 4


class Border:
    def __init__(self, angle: float, centre, rect, tracks):
        self.angle, self.centre, self.rect, self.tracks = angle, centre, rect, tracks
        self.mask = None                                     # its ink
        self.solid = None                                    # where it is solid (a band with its stars)
        self.edge = None                                     # how much of each pixel is the border's (0 … 1)
        self.shimmer = None                                  # the pale rim a scan has beside it: nobody's ink
        self.ends: list = []                                 # where its lines end at what lies on it (End)
        self.rings: list = []                                # the circles they end on: (x, y, radius)

    def upright(self, xs, ys):
        """Pixels of the page in the border's own directions."""
        c, s = math.cos(self.angle), math.sin(self.angle)
        x, y = xs - self.centre[0], ys - self.centre[1]
        return x * c + y * s + self.centre[0], -x * s + y * c + self.centre[1]

    def page(self, us, vs):
        """… and back."""
        c, s = math.cos(self.angle), math.sin(self.angle)
        x, y = us - self.centre[0], vs - self.centre[1]
        return x * c - y * s + self.centre[0], x * s + y * c + self.centre[1]


def _askew(mask) -> float:
    """By how much the page's long lines are turned (radians)."""
    ys, xs = np.nonzero(mask)
    if len(ys) < 500:
        return 0.0
    if len(ys) > 160000:
        pick = np.random.RandomState(5).permutation(len(ys))[:160000]
        ys, xs = ys[pick], xs[pick]
    H, W = mask.shape
    rim = np.minimum.reduce([xs, W - 1 - xs, ys, H - 1 - ys]) < 0.075 * W
    x, y = xs - W / 2, ys - H / 2

    def sharp(a, x=x, y=y, fine=1.0):
        c, s = math.cos(a), math.sin(a)
        out = 0.0
        for t in (x * c + y * s, -x * s + y * c):
            h = np.bincount(((t - t.min()) * fine).astype(int)).astype(float)
            out += float((np.sort(h)[-24:] ** 2).sum())
        return out
    best, step = 0.0, math.radians(0.25)
    for _ in range(4):
        r = 24 if step > math.radians(0.2) else 6
        best = max((best + i * step for i in range(-r, r + 1)), key=lambda a: (sharp(a), -abs(a)))
        step /= 5
    if rim.sum() > 4000:                                     # (a border: its own lines say it to a hundredth of a degree)
        x2, y2 = x[rim], y[rim]
        near = [best + i * math.radians(0.01) for i in range(-12, 13)]
        v = np.array([sharp(a, x2, y2, 2.0) for a in near])
        top = v > 0.5 * (v.max() + np.median(v))
        if v.max() > 1.05 * np.median(v):
            best = float((np.array(near)[top] * v[top]).sum() / v[top].sum())
            return best if abs(best) > math.radians(0.02) else 0.0
    return best if sharp(best) > 1.02 * sharp(0.0) else 0.0


def _runs(ok):
    """[(from, to)] of the stretches where `ok` holds."""
    e = np.flatnonzero(np.diff(np.concatenate(([0], _u8(ok), [0])).astype(np.int8)))
    return list(zip(e[::2].tolist(), e[1::2].tolist()))


def _lean(U, V, outer, H: int, W: int) -> float:
    """How far the four outer lines of a border still lean (pixels sideways for each pixel along)."""
    out = []
    for s, (d, t, edge, L) in enumerate(((U, V, outer[0], H), (V, U, outer[1], W), (W - 1 - U, V, outer[2], H), (H - 1 - V, U, outer[3], W))):
        ok = (np.abs(d - edge) < 0.006 * W + 3) & (t >= 0) & (t < L)
        first = np.full(L, np.inf)
        np.minimum.at(first, t[ok].astype(int), d[ok])
        at = np.flatnonzero(np.isfinite(first))
        at = at[(at > 0.06 * L) & (at < 0.94 * L)]
        if len(at) < 0.3 * L:
            continue
        near = np.abs(first[at] - np.median(first[at])) < 0.004 * W + 2
        bits = [b for b in np.array_split(at[near], 24) if len(b) > 4]
        if len(bits) < 8:
            continue
        x, y = np.array([b.mean() for b in bits]), np.array([np.median(first[b]) for b in bits])
        i, j = np.triu_indices(len(x), 1)
        k = float(np.median((y[j] - y[i]) / (x[j] - x[i])))
        out.append((k if s in (0, 2) else -k) * (1 if s in (0, 1) else -1))
    return float(np.median(out)) if len(out) >= 2 else 0.0


def _border(lk: Look, angle: float | None = None) -> Border | None:
    H, W, u = lk.H, lk.W, lk.unit
    g = max(1, round(1.5 * u))
    m = cv2.morphologyEx(_u8(lk.clear), cv2.MORPH_CLOSE, np.ones((2 * g + 1, 2 * g + 1), np.uint8)) > 0
    first = angle is None
    angle = _askew(lk.clear) if first else angle
    b = Border(angle, (W / 2, H / 2), None, [])
    ys, xs = np.nonzero(m)
    if len(ys) < 400:
        return None
    U, V = b.upright(xs, ys)
    # each side seen the same way: `d` how deep from the edge of the page, `t` along it
    deep = [U, V, W - 1 - U, H - 1 - V]
    along = [V, U, V, U]
    size = [H, W, H, W]
    reach = [int(0.24 * W), int(0.2 * H), int(0.24 * W), int(0.2 * H)]
    found = []
    for s in range(4):
        ok = (deep[s] >= 0) & (deep[s] < reach[s])
        cov = np.bincount(deep[s][ok].astype(int), minlength=reach[s]) / size[s]
        found.append([(p, q) for p, q in _runs(cov > (0.42 if s in (0, 2) else 0.36)) if p > 1 or q < 0.03 * W])
    if sum(bool(f) for f in found) < 2 or not (found[0] and found[2] or found[1] and found[3]):
        return None

    def ends(s, p, q):
        """From where to where a line of a side runs."""
        ok = (deep[s] >= p - 1) & (deep[s] <= q)
        t = np.bincount(np.clip(along[s][ok], 0, size[s] - 1).astype(int), minlength=size[s]) > 0
        r = [x for x in _runs(cv2.morphologyEx(_u8(t)[None], cv2.MORPH_CLOSE, np.ones((1, 2 * round(6 * u) + 1), np.uint8))[0] > 0)
             if x[1] - x[0] > 0.03 * size[s]]
        return (r[0][0], r[-1][1] - 1) if r else None
    # its outer edge: on each side where the lines beside it end (a box that lies on a side has lines of its own there)
    outer = []
    for s in range(4):
        say = []
        for by in ((s + 1) % 4, (s + 3) % 4):
            e = ends(by, *found[by][0]) if found[by] else None
            if e:
                say.append(e[0] if s in (0, 1) else size[by] - 1 - e[1])
        first = found[s][0][0] if found[s] else None
        if len(say) == 2 and abs(say[0] - say[1]) <= max(4, 6 * u) and say[0] > 1:
            near = [f[0] for f in found[s] if abs(f[0] - min(say)) <= max(4, 6 * u)]
            outer.append(near[0] if near else int(round(min(say))))
        else:
            outer.append(first if first is not None else int(round(min(say))) if say else None)
    if any(o is None for o in outer):
        return None
    if any(o > r * 0.9 for o, r in zip(outer, reach)):
        return None
    if first:                                                # (its own lines say best how the page lies)
        off = _lean(U, V, outer, H, W)
        if abs(off) > 1.5e-4:
            tries = [(abs(_lean(*Border(angle + q, (W / 2, H / 2), None, []).upright(xs, ys), outer, H, W)), angle + q) for q in (off, -off)]
            if min(tries)[0] < 0.6 * abs(off):
                return _border(lk, min(tries)[1])
    # the pattern of lines: what most of the sides agree on (one of them can lie under a box, or has lines of text beside it)
    near = max(3, round(4 * u))
    runs = [(p - outer[s], q - outer[s], s) for s in range(4) for p, q in found[s] if -near <= p - outer[s] and q - outer[s] < 0.12 * W]
    say = []
    for p, q, _s in runs:
        same = {}
        for p2, q2, s2 in runs:
            off = abs(p2 - p) + abs(q2 - q)
            if off <= 1.5 * near and off < same.get(s2, (99,))[0]:
                same[s2] = off, p2, q2
        say.append((len(same), int(np.median([v[1] for v in same.values()])), int(np.median([v[2] for v in same.values()]))))
    pattern = []
    for n, p, q in sorted(say, key=lambda v: (-v[0], v[1], -v[2])):
        if all(q <= p2 or p >= q2 for p2, q2 in pattern):
            pattern.append((p, q))
    pattern.sort()
    tracks = []
    for p, q in pattern:
        sides, slack = [], max(3, round(4 * u))
        for s in range(4):
            a, z = outer[s] + p, outer[s] + q
            here = [f for f in found[s] if abs(f[0] - a) <= 2 * slack and abs(f[1] - z) <= 2 * slack]
            if here:
                f = min(here, key=lambda f: abs(f[0] - a) + abs(f[1] - z))
                sides.append((f[0], f[1]))
                continue
            best = None                                      # (hidden for the most part: its two ends tell)
            for d in sorted(range(-slack, slack + 1), key=abs):
                ok = (deep[s] >= a + d) & (deep[s] < z + d)
                t = np.bincount(np.clip(along[s][ok], 0, size[s] - 1).astype(int), minlength=size[s]) / max(1, q - p)
                lo, hi = outer[(s + 3) % 4 if s in (0, 2) else 0], size[s] - outer[(s + 1) % 4 if s == 0 else 3 if s == 2 else 2]
                lo, hi = (outer[1], H - outer[3]) if s in (0, 2) else (outer[0], W - outer[2])
                c = round(0.06 * size[s])
                got = min(float((t[lo + q:lo + q + c] > 0.6).mean()), float((t[hi - q - c:hi - q] > 0.6).mean()))
                if got > 0.8 and (best is None or got > best[0] + 0.02):
                    best = (got, a + d, z + d)
            sides.append(best[1:] if best else None)
        if sum(x is not None for x in sides) >= 3:
            tracks.append(Track(sides, q - p <= max(7, round(9 * u))))
    if not tracks:
        return None
    b.rect = (outer[0], outer[1], W - outer[2], H - outer[3])
    b.tracks = tracks
    return b


def _depths(b: Border, H: int, W: int, y0: int, y1: int, x0: int, x1: int):
    """For the pixels of a box: how deep each lies from the left, top, right and bottom edge, along the border's directions."""
    ys, xs = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    U, V = b.upright(xs, ys)
    return U, V, W - 1 - U, H - 1 - V


def _track_zone(b: Border, tr: Track, D, soft: float):
    """Which pixels lie in a track: [(side, mask)], corners with both of their sides."""
    big = 1e6
    lo = [big if s is None else s[0] - soft for s in tr.sides]
    hi = [-big if s is None else s[1] - 1 + soft for s in tr.sides]
    out_ = np.ones(D[0].shape, bool)                          # inside its outer edge on every side it has
    for s in range(4):
        if tr.sides[s] is not None:
            out_ &= D[s] >= lo[s]
    return [(s, out_ & (D[s] <= hi[s])) for s in range(4) if tr.sides[s] is not None]


def _covered(b: Border, lying, s: int, p, q, L: int):
    """Along a side: where something lies on this track."""
    H, W = lying.shape
    t = np.arange(L, dtype=np.float32)
    d = np.full(L, (p + q) / 2, np.float32)
    U, V = (d, t) if s == 0 else (t, d) if s == 1 else (W - 1 - d, t) if s == 2 else (t, H - 1 - d)
    x, y = b.page(U, V)
    return lying[np.clip(np.round(y), 0, H - 1).astype(int), np.clip(np.round(x), 0, W - 1).astype(int)]


class End:
    """Where one line of a border ends at something that lies on it. `side`, `track`: which line, `way`: 0 – the gap comes after it,
    1 – before it (along the side), `at(d)`: how far along the side it goes at depth `d`, to a part of a pixel. `how`: "circle", "line"
    (a shape that lies within half a pixel of the real edge) or "real" (the edge itself, row by row)."""

    def __init__(self, side: int, track: Track, way: int, rows, ends):
        self.side, self.track, self.way, self.rows, self.ends = side, track, way, rows, ends
        self.how, self.shape, self.known, self.gaps, self.every = "real", None, True, [], []
        self.rim = (0.0, 0.0)                                # its two long edges, where the colour is at half its strength

    def at(self, d):
        d = np.asarray(d, np.float32)
        if self.how == "circle":
            cd, ct, r = self.shape
            half = np.sqrt(np.maximum(0.0, r * r - (d - cd) ** 2))
            return ct - half if self.way == 0 else ct + half
        if self.how == "line":
            return self.shape[0] + self.shape[1] * d
        return np.interp(d, self.rows, self.ends).astype(np.float32)

    def cut(self, d):
        """… for the pixels taken along: what is really there, row by row; the shape only where a row can't be read (a star at the edge)."""
        t = self.at(self.rows)
        return np.interp(d, self.rows, np.where(self.off() <= edges.NEAR, self.ends, t)).astype(np.float32)

    def way_round(self, b: Border, H: int, W: int):
        """The line round this end, in pixels of the page: from 4 pixels along its first long edge, round its two corners, back along the
        other one."""
        p, q = self.rim
        d = np.linspace(p, q, max(3, int(round(q - p)) * 2 + 1), dtype=np.float32)
        t = self.at(d)
        k = -4.0 if self.way == 0 else 4.0
        back = np.float32([1, 0.75, 0.5, 0.25])
        d = np.concatenate([np.full(4, p, np.float32), d, np.full(4, q, np.float32)])
        t = np.concatenate([t[0] + k * back, t, t[-1] + k * back[::-1]])
        x, y = _side_xy(b, H, W, self.side, d, t)
        return np.column_stack([x, y])

    def fits(self) -> bool:
        """Whether the shape may stand for the real end: within half a pixel of it in nine rows of ten. A star in the paper's colour right
        on the edge makes a few rows between good ones look shorter: those are the shape's as well."""
        off = self.off()
        if np.percentile(off, 90) <= edges.NEAR and np.median(off) <= 0.6 * edges.NEAR:
            return True
        ok = off <= edges.NEAR
        short = (self.at(self.rows) - self.ends) * (1 if self.way == 0 else -1) > 0
        return bool(len(ok) >= 10 and ok.mean() >= 0.65 and ok[:3].all() and ok[-3:].all() and short[~ok].all() and
                    np.median(off[ok]) <= 0.6 * edges.NEAR)

    def off(self):
        """How far the shape lies from the real ends, across the edge (pixels)."""
        k = np.gradient(self.at(self.rows), self.rows) if len(self.rows) > 1 else 0.0
        return np.abs(self.at(self.rows) - self.ends) / np.sqrt(1 + k * k)


def _gaps(b: Border, lying, s: int, tr: Track):
    """The stretches of a side where this line can't be seen: [(from, to, does it reach a corner: at its start, at its end, is it known
    what lies there)]."""
    H, W = lying.shape
    seen, (p, q) = tr.seen[s], tr.sides[s]
    L = len(seen)
    over = _covered(b, lying, s, p, q, L)
    lo, hi = (b.rect[1], b.rect[3]) if s in (0, 2) else (b.rect[0], b.rect[2])
    deep = p - (b.rect[0], b.rect[1], W - b.rect[2], H - b.rect[3])[s]
    lo, hi = lo + deep, hi - deep
    out = []
    if not tr.thin:                                          # (a crumb of the seal in its room is no piece of the band)
        seen = seen.copy()
        for a, z in _runs(seen):
            if z - a < 1.5 * (q - p) and a > lo and z < hi:
                seen[a:z] = False
    for a, z in _runs(~seen):
        a, z = max(a, lo), min(z, hi)
        if z - a >= 4:
            out.append((a, z, a <= lo + 2, z >= hi - 2, bool(over[a:z].mean() >= 0.4)))
    return out


def _side_xy(b: Border, H: int, W: int, s: int, d, t):
    """Pixels of the page at depth `d` and `t` along a side."""
    return b.page(*((d, t) if s == 0 else (t, d) if s == 1 else (W - 1 - d, t) if s == 2 else (t, H - 1 - d)))


def _real_end(lk: Look, b: Border, lying, s: int, tr: Track, a: int, z: int, way: int, known: bool) -> End | None:
    """One end of a line, looked for from what lies on it (a seal) towards the line, in each of its rows (`known`: False – it isn't known
    what lies there: from the line outwards). None: it goes right up to that, no paper between them – or it can't be seen clearly."""
    H, W = lk.H, lk.W
    p, q = tr.sides[s]
    wide = q - p
    L = len(tr.seen[s])
    at, span, mid = (a if way == 0 else z), 3 * wide + 14, (a + z) / 2
    # its long edges: the middle of many columns beside the gap
    cols = np.flatnonzero(tr.seen[s][max(0, at - span - 90):max(0, at - span)] if way == 0 else tr.seen[s][at + span:at + span + 90])
    cols = cols + (max(0, at - span - 90) if way == 0 else at + span)
    if len(cols) < 12:
        return None
    dd = np.arange(p - 4, q + 4, 0.25, np.float32)
    D, T = np.meshgrid(dd, cols.astype(np.float32), indexing="ij")
    x, y = _side_xy(b, H, W, s, D, T)
    prof = np.median(cv2.remap(lk.strong, x.astype(np.float32), y.astype(np.float32), cv2.INTER_LINEAR), axis=1)
    on = _runs(prof >= 0.5)
    if not on:
        return None
    i, j = min(on, key=lambda r: abs(dd[r[0]] - p) + abs(dd[r[1] - 1] - (q - 1)))

    def half(i0, i1):
        u, v = float(prof[i0]), float(prof[i1])
        return float(dd[i0] + (dd[i1] - dd[i0]) * ((0.5 - u) / (v - u) if abs(v - u) > 1e-6 else 0.5))
    rim = (half(i - 1, i) if i > 0 else float(dd[0]), half(j, j - 1) if j < len(dd) else float(dd[-1]))
    rows = np.arange(math.ceil(rim[0] + 0.45), math.floor(rim[1] - 0.45) + 1, dtype=np.float32)
    if not len(rows):
        rows = np.float32([(rim[0] + rim[1]) / 2])
    # each row, from the seal outwards
    step = 0.25
    tt = np.arange(mid, max(0, at - span), -step, np.float32) if way == 0 else np.arange(mid, min(L - 1, at + span), step, np.float32)
    if len(tt) < 24:
        return None
    D, T = np.meshgrid(rows, tt, indexing="ij")
    x, y = (v.astype(np.float32) for v in _side_xy(b, H, W, s, D, T))
    v = cv2.remap(lk.strong, x, y, cv2.INTER_LINEAR)
    shut = cv2.remap(_u8(lying), x, y, cv2.INTER_NEAREST) > 0
    got_d, got_t, touch = [], [], 0
    n = int(4 / step)
    every = []
    for k, d in enumerate(rows if not known else ()):
        r_ = v[k][::-1]                                      # (from well inside the line to the first clear paper – a star may look like that)
        here = []
        for i in np.flatnonzero((r_[:-1] >= 0.5) & (r_[1:] < 0.5)):
            if r_[i + 1:i + 1 + n].size == n and r_[i + 1:i + 1 + n].max() < 0.5:
                j_ = len(tt) - 1 - i
                here.append(float(tt[j_] + (tt[j_ - 1] - tt[j_]) * (r_[i] - 0.5) / (r_[i] - r_[i + 1])))
        if here:
            got_d.append(float(d))
            got_t.append(here[0])
            every.append(here)
    for k, d in enumerate(rows if known else ()):
        last = np.flatnonzero(shut[k])
        i0 = (int(last[-1]) + 1 if len(last) else 0) + int(1.75 / step)      # (the seal's own soft edge)
        if i0 >= v.shape[1] - n:
            continue
        r_ = v[k]
        if r_[i0] >= 0.5:
            touch += 1
            continue
        for i in np.flatnonzero((r_[i0:-1] < 0.5) & (r_[i0 + 1:] >= 0.5)) + i0:
            if r_[i + 1:i + 1 + n].min() >= 0.5:             # (it goes on: no speck)
                got_d.append(float(d))
                got_t.append(float(tt[i] + (tt[i + 1] - tt[i]) * (0.5 - r_[i]) / (r_[i + 1] - r_[i])))
                break
    if touch > 0.34 * len(rows) or len(got_d) < 0.6 * len(rows):
        return None
    e = End(s, tr, way, np.float32(got_d), np.float32(got_t))
    e.rim, e.known, e.every = rim, known, every
    return e


def _find_ends(lk: Look, b: Border, lying) -> list[End]:
    """Where the border's lines end at the seals and boxes on it. A designer leaves an even gap round a seal, so all the lines beside it
    end on one circle (a box: on one straight line): that shape is looked for through all their ends together, and each end takes it
    only where it lies within half a pixel of what is really there."""
    out = []
    for s in range(4):
        rows = []
        for tr in b.tracks:
            if tr.sides[s] is None or tr.seen[s] is None or not tr.seen[s].any():
                continue
            for a, z, first, last, known in _gaps(b, lying, s, tr):
                got = [None if first else _real_end(lk, b, lying, s, tr, a, z, 0, known),
                       None if last else _real_end(lk, b, lying, s, tr, a, z, 1, known)]
                got = [e for e in got if e is not None]
                if got:
                    rows.append((a, z, got))
        rows.sort(key=lambda r: r[0])
        sets: list = []                                      # the lines that end at the same thing
        for a, z, got in rows:
            if sets and a < sets[-1][0]:
                sets[-1][0] = max(z, sets[-1][0])
                sets[-1][1].extend(got)
            else:
                sets.append([z, list(got)])
        for _z, ends_ in sets:
            d = np.concatenate([e.rows for e in ends_])
            t = np.concatenate([e.ends for e in ends_])
            ring = edges.circle(d, t) if len(d) >= 12 and np.ptp(d) > 8 else None
            if ring is not None and (ring[3].mean() < 0.6 or ring[2] > 4 * max(lk.H, lk.W)):
                ring = None
            flat = {}
            for way in (0, 1):
                mine = [e for e in ends_ if e.way == way]
                if mine:
                    dw, tw = np.concatenate([e.rows for e in mine]), np.concatenate([e.ends for e in mine])
                    if len(dw) >= 6:
                        a_, b_, on = edges.slope(dw, tw)
                        if on.mean() >= 0.6:
                            flat[way] = (a_, b_)
            for e in ends_:
                own = edges.slope(e.rows, e.ends)[:2] if len(e.rows) >= 3 and e.known else None        # (its own slant, if nothing it shares)
                for how, shape in (("circle", ring[:3] if ring is not None else None), ("line", flat.get(e.way)), ("line", own)):
                    if shape is None:
                        continue
                    e.how, e.shape = how, shape
                    if not e.known:                          # (of all the places a row could end at: the one beside the shape)
                        e.ends = np.float32([min(at, key=lambda v, w=w: abs(v - w)) for at, w in zip(e.every, e.at(e.rows))])
                    if e.fits():
                        break
                    e.how, e.shape = "real", None
                if e.how == "real" and len(e.rows) >= 5:     # (one row out of line is the grain of the scan)
                    v = np.pad(e.ends, 1, mode="edge")
                    e.ends = np.median(np.stack([v[:-2], v[1:-1], v[2:]]), axis=0).astype(np.float32)
            out += [e for e in ends_ if e.known or e.how != "real"]
            if ring is not None and sum(e.how == "circle" for e in ends_) >= 2:
                x, y = _side_xy(b, lk.H, lk.W, s, float(ring[0]), float(ring[1]))
                b.rings.append((float(x), float(y), float(ring[2])))
    return out


def _trim(lk: Look, b: Border) -> None:
    """The border's lines cut off where they really end, with an edge to a part of a pixel."""
    H, W = lk.H, lk.W
    for e in b.ends:
        s, (p, q) = e.side, e.track.sides[e.side]
        wide = q - p
        t_ = e.at(np.arange(p - 2, q + 3, dtype=np.float32))
        back, on = 4 * wide + 16, 5 * wide + 24              # (so far into the line, so far into the gap)
        t0, t1 = (t_.min() - back, t_.max() + on) if e.way == 0 else (t_.min() - on, t_.max() + back)
        gap = next(((a, z) for a, z, _f, _l, _k in e.gaps if a - 2 * wide - 6 < (t_.max() if e.way == 0 else t_.min()) < z + 2 * wide + 6), None)
        if gap is not None:                                  # (no farther than the middle of the gap: there the other end begins)
            t0, t1 = (t0, min(t1, sum(gap) / 2)) if e.way == 0 else (max(t0, sum(gap) / 2), t1)
        x, y = _side_xy(b, H, W, s, np.float32([p - 4, q + 4, p - 4, q + 4]), np.float32([t0, t0, t1, t1]))
        x0, y0, x1, y1 = max(0, int(x.min()) - 1), max(0, int(y.min()) - 1), min(W, int(x.max()) + 2), min(H, int(y.max()) + 2)
        if x1 <= x0 or y1 <= y0:
            continue
        at = np.s_[y0:y1, x0:x1]
        D = _depths(b, H, W, y0, y1, x0, x1)
        d, t = D[s], D[1] if s in (0, 2) else D[0]
        here = (d > p - 3) & (d < q + 2) & (t >= t0) & (t <= t1)
        end = e.at(d.ravel()).reshape(d.shape)
        lean = np.abs(e.at((d + 0.5).ravel()) - e.at((d - 0.5).ravel())).reshape(d.shape)
        inside = ((end - t) if e.way == 0 else (t - end)) / np.sqrt(1 + lean * lean)
        deep = np.clip(d - e.rim[0] + 0.5, 0, 1) * np.clip(e.rim[1] - d + 0.5, 0, 1)
        cov = np.clip(inside + 0.5, 0, 1) * deep
        b.shimmer[at] |= here & (b.mask[at] | b.solid[at]) & (cov < 0.5)
        real = e.cut(d.ravel()).reshape(d.shape)
        full = here & ((t <= real) if e.way == 0 else (t >= real)) & (deep >= 0.15)
        b.mask[at] = np.where(here, full, b.mask[at])
        b.solid[at] = np.where(here, full & (not e.track.thin) & (cov > 0.98), b.solid[at])
        b.edge[at] = np.where(here, cov, b.edge[at])


def _see_border(lk: Look, b: Border, lying, exact: bool = False) -> None:
    """Along each side: where each track can be seen; then its ink. `lying`: what lies on the page over it (seals, boxes)."""
    H, W, u = lk.H, lk.W, lk.unit
    D = _depths(b, H, W, 0, H, 0, W)
    lying = _grow(lying, 1)
    dark = lk.clear & ~lying
    ink = lk.ink & ~lying
    mask, solid = np.zeros((H, W), bool), np.zeros((H, W), bool)
    zones = [_track_zone(b, tr, D, 1.0) for tr in b.tracks]
    rooms = [_grow(np.logical_or.reduce([m for _s, m in z]), 2) for z in zones]
    for k, (tr, zone) in enumerate(zip(b.tracks, zones)):
        others = np.zeros((H, W), bool)                      # (a line beside a band isn't "touched" by the band)
        for j, r_ in enumerate(rooms):
            if j != k:
                others |= r_
        # its own inks: what lies in its room in another colour is something else (the ring of a seal across a gold line)
        share = np.zeros(len(lk.lab) + 1)
        for s, m in zone:
            share += np.bincount(lk.cls[m & dark], minlength=len(share)) / max(1, (m & dark).sum()) * 0.25
        own = share > (0.16 if tr.thin else 0.05)
        for c in np.flatnonzero(share > 0.16):
            own[_alike(lk, int(c))] = True
        own[0] = False
        mine = own[lk.cls] & dark
        for s, m in zone:
            L = H if s in (0, 2) else W
            t = D[1] if s in (0, 2) else D[0]
            p, q = tr.sides[s]
            wide = max(1, q - p)
            ti = np.clip(np.round(t[m]), 0, L - 1).astype(int)
            room = np.maximum(1, np.bincount(ti, minlength=L))
            full = np.bincount(ti, weights=mine[m], minlength=L) / room
            seen = full > (0.12 if tr.thin else 0.55)
            if not tr.thin:                                  # (both its edges are there: letters in its room have none)
                for near in ((D[s] >= p + 1) & (D[s] < p + 5), (D[s] >= q - 7) & (D[s] < q - 3)):
                    e = m & near
                    te = np.clip(np.round(t[e]), 0, L - 1).astype(int)
                    seen &= np.bincount(te, weights=mine[e], minlength=L) > 0.5 * np.maximum(1, np.bincount(te, minlength=L))
            if tr.thin:                                      # (ink that goes on beside it is something else that lies there)
                by = ((D[s] >= p - 4.5) & (D[s] < p - 1.5) | (D[s] >= q + 0.6) & (D[s] < q + 3.6)) & ~others
                tb = np.clip(np.round(t[by]), 0, L - 1).astype(int)
                busy = np.bincount(tb, weights=dark[by], minlength=L) > 1.5
                here = full > 0.6
                seen &= ~busy
                need = max(4, round(6 * u))                  # (crumbs of something else in its room)
                for a, z in _runs(seen):
                    if z - a < need:
                        seen[a:z] = False
                for a, z in _runs(seen):                     # (its last pixels, where an ornament already comes close to it: 31 Dec)
                    if z - a < 0.04 * L:
                        continue
                    back, on_ = 0, 0
                    while back < 2 * need and a - back > 0 and here[a - back - 1]:
                        back += 1
                    while on_ < 2 * need and z + on_ < L and here[z + on_]:
                        on_ += 1
                    if back < 2 * need:                      # (it ends there: else it is the ornament that goes on in its colour)
                        seen[a - back:a] = True
                    if on_ < 2 * need:
                        seen[z:z + on_] = True
            if not tr.thin:                                  # (a mark or shadow on it, and nothing that covers it: still the band)
                some = np.bincount(ti, weights=dark[m], minlength=L) / room
                bare = ~_covered(b, lying, s, p, q, L) & (some > 0.6)
                first = p - (b.rect[0], b.rect[1], W - b.rect[2], H - b.rect[3])[s]
                first, last = int(max(0, (b.rect[1] if s in (0, 2) else b.rect[0]) + first)), int(min(L, (b.rect[3] if s in (0, 2) else b.rect[2]) - first))
                for a, z in _runs(~seen):
                    a, z = max(a, first), min(z, last)       # (right in a corner, too: beyond the border there is nothing to look at)
                    if z > a and bare[a:z].mean() > 0.9 and z - a < 0.12 * L:
                        seen[a:z] = True
            hole = _runs(~seen)
            for a, z in hole:                                # (a speck on it, a star reaching its edge: it goes on)
                if a > 0 and z < L and z - a <= max(6, round((14 if tr.thin else 10) * u)):
                    seen[a:z] = True
            if tr.thin:                                      # (short stretches between ornaments aren't the line)
                for a, z in _runs(seen):
                    if z - a < 0.04 * L:
                        seen[a:z] = False
                there = seen[int(0.05 * L):int(0.95 * L)]
                if there.sum() < 0.3 * max(1, len(there) - np.count_nonzero(_covered(b, lying, s, p, q, L)[int(0.05 * L):int(0.95 * L)])):
                    seen[:] = False
                if seen.sum() < 0.12 * L:
                    seen[:] = False
            lo, hi = (b.rect[1], b.rect[3]) if s in (0, 2) else (b.rect[0], b.rect[2])
            deep = max(0, p - (b.rect[0], b.rect[1], W - b.rect[2], H - b.rect[3])[s])
            lo, hi = lo + deep, hi - deep
            for a, z in _runs(seen):                         # (at a corner the other side's line comes in: it goes right to the corner)
                if 0 < a - lo < wide + 12 * u:
                    seen[lo:a] = True
                if 0 < hi - z < wide + 12 * u:
                    seen[z:hi] = True
            seen[:max(0, lo - 2)] = False
            seen[hi + 2:] = False
            tr.seen[s] = seen
            on = np.zeros((H, W), bool)
            on[m] = seen[ti]
            if tr.thin:
                mask |= on & ink
            else:
                # (a slanted cut at a seal: the columns there are part ink, part paper – their ink is the band's, too)
                more = cv2.dilate(_u8(seen)[None], np.ones((1, 4 * wide + 1), np.uint8))[0] > 0
                also = np.zeros((H, W), bool)
                also[m] = more[ti]
                n, lab, _st = _comps((on | also) & m & ink)
                keep = np.zeros(n, bool)
                keep[np.unique(lab[on & ink])] = True
                keep[0] = False
                solid |= keep[lab]
                if seen.any() and full[seen].mean() > 0.7:       # (stars in the colour of the paper are the band's, no holes in it)
                    solid |= on & (D[s] >= p + 1) & (D[s] < q - 1)
    b.mask, b.solid = mask | solid, solid
    if exact:
        # the pale shimmer beside a line is no ink of it
        room = np.zeros((H, W), bool)                        # (well inside a band: there its stars may have the paper's colour)
        for tr, zone in zip(b.tracks, zones):
            for s, _m in zone if not tr.thin else ():
                room |= (D[s] >= tr.sides[s][0] + 3) & (D[s] < tr.sides[s][1] - 4) & np.logical_and.reduce(
                    [D[o] >= tr.sides[o][0] + 3 for o in range(4) if o != s and tr.sides[o] is not None])
        room &= solid
        pale = b.mask & ~room & (lk.strong < 0.15)
        b.mask &= ~pale
        b.solid = solid & (room | (lk.strong >= 0.5))
        b.shimmer = pale
        b.edge = np.where(_grow(b.mask, 1), lk.strong, 0).astype(np.float32)
        b.edge[room] = 1
        b.ends = _find_ends(lk, b, lying)
        for e in b.ends:
            e.gaps = _gaps(b, lying, e.side, e.track)
        _trim(lk, b)


# ------------------------------------------------------------------ 3. framed things and what they are made of
class Part:
    """One part while it is worked out, in the pixels of the picture: `mask` its ink, `body` where it is solid (nothing shows
    through), `kind` what it is, `z` how high it lies."""

    def __init__(self, kind: str, mask, body=None, z: int = 0):
        self.kind, self.mask, self.body, self.z = kind, mask, body, z
        self.group = None                                    # the emblem it was a piece of
        self.circles: tuple = ()                             # a ring's own circles: (centre x, y, inner, outer radius, colour)
        ys, xs = np.nonzero(mask if body is None else mask | body)
        self.box = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1) if len(ys) else (0, 0, 1, 1)
        self.name = ""
        self.rgb = None                                      # a plain shape's colour
        self.behind: Fill | None = None                      # … and what of it lies behind others
        self.edge = None                                     # how much of each pixel is its own (0 … 1), if that is known better
        self.ends: list = []                                 # the lines round its ends, where their shape is known
        self.clear = None                                    # a seal's own light ring: (x, y, to this radius, from this one)

    @property
    def cut(self):
        x0, y0, x1, y1 = self.box
        return np.s_[y0:y1, x0:x1]


def _words(lk: Look, text):
    m = np.zeros((lk.H, lk.W), bool)
    for x0, y0, x1, y1 in text:
        m[max(0, int(y0) - 1):int(math.ceil(y1)) + 1, max(0, int(x0) - 1):int(math.ceil(x1)) + 1] = True
    return m


def _hearts(lk: Look, free):
    """Drawings and photos: ink that is still there when everything thin is taken away. [(heart mask)]"""
    H, W = lk.H, lk.W
    r = max(3, round(0.0065 * W))
    f = max(1, int(round(max(H, W) / 1100)))                 # (looked for on a smaller copy: only where, not how far)
    small = cv2.resize(_u8(free), (W // f, H // f), interpolation=cv2.INTER_AREA) if f == 1 else \
        _u8(cv2.resize(_u8(free) * 255, (W // f, H // f), interpolation=cv2.INTER_AREA) > 127)
    rs = max(2, round(r / f))
    core = cv2.morphologyEx(small, cv2.MORPH_OPEN, _disk(rs))
    n, lab, st = _comps(core)
    out, page = [], small.size
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        if a < 0.004 * page or w < 0.04 * small.shape[1] or h < 0.03 * small.shape[0] or w * h > 0.6 * page or max(w / h, h / w) > 6:
            continue
        big = np.zeros(small.shape, np.uint8)
        one = cv2.copyMakeBorder(_u8(lab[y:y + h, x:x + w] == i), 3 * rs, 3 * rs, 3 * rs, 3 * rs, cv2.BORDER_CONSTANT)
        one = cv2.morphologyEx(one, cv2.MORPH_OPEN, _disk(2 * rs + 1))[3 * rs:-3 * rs, 3 * rs:-3 * rs]
        m, l2, s2 = _comps(one)
        if m < 2:
            continue
        best = 1 + int(np.argmax(s2[1:, 4]))
        if s2[best, 4] < 0.4 * a:
            continue
        big[y:y + h, x:x + w] = l2 == best
        out.append(cv2.resize(big, (W, H), interpolation=cv2.INTER_NEAREST) > 0)
    return out


def _stroke(walls, face) -> float:
    """How thick the line round a face is: measured where there is paper on its other side too."""
    d = cv2.distanceTransform(_u8(~face), cv2.DIST_L2, 5)
    far = walls & _grow(~walls & ~_grow(face, 1)) & (d < 40)     # the other side of the line
    v = d[far & (d > 1.5)]
    if len(v) < 20:
        return 3.0
    h = np.bincount(np.round(2 * v[v < np.percentile(v, 75)]).astype(int))
    return float(np.argmax(cv2.blur(h.astype(np.float32)[None], (3, 1))[0]) / 2)


def _circle_of(pts, tries: int = 300):
    """The circle most of these points lie on: (x, y, r, share of the points on it)."""
    n = len(pts)
    if n < 30:
        return None
    rnd = np.random.RandomState(3)
    pick = pts[rnd.permutation(n)[:1500]].astype(np.float64)
    best = None
    for _ in range(tries):
        a, b, c = pick[rnd.randint(0, len(pick), 3)]
        d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
        if abs(d) < 1e-6:
            continue
        sa, sb, sc = (a ** 2).sum(), (b ** 2).sum(), (c ** 2).sum()
        x = (sa * (b[1] - c[1]) + sb * (c[1] - a[1]) + sc * (a[1] - b[1])) / d
        y = (sa * (c[0] - b[0]) + sb * (a[0] - c[0]) + sc * (b[0] - a[0])) / d
        r = math.hypot(a[0] - x, a[1] - y)
        on = np.abs(np.hypot(pick[:, 0] - x, pick[:, 1] - y) - r) < 1.6
        if best is None or on.sum() > best[0]:
            best = (int(on.sum()), x, y, r)
    if best is None:
        return None
    _k, x, y, r = best
    for _ in range(4):                                       # (then all points on it say where it is)
        d = np.hypot(pts[:, 0] - x, pts[:, 1] - y)
        on = pts[np.abs(d - r) < 1.8].astype(np.float64)
        if len(on) < 20:
            return None
        A = np.column_stack([2 * on, np.ones(len(on))])
        s = np.linalg.lstsq(A, (on ** 2).sum(axis=1), rcond=None)[0]
        x, y, r = s[0], s[1], math.sqrt(max(1.0, s[2] + s[0] ** 2 + s[1] ** 2))
    d = np.hypot(pts[:, 0] - x, pts[:, 1] - y)
    return x, y, r, float((np.abs(d - r) < 1.8).mean())


def _soft(ink, clear, own):
    """The clear ink `own` with its soft edge: the fainter pixels nearer to it than to any other ink."""
    seed = np.where(own, 1, np.where(clear, 2, 0)).astype(np.uint8)
    if not own.any():
        return own
    d = cv2.distanceTransform(_u8(~own), cv2.DIST_L2, 5)
    return own | ink & ~clear & (_spread_labels(seed) == 1) & (d <= 4)


def _content(lk: Look, sil, own, box, free, share: float = 0.85):
    """The ink inside an outline (its silhouette `sil`, its line `own`, at `box`) that belongs to it: pieces of one colour that
    lie in it – not a line that only runs through."""
    x0, y0, x1, y1 = box
    X0, Y0, X1, Y1 = max(0, x0 - 8), max(0, y0 - 8), min(lk.W, x1 + 8), min(lk.H, y1 + 8)
    big, line = np.zeros((Y1 - Y0, X1 - X0), bool), np.zeros((Y1 - Y0, X1 - X0), bool)
    big[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0], line[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0] = sil, own
    near = _grow(big, 2)
    dark, cls = lk.clear[Y0:Y1, X0:X1] & free[Y0:Y1, X0:X1], lk.cls[Y0:Y1, X0:X1]
    out = line & dark
    for c in np.unique(cls[dark & near]):
        m = dark & (cls == c) & ~line
        n, lab, st = _comps(m)
        inside = np.bincount(lab[near & m], minlength=n)
        rim = np.zeros(n, bool)                              # (it reaches the edge of the crop: it goes on)
        for e in (lab[0], lab[-1], lab[:, 0], lab[:, -1]):
            rim[np.unique(e)] = True
        ok = (inside > share * st[:, 4]) & ~rim
        ok[0] = False
        out |= ok[lab]
    return _soft(lk.ink[Y0:Y1, X0:X1], lk.clear[Y0:Y1, X0:X1], out), (X0, Y0, X1, Y1)


def _framed(lk: Look, free, words, hearts):
    """Things with an outline of one ink round them, the biggest first: [(silhouette, ink, class, box)] in the whole page."""
    H, W = lk.H, lk.W
    page = H * W
    gap = max(1, round(0.0018 * W))
    found = []
    for c in range(1, len(lk.lab) + 1):
        m = (lk.cls == c) & lk.clear & free
        if m.sum() < 200:
            continue
        joined = cv2.morphologyEx(_u8(m), cv2.MORPH_CLOSE, np.ones((2 * gap + 1, 2 * gap + 1), np.uint8))
        n, lab, st = _comps(joined)
        for i in range(1, n):
            x, y, w, h, a = (int(v) for v in st[i])
            if w < 0.05 * W or h < 0.018 * H or w * h > 0.4 * page or w * h < 0.0025 * page:
                continue
            comp = lab[y:y + h, x:x + w] == i
            sil = _filled(comp)
            t0 = max(3, round(0.011 * min(W, H)))            # what only hangs on by a thin stroke isn't part of it
            t0 = min(t0, max(2, min(w, h) // 5))
            pad = cv2.copyMakeBorder(_u8(sil), t0 + 1, t0 + 1, t0 + 1, t0 + 1, cv2.BORDER_CONSTANT)
            main = cv2.dilate(cv2.morphologyEx(pad, cv2.MORPH_OPEN, _disk(t0)), _disk(2))[t0 + 1:-t0 - 1, t0 + 1:-t0 - 1] > 0
            nt, lt, tt = _comps(sil & ~main)
            by = _grow(main, max(1, round(2.2 * t0)))
            short = np.bincount(lt[~by], minlength=nt) <= 0.05 * tt[:, 4]
            short[0] = False
            main |= short[lt]
            if main.sum() < 0.5 * sil.sum():
                continue
            sil &= main
            n2, l2, s2 = _comps(sil)
            if n2 > 2:
                sil = l2 == 1 + int(np.argmax(s2[1:, 4]))
            comp &= sil
            if sil.sum() < 0.0016 * page:
                continue
            (_ctr, (rw, rh), _a) = cv2.minAreaRect(cv2.findNonZero(_u8(sil)))
            holds = any((hh[y:y + h, x:x + w] & sil).sum() > 0.8 * hh.sum() for hh in hearts)
            if sil.sum() < 0.42 * max(1.0, rw * rh) and not holds:
                continue
            if sil.sum() < 1.6 * comp.sum() and not holds:
                continue                                     # (filled nearly all over: no outline round something)
            if (_opened(sil) < 0.75 * sil.sum()) and not holds:
                continue
            found.append((sil, c, (x, y, x + w, y + h), int(sil.sum()), comp))
    found.sort(key=lambda f: -f[3])
    out, taken = [], np.zeros((H, W), bool)
    for sil, c, (x0, y0, x1, y1), a, comp in found:
        if (taken[y0:y1, x0:x1] & sil).sum() > 0.5 * a:
            continue                                         # (the inner line of a stamp, a letter of it)
        ink, at = _content(lk, sil, comp, (x0, y0, x1, y1), free)
        full = np.zeros((H, W), bool)
        full[at[1]:at[3], at[0]:at[2]] = ink
        whole = np.zeros((H, W), bool)
        whole[y0:y1, x0:x1] = sil
        whole |= full
        taken |= whole
        out.append((whole, full, c, (x0, y0, x1, y1)))
    return out


def _opened(sil) -> float:
    """How much of a silhouette is left without its thin arms (a bunch of twigs that close on each other has little)."""
    h, w = sil.shape
    r = max(2, round(0.06 * min(h, w)))
    pad = cv2.copyMakeBorder(_u8(sil), r + 1, r + 1, r + 1, r + 1, cv2.BORDER_CONSTANT)
    return float(cv2.morphologyEx(pad, cv2.MORPH_OPEN, _disk(r)).sum())


def _split(lk: Look, sil, ink, c: int, box, hearts):
    """An emblem in its parts: the ring by its circles, the drawing in it, and what is laid across them (a ribbon). Every pixel
    of `ink` goes to exactly one. None: it is one thing."""
    x0, y0, x1, y1 = box
    p = 6
    x0, y0, x1, y1 = max(0, x0 - p), max(0, y0 - p), min(lk.W, x1 + p), min(lk.H, y1 + p)
    at = np.s_[y0:y1, x0:x1]
    sil, ink = sil[at], ink[at]
    mine = [h[at] for h in hearts if (h[at] & sil).sum() > 0.8 * h.sum()]
    if not mine:
        return None
    dark = lk.clear[at] & ink
    m = dark & (lk.cls[at] == c)
    walls = cv2.morphologyEx(_u8(m), cv2.MORPH_CLOSE, K3) > 0
    n, lab, st = _comps(walls)
    most = 1 + int(np.argmax(st[1:, 2].astype(np.int64) * st[1:, 3]))
    walls = lab == most
    for i in range(1, n):                                    # (a circle of its own inside the others)
        if i != most and st[i, 2] * int(st[i, 3]) > 0.04 * st[most, 2] * int(st[most, 3]):
            one = lab == i
            if _filled(one).sum() > 3 * one.sum():
                walls |= one
    n, lab, st = _comps(_filled(walls) & ~walls, 4)
    area = sil.sum()
    faces = [lab == i for i in range(1, n) if st[i, 4] > 0.012 * area]
    heart = np.logical_or.reduce(mine)
    ring = None
    for f in sorted(faces, key=lambda f: -f.sum()):
        if (f & heart).sum() > 0.3 * heart.sum():
            continue
        cs, _h = cv2.findContours(_u8(f), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        pts = np.concatenate([q[:, 0] for q in cs]).astype(np.float64)
        one = _circle_of(pts)
        if one is None or one[3] < 0.3 or one[2] < 0.06 * min(x1 - x0, y1 - y0):
            continue
        rest = pts[np.abs(np.hypot(pts[:, 0] - one[0], pts[:, 1] - one[1]) - one[2]) > 4]
        two = _circle_of(rest)
        if two is None or math.hypot(one[0] - two[0], one[1] - two[1]) > 0.05 * one[2] or \
                two[3] * len(rest) < 0.18 * len(pts) or not 1.08 < max(one[2], two[2]) / min(one[2], two[2]) < 3:
            continue
        ri, ro = sorted((one[2], two[2]))
        hy, hx = np.nonzero(heart)
        if np.hypot(hx.mean() - one[0], hy.mean() - one[1]) > 0.6 * ri:
            continue
        ring = (f, one[0], one[1], ri, ro)
        break
    parts = []

    def take(kind, mask, body, z):
        full = np.zeros((lk.H, lk.W), bool)
        full[at] = mask
        whole = np.zeros((lk.H, lk.W), bool)
        whole[at] = body
        parts.append(Part(kind, full, whole, z))
        return parts[-1]
    if ring is None:
        solid = _drawing(lk, at, heart, ink)
        take("picture", solid, _filled(solid), 2)
        rest = ink & ~solid
        if rest.sum() > 0.01 * area:
            take("frame", rest, sil, 1)
        return parts
    face, cx, cy, ri, ro = ring
    yy, xx = np.mgrid[0:y1 - y0, 0:x1 - x0]
    R = np.hypot(xx - cx, yy - cy)
    # the ring's lines: how thick, measured outwards and inwards from the paper between them
    def thick(r, way):
        k = 0
        for k in range(1, max(4, round(0.25 * ri))):
            b = np.abs(R - (r + way * (k - 0.5))) < 0.5
            if walls[b & beside].mean() < 0.35:
                break
        return k - 1
    beside = _grow(face, max(4, round(0.1 * ri)))
    wi, wo = thick(ri, -1), thick(ro, 1)
    # more circles close outside it (a double line): they are the ring's as well
    T = np.arctan2(yy - cy, xx - cx)
    turn = np.clip(((T + math.pi) / (2 * math.pi) * 360).astype(int), 0, 359)
    seen = np.zeros(360, bool)
    seen[turn[(np.abs(R - ro) < 1.5) & walls & beside]] = True
    last, quiet, k = ro + wo, 0, 1
    while quiet < max(4, 0.09 * ro) and k < 0.3 * ro and seen.sum() > 60:
        band = np.abs(R - (ro + wo + k)) < 0.7
        here = np.zeros(360, bool)
        here[turn[band & dark]] = True
        if (here & seen).sum() > 0.8 * seen.sum():
            last, quiet = ro + wo + k, 0
        else:
            quiet += 1
        k += 1
    if last > ro + wo + 0.4 * max(4, 0.09 * ro) and last < ro + wo + 0.29 * ro:
        rings = (R > ro + wo) & (R <= last + 0.8)
        faces = [f for f in faces if f is face or (f & rings).sum() < 0.85 * f.sum()]
        edge = last
    else:
        rings, edge = None, ro + wo
    disc = R <= edge + 1.0
    alike = np.isin(lk.cls[at], _alike(lk, c))
    who = np.zeros(sil.shape, np.uint8)                      # 1 the ring, 2 the drawing in it, 3 what is laid across them
    # what is laid across it: the faces that aren't the ring's or the paper round the drawing, each with its line
    other = [f for f in faces if f is not face and (f & (R < ri - wi - 1)).sum() < 0.5 * f.sum()]
    across = np.zeros(sil.shape, bool)
    if other:
        faces_ = np.logical_or.reduce(other)
        w = _stroke(walls, faces_)
        d = cv2.distanceTransform(_u8(~faces_), cv2.DIST_L2, 5)
        line = (d <= w + 0.6) & walls & (alike | ~dark)
        across = _filled(faces_ | line)
        who[across & dark] = 3
    df = cv2.distanceTransform(_u8(~face), cv2.DIST_L2, 5)
    line = (R >= ri - wi - 0.3) & (R <= ri + 1.5) & (df <= wi + 1.6) | (R >= ro - 1.5) & (R <= ro + wo + 0.8) & (df <= wo + 2.2)
    touch = _grow(dark & (R < ri - wi - 0.9), 2) & (R < ri - wi + 1.6)       # (there the line is drawn anew when the drawing goes)
    who[line & alike & dark & (who == 0) & ~touch] = 1
    if rings is not None:
        who[rings & dark & (who == 0)] = 1
    free = dark & (who == 0)                                 # (letters, stars and lines between its circles)
    who[free & (R > ri + 0.5) & (R < ro - 0.5) & (_grow(face, 1) | _inside(free, (R > ri - 1) & (R < ro + 1)))] = 1
    pic = dark & (who == 0) & (R < ri - wi + 2)
    who[pic & (_joined(pic, heart) | (R < ri - wi - 1.5))] = 2
    rest = dark & (who == 0)
    if rest.any():                                           # pieces outside the ring are the ribbon's; crumbs go to what is nearest
        n, lab, st = _comps(rest)
        out_ = np.bincount(lab[R > edge + 2], minlength=n) > 0.6 * st[:, 4]
        big = out_ & (st[:, 4] > 12) if other else np.zeros(n, bool)
        big[0] = False
        if across.any():                                     # (a piece of the border beside the seal is none of the ribbon's)
            near = (np.bincount(lab[_grow(across, 2)], minlength=n) > 0) & \
                (np.bincount(lab[_grow(across, max(4, round(0.08 * ri)))], minlength=n) > 0.5 * st[:, 4])     # (nor a laurel that touches it)
            ink = ink & ~_grow((big & ~near)[lab], 1)
            big &= near
        who[big[lab]] = 3
    if across.any():                                         # crumbs of the ribbon's edge between the circles go with the ribbon
        off = (who == 1) & (R > ri + 2.0) & (R < ro - 2.0)
        n, lab, st = _comps(off)
        by = np.bincount(lab[_grow(across, 6)], minlength=n) > 0
        on = np.bincount(lab[_grow((R < ri + 2.0) & (who == 1), 1)], minlength=n) > 0           # (a letter stands free)
        crumb = by & (on | (st[:, 4] < 12)) & (st[:, 4] < max(12, 0.003 * math.pi * ri * ri))
        crumb[0] = False
        who[crumb[lab]] = 3
    who = np.where(ink, _spread_labels(who), 0)
    ringp = take("ring", who == 1, disc, 1)
    ringp.circles = (cx + x0, cy + y0, ri - wi, edge)
    pic = who == 2
    take("picture", pic, _filled(pic) & ~across, 2)
    if (who == 3).any():
        take("ribbon", who == 3, across, 3)
    return parts


def _inside(m, room, share: float = 0.98):
    """The pieces of `m` that lie in `room`."""
    n, lab, st = _comps(m)
    ok = np.bincount(lab[room & m], minlength=n) >= share * st[:, 4]
    ok[0] = False
    return ok[lab]


def _joined(m, to):
    """The pieces of `m` that hang together with `to`."""
    n, lab, _st = _comps(m)
    ok = np.zeros(n, bool)
    ok[np.unique(lab[to & m])] = True
    ok[0] = False
    return ok[lab]


def _alike(lk: Look, c: int):
    """The classes that are this ink or its darker / lighter edge."""
    a = lk.lab[c - 1]
    return [i + 1 for i, b in enumerate(lk.lab) if i == c - 1 or np.linalg.norm((a - b) * (0.45, 1, 1)) < 26]


def _drawing(lk: Look, at, heart, ink):
    """A drawing or photo from its heart: all the ink that hangs together with it, without long thin tails (a line it touches)."""
    n, lab, st = _comps(ink)
    on = np.unique(lab[heart & ink])
    whole = np.isin(lab, on[on > 0])
    hx = cv2.boundingRect(_u8(heart))
    size = max(hx[2], hx[3])
    far = cv2.distanceTransform(_u8(~heart), cv2.DIST_L2, 5) > 0.35 * size
    if (whole & far).any():
        r = max(2, round(0.02 * size))
        fat = cv2.morphologyEx(_u8(_filled(whole)), cv2.MORPH_OPEN, _disk(r)) > 0
        n, lab, st = _comps(fat | heart)
        fat = np.isin(lab, np.unique(lab[heart]))
        whole &= _grow(fat, 2 * r) & ~(far & ~_grow(fat, 1))
    return whole


# ------------------------------------------------------------------ 4. everything else
def _writing(st, main, H: int, W: int):
    """Which pieces of ink are letters and words, on a page nobody has read yet: pieces of the same height and colour that
    stand in a row. `st`: their boxes, `main`: the colour each has most of."""
    n = len(st)
    x, y, w, h = (st[:, i].astype(float) for i in range(4))
    S = max(H, W)
    ok = (h > 0.0035 * H) & (h < 0.075 * S) & (w < 0.35 * W) & (w < 16 * h)
    ok[0] = False
    ids = np.flatnonzero(ok)
    parent = np.arange(n)

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    order = ids[np.argsort(x[ids])]
    for k, i in enumerate(order):
        for j in order[k + 1:]:
            gap = x[j] - (x[i] + w[i])
            top = 1.3 * max(h[i], h[j])
            if x[j] > x[i] + w[i] + 60 + 0.04 * H:
                break
            if gap > top or main[i] != main[j]:
                continue
            both = min(y[i] + h[i], y[j] + h[j]) - max(y[i], y[j])
            if both > 0.5 * min(h[i], h[j]) and max(h[i], h[j]) < 2.6 * min(h[i], h[j]):
                parent[root(i)] = root(j)
    rows: dict = {}
    for i in ids:
        rows.setdefault(root(i), []).append(i)
    text = np.zeros(n, bool)
    sizes = {}
    for r in rows.values():
        r = np.array(r)
        x0, x1 = x[r].min(), (x[r] + w[r]).max()
        tall = float(np.percentile(h[r], 80))
        level = np.ptp(np.percentile(y[r] + h[r], [25, 75])) < 0.45 * tall
        if tall > 0.038 * S and (len(r) < 4 or np.std(w[r]) < 0.06 * np.mean(w[r])):     # (a big title – not a row of ornaments)
            continue
        if level and x1 - x0 > 2.2 * tall and (len(r) >= 4 or len(r) >= 2 and x1 - x0 > 3.5 * tall):
            text[r] = True
            if len(r) >= 4 or x1 - x0 > 6 * tall:
                sizes.setdefault(int(main[r[0]]), []).append(tall)
    for i in ids:                                            # (a word on its own, as tall as the lines round it)
        s = sizes.get(int(main[i]))
        if s and h[i] < 0.04 * S and not text[i] and min(abs(math.log(h[i] / t)) for t in s) < 0.75:
            text[i] = True
    small = np.flatnonzero((h <= 0.02 * H) & (w <= 0.03 * W) & ~text)
    if text.any() and len(small):                            # dots, commas, marks close to a word
        t = np.flatnonzero(text)
        for i in small[small > 0]:
            near = (x[t] - 0.8 * h[t] < x[i] + w[i]) & (x[i] < x[t] + w[t] + 0.8 * h[t]) & \
                (y[t] - 0.5 * h[t] < y[i] + h[i]) & (y[i] < y[t] + 1.5 * h[t]) & (main[t] == main[i]) & (h[i] < h[t])
            text[i] |= bool(near.any())
    return text


def _loose(lk: Look, rest, words, read: bool, held) -> list[Part]:
    """The ornaments and lines: pieces of the same style that lie close together are one. `held`: where other parts lie on the
    page (a line that goes on behind one of them is one line)."""
    H, W, u = lk.H, lk.W, lk.unit
    n, lab, st = _comps(cv2.morphologyEx(_u8(rest), cv2.MORPH_CLOSE, K3))
    if n < 2:
        return []
    lab = np.where(rest, lab, 0)
    size = np.bincount(lab.ravel(), minlength=n)
    size[0] = 0
    classes = len(lk.lab)
    look = np.zeros((n, classes + 1), np.float32)
    np.add.at(look, (lab[rest], lk.cls[rest]), 1)
    main = look[:, 1:].argmax(axis=1) + 1
    deep = np.concatenate([[False], (lk.lab[:, 0] < 105)])
    ink_ = np.where(deep[main], 0, main)                     # (for reading: black, navy and their edges are one)
    gone = np.bincount(lab[words & rest], minlength=n) > 0.4 * np.maximum(1, size)
    x, y, w, h = (st[:, i].astype(int) for i in range(4))
    long_ = np.maximum(w, h)
    line = (np.minimum(w, h) <= max(5, 0.007 * W)) & (long_ > 0.05 * W) & (long_ > 6 * np.minimum(w, h))
    line[0] = False
    for i in np.flatnonzero(~line & (long_ > 0.1 * W) & (size < 0.012 * W * long_)):         # (a long line of a tilted page)
        if i and np.minimum(w, h)[i] < 0.2 * long_[i]:
            _c, (a, b), _t = cv2.minAreaRect(cv2.findNonZero(_u8(lab[y[i]:y[i] + h[i], x[i]:x[i] + w[i]] == i)))
            line[i] = min(a, b) <= max(5, 0.007 * W) and max(a, b) > 6 * min(a, b)
    parent = np.arange(n)

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def style(i, j) -> float:
        a, b = look[i], look[j]
        return float(np.dot(a, b) / max(1e-6, np.linalg.norm(a) * np.linalg.norm(b)))
    # a dividing line with stars, points and gaps: one after the other at the same height
    def straight(i) -> bool:                                 # (a rule that opens into points in the middle – not a word)
        if line[i]:
            return w[i] >= h[i]
        if w[i] <= 7 * h[i] or w[i] < 0.05 * W:
            return False
        m = lab[y[i]:y[i] + h[i], x[i]:x[i] + w[i]] == i
        mid = m[int(0.35 * h[i]):int(math.ceil(0.65 * h[i])) + 1].any(axis=0).mean()
        thick = m.sum(axis=0)
        return mid > 0.94 and min(np.median(thick[:w[i] // 5]), np.median(thick[-(w[i] // 5):])) < 0.4 * h[i]
    flat = [i for i in range(1, n) if w[i] > 0.05 * W and not gone[i] and straight(i)]
    lead = np.zeros(n, bool)
    for i in flat:
        if gone[i]:
            continue
        cy = y[i] + h[i] / 2
        lead[i] = True
        a, b = x[i], x[i] + w[i]
        grown = True
        while grown:
            grown = False
            for j in range(1, n):
                gap = max(x[j] - b, a - (x[j] + w[j]))
                away = 0.02 * abs(x[j] + w[j] / 2 - x[i] - w[i] / 2)               # (a page that lies a little askew)
                if j == i or root(j) == root(i) or size[j] < 8 or gone[j] or abs(y[j] + h[j] / 2 - cy) > max(2.5, 2.0 * u) + away or \
                        h[j] > 0.03 * H or style(i, j) < (0.6 if gap > -0.05 * W else 0.3):
                    continue
                if gap < (0.07 if j in flat else 0.028) * W:           # (its two halves, a star between them)
                    parent[root(j)] = root(i)
                    lead[j] = True
                    a, b, grown = min(a, x[j]), max(b, x[j] + w[j]), True
    # neighbours: pieces whose edges are closer than 2 g
    g = max(2, round(0.005 * W))
    lab[(size <= 0)[lab]] = 0
    d, idx = cv2.distanceTransformWithLabels(_u8(lab == 0), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    table = np.zeros(int(idx.max()) + 1, np.int32)
    table[idx[lab > 0]] = lab[lab > 0]
    own = table[idx]
    pairs: dict = {}
    for a, b, da, db in ((own[:, :-1], own[:, 1:], d[:, :-1], d[:, 1:]), (own[:-1], own[1:], d[:-1], d[1:])):
        m = (a != b) & (a > 0) & (b > 0) & (da + db <= 2 * g + 1)
        for i, j, s in zip(a[m].tolist(), b[m].tolist(), (da[m] + db[m]).tolist()):
            k = (i, j) if i < j else (j, i)
            if s < pairs.get(k, 1e9):
                pairs[k] = s
    if not read:
        t = _writing(st, ink_, H, W) & ~lead & ~line
        tall = float(np.percentile(h[t], 90)) if t.any() else 0.0
        near_: dict = {}
        for i, j in pairs:
            near_.setdefault(i, []).append(j)
            near_.setdefault(j, []).append(i)
        # what is taller than the lines of the text is a drawing, and so is a piece in its style close beside it
        drawn = ~t & ~lead & ~line & (h > 1.6 * tall) & (size > 0)
        drawn[0] = False
        todo = list(np.flatnonzero(drawn))
        while todo:
            i = todo.pop()
            for j in near_.get(i, ()):
                if not drawn[j] and not lead[j] and not line[j] and style(i, j) > (0.8 if t[j] else 0.55):
                    drawn[j] = True
                    todo.append(j)
        t &= ~drawn
        gone |= t
        if t.any() and not words.any():                      # (a page of text: pieces about as tall as its lines are text, too)
            gone |= (h <= 1.15 * tall) & (w < 3 * tall) & ~lead & ~line & ~drawn & np.isin(ink_, np.unique(ink_[t])) & \
                (h > 0.2 * tall)
    gone[0] = True
    lab = np.where(gone[lab], 0, lab)
    pairs = {k: s for k, s in pairs.items() if not gone[k[0]] and not gone[k[1]]}
    tiny = max(30, int(60 * u * u))
    for (i, j), s in sorted(pairs.items(), key=lambda p: p[1]):
        if lead[i] or lead[j] or line[i] or line[j]:
            if (lead[i] and lead[j]) or s > 2:
                continue
            if min(size[i], size[j]) > tiny:
                continue
        if s <= 2 * g and (style(i, j) > 0.55 or min(size[i], size[j]) < tiny and s <= g):
            parent[root(i)] = root(j)
    roots = np.array([root(i) for i in range(n)])
    out = []
    lab = roots[lab]
    n2 = np.bincount(lab.ravel(), minlength=n)
    for i in np.flatnonzero(n2 >= max(25, int(40 * u * u))):
        if i == 0:
            continue
        ids = np.flatnonzero((roots == i) & ~gone)
        x0, y0, x1, y1 = x[ids].min(), y[ids].min(), (x[ids] + w[ids]).max(), (y[ids] + h[ids]).max()
        if max(x1 - x0, y1 - y0) < 0.012 * W:
            continue
        m = np.zeros((H, W), bool)
        p = np.s_[max(0, y0 - 5):y1 + 5, max(0, x0 - 5):x1 + 5]
        m[p] = _soft(lk.ink[p], lk.clear[p], (lab[p] == i) & lk.clear[p])
        thin = min(x1 - x0, y1 - y0) <= max(6, 0.007 * W) and max(x1 - x0, y1 - y0) >= 5 * min(x1 - x0, y1 - y0)
        out.append(Part("line" if thin else "divider" if lead[ids].any() else "ornament", m))
    # a line that runs on behind something is one line
    ls = sorted((p for p in out if p.kind == "line" and p.box[2] - p.box[0] > p.box[3] - p.box[1]), key=lambda p: p.box[0])
    for a in ls:
        for b in ls:
            if a is b or a not in out or b not in out or b.box[0] < a.box[2] or abs(a.box[1] - b.box[1]) > 4 * u + 1 or \
                    abs(a.box[3] - b.box[3]) > 4 * u + 1:
                continue
            between = held[min(a.box[1], b.box[1]):max(a.box[3], b.box[3]), a.box[2]:b.box[0]]
            if not between.size or between.any(axis=0).mean() < 0.7:
                continue
            out.remove(b)
            box = a.box
            a.__init__("line", a.mask | b.mask)
            a.gap = (box[2], b.box[0])
    return out


# ------------------------------------------------------------------ what lies behind something else
class Fill:
    """A stretch of a part that something else hides, drawn on with its own pattern: `rgb` and how solid it is (`alpha`, 0–255) in
    `box`. `by`: the numbers of the parts that hide it. `open`: it also shows in the clear paper round what hid it."""

    def __init__(self, box, rgb, alpha, open_: bool):
        self.box, self.rgb, self.alpha, self.open = box, rgb, alpha, open_
        self.by: tuple = ()


def _repeat(s) -> float:
    """After how many columns the pattern of a strip comes again, to a fraction of a pixel (0: it is the same all along; < 0: no
    pattern that comes again)."""
    s = s.astype(np.float32)
    n = s.shape[1]
    flat = s - s.mean(axis=1, keepdims=True)
    base = float(np.abs(flat).mean())
    if base < 5.0:
        return 0.0
    if n < 14:
        return -1.0
    top = min(n // 2, 400)
    err = np.array([np.inf] * 4 + [float(np.abs(s[:, p:] - s[:, :-p]).mean()) for p in range(4, top)])
    best = float(err[4:].min())
    if best > 0.8 * base:
        return -1.0
    p = next((p for p in range(5, top - 1) if err[p] <= err[p - 1] and err[p] <= err[p + 1] and err[p] < best + 0.12 * base),
             int(np.argmin(err)))
    k = max(1, (n - 8) // p - 1)                             # (many repeats further on tell the length exactly)
    far = int(round(p * k))
    if k > 1:
        cand = [q for q in range(far - k, far + k + 1) if 4 < q < n - 6]
        if cand:
            e = [float(np.abs(s[:, q:] - s[:, :-q]).mean()) for q in cand]
            i = int(np.argmin(e))
            if e[i] < 0.95 * base:
                return cand[i] / k
    return float(p)


def _at(s, cols):
    """A strip read at these (fractional) columns."""
    c = np.clip(cols, 0, s.shape[1] - 1).astype(np.float32)
    return cv2.remap(s.astype(np.float32), np.repeat(c[None], s.shape[0], 0),
                     np.repeat(np.arange(s.shape[0], dtype=np.float32)[:, None], len(c), 1), cv2.INTER_LINEAR)


def _same_piece(s, at_end: bool):
    """The stretch of a strip next to the gap that is one and the same (a red piece ends, a blue one begins)."""
    if s.shape[1] < 40:
        return s
    col = cv2.blur(s.mean(axis=0)[None].astype(np.float32), (35, 1))[0]      # (wider than one star of the pattern)
    ref = np.median(col[-48:] if at_end else col[:48], axis=0)
    k = np.flatnonzero(np.abs(col - ref).max(axis=1) > 45)
    if not len(k):
        return s
    return s[:, k[-1] + 20:] if at_end else s[:, :max(0, k[0] - 20)]


def _calm(L, R):
    """Without what only lies on one of the two stretches (a mark on the paper, a shadow): it would be drawn again and again."""
    def even(s):
        return cv2.blur(s.mean(axis=0)[None].astype(np.float32), (min(33, 2 * (s.shape[1] // 4) + 1), 1))[0]
    if L is None or R is None or min(L.shape[1], R.shape[1]) < 30:
        return L, R
    l_, r_ = even(L), even(R)
    if np.abs(np.median(l_, axis=0) - np.median(r_, axis=0)).max() > 45:
        return L, R                                          # (two colours meet behind it)
    ref = np.minimum(np.median(l_, axis=0), np.median(r_, axis=0)) if l_.mean() + r_.mean() < 300 else np.median(np.concatenate([l_, r_]), axis=0)
    bl, br = np.flatnonzero(np.abs(l_ - ref).max(axis=1) > 16), np.flatnonzero(np.abs(r_ - ref).max(axis=1) > 16)
    L2 = L[:, bl[-1] + 8:] if len(bl) else L
    R2 = R[:, :max(0, br[0] - 8)] if len(br) else R
    if L2.shape[1] < 24 <= R2.shape[1]:
        L2 = None
    elif R2.shape[1] < 24 <= L2.shape[1]:
        R2 = None
    elif max(L2.shape[1], R2.shape[1]) < 24:
        return L, R
    return L2, R2


def _go_on(strip, a: int, z: int, lo: int = 0, hi: int | None = None):
    """The columns a … z of a strip, drawn on from both sides in its own pattern (None: too little of it to be seen)."""
    G, hi = z - a, strip.shape[1] if hi is None else hi
    L = _same_piece(strip[:, max(lo, a - 420):a], True) if a > lo + 12 else None
    R = _same_piece(strip[:, z:min(hi, z + 420)], False) if z < hi - 12 else None
    L, R = _calm(L, R)
    L = L if L is not None and L.shape[1] >= 8 else None
    R = R if R is not None and R.shape[1] >= 8 else None
    if L is None and R is None:
        return None
    i = np.arange(G, dtype=np.float32)

    def one(s, at_end):
        n, p = s.shape[1], _repeat(s)
        j = i if at_end else G - 1 - i
        if p > 0 and n >= p + 2:
            k = np.mod(j, p)
            return _at(s, n - p + k if at_end else p - 1 - k), p
        if p == 0:
            mid = np.median(s, axis=1, keepdims=True)
            return np.repeat(mid, G, axis=1), 0.0
        k = np.mod(j, 2 * n)                                 # (no pattern: mirrored, so nothing jumps)
        k = np.where(k < n, k, 2 * n - 1 - k)
        return _at(s, n - 1 - k if at_end else k), -1.0
    if L is None or R is None:
        return one(L, True)[0] if R is None else one(R, False)[0]
    (fl, pl), (fr, pr) = one(L, True), one(R, False)
    alike = np.abs(L.mean(axis=(0, 1)) - R.mean(axis=(0, 1))).max() < 25
    if alike and pl > 0 and pr > 0 and abs(pl - pr) < 0.12 * pl:
        # the same pattern on both sides: its steps are made a hair longer or shorter, so that they meet without a jump
        p = (pl + pr) / 2
        n = L.shape[1]
        m = min(int(p) + 1, R.shape[1])
        shifts = np.arange(0, p, 0.5)
        e = [float(np.abs(_at(L, n - p + np.mod(s + np.arange(m), p)) - R[:, :m]).mean()) for s in shifts]
        rest = float(shifts[int(np.argmin(e))])
        steps = round((G - rest) / p)
        if steps >= 1 or rest > 2:
            q = G / (steps + rest / p) if steps + rest / p > 0.3 else p
            if abs(q - p) < 0.2 * p:
                k = np.mod(i * (p / q), p)
                fl = _at(L, n - p + k)
                m = min(int(p), R.shape[1], n)
                fr = fl
    m0, m1 = int(0.3 * G), max(int(0.3 * G) + 1, int(0.7 * G))
    diff = cv2.blur(np.abs(fl - fr).mean(axis=(0, 2))[None].astype(np.float32), (5, 1))[0]
    seam = m0 + int(np.argmin(diff[m0:m1] + 0.02 * np.abs(np.arange(m0, m1) - G / 2)))
    t = np.clip((i - seam) / 3.0 + 0.5, 0, 1)[None, :, None]
    return fl * (1 - t) + fr * t


GLOW = 6                         # so many pixels beside a line its pale rim is looked for


def _glow(lk: Look, b: Border, s: int, tr: Track, a0: int, z0: int, d, along, shape):
    """The pale rim a scan (or its sharpening) has beside a line, for the stretch that is drawn on: how much lighter than the paper each
    pixel is, and how much darker. Without it the drawn stretch shows as a step in the paper beside it. None: there is no such rim."""
    H, W = lk.H, lk.W
    p, q = tr.sides[s]
    dd = np.arange(p - GLOW, q + GLOW, dtype=np.float32)
    sides, ends_ = [], []
    beside = (dd < p - 2) | (dd > q + 1)                     # (not the line's own soft edge)
    for cols in (np.flatnonzero(tr.seen[s][max(0, a0 - 80):a0]) + max(0, a0 - 80), np.flatnonzero(tr.seen[s][z0:z0 + 80]) + z0):
        if len(cols) < 20:
            sides.append(None)
            ends_.append(None)
            continue
        dm, tm = np.meshgrid(dd, cols.astype(np.float32), indexing="ij")
        x, y = (v.astype(np.float32) for v in _side_xy(b, H, W, s, dm, tm))
        more = [cv2.remap(m, x, y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE) for m in (lk.rgb.astype(np.float32), lk.paper[0].astype(np.float32))]
        off = more[0] - more[1]
        sides.append(np.maximum(0, np.median(off, axis=1)))
        last = np.argsort(np.abs(cols - (a0 if cols[0] < a0 else z0)))[:12]
        ends_.append(np.clip(np.median(off[:, last], axis=1), -25, 25) * beside[:, None])
    if sides[0] is None and sides[1] is None:
        return None
    left, right = (v if v is not None else sides[1 - i] for i, v in enumerate(sides))
    shade = [None if v is None else np.where(beside[:, None], v - sides[i], 0) for i, v in enumerate(ends_)]
    if max(left.max(), right.max(), *(np.abs(v).max() for v in shade if v is not None)) < 2.0:
        return None
    k = np.clip((along - a0) / max(1.0, z0 - a0), 0, 1)
    i = np.clip(d - dd[0], 0, len(dd) - 1.001)
    n = i.astype(int)
    f = (i - n)[:, :, None]
    far = np.maximum(np.maximum(p - dd, dd - (q - 1)), 0)
    mine = np.ones(len(dd), np.float32)                      # (between two lines each has the rim on its own side)
    for o in b.tracks:
        if o is not tr and o.sides[s] is not None:
            p2, q2 = o.sides[s]
            other = np.maximum(np.maximum(p2 - dd, dd - (q2 - 1)), 0)
            mine[(other < far) | (other == far) & (p2 < p)] = 0
    left, right = left * mine[:, None], right * mine[:, None]
    one, two = (v[n] * (1 - f) + v[n + 1] * f for v in (left, right))
    fade = np.clip((d - (p - GLOW)) / 2.0, 0, 1) * np.clip((q + GLOW - 1 - d) / 2.0, 0, 1) * ((along >= a0) & (along <= z0))
    out = one * (1 - k[:, :, None]) + two * k[:, :, None]
    # what the scan's paper looks like right at the old end (a shadow of the seal, dirt) fades out from there, it doesn't stop at the cut
    for v, away in zip(shade, (along - a0, z0 - along)):
        if v is not None:
            v = v * mine[:, None]
            out = out + (v[n] * (1 - f) + v[n + 1] * f) * np.exp(-np.maximum(0, away) / 25.0)[:, :, None]
    out = (out * fade[:, :, None]).reshape(*shape, 3)
    return tuple(np.clip(v + 0.5, 0, 255).astype(np.uint8) for v in (out, -out))


def _border_fills(lk: Look, b: Border, lying) -> list[Fill]:
    """The stretches of the border that seals and boxes hide."""
    H, W = lk.H, lk.W
    out = []
    img = lk.rgb.astype(np.float32)
    for tr in b.tracks:
        for s in range(4):
            if tr.sides[s] is None or tr.seen[s] is None or not tr.seen[s].any():
                continue
            seen, L = tr.seen[s], len(tr.seen[s])
            p, q = tr.sides[s]
            e = GLOW
            over = _covered(b, lying, s, p, q, L)
            lo, hi = (b.rect[1], b.rect[3]) if s in (0, 2) else (b.rect[0], b.rect[2])
            deep = p - (b.rect[0], b.rect[1], W - b.rect[2], H - b.rect[3])[s]
            lo, hi = lo + deep, hi - deep
            corner = max(x[1] - x[0] for x in tr.sides if x is not None) + 3          # (the corners have a look of their own)
            for a, z in _runs(~seen):
                a, z = max(a, lo), min(z, hi)
                if z - a < 4 or over[a:z].mean() < 0.4:
                    continue
                wide = q - p
                a0, z0 = max(lo, a - (3 if tr.thin else wide + 3)), min(hi, z + (3 if tr.thin else wide + 3))
                for e_ in b.ends:                            # (a slanted end: from where its first row stops)
                    if e_.side == s and e_.track is tr:
                        t_ = e_.at(np.arange(p, q, dtype=np.float32))
                        if e_.way == 0 and a - 4 * wide - 16 < t_.min() < z:
                            a0 = max(lo, min(a0, int(t_.min()) - 3))
                        elif e_.way == 1 and a < t_.max() < z + 4 * wide + 16:
                            z0 = min(hi, max(z0, int(t_.max()) + 4))
                d, t = np.meshgrid(np.arange(p - e, q + e, dtype=np.float32), np.arange(L, dtype=np.float32), indexing="ij")
                U, V = (d, t) if s == 0 else (t, d) if s == 1 else (W - 1 - d, t) if s == 2 else (t, H - 1 - d)
                X, Y = b.page(U, V)
                strip = cv2.remap(img, X.astype(np.float32), Y.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                g = GLOW - 3                                 # (its pattern is looked for in the line itself, not in the paper beside it)
                new = _go_on(strip[g:-g], a0, z0, lo + corner, hi - corner)
                if new is None:
                    continue
                new = np.pad(new, ((g, g), (0, 0), (0, 0)), mode="edge")
                # back onto the page
                c = np.array([b.page(u_, v_) for u_, v_ in zip(U[[0, 0, -1, -1], [a0, z0 - 1, a0, z0 - 1]], V[[0, 0, -1, -1], [a0, z0 - 1, a0, z0 - 1]])])
                x0, y0 = np.floor(c.min(axis=0)).astype(int) - 1
                x1, y1 = np.ceil(c.max(axis=0)).astype(int) + 2
                x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
                D = _depths(b, H, W, y0, y1, x0, x1)
                along = D[1] if s in (0, 2) else D[0]
                mx, my = (along - a0).astype(np.float32), (D[s] - (p - e)).astype(np.float32)
                rgb = cv2.remap(new.astype(np.float32), mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                inside = (D[s] > p - 1.6) & (D[s] < q + 0.6) & (along >= a0 - 0.5) & (along <= z0 - 0.5)
                paper = lk.paper[0][y0:y1, x0:x1]
                off = np.abs(rgb - paper).max(axis=2)
                alpha = np.clip(off / max(30.0, 0.5 * float(np.percentile(off[inside], 80)) if inside.any() else 30.0), 0, 1)
                if not tr.thin:                              # (a band is solid, its stars too)
                    alpha = np.where((D[s] > p + 0.6) & (D[s] < q - 1.6), 1.0, alpha)
                alpha = np.where(inside, alpha, 0)
                rgb = paper + (rgb - paper) / np.maximum(alpha, 0.15)[:, :, None]
                f = Fill((x0, y0, x1, y1), np.clip(rgb + 0.5, 0, 255).astype(np.uint8), (alpha * 255 + 0.5).astype(np.uint8), True)
                f.where = (lying[y0:y1, x0:x1] & inside)
                f.glow = _glow(lk, b, s, tr, a0, z0, D[s], along, (y1 - y0, x1 - x0))
                out.append(f)
    return out


def _wobble(diff, hid, look, at, T, mx, my) -> tuple:
    """Where the lines of a ring really run: (their radii, f(direction) -> how much further out each is there)."""
    seen = cv2.remap(diff, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR)
    shut = cv2.remap(hid, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_NEAREST, borderValue=1) > 0
    power = cv2.GaussianBlur(np.abs(look).max(axis=1)[None], (0, 0), 3)[0]
    q, reach = 20, 16                                        # (quarter pixels: the piece of a line compared, how far it may lie off)
    peaks = [i for i in range(q + reach, len(at) - q - reach) if power[i] > 14 and power[i] == power[max(0, i - 12):i + 13].max()]
    peaks = [i for k, i in enumerate(peaks) if not k or i - peaks[k - 1] > 6]

    def waves(t):
        return np.stack([np.ones_like(t), np.cos(t), np.sin(t), np.cos(2 * t), np.sin(2 * t), np.cos(3 * t), np.sin(3 * t)], axis=-1)
    radii, fits = [], []
    for i in peaks:
        want = look[i - q:i + q + 1]
        cost = np.stack([np.abs(seen[:, i - q + s:i + q + 1 + s] - want).mean(axis=(1, 2)) for s in range(-reach, reach + 1)], axis=1)
        best = cost.argmin(axis=1)
        clear = ~shut[:, i - q - 6:i + q + 7].any(axis=1) & (np.abs(best - reach) < reach) & (cost.min(axis=1) < 0.45 * np.abs(want).mean() + 3)
        if clear.sum() < 0.3 * len(T):
            continue
        t, d = T[clear], (best[clear] - reach) * 0.25
        A = waves(t)
        ok = np.ones(len(t), bool)
        for _ in range(4):
            c = np.linalg.solve(A[ok].T @ A[ok] + 0.02 * len(t) * np.diag([0, 0.05, 0.05, 0.3, 0.3, 1, 1]), A[ok].T @ d[ok])
            off = np.abs(A @ c - d)
            ok = off < max(0.6, 2.5 * np.median(off))
        radii.append(float(at[i]))
        fits.append(c)
    fits = np.array(fits)
    return radii, lambda t: waves(np.float64(t)) @ fits.T


def _ring_fills(lk: Look, ring: Part, over) -> list[Fill]:
    """The circles of a ring, drawn on where a ribbon or a drawing hides them: what the ring looks like from its middle outwards,
    the same all the way round. (Its letters and stars there can't be known: paper.)"""
    cx, cy, ri, ro = ring.circles
    x0, y0, x1, y1 = max(0, int(cx - ro - 4)), max(0, int(cy - ro - 4)), min(lk.W, int(cx + ro + 5)), min(lk.H, int(cy + ro + 5))
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    R = np.hypot(xx - cx, yy - cy)
    hid = _grow(over[y0:y1, x0:x1], 3)
    pad = cv2.copyMakeBorder(_u8(hid), 12, 12, 12, 12, cv2.BORDER_CONSTANT)          # (no notch in a line between two tufts of a mane)
    hid |= cv2.morphologyEx(pad, cv2.MORPH_CLOSE, _disk(9))[12:-12, 12:-12] > 0
    # which directions show the whole ring
    n = max(90, int(2 * math.pi * ro / 2))
    at = np.arange(ri - 3, ro + 3.01, 0.25, np.float32)
    T = np.linspace(0, 2 * math.pi, n, endpoint=False, dtype=np.float32)
    mx, my = np.cos(T)[:, None] * at[None] + cx - x0, np.sin(T)[:, None] * at[None] + cy - y0
    free = cv2.remap(_u8(_grow(hid, 3)), mx.astype(np.float32), my.astype(np.float32), cv2.INTER_NEAREST, borderValue=1).max(axis=1) == 0
    if free.sum() < 0.12 * n:
        return []
    diff = lk.rgb[y0:y1, x0:x1].astype(np.float32) - lk.paper[0][y0:y1, x0:x1]
    look = cv2.remap(diff, mx[free].astype(np.float32), my[free].astype(np.float32), cv2.INTER_LINEAR)
    # no drawn circle is quite round: how far each of its lines lies from the middle, in every direction it is seen
    r_, shift = _wobble(diff, _u8(_grow(hid, 1)), np.median(look, axis=0), at, T, mx, my)
    if len(r_):
        push = np.stack([np.interp(at, r_, shift(t)) for t in T]).astype(np.float32)
        mx2 = mx + np.cos(T)[:, None] * push
        my2 = my + np.sin(T)[:, None] * push
        look = cv2.remap(diff, mx2[free].astype(np.float32), my2[free].astype(np.float32), cv2.INTER_LINEAR)
        turn = (np.arctan2(yy - cy, xx - cx) % (2 * math.pi)) / (2 * math.pi) * n
        a = np.clip((R - at[0]) / 0.25, 0, len(at) - 1).astype(np.float32)
        R = R - cv2.remap(np.vstack([push, push[:1]]), a, turn.astype(np.float32), cv2.INTER_LINEAR)
    here = np.percentile(np.abs(look).max(axis=2), 5, axis=0)   # (a letter is only here and there: no circle)
    look = np.median(look, axis=0)
    strong = np.where(here > 9, np.abs(look).max(axis=1), 0)
    look[strong < 10] = 0
    strong[strong < 10] = 0
    solid = np.clip(strong / np.maximum(1.0, 0.85 * cv2.dilate(strong.astype(np.float32)[None], np.ones((1, 13), np.uint8))[0]), 0, 1)
    zone = (R > ri - 2.5) & (R < ro + 2.5)
    k = np.clip((R - at[0]) / 0.25, 0, len(at) - 1.001)
    i = k.astype(int)
    f = (k - i)[:, :, None]
    new = look[i] * (1 - f) + look[i + 1] * f
    alpha = np.where(zone, solid[i] * (1 - f[:, :, 0]) + solid[i + 1] * f[:, :, 0], 0)
    rgb = lk.paper[0][y0:y1, x0:x1] + new / np.maximum(alpha, 0.15)[:, :, None]
    out = Fill((x0, y0, x1, y1), np.clip(rgb + 0.5, 0, 255).astype(np.uint8), (np.where(hid, alpha, 0) * 255 + 0.5).astype(np.uint8), False)
    out.where = hid & zone
    # what stands beside its inner line where the drawing touches it is the drawing's
    near = _grow(over[y0:y1, x0:x1], 9)
    out.not_its = near & (alpha < 0.12) & (R < ri + 4) & (R > ri - 14)
    return [out]


# ------------------------------------------------------------------ plain shapes that lie on each other
def _pile(lk: Look, m):
    """31 Dec 2026 (the owner: "intelligent to understand which layer comes after which, which one is above or below"): coloured
    shapes that partly hide each other – a card on a card, a disc between two – told apart, the lowest first: [(its pixels, its colour,
    what of it lies behind the others, that stretch's pixels)]. The one whose outline goes on unbroken where two meet lies above; the one
    that has a piece missing there lies below. None: it is one thing (a drawing, a photo, a flag – nothing shows an order)."""
    ys, xs = np.nonzero(m)
    p = 8
    x0, y0, x1, y1 = max(0, xs.min() - p), max(0, ys.min() - p), min(lk.W, xs.max() + 1 + p), min(lk.H, ys.max() + 1 + p)
    at = np.s_[y0:y1, x0:x1]
    m = m[at]
    f = max(1, round(max(m.shape) / 700))                    # (the order is worked out on a smaller copy)
    h, w = m.shape[0] // f, m.shape[1] // f
    if min(h, w) < 40:
        return None
    rgb = cv2.resize(lk.soft[at], (w, h), interpolation=cv2.INTER_AREA)
    s = cv2.resize(_u8(m) * 255, (w, h), interpolation=cv2.INTER_AREA) > 127
    s = _filled(s)
    area = int(s.sum())
    calm = cv2.GaussianBlur(rgb, (0, 0), 0.8)
    edge = cv2.morphologyEx(calm, cv2.MORPH_GRADIENT, K3).max(axis=2) > 16
    core = cv2.morphologyEx(_u8(s & ~edge), cv2.MORPH_OPEN, K3)
    n, lab, st = _comps(core, 4)
    big = [i for i in range(1, n) if st[i, 4] > 0.03 * area]
    if not 2 <= len(big) <= 7 or sum(st[i, 4] for i in big) < 0.8 * area:
        return None
    seed = np.zeros(s.shape, np.uint8)
    for k, i in enumerate(big, 1):
        seed[lab == i] = k
    who = np.where(s, _spread_labels(seed), 0)
    face = [who == k for k in range(1, len(big) + 1)]
    colour = [np.median(rgb[lab == i], axis=0) for i in big]
    main = [lab == i for i in big]
    # what is drawn wholly on another one belongs to it
    k = 0
    while k < len(face):
        rim = _grow(face[k], 2) & ~face[k]
        by = [(int((rim & g).sum()), j) for j, g in enumerate(face) if j != k]
        most, j = max(by, default=(0, 0))
        if by and most > 0.97 * max(1, rim.sum()):
            face[j] |= face[k]
            for a in (face, colour, main):
                del a[k]
            k = 0
            continue
        k += 1
    n = len(face)
    if n < 2:
        return None
    # each as it would be with nothing on it
    whole = [_unhidden(g, s & ~g, s) for g in face]
    if any(w_ is None for w_ in whole):
        return None                                          # (no plain shape)
    below: list[set] = [set() for _ in range(n)]             # who lies under it
    met = 0
    for i in range(n):
        for j in range(i + 1, n):
            if (_grow(face[i], 2) & face[j]).sum() < 6:
                continue
            least = min(face[i].sum(), face[j].sum())
            a, b = int((whole[i] & face[j]).sum()), int((whole[j] & face[i]).sum())
            if max(a, b) < 0.012 * least or max(a, b) < 3 * min(a, b):
                return None                                  # (side by side: nothing says which is higher)
            below[j if a > b else i].add(i if a > b else j)
            met += 1
    if not met:
        return None
    order: list = []
    while len(order) < n:
        nxt = [k for k in range(n) if k not in order and below[k] <= set(order)]
        if not nxt:
            return None                                      # (each on the other in a round: woven, no pile)
        order.append(max(nxt, key=lambda k: face[k].sum()))
    # at full size: the edges by the colours themselves
    seed = np.zeros(m.shape, np.uint8)
    inner = np.zeros(s.shape, np.uint8)
    for rank, k in enumerate(order, 1):
        inner[cv2.erode(_u8(face[k]), np.ones((5, 5), np.uint8)) > 0] = rank
    seed = cv2.resize(inner, (m.shape[1], m.shape[0]), interpolation=cv2.INTER_NEAREST)
    seed[~m] = 0
    who = _sharp(lk.soft[at], seed, m)
    got = []
    for rank, k in enumerate(order, 1):
        mine = who == rank
        full = np.zeros((lk.H, lk.W), bool)
        full[at] = mine
        over = np.zeros(m.shape, bool)
        for r2 in range(rank + 1, n + 1):
            over |= who == r2
        even = cv2.medianBlur(_u8(mine), 11) > 0                # (its straight edges without the single pixels the noise added)
        goes = _unhidden(even, over | mine & ~even, m) if over.any() else mine
        if goes is None:
            goes = cv2.resize(_u8(whole[k]) * 255, (m.shape[1], m.shape[0]), interpolation=cv2.INTER_LINEAR) > 127
        hid = goes & _grow(over, 3) & (over | mine) if (goes & over).any() else np.zeros(m.shape, bool)
        fill = None
        if (hid & over).sum() > 20:
            even = cv2.resize(_u8(main[k]), (m.shape[1], m.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
            fill = _behind(lk, at, even & mine & ~_grow(over, 4), m & ~mine, over, goes, hid)
        got.append((full, colour[k], fill))
    return got


def _unhidden(g, others, all_of):
    """A plain shape as it would be with nothing on it: its bays filled, a round one round again, what is missing on one side as it is on
    the other – only where another shape (`others`) hides it. None: it is no plain shape."""
    size = int(g.sum())
    h, w = g.shape
    cs, _h = cv2.findContours(_u8(g), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        return None
    pts = max(cs, key=len)
    hull = np.zeros(g.shape, np.uint8)
    cv2.fillPoly(hull, [cv2.convexHull(pts)], 1)
    hull = hull > 0
    if (hull & ~all_of).sum() > 0.06 * size:
        return None
    out = g | hull & others
    q = pts[:, 0]
    alone = ~_grow(others, 3)[q[:, 1], q[:, 0]]
    if alone.sum() > 40:
        one = _circle_of(q[alone].astype(np.float64))
        if one is not None and one[3] > 0.8:
            yy, xx = np.mgrid[0:h, 0:w]
            disc = np.hypot(xx - one[0], yy - one[1]) <= one[2]
            if (g & ~disc).sum() < 0.03 * size and (disc & ~all_of).sum() < 0.02 * size:
                return out | disc & others
    x, y, bw, bh = cv2.boundingRect(pts)
    cut = np.s_[y:y + bh, x:x + bw]
    for turn in (np.s_[:, ::-1], np.s_[::-1, :], np.s_[::-1, ::-1]):
        like = g[cut][turn]
        if (like & ~all_of[cut]).sum() < 0.015 * size:
            out[cut] |= like & others[cut]
    return out


def _behind(lk: Look, at, own, near, over, goes, hid) -> Fill:
    """The stretch `hid` of a plain shape (it would reach as far as `goes`), its own run of colour carried on, and its edge as soft as the
    edge that can be seen: how much of the ink the pixels 1, 2, 3 … deep in it hold is measured there (a step of one pixel in a straight
    edge is seen at once). `near`: the other shapes, `over`: those above it."""
    rgb, paper = lk.rgb[at], lk.paper[0][at].astype(np.float32)
    yy, xx = np.nonzero(hid)
    c = np.s_[yy.min():yy.max() + 1, xx.min():xx.max() + 1]
    d = cv2.distanceTransform(cv2.copyMakeBorder(_u8(goes), 1, 1, 1, 1, cv2.BORDER_CONSTANT), cv2.DIST_L2, 5)
    slope = cv2.GaussianBlur(d, (0, 0), 1.5)
    side = np.arctan2(cv2.Sobel(slope, cv2.CV_32F, 0, 1), cv2.Sobel(slope, cv2.CV_32F, 1, 0))[1:-1, 1:-1]
    side = np.round(side / (math.pi / 4)).astype(int) % 8        # (each side by itself: a scan's lines don't lie on whole pixels)
    deep = np.minimum(np.round(d[1:-1, 1:-1]), 6).astype(int)
    seen = goes & (deep < 6) & ~_grow(over, 5) & ~_grow(near, 3)
    run = _run_on(rgb, own, np.s_[0:goes.shape[0], 0:goes.shape[1]])
    ink = run[seen].astype(np.float32) - paper[seen]
    share = ((rgb[seen] - paper[seen]) * ink).sum(axis=1) / np.maximum(1.0, (ink * ink).sum(axis=1))
    much = np.ones((8, 7))
    for k in range(1, 6):
        every = share[deep[seen] == k]
        for w in range(8):
            one = share[(deep[seen] == k) & (side[seen] == w)]
            one = one if len(one) > 15 else every
            if len(one) > 15:
                much[w, k] = float(np.clip(np.median(one), 0, 1))
    much[:, 0] = 0
    much = np.where(much > 0.97, 1, np.where(much < 0.03, 0, much))
    x0, y0 = at[1].start, at[0].start
    f = Fill((x0 + int(xx.min()), y0 + int(yy.min()), x0 + int(xx.max()) + 1, y0 + int(yy.max()) + 1), run[c].copy(),
             (np.where(hid, much[side, deep], 0)[c] * 255 + 0.5).astype(np.uint8), False)
    f.where = hid[c] & over[c]
    return f


def _goes_on_behind(lk: Look, parts: list) -> None:
    """Two pieces of one colour on both sides of a seal, whose edges run on into each other behind it, are one thing under the seal (a
    flat ribbon the seal is set on)."""
    for ring in [p for p in parts if p.kind == "ring" and p.body is not None]:
        near = _grow(ring.body, 4)
        side = [p for p in parts if p.kind == "picture" and p.group != ring.group and (near & p.body).any() and (p.body & ring.body).sum() < 0.05 * p.body.sum()]
        for i, a in enumerate(side):
            for b in side[i + 1:]:
                if a not in parts or b not in parts:
                    continue
                pa, pb = (lk.rgb[q.mask & lk.clear].astype(np.float32) for q in (a, b))
                if not len(pa) or not len(pb) or np.abs(np.median(pa, axis=0) - np.median(pb, axis=0)).max() > 22 or \
                        max(pa.std(axis=0).max(), pb.std(axis=0).max()) > 40:
                    continue
                pts = cv2.findNonZero(_u8(a.body | b.body))
                mine = a.body | b.body
                even = cv2.medianBlur(_u8(mine), 11)
                pts = cv2.findNonZero(even) if even.any() else pts
                hull = np.zeros((lk.H, lk.W), np.uint8)
                cv2.fillPoly(hull, [cv2.convexHull(pts)], 1)
                gone = (hull > 0) & ~mine
                if (gone & ~near).sum() > 0.16 * mine.sum() or (gone & ring.body).sum() < 0.05 * ring.body.sum():
                    continue
                one = Part("ribbon", a.mask | b.mask, mine, ring.z - 0.5)
                one.group = ring.group
                for q in [q for q in parts if q.group is not None and q.group in (a.group, b.group) and q is not a and q is not b]:
                    q.group = ring.group
                hid = _grow(gone & near, 3) & (hull > 0)
                x0, y0, w_, h_ = cv2.boundingRect(cv2.findNonZero(_u8(hid | mine)))
                at = np.s_[y0:y0 + h_, x0:x0 + w_]
                even = cv2.erode(_u8(mine), np.ones((9, 9), np.uint8)) > 0
                f = _behind(lk, at, even[at], ring.body[at], ring.body[at], hull[at] > 0, hid[at])
                one.behind = f
                parts[parts.index(a)] = one
                parts.remove(b)


def _sharp(rgb, seed, room):
    """Every pixel of `room` to one of the seeds, the border between two where the colour turns (a watershed)."""
    mark = seed.astype(np.int32)
    mark[~_grow(room, 2)] = 255
    mark = cv2.watershed(np.ascontiguousarray(rgb), mark)
    mark = np.where((mark < 1) | (mark == 255), 0, mark).astype(np.uint8)
    return np.where(room, _spread_labels(np.where(room, mark, 0).astype(np.uint8)), 0)


def _run_on(rgb, own, at):
    """The colour of a shape where it can't be seen: its own run of colour, carried on (even, or from one shade to another)."""
    ys, xs = np.nonzero(own)
    pick = np.linspace(0, len(ys) - 1, min(len(ys), 20000)).astype(int)
    ys, xs = ys[pick], xs[pick]
    px = rgb[ys, xs].astype(np.float64)
    cy, cx, k = ys.mean(), xs.mean(), 1.0 / max(own.shape)

    def terms(y, x):
        u, v = (x - cx) * k, (y - cy) * k
        return np.stack([np.ones_like(u), u, v], axis=-1)
    A = terms(ys, xs)
    way, *_ = np.linalg.lstsq(A, px, rcond=None)
    Y, X = np.mgrid[at[0], at[1]]
    out = terms(Y.astype(np.float64), X.astype(np.float64)) @ way
    lo, hi = np.percentile(px, 1, axis=0) - 6, np.percentile(px, 99, axis=0) + 6
    return np.clip(np.clip(out, lo, hi) + 0.5, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------ 5. names and groups
def _colour_word(rgb) -> str:
    r, g, b = (float(v) for v in rgb)
    top, low = max(r, g, b), min(r, g, b)
    if top - low < 26 or top < 45:
        return "Black" if top < 90 else "Grey"
    h = cv2.cvtColor(np.uint8([[[r, g, b]]]), cv2.COLOR_RGB2HSV)[0, 0]
    hue = int(h[0]) * 2
    if hue < 14 or hue >= 335:
        return "Red"
    if hue < 28:
        return "Red" if top < 130 else "Orange"
    if hue < 56:
        return "Gold" if top > 125 else "Brown"
    if hue < 70:
        return "Yellow"
    if hue < 165:
        return "Green"
    if hue < 258:
        return "Blue"
    return "Purple" if hue < 300 else "Pink"


def _ink_word(lk: Look, p: Part) -> str:
    m = p.mask[p.cut] & lk.clear[p.cut]
    if not m.any():
        return ""
    px = lk.rgb[p.cut][m]
    lum = px.astype(int).sum(axis=1)
    return _colour_word(np.median(px[lum <= np.percentile(lum, 60)], axis=0))


def _mirrored(a: Part, b: Part, W: int, H: int) -> bool:
    """Two parts that are each other's mirror image, side by side."""
    (ax0, ay0, ax1, ay1), (bx0, by0, bx1, by1) = a.box, b.box
    wa, ha, wb, hb = ax1 - ax0, ay1 - ay0, bx1 - bx0, by1 - by0
    if not 0.8 < wa / wb < 1.25 or not 0.8 < ha / hb < 1.25 or abs((ay0 + ay1) - (by0 + by1)) / 2 > 0.012 * H + 0.1 * ha or \
            (ax0 + ax1) / 2 > (bx0 + bx1) / 2 - 0.6 * wa:
        return False
    s = (64, 64)
    ma = cv2.resize(_u8(a.mask[a.cut]) * 255, s, interpolation=cv2.INTER_AREA).astype(np.float32)
    mb = cv2.resize(_u8(b.mask[b.cut])[:, ::-1] * 255, s, interpolation=cv2.INTER_AREA).astype(np.float32)
    ma, mb = cv2.GaussianBlur(ma, (0, 0), 2), cv2.GaussianBlur(mb, (0, 0), 2)
    ma, mb = ma - ma.mean(), mb - mb.mean()
    return float((ma * mb).sum() / max(1e-6, math.sqrt(float((ma ** 2).sum() * (mb ** 2).sum())))) > 0.55


def _gap(a, b) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0)
    dy = max(a[1] - b[3], b[1] - a[3], 0)
    return math.hypot(dx, dy)


def _leaves(lk: Look, p: Part) -> bool:
    """A branch: tall, with many pieces of about the same size set along it."""
    x0, y0, x1, y1 = p.box
    if y1 - y0 < 1.5 * (x1 - x0):
        return False
    m = p.mask[p.cut] & lk.clear[p.cut]
    r = max(1, round(0.09 * (x1 - x0)))
    n, _lab, st = _comps(cv2.morphologyEx(_u8(_filled(m)), cv2.MORPH_OPEN, _disk(r)) > 0)
    rows = (_filled(m)).sum(axis=1).astype(np.float32)
    rows = cv2.blur(rows[:, None], (1, 2 * r + 1))[:, 0]
    waves = int(((rows[1:-1] > rows[:-2]) & (rows[1:-1] >= rows[2:]) & (rows[1:-1] > 0.5 * rows.max())).sum())
    return n > 5 or waves >= 4


def _tree(lk: Look, parts: list[Part], border: Part | None, b: Border | None) -> None:
    """Which parts belong together, and what everything is called (`path`: the groups a part lies in, from the outside in)."""
    H, W = lk.H, lk.W
    for p in parts:
        p.path = ()
        p.name = p.name or ""
    loose = [p for p in parts if p.kind == "ornament"]
    pairs = []
    for i, a in enumerate(loose):
        for c in loose[i + 1:]:
            l_, r_ = (a, c) if a.box[0] + a.box[2] < c.box[0] + c.box[2] else (c, a)
            if _mirrored(l_, r_, W, H):
                pairs.append((l_, r_))
    used: set = set()
    # the page's border: its frame, and the ornaments in its corners
    if border is not None and b is not None:
        border.name = "Frame"
        inner = [max((t.sides[s][1] for t in b.tracks if t.sides[s] is not None), default=0) for s in range(4)]
        x0, y0, x1, y1 = inner[0], inner[1], W - inner[2], H - inner[3]
        at = []
        for p in loose:
            px0, py0, px1, py1 = p.box
            cx, cy = (px0 + px1) / 2, (py0 + py1) / 2
            near_x = min(abs(px0 - x0), abs(px1 - x1))
            near_y = min(abs(py0 - y0), abs(py1 - y1))
            if near_x < 0.035 * W and near_y < 0.03 * H and min(abs(cx - x0), abs(cx - x1)) < 0.2 * W and \
                    min(abs(cy - y0), abs(cy - y1)) < 0.2 * H:
                at.append((p, ("Bottom" if cy > (y0 + y1) / 2 else "Top") + (" right" if cx > (x0 + x1) / 2 else " left") + " corner"))
        if len(at) >= 2 and len({n for _p, n in at}) == len(at):
            for p, n in at:
                p.path, p.name = ("Page border",), n
                used.add(id(p))
            border.path = ("Page border",)
        else:
            border.name = "Page border"
    # emblems: what an emblem was taken apart into, and the ornaments round it
    groups: dict = {}
    piles = sorted({p.group for p in parts if p.kind == "shape"})
    for p in parts:
        if p.kind == "shape":
            p.path = ("Shapes" if len(piles) < 2 else f"Shapes {piles.index(p.group) + 1}",)
            p.name = f"{_colour_word(p.rgb)} shape".strip().capitalize()
        elif p.group is not None:
            groups.setdefault(p.group, []).append(p)
    lone = [p for p in parts if p.group is None and p.kind in ("picture", "stamp")]
    for p in lone:                                           # (a stamp or drawing alone is an emblem when ornaments stand round it)
        by = [q for pr in pairs for q in pr if id(q) not in used and _gap(p.box, q.box) < 0.05 * W and
              abs((pr[0].box[0] + pr[1].box[2]) / 2 - (p.box[0] + p.box[2]) / 2) < 0.03 * W]
        if by:
            groups[id(p)] = [p]
    emblems = []
    for g in groups.values():
        box = (min(p.box[0] for p in g), min(p.box[1] for p in g), max(p.box[2] for p in g), max(p.box[3] for p in g))
        mid, small = (box[0] + box[2]) / 2, []
        area = (box[2] - box[0]) * (box[3] - box[1])
        for l_, r_ in pairs:
            if id(l_) in used or id(r_) in used:
                continue
            middle = abs((l_.box[0] + r_.box[2]) / 2 - mid) < 0.03 * W
            if middle and max(_gap(box, l_.box), _gap(box, r_.box)) < 0.05 * W:
                laurel = _leaves(lk, l_) and _leaves(lk, r_)
                for p, side in ((l_, "Left"), (r_, "Right")):
                    used.add(id(p))
                    if laurel:
                        p.path, p.name = ("Emblem",), f"{side} laurel"
                    else:
                        small.append((p, side))
        for p in loose:
            if id(p) not in used and _gap(box, p.box) < 0.02 * W and \
                    (p.box[2] - p.box[0]) * (p.box[3] - p.box[1]) < 0.5 * area:
                used.add(id(p))
                small.append((p, ""))
        rows = sorted({round((p.box[1] + p.box[3]) / 2 / max(1.0, 0.02 * H)) for p, _s in small})
        for p, side in small:
            r = rows.index(round((p.box[1] + p.box[3]) / 2 / max(1.0, 0.02 * H)))
            level = "" if len(rows) < 2 else "upper " if r == 0 else "lower " if r == len(rows) - 1 else "middle "
            p.name = (f"{side} {level}ornament" if side else f"{level}ornament").strip().capitalize()
            p.path = ("Emblem", "Small ornaments") if len(small) > 2 else ("Emblem",)
        ring = any(p.kind == "ring" for p in g)
        for p in g:
            p.path = ("Emblem",)
            p.name = {"ring": "Seal ring", "ribbon": "Ribbon", "frame": "Outline"}.get(p.kind) or \
                ("Picture in the seal" if ring else "Picture" if p.kind == "picture" else "Seal")
        if len(g) + len(small) < 2 and not any(p.path == ("Emblem",) and p not in g for p in parts):
            g[0].path = ()
        emblems.append((box, g))
    if len(emblems) > 1:                                     # (two emblems are told apart)
        for n, (box, g) in enumerate(sorted(emblems, key=lambda e: (e[0][1], e[0][0])), 1):
            for p in parts:
                if p.path and p.path[0] == "Emblem" and _gap(box, p.box) < 0.06 * W:
                    p.path = (f"Emblem {n}", *p.path[1:])
    # everything on its own
    for p in parts:
        if p.name:
            continue
        x0, y0, x1, y1 = p.box
        ink = _ink_word(lk, p)
        if p.kind == "stamp":
            m = p.mask[p.cut]
            (_c, (rw, rh), _a) = cv2.minAreaRect(cv2.findNonZero(_u8(m)))
            share = _filled(cv2.morphologyEx(_u8(m), cv2.MORPH_CLOSE, _disk(2)) > 0).sum() / max(1.0, rw * rh)
            round_ = 0.85 < rw / max(1.0, rh) < 1.18 and 0.7 < share < 0.86
            p.name = f"{'Round ' if round_ else ''}{ink} stamp".strip().capitalize()
        elif p.kind == "box":
            p.name = "Box with text"
        elif p.kind == "picture":
            p.name = "Picture"
        elif p.kind == "divider":
            p.name = "Divider line"
        elif p.kind == "line":
            p.name = f"{ink} line".strip().capitalize() if x1 - x0 >= y1 - y0 else f"{ink} upright line".strip().capitalize()
        else:
            p.name = "Ornament"
    # no two of the same name side by side
    seen: dict = {}
    for p in parts:
        seen.setdefault((p.path, p.name), []).append(p)
    for (_path, name), same in seen.items():
        if len(same) < 2:
            continue
        words = []
        for p in same:
            cx, cy = (p.box[0] + p.box[2]) / 2 / W, (p.box[1] + p.box[3]) / 2 / H
            v = "top" if cy < 0.33 else "bottom" if cy > 0.67 else "middle"
            h = "left" if cx < 0.36 else "right" if cx > 0.64 else ""
            words.append(f"{name}, {v}{' ' + h if h else ''}")
        count: dict = {}
        for p, w in sorted(zip(same, words), key=lambda t: (t[0].box[1], t[0].box[0])):
            count[w] = count.get(w, 0) + 1
            p.name = w if words.count(w) == 1 else f"{w} {count[w]}"


# ------------------------------------------------------------------ all of it
def _stand_back() -> None:
    """This thread works behind the window's: on a PC with four cores the search held a page back for a quarter of a second."""
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.WinDLL("kernel32")
            k.GetCurrentThread.restype = ctypes.c_void_p
            k.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            k.SetThreadPriority(k.GetCurrentThread(), -1)    # (THREAD_PRIORITY_BELOW_NORMAL)
        except (OSError, AttributeError):
            pass


@contextlib.contextmanager
def _some_cores():
    """OpenCV takes every core it can get, at the window's own priority: while a page is looked through, half of them."""
    was = cv2.getNumThreads()
    cv2.setNumThreads(max(1, min(was, (os.cpu_count() or 2) // 2)))
    try:
        yield
    finally:
        cv2.setNumThreads(was)


def find(rgb, text=(), read: bool = False, taken=()) -> list[Thing] | None:
    """`_find()`, in the background in such a way that the window goes first."""
    if threading.current_thread() is threading.main_thread():
        return _find(rgb, text, read, taken)
    _stand_back()
    with _some_cores():
        return _find(rgb, text, read, taken)


def _find(rgb, text=(), read: bool = False, taken=()) -> list[Thing] | None:
    """The parts of a page from the bottom up, as `scan_objects.Thing`s whose masks are in the pixels of `rgb`. `text`: the boxes of
    its texts, `taken`: boxes of photos that are things already. None: this page is nothing for it (a photo all over)."""
    dots = _screen(rgb)
    if dots:                                                 # (print: looked at from as far off as the dots run together)
        rgb = cv2.GaussianBlur(rgb, (0, 0), 0.5 * dots)
    lk = Look(rgb)
    H, W = lk.H, lk.W
    if lk.ink.mean() > 0.6 or min(H, W) < 200:
        return None
    words = _words(lk, text)
    shut = _words(lk, [(x0 - 0.004 * W, y0 - 0.004 * W, x1 + 0.004 * W, y1 + 0.004 * W) for x0, y0, x1, y1 in taken])
    clear = lk.clear & ~shut
    hearts = _hearts(lk, clear & ~words)
    # the border first, so that a stamp drawn in its colour isn't joined to it …
    b = _border(lk)
    free = ~shut
    if b is not None:
        _see_border(lk, b, np.zeros((H, W), bool))
        hearts = [h for h in hearts if (h & b.mask).sum() < 0.3 * h.sum()]
        sure = np.zeros((H, W), bool)
        for tr in b.tracks:
            for s in range(4):
                if tr.seen[s] is None:
                    continue
                L = len(tr.seen[s])
                for a, z in _runs(tr.seen[s]):
                    if z - a > 0.1 * L:
                        p, q = tr.sides[s]
                        t = np.arange(a, z, 0.5, np.float32)
                        d, t = np.meshgrid(np.arange(p - 1, q + 1, 0.5, np.float32), t)
                        U, V = (d, t) if s == 0 else (t, d) if s == 1 else (W - 1 - d, t) if s == 2 else (t, H - 1 - d)
                        x, y = b.page(U, V)
                        sure[np.clip(np.round(y), 0, H - 1).astype(int), np.clip(np.round(x), 0, W - 1).astype(int)] = True
        free &= ~sure
    parts: list[Part] = []
    lying = np.zeros((H, W), bool)                           # what nothing shows through
    hides = np.zeros((H, W), bool)                           # … and stamps, too
    aside = threading.current_thread() is not threading.main_thread()
    with ThreadPoolExecutor(2, initializer=_stand_back if aside else None) as two:                       # (both looks at once: it is half of the whole time)
        with_b = two.submit(_framed, lk, ~shut, words, hearts)
        without = two.submit(_framed, lk, free, words, hearts) if b is not None else None
        framed = with_b.result()
    if b is not None:                                        # (one that is joined to the border in the same ink shows without it)
        band = np.logical_or.reduce([~free, b.mask])
        framed = [f for f in framed if (f[0] & b.mask).sum() < 0.35 * f[0].sum()]
        had = np.logical_or.reduce([f[0] for f in framed]) if framed else np.zeros((H, W), bool)
        framed += [f for f in without.result() if (f[0] & had).sum() < 0.05 * f[0].sum() and (f[0] & band).sum() <
                   0.35 * f[0].sum()]
    for n, (sil, ink, c, box) in enumerate(framed):
        got = _split(lk, sil, ink, c, box, hearts)
        if got is not None:
            for p in got:
                p.group = n
                parts.append(p)
                lying |= p.body
            hides |= sil
            continue
        x0, y0, x1, y1 = box
        m = sil[y0:y1, x0:x1]
        upright = m.sum() > 0.9 * m.size
        t = words[y0:y1, x0:x1][m].mean() if words.any() else 0.0
        on = False
        if b is not None:
            on = bool((sil & _track_room(b, H, W)).any(axis=1).sum() > 2) and _on_border(b, box, H, W)
            upright |= on and m.sum() > 0.55 * m.size and box[2] - box[0] > 3 * (box[3] - box[1])          # (its line hangs together with the border's)
        dark = _ink_word(lk, Part("stamp", ink)) in ("Black", "Grey", "Blue", "Brown")
        kind = "box" if upright and (dark or on) and (on or t > 0.2 or not read and _has_writing(lk, ink, box)) else "stamp"
        if kind == "box" and not on and t > 0.2:             # (a frame round text on the bare page: only its line is the thing)
            ink = ink & ~words
        if kind == "stamp" and not on and (ink & lk.clear).sum() > 0.7 * sil.sum():      # (coloured in all over: leaves, a flower)
            kind = "ornament"
        p = Part(kind, ink, sil if on else None, 4 if kind != "ornament" else 1)
        parts.append(p)
        hides |= sil
        if on:
            lying |= sil
    taken_ink = np.zeros((H, W), bool)
    for p in parts:
        _no_pale_rim(lk, p)
        taken_ink |= p.mask
        if p.body is not None:
            taken_ink |= p.body
    for h in hearts:                                         # drawings and photos that stand on their own
        if (h & taken_ink).sum() > 0.3 * h.sum():
            continue
        y, x = np.nonzero(h)
        pad = int(0.6 * max(np.ptp(x), np.ptp(y)))
        at = np.s_[max(0, y.min() - pad):y.max() + pad, max(0, x.min() - pad):x.max() + pad]
        room = lk.clear[at] & free[at] & ~taken_ink[at] & ~words[at]
        m = np.zeros((H, W), bool)
        m[at] = _soft(lk.ink[at], lk.clear[at], _drawing(lk, at, h[at], room))
        body = np.zeros((H, W), bool)
        body[at] = _filled(m[at])
        pile = _pile(lk, body)
        if pile is None:
            parts.append(Part("picture", m, body, 2))
        else:                                                # (plain shapes, one on the other: each by itself, the lowest first)
            for k, (its, rgb_, behind) in enumerate(pile):
                q = Part("shape", its, its.copy(), 2 + 0.1 * k)
                q.group, q.rgb, q.behind = ("pile", len(parts) - k), rgb_, behind
                parts.append(q)
        taken_ink |= body
        lying |= body
        hides |= body
    _goes_on_behind(lk, parts)
    border = None
    if b is not None:
        _see_border(lk, b, lying, True)
        if b.mask.sum() > 200 and sum(tr.seen[s] is not None and tr.seen[s].any() for tr in b.tracks[:1] for s in range(4)) >= 3:
            b.edge[taken_ink] = 0
            b.mask &= ~taken_ink
            border = Part("border", b.mask, b.solid & ~taken_ink, 0)
            border.edge = b.edge
            border.ends = [e.way_round(b, H, W) for e in b.ends]
            taken_ink |= b.mask | b.shimmer
            for p in parts:                                  # (the even gap round a seal is the seal's own: it goes where the seal goes)
                if p.kind == "ring":
                    cx, cy, _ri, ro = p.circles
                    p.clear = next(((x, y, r, ro) for x, y, r in b.rings if math.hypot(x - cx, y - cy) < 4 and ro + 2 < r < 1.15 * ro), None)
        else:
            b = None
    rest = lk.clear & ~_grow(taken_ink, 1) & ~shut
    loose = _loose(lk, rest, words, read, hides)
    for p in [p for p in parts if p.kind in ("stamp", "ornament") and p.body is None]:      # the middle of a rosette is no stamp of its own
        for q in loose:
            if q.kind == "ornament" and q.box[0] <= p.box[0] and q.box[1] <= p.box[1] and q.box[2] >= p.box[2] and q.box[3] >= p.box[3]:
                whole = _filled(q.mask)
                if (whole & p.mask).sum() > 0.9 * p.mask.sum():
                    q.__init__("picture", q.mask | p.mask, whole, 2)
                    parts.remove(p)
                    break
    parts += loose
    if border is not None:
        parts.insert(0, border)
    parts.sort(key=lambda p: p.z)
    # what each hides of the ones below
    fills: dict = {}
    if border is not None:
        fills[id(border)] = _border_fills(lk, b, lying)
    for p in parts:
        if p.kind == "ring":
            over = np.zeros((H, W), bool)
            for q in parts:
                if q.group == p.group and q.z > p.z:
                    over |= q.mask | q.body
            fills[id(p)] = _ring_fills(lk, p, over)
            pic = next((q for q in parts if q.group == p.group and q.kind == "picture"), None)
            for f in fills[id(p)] if pic is not None else ():
                at = np.s_[f.box[1]:f.box[3], f.box[0]:f.box[2]]
                go = p.mask[at] & f.not_its
                k_, lab, st = _comps(go)                     # (what hangs on the drawing – not the soft edge of the line)
                hang = np.bincount(lab[_grow(pic.mask[at], 2)], minlength=k_) > 0.35 * st[:, 4]
                hang[0] = False
                go = hang[lab] & _grow(pic.mask[at], 5)
                go &= cv2.morphologyEx(_u8(go | pic.mask[at]), cv2.MORPH_OPEN, K3) > 0
                p.mask[at] &= ~go
                pic.mask[at] |= go
                pic.body[at] |= go
        elif p.behind is not None:
            fills[id(p)] = [p.behind]
    _tree(lk, parts, border, b)
    return _things(lk, parts, fills)


def _track_room(b: Border, H: int, W: int):
    m = np.zeros((H, W), bool)
    D = _depths(b, H, W, 0, H, 0, W)
    for tr in b.tracks:
        if not tr.thin or len(b.tracks) == 1:
            for _s, z in _track_zone(b, tr, D, 0.0):
                m |= z
    return m


def _on_border(b: Border, box, H: int, W: int) -> bool:
    """Whether something lies across the line of the border (part of it in, part of it outside)."""
    x0, y0, x1, y1 = box
    r = b.rect
    out_ = x0 <= r[0] + 2 or y0 <= r[1] + 2 or x1 >= r[2] - 2 or y1 >= r[3] - 2
    inner = [max((t.sides[s][1] for t in b.tracks if t.sides[s] is not None), default=0) for s in range(4)]
    over = x0 < inner[0] - 3 or y0 < inner[1] - 3 or x1 > W - inner[2] + 3 or y1 > H - inner[3] + 3
    return out_ or over


def _has_writing(lk: Look, ink, box) -> bool:
    x0, y0, x1, y1 = box
    n, _lab, st = _comps(ink[y0:y1, x0:x1] & lk.clear[y0:y1, x0:x1])
    h = st[1:, 3]
    return bool((h < 0.8 * (y1 - y0)).sum() >= 4)


def _light_ring(lk: Look, p: Part, others: list):
    """The paper round a seal up to where the border's lines end, without what else lies there."""
    x, y, r, ro = p.clear
    H, W = p.mask.shape
    x0, y0, x1, y1 = max(0, int(x - r) - 1), max(0, int(y - r) - 1), min(W, int(x + r) + 3), min(H, int(y + r) + 3)
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
    R = np.hypot(xx - x, yy - y)
    here = (R <= r) & (R > ro - 1)
    for q in others:
        m = q.mask[y0:y1, x0:x1] if q.body is None else q.mask[y0:y1, x0:x1] | q.body[y0:y1, x0:x1]
        if (m & here).any() or (_grow(m, 2) & here).any():   # (with its soft edge; the bare paper beside a leaf is the ring's: a band
            here &= ~(m | _grow(m, 2) & (lk.strong[y0:y1, x0:x1] >= 0.12))            # that was moved there ended in a notch)
    out = np.zeros((H, W), bool)
    out[y0:y1, x0:x1] = here
    return out


CLEAR = 252                      # how solid a seal's light ring is (of 255): as good as solid, and still known from the seal itself


def _no_pale_rim(lk: Look, p: Part) -> None:
    """The light shimmer a scan (or its sharpening) has beside every stroke is paper: it doesn't go along with a drawing."""
    if p.edge is not None:
        return
    at = p.cut
    m, strong = p.mask[at], lk.strong[at]
    if p.body is not None and p.kind not in ("picture", "shape", "box"):          # (a ring, a ribbon: outside their own paper)
        p.mask[at] = m & (p.body[at] | (strong >= 0.12))
        return
    if p.body is None:
        p.mask[at] = m & (strong >= 0.12)
        return
    body = p.body[at]
    whole = _filled(m & (strong >= 0.5))
    n, lab, st = _comps(whole)
    if n < 2:
        return
    whole = np.isin(lab, 1 + np.flatnonzero(st[1:, 4] > 0.01 * st[1:, 4].max()))
    if (whole & body).sum() < 0.85 * body.sum():             # (it has no closed edge of its own: as it was)
        if p.kind == "box":
            p.mask[at] = m & (body | (strong >= 0.12))
        return
    if p.kind == "box":                                      # (31 Dec: it took the edge of the leaf above it along – a bump on its line)
        thin = cv2.morphologyEx(_u8(whole), cv2.MORPH_OPEN, np.ones((7, 7), np.uint8)) > 0
        whole &= _grow(thin, 1)
    p.body[at] = body & whole
    p.mask[at] = m & (whole | _grow(whole, 1) & (strong >= 0.12))


RIM = 3                          # `Thing.edge` is this much larger than the part's box, on every side


def _edge_of(lk: Look, p: Part, box):
    """How much of each pixel is this part's (0 … 255), with RIM pixels round its box: its ink by the strength of its colour, all of
    where it is solid – so the line round it runs where the colour turns, not along the pixels."""
    x0, y0, x1, y1 = (v + d for v, d in zip(box, (-RIM, -RIM, RIM, RIM)))
    a = max(0, x0), max(0, y0), min(lk.W, x1), min(lk.H, y1)
    at = np.s_[a[1]:a[3], a[0]:a[2]]
    if p.edge is not None:
        e = p.edge[at]
    else:
        m = p.mask[at]
        e = np.where(_grow(m, 1) & (m | ~lk.clear[at]), lk.strong[at], 0)
        if p.body is not None:
            body = p.body[at]
            e[cv2.erode(_u8(body), np.ones((5, 5), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0) > 0] = 1
            bare = body & ~_grow(e >= 0.5, 2) | body & ~m & (cv2.blur((e >= 0.5).astype(np.float32), (5, 5)) < 0.99) & ~_grow(m, 2)
            if bare.any():                                   # (solid without a line of its own there: a cut across something)
                e = np.maximum(e, np.where(_grow(bare, 1), cv2.GaussianBlur(body.astype(np.float32), (0, 0), 0.7), 0))
    out = np.zeros((y1 - y0, x1 - x0), np.uint8)
    out[a[1] - y0:a[3] - y0, a[0] - x0:a[2] - x0] = np.clip(e * 255 + 0.5, 0, 255).astype(np.uint8)
    return out


def _things(lk: Look, parts: list[Part], fills: dict) -> list[Thing]:
    out = []
    seen = np.zeros((lk.H, lk.W), bool)
    for p in reversed(parts):                                # (every pixel of ink belongs to one part only: to the upper one)
        p.mask &= ~seen
        seen |= p.mask
    for p in parts:
        _no_pale_rim(lk, p)
    for n, p in enumerate(parts):
        full = p.mask if p.body is None else p.mask | p.body
        body, ring = p.body, None
        if p.clear is not None:
            ring = _light_ring(lk, p, [q for q in parts if q is not p and q.kind != "border"])
            body = p.body | ring
            full = full | ring
        mine = fills.get(id(p), [])
        ys, xs = np.nonzero(full)
        if not len(ys):
            continue
        x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
        cut = np.s_[y0:y1, x0:x1]
        kind = SOLID if p.kind in ("picture", "shape") else FRAMED if p.kind in ("ring", "ribbon", "stamp") or p.kind == "box" and p.body is not None \
            else PART
        t = Thing(kind, (x0, y0, x1, y1), (p.mask if kind == PART and p.body is None else full if kind == SOLID else p.mask)[cut].copy())
        t.exact, t.what, t.z = True, p.kind, p.z
        t.solid = None if body is None else body[cut].copy()
        t.clear, t.core = p.clear, None if p.clear is None else p.body[cut].copy()
        t.name, t.path = p.name, p.path
        t.fills = mine
        t.edge = _edge_of(lk, p, (x0, y0, x1, y1))
        t.ends = p.ends
        t.gap = getattr(p, "gap", None)
        t.number = n
        t.above = ()
        out.append(t)
    # who lies on whom: a part that is solid and higher, over ink of the lower one or over what goes on behind it
    for t in out:
        above = []
        for q in out:
            if q is t or q.solid is None or q.z <= t.z or t.solid is None and not t.fills:
                continue
            a = (max(t.box[0], q.box[0]), max(t.box[1], q.box[1]), min(t.box[2], q.box[2]), min(t.box[3], q.box[3]))
            hit = False
            if a[0] < a[2] and a[1] < a[3] and t.solid is not None:
                hit = bool((t.solid[a[1] - t.box[1]:a[3] - t.box[1], a[0] - t.box[0]:a[2] - t.box[0]] &
                            q.solid[a[1] - q.box[1]:a[3] - q.box[1], a[0] - q.box[0]:a[2] - q.box[0]]).any())
            for f in t.fills:
                b_ = (max(f.box[0], q.box[0]), max(f.box[1], q.box[1]), min(f.box[2], q.box[2]), min(f.box[3], q.box[3]))
                if b_[0] < b_[2] and b_[1] < b_[3] and \
                        (f.where[b_[1] - f.box[1]:b_[3] - f.box[1], b_[0] - f.box[0]:b_[2] - f.box[0]] &
                         q.solid[b_[1] - q.box[1]:b_[3] - q.box[1], b_[0] - q.box[0]:b_[2] - q.box[0]]).any():
                    f.by = (*f.by, q)
                    hit = True
            if hit:
                above.append(q)
        t.above = tuple(above)
    for t in out:
        high = f"{t.z:g}" if t.what == "shape" or t.what == "ribbon" and t.z < 1 else ""       # (how high it lies: page_tree's order)
        t.uid = f"{t.what}{high} {t.box[0]} {t.box[1]} {t.box[2]} {t.box[3]}"
        for f in t.fills:
            for q in f.by:
                q.under.append((t, f))
    kin = tuple(SimpleNamespace(uid=t.uid, name=t.name, path=t.path, box=t.box) for t in out)      # (what page_tree.keep_names writes)
    for t in out:
        t.kin = kin
    return out


# ------------------------------------------------------------------ taking one out
def _paste_mask(shape, m, x: int, y: int):
    """A mask (or see-through layer) at (x, y) in an empty field."""
    out = np.zeros(shape, m.dtype)
    H, W = shape
    a, b, c, d = max(0, x), max(0, y), min(W, x + m.shape[1]), min(H, y + m.shape[0])
    if a < c and b < d:
        out[b:d, a:c] = m[b - y:d - y, a - x:c - x]
    return out


class Frame:
    """How a part's own pixels lie in the scan's picture as it is now: the same (k = 1), or the scan is larger than the
    picture the parts were looked for in."""

    def __init__(self, k: float, dx: float, dy: float):
        self.k, self.dx, self.dy = k, dx, dy
        self.same = abs(k - 1) < 1e-4 and abs(dx - round(dx)) < 0.02 and abs(dy - round(dy)) < 0.02

    def box(self, b, pad: int = 0):
        return (int(math.floor(b[0] * self.k + self.dx)) - pad, int(math.floor(b[1] * self.k + self.dy)) - pad,
                int(math.ceil(b[2] * self.k + self.dx)) + pad, int(math.ceil(b[3] * self.k + self.dy)) + pad)

    def put(self, m, b, area, soft: bool = False):
        """A mask, a layer or pixels at box `b`, in the piece `area` of the scan."""
        X0, Y0, X1, Y1 = area
        if self.same:
            x, y = b[0] + int(round(self.dx)) - X0, b[1] + int(round(self.dy)) - Y0
            if m.ndim == 3:
                return np.dstack([_paste_mask((Y1 - Y0, X1 - X0), m[:, :, i], x, y) for i in range(m.shape[2])])
            return _paste_mask((Y1 - Y0, X1 - X0), m, x, y)
        k = self.k
        a = np.float32([[k, 0, (b[0] + 0.5) * k + self.dx - 0.5 - X0], [0, k, (b[1] + 0.5) * k + self.dy - 0.5 - Y0]])
        src = m.astype(np.float32)
        got = cv2.warpAffine(src, a, (X1 - X0, Y1 - Y0), flags=cv2.INTER_LINEAR)
        if m.dtype == bool:
            return got > 0.5
        return np.clip(got + 0.5, 0, 255).astype(np.uint8)


def lift(img, frame: Frame, t: Thing, gone=(), heal: bool = True):
    """One part taken out of the scan's pixels `img` (`gone`: the parts that are out already). Returns ((its pixels, its
    see-through mask, (x, y) of its corner), the healed piece, that piece's box) – None: nothing of it is there."""
    from . import scan_objects as so
    H, W = img.shape[:2]
    out_ = {id(q) for q in gone}
    boxes = [t.box] + [f.box for f in t.fills if any(id(q) in out_ for q in f.by)] + [f.box for _o, f in t.under]
    b = (min(x[0] for x in boxes), min(x[1] for x in boxes), max(x[2] for x in boxes), max(x[3] for x in boxes))
    x0, y0, x1, y1 = frame.box(b)
    pad = max(26, int(0.05 * max(x1 - x0, y1 - y0)))
    area = (max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad))
    X0, Y0, X1, Y1 = area
    if X1 - X0 < 4 or Y1 - Y0 < 4:
        return None
    crop = img[Y0:Y1, X0:X1]
    crop = np.repeat(crop[:, :, None], 3, axis=2) if img.ndim == 2 else np.ascontiguousarray(crop[:, :, :3])
    mask = frame.put(t.mask, t.box, area)
    # (the paper is the colour there is most of beside it and what lies on it: a big plain card is no paper – 31 Dec 2026, it left a
    # black hole)
    own_ = mask.copy()
    for q in (t, *t.above, *(low for low, _f in t.under)):
        own_ |= frame.put(q.mask, q.box, area)
        if q.solid is not None and q.what in ("picture", "shape", "ribbon"):
            own_ |= frame.put(q.solid, q.box, area)
    paper = scan_fill.paper_of(crop, near=~_grow(own_, 3))
    ink = scan_fill.ink_mask(crop, paper=paper)
    clear = paper[1] > max(26.0, 6 * paper[2])
    if not frame.same:                                       # (enlarged: the true edge is the ink's own)
        near = _grow(mask, max(1, round(frame.k)))
        mask = near & (ink | (mask if t.solid is not None else False))
    solid = frame.put(t.solid, t.box, area) if t.solid is not None else np.zeros(mask.shape, bool)
    # the others whose ink is close by: theirs stays
    cover = np.zeros(mask.shape, bool)                       # what still lies on it
    for q in t.above:
        if id(q) not in out_:
            m = frame.put(q.solid, q.box, area)
            cover |= m
    body = solid & ~cover
    for f in t.fills:                                        # what lay behind parts that are out shows now, and goes along
        if any(id(q) in out_ for q in f.by):
            a = frame.put(f.alpha, f.box, area)
            here = (a > 8) & ~cover
            mask |= here & ink
            if t.solid is not None and t.what in ("border", "shape", "ribbon"):
                body |= (a > 250) & ~cover & _thick(a)
    mask = (mask | body) & ~(cover & ~mask)
    if not mask.any():
        return None
    own, alpha = so.cut(crop, mask, body if body.any() else None, paper)
    if body.any() and t.what in ("ring", "ribbon", "box", "border"):          # (its room is solid to the edge of its line)
        alpha = np.where(body & ~_grow(~body, 1), 255, alpha)
    if t.what == "line" and t.gap is not None:
        ys, xs = np.nonzero(alpha > 8)
        s = np.s_[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        own[s], alpha[s] = so.bridge(own[s], alpha[s])
    if not (alpha > 8).any():
        return None

    def tight(own, alpha):
        ys, xs = np.nonzero(alpha > 8)
        a, c, d, e = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
        return np.ascontiguousarray(own[c:e, a:d]), np.ascontiguousarray(alpha[c:e, a:d]), (X0 + a, Y0 + c)
    if not heal:
        return tight(own, alpha), None, area
    # the place it leaves
    r = max(3, round(4 * max(X1 - X0, Y1 - Y0) / 2304.0), round(3 * frame.k))
    line = mask & (ink | body)
    other = clear & ~line                                    # everybody else's ink, with its own soft edge
    kept = np.zeros(mask.shape, bool)                        # a border's own pixels stay as they are, its stars in the paper's colour, too
    for low, _f in t.under:                                  # (31 Dec: one at the cut was painted anew, and its old bits went with the seal)
        if low.what == "border" and low.solid is not None and id(low) not in out_:
            kept |= frame.put(low.solid, low.box, area) & ~line
    if kept.any():                                           # (but for three pixels at the cut: its dark edge would stay as a hair line)
        kept &= ~_grow(solid | mask, 3)
    other |= kept
    hold = np.zeros(mask.shape, bool)                        # parts lying in its room (a lion in its ring) stay as they are
    for q in t.above:
        if id(q) not in out_:
            # (not a seal's light ring: what the border's ends left there goes with the border)
            hold |= frame.put(q.mask, q.box, area) | frame.put(q.solid if q.clear is None else q.core, q.box, area)
    n, lab, st = _comps(other)
    crumbs = (st[:, 4] < (60 if t.what == "border" else 10) * max(1.0, frame.k ** 2)) & (np.bincount(lab[_grow(line, 2 * r)], minlength=n) >= 0.9 * st[:, 4])
    crumbs[0] = False
    other &= ~crumbs[lab]
    seed = np.where(other, 2, np.where(line, 1, 0)).astype(np.uint8)
    far = cv2.distanceTransform(_u8(~line), cv2.DIST_L2, 5)
    whose = _spread_labels(seed)
    # (its soft edge, and the pale or bright shimmer a scan has round a stroke, go with it)
    mine = (whose == 1) & ((far <= 2 * r + 2) | ink & (far <= 3 * r))
    away = (line | (mine & ~other) | solid & ~other) & ~hold
    done = scan_fill.paint_paper(crop, away, paper)
    stay = hold | other | ~away & ink & (whose == 2) & (cv2.distanceTransform(_u8(~other), cv2.DIST_L2, 5) <= 2.5)
    done = np.where((~away & (ink | stay | hold))[:, :, None], crop, done)
    drawn = np.zeros(mask.shape, bool)                       # (what is drawn on anyway needs none of this)
    for low, _f in t.under:
        drawn |= frame.put(low.mask, low.box, area)
    touch = other & _grow(line, 1) & ~hold & ~drawn          # (where they touched the edge is made soft: no teeth)
    if touch.any():
        done = np.where(touch[:, :, None], cv2.GaussianBlur(done, (0, 0), 0.8), done)
    light = None
    for low, f in t.under:                                   # what it hid of the parts under it
        if id(low) in out_:
            continue
        still = np.zeros(mask.shape, bool)
        for q in f.by:
            if q is not t and id(q) not in out_:
                still |= frame.put(q.solid, q.box, area) | frame.put(q.mask, q.box, area)
        a = frame.put(f.alpha, f.box, area).astype(np.float32) / 255
        ownink = _grow(frame.put(low.mask, low.box, area), 3)
        third = np.zeros(mask.shape, bool)
        for o_, _f in t.under:
            if o_ is not low:
                third |= frame.put(o_.mask, o_.box, area)
        free = ~still & (~stay | (ownink & ~hold & ~third))
        all_out = low.what == "ring" and all(q is t or id(q) in out_ for q in f.by)      # (nothing hides it any more: drawn in one piece, no notches)
        if all_out:
            free = ~still & ~hold & ~third | free
        where = (free if f.open or all_out else free & _grow(away, 4)) & ~kept
        glow = getattr(f, "glow", None)
        if glow is not None:                                 # (only on the paper made anew: beside it the scan has its own)
            g = frame.put(glow[0], f.box, area).astype(np.float32) - frame.put(glow[1], f.box, area).astype(np.float32)
            done = np.where((away & where)[:, :, None], np.clip(done + g + 0.5, 0, 255), done).astype(np.uint8)
        a = np.where(where, a, 0)[:, :, None]
        done = np.clip(done * (1 - a) + frame.put(f.rgb, f.box, area) * a + 0.5, 0, 255).astype(np.uint8)
        light = True
    if light is None and t.what in ("stamp", "ornament", "divider", "line"):       # a rule it lay on goes on through its place
        try:
            fam = so._spread(so._colours(crop), ink, ink & (paper[1] > 70))
            done = so._join_lines(crop, done, away, (paper[1] > max(22.0, 5 * paper[2])) & ~away, paper[1], paper[0], fam, False)
        except Exception:  # noqa: BLE001 – (the clean paper is still right)
            pass
    alpha = np.where(_grow(line, max(2, round(1.6 * frame.k))), alpha, 0)      # (no dust of the scan round it)
    own, alpha = _as_it_was(crop, done, own, alpha)
    if t.clear is not None:                                  # its light ring: clean paper, without the rim of the lines that ended there
        x, y = (t.clear[0] + 0.5) * frame.k + frame.dx - 0.5 - X0, (t.clear[1] + 0.5) * frame.k + frame.dy - 0.5 - Y0
        r, ro = t.clear[2] * frame.k, t.clear[3] * frame.k
        yy, xx = np.mgrid[0:mask.shape[0], 0:mask.shape[1]].astype(np.float32)
        R = np.hypot(xx - x, yy - y)
        ring = (R > ro + 2.5 * frame.k) & _grow(solid, 1) & ~cover
        cov = np.clip(r - R + 0.5, 0, 1) * CLEAR
        own = np.where(ring[:, :, None], np.clip(paper[0] + 0.5, 0, 255).astype(np.uint8), own)
        alpha = np.where(ring, cov, np.where(R > r + 1, 0, alpha)).astype(np.uint8)
    off = cv2.distanceTransform(_u8(~(mask | solid)), cv2.DIST_L2, 5)
    if t.under:                                              # (the end of a border by the gap, drawn anew, doesn't go along with it)
        alpha = np.where((off > 5 * r) | (off > 2 * r + 2) & ink, 0, alpha)          # (the clear paper round it does)
    return tight(own, alpha), done, area


def _as_it_was(was, rest, own, alpha):
    """The see-through mask and colours of a lifted part, so that laid back on the healed page it gives the very pixels that were
    there – its soft edges are what the scan had, not a guess. (The faint noise a scan has round a stroke stays behind, smoothed.)"""
    o, b = was.astype(np.float32), rest.astype(np.float32)
    d = o - b
    big = np.abs(d).max(axis=2)
    # (a little lighter than the paper is only the shimmer beside a stroke: no solid pixel for it)
    need = (np.maximum(0, -d) / np.maximum(1.0, b)).max(axis=2)
    a = alpha.astype(np.float32) / 255
    a = np.where((big > 1.5) & ((alpha > 8) | (big > 60)), np.maximum(a, np.minimum(1.0, need + 0.004)), a)
    a = np.ceil(a * 255 - 1e-3) / 255
    new = b + d / np.maximum(a, 1e-3)[:, :, None]
    keep = a > 0
    own = np.where(keep[:, :, None], np.clip(new + 0.5, 0, 255), own).astype(np.uint8)
    return own, (a * 255 + 0.5).astype(np.uint8)


def _thick(a):
    """Where a see-through layer is a broad band, not a line."""
    return cv2.morphologyEx(_u8(a > 250), cv2.MORPH_OPEN, np.ones((9, 9), np.uint8)) > 0
