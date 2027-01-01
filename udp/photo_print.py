"""Phase 114 – Restore v2: what an old PRINT needs (no widgets, no new models, CPU only).

A phone photo of a print (or a scan) is judged by its own signs, not by the scratch finder's 2 % gate (v1):
* `print_signs`   – dust/flake count, faded or one-tone (monochrome / sepia) colour, the grain of the paper, a print
                    edge found in the frame, the scratch finder's share. Two or more → a print.
* `find_print`    – the print's four corners when it lies on a table / in an album sleeve (crop + straighten).
* `specks`        – dust, white flakes (lost emulsion) and dark spots: small, compact, isolated spots that differ
                    strongly from a median-filtered copy AND from the texture around them. Catch-lights in the eyes
                    and spots on strong real edges are kept.
* `mono_tone`     – a black-and-white / sepia print with yellow-brown stains: luminance is taken from the channel the
                    stain hardly touches (red), the colour is set back to the print's own tone. The detail under a stain
                    is kept (nothing painted).
* `face_detail_gain` – how much real detail a rebuilt face adds, measured against the face with its grain removed
                    (v1 compared with the grainy face and called grainy prints "already sharp").
"""
from __future__ import annotations

import numpy as np


def _cv2():
    import cv2
    return cv2


# ============================================================================ the print's frame
def _line_clusters(segs, vertical: bool, size: int):
    """Near-vertical (or near-horizontal) segments grouped into lines: [(position at the middle, angle, length)]."""
    out = []
    for x1, y1, x2, y2 in segs:
        dx, dy = x2 - x1, y2 - y1
        ln = float(np.hypot(dx, dy))
        if vertical:
            if abs(dx) > 0.12 * abs(dy) or ln < 8:
                continue
            t = (size / 2 - y1) / (dy if dy else 1e-6)
            pos, ang = x1 + t * dx, dx / (dy if dy else 1e-6)
        else:
            if abs(dy) > 0.12 * abs(dx) or ln < 8:
                continue
            t = (size / 2 - x1) / (dx if dx else 1e-6)
            pos, ang = y1 + t * dy, dy / (dx if dx else 1e-6)
        out.append((pos, ang, ln))
    out.sort()
    groups = []
    for pos, ang, ln in out:
        if groups and abs(pos - groups[-1][0]) < 6 and abs(ang - groups[-1][1]) < 0.05:
            g = groups[-1]
            tot = g[2] + ln
            groups[-1] = ((g[0] * g[2] + pos * ln) / tot, (g[1] * g[2] + ang * ln) / tot, tot)
        else:
            groups.append((pos, ang, ln))
    return sorted(groups, key=lambda g: -g[2])[:14]


def find_print(img):
    """Corners (4×2 float, pixels, TL TR BR BL) of a print photographed lying on a table / in an album sleeve, or
    None. Straight edges are found (Canny + Hough), grouped into lines; the best pair of near-vertical and pair of
    near-horizontal lines that enclose 20–92 % of the frame, stay inside it and are well covered by edge pixels wins.
    A print whose cream border meets a white sleeve has a faint side – 35 % edge cover on each side is enough."""
    cv2 = _cv2()
    H, W = img.shape[:2]
    sc = 900 / max(H, W)
    small = cv2.resize(img, (round(W * sc), round(H * sc)), interpolation=cv2.INTER_AREA)
    h, w = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 120)
    if (cv2.dilate(edges, np.ones((3, 3), np.uint8)) > 0).mean() > 0.6:
        return None                     # edges everywhere (fine texture, noise): any "line" there is chance – his
                                        # prints measure 0.06–0.45, random texture 0.9 (it framed noise, 12 Dec)
    segs = cv2.HoughLinesP(edges, 1, np.pi / 360, 40, minLineLength=0.15 * min(h, w), maxLineGap=8)
    if segs is None:
        return None
    segs = segs.reshape(-1, 4).astype(np.float64)
    vs = _line_clusters(segs, True, h)
    hs = _line_clusters(segs, False, w)
    if len(vs) < 2 or len(hs) < 2:
        return None
    ed = cv2.dilate(edges, np.ones((3, 3), np.uint8)) > 0

    def cover(p0, p1):
        n = int(max(abs(p1[0] - p0[0]), abs(p1[1] - p0[1]))) + 1
        xs = np.clip(np.linspace(p0[0], p1[0], n).round().astype(int), 0, w - 1)
        ys = np.clip(np.linspace(p0[1], p1[1], n).round().astype(int), 0, h - 1)
        return float(ed[ys, xs].mean())

    def meet(v, hz):
        # x = v.pos + v.ang*(y - h/2) ; y = hz.pos + hz.ang*(x - w/2)
        a, b = v[1], hz[1]
        y = (hz[0] + b * (v[0] - a * h / 2 - w / 2)) / (1 - a * b)
        return np.array([v[0] + a * (y - h / 2), y])

    best, best_score = None, 0.0
    margin = 0.01 * min(h, w)
    lab = cv2.cvtColor(cv2.GaussianBlur(small, (0, 0), 2), cv2.COLOR_RGB2LAB).astype(np.float32)

    def differs(p0, p1, centre):
        """Mean colour difference across a side (a band just outside vs just inside) – a print's edge, not a line
        inside the picture, separates two different areas along its whole length."""
        n = 40
        t = np.linspace(0.08, 0.92, n)
        pts = p0[None] + (p1 - p0)[None] * t[:, None]
        nrm = np.array([-(p1 - p0)[1], (p1 - p0)[0]], np.float64)
        nrm /= np.linalg.norm(nrm) + 1e-9
        if np.dot(centre - (p0 + p1) / 2, nrm) < 0:
            nrm = -nrm                                  # pointing inside
        d = 0.012 * min(h, w) + 3
        ins = np.clip((pts + nrm * d).round().astype(int), 0, [w - 1, h - 1])
        out = np.clip((pts - nrm * d).round().astype(int), 0, [w - 1, h - 1])
        diff = np.linalg.norm(lab[ins[:, 1], ins[:, 0]] - lab[out[:, 1], out[:, 0]], axis=1)
        return float(np.mean(diff > 10))

    for i in range(len(vs)):
        for j in range(len(vs)):
            L, R = vs[i], vs[j]
            if R[0] - L[0] < 0.3 * w or abs(L[1] - R[1]) > 0.03:
                continue
            for k in range(len(hs)):
                for m in range(len(hs)):
                    T, B = hs[k], hs[m]
                    if B[0] - T[0] < 0.3 * h or abs(T[1] - B[1]) > 0.03:
                        continue
                    q = np.array([meet(L, T), meet(R, T), meet(R, B), meet(L, B)])
                    if (q[:, 0].min() < margin or q[:, 1].min() < margin or q[:, 0].max() > w - 1 - margin
                            or q[:, 1].max() > h - 1 - margin):
                        continue
                    area = cv2.contourArea(q.astype(np.float32))
                    if not 0.20 * w * h <= area <= 0.92 * w * h:
                        continue
                    cov = [cover(q[0], q[1]), cover(q[1], q[2]), cover(q[2], q[3]), cover(q[3], q[0])]
                    if min(cov) < 0.35:
                        continue
                    centre = q.mean(0)
                    sep = [differs(q[a], q[(a + 1) % 4], centre) for a in range(4)]
                    if min(sep) < 0.6:
                        continue
                    score = float(np.mean(cov)) * float(np.mean(sep)) * area
                    if score > best_score:
                        best, best_score = q, score
    if best is None:
        return None
    return (best / sc).astype(np.float32)


def crop_print(img, corners):
    cv2 = _cv2()
    tl, tr, br, bl = corners
    W = round(float(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))))
    H = round(float(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))))
    M = cv2.getPerspectiveTransform(np.asarray(corners, np.float32),
                                    np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], np.float32))
    out = cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    inset = max(2, round(0.006 * min(W, H)))                     # the print's own edge line goes
    return out[inset:H - inset, inset:W - inset].copy()


# ============================================================================ signs of a print
def tone_of(img):
    """(hue spread in degrees, share of coloured pixels) on a small copy. A one-tone print (B&W, sepia, B&W with
    yellow stains) has its coloured pixels in one narrow hue band; a colour print spreads over many hues."""
    cv2 = _cv2()
    sm = cv2.resize(img, (256, max(1, round(256 * img.shape[0] / img.shape[1]))), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(sm, cv2.COLOR_RGB2LAB).astype(np.float32)
    ab = lab[:, :, 1:].reshape(-1, 2) - 128
    ch = np.linalg.norm(ab, axis=1)
    strong = ch > 8
    if strong.mean() < 0.05:
        return 0.0, float(strong.mean())
    hue = np.degrees(np.arctan2(ab[strong, 1], ab[strong, 0]))
    hue = (hue - np.median(hue) + 180) % 360 - 180          # around its own middle (no jump at ±180°)
    lo, hi = np.percentile(hue, [10, 90])
    return float(hi - lo), float(strong.mean())


def is_mono(img) -> bool:
    return tone_of(img)[0] < 25.0


# ============================================================================ dust, flakes, specks
def specks(img, faces=(), max_frac: float = 0.006, strength: float = 1.0):
    """uint8 mask (255 = speck) at the picture's size, and the number of specks.
    A speck: a compact spot (≤ max_frac of the long side across), much brighter or darker than a median-filtered
    copy, standing out from the texture around it, not on a strong real edge, not an eye's catch-light."""
    cv2 = _cv2()
    H, W = img.shape[:2]
    long_side = max(H, W)
    sc = min(1.0, 2000 / long_side)
    small = cv2.resize(img, (round(W * sc), round(H * sc)), interpolation=cv2.INTER_AREA) if sc < 1 else img
    h, w = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    rmax = max(3, round(float(max_frac * max(h, w))))
    k = 2 * rmax + 1
    k = k if k % 2 else k + 1
    med = cv2.medianBlur(gray, min(k, 255) if k <= 255 else 255)
    d = gray.astype(np.int16) - med.astype(np.int16)
    ad = np.abs(d).astype(np.float32)
    # the texture around: the typical |difference| in a wide window (a carpet pattern, hair or print grain is "loud")
    loud = cv2.blur(ad, (6 * rmax + 1, 6 * rmax + 1))
    sigma = 1.4826 * float(np.median(ad)) + 1.0
    thr = np.maximum(max(28.0, 6.0 * sigma), 5.0 * loud) / max(strength, 0.3)
    cand = (ad > thr).astype(np.uint8)
    # strong real structure (edges of the median copy) – a spot sitting on one is probably detail
    gx = cv2.Sobel(med, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(med, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)
    edge_thr = max(45.0, float(np.percentile(edge, 93)))
    n, lab, stats, cents = cv2.connectedComponentsWithStats(cand, connectivity=8)
    keep = np.zeros(n, bool)
    # faces and their hair are left to the face model (it removes specks itself; pupils, moles and hair gaps are real)
    heads = np.zeros((h, w), np.uint8)                   # 1 = hair / head edge: left alone
    for f in faces:
        x0, y0, x1, y1 = (np.asarray(f["box"], np.float64) * sc).tolist()
        bw_, bh_ = x1 - x0, y1 - y0
        cv2.rectangle(heads, (int(x0 - 0.35 * bw_), int(y0 - 0.45 * bh_)), (int(x1 + 0.35 * bw_), int(y1 + 0.15 * bh_)),
                      1, -1)
    for f in faces:                                      # the skin of the face is cleaned (2 = skin)
        lm = np.asarray(f["lm"], np.float64) * sc
        x0, y0, x1, y1 = (np.asarray(f["box"], np.float64) * sc).tolist()
        cv2.ellipse(heads, (int((x0 + x1) / 2), int((y0 + y1) / 2 + 0.05 * (y1 - y0))),
                    (int(0.40 * (x1 - x0)), int(0.42 * (y1 - y0))), 0, 0, 360, 2, -1)
        ed = float(np.linalg.norm(lm[1] - lm[0]))
        for e in lm[:2]:                                 # eyes, nostrils and lips stay as they are
            cv2.circle(heads, (int(e[0]), int(e[1])), int(0.30 * ed), 1, -1)
        cv2.ellipse(heads, (int(lm[2][0]), int(lm[2][1] + 0.08 * ed)), (int(0.32 * ed), int(0.18 * ed)), 0, 0, 360,
                    1, -1)
        mm = (lm[3] + lm[4]) / 2
        cv2.ellipse(heads, (int(mm[0]), int(mm[1])), (int(0.50 * np.linalg.norm(lm[4] - lm[3]) + 0.08 * ed),
                    int(0.16 * ed)), 0, 0, 360, 1, -1)
    # dust and lost emulsion are neutral (white flakes, grey-black dots); a printed pattern's dot has its own colour
    labc = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.float32)
    chroma = np.hypot(labc[:, :, 1] - 128, labc[:, :, 2] - 128)
    around = cv2.blur(chroma, (6 * rmax + 1, 6 * rmax + 1))
    amax = np.pi * rmax * rmax * 1.3
    dmax = np.pi * (0.45 * rmax) ** 2                     # dark spots: only tiny dots (a bindi, a mole, a nostril
    for i in range(1, n):                               # or a pupil is bigger – real, never "dust")
        x, y, bw, bh, area = stats[i]
        if area < 2 or area > amax:
            continue
        cx, cy = cents[i]
        if d[int(cy), int(cx)] < 0 and area > dmax:
            continue
        if max(bw, bh) > 2.6 * rmax:
            continue
        fill = area / float(bw * bh)
        if fill < 0.25:
            continue
        if heads[int(cy), int(cx)] == 1:
            continue
        comp = lab[y:y + bh, x:x + bw] == i
        cc = float(chroma[y:y + bh, x:x + bw][comp].mean())
        if cc > max(14.0, 1.15 * float(around[int(cy), int(cx)])):
            continue                                     # more colourful than around it: printed detail, not dust
        pad = max(2, rmax // 2)
        ys, xs = slice(max(0, y - pad), y + bh + pad), slice(max(0, x - pad), x + bw + pad)
        if float(edge[ys, xs].max()) > edge_thr:       # near a real edge (hair, a pattern, a contour): keep it
            continue
        keep[i] = True
    mask = (keep[lab]).astype(np.uint8) * 255
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)
    count = int(keep.sum())
    if sc < 1:
        mask = cv2.resize(mask, (W, H), interpolation=cv2.INTER_NEAREST)
        mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    return mask, count


def fill_small(img, mask, radius: int = 3):
    """Tiny specks: OpenCV's inpaint (fast, exact around them)."""
    cv2 = _cv2()
    return cv2.inpaint(img, mask, radius, cv2.INPAINT_TELEA)


def split_by_size(mask, small_px: int):
    """(small specks, large spots) – large ones go to LaMa."""
    cv2 = _cv2()
    n, lab, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), connectivity=8)
    big = np.zeros(n, bool)
    big[1:] = np.maximum(stats[1:, 2], stats[1:, 3]) > small_px
    b = (big[lab]).astype(np.uint8) * 255
    return cv2.subtract(mask, b), b


# ============================================================================ one-tone prints with stains
def has_stains(img, min_share: float = 0.02) -> bool:
    """A one-tone print with yellow-brown stains: ≥ 2 % of it clearly yellower than the print's own tone (b* more
    than 5 above it, measured on a smoothed copy – stains are broad, colour noise is fine and goes). A clean B&W /
    sepia print isn't re-toned at all. (His grandfather's print: 8 %.)"""
    cv2 = _cv2()
    sm = cv2.resize(img, (256, max(1, round(256 * img.shape[0] / img.shape[1]))), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(sm, cv2.COLOR_RGB2LAB).astype(np.float32)
    L = lab[:, :, 0]
    b = cv2.GaussianBlur(lab[:, :, 2], (0, 0), 3) - 128
    mid = (L > 60) & (L < 220)
    if not mid.any():
        return False
    tb = float(np.median(b[mid]))
    return float((b - tb > 5).mean()) >= min_share


def mono_tone(img):
    """A B&W / sepia print: luminance from the red channel blended with grey (yellow-brown stains absorb blue and
    green, hardly red), colour set back to the print's own median tone. Detail under the stains is kept."""
    cv2 = _cv2()
    lab = cv2.cvtColor(img, cv2.COLOR_RGB2LAB)
    L, a, b = cv2.split(lab)
    r = img[:, :, 0]
    # match red's levels to L's (same black and white points), then take mostly red
    rl = r.astype(np.float32)
    Lf = L.astype(np.float32)
    p = np.percentile(rl, [1, 99])
    q = np.percentile(Lf, [1, 99])
    rl = (rl - p[0]) / max(p[1] - p[0], 1) * (q[1] - q[0]) + q[0]
    newL = np.clip(0.75 * rl + 0.25 * Lf, 0, 255).astype(np.uint8)
    # the print's tone: median a, b of the mid-tones, kept faint
    mid = (L > 60) & (L < 220)
    ta = int(np.median(a[mid])) if mid.any() else 128
    tb = int(np.median(b[mid])) if mid.any() else 128
    ta = int(128 + 0.6 * (ta - 128))
    tb = int(128 + 0.6 * (tb - 128))
    out = cv2.merge([newL, np.full_like(a, ta), np.full_like(b, tb)])
    return cv2.cvtColor(out, cv2.COLOR_LAB2RGB)


# ============================================================================ faded colour prints: white balance
SKIN_AB = (13.0, 18.0)          # typical skin in CIE a*, b* (warm, lit by day or flash) – the target of the balance
SKIN_HUE = (35.0, 82.0)         # skin's hue range in degrees (atan2(b*, a*)) – inside it a skin needs no balance
                                # (82: a fair baby's skin on his print "Tina" is yellowish, 78°, and right)
SKIN_CHROMA = 9.0               # … and at least this much colour (a faded print's faces go grey-green)


def _lin(x):
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def _srgb(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)


def skin_pixels(img, faces):
    """RGB 0–1 pixels of the faces' cheeks and nose (between the eyes and the mouth – no hair, eyes or lips)."""
    out = []
    H, W = img.shape[:2]
    for f in faces:
        lm = np.asarray(f["lm"], np.float64)
        ed = float(np.linalg.norm(lm[1] - lm[0]))
        if ed < 12:
            continue
        x0, x1 = min(lm[0][0], lm[1][0]), max(lm[0][0], lm[1][0])
        y0 = max(lm[0][1], lm[1][1]) + 0.30 * ed
        y1 = min(lm[3][1], lm[4][1]) - 0.08 * ed
        if y1 - y0 < 3:
            continue
        x0, x1 = int(np.clip(x0, 0, W - 1)), int(np.clip(x1, 1, W))
        y0, y1 = int(np.clip(y0, 0, H - 1)), int(np.clip(y1, 1, H))
        if x1 > x0 and y1 > y0:
            out.append(img[y0:y1, x0:x1].reshape(-1, 3))
    if not out:
        return None
    return np.concatenate(out).astype(np.float32) / 255


def skin_balance(img, faces, k: float = 0.75):
    """Channel gains (linear light, 3 floats) that bring a FADED colour print's faces back to a natural skin colour,
    or None when no face is usable or the skin already looks natural. A faded print's dyes go unevenly (his family
    print: faces grey-green, a* ≈ 3, b* ≈ 0); the faces are the one thing whose true colour is known, so they are the
    reference (a photo of people seldom has a sure white). k of the way to `SKIN_AB` (grey faces; 0.4 when only the
    hue is off); the faces' brightness is kept."""
    cv2 = _cv2()
    px = skin_pixels(img, faces)
    if px is None or len(px) < 60:
        return None
    m = np.median(px, 0)
    lab = cv2.cvtColor(m.reshape(1, 1, 3).astype(np.float32), cv2.COLOR_RGB2LAB)[0, 0]
    a, b = float(lab[1]), float(lab[2])
    hue = float(np.degrees(np.arctan2(b, a)))
    grey = np.hypot(a, b) < SKIN_CHROMA
    if SKIN_HUE[0] <= hue <= SKIN_HUE[1] and not grey:
        return None
    k = k if grey else min(k, 0.4)                       # grey faces: clearly faded; only the hue off: gently
    ta, tb = a + k * (SKIN_AB[0] - a), b + k * (SKIN_AB[1] - b)
    t = cv2.cvtColor(np.array([[[lab[0], ta, tb]]], np.float32), cv2.COLOR_LAB2RGB)[0, 0]
    lm, lt = _lin(np.clip(m, 1e-4, 1)), _lin(np.clip(t, 1e-4, 1))
    g = lt / lm

    def lum(v):
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    g = g * lum(lm) / lum(lm * g)
    return np.clip(g, 0.5, 2.0).astype(np.float64)


def apply_gains(rgb01, g):
    """`skin_balance`'s gains on RGB values 0–1 (any shape …×3)."""
    return _srgb(_lin(np.asarray(rgb01, np.float64)) * np.asarray(g, np.float64))


# ============================================================================ faces: real detail gain
def face_detail_gain(restored, original, noise: float) -> float:
    """Detail the face model added, against the face with its grain removed (non-local means at the face's measured
    noise). 1 = nothing added. v1 compared with the grainy face: grain counted as sharpness."""
    cv2 = _cv2()
    h = float(np.clip(3.0 * noise + 4.0, 5.0, 18.0))
    clean = cv2.fastNlMeansDenoisingColored(original, None, h, h, 5, 15)

    def band(x):
        g = cv2.cvtColor(x, cv2.COLOR_RGB2GRAY).astype(np.float32)[96:448, 96:416]
        return float(np.abs(cv2.GaussianBlur(g, (0, 0), 0.8) - cv2.GaussianBlur(g, (0, 0), 3.0)).mean())
    return band(restored) / max(band(clean), 1e-3)


def face_noise(face) -> float:
    """Grain on the aligned face (Immerkaer on the flattest part), grey levels."""
    cv2 = _cv2()
    y = cv2.cvtColor(face, cv2.COLOR_RGB2GRAY).astype(np.float32)[96:448, 96:416]
    k = (y[:-2, :-2] - 2 * y[:-2, 1:-1] + y[:-2, 2:] - 2 * y[1:-1, :-2] + 4 * y[1:-1, 1:-1] - 2 * y[1:-1, 2:]
         + y[2:, :-2] - 2 * y[2:, 1:-1] + y[2:, 2:])
    return float(np.sqrt(np.pi / 2) / 6 * np.abs(k).mean())


# ============================================================================ the decision
def print_signs(img, scratch_share: float, speck_count: int, framed: bool) -> dict:
    """Is this a photo of an old print? Each sign is measured; calibrated on 11 Dec on his 5 family prints and the six
    modern Phase-113 photos (all 11 right). The user can still switch "Old print" in Adjust.
    * framed – the print was found and cropped out of a table / album-sleeve photo;
    * scratches – the scratch finder (at 768 px) marks ≥ 2 %;
    * dusty – ≥ 150 specks per megapixel on a picture of ≥ 1 MP that is not dark (median grey ≥ 110: a night photo's
      noise makes speck-like dots too – the noisy night profile has 143/MP at median 94)."""
    cv2 = _cv2()
    H, W = img.shape[:2]
    mp = H * W / 1e6
    g = cv2.cvtColor(cv2.resize(img, (400, max(1, round(400 * H / W))), interpolation=cv2.INTER_AREA),
                     cv2.COLOR_RGB2GRAY)
    med = float(np.median(g))
    density = speck_count / max(mp, 0.1)
    signs = {
        "framed": bool(framed),
        "scratches": scratch_share >= 0.02,
        "dusty": mp >= 1.0 and density >= 150 and med >= 110,
    }
    spread, _ = tone_of(img)
    return {**signs, "is_print": any(signs.values()), "one_tone": spread < 25.0,
            "specks_per_mp": round(density), "median_grey": round(med), "hue_spread": round(spread, 1),
            "scratch_share": round(scratch_share, 4)}


# ============================================================================ a damaged eye (aligned 512 face)
EYES_512 = ((193, 240), (319, 240))                     # FFHQ eye centres; x ↔ 512 - x is the mirror


def _eye_box(cx, cy, rx=76, ry=60):
    return slice(cy - ry, cy + ry), slice(cx - rx, cx + rx)


def eye_damage(face):
    """(mask 512×512 float32 1 = damaged, which eye 0/1) when one eye of a frontal aligned face is clearly damaged
    (a ring, flakes, glare across the iris) and the other is not; else (None, -1).
    Damage = far more fine-detail energy than the other eye, and the pixels that differ strongly from the other eye's
    mirror image."""
    cv2 = _cv2()
    g = cv2.cvtColor(face, cv2.COLOR_RGB2GRAY).astype(np.float32)
    mir = g[:, ::-1]
    hf = []
    for cx, cy in EYES_512:                              # the decision on the eye itself (a wide box dilutes it)
        ys, xs = _eye_box(cx, cy, 60, 46)
        a = g[ys, xs]
        hf.append(float(np.abs(a - cv2.GaussianBlur(a, (0, 0), 2)).mean()))
    bad = int(np.argmax(hf))
    if hf[bad] < 1.4 * hf[1 - bad]:
        return None, -1
    cx, cy = EYES_512[bad]
    ys, xs = _eye_box(cx, cy)
    a, b = g[ys, xs], mir[ys, xs]
    d = np.abs(cv2.GaussianBlur(a, (0, 0), 1.2) - cv2.GaussianBlur(b - b.mean() + a.mean(), (0, 0), 1.2))
    m = np.zeros((512, 512), np.float32)
    m[ys, xs] = (d > 22).astype(np.float32)
    zone = np.zeros((512, 512), np.float32)
    cv2.ellipse(zone, (cx, cy), (66, 50), 0, 0, 360, 1, -1)
    m = cv2.morphologyEx(m * zone, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
    m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))) * zone
    if m.mean() < 0.002:
        return None, -1
    return m, bad


def _pupil(gray, cx, cy, r=34):
    """Centre of the darkest blob near an eye centre (the pupil / iris), aligned-face pixels."""
    cv2 = _cv2()
    p = cv2.GaussianBlur(gray[cy - r:cy + r, cx - r:cx + r], (0, 0), 3)
    t = np.percentile(p, 6)
    ys, xs = np.nonzero(p <= t)
    return float(xs.mean() + cx - r), float(ys.mean() + cy - r)


def mirror_eye(face, mask, bad: int):
    """The damaged eye rebuilt from the other eye's mirror image, with its pupil moved so both eyes look the same way
    (a plain mirror turns the gaze). Returns the face with the eye filled; the mask marks what was filled."""
    cv2 = _cv2()
    g = cv2.cvtColor(face, cv2.COLOR_RGB2GRAY).astype(np.float32)
    good = 1 - bad
    gx, gy = EYES_512[good]
    px, py = _pupil(g, gx, gy)
    off = px - gx                                         # the good eye's gaze, sideways
    mir = face[:, ::-1].copy()                           # good eye mirrored onto the bad eye's place (gaze -off)
    bx = EYES_512[bad][0]
    # move the iris disc by 2·off so the copy looks the same way as the good eye
    shift = 2 * off
    r_iris = 24
    src = mir.copy()
    if abs(shift) >= 1:
        M = np.float32([[1, 0, shift], [0, 1, 0]])
        moved = cv2.warpAffine(mir, M, (512, 512), borderMode=cv2.BORDER_REFLECT_101)
        disc = np.zeros((512, 512), np.float32)
        cv2.circle(disc, (round(float(bx - off + shift)), round(float(py))), r_iris, 1, -1)
        disc = cv2.GaussianBlur(disc, (0, 0), 4)[:, :, None]
        src = (moved * disc + mir * (1 - disc)).astype(np.uint8)
    a = np.maximum(cv2.GaussianBlur(mask, (0, 0), 4), mask)[:, :, None]
    return (src * a + face * (1 - a)).astype(np.uint8)
