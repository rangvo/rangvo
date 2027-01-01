"""Rangvo Phase 113 – step 1 prototype of the photo enhancer (no app code, no widgets).

    python photo_try.py <models folder> <photos folder> <out folder> [--threads N] [--tile N] [--only name]
    python photo_try.py --join <models folder>      (joins the *.partNN pieces, checks each SHA-256 in models.json)

Writes <name> enhanced.<ext>, a before/after sheet per photo and photo_try_report.txt (times, memory, decisions).
Uses Rangvo's own vnatural.py (Phase 108) for colour and light.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
ort.set_default_logger_severity(3)
from PIL import Image, ImageOps

for _p in (Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent):   # (scripts\ → desktop_app\)
    if (_p / "udp" / "vnatural.py").exists():
        sys.path.insert(0, str(_p))
        break
from udp import vnatural  # noqa: E402

FFHQ_5 = np.array([[192.98138, 239.94708], [318.90277, 240.1936], [256.63416, 314.01935],
                   [201.26117, 371.41043], [313.08905, 371.15118]], np.float32)


# ============================================================================ memory meter (peak RSS of this process)
class Meter:
    def __init__(self):
        import psutil
        self.p = psutil.Process()
        self.base = self.p.memory_info().rss
        self.peak = self.base
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self._stop.wait(0.05):
            self.peak = max(self.peak, self.p.memory_info().rss)

    def now(self):
        return self.p.memory_info().rss


# ============================================================================ the models (one at a time, released)
class Models:
    def __init__(self, folder, threads):
        self.folder, self.threads = Path(folder), threads
        self.cache = {}

    def opts(self):
        o = ort.SessionOptions()
        o.intra_op_num_threads = self.threads
        o.inter_op_num_threads = 1
        o.enable_cpu_mem_arena = False          # memory goes back as soon as a run ends
        o.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        return o

    def path(self, name):
        p = self.folder / name
        return p if p.exists() else self.folder.parent / name      # (LaMa lives in the models folder itself)

    def get(self, name, keep=False):
        if name in self.cache:
            return self.cache[name]
        s = ort.InferenceSession(str(self.path(name)), sess_options=self.opts(), providers=["CPUExecutionProvider"])
        if keep:
            self.cache[name] = s
        return s

    def realesr_general(self, denoise):
        """general-x4v3 with its weak-denoise twin blended by weight (as Real-ESRGAN's own --denoise_strength):
        1 = full x4v3 (strong noise removal), 0 = the wdn model (keeps more texture). The twin's weights come as an
        .npz keyed by the x4v3 file's own weight names; the blend is handed to ONNX Runtime as replacements."""
        twin = np.load(self.folder / "realesr-general-blend.npz")
        o = self.opts()
        keep = []
        for key in twin.files:
            if not key.startswith("x4v3|"):
                continue
            name = key.split("|", 1)[1]
            v = ort.OrtValue.ortvalue_from_numpy(np.ascontiguousarray(denoise * twin[key] + (1 - denoise) * twin["wdn|" + name]))
            keep.append(v)
            o.add_initializer(name, v)
        s = ort.InferenceSession(str(self.folder / "realesr-general-x4v3.onnx"), sess_options=o,
                                 providers=["CPUExecutionProvider"])
        s._keep = keep
        return s


# ============================================================================ helpers
def luma(img):
    return img.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)


def immerkaer(y):
    k = (y[:-2, :-2] - 2 * y[:-2, 1:-1] + y[:-2, 2:] - 2 * y[1:-1, :-2] + 4 * y[1:-1, 1:-1] - 2 * y[1:-1, 2:]
         + y[2:, :-2] - 2 * y[2:, 1:-1] + y[2:, 2:])
    gx = np.abs(y[1:-1, 2:] - y[1:-1, :-2])
    gy = np.abs(y[2:, 1:-1] - y[:-2, 1:-1])
    g = gx + gy
    flat = g <= np.percentile(g, 40)
    return float(math.sqrt(math.pi / 2) / 6 * np.abs(k[flat]).mean())


def sharpness(gray):
    """Edge crispness, independent of contrast: the share of the gradient energy kept after a 2-px blur is high
    for a soft picture (≈1) and lower for a sharp one."""
    g = gray.astype(np.float32)
    def energy(x):
        gx = cv2.Sobel(x, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(x, cv2.CV_32F, 0, 1, ksize=3)
        return gx * gx + gy * gy
    e = energy(g)
    strong = e > np.percentile(e, 90)
    if strong.sum() < 50:
        return 0.0
    eb = energy(cv2.GaussianBlur(g, (0, 0), 1.0))
    return float(1 - eb[strong].sum() / max(e[strong].sum(), 1e-6))    # 0 = soft … ~0.6 = very sharp


def shake(gray):
    """How one-directional the gradients are (1 = isotropic, larger = smeared along one direction) and the angle."""
    g = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 1.0)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1)
    j = np.array([[np.mean(gx * gx), np.mean(gx * gy)], [np.mean(gx * gy), np.mean(gy * gy)]])
    w, v = np.linalg.eigh(j)
    return float(w[1] / max(w[0], 1e-9)), float(np.degrees(np.arctan2(v[1, 0], v[0, 0])))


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


def find_faces(models, img, max_side=1280, conf=0.6):
    H, W = img.shape[:2]
    sc = min(1.0, max_side / max(H, W))
    small = cv2.resize(img, (round(W * sc), round(H * sc)), interpolation=cv2.INTER_AREA) if sc < 1 else img
    h, w = small.shape[:2]
    x = small[:, :, ::-1].astype(np.float32) - np.array([104, 117, 123], np.float32)
    s = models.get("retinaface-mv2.onnx")
    loc, cf, lm = s.run(None, {"input": x.transpose(2, 0, 1)[None]})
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
    return [{"box": boxes[i], "lm": lms[i].reshape(5, 2), "score": float(score[i])} for i in idx]


def frontal(lm):
    """0..1: how frontal a face is (nose between the eyes, eyes level enough). Profiles score low."""
    le, re, nose = lm[0], lm[1], lm[2]
    eye_d = np.linalg.norm(re - le)
    if eye_d < 1:
        return 0.0
    t = np.dot(nose - le, re - le) / eye_d ** 2           # 0.5 = nose in the middle between the eyes
    return float(np.clip(1 - abs(t - 0.5) / 0.45, 0, 1))


def align(img, lm, size=512):
    M, _ = cv2.estimateAffinePartial2D(lm.astype(np.float32), FFHQ_5 * (size / 512), method=cv2.LMEDS)
    face = cv2.warpAffine(img, M, (size, size), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT_101)
    return face, M


def gfpgan(models, face):
    x = (face.astype(np.float32) / 255.0 - 0.5) / 0.5
    out = models.get("gfpgan-v1.4.onnx").run(None, {"input": x.transpose(2, 0, 1)[None]})[0][0]
    return np.clip((out.transpose(1, 2, 0) * 0.5 + 0.5) * 255, 0, 255).astype(np.uint8)


def keep_skin_tone(restored, original):
    """The rebuilt face keeps the original's colour (skin tone, light) at large scale; only detail comes from GFPGAN."""
    r = cv2.cvtColor(restored, cv2.COLOR_RGB2LAB).astype(np.float32)
    o = cv2.cvtColor(original, cv2.COLOR_RGB2LAB).astype(np.float32)
    for c in (1, 2):
        r[:, :, c] = r[:, :, c] - cv2.GaussianBlur(r[:, :, c], (0, 0), 12) + cv2.GaussianBlur(o[:, :, c], (0, 0), 12)
    # brightness: the large-scale light from the original, half way
    r[:, :, 0] = r[:, :, 0] - 0.5 * (cv2.GaussianBlur(r[:, :, 0], (0, 0), 20) - cv2.GaussianBlur(o[:, :, 0], (0, 0), 20))
    return cv2.cvtColor(np.clip(r, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB)


def face_drift(restored, original):
    """How far the rebuilt face's shapes moved from the original's (small grey copies, after evening the light)."""
    def small(x):
        g = cv2.resize(cv2.cvtColor(x, cv2.COLOR_RGB2GRAY), (48, 48), interpolation=cv2.INTER_AREA).astype(np.float32)
        g = g[8:44, 8:40]
        return (g - g.mean()) / (g.std() + 1e-6)
    return float(np.abs(small(restored) - small(original)).mean())


_FACE_MASK = None


def face_mask():
    global _FACE_MASK
    if _FACE_MASK is None:
        m = np.zeros((512, 512), np.float32)
        cv2.ellipse(m, (256, 290), (200, 236), 0, 0, 360, 1.0, -1)
        _FACE_MASK = cv2.GaussianBlur(m, (0, 0), 24)
    return _FACE_MASK


def paste_face(img, face, M, weight, full=None):
    """full: 512×512 0–1 – where the original had no real face to keep (repaired damage): the rebuilt face fully."""
    H, W = img.shape[:2]
    Mi = cv2.invertAffineTransform(M)
    back = cv2.warpAffine(face, Mi, (W, H), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REFLECT_101)
    fm = face_mask() * weight
    if full is not None:
        fm = np.maximum(fm, face_mask() * cv2.GaussianBlur(full.astype(np.float32), (0, 0), 6))
    m = cv2.warpAffine(fm, Mi, (W, H), flags=cv2.INTER_LINEAR)[:, :, None]
    return (img.astype(np.float32) * (1 - m) + back.astype(np.float32) * m).astype(np.uint8)


# ============================================================================ detail & size (tiles)
def run_tiles(sess, img, tile, pad=None, scale=4, stop=None, progress=None):
    """img uint8 RGB → upscaled by `scale` (the model's own), tile by tile with overlap; feathered joins."""
    H, W = img.shape[:2]
    if pad is None:
        pad = 32 if tile <= 160 else 16     # (small tiles: more overlap, so the joins can't show)
    x = img.astype(np.float32) / 255.0
    out = np.zeros((H * scale, W * scale, 3), np.float32)
    wsum = np.zeros((H * scale, W * scale, 1), np.float32)
    ys = list(range(0, max(H - pad * 2, 1), tile - 2 * pad)) or [0]
    xs = list(range(0, max(W - pad * 2, 1), tile - 2 * pad)) or [0]
    n, done = len(ys) * len(xs), 0
    for y0 in ys:
        for x0 in xs:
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
def damage_mask(models, img):
    H, W = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    if W < H:
        w, h = 256, H / W * 256
    else:
        h, w = 256, W / H * 256
    h, w = int(round(h / 16) * 16), int(round(w / 16) * 16)
    small = cv2.resize(g, (w, h), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    p = models.get("scratch-detector.onnx").run(None, {"input": small[None, None]})[0][0, 0]
    m = cv2.resize(p, (W, H), interpolation=cv2.INTER_LINEAR)
    mask = (m >= 0.4).astype(np.uint8) * 255
    k = max(3, int(round(min(H, W) / 300)) | 1)
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    return mask, float((mask > 0).mean())


def dark_spots(img, faces):
    """Old prints: small dark stains on smooth areas (mould, ink, dirt) – much darker than their surroundings, small,
    never inside a face."""
    H, W = img.shape[:2]
    sc = min(1.0, 1024 / max(H, W))
    g = cv2.resize(cv2.cvtColor(img, cv2.COLOR_RGB2GRAY), (round(W * sc), round(H * sc)), interpolation=cv2.INTER_AREA)
    med = cv2.medianBlur(g, 31)
    diff = med.astype(np.int16) - g.astype(np.int16)
    mf = med.astype(np.float32)   # (texture of the surroundings, measured without the spot itself)
    tex = cv2.GaussianBlur(np.abs(mf - cv2.GaussianBlur(mf, (0, 0), 6)), (0, 0), 12)
    cand = ((diff > 28) & (tex < 10)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(cand)
    keep = np.zeros_like(cand)
    lim = 0.004 * cand.size
    for i in range(1, n):
        if 6 <= st[i, cv2.CC_STAT_AREA] <= lim:
            keep[lab == i] = 1
    for f in faces:
        b = (f["box"] * sc).astype(int)
        pad = int(0.25 * (b[2] - b[0]))
        keep[max(0, b[1] - pad):b[3] + pad, max(0, b[0] - pad):b[2] + pad] = 0
    keep = cv2.dilate(keep, np.ones((5, 5), np.uint8))
    return cv2.resize(keep * 255, (W, H), interpolation=cv2.INTER_NEAREST)


def lama_fill(models, img, mask, work_side=1024, win=512):
    """Fill the masked pixels: worked at about 1024 px on the long side in 512-px windows with context, only masked
    pixels taken back (soft edge), then brought to full size."""
    H, W = img.shape[:2]
    sc = min(1.0, work_side / max(H, W))
    sm = cv2.resize(img, (round(W * sc), round(H * sc)), interpolation=cv2.INTER_AREA) if sc < 1 else img.copy()
    mk = cv2.resize(mask, (sm.shape[1], sm.shape[0]), interpolation=cv2.INTER_NEAREST) if sc < 1 else mask
    sess = models.get("inpainting_lama_2025jan.onnx")
    h, w = sm.shape[:2]
    filled = sm.copy()
    step = win - 128
    for y0 in range(0, max(h - 128, 1), step):
        for x0 in range(0, max(w - 128, 1), step):
            y1, x1 = min(y0 + win, h), min(x0 + win, w)
            y0b, x0b = max(0, y1 - win), max(0, x1 - win)
            mm = mk[y0b:y1, x0b:x1]
            if not mm.any():
                continue
            crop = filled[y0b:y1, x0b:x1]
            ch, cw = crop.shape[:2]
            im = cv2.resize(crop, (512, 512), interpolation=cv2.INTER_AREA)[:, :, ::-1].astype(np.float32) / 255.0
            m5 = (cv2.resize(mm, (512, 512), interpolation=cv2.INTER_NEAREST) > 0).astype(np.float32)
            out = sess.run(None, {"image": im.transpose(2, 0, 1)[None], "mask": m5[None, None]})[0][0]
            if out.max() <= 1.5:
                out = out * 255
            res = cv2.resize(np.clip(out.transpose(1, 2, 0), 0, 255).astype(np.uint8)[:, :, ::-1], (cw, ch),
                             interpolation=cv2.INTER_CUBIC)
            a = (mm > 0).astype(np.float32)[:, :, None]
            filled[y0b:y1, x0b:x1] = (res * a + crop * (1 - a)).astype(np.uint8)
    big = cv2.resize(filled, (W, H), interpolation=cv2.INTER_CUBIC) if sc < 1 else filled
    a = cv2.GaussianBlur((mask > 0).astype(np.float32), (0, 0), 1.5)[:, :, None]
    a = np.maximum(a, (mask > 0)[:, :, None].astype(np.float32))
    return (big * a + img * (1 - a)).astype(np.uint8)


# ============================================================================ the whole photo
def hf_ratio(gray, f=2):
    """Effective sharpness: the share of the fine detail that a 2× smaller copy can't hold (sharp ≈ 0.38+, soft ≤ 0.32)."""
    y = gray.astype(np.float32)
    h, w = y.shape
    u = cv2.resize(cv2.resize(y, (w // f, h // f), interpolation=cv2.INTER_AREA), (w, h), interpolation=cv2.INTER_CUBIC)
    lo = cv2.GaussianBlur(y, (0, 0), 4)
    return float(np.mean(np.abs(y - u)) / max(np.mean(np.abs(y - lo)), 1e-6))


def band(g):
    g = g.astype(np.float32)
    return cv2.GaussianBlur(g, (0, 0), 0.5) - cv2.GaussianBlur(g, (0, 0), 3.0)


def face_gain(restored, original):
    """How much detail GFPGAN added (1 = none: the face was already sharp)."""
    gr = cv2.cvtColor(restored, cv2.COLOR_RGB2GRAY)[96:448, 96:416]
    go = cv2.cvtColor(original, cv2.COLOR_RGB2GRAY)[96:448, 96:416]
    return float(np.abs(band(gr)).mean() / max(np.abs(band(go)).mean(), 1e-3))


def photo_colour(p, k):
    """A photo is usually already graded (phone or photographer): take only k of the video correction, capped."""
    n = vnatural.NEUTRAL
    q = {key: (np.asarray(n[key]) + k * (np.asarray(p[key]) - np.asarray(n[key]))).tolist() for key in n}
    q["scale"] = float(min(q["scale"], 1.15))
    q["contrast"] = float(min(q["contrast"], 1.08))
    q["vibrance"] = float(min(q["vibrance"], 0.15))
    q["exposure"] = float(np.clip(q["exposure"], -0.4, 0.4))
    return q


def mirror_fill(face, dmask_al):
    """Damage inside a frontal face filled from the other side of the face (the eye from the other eye)."""
    mm = dmask_al[:, ::-1]
    zone = np.zeros((512, 512), np.float32)
    cv2.ellipse(zone, (256, 290), (200, 236), 0, 0, 360, 1, -1)
    use = ((dmask_al > 0) & (mm == 0)).astype(np.float32) * zone
    a = np.maximum(cv2.GaussianBlur(use, (0, 0), 4), use)[:, :, None]
    return (face[:, ::-1] * a + face * (1 - a)).astype(np.uint8), int(use.sum())


def enhance(path, models, args, meter, log):
    t_all = time.perf_counter()
    times = {}
    pil = ImageOps.exif_transpose(Image.open(path))
    img = np.asarray(pil.convert("RGB")).copy()
    H, W = img.shape[:2]
    mp = H * W / 1e6
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)

    # ---- analyse (seconds): sharpness, shake, faces, damage
    t = time.perf_counter()
    g1 = gray if max(H, W) <= 1600 else cv2.resize(gray, None, fx=1600 / max(H, W), fy=1600 / max(H, W),
                                                    interpolation=cv2.INTER_AREA)
    sharp = hf_ratio(g1)
    anis, ang = shake(g1)
    faces = find_faces(models, img)
    for f in faces:
        f["eyes"] = float(np.linalg.norm(f["lm"][1] - f["lm"][0]))
        f["frontal"] = frontal(f["lm"])
    dmask, dshare = damage_mask(models, img)
    old = dshare > 0.02
    if not old:
        dmask = None
    else:
        plan_spots = 0.0   # (dark stains: tried, it took hair edges – left to the brush)
    times["analyse"] = time.perf_counter() - t

    sharp_photo = sharp >= 0.36 and not old
    if sharp_photo:
        detail, out_scale = None, 1
    elif mp <= 0.6:
        detail, out_scale = "x4plus", 2
    else:
        detail, out_scale = "general", 1
    plan = {"mp": round(mp, 2), "sharpness": round(sharp, 3), "shake": round(anis, 2), "damage_share": round(dshare, 4),
            "old_photo": old, "spots_share": round(plan_spots, 4) if old else 0, "detail": detail, "scale": out_scale, "faces": []}

    # ---- colour & light (Rangvo's vnatural, Phase 108; a photo takes a measured part of it)
    t = time.perf_counter()
    small = cv2.resize(img, (min(W, 800), round(H * min(W, 800) / W)), interpolation=cv2.INTER_AREA)
    p = photo_colour(vnatural.measure([small.astype(np.float64) / 255]), 0.6 if old else 0.4)
    lut_in = np.linspace(0, 1, 33)
    grid = np.stack(np.meshgrid(lut_in, lut_in, lut_in, indexing="ij"), -1).reshape(-1, 3)
    lut = (vnatural.correct(grid, p).reshape(33, 33, 33, 3) * 255).astype(np.float32)
    col = apply_lut(img, lut)
    plan["colour"] = {k: (round(v, 3) if isinstance(v, float) else [round(x, 3) for x in v]) for k, v in p.items()}
    times["colour"] = time.perf_counter() - t

    work = col
    # ---- damage (old photos only)
    if old:
        t = time.perf_counter()
        work = lama_fill(models, work, dmask)
        times["damage"] = time.perf_counter() - t

    # ---- noise + detail
    t = time.perf_counter()
    if detail == "x4plus":
        up = run_tiles(models.get("realesrgan-x4plus.onnx"), work, args.tile_big)
        res = cv2.resize(up, (W * out_scale, H * out_scale), interpolation=cv2.INTER_AREA)
    elif detail == "general":
        sess = models.realesr_general(0.7 if old else 0.5)
        half = cv2.resize(work, (W // 2, H // 2), interpolation=cv2.INTER_AREA) if mp > 2.0 else work
        plan["worked_at"] = "half size" if mp > 2.0 else "full size"
        up = run_tiles(sess, half, args.tile)
        res = cv2.resize(up, (W * out_scale, H * out_scale), interpolation=cv2.INTER_AREA)
        del sess
    else:
        res = cv2.resize(work, (W * out_scale, H * out_scale), interpolation=cv2.INTER_LANCZOS4) if out_scale != 1 \
            else work.copy()
    times["detail"] = time.perf_counter() - t

    # ---- faces: only soft, frontal enough, big enough; GFPGAN itself tells how much it would add
    t = time.perf_counter()
    for f in faces:
        info = {"eyes": round(f["eyes"]), "frontal": round(f["frontal"], 2)}
        plan["faces"].append(info)
        if f["eyes"] < 14 or f["frontal"] < 0.35:
            info["skip"] = "too small" if f["eyes"] < 14 else "side view"
            continue
        face, M = align(work, f["lm"])
        dm_al = None
        if old and dmask is not None:
            dm_al = (cv2.warpAffine(dmask, M, (512, 512), flags=cv2.INTER_NEAREST) > 0).astype(np.float32)
            if f["frontal"] >= 0.8:
                face, n = mirror_fill(face, dm_al)
                info["mirrored_px"] = n
        rest = keep_skin_tone(gfpgan(models, face), face)
        gain = face_gain(rest, face)
        info["gain"] = round(gain, 2)
        if gain < 1.15 and not old:
            info["skip"] = "already sharp"
            continue
        if f["eyes"] < 55 and gain > 2.6:
            info["skip"] = "too blurred to rebuild faithfully"
            continue
        w = args.face_strength * (0.75 if old else 1.0)
        info["weight"] = round(w, 2)
        Ms = M.copy()
        Ms[:, :2] /= out_scale
        res = paste_face(res, rest, Ms, w, dm_al)
    times["faces"] = time.perf_counter() - t

    # ---- strength, grain back
    t = time.perf_counter()
    s = args.strength
    ref = work if res.shape[:2] == work.shape[:2] else cv2.resize(work, (res.shape[1], res.shape[0]),
                                                                   interpolation=cv2.INTER_LANCZOS4)
    out = res.astype(np.float32) * s + ref.astype(np.float32) * (1 - s)
    if detail:
        rng = np.random.default_rng(0)
        out += rng.normal(0, 1.0, out.shape[:2]).astype(np.float32)[:, :, None]
    out = np.clip(out, 0, 255).astype(np.uint8)
    times["finish"] = time.perf_counter() - t
    times["total"] = time.perf_counter() - t_all
    plan["times_s"] = {k: round(v, 1) for k, v in times.items()}
    plan["peak_mb"] = round(meter.peak / 2**20)
    return img, out, plan, dmask


def apply_lut(img, lut):
    x = img.astype(np.float32) * (32 / 255)
    i0 = np.clip(np.floor(x).astype(np.int32), 0, 31)
    f = x - i0
    r, g, b = i0[..., 0], i0[..., 1], i0[..., 2]
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
    out = 0
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = (fr if dr else 1 - fr) * (fg if dg else 1 - fg) * (fb if db else 1 - fb)
                out = out + w * lut[r + dr, g + dg, b + db]
    return np.clip(out, 0, 255).astype(np.uint8)


def sheet(before, after, path, maxw=1600):
    b = cv2.resize(before, (after.shape[1], after.shape[0]), interpolation=cv2.INTER_CUBIC) \
        if before.shape[:2] != after.shape[:2] else before
    both = np.concatenate([b, np.full((b.shape[0], 8, 3), 255, np.uint8), after], 1)
    sc = min(1.0, maxw / both.shape[1])
    both = cv2.resize(both, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
    Image.fromarray(both).save(path, quality=90)


def join(folder):
    import hashlib
    folder = Path(folder)
    want = json.loads((folder / "models.json").read_text())
    for name, info in want.items():
        target = folder / name
        parts = sorted(folder.glob(name + ".part*"))
        if parts:
            with open(target, "wb") as out:
                for p in parts:
                    out.write(p.read_bytes())
        h = hashlib.sha256()
        if target.exists():
            with open(target, "rb") as f:
                for b in iter(lambda: f.read(1 << 20), b""):
                    h.update(b)
        ok = target.exists() and h.hexdigest() == info["sha256"]
        print(("OK      " if ok else "WRONG   ") + name)
        if not ok:
            return 1
        for p in parts:
            p.unlink()
    return 0


def pc_line(threads):
    import platform
    import psutil
    vm = psutil.virtual_memory()
    return (f"PC: {platform.processor() or platform.machine()} · {psutil.cpu_count(logical=False)} cores / "
            f"{psutil.cpu_count()} threads · RAM {vm.total / 2**30:.1f} GB ({vm.available / 2**30:.1f} free) · "
            f"ONNX Runtime {ort.__version__} · threads used {threads}")


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--join":
        sys.exit(join(sys.argv[2]))
    ap = argparse.ArgumentParser()
    ap.add_argument("models")
    ap.add_argument("photos")
    ap.add_argument("out")
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--report", default="")
    ap.add_argument("--tile", type=int, default=256)
    ap.add_argument("--tile-big", type=int, default=192)
    ap.add_argument("--strength", type=float, default=0.8)
    ap.add_argument("--face-strength", type=float, default=0.8)
    ap.add_argument("--face-sharp", type=float, default=0.30)
    ap.add_argument("--sharp", type=float, default=0.30)
    ap.add_argument("--drift-limit", type=float, default=0.45)
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    if not args.threads:
        import psutil
        args.threads = max(1, psutil.cpu_count(logical=False) or os.cpu_count() or 2)
    meter = Meter()
    models = Models(args.models, args.threads)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    lines = [pc_line(args.threads), f"threads={args.threads} tile={args.tile} tile_big={args.tile_big} python+libs at start "
             f"{meter.base / 2**20:.0f} MB"]
    for p in sorted(Path(args.photos).iterdir()):
        if args.only and args.only not in p.name:
            continue
        if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
            continue
        meter.peak = meter.now()
        before, after, plan, dmask = enhance(p, models, args, meter, lines.append)
        ext = ".png" if p.suffix.lower() == ".png" else ".jpg"
        Image.fromarray(after).save(out / f"{p.stem} enhanced{ext}", quality=95)
        sheet(before, after, out / f"{p.stem} sheet.jpg")
        if dmask is not None:
            Image.fromarray(dmask).save(out / f"{p.stem} damage mask.png")
        lines.append(f"{p.name}: " + json.dumps(plan))
        print(f"{p.name}: {plan['times_s']['total']} s, peak {plan['peak_mb']} MB", flush=True)
    lines.append(f"Python + its libraries before any model: {meter.base / 2**20:.0f} MB")
    text = "\n".join(lines) + "\n"
    (out / "photo_try_report.txt").write_text(text, encoding="utf-8")
    if args.report:
        Path(args.report).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
