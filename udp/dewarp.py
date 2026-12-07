"""Phase 96 – a photographed page made flat (the owner: *"some users take photos of the document … is this app
capable to create a neat and clean scanned copy exactly like it has taken from a scanner"*; his photo's top lines
rose to the right and the searchable text skipped them).

The method is Leptonica's page dewarping (BSD licence – used by Tesseract; there is no Python binding of it, so it
is written here with NumPy and OpenCV, no new package): the lines of text are found, the curve of each one is
measured, and one smooth correction is fitted to all of them – how far each point of the page sits above or below
where a flat page would have it (a low-order polynomial in x and in the line's height on the page, fitted by least
squares, so a stray mark can't bend it). The page is then redrawn with that correction (`cv2.remap`): every line of
text straight, the letters kept as they were. When the left edge of the text leans (the phone held at an angle),
that lean is taken out too.

It only acts when it is sure: at least 5 long lines of text, the fitted curve explaining them well, and a bend worth
correcting (> 1.5 px). Anything else – a flat scan, a photo, a drawing, a page with too little text – comes back
unchanged. Everything runs on the processor in well under a second."""
from __future__ import annotations

import cv2
import numpy as np

MIN_LINES = 5
WORK_SIDE = 1600                      # (lines are found on a copy this big; the correction is drawn at full size)


def _ink(gray: np.ndarray) -> tuple[np.ndarray, float]:
    """The letters as white on black, without big dark areas (shadows, the table under the page, pictures), and
    the usual height of a letter."""
    k = max(15, int(max(gray.shape) / 60) | 1)
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, k, 12)
    n, lab, st, _c = cv2.connectedComponentsWithStats(bw, 8)
    if n <= 1:
        return bw, 0.0
    hs = st[1:, cv2.CC_STAT_HEIGHT]
    ws = st[1:, cv2.CC_STAT_WIDTH]
    area = st[1:, cv2.CC_STAT_AREA]
    letters = (hs >= 4) & (hs <= gray.shape[0] / 15) & (ws <= gray.shape[1] / 8) & (area >= 6)
    if letters.sum() < 30:
        return bw, 0.0
    ch = float(np.median(hs[letters]))
    keep = np.zeros(n, bool)
    keep[1:] = letters & (hs <= 3.5 * ch) & (ws <= 6 * ch)
    return np.where(keep[lab], 255, 0).astype(np.uint8), ch


def _peaks(prof: np.ndarray, gap: int, floor: float) -> list[int]:
    """Rows where a strip's ink is highest (local maxima at least `gap` apart, above `floor`)."""
    out: list[int] = []
    order = np.argsort(prof)[::-1]
    taken = np.zeros(prof.size, bool)
    for i in order:
        if prof[i] <= floor:
            break
        if taken[max(0, i - gap):i + gap + 1].any():
            continue
        taken[i] = True
        out.append(int(i))
    return sorted(out)


def textlines(gray: np.ndarray, strips: int = 28) -> tuple[list[np.ndarray], float]:
    """The lines of text: for each, points (x, y) along its middle; and the letter height (0: no text found).

    The page is cut into narrow upright strips; in each, the rows where its letters sit are the peaks of its ink
    (lines that touch through a "g" or a "p" still have their own peak); the peaks are then joined from strip to
    strip into lines, each step allowed to move only a little (a line bends slowly)."""
    ink, ch = _ink(gray)
    if ch <= 0:
        return [], 0.0
    h, w = gray.shape[:2]
    sw = max(8, w // strips)
    sigma = max(1.0, 0.35 * ch)
    xs, found = [], []
    for x0 in range(0, w - sw + 1, sw):
        prof = ink[:, x0:x0 + sw].sum(axis=1).astype(np.float64) / 255.0
        prof = cv2.GaussianBlur(prof.reshape(-1, 1), (1, 0), sigma).ravel()
        found.append(_peaks(prof, max(2, int(0.8 * ch)), 0.12 * sw))
        xs.append(x0 + sw / 2)
    if not found:
        return [], ch
    mid = int(np.argmax([len(f) for f in found]))
    reach = 0.6 * ch
    lines = []
    for y_start in found[mid]:
        pts = {mid: float(y_start)}
        for direction in (1, -1):
            j, y, slope = mid, float(y_start), 0.0
            while 0 <= j + direction < len(found):
                cand = found[j + direction]
                want = y + slope * direction
                near = [c for c in cand if abs(c - want) <= reach]
                if not near:
                    # one strip without ink here (a gap between words): look one strip further
                    j2 = j + 2 * direction
                    if 0 <= j2 < len(found):
                        near2 = [c for c in found[j2] if abs(c - (y + 2 * slope * direction)) <= reach]
                        if near2:
                            c = min(near2, key=lambda v: abs(v - (y + 2 * slope * direction)))
                            slope = 0.7 * slope + 0.3 * (c - y) / 2 * direction
                            j, y = j2, float(c)
                            pts[j] = y
                            continue
                    break
                c = min(near, key=lambda v: abs(v - want))
                slope = 0.7 * slope + 0.3 * (c - y) * direction
                j, y = j + direction, float(c)
                pts[j] = y
        if len(pts) >= 6:
            lines.append(np.array([(xs[k], pts[k]) for k in sorted(pts)], np.float64))
    return lines, ch


def _fit_line(pts: np.ndarray, deg: int = 3) -> np.ndarray | None:
    """y(x) of one line (a cubic, refitted once without its worst points)."""
    x, y = pts[:, 0], pts[:, 1]
    d = min(deg, max(1, len(x) // 4))
    c = np.polyfit(x, y, d)
    r = np.abs(np.polyval(c, x) - y)
    ok = r <= max(1.5, 2.5 * np.median(r))
    if ok.sum() >= 6:
        c = np.polyfit(x[ok], y[ok], d)
    return c


def _basis(x: np.ndarray, t: np.ndarray, w: float, h: float, dx: int = 3, dt: int = 2) -> np.ndarray:
    """The terms of the page model: x^dx…1 times t^dt…1 (x, t scaled to −1…1)."""
    u = 2 * x / w - 1
    v = 2 * t / h - 1
    cols = [u ** i * v ** j for j in range(dt + 1) for i in range(dx + 1)]
    return np.stack(cols, axis=-1)


def model(lines: list[np.ndarray], shape: tuple, ch: float) -> dict | None:
    """The page's vertical bend: {"coef", "rms", "bend", "t0", "t1", "left": (a, b) or None} – None when unsure."""
    h, w = shape[:2]
    xc = w / 2
    xs, ts, ds, lefts = [], [], [], []
    for pts in lines:
        if pts[:, 0].min() > xc or pts[:, 0].max() < xc:       # (the line must cross the middle of the page)
            continue
        c = _fit_line(pts)
        t = float(np.polyval(c, xc))
        x = pts[:, 0]
        xs.append(x)
        ts.append(np.full_like(x, t))
        ds.append(np.polyval(c, x) - t)
        lefts.append((t, float(x.min())))
    if len(xs) < MIN_LINES:
        return None
    X, T, D = np.concatenate(xs), np.concatenate(ts), np.concatenate(ds)
    dx, dt = (4, 4) if len(xs) >= 15 else (3, 2)                  # (a richer model only with lines enough for it)
    A = _basis(X, T, w, h, dx, dt)
    coef, *_ = np.linalg.lstsq(A, D, rcond=None)
    res = A @ coef - D
    ok = np.abs(res) <= max(1.0, 3 * np.sqrt(np.mean(res ** 2)))
    if ok.sum() > 20:
        coef, *_ = np.linalg.lstsq(A[ok], D[ok], rcond=None)
        res = A[ok] @ coef - D[ok]
    rms = float(np.sqrt(np.mean(res ** 2)))
    x0, x1 = float(np.percentile(X, 1)), float(np.percentile(X, 99))   # (judged only where the text is: a
    gx = np.linspace(x0, x1, 24)                                        #  polynomial runs wild outside its data)
    gt = np.linspace(float(T.min()), float(T.max()), 12)
    GX, GT = np.meshgrid(gx, gt)
    bend = float(np.abs(_basis(GX.ravel(), GT.ravel(), w, h, dx, dt) @ coef).max())
    t_all = [t for t, _x in lefts]
    left = None
    starts = np.array([x for _t, x in lefts])
    tt = np.array(t_all)
    margin = starts <= np.percentile(starts, 25) + 1.5 * ch     # (lines starting at the left edge of the text)
    if margin.sum() >= MIN_LINES:
        b, a = np.polyfit(tt[margin], starts[margin], 1)       # x_left = a + b t
        if abs(b) * (tt.max() - tt.min()) > 1.5 and abs(b) < 0.15:
            left = (float(a), float(b))
    return {"coef": coef, "rms": rms, "bend": bend, "t0": float(min(t_all)), "t1": float(max(t_all)),
            "left": left, "lines": int(len(xs)), "deg": (dx, dt), "x0": x0, "x1": x1}


def flatten(img: np.ndarray, info: dict | None = None) -> np.ndarray:
    """The page with its lines of text straight (and the text's left edge upright). Unchanged when unsure."""
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    k = min(1.0, WORK_SIDE / max(h, w))
    small = cv2.resize(gray, (max(1, int(round(w * k))), max(1, int(round(h * k)))),
                       interpolation=cv2.INTER_AREA) if k < 1 else gray
    lines, ch = textlines(small)
    m = model(lines, small.shape, ch) if lines else None
    if info is not None:
        info.update({"lines": len(lines), "used": False})
        if m is not None:
            info.update({k_: m[k_] for k_ in ("bend", "rms", "lines")})
    sure = m is not None and m["rms"] <= max(1.5, 0.25 * ch) and m["bend"] <= 0.08 * small.shape[0]
    worth = sure and (m["bend"] >= max(2.0, 4 * m["rms"]) or m["left"] is not None)   # (a real bend, not noise)
    if not worth:
        return img
    sw, sh = small.shape[1], small.shape[0]
    # D(x, t) = Σ c_ij u(x)^i v(t)^j: a column part times a row part – worked out for every pixel of the page
    xs = (np.arange(w, dtype=np.float64) + 0.5) * k                   # (each pixel's place on the small copy)
    ys = (np.arange(h, dtype=np.float64) + 0.5) * k
    pad = 2 * ch
    t = np.clip(ys, m["t0"] - pad, m["t1"] + pad)                      # (above the first line / below the last: held)
    u = 2 * np.clip(xs, m["x0"], m["x1"]) / sw - 1                    # (beside the text: held as at its edge)
    v = 2 * t / sh - 1
    dx, dt = m["deg"]
    U = np.stack([u ** i for i in range(dx + 1)], axis=1)               # (w, dx+1)
    V = np.stack([v ** j for j in range(dt + 1)], axis=1)               # (h, dt+1)
    C = np.asarray(m["coef"]).reshape(dt + 1, dx + 1).T                 # (dx+1, dt+1): coef order is j-major
    D = (V @ C.T @ U.T) / k                                             # (h, w), full-size pixels
    my = (np.arange(h, dtype=np.float32)[:, None] + D.astype(np.float32))
    mx = np.broadcast_to(np.arange(w, dtype=np.float32)[None, :], (h, w)).copy()
    if m["left"] is not None:
        a, b = m["left"]
        ref = a + b * (m["t0"] + m["t1"]) / 2
        lean = ((a + b * t) - ref) / k                                  # (how far the text's left edge moved, per row)
        mx += (lean[:, None] * (1 - np.arange(w)[None, :] / max(1.0, w))).astype(np.float32)
    out = cv2.remap(img, mx, my, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    if info is not None:
        info.update({"used": True, "bend": m["bend"] / k, "rms": m["rms"], "lines": m["lines"],
                     "lean": m["left"] is not None})
    return out
