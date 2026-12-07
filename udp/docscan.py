"""Scan & enhance (Phase 32): clean up scanned or photographed pages and make a PDF of them – like a phone
"doc scanner" app, on the PC, with OpenCV (already in the app) and no AI.

A page is kept as its ORIGINAL picture plus a list of changes (`Page`): turned by 90°, cut to the paper's corners
(found automatically – also straightens a photo taken at an angle), a look ("preset"), and whiteout strokes. The
picture you see is made from the original each time, so every change can be undone or changed later and the
original file is never touched.

Looks (`PRESETS`):
  original      as it came
  auto          the paper made white and even (shadows and yellow light removed), colours kept, a little crisper
  bw            black & white, high contrast – a crisp page of text (smallest file)
  gray          grayscale with the contrast stretched
  vivid         stronger colours and darker text (stamps, coloured pens, diagrams)
  ocr           made for text recognition: straightened, even background, specks removed, black & white
  whiten        only the shadows and the paper colour removed – nothing else changed

All functions take and return OpenCV pictures (numpy arrays, BGR, uint8).
"""
from __future__ import annotations

import io
import os
import threading
from dataclasses import asdict, dataclass, field

import cv2
import numpy as np

PRESETS = [("original", "Original"), ("auto", "Auto (recommended)"), ("bw", "Black & white"),
           ("gray", "Grayscale"), ("vivid", "Vivid colour"), ("ocr", "OCR cleanup"), ("whiten", "Whiten paper"),
           ("restore", "Restore faded colours")]
PRESET_TIPS = {"original": "The page as it was scanned or photographed",
               "auto": "White, even paper (shadows and yellow light gone), colours kept, a little crisper",
               "bw": "High-contrast black & white – a crisp page of text, the smallest file",
               "gray": "Grayscale with the contrast stretched",
               "vivid": "Stronger colours and darker text – stamps, coloured pens, diagrams",
               "ocr": "Straightened, even, specks removed, black & white – the best for text recognition",
               "whiten": "Only the shadows and the paper colour removed – nothing else changed",
               "restore": "Old photos and slides: faded colours and a colour cast corrected, contrast brought back"}
PRESET_KEYS = [k for k, _l in PRESETS]
BINARY = {"bw", "ocr"}                    # saved as 1-bit pictures (very small PDFs)
MAX_PIXELS = 700_000_000                  # a picture bigger than this isn't opened (2400-dpi colour A4 ≈ 557 MP)
CACHE_BYTES = 2_500_000_000               # originals kept in memory (pages are made in several threads)
BIG_PIXELS = 200_000_000                  # bigger pages: saving takes a while and a lot of memory (the screen says so)
LOSSLESS = 100                            # "quality" 100: colour pages stored without loss (PNG inside the PDF)


@dataclass
class Page:
    src: str                                      # the original picture (never changed)
    rot: int = 0                                  # quarter turns clockwise
    quad: list | None = None                      # the paper's 4 corners (0–1 of the turned picture) or None
    preset: str = "original"
    strokes: list = field(default_factory=list)   # [{"pts": [[x, y], …] (0–1 of the result), "r": 0–1 of width}]
    name: str = ""
    dust: bool = False                            # Phase 33: remove dust and scratches
    black: int = 0                                # Phase 33: levels – black point, white point (0–255), midtones
    white: int = 255
    gamma: float = 1.0
    neutral: bool = False                         # Phase 34: the scanner's colour cast removed (paper made neutral)
    dpi: int = 0                                  # Phase 34: the scan's resolution, if known (0 = not known)
    straighten: bool = False                      # Phase 35: a page laid on the glass a little crooked set straight
    cut: str = "perspective"                      # Phase 70: how `quad` is cut – "perspective" (set straight, like
                                                  # Photoshop's perspective crop) or "normal" (a plain rectangle)
    keep_page: bool = False                       # Phase 70: the cut part stays on a white page of the scan's size
    flatten: bool = True                          # Phase 96: a photographed page's curved lines made straight (dewarp –
                                                  # it leaves a page it isn't sure about unchanged)

    def to_dict(self) -> dict:
        return asdict(self)


# ------------------------------------------------------------------ opening pictures
SCAN_EXTS = (".png", ".bmp", ".tif", ".tiff")       # what scanners send: read by OpenCV (no size limit of Pillow's)


def _to_bgr8(img: np.ndarray) -> np.ndarray:
    if img.dtype == np.uint16:                            # (48-bit scans: the top 8 bits of each colour)
        img = (img >> 8).astype(np.uint8)
    elif img.dtype != np.uint8:
        img = cv2.convertScaleAbs(img)
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    return img


def load(path: str) -> np.ndarray:
    """Any picture the app can open (JPG, PNG, HEIC, RAW, TIFF, WebP…), turned as the camera says (EXIF). Scans
    (PNG, BMP, TIFF) are read by OpenCV – up to MAX_PIXELS (a 2400-dpi colour A4), 16-bit ones too (Phase 60)."""
    if os.path.splitext(path)[1].lower() in SCAN_EXTS:
        try:
            data = np.fromfile(path, np.uint8)               # (a name with any letters, on Windows too)
            img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED | cv2.IMREAD_ANYDEPTH)
        except (OSError, cv2.error, MemoryError):
            img = None
        if img is not None and img.size:
            if img.shape[0] * img.shape[1] > MAX_PIXELS:
                raise ValueError("the picture is too big (more than 700 megapixels) – scan a smaller area")
            return _to_bgr8(img)
    from PIL import Image, ImageOps
    from .images import open_image
    old = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS                  # (Pillow's own guard is set to the same limit)
    try:
        im = open_image(path)
    finally:
        Image.MAX_IMAGE_PIXELS = old
    if im.width * im.height > MAX_PIXELS:
        raise ValueError("the picture is too big (more than 700 megapixels) – scan a smaller area")
    im = ImageOps.exif_transpose(im).convert("RGB")
    return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)


def downscale(img: np.ndarray, max_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    s = max_side / max(h, w)
    if s >= 1:
        return img
    return cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)


# ------------------------------------------------------------------ geometry
def rotate90(img: np.ndarray, quarter_turns: int) -> np.ndarray:
    k = quarter_turns % 4
    return img if k == 0 else cv2.rotate(img, [None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180,
                                               cv2.ROTATE_90_COUNTERCLOCKWISE][k])


def _order(pts: np.ndarray) -> np.ndarray:
    """Top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def find_paper(img: np.ndarray) -> list | None:
    """The corners of the sheet of paper in a photo / scan (0–1 of the picture), or None if no clear sheet with a
    visible edge is found (then the page is used as it is)."""
    small = downscale(img, 900)
    h, w = small.shape[:2]
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(gray, 50, 150), np.ones((3, 3), np.uint8), iterations=2)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    best, best_area = None, 0.0
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:12]:
        hull = cv2.convexHull(c)
        approx = cv2.approxPolyDP(hull, 0.02 * cv2.arcLength(hull, True), True)
        area = cv2.contourArea(approx)
        if len(approx) == 4 and area > 0.2 * w * h and area > best_area:
            best, best_area = approx, area
    if best is not None and best_area <= 0.97 * w * h and _paper_on_background(gray, best.reshape(4, 2)):
        q = _order(best.reshape(4, 2))
        return [[float(x) / w, float(y) / h] for x, y in q]
    # Phase 70: something smaller lying on the lid (an ID card, a receipt, a photo) – found by its colour against
    # the lid's, not by its edges (a pale card on a white lid has almost none)
    q = find_object(img)
    if q is not None:
        return q
    # no sheet with four visible edges (on the glass the paper usually touches the picture's edges): still cut off
    # the black bands a scanner leaves where nothing covered the glass or beyond its reach, and the strip of lid
    # beside the sheet up to the sheet's shadow line (Phase 34)
    sharp = cv2.cvtColor(downscale(img, 1800), cv2.COLOR_BGR2GRAY)   # (not blurred: a thin printed line stays black)
    box = dark_borders(gray) or paper_edge_lines(sharp)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def find_object(img: np.ndarray) -> list | None:
    """The corners (0–1) of one thing lying on an even lid / background – an ID card, a visiting card, a receipt, a
    photo – or None. Phase 70: the lid's colour is read from the picture's border (it must be even there and nothing
    may touch the border); every pixel noticeably different from it (in Lab colour, so a pale blue card on a white lid
    counts) is "object"; the biggest solid region (filling ≥ 80 % of its turned rectangle, ≥ 75 % of its own pixels
    different from the lid – so lines of writing never count – 0.5–92 % of the picture) gives the corners of its turned rectangle (a card scanned a little crooked is set straight by the cut)."""
    small = downscale(img, 1000)
    h, w = small.shape[:2]
    if h < 40 or w < 40:
        return None
    lab = cv2.cvtColor(cv2.GaussianBlur(small, (0, 0), 1.6), cv2.COLOR_BGR2LAB).astype(np.float32)
    b = max(4, int(0.02 * min(h, w)))
    ring = np.concatenate([lab[:b].reshape(-1, 3), lab[-b:].reshape(-1, 3), lab[:, :b].reshape(-1, 3),
                           lab[:, -b:].reshape(-1, 3)])
    lid = np.median(ring, axis=0)
    spread = np.percentile(np.linalg.norm(ring - lid, axis=1), 90)
    if spread > 14:
        return None                                       # the border isn't an even lid (a sheet fills the glass)
    dist = np.linalg.norm(lab - lid, axis=2)
    thr = max(9.0, 2.5 * spread)
    raw = (dist > thr).astype(np.uint8)
    mask = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        area = cv2.contourArea(c)
        if not 0.005 * w * h <= area <= 0.92 * w * h:
            continue
        x, y, cw, ch = cv2.boundingRect(c)
        if x <= 1 or y <= 1 or x + cw >= w - 1 or y + ch >= h - 1:
            continue                                      # touches the edge: not lying on the lid
        rect = cv2.minAreaRect(c)
        (rw, rh) = rect[1]
        if rw * rh <= 0 or area / (rw * rh) < 0.8:
            continue                                      # not a filled shape
        inside = np.zeros_like(raw)
        cv2.drawContours(inside, [c], -1, 1, -1)
        if raw[inside > 0].mean() < 0.75:
            continue                                      # writing on the lid / a page, not one coloured thing
        best = rect
        break
    if best is None:
        return None
    q = _order(cv2.boxPoints(best))
    return [[float(min(max(px / w, 0.0), 1.0)), float(min(max(py / h, 0.0), 1.0))] for px, py in q]


def _paper_on_background(gray: np.ndarray, quad: np.ndarray) -> bool:
    """Is this four-sided shape really the sheet (on a desk / lid) – or a table or frame printed on the page (Phase 34:
    a scan was once cut down to its table)? Outside a real sheet there is no writing, and the background differs
    from the paper just inside the edge."""
    h, w = gray.shape[:2]
    inside = np.zeros((h, w), np.uint8)
    cv2.fillConvexPoly(inside, quad.astype(np.int32), 255)
    k = max(3, int(min(h, w) * 0.03))
    e1 = cv2.erode(inside, np.ones((k, k), np.uint8))
    ring_in = cv2.subtract(e1, cv2.erode(e1, np.ones((k, k), np.uint8)))   # (a little way in: not the edge line)
    ring_out = cv2.subtract(cv2.dilate(inside, np.ones((k, k), np.uint8)), inside)
    outside = inside == 0
    if ring_in.sum() == 0 or ring_out.sum() == 0 or not outside.any():
        return True
    back = float(np.median(gray[ring_out > 0]))
    differs = abs(back - float(np.median(gray[ring_in > 0]))) >= 10     # (medians: writing near the edge doesn't count)
    marks_outside = (np.abs(gray[outside].astype(np.int16) - back) > 60).mean()
    return differs and marks_outside < 0.06


def paper_edge_lines(gray: np.ndarray, most: float = 0.25) -> tuple | None:
    """A sheet on the glass narrower than the scan: beside it an even strip of the lid, then the thin shadow line of
    the sheet's edge running the whole length. Returns the 0–1 box inside those lines, or None.

    Only an even, empty strip from the edge, and only a line along almost the whole length that is a grey shadow,
    not black ink – so a frame printed on the page isn't taken for the sheet's edge."""
    g = gray if gray.ndim == 2 else cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    h, w = g.shape[:2]
    if h < 60 or w < 60:
        return None

    def cut(lines: np.ndarray) -> int:
        n = lines.shape[1]
        mid = lines[:, int(n * 0.03):max(int(n * 0.97), 2)].astype(np.int16)
        limit = int(len(mid) * most)
        if limit < 4:
            return 0
        lid = float(np.median(mid[:2]))
        for k in range(1, limit):
            if (mid[k] < lid - 25).mean() > 0.8:                         # a dark line along (nearly) all of it
                strip = mid[:k]
                if strip.std() > 10 or (strip < lid - 25).mean() > 0.01:  # the strip must be even and empty
                    return 0
                j = k
                while j < limit and (mid[j] < lid - 25).mean() > 0.5:     # (the line may be a few pixels wide)
                    j += 1
                if min(float(np.median(mid[i])) for i in range(k, j)) < 110:   # black: a printed frame, not a shadow
                    return 0
                return j + 1
        return 0

    left, right, top, bottom = cut(g.T), cut(g[:, ::-1].T), cut(g), cut(g[::-1])
    if not (left or right or top or bottom):
        return None
    x0, x1 = left / w, (w - right) / w
    y0, y1 = top / h, (h - bottom) / h
    return float(x0), float(y0), float(x1), float(y1)


def dark_borders(gray: np.ndarray, dark: int = 85, most: float = 0.25) -> tuple | None:
    """Black or very dark bands along the picture's edges (0–1 box of what is left), or None if there are none.

    A band is a run of rows / columns starting AT the edge whose middle part is nearly all dark; it stops at the
    first light row / column (the paper), and must be evenly black – a dark part of a photo is textured and is left
    alone. At most `most` of each side is cut."""
    g = gray if gray.ndim == 2 else cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    h, w = g.shape[:2]
    if h < 40 or w < 40:
        return None

    def run(lines: np.ndarray) -> int:
        # share of dark pixels in each line (the middle 90 % – corners may hold the other bands)
        n = lines.shape[1]
        mid = lines[:, int(n * 0.05):max(int(n * 0.95), int(n * 0.05) + 1)]
        frac = (mid < dark).mean(axis=1)
        limit = int(len(frac) * most)
        k = 0
        while k < limit and frac[k] > 0.85:
            k += 1
        if k >= limit:                                  # dark all the way in: a dark picture, not a band
            return 0
        after = frac[k:k + max(3, len(frac) // 50)]
        if not (after.size and after.mean() < 0.5):     # the band must give way to light paper
            return 0
        if k and (mid[:k].mean() > 40 or mid[:k].std() > 30):   # evenly black (a scanner band), not a dark scene
            return 0
        return k

    left = run(g.T)
    right = run(g[:, ::-1].T)
    top = run(g)
    bottom = run(g[::-1])
    if max(left, right) < max(2, w * 0.006) and max(top, bottom) < max(2, h * 0.006):
        return None
    pad_x, pad_y = (2 if left or right else 0), (2 if top or bottom else 0)   # (the band's soft edge too)
    x0 = min(w - 1, left + (pad_x if left else 0)) / w
    x1 = max(1, w - right - (pad_x if right else 0)) / w
    y0 = min(h - 1, top + (pad_y if top else 0)) / h
    y1 = max(1, h - bottom - (pad_y if bottom else 0)) / h
    if x1 - x0 < 0.3 or y1 - y0 < 0.3:
        return None
    return float(x0), float(y0), float(x1), float(y1)


def warp(img: np.ndarray, quad: list) -> np.ndarray:
    """Cut out the paper and straighten it (perspective correction)."""
    h, w = img.shape[:2]
    q = _order(np.array([[x * w, y * h] for x, y in quad], dtype=np.float32))
    tl, tr, br, bl = q
    width = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
    height = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
    if width < 20 or height < 20:
        return img
    dst = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)
    out = cv2.warpPerspective(img, cv2.getPerspectiveTransform(q, dst), (width, height),
                              flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    m = max(1, int(min(width, height) * 0.006))          # (a hair inside the edge: no strip of the desk left)
    return out[m:height - m, m:width - m]


def quad_box(quad: list, w: int, h: int) -> tuple[int, int, int, int]:
    """The rectangle around the corners, in pixels."""
    xs = [min(max(x, 0.0), 1.0) * w for x, _y in quad]
    ys = [min(max(y, 0.0), 1.0) * h for _x, y in quad]
    x0, y0, x1, y1 = int(round(min(xs))), int(round(min(ys))), int(round(max(xs))), int(round(max(ys)))
    return x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)


def apply_cut(img: np.ndarray, quad: list, cut: str = "perspective", keep_page: bool = False) -> np.ndarray:
    """Phase 70: the cut of a page.
    * "perspective" – the four corners become a straight rectangle (a sheet photographed at an angle, a card lying
      crooked) – `warp`;
    * "normal" – the plain rectangle around the corners, nothing bent (no distortion at all);
    * `keep_page` – the result is as big as the whole scan: white, with the cut part where it was (a perspective
      cut: set straight, centred on the same spot)."""
    h, w = img.shape[:2]
    if cut == "normal":
        x0, y0, x1, y1 = quad_box(quad, w, h)
        part = img[y0:y1, x0:x1]
        if part.size == 0:
            return img
        if not keep_page:
            return part.copy()
        out = np.full_like(img, 255)
        out[y0:y1, x0:x1] = part
        return out
    part = warp(img, quad)
    if not keep_page or part is img:
        return part
    out = np.full_like(img, 255)
    ph, pw = part.shape[:2]
    if pw > w or ph > h:                               # (bigger than the page once set straight: made to fit)
        k = min(w / pw, h / ph)
        part = cv2.resize(part, (max(1, int(pw * k)), max(1, int(ph * k))), interpolation=cv2.INTER_AREA)
        ph, pw = part.shape[:2]
    cx = sum(x for x, _y in quad) / 4 * w
    cy = sum(y for _x, y in quad) / 4 * h
    x0 = int(round(min(max(cx - pw / 2, 0), w - pw)))
    y0 = int(round(min(max(cy - ph / 2, 0), h - ph)))
    out[y0:y0 + ph, x0:x0 + pw] = part
    return out


def skew_angle(gray: np.ndarray) -> float:
    """How many degrees the lines of text lean (−15…15; 0 if unsure).

    Phase 35: found by turning the page in small steps and keeping the turn at which its rows of ink are sharpest
    (lines of text line up with the rows) – the old line search was misled by the straight left edge of a block of
    text and often answered 0. A page without clear lines of text (a photo, a drawing) is left alone."""
    small = downscale(gray, 900)
    bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    ink = float((bw > 0).mean())
    if not 0.003 < ink < 0.3:
        return 0.0
    h, w = bw.shape[:2]

    def sharpness(a: float) -> float:
        r = cv2.warpAffine(bw, cv2.getRotationMatrix2D((w / 2, h / 2), float(a), 1.0), (w, h),
                           flags=cv2.INTER_NEAREST, borderValue=0)
        rows = r.sum(axis=1, dtype=np.float64)
        return float(np.sum(np.diff(rows) ** 2))
    coarse = np.arange(-15.0, 15.01, 0.5)
    scores = [sharpness(a) for a in coarse]
    best = float(coarse[int(np.argmax(scores))])
    fine = np.arange(best - 0.5, best + 0.51, 0.1)
    fs = [sharpness(a) for a in fine]
    best, top = float(fine[int(np.argmax(fs))]), max(fs)
    if top < sharpness(0.0) * 1.25:                      # not clearly better than as it is: leave it
        return 0.0
    return round(best, 2)


def deskew(img: np.ndarray) -> np.ndarray:
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    a = skew_angle(gray)
    if abs(a) < 0.3:
        return img
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
    white = 255 if img.ndim == 2 else (255, 255, 255)
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=white)


# ------------------------------------------------------------------ looks
def _odd(n: float) -> int:
    n = max(3, int(n))
    return n if n % 2 else n + 1


def paper_background(img: np.ndarray) -> np.ndarray:
    """2.43.1: the paper's own colour everywhere on the page, without the letters – found from the paper alone (the
    ink and a rim around it are left out, then the gaps are filled from the paper around them). The old estimate
    took the brightest pixel nearby, which grain and JPEG ringing beside the letters push too bright: the paper
    around text then kept a yellow halo after cleaning."""
    h, w = img.shape[:2]
    small = downscale(img, 1000)
    sh, sw = small.shape[:2]
    k = _odd(max(sh, sw) / 40)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY) if small.ndim == 3 else small
    rough = cv2.medianBlur(cv2.dilate(gray, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))),
                           min(255, _odd(k * 1.5)))
    ink = gray.astype(np.float32) < rough.astype(np.float32) * 0.86
    ink = cv2.dilate(ink.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    weight = (~ink).astype(np.float32)
    sigma = max(2.0, k / 1.5)
    wsum = cv2.GaussianBlur(weight, (0, 0), sigma)
    planes = cv2.split(small) if small.ndim == 3 else [small]
    out = []
    for sp in planes:
        num = cv2.GaussianBlur(sp.astype(np.float32) * weight, (0, 0), sigma)
        bg = num / np.maximum(wsum, 1e-3)
        far = wsum < 0.02                                 # (deep inside a big dark area: the rough estimate)
        if far.any():
            bg[far] = cv2.GaussianBlur(cv2.dilate(sp, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))).astype(
                np.float32), (0, 0), k / 2)[far]
        out.append(cv2.resize(bg, (w, h), interpolation=cv2.INTER_CUBIC))
    return cv2.merge(out) if img.ndim == 3 else out[0]


def white_paper(img: np.ndarray) -> np.ndarray:
    """2.43.1: the page divided by its paper colour (paper_background) – the paper becomes white, shadows and the
    yellow tint go – then a soft white point: what is nearly paper becomes pure white (no grain, no tinted
    blotches), the letters keep their darkness."""
    bg = paper_background(img)
    f = img.astype(np.float32) / np.maximum(bg, 1.0)              # 1.0 = paper
    if f.ndim == 3:
        lum = f @ np.array([0.299, 0.587, 0.114], np.float32)
    else:
        lum = f
    lift = np.clip((lum - 0.80) / 0.13, 0, 1)                      # 0 below 80 % of the paper, 1 above 93 %
    lift = lift * lift * (3 - 2 * lift)                            # (smooth)
    dark = np.power(np.clip(f, 0, 1), 1.08)                         # (the letters stay as dark as they were)
    if f.ndim == 3:
        lift = lift[:, :, None]
    out = dark * (1 - lift) + lift
    return np.clip(out * 255.0, 0, 255).astype(np.uint8)


def letter_height(img: np.ndarray) -> float:
    """The usual height of a letter on this page in pixels (0: no text found) – Phase 96."""
    from . import dewarp
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    k = min(1.0, 1600 / max(gray.shape[:2]))
    small = cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else gray
    _ink, ch = dewarp._ink(small)
    return ch / k if ch > 0 else 0.0


def even_light(img: np.ndarray, ch: float) -> np.ndarray:
    """Phase 96 (the owner's photo: a shadow over the bottom of the page became black blots): the paper's
    brightness measured just around the letters – the page closed with a disc 2.5 letters wide, so the letters are
    filled in but a shadow's sharp edge is followed – then the page divided by it. No grey ghost along the
    shadow, no blots inside it."""
    k = max(5, int(2.5 * ch) | 1)
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    planes = cv2.split(img) if img.ndim == 3 else [img]
    out = []
    for p in planes:
        bg = cv2.morphologyEx(p, cv2.MORPH_CLOSE, se)
        bg = cv2.GaussianBlur(bg, (0, 0), max(1.0, k / 12))          # (a light blur: a shadow's edge stays sharp)
        out.append(cv2.divide(p, np.maximum(bg, 1), scale=255))
    res = cv2.merge(out) if img.ndim == 3 else out[0]
    return cv2.convertScaleAbs(res, alpha=255 / 245, beta=0)        # the paper: pure white


def even_background(img: np.ndarray) -> np.ndarray:
    """Divide by the paper's own brightness: shadows, uneven light and a yellow tint disappear, ink stays. The
    paper's brightness is found on a small copy: the ink is grown over (dilate), smoothed, then enlarged again.
    Phase 96: a page of text is measured around its letters instead (even_light – sharp shadows too)."""
    ch = letter_height(img)
    if 4 <= ch <= max(img.shape[:2]) / 25:
        return even_light(img, ch)
    h, w = img.shape[:2]
    small = downscale(img, 1000)
    k = _odd(max(small.shape[:2]) / 40)
    planes = cv2.split(img) if img.ndim == 3 else [img]
    small_planes = cv2.split(small) if small.ndim == 3 else [small]
    out = []
    for p, sp in zip(planes, small_planes):
        bg = cv2.dilate(sp, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
        bg = cv2.medianBlur(bg, min(255, _odd(k * 1.5)))
        bg = cv2.GaussianBlur(bg, (0, 0), k / 2)
        bg = cv2.resize(bg, (w, h), interpolation=cv2.INTER_CUBIC)
        out.append(cv2.divide(p, np.maximum(bg, 1), scale=255))
    res = cv2.merge(out) if img.ndim == 3 else out[0]
    return cv2.convertScaleAbs(res, alpha=255 / 245, beta=0)        # the paper: pure white


def stretch(gray: np.ndarray, low: float = 1, high: float = 99) -> np.ndarray:
    a, b = np.percentile(gray, (low, high))
    if b - a < 10:
        return gray
    return np.clip((gray.astype(np.float32) - a) * 255.0 / (b - a), 0, 255).astype(np.uint8)


def sharpen(img: np.ndarray, amount: float = 0.6, px300: float = 1.0) -> np.ndarray:
    """Unsharp mask at the size of a 300-dpi detail: `px300` = pixels of this picture per pixel at 300 dpi (a
    1200-dpi scan: 4) – so a high-resolution scan gets its letters sharpened, not its paper grain (Phase 60)."""
    blur = cv2.GaussianBlur(img, (0, 0), 1.6 * max(1.0, px300))
    return cv2.addWeighted(img, 1 + amount, blur, -amount, 0)


def saturate(img: np.ndarray, factor: float) -> np.ndarray:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[..., 1] = np.clip(hsv[..., 1] * factor, 0, 255)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)


def binarize(gray: np.ndarray, scale: int = 1) -> np.ndarray:
    """Black & white from a page with an even background (Phase 34 – sharper, thinner, cleaner text).

    * `scale` 2 = the page is enlarged smoothly first and made black & white at twice the resolution: the edges of
      letters follow the true shape between the scanner's pixels instead of becoming steps (a 300-dpi scan gives a
      600-dpi black & white page – still tiny, 1 bit per pixel).
    * The cut between ink and paper is set halfway (a bit darker) between the measured ink and paper of THIS page –
      the old local threshold made every stroke fat and blotchy.
    * Thin or faint strokes (hair lines of tables, light ballpoint, small print) are kept where they are clearly darker
      than their surroundings."""
    if scale > 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    step = max(1, int(max(gray.shape[:2]) / 1600))
    sample = gray[::step, ::step]                       # (every n-th pixel – not blurred, so ink stays dark)
    paper = float(np.percentile(sample, 90))
    dark = sample[sample < paper - 40]
    ink = float(np.percentile(dark, 10)) if dark.size > 50 else max(0.0, paper - 160)
    span = max(40.0, paper - ink)

    def darker_than(level: float) -> np.ndarray:        # 255 where gray < level (OpenCV: fast on big pages)
        return cv2.threshold(gray, int(np.ceil(level)) - 1, 255, cv2.THRESH_BINARY_INV)[1]
    solid = darker_than(paper - 0.55 * span)
    k = _odd(max(gray.shape[:2]) / 150)
    local = cv2.GaussianBlur(gray, (k, k), 0)
    stands_out = cv2.threshold(cv2.subtract(local, gray), int(0.3 * span), 255, cv2.THRESH_BINARY)[1]
    faint = cv2.bitwise_and(stands_out, darker_than(paper - 0.3 * span))
    return cv2.bitwise_not(cv2.bitwise_or(solid, faint))


INK_SHARE = 0.45                                # (the cut: this far from the ink towards the paper – as binarize)


def binarize_text(gray: np.ndarray, ch: float, scale: int = 1) -> np.ndarray:
    """Phase 96 – black & white for a page of text with **one weight everywhere**: each spot of the page is cut
    between its own paper brightness and its own ink darkness (both measured over 6 letters), 45 % of the way
    from the ink (as binarize does for the whole page – measured: as sharp as it on clean scans). Faint print and dark print come out equally thick (the owner, 25 Nov: cleaned words "somehow
    looking bold" here and there – one cut for the page gave dark words fat strokes, a rescue of faint words gave
    others thin ones). Where there is no ink worth the name, paper."""
    if scale > 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    f = gray.astype(np.float32)
    k = max(5, int(6 * ch * scale) | 1)                 # (6 letters: wide enough to find real ink and paper)
    # the paper and ink levels change slowly: measured on a small copy (the disc ~41 px there) and enlarged –
    # a 500-px disc on a full page took a minute
    step = max(1, int(k / 41))
    fac = 1.0 / step
    if step > 1:                                        # (each block's darkest / lightest pixel: thin ink stays dark)
        sq = np.ones((step, step), np.uint8)
        dark_small = cv2.erode(f, sq)[step // 2::step, step // 2::step]
        light_small = cv2.dilate(f, sq)[step // 2::step, step // 2::step]
    else:
        dark_small = light_small = f
    ks = max(5, int(k * fac) | 1)
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ks, ks))
    paper = cv2.GaussianBlur(cv2.dilate(light_small, se), (0, 0), ks / 3)
    ink = cv2.GaussianBlur(cv2.erode(dark_small, se), (0, 0), ks / 3)
    if step > 1:
        size = (f.shape[1], f.shape[0])
        paper = cv2.resize(paper, size, interpolation=cv2.INTER_LINEAR)
        ink = cv2.resize(ink, size, interpolation=cv2.INTER_LINEAR)
    span = paper - ink
    crisp = f < ink + INK_SHARE * span
    # blurred print (a phone photo's edge, worn ink) has its thin strokes much lighter than its thick ones: there a
    # cut nearer the paper adds a lot of ink (the letters were falling apart), on crisp print hardly any – so it
    # is used only where it adds much more
    soft = f < ink + 0.65 * span
    win = (k // 2) | 1
    d_crisp = cv2.boxFilter(crisp.astype(np.float32), -1, (win, win))
    d_soft = cv2.boxFilter(soft.astype(np.float32), -1, (win, win))
    blurred = d_soft > 1.6 * d_crisp + 0.01
    if not blurred.any():
        return np.where(crisp, 0, 255).astype(np.uint8)
    # in blurred print: of the cuts 50 … 65 %, the one whose strokes are as thick as the crisp print's
    weight = max(15, int(3 * ch * scale) | 1)

    def thickness(mask):
        mm = mask.astype(np.uint8)
        dist = cv2.distanceTransform(mm, cv2.DIST_L2, 3)
        num = cv2.boxFilter(dist, -1, (weight, weight), normalize=False)
        den = cv2.boxFilter(mm.astype(np.float32), -1, (weight, weight), normalize=False)
        return num / np.maximum(den, 1.0), den
    t_crisp, _n = thickness(crisp)
    keep = crisp & ~blurred
    usual = float(np.median(t_crisp[keep])) if keep.sum() > 500 else float(np.median(t_crisp[crisp]))
    best = soft.copy()
    best_gap = np.full(f.shape, np.inf, np.float32)
    lost_floor = 0.7 * d_soft                            # (a cut that loses the letters again is not taken)
    for share in (0.5, 0.55, 0.6, 0.65):
        cand = f < ink + share * span
        t, _den = thickness(cand)
        dens = cv2.boxFilter(cand.astype(np.float32), -1, (win, win))
        gap = np.abs(t - usual).astype(np.float32)
        gap[dens < lost_floor] = np.inf
        better = gap < best_gap
        best = np.where(better, cand, best)
        best_gap = np.where(better, gap, best_gap)
    out = np.where(np.where(blurred, best, crisp), 0, 255).astype(np.uint8)
    out[span < 35] = 255                                # (no ink here: blank paper stays blank)
    return out


def faint_lines(gray: np.ndarray, ch: float) -> np.ndarray:
    """Phase 96 (the owner, 25 Nov: "fainted lines or artifacts … the app is unable to detect those, because there
    are some writings over the lines"): how much darkness long thin lines add to each pixel – ruled paper, a
    scanner's streak, a printer's band – counting only lines much fainter than the writing. A long probe (15
    letters) laid along each line measures the line's own darkness even where letters cross it, so taking exactly
    that away leaves the letters whole. Dark lines (tables, underlines, rules the document was printed with) are
    content: not counted."""
    if ch <= 0:
        return np.zeros(gray.shape[:2], np.float32)
    dark = (255.0 - gray.astype(np.float32))
    ink_level = float(np.percentile(dark[dark > 40], 90)) if (dark > 40).sum() > 200 else 0.0
    if ink_level <= 0:
        return np.zeros(gray.shape[:2], np.float32)
    n = max(25, int(15 * ch))                          # (15 letters: longer than any word – a Hindi or Bengali
    lines = np.zeros_like(dark)                         #  word's top line is not taken for a ruled line)
    for kern in (np.ones((1, n), np.uint8), np.ones((n, 1), np.uint8)):
        along = cv2.morphologyEx(dark, cv2.MORPH_OPEN, kern)     # (darkness that runs the whole probe's length)
        lines = np.maximum(lines, along)
    # thin only (a line, not a shaded band): what a thin vertical / horizontal opening keeps of it
    thick = cv2.morphologyEx(lines, cv2.MORPH_OPEN, np.ones((max(3, int(0.45 * ch)),) * 2, np.uint8))
    lines = np.clip(lines - thick, 0, None)
    lines[lines < 8] = 0
    # a line as dark as the writing anywhere along it is content (a table, a rule, a Bengali word's top line) –
    # all of it is kept, its soft edges too (judged pixel by pixel, the edges of dark lines and letters were
    # taken for faint lines and the writing got thinner)
    strong = lines > 0.55 * ink_level
    if strong.any():
        n, lab = cv2.connectedComponents((lines > 0).astype(np.uint8), connectivity=8)
        bad = np.unique(lab[strong])
        lines[np.isin(lab, bad[bad > 0])] = 0
    return lines


def lift_faint_lines(img: np.ndarray, ch: float) -> np.ndarray:
    """The page without its faint lines (see faint_lines); the writing over them stays."""
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    lines = faint_lines(gray, ch)
    if not lines.any():
        return img
    if img.ndim == 2:
        return np.clip(img.astype(np.float32) + lines, 0, 255).astype(np.uint8)
    return np.clip(img.astype(np.float32) + lines[:, :, None], 0, 255).astype(np.uint8)


def clear_edges(bw: np.ndarray, ch: float) -> np.ndarray:
    """Phase 96: long thin dark marks lying along the edge of the picture (the table or the shadow beside a
    photographed page) become paper; letters near the edge are left alone."""
    inv = 255 - bw
    n, lab, st, _c = cv2.connectedComponentsWithStats(inv, 8)
    h, w = bw.shape[:2]
    out = bw.copy()
    for i in range(1, n):
        x, y, ww, hh, _a = (int(v) for v in st[i])
        edge = x <= 1 or y <= 1 or x + ww >= w - 1 or y + hh >= h - 1
        if edge and max(ww, hh) > 4 * ch and min(ww, hh) < 1.2 * ch:
            out[lab == i] = 255
    return out


def _lonely(mask: np.ndarray, candidates: np.ndarray, labels: np.ndarray, stats: np.ndarray, dist: int) -> np.ndarray:
    """Which candidate parts stand alone – nothing else of `mask` within `dist` pixels (dust on the paper), as
    opposed to the dot of an i, a full stop, a vowel sign or a digit next to the rest of the writing."""
    if not len(candidates):
        return candidates
    h, w = mask.shape[:2]
    integ = cv2.integral((mask > 0).astype(np.uint8))           # (h+1, w+1) running sums
    x, y = stats[candidates, cv2.CC_STAT_LEFT], stats[candidates, cv2.CC_STAT_TOP]
    bw, bh = stats[candidates, cv2.CC_STAT_WIDTH], stats[candidates, cv2.CC_STAT_HEIGHT]
    x0, y0 = np.clip(x - dist, 0, w), np.clip(y - dist, 0, h)
    x1, y1 = np.clip(x + bw + dist, 0, w), np.clip(y + bh + dist, 0, h)
    around = integ[y1, x1] - integ[y0, x1] - integ[y1, x0] + integ[y0, x0]
    return candidates[around <= stats[candidates, cv2.CC_STAT_AREA]]


def remove_specks(bw: np.ndarray, max_area: int = 0) -> np.ndarray:
    """Tiny black dots (dust, paper grain) turned white – only ones standing alone (Phase 34: before, the dots and
    full stops of the text went too)."""
    h, w = bw.shape[:2]
    max_area = max_area or max(2, int((max(h, w) / 3500) ** 2 * 3))   # ≈ 3 pixels at 300 dpi, 12 at 600
    ink = 255 - bw
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    small = np.where(stats[:, cv2.CC_STAT_AREA] <= max_area)[0]
    small = _lonely(ink, small[small != 0], labels, stats, max(3, int(max(h, w) / 400)))
    out = bw.copy()
    if len(small):
        out[np.isin(labels, small)] = 255
    return out


NEUTRAL_MAX_CAST = 0.12        # Phase 71: a stronger tint than this isn't a scanner's cast – it is the thing's colour
NEUTRAL_MIN_PAPER = 0.05       # … and at least this share of the picture must be pale, nearly grey paper


def neutral_colours(img: np.ndarray) -> np.ndarray:
    """A scanner's colour cast removed (Phase 34): the paper – the brightest part of the page – is made neutral
    white (a dull grey paper up to 20 % brighter, at most to 245), and every colour of the page is corrected by the
    same amounts (what VueScan calls white balance).

    Phase 71 (the owner: colours became "more vivid or over saturated"): only pale, nearly grey pixels count as paper
    (a cut card's pale blue or a photo's sky is not paper); with less than 5 % of such paper, or a tint stronger than
    12 % (that is the paper's own colour, not a cast), nothing is changed; the colour correction itself is at most
    ± 12 % per channel. Off by default for new scans (Adjust → Neutral colours)."""
    if img.ndim != 3:
        return img
    small = downscale(img, 900)
    lum = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    sat = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)[..., 1]
    pale = (lum >= np.percentile(lum, 85)) & (lum >= 140) & (sat <= 50)
    if pale.sum() < max(200, NEUTRAL_MIN_PAPER * lum.size):
        return img
    ref = small[pale].reshape(-1, 3).mean(axis=0, dtype=np.float64)              # (float32 sums drift)
    top = float(ref.max())
    if (top - float(ref.min())) / max(top, 1.0) > NEUTRAL_MAX_CAST:
        return img
    colour = np.clip(top / np.maximum(ref, 1.0), 1.0, 1.0 + NEUTRAL_MAX_CAST)          # each channel up to the top
    bright = max(1.0, min(245.0, top * 1.2) / max(top, 1.0))                             # dull grey paper lifted a bit
    gains = colour * bright
    if np.all(np.abs(gains - 1) < 0.015):
        return img
    x = np.arange(256, dtype=np.float32)
    luts = [np.clip(x * g, 0, 255).astype(np.uint8) for g in gains]
    return cv2.merge([cv2.LUT(c, lut) for c, lut in zip(cv2.split(img), luts)])


def restore_colours(img: np.ndarray) -> np.ndarray:
    """Faded photos / slides: each colour stretched to its own full range (removes the cast that fading leaves –
    usually red or yellow), then a little more colour and contrast."""
    out = np.empty_like(img)
    for c in range(3):
        ch = img[..., c]
        lo, hi = np.percentile(ch, (0.5, 99.5))
        if hi - lo < 8:
            out[..., c] = ch
            continue
        out[..., c] = np.clip((ch.astype(np.float32) - lo) * 255.0 / (hi - lo), 0, 255).astype(np.uint8)
    lab = cv2.cvtColor(out, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8)).apply(lab[..., 0])
    return saturate(cv2.cvtColor(lab, cv2.COLOR_LAB2BGR), 1.25)


def levels(img: np.ndarray, black: int = 0, white: int = 255, gamma: float = 1.0) -> np.ndarray:
    """Black point, white point and midtones (like a scanner program's levels)."""
    black, white = int(max(0, min(250, black))), int(max(black + 5, min(255, white)))
    if black == 0 and white == 255 and abs(gamma - 1.0) < 1e-3:
        return img
    x = np.arange(256, dtype=np.float32)
    lut = np.clip((x - black) / (white - black), 0, 1) ** (1.0 / max(0.1, min(5.0, gamma)))
    return cv2.LUT(img, (lut * 255).astype(np.uint8))


def remove_dust(img: np.ndarray) -> np.ndarray:
    """Dust specks and thin scratches (a software stand-in for a scanner's infrared cleaning): small spots that
    differ strongly from what is around them are found and painted over from their surroundings."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = gray.shape[:2]
    k = _odd(max(5, min(h, w) / 300))
    med = cv2.medianBlur(gray, k)
    diff = cv2.absdiff(gray, med)
    mask = (diff > 40).astype(np.uint8) * 255
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    limit = max(4, int(h * w / 20000))
    keep = np.zeros(n, bool)
    for i in range(1, n):
        a, bw, bh = stats[i, cv2.CC_STAT_AREA], stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]
        thin = min(bw, bh) <= k and max(bw, bh) >= 4 * min(bw, bh)            # a scratch: long and thin
        keep[i] = a <= limit or (thin and a <= limit * 20)
    # Phase 34: only marks standing alone – the strokes, dots and digits of writing sit close to other writing
    # (before, whole words of small print were painted over as "dust")
    cand = _lonely(mask, np.where(keep)[0], labels, stats, max(4, int(min(h, w) / 250)))
    keep = np.zeros(n, bool)
    keep[cand] = True
    mask = np.where(keep[labels], 255, 0).astype(np.uint8)
    if not mask.any():
        return img
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    return cv2.inpaint(img, mask, 3, cv2.INPAINT_TELEA)


def find_photos(img: np.ndarray, max_photos: int = 12) -> list[list]:
    """Several photos laid on the scanner glass at once: each one's corners (0–1 of the scan), largest first – so
    one scan becomes one page per photo ("auto-crop multiple photos")."""
    small = downscale(img, 1200)
    h, w = small.shape[:2]
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    bg = int(np.median(np.concatenate([gray[:5].ravel(), gray[-5:].ravel(), gray[:, :5].ravel(),
                                       gray[:, -5:].ravel()])))       # the lid / glass, from the scan's edges
    mask = (cv2.absdiff(gray, np.full_like(gray, bg)) > 18).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:max_photos]:
        if cv2.contourArea(c) < 0.02 * w * h:
            break
        box = cv2.boxPoints(cv2.minAreaRect(c))
        q = _order(box)
        out.append([[float(min(max(x / w, 0), 1)), float(min(max(y / h, 0), 1))] for x, y in q])
    return out


def apply_preset(img: np.ndarray, preset: str, scale: int = 1, px300: float = 1.0) -> np.ndarray:
    """`scale` (black & white looks only): made at that many times the resolution (see binarize). `px300`: this
    picture's pixels per 300-dpi pixel (sharpening follows the resolution)."""
    if preset == "original" or preset not in PRESET_KEYS:
        return img
    if preset == "restore":
        return restore_colours(img)
    if preset == "whiten":
        return even_background(img)
    if preset == "auto":
        out = even_background(img)
        lab = cv2.cvtColor(out, cv2.COLOR_BGR2LAB)
        lab[..., 0] = stretch(lab[..., 0], 0.5, 99.5)
        return sharpen(cv2.cvtColor(lab, cv2.COLOR_LAB2BGR), 0.4, px300)
    if preset == "vivid":
        out = even_background(img)
        lab = cv2.cvtColor(out, cv2.COLOR_BGR2LAB)
        lab[..., 0] = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(lab[..., 0])
        out = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
        return sharpen(saturate(out, 1.5), 0.8, px300)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if preset == "gray":
        return cv2.cvtColor(stretch(gray), cv2.COLOR_GRAY2BGR)
    ch = letter_height(gray) if preset in ("bw", "ocr") else 0.0
    text = 4 <= ch <= max(gray.shape[:2]) / 25          # (Phase 96: a page of text – local black & white)
    if preset == "bw":
        if text:
            g = lift_faint_lines(even_light(gray, ch), ch)          # (Phase 96: faint ruled lines, streaks)
            bw = clear_edges(binarize_text(g, ch, scale), ch * scale)
            return cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR)
        return cv2.cvtColor(binarize(even_background(gray), scale), cv2.COLOR_GRAY2BGR)
    if preset == "ocr":
        g = deskew(lift_faint_lines(even_light(gray, ch), ch) if text else even_background(gray))
        if max(g.shape) <= 2400:                        # small pictures (phone photos): grain smoothed first
            g = cv2.fastNlMeansDenoising(g, None, 7, 7, 21)
        if text:
            return cv2.cvtColor(remove_specks(clear_edges(binarize_text(g, ch, scale), ch * scale)),
                                cv2.COLOR_GRAY2BGR)
        return cv2.cvtColor(remove_specks(binarize(g, scale)), cv2.COLOR_GRAY2BGR)
    return img


def is_blank(img: np.ndarray, coverage: float = 0.001) -> bool:
    """An empty page (the back of a one-sided sheet in the feeder): after evening out the paper, less than
    `coverage` (0.1 %) of the page – margins left out, specks of a few pixels not counted – is ink (Phase 35; like
    NAPS2's "exclude blank pages"). One short line of writing is enough to keep a page."""
    small = downscale(img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), 1400)
    h, w = small.shape[:2]
    my, mx = int(h * 0.04), int(w * 0.04)                  # (edges: shadows of the sheet, holes, the lid)
    g = even_background(small[my:h - my, mx:w - mx])
    ink = (g < 160).astype(np.uint8)
    n, _labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    real = stats[1:, cv2.CC_STAT_AREA]
    return float(real[real > 4].sum()) / ink.size < coverage


def halves(quad: list | None) -> list[list]:
    """An open book scanned as one picture: the left and the right page (corners 0–1, inside the page's cut)."""
    q = quad or [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    tl, tr, br, bl = q
    top = [(tl[0] + tr[0]) / 2, (tl[1] + tr[1]) / 2]
    bottom = [(bl[0] + br[0]) / 2, (bl[1] + br[1]) / 2]
    return [[list(tl), top, bottom, list(bl)], [top, list(tr), list(br), bottom]]


def interleave(items: list, backs_reversed: bool = True) -> list:
    """Manual two-sided scanning (Phase 35): the fronts were scanned first, then the stack was turned over and the
    backs scanned – so the backs come in reverse order. Returns front 1, back 1, front 2, back 2 … (an odd extra
    page stays at the end)."""
    n = (len(items) + 1) // 2
    fronts, backs = items[:n], items[n:]
    if backs_reversed:
        backs = backs[::-1]
    out = []
    for i, f in enumerate(fronts):
        out.append(f)
        if i < len(backs):
            out.append(backs[i])
    return out + backs[len(fronts):]


# ------------------------------------------------------------------ whiteout
WHITEOUT_MODES = {"paper": "Paper colour (found around the stroke)", "heal": "Heal – fill from around (no trace)",
                  "colour": "A colour you pick", "white": "Pure white"}


def _stroke_mode(st: dict) -> str:
    m = st.get("mode")
    if m in WHITEOUT_MODES:
        return m
    return "colour" if st.get("colour") else "white"           # (strokes saved before Phase 60)


def paper_colour(img: np.ndarray, mask: np.ndarray, reach: int) -> tuple:
    """The colour of the paper right around a stroke (BGR): the ring outside it, its lighter part (not ink)."""
    k = max(3, int(reach)) | 1
    ring = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1))) > 0
    ring &= mask == 0
    px = img[ring]
    if len(px) < 8:
        return (255, 255, 255)
    lum = px.astype(np.float32) @ np.array([0.114, 0.587, 0.299], np.float32)
    paper = px[lum >= np.percentile(lum, 35)]
    if len(paper) < 4:
        paper = px
    return tuple(int(v) for v in np.median(paper, axis=0))


def _grain(img: np.ndarray, mask: np.ndarray, reach: int, seed: int) -> np.ndarray:
    """Noise with the paper's own grain (its spread around the stroke) – a flat patch is what gives a retouch
    away."""
    k = max(3, int(reach)) | 1
    ring = (cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1))) > 0) & (mask == 0)
    px = img[ring].astype(np.float32)
    if len(px) < 8:
        return np.zeros(img.shape, np.float32)
    lum = px @ np.array([0.114, 0.587, 0.299], np.float32)
    light = px[lum >= np.percentile(lum, 35)]
    sd = float(np.clip(np.std(light - np.median(light, axis=0)) if len(light) > 4 else 0.0, 0.0, 8.0))
    if sd < 0.5:
        return np.zeros(img.shape, np.float32)
    rng = np.random.default_rng(seed)
    n = rng.normal(0.0, sd, img.shape[:2]).astype(np.float32)
    n = cv2.GaussianBlur(n, (0, 0), 0.5) * 1.6       # (the blur takes some of it away – given back)
    return np.repeat(n[..., None], img.shape[2], axis=2) if img.ndim == 3 else n


def apply_strokes(img: np.ndarray, strokes: list) -> np.ndarray:
    """The whiteout / retouch brush (positions are 0–1 of the result, so they fit at any size). Each stroke has a
    mode (Phase 60): "paper" – the paper's own colour found around it, with its grain; "heal" – filled from what is
    around it (OpenCV inpainting), with the grain; "colour" – a colour picked from the page; "white"."""
    if not strokes:
        return img
    out = img.copy()
    h, w = out.shape[:2]
    for n, st in enumerate(strokes):
        pts = [(int(x * w), int(y * h)) for x, y in st.get("pts") or []]
        if not pts:
            continue
        r = max(1, int(float(st.get("r", 0.01)) * w))
        mode = _stroke_mode(st)
        pad = max(12, 3 * r)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0 = max(0, min(xs) - r - pad), max(0, min(ys) - r - pad)
        x1, y1 = min(w, max(xs) + r + pad + 1), min(h, max(ys) + r + pad + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        crop = out[y0:y1, x0:x1]
        mask = np.zeros(crop.shape[:2], np.uint8)
        local = [(x - x0, y - y0) for x, y in pts]
        if len(local) == 1:
            cv2.circle(mask, local[0], r, 255, -1, cv2.LINE_AA)
        for a, b in zip(local, local[1:]):
            cv2.line(mask, a, b, 255, 2 * r, cv2.LINE_AA)
        hard = (mask > 0).astype(np.uint8) * 255
        seed = abs(hash((tuple(pts[:4]), r, n))) % (2 ** 32)
        if mode == "white":
            fill = np.full(crop.shape, 255, np.float32)
        elif mode == "colour":
            fill = np.empty(crop.shape, np.float32)
            fill[...] = [float(c) for c in list(st.get("colour") or (255, 255, 255))[:3]]
        elif mode == "paper":
            fill = np.empty(crop.shape, np.float32)
            fill[...] = paper_colour(crop, hard, max(4, r // 2))
            fill += _grain(crop, hard, max(4, r // 2), seed)
        else:                                                   # heal
            healed = cv2.inpaint(crop, cv2.dilate(hard, np.ones((3, 3), np.uint8)), max(3, r // 2),
                                 cv2.INPAINT_TELEA)
            fill = healed.astype(np.float32) + _grain(crop, hard, max(4, r // 2), seed)
        # (a soft edge of a pixel or two, so the stroke has no outline)
        alpha = cv2.GaussianBlur(mask.astype(np.float32) / 255.0, (0, 0), max(0.6, r * 0.04))
        alpha = np.maximum(alpha, mask.astype(np.float32) / 255.0)     # (fully covered inside, soft just outside)
        if crop.ndim == 3:
            alpha = alpha[..., None]
        blended = crop.astype(np.float32) * (1 - alpha) + fill * alpha
        out[y0:y1, x0:x1] = np.clip(blended + 0.5, 0, 255).astype(np.uint8)
    return out


# ------------------------------------------------------------------ one page, start to finish
_cache: dict = {}
_lock = threading.Lock()


def original(path: str) -> np.ndarray:
    """The original picture (the last few are kept in memory; pages are made in several threads)."""
    key = (path, os.path.getmtime(path) if os.path.exists(path) else 0)
    with _lock:
        if key in _cache:
            return _cache[key]
    img = load(path)
    with _lock:
        _cache[key] = img
        while len(_cache) > 1 and (len(_cache) > 6 or sum(v.nbytes for v in _cache.values()) > CACHE_BYTES):
            _cache.pop(next(iter(_cache)))                 # (the oldest first; the newest always stays)
    return img


SUPERSAMPLE_BELOW = 4200        # black & white pages smaller than this (long side ≈ 360 dpi A4) are made at 2×
BW_PREVIEW_WORK = 4000          # black & white previews are made from at most this many pixels, then made smaller


def render(page: Page, max_side: int | None = None, info: dict | None = None) -> np.ndarray:
    """The page as it will be saved (or smaller, for the screen – `max_side`).

    Phase 34: a black & white look is made from the full picture (at most BW_PREVIEW_WORK pixels for the screen)
    and only then made smaller, so the preview shows what will be saved – before, the screen copy was made black &
    white at about 130 dpi and looked broken. `info["scale"]` tells how much bigger than the scan the result is."""
    img = rotate90(original(page.src), page.rot)
    full_long = max(img.shape[:2])
    binary = page.preset in BINARY
    work = (max(max_side, min(BW_PREVIEW_WORK, max_side * 3)) if binary else max_side) if max_side else None
    if work:
        img = downscale(img, int(work * 1.25))
    if page.quad:
        img = apply_cut(img, page.quad, page.cut, page.keep_page)
    if work:
        img = downscale(img, work)
    if page.flatten and page.preset != "original":        # ("Original": the page as it was photographed)
        from . import dewarp                          # Phase 96: curved lines straight (unchanged when not sure)
        fi: dict = {}
        img = dewarp.flatten(img, fi)
        if info is not None:
            info["flattened"] = bool(fi.get("used"))
    if page.straighten:
        img = deskew(img)
    if page.neutral:
        img = neutral_colours(img)
    if page.dust:
        img = remove_dust(img)
    scale = 1
    if binary:
        long = max(img.shape[:2])
        if max_side is None:
            scale = 2 if long < SUPERSAMPLE_BELOW else 1
        elif max_side > long * 1.15:                    # zoomed in past the scan's own pixels
            scale = 2
    px300 = (page.dpi / 300.0) * (max(img.shape[:2]) / max(1, full_long)) if page.dpi else 1.0
    img = levels(apply_preset(img, page.preset, scale, px300), page.black, page.white, page.gamma)
    if max_side:
        img = downscale(img, max_side)
    if info is not None:
        info["scale"] = scale
    return apply_strokes(img, page.strokes)


def to_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ValueError("couldn't make a picture")
    return buf.tobytes()


# ------------------------------------------------------------------ several passes of one scan
def average_passes(paths: list[str], out: str) -> str:
    """The same page scanned several times, lined up and averaged: less scanner noise (most visible in dark parts
    of photos and film). 16-bit scans stay 16-bit."""
    imgs = [cv2.imread(p, cv2.IMREAD_UNCHANGED) for p in paths]
    imgs = [i for i in imgs if i is not None]
    if not imgs:
        raise ValueError("no scans to combine")
    base = imgs[0]
    acc = base.astype(np.float64)
    g0 = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY) if base.ndim == 3 else base
    g0 = g0.astype(np.float32)
    n = 1
    for im in imgs[1:]:
        if im.shape != base.shape:
            continue
        g = (cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) if im.ndim == 3 else im).astype(np.float32)
        (dx, dy), _r = cv2.phaseCorrelate(g0, g)                  # the scan head never stops at the same spot
        m = np.float32([[1, 0, -dx], [0, 1, -dy]])
        im = cv2.warpAffine(im, m, (im.shape[1], im.shape[0]), borderMode=cv2.BORDER_REPLICATE)
        acc += im
        n += 1
    res = np.clip(acc / n + 0.5, 0, np.iinfo(base.dtype).max).astype(base.dtype)
    if not cv2.imwrite(out, res):
        raise ValueError("couldn't save the combined scan")
    return out


# ------------------------------------------------------------------ turning pages upright (reads the text)
def upright_turns(path: str, tessdata: str, language: str = "eng") -> int:
    """(helper process) Quarter turns (clockwise) that make the text readable: the page is read 4 ways by
    Tesseract and the way with the most real words wins. 0 if it isn't clear (photos, too little text)."""
    import pymupdf as fitz
    from spellchecker import SpellChecker
    import re as _re
    img = downscale(load(path), 1200)
    known = SpellChecker()
    first = lines_turn(img)                        # lines across (0 / 180°) or up-down (90 / 270°): fast check…
    scores = [-1, -1, -1, -1]
    for k in (first, first + 2):                   # …then only those two ways are read
        rot = rotate90(img, k)
        ok, buf = cv2.imencode(".png", rot)
        pix = fitz.Pixmap(buf.tobytes())
        doc = fitz.open("pdf", pix.pdfocr_tobytes(language=language, tessdata=tessdata))
        text = doc[0].get_text()
        doc.close()
        words = [w.lower() for w in _re.findall(r"[A-Za-z]{3,}", text)]
        real = known.known(set(words))
        scores[k] = sum(1 for w in words if w in real)
    best = max(range(4), key=lambda i: scores[i])
    other = scores[(best + 2) % 4]
    return best if scores[best] >= 5 and scores[best] >= 1.5 * max(1, other) else 0


def lines_turn(img: np.ndarray) -> int:
    """0 if the lines of text run across the picture, 1 if they run up and down: between lines of text there are
    rows with no ink at all, while hardly any column is empty (and the other way round when turned)."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    ys, xs = np.nonzero(ink)
    if len(xs) < 50:
        return 0
    ink = ink[ys.min():ys.max() + 1, xs.min():xs.max() + 1].astype(np.float32)
    rows, cols = ink.mean(axis=1), ink.mean(axis=0)
    empty_rows = float(np.mean(rows < 0.1 * rows.mean()))
    empty_cols = float(np.mean(cols < 0.1 * cols.mean()))
    return 0 if empty_rows >= empty_cols else 1


def upright_job(paths: list[str], language: str = "eng") -> list[int]:
    from .ocr import ensure_languages
    tess = ensure_languages([language])
    return [upright_turns(p, tess, language) for p in paths]


# ------------------------------------------------------------------ the PDF
PAGE_SIZES = {"fit": None, "a4": (595.0, 842.0), "letter": (612.0, 792.0)}


def save_tiff(pages: list[Page], out: str, progress=None, stop=None) -> str:
    """One multi-page TIFF (black & white pages as CCITT Group 4 when every page is black & white, else LZW –
    both lossless)."""
    from PIL import Image
    ims, dpis = [], []
    all_bw = all(p.preset in BINARY for p in pages)
    for n, page in enumerate(pages):
        if stop is not None and stop.is_set():
            raise InterruptedError("Stopped")
        info: dict = {}
        img = render(page, info=info)
        dpis.append(int((page.dpi or 300) * info.get("scale", 1)))
        if all_bw:
            ims.append(Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)).convert("1"))
        else:
            ims.append(Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)))
        if progress:
            progress((n + 1) / len(pages))
    tmp = out + ".part"
    d = max(dpis) if dpis else 300
    ims[0].save(tmp, "TIFF", save_all=True, append_images=ims[1:], dpi=(d, d),
                compression="group4" if all_bw else "tiff_lzw")
    os.replace(tmp, out)
    return out


def save_images(pages: list[Page], folder: str, base: str, fmt: str = "jpg", quality: int = 90,
                progress=None, stop=None) -> list[str]:
    """One picture per page: "<base> 001.jpg", "<base> 002.jpg"… (an existing file is never overwritten)."""
    from PIL import Image
    os.makedirs(folder, exist_ok=True)
    outs = []
    for n, page in enumerate(pages):
        if stop is not None and stop.is_set():
            raise InterruptedError("Stopped")
        img = Image.fromarray(cv2.cvtColor(render(page), cv2.COLOR_BGR2RGB))
        i = n + 1
        while True:
            target = os.path.join(folder, f"{base} {i:03d}.{fmt}")
            if not os.path.exists(target):
                break
            i += 1000
        dpi = (page.dpi, page.dpi) if page.dpi else None             # (photo programs print at the real size)
        extra = {"dpi": dpi} if dpi else {}
        if fmt == "png":
            (img.convert("1") if page.preset in BINARY else img).save(target, "PNG", optimize=True, **extra)
        else:
            img.save(target, "JPEG", quality=min(95, int(quality)), optimize=True,
                     subsampling=0 if quality >= 90 else 2, **extra)
        outs.append(target)
        if progress:
            progress((n + 1) / len(pages))
    return outs


def next_name(folder: str, pattern: str, ext: str, when=None) -> str:
    """Auto-save names: {date} {time} {n} in your pattern ("Scan {date} {n}" → "Scan 2026-10-16 003.pdf");
    {n} counts up to the first number not used yet in the folder."""
    import datetime
    import re as _re
    when = when or datetime.datetime.now()
    pat = (pattern or "Scan {date} {n}").strip()
    pat = _re.sub(r'[\\/:*?"<>|]', "_", pat)[:120]
    if "{n}" not in pat:
        pat += " {n}"
    for n in range(1, 100000):
        name = pat.replace("{date}", when.strftime("%Y-%m-%d")).replace("{time}", when.strftime("%H-%M-%S")) \
            .replace("{n}", f"{n:03d}")
        target = os.path.join(folder, name + ext)
        if not os.path.exists(target):
            return target
    raise ValueError("no free file name")


def page_points(page: Page, w: int, h: int, scale: int = 1) -> tuple[float, float]:
    """The PDF page size of a scan "as it is" (Phase 60): its real size when its resolution is known (a 6 × 4 inch
    photo stays 6 × 4 inches), else A4 width in the picture's shape."""
    if page.dpi and page.dpi >= 50:
        d = page.dpi * max(1, scale)
        return w / d * 72.0, h / d * 72.0
    return 595.0, 595.0 * h / max(1, w)


def save_pdf(pages: list[Page], out: str, page_size: str = "fit", quality: int = 92, progress=None,
             stop=None) -> str:
    """One PDF page per picture. Black & white looks are stored as 1-bit pictures (a page of text ≈ 30–80 KB);
    the others as JPEG – at 90 % and above with full colour detail (no 4:2:0 subsampling: sharp coloured text), and
    at 100 % without any loss (PNG inside the PDF, Phase 60). "fit": the page has the scan's real size (see
    page_points)."""
    import pymupdf as fitz
    from PIL import Image
    if not pages:
        raise ValueError("no pages")
    doc = fitz.open()
    try:
        for n, page in enumerate(pages):
            if stop is not None and stop.is_set():
                raise InterruptedError("Stopped")
            info: dict = {}
            img = render(page, info=info)
            h, w = img.shape[:2]
            buf = io.BytesIO()
            if page.preset in BINARY:
                Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)).convert("1").save(buf, "PNG", optimize=True)
            elif int(quality) >= LOSSLESS:
                ok, enc = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 6])
                if not ok:
                    raise ValueError("couldn't make the page")
                buf.write(enc.tobytes())
            else:
                Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).save(
                    buf, "JPEG", quality=int(quality), optimize=True, subsampling=0 if int(quality) >= 90 else 2)
            size = PAGE_SIZES.get(page_size)
            if size is None:
                pw, ph = page_points(page, w, h, info.get("scale", 1))
            else:
                pw, ph = size if (h >= w) else (size[1], size[0])
            pdf_page = doc.new_page(width=pw, height=ph)
            pdf_page.insert_image(pdf_page.rect, stream=buf.getvalue(), keep_proportion=True)
            if progress:
                progress((n + 1) / len(pages))
        doc.set_metadata({"producer": "Rangvo – Scan & enhance", "creator": "", "title": ""})
        tmp = out + ".part"
        doc.save(tmp, garbage=3, deflate=True)
    finally:
        doc.close()
    os.replace(tmp, out)
    return out
