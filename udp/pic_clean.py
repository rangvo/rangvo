"""Phase 143: what the right-click menu does to a picture on a PDF page – the paper taken away, black & white, straightened.
Bytes of a picture in, bytes of a PNG out; the caller puts them where the picture was (one Undo step)."""
from __future__ import annotations

import io


def _open(raw: bytes):
    """(colour as RGB, see-through or None) as arrays."""
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(raw))
    im.load()
    alpha = None
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        alpha = np.asarray(im.getchannel("A")).copy()
    return np.asarray(im.convert("RGB")).copy(), alpha


def _png(rgb, alpha=None) -> bytes:
    from PIL import Image
    im = Image.fromarray(rgb)
    if alpha is not None:
        im.putalpha(Image.fromarray(alpha))
    b = io.BytesIO()
    im.save(b, "PNG", compress_level=3)
    return b.getvalue()


def _sheet(rgb):
    """A sheet photographed on a table: only the sheet, set straight – the table round it isn't paper. (No clear edges:
    the picture as it is.)"""
    from . import docscan
    img = rgb[:, :, ::-1].copy()
    quad = docscan.find_paper(img)
    if quad is None:
        return rgb
    xs, ys = [q[0] for q in quad], [q[1] for q in quad]
    if (max(xs) - min(xs)) * (max(ys) - min(ys)) > 0.97:
        return rgb
    out = docscan.warp(img, quad)
    m = max(2, min(out.shape[:2]) // 160)                    # (a hair inside the sheet's edge)
    return out[m:-m, m:-m, ::-1].copy()


def remove_paper(raw: bytes) -> bytes:
    """Only the ink stays (a signature, a stamp, a note, a table): the paper – also an unevenly lit one – becomes
    see-through, and the ink keeps its own colour without the paper's tint at its edges."""
    import cv2
    import numpy as np
    rgb, had = _open(raw)
    if had is None:
        rgb = _sheet(rgb)
    h, w = rgb.shape[:2]
    s = min(1.0, 900 / max(h, w))
    small = cv2.resize(rgb, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else rgb
    k = max(15, int(max(small.shape[:2]) * 0.055)) | 1
    paper = cv2.morphologyEx(small, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    paper = cv2.GaussianBlur(cv2.medianBlur(paper, min(k, 31)), (0, 0), k / 3)
    paper = cv2.resize(paper, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    a = rgb.astype(np.float32)
    dark = (1.0 - a / np.maximum(paper, 1.0)).max(axis=2)              # how far a pixel is from the paper there
    spread = np.abs(dark[dark < 0.12])
    noise = float(np.percentile(spread, 95)) if spread.size else 0.02
    lo = min(0.16, max(0.045, noise * 1.6))
    strong = float(np.percentile(dark[dark > lo * 2], 75)) if (dark > lo * 2).any() else 0.6
    hi = max(lo + 0.12, strong * 0.72)
    alpha = np.clip((dark - lo) / (hi - lo), 0, 1)
    seen = np.maximum(alpha, 0.02)[..., None]
    ink = np.clip((a - paper * (1 - seen)) / seen, 0, 255)
    ink = np.where(alpha[..., None] > 0.02, ink, a)
    out = np.round(alpha * 255).astype(np.uint8)
    if had is not None:
        out = np.minimum(out, had)
    return _png(ink.astype(np.uint8), out)


def black_white(raw: bytes, paper: bool) -> bytes:
    """A photographed or scanned page: clean black writing on white. Any other picture: its greys."""
    import cv2
    rgb, alpha = _open(raw)
    if paper:
        from . import docscan
        if alpha is None:
            rgb = _sheet(rgb)
        out = docscan.apply_preset(rgb[:, :, ::-1].copy(), "bw")
        return _png(out[:, :, ::-1].copy(), alpha)
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    return _png(cv2.cvtColor(g, cv2.COLOR_GRAY2RGB), alpha)


def straighten(raw: bytes) -> bytes | None:
    """The sheet cut out of a photo and set straight, or a leaning page turned level. None: it is straight already."""
    import cv2
    import numpy as np

    from . import docscan, pic_table
    rgb, alpha = _open(raw)
    if alpha is not None:
        return None
    img = rgb[:, :, ::-1].copy()
    quad = docscan.find_paper(img)
    done = False
    if quad is not None:
        q = np.array(quad)
        size = (q[:, 0].max() - q[:, 0].min()) * (q[:, 1].max() - q[:, 1].min())
        lean = max(abs(q[0, 1] - q[1, 1]), abs(q[3, 1] - q[2, 1]), abs(q[0, 0] - q[3, 0]), abs(q[1, 0] - q[2, 0]))
        if size < 0.985 and (lean > 0.006 or size < 0.94):
            img = docscan.warp(img, quad)
            done = True
    lev, turn = pic_table._level(img)
    if turn is not None:
        img, done = lev, True
    elif not done:
        a = docscan.skew_angle(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        if abs(a) >= 0.4:
            h, w = img.shape[:2]
            m = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
            img = cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
            done = True
    return _png(img[:, :, ::-1].copy()) if done else None
