"""31 Dec 2026 – where an edge of a scan really is, to a part of a pixel (the owner: "the border ends in steps and a small hook
beside the lion seal").

`strength`  – how much of a pixel is ink: 1 in the full colour of the stroke, 0 on the paper, half where the colour turns. The pale
              shimmer a scan (or sharpening) puts beside a stroke lies on the other side of the paper: no ink.
`contour`   – the lines round what is stronger than half, through the real edge between the pixels. Nothing is closed or joined.
`tidy`      – a line drawn after what is there: a circle or a straight piece only where every bit of it lies within half a pixel of the
              real edge, a smooth curve with its sharp corners kept everywhere else.
`circle`, `slope` – a circle / a straight line through points, outliers left out.

NumPy / OpenCV only; nothing here knows of pages or parts.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

NEAR = 0.5                       # a shape may lie this far from the real edge, in pixels – otherwise the real edge stays


def strength(rgb, paper, clear):
    """0 … 1 for every pixel. `paper`: its smooth colour (H × W × 3), `clear`: where there is ink for certain."""
    v = paper.astype(np.float32) - rgb.astype(np.float32)
    far = np.abs(v).max(axis=2)
    top = cv2.dilate(far, np.ones((5, 5), np.uint8))
    core = clear & (far >= 0.8 * top)                        # (the full colour of each stroke, also of a thin one)
    if not core.any():
        return np.zeros(far.shape, np.float32)
    dist, lab = cv2.distanceTransformWithLabels((~core).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    table = np.zeros((int(lab.max()) + 1, 3), np.float32)
    table[lab[core]] = v[core]
    u = cv2.GaussianBlur(table[lab], (0, 0), 1.5)            # (where a dark outline gives way to the colour inside: no jump)
    s = np.clip((v * u).sum(axis=2) / np.maximum(1.0, (u * u).sum(axis=2)), 0, 1)
    s[dist > 5] = 0
    inner = cv2.erode((clear & (s > 0.3)).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    s[inner] = 1                                             # (inside a drawing one ink may meet another: no edge of it)
    n, lab, st, _c = cv2.connectedComponentsWithStats((s < 0.5).astype(np.uint8), connectivity=4)
    if n > 1:                                                # (gold beside its own dark outline, shut in by it: all of it is ink)
        shut = np.bincount(lab[clear], minlength=n) > 0.9 * st[:, 4]
        shut[0] = False
        s[shut[lab]] = 1
    return s


# ------------------------------------------------------------------ shapes through points
def _circle_lsq(x, y):
    mx, my = x.mean(), y.mean()
    X, Y = x - mx, y - my
    a = np.column_stack([2 * X, 2 * Y, np.ones(len(X))])
    s = np.linalg.lstsq(a, X * X + Y * Y, rcond=None)[0]
    return s[0] + mx, s[1] + my, math.sqrt(max(1e-6, s[2] + s[0] ** 2 + s[1] ** 2))


def circle(x, y, near: float = NEAR, tries: int = 200):
    """The circle most of the points lie on: (x, y, r, which points lie within `near` of it) – None: there is none."""
    x, y = np.asarray(x, np.float64), np.asarray(y, np.float64)
    n = len(x)
    if n < 6:
        return None
    rnd = np.random.RandomState(3)
    best = None
    for _ in range(tries):
        i = rnd.choice(n, 3, replace=False)
        d = 2 * (x[i[0]] * (y[i[1]] - y[i[2]]) + x[i[1]] * (y[i[2]] - y[i[0]]) + x[i[2]] * (y[i[0]] - y[i[1]]))
        if abs(d) < 1e-3:
            continue
        cx, cy, r = _circle_lsq(x[i], y[i])
        on = np.abs(np.hypot(x - cx, y - cy) - r) < near
        if best is None or on.sum() > best.sum():
            best = on
    if best is None or best.sum() < 6:
        return None
    got = None
    for _ in range(5):
        got = _circle_lsq(x[best], y[best])
        on = np.abs(np.hypot(x - got[0], y - got[1]) - got[2]) < near
        if on.sum() < 6 or np.array_equal(on, best):
            break
        best = on
    return (*got, best)


def slope(x, y, near: float = NEAR):
    """The line y = a + b · x most of the points lie on: (a, b, which of them)."""
    x, y = np.asarray(x, np.float64), np.asarray(y, np.float64)
    if len(x) < 2 or np.ptp(x) < 1e-6:
        return float(np.median(y)), 0.0, np.abs(y - np.median(y)) < near
    i, j = np.triu_indices(len(x), 1)
    ok = x[i] != x[j]
    b = float(np.median((y[j] - y[i])[ok] / (x[j] - x[i])[ok]))
    a = float(np.median(y - b * x))
    on = np.abs(y - a - b * x) < near
    if on.sum() >= 3 and np.ptp(x[on]) > 0:
        b, a = np.polyfit(x[on], y[on], 1)
        on = np.abs(y - a - b * x) < near
    return float(a), float(b), on


# ------------------------------------------------------------------ the line round something
def _read(f, x, y):
    return cv2.remap(f, x.astype(np.float32)[None], y.astype(np.float32)[None], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)[0]


def _to_edge(f, c):
    """The pixels along an edge moved to where the strength is one half."""
    x, y = c[:, 0].astype(np.float64), c[:, 1].astype(np.float64)
    x0, y0 = x.copy(), y.copy()
    for _ in range(4):
        gx = _read(f, x + 0.5, y) - _read(f, x - 0.5, y)
        gy = _read(f, x, y + 0.5) - _read(f, x, y - 0.5)
        k = (0.5 - _read(f, x, y)) / np.maximum(gx * gx + gy * gy, 0.03)
        k = np.clip(k * np.hypot(gx, gy), -0.7, 0.7) / np.maximum(np.hypot(gx, gy), 1e-6)
        x, y = x + k * gx, y + k * gy
        off = np.hypot(x - x0, y - y0)
        back = np.minimum(1.0, 1.4 / np.maximum(off, 1e-6))
        x, y = x0 + (x - x0) * back, y0 + (y - y0) * back
    out = np.column_stack([x, y])
    step = np.hypot(*(out - np.roll(out, 1, axis=0)).T)
    keep = step > 0.05
    return out[keep] if keep.sum() >= 3 else out


def _put_ends(p, ends):
    """A line with its known ends put in, corners and all: (points, which of them are fixed). `ends`: the way round each end, a point
    for every pixel, beginning and ending on the straight edges beside it."""
    fixed = np.zeros(len(p), bool)
    for e in ends:
        e = np.asarray(e, np.float64)
        d = [np.hypot(*(p - q).T) for q in (e[0], e[len(e) // 2], e[-1])]
        if max(v.min() for v in d) > 1.3:                    # (another line, or something else shows there now)
            continue
        i, k, j = (int(v.argmin()) for v in d)
        n = len(p)
        if (k - i) % n > (j - i) % n:                        # (it runs round the other way)
            i, j, e = j, i, e[::-1]
        if (k - i) % n > (j - i) % n or (j - i) % n > 3 * len(e) + 12:
            continue
        rest = np.arange(j + 1, j + 1 + (i - j - 1) % n) % n
        p, fixed = np.vstack([e, p[rest]]), np.concatenate([np.ones(len(e), bool), fixed[rest]])
    return p, fixed


def _no_bites(p, way: float):
    """Without the bites of a pixel or two that a pale speck in a drawing's outline leaves (narrower than 1.7 pixels). Fine tips that stand
    out stay. `way`: which way round the ink lies."""
    n = len(p)
    if n < 24:
        return p
    q = p - p.mean(axis=0)
    r = np.roll(q, -1, axis=0)
    sums = np.concatenate([[0.0], np.cumsum(np.tile(q[:, 0] * r[:, 1] - q[:, 1] * r[:, 0], 2))])
    gone = np.zeros(n, bool)
    at = np.arange(n)
    for k in (9, 8, 7, 6, 5, 4, 3):
        e = np.roll(q, -k, axis=0)
        area = 0.5 * (sums[at + k] - sums[at] + e[:, 0] * q[:, 1] - e[:, 1] * q[:, 0]) * way
        for i in np.flatnonzero((np.hypot(*(e - q).T) < 1.7) & (area < -0.35)):
            gone[np.arange(i + 1, i + k) % n] = True
    return p[~gone] if (~gone).sum() >= 8 else p


def contour(f, hole_from: float = 60.0, speck: float = 12.0, ends=()):
    """[(points, is it a hole)] round all of `f` (0 … 1, or a plain mask) that is stronger than half; pixel centres are whole numbers.
    `ends`: ends whose shape is known (_put_ends). Holes smaller than `hole_from` pixels and specks smaller than `speck` (and 2 % of the
    biggest piece) are no outline."""
    if f.dtype == bool:                                      # (no soft edge to go by: its stairs run smoothly)
        f = cv2.GaussianBlur(f.astype(np.float32), (0, 0), 0.8)
    f = cv2.copyMakeBorder(f.astype(np.float32), 4, 4, 4, 4, cv2.BORDER_CONSTANT)
    found, tree = cv2.findContours((f >= 0.5).astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if not found:
        return []
    size = [cv2.contourArea(c) for c in found]
    top = max(size) or 1.0
    _n, lab, st, _c = cv2.connectedComponentsWithStats((f < 0.5).astype(np.uint8), connectivity=4)
    small = st[:, 4] < hole_from                             # (a gap that is no outline doesn't draw the line round it inwards, either)
    small[0] = False
    f[small[lab]] = 1
    out = []
    for c, a, t in zip(found, size, tree[0]):
        hole = t[3] >= 0
        if a < (hole_from if hole else min(speck, 0.02 * top)):
            continue
        p = _to_edge(f, c.reshape(-1, 2))
        turn = cv2.contourArea(c, oriented=True)
        p = _no_bites(p, math.copysign(1.0, -turn if hole else turn))
        p = tidy(*_put_ends(p, [np.asarray(e) + 4 for e in ends])) if len(ends) else tidy(p)
        if len(p) >= 3:
            out.append(((p - 4).astype(np.float32), hole))
    return out


def _places(p, v):
    """Which points of the closed line `p` the corners `v` are, in its order."""
    where: dict = {}
    for i, q in enumerate(map(bytes, p)):
        where.setdefault(q, []).append(i)
    out, last, first = [], -1, None
    n = len(p)
    for q in map(bytes, v):
        for i in where.get(q, ()):
            at = i if first is None or i > last else i + n
            if first is None or last < at < first + n:
                out.append(at)
                last = at
                first = at if first is None else first
                break
    return out


def tidy(p, fixed=None):
    """See above. `p`: a closed line, a point for about every pixel, `fixed`: the points that stay where they are."""
    n = len(p)
    if n < 8:
        return p
    if n > 60:
        cx, cy, r = _circle_lsq(p[:, 0], p[:, 1])
        off = np.abs(np.hypot(p[:, 0] - cx, p[:, 1] - cy) - r)
        if np.percentile(off, 97) < 0.4 and off.max() < 2 * NEAR:
            t = np.linspace(0, 2 * math.pi, max(90, int(2 * math.pi * r / 3)), endpoint=False)
            return np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)])
    p32 = np.ascontiguousarray(p.astype(np.float32))
    at = _places(p32, np.ascontiguousarray(cv2.approxPolyDP(p32, 0.35, True).reshape(-1, 2)))
    if len(at) < 3:
        return p
    at = np.array(at)
    v = p[at % n]
    m = len(at)
    way = np.roll(v, -1, axis=0) - v                         # the piece from corner j to the next one
    long_ = np.hypot(way[:, 0], way[:, 1])
    a = np.arctan2(way[:, 1], way[:, 0])
    turn = np.abs((a - np.roll(a, 1) + math.pi) % (2 * math.pi) - math.pi)      # how sharp corner j is
    end = np.append(at[1:], at[0] + n)
    lines: list = [None] * m
    sharp = math.radians(25)
    for j in range(m):
        if not (long_[j] >= 40 or long_[j] >= 8 and turn[j] > sharp and turn[(j + 1) % m] > sharp):
            continue
        i = np.arange(at[j], end[j] + 1) % n
        if fixed is not None and fixed[i[1:-1]].mean() > 0.5:
            continue
        q = p[i]
        d = np.minimum(np.hypot(*(q - q[0]).T), np.hypot(*(q - q[-1]).T))
        q = q[d > min(1.6, 0.2 * long_[j])]
        if len(q) < 4:
            continue
        c = q.mean(axis=0)
        u = np.linalg.svd(q - c, full_matrices=False)[2][0]
        if np.abs((q[:, 0] - c[0]) * u[1] - (q[:, 1] - c[1]) * u[0]).max() <= NEAR:
            lines[j] = (c, u)
    # everything that is no straight piece: smooth, its sharp corners kept
    g = np.exp(-0.5 * (np.arange(-4, 5) / 1.4) ** 2)
    g /= g.sum()
    k = np.arange(-4, n + 4) % n
    soft = np.column_stack([np.convolve(p[k, i], g, "valid") for i in (0, 1)])
    keep = np.zeros(n)
    for j in np.flatnonzero((turn > math.radians(38)) & (np.minimum(long_, np.roll(long_, 1)) > 2.2)):
        i = np.arange(at[j] - 5, at[j] + 6) % n
        keep[i] = np.maximum(keep[i], np.exp(-0.5 * (np.arange(-5, 6) / 1.8) ** 2))
    if fixed is not None:
        keep[fixed] = 1
    curve = p * keep[:, None] + soft * (1 - keep[:, None])

    def on_line(q, ln):
        c, u = ln
        return c + u * float((q - c) @ u)

    def meet(q, one, two):
        (c, u), (d, w) = one, two
        x = u[0] * w[1] - u[1] * w[0]
        if abs(x) > 0.15:
            s = ((d - c)[0] * w[1] - (d - c)[1] * w[0]) / x
            z = c + s * u
            if np.hypot(*(z - q)) < 1.8:
                return [z]
        return [on_line(q, one), on_line(q, two)]
    # two straight pieces with a blunt bit of a pixel or two between them meet in one point (the soft corner of a scan)
    point: dict = {}
    for j in range(m):
        one, two = lines[j - 1], lines[(j + 1) % m]
        if lines[j] is None and long_[j] < 3.2 and one is not None and two is not None and (fixed is None or not fixed[at[j] % n]):
            mid = (v[j] + v[(j + 1) % m]) / 2
            z = meet(mid, one, two)
            if len(z) == 1:
                point[j] = z[0]
    out = []
    for j in range(m):
        before, now = lines[j - 1], lines[j]
        if j in point:
            out.append(point[j])
        elif (j - 1) % m in point:
            pass
        elif now is not None:
            out += meet(v[j], before, now) if before is not None else [on_line(v[j], now)]
        else:
            if before is not None:
                out.append(on_line(v[j], before))
            out += list(curve[np.arange(at[j] + (before is not None), end[j]) % n])
    return np.array(out)
