"""Whatever is dropped on a video becomes part of the video (30 Dec 2026).

The owner: "a logo, subtitles, an overlay – if a pop-up then says 'open it in the PDF tool', the app looks dumb." So: a logo or a
page (SVG, PDF, PSD, HEIC, RAW …) becomes a picture the Editor can use, a subtitle file captions on the video it belongs to, a
.cube file a colour look. No window code here: it runs beside the window and is tested alone."""
from __future__ import annotations

import hashlib
import os

from . import paths
from .formats import IMAGE_INPUT_EXTS

SUBTITLES = {".srt", ".vtt", ".ass", ".ssa"}
LOOKS = {".cube"}
TIMELINES = {".otio", ".fcpxml", ".xml", ".edl"}
READ_AS_IS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"}      # (FFmpeg and the compositor read these)
TO_PICTURE = {".svg"} | (IMAGE_INPUT_EXTS - READ_AS_IS)                                # made a picture first (.pdf is among them)
LONG_SIDE = 2400                          # pixels of a drawing or page made a picture – sharp in a 4K film's corner and full HD whole
MAX_PAGES = 60
LOGO_WORDS = 80                           # a page with fewer letters is a drawing: its empty paper stays see-through


def kind(path: str) -> str:
    """subtitles | look | timeline | picture | "" (nothing to do first: the Editor reads it itself)."""
    e = os.path.splitext(path)[1].lower()
    return ("subtitles" if e in SUBTITLES else "look" if e in LOOKS else "timeline" if e in TIMELINES else
            "picture" if e in TO_PICTURE else "")


def folder() -> str:
    d = paths.data_dir() / "video_editor" / "pictures"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def pictures(path: str, into: str = "") -> list[str]:
    """The file as PNG pictures the Editor can use – one, or one for each page. Kept beside the Editor's own files (a project
    points at them), and made only once."""
    into = into or folder()
    st = os.stat(path)
    key = hashlib.sha1(f"{os.path.normcase(os.path.abspath(path))}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:8]
    stem = os.path.splitext(os.path.basename(path))[0][:60]
    ext = os.path.splitext(path)[1].lower()

    def name(i: int, n: int) -> str:
        return os.path.join(into, f"{stem}{f' {i + 1}' if n > 1 else ''} ({key}).png")

    def keep(save, out: str) -> str:
        if not os.path.isfile(out):
            save(out + ".part")
            os.replace(out + ".part", out)
        return out
    if ext == ".svg":
        return [keep(lambda f: _svg(path, f), name(0, 1))]
    if ext == ".pdf":
        import pymupdf
        with pymupdf.open(path) as d:
            if d.needs_pass:
                raise ValueError("this PDF needs its password – open it in PDF Tools and save a copy without one")
            n = min(MAX_PAGES, d.page_count)
            out = []
            for i in range(n):
                page = d[i]
                k = LONG_SIDE / max(1.0, page.rect.width, page.rect.height)
                clear = d.page_count == 1 and len(page.get_text().strip()) < LOGO_WORDS

                def save(f, page=page, k=k, clear=clear):
                    page.get_pixmap(matrix=pymupdf.Matrix(k, k), alpha=clear).pil_save(f, format="PNG")
                out.append(keep(save, name(i, n)))
            return out
    from PIL import ImageOps

    from .images import open_image

    def other(f):
        im = ImageOps.exif_transpose(open_image(path))
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
        im.save(f, "PNG", compress_level=3)
    return [keep(other, name(0, 1))]


def _svg(path: str, out: str) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    r = QSvgRenderer(path)
    if not r.isValid():
        raise ValueError("this SVG can't be read")
    s = r.defaultSize()
    k = LONG_SIDE / max(1, s.width(), s.height())
    im = QImage(max(1, round(s.width() * k)), max(1, round(s.height() * k)), QImage.Format_ARGB32_Premultiplied)
    im.fill(Qt.transparent)
    p = QPainter(im)
    p.setRenderHint(QPainter.Antialiasing)
    r.render(p)
    p.end()
    if not im.save(out, "PNG"):
        raise OSError("the picture couldn't be written")


def see_through(path: str) -> bool:
    """A logo: a picture with empty parts."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            if "A" not in im.getbands() and "transparency" not in im.info:
                return False
            im.thumbnail((200, 200))
            return im.convert("RGBA").getchannel("A").getextrema()[0] < 128
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ on the project
def cues_on_video(p, cues: list, path: str) -> list:
    """A subtitle file's lines at the places on the timeline where their moment of the video is – cut, moved or trimmed. The video:
    the one with the file's name (Film.en.srt → Film.mp4), else the only one there; else the times count from the start."""
    videos = [m for m in p.media.values() if m.kind == "video" and any(c.media == m.id for c in p.clips)]
    stem = os.path.basename(path).lower()
    named = [m for m in videos if stem.startswith(os.path.splitext(os.path.basename(m.path))[0].lower())]
    m = max(named, key=lambda x: len(x.name)) if named else videos[0] if len(videos) == 1 else None
    kinds = {t.id: t.kind for t in p.tracks}
    clips = [c for c in p.clips if m is not None and c.media == m.id and kinds[c.track] == "video"]
    if not clips or any(c.retimed() for c in clips):
        return list(cues)
    out = []
    for c in clips:
        for a, b, text in cues:
            x, y = max(a, c.inp), min(b, c.inp + c.dur)
            if y - x > 0.05:
                out.append((c.start + x - c.inp, c.start + y - c.inp, text))
    return sorted(out)


def free_track(p, start: float, end: float, above: str = "") -> str:
    """A video track with room there, above the track `above` (or above every picture there) – a new one if need be."""
    tracks = p.tracks_of("video")                                       # (the top one first)
    ids = [t.id for t in tracks]
    if above in ids:
        top = ids.index(above)
    else:
        top = next((i for i, t in enumerate(tracks) if t.role != "subtitles" and not p._free(t.id, start, end)), len(ids))
    for t in reversed(tracks[:top]):
        if not t.locked and t.role != "subtitles" and p._free(t.id, start, end):
            return t.id
    return p.add_track("video").id


def put_on_picture(p, media_id: str, t: float, at: tuple | None, logo: bool) -> list:
    """A picture dropped on the monitor: over the video from the playhead on, small, where it was dropped. A logo stays to the end."""
    m = p.media[media_id]
    end = p.duration()
    t = min(t, max(0.0, end - 1.0))
    dur = max(1.0, end - t) if logo else min(5.0, max(1.0, end - t))
    new = p.place(media_id, free_track(p, t, t + dur), t, dur=dur)
    w, h = float(m.width or p.width), float(m.height or p.height)
    k = min(p.width / w, p.height / h)
    part = 0.22 if logo else 0.4
    scale = min(1.0, part * max(p.width, p.height) / max(w * k, h * k))
    x, y = at if at else (p.width * 0.85, p.height * 0.12)
    hw, hh = w * k * scale / 2, h * k * scale / 2                        # (never over the edge)
    x, y = min(max(x, hw), p.width - hw), min(max(y, hh), p.height - hh)
    p.set_props(new, {"scale": scale, "x": x / p.width - 0.5, "y": y / p.height - 0.5})
    return new
