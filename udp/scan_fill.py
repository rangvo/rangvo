"""Phase 104 – filling an area of a scan, and taking stains out (the owner: "better Drag-a-box fill (LaMa) +
spill / stain restoration").

* `fill(img, box)` – the pixels of `box` (x0, y0, x1, y1) of a picture made to look like what is around them:
  - with **LaMa** (big-lama, Apache-2.0, through OpenCV Zoo's ONNX file – 93 MB, downloaded once from the OpenCV
    Zoo, checked against its SHA-256, run on the CPU by the ONNX runtime): the area and its surroundings (as much
    again on each side) at 512 × 512, only the area taken back – paper, lines, shading and photos continue through it;
  - without it: **paper fill** – the smooth light around the area (shading, yellowed edges, a scanner's shadow)
    carried across it, with the paper's own grain on top, ink around it left out. Before Phase 104 the area got
    one flat colour, which showed as a patch on shaded or textured paper.
* `erase(img, area)` – Phase 133A: only the ink / object inside an area goes (a mask, not the rectangle), the paper that
  was already there stays untouched – so no box can show. See the function.
* `clean_stains(img, box=None)` – coffee rings, ink spills, damp marks and shadows taken out of the paper while the
  writing and print stay: the paper's light is measured over a large neighbourhood (`_paper_light`) and each pixel
  divided by it; the strokes are darker than their own neighbourhood, so they stay. Coloured stains lose their
  colour; dark blots bigger than letters fade to paper.

Pure NumPy / OpenCV; nothing here touches the PDF (page_objects.fill_area and .clean_stains do that).
"""
from __future__ import annotations

import hashlib
import os
import threading

from . import paths

MODEL = "inpainting_lama_2025jan.onnx"
URL = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/inpainting_lama/" + MODEL
SHA256 = "7df918ac3921d3daf0aae1d219776cf0dc4e4935f035af81841b40adcf74fdf2"
SIZE = 92591623
MB = 93
SIDE = 512                                  # the model works on 512 × 512

_session = None
_lock = threading.Lock()


def _np():
    import numpy as np
    return np


def _cv2():
    import cv2
    return cv2


# ------------------------------------------------------------------ the model
def folder():
    d = paths.data_dir() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def model_path() -> str:
    return str(folder() / MODEL)


def have_runtime() -> bool:
    import importlib.util
    return importlib.util.find_spec("onnxruntime") is not None


def have_model() -> bool:
    p = model_path()
    return os.path.isfile(p) and os.path.getsize(p) == SIZE


def model_file() -> str:
    """The model to use: the app's own copy, else the one lying in Rangvo's "models" folder beside the program ("" – none).
    Phase 133A: it lay there on the owner's PC (the photo enhancer used it) and the eraser never looked."""
    if have_model():
        return model_path()
    if os.environ.get("UDP_DATA_DIR"):                       # (another data folder: a test – only what is in it counts)
        return ""
    from .tools import app_root
    p = app_root().parent / "models" / MODEL
    try:
        return str(p) if p.is_file() and p.stat().st_size == SIZE else ""
    except OSError:
        return ""


def ready() -> bool:
    return have_runtime() and bool(model_file())


def download(progress=None, stop: threading.Event | None = None) -> None:
    """The model, once – checked against its SHA-256 (a wrong file is never kept)."""
    import urllib.request
    dest = model_path()
    if have_model():
        return
    tmp = dest + ".part"
    h = hashlib.sha256()
    done = 0
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": "Rangvo"})
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:   # noqa: S310 (fixed address)
            while True:
                if stop is not None and stop.is_set():
                    raise InterruptedError("Stopped")
                chunk = r.read(512 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(min(0.999, done / SIZE))
        if h.hexdigest() != SHA256:
            raise RuntimeError("The fill model isn't the expected file (its SHA-256 differs) – nothing was kept")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if progress:
        progress(1.0)


def install_from(path: str) -> bool:
    """A copy of the model you already have (checked like a download). True when it was the right file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != SHA256:
        return False
    import shutil
    shutil.copyfile(path, model_path())
    return True


def remove() -> int:
    global _session
    p = model_path()
    with _lock:
        _session = None
    if os.path.isfile(p):
        n = os.path.getsize(p)
        os.remove(p)
        return n
    return 0


def _model():
    global _session
    with _lock:
        if _session is None:
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = max(1, min(4, (os.cpu_count() or 2) - 1))   # (the PC stays usable)
            _session = ort.InferenceSession(model_file() or model_path(), sess_options=opts, providers=["CPUExecutionProvider"])
        return _session


# ------------------------------------------------------------------ filling
def fill(img, box, use_model: bool | None = None):
    """A copy of `img` (H × W or H × W × 3, uint8) with `box` filled. `use_model` None = LaMa when installed."""
    x0, y0, x1, y1 = (int(v) for v in box)
    H, W = img.shape[:2]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
    if x1 <= x0 or y1 <= y0:
        return img.copy()
    if use_model is None:
        use_model = ready()
    if use_model:
        try:
            return _fill_lama(img, (x0, y0, x1, y1))
        except Exception:  # noqa: BLE001 - never worse than before: the paper fill
            pass
    return _fill_paper(img, (x0, y0, x1, y1))


def _context(img, box, scale: float):
    """The area with as much again around it on each side (at least 32 px), inside the picture."""
    x0, y0, x1, y1 = box
    H, W = img.shape[:2]
    m = max(32, int(scale * max(x1 - x0, y1 - y0)))
    return max(0, x0 - m), max(0, y0 - m), min(W, x1 + m), min(H, y1 + m)


def _fill_lama(img, box):
    np = _np()
    cv2 = _cv2()
    gray = img.ndim == 2
    rgb = np.repeat(img[:, :, None], 3, axis=2) if gray else img
    cx0, cy0, cx1, cy1 = _context(rgb, box, 1.0)
    crop = rgb[cy0:cy1, cx0:cx1]
    mask = np.zeros(crop.shape[:2], np.uint8)
    x0, y0, x1, y1 = box
    mask[y0 - cy0:y1 - cy0, x0 - cx0:x1 - cx0] = 255
    small = cv2.resize(crop, (SIDE, SIDE), interpolation=cv2.INTER_AREA)
    msmall = cv2.resize(mask, (SIDE, SIDE), interpolation=cv2.INTER_NEAREST)
    msmall = cv2.dilate(msmall, np.ones((3, 3), np.uint8))            # (the edge pixels of the area too)
    image = small[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None] / 255.0   # BGR, 0–1 (as OpenCV Zoo)
    m = (msmall > 0).astype(np.float32)[None, None]
    sess = _model()
    names = [i.name for i in sess.get_inputs()]
    feed = {names[0]: image, names[1]: m} if names[0] == "image" or "mask" not in names[0] else \
        {names[1]: image, names[0]: m}
    out = sess.run(None, feed)[0][0]                                     # 3 × 512 × 512, BGR, 0–255
    if out.max() <= 1.5:
        out = out * 255.0
    res = np.clip(out.transpose(1, 2, 0), 0, 255).astype(np.uint8)[:, :, ::-1]
    back = cv2.resize(res, (cx1 - cx0, cy1 - cy0), interpolation=cv2.INTER_CUBIC)
    out_img = rgb.copy()
    region = out_img[cy0:cy1, cx0:cx1]
    a = (cv2.GaussianBlur(mask.astype(np.float32) / 255.0, (0, 0), 1.2))[:, :, None]   # (a soft 1-px edge)
    a = np.maximum(a, (mask > 0)[:, :, None].astype(np.float32))
    region[:] = (back * a + region * (1 - a)).astype(np.uint8)
    return out_img[:, :, 0].copy() if gray else out_img


def _fill_paper(img, box):
    """Without the model: the light of the paper around the area carried across it (shading, yellowing), and the
    paper's grain on top; ink just outside the area is left out of both."""
    np = _np()
    cv2 = _cv2()
    gray = img.ndim == 2
    a = img.astype(np.float32)
    if gray:
        a = a[:, :, None]
    cx0, cy0, cx1, cy1 = _context(img, box, 0.6)
    crop = a[cy0:cy1, cx0:cx1].copy()
    h, w = crop.shape[:2]
    x0, y0, x1, y1 = box[0] - cx0, box[1] - cy0, box[2] - cx0, box[3] - cy0
    hole = np.zeros((h, w), np.uint8)
    hole[y0:y1, x0:x1] = 1
    lum = crop.mean(axis=2)
    ring = hole == 0
    if not ring.any():
        return img.copy()
    cut = np.percentile(lum[ring], 35)
    ink = ring & (lum < cut - 12)                                        # strokes and dark marks around the area
    paper = ring & ~ink
    if paper.sum() < 20:
        paper = ring
    med = np.median(crop[paper], axis=0)
    work = crop.copy()
    work[ink] = med                                                      # (ink never smears into the fill)
    f = max(1, int(max(h, w) / 96))                                      # the light, at a small size: smooth
    sw, sh = max(4, w // f), max(4, h // f)
    small = cv2.resize(work, (sw, sh), interpolation=cv2.INTER_AREA)
    if small.ndim == 2:
        small = small[:, :, None]
    mh = cv2.resize(hole * 255, (sw, sh), interpolation=cv2.INTER_NEAREST)
    mh = cv2.dilate(mh, np.ones((3, 3), np.uint8))
    filled = cv2.inpaint(np.clip(small, 0, 255).astype(np.uint8), mh, 5, cv2.INPAINT_TELEA)
    if filled.ndim == 2:
        filled = filled[:, :, None]
    light = cv2.resize(filled.astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
    if light.ndim == 2:
        light = light[:, :, None]
    # the grain: how the paper pixels differ from their own smooth light, with the same spread
    smooth = cv2.GaussianBlur(work, (0, 0), 3)
    if smooth.ndim == 2:
        smooth = smooth[:, :, None]
    resid = (work - smooth)[paper]
    sd = np.clip(resid.std(axis=0), 0, 12) if len(resid) else np.zeros(crop.shape[2])
    rng = np.random.default_rng(1234)
    grain = rng.normal(0, 1, (y1 - y0, x1 - x0, 1)) * sd[None, None, :]
    grain = cv2.GaussianBlur(grain.astype(np.float32), (0, 0), 0.6)
    if grain.ndim == 2:
        grain = grain[:, :, None]
    crop[y0:y1, x0:x1] = light[y0:y1, x0:x1] + grain
    out = a.copy()
    out[cy0:cy1, cx0:cx1] = crop
    out = np.clip(out, 0, 255).astype(np.uint8)
    return out[:, :, 0] if gray else out


# ------------------------------------------------------------------ erasing only what is there (Phase 133A)
def _smooth_from(img, known):
    """The picture's smooth colour everywhere, taken from the `known` pixels only (others get what surrounds them): the
    known colours are averaged down a pyramid and brought back up into the gaps ("push – pull")."""
    np, cv2 = _np(), _cv2()
    w = known.astype(np.float32)
    levels = [(img.astype(np.float32) * w[:, :, None], w)]
    while min(levels[-1][1].shape) > 3:
        c, k = levels[-1]
        levels.append((cv2.pyrDown(c).reshape((k.shape[0] + 1) // 2, (k.shape[1] + 1) // 2, -1), cv2.pyrDown(k)))
    c, k = levels[-1]
    whole = c.sum(axis=(0, 1)) / max(1e-6, float(k.sum()))
    up = np.where(k[:, :, None] > 1e-4, c / np.maximum(k[:, :, None], 1e-4), whole)
    for c, k in reversed(levels[:-1]):
        h, w_ = k.shape
        coarse = cv2.resize(up, (w_, h), interpolation=cv2.INTER_LINEAR).reshape(h, w_, -1)
        a = np.clip(k[:, :, None], 0, 1)
        up = np.where(a > 1e-4, c / np.maximum(k[:, :, None], 1e-4), 0) * a + coarse * (1 - a)
    return up


def paper_of(rgb, near=None):
    """The paper of a piece of picture (H × W × 3): (its smooth colour at every pixel, how far each pixel is from it, how
    much the bare paper itself varies). The paper is the colour there is most of (`near`: a mask – only counted there) –
    also a dark band with light letters – followed through shading and yellowed edges."""
    np, cv2 = _np(), _cv2()
    H, W = rgb.shape[:2]
    f = max(1, int(round(max(H, W) / 420)))
    small = cv2.resize(rgb, (max(4, W // f), max(4, H // f)), interpolation=cv2.INTER_AREA) if f > 1 else rgb
    q = (cv2.GaussianBlur(small, (3, 3), 0) >> 4).astype(np.int32)
    key = (q[:, :, 0] << 8) | (q[:, :, 1] << 4) | q[:, :, 2]
    pick = key.ravel()
    if near is not None:
        m = cv2.resize(near.astype(np.uint8), (small.shape[1], small.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
        if m.sum() > 40:
            pick = key[m]
    top = int(np.bincount(pick, minlength=4096).argmax())
    c0 = np.median(small[key == top].reshape(-1, 3), axis=0)
    s = small.astype(np.float32)
    known = np.abs(s - c0).max(axis=2) < 34
    smooth = None
    for k in range(4):
        smooth = _smooth_from(cv2.GaussianBlur(small, (0, 0), 1.0), cv2.erode(known.astype(np.uint8), np.ones((3, 3), np.uint8))
                              if k else known)
        smooth = cv2.GaussianBlur(smooth, (0, 0), 4).reshape(s.shape)
        known = np.abs(s - smooth).max(axis=2) < (22 if k < 2 else 16)
        if known.sum() < 12:
            known = np.abs(s - c0).max(axis=2) < 34
    smooth = cv2.resize(smooth, (W, H), interpolation=cv2.INTER_LINEAR) if f > 1 else smooth
    off = np.abs(rgb.astype(np.float32) - smooth).max(axis=2)
    calm = off[off < 16]
    spread = float(np.percentile(calm, 80)) if calm.size > 50 else 3.0
    return smooth, off, max(1.5, spread)


def ink_mask(rgb, near=None, paper=None):
    """Everything that isn't paper in a piece of picture (bool), with the soft edges of the strokes: clear ink first, then
    the fainter pixels joined to it (a scan's blur, a JPEG's ghosts around letters)."""
    np, cv2 = _np(), _cv2()
    smooth, off, spread = paper if paper is not None else paper_of(rgb, near)
    faint = off > max(5.0, 2.2 * spread)
    clear = off > max(16.0, 4.5 * spread)
    n, lab = cv2.connectedComponents(faint.astype(np.uint8), connectivity=8)
    keep = np.zeros(n, bool)
    keep[np.unique(lab[clear])] = True
    keep[0] = False
    return keep[lab]


def _whole_things(ink, area):
    """The ink to take out for an area: what lies in it – and nearly all of a letter in it means all of the letter (no
    speck stays outside the box), while a small thing it only grazes stays whole."""
    np, cv2 = _np(), _cv2()
    n, lab, stats, _c = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    inside = np.bincount(lab[area], minlength=n)
    share = inside / np.maximum(1, stats[:, 4])
    ys, xs = np.nonzero(area)
    big = max(int(xs.max() - xs.min()), int(ys.max() - ys.min()), 1) if len(ys) else 1
    small = np.maximum(stats[:, 2], stats[:, 3]) < 0.6 * big
    all_of, none_of = share >= 0.8, (share <= 0.12) & small
    all_of[0] = none_of[0] = False
    return (ink & area & ~none_of[lab]) | all_of[lab]


def _grain(img, smooth, free, need):
    """The paper's own texture for the pixels in `need`, copied from bare paper close by (`free`)."""
    np = _np()
    H, W = free.shape
    rest = np.clip(img.astype(np.float32) - smooth, -10, 10)
    out = np.zeros_like(rest)
    todo = need.copy()
    ys, xs = np.nonzero(need)
    if not len(ys):
        return out
    span = max(int(xs.max() - xs.min()), int(ys.max() - ys.min()), 8)
    steps = sorted({max(3, int(span * k)) for k in (0.07, 0.13, 0.21, 0.34, 0.55, 0.8, 1.1, 1.5)})
    for d in steps:
        for dy, dx in ((0, d), (0, -d), (d, 0), (-d, 0), (d, d), (-d, -d), (d, -d), (-d, d)):
            y, x = np.nonzero(todo)
            if not len(y):
                return out
            sy, sx = y + dy, x + dx
            ok = (sy >= 0) & (sy < H) & (sx >= 0) & (sx < W)
            y, x, sy, sx = y[ok], x[ok], sy[ok], sx[ok]
            ok = free[sy, sx]
            out[y[ok], x[ok]] = rest[sy[ok], sx[ok]]
            todo[y[ok], x[ok]] = False
    return out


def paint_paper(rgb, mask, paper=None):
    """The masked pixels as bare paper – its light at that spot and its own texture – melting into the paper around it. A
    printed or scanned stroke has a faint halo; it goes with its stroke and is never taken for paper."""
    np, cv2 = _np(), _cv2()
    smooth, off, spread = paper if paper is not None else paper_of(rgb)
    ink = ink_mask(rgb, paper=(smooth, off, spread)) | mask
    one = np.ones((3, 3), np.uint8)
    far = int(np.clip(round(max(mask.shape) / 110), 3, 9))
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * far + 1, 2 * far + 1))
    bare = cv2.dilate(ink.astype(np.uint8), disc) == 0
    if bare.sum() < 0.02 * bare.size:
        bare = cv2.dilate(ink.astype(np.uint8), one) == 0
    # the light, measured on bare paper only (a small copy is enough: it is smooth)
    k = max(1, int(max(mask.shape) / 700))
    light = _smooth_from(cv2.GaussianBlur(rgb, (0, 0), 1.0)[::k, ::k], bare[::k, ::k])
    light = cv2.GaussianBlur(light, (0, 0), max(2.0, 0.8 * far / k))
    if k > 1:
        light = cv2.resize(light, (mask.shape[1], mask.shape[0]), interpolation=cv2.INTER_LINEAR)
    light = light.reshape(rgb.shape).astype(np.float32)
    stays = cv2.dilate((ink & ~mask).astype(np.uint8), one).astype(bool) & ~mask
    wide = (cv2.dilate(mask.astype(np.uint8), disc) > 0) & ~stays        # with its halo
    b = bare.astype(np.float32)
    calm = cv2.GaussianBlur(rgb * b[:, :, None], (0, 0), 3).reshape(rgb.shape) / \
        np.maximum(cv2.GaussianBlur(b, (0, 0), 3), 1e-3)[:, :, None]       # (no stroke's blur in the paper's grain)
    new = light + _grain(rgb, calm, bare, cv2.dilate(wide.astype(np.uint8), disc) > 0)
    soft = np.maximum(cv2.GaussianBlur(wide.astype(np.float32), (0, 0), 0.5 * far), mask.astype(np.float32))
    soft[stays] = 0                                        # (what stays keeps its own pixels right to the cut)
    a = soft[:, :, None]
    return np.clip(rgb * (1 - a) + new * a + 0.5, 0, 255).astype(np.uint8)


HARD = 0.45              # under this share of bare paper around what goes, the paper alone can't fill it
last_kind = ""           # how the last erase() was filled: "paper" | "model" | "simple" (the model would do it better)


def _measure(img, area):
    """What erase() needs to know: the piece of picture, the area in it, what goes, what is painted, how much bare paper
    lies around it, the paper, and where the piece lies. None: only paper there."""
    np, cv2 = _np(), _cv2()
    H, W = img.shape[:2]
    gray = img.ndim == 2
    if isinstance(area, tuple):
        x0, y0, x1, y1 = (int(v) for v in area)
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
    else:
        ys, xs = np.nonzero(area)
        x0, y0, x1, y1 = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1) if len(ys) else (0,) * 4
    if x1 <= x0 or y1 <= y0:
        return None
    cx0, cy0, cx1, cy1 = _context(img, (x0, y0, x1, y1), 0.6)
    crop = img[cy0:cy1, cx0:cx1]
    crop = np.repeat(crop[:, :, None], 3, axis=2) if gray else np.ascontiguousarray(crop[:, :, :3])
    here = np.zeros(crop.shape[:2], bool)
    if isinstance(area, tuple):
        here[y0 - cy0:y1 - cy0, x0 - cx0:x1 - cx0] = True
    else:
        here[:] = area[cy0:cy1, cx0:cx1] > 0
    k = max(3, int(0.12 * max(x1 - x0, y1 - y0)))
    near = cv2.dilate(here.astype(np.uint8), np.ones((2 * k + 1, 2 * k + 1), np.uint8)) > 0
    paper = paper_of(crop, near)
    ink = ink_mask(crop, paper=paper)
    grow = max(1, int(round(max(H, W) / 1600)))
    kern = np.ones((2 * grow + 1, 2 * grow + 1), np.uint8)
    goes = _whole_things(ink, here)
    if not goes.any():
        return None
    mask = cv2.dilate(goes.astype(np.uint8), kern) > 0
    mask &= cv2.dilate(here.astype(np.uint8), kern).astype(bool) | goes | ~ink
    mask &= ~(ink & ~goes)                                 # (never into something that stays)
    ring = (cv2.dilate(mask.astype(np.uint8), np.ones((2 * grow + 5, 2 * grow + 5), np.uint8)) > 0) & ~mask
    share = float((~ink)[ring].mean()) if ring.any() else 1.0
    return crop, here, goes, mask, share, paper, (cx0, cy0, cx1, cy1)


def wants_model(img, area) -> bool:
    """Whether an area lies in a picture – there the paper can't fill the hole, the model does (a few seconds)."""
    got = _measure(img, area)
    return got is not None and got[4] < HARD


def erase(img, area, use_model: bool | None = None):
    """Phase 133A (the owner: "Erase area truly erases rather than leaving a hard-edged box"): a copy of `img` without the
    ink / objects inside `area` (a box x0, y0, x1, y1 or a mask of the picture's size).

    Until now the whole rectangle was painted anew – with a slightly different tint and grain it showed as a box. Now
    the paper is measured, only what isn't paper goes, and those pixels get the paper's light at that very spot and
    its own texture. Where there is no paper to go by (a part of a photo or a drawing) the whole area is filled in: by the
    model when it is installed, else simply from its edges – `last_kind` "simple" tells the window to offer the model."""
    global last_kind
    cv2 = _cv2()
    last_kind = "paper"
    got = _measure(img, area)
    if got is None:
        return img.copy()                                  # only paper there: nothing to erase, nothing changes
    crop, here, goes, mask, share, paper, (cx0, cy0, cx1, cy1) = got
    gray = img.ndim == 2
    if share >= HARD:
        done = paint_paper(crop, mask, paper)
    else:
        whole = here | goes
        if use_model is None:
            use_model = ready()
        done = None
        if use_model:
            try:
                done = _model_fill(crop, whole)
                last_kind = "model"
            except Exception:  # noqa: BLE001 – (never worse than without it)
                done = None
        if done is None:
            last_kind = "simple"
            done = _edge_fill(crop, whole)
    out = img.copy()
    if gray:
        out[cy0:cy1, cx0:cx1] = cv2.cvtColor(done, cv2.COLOR_RGB2GRAY)
    else:
        out[cy0:cy1, cx0:cx1, :3] = done
    return out


def _nearest(px, colours):
    """How far each pixel's colour is from the nearest of some colours."""
    np = _np()
    out = np.empty(len(px), np.float32)
    for i in range(0, len(px), 4000):
        out[i:i + 4000] = np.sqrt(((px[i:i + 4000, None] - colours[None]) ** 2).sum(2).min(1))
    return out


def find_mark(rgb, area):
    """Phase 133A (the owner painted generously over a pale star, and the good border under the paint went too): the mark
    itself inside a roughly painted `area` – a mask as large as the picture, or None when nothing stands out (then all that was
    painted is meant). It is sought a little beyond the paint too.

    What has colours that occur nowhere around is the clear part of it. Most marks over a picture are see-through: from that
    part the veil is measured (its colour and strength), then every pixel is asked whether it is a colour of the page, or
    a colour of the page seen through the veil. That finds the faint parts on paper and the thin ends as well."""
    np, cv2 = _np(), _cv2()
    H, W = area.shape
    ys, xs = np.nonzero(area)
    if len(ys) < 60:
        return None
    size = max(int(np.ptp(xs)), int(np.ptp(ys)))
    r = int(max(60, 0.7 * size))
    x0, x1, y0, y1 = max(0, xs.min() - r), min(W, xs.max() + r), max(0, ys.min() - r), min(H, ys.max() + r)
    f = min(1.0, 460 / max(x1 - x0, y1 - y0))              # (found on a small copy: about half a second)
    c = np.ascontiguousarray(rgb[y0:y1, x0:x1, :3])
    a = (area[y0:y1, x0:x1] > 0).astype(np.uint8)
    if f < 1:
        dim = (max(8, round(c.shape[1] * f)), max(8, round(c.shape[0] * f)))
        c, a = cv2.resize(c, dim, interpolation=cv2.INTER_AREA), cv2.resize(a, dim, interpolation=cv2.INTER_NEAREST)
    disk = lambda n: cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (n, n))  # noqa: E731
    wide = cv2.dilate(a, disk(2 * int(max(6, 0.12 * size * f)) + 1)) > 0
    ring = ~wide
    if ring.sum() < 200:
        return None
    calm = cv2.medianBlur(cv2.bilateralFilter(c, 7, 18, 5), 3).astype(np.float32)          # (without JPEG's grain)
    q, n = np.unique((calm[ring] / 4).round().astype(np.int32), axis=0, return_counts=True)
    page = q[n >= max(3, 3e-4 * ring.sum())].astype(np.float32) * 4
    if not len(page):
        return None
    px = calm[wide]
    far = np.zeros(a.shape, np.float32)
    far[wide] = _nearest(px, page)
    core = cv2.morphologyEx(((cv2.medianBlur(far, 5) > 14) & (a > 0)).astype(np.uint8), cv2.MORPH_OPEN, disk(9))
    k, lb, st, _c = cv2.connectedComponentsWithStats(core)
    if k < 2 or st[1:, 4].max() < 0.01 * a.sum():
        return None
    top = st[1:, 4].max()
    core = np.isin(lb, [i for i in range(1, k) if st[i, 4] >= 0.15 * top]).astype(np.uint8)
    some = calm[core > 0]
    some = some[::max(1, len(some) // 600)]
    err, ink, much = min((float(np.median(_nearest(some, (1 - s) * page + s * v))) + (1 if v == 128 else 0), v, s)
                         for v in (255, 0, 128) for s in np.arange(0.15, 0.86, 0.05))
    if err < 5:                                            # a veil
        seen = np.full(a.shape, 99, np.float32)
        seen[wide] = _nearest(px, (1 - much) * page + much * ink)
        better = cv2.blur(np.clip(far, 0, 30) - np.clip(seen, 0, 30), (3, 3))
        m = ((better > 0) & (cv2.medianBlur(seen, 3) < 9) & wide).astype(np.uint8)
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, disk(3)) | core
        joined = cv2.dilate(m, disk(9))                    # (parts of one mark, cut up by thin lines of the page)
        _k, lb = cv2.connectedComponents(joined)
        m &= np.isin(lb, np.unique(lb[core > 0])).astype(np.uint8)
    else:                                                  # something solid: what is strange, and what hangs on to it
        strange = cv2.morphologyEx((far > 9).astype(np.uint8), cv2.MORPH_OPEN, disk(3))
        _k, lb = cv2.connectedComponents(cv2.dilate(strange, disk(3)))
        m = strange & np.isin(lb, np.unique(lb[core > 0])).astype(np.uint8) | core
    m = cv2.morphologyEx(cv2.copyMakeBorder(m, 30, 30, 30, 30, cv2.BORDER_CONSTANT), cv2.MORPH_CLOSE, disk(7))[30:-30, 30:-30]
    lines, _h = cv2.findContours(m.copy(), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    m = np.zeros_like(a)
    most = max((cv2.contourArea(k_) for k_ in lines), default=0)
    cv2.drawContours(m, [k_ for k_ in lines if cv2.contourArea(k_) >= 0.03 * most], -1, 1, -1)      # (no specks)
    m = cv2.dilate(m, disk(5))
    if m.sum() > 0.9 * a.sum():
        return None
    out = np.zeros((H, W), np.uint8)
    out[y0:y1, x0:x1] = cv2.resize(m, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST)
    return out


def rebuild(img, area, find: bool = True):
    """Phase 133A (the owner: a mark over a woven border – "small ai generative idea will be best"): a copy of `img` with
    everything inside `area` (a mask of the picture's size) drawn anew by the model from what is around it: paper, lines,
    patterns. `find`: only the mark itself inside what was painted (find_mark). Measured on his letter: looking only at the close surroundings (1.2 times the mark on each side) it goes on
    with the pattern; with twice as much it smears it."""
    np, cv2 = _np(), _cv2()
    if find:
        mark = find_mark(np.repeat(img[:, :, None], 3, axis=2) if img.ndim == 2 else img, area)
        area = area if mark is None else mark
    ys, xs = np.nonzero(area)
    if not len(ys):
        return img.copy()
    H, W = img.shape[:2]
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    half = int(max(110, 1.2 * max(x1 - x0, y1 - y0)))
    w, h = min(W, 2 * half), min(H, 2 * half)
    cx0 = min(max(0, (x0 + x1) // 2 - half), W - w)
    cy0 = min(max(0, (y0 + y1) // 2 - half), H - h)
    piece = img[cy0:cy0 + h, cx0:cx0 + w]
    gray = img.ndim == 2
    rgb = np.repeat(piece[:, :, None], 3, axis=2) if gray else np.ascontiguousarray(piece[:, :, :3])
    # (a little more than was painted: a mark's faint edge is easily missed by hand)
    here = cv2.dilate((area[cy0:cy0 + h, cx0:cx0 + w] > 0).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    done = _model_fill(rgb, here)
    out = img.copy()
    if gray:
        out[cy0:cy0 + h, cx0:cx0 + w] = cv2.cvtColor(done, cv2.COLOR_RGB2GRAY)
    else:
        out[cy0:cy0 + h, cx0:cx0 + w, :3] = done
    return out


def _blend(rgb, new, mask, sigma: float):
    np, cv2 = _np(), _cv2()
    a = np.maximum(cv2.GaussianBlur(mask.astype(np.float32), (0, 0), sigma), mask.astype(np.float32))[:, :, None]
    return np.clip(rgb * (1 - a) + new * a + 0.5, 0, 255).astype(np.uint8)


def _edge_fill(rgb, mask):
    """Without the model, inside a picture: carried in from the edges of the hole."""
    np, cv2 = _np(), _cv2()
    h, w = mask.shape
    f = max(1.0, max(h, w) / 420)
    small = cv2.resize(rgb, (max(4, int(w / f)), max(4, int(h / f))), interpolation=cv2.INTER_AREA)
    m = cv2.resize(mask.astype(np.uint8) * 255, (small.shape[1], small.shape[0]), interpolation=cv2.INTER_AREA)
    m = cv2.dilate((m > 0).astype(np.uint8) * 255, np.ones((3, 3), np.uint8))
    done = cv2.resize(cv2.inpaint(np.ascontiguousarray(small), m, 4, cv2.INPAINT_TELEA), (w, h),
                      interpolation=cv2.INTER_CUBIC)
    return _blend(rgb, done.astype(np.float32), mask, 1.6)


def _model_fill(rgb, mask):
    """LaMa on the piece of picture, only the mask taken back (its edge soft)."""
    np, cv2 = _np(), _cv2()
    h, w = mask.shape
    small = cv2.resize(rgb, (SIDE, SIDE), interpolation=cv2.INTER_AREA)
    m = cv2.dilate((cv2.resize(mask.astype(np.uint8) * 255, (SIDE, SIDE), interpolation=cv2.INTER_AREA) > 0)
                   .astype(np.uint8), np.ones((3, 3), np.uint8))
    res = _run_model(small, m)
    return _blend(rgb, cv2.resize(res, (w, h), interpolation=cv2.INTER_CUBIC).astype(np.float32), mask, 1.6)


def _run_model(small, m):
    """512 × 512 RGB and mask (1 = fill) → 512 × 512 RGB."""
    np = _np()
    image = small[:, :, ::-1].astype(np.float32).transpose(2, 0, 1)[None] / 255.0        # BGR, 0–1 (as OpenCV Zoo)
    m = (m > 0).astype(np.float32)[None, None]
    sess = _model()
    names = [i.name for i in sess.get_inputs()]
    feed = {names[0]: image, names[1]: m} if names[0] == "image" or "mask" not in names[0] else \
        {names[1]: image, names[0]: m}
    out = sess.run(None, feed)[0][0]
    if out.max() <= 1.5:
        out = out * 255.0
    return np.ascontiguousarray(np.clip(out.transpose(1, 2, 0), 0, 255).astype(np.uint8)[:, :, ::-1])


# ------------------------------------------------------------------ stains
def _max_near(a, k: int):
    """The lightest value within k × k around each pixel, smoothed (per channel)."""
    cv2 = _cv2()
    np = _np()
    near = cv2.dilate(a, np.ones((k, k), np.uint8))
    return cv2.GaussianBlur(near.astype(np.float32), (0, 0), max(1.0, k / 3))


def clean_stains(img, box=None):
    """A copy of `img` with stains, spills and shadows taken out of the paper (only inside `box` when given – its
    edge blended in), the writing kept.

    Two sizes tell them apart: every channel is divided by the paper's light over a large neighbourhood (shading,
    big stains and their tint go, the ink keeps its darkness relative to the paper); ink is what is clearly darker
    than its *small* neighbourhood (a letter's size) – what isn't (the inside and the rim of a stain, damp marks)
    becomes the clean paper colour."""
    np = _np()
    cv2 = _cv2()
    gray = img.ndim == 2
    a = img if not gray else img[:, :, None]
    H, W = a.shape[:2]
    if box is None:
        x0, y0, x1, y1 = 0, 0, W, H
    else:
        x0, y0, x1, y1 = (int(v) for v in box)
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return img.copy()
    cx0, cy0, cx1, cy1 = _context(a, (x0, y0, x1, y1), 0.5) if box is not None else (0, 0, W, H)
    crop = np.ascontiguousarray(a[cy0:cy1, cx0:cx1])
    h, w = crop.shape[:2]
    f = crop.astype(np.float32)
    lum = f.mean(axis=2)
    paper_rgb = np.median(f[lum >= np.percentile(lum, 80)], axis=0)
    big = int(min(151, max(31, min(H, W) / 12))) | 1
    light = np.stack([_max_near(crop[:, :, c], big) for c in range(crop.shape[2])], axis=2)
    flat = np.clip(f / np.maximum(light, 1.0) * paper_rgb[None, None, :], 0, 255)
    small = int(max(7, min(31, min(H, W) / 60))) | 1
    lflat = flat.mean(axis=2)
    near = _max_near(np.clip(lflat, 0, 255).astype(np.uint8), small)
    ratio = lflat / np.maximum(near, 1.0)
    ink = np.clip((0.93 - ratio) / 0.25, 0, 1)                          # 0 above 93 % of the light nearby
    lp = float(paper_rgb.mean())                                         # … and clearly dark in itself (a stain's
    ink = ink * np.clip((0.86 * lp - lflat) / (0.22 * lp), 0, 1)         #  rim is darker than around it, not dark)
    ink = cv2.GaussianBlur(ink.astype(np.float32), (0, 0), 0.6)[:, :, None]
    out = paper_rgb[None, None, :] * (1 - ink) + np.minimum(flat, f) * ink     # (ink never lighter than it was)
    res = a.astype(np.float32).copy()
    if box is None:
        res[:] = out
    else:
        m = np.zeros((h, w), np.float32)
        m[y0 - cy0:y1 - cy0, x0 - cx0:x1 - cx0] = 1
        m = cv2.GaussianBlur(m, (0, 0), 2.0)[:, :, None]
        res[cy0:cy1, cx0:cx1] = out * m + f * (1 - m)
    res = np.clip(res, 0, 255).astype(np.uint8)
    return res[:, :, 0] if gray else res
