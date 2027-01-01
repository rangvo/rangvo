"""Phase 113 – the photo enhancer's engine (no widgets). One click, Remini-like, CPU first.
Phase 114 (Restore v2, old prints done right – `photo_print`): print crop, the print decision, dust & flakes,
one-tone stains, a damaged eye rebuilt from the other eye, grain-aware faces, faded colours balanced from the faces.

`job()` runs in the helper process (`pdf_jobs`, job "photo_enhance") and does the slow part once:

1. **Load upright** (EXIF turn applied); a print photographed on a table / in a sleeve is cropped and straightened
   (the finder's corners, or the corners the user set with the crop tool; `crop=False` = the whole photo).
2. **Analyse** (a few seconds): sharpness, size, faces (RetinaFace – size, how frontal), specks, Microsoft's scratch
   finder (at 768 px on a likely print) → *is this an old print?* (`photo_print.print_signs`: framed, ≥ 2 % scratches
   or dusty). It decides what runs.
3. **Repair damage** (old prints, or areas the user brushed): a one-tone print's stains evened (`mono_tone`), tiny
   specks filled by OpenCV, bigger flakes and scratches by LaMa; one clearly damaged eye of a frontal face rebuilt
   from the other eye, the gaze kept.
4. **Noise + detail**: Real-ESRGAN general-x4v3 (its weak-denoise twin blended in) on tiles, or x4plus for photos of
   about 0.6 MP or less; big photos are worked at half size. Sharp photos skip it.
5. **Faces**: only soft, frontal-enough faces of a useful size go through GFPGAN 1.4 (aligned to 512 px); GFPGAN's own
   result decides – a face it adds nothing to is left alone, a tiny badly blurred one is skipped (it came out wrong),
   one that drifts from the original's shapes is pasted back weaker (self-check). The original skin tone is kept.
6. **Colour & light**: on a faded colour print the faces set the white balance first (`photo_print.skin_balance`);
   then Rangvo's `vnatural` (Phase 108) measured on the photo, 40 % of the video correction (old prints 60 %), capped
   – as a 33³ table (spread to every 8-bit colour, one look-up per pixel) applied after the AI, so the Colour switch
   never needs the AI again.

Everything it makes is kept as *stages* in a cache folder (`meta.json` + `.npy` pictures). `Stages.render()` then mixes
them for any Strength, any switch and 1× / 2× / 4× – the AI never runs again for that. The screen asks only for the
part it shows, at screen size (fast); Save asks for the whole picture.

Works on every PC: threads = the PC's physical cores, the same tiles everywhere (the same picture with 1 or 16
threads); a memory error retries with smaller tiles (`enhance` – also when the helper process itself died).
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path

import numpy as np

from . import photo_models, photo_print

INPUT_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif")
MAX_OUT_MP = 24.0                  # the largest result offered (memory while saving stays well under 2 GB)
SCALES = (1, 2, 4)
DEFAULTS = {"strength": 0.8, "colour": True, "repair": True, "detail": True, "faces": True, "private": True}
FFHQ_5 = np.array([[192.98138, 239.94708], [318.90277, 240.1936], [256.63416, 314.01935],
                   [201.26117, 371.41043], [313.08905, 371.15118]], np.float32)
STAGE_VERSION = 2                  # Phase 114: print crop, specks, 768-px scratch finder, eye repair


def _cv2():
    import cv2
    return cv2


class EnhanceError(Exception):
    pass


# ============================================================================ loading and saving
def load_upright(path: str):
    """(RGB uint8 picture with the EXIF turn applied, the PIL image as opened – for its EXIF / ICC)."""
    from PIL import Image, ImageOps
    if os.path.splitext(path)[1].lower() in (".heic", ".heif"):
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError as e:
            raise EnhanceError("HEIC photos need the pillow-heif package") from e
    src = Image.open(path)
    src.load()
    up = ImageOps.exif_transpose(src)
    img = np.asarray(up.convert("RGB")).copy()
    return img, src


def output_path(src: str) -> str:
    """`<name> enhanced.<ext>` beside the original – never the original, never an existing file."""
    folder, name = os.path.split(src)
    stem, ext = os.path.splitext(name)
    ext = ext.lower()
    ext = {".jpeg": ".jpg", ".heic": ".jpg", ".heif": ".jpg", ".bmp": ".png", ".tiff": ".tif"}.get(ext, ext)
    if ext not in (".jpg", ".png", ".webp", ".tif"):
        ext = ".jpg"
    p = os.path.join(folder, f"{stem} enhanced{ext}")
    n = 2
    while os.path.exists(p):
        p = os.path.join(folder, f"{stem} enhanced ({n}){ext}")
        n += 1
    return p


def save(img: np.ndarray, src_path: str, out_path: str) -> str:
    """Saves the result with the original's date / camera EXIF (turn reset to upright) and colour profile."""
    from PIL import Image
    if os.path.abspath(out_path) == os.path.abspath(src_path):
        raise EnhanceError("The original is never overwritten")
    pil = Image.fromarray(img)
    kw = {}
    try:
        _img, src = load_upright(src_path)
        exif = src.getexif()
        if exif:
            exif[0x0112] = 1                                       # upright now
            kw["exif"] = exif.tobytes()
        icc = src.info.get("icc_profile")
        if icc:
            kw["icc_profile"] = icc
    except Exception:  # noqa: BLE001, S110  (a photo without readable EXIF still saves)
        pass
    ext = os.path.splitext(out_path)[1].lower()
    tmp = out_path + ".saving"
    if ext in (".jpg", ".jpeg"):
        pil.save(tmp, "JPEG", quality=95, subsampling=0, **kw)
    elif ext == ".png":
        pil.save(tmp, "PNG", **kw)
    elif ext == ".webp":
        pil.save(tmp, "WEBP", quality=95, **kw)
    elif ext in (".tif", ".tiff"):
        pil.save(tmp, "TIFF", compression="tiff_lzw", **kw)
    else:
        pil.save(tmp, "JPEG", quality=95, subsampling=0, **kw)
    os.replace(tmp, out_path)
    return out_path


# ============================================================================ the models (one at a time, released)
def physical_cores() -> int:
    try:
        import psutil
        n = psutil.cpu_count(logical=False)
        if n:
            return int(n)
    except Exception:  # noqa: BLE001, S110  (psutil missing: the logical count below)
        pass
    return max(1, os.cpu_count() or 2)


class Models:
    def __init__(self, threads: int = 0, stop: threading.Event | None = None):
        self.threads = threads or physical_cores()
        self.stop = stop
        self.cache = {}

    def opts(self):
        import onnxruntime as ort
        ort.set_default_logger_severity(3)
        o = ort.SessionOptions()
        o.intra_op_num_threads = self.threads
        o.inter_op_num_threads = 1
        o.enable_cpu_mem_arena = False          # memory goes back as soon as a run ends
        o.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        return o

    def path(self, name: str) -> str:
        if name == photo_models.LAMA:
            p = photo_models.lama_path()
            if p is None:
                raise EnhanceError("Repairing damage needs the Better fill engine (Features & engines)")
            return str(p)
        return str(photo_models.checked(name, self.stop))

    def get(self, name: str, keep: bool = False):
        import onnxruntime as ort
        if name in self.cache:
            return self.cache[name]
        s = ort.InferenceSession(self.path(name), sess_options=self.opts(), providers=["CPUExecutionProvider"])
        if keep:
            self.cache[name] = s
        return s

    def realesr_general(self, denoise: float):
        """general-x4v3 with its weak-denoise twin blended by weight (Real-ESRGAN's own --denoise_strength):
        1 = full x4v3 (strong noise removal), 0 = the wdn model (keeps more texture)."""
        import onnxruntime as ort
        twin = np.load(self.path("realesr-general-blend.npz"))
        o = self.opts()
        keep = []
        for key in twin.files:
            if not key.startswith("x4v3|"):
                continue
            name = key.split("|", 1)[1]
            v = ort.OrtValue.ortvalue_from_numpy(
                np.ascontiguousarray(denoise * twin[key] + (1 - denoise) * twin["wdn|" + name]))
            keep.append(v)
            o.add_initializer(name, v)
        s = ort.InferenceSession(self.path("realesr-general-x4v3.onnx"), sess_options=o,
                                 providers=["CPUExecutionProvider"])
        s._keep = keep
        return s


# ============================================================================ measuring
def hf_ratio(gray, f: int = 2) -> float:
    """Effective sharpness: the share of the fine detail that a 2× smaller copy can't hold (sharp ≈ 0.38+, soft ≤ 0.32)."""
    cv2 = _cv2()
    y = gray.astype(np.float32)
    h, w = y.shape
    u = cv2.resize(cv2.resize(y, (w // f, h // f), interpolation=cv2.INTER_AREA), (w, h), interpolation=cv2.INTER_CUBIC)
    lo = cv2.GaussianBlur(y, (0, 0), 4)
    return float(np.mean(np.abs(y - u)) / max(np.mean(np.abs(y - lo)), 1e-6))


def noise_sigma(gray) -> float:
    """Immerkaer's estimate on the flattest 40 % (grey levels 0–255)."""
    y = gray.astype(np.float32)
    k = (y[:-2, :-2] - 2 * y[:-2, 1:-1] + y[:-2, 2:] - 2 * y[1:-1, :-2] + 4 * y[1:-1, 1:-1] - 2 * y[1:-1, 2:]
         + y[2:, :-2] - 2 * y[2:, 1:-1] + y[2:, 2:])
    g = np.abs(y[1:-1, 2:] - y[1:-1, :-2]) + np.abs(y[2:, 1:-1] - y[:-2, 1:-1])
    flat = g <= np.percentile(g, 40)
    if not flat.any():
        return 0.0
    return float(math.sqrt(math.pi / 2) / 6 * np.abs(k[flat]).mean())


# ============================================================================ faces (RetinaFace MobileNetV2, MIT)
def _priors(h, w):
    out = []
    for step, sizes in ((8, (16, 32)), (16, (64, 128)), (32, (256, 512))):
        fh, fw = math.ceil(h / step), math.ceil(w / step)
        ys, xs = np.meshgrid(np.arange(fh), np.arange(fw), indexing="ij")
        cx = (xs + 0.5) * step / w
        cy = (ys + 0.5) * step / h
        per = np.stack([np.stack([cx, cy, np.full_like(cx, s / w, dtype=np.float64),
                                  np.full_like(cx, s / h, dtype=np.float64)], -1) for s in sizes], 2)
        out.append(per.reshape(-1, 4))
    return np.concatenate(out).astype(np.float32)


def find_faces(models, img, max_side: int = 1280, conf: float = 0.6) -> list[dict]:
    cv2 = _cv2()
    H, W = img.shape[:2]
    sc = min(1.0, max_side / max(H, W))
    small = cv2.resize(img, (round(W * sc), round(H * sc)), interpolation=cv2.INTER_AREA) if sc < 1 else img
    h, w = small.shape[:2]
    x = small[:, :, ::-1].astype(np.float32) - np.array([104, 117, 123], np.float32)
    s = models.get("retinaface-mv2.onnx")
    loc, cf, lm = s.run(None, {"input": np.ascontiguousarray(x.transpose(2, 0, 1)[None])})
    if not cf.shape[1] or not (cf[0, :, 1] > conf).any():
        return []
    pri = _priors(h, w)
    v0, v1 = 0.1, 0.2
    boxes = np.concatenate([pri[:, :2] + loc[0, :, :2] * v0 * pri[:, 2:], pri[:, 2:] * np.exp(loc[0, :, 2:] * v1)], 1)
    boxes[:, :2] -= boxes[:, 2:] / 2
    boxes[:, 2:] += boxes[:, :2]
    lms = np.concatenate([pri[:, :2] + lm[0, :, 2 * i:2 * i + 2] * v0 * pri[:, 2:] for i in range(5)], 1)
    score = cf[0, :, 1]
    keep = score > conf
    boxes, lms, score = boxes[keep], lms[keep], score[keep]
    boxes *= np.array([w, h, w, h]) / sc
    lms = lms * np.tile([w, h], 5) / sc
    idx = cv2.dnn.NMSBoxes([[float(b[0]), float(b[1]), float(b[2] - b[0]), float(b[3] - b[1])] for b in boxes],
                           score.tolist(), conf, 0.4)
    idx = np.array(idx).reshape(-1)
    return [{"box": boxes[i].astype(np.float64), "lm": lms[i].reshape(5, 2).astype(np.float64),
             "score": float(score[i])} for i in idx]


def frontal(lm) -> float:
    """0..1: how frontal a face is (nose between the eyes). Profiles score low."""
    le, re, nose = lm[0], lm[1], lm[2]
    eye_d = np.linalg.norm(re - le)
    if eye_d < 1:
        return 0.0
    t = np.dot(nose - le, re - le) / eye_d ** 2           # 0.5 = nose in the middle between the eyes
    return float(np.clip(1 - abs(t - 0.5) / 0.45, 0, 1))


def align(img, lm, size: int = 512):
    cv2 = _cv2()
    M, _ = cv2.estimateAffinePartial2D(np.asarray(lm, np.float32), FFHQ_5 * (size / 512), method=cv2.LMEDS)
    face = cv2.warpAffine(img, M, (size, size), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
    return face, M


def gfpgan(models, face):
    x = (face.astype(np.float32) / 255.0 - 0.5) / 0.5
    out = models.get("gfpgan-v1.4.onnx", keep=True).run(None, {"input": np.ascontiguousarray(x.transpose(2, 0, 1)[None])})[0][0]
    return np.clip((out.transpose(1, 2, 0) * 0.5 + 0.5) * 255, 0, 255).astype(np.uint8)


def keep_skin_tone(restored, original):
    """The rebuilt face keeps the original's colour (skin tone, light) at large scale; only detail comes from the model."""
    cv2 = _cv2()
    r = cv2.cvtColor(restored, cv2.COLOR_RGB2LAB).astype(np.float32)
    o = cv2.cvtColor(original, cv2.COLOR_RGB2LAB).astype(np.float32)
    for c in (1, 2):
        r[:, :, c] = r[:, :, c] - cv2.GaussianBlur(r[:, :, c], (0, 0), 12) + cv2.GaussianBlur(o[:, :, c], (0, 0), 12)
    r[:, :, 0] = r[:, :, 0] - 0.5 * (cv2.GaussianBlur(r[:, :, 0], (0, 0), 20) - cv2.GaussianBlur(o[:, :, 0], (0, 0), 20))
    return cv2.cvtColor(np.clip(r, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB)


def band(g):
    cv2 = _cv2()
    g = g.astype(np.float32)
    return cv2.GaussianBlur(g, (0, 0), 0.5) - cv2.GaussianBlur(g, (0, 0), 3.0)


def face_gain(restored, original) -> float:
    """How much detail the face model added (1 = none: the face was already sharp)."""
    cv2 = _cv2()
    gr = cv2.cvtColor(restored, cv2.COLOR_RGB2GRAY)[96:448, 96:416]
    go = cv2.cvtColor(original, cv2.COLOR_RGB2GRAY)[96:448, 96:416]
    return float(np.abs(band(gr)).mean() / max(np.abs(band(go)).mean(), 1e-3))


def face_drift(restored, original) -> float:
    """How far the rebuilt face's shapes moved from the original's (small grey copies, light evened out)."""
    cv2 = _cv2()

    def small(x):
        g = cv2.resize(cv2.cvtColor(x, cv2.COLOR_RGB2GRAY), (48, 48), interpolation=cv2.INTER_AREA).astype(np.float32)
        g = g[8:44, 8:40]
        return (g - g.mean()) / (g.std() + 1e-6)
    return float(np.abs(small(restored) - small(original)).mean())


_FACE_MASK = None


def face_mask():
    global _FACE_MASK
    if _FACE_MASK is None:
        cv2 = _cv2()
        m = np.zeros((512, 512), np.float32)
        cv2.ellipse(m, (256, 290), (200, 236), 0, 0, 360, 1.0, -1)
        _FACE_MASK = cv2.GaussianBlur(m, (0, 0), 24)
    return _FACE_MASK


def mirror_fill(face, dmask_al):
    """Damage inside a frontal face filled from the other side of the face (an eye from the other eye).
    (Tried 11 Dec: seamless clone, and a wider area – both worse: the arc stayed / the iris came out two-toned.)"""
    cv2 = _cv2()
    mm = dmask_al[:, ::-1]
    zone = np.zeros((512, 512), np.float32)
    cv2.ellipse(zone, (256, 290), (200, 236), 0, 0, 360, 1, -1)
    use = ((dmask_al > 0) & (mm == 0)).astype(np.float32) * zone
    a = np.maximum(cv2.GaussianBlur(use, (0, 0), 4), use)[:, :, None]
    return (face[:, ::-1] * a + face * (1 - a)).astype(np.uint8), int(use.sum())


# ============================================================================ detail & size (tiles)
def run_tiles(sess, img, tile: int, scale: int = 4, progress=None, stop=None):
    """img uint8 RGB → enlarged by the model's `scale`, tile by tile with overlap; feathered joins (no seams)."""
    H, W = img.shape[:2]
    pad = min(32 if tile <= 160 else 16, tile // 4)
    x = img.astype(np.float32) / 255.0
    out = np.zeros((H * scale, W * scale, 3), np.float32)
    wsum = np.zeros((H * scale, W * scale, 1), np.float32)
    ys = list(range(0, max(H - pad * 2, 1), tile - 2 * pad)) or [0]
    xs = list(range(0, max(W - pad * 2, 1), tile - 2 * pad)) or [0]
    n, done = len(ys) * len(xs), 0
    for y0 in ys:
        for x0 in xs:
            if stop is not None and stop.is_set():
                raise InterruptedError("Stopped")
            y1, x1 = min(y0 + tile, H), min(x0 + tile, W)
            y0b, x0b = max(0, y1 - tile), max(0, x1 - tile)
            t = x[y0b:y1, x0b:x1].transpose(2, 0, 1)[None]
            r = sess.run(None, {"input": np.ascontiguousarray(t)})[0][0].transpose(1, 2, 0)
            th, tw = r.shape[:2]
            ramp = float(pad * scale)
            wy = np.ones(th, np.float32)
            wx = np.ones(tw, np.float32)
            if y0b > 0:
                wy = np.minimum(wy, np.clip((np.arange(th) + 1) / ramp, 0, 1))
            if y1 < H:
                wy = np.minimum(wy, np.clip((np.arange(th)[::-1] + 1) / ramp, 0, 1))
            if x0b > 0:
                wx = np.minimum(wx, np.clip((np.arange(tw) + 1) / ramp, 0, 1))
            if x1 < W:
                wx = np.minimum(wx, np.clip((np.arange(tw)[::-1] + 1) / ramp, 0, 1))
            wgt = (wy[:, None] * wx[None, :]).astype(np.float32)
            out[y0b * scale:y1 * scale, x0b * scale:x1 * scale] += r * wgt[:, :, None]
            wsum[y0b * scale:y1 * scale, x0b * scale:x1 * scale] += wgt[:, :, None]
            done += 1
            if progress:
                progress(done / n)
    return np.clip(out / np.maximum(wsum, 1e-6) * 255, 0, 255).astype(np.uint8)


# ============================================================================ damage (scratch finder + LaMa)
def damage_mask(models, img, short: int = 256):
    """The scratch finder's mask. Phase 114: 768 px on a likely print (at 256 px it can't see specks and flakes –
    0 % on his dusty family prints; at 768 it marks the real flakes and scratches, ~5 s on a 4-core i5)."""
    cv2 = _cv2()
    H, W = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    if W < H:
        w, h = short, H / W * short
    else:
        h, w = short, W / H * short
    h, w = int(round(h / 16) * 16), int(round(w / 16) * 16)
    small = cv2.resize(g, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    p = models.get("scratch-detector.onnx").run(None, {"input": small[None, None]})[0][0, 0]
    m = cv2.resize(p, (W, H), interpolation=cv2.INTER_LINEAR)
    mask = (m >= 0.4).astype(np.uint8) * 255
    k = max(3, round(min(H, W) / 300) | 1)
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    return mask, float((mask > 0).mean())


def lama_fill(models, img, mask, work_side: int = 1024, win: int = 512, progress=None, stop=None):
    """Fill the masked pixels: worked at about 1024 px on the long side in 512-px windows with context, then brought to
    full size. Where windows overlap, their fills are blended with a soft ramp (a damage spot across two windows had a
    straight seam when the later window simply overwrote the earlier); only masked pixels are taken back."""
    cv2 = _cv2()
    H, W = img.shape[:2]
    sc = min(1.0, work_side / max(H, W))
    sm = cv2.resize(img, (round(W * sc), round(H * sc)), interpolation=cv2.INTER_AREA) if sc < 1 else img.copy()
    mk = cv2.resize(mask, (sm.shape[1], sm.shape[0]), interpolation=cv2.INTER_NEAREST) if sc < 1 else mask
    sess = models.get(photo_models.LAMA)
    h, w = sm.shape[:2]
    acc = np.zeros((h, w, 3), np.float32)
    wsum = np.zeros((h, w), np.float32)
    step = win - 128
    ramp = 64.0
    spots = [(y0, x0) for y0 in range(0, max(h - 128, 1), step) for x0 in range(0, max(w - 128, 1), step)]
    for i, (y0, x0) in enumerate(spots):
        if stop is not None and stop.is_set():
            raise InterruptedError("Stopped")
        y1, x1 = min(y0 + win, h), min(x0 + win, w)
        y0b, x0b = max(0, y1 - win), max(0, x1 - win)
        mm = mk[y0b:y1, x0b:x1]
        if progress:
            progress((i + 1) / len(spots))
        if not mm.any():
            continue
        crop = sm[y0b:y1, x0b:x1]
        ch, cw = crop.shape[:2]
        im = cv2.resize(crop, (512, 512), interpolation=cv2.INTER_AREA)[:, :, ::-1].astype(np.float32) / 255.0
        m5 = (cv2.resize(mm, (512, 512), interpolation=cv2.INTER_NEAREST) > 0).astype(np.float32)
        out = sess.run(None, {"image": np.ascontiguousarray(im.transpose(2, 0, 1)[None]), "mask": m5[None, None]})[0][0]
        if out.max() <= 1.5:
            out = out * 255
        res = cv2.resize(np.clip(out.transpose(1, 2, 0), 0, 255).astype(np.float32)[:, :, ::-1], (cw, ch),
                         interpolation=cv2.INTER_CUBIC)
        wy = np.ones(ch, np.float32)
        wx = np.ones(cw, np.float32)
        if y0b > 0:
            wy = np.minimum(wy, np.clip((np.arange(ch) + 1) / ramp, 0, 1))
        if y1 < h:
            wy = np.minimum(wy, np.clip((np.arange(ch)[::-1] + 1) / ramp, 0, 1))
        if x0b > 0:
            wx = np.minimum(wx, np.clip((np.arange(cw) + 1) / ramp, 0, 1))
        if x1 < w:
            wx = np.minimum(wx, np.clip((np.arange(cw)[::-1] + 1) / ramp, 0, 1))
        wgt = wy[:, None] * wx[None, :]
        acc[y0b:y1, x0b:x1] += res * wgt[:, :, None]
        wsum[y0b:y1, x0b:x1] += wgt
    got = wsum > 0
    filled = sm.copy()
    filled[got] = np.clip(acc[got] / wsum[got][:, None] + 0.5, 0, 255).astype(np.uint8)
    big = cv2.resize(filled, (W, H), interpolation=cv2.INTER_CUBIC) if sc < 1 else filled
    a = soft_mask(mask)[:, :, None]
    return (big * a + img * (1 - a)).astype(np.uint8)


def soft_mask(mask, sigma: float = 1.5):
    cv2 = _cv2()
    hard = (mask > 0).astype(np.float32)
    return np.maximum(cv2.GaussianBlur(hard, (0, 0), sigma), hard)


# ============================================================================ colour & light (vnatural, Phase 108)
def photo_colour(p: dict, k: float) -> dict:
    """A photo is usually already graded (phone or photographer): take only k of the video correction, capped."""
    from . import vnatural
    n = vnatural.NEUTRAL
    q = {key: (np.asarray(n[key]) + k * (np.asarray(p[key]) - np.asarray(n[key]))).tolist() for key in n}
    q["scale"] = float(min(q["scale"], 1.15))
    q["contrast"] = float(min(q["contrast"], 1.08))
    q["vibrance"] = float(min(q["vibrance"], 0.15))
    q["exposure"] = float(np.clip(q["exposure"], -0.4, 0.4))
    return q


def colour_table(img, old: bool, gains=None):
    """The colour & light table. `gains` (Phase 114, faded colour prints): the white balance from the faces
    (`photo_print.skin_balance`) comes first, then vnatural is measured on the balanced picture."""
    cv2 = _cv2()
    from . import vnatural
    H, W = img.shape[:2]
    sw = min(W, 800)
    small = cv2.resize(img, (sw, max(1, round(H * sw / W))), interpolation=cv2.INTER_AREA).astype(np.float64) / 255
    if gains is not None:
        small = photo_print.apply_gains(small, gains)
    p = photo_colour(vnatural.measure([small]), 0.6 if old else 0.4)
    lut_in = np.linspace(0, 1, 33)
    grid = np.stack(np.meshgrid(lut_in, lut_in, lut_in, indexing="ij"), -1).reshape(-1, 3)
    if gains is not None:
        grid = photo_print.apply_gains(grid, gains)
    lut = (np.clip(vnatural.correct(grid, p), 0, 1).reshape(33, 33, 33, 3) * 255).astype(np.float32)
    return lut, p


def lut_table(lut):
    """The 33³ table spread to every 8-bit colour (256³, packed RGB0 in uint32 – 64 MB) by exact trilinear blending
    (OpenCV's remap rounds its weights to 1/32 – up to 2 levels off on Windows, 11 Dec). Built once per photo (~1 s);
    after it, colouring is one look-up per pixel."""
    pos = np.arange(256, dtype=np.float64) * (32 / 255)
    i0 = np.minimum(pos.astype(np.int64), 31)
    f = (pos - i0).astype(np.float32)
    lut = np.asarray(lut, np.float32)
    # along blue, then green, for all 33 red slices: 33 × 256 × 256 × 3 floats (~26 MB at a time)
    b = lut[:, :, i0] * (1 - f)[None, None, :, None] + lut[:, :, i0 + 1] * f[None, None, :, None]     # 33×33×256×3
    gb = b[:, i0] * (1 - f)[None, :, None, None] + b[:, i0 + 1] * f[None, :, None, None]            # 33×256×256×3
    packed = np.zeros((256, 256, 256, 4), np.uint8)
    for r in range(256):                              # (slice by slice along red: memory stays small)
        fr = float(f[r])
        packed[r, :, :, :3] = np.clip(gb[i0[r]] * (1 - fr) + gb[i0[r] + 1] * fr + 0.5, 0, 255).astype(np.uint8)
    return packed.view(np.uint32).reshape(-1)


def apply_table(img, table):
    """Colour a uint8 RGB picture with `lut_table`'s table (in bands – any size)."""
    out = np.empty(img.shape, np.uint8)
    step = max(1, (4 << 20) // max(1, img.shape[1]))
    for y in range(0, img.shape[0], step):
        a = np.asarray(img[y:y + step])
        idx = (a[..., 0].astype(np.uint32) << 16) | (a[..., 1].astype(np.uint32) << 8) | a[..., 2]
        out[y:y + step] = table[idx].view(np.uint8).reshape(a.shape[0], a.shape[1], 4)[..., :3]
    return out


def apply_lut(img, lut):
    """Trilinear 33³ table on a picture (the same colours as `apply_table`, which is the fast way for many)."""
    return apply_table(img, lut_table(lut))


# ============================================================================ the slow part (helper process)
def plan_scales(W: int, H: int, model_scale: int) -> list[int]:
    """1×, 2×, 4× as far as the detail model really made them and the result stays ≤ MAX_OUT_MP."""
    return [s for s in SCALES if s <= model_scale and W * H * s * s / 1e6 <= MAX_OUT_MP] or [1]


def default_scale(scales: list[int], mp: float, old: bool) -> int:
    """2× by default, 4× for small and old photos (the owner's choice, 9 Dec) – as far as offered."""
    want = 4 if (mp <= 0.6 or old) else 2
    return max([s for s in scales if s <= want] or [1])


def job(path: str, cache: str, threads: int = 0, tile: int = 256, tile_big: int = 192, marks: str = "",
        progress=None, stop: threading.Event | None = None, corners=None, crop: bool = True,
        old_print=None) -> dict:
    """The slow part, once: writes the stages to `cache` and returns the meta (also in cache/meta.json)."""
    cv2 = _cv2()
    t_all = time.perf_counter()
    times = {}
    say = progress or (lambda *_a, **_k: None)
    models = Models(threads, stop)
    cache_p = Path(cache)
    cache_p.mkdir(parents=True, exist_ok=True)
    for old_file in cache_p.glob("*.npy"):
        try:
            old_file.unlink()
        except OSError:                                 # (open elsewhere – Windows: the app uses a new folder anyway)
            raise EnhanceError("The previous result is still in use – try again") from None

    def part(lo, hi, label):
        def f(x, extra=""):
            say(lo + (hi - lo) * max(0.0, min(1.0, x)), label + extra)
        return f

    say(0.01, "Reading the photo")
    img, _src = load_upright(path)
    framed, framed_by = None, ""
    if crop:
        if corners is not None:
            c = np.asarray(corners, np.float32).reshape(4, 2)
            h0, w0 = img.shape[:2]
            area = abs(float(cv2.contourArea(c)))
            if (c[:, 0].min() < -1 or c[:, 1].min() < -1 or c[:, 0].max() > w0 or c[:, 1].max() > h0
                    or area < 0.03 * w0 * h0 or not cv2.isContourConvex(c.round().astype(np.int32))):
                raise EnhanceError("The crop corners don't make a picture – set them again")
            framed_by = "you"
        else:
            c = photo_print.find_print(img)
            framed_by = "auto" if c is not None else ""
        if c is not None:
            framed = c.round(1).tolist()
            img = photo_print.crop_print(img, c)
    H, W = img.shape[:2]
    mp = H * W / 1e6
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)

    # ---- analyse: sharpness, noise, faces, damage
    t = time.perf_counter()
    say(0.03, "Looking at the photo")
    g1 = gray if max(H, W) <= 1600 else cv2.resize(gray, None, fx=1600 / max(H, W), fy=1600 / max(H, W),
                                                    interpolation=cv2.INTER_AREA)
    sharp = hf_ratio(g1)
    noise = noise_sigma(g1)
    say(0.05, "Finding faces")
    faces = find_faces(models, img)
    for f in faces:
        f["eyes"] = float(np.linalg.norm(f["lm"][1] - f["lm"][0]))
        f["frontal"] = frontal(f["lm"])
    user_marks = None
    if marks and os.path.exists(marks):
        mk = cv2.imdecode(np.fromfile(marks, np.uint8), cv2.IMREAD_GRAYSCALE)
        if mk is not None:
            user_marks = (cv2.resize(mk, (W, H), interpolation=cv2.INTER_NEAREST) > 127).astype(np.uint8) * 255
    dmask, dshare, found = None, 0.0, False
    can_find = all(photo_models.find(n) is not None for n in photo_models.OLD)
    say(0.06, "Looking for dust and damage")
    sp_mask, sp_count = photo_print.specks(img, faces)
    scratch, sshare = None, 0.0
    if can_find:
        scratch, sshare = damage_mask(models, img, 256)
        likely = framed is not None or sshare > 0.003 or sp_count / max(mp, 0.1) >= 100
        if likely and min(H, W) > 600:
            say(0.07, "Looking for damage")
            scratch, sshare = damage_mask(models, img, 768)
    signs = photo_print.print_signs(img, sshare, sp_count, framed is not None)
    is_print = signs["is_print"] if old_print is None else bool(old_print)
    if user_marks is not None:
        dmask, dshare = user_marks, float((user_marks > 0).mean())
        found = dshare > 0
    elif is_print:
        parts = [m for m in (scratch, sp_mask) if m is not None]
        if parts:
            dmask = parts[0].copy()
            for m in parts[1:]:
                dmask = cv2.max(dmask, m)
            dshare = float((dmask > 0).mean())
            found = dshare > 0
    elif can_find and sshare > 0.02:
        dmask, dshare, found = scratch, sshare, True
    old = is_print or bool(user_marks is not None and dshare > 0.02)
    face_dmg = dmask if (user_marks is not None or not is_print) else scratch
    mono = old and signs["one_tone"] and photo_print.has_stains(img)
    repair = found and dmask is not None and photo_models.lama_path() is not None
    times["analyse"] = time.perf_counter() - t

    sharp_photo = sharp >= 0.36 and not old
    if sharp_photo:
        detail, model_scale = None, 1
    elif mp <= 0.6:
        detail, model_scale = "x4plus", 4
    else:
        detail = "general"
        model_scale = 2 if mp > 2.0 else 4
    scales = plan_scales(W, H, model_scale)
    smax = max(scales)
    meta = {"version": STAGE_VERSION, "source": os.path.abspath(path), "size": [W, H], "mp": round(mp, 2),
            "sharpness": round(sharp, 3), "noise": round(noise, 2), "old": old, "detail": detail,
            "scales": scales, "max_scale": smax, "default_scale": default_scale(scales, mp, old),
            "damage_share": round(dshare, 4), "repaired": bool(repair or mono), "user_marks": user_marks is not None,
            "print": signs, "specks": int(sp_count), "framed": framed, "framed_by": framed_by, "crop": bool(crop),
            "one_tone": bool(mono),
            "faces": [], "threads": models.threads, "tile": tile}

    # ---- repair (on the original's colours)
    base = img
    np.save(cache_p / "b0.npy", base)
    work = base
    t = time.perf_counter()
    if repair or mono:
        if mono:                                       # B&W / sepia print: stains evened (detail kept)
            say(0.08, "Evening out stains")
            work = photo_print.mono_tone(work)
        if repair:
            # tiny specks: OpenCV's inpaint (exact, fast); bigger flakes and scratches: LaMa
            small_px = max(6, round(0.004 * max(H, W)))
            tiny, big = photo_print.split_by_size(dmask, small_px)
            if tiny.any():
                say(0.09, "Removing dust")
                work = photo_print.fill_small(work, tiny)
            if big.any():
                work = lama_fill(models, work, big, progress=part(0.1, 0.25, "Repairing damage"), stop=stop)
    eyes_fixed = {}
    for i, f in enumerate(faces):                      # one eye clearly damaged (ring, flakes, glare): rebuilt from
        if not old or f["eyes"] < 40 or f["frontal"] < 0.8:   # the other eye, gaze kept – into the picture itself
            continue                                   # (prints only: a modern low-res face fooled it, 12 Dec)
        face, M = align(work, f["lm"])
        em, bad = photo_print.eye_damage(face)
        if em is None:
            continue
        fixed = photo_print.mirror_eye(face, em, bad)
        Mi = cv2.invertAffineTransform(M)
        back = cv2.warpAffine(fixed, Mi, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
        a = cv2.warpAffine(np.maximum(cv2.GaussianBlur(em, (0, 0), 4), em), Mi, (W, H), flags=cv2.INTER_LINEAR)
        work = (back * a[:, :, None] + work * (1 - a[:, :, None])).astype(np.uint8)
        eyes_fixed[i] = ("left" if bad == 0 else "right", em)
        if dmask is not None:
            dmask = cv2.max(dmask, (a > 0.5).astype(np.uint8) * 255)
    if repair or mono or eyes_fixed:
        np.save(cache_p / "r0.npy", work)
        meta["repaired"] = True
        times["repair"] = time.perf_counter() - t
    if dmask is not None:
        cv2.imencode(".png", dmask)[1].tofile(str(cache_p / "mask.png"))
        np.save(cache_p / "m.npy", dmask)

    # ---- noise + detail
    t = time.perf_counter()
    lo, hi = (0.25 if repair else 0.08), 0.8
    det = None
    if detail == "x4plus":
        det = run_tiles(models.get("realesrgan-x4plus.onnx"), work, tile_big,
                        progress=part(lo, hi, "Adding detail"), stop=stop)
    elif detail == "general":
        sess = models.realesr_general(0.7 if old else 0.5)
        half = cv2.resize(work, (W // 2, H // 2), interpolation=cv2.INTER_AREA) if mp > 2.0 else work
        meta["worked_at"] = "half size" if mp > 2.0 else "full size"
        det = run_tiles(sess, half, tile, progress=part(lo, hi, "Adding detail"), stop=stop)
        del sess
    if det is not None:
        if det.shape[:2] != (H * smax, W * smax):
            det = cv2.resize(det, (W * smax, H * smax), interpolation=cv2.INTER_AREA)
        np.save(cache_p / "d0.npy", det)
    times["detail"] = time.perf_counter() - t

    # ---- faces: only soft, frontal enough, big enough; the model's own result decides
    t = time.perf_counter()
    say(0.8, "Rebuilding faces")
    extra = photo_models.private().get("codeformer")       # (the owner's own copy only – never published)
    if extra:
        meta["private_faces"] = {"name": extra["name"], "licence": extra["licence"]}
    for i, f in enumerate(faces):
        info = {"eyes": round(f["eyes"]), "frontal": round(f["frontal"], 2), "box": [round(v) for v in f["box"]]}
        meta["faces"].append(info)
        if f["eyes"] < 14 or f["frontal"] < 0.35:
            info["skip"] = "too small" if f["eyes"] < 14 else "side view"
            continue
        if stop is not None and stop.is_set():
            raise InterruptedError("Stopped")
        face, M = align(work, f["lm"])
        dm_al = None
        if face_dmg is not None and repair:
            dm_al = (cv2.warpAffine(face_dmg, M, (512, 512), flags=cv2.INTER_NEAREST) > 0).astype(np.float32)
            if not dm_al.any():
                dm_al = None
            elif f["frontal"] >= 0.8:
                face, n = mirror_fill(face, dm_al)
                info["mirrored_px"] = n
        if i in eyes_fixed:                                # (repaired in the picture already) the rebuilt face
            info["eye_fixed"] = eyes_fixed[i][0]           # takes over there fully
            em = eyes_fixed[i][1]
            dm_al = em if dm_al is None else np.maximum(dm_al, em)
        rest = keep_skin_tone(gfpgan(models, face), face)
        if old:                                            # grain is not sharpness (Phase 114)
            gain = photo_print.face_detail_gain(rest, face, photo_print.face_noise(face))
        else:
            gain = face_gain(rest, face)
        info["gain"] = round(gain, 2)
        if gain < (0.8 if old else 1.15) and dm_al is None:
            info["skip"] = "already sharp"
            continue
        if f["eyes"] < 55 and gain > 2.6:
            info["skip"] = "too blurred"
            continue
        w = 0.75 if old else 1.0
        drift = face_drift(rest, face)
        info["drift"] = round(drift, 3)
        if drift > 0.45:                           # self-check: it moved too far from the person – weaker
            w *= 0.5
            info["weaker"] = True
        info["weight"] = round(w, 2)
        info["M"] = M.tolist()
        np.save(cache_p / f"f{i}_0.npy", rest)
        if extra:
            rp = keep_skin_tone(extra["restore"](models, face), face)
            wp = 0.75 if old else 1.0
            info["drift_p"] = round(face_drift(rp, face), 3)
            if info["drift_p"] > 0.45:
                wp *= 0.5
            info["weight_p"] = round(wp, 2)
            np.save(cache_p / f"fp{i}_0.npy", rp)
        if dm_al is not None:
            np.save(cache_p / f"f{i}_full.npy", dm_al.astype(np.float16))
        say(0.8 + 0.12 * (i + 1) / max(1, len(faces)), "Rebuilding faces")
    models.cache.clear()                           # (the face models' memory goes back before the colour step)
    times["faces"] = time.perf_counter() - t

    # ---- colour & light: a table, applied to every stage (so the Colour switch is instant)
    t = time.perf_counter()
    say(0.93, "Colour and light")
    gains = photo_print.skin_balance(base, faces) if (old and not signs["one_tone"] and faces) else None
    if gains is not None:
        meta["balanced"] = [round(float(v), 3) for v in gains]
    lut, p = colour_table(base, old, gains)
    np.save(cache_p / "lut.npy", lut)
    table = lut_table(lut)
    meta["colour"] = {k: (round(v, 3) if isinstance(v, float) else [round(x, 3) for x in v]) for k, v in p.items()}
    for name in ("b0", "r0", "d0") + tuple(f"{k}{i}_0" for i in range(len(faces)) for k in ("f", "fp")):
        src = cache_p / f"{name}.npy"
        if src.exists():
            np.save(cache_p / f"{name[:-1]}1.npy", apply_table(np.load(src), table))
    del table
    times["colour"] = time.perf_counter() - t
    # a little of the original's grain goes back over AI detail (so it never looks plastic)
    meta["grain"] = round(float(np.clip(0.35 * noise, 0.6, 1.5)), 2) if det is not None else 0.0
    times["total"] = time.perf_counter() - t_all
    meta["times_s"] = {k: round(v, 1) for k, v in times.items()}
    (cache_p / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    say(1.0, "Done")
    return meta


# ============================================================================ the app side
def is_memory_error(msg: str) -> bool:
    m = (msg or "").lower()
    return any(k in m for k in ("memory", "bad_alloc", "bad allocation", "stopped unexpectedly", "allocate"))


def enhance(path: str, cache: str, progress=None, stop: threading.Event | None = None, marks: str = "",
            threads: int = 0, tiles=(256, 128, 64), corners=None, crop: bool = True) -> dict:
    """Runs `job` in the helper process (a crash or memory shortage there can't take Rangvo down). A memory error –
    or the helper dying – is retried with smaller tiles: the same picture, only slower.
    `corners` (Phase 114): the print's corners set with the crop tool (upright original's pixels, TL TR BR BL);
    `crop=False`: the whole photo, no print crop."""
    from . import pdf_jobs
    from .pdf_tools import PdfError
    last = ""
    extra = {}
    if corners is not None:
        extra["corners"] = [[float(x), float(y)] for x, y in corners]
    if not crop:
        extra["crop"] = False
    for tile in tiles:
        try:
            return pdf_jobs.run("photo_enhance", progress=progress, stop=stop, path=path, cache=cache,
                                threads=threads, tile=tile, tile_big=min(192, tile), marks=marks, **extra)
        except PdfError as e:
            last = str(e)
            if not is_memory_error(last):
                raise EnhanceError(last.replace("The PDF helper", "The enhancer")) from e
    raise EnhanceError("Not enough memory for this photo, even in small pieces – close other programs and try again"
                       + (f" ({last})" if last else ""))


class Stages:
    """The saved stages of one photo, mixed for any setting without the AI."""

    def __init__(self, folder: str):
        self.folder = Path(folder)
        self.meta = json.loads((self.folder / "meta.json").read_text(encoding="utf-8"))
        self.W, self.H = self.meta["size"]
        self._arr: dict[str, np.ndarray | None] = {}

    def arr(self, name: str):
        if name not in self._arr:
            p = self.folder / f"{name}.npy"
            self._arr[name] = np.load(p, mmap_mode="r") if p.exists() else None
        return self._arr[name]

    def close(self):
        self._arr.clear()

    # ---- what can be switched
    @property
    def scales(self) -> list[int]:
        return list(self.meta.get("scales") or [1])

    def can(self, what: str) -> bool:
        if what == "detail":
            return self.meta.get("detail") is not None
        if what == "faces":
            return any("M" in f for f in self.meta.get("faces", []))
        if what == "repair":
            return bool(self.meta.get("repaired"))
        if what == "private":
            return bool(self.meta.get("private_faces")) and self.can("faces")
        return what == "colour"

    def size(self, scale: int) -> tuple[int, int]:
        return self.W * scale, self.H * scale

    # ---- mixing
    @staticmethod
    def _crop_resize(a, k: float, rect, view):
        """The part `rect` (x, y, w, h in output pixels; k = this array's scale over the output's) at `view` size.
        Exact: every layer of a mix lands on the same sub-pixel position (no ghosting between them)."""
        cv2 = _cv2()
        x, y, w, h = rect
        vw, vh = int(view[0]), int(view[1])
        sx0, sy0, sw, sh = x * k, y * k, w * k, h * k
        fx, fy = vw / sw, vh / sh
        ih, iw = a.shape[:2]
        if fx == 1 and fy == 1 and sx0 == int(sx0) and sy0 == int(sy0):
            return np.ascontiguousarray(a[int(sy0):int(sy0) + vh, int(sx0):int(sx0) + vw])
        m = 2 + math.ceil(1 / min(fx, fy))
        x0, y0 = max(0, math.floor(sx0) - m), max(0, math.floor(sy0) - m)
        x1, y1 = min(iw, math.ceil(sx0 + sw) + m), min(ih, math.ceil(sy0 + sh) + m)
        crop = np.ascontiguousarray(a[y0:y1, x0:x1])
        if crop.dtype == np.float16:
            crop = crop.astype(np.float32)
        n = math.floor(1 / max(fx, fy)) if max(fx, fy) <= 0.5 else 1
        if n >= 2:                                   # an exact n×n average first (no aliasing when zoomed out)
            ch, cw = (crop.shape[0] // n) * n, (crop.shape[1] // n) * n
            crop = cv2.resize(crop[:ch, :cw], (max(1, cw // n), max(1, ch // n)), interpolation=cv2.INTER_AREA)
        M = np.array([[fx * n, 0, fx * ((n - 1) / 2 + x0 + 0.5 - sx0) - 0.5],
                      [0, fy * n, fy * ((n - 1) / 2 + y0 + 0.5 - sy0) - 0.5]], np.float64)
        return cv2.warpAffine(crop, M, (vw, vh), flags=cv2.INTER_CUBIC if fx * n > 1 else cv2.INTER_LINEAR,
                              borderMode=cv2.BORDER_REPLICATE)

    def before(self, scale: int = 1, rect=None, view=None):
        """The original as it is (upright), at the same place and size as `render` – for Before / After."""
        return self._get("b0", 1, scale, rect, view)

    def _get(self, name, arr_scale, scale, rect, view):
        a = self.arr(name)
        if a is None:
            return None
        W, H = self.size(scale)
        rect = rect or (0, 0, W, H)
        view = view or (round(rect[2]), round(rect[3]))
        return self._crop_resize(a, arr_scale / scale, rect, view)

    def render(self, settings: dict | None = None, scale: int | None = None, rect=None, view=None):
        """The result for `settings` (strength 0–1, colour / repair / detail / faces on or off) at `scale`; only the
        part `rect` (output pixels) at `view` size when given – the screen asks for what it shows."""
        st = dict(DEFAULTS)
        st.update(settings or {})
        scale = scale or self.meta.get("default_scale", 1)
        if scale not in self.scales:
            scale = max(s for s in self.scales if s <= scale) if any(s <= scale for s in self.scales) else 1
        W, H = self.size(scale)
        rect = rect or (0, 0, W, H)
        view = view or (round(rect[2]), round(rect[3]))
        c = "1" if st["colour"] else "0"
        s = float(np.clip(st["strength"], 0, 1))
        repair = st["repair"] and self.can("repair")
        ref = self._get(("r" if repair else "b") + c, 1, scale, rect, view)
        detail = st["detail"] and self.can("detail")
        faces = st["faces"] and self.can("faces")
        if s <= 0 or (not detail and not faces):
            return ref
        out = ref.astype(np.float32)
        if detail:
            smax = self.meta["max_scale"]
            enh = self._get("d" + c, smax, scale, rect, view).astype(np.float32)
            if self.can("repair") and not repair:       # damage back where it was (the detail saw it repaired)
                m = self.arr("m")
                if m is not None:
                    mv = self._crop_resize(m, 1 / scale, rect, view)
                    a = soft_mask(mv)[:, :, None]
                    enh = enh * (1 - a) + out * a
            out = enh
        if faces:
            out = self._paste_faces(out, c, scale, rect, view, repair, bool(st["private"]) and self.can("private"))
        if detail and self.meta.get("grain"):
            rng = np.random.default_rng(int(rect[0] * 7 + rect[1] * 13) & 0xFFFF)
            out += rng.normal(0, self.meta["grain"], out.shape[:2]).astype(np.float32)[:, :, None]
        res = out * s + ref.astype(np.float32) * (1 - s)
        return np.clip(res + 0.5, 0, 255).astype(np.uint8)

    def _paste_faces(self, out, c, scale, rect, view, repair, private=False):
        cv2 = _cv2()
        vw, vh = view
        gx = vw / rect[2] * scale
        gy = vh / rect[3] * scale
        ox, oy = rect[0] * vw / rect[2], rect[1] * vh / rect[3]
        for i, f in enumerate(self.meta.get("faces", [])):
            if "M" not in f:
                continue
            face = self.arr(f"fp{i}_{c}") if private else None
            weight = float(f.get("weight_p", f.get("weight", 1.0))) if face is not None else float(f.get("weight", 1.0))
            if face is None:
                face = self.arr(f"f{i}_{c}")
            if face is None:
                continue
            Mi = cv2.invertAffineTransform(np.asarray(f["M"], np.float64))
            A = np.array([[gx, 0, -ox], [0, gy, -oy]], np.float64)
            T = np.vstack([A, [0, 0, 1]]) @ np.vstack([Mi, [0, 0, 1]])
            T = T[:2]
            corners = np.array([[0, 0, 1], [512, 0, 1], [0, 512, 1], [512, 512, 1]], np.float64) @ T.T
            if corners[:, 0].max() < 0 or corners[:, 1].max() < 0 or corners[:, 0].min() > vw or corners[:, 1].min() > vh:
                continue
            enlarge = abs(T[0, 0]) + abs(T[0, 1]) > 1
            back = cv2.warpAffine(np.ascontiguousarray(face), T, (vw, vh),
                                  flags=cv2.INTER_LANCZOS4 if enlarge else cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REFLECT_101)
            fm = face_mask() * weight
            full = self.arr(f"f{i}_full") if repair else None
            if full is not None:
                fm = np.maximum(fm, face_mask() * cv2.GaussianBlur(np.asarray(full, np.float32), (0, 0), 6))
            m = cv2.warpAffine(fm, T, (vw, vh), flags=cv2.INTER_LINEAR)[:, :, None]
            out = out * (1 - m) + back.astype(np.float32) * m
        return out

    # ---- the plain line under the picture
    def describe(self, settings: dict | None = None, scale: int | None = None) -> str:
        st = dict(DEFAULTS)
        st.update(settings or {})
        m = self.meta
        bits = []
        if st["faces"] and self.can("faces"):
            n = sum(1 for f in m["faces"] if "M" in f)
            bits.append(f"{n} face{'s' if n != 1 else ''} rebuilt")
        if m.get("framed"):
            bits.append("print cropped")
        if st["repair"] and self.can("repair"):
            n = m.get("specks", 0)
            if m.get("print", {}).get("is_print") and n:
                bits.append(f"{n} specks and flakes removed")
            else:
                bits.append("damage repaired")
            if m.get("one_tone"):
                bits.append("stains evened out")
            eyes = [f["eye_fixed"] for f in m["faces"] if f.get("eye_fixed")]
            if eyes:
                bits.append("damaged eye rebuilt from the other eye")
        if st["detail"] and self.can("detail"):
            bits.append("cleaner, more detail")
        sc = scale or m.get("default_scale", 1)
        if sc > 1 and st["detail"] and self.can("detail"):
            bits.append(f"{sc}× size")
        if st["colour"]:
            bits.append("faded colours balanced from the faces" if m.get("balanced") else "colour & light")
        blurred = sum(1 for f in m["faces"] if f.get("skip") == "too blurred")
        if m.get("detail") is None and not m.get("repaired"):
            line = "Already sharp – only colour and light were touched" if st["colour"] else "Already sharp – left as it is"
        else:
            line = " · ".join(bits) if bits else "Nothing changed"
            line = line[0].upper() + line[1:]
        if blurred:
            line += f" · {blurred} face{'s' if blurred > 1 else ''} too blurred to rebuild"
        if m.get("sharpness", 1) < 0.30 and m.get("detail"):
            line += " · shake or focus blur can't be fully undone"
        return line


def prune_caches(keep: int = 4, root: str | None = None, spare: str = "") -> int:
    """The stages of the last few photos stay (reopening one shows its result at once); older ones go (they can be
    hundreds of MB). Returns how many folders were removed."""
    import shutil
    import tempfile
    root_p = Path(root or os.path.join(tempfile.gettempdir(), "rangvo-photo"))
    if not root_p.is_dir():
        return 0
    dirs = sorted((d for d in root_p.iterdir() if d.is_dir() and str(d) != spare),
                  key=lambda d: d.stat().st_mtime, reverse=True)
    gone = 0
    for d in dirs[keep:]:
        shutil.rmtree(d, ignore_errors=True)
        gone += 1
    return gone


def propose_corners(img):
    """The crop tool's starting corners (TL TR BR BL, the upright original's pixels): the print the finder sees, else
    the whole frame pulled in a little (Phase 114 – the finder misses a cream border on a white sleeve)."""
    c = photo_print.find_print(img)
    if c is not None:
        return np.asarray(c, np.float64).tolist(), True
    H, W = img.shape[:2]
    m = 0.04 * min(W, H)
    return [[m, m], [W - 1 - m, m], [W - 1 - m, H - 1 - m], [m, H - 1 - m]], False


def render_full(folder: str, settings: dict, scale: int):
    """The whole result (for Save) – run it off the UI thread."""
    st = Stages(folder)
    try:
        return st.render(settings, scale)
    finally:
        st.close()
