"""Phase 133A – text that isn't a straight line across the page: round a seal, along a ribbon, on a leaning stamp (the
owner: "curved and slanted text editable … retype, and draw it back along the same curve").

A curve is unrolled into a flat strip, and a flat strip is a small scanned page: it is read, measured and changed by the
very same code as every straight line (scan_edit – only the changed words are drawn anew, in the look of the others, in
the picture itself). Then the strip is rolled back onto its curve; only pixels that changed are touched.

* `Path` – the middle line of a text (points in the picture's pixels) and how high the text is; `unroll()` / `roll_back()`.
* `find()` – where such text is: slanted and bent texts from the page's text detector (PP-OCR, text_areas), text between
  two circles from the circles themselves (the detector doesn't see a ring of letters).
* `read()` – what it says. A reading that isn't sure is kept as such ("unsure"): the text stays a picture until you type it –
  letters are never made up.
* `change()` – type something else: the new text on the same curve, at the same size; too long for the curve, its letters
  get a little narrower, and beyond that it says so.

NumPy / OpenCV on the processor only.
"""
from __future__ import annotations

import logging
import math

import cv2
import numpy as np

log = logging.getLogger(__name__)


class Path:
    """The middle line of a text, as evenly spaced points, and the height of the strip taken round it."""

    def __init__(self, pts, h: float, closed: bool = False):
        p = np.asarray(pts, np.float64)
        d = np.hypot(*np.diff(p, axis=0).T)
        s = np.concatenate(([0.0], np.cumsum(d)))
        self.length = float(s[-1])
        n = max(2, int(math.ceil(self.length / 2.0)) + 1)
        at = np.linspace(0, self.length, n)
        self.pts = np.stack([np.interp(at, s, p[:, 0]), np.interp(at, s, p[:, 1])], 1)
        self.h = float(h)
        self.closed = closed

    def frame(self, s):
        """Points of the line at the lengths `s`, and the direction square to it (towards the letters' feet)."""
        n = len(self.pts)
        t = np.asarray(s, np.float64) / max(1e-9, self.length) * (n - 1)
        i = np.clip(np.floor(t).astype(int), 0, n - 2)
        f = t - i
        p = self.pts[i] * (1 - f)[..., None] + self.pts[i + 1] * f[..., None]      # (past the ends: straight on)
        way = np.gradient(self.pts, axis=0)
        k = 5
        if n > 2 * k:
            pad = np.pad(way, ((k, k), (0, 0)), mode="edge")
            way = np.stack([np.convolve(pad[:, c], np.ones(2 * k + 1) / (2 * k + 1), "valid") for c in (0, 1)], 1)
        way /= np.maximum(1e-9, np.hypot(way[:, 0], way[:, 1]))[:, None]
        w = way[i] * (1 - f)[..., None] + way[i + 1] * f[..., None]
        w /= np.maximum(1e-9, np.hypot(w[..., 0], w[..., 1]))[..., None]
        return p, np.stack([-w[..., 1], w[..., 0]], -1)

    def box(self, grow: float = 0.0) -> tuple[float, float, float, float]:
        p, n = self.frame(np.linspace(0, self.length, max(2, len(self.pts))))
        q = np.concatenate([p + n * (self.h / 2 + grow), p - n * (self.h / 2 + grow)])
        return float(q[:, 0].min()), float(q[:, 1].min()), float(q[:, 0].max()), float(q[:, 1].max())


def unroll(img, path: Path, up: float = 2.0):
    """The strip along a path, flat: `up` pixels for one of the picture's."""
    L = path.length
    W, H = max(4, round(L * up)), max(4, round(path.h * up))
    s = (np.arange(W) + 0.5) / up
    p, n = path.frame(s)
    v = (np.arange(H) + 0.5) / up - path.h / 2
    mx = (p[:, 0][None] + n[:, 0][None] * v[:, None] - 0.5).astype(np.float32)
    my = (p[:, 1][None] + n[:, 1][None] * v[:, None] - 0.5).astype(np.float32)
    return cv2.remap(img, mx, my, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def _strip_of(path: Path, shape, up: float):
    """For the picture's pixels near a path: where each lies in the strip (map x, map y) and which are near at all:
    (x0, y0, x1, y1, mx, my, near)."""
    H, W = shape[:2]
    x0, y0, x1, y1 = path.box(2)
    x0, y0, x1, y1 = max(0, int(x0)), max(0, int(y0)), min(W, int(x1) + 2), min(H, int(y1) + 2)
    if x1 <= x0 or y1 <= y0:
        return None
    step = 1.0
    n = max(2, int(path.length / step) + 1)
    s = np.linspace(0, path.length, n)
    p, nn = path.frame(s)
    best = np.full((y1 - y0, x1 - x0), np.inf, np.float32)
    S = np.zeros_like(best)
    V = np.zeros_like(best)
    r = path.h / 2 + 2
    for a in range(0, n, 24):                                # (a piece of the line at a time: only the pixels beside it)
        b = min(n, a + 25)
        q = p[a:b]
        bx0, by0 = max(x0, int(q[:, 0].min() - r)), max(y0, int(q[:, 1].min() - r))
        bx1, by1 = min(x1, int(q[:, 0].max() + r) + 2), min(y1, int(q[:, 1].max() + r) + 2)
        if bx1 <= bx0 or by1 <= by0:
            continue
        gx, gy = np.meshgrid(np.arange(bx0, bx1) + 0.5, np.arange(by0, by1) + 0.5)
        d = (gx[..., None] - q[:, 0]) ** 2 + (gy[..., None] - q[:, 1]) ** 2
        k = np.argmin(d, -1)
        m = np.take_along_axis(d, k[..., None], -1)[..., 0]
        dx, dy = gx - q[k, 0], gy - q[k, 1]
        nk = nn[a:b][k]
        along = dx * nk[..., 1] - dy * nk[..., 0]            # (exactly where between two points)
        across = dx * nk[..., 0] + dy * nk[..., 1]
        sl = np.s_[by0 - y0:by1 - y0, bx0 - x0:bx1 - x0]
        new = (m < best[sl]) & (np.abs(along) < 1.6 * step + 0.02 * r)
        best[sl] = np.where(new, m, best[sl])
        S[sl] = np.where(new, s[a:b][k] + along, S[sl])
        V[sl] = np.where(new, across, V[sl])
    near = np.isfinite(best) & (np.abs(V) < path.h / 2)
    mx = (S * up - 0.5).astype(np.float32)
    my = ((V + path.h / 2) * up - 0.5).astype(np.float32)
    return x0, y0, x1, y1, mx, my, near


def roll_back(img, path: Path, was, now, up: float = 2.0):
    """The changed strip `now` (it `was` that) laid back onto the picture: a copy of `img` in which only the pixels that differ
    are new."""
    got = _strip_of(path, img.shape, up)
    out = img.copy()
    if got is None:
        return out
    x0, y0, x1, y1, mx, my, near = got
    diff = np.abs(now.astype(np.int16) - was.astype(np.int16))
    diff = (diff.max(axis=2) if diff.ndim == 3 else diff) > 2
    if not diff.any():
        return out
    a = cv2.GaussianBlur(cv2.dilate(diff.astype(np.float32), np.ones((3, 3), np.uint8)), (0, 0), 0.6 * up)
    soft = cv2.GaussianBlur(now, (0, 0), 0.25 * up) if up > 1.6 else now        # (drawn smaller again: no jagged edges)
    new = cv2.remap(soft, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).astype(np.float32)
    al = np.clip(cv2.remap(a, mx, my, cv2.INTER_LINEAR), 0, 1) * near
    if img.ndim == 3:
        al = al[:, :, None]
    old = out[y0:y1, x0:x1].astype(np.float32)
    out[y0:y1, x0:x1] = np.clip(old * (1 - al) + new * al + 0.5, 0, 255).astype(np.uint8)
    return out


# ------------------------------------------------------------------ finding it
def _bend(x, y, w=None, most: int = 3, flat: float = 1.0):
    """A smooth line through points (y over x) that a few strays don't pull away: the lowest degree that fits."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    w = np.ones_like(x) if w is None else np.asarray(w, float)
    best = None
    lo, hi = float(x.min()), float(x.max())
    u = (x - (lo + hi) / 2) / max(1.0, (hi - lo) / 2)
    for deg in range(0 if len(x) < 2 else 1, most + 1):
        if len(np.unique(np.round(u, 3))) <= deg + 1 and deg > 1:
            break
        ww = w.copy()
        c = np.polyfit(u, y, min(deg, max(0, len(x) - 1)), w=np.sqrt(ww) + 1e-6)
        for _ in range(12):                                  # (least absolute differences, by weights)
            r = np.abs(y - np.polyval(c, u))
            ww = w / np.maximum(0.25 * flat, r)
            c = np.polyfit(u, y, min(deg, max(0, len(x) - 1)), w=np.sqrt(ww) + 1e-6)
        err = float(np.average(np.abs(y - np.polyval(c, u)), weights=w))
        if best is None or err < 0.72 * best[1] - 0.05 * flat:
            best = (c, err)
    c, err = best
    return (lambda v: np.polyval(c, (np.asarray(v, float) - (lo + hi) / 2) / max(1.0, (hi - lo) / 2))), err


def _letters(strip, up: float = 1.0):
    """The ink of a strip's own text – what stands in its middle, not the rules above and below it: (mask of the letters,
    their boxes [(x0, y0, x1, y1)]) or None."""
    from . import scan_objects
    ink, fam, _paper = scan_objects.look(strip, clear=True)
    H, W = ink.shape
    n, lab, st, _c = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    mid = np.zeros(n, bool)
    heights = []
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        cy = y + h / 2
        if w > 0.45 * W and h < 0.3 * H or w > 8 * H and h < 0.6 * H and a < 0.35 * w * h:
            continue                                         # a rule
        if y <= 0 and y + h < 0.45 * H or y + h >= H and y > 0.55 * H:
            continue                                         # cut by the strip's edge: another line's
        if h >= 0.97 * H or a < 0.25 * w * h and (y <= 0 or y + h >= H) or a < 0.17 * w * h and w > 1.2 * H:
            continue                                         # … or a ribbon's edge: a thin line in a wide box
        if 0.2 * H < cy < 0.8 * H and h > 0.12 * H and a > 0.004 * H * H:
            mid[i] = True
            heights.append((h, w * h))
    if not heights:
        return None
    # one ink: the family most of the letters have
    fams = np.bincount(fam[mid[lab]].ravel(), minlength=5)
    fams[0] = 0
    colour = int(np.argmax(fams))
    share = np.bincount(lab.ravel(), weights=((fam == colour) & ink).ravel().astype(float), minlength=n) / \
        np.maximum(1, st[:, 4])
    mid &= share > 0.5
    if not mid.any():
        return None
    tall = float(np.median([int(st[i, 3]) for i in np.flatnonzero(mid) if st[i, 3] > 0.2 * H] or
                          [int(st[i, 3]) for i in np.flatnonzero(mid)]))
    y0 = min(int(st[i, 1]) for i in np.flatnonzero(mid) if st[i, 3] >= 0.5 * tall)
    y1 = max(int(st[i, 1] + st[i, 3]) for i in np.flatnonzero(mid) if st[i, 3] >= 0.5 * tall)
    for i in range(1, n):                                    # small signs with it: a dot, a comma, a chandrabindu
        x, y, w, h, a = (int(v) for v in st[i])
        if not mid[i] and share[i] > 0.5 and h < 0.6 * tall and w < 1.2 * tall and y > 0 and y + h < H and \
                y + h > y0 - 0.2 * tall and y < y1 + 0.3 * tall:
            mid[i] = True
    left = [i for i in np.flatnonzero(mid)]
    left.sort(key=lambda i: int(st[i, 0]))
    for end in (0, -1):                                      # (a ribbon's shading beside the last letter is no letter)
        while len(left) > 2:
            i = left[end]
            rest = [j for j in left if j != i]
            gap = min(int(st[j, 0]) for j in rest) - int(st[i, 0] + st[i, 2]) if end == 0 else \
                int(st[i, 0]) - max(int(st[j, 0] + st[j, 2]) for j in rest)
            if st[i, 3] < 0.55 * tall and gap > 0.16 * tall:
                mid[i] = False
                left = rest
            else:
                break
    boxes = [(int(st[i, 0]), int(st[i, 1]), int(st[i, 0] + st[i, 2]), int(st[i, 1] + st[i, 3]))
             for i in np.flatnonzero(mid)]
    return mid[lab] & (lab > 0), sorted(boxes)


def _refine(rgb, path: Path, bends: int) -> Path | None:
    """The path laid exactly through the middle of the letters that stand on it, and the strip as high as they need."""
    for turn in range(4):
        up = max(1.0, min(3.0, 90 / path.h))
        got = _letters(unroll(rgb, path, up))
        if got is None:
            return None
        _mask, boxes = got
        tall = sorted(b[3] - b[1] for b in boxes)
        big = float(np.median([t for t in tall if t > 0.4 * tall[-1]]))
        main = [b for b in boxes if b[3] - b[1] > 0.55 * big]
        if not main:
            return None
        x = np.array([(b[0] + b[2]) / 2 for b in main for _ in (0, 1, 2)])
        x[0::3] = [b[0] for b in main]
        x[2::3] = [b[2] for b in main]
        # where the letters stand along a long word (Bengali: one piece), column by column
        xs, tops, feet, ws = [], [], [], []
        for b in main:
            m = _mask[b[1]:b[3], b[0]:b[2]]
            step = max(4, int(0.5 * big))
            for a in range(0, m.shape[1], step):
                rows = np.flatnonzero(m[:, a:a + step].any(1))
                if len(rows) and rows[-1] - rows[0] > 0.4 * big:
                    xs.append(b[0] + a + min(step, m.shape[1] - a) / 2)
                    tops.append(b[1] + rows[0])
                    feet.append(b[1] + rows[-1] + 1)
                    ws.append(min(step, m.shape[1] - a))
        if len(xs) < 2:
            return None
        top, e1 = _bend(xs, tops, ws, bends, big * 0.1)
        foot, e2 = _bend(xs, feet, ws, bends, big * 0.1)
        H = path.h * up
        high = float(np.median(foot(xs) - top(xs)))
        line = (lambda v: top(v) + high / 2) if e1 < 0.8 * e2 else (lambda v: foot(v) - high / 2)   # noqa: E731
        x0, x1 = min(b[0] for b in boxes) - 0.35 * high, max(b[2] for b in boxes) + 0.35 * high
        s = np.linspace(x0, x1, max(12, int((x1 - x0) / 6)))
        v = line(np.clip(s, min(xs), max(xs))) / up - path.h / 2
        p, n = path.frame(s / up)
        moved = float(np.abs(v).max())
        path = Path(p + n * v[:, None], max(12.0, 2.3 * high / up), path.closed)
        path.high = high / up
        if turn and moved < 0.03 * H / up:
            break
    return path


def _circles(ink, want: int = 6) -> list[tuple[float, float, float]]:
    """Circles drawn in a picture (a seal's rings), as (x, y, radius)."""
    h, w = ink.shape
    n, lab, st, _c = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    big = [i for i in range(1, n) if st[i, 2] > 0.3 * min(h, w) and st[i, 3] > 0.3 * min(h, w)]
    if not big:
        return []
    m = np.isin(lab, big).astype(np.uint8)
    edge = m & (1 - cv2.erode(m, np.ones((3, 3), np.uint8)))
    ys, xs = np.nonzero(edge)
    if len(xs) < 40:
        return []
    rng = np.random.default_rng(7)
    if len(xs) > 9000:
        k = rng.choice(len(xs), 9000, replace=False)
        xs, ys = xs[k], ys[k]
    pts = np.stack([xs, ys], 1).astype(np.float64)
    out: list[tuple[float, float, float]] = []
    for _ in range(3 * want):
        if len(pts) < 40 or len(out) >= want:
            break
        best = (0, None)
        tri = pts[rng.integers(0, len(pts), (260, 3))]
        for a, b, c in tri:
            d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
            if abs(d) < 40:
                continue
            ux = ((a @ a) * (b[1] - c[1]) + (b @ b) * (c[1] - a[1]) + (c @ c) * (a[1] - b[1])) / d
            uy = ((a @ a) * (c[0] - b[0]) + (b @ b) * (a[0] - c[0]) + (c @ c) * (b[0] - a[0])) / d
            r = math.hypot(a[0] - ux, a[1] - uy)
            if not 0.12 * min(h, w) < r < 0.75 * max(h, w):
                continue
            near = np.abs(np.hypot(pts[:, 0] - ux, pts[:, 1] - uy) - r) < max(1.2, 0.012 * r)
            v = near.sum() / r
            if v > best[0]:
                best = (v, near)
        if best[1] is None:
            break
        q = pts[best[1]]
        A = np.column_stack([2 * q, np.ones(len(q))])        # (the best circle through all of them)
        sol, *_ = np.linalg.lstsq(A, (q ** 2).sum(1), rcond=None)
        x, y = float(sol[0]), float(sol[1])
        r = math.sqrt(max(1.0, float(sol[2]) + x * x + y * y))
        d = np.hypot(pts[:, 0] - x, pts[:, 1] - y)
        near = np.abs(d - r) < max(1.6, 0.016 * r)
        seen = np.zeros(72, bool)
        seen[(np.degrees(np.arctan2(pts[near, 1] - y, pts[near, 0] - x)) // 5).astype(int) % 72] = True
        pts = pts[~near]
        if seen.mean() >= 0.33:
            out.append((x, y, r))
    return out


def _arc(x: float, y: float, r: float, a: float, b: float) -> np.ndarray:
    t = np.linspace(a, b, max(16, int(abs(b - a) * r / 3)))
    return np.stack([x + r * np.cos(t), y + r * np.sin(t)], 1)


def _on_rings(rgb, ink) -> list[Path]:
    """Texts that run round a seal, between two of its circles (or just inside its only one)."""
    rings = _circles(ink)
    out: list[Path] = []
    done: list[tuple[float, float]] = []
    for x, y, _r in rings:
        same = sorted(r for cx, cy, r in rings if math.hypot(cx - x, cy - y) < 0.06 * r)
        if any(math.hypot(px - x, py - y) < 0.06 * same[-1] for px, py in done):
            continue
        done.append((x, y))
        for r0, r1 in zip(same, same[1:]):
            gap = r1 - r0
            if not 0.09 * r1 < gap < 0.6 * r1 or gap < 9:
                continue
            path = Path(_arc(x, y, (r0 + r1) / 2, math.pi / 2, 2.5 * math.pi), 0.94 * gap)   # (once round, from below)
            up = max(1.0, 60 / path.h)
            got = _letters(unroll(rgb, path, up))
            if got is None:
                continue
            boxes = [b for b in got[1] if b[3] - b[1] > 0.22 * path.h * up]
            runs: list[list] = []
            for b in boxes:                                  # letters close to each other are one text
                if runs and b[0] - max(q[2] for q in runs[-1]) < 1.05 * max(q[3] - q[1] for q in runs[-1]):
                    runs[-1].append(b)
                else:
                    runs.append([b])
            for run in runs:
                a, b = run[0][0] / up, max(q[2] for q in run) / up
                high = max(q[3] - q[1] for q in run) / up
                if b - a < 2.6 * high or len(run) < 2:
                    continue                                 # (a star, a dot between two texts)
                pad = 0.25 * high
                t0, t1 = (math.pi / 2 + 2 * math.pi * v / path.length for v in (a - pad, b + pad))
                arc = _arc(x, y, (r0 + r1) / 2, t0, t1)
                low = math.sin((t0 + t1) / 2) > 0.35         # in the lower half it is mostly written the other way round
                p = Path(arc[::-1] if low else arc, path.h)
                p.ring = True
                out.append(p)
    return out


def _on_blobs(prob, k: float, lean: float) -> list[Path]:
    """Slanted and bent texts from the detector's picture of where text is (`k` of its pixels for one of the picture's)."""
    seen = (prob > 0.3).astype(np.uint8)
    n, lab, st, _c = cv2.connectedComponentsWithStats(cv2.dilate(seen, np.ones((2, 2), np.uint8)), connectivity=4)
    out = []
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        if a < 60 or max(w, h) < 20:
            continue
        m = lab[y:y + h, x:x + w] == i
        ys, xs = np.nonzero(m)
        if prob[y:y + h, x:x + w][m].mean() < 0.45:
            continue
        pts = np.stack([xs, ys], 1).astype(float)
        c = pts.mean(0)
        _v, vec = np.linalg.eigh(np.cov((pts - c).T))
        way = vec[:, 1] * (1 if vec[0, 1] >= 0 else -1)
        nor = np.array([-way[1], way[0]])
        u, v = (pts - c) @ way, (pts - c) @ nor
        lo, hi = u.min(), u.max()
        bins = max(6, int((hi - lo) / 5))
        at = np.clip(((u - lo) / max(1e-6, hi - lo) * bins).astype(int), 0, bins - 1)
        cu, cv_, ch = [], [], []
        for b in range(bins):
            q = v[at == b]
            if len(q) > 2:
                cu.append(lo + (b + 0.5) * (hi - lo) / bins)
                cv_.append((q.min() + q.max()) / 2)
                ch.append(q.max() - q.min() + 1)
        if len(cu) < 4:
            continue
        high = float(np.median(ch))
        if hi - lo < 2.0 * high:
            continue
        bend, err = _bend(cu, cv_, None, 4, 0.1 * high)
        if err > 0.35 * high:
            continue
        s = np.linspace(lo - 0.5 * high, hi + 0.5 * high, 60)
        inner = np.clip(s, lo, hi)
        sag = float(np.ptp(bend(inner) - np.interp(inner, [lo, hi], bend(np.array([lo, hi])))))
        ang = math.degrees(math.atan2(way[1], way[0]))
        if abs(ang - lean) < 4.0 + math.degrees(math.atan2(0.2 * high, hi - lo)) and sag < 0.45 * high:
            continue                                         # a straight line across the page: read with the others
        if abs(ang) > 80:
            continue                                         # (standing text: which way up isn't known)
        slope = (bend(np.array([hi])) - bend(np.array([hi - 2 * high]))) / (2 * high), \
            (bend(np.array([lo + 2 * high])) - bend(np.array([lo]))) / (2 * high)
        yy = bend(inner) + np.where(s > hi, (s - hi) * slope[0], 0) + np.where(s < lo, (s - lo) * slope[1], 0)
        p = c + s[:, None] * way + yy[:, None] * nor + (x, y)
        out.append(Path((p + 0.5) / k, 3.4 * high / k))
    return out


def _even(path: Path) -> Path:
    """One smooth line through a path made of two pieces (they never meet exactly)."""
    t = np.linspace(0, path.length, len(path.pts))
    fx, _e = _bend(t, path.pts[:, 0], None, 4, 0.03 * path.h)
    fy, _e = _bend(t, path.pts[:, 1], None, 4, 0.03 * path.h)
    return Path(np.stack([fx(t), fy(t)], 1), path.h)


def _join(paths: list[Path]) -> list[Path]:
    """Two pieces of one text (the detector parts it at a wide gap) made one."""
    some = list(paths)
    again = True
    while again:
        again = False
        for a in some:
            for b in some:
                if a is b:
                    continue
                e, s = a.pts[-1], b.pts[0]
                wa, wb = a.pts[-1] - a.pts[-min(8, len(a.pts))], b.pts[min(7, len(b.pts) - 1)] - b.pts[0]
                wa, wb = wa / max(1e-6, np.hypot(*wa)), wb / max(1e-6, np.hypot(*wb))
                h = min(a.h, b.h)
                to = s - e
                along = float(to @ (wa + wb)) / 2
                if not -0.5 * h < along < 0.6 * h or wa @ wb < 0.96 or max(a.h, b.h) > 1.5 * h or \
                        abs(float(to @ np.array([-wa[1], wa[0]]))) > 0.14 * h:
                    continue
                q = b.pts[(b.pts - e) @ wa > 0]
                if not len(q):
                    continue
                new = _even(Path(np.concatenate([a.pts, q]), (a.h + b.h) / 2))
                some = [p for p in some if p is not a and p is not b] + [new]
                again = True
                break
            if again:
                break
    return some


def _prob(rgb, side: int = 1000):
    """(how sure the detector is of text at each pixel, its pixels for one of the picture's) – None: it isn't there."""
    from . import text_areas as ta
    ses = ta._get_session()
    if ses is None:
        return None
    h, w = rgb.shape[:2]
    k = min(2.0, side / max(h, w))
    H, W = max(32, round(h * k / 32) * 32), max(32, round(w * k / 32) * 32)
    x = cv2.resize(rgb[:, :, ::-1], (W, H), interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
    p = ses.run(None, {ses.get_inputs()[0].name: (x.astype(np.float32) / 127.5 - 1.0).transpose(2, 0, 1)[None]})[0][0, 0]
    return cv2.resize(p, (max(1, round(w * k)), max(1, round(h * k)))), k


def without(rgb, solids, k: float):
    """The page with its solid drawings (the lion in a seal) painted out: the detector sees text in a mane. `solids`: things
    of scan_objects.find(), looked for at `k` pixels for one of the picture's."""
    if not solids:
        return rgb
    H, W = rgb.shape[:2]
    out = rgb.copy()
    for t in solids:
        x0, y0, x1, y1 = (int(v / k) for v in t.box)
        x0, y0, x1, y1 = max(0, x0 - 4), max(0, y0 - 4), min(W, x1 + 4), min(H, y1 + 4)
        a = np.float32([[1 / k, 0, (t.box[0] - 0.5) / k - x0 - 0.5], [0, 1 / k, (t.box[1] - 0.5) / k - y0 - 0.5]])
        m = cv2.warpAffine(t.mask.astype(np.float32), a, (x1 - x0, y1 - y0)) > 0.3
        g = max(3, int(1.5 / k))
        m = cv2.dilate(m.astype(np.uint8), np.ones((2 * g + 1, 2 * g + 1), np.uint8)) > 0
        out[y0:y1, x0:x1][m] = _light(rgb[y0:y1, x0:x1])
    return out


def _light(piece):
    """The colour of the paper in a piece of picture."""
    g = piece.reshape(-1, 3)
    v = g.sum(1)
    return np.median(g[v >= np.percentile(v, 75)], axis=0).astype(np.uint8)


def find(rgb, things=(), turned=(), lean: float = 0.0, lines=()) -> list[Path]:
    """The curved and slanted texts of a page: in its stamps, seals and emblems (`things`: their boxes in the picture's
    pixels), and slanted lines lying free on it (`turned`: the detector's four-cornered boxes). `lines`: the boxes of the straight
    lines that were read already."""
    from . import scan_objects
    H, W = rgb.shape[:2]
    found: list[Path] = []
    things = [b for i, b in enumerate(things) if not any(     # (a ribbon inside its emblem: looked at once)
        j != i and c[0] <= b[0] + 3 and c[1] <= b[1] + 3 and c[2] >= b[2] - 3 and c[3] >= b[3] - 3 and c != b
        for j, c in enumerate(things))]
    for box in things:
        pad = 0.02 * max(H, W)
        x0, y0, x1, y1 = max(0, int(box[0] - pad)), max(0, int(box[1] - pad)), min(W, int(box[2] + pad)), \
            min(H, int(box[3] + pad))
        if min(x1 - x0, y1 - y0) < 24:
            continue
        piece = np.ascontiguousarray(rgb[y0:y1, x0:x1])
        q = min(1.0, 900 / max(piece.shape[:2]))
        small = cv2.resize(piece, None, fx=q, fy=q, interpolation=cv2.INTER_AREA) if q < 1 else piece
        ink = scan_objects.look(small, clear=True)[0]
        some = []
        for p in _on_rings(small, ink):
            r = Path(p.pts / q, p.h / q)
            r.ring = True
            some.append(r)
        got = _prob(piece)
        if got is not None:
            some += _join(_on_blobs(got[0], got[1], lean))
        for p in some:
            p2 = Path(p.pts + (x0, y0), p.h)
            p2.ring = getattr(p, "ring", False)
            found.append(p2)
    for b in turned:
        b = np.asarray(b, float)
        mid = [(b[0] + b[3]) / 2, (b[1] + b[2]) / 2]
        if any(tx0 <= (mid[0][0] + mid[1][0]) / 2 <= tx1 and ty0 <= (mid[0][1] + mid[1][1]) / 2 <= ty1
               for tx0, ty0, tx1, ty1 in things):
            continue
        high = (np.hypot(*(b[3] - b[0])) + np.hypot(*(b[2] - b[1]))) / 2
        if np.hypot(*(mid[1] - mid[0])) < 1.5 * high or abs(math.degrees(math.atan2(*(mid[1] - mid[0])[::-1]))) > 80:
            continue
        found.append(Path(mid, 1.6 * high))
    out: list[Path] = []
    for p in found:
        e = p.pts[-1] - p.pts[0]                             # (how far it bows away from the straight line between its ends)
        bow = 0.0 if getattr(p, "ring", False) else \
            float(np.abs((p.pts - p.pts[0]) @ np.array([-e[1], e[0]])).max() / max(1.0, np.hypot(*e)))
        good = _refine(rgb, p, 3 if getattr(p, "ring", False) else 1 if bow < 0.05 * p.h else 4)
        if good is None or good.length < 1.8 * good.high or good.high < 5 or good.h > 1.8 * p.h:
            continue
        q = good.pts[::max(1, len(good.pts) // 40)]
        if any(np.mean((q[:, 0] > x0) & (q[:, 0] < x1) & (q[:, 1] > y0) & (q[:, 1] < y1)) > 0.6 for x0, y0, x1, y1 in lines):
            continue                                         # (a straight line that was read with the page)
        good.ring = getattr(p, "ring", False)
        out.append(good)
    keep: list[Path] = []
    for p in sorted(out, key=lambda p: -p.length):
        q = p.pts[::max(1, len(p.pts) // 40)]                # (inside one that is there already – or across several)
        near = np.zeros(len(q), bool)
        for o in keep:
            near |= np.sqrt(((q[:, None] - o.pts[None]) ** 2).sum(-1)).min(1) < 0.75 * o.high
        if near.mean() > 0.45:
            continue
        keep.append(p)
    return sorted(keep, key=lambda p: (float(p.pts[:, 1].mean()), float(p.pts[0, 0])))


# ------------------------------------------------------------------ reading it
HIGH = 56.0                      # the strips are read with letters this many pixels high …
SAME = 0.72                       # two readings this much alike say the same
QUOTES = "'\"`‘’“”"
SECOND = 0.8                     # … a second time this much smaller (a reading that changes isn't sure) …
DOT = 300 / 72                   # … and one of their "points" is so many pixels (a scan at 300 dpi)


def _clean(strip):
    """A strip with nothing on it but its own letters (rules and the letters of other lines painted out)."""
    from . import scan_fill, scan_objects
    got = _letters(strip)
    if got is None:
        return None
    k = np.ones((3, 3), np.uint8)
    own = cv2.dilate(got[0].astype(np.uint8), k, iterations=2) > 0
    ink, _fam, paper = scan_objects.look(strip)
    rest = ink & ~own
    return scan_fill.paint_paper(strip, cv2.dilate(rest.astype(np.uint8), k).astype(bool) & ~own, paper) if rest.any() else strip


def _alike(a: str, b: str) -> float:
    import difflib
    a, b = ("".join(c for c in t.casefold() if c.isalnum() or "\u0900" <= c <= "\u0dff") for t in (a, b))
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() if a or b else 0.0


def read(rgb, paths: list[Path], langs: list[str], tess: str, folder: str, quality: str = "fast", stop=None) -> list[dict]:
    """What the texts on `paths` say: [{"path", "flat": the line as scan_edit measures it (in the strip's own points), "up",
    "sure"}]. All strips are read together, as one small page."""
    import os
    import tempfile

    import pymupdf as fitz

    from . import scan_edit
    strips = []
    for p in paths:
        up = min(6.0, max(1.0, HIGH / p.high))
        s = _clean(unroll(rgb, p, up))
        strips.append((p, up, s))
    good = [(p, up, s) for p, up, s in strips if s is not None]
    if not good:
        return []
    W = max(s.shape[1] for _p, _u, s in good) + 120
    rows, y = [], 60
    for _p, _u, s in good:
        rows.append(y)
        y += s.shape[0] + 40
    page = np.empty((y + 40, W, 3), np.uint8)
    page[:] = np.median(np.concatenate([s.reshape(-1, 3)[::97] for _p, _u, s in good]), axis=0)
    for (_p, _u, s), y0 in zip(good, rows):
        h, w = s.shape[:2]
        edge = s.astype(np.float32) + (page[0, 0].astype(np.float32) - _light(s))      # (one paper for all of them …
        a = np.ones((h, w), np.float32)                      #  … and it fades into it: no edge to read)
        a[:5] *= np.linspace(0, 1, 5)[:, None]
        a[-5:] *= np.linspace(1, 0, 5)[:, None]
        a[:, :5] *= np.linspace(0, 1, 5)[None]
        a[:, -5:] *= np.linspace(1, 0, 5)[None]
        at = page[y0:y0 + h, 60:60 + w]
        page[y0:y0 + h, 60:60 + w] = np.clip(edge * a[:, :, None] + at * (1 - a[:, :, None]), 0, 255).astype(np.uint8)
    fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=folder or None)
    os.close(fd)
    try:
        doc = fitz.open()
        pg = doc.new_page(width=W / DOT, height=page.shape[0] / DOT)
        pg.insert_image(pg.rect, stream=cv2.imencode(".png", page[:, :, ::-1])[1].tobytes())
        doc.save(tmp)
        doc.close()
        res = scan_edit.recognise(tmp, 0, None, langs, quality, stop=stop, curved=False)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    if stop is not None and stop.is_set():
        raise InterruptedError("stopped")
    small = cv2.resize(page, None, fx=SECOND, fy=SECOND, interpolation=cv2.INTER_AREA)
    again = scan_edit._ocr_words(np.ascontiguousarray(small), "+".join(langs), tess)
    out = []
    for (p, up, s), y0 in zip(good, rows):
        top, low = y0 / DOT, (y0 + s.shape[0]) / DOT
        mine = [ln for ln in res["lines"] if top <= (ln["top"] + ln["base"]) / 2 <= low]
        second = " ".join(w[4] for w in sorted((w for w in again if y0 <= (w[1] + w[3]) / 2 / SECOND <= y0 + s.shape[0]),
                                               key=lambda w: w[0]))
        flat = _one_line(mine)
        if flat is not None:
            for w in flat["words"]:
                w["x"] = [round(w["x"][0] - 60 / DOT, 2), round(w["x"][1] - 60 / DOT, 2)]
            flat["rect"] = [flat["rect"][0] - 60 / DOT, flat["rect"][1] - top, flat["rect"][2] - 60 / DOT, flat["rect"][3] - top]
            for k in ("base", "top", "bottom"):
                flat[k] = round(flat[k] - top, 2)
            for k in ("lim", "near"):
                flat.pop(k, None)
        text = " ".join(w["t"] for w in flat["words"]) if flat else ""
        found = _letters(s)
        if found is None:
            continue
        whole = flat is not None and flat["rect"][2] - flat["rect"][0] > 0.86 * (found[1][-1][2] - found[1][0][0]) / DOT
        if not whole or _alike(text, second) < SAME:         # (word by word: a bold line alone passes for a drawing)
            words = _by_words(s, found, langs, tess, 1.0)
            one = " ".join(w["t"] for w in words)
            if whole and _alike(text, one) >= SAME:
                second = one
            else:
                again2 = " ".join(w["t"] for w in _by_words(s, found, langs, tess, 0.75))
                log.debug("curve: %r | %r | %r", text, one, again2)
                if _alike(one, again2) >= SAME and all(any(c.isalnum() for c in w["t"]) for w in words):
                    flat = dict(_blank(s, found, p.high * up / DOT), words=words)
                    if len(words) > 2:
                        flat["gap"] = round(float(np.median([b["x"][0] - a["x"][1] for a, b in zip(words, words[1:])])), 2)
                    flat["rect"] = [words[0]["x"][0], flat["rect"][1], words[-1]["x"][1], flat["rect"][3]]
                    flat.pop("look")                         # (measured when it is typed on: scan_look.of_line)
                    text, second = one, again2
        if flat is None:
            out.append({"path": p, "flat": None, "up": up, "sure": False})
            continue
        some, other = text.split(), second.split()           # (two versions of a word: the one with more letters – a sign was
        if len(some) == len(other) == len(flat["words"]):    #  overlooked in the other)
            for w, o in zip(flat["words"], other):
                if len(o) > len(w["t"]) and _alike(o, w["t"]) >= 0.8 and not set(o) & set(QUOTES):
                    w["t"] = o
            text = " ".join(w["t"] for w in flat["words"])
        if not any(c in second for c in QUOTES):             # (a speck read as a quotation mark)
            for w in flat["words"]:
                w["t"] = w["t"].strip(QUOTES) or w["t"]
            text = " ".join(w["t"] for w in flat["words"])
        _measure_look(flat, s)
        flat["top"] = round(min(flat["top"], min(b[1] for b in found[1]) / DOT), 2)        # (the tail of a comma, too)
        flat["bottom"] = round(max(flat["bottom"], (max(b[3] for b in found[1]) + 1) / DOT), 2)
        out.append({"path": p, "flat": flat, "up": up, "sure": _sure(text, second, flat, s, langs), "second": second})
    return out


def _measure_look(flat: dict, strip) -> None:
    """The look of a strip's letters (scan_look), bold told from the letters themselves: on a page the bold words stand out
    from the others, on a stamp all of them are."""
    from . import scan_look
    gray = cv2.cvtColor(strip, cv2.COLOR_RGB2GRAY)
    try:
        if not flat.get("look"):
            scan_look.fit([flat], gray, DOT, 0.0, 0.0)
        lk = flat.get("look") or {}
        heavy = float((lk.get("l") or [0, 0, 0, 1.0])[3])
        if heavy >= 1.28 and not any(w.get("b") for w in flat["words"]):
            for w in flat["words"]:
                w["b"] = 1
            flat.pop("look", None)
            scan_look.fit([flat], gray, DOT, 0.0, 0.0)
        for w in flat["words"]:
            w.pop("_fit", None)
    except Exception:  # noqa: BLE001 – (measured when it is typed on)
        flat.pop("look", None)


def _by_words(strip, found, langs, tess: str, q: float) -> list[dict]:
    """The strip's words read one under another: [{"t", "x" (its ink, in points), "b", "k"}]."""
    from . import scan_edit
    _mask, boxes = found
    tall = max(b[3] - b[1] for b in boxes)
    high = float(np.median([b[3] - b[1] for b in boxes if b[3] - b[1] > 0.4 * tall]))
    boxes = [b for b in boxes if b[3] - b[1] > 0.12 * high or b[2] - b[0] > 0.12 * high]       # (specks)
    joined = float(np.median([(b[2] - b[0]) / max(1, b[3] - b[1]) for b in boxes])) > 1.2        # (Bengali, Hindi: a word is
    gap = (0.1 if joined else 0.2) * high                                                      #  one piece)
    runs: list[list[int]] = []
    for b in boxes:
        if runs and b[0] - runs[-1][1] < gap:
            runs[-1][1] = max(runs[-1][1], b[2])
        else:
            runs.append([b[0], b[2]])
    pad = 22
    H = strip.shape[0] + 2 * pad
    W = max(b - a for a, b in runs) + 2 * pad + 12
    page = np.empty((H * len(runs), W, 3), np.uint8)
    page[:] = _light(strip)
    for i, (a, b) in enumerate(runs):
        t = strip[:, max(0, a - 5):b + 5]
        page[i * H + pad:i * H + pad + t.shape[0], pad:pad + t.shape[1]] = t
    if q != 1.0:
        page = cv2.resize(page, None, fx=q, fy=q, interpolation=cv2.INTER_AREA)
    got = scan_edit._ocr_words(np.ascontiguousarray(page), "+".join(langs), tess)
    out = []
    for i, (a, b) in enumerate(runs):
        mine = sorted((w for w in got if i * H <= (w[1] + w[3]) / 2 / q < (i + 1) * H), key=lambda w: w[0])
        t = "".join(w[4] for w in mine).strip()
        if not any(c.isalnum() for c in t) and b - a < 1.5 * high and 0 < i < len(runs) - 1:
            # a letter alone is often overlooked: read once more between its neighbours
            x0, x1 = runs[i - 1][0], runs[i + 1][1]
            part = strip[:, max(0, x0 - 5):x1 + 5]
            some = np.empty((part.shape[0] + 2 * pad, part.shape[1] + 2 * pad, 3), np.uint8)
            some[:] = _light(strip)
            some[pad:pad + part.shape[0], pad:pad + part.shape[1]] = part
            c0, c1 = a - x0 + pad, b - x0 + pad
            near = [w for w in scan_edit._ocr_words(some, "+".join(langs), tess)
                    if c0 - 0.3 * high < (w[0] + w[2]) / 2 < c1 + 0.3 * high]
            t = "".join(w[4] for w in near).strip() or t
        t = t or "?"
        out.append({"t": t, "x": [round(a / DOT, 2), round(b / DOT, 2)], "b": 0, "k": "img"})
    while len(out) > 1 and out[-1]["t"] == "?" and runs[len(out) - 1][1] - runs[len(out) - 1][0] < high:
        out.pop()                                            # (a ribbon's shading beside the last word)
    while len(out) > 1 and out[0]["t"] == "?" and (out[0]["x"][1] - out[0]["x"][0]) * DOT < high:
        out.pop(0)
    heavy = _blank(strip, found, high / DOT)["heavy"]
    for w in out:
        w["b"] = heavy
    return out


def _one_line(lines: list[dict]) -> dict | None:
    """The lines read in one strip as one (a wide gap parts them; smaller strays above and below are dropped)."""
    if not lines:
        return None
    main = max(lines, key=lambda ln: sum(len(w["t"]) for w in ln["words"]))
    mine = [ln for ln in lines if abs(ln["base"] - main["base"]) < 0.4 * main["size"] and 0.6 < ln["size"] / main["size"] < 1.6]
    mine.sort(key=lambda ln: ln["words"][0]["x"][0])
    out = dict(main, words=[w for ln in mine for w in ln["words"]])
    out["words"].sort(key=lambda w: w["x"][0])
    out["rect"] = [min(ln["rect"][0] for ln in mine), min(ln["rect"][1] for ln in mine),
                   max(ln["rect"][2] for ln in mine), max(ln["rect"][3] for ln in mine)]
    out["top"], out["bottom"] = min(ln["top"] for ln in mine), max(ln["bottom"] for ln in mine)
    looks = [ln.get("look") for ln in mine]
    if any(looks) and len(mine) > 1:                         # (each script's look from the line that has it)
        out["look"] = dict(main.get("look") or next(k for k in looks if k))
    return out


def _sure(text: str, second: str, flat: dict, strip, langs) -> bool:
    """Whether a reading can be trusted: read twice (at two sizes) it says the same, it covers the letters that are there, and
    it isn't noise."""
    letters = sum(c.isalnum() or "\u0900" <= c <= "\u0dff" for c in text)
    if letters < 3:
        return False
    got = _letters(strip)
    if got is not None:
        x0, x1 = min(b[0] for b in got[1]) / DOT, max(b[2] for b in got[1]) / DOT
        have = flat["rect"][2] - flat["rect"][0]
        if have < 0.8 * (x1 - x0):
            return False
    log.debug("sure? %r | %r | %.2f", text, second, _alike(text, second))
    return _alike(text, second) >= SAME


# ------------------------------------------------------------------ kept with the page's other lines
def _part(pts, a: float, b: float):
    """The stretch of a line of points between two lengths."""
    p = np.asarray(pts, float)
    s = np.concatenate(([0.0], np.cumsum(np.hypot(*np.diff(p, axis=0).T))))
    at = np.linspace(max(0.0, a), min(s[-1], b), max(2, int(abs(b - a) / 4) + 2))
    return np.stack([np.interp(at, s, p[:, 0]), np.interp(at, s, p[:, 1])], 1)


def _grown(rgb, path: Path) -> tuple[Path, float]:
    """The path carried on at both ends over free paper (a longer text has somewhere to go): (path, where the old one starts)."""
    high = path.high
    most = min(1.2 * path.length + 4 * high, 0.9 * max(rgb.shape[:2]))
    n = max(8, int(most / 2))
    p = path.pts
    k = min(len(p) - 1, max(6, int(0.3 * len(p))))
    step = path.length / (len(p) - 1)
    ends = []
    for q in (p[k::-1], p[-k - 1:]):                         # (looking outwards: the start, the end)
        a = np.arctan2(*(np.diff(q, axis=0).T[::-1]))
        a = np.unwrap(a)
        turn = float(np.polyfit(np.arange(len(a)), a, 1)[0]) if getattr(path, "ring", False) and len(a) > 3 else 0.0
        if getattr(path, "ring", False):
            most = min(most, 0.46 * (2 * math.pi * step / max(1e-6, abs(turn)) - path.length))
        ang = float(np.median(a[-5:])) + turn * np.arange(1, n + 1) + (2 * turn if turn else 0)
        ends.append(q[-1] + np.cumsum(np.stack([np.cos(ang), np.sin(ang)], 1) * step, 0))
    out, start = [p], 0.0
    H, W = rgb.shape[:2]
    for i, more in enumerate(ends):
        more = more[:max(1, int(most / step))]
        ok = (more[:, 0] > 3) & (more[:, 0] < W - 3) & (more[:, 1] > 3) & (more[:, 1] < H - 3)
        more = more[:int(np.argmin(ok)) if not ok.all() else len(more)]
        if len(more) < 4:
            continue
        line = np.concatenate([p[-1:] if i else p[:1], more])
        probe = Path(line if i else line[::-1], 1.15 * high)
        up = max(1.0, 24 / high)
        from . import scan_objects
        ink = scan_objects.look(unroll(rgb, probe, up), near=None, clear=True)[0]
        cols = np.flatnonzero(ink.sum(0) > 0.06 * ink.shape[0])
        free = probe.length if not len(cols) else (cols[0] / up if i else probe.length - (cols[-1] + 1) / up)
        free = max(0.0, free - 0.3 * high)
        keep = more[:int(free / step)]
        if len(keep) < 2:
            continue
        if i:
            out.append(keep)
        else:
            out.insert(0, keep[::-1])
            start = float(np.hypot(*np.diff(np.concatenate([keep[::-1], p[:1]]), axis=0).T).sum())
    new = Path(np.concatenate(out), path.h, False)
    new.high, new.ring = path.high, getattr(path, "ring", False)
    return new, start


def as_line(got: dict, rgb, z: float, ox: float, oy: float) -> dict | None:
    """A reading as one of the page's recognised lines (scan_edit keeps them with the page): its path in points, and its strip's
    own flat line. None: nothing there worth keeping."""
    path, flat, up = got["path"], got["flat"], got["up"]
    wide, start = _grown(rgb, path)
    text = " ".join(w["t"] for w in flat["words"]) if flat else ""
    strip = unroll(rgb, path, up)
    found = _letters(strip)
    if found is None:
        return None
    boxes = found[1]
    real = [b for b in boxes if b[3] - b[1] > 0.4 * path.high * up]
    if not got["sure"] and (path.length < 3.5 * path.high or len(real) < 3 and path.length < 5 * path.high):
        return None                                          # (a star, a leaf – not a text)
    x0, x1 = min(b[0] for b in boxes) / DOT, max(b[2] for b in boxes) / DOT
    unsure = not got["sure"]
    if flat is None or unsure:                               # never made up: it stays a picture until something is typed
        old = flat
        flat = _blank(strip, found, path.high * up / DOT)
        if old and old.get("look") and 0.75 < old["size"] / flat["size"] < 1.33:
            flat["look"], flat["size"] = old["look"], old["size"]
        flat["words"] = [{"t": "\ufffd", "x": [round(x0, 2), round(x1, 2)], "b": flat["heavy"], "k": "img"}]
        text = ""
    shift = start * up / DOT
    flat = dict(flat, align="center", id=1)
    _keep_apart(flat, strip, found)
    flat["words"] = [dict(w, x=[round(v + shift, 2) for v in w["x"]]) for w in flat["words"]]
    flat["rect"] = [round(flat["words"][0]["x"][0], 2), round(flat["rect"][1], 2), round(flat["words"][-1]["x"][1], 2),
                    round(flat["rect"][3], 2)]
    k = up * z / DOT
    pts = wide.pts[::max(1, int(round(5 * z / 4)))]
    if (pts[-1] != wide.pts[-1]).any():
        pts = np.concatenate([pts, wide.pts[-1:]])
    ln = {"path": {"pts": [[round(float(x) / z + ox, 2), round(float(y) / z + oy, 2)] for x, y in pts],
                   "h": round(path.h / z, 2)},
          "k": round(k, 5), "flat": flat, "unsure": int(unsure), "font": flat["font"], "serif": flat.get("serif", False),
          "mono": False, "ink": flat["ink"], "inkv": flat["inkv"], "paper": flat["paper"], "paperv": flat["paperv"],
          "gap": round(flat.get("gap", 0.28 * flat["size"]) / k, 2), "align": "center", "z": round(z, 3), "full": 0,
          "size": round(flat["size"] / k, 1), "words": [], "seen": text}
    place(ln)
    return ln


def _keep_apart(flat: dict, strip, found) -> None:
    """Another line close above or below (a stamp's two lines): the border between them, as scan_edit keeps it for the lines of a
    page – changing one never touches the other."""
    from . import scan_objects
    own = cv2.dilate(found[0].astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    ink = scan_objects.look(strip, clear=True)[0]
    rest = ink & ~own
    x0, x1 = max(0, int(flat["rect"][0] * DOT)), int(flat["rect"][2] * DOT) + 1
    rows = rest[:, x0:x1].sum(1) > 0.012 * max(1, x1 - x0)
    base, top = int(flat["base"] * DOT), int(flat["top"] * DOT)
    high = max(4, base - top)
    lim, near = [None, None], [None, None]
    below = np.flatnonzero(rows[base:])
    if len(below) and base + below[0] < flat["bottom"] * DOT + 0.35 * high:
        a, b = base + 1, min(len(rows) - 1, base + int(below[0]) + max(2, int(0.12 * high)))
        n = ink[a:b, x0:x1].sum(1) if b > a else None
        if n is not None:
            low = np.flatnonzero(n == n.min())
            lim[1] = round((a + float(low[-1]) + 0.5) / DOT, 2)
            near[1] = round((base + int(below[0]) + 0.2 * high) / DOT, 2)
    above = np.flatnonzero(rows[:max(0, top + int(0.3 * high))])
    if len(above) and above[-1] > flat["top"] * DOT - 0.35 * high:
        a, b = max(0, int(above[-1]) - max(2, int(0.12 * high))), top + int(0.35 * high)
        n = ink[a:b, x0:x1].sum(1)
        low = np.flatnonzero(n == n.min())
        lim[0] = round((a + float(low[0]) + 0.5) / DOT, 2)
        near[0] = round((int(above[-1]) - 0.2 * high) / DOT, 2)
    if lim != [None, None]:
        flat["lim"], flat["near"] = lim, near
        flat["top"] = max(flat["top"], lim[0]) if lim[0] is not None else flat["top"]
        flat["bottom"] = min(flat["bottom"], lim[1]) if lim[1] is not None else flat["bottom"]


def _blank(strip, found, high: float) -> dict:
    """The line of a strip that couldn't be read: where its letters stand, how high and heavy they are, their ink."""
    from . import scan_edit, scan_objects
    mask, boxes = found
    big = [b for b in boxes if b[3] - b[1] > 0.6 * high * DOT] or boxes
    top, base = float(np.median([b[1] for b in big])) / DOT, float(np.median([b[3] for b in big])) / DOT
    paper = scan_objects.look(strip)[2]
    ink = np.median(strip[mask & (paper[1] >= np.percentile(paper[1][mask], 60))], axis=0)
    light = _light(strip)
    size = round((base - top) / 0.72, 1)
    heavy = scan_edit._stroke(mask) / DOT / max(1.0, size) > 0.125
    wide = [(b[2] - b[0]) / max(1, b[3] - b[1]) for b in big]
    sx = 0.8 if np.median(wide) < 0.62 else 1.0
    ln = {"size": size, "base": round(base, 2), "top": round(top - 0.05 * size, 2), "bottom": round(base + 0.1 * size, 2),
          "rect": [min(b[0] for b in boxes) / DOT, top, max(b[2] for b in boxes) / DOT, base], "font": "Arial", "serif": False,
          "mono": False, "ink": scan_edit._hex(ink), "paper": scan_edit._hex(light), "inkv": round(float(ink.mean())),
          "paperv": round(float(light.mean())), "gap": round(0.28 * size * sx, 2), "z": round(DOT, 3), "full": 0,
          "heavy": int(heavy)}
    ln["look"] = {"l": ["Arial", size, sx, 1.0], "b": [round(1.1 * size, 2), sx, 1.0], "d": [round(1.1 * size, 2), sx, 1.0]}
    return ln


def _path_of(ln: dict) -> Path:
    return Path(ln["path"]["pts"], ln["path"]["h"])


def place(ln: dict) -> None:
    """The box round the letters of a curved line, and its words with their places along the path (points)."""
    p, flat, k = _path_of(ln), ln["flat"], ln["k"]
    ws = flat["words"]
    a, b = (ws[0]["x"][0] / k, ws[-1]["x"][1] / k) if ws else (0.0, p.length)
    s = np.linspace(a, b, 60)
    q, n = p.frame(s)
    up, down = flat["top"] / k - p.h / 2, flat["bottom"] / k - p.h / 2
    c = np.concatenate([q + n * up, q + n * down])
    ln["rect"] = [round(float(v), 2) for v in (c[:, 0].min(), c[:, 1].min(), c[:, 0].max(), c[:, 1].max())]
    ln["top"], ln["bottom"] = ln["rect"][1], ln["rect"][3]
    ln["base"] = round(ln["rect"][3], 2)
    ln["words"] = [dict(w, x=[round(v / k, 2) for v in w["x"]]) for w in ws] if not ln.get("unsure") else []


def away(ln: dict, x: float, y: float) -> float:
    """How far a point is from a curved line's letters: under 1 – on them."""
    p, flat, k = _path_of(ln), ln["flat"], ln["k"]
    ws = flat["words"]
    d = np.hypot(p.pts[:, 0] - x, p.pts[:, 1] - y)
    i = int(np.argmin(d))
    s = i / (len(p.pts) - 1) * p.length
    half = 0.62 * max(1.0, (flat["bottom"] - flat["top"]) / k)
    if ws and not ws[0]["x"][0] / k - half < s < ws[-1]["x"][1] / k + half:
        return 9.0
    return float(d[i]) / half


def band(ln: dict, grow: float = 0.0):
    """The outline of a curved line's letters: points round it (display coordinates)."""
    p, flat, k = _path_of(ln), ln["flat"], ln["k"]
    ws = flat["words"]
    a, b = (ws[0]["x"][0] / k, ws[-1]["x"][1] / k) if ws else (0.0, p.length)
    s = np.linspace(a - grow, b + grow, 80)
    q, n = p.frame(s)
    up, down = flat["top"] / k - p.h / 2 - grow, flat["bottom"] / k - p.h / 2 + grow
    return np.concatenate([q + n * up, (q + n * down)[::-1]])


def bend_points(ln: dict, xs, ys):
    """Points of the flat strip (its own points) → where they lie on the page (display coordinates)."""
    p, k = _path_of(ln), ln["k"]
    q, n = p.frame(np.asarray(xs, float) / k)
    return q + n * (np.asarray(ys, float)[:, None] / k - p.h / 2)


# ------------------------------------------------------------------ typing something else on it
def redraw(img, to_px, ln: dict, text: str, family=None, scale: float = 1.0, color=None, bold=None, italic=None):
    """`text` on the curve of `ln`, in the picture `img` (`to_px`: points → its pixels): (the new picture, the line as it is
    now). The strip is a small page of its own and is changed like any scanned line (scan_edit.replace)."""
    a = to_px.a
    gray = img.ndim == 2
    rgb = np.repeat(img[:, :, None], 3, axis=2) if gray else img[:, :, :3]
    path = Path(np.asarray(ln["path"]["pts"]) * a + (to_px.e, to_px.f), ln["path"]["h"] * a)
    up = ln["k"] * DOT / a                                   # strip pixels for one of the picture's
    fine = max(1.0, 2.0 / up)                                # (at least twice as fine as the picture: nothing is lost on the way)
    ups = up * fine
    was = unroll(rgb, path, ups)
    how = dict(family=family, scale=scale, color=color, bold=bold, italic=italic)
    try:
        now, kept = _on_sheet(was, ln["flat"], text, DOT * fine, 0.42 * ups, **how)
    except ValueError as e:
        now, kept = _narrower(was, ln["flat"], text, DOT * fine, 0.42 * ups, how)
        if now is None:
            raise ValueError("That is too long for this curve – make it shorter, or the text smaller") from e
    new = roll_back(rgb, path, was, _no_halo(was, now, ups), ups)
    out = dict(ln, unsure=0)
    if kept is not None:
        kept.pop("soft", None)
        out["flat"] = kept
        out["size"] = round(kept["size"] / ln["k"], 1)
        out["ink"], out["font"] = kept["ink"], kept["font"]
        place(out)
    else:
        out["flat"] = dict(ln["flat"], words=[])
    return (cv2.cvtColor(new, cv2.COLOR_RGB2GRAY) if gray else new), out


def _no_halo(was, now, ups: float):
    """The faint tint a letter leaves round it (a JPEG's colours run out a few pixels) goes with the letter – seen only once the
    letter is gone, as a ghost between the new ones."""
    from . import scan_fill, scan_objects
    found = _letters(was)
    if found is None:
        return now
    disc = lambda r: cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * max(1, round(r * ups)) + 1,) * 2)       # noqa: E731
    old = found[0].astype(np.uint8)
    others = scan_objects.look(was, clear=True)[0] & (cv2.dilate(old, disc(1)) == 0)
    fresh = scan_objects.look(now, clear=True)[0]
    near = cv2.dilate(old, disc(6)) > 0
    bare = near & (cv2.dilate(others.astype(np.uint8), disc(2)) == 0) & (cv2.dilate(fresh.astype(np.uint8), disc(1.2)) == 0)
    if not bare.any():
        return now
    done = scan_fill.paint_paper(now, bare, scan_fill.paper_of(now, ~near if (~near).mean() > 0.2 else None))
    a = cv2.GaussianBlur(bare.astype(np.float32), (0, 0), 0.6 * ups)[:, :, None]
    return np.clip(now * (1 - a) + done.astype(np.float32) * a + 0.5, 0, 255).astype(np.uint8)


def _on_sheet(strip, flat: dict, text: str, dot: float, soft: float, family=None, scale=1.0, color=None, bold=None,
              italic=None):
    """The strip as a scanned page of its own, its line changed to `text`: (the strip now, its line). `dot`: its pixels for
    one of its points."""
    import pymupdf as fitz

    from . import scan_edit
    H, W = strip.shape[:2]
    n = max(1, round(1.1 * flat["size"] * dot))              # (room above and below: a word is only drawn into a picture that
    air = n / dot                                            #  holds all of its line)
    sheet = cv2.copyMakeBorder(strip, n, n, 0, 0, cv2.BORDER_REPLICATE)
    d = fitz.open()
    try:
        pg = d.new_page(width=W / dot, height=(H + 2 * n) / dot)
        pg.insert_image(pg.rect, pixmap=fitz.Pixmap(fitz.csRGB, W, H + 2 * n, np.ascontiguousarray(sheet).tobytes(), 0))
        scan_edit.save_lines(d, 0, [dict(_lower(flat, air), z=round(dot, 3), soft=soft)])
        tb = scan_edit.blocks(d, 0)[0]
        scan_edit.replace(d, tb, text, family, tb.size * scale if abs(scale - 1) > 0.002 else None, color, bold, italic,
                          "center")
        seen = d[0].get_pixmap(matrix=fitz.Matrix(dot, dot), alpha=False, colorspace=fitz.csRGB)
        now = np.frombuffer(seen.samples, np.uint8).reshape(seen.height, seen.width, 3)
        if now.shape != sheet.shape:
            now = cv2.resize(now, (W, H + 2 * n), interpolation=cv2.INTER_AREA)
        kept = scan_edit.load(d, 0)
        return now[n:n + H].copy(), _lower(kept[0], -air) if kept else None
    finally:
        d.close()


def _narrower(strip, flat: dict, text: str, dot: float, soft: float, how: dict):
    """A text too long for its curve: written on a sheet as wide as it likes, then the whole line made as much narrower as it
    needs (down to 72 %) and set on the strip. (None, None): longer than that."""
    from . import scan_fill
    found = _letters(strip)
    if found is None:
        return None, None
    H, W = strip.shape[:2]
    clean = _clean(strip)
    more = int(0.9 * W)
    wide = np.empty((H, W + 2 * more, 3), np.uint8)
    paper = _light(strip)
    wide[:] = paper
    x0, x1 = max(0, int(flat["rect"][0] * dot) - 6), min(W, int(flat["rect"][2] * dot) + 6)
    wide[:, more + x0:more + x1] = clean[:, x0:x1]
    by = more / dot
    move = lambda f, v: dict(f, words=[dict(w, x=[round(q + v, 2) for q in w["x"]]) for w in f["words"]],       # noqa: E731
                             rect=[f["rect"][0] + v, f["rect"][1], f["rect"][2] + v, f["rect"][3]])
    try:
        now, kept = _on_sheet(wide, move(flat, by), text, dot, soft, **how)
    except ValueError:
        return None, None
    if kept is None or not kept["words"]:
        return None, None
    a, b = kept["words"][0]["x"][0], kept["words"][-1]["x"][1]
    edge = 0.3 * flat["size"]
    room = W / dot - 2 * edge
    f = min(1.0, room / (b - a))
    if f < 0.72:
        return None, None
    c = (flat["rect"][0] + flat["rect"][2]) / 2
    c = min(max(c, edge + f * (b - a) / 2), W / dot - edge - f * (b - a) / 2)
    mid = (a + b) / 2                                        # (x on the wide sheet → (x − mid) · f + c on the strip)
    ink = np.array([int(kept["ink"][i:i + 2], 16) for i in (1, 3, 5)], np.float32)
    way = paper.astype(np.float32) - ink
    cover = np.clip(((paper.astype(np.float32) - now.astype(np.float32)) @ way) / max(1.0, float(way @ way)), 0, 1)
    cover[:, :max(0, int(a * dot) - 4)] = 0
    cover[:, int(b * dot) + 4:] = 0
    cover = np.where(cover < 0.06, 0, cover).astype(np.float32)
    m = np.float32([[f, 0, (c - mid * f) * dot], [0, 1, 0]])
    small = cv2.GaussianBlur(cover, (0, 0), 0.4 / f) if f < 0.95 else cover
    al = cv2.warpAffine(small, m, (W, H), flags=cv2.INTER_LINEAR)[:, :, None]
    gone = cv2.dilate(found[0].astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(1, int(math.ceil(4.2 * soft)))) > 0
    others = scan_fill.ink_mask(strip) & ~(cv2.dilate(found[0].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0)
    bare = scan_fill.paint_paper(strip, gone & ~others).astype(np.float32)
    done = np.clip(bare * (1 - al) + np.minimum(bare, ink) * al + 0.5, 0, 255).astype(np.uint8)
    g = lambda x: round((x - mid) * f + c, 2)                # noqa: E731
    for w in kept["words"]:
        w["x"] = [g(w["x"][0]), g(w["x"][1])]
        if w.get("k") == "txt":
            w["sx"] = round(float(w.get("sx", 1.0)) * f, 3)
    kept["rect"] = [g(kept["rect"][0]), kept["rect"][1], g(kept["rect"][2]), kept["rect"][3]]
    return done, kept


def _lower(flat: dict, by: float) -> dict:
    out = dict(flat, rect=[flat["rect"][0], round(flat["rect"][1] + by, 3), flat["rect"][2], round(flat["rect"][3] + by, 3)])
    for k in ("base", "top", "bottom"):
        out[k] = round(flat[k] + by, 3)
    for k in ("lim", "near"):
        if flat.get(k):
            out[k] = [None if v is None else round(v + by, 3) for v in flat[k]]
    return out


def change(doc, pno: int, ln: dict, lines: list[dict], text: str, family=None, scale: float = 1.0, color=None, bold=None,
           italic=None):
    """Type something else on a curve – in the scan's own picture, or in the see-through picture of a lifted stamp. Returns the
    area that changed (unrotated page coordinates)."""
    import pymupdf as fitz

    from . import page_objects as po
    from . import scan_edit
    page = doc[pno]
    if text == " ".join(w["t"] for w in ln["words"]) and not (family or color or bold is not None or italic is not None or
                                                             abs(scale - 1) > 0.002):
        r = fitz.Rect(ln["rect"]) * page.derotation_matrix
        r.normalize()
        return r
    b = _path_of(ln).box(4)
    need = fitz.Rect(*b) & page.rect * page.rotation_matrix
    new: list[dict] = []

    def work(img, to_px):
        out, now = redraw(img, to_px, ln, text, family, scale, color, bold, italic)
        new.append(now)
        return out
    if ln.get("pic"):
        _in_lifted(doc, pno, ln, work)
    else:
        scan_edit.last_route = "in place"
        if po.change_pixels(doc, pno, need, work) == "covered":
            scan_edit.last_route = "covered"
    if not new:
        raise ValueError("This text couldn't be changed – read the page again")
    now = new[0]
    out = [x for x in lines if x["id"] != ln["id"]]
    if now["flat"]["words"]:
        out.append(now)
    scan_edit.save_lines(doc, pno, out)
    r = (need | fitz.Rect(now["rect"])) * page.derotation_matrix
    r.normalize()
    return r


def _in_lifted(doc, pno: int, ln: dict, work) -> None:
    """The same in a lifted thing: a picture with see-through parts lying on the page."""
    import pymupdf as fitz

    from . import page_objects as po
    from . import pdf_edit as pe
    page = doc[pno]
    box = fitz.Rect(ln["rect"])
    under = [i for i in pe.images(doc, pno) if (po._disp(page, i.rect) + (-3, -3, 3, 3)).contains(box) and i.xref and i.inline < 0]
    if not under or page.rotation:
        raise ValueError("The picture this text was on isn't there any more" if not under else
                         "Turn the page upright first (Pages tool) – then this text can be changed")
    it = under[-1]
    rgba = np.asarray(po._pil_of(doc, it.xref).convert("RGBA"))
    H, W = rgba.shape[:2]
    r = po._disp(page, it.rect)
    kx, ky = W / r.width, H / r.height
    k = max(kx, ky)
    if abs(kx - ky) > 0.004 * k:                             # (drawn wider than high: even pixels first)
        rgba = cv2.resize(rgba, (max(1, round(r.width * k)), max(1, round(r.height * k))), interpolation=cv2.INTER_CUBIC)
        H, W = rgba.shape[:2]
    al = rgba[:, :, 3:].astype(np.float32) / 255
    paper = np.array([int(ln["paper"][i:i + 2], 16) for i in (1, 3, 5)], np.float32)
    flat = np.clip(rgba[:, :, :3] * al + paper * (1 - al) + 0.5, 0, 255).astype(np.uint8)
    new = work(flat, fitz.Matrix(k, 0, 0, k, -r.x0 * k, -r.y0 * k))
    diff = np.abs(new.astype(np.int16) - flat.astype(np.int16)).max(2) > 1
    if not diff.any():
        return
    out = rgba.copy()
    n = new.astype(np.float32)
    near = cv2.dilate(diff.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    body = float(np.median(rgba[:, :, 3][near])) > 128 and float((rgba[:, :, 3][near] > 250).mean()) > 0.6
    if body:                                                 # (on a solid part of it: the ribbon's own paper)
        out[:, :, :3][diff] = new[diff]
        out[:, :, 3][diff] = 255
    else:
        ink = np.array([int(ln["ink"][i:i + 2], 16) for i in (1, 3, 5)], np.float32)
        way = paper - ink
        cover = np.clip(((paper - n) @ way) / max(1.0, float(way @ way)), 0, 1)
        cover = np.where(cover < 0.04, 0, cover)
        c = np.maximum(cover, 1e-3)[:, :, None]
        own = np.clip((n - paper * (1 - c)) / c, 0, 255)
        out[:, :, :3][diff] = own[diff].astype(np.uint8)
        out[:, :, 3][diff] = (cover[diff] * 255 + 0.5).astype(np.uint8)
    pix = fitz.Pixmap(fitz.csRGB, W, H, np.ascontiguousarray(out).tobytes(), True)
    rect = fitz.Rect(it.rect)
    pe._remove_one(doc, it)
    doc[pno].insert_image(rect, pixmap=pix, keep_proportion=False)
    po.forget(doc)
