"""Phase 104 – filling an area of a scan, and taking stains out (the owner: "better Drag-a-box fill (LaMa) +
spill / stain restoration").

* `fill(img, box)` – the pixels of `box` (x0, y0, x1, y1) of a picture made to look like what is around them:
  - with **LaMa** (big-lama, Apache-2.0, through OpenCV Zoo's ONNX file – 93 MB, downloaded once from the OpenCV
    Zoo, checked against its SHA-256, run on the CPU by the ONNX runtime): the area and its surroundings (as much
    again on each side) at 512 × 512, only the area taken back – paper, lines, shading and photos continue through it;
  - without it: **paper fill** – the smooth light around the area (shading, yellowed edges, a scanner's shadow)
    carried across it, with the paper's own grain on top, ink around it left out. Before Phase 104 the area got
    one flat colour, which showed as a patch on shaded or textured paper.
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


def ready() -> bool:
    return have_runtime() and have_model()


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
            _session = ort.InferenceSession(model_path(), sess_options=opts, providers=["CPUExecutionProvider"])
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
