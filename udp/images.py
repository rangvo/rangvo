"""Image converter & editor (the Pixillion part) – batch convert, compress, resize, rotate,
flip, crop, watermark, filters, DPI, background colour, metadata.

Reads ~45 formats: JPEG, PNG, GIF, BMP, TIFF, WebP, AVIF, HEIC/HEIF, ICO, PSD, TGA, JPEG 2000,
PCX, PPM/PGM/PBM, SGI, DDS, ICNS, EPS (with Ghostscript), camera RAW (CR2, CR3, NEF, ARW, DNG, RAF,
ORF, RW2, PEF, SRW) and PDF pages. Writes: JPG, PNG, WebP, AVIF, HEIC, TIFF, BMP, GIF, ICO, PDF,
TGA, JPEG 2000, PPM. Animated GIF/WebP stay animated when the output supports it.
"""
from __future__ import annotations

import io
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from typing import Callable

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps, ImageSequence

from .utils import unique_path

log = logging.getLogger(__name__)

from .formats import IMAGE_INPUT_EXTS as INPUT_EXTS, RAW_EXTS  # noqa: E402,F401

# key: (label, extension, PIL format)
OUTPUTS: dict[str, tuple[str, str, str]] = {
    "jpg": ("JPG", ".jpg", "JPEG"),
    "png": ("PNG (lossless)", ".png", "PNG"),
    "webp": ("WebP", ".webp", "WEBP"),
    "avif": ("AVIF (smallest)", ".avif", "AVIF"),
    "heic": ("HEIC (iPhone)", ".heic", "HEIF"),
    "tiff": ("TIFF", ".tiff", "TIFF"),
    "bmp": ("BMP", ".bmp", "BMP"),
    "gif": ("GIF", ".gif", "GIF"),
    "ico": ("ICO (icon)", ".ico", "ICO"),
    "pdf": ("PDF", ".pdf", "PDF"),
    "tga": ("TGA", ".tga", "TGA"),
    "jp2": ("JPEG 2000", ".jp2", "JPEG2000"),
    "ppm": ("PPM", ".ppm", "PPM"),
}
ANIMATED_OUT = {"gif", "webp", "png"}
POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right", "center", "tile")


def _register() -> None:
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        if hasattr(pillow_heif, "register_avif_opener"):
            try:
                pillow_heif.register_avif_opener()
            except Exception:  # noqa: BLE001
                log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
    except Exception:  # noqa: BLE001
        log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)


_register()


@dataclass
class ImageOptions:
    fmt: str = "jpg"
    quality: int = 90                    # JPG/WebP/AVIF/HEIC quality (1-100)
    # size
    resize_mode: str = ""                # "" | "fit" (max w/h) | "exact" | "percent" | "fill" (exact, what doesn't fit is cut)
    max_kb: int = 0                      # 30 Dec 2026: the file not bigger than this (forms on websites) – 0 = no limit
    width: int = 0
    height: int = 0
    percent: int = 100
    # geometry
    rotate: int = 0                      # 90 / 180 / 270 (clockwise)
    flip_h: bool = False
    flip_v: bool = False
    crop_aspect: str = ""                # "1:1", "16:9", "4:3", "3:2", "9:16" … centred
    crop_box: tuple[int, int, int, int] | None = None     # left, top, right, bottom
    # 30 Dec 2026: the frame drawn on each picture – path -> (left, top, right, bottom), 0 to 1 of the picture as it is seen
    crop_frames: dict = field(default_factory=dict)
    crop_frac: tuple[float, float, float, float] | None = None     # … the one of the picture being done
    auto_orient: bool = True             # respect the camera's EXIF rotation
    # look
    grayscale: bool = False
    sepia: bool = False
    auto_levels: bool = False
    brightness: float = 1.0
    contrast: float = 1.0
    saturation: float = 1.0
    sharpness: float = 1.0
    # watermark
    wm_text: str = ""
    wm_size: int = 0                     # 0 = automatic (4 % of the image height)
    wm_color: str = "#ffffff"
    wm_opacity: float = 0.7
    wm_pos: str = "bottom-right"
    wm_image: str = ""
    wm_scale: float = 0.2                # watermark image width as a fraction of the picture width
    # output
    dpi: int = 0                         # 0 = keep
    background: str = "#ffffff"          # used when transparency must be removed (JPG, BMP, PDF…)
    keep_metadata: bool = True           # EXIF / ICC profile
    pdf_single_file: bool = False        # all inputs into one PDF
    output_dir: str = ""
    suffix: str = ""


# ------------------------------------------------------------------ loading
def open_image(path: str, page: int = 0, draft: tuple[int, int] | None = None) -> Image.Image:
    """The picture (a PDF's page) – `draft`: a JPEG is decoded at about that size only (a preview of a
    100-megapixel photo in a fraction of the time and memory – Phase 92). A picture the PC can't hold is refused
    with a plain message (memory_guard) before it is decoded."""
    from .memory_guard import MAX_PIXELS, check_picture
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS                # (our own guard below says what to do instead)
    ext = os.path.splitext(path)[1].lower()
    if ext in RAW_EXTS:
        import rawpy
        with rawpy.imread(path) as raw:
            rgb = raw.postprocess(use_camera_wb=True, output_bps=8)
        return Image.fromarray(rgb)
    if ext == ".pdf":
        import pymupdf
        with pymupdf.open(path) as doc:
            pix = doc[page].get_pixmap(dpi=200, alpha=False)
            return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    im = Image.open(path)
    if draft and im.format == "JPEG":
        im.draft("RGB", draft)
    if not draft:
        check_picture(im.width, im.height, f"“{os.path.basename(path)}”")
    im.load()
    return im


def pdf_page_count(path: str) -> int:
    import pymupdf
    with pymupdf.open(path) as doc:
        return doc.page_count


# ------------------------------------------------------------------ editing
def _hex(c: str, default=(255, 255, 255)) -> tuple[int, int, int]:
    c = (c or "").lstrip("#")
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except (ValueError, IndexError):
        return default


def _font(size: int):
    from .converter import find_font
    f = find_font()
    try:
        return ImageFont.truetype(f, size) if f else ImageFont.load_default(size)
    except Exception:  # noqa: BLE001
        return ImageFont.load_default()


def _place(pos: str, W: int, H: int, w: int, h: int, m: int) -> tuple[int, int]:
    return {"top-left": (m, m), "top-right": (W - w - m, m), "bottom-left": (m, H - h - m),
            "center": ((W - w) // 2, (H - h) // 2)}.get(pos, (W - w - m, H - h - m))


def apply_edits(im: Image.Image, o: ImageOptions) -> Image.Image:
    if o.auto_orient:
        im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "RGBA", "L", "LA"):
        im = im.convert("RGBA" if ("A" in im.getbands() or im.info.get("transparency") is not None) else "RGB")
    # crop
    if o.crop_frac:
        W, H = im.size
        x0, y0, x1, y1 = o.crop_frac
        im = im.crop((round(x0 * W), round(y0 * H), max(round(x0 * W) + 1, round(x1 * W)), max(round(y0 * H) + 1, round(y1 * H))))
    elif o.crop_box:
        im = im.crop(o.crop_box)
    elif o.crop_aspect and ":" in o.crop_aspect:
        a, b = (float(x) for x in o.crop_aspect.split(":"))
        target = a / b
        W, H = im.size
        if W / H > target:
            nw = int(H * target)
            im = im.crop(((W - nw) // 2, 0, (W - nw) // 2 + nw, H))
        else:
            nh = int(W / target)
            im = im.crop((0, (H - nh) // 2, W, (H - nh) // 2 + nh))
    # rotate / flip
    rot = o.rotate % 360
    if rot:
        im = im.rotate(-rot, expand=True)
    if o.flip_h:
        im = ImageOps.mirror(im)
    if o.flip_v:
        im = ImageOps.flip(im)
    # resize
    W, H = im.size
    if o.resize_mode == "percent" and o.percent and o.percent != 100:
        im = im.resize((max(1, W * o.percent // 100), max(1, H * o.percent // 100)), Image.LANCZOS)
    elif o.resize_mode == "fit" and (o.width or o.height):
        im = ImageOps.contain(im, (o.width or 10**6, o.height or 10**6), Image.LANCZOS) \
            if (o.width and o.width < W) or (o.height and o.height < H) else im
    elif o.resize_mode == "exact" and o.width and o.height:
        im = im.resize((o.width, o.height), Image.LANCZOS)
    elif o.resize_mode == "fill" and o.width and o.height:
        im = ImageOps.fit(im, (o.width, o.height), Image.LANCZOS, centering=(0.5, 0.5))
    # colours
    alpha = im.getchannel("A") if "A" in im.getbands() else None
    base = im.convert("RGB") if im.mode != "L" else im
    if o.auto_levels:
        base = ImageOps.autocontrast(base, cutoff=1)
    if o.brightness != 1.0:
        base = ImageEnhance.Brightness(base).enhance(o.brightness)
    if o.contrast != 1.0:
        base = ImageEnhance.Contrast(base).enhance(o.contrast)
    if o.saturation != 1.0 and base.mode == "RGB":
        base = ImageEnhance.Color(base).enhance(o.saturation)
    if o.sharpness != 1.0:
        base = ImageEnhance.Sharpness(base).enhance(o.sharpness)
    if o.grayscale or o.sepia:
        g = ImageOps.grayscale(base)
        base = ImageOps.colorize(g, (40, 26, 13), (255, 240, 196)) if o.sepia else g.convert("RGB")
    im = base
    if alpha is not None:
        im = im.convert("RGBA")
        im.putalpha(alpha)
    # watermarks
    if o.wm_text.strip():
        im = _text_watermark(im, o)
    if o.wm_image and os.path.exists(o.wm_image):
        im = _image_watermark(im, o)
    return im


def _text_watermark(im: Image.Image, o: ImageOptions) -> Image.Image:
    W, H = im.size
    size = o.wm_size or max(12, H // 25)
    font = _font(size)
    layer = Image.new("RGBA", im.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    text = o.wm_text.strip()
    box = d.textbbox((0, 0), text, font=font, stroke_width=max(1, size // 18))
    tw, th = box[2] - box[0], box[3] - box[1]
    a = int(255 * max(0.05, min(1.0, o.wm_opacity)))
    fill = _hex(o.wm_color) + (a,)
    stroke = (0, 0, 0, int(a * 0.6))
    if o.wm_pos == "tile":
        for y in range(0, H, th * 4):
            for x in range(-tw, W, tw * 2):
                d.text((x + (y // (th * 4)) % 2 * tw, y), text, font=font, fill=fill,
                       stroke_width=max(1, size // 18), stroke_fill=stroke)
    else:
        x, y = _place(o.wm_pos, W, H, tw, th, max(8, size // 2))
        d.text((x - box[0], y - box[1]), text, font=font, fill=fill, stroke_width=max(1, size // 18),
               stroke_fill=stroke)
    out = Image.alpha_composite(im.convert("RGBA"), layer)
    return out if "A" in im.getbands() else out.convert("RGB")


def _image_watermark(im: Image.Image, o: ImageOptions) -> Image.Image:
    W, H = im.size
    wm = Image.open(o.wm_image).convert("RGBA")
    tw = max(8, int(W * max(0.02, min(1.0, o.wm_scale))))
    wm = wm.resize((tw, max(1, int(wm.height * tw / wm.width))), Image.LANCZOS)
    alpha = wm.getchannel("A").point(lambda v: int(v * max(0.05, min(1.0, o.wm_opacity))))
    wm.putalpha(alpha)
    canvas = im.convert("RGBA")
    if o.wm_pos == "tile":
        for y in range(0, H, wm.height * 2):
            for x in range(0, W, wm.width * 2):
                canvas.alpha_composite(wm, (x, y))
    else:
        canvas.alpha_composite(wm, _place(o.wm_pos, W, H, wm.width, wm.height, max(8, W // 60)))
    return canvas if "A" in im.getbands() else canvas.convert("RGB")


# ------------------------------------------------------------------ saving
def _flatten(im: Image.Image, bg: str) -> Image.Image:
    if "A" in im.getbands() or im.mode == "P":
        rgba = im.convert("RGBA")
        base = Image.new("RGB", rgba.size, _hex(bg))
        base.paste(rgba, mask=rgba.getchannel("A"))
        return base
    return im.convert("RGB") if im.mode not in ("RGB", "L") else im


def save_image(frames: list[Image.Image], path: str, o: ImageOptions, src: Image.Image | None = None,
               durations: list[int] | None = None) -> None:
    label, ext, pil_fmt = OUTPUTS[o.fmt]
    kw: dict = {}
    first = frames[0]
    if o.fmt in ("jpg", "bmp", "pdf", "ppm", "jp2") or (o.fmt == "heic" and False):
        frames = [_flatten(f, o.background) for f in frames]
        first = frames[0]
    if o.fmt == "jpg":
        kw.update(quality=o.quality, optimize=True, progressive=True, subsampling=0 if o.quality >= 90 else 2)
    elif o.fmt in ("webp", "avif", "heic"):
        kw.update(quality=o.quality)
    elif o.fmt == "png":
        kw.update(optimize=True)
    elif o.fmt == "tiff":
        kw.update(compression="tiff_lzw")
    elif o.fmt == "ico":
        first = first.convert("RGBA")
        frames = [first]
        kw.update(sizes=[s for s in [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
                         if s[0] <= max(first.size)] or [(16, 16)])
    elif o.fmt == "gif":
        frames = [f.convert("RGBA").convert("P", palette=Image.ADAPTIVE) if f.mode not in ("P", "L") else f
                  for f in frames]
        first = frames[0]
    if o.dpi:
        kw["dpi"] = (o.dpi, o.dpi)
    elif src is not None and src.info.get("dpi") and o.fmt in ("jpg", "png", "tiff"):
        kw["dpi"] = src.info["dpi"]
    if o.keep_metadata and src is not None and o.fmt in ("jpg", "webp", "png", "tiff", "avif", "heic"):
        exif = src.info.get("exif") or (src.getexif().tobytes() if hasattr(src, "getexif") and src.getexif() else b"")
        if exif:
            try:
                ex = Image.Exif()
                ex.load(exif)
                ex[0x0112] = 1                       # orientation already applied
                kw["exif"] = ex.tobytes()
            except Exception:  # noqa: BLE001
                log.debug("ignored error", exc_info=True)   # (Phase 26: no silent failures)
        if src.info.get("icc_profile"):
            kw["icc_profile"] = src.info["icc_profile"]
    if len(frames) > 1 and o.fmt in ANIMATED_OUT | {"pdf", "tiff"}:
        kw.update(save_all=True, append_images=frames[1:])
        if durations and o.fmt in ANIMATED_OUT:
            kw.update(duration=durations, loop=0)
    if o.max_kb and len(frames) == 1 and o.fmt in LIMITED:
        _save_under(first, path, pil_fmt, kw, o)
        return
    first.save(path, pil_fmt, **kw)


LIMITED = {"jpg", "webp", "avif", "heic", "png"}


def _save_under(im: Image.Image, path: str, pil_fmt: str, kw: dict, o: ImageOptions) -> None:
    """30 Dec 2026: the best quality that stays under o.max_kb. When even a low quality is too big, the picture is made smaller –
    unless its size in pixels was asked for exactly; then it says so."""
    limit = o.max_kb * 1000                              # (1 KB = 1,000 bytes: what a website counts either way fits)

    def size(img, q=None):
        buf = io.BytesIO()
        k = dict(kw)
        if q is not None:
            k["quality"] = q
            if o.fmt == "jpg":
                k["subsampling"] = 0 if q >= 90 else 2
        try:
            img.save(buf, pil_fmt, **k)
        except OSError:                                  # (Pillow's room for an "optimised" JPEG can be too small)
            buf = io.BytesIO()
            img.save(buf, pil_fmt, **{a: b for a, b in k.items() if a not in ("optimize", "progressive")})
        return buf.getvalue()
    for lean in (False, True):                           # (the photo's information can be 30 KB alone: it goes first)
        if lean:
            kw = {k: v for k, v in kw.items() if k not in ("exif", "icc_profile")}
        exact = o.resize_mode in ("exact", "fill")
        least = 12 if exact else 45
        cur, best = im, None
        for _ in range(24):
            if o.fmt == "png":
                data = size(cur)
                best = data if len(data) <= limit else None
            else:
                lo, hi = least, max(least, min(100, o.quality))
                data = size(cur, hi)
                if len(data) <= limit:
                    best = data
                else:
                    while lo < hi:                       # the highest quality that fits
                        mid = (lo + hi) // 2
                        data = size(cur, mid)
                        if len(data) <= limit:
                            best, lo = data, mid + 1
                        else:
                            hi = mid
            if best is not None or exact:
                break
            k = max(0.5, min(0.92, (limit / max(1, len(data))) ** 0.5))
            nw, nh = int(cur.width * k), int(cur.height * k)
            if min(nw, nh) < 16:
                break
            cur = im.resize((nw, nh), Image.LANCZOS)
        if best is not None:
            with open(path, "wb") as f:
                f.write(best)
            return
    raise ValueError(f"It can't be made smaller than {o.max_kb} KB" + (" at this exact size" if exact else ""))


def _frames(src: Image.Image, o: ImageOptions) -> tuple[list[Image.Image], list[int]]:
    n = getattr(src, "n_frames", 1)
    if n > 1 and o.fmt in ANIMATED_OUT:
        frames, durs = [], []
        for fr in ImageSequence.Iterator(src):
            durs.append(fr.info.get("duration", 100))
            frames.append(apply_edits(fr.copy(), o))
        return frames, durs
    return [apply_edits(src.copy() if n == 1 else next(iter(ImageSequence.Iterator(src))).copy(), o)], []


def convert_file(path: str, o: ImageOptions) -> list[str]:
    """Convert one file (a PDF gives one image per page). Returns output paths."""
    label, ext, _fmt = OUTPUTS[o.fmt]
    folder = o.output_dir or os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    stem = os.path.splitext(os.path.basename(path))[0] + (o.suffix or "")
    outs = []
    pages = pdf_page_count(path) if path.lower().endswith(".pdf") else 1
    for page in range(pages):
        src = open_image(path, page)
        if path in o.crop_frames:
            o = replace(o, crop_frac=o.crop_frames[path])
        frames, durs = _frames(src, o)
        name = f"{stem}{f'-page{page + 1}' if pages > 1 else ''}{ext}"
        target = str(unique_path(folder, name))
        if os.path.normcase(target) == os.path.normcase(path):
            target = str(unique_path(folder, f"{stem}_converted{ext}"))
        save_image(frames, target, o, src, durs)
        outs.append(target)
    return outs


def combine_pdf(paths: list[str], o: ImageOptions) -> str:
    folder = o.output_dir or os.path.dirname(paths[0])
    os.makedirs(folder, exist_ok=True)
    target = str(unique_path(folder, os.path.splitext(os.path.basename(paths[0]))[0] + "_combined.pdf"))
    # Phase 92: one picture in memory at a time (100 photos used to be held all at once – gigabytes); each page
    # is written into the PDF and let go, its size from its pixels and the DPI as before
    import pymupdf
    dpi = float(o.dpi or 150)
    out = pymupdf.open()
    try:
        for p in paths:
            n = pdf_page_count(p) if p.lower().endswith(".pdf") else 1
            for i in range(n):
                one = replace(o, crop_frac=o.crop_frames[p]) if p in o.crop_frames else o
                im = _flatten(apply_edits(open_image(p, i), one), o.background)
                buf = io.BytesIO()
                im.save(buf, "JPEG" if im.mode in ("RGB", "L") else "PNG", quality=92)
                w_pt, h_pt = im.width * 72 / dpi, im.height * 72 / dpi
                del im
                page = out.new_page(width=w_pt, height=h_pt)
                page.insert_image(page.rect, stream=buf.getvalue())
        out.save(target, garbage=3, deflate=True)
    finally:
        out.close()
    return target


def preview(path: str, o: ImageOptions, max_side: int = 900) -> bytes:
    """PNG preview of the edits (downscaled first, so it is instant)."""
    im = open_image(path, draft=(max_side * 2, max_side * 2))
    im = ImageOps.exif_transpose(im) if o.auto_orient else im
    im.thumbnail((max_side * 2, max_side * 2))
    po = ImageOptions(**{**asdict(o), "auto_orient": False})
    if path in o.crop_frames:
        po.crop_frac = o.crop_frames[path]
    if po.resize_mode in ("exact", "fill") and po.width and po.height:
        scale = min(1.0, max_side / max(po.width, po.height))
        po.width, po.height = max(1, int(po.width * scale)), max(1, int(po.height * scale))
    po.resize_mode = "" if po.resize_mode not in ("exact", "fill") else po.resize_mode
    out = apply_edits(im, po)
    out.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


# ------------------------------------------------------------------ batch
@dataclass
class ImageBatch:
    files: list[str]
    options: ImageOptions
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    done: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    status: str = "queued"
    started: float = 0.0
    # Phase 31: what happened to each file, in order – (path, "working" | "ok" | "failed", detail). The window
    # reads the new entries every few hundred ms and ticks the files off in its list as they finish.
    events: list[tuple[str, str, str]] = field(default_factory=list)


def run_batch(batch: ImageBatch, stop: threading.Event | None = None,
              on_progress: Callable[[ImageBatch], None] | None = None, workers: int = 0) -> ImageBatch:
    import concurrent.futures as cf
    stop = stop or threading.Event()
    batch.status, batch.started = "running", time.time()
    if batch.options.fmt == "pdf" and batch.options.pdf_single_file and len(batch.files) > 1:
        batch.events += [(p, "working", "") for p in batch.files]
        try:
            batch.outputs.append(combine_pdf(batch.files, batch.options))
            batch.done = len(batch.files)
            batch.events += [(p, "ok", batch.outputs[-1]) for p in batch.files]
        except Exception as e:  # noqa: BLE001
            batch.failed.append(("(all files)", str(e)))
            batch.events += [(p, "failed", str(e)) for p in batch.files]
        batch.status = "completed" if not batch.failed else "failed"
        return batch
    workers = workers or max(1, min(8, (os.cpu_count() or 2)))
    lock = threading.Lock()

    def one(p):
        if stop.is_set():
            return
        with lock:
            batch.events.append((p, "working", ""))
        try:
            outs = convert_file(p, batch.options)
            with lock:
                batch.outputs += outs
                batch.events.append((p, "ok", outs[0] if outs else ""))
        except Exception as e:  # noqa: BLE001
            with lock:
                batch.failed.append((p, str(e)))
                batch.events.append((p, "failed", str(e)))
        with lock:
            batch.done += 1
        if on_progress:
            on_progress(batch)

    with cf.ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, batch.files))
    batch.status = "canceled" if stop.is_set() else ("completed" if batch.outputs else "failed")
    return batch
